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
    #the lens's front door, and now the first thing the site is FOR rather
    #than a page you navigate to. one nav item, both inputs, and the precon
    #board reached from under them rather than sitting beside them
    return deck_hub()


def deck_hub(error=None, pasted="", url="", missing=None):
    #one function, so an error state cannot drift into a different page
    board = precon_board()
    return render_template("deck/hub.html", deck_count=len(board),
                           example=board[0] if board else None,
                           error=error, pasted=pasted, url=url, missing=missing)


def deck_identity():
    #rides the FORM like the list itself, there being no session to keep it in.
    #EVERY form on every page of the lens has to carry it, or the name is lost
    #going back to change something: the importer knew the commander, and the
    #reading then called the same deck "72 cards"
    commander = " ".join(request.form.get("commander", "").split())[:200]
    name = " ".join(request.form.get("name", "").split())[:200]
    return (name or commander), commander


def deck_did():
    #WHICH SAVED DECK this is, in the visitor's own browser, passed through and
    #handed straight back. the server never reads it and could not use it: the
    #shelf is localStorage and nothing about it reaches us.
    #
    #keying the shelf on the decklist instead means a key that MOVES whenever a
    #swap changes the deck, so every page carries the list twice and every lookup
    #guesses which it holds.
    #
    #trimmed and stripped to alphanumerics: it is echoed into html, so it must
    #not become a decklist smuggled through a field never meant to carry one
    return "".join(c for c in request.form.get("did", "")[:64]
                   if c.isalnum())


def deck_cards(conn, oracle_ids, currency):
    #the one query behind both /deck/view and a precon page.
    #
    #the labels come off the SAME helpers the results and swap grids use, which
    #keeps a price here reading identically to the same card's price on a search.
    #
    #DISTINCT cards, never copies: parse_decklist folds a list down, so thirty
    #seven Forests arrive as one Forest with no count to print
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
    #every card in the list, for the picker to filter when the deck holds no
    #legendary creature (a brew pasted without its commander, a cube, a pile)
    try:
        return [r["name"] for r in conn.execute(
            "SELECT name FROM cards WHERE oracle_id = ANY(%s::uuid[]) ORDER BY name",
            ([str(o) for o in oracle_ids],)).fetchall()]
    except Exception:
        return []


#the deck pages are POST results with no url of their own, which is the privacy
#decision. answering a bare GET with a 405 was never part of it, just what
#werkzeug does when no rule matches: a back button or a shared link arrives as a
#GET, so it gets the front door
@bp.route("/deck/open", methods=["GET"])
@bp.route("/deck/read", methods=["GET"])
@bp.route("/deck/swap", methods=["GET"])
@bp.route("/deck/view", methods=["GET"])
def deck_post_only():
    return redirect("/deck")


