import re

from logic.decklist import DECK_TRAILING_NUM, deck_norm
from logic.filters import COMMANDER_SQL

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
