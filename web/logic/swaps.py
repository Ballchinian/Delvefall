from common.embedding import EMBED_COL
from common.percent import line_weight
from logic.calibration import concept_display, mech_display
from logic.cards import is_basic_land, sideways
from logic.concepts import LINE_TAGS, anchor_chips, anchor_vector
from logic.currency import CURRENCY_SIGNS, price_col, price_in, price_label
from logic.figures import (age_label, age_verdict, price_verdict, rank_label, rank_verdict,
                           salt_label, salt_verdict)
from logic.picked import build_lines


SWAP_DEFAULT = ("price", "asc")


def deck_swappable(conn, oracle_ids, currency):
    #matching happens on lines, so a card without any can never get a suggestion
    return [dict(r) for r in conn.execute("""
        SELECT DISTINCT c.oracle_id, c.name, c.type_line, c.mana_cost, c.cmc,
               c.image, c.image_back, c.layout, c.scryfall_uri, c.edhrec_rank,
               c.released_at, c.salt, c.price_usd, c.price_eur,
               """ + price_col(currency) + """ AS price
        FROM cards c
        WHERE c.oracle_id = ANY(%s::uuid[])
          AND EXISTS (SELECT 1 FROM lines l WHERE l.oracle_id = c.oracle_id
                      AND NOT l.whole AND l.""" + EMBED_COL + """ IS NOT NULL)
    """, ([str(o) for o in oracle_ids],)).fetchall()]


def deck_colors(conn, oracle_ids):
    #every colour in the deck, because a pasted list does not always say who the commander is
    row = conn.execute("""
        SELECT string_agg(DISTINCT letter, '') AS letters
        FROM cards c, regexp_split_to_table(c.color_identity, '') AS letter
        WHERE c.oracle_id = ANY(%s::uuid[])
    """, ([str(o) for o in oracle_ids],)).fetchone()
    return (row["letters"] or "") if row else ""


#the way the column moves: rank 1 is the most played, so "less played" is descending
SWAP_AXES = {
    ("price", "asc"):     {"goal": "cheaper",     "better": "lower"},
    ("price", "desc"):    {"goal": "pricier",     "better": "higher"},
    ("played", "asc"):    {"goal": "less played", "better": "higher"},
    ("played", "desc"):   {"goal": "more played", "better": "lower"},
    ("released", "asc"):  {"goal": "older",       "better": "lower"},
    ("released", "desc"): {"goal": "newer",       "better": "higher"},
    ("salt", "asc"):      {"goal": "less salty",  "better": "lower"},
    ("salt", "desc"):     {"goal": "saltier",     "better": "higher"},
}

SWAP_COLUMNS = {"price": None, "played": "edhrec_rank",
                "released": "released_at", "salt": "salt"}


def swap_column(field, currency):
    return price_col(currency) if field == "price" else "c." + SWAP_COLUMNS[field]


#75, not search's 70, because this proposes a card for a slot
SWAP_GATE = 75

SWAP_BLEND = 0.5

SWAP_QUEUE = 12

SWAP_DEEP = 48

SWAP_OFFER = 12

SWAP_OFFER_DEEP = 48

#rules text cannot see that a two mana rock and a six mana one fill different slots
SWAP_MV_BAND = 2

SWAP_MV_BAND_HIGH = 3

SWAP_MV_HIGH = 5

SWAP_MV_FLOOR = 5


def swap_mv_range(cmc):
    #min, so the floor only ever widens the range
    band = SWAP_MV_BAND if cmc <= SWAP_MV_HIGH else SWAP_MV_BAND_HIGH
    return min(cmc - band, SWAP_MV_FLOOR), cmc + band


SWAP_ANCHOR_FRAC = 0.9

#low on purpose: at 0.75 it removes every mana rock from Sol Ring's list
SWAP_PAIR_CUT = 0.2


def swap_queue(cards, field, direction):
    #a card with no value drops out, because unknown is not zero
    axis = SWAP_AXES[(field, direction)]
    key = "price" if field == "price" else SWAP_COLUMNS[field]
    rows = [c for c in cards if c.get(key) is not None]
    rows = [c for c in rows if not is_basic_land(c.get("type_line") or "")]
    rows.sort(key=lambda c: c[key], reverse=(axis["better"] == "lower"))
    return rows[:SWAP_DEEP]


