#the daily updater. the heavy embedding work only touches cards that are new or
#whose text changed, so most days the run finishes in seconds after the download.
#
#prices need a second, bigger download: the oracle file carries one price per
#card (whatever printing scryfall prefers), so default_cards (every printing)
#gets streamed through for each card's cheapest paper printing instead.
#
#against an empty database everything counts as new, ~61k lines to embed and a
#few minutes. ingest/daily.py runs it every day, or from the repo root:
#    python -m ingest.update
#with DATABASE_URL set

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

#a fine tuned embeddinggemma, taught to score a line against what it is about.
#the prompt was glued to the front of every line during training, and encoding
#without it gives useless vectors.
#
#this constant is the model's NAME and embed/model_release.json names its
#WEIGHTS. meta records both, and a run finding either one different rebuilds
#every vector. ingest/Dockerfile sets EMBED_MODEL_DIR to that release, the one the
#model service is built from, so the vectors in the table and the one the site
#makes of what a visitor typed come out of the same file. unset, the name is a
#private hugging face repo read at the release's revision, and HF_TOKEN has to
#be set or the download 401s.
#
#78% recall @10 on the tag exam, 26/31 on the line-to-line regression guard, 94%
#precision on attribution. there is no second copy to fall back to: see schema.sql
#where embedding_v1 used to be
EMBED_MODEL = "BallchinianMan/mtg-tagtuned-embeddinggemma-300m"
EMBED_PROMPT = "task: sentence similarity | query: "
RELEASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "embed", "model_release.json")
#what schema.sql declares lines.embedding as, 768 dims. a model swap rebuilds the
#column from this, so a vector here would put every row back to 3kb out of line
EMBED_TYPE = "halfvec(768)"

#axis 1's calibration map: raw cosine -> displayed percent. raw cosine is
#arbitrary per model, so this BELONGS to the model above and lives next to it. a
#swap needs the anchors refitted, and a map left on the wrong model reads a near
#verbatim match as 62%.
#
#the anchors put a hand judged "yes" at 88 and a "no" at 59, so the two separate
#by nearly thirty points and about three quarters of results clear the 70 gate.
#sat lower, too many land in the 60-70 band and the axis reads stingy next to
#concepts. both maps ride to the site through meta, by publish_calibration below
MECH_CALIBRATION = [(0.0, 0), (0.30, 30), (0.42, 45), (0.62, 65), (0.76, 80), (0.90, 92), (1.0, 100)]


def get_with_retries(url, tries=3):
    #scryfall hiccups sometimes, no reason to fail the whole run over it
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
    #straight to disk rather than into memory on top of the objects parsed out
    #of it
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
    #the cheapest finish of one printing. scryfall sends strings like "0.25", or
    #None for finishes that dont exist
    best = None
    for k in keys:
        p = prices.get(k)
        if p is not None:
            p = float(p)
            if best is None or p < best:
                best = p
    return best