@bp.route("/deck/open", methods=["POST"])
def deck_open():
    #where both inputs land, converging HERE so everything downstream sees a
    #pasted list either way. the import path's whole job is url to text
    text = request.form.get("list", "")
    url = request.form.get("url", "").strip()
    #a name coming back round: the recent-decks list and the back links all
    #repost through here, and without this the second visit forgets the name
    name, commander = deck_identity()
    if url:
        site = import_site(url)
        if not site:
            return deck_hub(error="That doesn't look like an Archidekt or Moxfield deck "
                                  "link. They look like archidekt.com/decks/1234567 and "
                                  "moxfield.com/decks/aBcDeFgH.", url=url)
        if not import_allowed(import_token()):
            #one message for both lids: different facts, same instruction
            return deck_hub(error="Too many deck imports just now, so we're giving "
                                  "them a rest. Try again in a minute, or paste the "
                                  "list below and carry on.", url=url)
        try:
            text, found, deck_name = site["fetch"](site["id"])
        except Exception:
            #one message for every failure mode: down, private and api-changed
            #are the same event to someone holding a link that did not work
            return deck_hub(error="Couldn't fetch that deck from " + site["name"] + ". It "
                                  "may be private, or they may be having a moment. "
                                  "Pasting the list below always works.", url=url)
        #the one thing a pasted list cannot say, and the importers CAN: both sites
        #keep the commanders in a board of their own, so a partner deck arrives
        #naming both. it only PRESELECTS the picker, so a wrong guess is one click
        #to fix rather than a title nobody can change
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
    #what did not match is a ONE TIME question, asked when a deck arrives. a deck
    #coming back round has already been through it, and asking again is a nag
    #about lines they decided to live with.
    #nothing was stored either way: a miss only becomes a feedback row if the user
    #resolves it (see /deck/found)
    if request.form.get("seen"):
        missing = []
    with pool.connection() as conn:
        rows = deck_leaders(conn, ids)
        #the export's own Commander board beats any guess off the pile
        if not commander:
            pair = header_pair(parse_commanders(text), rows) or commander_pair(rows)
            if pair:
                commander = pair[0]
                if len(pair) == 2:
                    name = name or " + ".join(pair)
        picker = leader_picker(rows) or [{"name": n, "mates": []}
                                         for n in deck_names(conn, ids)]
    name = name or commander
    #the modes offered rather than assumed: it costs a click and buys proof the
    #list arrived whole, an import that read 40 of your 100 cards being the
    #failure nobody notices until the numbers look wrong
    return render_template("deck/modes.html", pasted=text[:DECK_MAX_CHARS],
                           did=deck_did(),
                           #COPIES, not distinct cards: this number's whole job
                           #is answering "did all of it arrive"
                           matched=copies, missing=missing,
                           deck_name=name, commander=commander, picker=picker)


@bp.route("/deck/view", methods=["POST"])
def deck_view():
    #the mode that answers "did this arrive whole". renders the same partial
    #/precons/<slug> does, so a pasted deck and a boxed one are one piece of code.
    #
    #what CHANGED is not computed here and CANNOT be: a swap session never reaches
    #the server, so the page carries the deck's id and the script fills those
    #blocks from the browser's own shelf
    text = request.form.get("list", "")
    ids, missing, copies = parse_decklist(text)
    if not ids:
        return deck_hub(error=("None of those lines matched a card." if text.strip()
                               else "Paste a decklist first."),
                        pasted=text[:DECK_MAX_CHARS], missing=missing)
    #`missing` goes no further than that error, and neither does `seen`: this page
    #does NOT draw the unmatched lines, view.html including no partial that could.
    #currency is the same, deciding what deck_cards formats and never reaching the
    #template
    cur = read_currency()
    name, commander = deck_identity()
    with pool.connection() as conn:
        cards = deck_cards(conn, ids, cur)
    #no matched count. the fold under it already says "View every card image 71
    #cards", and a second count is the one number on the page a revert cannot
    #correct, since the count is the server's and the revert is the browser's
    return render_template("deck/view.html", cards=cards,
                           section=DECK_SECTION,
                           deck_name=name,
                           commander=commander, pasted=text[:DECK_MAX_CHARS],
                           did=deck_did())


def read_deck_era():
    #request.values, not request.args: /deck/read is a POST result with no url of
    #its own, so the cut rides a submit button's own name and value
    want = request.values.get("era", "all")
    return next((e for e in PRECON_ERAS if e[0] == want), PRECON_ERAS[0])


