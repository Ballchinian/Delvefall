import os
import re
import sys
import json
import math

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import psycopg

from common.cards import clean_line
from ingest.embed_model import MECH_CALIBRATION as SEED_CALIBRATION

#80 and not the site's 70, because this is one score and not an average of two
GATE = 80

#works with -m or by path, and each puts a different folder on the path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import examfile

PAIRS_MD = examfile.path("exam_pairs")

#filled in main: the database's map wins, as in web/mirror.py
MECH_CALIBRATION = None

#a copy of web/mirror.py's, compared by tools/check_sync.py
def line_weight(count):
    if count <= 5:
        return 1.0
    return 1.0 / (1.0 + math.log10(count / 5.0))


def mech_display(raw):
    raw = max(0.0, min(1.0, raw))
    for (x0, y0), (x1, y1) in zip(MECH_CALIBRATION, MECH_CALIBRATION[1:]):
        if raw <= x1:
            return round(y0 + (y1 - y0) * (raw - x0) / (x1 - x0))
    return 100


def parse_reports(path=None):
    #path is ignored
    entries = []
    sections = examfile.read("exam_pairs")
    for section, key in (("Should match", "Match"), ("Should not match", "NOT")):
        for e in sections.get(section, []):
            anchor, lines = examfile.card_lines(e["fields"]["Anchor"])
            other = examfile.card_only(e["fields"][key])
            entries.append((section, anchor, lines[0] if lines else "", other))
    return entries


def find_card(conn, name):
    #reports name one face, the table stores both
    row = conn.execute("SELECT oracle_id, name FROM cards WHERE name = %s", (name,)).fetchone()
    if not row:
        row = conn.execute("SELECT oracle_id, name FROM cards WHERE name LIKE %s OR name LIKE %s",
                           (name + " // %", "% // " + name)).fetchone()
    if not row:
        sys.exit("card not in database: " + name)
    return row


def score_pair(conn, anchor_id, anchor_db_name, anchor_line, other_id):
    #picked by weight and scored by similarity, as the site does
    sql = """
        SELECT 1 - (a.embedding <=> b.embedding) AS sim,
               coalesce(s.count, 1) AS count,
               b.line_text
        FROM lines a
        JOIN lines b ON b.oracle_id = %s AND NOT b.whole
        LEFT JOIN line_stats s ON s.line_text = a.line_text
        WHERE a.oracle_id = %s AND NOT a.whole
    """
    picked = clean_line(anchor_line, anchor_db_name)
    rows = conn.execute(sql + " AND a.line_text = %s", (other_id, anchor_id, picked)).fetchall()
    pinned = True
    if not rows:
        #the line has changed since the report, so every line is tried
        pinned = False
        rows = conn.execute(sql, (other_id, anchor_id)).fetchall()
    best = None
    for sim, count, their_line in rows:
        weighted = line_weight(count) * sim
        if best is None or weighted > best[0]:
            best = (weighted, sim, their_line)
    if best is None:
        return None, None, pinned
    return best[1], best[2], pinned


def main():
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        print("set DATABASE_URL first (the postgres connection string)")
        sys.exit(1)
    conn = psycopg.connect(db_url)

    global MECH_CALIBRATION
    row = conn.execute("SELECT value FROM meta WHERE key = 'mech_calibration'").fetchone()
    if row:
        MECH_CALIBRATION = [(float(x), float(y)) for x, y in json.loads(row[0])]
    else:
        MECH_CALIBRATION = SEED_CALIBRATION
        print("(no mech_calibration in meta, judging on the seed map like the site does)")

    entries = parse_reports(PAIRS_MD)
    if not entries:
        sys.exit("no reports parsed out of " + PAIRS_MD)

    score = 0
    section_shown = None
    for section, a_name, a_line, o_name in entries:
        if section != section_shown:
            side = ">=" if section == "Should match" else "<"
            print(section + " (pass: displayed " + side + " " + str(GATE) + ")")
            section_shown = section
        a_id, a_db = find_card(conn, a_name)
        o_id, _ = find_card(conn, o_name)
        raw, their_line, pinned = score_pair(conn, a_id, a_db, a_line, o_id)
        if raw is None:
            print("  ???? %s vs %s: no scorable lines" % (a_name, o_name))
            continue
        shown = mech_display(raw)
        ok = shown >= GATE if section == "Should match" else shown < GATE
        score += ok
        note = "" if pinned else "  (anchor line not in db, scored all its lines)"
        print("  %s %s vs %s: raw %.3f -> %d%%  via \"%s\"%s"
              % ("PASS" if ok else "FAIL", a_name, o_name, raw, shown, their_line[:60], note))

    conn.close()
    print(str(score) + "/" + str(len(entries)))


if __name__ == "__main__":
    main()
