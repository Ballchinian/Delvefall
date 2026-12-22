import os
import math

from mirror import concept_display
from logic.boot import TAG_VEC_WIDTH

#how the two axes are weighed against each other: results are ordered by
#(1-BLEND) * mech percent + BLEND * concept percent, and the badge shows that
#same number, so the list always reads in descending order of what is printed
#on it.
#
#an even blend beat every other position of the slider this replaced, including
#both pure ends, so the choice never needed making. see web/history.md
BLEND = 0.5

#---- the anchor's side of the concept axis ----

#the searched card's tag vector, what every axis-2 query scores against.
#dropping a tag has to drop the inherited rows that only existed because of it,
#so the kept set is rebuilt the way ingest/tags.py built it: the tags a human
#typed, minus the dropped ones, then climb the tree.
#
#the NORM is whatever survived, cosine taking it from the literal the kept tags
#build. a full-card denominator over a shrunken numerator deflates every score,
#moving the cutoff without moving the calibration
#the line -> tag attribution, at 94% precision / 82% recall.
#
#ON by default rather than switched on by an env var, which disappears the first
#time one gets reset, silently, with the site still returning 200s. LINE_TAGS=0
#is the kill switch if the attribution regresses.
#
#with it off every path below falls through to the fallbacks already written for
#a database whose line_tags was never built: picking a line moves the rules-text
#side only, and the concepts side reads the whole card
LINE_TAGS = os.environ.get("LINE_TAGS", "1").strip().lower() not in ("0", "false", "off", "no", "")


def card_has_attribution(conn, oracle_id):
    #does the attribution know anything about this card at all? "this line owns
    #no tags" and "nobody has ever run ingest/attribute.py here" both arrive as
    #an empty result set, and they want opposite handling, so ask the card
    return conn.execute("""
        SELECT 1 FROM line_tags lt JOIN lines l ON l.id = lt.line_id
        WHERE l.oracle_id = %s AND NOT l.whole LIMIT 1
    """, (oracle_id,)).fetchone() is not None


def anchor_vector(conn, oracle_id, dropped, picked=(), forced=()):
    #picked lines narrow the starting set to the tags those lines are about
    #(ingest/attribute.py works out which, card-level tags ride along with
    #every line). without a line selection the starting set is every tag a
    #human typed on the card, which is what it always was. forced tags are
    #added back on top, so a wrong guess by the attribution costs one click
    #rather than the whole line selection
    if picked and LINE_TAGS:
        start = """
            SELECT DISTINCT lt.tag FROM line_tags lt
            JOIN lines l ON l.id = lt.line_id
            WHERE l.oracle_id = %s AND NOT l.whole AND l.line_text = ANY(%s)
              AND NOT (lt.tag = ANY(%s))
            UNION
            SELECT tag FROM card_tags
            WHERE oracle_id = %s AND NOT inherited
              AND tag = ANY(%s) AND NOT (tag = ANY(%s))
        """
        params = (oracle_id, list(picked), list(dropped),
                  oracle_id, list(forced), list(dropped), oracle_id)
    else:
        start = """
            SELECT tag FROM card_tags
            WHERE oracle_id = %s AND NOT inherited AND NOT (tag = ANY(%s))
        """
        params = (oracle_id, list(dropped), oracle_id)
    rows = conn.execute("""
        WITH RECURSIVE kept AS (""" + start + """
            UNION
            SELECT p.tag FROM kept
            JOIN tags t ON t.tag = kept.tag
            CROSS JOIN LATERAL unnest(t.parents) AS p(tag)
        )
        SELECT ct.tag, ct.weight, d.dim FROM card_tags ct
        JOIN kept ON kept.tag = ct.tag
        JOIN tag_dims d ON d.tag = ct.tag
        WHERE ct.oracle_id = %s
    """, params).fetchall()
    #an empty result means one of TWO things, and card_has_attribution is what
    #tells them apart. either the attribution has never run here, and falling
    #back to the whole card beats silently muting the concept axis on every
    #search. or the picked line genuinely is not about anything, the normal state
    #of a keyword line: Gishath's "Vigilance, trample, haste" owns none of its
    #card's seven tags.
    #in that second case similar_from_lines reads the empty tag list and ranks
    #on rules text alone, which is what picking a keyword line is asking for
    if picked and not rows and not card_has_attribution(conn, oracle_id):
        return anchor_vector(conn, oracle_id, dropped)
    tags = [r["tag"] for r in rows]
    weights = [r["weight"] for r in rows]
    norm = math.sqrt(sum(w * w for w in weights))
    return tags, weights, norm, anchor_sparsevec(rows)


