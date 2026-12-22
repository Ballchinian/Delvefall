import re
import os
import mimetypes
import hashlib

from flask import Blueprint, abort, current_app, redirect, request, send_from_directory, url_for
from markupsafe import escape, Markup
from werkzeug.security import safe_join
import rcssmin
import rjsmin

bp = Blueprint("assets", __name__)

_static_hash = {}


@bp.app_template_global()
def static_url(filename):
    #memoised against the file's MTIME AND SIZE, never its name alone: on the
    #name, an edited file keeps the hash it had at startup and the page goes on
    #emitting ?v=<old> behind a year-long cache, so the fix reaches nobody. it
    #only bites in development, where it is hardest to notice
    path = os.path.join(current_app.static_folder, filename)
    try:
        st = os.stat(path)
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    hit = _static_hash.get(filename)
    if hit is None or hit[0] != stamp:
        with open(path, "rb") as f:
            v = hashlib.md5(f.read()).hexdigest()[:8]
        _static_hash[filename] = (stamp, v)
    return url_for("static", filename=filename) + "?v=" + _static_hash[filename][1]


#the wire copy of every stylesheet and script. the source files keep every
#comment: site.css is 25kb gzipped, over half of that is comment prose, and
#it loads on every page.
#
#rcssmin and rjsmin remove comments and whitespace and NOTHING else. no
#renaming, no reordering, no restructuring, which is what makes them safe over
#the es modules in static/js and leaves a stack trace naming the right function
_MINIFY = {".css": rcssmin.cssmin, ".js": rjsmin.jsmin}

_minified = {}


def serve_static(filename):
    #replaces flask's own static view, so url_for("static") and static_url above
    #carry on unchanged. anything that is not css or js (the 150 symbol svgs, the
    #logos, the woff2s) goes straight back to flask's sender
    make = _MINIFY.get(os.path.splitext(filename)[1])
    if make is None:
        return send_from_directory(current_app.static_folder, filename)
    #NOT os.path.join the way static_url does it: that one is handed names the
    #templates spell out, this one is handed whatever the url said
    path = safe_join(current_app.static_folder, filename)
    if path is None:
        abort(404)
    try:
        st = os.stat(path)
    except OSError:
        abort(404)
    #memoised on mtime AND size, the same stamp and for the same reason as
    #static_url: on the name alone an edited file serves its old bytes forever
    stamp = (st.st_mtime_ns, st.st_size)
    hit = _minified.get(filename)
    if hit is None or hit[0] != stamp:
        with open(path, encoding="utf-8") as f:
            src = f.read()
        try:
            body = make(src).encode()
        except Exception:
            #a minifier that chokes on a file serves it whole rather than 500ing
            #the page that asked for it
            body = src.encode()
        hit = _minified[filename] = (stamp, body)
    resp = current_app.response_class(hit[1], mimetype=mimetypes.guess_type(filename)[0])
    #the same year every other static file gets, safe for the same reason: the
    #url carries static_url's content hash
    resp.cache_control.public = True
    resp.cache_control.max_age = current_app.config["SEND_FILE_MAX_AGE_DEFAULT"]
    #of the MINIFIED bytes, which are what a browser is holding
    resp.set_etag(hashlib.md5(hit[1]).hexdigest())
    resp.last_modified = st.st_mtime
    return resp.make_conditional(request)


#unfurls on other sites hold the share picture's address, and google the logo's
@bp.route("/static/<any(DelvefallShare, DelvefallLogo):name>.png")
def moved_image(name):
    return redirect(static_url("images/" + name + ".png"), code=301)


#no "{" inside a token: [^}]+ is quadratic on a run of open braces, 40,000 took
#7s, and /custom draws whatever was posted. no printed card has one
_MANA_TOKEN = re.compile(r"\{([^{}]+)\}")


#the mana cost as scryfall's symbol svgs: {2}{W/U} becomes two imgs, named
#the way the files in static/symbols are named (WU.svg). tokens with no file
#and the text between tokens ({W} // {U} on split cards) stay as text
@bp.app_template_filter()
def mana(cost):
    if not cost:
        return ""
    out = []
    last = 0
    for m in _MANA_TOKEN.finditer(cost):
        out.append(escape(cost[last:m.start()]))
        try:
            url = static_url("symbols/" + m.group(1).replace("/", "") + ".svg")
        except OSError:
            out.append(escape(m.group(0)))
        else:
            out.append(Markup('<img src="%s" alt="%s" width="16" height="16">') % (url, m.group(0)))
        last = m.end()
    out.append(escape(cost[last:]))
    return Markup("").join(out)


#the same symbols for the javascript side: rules text that arrives as json
#(the /more results, the unique dealer) is rendered by manaFill in card-frames.js,
#and this token -> cache-busted url map is what it renders from
_mana_urls = {"stamp": None, "map": {}}


@bp.app_template_global()
def mana_urls():
    #memoised against the FOLDER for the same reason static_url stats its file:
    #built once, the map pins every symbol to the hash it had then.
    #scandir hands back sizes and mtimes with the names, so the check is one
    #directory walk rather than a stat per file
    folder = os.path.join(current_app.static_folder, "symbols")
    with os.scandir(folder) as entries:
        stamp = tuple(sorted((e.name, e.stat().st_mtime_ns, e.stat().st_size)
                             for e in entries if e.name.endswith(".svg")))
    if _mana_urls["stamp"] != stamp:
        _mana_urls["map"] = {name[:-4]: static_url("symbols/" + name)
                             for name, _, _ in stamp}
        _mana_urls["stamp"] = stamp
    return _mana_urls["map"]


@bp.app_template_filter()
def cost_colour(cost):
    #a split card's cost holds both halves, and the front one decides
    front = (cost or "").split(" // ")[0]
    colours = {c for symbol in _MANA_TOKEN.findall(front) for c in symbol if c in "WUBRG"}
    if not colours:
        return "c"
    return colours.pop().lower() if len(colours) == 1 else "m"


@bp.record_once
def replace_flasks_static_view(state):
    state.app.view_functions["static"] = serve_static
