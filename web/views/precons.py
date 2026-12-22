import datetime

from flask import Blueprint, abort, render_template, request

from db import pool
from logic.currency import CURRENCY_LABELS, currency_urls, read_currency
from logic.deck_figures import deck_panels, precon_deck, precon_ids
from logic.precon_board import precon_board
from logic.precon_metrics import (PRECON_ERAS, PRECON_METRICS, PRECON_NEW_DAYS, PRECON_SORTS,
                                  figure_units, read_precon_sort, sort_column_order)
from views.deck import deck_cards

bp = Blueprint("precons", __name__)


@bp.route("/precons")
def precons():
    want = request.args.get("era", "all")
    era = next((e for e in PRECON_ERAS if e[0] == want), PRECON_ERAS[0])
    _, _, lo, hi = era
    sort = read_precon_sort()
    skey = sort["figure"]
    order = sort_column_order(sort)

    cur = read_currency()
    hide_new = request.args.get("new") == "hide"
    fresh = datetime.date.today() - datetime.timedelta(days=PRECON_NEW_DAYS)
    rows = []
    new_here = 0
    for r in precon_board(cur):
        year = r["release_date"].year if r["release_date"] else 0
        if lo is not None and not (lo <= year <= hi):
            continue
        if r.get(skey) is None:
            continue
        is_new = bool(r["release_date"] and r["release_date"] > fresh)
        new_here += 1 if is_new else 0
        if is_new and hide_new:
            continue
        rows.append(dict(r, year=year, figure=float(r[skey]), new=is_new,
                         cards=r.get(sort["drivers"]) or []))
    #rank 1 is the most played card, so that board runs upwards
    rows.sort(key=lambda r: (r["figure"] if order == "asc" else -r["figure"], r["name"]))

    if rows:
        top = max(r["figure"] for r in rows)
        floor = min(r["figure"] for r in rows)
        span = top - floor
        for i, r in enumerate(rows, 1):
            r["place"] = i
            share = ((r["figure"] - floor) / span) if span else 1.0
            if order == "asc":
                share = 1.0 - share
            #a visible stub, or the last bar reads as missing
            r["fill"] = 8 + 92 * share if span else 100
    prefix, suffix = figure_units(sort["metric"]["key"], cur)
    span = {"top": rows[0]["figure"], "bottom": rows[-1]["figure"]} if rows else None
    also_total = len(rows) + (new_here if hide_new else 0)
    return render_template("precons/board.html", rows=rows, eras=PRECON_ERAS, era=era[0],
                           sorts=PRECON_SORTS, sort=sort, cur=cur, span=span,
                           metrics=PRECON_METRICS, hide_new=hide_new,
                           new_here=new_here, new_days=PRECON_NEW_DAYS,
                           also_total=also_total,
                           cur_urls=currency_urls(), cur_labels=CURRENCY_LABELS,
                           prefix=prefix, suffix=suffix)


@bp.route("/precons/<slug>")
def precon(slug):
    cur = read_currency()
    board = precon_board(cur)
    deck_row = next((r for r in board if r["slug"] == slug), None)
    if deck_row is None:
        abort(404)

    arrived = read_precon_sort()
    opened = arrived["metric"]["key"]

    ids = precon_ids(slug)
    #from the board and not summed again: python's floats land 7e-07 away and a deck beats itself
    figures = {"original": deck_row["originality"], "salt": deck_row["salt"],
               "price": deck_row["price"], "played": deck_row["play_median"],
               "age": deck_row["age_mean"], "age_total": deck_row["age_total"],
               "age_cards": deck_row["age_cards"]}
    with pool.connection() as conn:
        panels = deck_panels(conn, ids, figures, board, cur, slug=slug)
        cards = deck_cards(conn, ids, cur)
    year = deck_row["release_date"].year if deck_row["release_date"] else 0
    is_new = bool(deck_row["release_date"] and deck_row["release_date"] >
                  datetime.date.today() - datetime.timedelta(days=PRECON_NEW_DAYS))
    #with copies, or the 100 card deck comes back as 96
    counts = precon_deck(slug)["counts"]
    decklist = "\n".join("%d %s" % (counts.get(str(c["oracle_id"]), 1), c["name"])
                         for c in cards)
    return render_template("precons/deck.html", deck=deck_row, year=year, panels=panels,
                           opened=opened, back=arrived["key"], cur=cur, is_new=is_new,
                           cur_urls=currency_urls(), cur_labels=CURRENCY_LABELS,
                           cards=cards, decklist=decklist,
                           counted=sum(counts.values()) or len(ids),
                           total=len(board))
