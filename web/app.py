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
from mirror import EMBED_COL, EMBED_TYPE, clean_line, concept_display, line_weight, mech_display
import visitors
from visitors import SPLIT_COUNTS, _utc_day, client_ip, usage_row, visitor_token
import model_client
#creates any missing table as it loads
from logic import boot
from logic.cards import (CARD_FIELDS, CARD_TYPES, SALT_BASIC_SQL, SALT_SKIP_BASICS, find_card,
                         is_basic_land, sideways)
from logic.concepts import BLEND, LINE_TAGS, anchor_chips, anchor_vector, concept_between
from logic.currency import (CURRENCY_LABELS, CURRENCY_SIGNS, currency_urls, price_col, price_in,
                            price_label, read_currency)
from logic.deck_import import import_allowed, import_site, import_token
from logic.decklist import (DECK_MAX_CARDS, DECK_MAX_CHARS, DECK_TRAILING_NUM, deck_norm,
                            parse_commanders, parse_decklist)
from logic.figures import (age_label, age_verdict, price_verdict, rank_label, rank_verdict,
                           salt_label, salt_verdict)
from logic.filter_reasons import best_sim, filter_reasons
from logic.filters import COMMANDER_SQL, filter_sql, read_filters
from logic.picked import build_lines, json_body, read_dropped, read_forced, read_picked
from logic.similar import TIER_CUT, find_similar
from logic.sorting import SORT_FIELDS, focus_class, read_sort, read_sort_parts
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


#a deck is original because of its WEIRDEST cards, not its average one: the mean
#over a whole list is dominated by the mana base and the removal every deck
#shares, and squashes the spread between first and last from 0.143 to 0.103.
#
#a FRACTION and not a fixed count, because precons hold 53 to 66 nonland cards:
#a fixed top 20 scored a small deck on 38% of itself against a big one's 30%, and
#the bias grew with the count (r=+0.34 against deck size at top 50, +0.26 at top
#20). a fraction is size independent by construction, and takes that to +0.19.
#
#half rather than a third, because a third of a commander deck is about the
#lands and the staples above them. reading DEEPER does not make it more accurate:
#every step costs discrimination (spread 0.143 at a third, 0.103 using every
#card), and the ranking's ends do not move at all
PRECON_TOP_FRAC = 0.5

#originality correlates with release year at r=+0.46, partly because design space
#genuinely fills up. the ranking still separates decks INSIDE one era, so the
#page says so and lets you rank like against like. bounds are inclusive
PRECON_ERAS = [
    ("all", "All precons", None, None),
    ("early", "2011-2019", 2011, 2019),
    ("mid", "2020-2022", 2020, 2022),
    ("recent", "2023 on", 2023, 9999),
]

#one query, both numbers. originality is the mean of the top N nonland
#uniqueness scores; salt is the plain sum over everything the rule above
#leaves in. each carries its own top 3 cards, because whichever column the
#board is sorted by, the row should show what MADE that number
PRECON_SQL = """
--every reading below used to open with its own `deck_cards JOIN cards`, five
--scans of the same 13,887 rows to read a different column off each. ONE scan
--here, MATERIALIZED so the five readings walk the result instead of the tables.
--the two type line tests come along as flags for the same reason: they were
--being recomputed per scan
WITH base AS MATERIALIZED (
    SELECT dc.deck_slug, dc.is_commander, c.name, c.uniqueness, c.salt,
           __PRICE__ AS price, c.edhrec_rank, c.released_at,
           c.type_line NOT LIKE '%%Land%%' AS nonland,
           NOT """ + SALT_BASIC_SQL + """ AS notbasic
    FROM deck_cards dc
    JOIN cards c ON c.oracle_id = dc.oracle_id
),
scored AS (
    SELECT deck_slug, name, uniqueness,
           row_number() OVER (PARTITION BY deck_slug ORDER BY uniqueness DESC) AS n,
           count(*) OVER (PARTITION BY deck_slug) AS held
    FROM base
    WHERE uniqueness IS NOT NULL
      AND nonland
),
rolled AS (
    --the fraction becomes a per-deck count here, so every deck is scored on
    --the same share of itself. greatest(1, ...) so a deck of one card still
    --gets a score rather than dividing by nothing.
    --
    --the top 3 come out of this SAME grouping pass. they used to be a correlated
    --subquery in the final select, which is a full scan of this CTE once per
    --deck: 166 scans each, and the five of them were 399ms of a 561ms query
    SELECT deck_slug,
           avg(uniqueness) FILTER (WHERE n <= greatest(1, round(held * %s))) AS originality,
           array_agg(name ORDER BY n) FILTER (WHERE n <= 3) AS drivers
    FROM scored GROUP BY deck_slug
),
salted AS (
    SELECT deck_slug, name, salt,
           row_number() OVER (PARTITION BY deck_slug ORDER BY salt DESC) AS sn
    FROM base
    WHERE salt IS NOT NULL""" + (" AND notbasic" if SALT_SKIP_BASICS else "") + """
),
salt_rolled AS (
    SELECT deck_slug, sum(salt) AS salt,
           array_agg(name ORDER BY sn) FILTER (WHERE sn <= 3) AS salt_drivers
    FROM salted GROUP BY deck_slug
),
--money counts EVERYTHING, basics included, unlike salt. the two are different
--kinds of number: salt is an opinion about a card and nine Islands are not
--nine times the annoyance, where price is an amount of money and a deck's
--cost genuinely includes the lands you have to own to play it
priced AS (
    SELECT deck_slug, name, price,
           row_number() OVER (PARTITION BY deck_slug ORDER BY price DESC NULLS LAST) AS pn
    FROM base
),
price_rolled AS (
    SELECT deck_slug, sum(price) AS price,
           array_agg(name ORDER BY pn) FILTER (WHERE pn <= 3) AS price_drivers
    FROM priced GROUP BY deck_slug
),
--how staple-heavy a deck is. the MEDIAN rather than the mean, because
--edhrec_rank is ordinal over the whole format and one card at rank 31000
--drags a mean somewhere no card in the deck actually sits. nonland, matching
--the originality convention: every deck runs Command Tower and it says
--nothing about which deck this is
plays AS (
    SELECT deck_slug, name, edhrec_rank,
           row_number() OVER (PARTITION BY deck_slug ORDER BY edhrec_rank) AS rn
    FROM base
    WHERE edhrec_rank IS NOT NULL AND nonland
),
play_rolled AS (
    SELECT deck_slug, percentile_cont(0.5) WITHIN GROUP (ORDER BY edhrec_rank) AS play_median,
           array_agg(name ORDER BY rn) FILTER (WHERE rn <= 3) AS play_drivers
    FROM plays GROUP BY deck_slug
),
--age off the FIRST printing date, so a reprint does not make an old card new.
--basics are out for the same reason they are out of the salt tally: thirty
--Islands at three decades each is ~900 years that say nothing about a deck
aged AS (
    SELECT deck_slug, name, released_at,
           extract(epoch FROM (now() - released_at)) / 31557600.0 AS years,
           row_number() OVER (PARTITION BY deck_slug ORDER BY released_at) AS an
    FROM base
    WHERE released_at IS NOT NULL""" + (" AND notbasic" if SALT_SKIP_BASICS else "") + """
),
age_rolled AS (
    SELECT deck_slug, sum(years) AS age_total, avg(years) AS age_mean, count(*) AS age_cards,
           array_agg(name ORDER BY an) FILTER (WHERE an <= 3) AS age_drivers
    FROM aged GROUP BY deck_slug
)
SELECT d.slug, d.name, d.code, d.release_date,
       --BLANKED here rather than handed over beside a flag: source is read in
       --four places (the board, a deck's header, the neighbour rows, the
       --ctrl-click payload) and each already asks whether there is one. a second
       --field is a check every one of them could forget
       CASE WHEN d.source_ok THEN d.source ELSE '' END AS source, r.originality,
       sr.salt, pr.price, plr.play_median,
       ar.age_total, ar.age_mean, ar.age_cards,
       r.drivers, sr.salt_drivers, pr.price_drivers, plr.play_drivers, ar.age_drivers,
       --NOT off base: this one wants the (deck_slug, oracle_id) primary key, and
       --a CTE carries no index, so reading it from base cost a 13,887 row scan
       --per deck to find the one or two commanders
       (SELECT array_agg(c2.name ORDER BY c2.name) FROM deck_cards dc2
          JOIN cards c2 ON c2.oracle_id = dc2.oracle_id
         WHERE dc2.deck_slug = d.slug AND dc2.is_commander) AS leaders
FROM decks d
JOIN rolled r ON r.deck_slug = d.slug
LEFT JOIN salt_rolled sr ON sr.deck_slug = d.slug
LEFT JOIN price_rolled pr ON pr.deck_slug = d.slug
LEFT JOIN play_rolled plr ON plr.deck_slug = d.slug
LEFT JOIN age_rolled ar ON ar.deck_slug = d.slug
ORDER BY r.originality DESC, d.name
"""

