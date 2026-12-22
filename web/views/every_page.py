from datetime import datetime, timezone

from flask import Blueprint, request

from logic import calibration
from logic.concepts import LINE_TAGS
from logic.currency import CURRENCY_SIGNS
from logic.deck_standing import DECK_MIN_FOR_RANK
from logic.swaps import SWAP_AXES, SWAP_DEFAULT

bp = Blueprint("every_page", __name__)

KOFI_URL = "https://ko-fi.com/ballchinian"

RUNNING_COST = "about £10 a month"


@bp.app_context_processor
def feature_flags():
    return {"line_tags_on": LINE_TAGS, "kofi_url": KOFI_URL, "running_cost": RUNNING_COST,
            "deck_min": DECK_MIN_FOR_RANK, "swap_axes": SWAP_AXES,
            "swap_default": SWAP_DEFAULT}


@bp.app_template_filter()
def utc_time(when):
    #scryfall's own date is stored as text
    if isinstance(when, str):
        try:
            when = datetime.fromisoformat(when)
        except ValueError:
            return when
    return when.astimezone(timezone.utc).strftime("%d %b %Y, %H:%M UTC").lstrip("0")


@bp.before_app_request
def refresh_calibration():
    #also catches a new model's maps, which arrive without a deploy
    calibration.refresh_calibration()


@bp.after_app_request
def remember_currency(resp):
    #a cookie, because the server renders the prices and pounds cannot be worked out in the browser
    cur = request.args.get("cur")
    if cur in CURRENCY_SIGNS:
        resp.set_cookie("cur", cur, max_age=60 * 60 * 24 * 365, samesite="Lax")
    return resp
