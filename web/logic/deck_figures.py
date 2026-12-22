import time

from db import pool
from logic.cards import SALT_BASIC_SQL, SALT_SKIP_BASICS, sideways
from logic.currency import price_col, price_label
from logic.deck_standing import deck_standing
from logic.figures import age_label, rank_label
from logic.precon_board import PRECON_TOP_FRAC
from logic.precon_metrics import PRECON_METRICS, figure_units
from logic.sorting import focus_class
from logic.swaps import SWAP_AXES

#how many cards ANY list on this site reveals at a time: the standing panels,
#the deck grid on /deck/view and on a precon page. one number, so a fix to one
#batching control is a fix to all of them.
#
#16 rather than 12: four rows of four on the results grid's own column count
DECK_SECTION = 16

#48 is about half a commander deck, which is where these lists stop meaning
#anything: originality scores only the top half, salt and age drop basic lands,
#play rate drops all lands, so by this depth the rows are the cards every deck
#shares. fetched WITH the page and revealed by the button, because /deck/read is
#a POST result with no url to ask again at
DECK_EVIDENCE_MAX = 48

#every predicate here is a TRANSCRIPTION of the matching CTE in PRECON_SQL and
#has to stay one: a card the ranking did not count must never turn up in the
#evidence for it.
#__PRICE__ is filled at query time from the day's rates, same as the board
DECK_EVIDENCE = {
    "original": {"where": "c.uniqueness IS NOT NULL AND c.type_line NOT LIKE '%%Land%%'",
                 "order": "c.uniqueness DESC", "value": "c.uniqueness", "decimals": 2},
    "salt": {"where": "c.salt IS NOT NULL" + (" AND NOT " + SALT_BASIC_SQL if SALT_SKIP_BASICS else ""),
             "order": "c.salt DESC", "value": "c.salt", "decimals": 2},
    #the ONE place the evidence deliberately does not match the ranking. the
    #price TOTAL counts basic lands, a deck's cost including the lands you must
    #own; the price LIST does not, because it reads from both ends and the cheap
    #end of a commander deck is thirty Islands.
    #an omission, NEVER an addition: every card listed is one the total counted,
    #which is the safe direction to break the rule in
    "price": {"where": "__PRICE__ IS NOT NULL" + (" AND NOT " + SALT_BASIC_SQL if SALT_SKIP_BASICS else ""),
              "order": "__PRICE__ DESC", "value": "__PRICE__", "decimals": 2},
    "played": {"where": "c.edhrec_rank IS NOT NULL AND c.type_line NOT LIKE '%%Land%%'",
               "order": "c.edhrec_rank", "value": "c.edhrec_rank", "decimals": 0},
    "age": {"where": "c.released_at IS NOT NULL" + (" AND NOT " + SALT_BASIC_SQL if SALT_SKIP_BASICS else ""),
            "order": "c.released_at", "value": "extract(epoch FROM (now() - c.released_at)) / 31557600.0",
            "decimals": 1},
}


