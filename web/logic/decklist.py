#reads a pasted or exported decklist into card ids

import io
import re
import csv
import time
import unicodedata

from db import pool

#section headings, which a decklist is not obliged to have.
#
#tested against the line with its bracketed bits ALREADY OFF, never the raw one:
#archidekt writes the section size into the heading ("Creatures (30)") where the
#others write it bare, so every archidekt export with categories on reported one
#unmatched card per section
DECK_HEADERS = re.compile(r"^(deck|decklist|sideboard|commander|companion|maybeboard|"
                          r"considering|tokens?|creatures?|lands?|instants?|sorcer(?:y|ies)|"
                          r"artifacts?|enchantments?|planeswalkers?|battles?|"
                          r"ramp|removal|draw|utility|other)\b[:\s]*$", re.I)
#"1 ", "1x ", "4x " at the front of a line
DECK_COUNT = re.compile(r"^(\d+)\s*[xX]?\s+")
#everything the exporters bolt on AFTER the name: (SET) 123, *F*, [Category]
DECK_TRAILERS = re.compile(r"\s*(\([^)]*\)|\[[^\]]*\]|\*[^*]*\*|<[^>]*>)\s*")
#a collector number stranded once its set code is gone. NOT applied blind:
#twelve real cards end in a digit (Pip-Boy 3000, Overseer of Vault 76), so this
#is only tried after the whole name has failed to match
DECK_TRAILING_NUM = re.compile(r"\s+\d+\s*$")
#mtgo marks its sideboard per line rather than under a heading, so a .txt
#straight out of the client carries "SB: 3 Swords to Plowshares"
DECK_SIDEBOARD = re.compile(r"^SB:\s*", re.I)
#deckstats hangs the category off the END of the line as "#!Ramp". no card name
#contains a hash, so taking one off the tail cannot cost a match
DECK_HASH_TAIL = re.compile(r"\s+#.*$")

#the two exports that are not lists of lines, recognised by their own first
#bytes rather than by a control the user has to set.
#
#mtgo's .dek is xml, read with a REGEX rather than an xml parser: this is a
#hostile string from a text box, and every stdlib xml parser has entity
#expansion behaviour worth not thinking about
MTGO_DEK_CARD = re.compile(r"<Cards\b[^>]*?\bName=\"([^\"]+)\"", re.I)
MTGO_DEK_QTY = re.compile(r"\bQuantity=\"(\d+)\"", re.I)

#the pair query is all-pairs over the LINES, so cost climbs with the square:
#~250 lines measured 160-215ms, and a 5000 line paste would tie up the database
DECK_MAX_CARDS = 250
#and a cap on the raw text before it is even split, so an enormous paste is
#rejected without walking it
DECK_MAX_CHARS = 60000

#what one line of a pasted list adds to "N cards read in", see parse_decklist
DECK_MAX_COPIES = 99


def deck_norm(name):
    #NFKD splits an accented letter into letter plus combining mark, so dropping
    #the marks leaves plain ascii: what lets a list typed without accents find
    #Grima Wormtongue
    name = name.replace("’", "'").replace("‘", "'")
    name = unicodedata.normalize("NFKD", name)
    name = "".join(c for c in name if not unicodedata.combining(c))
    return " ".join(name.lower().split())


#TWO clocks: a good index and a FAILED rebuild. one for both meant a rebuild
#that threw still bought the full hour, so a cold start that missed left an empty
#index looking fresh and every paste came back "none of those lines matched a
#card". still a wait, because a database properly down should not be asked per
#request
NAME_INDEX_TTL = 3600
NAME_INDEX_RETRY = 60

_name_index = {"at": 0.0, "map": {}, "ttl": 0.0}


