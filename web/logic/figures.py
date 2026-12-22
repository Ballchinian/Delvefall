import datetime

#all the url params past q and offset live in these little readers. home()
#and /more both use them, so the load more button sees exactly the same
#filters and picked lines as the page it's glued onto

def rank_label(rank):
    #edhrec's popularity rank next to the price, 1 being the most played card
    #in the format. plenty of cards are unranked (nobody plays them, or
    #they're too new to have a rank yet), those just show nothing
    return "#" + str(rank) if rank is not None else ""


def salt_label(salt):
    #on EVERY card that has a score, not just the salty ones: the number is
    #only useful if its absence means "nobody voted" rather than "below some
    #bar you cannot see". two decimals to match the deck pages, and because
    #most of the pool lives between 0.07 and 0.38 where one decimal collapses
    #half the range into "0.2"
    return "" if salt is None else "%.2f" % salt


#a year, in days, and the SAME one the board's sql divides by. the age column
#there is seconds over 31557600, which is 365.25 days, so a card cannot read as
#12.4 years on one page and 12.5 on another
YEAR_DAYS = 365.25


def age_label(released):
    #how long ago this card was first printed, the fourth number on the row
    #under a card, and what the date sorts reorder the page by.
    #
    #the word "years" is not decoration. a bare "12.4" sitting between a price
    #and a #rank has to say what kind of number it is before it says anything
    #else, which is the same reason the salt figure wears a mark.
    #
    #released_at is scryfall's EARLIEST printing, so a reprint does not make an
    #old card new, and a deck stuffed with reprints still reads old. no date
    #shows nothing at all, like an unpriced or unvoted card: absent is not zero
    if released is None:
        return ""
    return "%.1f years" % ((datetime.date.today() - released).days / YEAR_DAYS)


#a result's price against the searched card's. the arrow is the message and
#the colour is how big the move is: a "much" verdict needs BOTH a doubling
#(or halving) and a real gap in money, because 25p against 10p is 2.5x and
#nobody would call it much more expensive
PRICE_MUCH_RATIO = 2.0

PRICE_MUCH_GAP = 1.0

#edhrec ranks are ordinal over the whole format, so two cards 40 places apart
#are equally played in any sense that matters. only a fifth of a rank apart
#either way earns an arrow
RANK_BAND = 0.2


def price_verdict(price, anchor):
    #a stored 0.00 is an unpriced promo rather than a card that costs nothing,
    #so it says nothing on WHICHEVER side of the comparison it lands. guarding
    #the anchor alone made the pair disagree with itself: the promo wore "much
    #cheaper" beside a fiver, and the fiver wore nothing beside the promo
    if price is None or anchor is None or price <= 0 or anchor <= 0:
        return ""
    if price == anchor:
        return ""
    much = abs(price - anchor) >= PRICE_MUCH_GAP and (
        price >= anchor * PRICE_MUCH_RATIO or price <= anchor / PRICE_MUCH_RATIO)
    if price < anchor:
        return "much-cheaper" if much else "cheaper"
    return "much-pricier" if much else "pricier"


def rank_verdict(rank, anchor):
    #rank 1 is the most played card in the format, so a SMALLER number means
    #more played and the arrow points up for it
    if anchor is None or rank is None:
        return ""
    if abs(rank - anchor) < anchor * RANK_BAND:
        return ""
    return "more-played" if rank < anchor else "less-played"


#salt is judged on the GAP alone, no ratio test: it is an average of votes
#rather than an amount of something, so 0.1 against 0.2 is double and means
#nothing. the pool's whole interquartile range is 0.31, so 0.4 is a gap wider
#than the middle half of every card in the game
SALT_BAND = 0.1

SALT_MUCH_GAP = 0.4

#a year is the unit two cards are contemporary in: four sets a year means a six
#month gap says nothing. no MUCH gap, there being no colour here to earn
AGE_BAND_DAYS = 365.25


def salt_verdict(salt, anchor):
    #four states like the price verdict: a small move gets the arrow alone, a big
    #one earns colour, green for less salt, matching money. the play-rate arrow
    #stays colourless because more played is not better or worse, where more
    #annoying is
    if anchor is None or salt is None:
        return ""
    diff = salt - anchor
    if abs(diff) < SALT_BAND:
        return ""
    much = abs(diff) >= SALT_MUCH_GAP
    if diff < 0:
        return "much-milder" if much else "milder"
    return "much-saltier" if much else "saltier"


def age_verdict(released, anchor):
    #TWO states where the other three have four: price and salt each have a
    #better end, so a big move there earns colour, where older is no better than
    #newer. the rule the guide states is that colour means one end is better
    if anchor is None or released is None:
        return ""
    diff = (anchor - released).days
    if abs(diff) < AGE_BAND_DAYS:
        return ""
    #the anchor is the LATER date, so this card was printed first
    return "older" if diff > 0 else "newer"