def metric_cards(conn, oracle_ids, key, currency, limit=DECK_EVIDENCE_MAX):
    #asks for the pictures either way, rather than a second query when someone
    #expands the list.
    #
    #BOTH ENDS in ONE list, ordered from the top: rendering a second list for the
    #flipped reading doubled a page already at 388kb, and the flipped reading is
    #the same cards backwards. hence the cap applied per END rather than to the
    #query, and a deck small enough for the slices to overlap keeping everything
    ev = DECK_EVIDENCE[key]
    price = price_col(currency)
    #uniqueness comes back for EVERY panel, not just originality: it is the badge
    #beside the name wherever a card is drawn, and it holds still while the panels
    #change underneath it
    sql = """
        SELECT c.oracle_id, c.name, c.type_line, c.mana_cost, c.layout,
               c.image, c.image_back, c.scryfall_uri, c.edhrec_rank, c.salt,
               c.price_usd, c.price_eur, c.released_at, c.uniqueness,
               (""" + ev["value"].replace("__PRICE__", price) + """) AS value
        FROM cards c
        WHERE c.oracle_id = ANY(%s::uuid[]) AND (""" + ev["where"].replace("__PRICE__", price) + """)
        ORDER BY """ + ev["order"].replace("__PRICE__", price) + """, c.name
    """
    try:
        #NO limit on the query: both ends are wanted and the database can only cut
        #one off. asking for twice the cap instead reads the bottom end out of the
        #MIDDLE of the list, so a pile with more than 96 qualifying cards offers
        #rows 49 to 96 as its mildest and cheapest, which they are not
        rows = conn.execute(sql, ([str(o) for o in oracle_ids],)).fetchall()
    except Exception:
        return []
    #the two ends, deduped by keeping the middle out. on a commander deck the
    #slices usually overlap and this is the whole list, which is the cheap case
    #and the useful one
    if len(rows) > limit * 2:
        rows = list(rows[:limit]) + list(rows[-limit:])
    prefix, suffix = figure_units(key, currency)
    out = []
    for r in rows:
        c = dict(r)
        c["sideways"] = sideways(c["layout"], c["type_line"])
        c["flip"] = c["layout"] == "flip"
        c["price_label"] = price_label(c, currency)
        c["rank_label"] = rank_label(c["edhrec_rank"])
        c["salt_label"] = "%.2f" % c["salt"] if c["salt"] is not None else ""
        c["age_label"] = age_label(c["released_at"])
        #two decimals, the same as the ordered list this grid sits under and the
        #same as the originality panel's own card figures. NOT the three the
        #deck's overall figure carries: that one is separating 166 precons from
        #each other, where a card is just saying roughly how unusual it is
        c["badge"] = ("%.2f" % c["uniqueness"]) if c["uniqueness"] is not None else ""
        value = float(c["value"]) if c["value"] is not None else 0.0
        #the card's own reading of the number the panel is about, printed the
        #same way the deck's figure above it is, so the two are obviously the
        #same measurement at two scales
        c["figure"] = prefix + ("%.*f" % (ev["decimals"], value)) + suffix
        out.append(c)
    return out


_deck_ids_cache = {}


def precon_deck(slug):
    #which cards a precon holds AND how many of each, cached for an hour like
    #everything else about the board: it only moves when the ingest reruns, and
    #five metric queries per page view should not each ask the same question
    hit = _deck_ids_cache.get(slug)
    if hit and time.time() - hit["at"] < 3600:
        return hit
    try:
        with pool.connection() as conn:
            rows = conn.execute("SELECT oracle_id, count FROM deck_cards WHERE deck_slug = %s",
                                (slug,)).fetchall()
    except Exception:
        return hit or {"at": 0, "ids": [], "counts": {}}
    hit = {"at": time.time(), "ids": [r["oracle_id"] for r in rows],
           "counts": {str(r["oracle_id"]): r["count"] for r in rows}}
    _deck_ids_cache[slug] = hit
    return hit


def precon_ids(slug):
    #the lens reads a deck as a set of ideas, so the copies never reach it
    return precon_deck(slug)["ids"]


def deck_uniqueness(oracle_ids):
    #every nonland card in the pile with its originality score, which is the
    #one figure the pasted path has to work out for itself: the other four come
    #back from deck_metrics as single numbers, and this one is an average over
    #a SLICE of the deck, so the slice has to be picked here.
    #
    #the predicate matches PRECON_SQL's scored CTE exactly, so one number is not
    #computed under two different rules. the lens query also requires a card to
    #have rules lines, which changes nothing (uniqueness is derived from lines,
    #so a card without any has none) and is still a second rule
    if not oracle_ids:
        return []
    try:
        with pool.connection() as conn:
            return [dict(r) for r in conn.execute("""
                SELECT oracle_id, name, type_line, uniqueness AS global_u
                FROM cards
                WHERE oracle_id = ANY(%s::uuid[])
                  AND uniqueness IS NOT NULL AND type_line NOT LIKE '%%Land%%'
                ORDER BY uniqueness DESC
            """, ([str(o) for o in oracle_ids],)).fetchall()]
    except Exception:
        return []


