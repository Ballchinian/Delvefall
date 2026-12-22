import re

from flask import request

from logic.cards import CARD_TYPES
from logic.currency import price_col, read_currency
from logic.scryfall_syntax import compile_fq


def read_filters():
    f = {"errors": []}
    #the color checkboxes arrive as repeated params like colors=W&colors=U.
    #only real color letters get through, which matters because they end up
    #inside a regex below
    letters = ""
    for c in request.args.getlist("colors"):
        if len(c) == 1 and c in "WUBRG" and c not in letters:
            letters += c
    f["colors"] = letters
    #how the picked colors apply: at most (fits within, the deckbuilding
    #question, and the only behaviour before the mode existed), exactly
    #these, or including these
    mode = request.args.get("cmode", "")
    f["cmode"] = mode if mode in ("exact", "include") else "atmost"
    f["pmin"] = read_number("pmin", "minimum price", f["errors"])
    f["pmax"] = read_number("pmax", "maximum price", f["errors"])
    f["mvmin"] = read_number("mvmin", "minimum mana value", f["errors"])
    f["mvmax"] = read_number("mvmax", "maximum mana value", f["errors"])
    f["smin"] = read_number("smin", "minimum salt", f["errors"])
    f["smax"] = read_number("smax", "maximum salt", f["errors"])
    #an inverted range matches nothing, and an empty page with no explanation
    #reads as the site breaking rather than as the bounds disagreeing. the filter
    #still applies exactly as typed, the page just says why nothing can match
    if f["pmin"] is not None and f["pmax"] is not None and f["pmin"] > f["pmax"]:
        f["errors"].append("your minimum price is above your maximum, so no card can fit between them")
    if f["mvmin"] is not None and f["mvmax"] is not None and f["mvmin"] > f["mvmax"]:
        f["errors"].append("your minimum mana value is above your maximum, so no card can fit between them")
    if f["smin"] is not None and f["smax"] is not None and f["smin"] > f["smax"]:
        f["errors"].append("your minimum salt is above your maximum, so no card can fit between them")
    #any of the picked types matches: an Artifact Creature answers to
    #Artifact, to Creature, and to both together. the whitelist stands in
    #for escaping, nothing else reaches the ILIKE patterns
    f["types"] = [t for t in request.args.getlist("type") if t in CARD_TYPES]
    f["cmdr"] = request.args.get("cmdr") == "1"
    f["gc"] = request.args.get("gc") == "1"
    #most visitors are commander players, so cards that arent legal stay hidden
    #unless this asks for them
    f["illegal"] = request.args.get("illegal") == "1"
    #which currency the price bounds (and the filter box's bare price) mean
    f["cur"] = read_currency()
    #the filter box rides in as fq, compiled here so every page that reads
    #filters understands it. it stacks with the widgets (both apply)
    f["fq_sql"], f["fq_params"] = compile_fq(request.args.get("fq", ""), f["cur"])
    return f


def read_number(name, label, errors):
    #a number box's value, None when empty. junk (a doctored url, pasted text)
    #is named on the page rather than dropped, so a filter that "didn't work"
    #says what was ignored.
    #
    #digit shaped rather than whatever float() swallows: float() also takes
    #"nan", "inf" and "1e400". nan is the dangerous one, it compares false
    #against every row AND against the min>max check below, so the page comes
    #back empty with nothing said and why_hidden then calls the card unfiltered.
    #the same shape FQ_TOKEN reads, so usd>=5 and the price box agree on a number
    s = request.args.get(name, "").strip()
    if not s:
        return None
    if not re.fullmatch(r"\d+(?:\.\d+)?", s):
        errors.append('"' + s + '" is not a number, so your ' + label + ' was ignored')
        return None
    return float(s)


