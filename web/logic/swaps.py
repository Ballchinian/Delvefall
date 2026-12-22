from mirror import EMBED_COL, concept_display, line_weight, mech_display
from logic.cards import is_basic_land, sideways
from logic.concepts import LINE_TAGS, anchor_chips, anchor_vector
from logic.currency import CURRENCY_SIGNS, price_col, price_in, price_label
from logic.figures import (age_label, age_verdict, price_verdict, rank_label, rank_verdict,
                           salt_label, salt_verdict)
from logic.picked import build_lines

#----- the swap tool: the lens with a hand on it -----

#where every row into the tool starts unless it was told otherwise. cheaper,
#because a budget alternative is the ask that holds up whatever the page before
#it was about. all eight are on the control, see partials/deckways.html
SWAP_DEFAULT = ("price", "asc")


def deck_swappable(conn, oracle_ids, currency):
    #every card in the list that could be swapped at all, with the columns the
    #axes read. cards with no rules lines are dropped here rather than later:
    #matching happens on LINES, so a card without any can never produce a
    #suggestion, and queueing one walks the user to an empty page with no
    #explanation for why that card and not another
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
    #the UNION rather than the commander's identity, which is stricter and more
    #correct, because parse_decklist is blind to which board a card is in. the
    #union is the safe direction to be wrong in: it is only ever as wide as cards
    #the deck already plays. one illegal card in a paste widens it
    row = conn.execute("""
        SELECT string_agg(DISTINCT letter, '') AS letters
        FROM cards c, regexp_split_to_table(c.color_identity, '') AS letter
        WHERE c.oracle_id = ANY(%s::uuid[])
    """, ([str(o) for o in oracle_ids],)).fetchone()
    return (row["letters"] or "") if row else ""


#the SAME four fields the search sort offers, read the same way: the direction
#names the CONCEPT you want more of, never the column underneath. "best" is
#absent, there being no such thing as moving a deck toward better matching.
#
#"better" is which way the COLUMN moves, which is NOT the same question as the
#label. play rate is where they come apart: "less played" is ascending play rate
#but DESCENDING edhrec_rank, rank 1 being the most played card in the format.
#backwards, the tool suggests Sol Ring to someone asking for something obscure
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

#price is None because it depends on the currency on screen, and resolving it
#anywhere but price_col is a second place for the three to disagree
SWAP_COLUMNS = {"price": None, "played": "edhrec_rank",
                "released": "released_at", "salt": "salt"}


def swap_column(field, currency):
    return price_col(currency) if field == "price" else "c." + SWAP_COLUMNS[field]


#the match a suggestion has to clear before the page will offer it, IN BLENDED
#DISPLAY UNITS, the same number /search badges.
#
#80 would be a different SCALE rather than a stricter setting: that is the
#calibrated boundary for rules text alone. scored on both axes like everything
#else, the comparable boundary is /search's TIER_CUT of 70, because an average
#of two axes rarely reaches 80.
#
#75 rather than 70 because this page PROPOSES a card for a slot rather than
#handing back a list to browse. the only number on the site set above its
#calibrated boundary, and a real tightening: measured over 224 queue cards across
#14 precons on both the salt and price axes,
#
#  rule            skipped   median offer
#  rules >= 80        10%          14
#  blend >= 70         5%          13      (/search's boundary)
#  blend >= 75        18%           8      (this)
#  blend >= 80        32%           5
#
#so a fifth of queue cards are passed over. 70 is the setting if that reads as
#too harsh in use, and the table is what the choice costs.
#
#NO looser pass and no strict-mode toggle: an empty list IS the answer, and
#offering something worse is the tool lowering its standards rather than the user
#choosing to. a skipped card is named under "nothing close enough"
SWAP_GATE = 75

#its own constant rather than BLEND: the same value, but a separate decision
SWAP_BLEND = 0.5

#a BATCH rather than a lid. the page holds SWAP_DEEP cards in queue order and
#reveals them a batch at a time, which costs one column of json and no extra
#database work: a card's candidates are fetched only when it is reached
SWAP_QUEUE = 12

#the real end of the queue. the whole deck is not worth scanning, only the tail
#being worth acting on, and 48 keeps the json small
SWAP_DEEP = 48

#the deeper list is FREE: the query already scans 200 rows per line and cuts at
#the very end, so holding 48 costs one bigger json and no extra database work.
#twelve is the batch every other list on this site reveals at a time
SWAP_OFFER = 12

SWAP_OFFER_DEEP = 48

