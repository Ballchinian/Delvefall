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
    #by time and size, or an edited file keeps its old address behind a year of caching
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


#these only remove comments and whitespace, which is what keeps them safe for modules
_MINIFY = {".css": rcssmin.cssmin, ".js": rjsmin.jsmin}

_minified = {}


def serve_static(filename):
    make = _MINIFY.get(os.path.splitext(filename)[1])
    if make is None:
        return send_from_directory(current_app.static_folder, filename)
    #safe_join, because this name comes from the url
    path = safe_join(current_app.static_folder, filename)
    if path is None:
        abort(404)
    try:
        st = os.stat(path)
    except OSError:
        abort(404)
    #by time and size, or an edited file serves its old bytes
    stamp = (st.st_mtime_ns, st.st_size)
    hit = _minified.get(filename)
    if hit is None or hit[0] != stamp:
        with open(path, encoding="utf-8") as f:
            src = f.read()
        try:
            body = make(src).encode()
        except Exception:
            body = src.encode()
        hit = _minified[filename] = (stamp, body)
    resp = current_app.response_class(hit[1], mimetype=mimetypes.guess_type(filename)[0])
    resp.cache_control.public = True
    resp.cache_control.max_age = current_app.config["SEND_FILE_MAX_AGE_DEFAULT"]
    resp.set_etag(hashlib.md5(hit[1]).hexdigest())
    resp.last_modified = st.st_mtime
    return resp.make_conditional(request)


#other sites' link previews still hold these addresses
@bp.route("/static/<any(DelvefallShare, DelvefallLogo):name>.png")
def moved_image(name):
    return redirect(static_url("images/" + name + ".png"), code=301)


#"{" is excluded because [^}]+ is quadratic on a run of them, and /custom draws whatever is posted
_MANA_TOKEN = re.compile(r"\{([^{}]+)\}")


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


#rules text that arrives as json is drawn by manaFill in card-frames.js, from this map
_mana_urls = {"stamp": None, "map": {}}


@bp.app_template_global()
def mana_urls():
    #by the folder's times and sizes, or the map keeps each symbol's old address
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
    front = (cost or "").split(" // ")[0]
    colours = {c for symbol in _MANA_TOKEN.findall(front) for c in symbol if c in "WUBRG"}
    if not colours:
        return "c"
    return colours.pop().lower() if len(colours) == 1 else "m"


@bp.record_once
def replace_flasks_static_view(state):
    state.app.view_functions["static"] = serve_static
