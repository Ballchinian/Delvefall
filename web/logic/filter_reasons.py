from common.embedding import EMBED_COL
from common.percent import line_weight
from logic.calibration import mech_display
from logic.currency import price_in, price_label
from logic.figures import salt_label


def best_sim(conn, anchor_id, other_id, picked):
    #the best pair is picked by weight, as the ranking does, and its real similarity is returned
    sql = """
        SELECT 1 - (a.""" + EMBED_COL + """ <=> b.""" + EMBED_COL + """) AS sim,
               coalesce(s.count, 1) AS count
        FROM lines a
        JOIN lines b ON b.oracle_id = %s AND NOT b.whole AND b.""" + EMBED_COL + """ IS NOT NULL
        LEFT JOIN line_stats s ON s.line_text = a.line_text
        WHERE a.oracle_id = %s AND NOT a.whole AND a.""" + EMBED_COL + """ IS NOT NULL
    """
    params = [other_id, anchor_id]
    if picked:
        sql += " AND a.line_text = ANY(%s)"
        params.append(list(picked))
    best = None
    for r in conn.execute(sql, params):
        weighted = line_weight(r["count"]) * r["sim"]
        if best is None or weighted > best[0]:
            best = (weighted, r["sim"])
    if best is None:
        return None
    return mech_display(best[1])


def filter_reasons(card, filters):
    #mirrors filter_sql condition by condition
    reasons = []
    if filters["colors"]:
        identity = set(card["color_identity"])
        picked = set(filters["colors"])
        shown = card["color_identity"] or "colorless"
        if filters["cmode"] == "exact" and identity != picked:
            reasons.append("its colour identity (" + shown + ") isn't exactly the colours you picked")
        elif filters["cmode"] == "include" and not picked <= identity:
            reasons.append("its colour identity (" + shown + ") doesn't include every colour you picked")
        elif filters["cmode"] == "atmost" and not identity <= picked:
            reasons.append("its colour identity (" + shown + ") doesn't fit the colours you picked")
    cur = filters.get("cur", "usd")
    price = price_in(card, cur)
    if (filters["pmin"] is not None or filters["pmax"] is not None) and price is None:
        reasons.append("it has no listed price, and any price filter hides unpriced cards")
    elif filters["pmin"] is not None and price < filters["pmin"]:
        reasons.append("its price (" + price_label(card, cur) + ") is under your minimum")
    elif filters["pmax"] is not None and price > filters["pmax"]:
        reasons.append("its price (" + price_label(card, cur) + ") is over your maximum")
    if filters["mvmin"] is not None and float(card["cmc"]) < filters["mvmin"]:
        reasons.append("its mana value (" + str(card["cmc"]) + ") is under your minimum")
    if filters["mvmax"] is not None and float(card["cmc"]) > filters["mvmax"]:
        reasons.append("its mana value (" + str(card["cmc"]) + ") is over your maximum")
    #a card nobody voted on fails any salt bound
    salt = None if card["salt"] is None else float(card["salt"])
    if (filters["smin"] is not None or filters["smax"] is not None) and salt is None:
        reasons.append("nobody has voted on how salty it is, and any salt filter hides unvoted cards")
    elif filters["smin"] is not None and salt < filters["smin"]:
        reasons.append("its salt (" + salt_label(salt) + ") is under your minimum")
    elif filters["smax"] is not None and salt > filters["smax"]:
        reasons.append("its salt (" + salt_label(salt) + ") is over your maximum")
    if filters["types"]:
        tl = (card["type_line"] or "").lower()
        if not any(t.lower() in tl for t in filters["types"]):
            reasons.append("its type line doesn't include " + " or ".join(filters["types"]))
    if filters["cmdr"]:
        #COMMANDER_SQL in python
        tl = (card["type_line"] or "").split("//")[0].lower()
        if not card["can_command"] and ("legendary" not in tl or "creature" not in tl):
            reasons.append("it can't be a commander and \"commanders only\" is on")
    if filters["gc"] and card["game_changer"]:
        reasons.append("it's a game changer and \"hide game changers\" is on")
    if not filters["illegal"] and not card["legal_commander"]:
        reasons.append("it isn't commander-legal, and those stay hidden unless \"include illegal\" is ticked")
    return reasons