#similarity is on RULES TEXT, so a two mana rock and a six mana rock score
#identically on the ability that makes them rocks. on /search the user judges;
#here the page proposes a card for a specific slot, and a curve is a real
#constraint the text cannot see.
#
#NOT one flat number: two either way reaches 89% of the format at three mana and
#10.7% at eight, because the format thins fast past five (7,497 nonland
#commander-legal cards cost three, 292 cost eight). that is how Ancient Silver
#Dragon's "less salty" list came back holding one card while /search showed
#fourteen.
#
#the two fives below are the same number by COINCIDENCE, not by rule, hence two
#constants
SWAP_MV_BAND = 2

SWAP_MV_BAND_HIGH = 3

#where the wider band starts
SWAP_MV_HIGH = 5

#the lowest mana value a card past that band can reach down to
SWAP_MV_FLOOR = 5


def swap_mv_range(cmc):
    #min() and NOT max(): the floor only ever OPENS the range, so a three drop
    #still reaches down to one rather than being dragged up to five
    band = SWAP_MV_BAND if cmc <= SWAP_MV_HIGH else SWAP_MV_BAND_HIGH
    return min(cmc - band, SWAP_MV_FLOOR), cmc + band


#how close to the card's OWN rarest line another has to be to be worth anchoring
#on too. 0.9 keeps genuine second abilities and drops riders: one real ability
#plus a keyword everybody has gets searched on the ability
SWAP_ANCHOR_FRAC = 0.9

#a floor on the matched pair with BOTH sides weighted by how many cards carry the
#line. a backstop rather than the main defence: anchoring decides which of OUR
#lines is worth searching, this catches a candidate answering a rare line of ours
#with one half the format shares.
#
#LOW on purpose. at 0.75 it becomes a second gate and removes every mana rock in
#the game from "find me a less played Sol Ring", whose correct answers are all
#mana rocks sharing one very common line.
#
#always an EXCLUSION, never the number on screen: the badge stays the display
#score, so the list still reads in descending order of what the user can see
SWAP_PAIR_CUT = 0.2


def swap_queue(cards, field, direction):
    #worst first, the exact inverse of "better", off the SAME flag, so the queue
    #and the suggestions can never disagree about which way is up on an axis.
    #
    #a card with no value on the axis DROPS OUT rather than sorting as zero: an
    #unpriced card is unknown, not free, and would head the "cheaper" queue forever
    axis = SWAP_AXES[(field, direction)]
    key = "price" if field == "price" else SWAP_COLUMNS[field]
    rows = [c for c in cards if c.get(key) is not None]
    #belt and braces, deck_swappable having already dropped them for having no
    #rules lines: any other source puts nine Islands at the top of a salt queue
    #on the strength of the protest votes they carry
    rows = [c for c in rows if not is_basic_land(c.get("type_line") or "")]
    rows.sort(key=lambda c: c[key], reverse=(axis["better"] == "lower"))
    return rows[:SWAP_DEEP]


def swap_card_json(c, currency, anchor=None):
    #the card leaving and every card that could replace it go through HERE, so
    #the comparison between them means something: both numbers came out of one
    #function.
    #
    #given an anchor, every figure also carries its verdict against that card,
    #in the same vocabulary /search uses: cheaper, milder, more played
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
        #the fourth number, and it replaces a bare printing year that nothing
        #on the page ever drew. same reading, same words, same slot as on every
        #other grid on the site
        "age": age_label(c["released_at"]),
    }
    if anchor is not None:
        out["price_vs"] = price_verdict(price, price_in(anchor, currency))
        out["rank_vs"] = rank_verdict(c["edhrec_rank"], anchor["edhrec_rank"])
        out["salt_vs"] = salt_verdict(salt, None if anchor["salt"] is None else float(anchor["salt"]))
        #the fourth arrow, same as the results grid. no colour on it there and
        #none here: older is not better than newer
        out["age_vs"] = age_verdict(c["released_at"], anchor["released_at"])
    return out


def swap_figure(card, field, currency="usd"):
    #the number that put this card in the queue, said the way the rest of the
    #site says it. the point is that the user can see WHY they are being shown
    #this card, so a queue nobody agrees with is arguable rather than mysterious
    if field == "price":
        v = card.get("price")
        return None if v is None else CURRENCY_SIGNS[currency] + ("%.2f" % float(v))
    if field == "played":
        v = card.get("edhrec_rank")
        return None if v is None else "play rate " + rank_label(v)
    if field == "released":
        #years old, not the year printed on it. a bare "1994" is a fact about
        #the card and "31.6 years" is the reading the rest of the site ranks,
        #sorts and prints, so this says the same thing the same way.
        #None rather than age_label's empty string, so all four branches answer
        #a missing figure the same way and the caller keeps one thing to check
        v = card.get("released_at")
        return None if v is None else age_label(v)
    v = card.get("salt")
    return None if v is None else "salt %.2f" % float(v)


