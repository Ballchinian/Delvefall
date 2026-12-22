from flask import request

from logic.currency import CURRENCY_SIGNS

#originality correlates with release year at r=+0.46, partly because design space
#genuinely fills up. the ranking still separates decks INSIDE one era, so the
#page says so and lets you rank like against like. bounds are inclusive
PRECON_ERAS = [
    ("all", "All precons", None, None),
    ("early", "2011-2019", 2011, 2019),
    ("mid", "2020-2022", 2020, 2022),
    ("recent", "2023 on", 2023, 9999),
]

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
