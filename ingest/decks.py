import os
import sys
import time

import psycopg
import requests

from common import locks
from common.connection import KEEPALIVE
from common.cards import HEADERS
from ingest.downloads import get_with_retries

DECKLIST_URL = "https://mtgjson.com/api/v5/DeckList.json"
DECK_URL = "https://mtgjson.com/api/v5/decks/%s.json"

#change this when a new column is filled, and the next run rebuilds once
DECK_FIELDS = "source source_ok"

#mtgjson's other types are not 100 card singleton decks
DECK_TYPE = "Commander Deck"

REQUEST_PAUSE = 0.1


#a 403 is the site's bot filter and not a dead link
DEAD_CODES = (404, 410)

#slower than the downloads, because the filter refuses fewer requests that way
SOURCE_PAUSE = 1.0


def dead_sources(urls):
    session = requests.Session()
    session.headers.update(HEADERS)
    dead = set()
    for url in sorted(urls):
        try:
            code = session.head(url, timeout=30, allow_redirects=True).status_code
        except Exception as e:
            print("  unreachable, keeping the link: " + url + " (" + str(e) + ")")
            continue
        if code in DEAD_CODES:
            dead.add(url)
            print("  " + str(code) + " " + url)
        time.sleep(SOURCE_PAUSE)
    return dead


def fetch_decks(entries):
    #the failures come back too, because the version is only recorded when every deck landed
    session = requests.Session()
    session.headers.update(HEADERS)
    out = {}
    missed = []
    for i, entry in enumerate(entries):
        slug = entry["fileName"]
        for attempt in range(3):
            try:
                r = session.get(DECK_URL % slug, timeout=60)
                r.raise_for_status()
                out[slug] = r.json()["data"]
                break
            except Exception as e:
                if attempt == 2:
                    print("  skipped " + slug + " (" + str(e) + ")")
                    missed.append(slug)
                else:
                    time.sleep(2 * (attempt + 1))
        if i and i % 50 == 0:
            print("  " + str(i) + "/" + str(len(entries)) + "...")
        time.sleep(REQUEST_PAUSE)
    return out, missed


def deck_cards(deck):
    leaders = {c.get("identifiers", {}).get("scryfallOracleId")
               for c in deck.get("commander", [])}
    seen = {}
    for card in deck.get("mainBoard", []) + deck.get("commander", []):
        oid = card.get("identifiers", {}).get("scryfallOracleId")
        if not oid:
            continue
        #a card can be in both boards, and the key allows one row
        if oid in seen:
            seen[oid]["count"] += card.get("count", 1)
        else:
            seen[oid] = {"count": card.get("count", 1), "commander": oid in leaders}
    return [(oid, v["count"], v["commander"]) for oid, v in seen.items()]


def drop_reprint_editions(decks):
    #a collector's edition is the same 100 cards, and the shorter name is the deck's
    keep = {}
    for slug in sorted(decks, key=lambda s: (len(decks[s]["name"]), s)):
        fingerprint = tuple(sorted(oid for oid, _, _ in decks[slug]["cards"]))
        if fingerprint in keep:
            continue
        keep[fingerprint] = slug
    return {slug: decks[slug] for slug in keep.values()}


def main():
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        print("set DATABASE_URL first (the postgres connection string)")
        sys.exit(1)

    conn = psycopg.connect(db_url, **KEEPALIVE)
    #the schema is the first write, so the lock comes before it
    if not locks.claim(conn):
        print("something else holds the ingest lock, waiting for it...")
        locks.hold(conn)
    schema_path = os.path.join(os.path.dirname(__file__), "..", "common", "schema.sql")
    with open(schema_path, encoding="utf-8") as f:
        conn.execute(f.read())
    conn.commit()

    print("asking mtgjson for the deck list...")
    listing = get_with_retries(DECKLIST_URL).json()
    version = listing["meta"]["version"]

    #an empty source is not the test, because one deck without a source would force a rebuild every night
    row = conn.execute("SELECT value FROM meta WHERE key = 'mtgjson_version'").fetchone()
    fields = conn.execute("SELECT value FROM meta WHERE key = 'mtgjson_deck_fields'").fetchone()
    if (row and row[0] == version
            and fields and fields[0] == DECK_FIELDS
            and conn.execute("SELECT 1 FROM deck_cards LIMIT 1").fetchone()):
        print("already processed mtgjson " + version + ", nothing to do")
        conn.close()
        return

    entries = [d for d in listing["data"] if d["type"] == DECK_TYPE]
    print("mtgjson " + version + " lists " + str(len(entries)) + " " + DECK_TYPE + "s, downloading...")
    raw, missed = fetch_decks(entries)

    decks = {}
    for slug, deck in raw.items():
        decks[slug] = {
            "name": deck["name"],
            "code": deck.get("code", ""),
            "date": deck.get("releaseDate"),
            "type": deck.get("type", DECK_TYPE),
            "source": deck.get("source") or "",
            "cards": deck_cards(deck),
        }
    before = len(decks)
    decks = drop_reprint_editions(decks)
    print("got " + str(before) + " decks, " + str(len(decks)) + " after dropping reprint editions")

    #before the transaction, because this takes a minute. a dead link stays dead, or a later 403 brings it back
    was_dead = {r[0].split("#")[0] for r in
                conn.execute("SELECT source FROM decks WHERE NOT source_ok AND source <> ''")}
    urls = {d["source"].split("#")[0] for d in decks.values() if d["source"]}
    print("checking " + str(len(urls - was_dead)) + " source urls ("
          + str(len(was_dead)) + " already known dead)...")
    dead = was_dead | dead_sources(urls - was_dead)
    print(str(len(dead)) + " of " + str(len(urls)) + " source urls lead nowhere")

    #the foreign key refuses cards the ingest left out
    known = {str(r[0]) for r in conn.execute("SELECT oracle_id FROM cards")}

    with conn.cursor() as cur:
        #the cascade clears deck_cards too
        cur.execute("TRUNCATE decks CASCADE")
        missing = 0
        card_rows = []
        for slug, d in decks.items():
            cur.execute("""INSERT INTO decks (slug, name, code, release_date, type, source, source_ok)
                           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                        (slug, d["name"], d["code"], d["date"], d["type"], d["source"],
                         d["source"].split("#")[0] not in dead))
            for oid, count, commander in d["cards"]:
                if oid not in known:
                    missing += 1
                    continue
                card_rows.append((slug, oid, count, commander))
        cur.executemany("""INSERT INTO deck_cards (deck_slug, oracle_id, count, is_commander)
                           VALUES (%s, %s, %s, %s)""", card_rows)
        rows = len(card_rows)
        #only when every deck landed, or a missing one waits for mtgjson's next version
        if missed:
            print("NOT recording the version: " + str(len(missed))
                  + " deck(s) did not download, so tomorrow will try them again")
        else:
            cur.execute("""INSERT INTO meta (key, value) VALUES ('mtgjson_version', %s)
                           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""", (version,))
        #with the rows, so a run that dies leaves neither
        cur.execute("""INSERT INTO meta (key, value) VALUES ('mtgjson_deck_fields', %s)
                       ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""", (DECK_FIELDS,))
    conn.commit()
    print("wrote " + str(len(decks)) + " decks and " + str(rows) + " deck cards")
    if missing:
        print("(" + str(missing) + " card slots had no matching card in our table)")
    conn.close()


if __name__ == "__main__":
    main()
