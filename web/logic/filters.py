import re

from flask import request

from logic.cards import CARD_TYPES
from logic.currency import price_col, read_currency
from logic.scryfall_syntax import compile_fq


def read_filters():
    f = {"errors": []}
    #these end up inside a regex, so only real colour letters get through
    letters = ""
    for c in request.args.getlist("colors"):
        if len(c) == 1 and c in "WUBRG" and c not in letters:
            letters += c
    f["colors"] = letters
    mode = request.args.get("cmode", "")
    f["cmode"] = mode if mode in ("exact", "include") else "atmost"
    f["pmin"] = read_number("pmin", "minimum price", f["errors"])
    f["pmax"] = read_number("pmax", "maximum price", f["errors"])
    f["mvmin"] = read_number("mvmin", "minimum mana value", f["errors"])
    f["mvmax"] = read_number("mvmax", "maximum mana value", f["errors"])
    f["smin"] = read_number("smin", "minimum salt", f["errors"])
    f["smax"] = read_number("smax", "maximum salt", f["errors"])
    if f["pmin"] is not None and f["pmax"] is not None and f["pmin"] > f["pmax"]:
        f["errors"].append("your minimum price is above your maximum, so no card can fit between them")
    if f["mvmin"] is not None and f["mvmax"] is not None and f["mvmin"] > f["mvmax"]:
        f["errors"].append("your minimum mana value is above your maximum, so no card can fit between them")
    if f["smin"] is not None and f["smax"] is not None and f["smin"] > f["smax"]:
        f["errors"].append("your minimum salt is above your maximum, so no card can fit between them")
    f["types"] = [t for t in request.args.getlist("type") if t in CARD_TYPES]
    f["cmdr"] = request.args.get("cmdr") == "1"
    f["gc"] = request.args.get("gc") == "1"
    f["illegal"] = request.args.get("illegal") == "1"
    f["cur"] = read_currency()
    f["fq_sql"], f["fq_params"] = compile_fq(request.args.get("fq", ""), f["cur"])
    return f


def read_number(name, label, errors):
    #float() also accepts "nan", which matches no card and gives no reason why
    s = request.args.get(name, "").strip()
    if not s:
        return None
    if not re.fullmatch(r"\d+(?:\.\d+)?", s):
        errors.append('"' + s + '" is not a number, so your ' + label + ' was ignored')
        return None
    return float(s)


#can_command is false everywhere until an ingest has run. %% because psycopg reads % as a placeholder
COMMANDER_SQL = ("(c.can_command OR (split_part(c.type_line, '//', 1) ILIKE '%%Legendary%%'"
                 " AND split_part(c.type_line, '//', 1) ILIKE '%%Creature%%'))")


def filter_sql(filters):
    where = ""
    params = []
    if filters["colors"]:
        #safe to build into sql only because read_filters lets nothing but WUBRG through
        if filters["cmode"] in ("atmost", "exact"):
            where += " AND c.color_identity ~ %s"
            params.append("^[" + filters["colors"] + "]*$")
        if filters["cmode"] in ("include", "exact"):
            for letter in filters["colors"]:
                where += " AND c.color_identity LIKE %s"
                params.append("%" + letter + "%")
    pcol = price_col(filters.get("cur", "usd"))
    if filters["pmin"] is not None:
        where += " AND " + pcol + " >= %s"
        params.append(filters["pmin"])
    if filters["pmax"] is not None:
        #a card with no price or no votes fails every bound
        where += " AND " + pcol + " <= %s"
        params.append(filters["pmax"])
    if filters["mvmin"] is not None:
        where += " AND c.cmc >= %s"
        params.append(filters["mvmin"])
    if filters["mvmax"] is not None:
        where += " AND c.cmc <= %s"
        params.append(filters["mvmax"])
    if filters["smin"] is not None:
        where += " AND c.salt >= %s"
        params.append(filters["smin"])
    if filters["smax"] is not None:
        where += " AND c.salt <= %s"
        params.append(filters["smax"])
    if filters["types"]:
        where += " AND c.type_line ILIKE ANY(%s)"
        params.append(["%" + t + "%" for t in filters["types"]])
    if filters["cmdr"]:
        where += " AND " + COMMANDER_SQL
    if filters["gc"]:
        where += " AND NOT c.game_changer"
    if not filters["illegal"]:
        where += " AND c.legal_commander"
    if filters.get("fq_sql"):
        where += " AND (" + filters["fq_sql"] + ")"
        params.extend(filters["fq_params"])
    return where, params