#FIVE numbers, TEN readings: cheapest and priciest are one sum read from either
#end, not two different numbers.
#
#"best" is which way the COLUMN runs to put the flattering reading first, and it
#is not decoration: most played is the LOWEST median rank, because rank 1 is the
#most played card in the format. everything else is better when bigger.
#
#"means" has to say what the FIGURE means, not what the idea means: nobody
#meeting "19.4 years" or "#1204" can tell a high score from a low one.
#
#the SCALE is deliberately NOT written down here. it was, for an afternoon, and
#all five were already drifting: age grows daily, prices move daily, and the ends
#of the board move whenever the ingest picks up a new precon. the page reads its
#own top and bottom row instead, which also makes it true of the era on screen
#how long a precon counts as new, and NOT a guess: EDHREC's salt survey runs
#once a year, so a card printed since the last one has had no chance to be voted
#on. the longest settling window the five numbers depend on, so it sets the mark.
#
#measured 2026-07-26 over the 166 precons:
#
#  cards first printed inside a year   mean salt 0.059   (n=2568)
#  cards older than that               mean salt 0.291   (n=28906)
#
#a FIFTH of the salt on 98.5% coverage, so the votes are not missing, they have
#not been cast. at deck level 18.7 against 23.4. play rate does the same more
#gently (#5216 against #4188), edhrec's rank counting decks built.
#
#prices move too but NOT reliably in one direction: new precons average $76
#against $88, so hype and reprint gluts pull opposite ways
PRECON_NEW_DAYS = 365

PRECON_METRICS = [
    {
        "key": "original", "figure": "originality", "drivers": "drivers",
        "label": "Originality",
        #NO swap axis on either reading. uniqueness is a contradiction as a sort,
        #so there is nothing here to move a deck along, and the nearest honest
        #thing ("cards fewer people play") reads as the wrong button on the wrong
        #panel. absent rather than approximated
        "decimals": 3, "best": "desc", "cards": "Most original cards",
        "noun": "originality",
        "settling": "A new deck reads as more original than it will look in five years, and that is half real: design space fills up, so a card printed today has had nobody to copy it yet.",
        "means": "Every card scores 0 to 1: one minus how close its nearest match "
                 "anywhere in Magic gets, so 0.30 means something out there is 70% "
                 "like it. A deck's figure is the average across its most original "
                 "half of nonland cards, so it climbs by holding cards with less "
                 "competition, never by holding more cards.",
        "desc": {
            "key": "original", "label": "Most original", "first": "most original",
            "more": "more original", "swap": None,
            "cards": "Most original cards",
            "h1": "The most original Commander precons",
            "lede": "Every preconstructed Commander deck, ranked by how unusual its "
                    "cards are. Not how strong, not how expensive, and not how "
                    "popular: <strong>how little the rest of Magic looks like "
                    "it</strong>. A card scores high here when nothing else in the "
                    "game does what it does.",
            "meta": "Every Commander precon ranked by how original its cards are, "
                    "measured against every Magic card ever printed. Which precons "
                    "play what nothing else does.",
        },
        "asc": {
            "key": "unoriginal", "label": "Least original", "first": "least original",
            "more": "less original", "swap": None,
            "cards": "Least original cards",
            "h1": "The least original Commander precons",
            "lede": "Every preconstructed Commander deck, ranked from the ones built "
                    "almost entirely out of <strong>cards the rest of the format "
                    "also plays</strong>. Familiar is not the same as bad: these are "
                    "the decks a new player will recognise most of.",
            "meta": "Every Commander precon ranked from least original first: the "
                    "decks built out of the format's usual suspects, against every "
                    "Magic card ever printed.",
        },
    },
    {
        "key": "salt", "figure": "salt", "drivers": "salt_drivers",
        "label": "Salt",
        "decimals": 1, "best": "desc", "cards": "Saltiest cards",
        "noun": "salt",
        "settling": "A new deck reads milder than it is, and this is the biggest gap on the board. EDHREC's survey runs once a year, so cards printed since the last one have had no chance to be voted on: they average 0.06 salt against 0.29 for everything older. Read a new deck's salt as a floor.",
        "means": "EDHREC's annual survey asks players which cards they least enjoy "
                 "facing, scoring each 0 to about 3: Stasis is 3.06, Rhystic Study "
                 "2.73, Mind Stone a flat 0. A deck's figure is those scores added "
                 "up, so it gets there either through a few famous offenders or a "
                 "long tail of mildly irritating ones. The one number here that is "
                 "an opinion rather than a measurement.",
        "desc": {
            "key": "salt", "label": "Saltiest", "first": "saltiest",
            "more": "saltier", "swap": ("salt", "asc"),
            "cards": "Saltiest cards",
            "h1": "The saltiest Commander precons",
            "lede": "Every preconstructed Commander deck, ranked by how much its "
                    "cards annoy people. This is the one ranking here built on "
                    "<strong>opinion rather than measurement</strong>: it comes from "
                    "EDHREC's salt survey, where players vote on the cards they "
                    "least enjoy facing.",
            "meta": "Every Commander precon ranked by how much its cards annoy "
                    "people, from EDHREC's salt survey. Which precons run the cards "
                    "players least enjoy facing.",
        },
        "asc": {
            "key": "mild", "label": "Mildest", "first": "mildest",
            "more": "milder", "swap": ("salt", "desc"),
            "cards": "Mildest cards",
            "h1": "The mildest Commander precons",
            "lede": "Every preconstructed Commander deck, ranked from the ones "
                    "<strong>nobody minds losing to</strong>. Low salt is the good "
                    "news if you are handing a deck to someone at a table that has "
                    "to keep liking each other afterwards.",
            "meta": "Every Commander precon ranked from the least salty first, using "
                    "EDHREC's salt survey. The precons that annoy a table least.",
        },
    },
    {
        "key": "price", "figure": "price", "drivers": "price_drivers",
        "label": "Price",
        "decimals": 2, "best": "desc", "cards": "Priciest cards",
        "noun": "of cards",
        "settling": "A new deck's price is the one still moving, and it does not run one way: release hype pushes up, the reprint glut of a freshly opened set pushes down. Today's figure is exactly that, today's.",
        "means": "The cheapest paper printing of every card, added together: what "
                 "the hundred cards cost to own as singles, not what the sealed box "
                 "sells for. That is why one reserved list card can put a deck above "
                 "four decks of staples. Basic lands count toward the total but are "
                 "left out of the card list below, since thirty Islands are not what "
                 "anyone means by a deck's cheapest cards.",
        "desc": {
            "key": "price", "label": "Most expensive", "first": "most expensive",
            "more": "worth more", "swap": ("price", "asc"),
            "cards": "Priciest cards",
            "h1": "The most expensive Commander precons",
            "lede": "Every preconstructed Commander deck, ranked by what its cards "
                    "are worth as singles. <strong>The cheapest paper printing of "
                    "each card, added up</strong>, refreshed from Scryfall daily.",
            "meta": "Every Commander precon ranked by what its cards cost as singles, "
                    "using the cheapest paper printing of each, refreshed from "
                    "Scryfall daily.",
        },
        "asc": {
            "key": "cheap", "label": "Cheapest", "first": "cheapest",
            "more": "worth less", "swap": ("price", "desc"),
            "cards": "Cheapest cards",
            "h1": "The cheapest Commander precons",
            "lede": "Every preconstructed Commander deck, ranked from the ones whose "
                    "cards are <strong>worth the least as singles</strong>. Useful "
                    "backwards: a cheap list is a cheap deck to rebuild, and a "
                    "cheap deck to borrow ideas from.",
            "meta": "Every Commander precon ranked from the cheapest first, by what "
                    "its cards cost as singles at the cheapest paper printing of each.",
        },
    },
    {
        "key": "played", "figure": "play_median", "drivers": "play_drivers",
        #"Play rate", the name /search's sort uses and the name every tooltip on
        #the site says. "Played cards" here would be both a second name for one
        #metric and nearly its own readings' names ("most played cards", "least
        #played cards") a word short
        "label": "Play rate",
        "decimals": 0, "best": "asc", "cards": "Most played cards",
        "noun": "median play rate",
        "settling": "A new deck reads as less played than it will be. EDHREC's rank counts how many decks run a card, and that accumulates: precons from the last year average a median of #5216 against #4188 for the rest, mostly the format not having got round to them.",
        "means": "EDHREC ranks every card by how many Commander decks run it, #1 "
                 "being the most played in the format. A deck's figure is the median "
                 "rank across its nonland cards, so #1200 means half this deck sits "
                 "inside the format's twelve hundred most played cards. A smaller "
                 "number is the deck built out of staples.",
        "desc": {
            "key": "played", "label": "Most played cards", "first": "most played cards",
            "more": "more played", "swap": ("played", "asc"),
            "cards": "Most played cards",
            "h1": "The Commander precons with the most played cards",
            "lede": "Every preconstructed Commander deck, ranked by how much of it "
                    "the format actually plays. <strong>The median EDHREC rank of "
                    "its nonland cards</strong>, so the decks at the top are the "
                    "ones built from cards everybody already runs.",
            "meta": "Every Commander precon ranked by how played its cards are, using "
                    "the median EDHREC rank of its nonland cards. The precons built "
                    "out of staples.",
        },
        "asc": {
            "key": "obscure", "label": "Least played cards", "first": "least played cards",
            "more": "less played", "swap": ("played", "desc"),
            "cards": "Least played cards",
            "h1": "The Commander precons with the least played cards",
            "lede": "Every preconstructed Commander deck, ranked from the ones whose "
                    "cards <strong>almost nobody else runs</strong>. The median "
                    "EDHREC rank of its nonland cards, read from the far end: these "
                    "decks are where the cards you have never seen live.",
            "meta": "Every Commander precon ranked from least played first, by the "
                    "median EDHREC rank of its nonland cards. The precons full of "
                    "cards nobody runs.",
        },
    },
    {
        "key": "age", "figure": "age_mean", "drivers": "age_drivers",
        "label": "Card age",
        "decimals": 1, "best": "desc", "cards": "Oldest cards",
        "noun": "a card on average",
        "settling": "This is the one number a new deck does not distort, because being new is the thing it measures. It still climbs on its own: every figure here is counted from today, so the whole board ages a year every year.",
        "means": "How long ago each card was first printed, averaged across the "
                 "deck. A reprint does not make an old card new, so a deck published "
                 "last year and stuffed with reprints still reads old. The total "
                 "underneath is every card's age added together; the ranking uses "
                 "the average, because a sum quietly rewards the bigger deck for "
                 "being bigger.",
        "desc": {
            "key": "age", "label": "Oldest cards", "first": "oldest",
            "more": "older", "swap": ("released", "desc"),
            "cards": "Oldest cards",
            "h1": "The Commander precons with the oldest cards",
            "lede": "Every preconstructed Commander deck, ranked by <strong>how far "
                    "back its cards were first printed</strong>. Not when the deck "
                    "came out: when the cards in it did, averaged across the list.",
            "meta": "Every Commander precon ranked by how old its cards are, measured "
                    "from each card's first printing rather than the date the deck "
                    "shipped.",
        },
        "asc": {
            "key": "new", "label": "Newest cards", "first": "newest",
            "more": "newer", "swap": ("released", "asc"),
            "cards": "Newest cards",
            "h1": "The Commander precons with the newest cards",
            "lede": "Every preconstructed Commander deck, ranked from the ones built "
                    "from <strong>cards the game printed most recently</strong>. "
                    "Measured from each card's first printing, so a pile of "
                    "reprints does not count as new.",
            "meta": "Every Commander precon ranked from the newest cards first, "
                    "measured from each card's first printing rather than the date "
                    "the deck shipped.",
        },
    },
]