def originality_of(cards, frac=PRECON_TOP_FRAC):
    #the same number the leaderboard ranks on, so a pasted list and a precon are
    #measured identically. a fraction rather than a count matters more here,
    #a pasted list being any size at all.
    #an unscored card is SKIPPED, never counted as zero: the board's query drops
    #them the same way, and the two have to agree or a pasted list is ranked
    #against a population measured by a different rule
    vals = sorted((c["global_u"] for c in cards if c["global_u"] is not None), reverse=True)
    if not vals:
        return 0.0
    keep = max(1, round(len(vals) * frac))
    vals = vals[:keep]
    return sum(vals) / len(vals)


def deck_salt(oracle_ids):
    #counted per DISTINCT card, never per copy: nine Islands are not nine times
    #the annoyance of one, and it is the only way this agrees with the board
    if not oracle_ids:
        return 0.0
    basic = (" AND NOT " + SALT_BASIC_SQL) if SALT_SKIP_BASICS else ""
    try:
        with pool.connection() as conn:
            row = conn.execute("""
                SELECT sum(c.salt) AS total FROM cards c
                WHERE c.oracle_id = ANY(%s::uuid[]) AND c.salt IS NOT NULL""" + basic,
                               ([str(o) for o in oracle_ids],)).fetchone()
    except Exception:
        return 0.0
    return float(row["total"]) if row and row["total"] is not None else 0.0


def deck_panels(conn, oracle_ids, figures, board, cur, slug=None):
    #the SAME five panels whether the deck came out of the precon table or a
    #paste box: /precons/<slug> and /deck/read are one page about different decks.
    #
    #each panel carries BOTH readings and shows one, being one measurement with a
    #switch on it. the CARDS are not duplicated for the second: they are the same
    #cards backwards, and a second copy of five lists on a 388kb page is the
    #version that stops loading on a phone. the browser reverses them
    panels = []
    for m in PRECON_METRICS:
        figure = figures.get(m["key"])
        figure = None if figure is None else float(figure)
        readings = {}
        for d in ("desc", "asc"):
            #"better" is the COLUMN direction, so the flipped reading walks the
            #board the other way. it is the metric's own best for the top
            #reading and the opposite for the bottom one, which is the one xor
            #that keeps play rate from reading backwards
            best = m["best"] if d == "desc" else ("asc" if m["best"] == "desc" else "desc")
            stand = deck_standing(board, m["figure"], best, figure, slug=slug)
            if stand is None:
                break
            r = m[d]
            readings[d] = dict(stand, label=r["label"], reading=r["first"],
                               sort_key=r["key"], more=r["more"],
                               cards_label=r["cards"],
                               #the offer is the axis pointing AWAY from the end
                               #on screen. reading "saltiest" and being offered
                               #"saltier" is the tool agreeing with you rather
                               #than helping
                               swap=({"axis": r["swap"][0], "dir": r["swap"][1],
                                      "goal": SWAP_AXES[r["swap"]]["goal"]}
                                     if r["swap"] else None))
        if len(readings) != 2:
            continue
        prefix, suffix = figure_units(m["key"], cur)
        panels.append({"key": m["key"], "readings": readings,
                       #the metric's own name, for the "rank by" chips. NOT a
                       #reading's label: "Salt" is the measurement, "Saltiest"
                       #is one end of it and the row beside it picks that
                       "label": m["label"],
                       #which of the five figures this panel puts in ink. the
                       #cards below it carry all five either way, exactly as
                       #they do on a search: the panel changes which one the
                       #eye lands on and nothing else about the row
                       "focus": focus_class(m["key"]),
                       "figure": figure, "decimals": m["decimals"],
                       "means": m["means"], "settling": m["settling"],
                       "cards_label": m["cards"], "noun": m["noun"],
                       "prefix": prefix, "suffix": suffix,
                       "cards": metric_cards(conn, oracle_ids, m["key"], cur),
                       #the sum is the memorable fact and the mean is the one
                       #the ranking can honestly use, so age prints both and
                       #every other metric prints one
                       "total_years": figures.get("age_total") if m["key"] == "age" else None,
                       "age_cards": figures.get("age_cards") if m["key"] == "age" else None})
    return panels