#who can lead a deck, in one place, because two pages ask and a rule enforced in
#one of them is not a rule: the "commanders only" filter and the deck lens's
#"who's the commander?" picker.
#
#`can_command` is computed at ingest by common/cards.can_command, which is the
#only side that can see a card's PRINTED POWER: since 2025 a legendary Vehicle or
#Spacecraft with one can be a commander, and the type line alone cannot tell The
#Eternity Elevator apart from the seven spacecraft that can.
#
#the OR is a safety net and stays: a database whose ingest has not run since the
#column landed reads false everywhere, and this keeps the old answer rather than
#emptying the picker. front face only, always, because a transform card's type
#line carries both and only the front decides.
#
#%% like SALT_BASIC_SQL, and for the same reason: this is spliced into queries
#that carry parameters, so psycopg reads a lone % as a placeholder
COMMANDER_SQL = ("(c.can_command OR (split_part(c.type_line, '//', 1) ILIKE '%%Legendary%%'"
                 " AND split_part(c.type_line, '//', 1) ILIKE '%%Creature%%'))")


def filter_sql(filters):
    #turns the filters into conditions on the cards table. returns a snippet
    #starting with AND so it glues straight onto the candidate query, plus
    #its parameters. filtering inside that query matters: the LIMIT applies
    #after the filter, so narrow searches dig deeper into the rankings
    #instead of cutting down an already cut off list
    where = ""
    params = []
    if filters["colors"]:
        #three readings of a color pick, the mode select decides. safe to
        #build into a regex/pattern because read_filters only lets WUBRG
        #through. "at most" is fits-within, like deckbuilding: every letter
        #of the card's identity must be one of the picked colors, and
        #colorless always fits. "including" wants every picked color
        #present, extras welcome. "exactly" is both at once, said as two
        #conditions so nothing rests on the stored letter order
        if filters["cmode"] in ("atmost", "exact"):
            where += " AND c.color_identity ~ %s"
            params.append("^[" + filters["colors"] + "]*$")
        if filters["cmode"] in ("include", "exact"):
            for letter in filters["colors"]:
                where += " AND c.color_identity LIKE %s"
                params.append("%" + letter + "%")
    #the bounds compare in whichever currency the toggle shows, so what you
    #filter on is always the number printed under the cards
    pcol = price_col(filters.get("cur", "usd"))
    if filters["pmin"] is not None:
        where += " AND " + pcol + " >= %s"
        params.append(filters["pmin"])
    if filters["pmax"] is not None:
        #cards with no known price fail both comparisons, so any price filter
        #quietly drops them, which is what a budget search wants
        where += " AND " + pcol + " <= %s"
        params.append(filters["pmax"])
    if filters["mvmin"] is not None:
        where += " AND c.cmc >= %s"
        params.append(filters["mvmin"])
    if filters["mvmax"] is not None:
        where += " AND c.cmc <= %s"
        params.append(filters["mvmax"])
    #salt behaves exactly like price: a card nobody voted on fails both
    #comparisons, so any salt bound quietly drops the ~250 cards with no
    #score. that is the right answer for a minimum ("show me salty cards")
    #and a defensible one for a maximum, since an unvoted card is unproven
    #rather than known-mild. the widget's tooltip says so
    if filters["smin"] is not None:
        where += " AND c.salt >= %s"
        params.append(filters["smin"])
    if filters["smax"] is not None:
        where += " AND c.salt <= %s"
        params.append(filters["smax"])
    if filters["types"]:
        #any picked type matches, so an Artifact Creature shows up whether
        #Artifact, Creature or both are ticked
        where += " AND c.type_line ILIKE ANY(%s)"
        params.append(["%" + t + "%" for t in filters["types"]])
    if filters["cmdr"]:
        where += " AND " + COMMANDER_SQL
    if filters["gc"]:
        where += " AND NOT c.game_changer"
    if not filters["illegal"]:
        where += " AND c.legal_commander"
    if filters.get("fq_sql"):
        #the compiled filter box, one boolean expression over the cards row
        where += " AND (" + filters["fq_sql"] + ")"
        params.extend(filters["fq_params"])
    return where, params
