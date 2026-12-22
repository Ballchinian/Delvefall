from concurrent.futures import ThreadPoolExecutor

from db import pool
from mirror import EMBED_COL, concept_display, concept_raw_gate, line_weight, mech_display
from logic.cards import CARD_FIELDS, sideways
from logic.concepts import BLEND, anchor_vector
from logic.currency import price_col, price_in, price_label
from logic.figures import (age_label, age_verdict, price_verdict, rank_label, rank_verdict,
                           salt_label, salt_verdict)
from logic.filters import filter_sql

#where the strong tier ends, in calibrated display units. nothing on the page
#exposes it: everything under the cut pages in behind the weaker-matches button
#rather than joining the sorts, which is what keeps the price sorts meaningful.
#
#70 and not 80 because the badge is an AVERAGE of two axes, and averages rarely
#reach 80. either pure axis alone would sit at 80, which is where the model's
#real quality boundary is
TIER_CUT = 70

#everything under the cut splits into 10 point bands, one on the page at a time,
#so a sort inside it runs among cards that match about as well as each other. as
#one undivided pile, the cheapest card in it is a 0% match
WEAK_BAND = 10


def band_of(score):
    return int(score // WEAK_BAND) * WEAK_BAND


#plain english rather than a percent range: nobody reading "60 to 69%" knows
#whether that is nearly good or hopeless. past the ladder every step is "weaker
#again", by which point the only honest thing to say is that it keeps going down
BAND_WORDS = ("weaker matches", "weaker still", "weaker again")


def band_words(step):
    return BAND_WORDS[min(step, len(BAND_WORDS)) - 1]


def find_similar(oracle_id, picked, filters, min_pct, sort, offset=0, how_many=20, band=None,
                 currency="usd", dropped=(), forced=(), anchor_price=None, anchor_rank=None,
                 anchor_salt=None, anchor_released=None):
    #the query card's lines are already embedded in the database, so the
    #model never runs at search time. grab them with their idf counts in one
    #go, on a briefly borrowed connection
    with pool.connection() as conn:
        #the IS NOT NULL matters only during a column trial: cards ingested
        #after the backfill have no v2 vector yet, and a NULL anchor would ride
        #into the scan below and NULL every similarity. on the live column the
        #NOT NULL constraint makes it free. a card whose lines are all
        #unfilled degrades to the no-searchable-lines path, same as vanilla
        qlines = conn.execute("""
            SELECT l.line_text, l.""" + EMBED_COL + """ AS embedding, coalesce(s.count, 1) AS count
            FROM lines l LEFT JOIN line_stats s ON s.line_text = l.line_text
            WHERE l.oracle_id = %s AND NOT l.whole AND l.""" + EMBED_COL + """ IS NOT NULL
        """, (oracle_id,)).fetchall()

    #if the user picked lines on the page, only search with those
    if picked:
        chosen = []
        for ql in qlines:
            if ql["line_text"] in picked:
                chosen.append(ql)
        if chosen:
            qlines = chosen

    #a connection of its own, handed back before the threaded scans borrow
    #theirs: holding one while the workers wait on the pool is how it deadlocks.
    #the norm it returns goes unread here, only swap_candidates gates on it
    with pool.connection() as conn:
        atags, aweights, _, avec = anchor_vector(conn, oracle_id, dropped, picked, forced)

    return similar_from_lines(qlines, (atags, aweights, avec), oracle_id, filters, min_pct, sort,
                              offset, how_many, band, currency, anchor_price, anchor_rank,
                              anchor_salt, anchor_released)


def similar_from_lines(qlines, anchor, exclude_id, filters, min_pct, sort, offset=0, how_many=20,
                       band=None, currency="usd", anchor_price=None, anchor_rank=None,
                       anchor_salt=None, anchor_released=None):
    #every candidate keeps ALL its matching line pairs, not just the best, so
    #results can show "+2 more matching lines".
    #
    #cards split around min_pct, and everything under it waits in 10 point bands.
    #band=None is the strong tier, an int is that band's lower edge.
    #
    #qlines are [{"line_text", "embedding", "count"}], from the database for a
    #printed card and from the embed service for typed text, so nothing here
    #reads a card that has to exist
    atags, aweights, avec = anchor
    pairs_by_card = {}  #other card's oracle_id -> list of (weighted score, real similarity, our line, their line)
    prices = {}         #other card's oracle_id -> price in the chosen currency, for the price sorts
    ranks = {}          #other card's oracle_id -> edhrec rank, for the played sorts
    dates = {}          #other card's oracle_id -> first printing's date, for the newest sort
    salts = {}          #other card's oracle_id -> edhrec salt score, for the salt sorts
    where, fparams = filter_sql(filters)
    #the column the price sorts read, matching the currency the page prints
    pcol = price_col(currency)
    #WITH NOTHING TO EXCLUDE THE CLAUSE LEAVES THE SQL, rather than binding a
    #None: oracle_id <> NULL is NULL, which drops every candidate row instead of
    #one card's. the concept query takes a standing true in its place, since
    #filter_sql's snippet arrives already glued onto an AND
    mine = "l.oracle_id <> %s AND " if exclude_id is not None else ""
    vmine = "v.oracle_id <> %s" if exclude_id is not None else "true"
    mine_params = [exclude_id] if exclude_id is not None else []

    def hunt(ql):
        #one line's walk through the hnsw index, ~10-20ms where the exact scan it
        #replaced measured 200-250ms. <=> is cosine distance, so similarity is 1
        #minus it.
        #
        #ONE QUERY PER LINE. the obvious "one big query" (the anchor's lines
        #CROSS JOIN LATERAL the scan) measured 2.3x SLOWER: as a lateral outer
        #column, postgres detoasts the ~3kb vector again for every one of the 61k
        #distance evaluations, where a bound parameter is detoasted once.
        #
        #NO l.id tiebreak on the ORDER BY: a second sort key pushes the planner
        #off the index and back onto the full scan. the 400 cut is deterministic
        #anyway, since only the ingest changes the graph
        with pool.connection() as c:
            #and neither does parallelism, which pushed it off the same way:
            #a parallel seq scan of lines costs the planner 6,965 against this
            #index's 12,475, because nothing in that estimate counts detoasting
            #a 3kb vector 60,363 times. 124ms measured that way against 9ms
            #through the index. LOCAL, so the connection goes back as it came
            c.execute("SET LOCAL max_parallel_workers_per_gather = 0")
            return c.execute("""
                SELECT l.oracle_id, l.line_text, l.face, 1 - (l.""" + EMBED_COL + """ <=> %s) AS sim, """ + pcol + """ AS price, c.edhrec_rank, c.released_at, c.salt
                FROM lines l JOIN cards c ON c.oracle_id = l.oracle_id
                WHERE """ + mine + """NOT l.whole AND l.""" + EMBED_COL + """ IS NOT NULL""" + where + """
                ORDER BY l.""" + EMBED_COL + """ <=> %s
                LIMIT 400
            """, [ql["embedding"]] + mine_params + fparams + [ql["embedding"]]).fetchall()

    #the scans run side by side, each on its own pooled connection. the main
    #thread holds NO connection while they do: holding one while workers wait on
    #the pool is how a pool deadlocks. 3 workers keeps one free for /suggest with
    #two searches in flight, and map preserves line order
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
        #sort each card's pairs so pairs[0] is its best one, then rank the
        #cards by that best pair
        ranked = []
        for oid, pairs in pairs_by_card.items():
            pairs.sort(reverse=True)
            ranked.append((oid, pairs))
        ranked.sort(key=lambda x: x[1][0][0], reverse=True)

        #the badge is (1-BLEND) * mech + BLEND * concept and the cutoff cuts on
        #that SAME number, so nothing under it shows above the fold whichever
        #axis a card leaned on
        concept_raw = {}
        #a literal rather than a subquery over card_tags, because the user can
        #switch tags off: anchor_vector decides the kept set, and both queries
        #below just score against it
        #
        #no anchor vector means the concept axis SITS OUT entirely, rather than
        #scoring every candidate at zero and dragging the blend down with it.
        #picking a keyword line is how that happens: the line owns no tags, so
        #scoring it as zero would halve every card's score and return nothing at
        #all above the cutoff
        if atags:
            have = {oid for oid, pairs in ranked}
            #cards the lines never found, injected as candidates when their
            #concept score alone is worth considering at the current cutoff,
            #through the same filters as everything else
            #cosine over the stored vectors IS sum(a.weight * b.weight) /
            #(|a| * |b|), the same arithmetic the card_tags GROUP BY spelled out
            #by hand, so no score moves. 8-10ms against 65-181ms.
            #
            #the DISTANCE IS COMPUTED ONCE, in the subquery, with the gate left
            #outside it: written beside the ORDER BY it evaluates twice a row and
            #costs 25-38ms. cutting to 300 first is the same 300 rows, a gate
            #only ever removing.
            #
            #the cards join rides INSIDE the cut only so the filters bite before
            #the LIMIT. with none to apply it is 31k pointless lookups, and
            #leaving it out is 8ms against 25ms on the path a crawler takes.
            #NO INDEX here, and this query is what decided that: see schema.sql
            #
            #the outer ORDER BY looks redundant, the rows only filling dicts, but
            #concept_raw's INSERTION ORDER decides how equal blended scores fall
            #out of the stable sort further down. descending score, then id, so
            #two cards on the same badge land in the same order every time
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

            #every mechanical candidate needs its concept score too, the
            #blend weighs both axes for everyone
            ids = [oid for oid in have if oid not in concept_raw]
            if ids:
                #primary key lookups and one distance each, no scan and no
                #ordering: 0.3ms against the 22ms the aggregate cost
                for r in conn.execute("""
                    SELECT v.oracle_id, 1 - (v.vec <=> %s::sparsevec) AS raw
                    FROM card_tag_vecs v
                    WHERE v.oracle_id = ANY(%s)
                """, (avec, ids)).fetchall():
                    concept_raw[r["oracle_id"]] = r["raw"]

            #pure concept finds carry no line pairs, their badge is w * concept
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

        #split at the minimum match line. the number that decides which side
        #a card lands on is exactly the number its badge will show (rounded
        #the same way, so a 79.6 that badges as 80 passes). everything under
        #the line is filed into its 10 point band rather than one pile
        strong = []
        bands = {}
        for entry in ranked:
            score = round(gate_score(entry))
            if score >= min_pct:
                strong.append(entry)
            else:
                bands.setdefault(band_of(score), []).append(entry)
        wanted = strong if band is None else bands.get(band, [])

        #the alternate sorts happen after the filters, the ranking and the
        #tier split, so the percent keeps meaning what it always meant and
        #weak cards can never leapfrog strong ones. cards with no price sink
        #to the bottom of the price sorts (same for no date on the newest
        #sort), and ties fall back to the badge score, which also covers
        #concept-found cards with no line pairs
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
            #edhrec rank, 1 = the format's most played card. no rank reads
            #as nobody plays it, so unranked cards sink on the played sort
            #and float on the obscure one
            worst = 10 ** 9
            flip = 1 if sort == "played" else -1
            wanted = sorted(wanted, key=lambda x: (flip * (ranks.get(x[0]) or worst), -gate_score(x)))
        elif sort in ("new", "old"):
            #first printing's release date, as an ordinal so one flip serves
            #both directions. dateless cards sink either way, and date ties
            #land best badge first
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
            #no salt is not the same as MILD, so an unvoted card sinks on both
            #directions rather than being claimed the least annoying result.
            #the concept injection carries salt like it carries price, rank and
            #date, or a concept find with a real score sinks into the unvoted pile
            #while its own frame prints the number that should have floated it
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

        #the next band down that actually HOLDS cards: empty bands are skipped
        #rather than offered and then found empty.
        #
        #the band's percent range is deliberately NOT sent: a skipped empty band
        #makes the numbers jump about, which reads as a bug even when it is right.
        #step is what the caller words, 1 being the first drop below the line
        next_band = None
        if not has_more:
            edge = min_pct if band is None else band
            ladder = sorted(bands, reverse=True)
            below = [lo for lo in ladder if lo < edge]
            if below:
                lo = below[0]
                next_band = {"lo": lo, "count": len(bands[lo]),
                             "words": band_words(ladder.index(lo) + 1)}

        #one query for the display info of just the cards on this page
        info = {}
        ids = [oid for oid, pairs in page]
        if ids:
            for row in conn.execute("SELECT " + CARD_FIELDS + " FROM cards WHERE oracle_id = ANY(%s)", (ids,)):
                info[row["oracle_id"]] = row

        #read off the SAME kept vector the scoring used, so a tag the user
        #switched off never turns up as the reason for a match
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
        #the ranking and this read are two statements under READ COMMITTED, and
        #the ingest deletes cards scryfall dropped: one gone in between is skipped
        c = info.get(oid)
        if c is None:
            continue
        concept_pct = concept_display(concept_raw[oid]) if oid in concept_raw else 0
        more = []
        if pairs:
            score, sim, our_line, their_line, their_face = pairs[0]
            mech_pct = mech_display(sim)
            concept_only = False
            #pairs reusing a line already shown are skipped, so the count means
            #genuinely different abilities matched
            used_ours = [our_line]
            used_theirs = [their_line]
            for p in pairs[1:]:
                if p[2] in used_ours or p[3] in used_theirs:
                    continue
                used_ours.append(p[2])
                used_theirs.append(p[3])
                more.append('"' + p[3] + '" (' + str(mech_display(p[1])) + '%) matches your "' + p[2] + '"')
        else:
            #a pure concept match: no line of rules text got it here
            our_line = ""
            their_line = ""
            their_face = 0
            mech_pct = 0
            concept_only = True
        #the badge is the SAME number the ordering and the cutoff use, which is
        #what makes the list read in descending order.
        #
        #the atags check keeps that promise on a picked keyword line: with no
        #anchor vector the ranking dropped to rules text above, and blending a
        #zero in here would badge a perfect textual match 50% while the gate let
        #it through on 100. it has to match the ranking's condition EXACTLY
        if atags:
            percent = int(round((1 - BLEND) * mech_pct + BLEND * concept_pct))
        else:
            percent = mech_pct
        price = price_label(c, currency)
        #a comparison is the one thing these four numbers honestly support on
        #their own, so every tooltip names the card being compared against
        price_vs = price_verdict(price_in(c, currency), anchor_price)
        rank_vs = rank_verdict(c["edhrec_rank"], anchor_rank)
        salt_vs = salt_verdict(c["salt"], anchor_salt)
        age_vs = age_verdict(c["released_at"], anchor_released)
        #a match that lives on the back face shows that side first, so the
        #line printed under the card is on the picture the user is looking
        #at (the ulvenwald lesson). the front face keeps the flip button
        image = c["image"]
        image_back = c["image_back"] or ""
        matched_back = their_face == 1 and bool(image_back)
        if matched_back:
            image, image_back = image_back, image
        results.append({
            "oracle_id": str(oid),  #the report flag needs to say which card it's flagging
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
            #the tooltip only claims to break a blend apart when there was one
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
            #an arrow like the three above it, but never a colour: older and
            #newer are not better and worse, so there is a direction to point
            #and no verdict to spend green or red on
            "age": age_label(c["released_at"]),
            "age_vs": age_vs,
            "more_count": len(more),
            "more_text": "\n".join(more),
        })
    return results, has_more, next_band
