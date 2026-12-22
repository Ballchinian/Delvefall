import time
import threading

from flask import Blueprint, make_response, redirect, render_template, request

from db import pool
from logic.cards import CARD_TYPES, find_card, sideways
from logic.concepts import LINE_TAGS, anchor_chips
from logic.currency import price_in, price_label, read_currency
from logic.figures import age_label, rank_label, salt_label
from logic.filters import read_filters
from logic.picked import build_lines, read_dropped, read_forced, read_picked
from logic.similar import TIER_CUT, find_similar
from logic.sorting import SORT_FIELDS, focus_class, read_sort, read_sort_parts

bp = Blueprint("search", __name__)

#the rendered card page, kept an hour like the precon board and the unique list,
#and for the same reason: it only moves when the ingest reruns. ONLY the bare
#shape is stored, q spelled exactly as the sitemap and every internal link spell
#it with nothing else in the url but the currency, because the search box prints
#the query back and a filtered page is a different page.
#
#the cap is the memory ceiling, ~80kb of html an entry, and it has to be one: a
#crawler walking 31k sitemap urls inside the hour would otherwise store all of
#them. past it the oldest go, which is the trail behind the crawler rather than
#the cards people are reading
CARD_PAGE_TTL = 3600

CARD_PAGE_MAX = 200

_card_pages = {}

_card_page_lock = threading.Lock()


def card_page(html):
    #an hour of not asking for a visitor, and an etag so a recrawl answers 304
    #rather than 80kb. google sets its crawl rate off how long this server holds
    #connections open, and 31k urls is the whole backlog.
    #
    #Vary because the currency is a COOKIE: without it a shared cache could hand
    #a pound page to a dollar reader
    resp = make_response(html)
    resp.headers["Cache-Control"] = "public, max-age=" + str(CARD_PAGE_TTL)
    resp.headers.add("Vary", "Cookie")
    resp.add_etag()
    #the slider's cookie, actively DELETED rather than left alone, or anyone who
    #moved it before 2026-07-22 keeps a stale preference forever, doing nothing
    if request.cookies.get("blend") is not None:
        resp.delete_cookie("blend", samesite="Lax")
    #answered HERE and not left to flask-compress, which does the same thing but
    #only on responses it actually compressed: a client sending no Accept-Encoding
    #would otherwise carry an etag it could never spend
    return resp.make_conditional(request)


@bp.route("/search")
def search():
    query = request.args.get("q", "")
    if not query:
        return redirect("/")

    #read before anything touches the database, so a hit costs no query at all
    bare = not (set(request.args) - {"q", "cur"})
    key = (query, read_currency())
    if bare:
        hit = _card_pages.get(key)
        if hit and time.time() - hit["at"] < CARD_PAGE_TTL:
            return card_page(hit["html"])

    card = find_card(query)
    if card is None:
        #404, not 200, or every typo is an indexable url. the tuple keeps this
        #page: the errorhandler only catches abort() and unmatched paths
        return render_template("search.html", query=query, not_found=True), 404

    #the searched card's picture gets the same rotate/flip/transform frame
    #as everything else, the template just needs the two flags
    card = dict(card)
    card["sideways"] = sideways(card["layout"], card["type_line"])
    card["flip"] = card["layout"] == "flip"

    filters = read_filters()
    #the anchor's own price and rank, printed under its type line: every
    #result's arrows are measured against these, so they have to be visible
    card["price"] = price_label(card, filters["cur"])
    card["rank"] = rank_label(card["edhrec_rank"])
    #under its own key, NOT over card["salt"]: the raw number is what every
    #result is compared against below, and price and rank each keep their
    #source column for the same reason. age is the same shape again, over
    #released_at, and it was the one figure the anchor did not print: every
    #result now carries an age arrow, so the thing being compared to has to
    #be on the page like the other three are
    card["salt_text"] = salt_label(card["salt"])
    card["age"] = age_label(card["released_at"])
    sort = read_sort()
    sort_field, sort_dir = read_sort_parts()
    card_lines, picked = build_lines(card, read_picked())
    dropped = read_dropped()
    forced = read_forced()

    with pool.connection() as conn:
        chips = anchor_chips(conn, card["oracle_id"], dropped, picked, forced) if LINE_TAGS else []
    #anchorcard.html reads these names, and /deck/swap builds the same set out
    #of anchor_panel(). they are passed explicitly rather than through it here
    #because this route already had every one of them in hand

    results, has_more, next_band = find_similar(card["oracle_id"], picked, filters, TIER_CUT, sort,
                                                currency=filters["cur"],
                                                dropped=dropped, forced=forced,
                                                anchor_price=price_in(card, filters["cur"]),
                                                anchor_rank=card["edhrec_rank"],
                                                anchor_salt=card["salt"],
                                                anchor_released=card["released_at"])
    html = render_template("search.html", query=query, card=card, card_lines=card_lines,
                           picked_count=len(picked), results=results, has_more=has_more,
                           next_band=next_band, min_pct=TIER_CUT, errors=filters["errors"],
                           cur=filters["cur"], types=CARD_TYPES,
                           tag_chips=chips, dropped_count=sum(1 for c in chips if c["state"] == "off"),
                           aside_count=sum(1 for c in chips if c["state"] == "aside"),
                           line_tags_on=LINE_TAGS,
                           sort_fields=SORT_FIELDS, sort_field=sort_field,
                           sort_dir=sort_dir,
                           #off the RESOLVED field, so ?sort=salty
                           #from an old bookmark and the control's
                           #own ?sort=salt&dir=desc focus the same
                           #figure
                           focus=focus_class(sort_field))
    #stored under the name the sitemap uses and never the spelling that reached
    #it: the search box prints the query back, so "lightning bolt" would be
    #served to whoever asked for Lightning Bolt next
    if bare and query == card["name"]:
        with _card_page_lock:
            while len(_card_pages) >= CARD_PAGE_MAX:
                _card_pages.pop(next(iter(_card_pages)), None)
            _card_pages[key] = {"at": time.time(), "html": html}
    return card_page(html)


#the load more button on the results page calls this and gets json back. it
#receives the page's whole query string, so filters and picked lines apply
@bp.route("/more")
def more():
    query = request.args.get("q", "")
    #fail-soft like every other url reader, a doctored offset shouldn't 500
    try:
        offset = max(0, int(request.args.get("offset", 0)))
    except ValueError:
        offset = 0
    card = find_card(query)
    if card is None:
        return {"results": [], "has_more": False, "next_band": None}
    card_lines, picked = build_lines(card, read_picked())
    #which band of weaker matches to page through, absent for the strong tier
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


#one query, tiered like find_card: the substring tiers read alphabetically, the
#fuzzy tier closest-first (its alphabetical CASE key is NULL, which sorts after
#every real name). the HOTTEST route on the site, firing on every pause in typing
#SHOW and ROWS differ because the odd card name occurs twice in the pool and the
#duplicates collapse HERE, every ordering key being derived from the name.
#asking for exactly the eight shown meant every duplicate cost a row off the end,
#so this quietly handed back seven suggestions, or six. the spare four are free:
#the LIMIT is where the index walk stops, and it is the same walk either way
SUGGEST_SHOW = 8

SUGGEST_ROWS = 12

#the longest name in the table is 61 characters, both faces of Sidequest: Play
#Blitzball. past this the box only feeds the trigram scan
SUGGEST_MAX = 100


@bp.route("/suggest")
def suggest():
    q = request.args.get("q", "")[:SUGGEST_MAX].strip()
    if len(q) < 2:
        return {"names": []}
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
    return {"names": names}