def anchor_sparsevec(rows):
    #the kept tags as a sparsevec literal, the shape card_tag_vecs is stored in,
    #so pgvector scores the candidates in one pass instead of aggregating the
    #45k card_tags postings one anchor reaches.
    #
    #ASCENDING dim order and repr() for the weights: postgres reorders the pairs
    #itself, but a float printed short would land a different float4 in the
    #vector than card_tags holds, and the two sides have to agree to the bit or
    #the badge and the tooltip disagree about the same pair.
    #
    #the anchor is built per request and never stored, which is the point: the
    #tag picker switches tags off, so only the CANDIDATE side can be baked
    pairs = sorted((r["dim"], float(r["weight"])) for r in rows)
    return "{" + ",".join(str(d) + ":" + repr(w) for d, w in pairs) + "}/" + str(TAG_VEC_WIDTH)


def anchor_chips(conn, oracle_id, dropped, picked=(), forced=()):
    #the tags a human TYPED on this card, rarest first. inherited ancestors stay
    #out: dropping the child takes the parent with it in anchor_vector anyway.
    #each chip carries WHY it is on or off. "off" is a tag the user clicked,
    #"aside" is one the picked lines simply aren't about
    rows = conn.execute("""
        SELECT ct.tag, t.description FROM card_tags ct
        JOIN tags t ON t.tag = ct.tag
        WHERE ct.oracle_id = %s AND NOT ct.inherited
        ORDER BY ct.weight DESC, ct.tag
    """, (oracle_id,)).fetchall()
    on_lines = None
    if picked and LINE_TAGS:
        on_lines = {r["tag"] for r in conn.execute("""
            SELECT DISTINCT lt.tag FROM line_tags lt
            JOIN lines l ON l.id = lt.line_id
            WHERE l.oracle_id = %s AND NOT l.whole AND l.line_text = ANY(%s)
        """, (oracle_id, list(picked))).fetchall()}
        #an empty set is a REAL answer: a keyword line owns no tags, so setting
        #every chip aside is right for it. falling back only when the attribution
        #has never run here, or Gishath's "Vigilance, trample, haste" leaves all
        #seven dinosaur tags lit as though they were about keywords
        if not on_lines and not card_has_attribution(conn, oracle_id):
            on_lines = None
    chips = []
    for r in rows:
        if r["tag"] in dropped:
            state = "off"
        elif on_lines is not None and r["tag"] not in on_lines:
            #"kept" counts like any live tag, it just wears its own look, so the
            #page shows the picker's guess and the correction to it
            state = "kept" if r["tag"] in forced else "aside"
        else:
            state = "on"
        chips.append({"tag": r["tag"], "description": r["description"], "state": state})
    return chips


def concept_between(conn, oracle_a, oracle_b, dropped=(), picked=(), forced=()):
    #EVERY control that narrowed the anchor's vector on the page applies here
    #too: dropped tags, picked lines, tags forced back on. the dropped tags alone
    #answered a line-picked search with a percent off the card's FULL tag set, a
    #number the page never printed.
    #
    #NONE AND 0 ARE DIFFERENT ANSWERS. none means the axis sat the round out for
    #want of an anchor vector, which is what a keyword line leaves behind, and
    #find_similar badges on rules text alone in that case: blending a zero in
    #would answer 50% about a card the page badged 100%. 0 means the axis is in
    #play and this card shares none of the anchor's concepts
    tags, weights, norm, avec = anchor_vector(conn, oracle_a, dropped, picked, forced)
    if not tags:
        return None
    #the same vector the results page scored this pair with, so the tooltip and
    #the badge cannot disagree. a card with no row has no tags at all
    row = conn.execute("""
        SELECT 1 - (vec <=> %s::sparsevec) AS raw FROM card_tag_vecs WHERE oracle_id = %s
    """, (avec, oracle_b)).fetchone()
    if row is None:
        return 0
    return concept_display(row["raw"])
