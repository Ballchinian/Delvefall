from flask import Blueprint, redirect, render_template, request

from logic.cards import find_card
from logic.uniqueness import home_unique

bp = Blueprint("pages", __name__)


@bp.route("/")
def home():
    #old launch links look like /?q=...
    if request.args.get("q"):
        return redirect("/search?" + request.query_string.decode(), code=301)
    return render_template("home.html", unique=home_unique())


@bp.route("/guide")
def guide():
    #a card with two faces, so the page can point at the transform button
    demo = find_card("Delver of Secrets")
    return render_template("guide.html", demo=demo)


@bp.route("/privacy")
def privacy():
    return render_template("privacy.html")


@bp.route("/support")
def support():
    return render_template("support.html")


#only for abort() and unknown addresses: /search answers its own misses
@bp.app_errorhandler(404)
def page_missing(e):
    return render_template("error.html", heading="That page isn't here",
                           message="The link may be wrong, or the page may have moved."), 404


@bp.app_errorhandler(500)
def page_broke(e):
    #safe with the database down, because base.html asks it nothing
    return render_template("error.html", heading="Something went wrong",
                           message="That one is our fault. Try it again in a moment."), 500
