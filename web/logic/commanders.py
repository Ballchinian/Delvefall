import re

from logic.decklist import DECK_TRAILING_NUM, deck_norm
from logic.filters import COMMANDER_SQL


#the reminder text is often missing: Jeska, Thrice Reborn prints a lone "Partner"
PARTNER_KEYWORDS = ("Partner", "Choose a Background", "Doctor's companion",
                    "Friends forever")

PARTNER_LINE = re.compile(r"(?:^|\n)(?:" + "|".join(PARTNER_KEYWORDS) +
                          r")(?=[ ,.:—-]|$)", re.I)

PARTNER_SAID = re.compile(r"you can have two commanders|as a second commander", re.I)

PARTNER_WITH = re.compile(r"(?:^|\n)Partner with ([^(\n]+)", re.I)


def partner_kind(card):
    text = card.get("oracle_text") or ""
    named = PARTNER_WITH.search(text)
    if named:
        return "with:" + " ".join(named.group(1).split()).rstrip(".").lower()
    low = text.lower()
    #before the bare keyword check, which "Partner—Friends forever" also matches
    for word in ("friends forever", "doctor's companion", "choose a background"):
        if word in low:
            return word
    hit = PARTNER_LINE.search(text)
    if hit:
        return text[hit.start():].lstrip("\n").split("(")[0].split("\n")[0].strip().lower()
    return "second commander" if PARTNER_SAID.search(text) else ""


PARTNER_HALVES = {"choose a background": "Background", "doctor's companion": "Doctor"}


def pairs_with(a, b, kind_of=partner_kind):
    kind = kind_of(a)
    if not kind:
        return False
    if kind.startswith("with:"):
        return kind[5:] == b["name"].lower()
    if kind in PARTNER_HALVES:
        return PARTNER_HALVES[kind] in (b.get("type_line") or "")
    return kind == kind_of(b)


def commander_pair(cards):
    #exactly two candidates or none: 15 of 166 precons hold a partner pair that is not leading the deck
    if len(cards) == 1:
        return [cards[0]["name"]]
    if len(cards) != 2:
        return []
    a, b = cards
    if pairs_with(a, b) or pairs_with(b, a):
        return sorted([a["name"], b["name"]])
    return []


def header_pair(said, rows):
    if not said:
        return []
    by_norm = {deck_norm(r["name"]): r["name"] for r in rows}
    out = []
    for name in said:
        #whole name first, because twelve real cards end in a digit
        got = by_norm.get(deck_norm(name))
        if got is None:
            trimmed = DECK_TRAILING_NUM.sub("", name).strip()
            got = by_norm.get(deck_norm(trimmed)) if trimmed and trimmed != name else None
        if got and got not in out:
            out.append(got)
    return out[:2]


def leader_picker(rows):
    #once a card, not once a pair: 250 legends would be 62,000 pairs of regexes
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
    try:
        return [dict(r) for r in conn.execute("""
            SELECT name, type_line, oracle_text FROM cards c
            WHERE oracle_id = ANY(%s::uuid[]) AND """ + COMMANDER_SQL + """
            ORDER BY name
        """, ([str(o) for o in oracle_ids],)).fetchall()]
    except Exception:
        return []