def swap_card_json(c, currency, anchor=None):
    price = price_in(c, currency)
    salt = None if c["salt"] is None else float(c["salt"])
    out = {
        "oracle_id": str(c["oracle_id"]), "name": c["name"],
        "type_line": c["type_line"] or "", "mana_cost": c["mana_cost"] or "",
        "image": c["image"], "image_back": c["image_back"] or "",
        "scryfall_uri": c["scryfall_uri"],
        "sideways": sideways(c["layout"], c["type_line"]),
        "flip": c["layout"] == "flip",
        "price": price_label(c, currency),
        "rank": rank_label(c["edhrec_rank"]),
        "salt": salt_label(salt),
        "age": age_label(c["released_at"]),
    }
    if anchor is not None:
        out["price_vs"] = price_verdict(price, price_in(anchor, currency))
        out["rank_vs"] = rank_verdict(c["edhrec_rank"], anchor["edhrec_rank"])
        out["salt_vs"] = salt_verdict(salt, None if anchor["salt"] is None else float(anchor["salt"]))
        out["age_vs"] = age_verdict(c["released_at"], anchor["released_at"])
    return out


def swap_figure(card, field, currency="usd"):
    if field == "price":
        v = card.get("price")
        return None if v is None else CURRENCY_SIGNS[currency] + ("%.2f" % float(v))
    if field == "played":
        v = card.get("edhrec_rank")
        return None if v is None else "play rate " + rank_label(v)
    if field == "released":
        v = card.get("released_at")
        return None if v is None else age_label(v)
    v = card.get("salt")
    return None if v is None else "salt %.2f" % float(v)


def anchor_panel(conn, card, currency, picked=(), dropped=(), forced=(), mode="search"):
    card = dict(card)
    card["sideways"] = sideways(card.get("layout"), card.get("type_line"))
    card["flip"] = card.get("layout") == "flip"
    card["price"] = price_label(card, currency)
    card["rank"] = rank_label(card["edhrec_rank"])
    card["salt_text"] = salt_label(card["salt"])
    card["age"] = age_label(card["released_at"])
    card_lines, picked = build_lines(card, picked)
    chips = anchor_chips(conn, card["oracle_id"], dropped, picked, forced) if LINE_TAGS else []
    return {"card": card, "card_lines": card_lines, "picked_count": len(picked),
            "tag_chips": chips, "line_tags_on": LINE_TAGS, "mode": mode,
            "dropped_count": sum(1 for c in chips if c["state"] == "off"),
            "aside_count": sum(1 for c in chips if c["state"] == "aside")}


def swap_candidates(conn, card, deck_ids, colors, field, direction, currency="usd",
                    picked=(), dropped=(), forced=()):
    qlines = lines_to_match(conn, card, picked)
    here = card.get("price" if field == "price" else SWAP_COLUMNS[field])
    if not qlines or here is None:
        return [], 0, (None, None)
    where, params = swap_filter(card, deck_ids, colors)
    #a filter and not a sort, because cards like a salty card are salty too
    better = SWAP_AXES[(field, direction)]["better"]
    where += " AND " + swap_column(field, currency) + (" < %s" if better == "lower" else " > %s")
    params.append(here)

    pairs_by_card, cards = match_lines(conn, card, qlines, where, params, currency)
    blending, concept_raw, shared = compare_tags(conn, card, list(pairs_by_card), dropped, picked, forced)

    mv_lo, mv_hi = swap_mv_range(card["cmc"]) if card.get("cmc") is not None else (None, None)
    out = []
    offband = 0
    for oid, pairs in pairs_by_card.items():
        mech_pct = mech_display(pairs[0][1])
        concept_pct = concept_display(concept_raw.get(oid, 0.0)) if blending else 0
        pct = int(round((1 - SWAP_BLEND) * mech_pct + SWAP_BLEND * concept_pct)) if blending else mech_pct
        if pct < SWAP_GATE or pairs[0][0] < SWAP_PAIR_CUT:
            continue
        #filtered after scoring, so the page can say how many matches cost the wrong amount
        cmc = cards[oid]["cmc"]
        if mv_lo is not None and cmc is not None and not (mv_lo <= cmc <= mv_hi):
            offband += 1
            continue
        more = more_matches(pairs)
        row = swap_card_json(cards[oid], currency, anchor=card)
        row.update({"match": pct, "their_line": pairs[0][3], "our_line": pairs[0][2],
                    "blended": blending, "mech_pct": mech_pct, "concept_pct": concept_pct,
                    "concept_tags": ", ".join(shared.get(oid, [])[:3]),
                    "more_count": len(more), "more_text": "\n".join(more)})
        out.append(row)
    out.sort(key=lambda c: -c["match"])
    return out[:SWAP_OFFER_DEEP], offband, (mv_lo, mv_hi)


