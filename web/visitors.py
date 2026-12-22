import hashlib
import secrets
import datetime

from flask import request

from db import HOOK_WAIT, pool

_visit = {"day": None, "salt": None}


def client_ip():
    #railway adds the last entry and the visitor can invent the rest. a cdn in front would move it one left
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[-1].strip()
    return request.remote_addr or ""


def _utc_day():
    return datetime.datetime.now(datetime.timezone.utc).date()


#each filter repeats the ones above it, so a visitor lands in one column only
SPLIT_COUNTS = """count(*) FILTER (WHERE NOT bot) AS uniques,
                  count(*) FILTER (WHERE bot) AS bots,
                  count(*) FILTER (WHERE NOT bot AND (crawl OR lies)) AS suspect_n,
                  count(*) FILTER (WHERE NOT bot AND NOT (crawl OR lies) AND act) AS acted_n,
                  count(*) FILTER (WHERE NOT bot AND NOT (crawl OR lies) AND NOT act
                                   AND font) AS rendered_n"""


def todays_salt(wait=None):
    day = _utc_day()
    if _visit["day"] == day and _visit["salt"]:
        return _visit["salt"]
    with pool.connection(timeout=wait) as conn:
        conn.execute("INSERT INTO visit_salt (day, salt) VALUES (%s, %s) ON CONFLICT (day) DO NOTHING",
                     (day, secrets.token_hex(16)))
        salt = conn.execute("SELECT salt FROM visit_salt WHERE day = %s", (day,)).fetchone()["salt"]
        #a finished day is never rewritten: a request across midnight would replace it with one visitor
        conn.execute("""INSERT INTO visit_daily (day, uniques, bots, suspect_n, acted_n, rendered_n)
                        SELECT day, """ + SPLIT_COUNTS + """
                        FROM visit_seen WHERE day < %s AND html GROUP BY day
                        ON CONFLICT (day) DO NOTHING""", (day,))
        conn.execute("DELETE FROM visit_seen WHERE day < %s", (day,))
        conn.execute("DELETE FROM visit_salt WHERE day < %s", (day,))
    _visit["day"] = day
    _visit["salt"] = salt
    return salt


def visitor_token(ip, wait=None):
    if not ip:
        return ""
    return hashlib.sha256((todays_salt(wait) + "|" + ip).encode("utf-8")).hexdigest()


#a wrong name counts nothing and raises nothing. a blueprint's routes are "blueprint.function"
PAGE_ENDPOINTS = {"pages.home", "search.search", "unique.unique", "precons.precons",
                  "precons.precon", "deck.deck", "pages.guide", "pages.privacy",
                  "pages.support",
                  "custom.custom"}


#swap.deck_swap_cards is left out because the page posts it on load, with nobody touching anything
ACT_ENDPOINTS = {"search.suggest", "search.more", "unique.unique_cards",
                 "deck.deck_found", "feedback.feedback", "deck.deck_open",
                 "deck.deck_view", "deck.deck_read", "swap.deck_swap",
                 #custom.custom_wake is left out because it fires on the first focus, before anybody has done anything
                 "custom.custom_post", "custom.custom_more"}


CRAWL_ENDPOINTS = {"crawlers.robots", "crawlers.sitemap", "crawlers.sitemap_part", "crawlers.llms"}


BOT_AGENTS = ("bot", "crawler", "spider", "slurp", "scrapy", "curl", "wget",
              "python-requests", "httpx", "facebookexternalhit")


def is_bot():
    ua = request.headers.get("User-Agent", "").lower()
    return not ua or any(s in ua for s in BOT_AGENTS)


#page scripts cannot set these headers. safari sends Sec-Fetch-Dest from 16.4
def ua_lies():
    return "Mozilla/" in request.headers.get("User-Agent", "") and not (
        request.headers.get("Sec-Fetch-Dest") and request.headers.get("Accept-Language"))


def signal_for():
    #css and js say nothing: a deploy changes their address, so every returning browser fetches them again
    ep = request.endpoint
    if request.method == "HEAD":
        return None
    if request.method == "GET":
        if ep in PAGE_ENDPOINTS:
            return "html"
        if ep == "static":
            return "font" if request.path.endswith(".woff2") else None
        if ep in CRAWL_ENDPOINTS:
            return "crawl"
    if ep in ACT_ENDPOINTS:
        return "act"
    return None


#OR, so two workers writing the same row cannot undo each other
_UPSERT = """INSERT INTO visit_seen (day, token, bot, html, font, act, crawl, lies)
             VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
             ON CONFLICT (day, token) DO UPDATE SET
                 html  = visit_seen.html  OR EXCLUDED.html,
                 font  = visit_seen.font  OR EXCLUDED.font,
                 act   = visit_seen.act   OR EXCLUDED.act,
                 crawl = visit_seen.crawl OR EXCLUDED.crawl,
                 lies  = visit_seen.lies  OR EXCLUDED.lies"""


#only saves writes, the primary key is what keeps a visitor to one row
VISIT_MEMO_MAX = 50000

_visit_memo = {"day": None, "kinds": {}}


def count_visit():
    kind = signal_for()
    if kind is None:
        return
    #counting must never break a page
    try:
        token = visitor_token(client_ip(), HOOK_WAIT)
        if not token:
            return
        day = _utc_day()
        if _visit_memo["day"] != day:
            _visit_memo["day"] = day
            _visit_memo["kinds"] = {}
        seen = _visit_memo["kinds"]
        if kind in seen.get(token, ()):
            return
        with pool.connection(timeout=HOOK_WAIT) as conn:
            conn.execute(_UPSERT, (day, token, is_bot(), kind == "html", kind == "font",
                                   kind == "act", kind == "crawl",
                                   kind == "html" and ua_lies()))
        #after the write, so a failed one is tried again
        if token in seen or len(seen) < VISIT_MEMO_MAX:
            seen.setdefault(token, set()).add(kind)
    except Exception:
        pass


def usage_row(day, counts, split, measured):
    #people is a range, because a visitor who did nothing may be a person with a warm cache
    row = {"day": day.isoformat(), "bots": counts["bots"], "split": split,
           "measured": measured}
    if not measured:
        row["ceiling"] = counts["uniques"]
        return row
    unproven = counts["uniques"] - counts["acted_n"] - counts["rendered_n"] - counts["suspect_n"]
    row.update(acted=counts["acted_n"], rendered=counts["rendered_n"],
               suspect=counts["suspect_n"], unproven=unproven, floor=counts["acted_n"],
               ceiling=counts["acted_n"] + counts["rendered_n"] + unproven)
    return row


def register(app):
    app.before_request(count_visit)