#the flat list the board's nav, its urls and the standings walk: one entry per
#metric per direction, ten in all. built rather than typed so a metric cannot
#gain a reading on one page and not the other, which is the drift the single
#PRECON_SORTS list was there to prevent in the first place
PRECON_SORTS = []

for _m in PRECON_METRICS:
    for _d in ("desc", "asc"):
        PRECON_SORTS.append(dict(_m[_d], dir=_d, metric=_m,
                                 figure=_m["figure"], drivers=_m["drivers"],
                                 decimals=_m["decimals"], cards=_m["cards"],
                                 means=_m["means"], settling=_m["settling"]))

PRECON_SORT_BY_KEY = {s["key"]: s for s in PRECON_SORTS}

#the default reading of each metric, which is what the detail pages open on and
#what an unqualified link means
PRECON_DEFAULT = PRECON_SORTS[0]


def sort_column_order(sort):
    #which way the COLUMN runs for this reading. the metric knows which
    #direction of its own number is the flattering one, and the reading either
    #wants that end or the other, so this is one xor rather than a table
    best = sort["metric"]["best"]
    return best if sort["dir"] == "desc" else ("asc" if best == "desc" else "desc")


def read_precon_sort():
    #an unknown sort falls back to originality rather than 404ing, same as
    #every other url reader here
    return PRECON_SORT_BY_KEY.get(request.args.get("sort", ""), PRECON_DEFAULT)


def figure_units(key, cur):
    #the figure's units. price needs the sign of whichever currency the toggle
    #is showing, age needs a word or "12.4" means nothing, play rate needs the
    #hash that says "rank" everywhere else on the site
    return ({"price": CURRENCY_SIGNS[cur], "played": "#"}.get(key, ""),
            " years" if key == "age" else "")


#same shape as the seed cache: the board is identical for everyone and only
#moves when the ingest reruns, so it is worth an hour of not asking.
#
#the query costs ~600ms against railway from home, measured 2026-07-26. it was
#~130ms when it computed two numbers, and five aggregates over deck_cards is what
#the other 470 bought. that is far too much to pay per visit and nothing to pay
#once an hour, which is the whole reason this cache exists, but it does mean a
#cold board is a visibly slow page rather than an imperceptibly slow one.
#
#keyed by currency, and only the three in CURRENCY_SIGNS can ever get in, so
#three entries is the ceiling and the url cannot grow this without bound
_precon_cache = {}


def precon_board(currency="usd"):
    #keyed by currency because the price total is a real sum in ONE currency
    #rather than a number that can be converted afterwards: pounds are derived
    #per CARD from whichever of the two prices that card has, so a pound total
    #is not the dollar total times a rate
    hit = _precon_cache.get(currency)
    if hit and time.time() - hit["at"] < 3600:
        return hit["rows"]
    try:
        with pool.connection() as conn:
            #filled at query time, never baked into the constant: price_col
            #builds the pound expression out of the DAY'S rates, and a module
            #level string would freeze whatever they were at import
            sql = PRECON_SQL.replace("__PRICE__", price_col(currency))
            rows = [dict(r) for r in conn.execute(sql, (PRECON_TOP_FRAC,)).fetchall()]
    except Exception:
        return hit["rows"] if hit else []
    _precon_cache[currency] = {"at": time.time(), "rows": rows}
    return rows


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


#how many cards ANY list on this site reveals at a time: the standing panels,
#the deck grid on /deck/view and on a precon page. one number, so a fix to one
#batching control is a fix to all of them.
#
#16 rather than 12: four rows of four on the results grid's own column count
DECK_SECTION = 16

#48 is about half a commander deck, which is where these lists stop meaning
#anything: originality scores only the top half, salt and age drop basic lands,
#play rate drops all lands, so by this depth the rows are the cards every deck
#shares. fetched WITH the page and revealed by the button, because /deck/read is
#a POST result with no url to ask again at
DECK_EVIDENCE_MAX = 48

#every predicate here is a TRANSCRIPTION of the matching CTE in PRECON_SQL and
#has to stay one: a card the ranking did not count must never turn up in the
#evidence for it.
#__PRICE__ is filled at query time from the day's rates, same as the board
DECK_EVIDENCE = {
    "original": {"where": "c.uniqueness IS NOT NULL AND c.type_line NOT LIKE '%%Land%%'",
                 "order": "c.uniqueness DESC", "value": "c.uniqueness", "decimals": 2},
    "salt": {"where": "c.salt IS NOT NULL" + (" AND NOT " + SALT_BASIC_SQL if SALT_SKIP_BASICS else ""),
             "order": "c.salt DESC", "value": "c.salt", "decimals": 2},
    #the ONE place the evidence deliberately does not match the ranking. the
    #price TOTAL counts basic lands, a deck's cost including the lands you must
    #own; the price LIST does not, because it reads from both ends and the cheap
    #end of a commander deck is thirty Islands.
    #an omission, NEVER an addition: every card listed is one the total counted,
    #which is the safe direction to break the rule in
    "price": {"where": "__PRICE__ IS NOT NULL" + (" AND NOT " + SALT_BASIC_SQL if SALT_SKIP_BASICS else ""),
              "order": "__PRICE__ DESC", "value": "__PRICE__", "decimals": 2},
    "played": {"where": "c.edhrec_rank IS NOT NULL AND c.type_line NOT LIKE '%%Land%%'",
               "order": "c.edhrec_rank", "value": "c.edhrec_rank", "decimals": 0},
    "age": {"where": "c.released_at IS NOT NULL" + (" AND NOT " + SALT_BASIC_SQL if SALT_SKIP_BASICS else ""),
            "order": "c.released_at", "value": "extract(epoch FROM (now() - c.released_at)) / 31557600.0",
            "decimals": 1},
}


