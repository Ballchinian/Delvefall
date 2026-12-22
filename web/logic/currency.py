import time
import json
import threading
import urllib.request
from urllib.parse import urlencode

from flask import request

from logic.deck_import import IMPORT_AGENT

CURRENCY_SIGNS = {"usd": "$", "eur": "€", "gbp": "£"}

CURRENCY_LABELS = [("usd", "$ dollars"), ("eur", "€ euros"), ("gbp", "£ pounds (approx.)")]

#pounds are DERIVED, not sourced: scryfall quotes dollars and euros only, so the
#gbp figure is each known price converted and averaged, which is why the label
#says approximate. the rates are the ecb's dailies via frankfurter.app, and the
#seeds below hold whenever the fetch fails, so an outage cannot break a page
_gbp_rates = {"usd": 0.74, "eur": 0.86, "at": 0.0}


def _fetch_gbp_rates():
    #THE AGENT IS THE WHOLE REQUEST. sent with urllib's default, frankfurter
    #answers 403, so this had never once succeeded: every pound price the site
    #ever printed came from the seeds. the except swallows it and the seeds are
    #close enough to look right (0.74 against a real 0.7526, about 1.7% light),
    #so the failure was invisible
    req = urllib.request.Request("https://api.frankfurter.app/latest?from=GBP&to=USD,EUR",
                                 headers={"User-Agent": IMPORT_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            rates = json.load(r)["rates"]
        _gbp_rates["usd"] = 1.0 / rates["USD"]
        _gbp_rates["eur"] = 1.0 / rates["EUR"]
    except Exception:
        pass


def gbp_rates():
    #NOBODY WAITS ON THIS. the refresh is a background thread and the caller gets
    #whatever is already in hand: yesterday's rates, or the seeds on a process's
    #first call. inline, one visitor a day pays up to three seconds for a number
    #that moves by a fraction of a penny.
    #
    #the CLOCK MOVES BEFORE THE WORK STARTS, which does two jobs: a dead rate api
    #is retried daily rather than per request, and only one thread is ever started
    #per day however many requests arrive together
    now = time.time()
    if now - _gbp_rates["at"] > 60 * 60 * 24:
        _gbp_rates["at"] = now
        threading.Thread(target=_fetch_gbp_rates, daemon=True).start()
    return _gbp_rates["usd"], _gbp_rates["eur"]


def price_col(currency):
    #dollars and euros are real columns, pounds are computed on the spot. the
    #COALESCE PAIR averages without a CASE: both prices known, each side is one
    #of them; one known, both collapse to it; neither, the whole thing is NULL,
    #exactly how the real columns behave for an unpriced card.
    #the rates are our own floats, never user input, so this interpolation is safe
    if currency == "gbp":
        ru, re_ = gbp_rates()
        u = "c.price_usd * " + str(round(ru, 6))
        e = "c.price_eur * " + str(round(re_, 6))
        return "((coalesce(" + u + ", " + e + ") + coalesce(" + e + ", " + u + ")) / 2)"
    return "c.price_usd" if currency == "usd" else "c.price_eur"


def price_in(c, currency):
    #the python twin of price_col, for code holding the row rather than a query
    if currency == "gbp":
        ru, re_ = gbp_rates()
        known = [float(c[col]) * rate for col, rate in (("price_usd", ru), ("price_eur", re_))
                 if c[col] is not None]
        return sum(known) / len(known) if known else None
    p = c["price_usd"] if currency == "usd" else c["price_eur"]
    return None if p is None else float(p)


def price_label(c, currency):
    #ALWAYS two decimal places: printing the stored number as it comes back
    #writes "$0.2" for a twenty cent card, which is what str() does to a Decimal
    #ending in a zero
    p = price_in(c, currency)
    return "" if p is None else CURRENCY_SIGNS[currency] + "%.2f" % p


def read_currency():
    #usd, eur or gbp, for every price the site shows, filters and sorts on.
    #the url wins, then the remembered cookie, then dollars. scryfall only
    #prices the first two; pounds are derived (see gbp_rates)
    cur = request.args.get("cur")
    if cur is None:
        cur = request.cookies.get("cur", "usd")
    return cur if cur in CURRENCY_SIGNS else "usd"


def currency_urls():
    #built off the request's own args, so a page need not know its own url and
    #every other control survives the flip.
    #
    #items(multi=True) and NOT to_dict(), which keeps one value per name: the
    #colour and type boxes send theirs repeatedly, so colors=W&colors=U would come
    #back as colors=W and the flip would drop every colour but the first
    out = {}
    keep = [(k, v) for k, v in request.args.items(multi=True) if k != "cur"]
    for code in CURRENCY_SIGNS:
        out[code] = request.path + "?" + urlencode(keep + [("cur", code)])
    return out