def name_index():
    #~33k keys for 31k cards, a couple of megabytes. IN MEMORY rather than in
    #sql, which is what keeps a 100 card list to zero round trips for matching
    if time.time() - _name_index["at"] > _name_index["ttl"] and pool is not None:
        try:
            with pool.connection() as conn:
                rows = conn.execute("SELECT oracle_id, name FROM cards").fetchall()
            idx = {}
            #a two-faced card gets a key per face, because exporters write
            #"Delver of Secrets" where the database has the full
            #"Delver of Secrets // Insectile Aberration". full names go in
            #SECOND so they always win a collision with a face
            for r in rows:
                if "//" in r["name"]:
                    for part in r["name"].split("//"):
                        idx.setdefault(deck_norm(part), r["oracle_id"])
            for r in rows:
                idx[deck_norm(r["name"])] = r["oracle_id"]
            _name_index["map"] = idx
            _name_index["ttl"] = NAME_INDEX_TTL
        except Exception:
            #keep whatever map we already had, but come back for it soon
            _name_index["ttl"] = NAME_INDEX_RETRY
        _name_index["at"] = time.time()
    return _name_index["map"]


def csv_to_lines(text):
    #archidekt and moxfield both offer a CSV export beside the text one, and it
    #is a spreadsheet rather than a decklist: a header row naming the columns,
    #then one row per card with the name somewhere in the middle. splitting on
    #commas by hand cannot read it, because half the commander names in the
    #game contain a comma and the exporters quote those fields.
    #
    #returns None when this is not a csv, so the caller falls through to the
    #line parser untouched. the test is a header row that NAMES a name column,
    #which no decklist line can accidentally look like
    head = ""
    for raw in text.splitlines():
        if raw.strip():
            head = raw
            break
    #the cheap test first, on the header line alone. half the commander names
    #in the game contain a comma, so "there is a comma in the first line" is
    #true of ordinary decklists too, and without this every paste starting with
    #a legendary creature would be run through a csv parse to learn nothing
    if not any(c.strip().strip('"').lower() == "name" for c in head.split(",")):
        return None
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error:
        return None
    if not rows:
        return None
    cols = [c.strip().lower() for c in rows[0]]
    if "name" not in cols:
        return None
    at = cols.index("name")
    #"quantity" is archidekt's word and "count" is moxfield's. neither is
    #required: a csv with no count column is still a list of cards, and the
    #lens drops counts on the way in anyway
    qty_at = next((cols.index(c) for c in ("quantity", "count") if c in cols), None)
    lines = []
    for row in rows[1:]:
        if len(row) <= at:
            continue
        name = row[at].strip()
        if not name:
            continue
        qty = "1"
        if qty_at is not None and len(row) > qty_at and row[qty_at].strip().isdigit():
            qty = row[qty_at].strip()
        lines.append(qty + " " + name)
    return "\n".join(lines) if lines else None


def dek_to_lines(text):
    #mtgo's own .dek save file, which is xml. same contract as csv_to_lines:
    #None means this was not one, and the line parser gets the text unchanged
    if "<Cards" not in text:
        return None
    lines = []
    for m in re.finditer(r"<Cards\b[^>]*>", text, re.I):
        tag = m.group(0)
        name = MTGO_DEK_CARD.match(tag)
        if not name:
            continue
        qty = MTGO_DEK_QTY.search(tag)
        lines.append((qty.group(1) if qty else "1") + " " + name.group(1))
    return "\n".join(lines) if lines else None


#DECK_HEADERS matches this too, so try this one FIRST
DECK_COMMANDER_HEAD = re.compile(r"^commanders?\b[:\s]*$", re.I)


def parse_commanders(text):
    #names under a Commander header, max 2. the one thing the pile cannot say and
    #the export can. returns them AS WRITTEN, the caller resolves them
    out = []
    inside = False
    text = csv_to_lines(text) or dek_to_lines(text) or text
    for raw in (text or "")[:DECK_MAX_CHARS].splitlines():
        line = raw.strip()
        if not line:
            #a blank line ends the board
            if inside:
                break
            continue
        if line.startswith("//") or line.startswith("#"):
            continue
        line = DECK_HASH_TAIL.sub("", DECK_SIDEBOARD.sub("", line)).strip()
        whole = DECK_TRAILERS.sub(" ", line).strip()
        if DECK_COMMANDER_HEAD.match(whole):
            inside = True
            continue
        if DECK_HEADERS.match(whole):
            if inside:
                break
            continue
        if not inside:
            continue
        m = DECK_COUNT.match(line)
        name = DECK_TRAILERS.sub(" ", line[m.end():]).strip() if m else whole
        if name:
            out.append(name)
        if len(out) == 2:
            break
    return out


