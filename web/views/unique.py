import uuid
import random

from flask import Blueprint, render_template, request

from db import pool
from logic.cards import CARD_FIELDS, CARD_TYPES, sideways
from logic.currency import price_label, read_currency
from logic.figures import age_label, rank_label, salt_label
from logic.filters import filter_sql, read_filters
from logic.picked import json_body
from logic.uniqueness import (UNIQUE_BLEND_SQL, UNIQUE_POOL_SQL, UNIQUE_TOP, unique_standing,
                              unique_top, unique_words)

bp = Blueprint("unique", __name__)

#the /unique page deals this many cards per request. one at a time, its the
#counterpart to scryfall's random card button
UNIQUE_PAGE = 1

#the window is RELATIVE: the draw happens among cards within UNIQUE_BAND of
#whatever the best available one scores. a fixed "top 100 unseen" works only
#while the pool is deep, and with filters on the hundredth card sits miles below
#the first, so a 25% follows a 3%.
#
#the two bounds pull against each other. MIN_POOL widens a thin band, so the page
#is not one running order every visitor walks. MAX_DROP caps that widening: the
#top of the concepts axis is one card at 100, then 83, 81, then a crowd at 67, and
#an unbounded "top 25" there deals a 67 and a 100 in the same breath
UNIQUE_BAND = 0.05

UNIQUE_MIN_POOL = 25

UNIQUE_MAX_DROP = 0.08

UNIQUE_WINDOW = 80


@bp.route("/unique")
def unique():
    return render_template("unique.html", types=CARD_TYPES, cur=read_currency(),
                           top=unique_top(), top_n=UNIQUE_TOP)


def card_json(c, currency, standing):
    #layout and image_back are what let the page offer rotate and turn-over
    price = price_label(c, currency)
    rank, below, total = standing
    return {
        "oracle_id": str(c["oracle_id"]),
        "name": c["name"],
        "mana_cost": c["mana_cost"],
        "type_line": c["type_line"],
        "image": c["image"],
        "image_back": c["image_back"] or "",
        "sideways": sideways(c["layout"], c["type_line"]),
        "flip": c["layout"] == "flip",
        "scryfall_uri": c["scryfall_uri"],
        "price": price,
        "rank": rank_label(c["edhrec_rank"]),
        "salt": salt_label(c["salt"]),
        "age": age_label(c["released_at"]),
        "unique_words": unique_words(rank, below, total),
        #empty in the tie at the bottom, which unique_words gives no number: its
        #rank is only where the tie starts, 7,253 cards wide
        "unique_rank": "#{:,} of {:,} cards".format(rank, total) if below else "",
        "unique_line": c["unique_line"] or "",
    }


@bp.route("/unique/cards", methods=["POST"])
def unique_cards():
    #a RANDOM draw from everything that qualifies, never the top of a ranking.
    #the seen list arrives as a json BODY because after enough dealing it
    #outgrows what a url can carry
    filters = read_filters()
    body = json_body()
    seen = []
    #the browser caps its list at 2000, the [-4000:] is the server not
    #taking its word for it: newest entries win, a hand-rolled megalist
    #can't make the query chew through millions of uuids
    for s in body.get("seen", [])[-4000:]:
        #only real uuids get through to the query, anything else in
        #localStorage was not put there by us
        try:
            seen.append(str(uuid.UUID(str(s))))
        except ValueError:
            pass

    where, fparams = filter_sql(filters)
    #no uniqueness bar: the dealer works from whatever is left rather than from
    #a number anyone has to learn
    cond = """
        FROM cards c
        WHERE """ + UNIQUE_POOL_SQL + """
          AND NOT (c.oracle_id = ANY(%s::uuid[]))""" + where
    params = [seen] + fparams
    with pool.connection() as conn:
        remaining = conn.execute("SELECT count(*) AS n" + cond, params).fetchone()["n"]
        #the shortlist first, ids and scores only. picking from it here rather
        #than in sql keeps the band rule (see UNIQUE_BAND) in one readable
        #place, and costs a second round trip for one card's worth of columns
        shortlist = conn.execute("SELECT c.oracle_id, " + UNIQUE_BLEND_SQL + " AS u" + cond +
                                 " ORDER BY u DESC LIMIT %s",
                                 params + [UNIQUE_WINDOW]).fetchall()
        picked = []
        if shortlist:
            best = shortlist[0]["u"]
            near = [r for r in shortlist if r["u"] >= best - UNIQUE_BAND]
            if len(near) < UNIQUE_MIN_POOL:
                #reach further down the list for company, but not past the
                #point where the extra cards stop being "the most unique
                #ones left". the best card always clears this itself, so the
                #pool can never come back empty
                near = [r for r in shortlist[:UNIQUE_MIN_POOL] if r["u"] >= best - UNIQUE_MAX_DROP]
            picked = random.sample(near, min(UNIQUE_PAGE, len(near)))
        rows = []
        if picked:
            rows = conn.execute("SELECT " + CARD_FIELDS + ", unique_line, legal_commander, " + UNIQUE_BLEND_SQL +
                                " AS blended_u FROM cards c WHERE c.oracle_id = ANY(%s)",
                                [[r["oracle_id"] for r in picked]]).fetchall()
        standings = [unique_standing(conn, c["blended_u"], filters["illegal"], c["legal_commander"])
                     for c in rows]

    cur = read_currency()
    cards = [card_json(c, cur, s) for c, s in zip(rows, standings)]
    #remaining counts whats left AFTER this deal, so the frontend knows when
    #the well is dry without another request
    return {"cards": cards, "remaining": remaining - len(cards)}


@bp.route("/unique/card")
def unique_card():
    #one card the browser has already been dealt, looked up by id for the
    #back/forward history arrows on /unique. same shape as a fresh deal so
    #the frontend renders both identically. cards can vanish from the
    #database between visits (scryfall drops them, filters tighten), so
    #null just means "this history entry died". a card with no score or no
    #tags is one the deal would never hand out, and unique_standing cannot
    #rank None
    try:
        oid = str(uuid.UUID(request.args.get("id", "")))
    except ValueError:
        return {"card": None}
    with pool.connection() as conn:
        c = conn.execute("SELECT " + CARD_FIELDS + ", unique_line, legal_commander, " + UNIQUE_BLEND_SQL +
                         " AS blended_u FROM cards c WHERE oracle_id = %s AND " + UNIQUE_POOL_SQL,
                         (oid,)).fetchone()
        if c is None:
            return {"card": None}
        #counted against the pool the page's illegal box names, as a fresh deal is
        standing = unique_standing(conn, c["blended_u"], request.args.get("illegal") == "1",
                                   c["legal_commander"])
    return {"card": card_json(c, read_currency(), standing)}
