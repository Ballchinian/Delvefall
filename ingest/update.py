import os
import sys
import hashlib

from common.cards import (keep_card, split_lines, get_text, get_image, get_back_image, read_bulk,
                          can_command, get_colors, get_mana_cost)
from ingest import rebuild_lines
from ingest.downloads import BULK_URL, cheapest_prices, download_bulk, get_with_retries
from common.embedding import EMBED_TYPE
from ingest.embed_model import (EMBED_MODEL, EMBED_PROMPT, build_aside, model_release,
                                record_run, swap_in, swapping_models)
from ingest.line_scores import recompute_uniqueness, recount_line_stats
from ingest.start import open_database

DOWNLOAD_FILE = "oracle-cards.jsonl.gz"


def card_hash(card):
    #over the cleaned lines, so a change to clean_line embeds exactly the cards it affects
    parts = [card["name"]]
    for line, face in split_lines(card):
        parts.append(str(face) + ":" + line)
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def mention_owed_rebuild(conn):
    #schema.sql works with either type, so this is the only place an owed rebuild is mentioned
    live = conn.execute("""SELECT format_type(atttypid, atttypmod) FROM pg_attribute
                           WHERE attrelid = 'lines'::regclass AND attname = 'embedding'""").fetchone()
    if live and live[0] != EMBED_TYPE:
        print("lines.embedding is " + live[0] + " and schema.sql declares " + EMBED_TYPE +
              ", so python -m ingest.rebuild_lines has not been run yet")


def refuse(conn, reason):
    print("refused, nothing changed: " + reason)
    conn.close()
    sys.exit(1)


def make_room_for_new_model(conn):
    print("embedding model changed, this run rebuilds every vector (the slow full reseed)")
    try:
        rebuild_lines.clear(conn)
    except rebuild_lines.Refused as e:
        refuse(conn, str(e))


def find_bulk_files():
    print("asking scryfall where the bulk files live...")
    files = {item["type"]: item for item in get_with_retries(BULK_URL).json()["data"]}
    return files["oracle_cards"], files["default_cards"]


def already_processed(conn, updated_at):
    row = conn.execute("SELECT value FROM meta WHERE key = 'scryfall_updated_at'").fetchone()
    return bool(row) and row[0] == updated_at


def has_unscored_lines(conn):
    return conn.execute("SELECT 1 FROM lines WHERE nn_sim IS NULL AND NOT whole LIMIT 1").fetchone()


def read_cards(bulk):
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
    return cards


def card_row(c, text_hash, cheapest, debut):
    prices = c.get("prices", {})
    low = cheapest.get(c["oracle_id"], [None, None])
    usd = low[0] if low[0] is not None else prices.get("usd")
    eur = low[1] if low[1] is not None else prices.get("eur")
    #the oracle file's date can be a reprint's
    rel = debut.get(c["oracle_id"]) or c.get("released_at")
    return (c["oracle_id"], c["name"], get_mana_cost(c), c.get("type_line", ""),
            get_text(c), get_image(c), c.get("scryfall_uri", ""), text_hash,
            "".join(c.get("color_identity", [])), usd, eur,
            c.get("cmc", 0), c.get("game_changer", False),
            #or {}, because the key can hold null
            (c.get("legalities") or {}).get("commander") == "legal",
            c.get("layout", "normal"), get_back_image(c), c.get("edhrec_rank"), rel,
            #the printed power is not stored, so this is the only chance to ask
            can_command(c), get_colors(c))


def compare_with_stored(conn, cards, hashes, model_changed):
    stored = {str(oid): h for oid, h in conn.execute("SELECT oracle_id, text_hash FROM cards")}
    new_cards = []
    changed_cards = []
    unchanged = 0
    for c in cards:
        old = stored.get(c["oracle_id"])
        #a model swap embeds every card, while the old vectors still serve the site
        if model_changed or old is None:
            new_cards.append(c)
        elif old != hashes[c["oracle_id"]]:
            changed_cards.append(c)
        else:
            unchanged += 1
    stale = [oid for oid in stored if oid not in hashes]
    print(str(len(new_cards)) + " new, " + str(len(changed_cards)) + " changed, "
          + str(unchanged) + " unchanged, " + str(len(stale)) + " to remove")
    return new_cards, changed_cards, stale


def write_cards(conn, card_rows):
    #every card, because prices move daily. the WHERE skips rows where nothing changed
    print("writing " + str(len(card_rows)) + " card rows (keeps prices and filters fresh)...")
    with conn.cursor() as cur:
        cur.executemany("""
            INSERT INTO cards (oracle_id, name, mana_cost, type_line, oracle_text, image, scryfall_uri, text_hash,
                               color_identity, price_usd, price_eur, cmc, game_changer, legal_commander,
                               layout, image_back, edhrec_rank, released_at, can_command, colors, updated_at,
                               text_changed_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), now())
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
                colors = EXCLUDED.colors,
                updated_at = now()
            WHERE (cards.name, cards.mana_cost, cards.type_line, cards.oracle_text, cards.image,
                   cards.scryfall_uri, cards.text_hash, cards.color_identity, cards.price_usd,
                   cards.price_eur, cards.cmc, cards.game_changer, cards.legal_commander,
                   cards.layout, cards.image_back, cards.edhrec_rank, cards.released_at,
                   cards.can_command, cards.colors)
                  IS DISTINCT FROM
                  (EXCLUDED.name, EXCLUDED.mana_cost, EXCLUDED.type_line, EXCLUDED.oracle_text, EXCLUDED.image,
                   EXCLUDED.scryfall_uri, EXCLUDED.text_hash, EXCLUDED.color_identity, EXCLUDED.price_usd,
                   EXCLUDED.price_eur, EXCLUDED.cmc, EXCLUDED.game_changer, EXCLUDED.legal_commander,
                   EXCLUDED.layout, EXCLUDED.image_back, EXCLUDED.edhrec_rank, EXCLUDED.released_at,
                   EXCLUDED.can_command, EXCLUDED.colors)
        """, card_rows)


