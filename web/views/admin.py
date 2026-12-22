import os
import time
import json
from datetime import datetime, timezone

from flask import Blueprint, abort, redirect, render_template, request

from common.embedding import EMBED_TYPE
from db import pool
from logic.update_runs import read_updates
from visitors import SPLIT_COUNTS, _utc_day, usage_row
import model_client

bp = Blueprint("admin", __name__)

ADMIN_KEY = os.environ.get("ADMIN_KEY", "")


#a check wakes the model service, and this page reloads after every review
PARITY_EVERY = 900.0

_parity = {"model": None, "at": 0.0}


def parity_due(asked):
    return asked or _parity["model"] is None or time.monotonic() - _parity["at"] >= PARITY_EVERY


def admin_allowed():
    #404 and not 403, so the page does not admit it exists
    return ADMIN_KEY != "" and request.args.get("key", "") == ADMIN_KEY


def read_snapshot(r):
    try:
        return json.loads(r["filters"] or "{}")
    except ValueError:
        return {}


def report_day(r):
    return r["created_at"].strftime("%Y-%m-%d")


def quote_lines(lines):
    if not lines:
        return "`(card no longer in the database)`"
    return " + ".join("`" + t + "`" for t in lines)


def anchor_lines(r, line_texts):
    if r["picked_lines"]:
        return r["picked_lines"].split("\n")
    return line_texts.get(r["anchor_id"], [])


#exam_attribution.py's LABELS are keyed by line index
def deckline_markdown(r, line_texts, n):
    return "    " + repr(r["reason"] or "") + "  # " + r["anchor_name"] + "  (" + report_day(r) + ")\n"


def tag_markdown(r, line_texts, n):
    stored = line_texts.get(r["anchor_id"], [])
    picked = anchor_lines(r, line_texts)
    idx = str(stored.index(picked[0])) if picked and picked[0] in stored else "?"
    verb = "should NOT be on" if read_snapshot(r).get("tag_was") == "kept" else "SHOULD be on"
    out = "    #" + r["anchor_name"] + " line " + idx + ": " + r["tag"] + " " + verb + " it"
    out += "  (user report " + report_day(r) + ")\n"
    if r["reason"]:
        out += "    #  they said: " + r["reason"] + "\n"
    return out + '    "' + r["anchor_name"] + '": {' + idx + ": {...}},  #" + r["tag"] + "\n"


def match_markdown(r, line_texts, n):
    #what is stored is the rules text percent, but the page showed a blend
    snap = read_snapshot(r)
    mode = ""
    if "concept_pct" in snap:
        mode = "; concept score " + str(snap["concept_pct"]) + "% (user saw the blend) - consider exam_concepts.md"
    if r["kind"] == "misplaced":
        role, name, oid = "NOT", r["got_name"], r["got_id"]
        note = "; the flagged card showed at " + str(r["got_pct"]) + "% mech" + mode + "; reason: " + r["reason"]
    else:
        role, name, oid = "Match", r["expected_name"], r["expected_id"]
        note = "; scored " + str(r["expected_pct"]) + "% mech against the cutoff" + mode
        if r["reason"]:
            note += "; reason: " + r["reason"]
    return (str(n) + ".\n"
            "    **Anchor:** " + r["anchor_name"] + " - " + quote_lines(anchor_lines(r, line_texts)) + "\n"
            "    **" + role + ":** " + (name or "?") + " - " + quote_lines(line_texts.get(oid, [])) + "\n"
            "    *user report " + report_day(r) + note + "*\n")


#the kind of report, the template's name for its block, and how one is written
EXPORTS = {
    "misplaced": ("triplet_md", match_markdown),
    "missing": ("pair_md", match_markdown),
    "tag": ("tag_md", tag_markdown),
    "deckline": ("deck_md", deckline_markdown),
}


def export_reports(rows, line_texts):
    out = {}
    for kind, (name, markdown) in EXPORTS.items():
        reports = [r for r in rows if r["status"] == "accepted" and r["kind"] == kind]
        out[name] = "\n".join(markdown(r, line_texts, n) for n, r in enumerate(reports, 1))
    return out


def reported_cards(conn, rows):
    ids = {r[role] for r in rows for role in ("anchor_id", "expected_id", "got_id") if r[role]}
    images = {}
    line_texts = {}
    if ids:
        for c in conn.execute("SELECT oracle_id, name, image FROM cards WHERE oracle_id = ANY(%s)", (list(ids),)):
            images[c["oracle_id"]] = c["image"]
        for l in conn.execute("SELECT oracle_id, line_text FROM lines WHERE oracle_id = ANY(%s) AND NOT whole", (list(ids),)):
            line_texts.setdefault(l["oracle_id"], []).append(l["line_text"])
    return images, line_texts


