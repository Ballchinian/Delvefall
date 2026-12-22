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

UNIQUE_PAGE = 1

#relative to the best card left, because a fixed count reaches far down the list once filters are on
UNIQUE_BAND = 0.05

UNIQUE_MIN_POOL = 25

UNIQUE_MAX_DROP = 0.08

UNIQUE_WINDOW = 80


@bp.route("/unique")
def unique():
    return render_template("unique.html", types=CARD_TYPES, cur=read_currency(),
                           top=unique_top(), top_n=UNIQUE_TOP)


def card_json(c, currency, standing):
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
        #no rank in the tie at the bottom, which is 7,253 cards wide
        "unique_rank": "#{:,} of {:,} cards".format(rank, total) if below else "",
        "unique_line": c["unique_line"] or "",
    }


@bp.route("/unique/cards", methods=["POST"])
def unique_cards():
    #a body and not a url, which the list of seen cards outgrows
    filters = read_filters()
    body = json_body()
    seen = []
    #the newest 4000, because a hand made list could be any size
    for s in body.get("seen", [])[-4000:]:
        #localStorage can hold anything
        try:
            seen.append(str(uuid.UUID(str(s))))
        except ValueError:
            pass

    where, fparams = filter_sql(filters)
    cond = """
        FROM cards c
        WHERE """ + UNIQUE_POOL_SQL + """
          AND NOT (c.oracle_id = ANY(%s::uuid[]))""" + where
    params = [seen] + fparams
    with pool.connection() as conn:
        remaining = conn.execute("SELECT count(*) AS n" + cond, params).fetchone()["n"]
        shortlist = conn.execute("SELECT c.oracle_id, " + UNIQUE_BLEND_SQL + " AS u" + cond +
                                 " ORDER BY u DESC LIMIT %s",
                                 params + [UNIQUE_WINDOW]).fetchall()
        picked = []
        if shortlist:
            best = shortlist[0]["u"]
            near = [r for r in shortlist if r["u"] >= best - UNIQUE_BAND]
            if len(near) < UNIQUE_MIN_POOL:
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
    return {"cards": cards, "remaining": remaining - len(cards)}


@bp.route("/unique/card")
def unique_card():
    #null means the card has left the database or no longer qualifies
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
        standing = unique_standing(conn, c["blended_u"], request.args.get("illegal") == "1",
                                   c["legal_commander"])
    return {"card": card_json(c, read_currency(), standing)}
