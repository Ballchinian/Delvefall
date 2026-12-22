#copies of code that lives elsewhere, because only web/ is deployed. tools/check_sync.py compares them

import re
import os
import math
import json
import time

from db import HOOK_WAIT, pool
from prefix_words import PREFIX_WORDS

REMINDER_KEYWORDS = {
    "overload", "cascade", "storm", "cycling", "flashback", "morph", "disguise",
    "madness", "convoke", "delve", "buyback", "entwine", "replicate", "embalm",
    "eternalize", "unearth", "disturb", "blitz", "bargain", "craft", "mutate",
    "foretell", "bestow", "improvise", "emerge", "evoke", "dash", "spectacle",
    "surge", "escalate", "splice", "rebound", "conspire", "retrace", "miracle",
    "ninjutsu", "prowl", "transmute", "scavenge", "encore", "outlast",
}

_BARE_KEYWORD = re.compile(r"[A-Za-z][A-Za-z'’ -]*(?:\s*\{[^}]*\})*")

_DASH_COST = re.compile(r"[A-Za-z][A-Za-z'’ ]*(?:\s*\{[^}]*\})*\s*[–—]\s*\S")


def reminder_is_the_rule(stripped):
    text = stripped.strip().rstrip(".")
    if not text:
        return False
    first = re.split(r"[^A-Za-z'’-]", text, maxsplit=1)[0].lower()
    if first not in REMINDER_KEYWORDS:
        return False
    if ". " not in text and _DASH_COST.match(text):
        return True
    for part in text.split(","):
        part = part.strip()
        if part and not _BARE_KEYWORD.fullmatch(part):
            return False
    return True


def clean_line(line, card_name):
    stripped = re.sub(r"\(.*?\)", "", line)
    if reminder_is_the_rule(stripped):
        line = line.replace("(", "").replace(")", "")
    else:
        line = stripped
    line = re.sub(r"^\d+(?:\s*[-–—]\s*\d+|\+)?\s*\|\s*", "", line)
    line = re.sub(r"^[IVX]+(?:, [IVX]+)*\s+—\s+", "", line)
    m = re.match(r"^([^—•|]{1,40}?)\s+—\s+(?=\S)", line)
    if m and m.group(1) in PREFIX_WORDS:
        line = line[m.end():]
    #spaces included, so "SP//dr, Piloted by Peni" stays whole
    for part in card_name.split(" // "):
        if not part:
            continue
        line = line.replace(part, "this card")
        if "," in part:
            line = line.replace(part.split(",")[0], "this card")
    return line.strip()


def split_lines(card):
    if card.get("oracle_text"):
        chunks = [(card["oracle_text"], 0)]
    else:
        chunks = [(f.get("oracle_text", ""), i) for i, f in enumerate(card.get("card_faces", []))]
    out = []
    for text, face in chunks:
        for line in text.split("\n"):
            cleaned = clean_line(line, card["name"])
            if len(cleaned) < 3:
                continue
            out.append((cleaned, min(face, 1)))
    return out


#no penalty up to 5 cards: a line on two cards is a functional reprint, the best match there is
def line_weight(count):
    if count <= 5:
        return 1.0
    return 1.0 / (1.0 + math.log10(count / 5.0))


#the value lands inside sql, so it is checked against a fixed list
EMBED_COLUMNS = ("embedding", "embedding_v2")


def embed_column():
    col = os.environ.get("EMBED_COLUMN", "").strip() or "embedding"
    if col not in EMBED_COLUMNS:
        raise ValueError("EMBED_COLUMN must be one of " + ", ".join(EMBED_COLUMNS))
    return col


EMBED_COL = embed_column()

#what schema.sql declares, so /admin can show when the live column still needs converting
EMBED_TYPE = "halfvec(768)"


#used only until the database's own maps are loaded
CALIBRATION = [(0.0, 0), (0.13, 35), (0.26, 55), (0.45, 70), (0.59, 82), (0.68, 90), (1.0, 100)]


def concept_display(raw):
    raw = max(0.0, min(1.0, raw))
    for (x0, y0), (x1, y1) in zip(CALIBRATION, CALIBRATION[1:]):
        if raw <= x1:
            return round(y0 + (y1 - y0) * (raw - x0) / (x1 - x0))
    return 100


def concept_raw_gate(pct):
    pct = max(0, min(100, pct))
    for (x0, y0), (x1, y1) in zip(CALIBRATION, CALIBRATION[1:]):
        if pct <= y1:
            return x0 + (x1 - x0) * (pct - y0) / (y1 - y0)
    return 1.0


MECH_CALIBRATION = [(0.0, 0), (0.30, 30), (0.42, 45), (0.62, 65), (0.76, 80), (0.90, 92), (1.0, 100)]


#False until the database answers, so a boot during a blip retries instead of keeping the seeds
CALIBRATED = False

#a new model writes new maps without redeploying web, so they are read again
RELOAD_EVERY = 300.0

#set on every attempt, so a dead database costs one read per interval
_LOADED_AT = 0.0


def load_calibration(wait=None):
    #a trial column needs its own map, because each model's scores sit in a different band
    global CALIBRATION, MECH_CALIBRATION, CALIBRATED, _LOADED_AT
    _LOADED_AT = time.monotonic()
    suffix = "" if EMBED_COL == "embedding" else "_" + EMBED_COL
    try:
        got = {}
        with pool.connection(timeout=wait) as conn:
            for key in ("concept_calibration", "mech_calibration"):
                row = None
                if suffix:
                    row = conn.execute("SELECT value FROM meta WHERE key = %s",
                                       (key + suffix,)).fetchone()
                if row is None:
                    row = conn.execute("SELECT value FROM meta WHERE key = %s", (key,)).fetchone()
                if row:
                    got[key] = [(float(x), float(y)) for x, y in json.loads(row["value"])]
        #both or neither, so two models' maps never mix
        CALIBRATION = got.get("concept_calibration", CALIBRATION)
        MECH_CALIBRATION = got.get("mech_calibration", MECH_CALIBRATION)
        CALIBRATED = True
    except Exception:
        pass


def refresh_calibration():
    #the time is set before the read, so two threads arriving together cost one extra read at most
    if not CALIBRATED or time.monotonic() - _LOADED_AT >= RELOAD_EVERY:
        load_calibration(HOOK_WAIT)


load_calibration()


def mech_display(raw):
    raw = max(0.0, min(1.0, raw))
    for (x0, y0), (x1, y1) in zip(MECH_CALIBRATION, MECH_CALIBRATION[1:]):
        if raw <= x1:
            return round(y0 + (y1 - y0) * (raw - x0) / (x1 - x0))
    return 100
