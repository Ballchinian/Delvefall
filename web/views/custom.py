import re
import string

from flask import Blueprint, render_template, request

import autotags
from common.cards import split_lines
from common.embedding import EMBED_COL
from common.percent import line_weight
from db import pool
from logic.cards import CARD_TYPES
from logic.filters import read_filters
from logic.similar import TIER_CUT, similar_from_lines
from logic.sorting import SORT_FIELDS, focus_class, read_sort, read_sort_parts
from logic.uniqueness import UNIQUE_NOISE

bp = Blueprint("custom", __name__)

#the most on a stored card is 19 lines, and the longest line is 510 characters
MAX_LINES = 20
MAX_CHARS = 600
MAX_NAME = 150


class Rejected(Exception):
    pass


def typed_lines(text):
    #split on "\n" only, as split_lines does: splitlines() also breaks on U+2028
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    return [line for line in text.split("\n") if line.strip()]


SYMBOL = re.compile(r"\{([^{}]+)\}")
UPPER = str.maketrans(string.ascii_lowercase, string.ascii_uppercase)


def fold_symbols(line):
    #clean_line keeps the case it is given, and stored lines only have "{T}"
    return SYMBOL.sub(lambda m: m.group(0).translate(UPPER), line)


def card_name(name):
    #a blank name is refused, because replacing "" puts "this card" between every character
    name = (name or "").strip()
    if len(name) > MAX_NAME:
        raise Rejected("A card name is at most %d characters." % MAX_NAME)
    parts = [part.strip() for part in name.split(" // ") if part.strip()]
    if any(not part.split(",")[0].strip() for part in parts):
        raise Rejected("A card name cannot start with a comma.")
    return " // ".join(parts)


def read_custom(text, name=""):
    #limits first: clean_line is quadratic on unclosed brackets, and 20,000 hold a worker for 2s
    name = card_name(name)
    raw = typed_lines(text)
    if not raw:
        raise Rejected("Type the rules text of your card, one ability per line.")
    longest = max(len(line) for line in raw)
    if longest > MAX_CHARS:
        raise Rejected("One line is %d characters. The longest line on a real card is 510, "
                       "and this page takes up to %d." % (longest, MAX_CHARS))
    if len(raw) > MAX_LINES:
        raise Rejected("That is %d lines. The wordiest card in Magic has 19, and this page "
                       "takes up to %d." % (len(raw), MAX_LINES))
    pairs = []
    for line in map(fold_symbols, raw):
        got = split_lines({"oracle_text": line, "name": name})
        pairs.append((line, got[0][0] if got else None))
    cleaned = [c for _, c in pairs if c]
    if not cleaned:
        raise Rejected("Nothing left to compare once reminder text and the card's own name "
                       "come out. Try a full sentence.")
    #"this card" can be longer than the name it replaces, and the service refuses past 600
    longest = max(len(c) for c in cleaned)
    if longest > MAX_CHARS:
        raise Rejected("With the card's name swapped for \"this card\", one line is %d "
                       "characters, and this page takes up to %d." % (longest, MAX_CHARS))
    return pairs


def ranked_lines(pairs, kept):
    readable = [(i, cleaned) for i, (_, cleaned) in enumerate(pairs) if cleaned]
    lines = [cleaned for _, cleaned in readable]
    rank_on = {n for n, (i, _) in enumerate(readable) if i in kept}
    return lines, rank_on


