import re
import json
import time
import urllib.request

from visitors import client_ip, visitor_token
from logic.decklist import DECK_MAX_CARDS

IMPORT_AGENT = "Delvefall/1.0 (+https://delvefall.com)"

#neither site has a supported public api, so either can stop working without warning
ARCHIDEKT_URL = re.compile(r"^https?://(?:www\.)?archidekt\.com/(?:decks|api/decks)/(\d{1,12})", re.I)
#no slashes, dots or percent signs, so an id can never become a path
MOXFIELD_URL = re.compile(r"^https?://(?:www\.)?moxfield\.com/decks/([A-Za-z0-9_-]{1,40})", re.I)

DECK_IMPORT_TIMEOUT = 10
DECK_IMPORT_MAX_BYTES = 8 * 1024 * 1024


def import_site(url):
    #the visitor's url is never fetched, only an id taken from it, so it cannot point this server elsewhere
    url = (url or "").strip()
    for pattern, name, fetch in ((ARCHIDEKT_URL, "Archidekt", archidekt_deck),
                                 (MOXFIELD_URL, "Moxfield", moxfield_deck)):
        m = pattern.match(url)
        if m:
            return {"id": m.group(1), "name": name, "fetch": fetch}
    return None


#archidekt sees every import as coming from one machine, so the total across all visitors is capped too
IMPORT_PER_TOKEN = 15
IMPORT_TOKEN_WINDOW = 600
IMPORT_GLOBAL = 60
IMPORT_GLOBAL_WINDOW = 60

IMPORT_TOKENS_KEPT = 2000

_import_hits = {}
_import_all = []


def import_allowed(token):
    global _import_all
    now = time.time()
    _import_all = [t for t in _import_all if now - t < IMPORT_GLOBAL_WINDOW]
    if len(_import_all) >= IMPORT_GLOBAL:
        return False
    hits = [t for t in _import_hits.get(token, []) if now - t < IMPORT_TOKEN_WINDOW]
    if token and len(hits) >= IMPORT_PER_TOKEN:
        _import_hits[token] = hits
        return False
    if token:
        hits.append(now)
        _import_hits[token] = hits
        if len(_import_hits) > IMPORT_TOKENS_KEPT:
            for k in [k for k, v in _import_hits.items()
                      if not v or now - v[-1] > IMPORT_TOKEN_WINDOW]:
                _import_hits.pop(k, None)
            #dropping only expired entries would leave the dict with no real limit
            if len(_import_hits) > IMPORT_TOKENS_KEPT:
                for k, _ in sorted(_import_hits.items(), key=lambda kv: kv[1][-1]
                                   )[:len(_import_hits) - IMPORT_TOKENS_KEPT]:
                    _import_hits.pop(k, None)
    _import_all.append(now)
    return True


def import_token():
    #with no database there is no salt, and the overall cap carries on alone
    try:
        return visitor_token(client_ip())
    except Exception:
        return ""


def import_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": IMPORT_AGENT,
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=DECK_IMPORT_TIMEOUT) as r:
        raw = r.read(DECK_IMPORT_MAX_BYTES + 1)
    if len(raw) > DECK_IMPORT_MAX_BYTES:
        raise ValueError("deck too large")
    return json.loads(raw.decode("utf-8"))


def moxfield_deck(deck_id):
    data = import_json("https://api2.moxfield.com/v2/decks/all/%s" % deck_id)
    boards = data.get("boards") or {}
    lines, commanders = [], []
    for board in ("commanders", "companions", "mainboard"):
        cards = ((boards.get(board) or {}).get("cards") or {})
        #no cap here: nameless entries would use up the allowance and real cards would fall off the end
        for entry in cards.values():
            name = ((entry.get("card") or {}).get("name") or "").strip()
            if not name:
                continue
            if board == "commanders":
                commanders.append(name)
            try:
                qty = max(1, int(entry.get("quantity") or 1))
            except (TypeError, ValueError):
                qty = 1
            lines.append("%d %s" % (qty, name))
    if not lines:
        raise ValueError("no cards")
    return "\n".join(lines[:DECK_MAX_CARDS]), commanders, (data.get("name") or "").strip()


def archidekt_deck(deck_id):
    data = import_json("https://archidekt.com/api/decks/%s/" % deck_id)

    lines, commanders = [], []
    #no cap here: the maybeboard is in this list and would use up the allowance
    for entry in (data.get("cards") or []):
        inner = entry.get("card") or {}
        name = ((inner.get("oracleCard") or {}).get("name") or "").strip()
        if not name:
            continue
        cats = entry.get("categories") or []
        if "Commander" in cats:
            commanders.append(name)
        if "Maybeboard" in cats or "Sideboard" in cats:
            continue
        try:
            qty = max(1, int(entry.get("quantity") or 1))
        except (TypeError, ValueError):
            qty = 1
        lines.append("%d %s" % (qty, name))
    if not lines:
        raise ValueError("no cards")
    return "\n".join(lines[:DECK_MAX_CARDS]), commanders, (data.get("name") or "").strip()
