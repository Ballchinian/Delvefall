from logic.cards import SALT_BASIC_SQL
from logic.currency import price_col

#----- the paste box: someone else's decklist, read through the same lens -----

#below this many nonland cards the precon comparison is not offered. not about
#unequal counts, a fraction already handling that, but about NOISE: half of a
#six card list is three cards, and a three card mean says nothing
DECK_MIN_FOR_RANK = 20


#how many precons sit either side of the deck in each standing. enough to see
#what it landed between, short enough that five of these on one page is still
#a page. the whole board is one click away on /precons
DECK_WINDOW = 3


def deck_metrics(conn, oracle_ids, currency):
    #computed EXACTLY as PRECON_SQL computes them for a precon: a standing is a
    #comparison, and two numbers arrived at differently are not comparable. every
    #predicate below transcribes the matching CTE, and if one moves both must.
    #SALT_BASIC_SQL already carries its percent signs DOUBLED, every query using
    #it being parameterised, so it goes in untouched
    basic = SALT_BASIC_SQL
    ids = [str(o) for o in oracle_ids]
    row = conn.execute("""
        SELECT
          (SELECT sum(""" + price_col(currency) + """) FROM cards c
            WHERE c.oracle_id = ANY(%s::uuid[])) AS price,
          (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY c.edhrec_rank) FROM cards c
            WHERE c.oracle_id = ANY(%s::uuid[]) AND c.edhrec_rank IS NOT NULL
              AND c.type_line NOT LIKE '%%Land%%') AS play_median,
          (SELECT avg(extract(epoch FROM (now() - c.released_at)) / 31557600.0) FROM cards c
            WHERE c.oracle_id = ANY(%s::uuid[]) AND c.released_at IS NOT NULL
              AND NOT """ + basic + """) AS age_mean,
          (SELECT sum(extract(epoch FROM (now() - c.released_at)) / 31557600.0) FROM cards c
            WHERE c.oracle_id = ANY(%s::uuid[]) AND c.released_at IS NOT NULL
              AND NOT """ + basic + """) AS age_total,
          (SELECT count(*) FROM cards c
            WHERE c.oracle_id = ANY(%s::uuid[]) AND c.released_at IS NOT NULL
              AND NOT """ + basic + """) AS age_cards
    """, (ids, ids, ids, ids, ids)).fetchone()
    return dict(row) if row else {}


def standing_band(stand):
    #"saltier than 26 of the 167" reads as 26th to about half the people who see
    #it, which is the opposite of what it says. a percentage of the board fixes
    #that, and it is read FROM THE NEARER END: "top 84%" is a true and useless
    #way to say 141st of 167.
    #
    #the two readings of a panel each sort from their own end, so a deck that is
    #bottom 16% of the saltiest is top 16% of the mildest. the same fact twice,
    #and it agrees with itself either way round
    place, of = stand["place"], stand["of"]
    if place * 2 <= of:
        stand["band_end"] = "top"
        share = place / of
    else:
        stand["band_end"] = "bottom"
        share = (of - place + 1) / of
    #never 0%: first of 167 is 0.6% and "the top 0%" is not a place
    stand["band_pct"] = max(1, int(round(share * 100)))
    return stand


def deck_standing(board, key, best, figure, slug=None):
    #"better" is the metric's OWN direction, never bigger-is-better: on play rate
    #a smaller median is more played, and getting that backwards tells someone
    #their pile of staples is the most obscure deck in the format.
    #
    #a precon passes its SLUG and is already a row, so it is located rather than
    #inserted. a pasted deck is dropped in at the position its figure earns,
    #making the population one bigger. both come back in the same shape
    if figure is None:
        return None
    rows = [r for r in board if r.get(key) is not None]
    rows.sort(key=lambda r: (float(r[key]) if best == "asc" else -float(r[key]), r["name"]))

    if slug is not None:
        at = next((i for i, r in enumerate(rows) if r["slug"] == slug), None)
        if at is None:
            return None
        window = []
        for i in range(max(0, at - DECK_WINDOW), min(len(rows), at + DECK_WINDOW + 1)):
            r = rows[i]
            #source rides along for the ctrl-click, these being precon links
            #like the board's
            window.append({"place": i + 1, "name": r["name"], "slug": r["slug"],
                           "source": r.get("source"),
                           "figure": float(r[key]), "you": i == at})
        return standing_band({"place": at + 1, "beaten": len(rows) - at - 1,
                              "of": len(rows), "window": window})

    better = 0
    for r in rows:
        v = float(r[key])
        if (v < figure) if best == "asc" else (v > figure):
            better += 1
        else:
            break
    #places come off the slice INDICES, never a lookup by value: two decks can
    #hold the identical figure, and a lookup hands back the first for both
    window = []
    start = max(0, better - DECK_WINDOW)
    for i in range(start, better):
        r = rows[i]
        window.append({"place": i + 1, "name": r["name"], "slug": r["slug"],
                       "figure": float(r[key]), "you": False})
    window.append({"place": better + 1, "name": "Your deck", "slug": None,
                   "figure": figure, "you": True})
    for i in range(better, min(len(rows), better + DECK_WINDOW)):
        r = rows[i]
        #everything below the deck shifts down one, because the deck is now
        #sitting above them
        window.append({"place": i + 2, "name": r["name"], "slug": r["slug"],
                       "figure": float(r[key]), "you": False})
    #"of" counts the deck itself in, so the sentence reads 12th of 167 whether
    #the deck was already on the board or has just been dropped onto it
    return standing_band({"place": better + 1, "beaten": len(rows) - better,
                          "of": len(rows) + 1, "window": window})
