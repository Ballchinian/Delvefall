#the actual website. the embeddings live in the database and pgvector does the
#similarity math right where the data is, so this process stays tiny, holds no
#matrix in memory and never touches torch

import re
import os
import mimetypes
import time
import uuid
import json
import random
import hashlib
import datetime
import threading

from flask import (Flask, abort, make_response, redirect, render_template, request,
                   send_from_directory, url_for)
from flask_compress import Compress
from markupsafe import escape, Markup
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import safe_join
import rcssmin
import rjsmin

from db import pool
import mirror
from mirror import EMBED_TYPE, clean_line
import visitors
from visitors import SPLIT_COUNTS, _utc_day, client_ip, usage_row, visitor_token
import model_client
#creates any missing table as it loads
from logic import boot
from logic.cards import CARD_FIELDS, CARD_TYPES, find_card, sideways
from logic.commanders import commander_pair, deck_leaders, header_pair, leader_picker
from logic.concepts import BLEND, LINE_TAGS, anchor_chips, concept_between
from logic.currency import (CURRENCY_LABELS, CURRENCY_SIGNS, currency_urls, price_col, price_in,
                            price_label, read_currency)
from logic.deck_figures import (DECK_SECTION, deck_panels, deck_salt, deck_uniqueness,
                                originality_of, precon_deck, precon_ids)
from logic.deck_import import import_allowed, import_site, import_token
from logic.deck_standing import DECK_MIN_FOR_RANK, deck_metrics
from logic.decklist import DECK_MAX_CARDS, DECK_MAX_CHARS, parse_commanders, parse_decklist
from logic.figures import age_label, rank_label, salt_label
from logic.filter_reasons import best_sim, filter_reasons
from logic.filters import filter_sql, read_filters
from logic.picked import build_lines, json_body, read_dropped, read_forced, read_picked
from logic.precon_board import precon_board
from logic.precon_metrics import (PRECON_ERAS, PRECON_METRICS, PRECON_NEW_DAYS, PRECON_SORTS,
                                  figure_units, read_precon_sort, sort_column_order)
from logic.similar import TIER_CUT, find_similar
from logic.sorting import SORT_FIELDS, focus_class, read_sort, read_sort_parts
from logic.swaps import (SWAP_AXES, SWAP_DEFAULT, SWAP_GATE, SWAP_OFFER, SWAP_QUEUE, anchor_panel,
                         deck_colors, deck_swappable, swap_candidates, swap_card_json, swap_figure,
                         swap_queue)
from logic.uniqueness import (UNIQUE_BLEND_SQL, UNIQUE_POOL_SQL, UNIQUE_TOP, home_unique,
                              unique_standing, unique_top, unique_words)
from views.crawlers import bp as crawlers_bp
from views.custom import bp as custom_bp

#python reads its mime table from the HOST: linux says text/javascript, a
#windows box reads the registry and plenty answer text/plain. <script
#type="module"> is strictly mime checked per spec, so a browser hard refuses
#text/plain and renders nothing. broken on a windows dev box, fine on railway
mimetypes.add_type("text/javascript", ".js")

app = Flask(__name__)

#railway terminates tls one proxy in front, so without this flask believes every
#request was plain http on an internal hostname. the canonical and og:url tags
#embed request.url_root, and those must say https on the real domain
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

#unset means no redirect, so this ships safely before dns is ready. only GET/HEAD
#move, and railway's healthcheck host is left alone or the deploy fails its check
CANONICAL_HOST = os.environ.get("CANONICAL_HOST", "").strip().rstrip("/").lower()


@app.before_request
def force_canonical_host():
    if not CANONICAL_HOST or request.method not in ("GET", "HEAD"):
        return
    if request.host.lower() in (CANONICAL_HOST, "healthcheck.railway.app"):
        return
    url = "https://" + CANONICAL_HOST + request.path
    if request.query_string:
        url += "?" + request.query_string.decode()
    return redirect(url, code=301)


#the browser rewrites http to https ITSELF for six months after a visit, so the
#one request the redirect above cannot cover, the plain http one a typed address
#sends before anything has answered it, stops leaving the machine.
#
#NO includeSubDomains. www is a separate hostname as far as hsts is concerned and
#gets its own header off the 301 above, this running on that response too, so the
#flag would only cover subdomains that do not exist. it is also a promise a
#browser keeps until it expires and cannot be withdrawn by dropping the header,
#so a later staging.delvefall.com on plain http would be unreachable with no way
#to click through.
#no preload either: that ships the domain inside chrome's binary and unships over
#months.
#
#is_secure reads x-forwarded-proto through the ProxyFix above. the header is
#specified to be IGNORED when it arrives over plain http, so the guard only keeps
#it off responses where it would mean nothing
@app.after_request
def hsts(resp):
    if request.is_secure:
        resp.headers["Strict-Transport-Security"] = "max-age=15552000"
    return resp


