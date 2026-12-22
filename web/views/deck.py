from flask import Blueprint, redirect, render_template, request

from db import pool
from visitors import client_ip, visitor_token
from logic.cards import find_card, sideways
from logic.commanders import commander_pair, deck_leaders, header_pair, leader_picker
from logic.currency import CURRENCY_LABELS, price_label, read_currency
from logic.deck_figures import DECK_SECTION, deck_panels, deck_salt, deck_uniqueness, originality_of
from logic.deck_import import import_allowed, import_site, import_token
from logic.deck_standing import DECK_MIN_FOR_RANK, deck_metrics
from logic.decklist import DECK_MAX_CHARS, parse_commanders, parse_decklist
from logic.figures import age_label, rank_label, salt_label
from logic.picked import json_body
from logic.precon_board import precon_board
from logic.precon_metrics import PRECON_ERAS, PRECON_METRICS

bp = Blueprint("deck", __name__)


@bp.route("/deck")
def deck():
    return deck_hub()


def deck_hub(error=None, pasted="", url="", missing=None):
    board = precon_board()
    return render_template("deck/hub.html", deck_count=len(board),
                           example=board[0] if board else None,
                           error=error, pasted=pasted, url=url, missing=missing)


def deck_identity():
    #every form carries this, because there is no session to keep it in
    commander = " ".join(request.form.get("commander", "").split())[:200]
    name = " ".join(request.form.get("name", "").split())[:200]
    return (name or commander), commander


def deck_did():
    #the id of a deck saved in the visitor's browser. stripped because it is echoed into html
    return "".join(c for c in request.form.get("did", "")[:64]
                   if c.isalnum())


def deck_cards(conn, oracle_ids, currency):
    try:
        rows = conn.execute("""
            SELECT oracle_id, name, type_line, layout, image, image_back,
                   scryfall_uri, price_usd, price_eur, edhrec_rank, salt,
                   released_at
            FROM cards WHERE oracle_id = ANY(%s::uuid[])
            ORDER BY name
        """, ([str(o) for o in oracle_ids],)).fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        c = dict(r)
        c["sideways"] = sideways(c["layout"], c["type_line"])
        c["flip"] = c["layout"] == "flip"
        c["price_label"] = price_label(c, currency)
        c["rank_label"] = rank_label(c["edhrec_rank"])
        c["salt_label"] = salt_label(None if c["salt"] is None else float(c["salt"]))
        c["age_label"] = age_label(c["released_at"])
        out.append(c)
    return out


def deck_names(conn, oracle_ids):
    try:
        return [r["name"] for r in conn.execute(
            "SELECT name FROM cards WHERE oracle_id = ANY(%s::uuid[]) ORDER BY name",
            ([str(o) for o in oracle_ids],)).fetchall()]
    except Exception:
        return []


#these pages have no address of their own, so a back button or shared link gets the front door
@bp.route("/deck/open", methods=["GET"])
@bp.route("/deck/read", methods=["GET"])
@bp.route("/deck/swap", methods=["GET"])
@bp.route("/deck/view", methods=["GET"])
def deck_post_only():
    return redirect("/deck")


@bp.route("/deck/open", methods=["POST"])
def deck_open():
    text = request.form.get("list", "")
    url = request.form.get("url", "").strip()
    name, commander = deck_identity()
    if url:
        site = import_site(url)
        if not site:
            return deck_hub(error="That doesn't look like an Archidekt or Moxfield deck "
                                  "link. They look like archidekt.com/decks/1234567 and "
                                  "moxfield.com/decks/aBcDeFgH.", url=url)
        if not import_allowed(import_token()):
            return deck_hub(error="Too many deck imports just now, so we're giving "
                                  "them a rest. Try again in a minute, or paste the "
                                  "list below and carry on.", url=url)
        try:
            text, found, deck_name = site["fetch"](site["id"])
        except Exception:
            return deck_hub(error="Couldn't fetch that deck from " + site["name"] + ". It "
                                  "may be private, or they may be having a moment. "
                                  "Pasting the list below always works.", url=url)
        #only fills in the picker, so a wrong guess is one click to fix
        commander = commander or (found[0] if found else "")
        if not name and len(found) == 2:
            name = " + ".join(found)
        name = name or commander or deck_name
    if not text.strip():
        return deck_hub(error="Paste a decklist, or give an Archidekt or Moxfield link.")

    ids, missing, copies = parse_decklist(text)
    if not ids:
        return deck_hub(error="None of those lines matched a card.",
                        pasted=text[:DECK_MAX_CHARS], url=url, missing=missing)
    if request.form.get("seen"):
        missing = []
    with pool.connection() as conn:
        rows = deck_leaders(conn, ids)
        if not commander:
            pair = header_pair(parse_commanders(text), rows) or commander_pair(rows)
            if pair:
                commander = pair[0]
                if len(pair) == 2:
                    name = name or " + ".join(pair)
        picker = leader_picker(rows) or [{"name": n, "mates": []}
                                         for n in deck_names(conn, ids)]
    name = name or commander
    return render_template("deck/modes.html", pasted=text[:DECK_MAX_CHARS],
                           did=deck_did(),
                           matched=copies, missing=missing,
                           deck_name=name, commander=commander, picker=picker)


