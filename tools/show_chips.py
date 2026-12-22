#the probe was trained on these cards, so the overlap printed is too good. this is for spotting odd lists

import os
import sys
import argparse

#a redirected stdout cannot print an accent on windows
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
#web/ first, because its modules import each other by bare name
sys.path.insert(0, os.path.join(ROOT, "web"))
sys.path.insert(0, ROOT)


def cards_to_show(conn, how_many, name):
    if name:
        return conn.execute("""
            SELECT oracle_id, name, type_line FROM cards
            WHERE name ILIKE %s ORDER BY name LIMIT %s
        """, ("%" + name + "%", how_many)).fetchall()
    return conn.execute("""
        SELECT c.oracle_id, c.name, c.type_line FROM cards c
        WHERE c.legal_commander
          AND EXISTS (SELECT 1 FROM lines l WHERE l.oracle_id = c.oracle_id AND NOT l.whole)
        ORDER BY random() LIMIT %s
    """, (how_many,)).fetchall()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cards", type=int, default=20, help="how many cards to show")
    ap.add_argument("--name", default="", help="show cards matching this name instead of random ones")
    ap.add_argument("--seed", type=float, default=None, help="fix the random sample")
    ap.add_argument("--quiet", action="store_true",
                    help="the counts only, for a sample too big to read")
    args = ap.parse_args()

    if not os.environ.get("DATABASE_URL"):
        print("set DATABASE_URL first (the postgres connection string)")
        sys.exit(1)

    #imported late, because web/db.py connects on import
    import autotags
    from db import pool
    from common.embedding import EMBED_COL
    from views.custom import line_neighbours, probe_stale, tag_chips

    overlaps, counts, leaked = [], [], 0
    #below CHIP_BAR a chip only fills the row up to two
    topped, mute, chips_seen, below_bar = 0, 0, 0, 0
    with pool.connection() as conn:
        #the page hides every chip when this is set
        why = probe_stale(conn)
        if why:
            print("no chips anywhere: " + why)
            return
        if args.seed is not None:
            conn.execute("SELECT setseed(%s)", (args.seed,))
        banned = {r["tag"] for r in conn.execute("SELECT tag FROM tag_probe WHERE banned")}
        rows = cards_to_show(conn, args.cards, args.name)
        if not rows:
            print("no cards matched")
            return

        for card in rows:
            lines = conn.execute("""
                SELECT line_text, """ + EMBED_COL + """ AS embedding FROM lines
                WHERE oracle_id = %s AND NOT whole ORDER BY id
            """, (card["oracle_id"],)).fetchall()
            vectors = [r["embedding"].to_numpy() for r in lines]
            around = line_neighbours(conn, vectors, card["oracle_id"])
            chips = tag_chips(conn, vectors, around)
            stored = {r["tag"] for r in conn.execute(
                "SELECT tag FROM card_tags WHERE oracle_id = %s", (card["oracle_id"],))}

            if not args.quiet:
                print("\n== " + card["name"] + "   " + (card["type_line"] or ""))
                for r in lines:
                    print("   | " + r["line_text"][:96])
            shown = ["%s %.2f%s" % (c["tag"], c["score"], "" if c["tag"] in stored else " *")
                     for c in chips]
            if not args.quiet:
                print("   chips:  " + (", ".join(shown) if shown else "(none)"))
                print("          (* is a chip the card does not already carry. under %.2f is "
                      "the top-up, not a choice)" % autotags.CHIP_BAR)
            chose = [c for c in chips if c["score"] >= autotags.CHIP_BAR]
            chips_seen += len(chips)
            below_bar += len(chips) - len(chose)
            topped += 1 if len(chose) < len(chips) else 0
            #showing nothing is not the floor's doing
            mute += 1 if chips and not chose else 0
            counts.append(len(chips))
            leaked += sum(1 for c in chips if c["tag"] in banned)
            if chips:
                overlaps.append(sum(1 for c in chips if c["tag"] in stored) / len(chips))

    counts.sort()
    overlaps.sort()
    print("\n---- over %d cards ----" % len(counts))
    print("chips per card: fewest %d, median %d, most %d" %
          (counts[0], counts[len(counts) // 2], counts[-1]))
    print("cards with fewer than 2: %d" % sum(1 for n in counts if n < 2))
    print("banned tags that got through: %d" % leaked)
    print("chips the top-up reached for: %d of %d" % (below_bar, chips_seen))
    print("cards the top-up spoke for at all: %d" % topped)
    print("cards where it was the ONLY voice: %d  (they would show nothing without it)" % mute)
    if overlaps:
        print("share of chips the card already carries: median %.2f (optimistic, see the top "
              "of this file)" % overlaps[len(overlaps) // 2])


if __name__ == "__main__":
    sys.exit(main())
