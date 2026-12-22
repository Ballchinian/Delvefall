import time

from db import pool
from logic.cards import AGE_YEARS_SQL, SALT_BASIC_SQL, SALT_SKIP_BASICS, sideways
from logic.currency import price_col, price_label
from logic.deck_standing import deck_standing
from logic.figures import age_label, rank_label
from logic.precon_board import PRECON_TOP_FRAC
from logic.precon_metrics import PRECON_METRICS, figure_units
from logic.sorting import focus_class
from logic.swaps import SWAP_AXES

DECK_SECTION = 16

DECK_EVIDENCE_MAX = 48

#each condition must match its part of PRECON_SQL, or a card the ranking skipped shows up as evidence
DECK_EVIDENCE = {
    "original": {"where": "c.uniqueness IS NOT NULL AND c.type_line NOT LIKE '%%Land%%'",
                 "order": "c.uniqueness DESC", "value": "c.uniqueness", "decimals": 2},
    "salt": {"where": "c.salt IS NOT NULL" + (" AND NOT " + SALT_BASIC_SQL if SALT_SKIP_BASICS else ""),
             "order": "c.salt DESC", "value": "c.salt", "decimals": 2},
    #basics count toward the total but would fill the whole cheap end of the list
    "price": {"where": "__PRICE__ IS NOT NULL" + (" AND NOT " + SALT_BASIC_SQL if SALT_SKIP_BASICS else ""),
              "order": "__PRICE__ DESC", "value": "__PRICE__", "decimals": 2},
    "played": {"where": "c.edhrec_rank IS NOT NULL AND c.type_line NOT LIKE '%%Land%%'",
               "order": "c.edhrec_rank", "value": "c.edhrec_rank", "decimals": 0},
    "age": {"where": "c.released_at IS NOT NULL" + (" AND NOT " + SALT_BASIC_SQL if SALT_SKIP_BASICS else ""),
            "order": "c.released_at", "value": AGE_YEARS_SQL},
}


def metric_cards(conn, oracle_ids, key, currency, limit=DECK_EVIDENCE_MAX):
    ev = DECK_EVIDENCE[key]
    price = price_col(currency)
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
        #no LIMIT, because both ends of the list are wanted
        rows = conn.execute(sql, ([str(o) for o in oracle_ids],)).fetchall()
    except Exception:
        return []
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
        c["badge"] = ("%.2f" % c["uniqueness"]) if c["uniqueness"] is not None else ""
        value = float(c["value"]) if c["value"] is not None else 0.0
        c["figure"] = (c["age_label"] if key == "age"
                       else prefix + ("%.*f" % (ev["decimals"], value)) + suffix)
        out.append(c)
    return out


_deck_ids_cache = {}


def precon_deck(slug):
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
    return precon_deck(slug)["ids"]


def deck_uniqueness(oracle_ids):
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
    #unscored cards are skipped, as PRECON_SQL does, never counted as zero
    vals = sorted((c["global_u"] for c in cards if c["global_u"] is not None), reverse=True)
    if not vals:
        return 0.0
    keep = max(1, round(len(vals) * frac))
    vals = vals[:keep]
    return sum(vals) / len(vals)


def deck_salt(oracle_ids):
    #per distinct card, as PRECON_SQL does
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
    panels = []
    for m in PRECON_METRICS:
        figure = figures.get(m["key"])
        figure = None if figure is None else float(figure)
        readings = {}
        for d in ("desc", "asc"):
            best = m["best"] if d == "desc" else ("asc" if m["best"] == "desc" else "desc")
            stand = deck_standing(board, m["figure"], best, figure, slug=slug)
            if stand is None:
                break
            r = m[d]
            readings[d] = dict(stand, label=r["label"], reading=r["first"],
                               sort_key=r["key"], more=r["more"],
                               cards_label=r["cards"],
                               swap=({"axis": r["swap"][0], "dir": r["swap"][1],
                                      "goal": SWAP_AXES[r["swap"]]["goal"]}
                                     if r["swap"] else None))
        if len(readings) != 2:
            continue
        prefix, suffix = figure_units(m["key"], cur)
        panels.append({"key": m["key"], "readings": readings,
                       "label": m["label"],
                       "focus": focus_class(m["key"]),
                       "figure": figure, "decimals": m["decimals"],
                       "means": m["means"], "settling": m["settling"],
                       "cards_label": m["cards"], "noun": m["noun"],
                       "prefix": prefix, "suffix": suffix,
                       "cards": metric_cards(conn, oracle_ids, m["key"], cur),
                       "total_years": figures.get("age_total") if m["key"] == "age" else None,
                       "age_cards": figures.get("age_cards") if m["key"] == "age" else None})
    return panels
