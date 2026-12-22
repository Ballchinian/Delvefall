import os
import math

from logic.boot import TAG_VEC_WIDTH
from logic.calibration import concept_display

BLEND = 0.5


#LINE_TAGS=0 switches the line to tag guesses off
LINE_TAGS = os.environ.get("LINE_TAGS", "1").strip().lower() not in ("0", "false", "off", "no", "")


def card_has_attribution(conn, oracle_id):
    return conn.execute("""
        SELECT 1 FROM line_tags lt JOIN lines l ON l.id = lt.line_id
        WHERE l.oracle_id = %s AND NOT l.whole LIMIT 1
    """, (oracle_id,)).fetchone() is not None


def anchor_vector(conn, oracle_id, dropped, picked=(), forced=()):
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
    #no rows means either the line has no tags or attribution never ran here, and only the second falls back
    if picked and not rows and not card_has_attribution(conn, oracle_id):
        return anchor_vector(conn, oracle_id, dropped)
    tags = [r["tag"] for r in rows]
    weights = [r["weight"] for r in rows]
    norm = math.sqrt(sum(w * w for w in weights))
    return tags, weights, norm, anchor_sparsevec(rows)


def anchor_sparsevec(rows):
    #repr, because a float printed short lands on a different float4 than card_tags holds
    pairs = sorted((r["dim"], float(r["weight"])) for r in rows)
    return "{" + ",".join(str(d) + ":" + repr(w) for d, w in pairs) + "}/" + str(TAG_VEC_WIDTH)


def anchor_chips(conn, oracle_id, dropped, picked=(), forced=()):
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
        if not on_lines and not card_has_attribution(conn, oracle_id):
            on_lines = None
    chips = []
    for r in rows:
        if r["tag"] in dropped:
            state = "off"
        elif on_lines is not None and r["tag"] not in on_lines:
            state = "kept" if r["tag"] in forced else "aside"
        else:
            state = "on"
        chips.append({"tag": r["tag"], "description": r["description"], "state": state})
    return chips


def concept_between(conn, oracle_a, oracle_b, dropped=(), picked=(), forced=()):
    #None means the card has no tags to compare, which is not the same as sharing none
    tags, weights, norm, avec = anchor_vector(conn, oracle_a, dropped, picked, forced)
    if not tags:
        return None
    row = conn.execute("""
        SELECT 1 - (vec <=> %s::sparsevec) AS raw FROM card_tag_vecs WHERE oracle_id = %s
    """, (avec, oracle_b)).fetchone()
    if row is None:
        return 0
    return concept_display(row["raw"])