def metric_cards(conn, oracle_ids, key, currency, limit=DECK_EVIDENCE_MAX):
    #asks for the pictures either way, rather than a second query when someone
    #expands the list.
    #
    #BOTH ENDS in ONE list, ordered from the top: rendering a second list for the
    #flipped reading doubled a page already at 388kb, and the flipped reading is
    #the same cards backwards. hence the cap applied per END rather than to the
    #query, and a deck small enough for the slices to overlap keeping everything
    ev = DECK_EVIDENCE[key]
    price = price_col(currency)
    #uniqueness comes back for EVERY panel, not just originality: it is the badge
    #beside the name wherever a card is drawn, and it holds still while the panels
    #change underneath it
    sql = """
        SELECT c.oracle_id, c.name, c.type_line, c.mana_cost, c.layout,
               c.image, c.image_back, c.scryfall_uri, c.edhrec_rank, c.salt,
               c.price_usd, c.price_eur, c.released_at, c.uniqueness,
               (""" + ev["value"].replace("__PRICE__", price) + """) AS value
        FROM cards c
        WHERE c.oracle_id = ANY(%s::uuid[]) AND (""" + ev["where"].replace("__PRICE__", price) + """)
        ORDER BY """ + ev["order"].replace("__PRICE__", price) + """, c.name
    """
    try:
        #NO limit on the query: both ends are wanted and the database can only cut
        #one off. asking for twice the cap instead reads the bottom end out of the
        #MIDDLE of the list, so a pile with more than 96 qualifying cards offers
        #rows 49 to 96 as its mildest and cheapest, which they are not
        rows = conn.execute(sql, ([str(o) for o in oracle_ids],)).fetchall()
    except Exception:
        return []
    #the two ends, deduped by keeping the middle out. on a commander deck the
    #slices usually overlap and this is the whole list, which is the cheap case
    #and the useful one
    if len(rows) > limit * 2:
        rows = list(rows[:limit]) + list(rows[-limit:])
    prefix, suffix = figure_units(key, currency)
    out = []
    for r in rows:
        c = dict(r)
        c["sideways"] = sideways(c["layout"], c["type_line"])
        c["flip"] = c["layout"] == "flip"
        c["price_label"] = price_label(c, currency)
        c["rank_label"] = rank_label(c["edhrec_rank"])
        c["salt_label"] = "%.2f" % c["salt"] if c["salt"] is not None else ""
        c["age_label"] = age_label(c["released_at"])
        #two decimals, the same as the ordered list this grid sits under and the
        #same as the originality panel's own card figures. NOT the three the
        #deck's overall figure carries: that one is separating 166 precons from
        #each other, where a card is just saying roughly how unusual it is
        c["badge"] = ("%.2f" % c["uniqueness"]) if c["uniqueness"] is not None else ""
        value = float(c["value"]) if c["value"] is not None else 0.0
        #the card's own reading of the number the panel is about, printed the
        #same way the deck's figure above it is, so the two are obviously the
        #same measurement at two scales
        c["figure"] = prefix + ("%.*f" % (ev["decimals"], value)) + suffix
        out.append(c)
    return out


_deck_ids_cache = {}


def precon_deck(slug):
    #which cards a precon holds AND how many of each, cached for an hour like
    #everything else about the board: it only moves when the ingest reruns, and
    #five metric queries per page view should not each ask the same question
    hit = _deck_ids_cache.get(slug)
    if hit and time.time() - hit["at"] < 3600:
        return hit
    try:
        with pool.connection() as conn:
            rows = conn.execute("SELECT oracle_id, count FROM deck_cards WHERE deck_slug = %s",
                                (slug,)).fetchall()
    except Exception:
        return hit or {"at": 0, "ids": [], "counts": {}}
    hit = {"at": time.time(), "ids": [r["oracle_id"] for r in rows],
           "counts": {str(r["oracle_id"]): r["count"] for r in rows}}
    _deck_ids_cache[slug] = hit
    return hit


def precon_ids(slug):
    #the lens reads a deck as a set of ideas, so the copies never reach it
    return precon_deck(slug)["ids"]


def deck_uniqueness(oracle_ids):
    #every nonland card in the pile with its originality score, which is the
    #one figure the pasted path has to work out for itself: the other four come
    #back from deck_metrics as single numbers, and this one is an average over
    #a SLICE of the deck, so the slice has to be picked here.
    #
    #the predicate matches PRECON_SQL's scored CTE exactly, so one number is not
    #computed under two different rules. the lens query also requires a card to
    #have rules lines, which changes nothing (uniqueness is derived from lines,
    #so a card without any has none) and is still a second rule
    if not oracle_ids:
        return []
    try:
        with pool.connection() as conn:
            return [dict(r) for r in conn.execute("""
                SELECT oracle_id, name, type_line, uniqueness AS global_u
                FROM cards
                WHERE oracle_id = ANY(%s::uuid[])
                  AND uniqueness IS NOT NULL AND type_line NOT LIKE '%%Land%%'
                ORDER BY uniqueness DESC
            """, ([str(o) for o in oracle_ids],)).fetchall()]
    except Exception:
        return []


def originality_of(cards, frac=PRECON_TOP_FRAC):
    #the same number the leaderboard ranks on, so a pasted list and a precon are
    #measured identically. a fraction rather than a count matters more here,
    #a pasted list being any size at all.
    #an unscored card is SKIPPED, never counted as zero: the board's query drops
    #them the same way, and the two have to agree or a pasted list is ranked
    #against a population measured by a different rule
    vals = sorted((c["global_u"] for c in cards if c["global_u"] is not None), reverse=True)
    if not vals:
        return 0.0
    keep = max(1, round(len(vals) * frac))
    vals = vals[:keep]
    return sum(vals) / len(vals)


def deck_salt(oracle_ids):
    #counted per DISTINCT card, never per copy: nine Islands are not nine times
    #the annoyance of one, and it is the only way this agrees with the board
    if not oracle_ids:
        return 0.0
    basic = (" AND NOT " + SALT_BASIC_SQL) if SALT_SKIP_BASICS else ""
    try:
        with pool.connection() as conn:
            row = conn.execute("""
                SELECT sum(c.salt) AS total FROM cards c
                WHERE c.oracle_id = ANY(%s::uuid[]) AND c.salt IS NOT NULL""" + basic,
                               ([str(o) for o in oracle_ids],)).fetchone()
    except Exception:
        return 0.0
    return float(row["total"]) if row and row["total"] is not None else 0.0


def deck_panels(conn, oracle_ids, figures, board, cur, slug=None):
    #the SAME five panels whether the deck came out of the precon table or a
    #paste box: /precons/<slug> and /deck/read are one page about different decks.
    #
    #each panel carries BOTH readings and shows one, being one measurement with a
    #switch on it. the CARDS are not duplicated for the second: they are the same
    #cards backwards, and a second copy of five lists on a 388kb page is the
    #version that stops loading on a phone. the browser reverses them
    panels = []
    for m in PRECON_METRICS:
        figure = figures.get(m["key"])
        figure = None if figure is None else float(figure)
        readings = {}
        for d in ("desc", "asc"):
            #"better" is the COLUMN direction, so the flipped reading walks the
            #board the other way. it is the metric's own best for the top
            #reading and the opposite for the bottom one, which is the one xor
            #that keeps play rate from reading backwards
            best = m["best"] if d == "desc" else ("asc" if m["best"] == "desc" else "desc")
            stand = deck_standing(board, m["figure"], best, figure, slug=slug)
            if stand is None:
                break
            r = m[d]
            readings[d] = dict(stand, label=r["label"], reading=r["first"],
                               sort_key=r["key"], more=r["more"],
                               cards_label=r["cards"],
                               #the offer is the axis pointing AWAY from the end
                               #on screen. reading "saltiest" and being offered
                               #"saltier" is the tool agreeing with you rather
                               #than helping
                               swap=({"axis": r["swap"][0], "dir": r["swap"][1],
                                      "goal": SWAP_AXES[r["swap"]]["goal"]}
                                     if r["swap"] else None))
        if len(readings) != 2:
            continue
        prefix, suffix = figure_units(m["key"], cur)
        panels.append({"key": m["key"], "readings": readings,
                       #the metric's own name, for the "rank by" chips. NOT a
                       #reading's label: "Salt" is the measurement, "Saltiest"
                       #is one end of it and the row beside it picks that
                       "label": m["label"],
                       #which of the five figures this panel puts in ink. the
                       #cards below it carry all five either way, exactly as
                       #they do on a search: the panel changes which one the
                       #eye lands on and nothing else about the row
                       "focus": focus_class(m["key"]),
                       "figure": figure, "decimals": m["decimals"],
                       "means": m["means"], "settling": m["settling"],
                       "cards_label": m["cards"], "noun": m["noun"],
                       "prefix": prefix, "suffix": suffix,
                       "cards": metric_cards(conn, oracle_ids, m["key"], cur),
                       #the sum is the memorable fact and the mean is the one
                       #the ranking can honestly use, so age prints both and
                       #every other metric prints one
                       "total_years": figures.get("age_total") if m["key"] == "age" else None,
                       "age_cards": figures.get("age_cards") if m["key"] == "age" else None})
    return panels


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


