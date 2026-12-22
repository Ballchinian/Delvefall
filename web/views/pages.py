from flask import Blueprint, redirect, render_template, request

from logic.cards import find_card
from logic.uniqueness import home_unique

bp = Blueprint("pages", __name__)


@bp.route("/")
def home():
    #the landing page. search moved to /search when this page arrived, but
    #the launch thread links look like /?q=..., so anything with a query
    #gets forwarded there with its whole query string intact
    if request.args.get("q"):
        return redirect("/search?" + request.query_string.decode(), code=301)
    return render_template("home.html", unique=home_unique())


@bp.route("/guide")
def guide():
    #the how-it-works page. the demo card is fetched live so its picture
    #stays current, and the page just skips the demo if it ever vanishes.
    #a transform card on purpose, so the legend can point at the transform
    #button the card-frame overlay puts on two-faced cards
    demo = find_card("Delver of Secrets")
    return render_template("guide.html", demo=demo)


@bp.route("/privacy")
def privacy():
    #plain-english, and short because there is genuinely little to say: the
    #site keeps almost nothing. linked from the footer
    return render_template("privacy.html")


@bp.route("/support")
def support():
    #the tip jar, and deliberately a page rather than a widget. ko-fi ships a
    #floating button and an iframe panel, and both are the third party script
    #and the sticky bar this site decided against when it decided against ads,
    #so the only thing that crosses over is an href
    return render_template("support.html")


#---- error pages ----
#these catch abort() and unmatched paths. a view returning its own (page, 404)
#does NOT come through here, which is how /search keeps its own miss page


@bp.app_errorhandler(404)
def page_missing(e):
    return render_template("error.html", heading="That page isn't here",
                           message="The link may be wrong, or the page may have moved."), 404


@bp.app_errorhandler(500)
def page_broke(e):
    #safe while the database is the thing that broke: base.html queries nothing
    return render_template("error.html", heading="Something went wrong",
                           message="That one is our fault. Try it again in a moment."), 500
