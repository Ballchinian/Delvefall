from flask import request

#the sort is a field plus a direction rather than one entry per combination. as
#one list it runs to nine options with half of them the same idea backwards:
#"price low to high" and "price high to low" are not two things to choose
#between, they are one thing and a switch. scryfall splits them the same way,
#which is the control this audience already knows.
#
#asc/desc read as the concept named in the label, not as the column underneath:
#ascending play rate is least played, even though it is descending edhrec rank.
#nobody sees the words asc and desc, they see the sentence in the option
SORT_FIELDS = {
    "best":   {"label": "Best match"},
    "price":  {"label": "Price", "default": "asc",
               "asc": ("cheap", "cheapest first"),
               "desc": ("pricey", "priciest first")},
    "played": {"label": "Play rate", "default": "desc",
               "asc": ("obscure", "least played first"),
               "desc": ("played", "most played first")},
    #"Card age" and not "Release date". the two were the same measurement under
    #two names, one here and one on the precon board, and a metric that is
    #called something different depending on which page you met it on is two
    #metrics as far as anybody reading is concerned. the board's name won
    #because the readings underneath it are the catchy half: oldest and newest
    #cards is what somebody actually wants, and "release date" was never going
    #to be said out loud
    "released": {"label": "Card age", "default": "desc",
                 "asc": ("old", "oldest first"),
                 "desc": ("new", "newest first")},
    "salt":   {"label": "Salt", "default": "desc",
               "asc": ("mild", "least salty first"),
               "desc": ("salty", "saltiest first")},
}

#every value the sort took before the split. old links and old bookmarks still
#carry them, and they cost one dict to keep working forever. note that "played"
#is deliberately in both vocabularies and means the same thing in each
SORT_LEGACY = {
    "cheap": ("price", "asc"), "pricey": ("price", "desc"),
    "played": ("played", "desc"), "obscure": ("played", "asc"),
    "new": ("released", "desc"), "old": ("released", "asc"),
    "salty": ("salt", "desc"), "mild": ("salt", "asc"),
    #the release-date field was briefly called age, before the label and the
    #url were made to agree with each other
    "age": ("released", "desc"),
}


def read_sort_parts():
    #the two controls' values, which is what the page renders from
    field = request.args.get("sort", "best")
    direction = request.args.get("dir", "")
    if direction not in ("asc", "desc"):
        direction = ""
    if field in SORT_LEGACY:
        was_field, was_dir = SORT_LEGACY[field]
        #an explicit direction still wins, so flipping the toggle on a page
        #reached from an old link does what it looks like it does
        return was_field, (direction or was_dir)
    if field not in SORT_FIELDS:
        field = "best"
    return field, (direction or SORT_FIELDS[field].get("default", "desc"))


def read_sort():
    #the single key the ranking code has always spoken
    field, direction = read_sort_parts()
    pair = SORT_FIELDS[field].get(direction)
    return pair[0] if pair else "best"


#which figure on a card the page is ABOUT, as the class its container wears. a
#sort changes only which of the five readings is in ink, never which readings a
#card carries.
#
#BOTH vocabularies land here on purpose: /search calls the age field "released"
#and the precon board calls the same metric "age", and the page rendering them
#should not have to know that
FOCUS_CLASS = {
    "best": "focus-badge", "original": "focus-badge",
    "price": "focus-price",
    "played": "focus-rank",
    "released": "focus-age", "age": "focus-age",
    "salt": "focus-salt",
}


def focus_class(key):
    #an unknown key focuses NOTHING, leaving every figure grey, which is the
    #honest rendering of a grid with no chosen stat rather than a broken fallback
    return FOCUS_CLASS.get(key, "")
