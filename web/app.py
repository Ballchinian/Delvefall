#the actual website. the embeddings live in the database and pgvector does the
#similarity math right where the data is, so this process stays tiny, holds no
#matrix in memory and never touches torch

import os
import mimetypes

from flask import Flask, redirect, request
from flask_compress import Compress
from werkzeug.middleware.proxy_fix import ProxyFix

import visitors
#creates any missing table as it loads
from logic import boot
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

#python reads its mime table from the HOST: linux says text/javascript, a
#windows box reads the registry and plenty answer text/plain. <script
#type="module"> is strictly mime checked per spec, so a browser hard refuses
#text/plain and renders nothing. broken on a windows dev box, fine on railway
mimetypes.add_type("text/javascript", ".js")

app = Flask(__name__)

#railway terminates tls one proxy in front, so without this flask believes every
#request was plain http on an internal hostname. the canonical and og:url tags
#embed request.url_root, and those must say https on the real domain
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

#unset means no redirect, so this ships safely before dns is ready. only GET/HEAD
#move, and railway's healthcheck host is left alone or the deploy fails its check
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


#the browser rewrites http to https ITSELF for six months after a visit, so the
#one request the redirect above cannot cover, the plain http one a typed address
#sends before anything has answered it, stops leaving the machine.
#
#NO includeSubDomains. www is a separate hostname as far as hsts is concerned and
#gets its own header off the 301 above, this running on that response too, so the
#flag would only cover subdomains that do not exist. it is also a promise a
#browser keeps until it expires and cannot be withdrawn by dropping the header,
#so a later staging.delvefall.com on plain http would be unreachable with no way
#to click through.
#no preload either: that ships the domain inside chrome's binary and unships over
#months.
#
#is_secure reads x-forwarded-proto through the ProxyFix above. the header is
#specified to be IGNORED when it arrives over plain http, so the guard only keeps
#it off responses where it would mean nothing
@app.after_request
def hsts(resp):
    if request.is_secure:
        resp.headers["Strict-Transport-Security"] = "max-age=15552000"
    return resp


#gzip for every text response (html, json, css, js). the search page and the
#/more payloads are prose-heavy and shrink several times over
Compress(app)

#a year is safe only because static_url below stamps a content hash onto every
#url the templates emit
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 60 * 60 * 24 * 365

#checked by werkzeug BEFORE it reads the stream. DECK_MAX_CHARS looks like it
#does this and does not: it trims after request.form has parsed the whole body
#into memory, so the paste box is capped and the process is not.
#1mb because /unique/cards posts a seen list of up to 4000 uuids (~170kb) and the
#paste box takes 60000 chars. a 5mb paste gets a 413 without being read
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
app.register_blueprint(admin_bp)


if __name__ == "__main__":
    app.run(debug=True)
