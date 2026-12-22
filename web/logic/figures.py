import datetime


def rank_label(rank):
    return "#" + str(rank) if rank is not None else ""


def salt_label(salt):
    return "" if salt is None else "%.2f" % salt


#the length PRECON_SQL divides by, so a card's age reads the same on both pages
YEAR_DAYS = 365.25


def age_label(released):
    if released is None:
        return ""
    days = (datetime.date.today() - released).days
    return release_label(-days) if days < 0 else "%.1f years" % (days / YEAR_DAYS)


def release_label(days):
    if days == 1:
        return "Out tomorrow"
    if days < 14:
        return "Out in %d days" % days
    return "Out in %d weeks" % round(days / 7)


PRICE_MUCH_RATIO = 2.0

PRICE_MUCH_GAP = 1.0

RANK_BAND = 0.2


def price_verdict(price, anchor):
    #a stored 0.00 is an unpriced promo, not a free card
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
    #rank 1 is the most played card
    if anchor is None or rank is None:
        return ""
    if abs(rank - anchor) < anchor * RANK_BAND:
        return ""
    return "more-played" if rank < anchor else "less-played"


#salt is an average of votes, so a ratio means nothing: 0.4 is wider than the middle half of all cards
SALT_BAND = 0.1

SALT_MUCH_GAP = 0.4

AGE_BAND_DAYS = 365.25


def salt_verdict(salt, anchor):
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
    if anchor is None or released is None:
        return ""
    diff = (anchor - released).days
    if abs(diff) < AGE_BAND_DAYS:
        return ""
    return "older" if diff > 0 else "newer"
