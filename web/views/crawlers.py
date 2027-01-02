from urllib.parse import quote

from flask import Blueprint, Response, abort, request

from logic.card_pages import card_path, card_total, offered_cards
from logic.precon_board import precon_board
from logic.precon_metrics import PRECON_DEFAULT, PRECON_SORTS

bp = Blueprint("crawlers", __name__)

#google reports coverage per file, so a split shows which kind it leaves out
SITEMAP_KEYS = ["pages", "cards"]


def xml(lines):
    #text/xml, because flask-compress skips application/xml
    return Response("\n".join(lines), mimetype="text/xml")


def urlset(rows):
    #no date for an unknown one: google ignores a site's dates when they look invented
    return (['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
            + ["<url><loc>" + loc + "</loc>"
               + ("<lastmod>" + lastmod + "</lastmod>" if lastmod else "")
               + "</url>" for loc, lastmod in rows]
            + ['</urlset>'])


def page_locs():
    root = request.url_root
    locs = [root + p for p in ("", "unique", "deck", "precons", "guide", "privacy", "support")]
    #the default sort is /precons itself, so it is left out here
    locs += [root + "precons?sort=" + quote(s["key"])
             for s in PRECON_SORTS if s["key"] != PRECON_DEFAULT["key"]]
    locs += [root + "precons/" + quote(r["slug"]) for r in precon_board()]
    return locs


def card_locs():
    root = request.url_root.rstrip("/")
    return [(root + card_path(name), lastmod) for name, lastmod in offered_cards().items()]


@bp.route("/sitemap.xml")
def sitemap():
    #this address is the one submitted to search console
    root = request.url_root
    return xml(['<?xml version="1.0" encoding="UTF-8"?>',
                '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
               + ["<sitemap><loc>" + root + "sitemap-" + key + ".xml</loc></sitemap>"
                  for key in SITEMAP_KEYS]
               + ['</sitemapindex>'])


@bp.route("/sitemap-<key>.xml")
def sitemap_part(key):
    if key == "pages":
        return xml(urlset((loc, None) for loc in page_locs()))
    if key == "cards":
        return xml(urlset(card_locs()))
    abort(404)


@bp.route("/robots.txt")
def robots():
    return Response("\n".join([
        "User-agent: *",
        "Disallow: /suggest",
        "Disallow: /more",
        "Disallow: /unique/",
        "Disallow: /deck/read",
        "Disallow: /deck/found",
        "Sitemap: " + request.url_root + "sitemap.xml",
    ]) + "\n", mimetype="text/plain")


#llmstxt.org's layout
@bp.route("/llms.txt")
def llms():
    root = request.url_root
    #both are zero during a database blip, and "all 0 precons" would be wrong
    precons, cards = precon_total(), card_total()
    all_precons = "all %d official\n> precons" % precons if precons else "every official\n> precon"
    ranked = "all %d of them" % precons if precons else "all of them"
    per_card = "One\n  page per card, {:,} of them.".format(cards) if cards else "One\n  page per card."
    return Response("""# Delvefall

> Finds Magic: the Gathering cards by what their rules text does, rather than by
> the words it uses. Every card's rules lines are embedded separately and matched
> line against line, so "destroy target creature" finds the removal and not the
> other cards that happen to say "target". It also scores how unusual a card's
> text is against the rest of the game, and reads a Commander decklist for
> originality, salt, price, card age and play rate against %s.

No account, no syntax to learn, no ads. Type a card name.

## What the numbers mean

- Originality: one minus how close a card's nearest match anywhere in Magic gets,
  so a card at 0.30 has something out there 70%% like it.
- Salt: EDHREC's salt survey, players voting on the cards they least enjoy
  facing, roughly 0 to 3.
- Play rate: EDHREC's rank for how often a card is played in Commander, where #1
  is the most played card in the format.
- Card age: counted from a card's earliest printing, so a reprint does not make
  an old card new.

## Pages

- [Card search](%scards/swords-to-plowshares): every card that does the same
  thing as the named one, ranked by how close, with prices and alternatives. %s The address is
  the card's name in lowercase with hyphens, and /search?q= takes a name as typed.
- [The most unique cards](%sunique): the cards whose abilities nothing else in
  the game comes close to.
- [Deck lens](%sdeck): paste a Commander decklist, or import one from Moxfield or
  Archidekt, and read it against every precon.
- [Commander precons ranked](%sprecons): %s by originality, salt,
  price, play rate and age, each ranking its own page.
- [How it works](%sguide): what the site does and what every number on a result
  means.
- [Privacy](%sprivacy): no accounts, no tracking cookies, no IP addresses kept.

## Crawling

- [Sitemap index](%ssitemap.xml): the hand written pages, then the card pages
  for the most played and the most unique cards.
- [robots.txt](%srobots.txt): the json endpoints the pages fetch are disallowed,
  every human page is open.

## Where the data comes from

- Card data and images: [Scryfall](https://scryfall.com).
- Concept tags: [Scryfall Tagger](https://tagger.scryfall.com), applied by hand
  by its volunteers.
- Play rate and salt: [EDHREC](https://edhrec.com).
- Precon decklists: [MTGJSON](https://mtgjson.com).

Unofficial Fan Content. Not approved or endorsed by Wizards of the Coast.
""" % (all_precons, root, per_card, root, root, root, ranked, root, root, root, root),
                    mimetype="text/plain")


def precon_total():
    return len(precon_board())
