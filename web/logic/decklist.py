import io
import re
import csv
import time
import unicodedata

from db import pool

#matched after brackets are off, because archidekt writes "Creatures (30)"
DECK_HEADERS = re.compile(r"^(deck|decklist|sideboard|commander|companion|maybeboard|"
                          r"considering|tokens?|creatures?|lands?|instants?|sorcer(?:y|ies)|"
                          r"artifacts?|enchantments?|planeswalkers?|battles?|"
                          r"ramp|removal|draw|utility|other)\b[:\s]*$", re.I)
DECK_COUNT = re.compile(r"^(\d+)\s*[xX]?\s+")
DECK_TRAILERS = re.compile(r"\s*(\([^)]*\)|\[[^\]]*\]|\*[^*]*\*|<[^>]*>)\s*")
#tried only after the whole name fails, because twelve real cards end in a digit
DECK_TRAILING_NUM = re.compile(r"\s+\d+\s*$")
#mtgo marks each sideboard line with "SB:"
DECK_SIDEBOARD = re.compile(r"^SB:\s*", re.I)
#deckstats ends a line with "#!Ramp", and no card name holds a hash
DECK_HASH_TAIL = re.compile(r"\s+#.*$")

#a regex, because this is hostile input and the stdlib xml parsers expand entities
MTGO_DEK_CARD = re.compile(r"<Cards\b[^>]*?\bName=\"([^\"]+)\"", re.I)
MTGO_DEK_QTY = re.compile(r"\bQuantity=\"(\d+)\"", re.I)

#cost climbs with the square of the lines: 250 take about 0.2s
DECK_MAX_CARDS = 250
DECK_MAX_CHARS = 60000

DECK_MAX_COPIES = 99


def deck_norm(name):
    #NFKD splits an accented letter in two, so dropping the marks leaves plain ascii
    name = name.replace("’", "'").replace("‘", "'")
    name = unicodedata.normalize("NFKD", name)
    name = "".join(c for c in name if not unicodedata.combining(c))
    return " ".join(name.lower().split())


#a failed rebuild is retried sooner, or one bad start leaves every paste unmatched for an hour
NAME_INDEX_TTL = 3600
NAME_INDEX_RETRY = 60

_name_index = {"at": 0.0, "map": {}, "ttl": 0.0}


def name_index():
    if time.time() - _name_index["at"] > _name_index["ttl"] and pool is not None:
        try:
            with pool.connection() as conn:
                rows = conn.execute("SELECT oracle_id, name FROM cards").fetchall()
            idx = {}
            #full names last, so they win a clash with a single face
            for r in rows:
                if "//" in r["name"]:
                    for part in r["name"].split("//"):
                        idx.setdefault(deck_norm(part), r["oracle_id"])
            for r in rows:
                idx[deck_norm(r["name"])] = r["oracle_id"]
            _name_index["map"] = idx
            _name_index["ttl"] = NAME_INDEX_TTL
        except Exception:
            _name_index["ttl"] = NAME_INDEX_RETRY
        _name_index["at"] = time.time()
    return _name_index["map"]


def csv_to_lines(text):
    head = ""
    for raw in text.splitlines():
        if raw.strip():
            head = raw
            break
    #the cheap test first, because a comma is common in ordinary decklists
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


#before DECK_HEADERS, which matches this line too
DECK_COMMANDER_HEAD = re.compile(r"^commanders?\b[:\s]*$", re.I)


def parse_commanders(text):
    out = []
    inside = False
    text = csv_to_lines(text) or dek_to_lines(text) or text
    for raw in (text or "")[:DECK_MAX_CHARS].splitlines():
        line = raw.strip()
        if not line:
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
    idx = name_index()
    found, missing = [], []
    seen = set()
    copies = 0
    text = text[:DECK_MAX_CHARS]
    text = csv_to_lines(text) or dek_to_lines(text) or text
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("//") or line.startswith("#"):
            continue
        line = DECK_HASH_TAIL.sub("", DECK_SIDEBOARD.sub("", line)).strip()
        if not line:
            continue
        #the line as typed first, so "1996 World Champion" is not read as 1996 copies
        whole = DECK_TRAILERS.sub(" ", line).strip()
        if DECK_HEADERS.match(whole):
            continue
        m = DECK_COUNT.match(line)
        counted = DECK_TRAILERS.sub(" ", line[m.end():]).strip() if m else ""
        tries = [t for t in (whole, counted) if t]
        if not tries:
            continue
        oid = None
        via = None
        for t in tries:
            oid = idx.get(deck_norm(t))
            if oid is not None:
                via = t
                break
        if oid is None:
            for t in tries:
                trimmed = DECK_TRAILING_NUM.sub("", t).strip()
                if trimmed and trimmed != t:
                    oid = idx.get(deck_norm(trimmed))
                    if oid is not None:
                        via = t
                        break
        if oid is None:
            if len(missing) < 40:
                missing.append(tries[-1])
            continue
        #capped because Relentless Rats decks are real and "1000000 Island" is not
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