def lines_to_embed(cards):
    lines = []
    for c in cards:
        card_lines = split_lines(c)
        for line, face in card_lines:
            lines.append((c["oracle_id"], line, face, False))
        #a single line card would only repeat its line
        if len(card_lines) > 1:
            lines.append((c["oracle_id"], "\n".join(line for line, face in card_lines), 0, True))
    return lines


def embed(texts, release):
    #imported late, because most runs stop before this
    folder = os.environ.get("EMBED_MODEL_DIR")
    print("loading the model from " + (folder or EMBED_MODEL + " at " + release["hf_revision"][:7]) + "...")
    from sentence_transformers import SentenceTransformer
    model = (SentenceTransformer(folder) if folder
             else SentenceTransformer(EMBED_MODEL, revision=release["hf_revision"]))
    print("embedding " + str(len(texts)) + " lines, this is the slow part...")
    return model.encode(texts, batch_size=64, show_progress_bar=True,
                        normalize_embeddings=True, prompt=EMBED_PROMPT)


def write_lines(conn, table, lines, embs):
    print("writing " + str(len(lines)) + " lines...")
    with conn.cursor() as cur:
        #text format: binary wants uuid objects, and converting costs more than it saves
        with cur.copy("COPY " + table + " (oracle_id, line_text, embedding, face, whole) FROM STDIN") as copy:
            for (oracle_id, text, face, whole), emb in zip(lines, embs):
                copy.write_row((oracle_id, text, emb, face, whole))


def embed_cards(conn, new_cards, changed_cards, model_changed, release):
    lines = lines_to_embed(new_cards + changed_cards)
    embs = embed([text for _, text, _, _ in lines], release)
    if model_changed:
        #into lines_new while the site reads lines. an index grown row by row misses matches
        rebuild_lines.create(conn)
        write_lines(conn, "lines_new", lines, embs)
        if not build_aside(conn):
            conn.rollback()
            refuse(conn, "lines_new failed the recall check, so the old model's lines stay live")
        return
    if changed_cards:
        with conn.cursor() as cur:
            cur.executemany("DELETE FROM lines WHERE oracle_id = %s",
                            [(c["oracle_id"],) for c in changed_cards])
    write_lines(conn, "lines", lines, embs)


def remove_cards(conn, stale):
    print("removing " + str(len(stale)) + " cards that are gone or filtered out now...")
    #the lines go with the card
    with conn.cursor() as cur:
        cur.executemany("DELETE FROM cards WHERE oracle_id = %s", [(oid,) for oid in stale])


def finish_model_swap(conn):
    #undoing a swap is reverting EMBED_MODEL and model_service/model_release.json
    rebuild_lines.validate(conn)
    conn.execute("DROP TABLE lines_old")
    conn.commit()


def main():
    release = model_release()
    conn = open_database()
    mention_owed_rebuild(conn)

    model_changed = swapping_models(conn, release["sha256"])
    if model_changed:
        #asked before the embedding it would waste
        make_room_for_new_model(conn)

    bulk, prices_bulk = find_bulk_files()
    #a new model rebuilds even when the file has not changed
    if not model_changed and already_processed(conn, bulk["updated_at"]):
        #a run that died halfway leaves lines with no score
        if has_unscored_lines(conn):
            recompute_uniqueness(conn)
        else:
            print("already processed the bulk file from " + bulk["updated_at"] + ", nothing to do")
        conn.close()
        return

    cards = read_cards(bulk)
    cheapest, debut = cheapest_prices(prices_bulk)
    hashes = {c["oracle_id"]: card_hash(c) for c in cards}
    new_cards, changed_cards, stale = compare_with_stored(conn, cards, hashes, model_changed)
    lines_changed = bool(new_cards or changed_cards or stale)

    write_cards(conn, [card_row(c, hashes[c["oracle_id"]], cheapest, debut) for c in cards])
    if new_cards or changed_cards:
        embed_cards(conn, new_cards, changed_cards, model_changed, release)
    if stale:
        remove_cards(conn, stale)

    if model_changed:
        swap_in(conn)
    elif lines_changed:
        recount_line_stats(conn)
    record_run(conn, bulk["updated_at"], model_changed, release["sha256"])
    conn.commit()
    if model_changed:
        finish_model_swap(conn)

    #after the commit, because the next run finishes what a crash here leaves
    if lines_changed or has_unscored_lines(conn):
        recompute_uniqueness(conn)

    conn.close()
    print("done! " + str(len(new_cards)) + " added, " + str(len(changed_cards)) + " updated, " + str(len(stale)) + " removed")


if __name__ == "__main__":
    main()