def anchor_panel(conn, card, currency, picked=(), dropped=(), forced=(), mode="search"):
    #built once for both pages that draw the partial. /search renders it into the
    #page; /deck/swap/cards renders it to a string, the card changing as the queue
    #is walked. the display figures are set the SAME way /search sets them, so the
    #two cannot print a price differently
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
    #one nearest neighbour walk per line of the outgoing card, as /search does,
    #with the deck's constraints folded into the WHERE so the LIMIT bites AFTER
    #them: a narrow deck digs deeper rather than thinning an already-cut list
    axis = SWAP_AXES[(field, direction)]
    col = swap_column(field, currency)
    qlines = conn.execute("""
        SELECT l.line_text, l.""" + EMBED_COL + """ AS embedding, coalesce(s.count, 1) AS count
        FROM lines l LEFT JOIN line_stats s ON s.line_text = l.line_text
        WHERE l.oracle_id = %s AND NOT l.whole AND l.""" + EMBED_COL + """ IS NOT NULL
    """, (card["oracle_id"],)).fetchall()
    #NOTHING TO OFFER STILL ANSWERS IN THREE PARTS: the caller unpacks
    #(cards, offband, mv), so a bare [] is a ValueError and a 500 on a page that
    #had a perfectly ordinary thing to say
    if not qlines:
        return [], 0, (None, None)

    #anchor on what makes this card THIS card, its RAREST lines, not whichever
    #matches something best. "one matching ability is enough" is right for
    #/search, where the user browses and judges, and wrong for a slot: Stasis
    #matched Sunken City perfectly on its upkeep tax while the untap lock, the
    #reason anyone plays or hates it, went unexamined.
    #
    #RELATIVE to the card's own best line, never an absolute bar: Sol Ring is one
    #common line and nothing else, so an absolute cut returns nothing at all.
    #
    #a PICKED line wins outright and skips the anchoring. the fraction exists to
    #guess which line makes this card this card, and somebody who clicked one has
    #answered that themselves
    chosen = [ql for ql in qlines if ql["line_text"] in picked] if picked else []
    if chosen:
        qlines = chosen
    else:
        top_w = max(line_weight(ql["count"]) for ql in qlines)
        qlines = [ql for ql in qlines if line_weight(ql["count"]) >= SWAP_ANCHOR_FRAC * top_w]

    where = ""
    params = []
    #commander is singleton, so without this the best answer for your
    #Counterspell is reliably the Arcane Denial four rows below it
    where += " AND c.oracle_id <> ALL(%s::uuid[])"
    params.append([str(o) for o in deck_ids])
    #read the deckbuilding way: every letter of the card's identity has to be one
    #the deck can already produce, and colourless always fits
    if colors is not None:
        where += " AND c.color_identity ~ %s"
        params.append("^[" + colors + "]*$")
    where += " AND c.legal_commander"
    #a land slot stays a land slot: the text similarity cannot see the difference,
    #and offering a creature for a land is the most obvious way to read as broken
    where += " AND (c.type_line ILIKE %s) = %s"
    params.append("%Land%")
    params.append(bool("Land" in (card["type_line"] or "")))
    #the mana value band is NOT in this where clause. it is applied AFTER scoring,
    #so the page can say how many real matches it held back for costing the wrong
    #amount: filtered here they are indistinguishable from cards that never
    #matched, and a tool answering "one card" without saying it turned fourteen
    #away cannot be argued with. everything else stays in the sql, where the LIMIT
    #bites after it
    mv_lo, mv_hi = (swap_mv_range(card["cmc"])
                    if card.get("cmc") is not None else (None, None))
    #the axis as an EXCLUSION, never a sort applied later: similarity finds the
    #same EFFECT, and the effect is what people voted salt on, so the neighbours
    #of a salty card are salty too and sorting them puts the least bad offender at
    #the top of a list of offenders.
    #a NULL fails the comparison and drops out, which is right: a card nobody has
    #priced or voted on cannot be shown to be an improvement
    here = card.get("price" if field == "price" else SWAP_COLUMNS[field])
    if here is None:
        return [], 0, (None, None)
    where += " AND " + col + (" < %s" if axis["better"] == "lower" else " > %s")
    params.append(here)

    #EVERY pair per card, so a suggestion can say "+2 more matching lines". the
    #best one still decides the ranking and the badge
    pairs_by_card, meta = {}, {}
    #the same planner trap find_similar's hunt() sets this against, and the last
    #thing this connection does, so LOCAL covers exactly these walks
    conn.execute("SET LOCAL max_parallel_workers_per_gather = 0")
    for ql in qlines:
        w = line_weight(ql["count"])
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
        for m in rows:
            #weighted BOTH ways for the ranking and the cut, raw for the number
            #on screen. one common line on either side is enough to make a
            #perfect match meaningless, so both sides have to earn it
            score = (m["sim"] * w * line_weight(m["their_count"]),
                     m["sim"], ql["line_text"], m["line_text"])
            pairs_by_card.setdefault(m["oracle_id"], []).append(score)
            #the row is the same card every time, so the first one wins and the
            #rest are the same values again
            meta.setdefault(m["oracle_id"], m)

    #sorted so pairs[0] is the best one, exactly as find_similar does it
    for pairs in pairs_by_card.values():
        pairs.sort(reverse=True)

    #the concepts half, which is what makes a suggestion scored the way
    #everything else on the site is scored rather than on rules text alone.
    #
    #re-ranks the candidates the LINES found and never adds any of its own. not a
    #shortcut but the Stasis rule holding: a slot replacement has to share a real
    #line with the card leaving, where a search result only has to be about the
    #same thing. a concept-only card could not clear the gate anyway (no line
    #means mech 0, so a 50/50 blend caps it at 50 against a bar of 75)
    concept_raw = {}
    shared = {}
    ids = list(pairs_by_card)
    atags, anorm = [], 0.0
    if ids:
        atags, aweights, anorm, avec = anchor_vector(conn, card["oracle_id"], dropped, picked, forced)
        if atags and anorm:
            for r in conn.execute("""
                SELECT v.oracle_id, 1 - (v.vec <=> %s::sparsevec) AS raw
                FROM card_tag_vecs v
                WHERE v.oracle_id = ANY(%s::uuid[])
            """, (avec, ids)).fetchall():
                concept_raw[r["oracle_id"]] = r["raw"]
            #same query and ordering the results page uses
            for r in conn.execute("""
                SELECT ct.oracle_id, ct.tag FROM card_tags ct
                JOIN unnest(%s::text[], %s::real[]) AS a(tag, weight) ON a.tag = ct.tag
                WHERE ct.oracle_id = ANY(%s::uuid[])
                ORDER BY a.weight * ct.weight DESC
            """, (atags, aweights, ids)).fetchall():
                shared.setdefault(r["oracle_id"], []).append(r["tag"])

    #NO ANCHOR VECTOR MEANS THE CONCEPT AXIS SITS OUT, matching find_similar's
    #ranking condition. this is the THIRD place that has had to learn it.
    #
    #without it the tool answered nothing, silently: every candidate scored
    #concept 0, so the badge was half its rules-text percent, and half of a
    #perfect 100 is 50 against a gate of 75. measured on Faerie Mastermind, 17
    #suggestions with the best at 91%, and none at all once "Flash" was picked
    blending = bool(atags) and bool(anorm)

    out = []
    #the ONE exclusion worth reporting: the others all mean "not the same card"
    offband = 0
    for oid, pairs in pairs_by_card.items():
        weighted, raw, ours, theirs = pairs[0]
        mech_pct = mech_display(raw)
        #the badge IS the number the gate and the ranking use, which is the
        #promise the whole site runs on
        if blending:
            concept_pct = concept_display(concept_raw.get(oid, 0.0))
            pct = int(round((1 - SWAP_BLEND) * mech_pct + SWAP_BLEND * concept_pct))
        else:
            concept_pct = 0
            pct = mech_pct
        if pct < SWAP_GATE or weighted < SWAP_PAIR_CUT:
            continue
        #counted only AFTER the gate, so the number the page prints is cards
        #that would have been offered, not everything the vector walk touched
        cmc = meta[oid]["cmc"]
        if mv_lo is not None and cmc is not None and not (mv_lo <= cmc <= mv_hi):
            offband += 1
            continue
        #a pair reusing a line already shown is skipped, so the count means
        #genuinely different abilities matched
        more = []
        used_ours, used_theirs = [ours], [theirs]
        for p in pairs[1:]:
            if p[2] in used_ours or p[3] in used_theirs:
                continue
            used_ours.append(p[2])
            used_theirs.append(p[3])
            more.append('"' + p[3] + '" (' + str(mech_display(p[1])) + '%) matches "' + p[2] + '"')
        #every figure carried against the card LEAVING, the anchor here in the way
        #the searched card is the anchor on /search
        row = swap_card_json(meta[oid], currency, anchor=card)
        #the tooltip only claims to break a blend apart when there was one
        row.update({"match": pct, "their_line": theirs, "our_line": ours,
                    "blended": blending, "mech_pct": mech_pct, "concept_pct": concept_pct,
                    "concept_tags": ", ".join(shared.get(oid, [])[:3]),
                    "more_count": len(more), "more_text": "\n".join(more)})
        out.append(row)
    #the axis is NOT a tiebreak here, being already a gate: everything in this
    #list is a genuine improvement, so the only question left is which is closest
    out.sort(key=lambda c: -c["match"])
    #the held-back count rides back WITH the list, because it cannot be recovered
    #from it later: those cards are gone by then
    return out[:SWAP_OFFER_DEEP], offband, (mv_lo, mv_hi)