def read_usage(conn):
    today = _utc_day()
    live = conn.execute("SELECT " + SPLIT_COUNTS +
                        " FROM visit_seen WHERE day = %s AND html", (today,)).fetchone()
    #the column was added later, so a zero before this day means not measured
    split_from = conn.execute("SELECT min(day) AS d FROM visit_daily WHERE bots > 0").fetchone()["d"]
    #the first day with flags is only partly measured
    first_measured = conn.execute(
        "SELECT min(day) AS d FROM visit_daily WHERE acted_n IS NOT NULL").fetchone()["d"]
    days = conn.execute("""SELECT day, uniques, bots, suspect_n, acted_n, rendered_n
                           FROM visit_daily ORDER BY day DESC LIMIT 365""").fetchall()
    usage = [usage_row(today, live, True, first_measured is not None)]
    for u in days:
        usage.append(usage_row(u["day"], u, split_from is not None and u["day"] >= split_from,
                               u["acted_n"] is not None and u["day"] > first_measured))
    return usage


def report_view(r, images):
    def card_bit(role, prefix, pct):
        return {"role": role, "name": r[prefix + "_name"], "image": images.get(r[prefix + "_id"], ""), "pct": pct}

    cards = [card_bit("anchor (searched)", "anchor", None)]
    if r["expected_id"]:
        cards.append(card_bit("should appear", "expected", r["expected_pct"]))
    if r["got_id"]:
        cards.append(card_bit("shouldn't be here", "got", r["got_pct"]))
    snap = read_snapshot(r)
    return {
        "id": r["id"], "kind": r["kind"], "cards": cards, "reason": r["reason"],
        "created": r["created_at"].strftime("%Y-%m-%d %H:%M"),
        "picked": r["picked_lines"].replace("\n", "  |  "),
        "filters": r["filters"], "model": r["embed_model"],
        #only for a 64 character token: the start of anything shorter could be most of an address
        "ip": (r["ip"] or "")[:12] if len(r["ip"] or "") == 64 else "",
        "tag": r["tag"], "tag_was": snap.get("tag_was", "") if r["kind"] == "tag" else "",
        "source": snap.get("from", ""),
    }


@bp.route("/admin")
def admin():
    if not admin_allowed():
        abort(404)
    with pool.connection() as conn:
        rows = conn.execute("""SELECT * FROM feedback WHERE status IN ('pending', 'accepted')
                               ORDER BY created_at DESC""").fetchall()
        images, line_texts = reported_cards(conn, rows)
        usage = read_usage(conn)
        updates = read_updates(conn, datetime.now(timezone.utc))
        embed_type = conn.execute("""SELECT format_type(atttypid, atttypmod) AS t FROM pg_attribute
                                     WHERE attrelid = 'lines'::regclass AND attname = 'embedding'
                                  """).fetchone()["t"]
        #the wake is outside this block: holding a connection through it is the 2026-09-22 outage
        checking = parity_due(request.args.get("parity") == "1")
        model_rows = model_client.parity_rows(conn) if checking else []

    if checking:
        _parity["model"] = model_client.parity(model_rows)
        _parity["at"] = time.monotonic()

    return render_template("admin.html", key=ADMIN_KEY,
                           pending=[report_view(r, images) for r in rows if r["status"] == "pending"],
                           accepted=[report_view(r, images) for r in rows if r["status"] == "accepted"],
                           updates=updates, usage=usage, embed_type=embed_type, declared_type=EMBED_TYPE,
                           model=_parity["model"],
                           model_age=round((time.monotonic() - _parity["at"]) / 60),
                           **export_reports(rows, line_texts))


@bp.route("/admin/act", methods=["POST"])
def admin_act():
    if not admin_allowed():
        abort(404)
    try:
        fid = int(request.form.get("id", ""))
    except ValueError:
        abort(400)
    action = request.form.get("action", "")
    if action not in ("accepted", "rejected", "archived", "pending"):
        abort(400)
    with pool.connection() as conn:
        conn.execute("UPDATE feedback SET status = %s WHERE id = %s", (action, fid))
    return redirect("/admin?key=" + ADMIN_KEY)