#gzip for every text response (html, json, css, js). the search page and the
#/more payloads are prose-heavy and shrink several times over
Compress(app)

#a year is safe only because static_url below stamps a content hash onto every
#url the templates emit
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 60 * 60 * 24 * 365

#checked by werkzeug BEFORE it reads the stream. DECK_MAX_CHARS looks like it
#does this and does not: it trims after request.form has parsed the whole body
#into memory, so the paste box is capped and the process is not.
#1mb because /unique/cards posts a seen list of up to 4000 uuids (~170kb) and the
#paste box takes 60000 chars. a 5mb paste gets a 413 without being read
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024

_static_hash = {}


@app.template_global()
def static_url(filename):
    #memoised against the file's MTIME AND SIZE, never its name alone: on the
    #name, an edited file keeps the hash it had at startup and the page goes on
    #emitting ?v=<old> behind a year-long cache, so the fix reaches nobody. it
    #only bites in development, where it is hardest to notice
    path = os.path.join(app.static_folder, filename)
    try:
        st = os.stat(path)
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    hit = _static_hash.get(filename)
    if hit is None or hit[0] != stamp:
        with open(path, "rb") as f:
            v = hashlib.md5(f.read()).hexdigest()[:8]
        _static_hash[filename] = (stamp, v)
    return url_for("static", filename=filename) + "?v=" + _static_hash[filename][1]


#the wire copy of every stylesheet and script. the source files keep every
#comment: site.css is 25kb gzipped, over half of that is comment prose, and
#it loads on every page.
#
#rcssmin and rjsmin remove comments and whitespace and NOTHING else. no
#renaming, no reordering, no restructuring, which is what makes them safe over
#the es modules in static/js and leaves a stack trace naming the right function
_MINIFY = {".css": rcssmin.cssmin, ".js": rjsmin.jsmin}

_minified = {}


@app.endpoint("static")
def serve_static(filename):
    #replaces flask's own static view, so url_for("static") and static_url above
    #carry on unchanged. anything that is not css or js (the 150 symbol svgs, the
    #logos, the woff2s) goes straight back to flask's sender
    make = _MINIFY.get(os.path.splitext(filename)[1])
    if make is None:
        return send_from_directory(app.static_folder, filename)
    #NOT os.path.join the way static_url does it: that one is handed names the
    #templates spell out, this one is handed whatever the url said
    path = safe_join(app.static_folder, filename)
    if path is None:
        abort(404)
    try:
        st = os.stat(path)
    except OSError:
        abort(404)
    #memoised on mtime AND size, the same stamp and for the same reason as
    #static_url: on the name alone an edited file serves its old bytes forever
    stamp = (st.st_mtime_ns, st.st_size)
    hit = _minified.get(filename)
    if hit is None or hit[0] != stamp:
        with open(path, encoding="utf-8") as f:
            src = f.read()
        try:
            body = make(src).encode()
        except Exception:
            #a minifier that chokes on a file serves it whole rather than 500ing
            #the page that asked for it
            body = src.encode()
        hit = _minified[filename] = (stamp, body)
    resp = app.response_class(hit[1], mimetype=mimetypes.guess_type(filename)[0])
    #the same year every other static file gets, safe for the same reason: the
    #url carries static_url's content hash
    resp.cache_control.public = True
    resp.cache_control.max_age = app.config["SEND_FILE_MAX_AGE_DEFAULT"]
    #of the MINIFIED bytes, which are what a browser is holding
    resp.set_etag(hashlib.md5(hit[1]).hexdigest())
    resp.last_modified = st.st_mtime
    return resp.make_conditional(request)


#unfurls on other sites hold the share picture's address, and google the logo's
@app.route("/static/<any(DelvefallShare, DelvefallLogo):name>.png")
def moved_image(name):
    return redirect(static_url("images/" + name + ".png"), code=301)


#no "{" inside a token: [^}]+ is quadratic on a run of open braces, 40,000 took
#7s, and /custom draws whatever was posted. no printed card has one
_MANA_TOKEN = re.compile(r"\{([^{}]+)\}")


#the mana cost as scryfall's symbol svgs: {2}{W/U} becomes two imgs, named
#the way the files in static/symbols are named (WU.svg). tokens with no file
#and the text between tokens ({W} // {U} on split cards) stay as text
@app.template_filter()
def mana(cost):
    if not cost:
        return ""
    out = []
    last = 0
    for m in _MANA_TOKEN.finditer(cost):
        out.append(escape(cost[last:m.start()]))
        try:
            url = static_url("symbols/" + m.group(1).replace("/", "") + ".svg")
        except OSError:
            out.append(escape(m.group(0)))
        else:
            out.append(Markup('<img src="%s" alt="%s" width="16" height="16">') % (url, m.group(0)))
        last = m.end()
    out.append(escape(cost[last:]))
    return Markup("").join(out)


