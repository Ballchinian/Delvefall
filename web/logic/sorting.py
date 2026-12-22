from flask import request

SORT_FIELDS = {
    "best":   {"label": "Best match"},
    "price":  {"label": "Price", "default": "asc",
               "asc": ("cheap", "cheapest first"),
               "desc": ("pricey", "priciest first")},
    "played": {"label": "Play rate", "default": "desc",
               "asc": ("obscure", "least played first"),
               "desc": ("played", "most played first")},
    "released": {"label": "Card age", "default": "desc",
                 "asc": ("old", "oldest first"),
                 "desc": ("new", "newest first")},
    "salt":   {"label": "Salt", "default": "desc",
               "asc": ("mild", "least salty first"),
               "desc": ("salty", "saltiest first")},
}

#the values before field and direction were split, still in old links
SORT_LEGACY = {
    "cheap": ("price", "asc"), "pricey": ("price", "desc"),
    "played": ("played", "desc"), "obscure": ("played", "asc"),
    "new": ("released", "desc"), "old": ("released", "asc"),
    "salty": ("salt", "desc"), "mild": ("salt", "asc"),
    "age": ("released", "desc"),
}


def read_sort_parts():
    field = request.args.get("sort", "best")
    direction = request.args.get("dir", "")
    if direction not in ("asc", "desc"):
        direction = ""
    if field in SORT_LEGACY:
        was_field, was_dir = SORT_LEGACY[field]
        return was_field, (direction or was_dir)
    if field not in SORT_FIELDS:
        field = "best"
    return field, (direction or SORT_FIELDS[field].get("default", "desc"))


def read_sort():
    field, direction = read_sort_parts()
    pair = SORT_FIELDS[field].get(direction)
    return pair[0] if pair else "best"


FOCUS_CLASS = {
    "best": "focus-badge", "original": "focus-badge",
    "price": "focus-price",
    "played": "focus-rank",
    "released": "focus-age", "age": "focus-age",
    "salt": "focus-salt",
}


def focus_class(key):
    return FOCUS_CLASS.get(key, "")