#----- the paste box: someone else's decklist, read through the same lens -----

#below this many nonland cards the precon comparison is not offered. not about
#unequal counts, a fraction already handling that, but about NOISE: half of a
#six card list is three cards, and a three card mean says nothing
DECK_MIN_FOR_RANK = 20


#how many precons sit either side of the deck in each standing. enough to see
#what it landed between, short enough that five of these on one page is still
#a page. the whole board is one click away on /precons
DECK_WINDOW = 3


def deck_metrics(conn, oracle_ids, currency):
    #computed EXACTLY as PRECON_SQL computes them for a precon: a standing is a
    #comparison, and two numbers arrived at differently are not comparable. every
    #predicate below transcribes the matching CTE, and if one moves both must.
    #SALT_BASIC_SQL already carries its percent signs DOUBLED, every query using
    #it being parameterised, so it goes in untouched
    basic = SALT_BASIC_SQL
    ids = [str(o) for o in oracle_ids]
    row = conn.execute("""
        SELECT
          (SELECT sum(""" + price_col(currency) + """) FROM cards c
            WHERE c.oracle_id = ANY(%s::uuid[])) AS price,
          (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY c.edhrec_rank) FROM cards c
            WHERE c.oracle_id = ANY(%s::uuid[]) AND c.edhrec_rank IS NOT NULL
              AND c.type_line NOT LIKE '%%Land%%') AS play_median,
          (SELECT avg(extract(epoch FROM (now() - c.released_at)) / 31557600.0) FROM cards c
            WHERE c.oracle_id = ANY(%s::uuid[]) AND c.released_at IS NOT NULL
              AND NOT """ + basic + """) AS age_mean,
          (SELECT sum(extract(epoch FROM (now() - c.released_at)) / 31557600.0) FROM cards c
            WHERE c.oracle_id = ANY(%s::uuid[]) AND c.released_at IS NOT NULL
              AND NOT """ + basic + """) AS age_total,
          (SELECT count(*) FROM cards c
            WHERE c.oracle_id = ANY(%s::uuid[]) AND c.released_at IS NOT NULL
              AND NOT """ + basic + """) AS age_cards
    """, (ids, ids, ids, ids, ids)).fetchone()
    return dict(row) if row else {}


def standing_band(stand):
    #"saltier than 26 of the 167" reads as 26th to about half the people who see
    #it, which is the opposite of what it says. a percentage of the board fixes
    #that, and it is read FROM THE NEARER END: "top 84%" is a true and useless
    #way to say 141st of 167.
    #
    #the two readings of a panel each sort from their own end, so a deck that is
    #bottom 16% of the saltiest is top 16% of the mildest. the same fact twice,
    #and it agrees with itself either way round
    place, of = stand["place"], stand["of"]
    if place * 2 <= of:
        stand["band_end"] = "top"
        share = place / of
    else:
        stand["band_end"] = "bottom"
        share = (of - place + 1) / of
    #never 0%: first of 167 is 0.6% and "the top 0%" is not a place
    stand["band_pct"] = max(1, int(round(share * 100)))
    return stand


def deck_standing(board, key, best, figure, slug=None):
    #"better" is the metric's OWN direction, never bigger-is-better: on play rate
    #a smaller median is more played, and getting that backwards tells someone
    #their pile of staples is the most obscure deck in the format.
    #
    #a precon passes its SLUG and is already a row, so it is located rather than
    #inserted. a pasted deck is dropped in at the position its figure earns,
    #making the population one bigger. both come back in the same shape
    if figure is None:
        return None
    rows = [r for r in board if r.get(key) is not None]
    rows.sort(key=lambda r: (float(r[key]) if best == "asc" else -float(r[key]), r["name"]))

    if slug is not None:
        at = next((i for i, r in enumerate(rows) if r["slug"] == slug), None)
        if at is None:
            return None
        window = []
        for i in range(max(0, at - DECK_WINDOW), min(len(rows), at + DECK_WINDOW + 1)):
            r = rows[i]
            #source rides along for the ctrl-click, these being precon links
            #like the board's
            window.append({"place": i + 1, "name": r["name"], "slug": r["slug"],
                           "source": r.get("source"),
                           "figure": float(r[key]), "you": i == at})
        return standing_band({"place": at + 1, "beaten": len(rows) - at - 1,
                              "of": len(rows), "window": window})

    better = 0
    for r in rows:
        v = float(r[key])
        if (v < figure) if best == "asc" else (v > figure):
            better += 1
        else:
            break
    #places come off the slice INDICES, never a lookup by value: two decks can
    #hold the identical figure, and a lookup hands back the first for both
    window = []
    start = max(0, better - DECK_WINDOW)
    for i in range(start, better):
        r = rows[i]
        window.append({"place": i + 1, "name": r["name"], "slug": r["slug"],
                       "figure": float(r[key]), "you": False})
    window.append({"place": better + 1, "name": "Your deck", "slug": None,
                   "figure": figure, "you": True})
    for i in range(better, min(len(rows), better + DECK_WINDOW)):
        r = rows[i]
        #everything below the deck shifts down one, because the deck is now
        #sitting above them
        window.append({"place": i + 2, "name": r["name"], "slug": r["slug"],
                       "figure": float(r[key]), "you": False})
    #"of" counts the deck itself in, so the sentence reads 12th of 167 whether
    #the deck was already on the board or has just been dropped onto it
    return standing_band({"place": better + 1, "beaten": len(rows) - better,
                          "of": len(rows) + 1, "window": window})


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


#----- the decks that get to have two -----

#the keyword at the head of a rules line, with or WITHOUT its reminder text: the
#ability often prints bare, Jeska, Thrice Reborn being a lone "Partner" and Volo,
#Itinerant Scholar a lone "Choose a Background", so reading the reminder alone
#missed six cards
PARTNER_KEYWORDS = ("Partner", "Choose a Background", "Doctor's companion",
                    "Friends forever")

PARTNER_LINE = re.compile(r"(?:^|\n)(?:" + "|".join(PARTNER_KEYWORDS) +
                          r")(?=[ ,.:—-]|$)", re.I)

#wizards' own templating for this whole family, and the half that catches the
#NEXT mechanic of the shape without anyone editing the list above
PARTNER_SAID = re.compile(r"you can have two commanders|as a second commander", re.I)

#"Partner with Haldan, Avid Arcanist (When this creature enters...)". the name
#runs to the reminder text or to the end of the line
PARTNER_WITH = re.compile(r"(?:^|\n)Partner with ([^(\n]+)", re.I)


def partner_kind(card):
    #WHICH second-commander ability, not just whether: friends forever pairs with
    #friends forever and never with partner, and "partner with X" pairs with the
    #one card it names. checked against scryfall's four keyword searches over the
    #whole pool, 187 cards and no misses
    text = card.get("oracle_text") or ""
    named = PARTNER_WITH.search(text)
    if named:
        return "with:" + " ".join(named.group(1).split()).rstrip(".").lower()
    low = text.lower()
    #before the bare-keyword check below, which "Partner—Friends forever" also matches
    for word in ("friends forever", "doctor's companion", "choose a background"):
        if word in low:
            return word
    hit = PARTNER_LINE.search(text)
    if hit:
        #"Partner—Character select" pairs only with the same variant
        return text[hit.start():].lstrip("\n").split("(")[0].split("\n")[0].strip().lower()
    #a shape nobody has printed yet, saying so in wizards' own words
    return "second commander" if PARTNER_SAID.search(text) else ""