def cheapest_prices(item):
    #oracle_id -> [usd, eur] across every paper printing, plus oracle_id -> the
    #earliest released_at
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
        #the debut counts every printing, including the ones the price hunt skips
        #below: a digital only debut is still the card's debut. iso dates compare
        #fine as strings
        rel = c.get("released_at")
        if rel and (oid not in debut or rel < debut[oid]):
            debut[oid] = rel
        #things you cannot buy as the real paper card. memorabilia matters most:
        #gold border world championship decks would underprice half the expensive
        #staples in the game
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
    #hashed over the CLEANED lines, which is what gets embedded, rather than the
    #raw oracle text. so a change to clean_line, REMINDER_KEYWORDS or the prefix
    #catalogs moves the hash of exactly the cards it affects and they rebuild by
    #themselves.
    #
    #hashing the raw text instead comes apart the moment the cleaner changes: the
    #text sits still, nothing reembeds, and the database holds a line the site no
    #longer computes. the line picker matches page lines to rows BY TEXT, so
    #picking one then silently searches the whole card. check_sync.py cannot see
    #it either, both copies of clean_line agreeing with each other and only
    #disagreeing with what is already on disk.
    #
    #face rides along so a line moving front to back counts as a change, and the
    #name because clean_line swaps it for "this card" inside the text
    parts = [card["name"]]
    for line, face in split_lines(card):
        parts.append(str(face) + ":" + line)
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def recompute_uniqueness(conn):
    #fills lines.nn_sim and rolls it up into cards.uniqueness.
    #
    #recomputed from scratch rather than incrementally, because a new card can
    #make an old one LESS unique (it may be its new nearest neighbour) and a
    #deleted card can make its old neighbours more unique. patching only the
    #changed rows would rot every score around them.
    #
    #the math is numpy, not pgvector: 31k exact nearest neighbour queries measured
    #~370ms each on the railway box, call it three hours of pegged production
    #database, against about a minute for one matrix multiply here
    print("recomputing uniqueness scores...")
    import numpy as np  #late import like torch below, the no-op runs skip it
    from common.vectors import unit_rows

    ids = []
    owners = []      #row i belongs to card owners[i]
    vecs = []
    for lid, oid, vec in conn.execute("SELECT id, oracle_id, embedding FROM lines WHERE NOT whole"):
        ids.append(lid)
        owners.append(oid)
        #pgvector hands back its own Vector class, not a numpy array
        vecs.append(vec.to_numpy())
    if not ids:
        return  #empty lines table, nothing to score
    emb = unit_rows(vecs)
    print("  pulled " + str(len(ids)) + " embeddings, multiplying...")

    #which rows belong to each card, so a card never counts as its own neighbor
    rows_of_card = {}
    for i, oid in enumerate(owners):
        rows_of_card.setdefault(oid, []).append(i)

    #the embeddings are normalized so cosine similarity is just a dot product.
    #block by block keeps the similarity matrix at ~100mb instead of 13gb
    nn_sim = np.zeros(len(ids), dtype=np.float32)
    block = 512
    for start in range(0, len(ids), block):
        sims = emb[start:start + block] @ emb.T
        for r in range(sims.shape[0]):
            sims[r, rows_of_card[owners[start + r]]] = -2.0  #below any real cosine
        nn_sim[start:start + block] = sims.max(axis=1)

    #a temp table and one update, rather than 58k round trips. IS DISTINCT FROM
    #keeps unchanged rows from being rewritten, nearly all of them on a normal day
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

        #a card is as unique as its most isolated line, so DISTINCT ON plus the
        #ORDER BY takes the argmin: Flying plus one ability nobody else has still
        #counts as unique, the Flying line just never wins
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
    #one group by over ~61k rows, rather than patching the counts.
    #
    #counted PER SHAPE, not per exact text: a run of mana symbols collapses
    #to a placeholder first, so "Overload {4}{R}" and "Overload {2}{R}" share
    #a bucket. counting exact text lets any keyword with a varying cost dodge
    #the idf weighting, fragmenting into one and two card texts that each
    #draw the full 1.0 weight of a unique ability (overload: 27 card-lines,
    #22 texts, biggest on 2), enough to match Vandalblast to Dynacharge at
    #99% on the keyword alone. still KEYED by exact text, which is what the
    #search joins on, and lines with no braces are unaffected: Flying = 2517
    print("recounting how common every line is...")
    conn.execute("TRUNCATE line_stats")
    conn.execute("INSERT INTO line_stats " + line_counts("lines"))


def line_counts(table):
    #line_stats' rows, as a query over table
    return r"""
        SELECT line_text, sum(n) OVER (PARTITION BY shape)
        FROM (
            SELECT line_text, count(*) AS n,
                   regexp_replace(line_text, '(\{[^}]*\})+', '{C}', 'g') AS shape
            FROM """ + table + """ WHERE NOT whole GROUP BY line_text
        ) t
    """


def build_aside(conn):
    #a model swap's lines_new, every row already in: its keys, its index built
    #in one pass, and the recall check rebuild_lines' --swap insists on. true
    #when it passed
    from ingest import rebuild_lines
    rebuild_lines.constrain(conn)
    print("building lines_new's indexes, the hnsw graph takes minutes...")
    rebuild_lines.index(conn)
    print("checking lines_new's recall against exact searches, about ten minutes...")
    report = rebuild_lines.check(conn)
    rebuild_lines.record(conn, report)
    rebuild_lines.describe(report)
    return report["passed"]


