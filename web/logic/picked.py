from flask import request

from common.cards import clean_line


def json_body():
    #get_json can return a list or a number, which has no .get
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def read_picked():
    #isascii first: "²".isdigit() is True and int("²") raises
    picked = set()
    for part in request.args.get("lines", "").split(","):
        part = part.strip()
        if part.isascii() and part.isdigit():
            picked.add(int(part))
    return picked


def read_dropped():
    #the tags switched off, not the ones kept, so a tag added tomorrow is included in a shared link
    dropped = set()
    for part in request.args.get("notags", "").split(","):
        part = part.strip()
        if part:
            dropped.add(part)
    return dropped


def read_forced():
    forced = set()
    for part in request.args.get("yestags", "").split(","):
        part = part.strip()
        if part:
            forced.add(part)
    return forced


def build_lines(card, picked_idx):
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
