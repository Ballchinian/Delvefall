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
    #the leaderboard, and the reason the deck lens can say anything: a score
    #on its own is not a sentence, "more original than every precon but two"
    #is, and that needs a fair population to sit against. fully server
    #rendered, unlike the /unique dealer, so a crawler meets the actual decks
    want = request.args.get("era", "all")
    era = next((e for e in PRECON_ERAS if e[0] == want), PRECON_ERAS[0])
    _, _, lo, hi = era
    sort = read_precon_sort()
    skey = sort["figure"]
    order = sort_column_order(sort)

    cur = read_currency()
    #the settling window can be taken off the board entirely. it is a view
    #control like the era cut, not a different measurement: the decks are still
    #new and their numbers are still unsettled, this just stops them standing
    #between decks whose numbers have finished moving
    hide_new = request.args.get("new") == "hide"
    fresh = datetime.date.today() - datetime.timedelta(days=PRECON_NEW_DAYS)
    rows = []
    new_here = 0
    for r in precon_board(cur):
        year = r["release_date"].year if r["release_date"] else 0
        if lo is not None and not (lo <= year <= hi):
            continue
        #a deck with no salt at all cannot be placed on a salt board, and
        #sorting None against floats would raise rather than degrade
        if r.get(skey) is None:
            continue
        #new decks are marked, because three of the five numbers below are
        #still settling on them and a reader deserves to know which rows those
        #are before drawing a conclusion from where they landed
        is_new = bool(r["release_date"] and r["release_date"] > fresh)
        new_here += 1 if is_new else 0
        if is_new and hide_new:
            continue
        rows.append(dict(r, year=year, figure=float(r[skey]), new=is_new,
                         cards=r.get(sort["drivers"]) or []))
    #ascending when the reading wants the SMALLER number first, which is now
    #every metric read backwards plus "most played" read forwards: rank 1 is
    #the most played card in the format
    rows.sort(key=lambda r: (r["figure"] if order == "asc" else -r["figure"], r["name"]))

    #the bar under each score is relative to the cut on screen, not to the
    #whole board: inside one era the spread is narrower, and a bar that only
    #ever fills a third of the way says nothing about which deck is which
    if rows:
        top = max(r["figure"] for r in rows)
        floor = min(r["figure"] for r in rows)
        span = top - floor
        for i, r in enumerate(rows, 1):
            r["place"] = i
            #the bar tracks the RANKING, not the raw number, so on an
            #ascending board the fullest bar is still the deck at the top
            share = ((r["figure"] - floor) / span) if span else 1.0
            if order == "asc":
                share = 1.0 - share
            #every bar keeps a visible stub, or the last row reads as a
            #missing value rather than as the least original deck
            r["fill"] = 8 + 92 * share if span else 100
    prefix, suffix = figure_units(sort["metric"]["key"], cur)
    #the range this reading actually covers, read off the board rather than
    #remembered. it is the first and last row on screen, so it follows the era
    #cut and the currency toggle and it cannot go stale
    span = {"top": rows[0]["figure"], "bottom": rows[-1]["figure"]} if rows else None
    #what the other nine boards will show: this era, since their links keep it,
    #but not this page's row count, since they drop the new=hide cut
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
    #one deck read through the lens, and the SAME view a pasted list gets. the
    #precons are 166 worked examples of what the paste box does, which is what
    #makes them a standing test of it rather than a second implementation
    cur = read_currency()
    board = precon_board(cur)
    deck_row = next((r for r in board if r["slug"] == slug), None)
    if deck_row is None:
        abort(404)

    #which panel opens. it is the sort the visitor arrived on, so clicking a
    #deck off the salt board lands on its salt standing rather than on a page
    #about originality that never mentions why they clicked. a reversed reading
    #(mild, cheap, obscure) opens its own metric's panel: they are one number.
    #the arrival key is kept as well as the metric, so the way back is the
    #board they were actually on rather than its other end
    arrived = read_precon_sort()
    opened = arrived["metric"]["key"]

    ids = precon_ids(slug)
    #every figure comes off the BOARD ROW rather than being added up again
    #here. postgres already summed these as real, python would sum them as
    #float64, and on a 62 card deck the two land about 7e-07 apart: nothing
    #anywhere except against the deck's own entry in the board, where it
    #decided whether the deck came out saltier than itself
    figures = {"original": deck_row["originality"], "salt": deck_row["salt"],
               "price": deck_row["price"], "played": deck_row["play_median"],
               "age": deck_row["age_mean"], "age_total": deck_row["age_total"],
               "age_cards": deck_row["age_cards"]}
    #one borrow for both, because both are this page's and the page is drawn
    #once. two blocks running back to back is two trips to the pool for a handler
    #that is never going to let go in between
    with pool.connection() as conn:
        panels = deck_panels(conn, ids, figures, board, cur, slug=slug)
        #the deck's cards, for the plain list the "run it through the lens" and
        #"view it" buttons post. NOT for a grid: this page draws no whole-deck
        #fold, because every standing panel above already opens into its own
        #pictures. the template also reads `cards` as the guard on that block,
        #so a deck with none offers no way on rather than an empty one
        cards = deck_cards(conn, ids, cur)
    year = deck_row["release_date"].year if deck_row["release_date"] else 0
    #a deck still inside the settling window carries the note on every panel
    #whose number is affected, rather than a blanket disclaimer nobody reads
    is_new = bool(deck_row["release_date"] and deck_row["release_date"] >
                  datetime.date.today() - datetime.timedelta(days=PRECON_NEW_DAYS))
    #WITH THE COPIES. deck_cards is distinct cards, so a list written at one
    #apiece hands back 96 of a 100 card precon: the four missing are always basic
    #lands, and what comes back is not a legal deck, let alone theirs
    counts = precon_deck(slug)["counts"]
    decklist = "\n".join("%d %s" % (counts.get(str(c["oracle_id"]), 1), c["name"])
                         for c in cards)
    return render_template("precons/deck.html", deck=deck_row, year=year, panels=panels,
                           opened=opened, back=arrived["key"], cur=cur, is_new=is_new,
                           cur_urls=currency_urls(), cur_labels=CURRENCY_LABELS,
                           cards=cards, decklist=decklist,
                           #the deck's real size, copies and all: a precon is
                           #100 cards and 96 of them are different
                           counted=sum(counts.values()) or len(ids),
                           total=len(board))
