import uuid

from flask import Blueprint, abort, render_template, request

from db import pool
from mirror import clean_line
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
    #falls back to the default rather than erroring: an unknown field is a stale
    #link, not an attack.
    #
    #a "goal" of "price:asc" says it in ONE field, which is what the modes picker
    #sends: "cheaper" is a field AND a direction, and two dropdowns would allow
    #"price" and "newer". the pair is still accepted, every link sending it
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
    #the deck the page is holding, back from the browser. validated as uuids
    #and capped, because it arrives as user input and goes into a uuid[] cast:
    #a bad value would be a 500 rather than a wrong answer, but a 500 is still
    #a page someone sees
    ids = []
    for s in (raw or [])[:DECK_MAX_CARDS]:
        try:
            ids.append(str(uuid.UUID(str(s))))
        except (ValueError, AttributeError, TypeError):
            continue
    return ids


@bp.route("/deck/swap", methods=["POST"])
def deck_swap():
    #the same pasted list as /deck/read, walked card by card instead of read
    #in one go. nothing is stored here either: the page carries the deck in the
    #browser and every request states its own deck, so there is no session to
    #resume and nothing to clean up. that is the same promise the lens made,
    #and it is the reason this can stay a lens rather than becoming a builder
    text = request.form.get("list", "")
    field, direction = read_axis()
    ids, missing, copies = parse_decklist(text)
    if not ids:
        #through deck_hub like the other two, rather than rendering hub.html
        #here. building the front door inline instead means a second board
        #lookup and a second set of arguments that can quietly stop matching the
        #function whose whole job is that an error state never drifts into
        #looking like a different page
        return deck_hub(error=("None of those lines matched a card." if text.strip()
                               else "Paste a decklist first."),
                        pasted=text[:DECK_MAX_CHARS], missing=missing)
    cur = read_currency()
    with pool.connection() as conn:
        cards = deck_swappable(conn, ids, cur)
        colors = deck_colors(conn, ids)
    #flattened here rather than picked apart in the template: the page hands
    #the whole queue to the browser as json, and building that out of five
    #jinja map() filters was a second place for the field names to drift
    queue = []
    for c in swap_queue(cards, field, direction):
        #the same shape a candidate arrives in, so the card leaving is drawn by
        #the same code that draws the ones that could replace it. no anchor: it
        #IS the anchor, and a card compared against itself says nothing
        row = swap_card_json(c, cur)
        row["figure"] = swap_figure(c, field, cur) or ""
        queue.append(row)
    name, commander = deck_identity()
    return render_template("deck/swap.html", queue=queue, deck_ids=[str(i) for i in ids],
                           colors=colors, axis=field, direction=direction,
                           #the axis IS the chosen stat here, so the page inks
                           #the figure it is moving and greys the other three.
                           #never the badge: the match percent on a candidate is
                           #the gate it cleared, not the thing being improved
                           focus=focus_class(field),
                           goal=SWAP_AXES[(field, direction)]["goal"],
                           #neither count nor the unmatched lines are drawn here:
                           #this page walks cards, and both were settled on the
                           #page before it
                           cur=cur,
                           deck_name=name, commander=commander, batch=SWAP_QUEUE,
                           offer=SWAP_OFFER,
                           pasted=text[:DECK_MAX_CHARS],
                           #which saved deck this is, so every swap made here
                           #writes itself onto the deck it belongs to rather
                           #than onto whichever entry holds a matching list
                           did=deck_did())


@bp.route("/deck/swap/cards", methods=["POST"])
def deck_swap_cards():
    #one card's replacements, asked for as the user reaches it. computed on
    #demand rather than for the whole queue up front: twelve nearest neighbour
    #walks to open a page is most of a second of database for eleven cards the
    #user may never scroll to, and they can be fetched while the current one is
    #being read instead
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
    #the two pickers' answers, in the same shapes /search reads off its url.
    #lines arrive as INDEXES, exactly like ?lines=0,2 does, so the browser never
    #has to send a rules line back to us and build_lines stays the one place
    #that turns an index into the text the tables are keyed on
    #isascii() for the reason read_picked gives, and a list checked for, since a
    #posted object would not slice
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
        #aliased c because price_col hands back a c-qualified column name, so
        #every query reading a price has to call the table the same thing.
        #the full CARD_FIELDS rather than the numbers a verdict needs, the panel
        #above the suggestions being the same one /search draws
        row = conn.execute("SELECT " + ", ".join("c." + f for f in CARD_FIELDS.split(", ")) +
                           ", c.cmc, " + price_col(cur) +
                           " AS price FROM cards c WHERE c.oracle_id = %s",
                           (oid,)).fetchone()
        if row is None:
            abort(404)
        card = dict(row)
        panel = anchor_panel(conn, card, cur, picked_idx, dropped, forced, mode="swap")
        #the TEXTS the picker resolved to, which is what the line table is keyed
        #on. read back out of anchor_panel rather than done twice
        picked = [l["text"] for l in panel["card_lines"] if l["selected"]]
        picked = [clean_line(t, card["name"]) for t in picked]
        cards, offband, mv = swap_candidates(conn, card, deck_ids, colors, field, direction,
                                             currency=cur, picked=picked, dropped=dropped, forced=forced)
    #an empty list is a REAL answer, not a miss, so it comes back as one.
    #
    #the panel rides back as RENDERED HTML, never as data the browser rebuilds,
    #which keeps partials/anchorcard.html the only description of this card
    #anywhere. offband and mv let the page name the cards held back for their cost
    #rather than printing a number nobody can check
    return {"cards": cards, "gate": SWAP_GATE, "axis": field, "dir": direction,
            "offband": offband,
            "mv_lo": None if mv[0] is None else int(mv[0]),
            "mv_hi": None if mv[1] is None else int(mv[1]),
            "panel": render_template("partials/anchorcard.html", **panel)}
