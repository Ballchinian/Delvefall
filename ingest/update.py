import os
import sys
import json
import time
import hashlib

import requests
import psycopg
from pgvector.psycopg import register_vector

from common import locks
from common.connection import KEEPALIVE
from common.cards import (HEADERS, keep_card, split_lines, get_text, get_image, get_back_image,
                          bulk_uri, bulk_size, read_bulk, can_command, get_mana_cost)
from common.concept import CALIBRATION as CONCEPT_CALIBRATION

BULK_URL = "https://api.scryfall.com/bulk-data"
DOWNLOAD_FILE = "oracle-cards.jsonl.gz"
PRICES_FILE = "default-cards.jsonl.gz"

#the name. embed/model_release.json pins the weights, and a change in either embeds every line again
EMBED_MODEL = "BallchinianMan/mtg-tagtuned-embeddinggemma-300m"
EMBED_PROMPT = "task: sentence similarity | query: "
RELEASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "embed", "model_release.json")
#must match schema.sql, because a model swap builds the column from this
EMBED_TYPE = "halfvec(768)"

#belongs to this model: a new one needs its anchors fitted again
MECH_CALIBRATION = [(0.0, 0), (0.30, 30), (0.42, 45), (0.62, 65), (0.76, 80), (0.90, 92), (1.0, 100)]


def get_with_retries(url, tries=3):
    for attempt in range(tries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=120)
            r.raise_for_status()
            return r
        except Exception as e:
            if attempt == tries - 1:
                raise
            wait = 5 * (attempt + 1)
            print("request failed (" + str(e) + "), retrying in " + str(wait) + "s...")
            time.sleep(wait)