#which type line the other half of these two carries, they being the only pairs
#where one side holds the keyword and the other is identified by type
PARTNER_HALVES = {"choose a background": "Background", "doctor's companion": "Doctor"}


def pairs_with(a, b, kind_of=partner_kind):
    #could a sit beside b? asked one way round, so callers ask twice: a Background
    #holds no keyword and it is the other half that names it
    kind = kind_of(a)
    if not kind:
        return False
    if kind.startswith("with:"):
        return kind[5:] == b["name"].lower()
    if kind in PARTNER_HALVES:
        return PARTNER_HALVES[kind] in (b.get("type_line") or "")
    #the same ability on both, so friends forever never pairs with plain partner
    return kind == kind_of(b)


def commander_pair(cards):
    #the deck's commander, or its two, out of everything in the list that could
    #lead it. 0, 1 or 2 names.
    #
    #EXACTLY TWO CANDIDATES IN THE WHOLE DECK, or nothing. a pasted list does not
    #say who the commander is, and searching a longer list for a pair reads the
    #wrong one: of the 166 precons, 15 hold a partner pair down in the 99 (Abzan
    #Armor is led by Felothar and plays Ikra Shidiqi beside Sidar Kondo), and the
    #Doctor Who decks hold several companions and several Doctors.
    #
    #this names the deck, so a wrong pair is a deck called after two cards it
    #merely contains. ambiguity comes back empty and the picker asks
    if len(cards) == 1:
        return [cards[0]["name"]]
    if len(cards) != 2:
        return []
    a, b = cards
    if pairs_with(a, b) or pairs_with(b, a):
        return sorted([a["name"], b["name"]])
    return []


def header_pair(said, rows):
    #the export named them, so no guessing: resolve to our own spelling and keep
    #the header's order, which is the one the deck is written under
    if not said:
        return []
    by_norm = {deck_norm(r["name"]): r["name"] for r in rows}
    out = []
    for name in said:
        #whole name first, THEN with a stranded collector number off: twelve real
        #cards end in a digit. same order parse_decklist uses
        got = by_norm.get(deck_norm(name))
        if got is None:
            trimmed = DECK_TRAILING_NUM.sub("", name).strip()
            got = by_norm.get(deck_norm(trimmed)) if trimmed and trimmed != name else None
        if got and got not in out:
            out.append(got)
    return out[:2]


def leader_picker(rows):
    #every candidate with the ones it may sit beside, worked out HERE so the rule
    #lives in python only. the browser reads mates and never reasons about them.
    #
    #partner_kind once a card and not once a pair: every pair asks it up to four
    #times, and a paste of 250 legends is 62,000 pairs of regexes
    kinds = {}

    def kind_of(c):
        if c["name"] not in kinds:
            kinds[c["name"]] = partner_kind(c)
        return kinds[c["name"]]

    return [{"name": a["name"],
             "mates": [b["name"] for b in rows
                       if b["name"] != a["name"]
                       and (pairs_with(a, b, kind_of) or pairs_with(b, a, kind_of))]}
            for a in rows]


def deck_leaders(conn, oracle_ids):
    #whoever in this pile could lead it, through COMMANDER_SQL, the same test the
    #search's "commanders only" filter uses. the picker falls back to the whole
    #list when a pile has none.
    #
    #the ROWS and not the names: commander_pair reads the text and the type line
    try:
        return [dict(r) for r in conn.execute("""
            SELECT name, type_line, oracle_text FROM cards c
            WHERE oracle_id = ANY(%s::uuid[]) AND """ + COMMANDER_SQL + """
            ORDER BY name
        """, ([str(o) for o in oracle_ids],)).fetchall()]
    except Exception:
        return []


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


#----- the swap tool: the lens with a hand on it -----

#where every row into the tool starts unless it was told otherwise. cheaper,
#because a budget alternative is the ask that holds up whatever the page before
#it was about. all eight are on the control, see partials/deckways.html
SWAP_DEFAULT = ("price", "asc")


def deck_swappable(conn, oracle_ids, currency):
    #every card in the list that could be swapped at all, with the columns the
    #axes read. cards with no rules lines are dropped here rather than later:
    #matching happens on LINES, so a card without any can never produce a
    #suggestion, and queueing one walks the user to an empty page with no
    #explanation for why that card and not another
    return [dict(r) for r in conn.execute("""
        SELECT DISTINCT c.oracle_id, c.name, c.type_line, c.mana_cost, c.cmc,
               c.image, c.image_back, c.layout, c.scryfall_uri, c.edhrec_rank,
               c.released_at, c.salt, c.price_usd, c.price_eur,
               """ + price_col(currency) + """ AS price
        FROM cards c
        WHERE c.oracle_id = ANY(%s::uuid[])
          AND EXISTS (SELECT 1 FROM lines l WHERE l.oracle_id = c.oracle_id
                      AND NOT l.whole AND l.""" + EMBED_COL + """ IS NOT NULL)
    """, ([str(o) for o in oracle_ids],)).fetchall()]


def deck_colors(conn, oracle_ids):
    #the UNION rather than the commander's identity, which is stricter and more
    #correct, because parse_decklist is blind to which board a card is in. the
    #union is the safe direction to be wrong in: it is only ever as wide as cards
    #the deck already plays. one illegal card in a paste widens it
    row = conn.execute("""
        SELECT string_agg(DISTINCT letter, '') AS letters
        FROM cards c, regexp_split_to_table(c.color_identity, '') AS letter
        WHERE c.oracle_id = ANY(%s::uuid[])
    """, ([str(o) for o in oracle_ids],)).fetchone()
    return (row["letters"] or "") if row else ""


#the SAME four fields the search sort offers, read the same way: the direction
#names the CONCEPT you want more of, never the column underneath. "best" is
#absent, there being no such thing as moving a deck toward better matching.
#
#"better" is which way the COLUMN moves, which is NOT the same question as the
#label. play rate is where they come apart: "less played" is ascending play rate
#but DESCENDING edhrec_rank, rank 1 being the most played card in the format.
#backwards, the tool suggests Sol Ring to someone asking for something obscure
SWAP_AXES = {
    ("price", "asc"):     {"goal": "cheaper",     "better": "lower"},
    ("price", "desc"):    {"goal": "pricier",     "better": "higher"},
    ("played", "asc"):    {"goal": "less played", "better": "higher"},
    ("played", "desc"):   {"goal": "more played", "better": "lower"},
    ("released", "asc"):  {"goal": "older",       "better": "lower"},
    ("released", "desc"): {"goal": "newer",       "better": "higher"},
    ("salt", "asc"):      {"goal": "less salty",  "better": "lower"},
    ("salt", "desc"):     {"goal": "saltier",     "better": "higher"},
}

#price is None because it depends on the currency on screen, and resolving it
#anywhere but price_col is a second place for the three to disagree
SWAP_COLUMNS = {"price": None, "played": "edhrec_rank",
                "released": "released_at", "salt": "salt"}


def swap_column(field, currency):
    return price_col(currency) if field == "price" else "c." + SWAP_COLUMNS[field]


#the match a suggestion has to clear before the page will offer it, IN BLENDED
#DISPLAY UNITS, the same number /search badges.
#
#80 would be a different SCALE rather than a stricter setting: that is the
#calibrated boundary for rules text alone. scored on both axes like everything
#else, the comparable boundary is /search's TIER_CUT of 70, because an average
#of two axes rarely reaches 80.
#
#75 rather than 70 because this page PROPOSES a card for a slot rather than
#handing back a list to browse. the only number on the site set above its
#calibrated boundary, and a real tightening: measured over 224 queue cards across
#14 precons on both the salt and price axes,
#
#  rule            skipped   median offer
#  rules >= 80        10%          14
#  blend >= 70         5%          13      (/search's boundary)
#  blend >= 75        18%           8      (this)
#  blend >= 80        32%           5
#
#so a fifth of queue cards are passed over. 70 is the setting if that reads as
#too harsh in use, and the table is what the choice costs.
#
#NO looser pass and no strict-mode toggle: an empty list IS the answer, and
#offering something worse is the tool lowering its standards rather than the user
#choosing to. a skipped card is named under "nothing close enough"
SWAP_GATE = 75

#its own constant rather than BLEND: the same value, but a separate decision
SWAP_BLEND = 0.5

#a BATCH rather than a lid. the page holds SWAP_DEEP cards in queue order and
#reveals them a batch at a time, which costs one column of json and no extra
#database work: a card's candidates are fetched only when it is reached
SWAP_QUEUE = 12

#the real end of the queue. the whole deck is not worth scanning, only the tail
#being worth acting on, and 48 keeps the json small
SWAP_DEEP = 48