def parse_decklist(text):
    #returns (matched oracle ids, names we could not find, copies of the matched).
    #blind to WHICH board a card is in: the lens reads the whole pile.
    #
    #matching is EXACT on the normalised name, NEVER fuzzy. find_card guesses
    #because a human is watching one result and can retype; a wrong guess here
    #sits silently in a hundred rows pretending to be someone's deck
    idx = name_index()
    found, missing = [], []
    seen = set()
    copies = 0
    text = text[:DECK_MAX_CHARS]
    #the file exports become lines before anything else looks at them, so there
    #is exactly ONE line parser and it is the tested one
    text = csv_to_lines(text) or dek_to_lines(text) or text
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("//") or line.startswith("#"):
            continue
        #mtgo's per-line sideboard marker and deckstats' trailing category
        line = DECK_HASH_TAIL.sub("", DECK_SIDEBOARD.sub("", line)).strip()
        if not line:
            continue
        #the line as typed FIRST, then with a leading count off. taking it off
        #blind turned "1996 World Champion" into a lookup for "World Champion".
        #
        #dormant, and written down so it is not read as dead weight: no card in
        #the pool starts with a digit, so this changes no result today. it costs
        #one dict lookup and covers a real shape, an uncounted line naming such a
        #card, for whenever one is added
        whole = DECK_TRAILERS.sub(" ", line).strip()
        #HERE rather than on the raw line, so a heading carrying its own count
        #("Commander (1)") is still a heading
        if DECK_HEADERS.match(whole):
            continue
        m = DECK_COUNT.match(line)
        counted = DECK_TRAILERS.sub(" ", line[m.end():]).strip() if m else ""
        tries = [t for t in (whole, counted) if t]
        if not tries:
            continue
        oid = None
        #WHICH of the two won, because only the counted one had a count taken
        #off it. reading m.group(1) regardless would charge a line naming a card
        #that starts with a digit 1996 copies of itself
        via = None
        for t in tries:
            oid = idx.get(deck_norm(t))
            if oid is not None:
                via = t
                break
        if oid is None:
            #only now as a name with a collector number stuck on the end, so
            #the twelve cards whose names really do end in a digit are never
            #truncated into nothing
            for t in tries:
                trimmed = DECK_TRAILING_NUM.sub("", t).strip()
                if trimmed and trimmed != t:
                    oid = idx.get(deck_norm(trimmed))
                    if oid is not None:
                        via = t
                        break
        if oid is None:
            if len(missing) < 40:
                #the count is off by now, so this reads back as the card name
                #the line was asking for
                missing.append(tries[-1])
            continue
        #the copies are tallied even though the ids drop them, and both lines of
        #that are load bearing. nine Islands say nothing about a deck's IDEAS
        #that one Island does not, so the lens reads a set. but the page still
        #has to answer "did all of it arrive", and "64 cards read in" is what a
        #whole hundred card deck looked like while this was not counted.
        #
        #at most 99 a line, a commander deck being 100 cards: Relentless Rats is
        #the most any real one holds, and "1000000 Island" printed back as a
        #million cards read in
        if m and via is not whole:
            try:
                copies += min(DECK_MAX_COPIES, max(1, int(m.group(1))))
            except ValueError:
                copies += 1
        else:
            copies += 1
        if oid in seen:
            continue
        seen.add(oid)
        found.append(oid)
        if len(found) >= DECK_MAX_CARDS:
            break
    return found, missing, copies