def lines_to_match(conn, card, picked):
    qlines = conn.execute("""
        SELECT l.line_text, l.""" + EMBED_COL + """ AS embedding, coalesce(s.count, 1) AS count
        FROM lines l LEFT JOIN line_stats s ON s.line_text = l.line_text
        WHERE l.oracle_id = %s AND NOT l.whole AND l.""" + EMBED_COL + """ IS NOT NULL
    """, (card["oracle_id"],)).fetchall()
    chosen = [ql for ql in qlines if ql["line_text"] in picked]
    if chosen or not qlines:
        return chosen
    #relative to the card's own rarest line: Sol Ring is one common line and an absolute bar leaves nothing
    top_w = max(line_weight(ql["count"]) for ql in qlines)
    return [ql for ql in qlines if line_weight(ql["count"]) >= SWAP_ANCHOR_FRAC * top_w]


def swap_filter(card, deck_ids, colors):
    where = " AND c.oracle_id <> ALL(%s::uuid[])"
    params = [[str(o) for o in deck_ids]]
    if colors is not None:
        where += " AND c.color_identity ~ %s"
        params.append("^[" + colors + "]*$")
    where += " AND c.legal_commander AND (c.type_line ILIKE %s) = %s"
    params += ["%Land%", "Land" in (card["type_line"] or "")]
    return where, params


def match_lines(conn, card, qlines, where, params, currency):
    pairs_by_card = {}
    cards = {}
    #the planner cannot see the cost of unpacking vectors and would pick a slow parallel scan
    conn.execute("SET LOCAL max_parallel_workers_per_gather = 0")
    for ql in qlines:
        rows = conn.execute("""
            SELECT l.oracle_id, l.line_text, 1 - (l.""" + EMBED_COL + """ <=> %s) AS sim,
                   coalesce(s.count, 1) AS their_count,
                   c.name, c.type_line, c.mana_cost, c.cmc, c.image, c.image_back,
                   c.layout, c.scryfall_uri, c.edhrec_rank, c.released_at, c.salt,
                   c.price_usd, c.price_eur,
                   """ + price_col(currency) + """ AS price
            FROM lines l JOIN cards c ON c.oracle_id = l.oracle_id
            LEFT JOIN line_stats s ON s.line_text = l.line_text
            WHERE l.oracle_id <> %s AND NOT l.whole
              AND l.""" + EMBED_COL + """ IS NOT NULL""" + where + """
            ORDER BY l.""" + EMBED_COL + """ <=> %s
            LIMIT 200
        """, [ql["embedding"], card["oracle_id"]] + params + [ql["embedding"]]).fetchall()
        weight = line_weight(ql["count"])
        for m in rows:
            pairs_by_card.setdefault(m["oracle_id"], []).append(
                (m["sim"] * weight * line_weight(m["their_count"]), m["sim"], ql["line_text"], m["line_text"]))
            cards.setdefault(m["oracle_id"], m)
    for pairs in pairs_by_card.values():
        pairs.sort(reverse=True)
    return pairs_by_card, cards


def compare_tags(conn, card, ids, dropped, picked, forced):
    if not ids:
        return False, {}, {}
    atags, aweights, anorm, avec = anchor_vector(conn, card["oracle_id"], dropped, picked, forced)
    #with no tags to compare, blending in a zero halves every score and nothing clears the gate
    if not atags or not anorm:
        return False, {}, {}
    concept_raw = {r["oracle_id"]: r["raw"] for r in conn.execute("""
        SELECT v.oracle_id, 1 - (v.vec <=> %s::sparsevec) AS raw
        FROM card_tag_vecs v
        WHERE v.oracle_id = ANY(%s::uuid[])
    """, (avec, ids)).fetchall()}
    shared = {}
    for r in conn.execute("""
        SELECT ct.oracle_id, ct.tag FROM card_tags ct
        JOIN unnest(%s::text[], %s::real[]) AS a(tag, weight) ON a.tag = ct.tag
        WHERE ct.oracle_id = ANY(%s::uuid[])
        ORDER BY a.weight * ct.weight DESC
    """, (atags, aweights, ids)).fetchall():
        shared.setdefault(r["oracle_id"], []).append(r["tag"])
    return True, concept_raw, shared


#each line of either card counts once, so a repeat of the best pair is not another match
def more_matches(pairs):
    used_ours = {pairs[0][2]}
    used_theirs = {pairs[0][3]}
    more = []
    for _, sim, ours, theirs in pairs[1:]:
        if ours in used_ours or theirs in used_theirs:
            continue
        used_ours.add(ours)
        used_theirs.add(theirs)
        more.append('"' + theirs + '" (' + str(mech_display(sim)) + '%) matches "' + ours + '"')
    return more
