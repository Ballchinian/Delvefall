import os
import time
import json

from flask import Blueprint, abort, redirect, render_template, request

from db import pool
from mirror import EMBED_TYPE
from visitors import SPLIT_COUNTS, _utc_day, usage_row
import model_client

bp = Blueprint("admin", __name__)

#the review page at /admin only exists when this is set in the environment
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")

#---- the review side of the feedback loop ----

#parity wakes the model service and reads lines ORDER BY random(), a scan, and
#/admin reloads after every accept and reject. one answer serves a worker for
#this long, and ?parity=1 asks again
PARITY_EVERY = 900.0

_parity = {"model": None, "at": 0.0}


def parity_due(asked):
    return asked or _parity["model"] is None or time.monotonic() - _parity["at"] >= PARITY_EVERY


def admin_allowed():
    #no ADMIN_KEY in the environment means no admin pages anywhere, and a
    #wrong key 404s instead of 403 so the page doesn't admit it exists
    return ADMIN_KEY != "" and request.args.get("key", "") == ADMIN_KEY


def report_markdown(r, line_texts, n):
    #one accepted report in the shape exam_pairs.md uses, ready to paste. missing
    #becomes a should-match entry, misplaced a should-NOT one; promotion into
    #bakeoff_lines.md happens by hand. the anchor quotes only the PICKED lines when
    #the report came from a line-picked search
    def q(lines):
        if not lines:
            return "`(card no longer in the database)`"
        return " + ".join("`" + t + "`" for t in lines)

    if r["picked_lines"]:
        anchor_lines = r["picked_lines"].split("\n")
    else:
        anchor_lines = line_texts.get(r["anchor_id"], [])
    day = r["created_at"].strftime("%Y-%m-%d")

    #the stored pcts are always MECHANICAL, and the page badged a blend, so the
    #concept half is what makes the two numbers add up. a report judged on it is
    #often an exam_concepts.md entry rather than an exam_pairs.md one.
    #
    #absent on the oldest rows, and on any card whose anchor had no vector: the
    #ranking dropped to rules text there, so the mech percent IS what was badged
    mode = ""
    try:
        snap = json.loads(r["filters"] or "{}")
    except ValueError:
        snap = {}
    if "concept_pct" in snap:
        mode = "; concept score " + str(snap["concept_pct"]) + "% (user saw the blend) - consider exam_concepts.md"

    #a tag report is not an exam_pairs.md entry at all. it belongs in the LABELS dict
    #in training/exam_attribution.py, keyed by card name and LINE INDEX, so it
    #is emitted in that shape instead: the index the picked line actually has,
    #and which way the disagreement runs. the line index is what the eval reads,
    #and it is not stored on the report (the text is), so it is looked up here
    #a decklist line the parser could not match. it is not an eval entry at
    #all: nothing about the model went wrong, the line reader did, so it is
    #emitted as what it is, a list of shapes parse_decklist should have read
    if r["kind"] == "deckline":
        return "    " + repr(r["reason"] or "") + "  # " + r["anchor_name"] + "  (" + day + ")\n"

    if r["kind"] == "tag":
        idx = "?"
        for i, t in enumerate(line_texts.get(r["anchor_id"], [])):
            if anchor_lines and t == anchor_lines[0]:
                idx = str(i)
                break
        try:
            was = json.loads(r["filters"] or "{}").get("tag_was", "?")
        except ValueError:
            was = "?"
        verb = "should NOT be on" if was == "kept" else "SHOULD be on"
        out = "    #" + r["anchor_name"] + " line " + idx + ": " + r["tag"] + " " + verb + " it"
        out += "  (user report " + day + ")\n"
        if r["reason"]:
            out += "    #  they said: " + r["reason"] + "\n"
        out += '    "' + r["anchor_name"] + '": {' + idx + ": {...}},  #" + r["tag"] + "\n"
        return out

    out = str(n) + ".\n"
    out += "    **Anchor:** " + r["anchor_name"] + " - " + q(anchor_lines) + "\n"
    if r["kind"] == "misplaced":
        out += "    **NOT:** " + (r["got_name"] or "?") + " - " + q(line_texts.get(r["got_id"], [])) + "\n"
        out += "    *user report " + day + "; the flagged card showed at " + str(r["got_pct"]) + "% mech" + mode + "; reason: " + r["reason"] + "*\n"
    else:
        out += "    **Match:** " + (r["expected_name"] or "?") + " - " + q(line_texts.get(r["expected_id"], [])) + "\n"
        note = "user report " + day + "; scored " + str(r["expected_pct"]) + "% mech against the cutoff" + mode
        if r["reason"]:
            note += "; reason: " + r["reason"]
        out += "    *" + note + "*\n"
    return out