#the same symbols for the javascript side: rules text that arrives as json
#(the /more results, the unique dealer) is rendered by manaFill in card-frames.js,
#and this token -> cache-busted url map is what it renders from
_mana_urls = {"stamp": None, "map": {}}


@app.template_global()
def mana_urls():
    #memoised against the FOLDER for the same reason static_url stats its file:
    #built once, the map pins every symbol to the hash it had then.
    #scandir hands back sizes and mtimes with the names, so the check is one
    #directory walk rather than a stat per file
    folder = os.path.join(app.static_folder, "symbols")
    with os.scandir(folder) as entries:
        stamp = tuple(sorted((e.name, e.stat().st_mtime_ns, e.stat().st_size)
                             for e in entries if e.name.endswith(".svg")))
    if _mana_urls["stamp"] != stamp:
        _mana_urls["map"] = {name[:-4]: static_url("symbols/" + name)
                             for name, _, _ in stamp}
        _mana_urls["stamp"] = stamp
    return _mana_urls["map"]


@app.template_filter()
def cost_colour(cost):
    #a split card's cost holds both halves, and the front one decides
    front = (cost or "").split(" // ")[0]
    colours = {c for symbol in _MANA_TOKEN.findall(front) for c in symbol if c in "WUBRG"}
    if not colours:
        return "c"
    return colours.pop().lower() if len(colours) == 1 else "m"


#the review page at /admin only exists when this is set in the environment
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")

#ko-fi hosts the payment side entirely, so no money, card details or account ever
#touch this server. not an env var: a public url that never changes
KOFI_URL = "https://ko-fi.com/ballchinian"

#a real number is the persuasion: "support us" asks to be trusted, "£10 a month"
#can be checked against the bill
RUNNING_COST = "about £10 a month"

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


@app.context_processor
def feature_flags():
    #deck_min rides along because the paste box and the reading both quote the
    #floor, and the hub renders from two places with different arguments: passed
    #by hand, one of them eventually says a stale number
    #the axes ride along for the same reason: every deckways row pointing at
    #/deck/swap draws the picker, and a caller passing them by hand can forget
    return {"line_tags_on": LINE_TAGS, "kofi_url": KOFI_URL, "running_cost": RUNNING_COST,
            "deck_min": DECK_MIN_FOR_RANK, "swap_axes": SWAP_AXES,
            "swap_default": SWAP_DEFAULT}


@app.before_request
def refresh_calibration():
    #two ways a worker ends up serving maps that are not the database's: it booted
    #while the database was unreachable and pinned the SEEDS, or a model swap wrote
    #new maps and nothing redeployed web. mirror owns both decisions, one flag and
    #one timer. the readers look the maps up on the module at call time, so a late
    #load reaches the imported names too
    mirror.refresh_calibration()


@app.after_request
def remember_currency(resp):
    #a COOKIE rather than localStorage, and it has to be: every price here is
    #rendered by the SERVER, and the pound figure is derived per card from
    #whichever of the two prices that card carries, so it is not the dollar total
    #times a rate and cannot be recomputed in the browser. localStorage never
    #reaches the server, so the board would paint in dollars and correct itself.
    #the one preference the server needs to know, hence the one in a cookie
    cur = request.args.get("cur")
    if cur in CURRENCY_SIGNS:
        resp.set_cookie("cur", cur, max_age=60 * 60 * 24 * 365, samesite="Lax")
    return resp


@app.route("/")
def home():
    #the landing page. search moved to /search when this page arrived, but
    #the launch thread links look like /?q=..., so anything with a query
    #gets forwarded there with its whole query string intact
    if request.args.get("q"):
        return redirect("/search?" + request.query_string.decode(), code=301)
    return render_template("home.html", unique=home_unique())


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


@app.route("/search")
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


@app.route("/guide")
def guide():
    #the how-it-works page. the demo card is fetched live so its picture
    #stays current, and the page just skips the demo if it ever vanishes.
    #a transform card on purpose, so the legend can point at the transform
    #button the card-frame overlay puts on two-faced cards
    demo = find_card("Delver of Secrets")
    return render_template("guide.html", demo=demo)


@app.route("/unique")
def unique():
    return render_template("unique.html", types=CARD_TYPES, cur=read_currency(),
                           top=unique_top(), top_n=UNIQUE_TOP)


@app.route("/privacy")
def privacy():
    #plain-english, and short because there is genuinely little to say: the
    #site keeps almost nothing. linked from the footer
    return render_template("privacy.html")


@app.route("/support")
def support():
    #the tip jar, and deliberately a page rather than a widget. ko-fi ships a
    #floating button and an iframe panel, and both are the third party script
    #and the sticky bar this site decided against when it decided against ads,
    #so the only thing that crosses over is an href
    return render_template("support.html")


