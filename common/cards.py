import re
import gzip
import json

from common.prefix_words import PREFIX_WORDS

#scryfall asks for a real user agent
HEADERS = {"User-Agent": "Delvefall/1.0 (personal project)", "Accept": "application/json"}


def bulk_uri(item):
    return item["jsonl_download_uri"]


def bulk_size(item):
    return item.get("compressed_size", 0)


def read_bulk(path):
    #the body itself is gzip, so nothing unpacks it on the way
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)

SKIP_LAYOUTS = ["token", "double_faced_token", "emblem", "art_series", "planar", "scheme", "vanguard"]


def get_text(card):
    #double faced cards keep their text on the faces
    if card.get("oracle_text"):
        return card["oracle_text"]
    if "card_faces" in card:
        parts = []
        for face in card["card_faces"]:
            if face.get("oracle_text"):
                parts.append(face["oracle_text"])
        return "\n".join(parts)
    return ""


def get_mana_cost(card):
    #the front is the face you cast. a split card holds both costs itself
    if card.get("mana_cost"):
        return card["mana_cost"]
    if card.get("card_faces"):
        return card["card_faces"][0].get("mana_cost", "")
    return ""


def get_colors(card):
    #scryfall puts them on the faces when each side has its own
    front = (card.get("card_faces") or [{}])[0]
    return "".join(card.get("colors") or front.get("colors") or [])


def can_command(card):
    faces = card.get("card_faces") or []
    #a legendary back cannot lead a deck
    front = faces[0] if faces else card
    #the card's on most layouts, the face's on split ones
    types = (front.get("type_line") or card.get("type_line") or "")
    front_types = types.split("//")[0]
    if "Legendary" not in front_types:
        return False
    if "Creature" in front_types:
        return True
    #half of a pair, and still a commander
    if "Background" in front_types:
        return True
    #what makes a legendary Vehicle or Spacecraft a commander
    if front.get("power") is not None or (not faces and card.get("power") is not None):
        return True
    return "can be your commander" in (get_text(card) or "").lower()


def get_image(card):
    if "image_uris" in card:
        return card["image_uris"].get("normal", "")
    if "card_faces" in card and "image_uris" in card["card_faces"][0]:
        return card["card_faces"][0]["image_uris"].get("normal", "")
    return ""


def get_back_image(card):
    #split and adventure cards have two faces and one picture
    faces = card.get("card_faces")
    if faces and len(faces) > 1 and "image_uris" in faces[1]:
        return faces[1]["image_uris"].get("normal", "")
    return ""


#only keywords that nearly always print their reminder, or one ability is stored as two texts
REMINDER_KEYWORDS = {
    "overload", "cascade", "storm", "cycling", "flashback", "morph", "disguise",
    "madness", "convoke", "delve", "buyback", "entwine", "replicate", "embalm",
    "eternalize", "unearth", "disturb", "blitz", "bargain", "craft", "mutate",
    "foretell", "bestow", "improvise", "emerge", "evoke", "dash", "spectacle",
    "surge", "escalate", "splice", "rebound", "conspire", "retrace", "miracle",
    "ninjutsu", "prowl", "transmute", "scavenge", "encore", "outlast",
}

_BARE_KEYWORD = re.compile(r"[A-Za-z][A-Za-z'’ -]*(?:\s*\{[^}]*\})*")

#"Cycling—Pay 2 life": what follows the dash is the price, not the effect
_DASH_COST = re.compile(r"[A-Za-z][A-Za-z'’ ]*(?:\s*\{[^}]*\})*\s*[–—]\s*\S")


def reminder_is_the_rule(stripped):
    text = stripped.strip().rstrip(".")
    if not text:
        return False
    first = re.split(r"[^A-Za-z'’-]", text, maxsplit=1)[0].lower()
    if first not in REMINDER_KEYWORDS:
        return False
    #a sentence after the cost is rules text: "Flashback {8}{W}{W}. This spell costs {X} less"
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
    #scryfall prints four row labels: "1—9 |", "10+ |", "20 |" and "1-9 |"
    line = re.sub(r"^\d+(?:\s*[-–—]\s*\d+|\+)?\s*\|\s*", "", line)
    line = re.sub(r"^[IVX]+(?:, [IVX]+)*\s+—\s+", "", line)
    m = re.match(r"^([^—•|]{1,40}?)\s+—\s+(?=\S)", line)
    if m and m.group(1) in PREFIX_WORDS:
        line = line[m.end():]
    #neither face prints the joined name. the spaces keep "SP//dr" whole, and an empty part matches everywhere
    for part in card_name.split(" // "):
        if not part:
            continue
        line = line.replace(part, "this card")
        if "," in part:
            line = line.replace(part.split(",")[0], "this card")
    return line.strip()


def keep_card(card):
    if not card.get("oracle_id"):
        return False
    if card.get("set_type") in ("funny", "memorabilia"):
        return False
    if card.get("layout") in SKIP_LAYOUTS:
        return False
    #or {}, because scryfall sends null as well as leaving it out
    if card.get("digital") and (card.get("legalities") or {}).get("vintage", "not_legal") == "not_legal":
        #a paper card can arrive as its digital printing, and every paper card is at least restricted in vintage
        return False
    if not get_text(card).strip():
        return False
    return True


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
