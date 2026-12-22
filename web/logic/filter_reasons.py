from mirror import EMBED_COL, line_weight, mech_display
from logic.currency import price_in, price_label
from logic.figures import salt_label

#---- user feedback: "a card is missing" / "this card shouldn't be here" ----

def best_sim(conn, anchor_id, other_id, picked):
    #the calibrated percent the results page prints next to the other card.
    #the winning pair is chosen by WEIGHTED similarity, exactly like the
    #ranking (a bare max would disagree with the page: boots and greaves
    #share near-identical Equip lines at raw .99 that the idf weighting
    #buries), and the number returned is that pair's real similarity. None
    #means the other card has no searchable lines at all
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
    #why the current filters hide this card, said in the user's language.
    #mirrors filter_sql condition by condition; an empty list means the
    #filters let the card through and something else explains its absence
    reasons = []
    if filters["colors"]:
        #the same three modes as filter_sql, each with its own words
        identity = set(card["color_identity"])
        picked = set(filters["colors"])
        shown = card["color_identity"] or "colorless"
        if filters["cmode"] == "exact" and identity != picked:
            reasons.append("its colour identity (" + shown + ") isn't exactly the colours you picked")
        elif filters["cmode"] == "include" and not picked <= identity:
            reasons.append("its colour identity (" + shown + ") doesn't include every colour you picked")
        elif filters["cmode"] == "atmost" and not identity <= picked:
            reasons.append("its colour identity (" + shown + ") doesn't fit the colours you picked")
    #the same currency the bounds filtered on, so the number quoted back is
    #the one the user was comparing against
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
    #salt, which this was SILENT about while filter_sql had bounded it: a
    #missing-card report whose card a salt bound hid came back "nothing hides it,
    #the model just scores it low" and was filed against the model. the review
    #queue is the training set, so a filter the diagnosis cannot see becomes a
    #labelled example that is wrong.
    #unvoted is not mild: a card nobody voted on fails both comparisons, so any
    #bound hides it, the same call price and filter_sql make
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
        #COMMANDER_SQL in python: can_command, or a legendary creature on the
        #front face. without can_command a legendary Vehicle with a printed power
        #read as hidden, and a real missing report was turned away with that
        tl = (card["type_line"] or "").split("//")[0].lower()
        if not card["can_command"] and ("legendary" not in tl or "creature" not in tl):
            reasons.append("it can't be a commander and \"commanders only\" is on")
    if filters["gc"] and card["game_changer"]:
        reasons.append("it's a game changer and \"hide game changers\" is on")
    if not filters["illegal"] and not card["legal_commander"]:
        reasons.append("it isn't commander-legal, and those stay hidden unless \"include illegal\" is ticked")
    return reasons
