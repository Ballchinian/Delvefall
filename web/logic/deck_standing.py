from logic.cards import SALT_BASIC_SQL
from logic.currency import price_col


DECK_MIN_FOR_RANK = 20


DECK_WINDOW = 3


def deck_metrics(conn, oracle_ids, currency):
    #each condition must match its part of PRECON_SQL, or the two numbers are not comparable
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
    place, of = stand["place"], stand["of"]
    if place * 2 <= of:
        stand["band_end"] = "top"
        share = place / of
    else:
        stand["band_end"] = "bottom"
        share = (of - place + 1) / of
    #first of 167 is 0.6%, and "the top 0%" is not a place
    stand["band_pct"] = max(1, int(round(share * 100)))
    return stand


def deck_standing(board, key, best, figure, slug=None):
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
    #by position, because two decks can hold the same figure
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
        window.append({"place": i + 2, "name": r["name"], "slug": r["slug"],
                       "figure": float(r[key]), "you": False})
    return standing_band({"place": better + 1, "beaten": len(rows) - better,
                          "of": len(rows) + 1, "window": window})
