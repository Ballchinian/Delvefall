import time
import threading
from urllib.parse import urlencode

from flask import Blueprint, abort, make_response, redirect, render_template, request

from db import pool
from logic.card_pages import card_path, card_slug, name_at, newest_name_at, offered_cards
from logic.cards import CARD_TYPES, find_card, sideways
from logic.concepts import LINE_TAGS, anchor_chips
from logic.currency import price_in, price_label, read_currency
from logic.figures import age_label, rank_label, salt_label
from logic.filters import read_filters
from logic.picked import build_lines, read_dropped, read_forced, read_picked
from logic.similar import TIER_CUT, find_similar
from logic.sorting import SORT_FIELDS, focus_class, read_sort, read_sort_parts

bp = Blueprint("search", __name__)

#capped because a crawler walking 31k addresses inside the hour would store them all at 80kb each
CARD_PAGE_TTL = 3600

CARD_PAGE_MAX = 200

_card_pages = {}

_card_page_lock = threading.Lock()


def card_page(html):
    #varies on the cookie, or a shared cache hands a pound page to a dollar reader
    resp = make_response(html)
    resp.headers["Cache-Control"] = "public, max-age=" + str(CARD_PAGE_TTL)
    resp.headers.add("Vary", "Cookie")
    resp.add_etag()
    #left behind by a slider the site no longer has
    if request.cookies.get("blend") is not None:
        resp.delete_cookie("blend", samesite="Lax")
    #flask-compress only does this for responses it compressed
    return resp.make_conditional(request)


bp.add_app_template_filter(card_path)


def to_card(name, code):
    kept = urlencode([(k, v) for k, v in request.args.items(multi=True) if k != "q"])
    return redirect(card_path(name) + ("?" + kept if kept else ""), code=code)


@bp.route("/search")
def search():
    query = request.args.get("q", "").strip()
    if not query:
        return redirect("/")
    typed = card_slug(query)
    name = name_at(typed)
    if name is None:
        card = find_card(query)
        #only similar is another card, and showing it would pass it off as the one asked for
        if card is None or not typed or typed not in card_slug(card["name"]):
            return render_template("search.html", query=query, not_found=True,
                                   near=names_like(query)), 404
        name = card["name"]
    #browsers keep a 301 for good, and a part of a name can lead to a better card later
    return to_card(name, 301 if name.lower() == query.lower() else 302)


@bp.route("/cards/<slug>")
def card(slug):
    plain = card_slug(slug)
    name = newest_name_at(plain)
    if name is None:
        abort(404)
    if plain != slug:
        return to_card(name, 301)

    bare = not (set(request.args) - {"cur"})
    key = (name, read_currency())
    if bare:
        hit = _card_pages.get(key)
        if hit and time.time() - hit["at"] < CARD_PAGE_TTL:
            return card_page(hit["html"])

    found = find_card(name)
    #the daily update can take a card away inside the hour its address is remembered
    if found is None or found["name"] != name:
        abort(404)

    card = dict(found)
    card["sideways"] = sideways(card["layout"], card["type_line"])
    card["flip"] = card["layout"] == "flip"

    filters = read_filters()
    card["price"] = price_label(card, filters["cur"])
    card["rank"] = rank_label(card["edhrec_rank"])
    card["salt_text"] = salt_label(card["salt"])
    card["age"] = age_label(card["released_at"])
    sort = read_sort()
    sort_field, sort_dir = read_sort_parts()
    card_lines, picked = build_lines(card, read_picked())
    dropped = read_dropped()
    forced = read_forced()

    with pool.connection() as conn:
        chips = anchor_chips(conn, card["oracle_id"], dropped, picked, forced) if LINE_TAGS else []

    results, has_more, next_band = find_similar(card["oracle_id"], picked, filters, TIER_CUT, sort,
                                                currency=filters["cur"],
                                                dropped=dropped, forced=forced,
                                                anchor_price=price_in(card, filters["cur"]),
                                                anchor_rank=card["edhrec_rank"],
                                                anchor_salt=card["salt"],
                                                anchor_released=card["released_at"])
    html = render_template("search.html", query=name, card=card, card_lines=card_lines,
                           offered=name in offered_cards(),
                           picked_count=len(picked), results=results, has_more=has_more,
                           next_band=next_band, min_pct=TIER_CUT, errors=filters["errors"],
                           cur=filters["cur"], types=CARD_TYPES,
                           tag_chips=chips, dropped_count=sum(1 for c in chips if c["state"] == "off"),
                           aside_count=sum(1 for c in chips if c["state"] == "aside"),
                           line_tags_on=LINE_TAGS,
                           sort_fields=SORT_FIELDS, sort_field=sort_field,
                           sort_dir=sort_dir,
                           focus=focus_class(sort_field))
    if bare:
        with _card_page_lock:
            while len(_card_pages) >= CARD_PAGE_MAX:
                _card_pages.pop(next(iter(_card_pages)), None)
            _card_pages[key] = {"at": time.time(), "html": html}
    return card_page(html)


@bp.route("/more")
def more():
    query = request.args.get("q", "")
    try:
        offset = max(0, int(request.args.get("offset", 0)))
    except ValueError:
        offset = 0
    card = find_card(query)
    if card is None:
        return {"results": [], "has_more": False, "next_band": None}
    card_lines, picked = build_lines(card, read_picked())
    try:
        band = int(request.args["band"])
    except (KeyError, ValueError):
        band = None
    filters = read_filters()
    results, has_more, next_band = find_similar(card["oracle_id"], picked, filters, TIER_CUT, read_sort(), offset,
                                                band=band, currency=filters["cur"],
                                                dropped=read_dropped(), forced=read_forced(),
                                                anchor_price=price_in(card, filters["cur"]),
                                                anchor_rank=card["edhrec_rank"],
                                                anchor_salt=card["salt"],
                                                anchor_released=card["released_at"])
    return {"results": results, "has_more": has_more, "next_band": next_band}


#a few card names occur twice and collapse here, so more rows are asked for than shown
SUGGEST_SHOW = 8

SUGGEST_ROWS = 12

#the longest card name is 61 characters
SUGGEST_MAX = 100


def names_like(typed):
    q = typed[:SUGGEST_MAX].strip()
    if len(q) < 2:
        return []
    p, s = q + "%", "%" + q + "%"
    names = []
    with pool.connection() as conn:
        for row in conn.execute("""
            SELECT name,
                   CASE WHEN name ILIKE %s THEN 0
                        WHEN name ILIKE %s THEN 1
                        ELSE 2 END AS tier
            FROM cards
            WHERE name ILIKE %s OR name ILIKE %s OR name %% %s
            ORDER BY tier, CASE WHEN name ILIKE %s THEN name END, name <-> %s, name
            LIMIT %s
        """, (p, s, p, s, q, s, q, SUGGEST_ROWS)):
            if row["name"] not in names:
                names.append(row["name"])
                if len(names) == SUGGEST_SHOW:
                    break
    return names


@bp.route("/suggest")
def suggest():
    return {"names": names_like(request.args.get("q", ""))}