def download_bulk(item, path):
    url = bulk_uri(item)
    print("downloading " + url)
    print("(its about " + str(bulk_size(item) // (1024 * 1024)) + "mb compressed so this can take a while)")
    for attempt in range(3):
        try:
            with requests.get(url, headers=HEADERS, timeout=300, stream=True) as r:
                r.raise_for_status()
                with open(path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 1024):
                        f.write(chunk)
            return
        except Exception as e:
            if attempt == 2:
                raise
            print("download failed (" + str(e) + "), retrying...")
            time.sleep(10)


def finish_price(prices, keys):
    #scryfall sends strings, or None for a finish that does not exist
    best = None
    for k in keys:
        p = prices.get(k)
        if p is not None:
            p = float(p)
            if best is None or p < best:
                best = p
    return best


def cheapest_prices(item):
    download_bulk(item, PRICES_FILE)
    print("scanning every printing for the cheapest price and first release...")
    best = {}
    debut = {}
    printings = 0
    for c in read_bulk(PRICES_FILE):
        printings += 1
        oid = c.get("oracle_id")
        if not oid and c.get("card_faces"):
            oid = c["card_faces"][0].get("oracle_id")  #reversible cards keep it per face
        if not oid:
            continue
        #digital printings count here, because a digital debut is still a debut
        rel = c.get("released_at")
        if rel and (oid not in debut or rel < debut[oid]):
            debut[oid] = rel
        #not the real paper card. gold bordered decks would underprice half the staples
        if c.get("digital") or c.get("oversized") or c.get("set_type") == "memorabilia":
            continue
        prices = c.get("prices", {})
        usd = finish_price(prices, ("usd", "usd_foil", "usd_etched"))
        eur = finish_price(prices, ("eur", "eur_foil", "eur_etched"))
        low = best.get(oid)
        if low is None:
            best[oid] = [usd, eur]
        else:
            if usd is not None and (low[0] is None or usd < low[0]):
                low[0] = usd
            if eur is not None and (low[1] is None or eur < low[1]):
                low[1] = eur
    os.remove(PRICES_FILE)
    print("checked " + str(printings) + " printings of " + str(len(best)) + " cards")
    return best, debut


def card_hash(card):
    #over the cleaned lines, so a change to clean_line embeds exactly the cards it affects
    parts = [card["name"]]
    for line, face in split_lines(card):
        parts.append(str(face) + ":" + line)
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def recompute_uniqueness(conn):
    #from scratch, because one new card can lower an old one's score. in numpy, because sql takes hours
    print("recomputing uniqueness scores...")
    import numpy as np  #imported late, because most runs stop before this
    from common.vectors import unit_rows

    ids = []
    owners = []
    vecs = []
    for lid, oid, vec in conn.execute("SELECT id, oracle_id, embedding FROM lines WHERE NOT whole"):
        ids.append(lid)
        owners.append(oid)
        #pgvector returns its own Vector class
        vecs.append(vec.to_numpy())
    if not ids:
        return
    emb = unit_rows(vecs)
    print("  pulled " + str(len(ids)) + " embeddings, multiplying...")

    rows_of_card = {}
    for i, oid in enumerate(owners):
        rows_of_card.setdefault(oid, []).append(i)

    #in blocks, or the similarity matrix takes 13gb
    nn_sim = np.zeros(len(ids), dtype=np.float32)
    block = 512
    for start in range(0, len(ids), block):
        sims = emb[start:start + block] @ emb.T
        for r in range(sims.shape[0]):
            sims[r, rows_of_card[owners[start + r]]] = -2.0  #below any real cosine
        nn_sim[start:start + block] = sims.max(axis=1)

    #IS DISTINCT FROM leaves unchanged rows alone, which is nearly all of them
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE nn_tmp (id bigint PRIMARY KEY, nn_sim real) ON COMMIT DROP")
        with cur.copy("COPY nn_tmp (id, nn_sim) FROM STDIN") as copy:
            for i, lid in enumerate(ids):
                copy.write_row((lid, float(nn_sim[i])))
        cur.execute("""
            UPDATE lines l SET nn_sim = t.nn_sim
            FROM nn_tmp t
            WHERE l.id = t.id AND l.nn_sim IS DISTINCT FROM t.nn_sim
        """)

        #a card is as unique as its most isolated line
        cur.execute("""
            UPDATE cards c SET uniqueness = (1 - s.nn_sim)::real, unique_line = s.line_text
            FROM (SELECT DISTINCT ON (oracle_id) oracle_id, nn_sim, line_text
                  FROM lines
                  WHERE nn_sim IS NOT NULL
                  ORDER BY oracle_id, nn_sim ASC) s
            WHERE c.oracle_id = s.oracle_id
              AND (c.uniqueness IS DISTINCT FROM (1 - s.nn_sim)::real
                   OR c.unique_line IS DISTINCT FROM s.line_text)
        """)
    conn.commit()
    print("uniqueness done")


def recount_line_stats(conn):
    #mana symbols collapse first, or "Overload {4}{R}" counts as a rare line. still keyed by exact text
    print("recounting how common every line is...")
    conn.execute("TRUNCATE line_stats")
    conn.execute("INSERT INTO line_stats " + line_counts("lines"))


def line_counts(table):
    return r"""
        SELECT line_text, sum(n) OVER (PARTITION BY shape)
        FROM (
            SELECT line_text, count(*) AS n,
                   regexp_replace(line_text, '(\{[^}]*\})+', '{C}', 'g') AS shape
            FROM """ + table + """ WHERE NOT whole GROUP BY line_text
        ) t
    """


def build_aside(conn):
    from ingest import rebuild_lines
    rebuild_lines.constrain(conn)
    print("building lines_new's indexes, the hnsw graph takes minutes...")
    rebuild_lines.index(conn)
    print("checking lines_new's recall against exact searches, about ten minutes...")
    report = rebuild_lines.check(conn)
    rebuild_lines.record(conn, report)
    rebuild_lines.describe(report)
    return report["passed"]


SWAP_TRIES = 5


def swap_in(conn):
    #in the run's transaction, so the vectors and the model's name go live together. counted before the locks
    from ingest import rebuild_lines
    conn.execute("CREATE TEMP TABLE line_stats_new ON COMMIT DROP AS " + line_counts("lines_new"))
    for attempt in range(SWAP_TRIES):
        try:
            with conn.transaction():
                waited, _ = rebuild_lines.exchange(conn, "lines_new", "lines_old", check=False,
                                                   also=("line_stats",))
                conn.execute("TRUNCATE line_tags")
                conn.execute("TRUNCATE line_stats")
                conn.execute("INSERT INTO line_stats SELECT * FROM line_stats_new")
            print("lines_new is live as lines, after waiting %.0fms for searches to finish" % (waited * 1000))
            return
        except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected):
            if attempt == SWAP_TRIES - 1:
                raise
            print("searches held lines past the lock timeout, trying again in 10s")
            time.sleep(10)


def set_meta(conn, key, value):
    conn.execute("""
        INSERT INTO meta (key, value) VALUES (%s, %s)
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
    """, (key, value))


def publish_calibration(conn):
    #the site reads these every 5 minutes, so they must land with the vectors they were fitted to
    for key, cal in (("mech_calibration", MECH_CALIBRATION),
                     ("concept_calibration", CONCEPT_CALIBRATION)):
        set_meta(conn, key, json.dumps(cal))


def model_release():
    #checked by sha256, because a retrained model can keep its name
    with open(RELEASE, encoding="utf-8") as f:
        rel = json.load(f)
    if rel["hf_repo"] != EMBED_MODEL:
        raise SystemExit("embed/model_release.json is a release of " + rel["hf_repo"] +
                         " and EMBED_MODEL is " + EMBED_MODEL)
    folder = os.environ.get("EMBED_MODEL_DIR")
    if folder:
        try:
            with open(os.path.join(folder, ".sha256"), encoding="utf-8") as f:
                stamp = f.read().strip()
        except OSError:
            stamp = ""
        if stamp != rel["sha256"]:
            raise SystemExit(folder + " holds " + ("weights " + stamp[:12] if stamp else "no .sha256 stamp") +
                             " and model_release.json names " + rel["sha256"][:12] +
                             ": python embed/fetch_model.py --dest " + folder)
    return rel


def swapping_models(conn, sha256):
    #no sha means a database from before it was recorded, whose vectors are this release's
    said = dict(conn.execute("""SELECT key, value FROM meta WHERE key IN
        ('embed_model', 'embed_sha256', 'tag_probe_model', 'tag_probe_sha256')""").fetchall())
    if said.get("embed_model") == EMBED_MODEL and not said.get("embed_sha256"):
        print("meta names " + EMBED_MODEL + " and no weights, recording " + sha256[:12])
        set_meta(conn, "embed_sha256", sha256)
        said["embed_sha256"] = sha256
        if said.get("tag_probe_model") == EMBED_MODEL and not said.get("tag_probe_sha256"):
            set_meta(conn, "tag_probe_sha256", sha256)
    changed = said.get("embed_model") != EMBED_MODEL or said.get("embed_sha256") != sha256
    if not changed:
        publish_calibration(conn)
    conn.commit()
    return changed


def record_run(conn, updated_at, model_changed, sha256):
    #not committed here: this and the new vectors go live in main's commit
    set_meta(conn, "scryfall_updated_at", updated_at)
    set_meta(conn, "embed_model", EMBED_MODEL)
    set_meta(conn, "embed_sha256", sha256)
    if model_changed:
        publish_calibration(conn)


def main():
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        print("set DATABASE_URL first (the postgres connection string)")
        sys.exit(1)

    release = model_release()
    conn = psycopg.connect(db_url, **KEEPALIVE)
    #the schema is the first write, so the lock comes before it
    if not locks.claim(conn):
        print("something else holds the ingest lock, waiting for it...")
        locks.hold(conn)

    schema_path = os.path.join(os.path.dirname(__file__), "..", "common", "schema.sql")
    with open(schema_path, encoding="utf-8") as f:
        conn.execute(f.read())
    conn.commit()
    register_vector(conn)

    #schema.sql works with either type, so this is the only place an owed rebuild is mentioned
    live = conn.execute("""SELECT format_type(atttypid, atttypmod) FROM pg_attribute
                           WHERE attrelid = 'lines'::regclass AND attname = 'embedding'""").fetchone()
    if live and live[0] != EMBED_TYPE:
        print("lines.embedding is " + live[0] + " and schema.sql declares " + EMBED_TYPE +
              ", so python -m ingest.rebuild_lines has not been run yet")

    model_changed = swapping_models(conn, release["sha256"])
    if model_changed:
        print("embedding model changed, this run rebuilds every vector (the slow full reseed)")
        #asked before the embedding it would waste
        from ingest import rebuild_lines
        try:
            rebuild_lines.clear(conn)
        except rebuild_lines.Refused as e:
            print("refused, nothing changed: " + str(e))
            conn.close()
            sys.exit(1)

    print("asking scryfall where the bulk files live...")
    bulk = None
    prices_bulk = None
    for item in get_with_retries(BULK_URL).json()["data"]:
        if item["type"] == "oracle_cards":
            bulk = item
        if item["type"] == "default_cards":
            prices_bulk = item
    updated_at = bulk["updated_at"]

    #a new model rebuilds even when the file has not changed
    row = conn.execute("SELECT value FROM meta WHERE key = 'scryfall_updated_at'").fetchone()
    if not model_changed and row and row[0] == updated_at:
        #a run that died halfway leaves lines with no score
        if conn.execute("SELECT 1 FROM lines WHERE nn_sim IS NULL AND NOT whole LIMIT 1").fetchone():
            recompute_uniqueness(conn)
        else:
            print("already processed the bulk file from " + updated_at + ", nothing to do")
        conn.close()
        return

    download_bulk(bulk, DOWNLOAD_FILE)
    print("loading cards...")
    #filtered while reading, because keep_card drops two thirds of the list
    offered = 0
    cards = []
    for c in read_bulk(DOWNLOAD_FILE):
        offered += 1
        if keep_card(c):
            cards.append(c)
    os.remove(DOWNLOAD_FILE)
    print("scryfall gave us " + str(offered) + " cards")
    print("kept " + str(len(cards)) + " real cards that have rules text")

    cheapest, debut = cheapest_prices(prices_bulk)

    have = {}
    for oracle_id, text_hash in conn.execute("SELECT oracle_id, text_hash FROM cards"):
        have[str(oracle_id)] = text_hash

    #kept apart, because a model swap empties the hashes
    held = set(have)

    if model_changed:
        #only the hashes: the old vectors serve the site while the new ones compute
        have = {}

    new_cards = []
    changed_cards = []
    unchanged = 0
    card_rows = []
    for c in cards:
        h = card_hash(c)
        prices = c.get("prices", {})
        low = cheapest.get(c["oracle_id"], [None, None])
        usd = low[0] if low[0] is not None else prices.get("usd")
        eur = low[1] if low[1] is not None else prices.get("eur")
        #the oracle file's date can be a reprint's
        rel = debut.get(c["oracle_id"]) or c.get("released_at")
        card_rows.append((c["oracle_id"], c["name"], get_mana_cost(c), c.get("type_line", ""),
                          get_text(c), get_image(c), c.get("scryfall_uri", ""), h,
                          "".join(c.get("color_identity", [])), usd, eur,
                          c.get("cmc", 0), c.get("game_changer", False),
                          #or {}, because the key can hold null
                          (c.get("legalities") or {}).get("commander") == "legal",
                          c.get("layout", "normal"), get_back_image(c), c.get("edhrec_rank"), rel,
                          #the printed power is not stored, so this is the only chance to ask
                          can_command(c)))
        old = have.get(c["oracle_id"])
        if old is None:
            new_cards.append((c, h))
        elif old != h:
            changed_cards.append((c, h))
        else:
            unchanged += 1

    kept_ids = set()
    for c in cards:
        kept_ids.add(c["oracle_id"])
    stale = []
    for oid in held:
        if oid not in kept_ids:
            stale.append(oid)
    print(str(len(new_cards)) + " new, " + str(len(changed_cards)) + " changed, "
          + str(unchanged) + " unchanged, " + str(len(stale)) + " to remove")

    #every card, because prices move daily. the WHERE skips rows where nothing changed
    print("writing " + str(len(card_rows)) + " card rows (keeps prices and filters fresh)...")
    with conn.cursor() as cur:
        cur.executemany("""
            INSERT INTO cards (oracle_id, name, mana_cost, type_line, oracle_text, image, scryfall_uri, text_hash,
                               color_identity, price_usd, price_eur, cmc, game_changer, legal_commander,
                               layout, image_back, edhrec_rank, released_at, can_command, updated_at,
                               text_changed_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), now())
            ON CONFLICT (oracle_id) DO UPDATE SET
                name = EXCLUDED.name,
                mana_cost = EXCLUDED.mana_cost,
                type_line = EXCLUDED.type_line,
                oracle_text = EXCLUDED.oracle_text,
                image = EXCLUDED.image,
                scryfall_uri = EXCLUDED.scryfall_uri,
                text_hash = EXCLUDED.text_hash,
                --against the stored hash, because a model swap empties `have` and would date every card today
                text_changed_at = CASE WHEN cards.text_hash IS DISTINCT FROM EXCLUDED.text_hash
                                       THEN now() ELSE cards.text_changed_at END,
                color_identity = EXCLUDED.color_identity,
                price_usd = EXCLUDED.price_usd,
                price_eur = EXCLUDED.price_eur,
                cmc = EXCLUDED.cmc,
                game_changer = EXCLUDED.game_changer,
                legal_commander = EXCLUDED.legal_commander,
                layout = EXCLUDED.layout,
                image_back = EXCLUDED.image_back,
                edhrec_rank = EXCLUDED.edhrec_rank,
                released_at = EXCLUDED.released_at,
                can_command = EXCLUDED.can_command,
                updated_at = now()
            WHERE (cards.name, cards.mana_cost, cards.type_line, cards.oracle_text, cards.image,
                   cards.scryfall_uri, cards.text_hash, cards.color_identity, cards.price_usd,
                   cards.price_eur, cards.cmc, cards.game_changer, cards.legal_commander,
                   cards.layout, cards.image_back, cards.edhrec_rank, cards.released_at,
                   cards.can_command)
                  IS DISTINCT FROM
                  (EXCLUDED.name, EXCLUDED.mana_cost, EXCLUDED.type_line, EXCLUDED.oracle_text, EXCLUDED.image,
                   EXCLUDED.scryfall_uri, EXCLUDED.text_hash, EXCLUDED.color_identity, EXCLUDED.price_usd,
                   EXCLUDED.price_eur, EXCLUDED.cmc, EXCLUDED.game_changer, EXCLUDED.legal_commander,
                   EXCLUDED.layout, EXCLUDED.image_back, EXCLUDED.edhrec_rank, EXCLUDED.released_at,
                   EXCLUDED.can_command)
        """, card_rows)

    work = new_cards + changed_cards
    if work:
        texts = []
        faces = []
        wholes = []
        owners = []
        for i, (c, h) in enumerate(work):
            card_lines = split_lines(c)
            for line, face in card_lines:
                texts.append(line)
                faces.append(face)
                wholes.append(False)
                owners.append(i)
            #a single line card would only repeat its line
            if len(card_lines) > 1:
                texts.append("\n".join(line for line, face in card_lines))
                faces.append(0)
                wholes.append(True)
                owners.append(i)

        #imported late, because most runs stop before this
        folder = os.environ.get("EMBED_MODEL_DIR")
        print("loading the model from " + (folder or EMBED_MODEL + " at " + release["hf_revision"][:7]) + "...")
        from sentence_transformers import SentenceTransformer
        model = (SentenceTransformer(folder) if folder
                 else SentenceTransformer(EMBED_MODEL, revision=release["hf_revision"]))
        print("embedding " + str(len(texts)) + " lines, this is the slow part...")
        embs = model.encode(texts, batch_size=64, show_progress_bar=True,
                            normalize_embeddings=True, prompt=EMBED_PROMPT)

        with conn.cursor() as cur:
            if model_changed:
                #into lines_new while the site reads lines. an index grown row by row misses matches
                rebuild_lines.create(conn)
            elif changed_cards:
                old_ids = []
                for c, h in changed_cards:
                    old_ids.append((c["oracle_id"],))
                cur.executemany("DELETE FROM lines WHERE oracle_id = %s", old_ids)

            rows = []
            for j, text in enumerate(texts):
                c = work[owners[j]][0]
                rows.append((c["oracle_id"], text, embs[j], faces[j], wholes[j]))
            table = "lines_new" if model_changed else "lines"
            print("writing " + str(len(rows)) + " lines...")
            #text format: binary wants uuid objects, and converting costs more than it saves
            with cur.copy("COPY " + table + " (oracle_id, line_text, embedding, face, whole) FROM STDIN") as copy:
                for r in rows:
                    copy.write_row(r)

        if model_changed and not build_aside(conn):
            conn.rollback()
            print("refused, nothing changed: lines_new failed the recall check, so the old model's lines stay live")
            conn.close()
            sys.exit(1)

    #the lines go with the card
    if stale:
        print("removing " + str(len(stale)) + " cards that are gone or filtered out now...")
        gone = []
        for oid in stale:
            gone.append((oid,))
        with conn.cursor() as cur:
            cur.executemany("DELETE FROM cards WHERE oracle_id = %s", gone)

    if model_changed:
        swap_in(conn)
    elif work or stale:
        recount_line_stats(conn)

    record_run(conn, updated_at, model_changed, release["sha256"])
    conn.commit()

    if model_changed:
        #undoing a swap is reverting EMBED_MODEL and embed/model_release.json
        rebuild_lines.validate(conn)
        conn.execute("DROP TABLE lines_old")
        conn.commit()

    #after the commit, because the next run finishes what a crash here leaves
    if work or stale or conn.execute("SELECT 1 FROM lines WHERE nn_sim IS NULL AND NOT whole LIMIT 1").fetchone():
        recompute_uniqueness(conn)

    conn.close()
    print("done! " + str(len(new_cards)) + " added, " + str(len(changed_cards)) + " updated, " + str(len(stale)) + " removed")


if __name__ == "__main__":
    main()