#the deeper list is FREE: the query already scans 200 rows per line and cuts at
#the very end, so holding 48 costs one bigger json and no extra database work.
#twelve is the batch every other list on this site reveals at a time
SWAP_OFFER = 12

SWAP_OFFER_DEEP = 48

#similarity is on RULES TEXT, so a two mana rock and a six mana rock score
#identically on the ability that makes them rocks. on /search the user judges;
#here the page proposes a card for a specific slot, and a curve is a real
#constraint the text cannot see.
#
#NOT one flat number: two either way reaches 89% of the format at three mana and
#10.7% at eight, because the format thins fast past five (7,497 nonland
#commander-legal cards cost three, 292 cost eight). that is how Ancient Silver
#Dragon's "less salty" list came back holding one card while /search showed
#fourteen.
#
#the two fives below are the same number by COINCIDENCE, not by rule, hence two
#constants
SWAP_MV_BAND = 2

SWAP_MV_BAND_HIGH = 3

#where the wider band starts
SWAP_MV_HIGH = 5

#the lowest mana value a card past that band can reach down to
SWAP_MV_FLOOR = 5


def swap_mv_range(cmc):
    #min() and NOT max(): the floor only ever OPENS the range, so a three drop
    #still reaches down to one rather than being dragged up to five
    band = SWAP_MV_BAND if cmc <= SWAP_MV_HIGH else SWAP_MV_BAND_HIGH
    return min(cmc - band, SWAP_MV_FLOOR), cmc + band


#how close to the card's OWN rarest line another has to be to be worth anchoring
#on too. 0.9 keeps genuine second abilities and drops riders: one real ability
#plus a keyword everybody has gets searched on the ability
SWAP_ANCHOR_FRAC = 0.9

#a floor on the matched pair with BOTH sides weighted by how many cards carry the
#line. a backstop rather than the main defence: anchoring decides which of OUR
#lines is worth searching, this catches a candidate answering a rare line of ours
#with one half the format shares.
#
#LOW on purpose. at 0.75 it becomes a second gate and removes every mana rock in
#the game from "find me a less played Sol Ring", whose correct answers are all
#mana rocks sharing one very common line.
#
#always an EXCLUSION, never the number on screen: the badge stays the display
#score, so the list still reads in descending order of what the user can see
SWAP_PAIR_CUT = 0.2


def swap_queue(cards, field, direction):
    #worst first, the exact inverse of "better", off the SAME flag, so the queue
    #and the suggestions can never disagree about which way is up on an axis.
    #
    #a card with no value on the axis DROPS OUT rather than sorting as zero: an
    #unpriced card is unknown, not free, and would head the "cheaper" queue forever
    axis = SWAP_AXES[(field, direction)]
    key = "price" if field == "price" else SWAP_COLUMNS[field]
    rows = [c for c in cards if c.get(key) is not None]
    #belt and braces, deck_swappable having already dropped them for having no
    #rules lines: any other source puts nine Islands at the top of a salt queue
    #on the strength of the protest votes they carry
    rows = [c for c in rows if not is_basic_land(c.get("type_line") or "")]
    rows.sort(key=lambda c: c[key], reverse=(axis["better"] == "lower"))
    return rows[:SWAP_DEEP]


def swap_card_json(c, currency, anchor=None):
    #the card leaving and every card that could replace it go through HERE, so
    #the comparison between them means something: both numbers came out of one
    #function.
    #
    #given an anchor, every figure also carries its verdict against that card,
    #in the same vocabulary /search uses: cheaper, milder, more played
    price = price_in(c, currency)
    salt = None if c["salt"] is None else float(c["salt"])
    out = {
        "oracle_id": str(c["oracle_id"]), "name": c["name"],
        "type_line": c["type_line"] or "", "mana_cost": c["mana_cost"] or "",
        "image": c["image"], "image_back": c["image_back"] or "",
        "scryfall_uri": c["scryfall_uri"],
        "sideways": sideways(c["layout"], c["type_line"]),
        "flip": c["layout"] == "flip",
        "price": price_label(c, currency),
        "rank": rank_label(c["edhrec_rank"]),
        "salt": salt_label(salt),
        #the fourth number, and it replaces a bare printing year that nothing
        #on the page ever drew. same reading, same words, same slot as on every
        #other grid on the site
        "age": age_label(c["released_at"]),
    }
    if anchor is not None:
        out["price_vs"] = price_verdict(price, price_in(anchor, currency))
        out["rank_vs"] = rank_verdict(c["edhrec_rank"], anchor["edhrec_rank"])
        out["salt_vs"] = salt_verdict(salt, None if anchor["salt"] is None else float(anchor["salt"]))
        #the fourth arrow, same as the results grid. no colour on it there and
        #none here: older is not better than newer
        out["age_vs"] = age_verdict(c["released_at"], anchor["released_at"])
    return out


def swap_figure(card, field, currency="usd"):
    #the number that put this card in the queue, said the way the rest of the
    #site says it. the point is that the user can see WHY they are being shown
    #this card, so a queue nobody agrees with is arguable rather than mysterious
    if field == "price":
        v = card.get("price")
        return None if v is None else CURRENCY_SIGNS[currency] + ("%.2f" % float(v))
    if field == "played":
        v = card.get("edhrec_rank")
        return None if v is None else "play rate " + rank_label(v)
    if field == "released":
        #years old, not the year printed on it. a bare "1994" is a fact about
        #the card and "31.6 years" is the reading the rest of the site ranks,
        #sorts and prints, so this says the same thing the same way.
        #None rather than age_label's empty string, so all four branches answer
        #a missing figure the same way and the caller keeps one thing to check
        v = card.get("released_at")
        return None if v is None else age_label(v)
    v = card.get("salt")
    return None if v is None else "salt %.2f" % float(v)


def anchor_panel(conn, card, currency, picked=(), dropped=(), forced=(), mode="search"):
    #built once for both pages that draw the partial. /search renders it into the
    #page; /deck/swap/cards renders it to a string, the card changing as the queue
    #is walked. the display figures are set the SAME way /search sets them, so the
    #two cannot print a price differently
    card = dict(card)
    card["sideways"] = sideways(card.get("layout"), card.get("type_line"))
    card["flip"] = card.get("layout") == "flip"
    card["price"] = price_label(card, currency)
    card["rank"] = rank_label(card["edhrec_rank"])
    card["salt_text"] = salt_label(card["salt"])
    card["age"] = age_label(card["released_at"])
    card_lines, picked = build_lines(card, picked)
    chips = anchor_chips(conn, card["oracle_id"], dropped, picked, forced) if LINE_TAGS else []
    return {"card": card, "card_lines": card_lines, "picked_count": len(picked),
            "tag_chips": chips, "line_tags_on": LINE_TAGS, "mode": mode,
            "dropped_count": sum(1 for c in chips if c["state"] == "off"),
            "aside_count": sum(1 for c in chips if c["state"] == "aside")}