#each try waits rebuild_lines.LOCK_TIMEOUT for the searches ahead of it
SWAP_TRIES = 5


def swap_in(conn):
    #lines_new takes the name lines inside the run's transaction, so the new
    #vectors and meta's embed_model go live in the one commit.
    #
    #line_tags empties because its ids point into the old table. attribute.py,
    #the daily job's last step, fills it again.
    #
    #a savepoint per try, so a search outlasting the lock timeout rolls back the
    #swap and not the encode before it. line_stats is locked in exchange's own
    #statement: /custom reads it and then walks lines, and with it locked after
    #the renames a request asking for lines in between waited first, so postgres
    #killed the request rather than this, the side that retries.
    #
    #the counting happens from lines_new BEFORE the locks, and only the copy in
    #under them. over the 09-16 lines in the lab the locks were held 0.47 to
    #0.50s with the count inside and 0.21 to 0.23s without it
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
    #the site carries seed copies of both maps and the database's word wins. web
    #rereads them every 5 minutes, so whichever commit carries these decides
    #which vectors they are read against
    for key, cal in (("mech_calibration", MECH_CALIBRATION),
                     ("concept_calibration", CONCEPT_CALIBRATION)):
        set_meta(conn, key, json.dumps(cal))


def model_release():
    #the weights EMBED_MODEL means: the github release ingest/Dockerfile fetches and the
    #model service is built from. its sha256 is what identifies the model, since
    #a retrain released under the same repo keeps the name.
    #
    #refused before anything is written when the weights this run would embed
    #with are not that release, or the run records one model under another's sha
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
    #vectors from two models cannot be compared, so a database embedded by any
    #other one, by name or by weights, needs every line redone this run.
    #
    #a database embedded before meta.embed_sha256 existed has the name and no
    #sha. /admin's parity check vouches that its vectors are the release's
    #(worst cosine 0.99999994 against d06f255a), so the sha is recorded rather
    #than every line redone, and a probe stamped under the same name gets it too,
    #or its chips would go dark on nothing but a missing row.
    #
    #the maps go out now only when the model stays, so even a nothing-changed run
    #refits them. on a swap they wait for record_run: published here, the old
    #model's cosines read through the new map for the whole reseed (86 minutes on
    #the first seed), and for good if the recall check refuses the swap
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
    #what tomorrow's gate reads and what the next model swap compares against,
    #plus a swap's maps. no commit: main's commit is the one swap_in's new vectors
    #go live in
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
    #before schema.sql below, this run's first write. a rebuild holding the lock
    #parks the step here rather than half way through it
    if not locks.claim(conn):
        print("something else holds the ingest lock, waiting for it...")
        locks.hold(conn)

    #schema.sql is all IF NOT EXISTS, so this is free after the first run
    schema_path = os.path.join(os.path.dirname(__file__), "..", "common", "schema.sql")
    with open(schema_path, encoding="utf-8") as f:
        conn.execute(f.read())
    conn.commit()
    register_vector(conn)

    #converting the column is rebuild_lines.py's job, out of line with the site
    #up, so schema.sql applies either side of it and says nothing. this is the
    #only place a rebuild still owed gets said out loud
    live = conn.execute("""SELECT format_type(atttypid, atttypmod) FROM pg_attribute
                           WHERE attrelid = 'lines'::regclass AND attname = 'embedding'""").fetchone()
    if live and live[0] != EMBED_TYPE:
        print("lines.embedding is " + live[0] + " and schema.sql declares " + EMBED_TYPE +
              ", so python -m ingest.rebuild_lines has not been run yet")

    model_changed = swapping_models(conn, release["sha256"])
    if model_changed:
        print("embedding model changed, this run rebuilds every vector (the slow full reseed)")
        #the new vectors go through lines_new, so both names have to be free.
        #asked here rather than after the encode it would have wasted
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
        #oracle_cards is one entry per card, default_cards is every printing and
        #is what the price scan needs
        if item["type"] == "oracle_cards":
            bulk = item
        if item["type"] == "default_cards":
            prices_bulk = item
    updated_at = bulk["updated_at"]

    #the gate that makes rerunning the job free: this exact bulk file was
    #already processed. a model change rebuilds either way
    row = conn.execute("SELECT value FROM meta WHERE key = 'scryfall_updated_at'").fetchone()
    if not model_changed and row and row[0] == updated_at:
        #the bulk file can be old news while the scores are not: a recompute that
        #died halfway leaves lines with no score, and those still need finishing
        if conn.execute("SELECT 1 FROM lines WHERE nn_sim IS NULL AND NOT whole LIMIT 1").fetchone():
            recompute_uniqueness(conn)
        else:
            print("already processed the bulk file from " + updated_at + ", nothing to do")
        conn.close()
        return

    download_bulk(bulk, DOWNLOAD_FILE)
    print("loading cards...")
    #filtered while reading rather than after, so the two thirds of scryfall's
    #list keep_card throws out are never in memory at once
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

    #oracle_id -> hash of the text embedded last time
    have = {}
    for oracle_id, text_hash in conn.execute("SELECT oracle_id, text_hash FROM cards"):
        have[str(oracle_id)] = text_hash

    #kept separately because the model check below empties the hash map, and the
    #stale scan still needs the ids
    held = set(have)

    if model_changed:
        #every card counts as new and reembeds. only the HASHES go: the old
        #vectors stay put so the site keeps searching while the new ones compute,
        #and a swap run still removes the cards scryfall dropped
        have = {}

    new_cards = []
    changed_cards = []
    unchanged = 0
    card_rows = []  #every kept card, for the upsert below
    for c in cards:
        h = card_hash(c)
        #the scan's cheapest, falling back to the oracle file's own price.
        #strings, floats or None, postgres takes any of them into numeric
        prices = c.get("prices", {})
        low = cheapest.get(c["oracle_id"], [None, None])
        usd = low[0] if low[0] is not None else prices.get("usd")
        eur = low[1] if low[1] is not None else prices.get("eur")
        #same fallback, and the oracle file's date could be a reprint's
        rel = debut.get(c["oracle_id"]) or c.get("released_at")
        card_rows.append((c["oracle_id"], c["name"], get_mana_cost(c), c.get("type_line", ""),
                          get_text(c), get_image(c), c.get("scryfall_uri", ""), h,
                          "".join(c.get("color_identity", [])), usd, eur,
                          c.get("cmc", 0), c.get("game_changer", False),
                          #"or {}" for the same reason keep_card uses it: the key
                          #arrives holding null as well as absent, and keep_card
                          #only reads legalities on the digital branch, so a paper
                          #card carrying null reaches this line untouched
                          (c.get("legalities") or {}).get("commander") == "legal",
                          c.get("layout", "normal"), get_back_image(c), c.get("edhrec_rank"), rel,
                          #the printed power it reads is not stored anywhere, so
                          #this is the one chance to ask
                          can_command(c)))
        old = have.get(c["oracle_id"])
        if old is None:
            new_cards.append((c, h))
        elif old != h:
            changed_cards.append((c, h))
        else:
            unchanged += 1

    #scryfall dropped them or the filters got stricter. they have to go or they
    #sit in search results forever
    kept_ids = set()
    for c in cards:
        kept_ids.add(c["oracle_id"])
    stale = []
    for oid in held:
        if oid not in kept_ids:
            stale.append(oid)
    print(str(len(new_cards)) + " new, " + str(len(changed_cards)) + " changed, "
          + str(unchanged) + " unchanged, " + str(len(stale)) + " to remove")

    #every card row is offered every run, not just the new and changed ones:
    #prices move daily and wizards edits the game changer list, so waiting on a
    #text change would leave those stale forever.
    #
    #the WHERE on the conflict clause skips rows where nothing differs. without
    #it every run rewrites all ~31k rows to store the same values, a day of dead
    #tuples and wal for autovacuum to mop up, and updated_at stops meaning "last
    #actually changed". the slow embedding below still waits on a text change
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
                --the sitemap's lastmod, off the STORED hash rather than the
                --python comparison above: a model swap empties `have` so every
                --card counts as changed there, and this would stamp all ~31k
                --with one date, which is the invented lastmod google discounts a
                --whole file for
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
        #one big batch, so the model runs once rather than once per card
        texts = []
        faces = []
        wholes = []
        owners = []  #texts[i] belongs to work[owners[i]]
        for i, (c, h) in enumerate(work):
            card_lines = split_lines(c)
            for line, face in card_lines:
                texts.append(line)
                faces.append(face)
                wholes.append(False)
                owners.append(i)
            #one whole-card row for the line-merging blind spot. single-line
            #cards would only duplicate their line
            if len(card_lines) > 1:
                texts.append("\n".join(line for line, face in card_lines))
                faces.append(0)
                wholes.append(True)
                owners.append(i)

        #down here so nothing-changed runs never pay the torch import, which
        #takes longer than the entire rest of the script.
        #
        #a folder of weights if EMBED_MODEL_DIR names one, the hugging face repo if
        #it does not, in which case this downloads ~1.2gb the very first time. the
        #model service reads the same variable, so the folder has one name.
        #model_release checked the folder's stamp, and the revision pins the repo
        #to the same release, or its newest commit would embed under this sha
        folder = os.environ.get("EMBED_MODEL_DIR")
        print("loading the model from " + (folder or EMBED_MODEL + " at " + release["hf_revision"][:7]) + "...")
        from sentence_transformers import SentenceTransformer
        model = (SentenceTransformer(folder) if folder
                 else SentenceTransformer(EMBED_MODEL, revision=release["hf_revision"]))
        print("embedding " + str(len(texts)) + " lines, this is the slow part...")
        embs = model.encode(texts, batch_size=64, show_progress_bar=True,
                            normalize_embeddings=True, prompt=EMBED_PROMPT)

        #one transaction, one commit at the end, so a crash halfway leaves the
        #database exactly as it was
        with conn.cursor() as cur:
            if model_changed:
                #every row goes into lines_new while the site keeps searching
                #lines, and swap_in below puts it live once its index passes the
                #recall check. the old way, TRUNCATE lines and COPY back, grew the
                #index one row at a time under a lock every search waits on: in
                #the lab at m=64 that was 17 minutes, and two builds left 39 and
                #42 texts missing their best match where building it after the
                #fill left none.
                #
                #this branch is for a model already CHOSEN. trying one out goes
                #through backfill_embeddings.py, which fills embedding_v2 with
                #nothing reading it and no lock anybody waits on
                rebuild_lines.create(conn)
            #changed cards get their old lines thrown out and rebuilt fresh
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
            #COPY rather than executemany: a full reseed is 61k rows carrying a
            #1.5kb vector each.
            #
            #TEXT format, not binary. binary wants a real uuid object per row and
            #scryfall hands us strings, so it would mean converting 61k ids to
            #buy back less than the conversion costs. the halfvec column rounds
            #the printed floats exactly as it would binary ones
            with cur.copy("COPY " + table + " (oracle_id, line_text, embedding, face, whole) FROM STDIN") as copy:
                for r in rows:
                    copy.write_row(r)

        if model_changed and not build_aside(conn):
            conn.rollback()
            print("refused, nothing changed: lines_new failed the recall check, so the old model's lines stay live")
            conn.close()
            sys.exit(1)

    #deleting a card cascades to its lines, so this cleans up everything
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
        #nothing to roll back to: the old table holds the old model's vectors and
        #meta now names the new one. undoing a swap is reverting EMBED_MODEL and
        #embed/model_release.json
        rebuild_lines.validate(conn)
        conn.execute("DROP TABLE lines_old")
        conn.commit()

    #AFTER the commit above on purpose: derived data, so dying halfway leaves the
    #database consistent and the NULL check at the gate finishes it next run
    if work or stale or conn.execute("SELECT 1 FROM lines WHERE nn_sim IS NULL AND NOT whole LIMIT 1").fetchone():
        recompute_uniqueness(conn)

    conn.close()
    print("done! " + str(len(new_cards)) + " added, " + str(len(changed_cards)) + " updated, " + str(len(stale)) + " removed")


if __name__ == "__main__":
    main()