@bp.route("/admin")
def admin():
    if not admin_allowed():
        abort(404)
    with pool.connection() as conn:
        rows = conn.execute("""SELECT * FROM feedback WHERE status IN ('pending', 'accepted')
                               ORDER BY created_at DESC""").fetchall()
        #one round trip for every card picture and line text the page shows
        ids = set()
        for r in rows:
            ids.add(r["anchor_id"])
            if r["expected_id"]:
                ids.add(r["expected_id"])
            if r["got_id"]:
                ids.add(r["got_id"])
        info = {}
        line_texts = {}
        if ids:
            for c in conn.execute("SELECT oracle_id, name, image FROM cards WHERE oracle_id = ANY(%s)", (list(ids),)):
                info[c["oracle_id"]] = c
            for l in conn.execute("SELECT oracle_id, line_text FROM lines WHERE oracle_id = ANY(%s) AND NOT whole", (list(ids),)):
                line_texts.setdefault(l["oracle_id"], []).append(l["line_text"])

        #daily visitors, split the same way count_visit files them. today is
        #still accumulating in visit_seen, past days are the frozen counts, so
        #the two are read separately and stitched newest-first.
        #
        #both halves read SPLIT_COUNTS. spelling today's out here instead is what
        #once made the newest row the one row that counted bots as people
        today = _utc_day()
        live = conn.execute("SELECT " + SPLIT_COUNTS +
                            " FROM visit_seen WHERE day = %s AND html", (today,)).fetchone()
        #visit_daily.bots was added to a table that already had rows, and they
        #took the column default. a zero there means "not measured" and not "no
        #bots", so the days behind the split are marked rather than shown as
        #all-human, which reads as a collapse in traffic that never happened
        split_from = conn.execute("SELECT min(day) AS d FROM visit_daily WHERE bots > 0").fetchone()["d"]
        #the day the flags landed is half a day of rows written before they
        #existed, so it reads as a page of unproven visitors and is marked
        #instead. the ones after it are whole days
        first_measured = conn.execute(
            "SELECT min(day) AS d FROM visit_daily WHERE acted_n IS NOT NULL").fetchone()["d"]
        #a year. the table shows 14 and hides the rest behind its button, so the
        #cap is only how far back that button can walk
        rows_daily = conn.execute("""SELECT day, uniques, bots, suspect_n, acted_n, rendered_n
                                     FROM visit_daily ORDER BY day DESC LIMIT 365""").fetchall()

        #what lines.embedding actually is, against what schema.sql declares.
        #the halfvec conversion is ingest/rebuild_lines.py's job and runs by
        #hand, so this is the one place the answer is visible from a browser
        #aliased and read by name: this pool hands back dict rows, so a
        #positional index is a KeyError rather than a column
        embed_type = conn.execute("""SELECT format_type(atttypid, atttypmod) AS t FROM pg_attribute
                                     WHERE attrelid = 'lines'::regclass AND attname = 'embedding'
                                  """).fetchone()["t"]
        #the read half only. the wake is below, OUTSIDE this block: parity waits
        #up to EMBED_BUDGET (90s) on a sleeping service, and holding a pooled
        #connection that long leaves a transaction on lines for an ingest to
        #queue behind, which is how 09-22 went down
        checking = parity_due(request.args.get("parity") == "1")
        model_rows = model_client.parity_rows(conn) if checking else []

    #WAKES the model service, which is why it is on this page and nowhere else.
    #it is the standing guard against the ingest and the service drifting onto
    #different weights, and a wake costs nothing but seconds. the connection is
    #back in the pool by here: 4 wakes measured 09-23 took 7s to 13s each
    if checking:
        _parity["model"] = model_client.parity(model_rows)
        _parity["at"] = time.monotonic()
    model = _parity["model"]
    model_age = round((time.monotonic() - _parity["at"]) / 60)

    usage = [usage_row(today, live, True, first_measured is not None)]
    for u in rows_daily:
        usage.append(usage_row(u["day"], u, split_from is not None and u["day"] >= split_from,
                               u["acted_n"] is not None and u["day"] > first_measured))

    def card_bit(role, oid, name, pct):
        c = info.get(oid)
        return {"role": role, "name": name, "image": c["image"] if c else "", "pct": pct}

    pending = []
    accepted = []
    triplet_md = []
    pair_md = []
    tag_md = []
    deck_md = []
    for r in rows:
        cards = [card_bit("anchor (searched)", r["anchor_id"], r["anchor_name"], None)]
        if r["expected_id"]:
            cards.append(card_bit("should appear", r["expected_id"], r["expected_name"], r["expected_pct"]))
        if r["got_id"]:
            cards.append(card_bit("shouldn't be here", r["got_id"], r["got_name"], r["got_pct"]))
        #a tag report has no second card, its subject is a slug and a direction.
        #the direction was recorded at report time, because the attribution it
        #describes can be rebuilt before anyone reviews it
        tag_was = ""
        #WHERE it was reported from, on its own line rather than left buried in
        #the filters json. a bad match on /search is a complaint about the
        #ranking; the same words from the swap tool are about a card the site
        #actively proposed for somebody's deck, which is the stronger claim and
        #the more useful negative, so a reviewer should not have to go looking
        source = ""
        try:
            snap = json.loads(r["filters"] or "{}")
            if r["kind"] == "tag":
                tag_was = snap.get("tag_was", "")
            source = snap.get("from", "")
        except ValueError:
            pass
        view = {
            "id": r["id"], "kind": r["kind"], "cards": cards, "reason": r["reason"],
            "created": r["created_at"].strftime("%Y-%m-%d %H:%M"),
            "picked": r["picked_lines"].replace("\n", "  |  "),
            #a short prefix of the day token, enough to eyeball two reports as
            #the same source within a day, not a real address. the length check
            #is what makes that true rather than nearly true: a token is 64
            #characters, and the first twelve of anything SHORTER is most of an
            #ip, printed under the word "token"
            "filters": r["filters"], "model": r["embed_model"],
            "ip": (r["ip"] or "")[:12] if len(r["ip"] or "") == 64 else "",
            "tag": r["tag"], "tag_was": tag_was, "source": source,
        }
        if r["status"] == "pending":
            pending.append(view)
        else:
            accepted.append(view)
            if r["kind"] == "tag":
                tag_md.append(report_markdown(r, line_texts, len(tag_md) + 1))
            elif r["kind"] == "deckline":
                deck_md.append(report_markdown(r, line_texts, len(deck_md) + 1))
            elif r["kind"] == "misplaced":
                triplet_md.append(report_markdown(r, line_texts, len(triplet_md) + 1))
            else:
                pair_md.append(report_markdown(r, line_texts, len(pair_md) + 1))

    return render_template("admin.html", key=ADMIN_KEY, pending=pending, accepted=accepted,
                           triplet_md="\n".join(triplet_md), pair_md="\n".join(pair_md),
                           tag_md="\n".join(tag_md), deck_md="\n".join(deck_md), usage=usage,
                           embed_type=embed_type, declared_type=EMBED_TYPE, model=model,
                           model_age=model_age)


@bp.route("/admin/act", methods=["POST"])
def admin_act():
    if not admin_allowed():
        abort(404)
    try:
        fid = int(request.form.get("id", ""))
    except ValueError:
        abort(400)
    action = request.form.get("action", "")
    #archived is where accepted reports go once they've been copied into the eval files
    if action not in ("accepted", "rejected", "archived", "pending"):
        abort(400)
    with pool.connection() as conn:
        conn.execute("UPDATE feedback SET status = %s WHERE id = %s", (action, fid))
    return redirect("/admin?key=" + ADMIN_KEY)