@bp.route("/deck/read", methods=["POST"])
def deck_read():
    #the pasted list, read and thrown away. nothing is stored and there is no
    #url to come back to, which is the product decision from the start: a lens
    #over someone else's list, not a deck builder with accounts and saves
    text = request.form.get("list", "")
    ids, missing, copies = parse_decklist(text)
    if not ids:
        return deck_hub(error=("None of those lines matched a card." if text.strip()
                               else "Paste a decklist first."),
                        missing=missing, pasted=text[:DECK_MAX_CHARS])

    cur = read_currency()
    name, commander = deck_identity()
    scored = deck_uniqueness(ids)

    #the number only means something against the precons, which is what the
    #whole calibration set was for. a list too short to compare fairly gets no
    #ranking at all, rather than a placing that quietly comes from averaging
    #six cards against a hundred
    board = precon_board(cur)
    #the same cut /precons offers, and for the same reason: originality
    #correlates with release year at r=+0.46, so a 2013 deck ranked against 2024
    #precons is partly being told what year it is. every figure on the page
    #follows it, `total` included
    era = read_deck_era()
    _, _, era_lo, era_hi = era
    if era_lo is not None:
        board = [r for r in board
                 if r["release_date"] and era_lo <= r["release_date"].year <= era_hi]
    ranked = len(scored) >= DECK_MIN_FOR_RANK

    panels = []
    if ranked:
        #the salt tally borrows a connection OF ITS OWN, so it is asked for
        #before one is held rather than from inside the block. the pool holds
        #four, and a handler sitting on one while it queues for a second is how
        #four of them together wait forever: the same reasoning that reads the
        #report limiter's token before /feedback borrows anything
        salt = deck_salt(ids)
        with pool.connection() as conn:
            figures = deck_metrics(conn, ids, cur)
            figures["original"] = originality_of(scored)
            figures["salt"] = salt
            figures["played"] = figures.get("play_median")
            figures["age"] = figures.get("age_mean")
            #the same builder the precon pages use, so the two readings cannot
            #drift into being two different pages about the same measurement
            panels = deck_panels(conn, ids, figures, board, cur)

    #what "change it" offers, keyed by the READING on screen rather than by the
    #metric: "most expensive" offers cheaper and "cheapest" offers pricier,
    #because the useful move is always away from the end you are looking at.
    #originality offers nothing either way and the panel hides the block
    swaps = {}
    for p in panels:
        for d, r in p["readings"].items():
            if r["swap"]:
                swaps[r["sort_key"]] = r["swap"]
    return render_template("deck/read.html", panels=panels, opened=PRECON_METRICS[0]["key"],
                           #copies, same as the page before it. `counted` below
                           #is the distinct nonland slice the reading is made of
                           counted=len(scored), matched=copies, missing=missing,
                           total=len(board), ranked=ranked, min_cards=DECK_MIN_FOR_RANK,
                           cur=cur, deck_name=name, commander=commander, swaps=swaps,
                           section=DECK_SECTION,
                           #passed straight through: the Change it form below
                           #posts to /deck/swap and the id has to survive the hop
                           did=deck_did(),
                           #the currency control here is a form rather than
                           #links: this page has no url of its own to flip
                           cur_post=True, cur_labels=CURRENCY_LABELS,
                           #the era cut is /deck/read's alone. a precon page
                           #cannot take one: cutting the board can remove the
                           #very deck the page is about, and it has no placing
                           #left to draw
                           eras=PRECON_ERAS, era=era[0],
                           #handed straight back so the swap tool can be reached
                           #from a reading without pasting twice. it rides the
                           #page rather than a session for the same reason as
                           #everything else here: there is nothing to store
                           pasted=text[:DECK_MAX_CHARS])


@bp.route("/deck/found", methods=["POST"])
def deck_found():
    #a line the parser could not match, matched by hand by the person holding
    #the list. two things come out of that and both are worth having.
    #
    #they get the card, added to their own list right there rather than being
    #told to go and edit the paste and start again. and WE get the pair: what
    #they typed against what they meant. a line a human could resolve and the
    #parser could not is a parser bug with a worked example already attached,
    #which is exactly the shape the rest of the feedback queue is in.
    #
    #it goes through the same table and the same review page as every other
    #report, so there is one queue rather than a second half-built one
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
            #the same gentle lid the report bar has. there is no login, so this
            #is all the abuse control there is, and a window of an hour means
            #the token rotating at midnight only ever resets it
            recent = conn.execute("""SELECT count(*) AS n FROM feedback
                                     WHERE ip = %s AND ip <> ''
                                       AND created_at > now() - interval '1 hour'""",
                                  (ip,)).fetchone()["n"]
            if recent < 40:
                conn.execute("""INSERT INTO feedback (kind, anchor_id, anchor_name, reason, ip)
                                VALUES ('deckline', %s, %s, %s, %s)""",
                             (card["oracle_id"], card["name"], raw, ip))
    except Exception:
        #the card still goes into their list: logging it is our business, and a
        #full disk here must not cost them the reading
        pass
    return {"ok": True, "name": card["name"]}