def custom_words(below, total):
    #never a rank, because a typed card is not one of the cards in Magic
    if not total:
        return "Its rules text is more original than 0.0% of Magic cards"
    return "Its rules text is more original than %.1f%% of Magic cards" % (1000 * below // total / 10)


def rules_standing(conn, uniqueness):
    #rules text only, so this differs from the card's place on /unique
    x = uniqueness if uniqueness >= UNIQUE_NOISE else 0.0
    row = conn.execute("""
        SELECT count(*) FILTER (WHERE b < %(x)s) AS below, count(*) AS total
        FROM (SELECT CASE WHEN c.uniqueness < %(noise)s THEN 0 ELSE c.uniqueness END AS b
              FROM cards c
              WHERE c.uniqueness IS NOT NULL AND c.legal_commander) t
    """, {"x": x, "noise": UNIQUE_NOISE}).fetchone()
    return row["below"], row["total"]


def line_neighbours(conn, vectors, exclude_id=None):
    #no filters, or a card's originality would depend on which colours are being browsed
    mine = "AND l.oracle_id <> %s " if exclude_id is not None else ""
    around = []
    for vec in vectors:
        params = ([vec] + ([exclude_id] if exclude_id is not None else [])
                  + [vec, autotags.SHARE_K])
        around.append(conn.execute("""
            SELECT l.id, 1 - (l.""" + EMBED_COL + """ <=> %s) AS sim
            FROM lines l
            WHERE NOT l.whole AND l.""" + EMBED_COL + """ IS NOT NULL """ + mine + """
            ORDER BY l.""" + EMBED_COL + """ <=> %s
            LIMIT %s
        """, params).fetchall())
    return around


def probe_stale(conn):
    #the probe only fits one model's vectors, and against another its chips still draw and mean nothing
    if EMBED_COL != "embedding":
        return "tag_probe is fitted to lines.embedding and the site reads " + EMBED_COL
    said = {r["key"]: r["value"] for r in conn.execute(
        "SELECT key, value FROM meta WHERE key IN "
        "('embed_model', 'embed_sha256', 'tag_probe_model', 'tag_probe_sha256')")}
    retrain = ("retrain it on these vectors (training/freeze_tagdata.py, then "
               "training/make_tagprobe.py) and load it with tools/load_tag_probe.py")
    weights, trained = said.get("embed_sha256"), said.get("tag_probe_sha256")
    if weights or trained:
        if not trained:
            return "tag_probe carries no weights stamp: " + retrain
        if not weights:
            return "meta has no embed_sha256, so no ingest has recorded which weights made the vectors"
        if trained != weights:
            return ("tag_probe was trained against weights " + trained[:12] + " and the vectors are " +
                    weights[:12] + ": " + retrain)
        return ""
    model, stamped = said.get("embed_model"), said.get("tag_probe_model")
    if not stamped:
        return "tag_probe carries no model stamp: " + retrain
    if not model:
        return "meta has no embed_model, so this database has never been through an ingest"
    if stamped != model:
        return "tag_probe was loaded against " + stamped + " and the vectors are " + model + ": " + retrain
    return ""


def probe_rows(conn, vectors):
    probe = []
    for vec in vectors:
        #<#> is the negative inner product. clamped because exp() overflows past 709
        rows = conn.execute("""
            SELECT tag, 1 / (1 + exp(-greatest(least((w <#> %s) * -1 + b, 30), -30))) AS p
            FROM tag_probe
            WHERE w IS NOT NULL
            ORDER BY p DESC
            LIMIT %s
        """, (vec, autotags.PROBE_KEEP)).fetchall()
        probe.append({r["tag"]: r["p"] for r in rows})
    return probe


def tag_chips(conn, vectors, around):
    #no probe, no chips: the neighbour votes alone cannot reach the bar
    if probe_stale(conn):
        return []
    probe = probe_rows(conn, vectors)
    if not any(probe):
        return []

    ids = [r["id"] for rows in around for r in rows]
    carried = {}
    for r in conn.execute("SELECT line_id, tag FROM line_tags WHERE line_id = ANY(%s)", (ids,)):
        carried.setdefault(r["line_id"], []).append(r["tag"])
    share = [[(r["sim"], carried.get(r["id"], ())) for r in rows] for rows in around]

    scores = autotags.blend(autotags.probe_scores(probe), autotags.share_scores(share))
    banned, said = set(), {}
    for r in conn.execute("""
        SELECT p.tag, p.banned, COALESCE(t.description, '') AS description
        FROM tag_probe p LEFT JOIN tags t ON t.tag = p.tag
        WHERE p.tag = ANY(%s)
    """, (list(scores),)):
        if r["banned"]:
            banned.add(r["tag"])
        said[r["tag"]] = r["description"]
    kept = autotags.chips(scores, banned=banned)
    return [{"tag": t, "description": said.get(t, ""), "score": kept[t]} for t in kept]


def custom_score(lines, filters, sort, offset=0, band=None, currency="usd", exclude_id=None,
                 want_card=True, rank_on=None):
    #exclude_id is for tools/check_custom.py, which scores printed cards against themselves
    import model_client

    vectors = model_client.embed(lines)

    with pool.connection() as conn:
        counts = {}
        for r in conn.execute("SELECT line_text, count FROM line_stats WHERE line_text = ANY(%s)",
                              (list(lines),)):
            counts[r["line_text"]] = r["count"]

        uniqueness = words = below = total = chips = None
        if want_card:
            around = line_neighbours(conn, vectors, exclude_id)
            nearest = [rows[0]["sim"] if rows else 0.0 for rows in around]

            #over every typed line, because this is about the card and not the list
            uniqueness = 1 - min(nearest) if nearest else 0.0
            below, total = rules_standing(conn, uniqueness)
            words = custom_words(below, total)
            #over every typed line, because the precision was only measured on whole cards
            chips = tag_chips(conn, vectors, around)

    qlines = [{"line_text": text, "embedding": vec, "count": counts.get(text, 1)}
              for n, (text, vec) in enumerate(zip(lines, vectors))
              if rank_on is None or n in rank_on]
    #no tags in the ranking: they are guessed from the same vectors, so they would repeat the same mistake
    results, has_more, next_band = similar_from_lines(
        qlines, ((), (), None), exclude_id, filters, TIER_CUT, sort,
        offset=offset, band=band, currency=currency)
    return {"counts": counts,
            "results": results, "has_more": has_more, "next_band": next_band,
            "uniqueness": uniqueness, "words": words,
            "below": below, "total": total, "chips": chips,
            "weights": [line_weight(counts.get(t, 1)) for t in lines]}


def controls_from_form():
    #the readers use request.args, and this text must never be in a url, where access logs would keep it
    request.args = request.form


def read_picked_lines(how_many):
    #isascii first: "²".isdigit() is True and int("²") raises
    picked = set()
    for part in request.form.getlist("lines"):
        part = part.strip()
        if part.isascii() and part.isdigit():
            picked.add(int(part))
    return picked & set(range(how_many))


def read_kept(how_many):
    return read_picked_lines(how_many) or set(range(how_many))


def form_page(text, name, pairs=(), **extra):
    picked = extra.pop("picked", None) or set()
    counts = extra.pop("counts", None)
    typed = [{"idx": i, "text": line, "cleaned": cleaned,
              "picked": i in picked,
              #None is not the same as printed on one card
              "count": counts.get(cleaned) if cleaned and counts is not None else None}
             for i, (line, cleaned) in enumerate(pairs)]

    return render_template("custom.html", text=text, name=name, types=CARD_TYPES,
                           preview=[fold_symbols(line) for line in typed_lines(text)[:MAX_LINES]],
                           max_name=MAX_NAME,
                           max_lines=MAX_LINES,
                           typed=typed, counted=counts is not None,
                           noindex=request.method == "POST", **extra)


@bp.route("/custom")
def custom():
    return form_page("", "")


@bp.route("/custom", methods=["POST"])
def custom_post():
    import model_client

    controls_from_form()
    name = request.form.get("name", "")
    text = request.form.get("text", "")
    filters = read_filters()
    sort_field, sort_dir = read_sort_parts()
    controls = {"cur": filters["cur"], "sort_fields": SORT_FIELDS, "sort_field": sort_field,
                "sort_dir": sort_dir, "focus": focus_class(sort_field)}
    try:
        pairs = read_custom(text, name)
    except Rejected as e:
        return form_page(text, name, message=str(e), **controls)

    picked = read_picked_lines(len(pairs))
    lines, rank_on = ranked_lines(pairs, picked or set(range(len(pairs))))
    if not rank_on:
        return form_page(text, name, pairs, picked=picked,
                         message="Pick a line the matcher can read.", **controls)

    try:
        scored = custom_score(lines, filters, read_sort(), currency=filters["cur"], rank_on=rank_on)
    except model_client.EmbedderDown:
        #EmbedderRefused is not caught, because it means the two sets of limits have drifted apart
        return form_page(text, name, pairs, picked=picked,
                         message="The matcher didn't wake up in time. Try again in a minute.",
                         **controls), 503

    return form_page(text, name, pairs, answered=True, words=scored["words"],
                     chips=scored["chips"], picked=picked, counts=scored["counts"],
                     results=scored["results"], has_more=scored["has_more"],
                     next_band=scored["next_band"], errors=filters["errors"], **controls)


@bp.route("/custom/more", methods=["POST"])
def custom_more():
    import model_client

    controls_from_form()
    text = request.form.get("text", "")
    name = request.form.get("name", "")
    try:
        pairs = read_custom(text, name)
    except Rejected:
        return {"results": [], "has_more": False, "next_band": None}
    #page two must rank on the same lines as page one
    lines, rank_on = ranked_lines(pairs, read_kept(len(pairs)))
    if not rank_on:
        return {"results": [], "has_more": False, "next_band": None}
    try:
        offset = max(0, int(request.form.get("offset", 0)))
    except ValueError:
        offset = 0
    try:
        band = int(request.form["band"])
    except (KeyError, ValueError):
        band = None
    filters = read_filters()
    try:
        scored = custom_score(lines, filters, read_sort(), offset=offset, band=band,
                              currency=filters["cur"], want_card=False, rank_on=rank_on)
    except model_client.EmbedderDown:
        return {"results": [], "has_more": False, "next_band": None}, 503
    return {"results": scored["results"], "has_more": scored["has_more"],
            "next_band": scored["next_band"]}


@bp.route("/custom/wake", methods=["POST"])
def custom_wake():
    #the request itself starts a sleeping service, so it loads while somebody types
    import model_client

    model_client.wake()
    return "", 204