def swap_candidates(conn, card, deck_ids, colors, field, direction, currency="usd",
                    picked=(), dropped=(), forced=()):
    #one nearest neighbour walk per line of the outgoing card, as /search does,
    #with the deck's constraints folded into the WHERE so the LIMIT bites AFTER
    #them: a narrow deck digs deeper rather than thinning an already-cut list
    axis = SWAP_AXES[(field, direction)]
    col = swap_column(field, currency)
    qlines = conn.execute("""
        SELECT l.line_text, l.""" + EMBED_COL + """ AS embedding, coalesce(s.count, 1) AS count
        FROM lines l LEFT JOIN line_stats s ON s.line_text = l.line_text
        WHERE l.oracle_id = %s AND NOT l.whole AND l.""" + EMBED_COL + """ IS NOT NULL
    """, (card["oracle_id"],)).fetchall()
    #NOTHING TO OFFER STILL ANSWERS IN THREE PARTS: the caller unpacks
    #(cards, offband, mv), so a bare [] is a ValueError and a 500 on a page that
    #had a perfectly ordinary thing to say
    if not qlines:
        return [], 0, (None, None)

    #anchor on what makes this card THIS card, its RAREST lines, not whichever
    #matches something best. "one matching ability is enough" is right for
    #/search, where the user browses and judges, and wrong for a slot: Stasis
    #matched Sunken City perfectly on its upkeep tax while the untap lock, the
    #reason anyone plays or hates it, went unexamined.
    #
    #RELATIVE to the card's own best line, never an absolute bar: Sol Ring is one
    #common line and nothing else, so an absolute cut returns nothing at all.
    #
    #a PICKED line wins outright and skips the anchoring. the fraction exists to
    #guess which line makes this card this card, and somebody who clicked one has
    #answered that themselves
    chosen = [ql for ql in qlines if ql["line_text"] in picked] if picked else []
    if chosen:
        qlines = chosen
    else:
        top_w = max(line_weight(ql["count"]) for ql in qlines)
        qlines = [ql for ql in qlines if line_weight(ql["count"]) >= SWAP_ANCHOR_FRAC * top_w]

    where = ""
    params = []
    #commander is singleton, so without this the best answer for your
    #Counterspell is reliably the Arcane Denial four rows below it
    where += " AND c.oracle_id <> ALL(%s::uuid[])"
    params.append([str(o) for o in deck_ids])
    #read the deckbuilding way: every letter of the card's identity has to be one
    #the deck can already produce, and colourless always fits
    if colors is not None:
        where += " AND c.color_identity ~ %s"
        params.append("^[" + colors + "]*$")
    where += " AND c.legal_commander"
    #a land slot stays a land slot: the text similarity cannot see the difference,
    #and offering a creature for a land is the most obvious way to read as broken
    where += " AND (c.type_line ILIKE %s) = %s"
    params.append("%Land%")
    params.append(bool("Land" in (card["type_line"] or "")))
    #the mana value band is NOT in this where clause. it is applied AFTER scoring,
    #so the page can say how many real matches it held back for costing the wrong
    #amount: filtered here they are indistinguishable from cards that never
    #matched, and a tool answering "one card" without saying it turned fourteen
    #away cannot be argued with. everything else stays in the sql, where the LIMIT
    #bites after it
    mv_lo, mv_hi = (swap_mv_range(card["cmc"])
                    if card.get("cmc") is not None else (None, None))
    #the axis as an EXCLUSION, never a sort applied later: similarity finds the
    #same EFFECT, and the effect is what people voted salt on, so the neighbours
    #of a salty card are salty too and sorting them puts the least bad offender at
    #the top of a list of offenders.
    #a NULL fails the comparison and drops out, which is right: a card nobody has
    #priced or voted on cannot be shown to be an improvement
    here = card.get("price" if field == "price" else SWAP_COLUMNS[field])
    if here is None:
        return [], 0, (None, None)
    where += " AND " + col + (" < %s" if axis["better"] == "lower" else " > %s")
    params.append(here)

    #EVERY pair per card, so a suggestion can say "+2 more matching lines". the
    #best one still decides the ranking and the badge
    pairs_by_card, meta = {}, {}
    #the same planner trap find_similar's hunt() sets this against, and the last
    #thing this connection does, so LOCAL covers exactly these walks
    conn.execute("SET LOCAL max_parallel_workers_per_gather = 0")
    for ql in qlines:
        w = line_weight(ql["count"])
        rows = conn.execute("""
            SELECT l.oracle_id, l.line_text, 1 - (l.""" + EMBED_COL + """ <=> %s) AS sim,
                   coalesce(s.count, 1) AS their_count,
                   c.name, c.type_line, c.mana_cost, c.cmc, c.image, c.image_back,
                   c.layout, c.scryfall_uri, c.edhrec_rank, c.released_at, c.salt,
                   c.price_usd, c.price_eur,
                   """ + price_col(currency) + """ AS price
            FROM lines l JOIN cards c ON c.oracle_id = l.oracle_id
            LEFT JOIN line_stats s ON s.line_text = l.line_text
            WHERE l.oracle_id <> %s AND NOT l.whole
              AND l.""" + EMBED_COL + """ IS NOT NULL""" + where + """
            ORDER BY l.""" + EMBED_COL + """ <=> %s
            LIMIT 200
        """, [ql["embedding"], card["oracle_id"]] + params + [ql["embedding"]]).fetchall()
        for m in rows:
            #weighted BOTH ways for the ranking and the cut, raw for the number
            #on screen. one common line on either side is enough to make a
            #perfect match meaningless, so both sides have to earn it
            score = (m["sim"] * w * line_weight(m["their_count"]),
                     m["sim"], ql["line_text"], m["line_text"])
            pairs_by_card.setdefault(m["oracle_id"], []).append(score)
            #the row is the same card every time, so the first one wins and the
            #rest are the same values again
            meta.setdefault(m["oracle_id"], m)

    #sorted so pairs[0] is the best one, exactly as find_similar does it
    for pairs in pairs_by_card.values():
        pairs.sort(reverse=True)

    #the concepts half, which is what makes a suggestion scored the way
    #everything else on the site is scored rather than on rules text alone.
    #
    #re-ranks the candidates the LINES found and never adds any of its own. not a
    #shortcut but the Stasis rule holding: a slot replacement has to share a real
    #line with the card leaving, where a search result only has to be about the
    #same thing. a concept-only card could not clear the gate anyway (no line
    #means mech 0, so a 50/50 blend caps it at 50 against a bar of 75)
    concept_raw = {}
    shared = {}
    ids = list(pairs_by_card)
    atags, anorm = [], 0.0
    if ids:
        atags, aweights, anorm, avec = anchor_vector(conn, card["oracle_id"], dropped, picked, forced)
        if atags and anorm:
            for r in conn.execute("""
                SELECT v.oracle_id, 1 - (v.vec <=> %s::sparsevec) AS raw
                FROM card_tag_vecs v
                WHERE v.oracle_id = ANY(%s::uuid[])
            """, (avec, ids)).fetchall():
                concept_raw[r["oracle_id"]] = r["raw"]
            #same query and ordering the results page uses
            for r in conn.execute("""
                SELECT ct.oracle_id, ct.tag FROM card_tags ct
                JOIN unnest(%s::text[], %s::real[]) AS a(tag, weight) ON a.tag = ct.tag
                WHERE ct.oracle_id = ANY(%s::uuid[])
                ORDER BY a.weight * ct.weight DESC
            """, (atags, aweights, ids)).fetchall():
                shared.setdefault(r["oracle_id"], []).append(r["tag"])

    #NO ANCHOR VECTOR MEANS THE CONCEPT AXIS SITS OUT, matching find_similar's
    #ranking condition. this is the THIRD place that has had to learn it.
    #
    #without it the tool answered nothing, silently: every candidate scored
    #concept 0, so the badge was half its rules-text percent, and half of a
    #perfect 100 is 50 against a gate of 75. measured on Faerie Mastermind, 17
    #suggestions with the best at 91%, and none at all once "Flash" was picked
    blending = bool(atags) and bool(anorm)

    out = []
    #the ONE exclusion worth reporting: the others all mean "not the same card"
    offband = 0
    for oid, pairs in pairs_by_card.items():
        weighted, raw, ours, theirs = pairs[0]
        mech_pct = mech_display(raw)
        #the badge IS the number the gate and the ranking use, which is the
        #promise the whole site runs on
        if blending:
            concept_pct = concept_display(concept_raw.get(oid, 0.0))
            pct = int(round((1 - SWAP_BLEND) * mech_pct + SWAP_BLEND * concept_pct))
        else:
            concept_pct = 0
            pct = mech_pct
        if pct < SWAP_GATE or weighted < SWAP_PAIR_CUT:
            continue
        #counted only AFTER the gate, so the number the page prints is cards
        #that would have been offered, not everything the vector walk touched
        cmc = meta[oid]["cmc"]
        if mv_lo is not None and cmc is not None and not (mv_lo <= cmc <= mv_hi):
            offband += 1
            continue
        #a pair reusing a line already shown is skipped, so the count means
        #genuinely different abilities matched
        more = []
        used_ours, used_theirs = [ours], [theirs]
        for p in pairs[1:]:
            if p[2] in used_ours or p[3] in used_theirs:
                continue
            used_ours.append(p[2])
            used_theirs.append(p[3])
            more.append('"' + p[3] + '" (' + str(mech_display(p[1])) + '%) matches "' + p[2] + '"')
        #every figure carried against the card LEAVING, the anchor here in the way
        #the searched card is the anchor on /search
        row = swap_card_json(meta[oid], currency, anchor=card)
        #the tooltip only claims to break a blend apart when there was one
        row.update({"match": pct, "their_line": theirs, "our_line": ours,
                    "blended": blending, "mech_pct": mech_pct, "concept_pct": concept_pct,
                    "concept_tags": ", ".join(shared.get(oid, [])[:3]),
                    "more_count": len(more), "more_text": "\n".join(more)})
        out.append(row)
    #the axis is NOT a tiebreak here, being already a gate: everything in this
    #list is a genuine improvement, so the only question left is which is closest
    out.sort(key=lambda c: -c["match"])
    #the held-back count rides back WITH the list, because it cannot be recovered
    #from it later: those cards are gone by then
    return out[:SWAP_OFFER_DEEP], offband, (mv_lo, mv_hi)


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
