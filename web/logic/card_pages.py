import re
import time
import unicodedata

from db import pool
from logic.uniqueness import unique_top

#google drops pages across a whole site that offers it too many alike, so it gets the cards people look for
OFFERED_TO_RANK = 2000

#less played, but google already showed these to people
OFFERED_ANYWAY = ("Deeproot Champion", "Mind Stone", "Neoform", "Transcendence", "Trench Behemoth")

CARDS_TTL = 3600

#a card added by the daily update is asked for before the hour is up
CARDS_RETRY = 60

_EMPTY = {"names": {}, "numbered": {}, "played": [], "changed": {}, "failed": False}

_cards = {"at": 0.0, **_EMPTY}


def card_slug(name):
    #these letters have no accent to take off
    plain = name.lower().replace("æ", "ae").replace("œ", "oe").replace("'", "").replace("’", "")
    letters = (c for c in unicodedata.normalize("NFKD", plain) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", "".join(letters)).strip("-")


def forget_cards():
    _cards.update(at=0.0, **_EMPTY)


def read_cards():
    with pool.connection() as conn:
        rows = conn.execute("SELECT name, edhrec_rank, text_changed_at FROM cards").fetchall()
    found = {"names": {}, "numbered": {}, "played": [], "changed": {}}
    #sorted here, because postgres skips punctuation and two names can differ by a comma
    for name, row in sorted({r["name"]: r for r in rows}.items()):
        slug = plain = card_slug(name)
        n = 1
        while slug in found["names"]:
            n += 1
            slug = found["numbered"][name] = "%s-%d" % (plain, n)
        found["names"][slug] = name
        if row["edhrec_rank"] and row["edhrec_rank"] <= OFFERED_TO_RANK:
            found["played"].append((row["edhrec_rank"], name))
        if row["text_changed_at"]:
            found["changed"][name] = row["text_changed_at"].date().isoformat()
    found["played"] = [name for _, name in sorted(found["played"])]
    return found


def cards(ttl=CARDS_TTL):
    now = time.time()
    if now - _cards["at"] >= ttl:
        #the clock moves first, so a database that is down is not asked by every request
        _cards["at"] = now - CARDS_TTL + CARDS_RETRY
        try:
            found = read_cards()
        except Exception:
            _cards["failed"] = True
            return _cards
        _cards.update(at=now, failed=False, **found)
    return _cards


def known_cards(ttl=CARDS_TTL):
    known = cards(ttl)
    #an error, because a 404 or an empty sitemap would tell google the cards are gone
    if known["failed"] and not known["names"]:
        raise ConnectionError("no card names have been read yet")
    return known


def name_at(slug):
    return known_cards()["names"].get(slug)


def newest_name_at(slug):
    return name_at(slug) or known_cards(CARDS_RETRY)["names"].get(slug)


def card_path(name):
    return "/cards/" + (cards()["numbered"].get(name) or card_slug(name))


def card_total():
    return len(cards()["names"])


def offered_cards():
    known = known_cards()
    wanted = known["played"] + [c["name"] for c in unique_top()] + list(OFFERED_ANYWAY)
    there = set(known["names"].values())
    return {name: known["changed"].get(name) for name in wanted if name in there}
