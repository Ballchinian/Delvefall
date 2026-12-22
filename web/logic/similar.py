from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from common.embedding import EMBED_COL
from common.percent import line_weight
from db import pool
from logic.calibration import concept_display, concept_raw_gate, mech_display
from logic.cards import CARD_FIELDS, sideways
from logic.concepts import BLEND, anchor_vector
from logic.currency import price_col, price_in, price_label
from logic.figures import (age_label, age_verdict, price_verdict, rank_label, rank_verdict,
                           salt_label, salt_verdict)
from logic.filters import filter_sql

#70 and not 80, because an average of two scores rarely reaches 80
TIER_CUT = 70

WEAK_BAND = 10


def band_of(score):
    return int(score // WEAK_BAND) * WEAK_BAND


BAND_WORDS = ("weaker matches", "weaker still", "weaker again")


def band_words(step):
    return BAND_WORDS[min(step, len(BAND_WORDS)) - 1]


def find_similar(oracle_id, picked, filters, min_pct, sort, offset=0, how_many=20, band=None,
                 currency="usd", dropped=(), forced=(), anchor_price=None, anchor_rank=None,
                 anchor_salt=None, anchor_released=None):
    with pool.connection() as conn:
        #during a trial of a new model, cards added since have no vector in that column
        qlines = conn.execute("""
            SELECT l.line_text, l.""" + EMBED_COL + """ AS embedding, coalesce(s.count, 1) AS count
            FROM lines l LEFT JOIN line_stats s ON s.line_text = l.line_text
            WHERE l.oracle_id = %s AND NOT l.whole AND l.""" + EMBED_COL + """ IS NOT NULL
        """, (oracle_id,)).fetchall()

    if picked:
        chosen = []
        for ql in qlines:
            if ql["line_text"] in picked:
                chosen.append(ql)
        if chosen:
            qlines = chosen

    #a connection of its own, returned before the scans borrow theirs, or the pool deadlocks
    with pool.connection() as conn:
        atags, aweights, _, avec = anchor_vector(conn, oracle_id, dropped, picked, forced)

    return similar_from_lines(qlines, (atags, aweights, avec), oracle_id, filters, min_pct, sort,
                              offset, how_many, band, currency, anchor_price, anchor_rank,
                              anchor_salt, anchor_released)


Scope = namedtuple("Scope", "where params price_col exclude_id")


def similar_from_lines(qlines, anchor, exclude_id, filters, min_pct, sort, offset=0, how_many=20,
                       band=None, currency="usd", anchor_price=None, anchor_rank=None,
                       anchor_salt=None, anchor_released=None):
    atags, aweights, avec = anchor
    where, params = filter_sql(filters)
    scope = Scope(where, params, price_col(currency), exclude_id)
    ranked, figures = match_lines(qlines, scope)

    with pool.connection() as conn:
        concept_raw = {}
        if atags:
            concept_raw = match_concepts(conn, avec, scope, min_pct, [oid for oid, _ in ranked], figures)
            matched = {oid for oid, _ in ranked}
            ranked += [(oid, []) for oid in concept_raw if oid not in matched]

        def score(entry):
            oid, pairs = entry
            mech = mech_display(pairs[0][1]) if pairs else 0
            if not atags:
                return mech
            return (1 - BLEND) * mech + BLEND * concept_display(concept_raw.get(oid, 0.0))

        if atags:
            ranked.sort(key=score, reverse=True)
        strong, bands = split_bands(ranked, score, min_pct)
        wanted = in_order(strong if band is None else bands.get(band, []), sort, figures, score)
        has_more = len(wanted) > offset + how_many
        next_band = None if has_more else band_below(bands, min_pct if band is None else band)

        page = wanted[offset:offset + how_many]
        ids = [oid for oid, _ in page]
        info = read_cards(conn, ids)
        chips = shared_tags(conn, atags, aweights, ids)

    anchor_figures = (anchor_price, anchor_rank, anchor_salt, anchor_released)
    #the ingest can delete a card between the ranking and this read
    results = [describe(info[oid], pairs, concept_raw.get(oid), bool(atags), chips.get(oid, []),
                        currency, anchor_figures)
               for oid, pairs in page if oid in info]
    return results, has_more, next_band


def nearest_to(ql, scope):
    #oracle_id <> NULL is NULL and drops every row, so with nothing to exclude the clause goes
    mine = "l.oracle_id <> %s AND " if scope.exclude_id is not None else ""
    mine_params = [scope.exclude_id] if scope.exclude_id is not None else []
    #one query per line, and no second sort key: either change pushes postgres off the index
    with pool.connection() as c:
        #the planner cannot see the cost of unpacking vectors and would pick a slow parallel scan
        c.execute("SET LOCAL max_parallel_workers_per_gather = 0")
        return c.execute("""
            SELECT l.oracle_id, l.line_text, l.face, 1 - (l.""" + EMBED_COL + """ <=> %s) AS sim, """ + scope.price_col + """ AS price, c.edhrec_rank, c.released_at, c.salt
            FROM lines l JOIN cards c ON c.oracle_id = l.oracle_id
            WHERE """ + mine + """NOT l.whole AND l.""" + EMBED_COL + """ IS NOT NULL""" + scope.where + """
            ORDER BY l.""" + EMBED_COL + """ <=> %s
            LIMIT 400
        """, [ql["embedding"]] + mine_params + scope.params + [ql["embedding"]]).fetchall()


def match_lines(qlines, scope):
    #this thread holds no connection while the workers wait for theirs, or the pool deadlocks
    if len(qlines) > 1:
        with ThreadPoolExecutor(max_workers=min(3, len(qlines))) as ex:
            per_line = list(ex.map(lambda ql: nearest_to(ql, scope), qlines))
    else:
        per_line = [nearest_to(ql, scope) for ql in qlines]

    pairs_by_card = {}
    figures = {}
    for ql, matches in zip(qlines, per_line):
        weight = line_weight(ql["count"])
        for m in matches:
            pairs_by_card.setdefault(m["oracle_id"], []).append(
                (m["sim"] * weight, m["sim"], ql["line_text"], m["line_text"], m["face"]))
            figures[m["oracle_id"]] = m
    ranked = [(oid, sorted(pairs, reverse=True)) for oid, pairs in pairs_by_card.items()]
    ranked.sort(key=lambda entry: entry[1][0][0], reverse=True)
    return ranked, figures


def match_concepts(conn, avec, scope, min_pct, matched_ids, figures):
    mine = "v.oracle_id <> %s" if scope.exclude_id is not None else "true"
    mine_params = [scope.exclude_id] if scope.exclude_id is not None else []
    #the distance is computed once, in the subquery, and the outer order settles ties between equal scores
    inner = " JOIN cards c ON c.oracle_id = v.oracle_id" if scope.where else ""
    rows = conn.execute("""
        SELECT s.oracle_id, """ + scope.price_col + """ AS price, c.edhrec_rank, c.released_at, c.salt,
               1 - s.dist AS raw
        FROM (
            SELECT v.oracle_id, v.vec <=> %s::sparsevec AS dist
            FROM card_tag_vecs v""" + inner + """
            WHERE """ + mine + scope.where + """
            ORDER BY 2, 1
            LIMIT 300
        ) s
        JOIN cards c ON c.oracle_id = s.oracle_id
        WHERE 1 - s.dist >= %s
        ORDER BY s.dist, s.oracle_id
    """, [avec] + mine_params + scope.params + [concept_raw_gate(min_pct)]).fetchall()
    raw = {}
    for r in rows:
        raw[r["oracle_id"]] = r["raw"]
        figures.setdefault(r["oracle_id"], r)

    ids = [oid for oid in matched_ids if oid not in raw]
    if ids:
        for r in conn.execute("""
            SELECT v.oracle_id, 1 - (v.vec <=> %s::sparsevec) AS raw
            FROM card_tag_vecs v
            WHERE v.oracle_id = ANY(%s)
        """, (avec, ids)).fetchall():
            raw[r["oracle_id"]] = r["raw"]
    return raw


def split_bands(ranked, score, min_pct):
    strong = []
    bands = {}
    for entry in ranked:
        pct = round(score(entry))
        if pct >= min_pct:
            strong.append(entry)
        else:
            bands.setdefault(band_of(pct), []).append(entry)
    return strong, bands


def band_below(bands, edge):
    ladder = sorted(bands, reverse=True)
    for step, lo in enumerate(ladder, 1):
        if lo < edge:
            return {"lo": lo, "count": len(bands[lo]), "words": band_words(step)}
    return None


#the figure, which end comes first, and how it turns into a number
ORDERS = {
    "cheap": ("price", 1, float),
    "pricey": ("price", -1, float),
    "new": ("released_at", -1, date.toordinal),
    "old": ("released_at", 1, date.toordinal),
    "salty": ("salt", -1, float),
    "mild": ("salt", 1, float),
}

UNRANKED = 10 ** 9


def in_order(entries, sort, figures, score):
    if sort in ("played", "obscure"):
        flip = 1 if sort == "played" else -1
        return sorted(entries, key=lambda e: (flip * (figures[e[0]]["edhrec_rank"] or UNRANKED), -score(e)))
    if sort not in ORDERS:
        return entries
    #a missing figure is unknown, not low, so those cards sink either way
    field, flip, number = ORDERS[sort]
    known = [e for e in entries if figures[e[0]][field] is not None]
    unknown = [e for e in entries if figures[e[0]][field] is None]
    known.sort(key=lambda e: (flip * number(figures[e[0]][field]), -score(e)))
    return known + unknown


def read_cards(conn, ids):
    if not ids:
        return {}
    rows = conn.execute("SELECT " + CARD_FIELDS + " FROM cards WHERE oracle_id = ANY(%s)", (ids,))
    return {row["oracle_id"]: row for row in rows}


def shared_tags(conn, atags, aweights, ids):
    chips = {}
    if atags and ids:
        for r in conn.execute("""
            SELECT ct.oracle_id, ct.tag FROM card_tags ct
            JOIN unnest(%s::text[], %s::real[]) AS a(tag, weight) ON a.tag = ct.tag
            WHERE ct.oracle_id = ANY(%s)
            ORDER BY a.weight * ct.weight DESC
        """, (atags, aweights, ids)).fetchall():
            chips.setdefault(r["oracle_id"], []).append(r["tag"])
    return chips


#each line of either card counts once, so a repeat of the best pair is not another match
def more_matches(pairs):
    used_ours = {pairs[0][2]}
    used_theirs = {pairs[0][3]}
    more = []
    for _, sim, ours, theirs, _ in pairs[1:]:
        if ours in used_ours or theirs in used_theirs:
            continue
        used_ours.add(ours)
        used_theirs.add(theirs)
        more.append('"' + theirs + '" (' + str(mech_display(sim)) + '%) matches your "' + ours + '"')
    return more


def describe(c, pairs, concept_raw, blended, chips, currency, anchor_figures):
    anchor_price, anchor_rank, anchor_salt, anchor_released = anchor_figures
    _, sim, our_line, their_line, their_face = pairs[0] if pairs else (0, None, "", "", 0)
    mech_pct = mech_display(sim) if pairs else 0
    concept_pct = concept_display(concept_raw) if concept_raw is not None else 0
    more = more_matches(pairs) if pairs else []
    #must match the ranking's condition, or the badge disagrees with the order
    percent = int(round((1 - BLEND) * mech_pct + BLEND * concept_pct)) if blended else mech_pct
    image = c["image"]
    image_back = c["image_back"] or ""
    matched_back = their_face == 1 and bool(image_back)
    if matched_back:
        image, image_back = image_back, image
    return {
        "oracle_id": str(c["oracle_id"]),
        "name": c["name"],
        "mana_cost": c["mana_cost"],
        "type_line": c["type_line"],
        "image": image,
        "image_back": image_back,
        "matched_back": matched_back,
        "sideways": sideways(c["layout"], c["type_line"]),
        "flip": c["layout"] == "flip",
        "scryfall_uri": c["scryfall_uri"],
        "percent": percent,
        "blended": blended,
        "mech_pct": mech_pct,
        "concept_only": not pairs,
        "concept_pct": concept_pct,
        "concept_tags": ", ".join(chips[:3]),
        "our_line": our_line,
        "their_line": their_line,
        "price": price_label(c, currency),
        "price_vs": price_verdict(price_in(c, currency), anchor_price),
        "rank": rank_label(c["edhrec_rank"]),
        "rank_vs": rank_verdict(c["edhrec_rank"], anchor_rank),
        "salt": salt_label(c["salt"]),
        "salt_vs": salt_verdict(c["salt"], anchor_salt),
        "age": age_label(c["released_at"]),
        "age_vs": age_verdict(c["released_at"], anchor_released),
        "more_count": len(more),
        "more_text": "\n".join(more),
    }
