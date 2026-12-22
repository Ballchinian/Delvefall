import os
import sys
import hashlib

import psycopg
from pgvector.psycopg import register_vector

from common import locks
from common.connection import KEEPALIVE
from common.cards import (keep_card, split_lines, get_text, get_image, get_back_image, read_bulk,
                          can_command, get_mana_cost)
from ingest.downloads import BULK_URL, cheapest_prices, download_bulk, get_with_retries
from ingest.embed_model import (EMBED_MODEL, EMBED_PROMPT, EMBED_TYPE, build_aside, model_release,
                                record_run, swap_in, swapping_models)
from ingest.line_scores import recompute_uniqueness, recount_line_stats

DOWNLOAD_FILE = "oracle-cards.jsonl.gz"


def card_hash(card):
    #over the cleaned lines, so a change to clean_line embeds exactly the cards it affects
    parts = [card["name"]]
    for line, face in split_lines(card):
        parts.append(str(face) + ":" + line)
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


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