@bp.route("/deck/view", methods=["POST"])
def deck_view():
    #swaps never reach the server, so the browser fills in what changed
    text = request.form.get("list", "")
    ids, missing, copies = parse_decklist(text)
    if not ids:
        return deck_hub(error=("None of those lines matched a card." if text.strip()
                               else "Paste a decklist first."),
                        pasted=text[:DECK_MAX_CHARS], missing=missing)
    cur = read_currency()
    name, commander = deck_identity()
    with pool.connection() as conn:
        cards = deck_cards(conn, ids, cur)
    return render_template("deck/view.html", cards=cards,
                           section=DECK_SECTION,
                           deck_name=name,
                           commander=commander, pasted=text[:DECK_MAX_CHARS],
                           did=deck_did())


def read_deck_era():
    want = request.values.get("era", "all")
    return next((e for e in PRECON_ERAS if e[0] == want), PRECON_ERAS[0])


@bp.route("/deck/read", methods=["POST"])
def deck_read():
    text = request.form.get("list", "")
    ids, missing, copies = parse_decklist(text)
    if not ids:
        return deck_hub(error=("None of those lines matched a card." if text.strip()
                               else "Paste a decklist first."),
                        missing=missing, pasted=text[:DECK_MAX_CHARS])

    cur = read_currency()
    name, commander = deck_identity()
    scored = deck_uniqueness(ids)

    board = precon_board(cur)
    era = read_deck_era()
    _, _, era_lo, era_hi = era
    if era_lo is not None:
        board = [r for r in board
                 if r["release_date"] and era_lo <= r["release_date"].year <= era_hi]
    ranked = len(scored) >= DECK_MIN_FOR_RANK

    panels = []
    if ranked:
        #before a connection is held: four requests each waiting for a second one would block for good
        salt = deck_salt(ids)
        with pool.connection() as conn:
            figures = deck_metrics(conn, ids, cur)
            figures["original"] = originality_of(scored)
            figures["salt"] = salt
            figures["played"] = figures.get("play_median")
            figures["age"] = figures.get("age_mean")
            panels = deck_panels(conn, ids, figures, board, cur)

    swaps = {}
    for p in panels:
        for d, r in p["readings"].items():
            if r["swap"]:
                swaps[r["sort_key"]] = r["swap"]
    return render_template("deck/read.html", panels=panels, opened=PRECON_METRICS[0]["key"],
                           #copies here, and different nonland cards in `counted`
                           counted=len(scored), matched=copies, missing=missing,
                           total=len(board), ranked=ranked, min_cards=DECK_MIN_FOR_RANK,
                           cur=cur, deck_name=name, commander=commander, swaps=swaps,
                           section=DECK_SECTION,
                           did=deck_did(),
                           cur_post=True, cur_labels=CURRENCY_LABELS,
                           #only here: on a precon's own page the cut could remove that precon
                           eras=PRECON_ERAS, era=era[0],
                           pasted=text[:DECK_MAX_CHARS])


@bp.route("/deck/found", methods=["POST"])
def deck_found():
    body = json_body()
    raw = " ".join(str(body.get("raw", "")).split())[:200]
    want = " ".join(str(body.get("name", "")).split())[:200]
    if not want:
        return {"ok": False, "msg": "Pick a card first."}
    card = find_card(want)
    if card is None:
        return {"ok": False, "msg": 'No card called "' + want + '", check the spelling?'}
    try:
        ip = visitor_token(client_ip())
        with pool.connection() as conn:
            #anyone can post here, so this is the only limit
            recent = conn.execute("""SELECT count(*) AS n FROM feedback
                                     WHERE ip = %s AND ip <> ''
                                       AND created_at > now() - interval '1 hour'""",
                                  (ip,)).fetchone()["n"]
            if recent < 40:
                conn.execute("""INSERT INTO feedback (kind, anchor_id, anchor_name, reason, ip)
                                VALUES ('deckline', %s, %s, %s, %s)""",
                             (card["oracle_id"], card["name"], raw, ip))
    except Exception:
        #a failed save must not cost the visitor their card
        pass
    return {"ok": True, "name": card["name"]}
