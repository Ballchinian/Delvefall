from flask import Blueprint, request

import mirror
from logic.concepts import LINE_TAGS
from logic.currency import CURRENCY_SIGNS
from logic.deck_standing import DECK_MIN_FOR_RANK
from logic.swaps import SWAP_AXES, SWAP_DEFAULT

bp = Blueprint("every_page", __name__)

#ko-fi hosts the payment side entirely, so no money, card details or account ever
#touch this server. not an env var: a public url that never changes
KOFI_URL = "https://ko-fi.com/ballchinian"

#a real number is the persuasion: "support us" asks to be trusted, "£10 a month"
#can be checked against the bill
RUNNING_COST = "about £10 a month"


@bp.app_context_processor
def feature_flags():
    #deck_min rides along because the paste box and the reading both quote the
    #floor, and the hub renders from two places with different arguments: passed
    #by hand, one of them eventually says a stale number
    #the axes ride along for the same reason: every deckways row pointing at
    #/deck/swap draws the picker, and a caller passing them by hand can forget
    return {"line_tags_on": LINE_TAGS, "kofi_url": KOFI_URL, "running_cost": RUNNING_COST,
            "deck_min": DECK_MIN_FOR_RANK, "swap_axes": SWAP_AXES,
            "swap_default": SWAP_DEFAULT}


@bp.before_app_request
def refresh_calibration():
    #two ways a worker ends up serving maps that are not the database's: it booted
    #while the database was unreachable and pinned the SEEDS, or a model swap wrote
    #new maps and nothing redeployed web. mirror owns both decisions, one flag and
    #one timer. the readers look the maps up on the module at call time, so a late
    #load reaches the imported names too
    mirror.refresh_calibration()


@bp.after_app_request
def remember_currency(resp):
    #a COOKIE rather than localStorage, and it has to be: every price here is
    #rendered by the SERVER, and the pound figure is derived per card from
    #whichever of the two prices that card carries, so it is not the dollar total
    #times a rate and cannot be recomputed in the browser. localStorage never
    #reaches the server, so the board would paint in dollars and correct itself.
    #the one preference the server needs to know, hence the one in a cookie
    cur = request.args.get("cur")
    if cur in CURRENCY_SIGNS:
        resp.set_cookie("cur", cur, max_age=60 * 60 * 24 * 365, samesite="Lax")
    return resp
