import time
import json
import threading
import urllib.request
from urllib.parse import urlencode

from flask import request

from logic.deck_import import IMPORT_AGENT

CURRENCY_SIGNS = {"usd": "$", "eur": "€", "gbp": "£"}

CURRENCY_LABELS = [("usd", "$ dollars"), ("eur", "€ euros"), ("gbp", "£ pounds (approx.)")]

_gbp_rates = {"usd": 0.74, "eur": 0.86, "at": 0.0}


def _fetch_gbp_rates():
    #frankfurter answers 403 to urllib's default agent, and the stored rates hide it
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
    #the clock moves before the fetch, so a dead rate service is retried daily and not per request
    now = time.time()
    if now - _gbp_rates["at"] > 60 * 60 * 24:
        _gbp_rates["at"] = now
        threading.Thread(target=_fetch_gbp_rates, daemon=True).start()
    return _gbp_rates["usd"], _gbp_rates["eur"]


def price_col(currency):
    #one known price fills in for the other, and an unpriced card stays NULL
    if currency == "gbp":
        ru, re_ = gbp_rates()
        u = "c.price_usd * " + str(round(ru, 6))
        e = "c.price_eur * " + str(round(re_, 6))
        return "((coalesce(" + u + ", " + e + ") + coalesce(" + e + ", " + u + ")) / 2)"
    return "c.price_usd" if currency == "usd" else "c.price_eur"


def price_in(c, currency):
    if currency == "gbp":
        ru, re_ = gbp_rates()
        known = [float(c[col]) * rate for col, rate in (("price_usd", ru), ("price_eur", re_))
                 if c[col] is not None]
        return sum(known) / len(known) if known else None
    p = c["price_usd"] if currency == "usd" else c["price_eur"]
    return None if p is None else float(p)


def price_label(c, currency):
    p = price_in(c, currency)
    return "" if p is None else CURRENCY_SIGNS[currency] + "%.2f" % p


def read_currency():
    cur = request.args.get("cur")
    if cur is None:
        cur = request.cookies.get("cur", "usd")
    return cur if cur in CURRENCY_SIGNS else "usd"


def currency_urls():
    #multi=True, because to_dict() keeps only one of colors=W&colors=U
    out = {}
    keep = [(k, v) for k, v in request.args.items(multi=True) if k != "cur"]
    for code in CURRENCY_SIGNS:
        out[code] = request.path + "?" + urlencode(keep + [("cur", code)])
    return out
