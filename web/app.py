import os
import sys
import mimetypes

from flask import Flask, redirect, request
from flask_compress import Compress
from werkzeug.middleware.proxy_fix import ProxyFix

#common/ is beside web/, and starting the site puts only web/ on the path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import visitors
#creates any missing table as it loads
from logic import boot
from views import admin_sign_in
from views.admin import bp as admin_bp
from views.assets import bp as assets_bp
from views.crawlers import bp as crawlers_bp
from views.custom import bp as custom_bp
from views.deck import bp as deck_bp
from views.every_page import bp as every_page_bp
from views.feedback import bp as feedback_bp
from views.pages import bp as pages_bp
from views.precons import bp as precons_bp
from views.search import bp as search_bp
from views.swap import bp as swap_bp
from views.unique import bp as unique_bp

#windows can map .js to text/plain, and browsers refuse to run a module served as that
mimetypes.add_type("text/javascript", ".js")

app = Flask(__name__)

#railway ends https one proxy in front, and without this every canonical link says http
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

#railway's health check host must not be redirected, or the deploy fails
CANONICAL_HOST = os.environ.get("CANONICAL_HOST", "").strip().rstrip("/").lower()


@app.before_request
def force_canonical_host():
    if not CANONICAL_HOST or request.method not in ("GET", "HEAD"):
        return
    if request.host.lower() in (CANONICAL_HOST, "healthcheck.railway.app"):
        return
    url = "https://" + CANONICAL_HOST + request.path
    if request.query_string:
        url += "?" + request.query_string.decode()
    return redirect(url, code=301)


#no includeSubDomains or preload: a browser keeps either promise long after the header is gone
@app.after_request
def hsts(resp):
    if request.is_secure:
        resp.headers["Strict-Transport-Security"] = "max-age=15552000"
    return resp


Compress(app)

admin_sign_in.set_up(app)

#safe only because static_url puts a content hash in every address
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 60 * 60 * 24 * 365

#checked before the body is read, which DECK_MAX_CHARS is not. /unique/cards posts up to 170kb
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024

app.register_blueprint(assets_bp)
app.register_blueprint(every_page_bp)
#after force_canonical_host, so a request about to be redirected is not counted
visitors.register(app)
app.register_blueprint(crawlers_bp)
app.register_blueprint(custom_bp)
app.register_blueprint(search_bp)
app.register_blueprint(unique_bp)
app.register_blueprint(pages_bp)
app.register_blueprint(precons_bp)
app.register_blueprint(deck_bp)
app.register_blueprint(swap_bp)
app.register_blueprint(feedback_bp)
app.register_blueprint(admin_sign_in.bp)
app.register_blueprint(admin_bp)


if __name__ == "__main__":
    app.run(debug=True)
