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

#sent as one file. a later layer wins over an earlier one, whatever the selectors say
STYLE_LAYERS = {
    #both name their own layers. the second is a copy of https://unpkg.com/@ethannewiss/ui@1.3.0/dist/styles.css
    None: ("layers", "ethannewiss-ui"),
    "tokens": ("tokens",),
    "base": ("base",),
    "components": ("components",),
    "features": ("layouts", "header", "card-panel", "filters", "results", "guide", "reports", "precons",
                 "deck-hub", "deck-modes", "deck-read", "swap", "home", "unique", "admin"),
    "overrides": ("overrides",),
}
_LAYER_OF = {name + ".css": layer for layer, names in STYLE_LAYERS.items() for name in names}
_JOINED = {"css/site.css": ["css/" + name for name in _LAYER_OF]}


def source_paths(filename):
    #safe_join, because this name can come from the url
    paths = [safe_join(current_app.static_folder, part) for part in _JOINED.get(filename, [filename])]
    if None in paths:
        raise FileNotFoundError(filename)
    return paths


def file_stamp(paths):
    #by time and size, or an edited file keeps its old address and its old bytes
    return [(st.st_mtime_ns, st.st_size) for st in map(os.stat, paths)]


def read_joined(paths):
    parts = []
    for path in paths:
        with open(path, "rb") as f:
            part = f.read()
        layer = _LAYER_OF.get(os.path.basename(path))
        parts.append(b"@layer " + layer.encode() + b" {\n" + part + b"\n}" if layer else part)
    return b"\n".join(parts)


_static_hash = {}


@bp.app_template_global()
def static_url(filename):
    paths = source_paths(filename)
    stamp = file_stamp(paths)
    hit = _static_hash.get(filename)
    if hit is None or hit[0] != stamp:
        _static_hash[filename] = (stamp, hashlib.md5(read_joined(paths)).hexdigest()[:8])
    return url_for("static", filename=filename) + "?v=" + _static_hash[filename][1]


#these only remove comments and whitespace, which is what keeps them safe for modules
_MINIFY = {".css": rcssmin.cssmin, ".js": rjsmin.jsmin}

_minified = {}


def serve_static(filename):
    make = _MINIFY.get(os.path.splitext(filename)[1])
    if make is None:
        return send_from_directory(current_app.static_folder, filename)
    try:
        paths = source_paths(filename)
        stamp = file_stamp(paths)
    except OSError:
        abort(404)
    hit = _minified.get(filename)
    if hit is None or hit[0] != stamp:
        src = read_joined(paths).decode("utf-8").replace("\r\n", "\n")
        try:
            body = make(src).encode()
        except Exception:
            body = src.encode()
        hit = _minified[filename] = (stamp, body)
    resp = current_app.response_class(hit[1], mimetype=mimetypes.guess_type(filename)[0])
    resp.cache_control.public = True
    resp.cache_control.max_age = current_app.config["SEND_FILE_MAX_AGE_DEFAULT"]
    resp.set_etag(hashlib.md5(hit[1]).hexdigest())
    resp.last_modified = max(changed for changed, _ in stamp) / 1e9
    return resp.make_conditional(request)


#other sites' link previews still hold these addresses
@bp.route("/static/<any(DelvefallShare, DelvefallLogo):name>.png")
def moved_image(name):
    return redirect(static_url("images/" + name + ".png"), code=301)


#"{" is excluded because [^}]+ is quadratic on a run of them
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
def panel_colour(card):
    front = (card["mana_cost"] or "").split(" // ")[0]
    symbols = _MANA_TOKEN.findall(front)
    if symbols in ([], ["0"]):
        symbols = card.get("colors") or ""
    colours = {c for symbol in symbols for c in symbol if c in "WUBRG"}
    if not colours:
        return "c"
    return colours.pop().lower() if len(colours) == 1 else "m"


@bp.record_once
def replace_flasks_static_view(state):
    state.app.view_functions["static"] = serve_static
