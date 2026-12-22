from concurrent.futures import ThreadPoolExecutor

from db import pool
from mirror import EMBED_COL, concept_display, concept_raw_gate, line_weight, mech_display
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


def similar_from_lines(qlines, anchor, exclude_id, filters, min_pct, sort, offset=0, how_many=20,
                       band=None, currency="usd", anchor_price=None, anchor_rank=None,
                       anchor_salt=None, anchor_released=None):
    atags, aweights, avec = anchor
    pairs_by_card = {}
    prices = {}
    ranks = {}
    dates = {}
    salts = {}
    where, fparams = filter_sql(filters)
    pcol = price_col(currency)
    #oracle_id <> NULL is NULL and drops every row, so with nothing to exclude the clause goes
    mine = "l.oracle_id <> %s AND " if exclude_id is not None else ""
    vmine = "v.oracle_id <> %s" if exclude_id is not None else "true"
    mine_params = [exclude_id] if exclude_id is not None else []

    def hunt(ql):
        #one query per line, and no second sort key: either change pushes postgres off the index
        with pool.connection() as c:
            #the planner cannot see the cost of unpacking vectors and would pick a slow parallel scan
            c.execute("SET LOCAL max_parallel_workers_per_gather = 0")
            return c.execute("""
                SELECT l.oracle_id, l.line_text, l.face, 1 - (l.""" + EMBED_COL + """ <=> %s) AS sim, """ + pcol + """ AS price, c.edhrec_rank, c.released_at, c.salt
                FROM lines l JOIN cards c ON c.oracle_id = l.oracle_id
                WHERE """ + mine + """NOT l.whole AND l.""" + EMBED_COL + """ IS NOT NULL""" + where + """
                ORDER BY l.""" + EMBED_COL + """ <=> %s
                LIMIT 400
            """, [ql["embedding"]] + mine_params + fparams + [ql["embedding"]]).fetchall()

    #this thread holds no connection while the workers wait for theirs, or the pool deadlocks
    if len(qlines) > 1:
        with ThreadPoolExecutor(max_workers=min(3, len(qlines))) as ex:
            per_line = list(ex.map(hunt, qlines))
    else:
        per_line = [hunt(ql) for ql in qlines]

    for ql, matches in zip(qlines, per_line):
        w = line_weight(ql["count"])
        for m in matches:
            if m["oracle_id"] not in pairs_by_card:
                pairs_by_card[m["oracle_id"]] = []
            pairs_by_card[m["oracle_id"]].append((m["sim"] * w, m["sim"], ql["line_text"], m["line_text"], m["face"]))
            prices[m["oracle_id"]] = m["price"]
            ranks[m["oracle_id"]] = m["edhrec_rank"]
            dates[m["oracle_id"]] = m["released_at"]
            salts[m["oracle_id"]] = m["salt"]

    with pool.connection() as conn:
        ranked = []
        for oid, pairs in pairs_by_card.items():
            pairs.sort(reverse=True)
            ranked.append((oid, pairs))
        ranked.sort(key=lambda x: x[1][0][0], reverse=True)

        concept_raw = {}
        if atags:
            have = {oid for oid, pairs in ranked}
            #the distance is computed once, in the subquery, and the outer order settles ties between equal scores
            inner = " JOIN cards c ON c.oracle_id = v.oracle_id" if where else ""
            rows = conn.execute("""
                SELECT s.oracle_id, """ + pcol + """ AS price, c.edhrec_rank, c.released_at, c.salt,
                       1 - s.dist AS raw
                FROM (
                    SELECT v.oracle_id, v.vec <=> %s::sparsevec AS dist
                    FROM card_tag_vecs v""" + inner + """
                    WHERE """ + vmine + where + """
                    ORDER BY 2, 1
                    LIMIT 300
                ) s
                JOIN cards c ON c.oracle_id = s.oracle_id
                WHERE 1 - s.dist >= %s
                ORDER BY s.dist, s.oracle_id
            """, [avec] + mine_params + fparams + [concept_raw_gate(min_pct)]).fetchall()
            for r in rows:
                concept_raw[r["oracle_id"]] = r["raw"]
                prices.setdefault(r["oracle_id"], r["price"])
                ranks.setdefault(r["oracle_id"], r["edhrec_rank"])
                dates.setdefault(r["oracle_id"], r["released_at"])
                salts.setdefault(r["oracle_id"], r["salt"])

            ids = [oid for oid in have if oid not in concept_raw]
            if ids:
                for r in conn.execute("""
                    SELECT v.oracle_id, 1 - (v.vec <=> %s::sparsevec) AS raw
                    FROM card_tag_vecs v
                    WHERE v.oracle_id = ANY(%s)
                """, (avec, ids)).fetchall():
                    concept_raw[r["oracle_id"]] = r["raw"]

            for oid in concept_raw:
                if oid not in have:
                    ranked.append((oid, []))

            def blended(entry):
                oid, pairs = entry
                mech = mech_display(pairs[0][1]) if pairs else 0
                return (1 - BLEND) * mech + BLEND * concept_display(concept_raw.get(oid, 0.0))
            ranked.sort(key=blended, reverse=True)
            gate_score = blended
        else:
            def gate_score(entry):
                return mech_display(entry[1][0][1])

        strong = []
        bands = {}
        for entry in ranked:
            score = round(gate_score(entry))
            if score >= min_pct:
                strong.append(entry)
            else:
                bands.setdefault(band_of(score), []).append(entry)
        wanted = strong if band is None else bands.get(band, [])

        if sort in ("cheap", "pricey"):
            priced = []
            unpriced = []
            for entry in wanted:
                if prices[entry[0]] is None:
                    unpriced.append(entry)
                else:
                    priced.append(entry)
            if sort == "cheap":
                priced.sort(key=lambda x: (float(prices[x[0]]), -gate_score(x)))
            else:
                priced.sort(key=lambda x: (-float(prices[x[0]]), -gate_score(x)))
            wanted = priced + unpriced
        elif sort in ("played", "obscure"):
            worst = 10 ** 9
            flip = 1 if sort == "played" else -1
            wanted = sorted(wanted, key=lambda x: (flip * (ranks.get(x[0]) or worst), -gate_score(x)))
        elif sort in ("new", "old"):
            dated = []
            undated = []
            for entry in wanted:
                if dates[entry[0]] is None:
                    undated.append(entry)
                else:
                    dated.append(entry)
            flip = -1 if sort == "new" else 1
            dated.sort(key=lambda x: (flip * dates[x[0]].toordinal(), -gate_score(x)))
            wanted = dated + undated
        elif sort in ("salty", "mild"):
            #no votes is unknown, not mild, so an unvoted card sinks either way
            salted = []
            unsalted = []
            for entry in wanted:
                if salts.get(entry[0]) is None:
                    unsalted.append(entry)
                else:
                    salted.append(entry)
            flip = -1 if sort == "salty" else 1
            salted.sort(key=lambda x: (flip * float(salts[x[0]]), -gate_score(x)))
            wanted = salted + unsalted

        has_more = len(wanted) > offset + how_many
        page = wanted[offset:offset + how_many]

        next_band = None
        if not has_more:
            edge = min_pct if band is None else band
            ladder = sorted(bands, reverse=True)
            below = [lo for lo in ladder if lo < edge]
            if below:
                lo = below[0]
                next_band = {"lo": lo, "count": len(bands[lo]),
                             "words": band_words(ladder.index(lo) + 1)}

        info = {}
        ids = [oid for oid, pairs in page]
        if ids:
            for row in conn.execute("SELECT " + CARD_FIELDS + " FROM cards WHERE oracle_id = ANY(%s)", (ids,)):
                info[row["oracle_id"]] = row

        chips = {}
        if atags and ids:
            for r in conn.execute("""
                SELECT ct.oracle_id, ct.tag FROM card_tags ct
                JOIN unnest(%s::text[], %s::real[]) AS a(tag, weight) ON a.tag = ct.tag
                WHERE ct.oracle_id = ANY(%s)
                ORDER BY a.weight * ct.weight DESC
            """, (atags, aweights, ids)).fetchall():
                chips.setdefault(r["oracle_id"], []).append(r["tag"])

    results = []
    for oid, pairs in page:
        #the ingest can delete a card between the ranking and this read
        c = info.get(oid)
        if c is None:
            continue
        concept_pct = concept_display(concept_raw[oid]) if oid in concept_raw else 0
        more = []
        if pairs:
            score, sim, our_line, their_line, their_face = pairs[0]
            mech_pct = mech_display(sim)
            concept_only = False
            used_ours = [our_line]
            used_theirs = [their_line]
            for p in pairs[1:]:
                if p[2] in used_ours or p[3] in used_theirs:
                    continue
                used_ours.append(p[2])
                used_theirs.append(p[3])
                more.append('"' + p[3] + '" (' + str(mech_display(p[1])) + '%) matches your "' + p[2] + '"')
        else:
            our_line = ""
            their_line = ""
            their_face = 0
            mech_pct = 0
            concept_only = True
        #must match the ranking's condition, or the badge disagrees with the order
        if atags:
            percent = int(round((1 - BLEND) * mech_pct + BLEND * concept_pct))
        else:
            percent = mech_pct
        price = price_label(c, currency)
        price_vs = price_verdict(price_in(c, currency), anchor_price)
        rank_vs = rank_verdict(c["edhrec_rank"], anchor_rank)
        salt_vs = salt_verdict(c["salt"], anchor_salt)
        age_vs = age_verdict(c["released_at"], anchor_released)
        image = c["image"]
        image_back = c["image_back"] or ""
        matched_back = their_face == 1 and bool(image_back)
        if matched_back:
            image, image_back = image_back, image
        results.append({
            "oracle_id": str(oid),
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
            "blended": bool(atags),
            "mech_pct": mech_pct,
            "concept_only": concept_only,
            "concept_pct": concept_pct,
            "concept_tags": ", ".join(chips.get(oid, [])[:3]),
            "our_line": our_line,
            "their_line": their_line,
            "price": price,
            "price_vs": price_vs,
            "rank": rank_label(c["edhrec_rank"]),
            "rank_vs": rank_vs,
            "salt": salt_label(c["salt"]),
            "salt_vs": salt_vs,
            "age": age_label(c["released_at"]),
            "age_vs": age_vs,
            "more_count": len(more),
            "more_text": "\n".join(more),
        })
    return results, has_more, next_band
