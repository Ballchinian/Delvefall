#run by hand against a local model service, because CI has no weights

import os
import sys
import time
import argparse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

#a healthy run measures 2.95e-07
UNIQUENESS_BAR = 1e-5
#a cosine on a rounding edge can move a badge by one
BADGE_DELTA = 1

#names are not compared, because tied cards come back in any order
def load_env(root):
    path = os.path.join(root, ".env")
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cards", type=int, default=50)
    ap.add_argument("--seed", type=int, default=None, help="fix the sample, to compare two runs")
    args = ap.parse_args()

    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    load_env(root)
    if not os.environ.get("DATABASE_URL"):
        print("set DATABASE_URL first")
        sys.exit(1)
    if not os.environ.get("EMBED_URL"):
        print("set EMBED_URL first, eg http://127.0.0.1:8081 with model_service/app.py running")
        sys.exit(1)

    #the visit counter would count a visit per card
    import visitors
    visitors.register = lambda app: None
    import app as web
    from db import pool
    from common.embedding import EMBED_COL
    from logic.filters import read_filters
    from logic.similar import TIER_CUT, similar_from_lines
    from views.custom import Rejected, custom_score, read_custom

    with web.app.test_request_context("/custom"):
        filters = read_filters()

    with pool.connection() as conn:
        if args.seed is not None:
            conn.execute("SELECT setseed(%s)", (args.seed / 2**31,))
        cards = conn.execute("""
            SELECT oracle_id, name, oracle_text, uniqueness
            FROM cards
            WHERE legal_commander AND layout = 'normal' AND uniqueness IS NOT NULL
              AND oracle_text IS NOT NULL AND oracle_text <> ''
            ORDER BY random() LIMIT %s""", (args.cards,)).fetchall()

    print("%d cards, scored as typed text with the card itself excluded\n" % len(cards))
    worst_gap = 0.0
    worst_badges = 0
    failures = []
    started = time.time()

    for c in cards:
        try:
            lines = [cl for _, cl in read_custom(c["oracle_text"], c["name"]) if cl]
        except Rejected as e:
            #a refused printed card means a limit is too low
            failures.append((c["name"], "the form refused a printed card: " + str(e)))
            continue

        typed = custom_score(lines, filters, "match", exclude_id=c["oracle_id"])

        gap = abs(typed["uniqueness"] - c["uniqueness"])
        worst_gap = max(worst_gap, gap)
        if gap > UNIQUENESS_BAR:
            failures.append((c["name"], "uniqueness %.9f against the stored %.9f, gap %.2e"
                             % (typed["uniqueness"], c["uniqueness"], gap)))

        #the same function over stored vectors, so any difference is the embedding
        with pool.connection() as conn:
            qlines = conn.execute("""
                SELECT l.line_text, l.""" + EMBED_COL + """ AS embedding,
                       coalesce(s.count, 1) AS count
                FROM lines l LEFT JOIN line_stats s ON s.line_text = l.line_text
                WHERE l.oracle_id = %s AND NOT l.whole
                  AND l.""" + EMBED_COL + """ IS NOT NULL
            """, (c["oracle_id"],)).fetchall()
        stored = similar_from_lines(qlines, ((), (), None), c["oracle_id"], filters,
                                    TIER_CUT, "match")
        want = [r["name"] for r in stored[0]]
        got = [r["name"] for r in typed["results"]]
        if len(want) != len(got):
            failures.append((c["name"], "%d results typed against %d stored" % (len(got), len(want))))
        else:
            deltas = [abs(a["percent"] - b["percent"])
                      for a, b in zip(typed["results"], stored[0])]
            worst = max(deltas) if deltas else 0
            worst_badges = max(worst_badges, worst)
            if worst > BADGE_DELTA:
                failures.append((c["name"], "a badge moved %d points, typed against stored" % worst))
        overlap = len(set(got) & set(want)) / len(want) if want else 1.0

        print("  %-34s gap %.2e  names %3.0f%%" % (c["name"][:34], gap, overlap * 100))

    #not "in its own list": 32 cards print the same line, a tie wider than 20 results
    print("\nthe same cards without excluding themselves:")
    for c in cards[:min(10, len(cards))]:
        try:
            lines = [cl for _, cl in read_custom(c["oracle_text"], c["name"]) if cl]
        except Rejected:
            continue
        mine = custom_score(lines, filters, "match")
        names = [r["name"] for r in mine["results"]]
        if mine["uniqueness"] > UNIQUENESS_BAR:
            failures.append((c["name"], "reads %.2e original against its own lines" % mine["uniqueness"]))
        if "0.0%" not in mine["words"]:
            failures.append((c["name"], "the sentence reads " + mine["words"]))
        if not mine["results"] or mine["results"][0]["percent"] != 100:
            top = mine["results"][0]["percent"] if mine["results"] else None
            failures.append((c["name"], "its best match reads %s, not 100" % top))
        print("  %-34s top %3s%%  %s" % (c["name"][:34],
                                         mine["results"][0]["percent"] if mine["results"] else "-",
                                         mine["words"]))

    print("\n%.0fs. worst uniqueness gap %.2e (bar %.0e), worst badge move %d points"
          % (time.time() - started, worst_gap, UNIQUENESS_BAR, worst_badges))
    if failures:
        print("\n%d FAILURES:" % len(failures))
        for name, why in failures:
            print("  %-36s %s" % (name[:36], why))
        print("\nrun tools/check_embed_parity.py to tell the weights apart from the cleaning.")
        sys.exit(1)
    print("every card agrees with what the ingest stored for it.")


if __name__ == "__main__":
    main()
