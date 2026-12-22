import os
import hmac
import time
from datetime import timedelta

from flask import Blueprint, abort, redirect, render_template, request, session, url_for

from visitors import client_ip

bp = Blueprint("admin_sign_in", __name__)

ADMIN_KEY = os.environ.get("ADMIN_KEY", "")

WRONG_ALLOWED = 5
WRONG_WINDOW = 15 * 60.0

#address: [when the first wrong try came, how many since]. each worker keeps its own, in memory only
_wrong = {}


def signing_key(password):
    #from the password, so changing it signs out every browser
    return hmac.new(b"delvefall admin session", password.encode("utf-8"), "sha256").hexdigest()


def set_up(app):
    app.secret_key = signing_key(ADMIN_KEY)
    #lax, or another site could send the admin forms
    app.config.update(SESSION_COOKIE_PATH="/admin", SESSION_COOKIE_SECURE=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_HTTPONLY=True, PERMANENT_SESSION_LIFETIME=timedelta(days=30))
    app.after_request(never_store)


def hide_without_a_password():
    if ADMIN_KEY == "":
        abort(404)


def require_sign_in():
    hide_without_a_password()
    if not session.get("admin"):
        return redirect(url_for("admin_sign_in.sign_in"))


#by path, because a wrong method or address reaches no blueprint
def never_store(resp):
    if request.path == "/admin" or request.path.startswith("/admin/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


bp.before_request(hide_without_a_password)


def seconds_locked(address):
    now = time.monotonic()
    for old in [a for a, (first, _) in _wrong.items() if now - first >= WRONG_WINDOW]:
        _wrong.pop(old, None)
    first, count = _wrong.get(address, (now, 0))
    return first + WRONG_WINDOW - now if count >= WRONG_ALLOWED else 0


def note_wrong(address):
    first, count = _wrong.get(address, (time.monotonic(), 0))
    _wrong[address] = (first, count + 1)


def form(problem="", status=200):
    return render_template("admin_sign_in.html", problem=problem), status


@bp.route("/admin/sign-in")
def sign_in():
    if session.get("admin"):
        return redirect(url_for("admin.admin"))
    return form()


@bp.route("/admin/sign-in", methods=["POST"])
def check_password():
    address = client_ip()
    locked = seconds_locked(address)
    if locked:
        text, status = form("Too many wrong passwords. Try again in 15 minutes.", 429)
        return text, status, {"Retry-After": str(int(locked) + 1)}
    given = request.form.get("password", "")
    if not hmac.compare_digest(given.encode("utf-8", "replace"), ADMIN_KEY.encode("utf-8")):
        note_wrong(address)
        return form("That password is not right.", 401)
    _wrong.pop(address, None)
    session["admin"] = True
    session.permanent = True
    return redirect(url_for("admin.admin"))


@bp.route("/admin/sign-out", methods=["POST"])
def sign_out():
    session.clear()
    return redirect(url_for("admin_sign_in.sign_in"))
