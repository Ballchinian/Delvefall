import uuid

from flask import Blueprint, abort, render_template, request

from common.cards import clean_line
from db import pool
from logic.cards import CARD_FIELDS
from logic.currency import price_col, read_currency
from logic.decklist import DECK_MAX_CARDS, DECK_MAX_CHARS, parse_decklist
from logic.picked import json_body
from logic.sorting import focus_class
from logic.swaps import (SWAP_AXES, SWAP_DEFAULT, SWAP_GATE, SWAP_OFFER, SWAP_QUEUE, anchor_panel,
                         deck_colors, deck_swappable, swap_candidates, swap_card_json, swap_figure,
                         swap_queue)
from views.deck import deck_did, deck_hub, deck_identity

bp = Blueprint("swap", __name__)

def read_axis():
    #"price:asc" in one field, so a field can never be paired with another's direction
    goal = request.values.get("goal", "")
    if goal.count(":") == 1:
        f, d = goal.split(":")
        if (f, d) in SWAP_AXES:
            return f, d
    field = request.values.get("axis", SWAP_DEFAULT[0])
    direction = request.values.get("dir", "")
    if (field, direction) not in SWAP_AXES:
        direction = SWAP_DEFAULT[1] if field == SWAP_DEFAULT[0] else ""
    if (field, direction) not in SWAP_AXES:
        return SWAP_DEFAULT
    return field, direction


def read_deck_ids(raw):
    #checked before the uuid[] cast, which raises on anything else
    ids = []
    for s in (raw or [])[:DECK_MAX_CARDS]:
        try:
            ids.append(str(uuid.UUID(str(s))))
        except (ValueError, AttributeError, TypeError):
            continue
    return ids


@bp.route("/deck/swap", methods=["POST"])
def deck_swap():
    text = request.form.get("list", "")
    field, direction = read_axis()
    ids, missing, copies = parse_decklist(text)
    if not ids:
        return deck_hub(error=("None of those lines matched a card." if text.strip()
                               else "Paste a decklist first."),
                        pasted=text[:DECK_MAX_CHARS], missing=missing)
    cur = read_currency()
    with pool.connection() as conn:
        cards = deck_swappable(conn, ids, cur)
        colors = deck_colors(conn, ids)
    queue = []
    for c in swap_queue(cards, field, direction):
        row = swap_card_json(c, cur)
        row["figure"] = swap_figure(c, field, cur) or ""
        queue.append(row)
    name, commander = deck_identity()
    return render_template("deck/swap.html", queue=queue, deck_ids=[str(i) for i in ids],
                           colors=colors, axis=field, direction=direction,
                           focus=focus_class(field),
                           goal=SWAP_AXES[(field, direction)]["goal"],
                           cur=cur,
                           deck_name=name, commander=commander, batch=SWAP_QUEUE,
                           offer=SWAP_OFFER,
                           pasted=text[:DECK_MAX_CHARS],
                           did=deck_did())


@bp.route("/deck/swap/cards", methods=["POST"])
def deck_swap_cards():
    #on demand, because a whole queue is most of a second of database work
    body = json_body()
    field, direction = read_axis()
    if (body.get("axis"), body.get("dir")) in SWAP_AXES:
        field, direction = body["axis"], body["dir"]
    deck_ids = read_deck_ids(body.get("deck"))
    try:
        oid = str(uuid.UUID(str(body.get("card"))))
    except (ValueError, AttributeError, TypeError):
        abort(400)
    colors = body.get("colors")
    if colors is not None:
        colors = "".join(ch for ch in str(colors).upper() if ch in "WUBRG")
    picked_idx = set()
    lines = body.get("lines")
    for x in (lines if isinstance(lines, list) else [])[:40]:
        x = str(x).strip()
        if x.isascii() and x.lstrip("-").isdigit():
            picked_idx.add(int(x))

    def tags(key):
        v = body.get(key)
        return [str(x)[:120] for x in v][:60] if isinstance(v, list) else []
    dropped, forced = tags("notags"), tags("yestags")

    cur = read_currency()
    with pool.connection() as conn:
        #aliased c because price_col names its columns that way
        row = conn.execute("SELECT " + ", ".join("c." + f for f in CARD_FIELDS.split(", ")) +
                           ", c.cmc, " + price_col(cur) +
                           " AS price FROM cards c WHERE c.oracle_id = %s",
                           (oid,)).fetchone()
        if row is None:
            abort(404)
        card = dict(row)
        panel = anchor_panel(conn, card, cur, picked_idx, dropped, forced, mode="swap")
        #isascii first, as in read_picked
        picked = [l["text"] for l in panel["card_lines"] if l["selected"]]
        picked = [clean_line(t, card["name"]) for t in picked]
        cards, offband, mv = swap_candidates(conn, card, deck_ids, colors, field, direction,
                                             currency=cur, picked=picked, dropped=dropped, forced=forced)
    return {"cards": cards, "gate": SWAP_GATE, "axis": field, "dir": direction,
            "offband": offband,
            "mv_lo": None if mv[0] is None else int(mv[0]),
            "mv_hi": None if mv[1] is None else int(mv[1]),
            "panel": render_template("partials/anchorcard.html", **panel)}
