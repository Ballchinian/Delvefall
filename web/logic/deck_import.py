#fetches a decklist from archidekt or moxfield, given its url

import re
import json
import time
import urllib.request

from visitors import client_ip, visitor_token
from logic.decklist import DECK_MAX_CARDS

#the same identification on EVERY outbound request this process makes: both deck
#importers and app.py's rate fetch, which frankfurter refuses without one
IMPORT_AGENT = "Delvefall/1.0 (+https://delvefall.com)"

#NEITHER site publishes a supported public api: archidekt calls its own open
#beta and documents nothing, moxfield asks third parties to write in and to
#identify themselves in the User-Agent. both can stop working without warning,
#so everything below is written for that day
ARCHIDEKT_URL = re.compile(r"^https?://(?:www\.)?archidekt\.com/(?:decks|api/decks)/(\d{1,12})", re.I)
#moxfield ids are a short opaque string. the CHARACTER CLASS is the allowlist
#that keeps this from becoming a path: no slashes, no dots, no percent signs
MOXFIELD_URL = re.compile(r"^https?://(?:www\.)?moxfield\.com/decks/([A-Za-z0-9_-]{1,40})", re.I)

#a slow third party must not become a slow page, and a big response must not
#become our memory problem. a 100 card deck's json runs about 400kb
DECK_IMPORT_TIMEOUT = 10
DECK_IMPORT_MAX_BYTES = 8 * 1024 * 1024


def import_site(url):
    #THE WHOLE SECURITY DESIGN: the user's url is NEVER fetched. an id is pulled
    #out of it and OUR url is built from that id, so there is no redirect to
    #follow, no host to revalidate and no way to point this at localhost or a
    #cloud metadata endpoint. a domain allowlist in front of a fetch of user
    #input is the version of this that keeps being a vulnerability
    url = (url or "").strip()
    for pattern, name, fetch in ((ARCHIDEKT_URL, "Archidekt", archidekt_deck),
                                 (MOXFIELD_URL, "Moxfield", moxfield_deck)):
        m = pattern.match(url)
        if m:
            return {"id": m.group(1), "name": name, "fetch": fetch}
    return None


#the only outbound request a visitor can command, so the only thing needing a lid.
#
#TWO lids, and the SECOND is the one that matters: archidekt sees ONE address for
#every import this site makes, railway's, so a hundred people importing once each
#looks exactly like one machine hammering them. without the aggregate cap a busy
#afternoon gets our address blocked for everybody.
#
#in memory, so per process and reset on deploy: the job is stopping a runaway,
#not enforcing a quota
IMPORT_PER_TOKEN = 15
IMPORT_TOKEN_WINDOW = 600
IMPORT_GLOBAL = 60
IMPORT_GLOBAL_WINDOW = 60

#how many visitors' allowances are tracked at once. it is a memory bound, not
#a policy: at any real traffic level the expiry below clears entries long
#before this is reached
IMPORT_TOKENS_KEPT = 2000

_import_hits = {}
_import_all = []


def import_allowed(token):
    #checked only when an import is actually about to GO OUT. a flood of
    #malformed urls never reaches here and costs nothing, so it should not
    #burn anyone's allowance either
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
            #expired entries first, because dropping those costs nothing:
            #their allowance had already run out
            for k in [k for k, v in _import_hits.items()
                      if not v or now - v[-1] > IMPORT_TOKEN_WINDOW]:
                _import_hits.pop(k, None)
            #and a hard cap behind it, because evicting only the expired ones
            #bounds this by "distinct visitors inside one window" rather than
            #by a number, which is not a bound at all. the oldest go, so the
            #allowance handed back belongs to whoever imported longest ago,
            #and the GLOBAL lid still holds the line that actually matters
            if len(_import_hits) > IMPORT_TOKENS_KEPT:
                for k, _ in sorted(_import_hits.items(), key=lambda kv: kv[1][-1]
                                   )[:len(_import_hits) - IMPORT_TOKENS_KEPT]:
                    _import_hits.pop(k, None)
    _import_all.append(now)
    return True


def import_token():
    #the same one-way daily fingerprint the visit counter and the feedback lid
    #use, so no new way of identifying anyone is introduced for this. if the
    #database is unreachable the salt cannot be read, and the global cap alone
    #carries the load rather than the importer failing shut
    try:
        return visitor_token(client_ip())
    except Exception:
        return ""


def import_json(url):
    #one outbound GET, capped in time and in bytes, decoded as json. both
    #importers go through here so neither can forget a lid
    req = urllib.request.Request(url, headers={"User-Agent": IMPORT_AGENT,
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=DECK_IMPORT_TIMEOUT) as r:
        raw = r.read(DECK_IMPORT_MAX_BYTES + 1)
    if len(raw) > DECK_IMPORT_MAX_BYTES:
        raise ValueError("deck too large")
    return json.loads(raw.decode("utf-8"))


def moxfield_deck(deck_id):
    #(decklist text, commander names, deck name), same contract as archidekt's.
    #
    #moxfield splits the deck into named boards rather than tagging each card,
    #so the commander is whatever sits in the "commanders" board and the
    #maybeboard and sideboard are simply other boards this does not read. that
    #is a cleaner shape than archidekt's categories and it means the two
    #importers agree on what a deck IS without agreeing on anything else
    data = import_json("https://api2.moxfield.com/v2/decks/all/%s" % deck_id)
    boards = data.get("boards") or {}
    lines, commanders = [], []
    for board in ("commanders", "companions", "mainboard"):
        cards = ((boards.get(board) or {}).get("cards") or {})
        #a dict keyed by moxfield's own card id, so the values are what matter.
        #no per-board slice: the cap goes on the finished list below, the same
        #way the archidekt path does it. capping the entries first spends the
        #allowance on rows the loop is about to skip, which is a real card lost
        #off the end for every nameless entry moxfield sends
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
    #(decklist text, commander names, deck name), or raises.
    #
    #it hands back TEXT and lets parse_decklist do the matching, rather than
    #resolving names to cards here. that parser is tested across every export
    #shape these sites produce, and a second matching path would be a second
    #thing to get wrong and a second thing to keep in step. the importer's
    #entire job is turning a url into the same thing a paste is
    data = import_json("https://archidekt.com/api/decks/%s/" % deck_id)

    lines, commanders = [], []
    #EVERY entry is read and the cap goes on the finished list, the way the
    #moxfield path caps its own. archidekt keeps the maybeboard in this same
    #list, so capping the entries first spent the deck's 250 lines on cards
    #that were about to be skipped: a 100 card deck with a 200 card shortlist
    #lost real mainboard cards off the end and said nothing about it
    for entry in (data.get("cards") or []):
        inner = entry.get("card") or {}
        name = ((inner.get("oracleCard") or {}).get("name") or "").strip()
        if not name:
            continue
        #archidekt marks the commander with a category, which is the one thing
        #a pasted list cannot tell us. worth carrying: it is the correct source
        #for a deck's colour identity, where the union of every card's identity
        #is only ever an approximation of it
        cats = entry.get("categories") or []
        if "Commander" in cats:
            commanders.append(name)
        #maybeboard and sideboard cards are not in the deck. archidekt keeps
        #them in the same list and distinguishes them by category, so importing
        #the lot would quietly read someone's shortlist as part of their deck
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
