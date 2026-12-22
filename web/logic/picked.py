from flask import request

from mirror import clean_line


def json_body():
    #a posted json OBJECT, or {}. get_json can hand back a list, a string or a
    #number, and `or {}` rescues only the falsy ones: [1, 2] reached body.get
    #and was a 500
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def read_picked():
    #the lines param holds indexes into the searched card's rules text, like
    #"0,2" for the first and third line, set by clicking lines on the page.
    #
    #isascii() BEFORE isdigit(): "²".isdigit() is True and int("²") raises, so
    #?lines=² was a 500 on the search page
    picked = set()
    for part in request.args.get("lines", "").split(","):
        part = part.strip()
        if part.isascii() and part.isdigit():
            picked.add(int(part))
    return picked


def read_dropped():
    #the notags param holds tag slugs the user switched off on the page, like
    #"donate-token,modal". dropped rather than kept on purpose: the default
    #(the whole card) needs no param at all, shared urls stay short, and a
    #card that picks up a new community tag tomorrow gets it included instead
    #of silently excluded by yesterday's list
    dropped = set()
    for part in request.args.get("notags", "").split(","):
        part = part.strip()
        if part:
            dropped.add(part)
    return dropped


def read_forced():
    #the yestags param is the mirror of notags: tags the line picker set aside
    #that the user put back by hand. attribution is inference, so it will drop
    #a tag it shouldn't now and then, and without this the only way back is to
    #unpick the line and lose the whole narrowing
    forced = set()
    for part in request.args.get("yestags", "").split(","):
        part = part.strip()
        if part:
            forced.add(part)
    return forced


def build_lines(card, picked_idx):
    #the searched card's rules text as individual lines for the line picker.
    #searchable means the cleaned line is real text that lives in the lines
    #table (reminder-only lines clean down to nothing and cant be picked).
    #returns the display list and the cleaned texts of the picked lines
    shown = []
    picked = []
    for idx, raw in enumerate(card["oracle_text"].split("\n")):
        cleaned = clean_line(raw, card["name"])
        searchable = len(cleaned) >= 3
        selected = searchable and idx in picked_idx
        if selected:
            picked.append(cleaned)
        shown.append({"idx": idx, "text": raw, "searchable": searchable, "selected": selected})
    return shown, picked