@app.route("/deck")
def deck():
    #the lens's front door, and now the first thing the site is FOR rather
    #than a page you navigate to. one nav item, both inputs, and the precon
    #board reached from under them rather than sitting beside them
    return deck_hub()


@app.route("/precons")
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


@app.route("/precons/<slug>")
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
@app.route("/deck/open", methods=["GET"])
@app.route("/deck/read", methods=["GET"])
@app.route("/deck/swap", methods=["GET"])
@app.route("/deck/view", methods=["GET"])
def deck_post_only():
    return redirect("/deck")


@app.route("/deck/open", methods=["POST"])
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


@app.route("/deck/view", methods=["POST"])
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


@app.route("/deck/read", methods=["POST"])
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


@app.route("/deck/found", methods=["POST"])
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


@app.route("/deck/swap", methods=["POST"])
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


@app.route("/deck/swap/cards", methods=["POST"])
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


@app.route("/unique/cards", methods=["POST"])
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


@app.route("/unique/card")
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


#the load more button on the results page calls this and gets json back. it
#receives the page's whole query string, so filters and picked lines apply
@app.route("/more")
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


@app.route("/feedback", methods=["POST"])
def feedback():
    #the page's whole query string rides along like /more's does, so the report is
    #judged against the same anchor, lines, filters and cutoff the user saw.
    #
    #'missing' is a future exam_pairs.md entry, 'misplaced' a future bakeoff_lines.md
    #negative. missing reports are DIAGNOSED before anything is stored: when a
    #filter is what hides the card, the user learns that on the spot and the
    #review queue never hears about it
    body = json_body()
    kind = body.get("kind", "")
    if kind not in ("missing", "misplaced", "tag"):
        return {"ok": False, "stored": False, "msg": "That report didn't make sense to the server, sorry."}

    card = find_card(request.args.get("q", ""))
    if card is None:
        return {"ok": False, "stored": False, "msg": "Lost track of which card you searched, try reloading the page."}

    reason = str(body.get("reason", "")).strip()[:500]

    filters = read_filters()
    _, picked = build_lines(card, read_picked())
    dropped = read_dropped()
    forced = read_forced()

    #stored only as the day's one-way token, same as the visit counter.
    #
    #read BEFORE the connection is borrowed: the first report of a day reaches
    #todays_salt() through here, which borrows one of its own, and the pool holds
    #FOUR. four reports landing on a day boundary each sit on one and wait for a
    #fifth
    ip = visitor_token(client_ip())

    with pool.connection() as conn:
        #there is no login, so this is all the abuse control there is. an hour,
        #so the token rotating at midnight only ever RESETS the lid
        recent = conn.execute("SELECT count(*) AS n FROM feedback WHERE ip = %s AND ip <> '' AND created_at > now() - interval '1 hour'",
                              (ip,)).fetchone()["n"]
        if recent >= 20:
            return {"ok": False, "stored": False, "msg": "That's a lot of reports for one hour. Thank you, but please come back later."}

        #which model's numbers this report is about, straight from the ingest's bookkeeping
        row = conn.execute("SELECT value FROM meta WHERE key = 'embed_model'").fetchone()
        model = row["value"] if row else ""
        snap = dict(filters)
        snap["min"] = TIER_CUT
        snap["sort"] = read_sort()
        #a concept percent scored against a narrowed vector is not the one the
        #full card gives, so a report is unreadable later without knowing which
        #tags made it. BOTH sides: the ones put back shape it as much
        if dropped:
            snap["notags"] = sorted(dropped)
        if forced:
            snap["yestags"] = sorted(forced)
        #scale marker: reports from before 2026-07-15 stored raw-cosine
        #percents, everything after stores calibrated display percents
        snap["cal"] = 1
        #WHICH PAGE it was filed from: "bad match" on /search is about the
        #ranking, the same words on the swap tool are about a card the site
        #PROPOSED, which is a stronger negative. an unknown value is dropped, so
        #the field can never hold whatever was in the url
        src = request.args.get("from", "")
        if src in ("swap",):
            snap["from"] = src

        if kind == "missing":
            expected_name = str(body.get("expected", "")).strip()[:200]
            expected = find_card(expected_name) if expected_name else None
            if expected is None:
                return {"ok": False, "stored": False, "msg": 'Couldn\'t find a card called "' + expected_name + '", check the spelling?'}
            if expected["oracle_id"] == card["oracle_id"]:
                return {"ok": False, "stored": False, "msg": expected["name"] + " is the card you searched for."}
            expected_pct = best_sim(conn, card["oracle_id"], expected["oracle_id"], picked)
            if expected_pct is None:
                return {"ok": False, "stored": False, "msg": expected["name"] + " has no rules text the matcher can search, so it can never appear."}
            #the number quoted back is the one the PAGE BADGES, not the mech
            #half: a 100% mech match badges 50% here, and "it's already there at
            #100%" reads as the site denying its own page. the database keeps the
            #mech percent and the snapshot the concept half, so the review can
            #still take the blend apart
            shown_pct = expected_pct
            cpct = concept_between(conn, card["oracle_id"], expected["oracle_id"], dropped, picked, forced)
            #none means the anchor had no vector, so the page ranked on rules
            #text alone and the quoted number has to do the same
            if cpct is not None:
                snap["concept_pct"] = cpct
                shown_pct = int(round((1 - BLEND) * expected_pct + BLEND * cpct))
            full = conn.execute("""SELECT color_identity, price_usd, price_eur, cmc, type_line, game_changer, legal_commander,
                                          oracle_text, salt, can_command
                                   FROM cards WHERE oracle_id = %s""", (expected["oracle_id"],)).fetchone()
            reasons = filter_reasons(full, filters)
            #the filter box is one compiled expression, so the honest check
            #is asking the database whether this card survives it
            if filters.get("fq_sql") and not conn.execute(
                    "SELECT 1 FROM cards c WHERE c.oracle_id = %s AND (" + filters["fq_sql"] + ")",
                    [expected["oracle_id"]] + filters["fq_params"]).fetchone():
                reasons.append("your filter query hides it")
            if reasons:
                return {"ok": True, "stored": False,
                        "msg": expected["name"] + " matches at " + str(shown_pct) + "%, but your filters hide it: " + "; ".join(reasons) + "."}
            if shown_pct >= TIER_CUT:
                return {"ok": True, "stored": False,
                        "msg": expected["name"] + " is in the results at " + str(shown_pct) + "%, it may just be further down the list."}
            #a real gap: nothing hides the card, the model just scores it under the cutoff
            conn.execute("""INSERT INTO feedback (kind, anchor_id, anchor_name, expected_id, expected_name,
                                                  expected_pct, reason, picked_lines, filters, embed_model, ip)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                         (kind, card["oracle_id"], card["name"], expected["oracle_id"], expected["name"],
                          expected_pct, reason, "\n".join(picked), json.dumps(snap), model, ip))
            return {"ok": True, "stored": True,
                    "msg": "Thanks for the input. Reports like this grade the next model."}

        #tag: the line picker got an attribution wrong. WHICH WAY IT IS WRONG IS
        #NOT ASKED, it is looked up: the tag is either on the picked line right
        #now or it is not, and that decides whether the complaint is "you set
        #this aside and the line IS about it" or "you kept this and the line is
        #NOT about it". asking the user would be a second thing to get right,
        #and the answer is already in the database
        if kind == "tag":
            tag = str(body.get("tag", "")).strip()[:100]
            if not tag:
                return {"ok": False, "stored": False, "msg": "Pick which tag looks wrong first."}
            if not conn.execute("""SELECT 1 FROM card_tags WHERE oracle_id = %s AND tag = %s
                                   AND NOT inherited""", (card["oracle_id"], tag)).fetchone():
                return {"ok": False, "stored": False,
                        "msg": "That tag isn't on " + card["name"] + ", try reloading the page."}
            if not picked:
                return {"ok": False, "stored": False,
                        "msg": "Highlight the line you think this tag belongs to (or doesn't) first."}
            on_line = conn.execute("""
                SELECT 1 FROM line_tags lt JOIN lines l ON l.id = lt.line_id
                WHERE l.oracle_id = %s AND NOT l.whole AND l.line_text = ANY(%s) AND lt.tag = %s
            """, (card["oracle_id"], list(picked), tag)).fetchone() is not None
            snap["tag_was"] = "kept" if on_line else "aside"
            conn.execute("""INSERT INTO feedback (kind, anchor_id, anchor_name, tag, reason,
                                                  picked_lines, filters, embed_model, ip)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                         (kind, card["oracle_id"], card["name"], tag, reason,
                          "\n".join(picked), json.dumps(snap), model, ip))
            #lead with what the USER is claiming, not with what the picker
            #thinks. saying "the picker thinks that line IS about X" back to
            #someone who just told you it is not reads as the site arguing
            if on_line:
                said = "Logged: you say that line is NOT about " + tag + ", the picker kept it."
            else:
                said = "Logged: you say that line IS about " + tag + ", the picker set it aside."
            return {"ok": True, "stored": True,
                    "msg": said + " Disagreements like this become the labelled cards "
                           "the line picker is graded against."}

        #misplaced: the flagged card plus a few words on why it doesn't belong
        try:
            got_id = str(uuid.UUID(str(body.get("got_id", ""))))
        except ValueError:
            return {"ok": False, "stored": False, "msg": "Lost track of which result you flagged, try reloading the page."}
        got = conn.execute("SELECT oracle_id, name FROM cards WHERE oracle_id = %s", (got_id,)).fetchone()
        if got is None:
            return {"ok": False, "stored": False, "msg": "Lost track of which result you flagged, try reloading the page."}
        if not reason:
            return {"ok": False, "stored": False, "msg": "Say a few words about why it's a bad match first."}

        got_pct = best_sim(conn, card["oracle_id"], got["oracle_id"], picked)
        #the same split the missing branch makes: the database keeps the mech
        #percent and the snapshot the concept half, the review needing the two
        #axes apart to route a report.
        #the sentence quotes the number the page BADGED. quoting the mech half
        #answers "shows at 92% right now" about a card the page badged 78%
        shown_pct = got_pct
        cpct = concept_between(conn, card["oracle_id"], got["oracle_id"], dropped, picked, forced)
        #a None cpct is the anchor having no vector, which is the ranking's own
        #signal to score on rules text alone. a None got_pct is a card with no
        #searchable lines, which cannot happen for a card that was ON the page,
        #but blending it would 500 rather than say something odd
        if cpct is not None:
            snap["concept_pct"] = cpct
            if got_pct is not None:
                shown_pct = int(round((1 - BLEND) * got_pct + BLEND * cpct))
        conn.execute("""INSERT INTO feedback (kind, anchor_id, anchor_name, got_id, got_name,
                                              got_pct, reason, picked_lines, filters, embed_model, ip)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                     (kind, card["oracle_id"], card["name"], got["oracle_id"], got["name"],
                      got_pct, reason, "\n".join(picked), json.dumps(snap), model, ip))
        return {"ok": True, "stored": True,
                "msg": "Logged. " + got["name"] + " shows at " + str(shown_pct) +
                       "% right now, and reports like this become the test cases the matcher is graded against."}


#---- the review side of the feedback loop ----

#parity wakes the model service and reads lines ORDER BY random(), a scan, and
#/admin reloads after every accept and reject. one answer serves a worker for
#this long, and ?parity=1 asks again
PARITY_EVERY = 900.0

_parity = {"model": None, "at": 0.0}


def parity_due(asked):
    return asked or _parity["model"] is None or time.monotonic() - _parity["at"] >= PARITY_EVERY


def admin_allowed():
    #no ADMIN_KEY in the environment means no admin pages anywhere, and a
    #wrong key 404s instead of 403 so the page doesn't admit it exists
    return ADMIN_KEY != "" and request.args.get("key", "") == ADMIN_KEY


def report_markdown(r, line_texts, n):
    #one accepted report in the shape exam_pairs.md uses, ready to paste. missing
    #becomes a should-match entry, misplaced a should-NOT one; promotion into
    #bakeoff_lines.md happens by hand. the anchor quotes only the PICKED lines when
    #the report came from a line-picked search
    def q(lines):
        if not lines:
            return "`(card no longer in the database)`"
        return " + ".join("`" + t + "`" for t in lines)

    if r["picked_lines"]:
        anchor_lines = r["picked_lines"].split("\n")
    else:
        anchor_lines = line_texts.get(r["anchor_id"], [])
    day = r["created_at"].strftime("%Y-%m-%d")

    #the stored pcts are always MECHANICAL, and the page badged a blend, so the
    #concept half is what makes the two numbers add up. a report judged on it is
    #often an exam_concepts.md entry rather than an exam_pairs.md one.
    #
    #absent on the oldest rows, and on any card whose anchor had no vector: the
    #ranking dropped to rules text there, so the mech percent IS what was badged
    mode = ""
    try:
        snap = json.loads(r["filters"] or "{}")
    except ValueError:
        snap = {}
    if "concept_pct" in snap:
        mode = "; concept score " + str(snap["concept_pct"]) + "% (user saw the blend) - consider exam_concepts.md"

    #a tag report is not an exam_pairs.md entry at all. it belongs in the LABELS dict
    #in training/exam_attribution.py, keyed by card name and LINE INDEX, so it
    #is emitted in that shape instead: the index the picked line actually has,
    #and which way the disagreement runs. the line index is what the eval reads,
    #and it is not stored on the report (the text is), so it is looked up here
    #a decklist line the parser could not match. it is not an eval entry at
    #all: nothing about the model went wrong, the line reader did, so it is
    #emitted as what it is, a list of shapes parse_decklist should have read
    if r["kind"] == "deckline":
        return "    " + repr(r["reason"] or "") + "  # " + r["anchor_name"] + "  (" + day + ")\n"

    if r["kind"] == "tag":
        idx = "?"
        for i, t in enumerate(line_texts.get(r["anchor_id"], [])):
            if anchor_lines and t == anchor_lines[0]:
                idx = str(i)
                break
        try:
            was = json.loads(r["filters"] or "{}").get("tag_was", "?")
        except ValueError:
            was = "?"
        verb = "should NOT be on" if was == "kept" else "SHOULD be on"
        out = "    #" + r["anchor_name"] + " line " + idx + ": " + r["tag"] + " " + verb + " it"
        out += "  (user report " + day + ")\n"
        if r["reason"]:
            out += "    #  they said: " + r["reason"] + "\n"
        out += '    "' + r["anchor_name"] + '": {' + idx + ": {...}},  #" + r["tag"] + "\n"
        return out

    out = str(n) + ".\n"
    out += "    **Anchor:** " + r["anchor_name"] + " - " + q(anchor_lines) + "\n"
    if r["kind"] == "misplaced":
        out += "    **NOT:** " + (r["got_name"] or "?") + " - " + q(line_texts.get(r["got_id"], [])) + "\n"
        out += "    *user report " + day + "; the flagged card showed at " + str(r["got_pct"]) + "% mech" + mode + "; reason: " + r["reason"] + "*\n"
    else:
        out += "    **Match:** " + (r["expected_name"] or "?") + " - " + q(line_texts.get(r["expected_id"], [])) + "\n"
        note = "user report " + day + "; scored " + str(r["expected_pct"]) + "% mech against the cutoff" + mode
        if r["reason"]:
            note += "; reason: " + r["reason"]
        out += "    *" + note + "*\n"
    return out


@app.route("/admin")
def admin():
    if not admin_allowed():
        abort(404)
    with pool.connection() as conn:
        rows = conn.execute("""SELECT * FROM feedback WHERE status IN ('pending', 'accepted')
                               ORDER BY created_at DESC""").fetchall()
        #one round trip for every card picture and line text the page shows
        ids = set()
        for r in rows:
            ids.add(r["anchor_id"])
            if r["expected_id"]:
                ids.add(r["expected_id"])
            if r["got_id"]:
                ids.add(r["got_id"])
        info = {}
        line_texts = {}
        if ids:
            for c in conn.execute("SELECT oracle_id, name, image FROM cards WHERE oracle_id = ANY(%s)", (list(ids),)):
                info[c["oracle_id"]] = c
            for l in conn.execute("SELECT oracle_id, line_text FROM lines WHERE oracle_id = ANY(%s) AND NOT whole", (list(ids),)):
                line_texts.setdefault(l["oracle_id"], []).append(l["line_text"])

        #daily visitors, split the same way count_visit files them. today is
        #still accumulating in visit_seen, past days are the frozen counts, so
        #the two are read separately and stitched newest-first.
        #
        #both halves read SPLIT_COUNTS. spelling today's out here instead is what
        #once made the newest row the one row that counted bots as people
        today = _utc_day()
        live = conn.execute("SELECT " + SPLIT_COUNTS +
                            " FROM visit_seen WHERE day = %s AND html", (today,)).fetchone()
        #visit_daily.bots was added to a table that already had rows, and they
        #took the column default. a zero there means "not measured" and not "no
        #bots", so the days behind the split are marked rather than shown as
        #all-human, which reads as a collapse in traffic that never happened
        split_from = conn.execute("SELECT min(day) AS d FROM visit_daily WHERE bots > 0").fetchone()["d"]
        #the day the flags landed is half a day of rows written before they
        #existed, so it reads as a page of unproven visitors and is marked
        #instead. the ones after it are whole days
        first_measured = conn.execute(
            "SELECT min(day) AS d FROM visit_daily WHERE acted_n IS NOT NULL").fetchone()["d"]
        #a year. the table shows 14 and hides the rest behind its button, so the
        #cap is only how far back that button can walk
        rows_daily = conn.execute("""SELECT day, uniques, bots, suspect_n, acted_n, rendered_n
                                     FROM visit_daily ORDER BY day DESC LIMIT 365""").fetchall()

        #what lines.embedding actually is, against what schema.sql declares.
        #the halfvec conversion is ingest/rebuild_lines.py's job and runs by
        #hand, so this is the one place the answer is visible from a browser
        #aliased and read by name: this pool hands back dict rows, so a
        #positional index is a KeyError rather than a column
        embed_type = conn.execute("""SELECT format_type(atttypid, atttypmod) AS t FROM pg_attribute
                                     WHERE attrelid = 'lines'::regclass AND attname = 'embedding'
                                  """).fetchone()["t"]
        #the read half only. the wake is below, OUTSIDE this block: parity waits
        #up to EMBED_BUDGET (90s) on a sleeping service, and holding a pooled
        #connection that long leaves a transaction on lines for an ingest to
        #queue behind, which is how 09-22 went down
        checking = parity_due(request.args.get("parity") == "1")
        model_rows = model_client.parity_rows(conn) if checking else []

    #WAKES the model service, which is why it is on this page and nowhere else.
    #it is the standing guard against the ingest and the service drifting onto
    #different weights, and a wake costs nothing but seconds. the connection is
    #back in the pool by here: 4 wakes measured 09-23 took 7s to 13s each
    if checking:
        _parity["model"] = model_client.parity(model_rows)
        _parity["at"] = time.monotonic()
    model = _parity["model"]
    model_age = round((time.monotonic() - _parity["at"]) / 60)

    usage = [usage_row(today, live, True, first_measured is not None)]
    for u in rows_daily:
        usage.append(usage_row(u["day"], u, split_from is not None and u["day"] >= split_from,
                               u["acted_n"] is not None and u["day"] > first_measured))

    def card_bit(role, oid, name, pct):
        c = info.get(oid)
        return {"role": role, "name": name, "image": c["image"] if c else "", "pct": pct}

    pending = []
    accepted = []
    triplet_md = []
    pair_md = []
    tag_md = []
    deck_md = []
    for r in rows:
        cards = [card_bit("anchor (searched)", r["anchor_id"], r["anchor_name"], None)]
        if r["expected_id"]:
            cards.append(card_bit("should appear", r["expected_id"], r["expected_name"], r["expected_pct"]))
        if r["got_id"]:
            cards.append(card_bit("shouldn't be here", r["got_id"], r["got_name"], r["got_pct"]))
        #a tag report has no second card, its subject is a slug and a direction.
        #the direction was recorded at report time, because the attribution it
        #describes can be rebuilt before anyone reviews it
        tag_was = ""
        #WHERE it was reported from, on its own line rather than left buried in
        #the filters json. a bad match on /search is a complaint about the
        #ranking; the same words from the swap tool are about a card the site
        #actively proposed for somebody's deck, which is the stronger claim and
        #the more useful negative, so a reviewer should not have to go looking
        source = ""
        try:
            snap = json.loads(r["filters"] or "{}")
            if r["kind"] == "tag":
                tag_was = snap.get("tag_was", "")
            source = snap.get("from", "")
        except ValueError:
            pass
        view = {
            "id": r["id"], "kind": r["kind"], "cards": cards, "reason": r["reason"],
            "created": r["created_at"].strftime("%Y-%m-%d %H:%M"),
            "picked": r["picked_lines"].replace("\n", "  |  "),
            #a short prefix of the day token, enough to eyeball two reports as
            #the same source within a day, not a real address. the length check
            #is what makes that true rather than nearly true: a token is 64
            #characters, and the first twelve of anything SHORTER is most of an
            #ip, printed under the word "token"
            "filters": r["filters"], "model": r["embed_model"],
            "ip": (r["ip"] or "")[:12] if len(r["ip"] or "") == 64 else "",
            "tag": r["tag"], "tag_was": tag_was, "source": source,
        }
        if r["status"] == "pending":
            pending.append(view)
        else:
            accepted.append(view)
            if r["kind"] == "tag":
                tag_md.append(report_markdown(r, line_texts, len(tag_md) + 1))
            elif r["kind"] == "deckline":
                deck_md.append(report_markdown(r, line_texts, len(deck_md) + 1))
            elif r["kind"] == "misplaced":
                triplet_md.append(report_markdown(r, line_texts, len(triplet_md) + 1))
            else:
                pair_md.append(report_markdown(r, line_texts, len(pair_md) + 1))

    return render_template("admin.html", key=ADMIN_KEY, pending=pending, accepted=accepted,
                           triplet_md="\n".join(triplet_md), pair_md="\n".join(pair_md),
                           tag_md="\n".join(tag_md), deck_md="\n".join(deck_md), usage=usage,
                           embed_type=embed_type, declared_type=EMBED_TYPE, model=model,
                           model_age=model_age)


@app.route("/admin/act", methods=["POST"])
def admin_act():
    if not admin_allowed():
        abort(404)
    try:
        fid = int(request.form.get("id", ""))
    except ValueError:
        abort(400)
    action = request.form.get("action", "")
    #archived is where accepted reports go once they've been copied into the eval files
    if action not in ("accepted", "rejected", "archived", "pending"):
        abort(400)
    with pool.connection() as conn:
        conn.execute("UPDATE feedback SET status = %s WHERE id = %s", (action, fid))
    return redirect("/admin?key=" + ADMIN_KEY)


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


@app.route("/suggest")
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


#---- error pages ----
#these catch abort() and unmatched paths. a view returning its own (page, 404)
#does NOT come through here, which is how /search keeps its own miss page


@app.errorhandler(404)
def page_missing(e):
    return render_template("error.html", heading="That page isn't here",
                           message="The link may be wrong, or the page may have moved."), 404


@app.errorhandler(500)
def page_broke(e):
    #safe while the database is the thing that broke: base.html queries nothing
    return render_template("error.html", heading="Something went wrong",
                           message="That one is our fault. Try it again in a moment."), 500

#after force_canonical_host, so a request about to be redirected is not counted
visitors.register(app)
app.register_blueprint(crawlers_bp)
app.register_blueprint(custom_bp)


if __name__ == "__main__":
    app.run(debug=True)
