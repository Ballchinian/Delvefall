#both rules get the same live rows, so any difference is between the rules

import os
import sys
import argparse

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
#web/ first, because its modules import each other by bare name
sys.path.insert(0, os.path.join(ROOT, "web"))
sys.path.insert(0, os.path.join(ROOT, "training"))
sys.path.insert(0, ROOT)

#the exam numbers its lines and tags, so this dresses live rows as its data
class Standin:
    def __init__(self, tags):
        self.tags = list(tags)
        self.tag_of = {t: i for i, t in enumerate(self.tags)}
        self.card_lines = {}
        self.line_tags = {}
        self._near = {}

    def neighbours(self, line, how_many):
        idx, sim = self._near[line]
        return idx[:how_many], sim[:how_many]


def both_sides(conn, card, known):
    import numpy as np

    import autotags
    import autotag_rules
    from common.embedding import EMBED_COL
    from views.custom import line_neighbours, probe_rows

    #must be the column line_neighbours searches
    lines = conn.execute("""
        SELECT id, """ + EMBED_COL + """ AS embedding FROM lines
        WHERE oracle_id = %s AND NOT whole ORDER BY id
    """, (card,)).fetchall()
    if not lines:
        return None, None
    vectors = [r["embedding"].to_numpy() for r in lines]
    #kept out of its own neighbours, or the vote is its own tags
    around = line_neighbours(conn, vectors, card)

    ids = [r["id"] for rows in around for r in rows]
    carried = {}
    for r in conn.execute("SELECT line_id, tag FROM line_tags WHERE line_id = ANY(%s)", (ids,)):
        carried.setdefault(r["line_id"], []).append(r["tag"])

    probe = probe_rows(conn, vectors)

    banned = {t for t, is_banned in known if is_banned}

    share_in = [[(r["sim"], carried.get(r["id"], ())) for r in rows] for rows in around]
    mine = autotags.chips(autotags.blend(autotags.probe_scores(probe),
                                         autotags.share_scores(share_in)), banned=banned)

    every = sorted({t for t, _ in known} | {t for ts in carried.values() for t in ts})
    d = Standin(every)
    d.card_lines[0] = list(range(len(vectors)))
    for q, rows in enumerate(around):
        d._near[q] = (np.array([r["id"] for r in rows], dtype=np.int64),
                      np.array([r["sim"] for r in rows], dtype=np.float64))
    for line_id, tags in carried.items():
        d.line_tags[line_id] = {d.tag_of[t] for t in tags if t in d.tag_of}
    #these read a module cache, so it is filled by hand
    autotag_rules._probe["idx"] = {q: [d.tag_of[t] for t in scores] for q, scores in enumerate(probe)}
    autotag_rules._probe["p"] = {q: list(scores.values()) for q, scores in enumerate(probe)}
    autotag_rules._probe["ban"] = {d.tag_of[t] for t in banned if t in d.tag_of}
    theirs = {d.tags[t]: s for t, s in autotag_rules.rule_both(d, 0).items()}
    return mine, theirs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cards", type=int, default=50, help="how many cards to compare")
    ap.add_argument("--seed", type=float, default=None, help="fix the sample, -1 to 1")
    args = ap.parse_args()

    if not os.environ.get("DATABASE_URL"):
        print("set DATABASE_URL first (the postgres connection string)")
        sys.exit(1)

    from db import pool

    same, tied, differ = 0, [], []
    with pool.connection() as conn:
        known = [(r["tag"], r["banned"]) for r in
                 conn.execute("SELECT tag, banned FROM tag_probe")]
        if not known:
            print("tag_probe is empty: run tools/load_tag_probe.py first")
            sys.exit(1)

        if args.seed is not None:
            conn.execute("SELECT setseed(%s)", (args.seed,))
        cards = conn.execute("""
            SELECT c.oracle_id, c.name FROM cards c
            WHERE c.legal_commander
              AND EXISTS (SELECT 1 FROM lines l WHERE l.oracle_id = c.oracle_id AND NOT l.whole)
            ORDER BY random() LIMIT %s
        """, (args.cards,)).fetchall()

        for i, card in enumerate(cards):
            mine, theirs = both_sides(conn, card["oracle_id"], known)
            if mine is None:
                continue
            #the scores too, because a changed blend can leave this card's picks alone
            if set(mine) == set(theirs):
                if all(abs(mine[t] - theirs[t]) < 1e-12 for t in mine):
                    same += 1
                else:
                    worst = max(abs(mine[t] - theirs[t]) for t in mine)
                    differ.append((card["name"] + " (same chips, scores differ by %.2e)" % worst,
                                   [], []))
            elif sorted(round(s, 12) for s in mine.values()) == \
                    sorted(round(s, 12) for s in theirs.values()):
                #a tie at the cut is broken by number in the exam and by name on the site
                tied.append((card["name"], sorted(set(mine) ^ set(theirs))))
            else:
                differ.append((card["name"], sorted(set(theirs) - set(mine)),
                               sorted(set(mine) - set(theirs))))
            if (i + 1) % 10 == 0:
                print("  %d/%d" % (i + 1, len(cards)))

    print("\n---- over %d cards ----" % (same + len(tied) + len(differ)))
    print("identical:            %d" % same)
    print("tied at the cut:      %d" % len(tied))
    print("actually different:   %d" % len(differ))
    for name, swapped in tied:
        print("  tie  %s: %s" % (name, ", ".join(swapped)))
    for name, only_exam, only_site in differ:
        print("  DIFF %s" % name)
        print("       only the exam: " + (", ".join(only_exam) or "-"))
        print("       only the site: " + (", ".join(only_site) or "-"))
    if differ:
        print("\nFAILED: the port and the exam disagree about the rule.")
        sys.exit(1)
    print("\nthe port answers what the exam answers.")


if __name__ == "__main__":
    sys.exit(main())
