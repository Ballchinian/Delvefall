#the actual website. the embeddings live in the database and pgvector does the
#similarity math right where the data is, so this process stays tiny, holds no
#matrix in memory and never touches torch

import os
import mimetypes
import time
import uuid
import json

from flask import Flask, abort, redirect, render_template, request
from flask_compress import Compress
from werkzeug.middleware.proxy_fix import ProxyFix

from db import pool
from mirror import EMBED_TYPE
import visitors
from visitors import SPLIT_COUNTS, _utc_day, client_ip, usage_row, visitor_token
import model_client
#creates any missing table as it loads
from logic import boot
from logic.cards import find_card
from logic.concepts import BLEND, concept_between
from logic.filter_reasons import best_sim, filter_reasons
from logic.filters import read_filters
from logic.picked import build_lines, json_body, read_dropped, read_forced, read_picked
from logic.similar import TIER_CUT
from logic.sorting import read_sort
from views.assets import bp as assets_bp
from views.crawlers import bp as crawlers_bp
from views.custom import bp as custom_bp
from views.deck import bp as deck_bp
from views.every_page import bp as every_page_bp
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

#the review page at /admin only exists when this is set in the environment
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")


@app.route("/feedback", methods=["POST"])
def feedback():
    #the page's whole query string rides along like /more's does, so the report is
    #judged against the same anchor, lines, filters and cutoff the user saw.
    #
    #'missing' is a future exam_pairs.md entry, 'misplaced' a future bakeoff_lines.md
    #negative. missing reports are DIAGNOSED before anything is stored: when a
    #filter is what hides the card, the user learns that on the spot and the
    #review queue never hears about it
    body = json_body()
    kind = body.get("kind", "")
    if kind not in ("missing", "misplaced", "tag"):
        return {"ok": False, "stored": False, "msg": "That report didn't make sense to the server, sorry."}

    card = find_card(request.args.get("q", ""))
    if card is None:
        return {"ok": False, "stored": False, "msg": "Lost track of which card you searched, try reloading the page."}

    reason = str(body.get("reason", "")).strip()[:500]

    filters = read_filters()
    _, picked = build_lines(card, read_picked())
    dropped = read_dropped()
    forced = read_forced()

    #stored only as the day's one-way token, same as the visit counter.
    #
    #read BEFORE the connection is borrowed: the first report of a day reaches
    #todays_salt() through here, which borrows one of its own, and the pool holds
    #FOUR. four reports landing on a day boundary each sit on one and wait for a
    #fifth
    ip = visitor_token(client_ip())

    with pool.connection() as conn:
        #there is no login, so this is all the abuse control there is. an hour,
        #so the token rotating at midnight only ever RESETS the lid
        recent = conn.execute("SELECT count(*) AS n FROM feedback WHERE ip = %s AND ip <> '' AND created_at > now() - interval '1 hour'",
                              (ip,)).fetchone()["n"]
        if recent >= 20:
            return {"ok": False, "stored": False, "msg": "That's a lot of reports for one hour. Thank you, but please come back later."}

        #which model's numbers this report is about, straight from the ingest's bookkeeping
        row = conn.execute("SELECT value FROM meta WHERE key = 'embed_model'").fetchone()
        model = row["value"] if row else ""
        snap = dict(filters)
        snap["min"] = TIER_CUT
        snap["sort"] = read_sort()
        #a concept percent scored against a narrowed vector is not the one the
        #full card gives, so a report is unreadable later without knowing which
        #tags made it. BOTH sides: the ones put back shape it as much
        if dropped:
            snap["notags"] = sorted(dropped)
        if forced:
            snap["yestags"] = sorted(forced)
        #scale marker: reports from before 2026-07-15 stored raw-cosine
        #percents, everything after stores calibrated display percents
        snap["cal"] = 1
        #WHICH PAGE it was filed from: "bad match" on /search is about the
        #ranking, the same words on the swap tool are about a card the site
        #PROPOSED, which is a stronger negative. an unknown value is dropped, so
        #the field can never hold whatever was in the url
        src = request.args.get("from", "")
        if src in ("swap",):
            snap["from"] = src

        if kind == "missing":
            expected_name = str(body.get("expected", "")).strip()[:200]
            expected = find_card(expected_name) if expected_name else None
            if expected is None:
                return {"ok": False, "stored": False, "msg": 'Couldn\'t find a card called "' + expected_name + '", check the spelling?'}
            if expected["oracle_id"] == card["oracle_id"]:
                return {"ok": False, "stored": False, "msg": expected["name"] + " is the card you searched for."}
            expected_pct = best_sim(conn, card["oracle_id"], expected["oracle_id"], picked)
            if expected_pct is None:
                return {"ok": False, "stored": False, "msg": expected["name"] + " has no rules text the matcher can search, so it can never appear."}
            #the number quoted back is the one the PAGE BADGES, not the mech
            #half: a 100% mech match badges 50% here, and "it's already there at
            #100%" reads as the site denying its own page. the database keeps the
            #mech percent and the snapshot the concept half, so the review can
            #still take the blend apart
            shown_pct = expected_pct
            cpct = concept_between(conn, card["oracle_id"], expected["oracle_id"], dropped, picked, forced)
            #none means the anchor had no vector, so the page ranked on rules
            #text alone and the quoted number has to do the same
            if cpct is not None:
                snap["concept_pct"] = cpct
                shown_pct = int(round((1 - BLEND) * expected_pct + BLEND * cpct))
            full = conn.execute("""SELECT color_identity, price_usd, price_eur, cmc, type_line, game_changer, legal_commander,
                                          oracle_text, salt, can_command
                                   FROM cards WHERE oracle_id = %s""", (expected["oracle_id"],)).fetchone()
            reasons = filter_reasons(full, filters)
            #the filter box is one compiled expression, so the honest check
            #is asking the database whether this card survives it
            if filters.get("fq_sql") and not conn.execute(
                    "SELECT 1 FROM cards c WHERE c.oracle_id = %s AND (" + filters["fq_sql"] + ")",
                    [expected["oracle_id"]] + filters["fq_params"]).fetchone():
                reasons.append("your filter query hides it")
            if reasons:
                return {"ok": True, "stored": False,
                        "msg": expected["name"] + " matches at " + str(shown_pct) + "%, but your filters hide it: " + "; ".join(reasons) + "."}
            if shown_pct >= TIER_CUT:
                return {"ok": True, "stored": False,
                        "msg": expected["name"] + " is in the results at " + str(shown_pct) + "%, it may just be further down the list."}
            #a real gap: nothing hides the card, the model just scores it under the cutoff
            conn.execute("""INSERT INTO feedback (kind, anchor_id, anchor_name, expected_id, expected_name,
                                                  expected_pct, reason, picked_lines, filters, embed_model, ip)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                         (kind, card["oracle_id"], card["name"], expected["oracle_id"], expected["name"],
                          expected_pct, reason, "\n".join(picked), json.dumps(snap), model, ip))
            return {"ok": True, "stored": True,
                    "msg": "Thanks for the input. Reports like this grade the next model."}

        #tag: the line picker got an attribution wrong. WHICH WAY IT IS WRONG IS
        #NOT ASKED, it is looked up: the tag is either on the picked line right
        #now or it is not, and that decides whether the complaint is "you set
        #this aside and the line IS about it" or "you kept this and the line is
        #NOT about it". asking the user would be a second thing to get right,
        #and the answer is already in the database
        if kind == "tag":
            tag = str(body.get("tag", "")).strip()[:100]
            if not tag:
                return {"ok": False, "stored": False, "msg": "Pick which tag looks wrong first."}
            if not conn.execute("""SELECT 1 FROM card_tags WHERE oracle_id = %s AND tag = %s
                                   AND NOT inherited""", (card["oracle_id"], tag)).fetchone():
                return {"ok": False, "stored": False,
                        "msg": "That tag isn't on " + card["name"] + ", try reloading the page."}
            if not picked:
                return {"ok": False, "stored": False,
                        "msg": "Highlight the line you think this tag belongs to (or doesn't) first."}
            on_line = conn.execute("""
                SELECT 1 FROM line_tags lt JOIN lines l ON l.id = lt.line_id
                WHERE l.oracle_id = %s AND NOT l.whole AND l.line_text = ANY(%s) AND lt.tag = %s
            """, (card["oracle_id"], list(picked), tag)).fetchone() is not None
            snap["tag_was"] = "kept" if on_line else "aside"
            conn.execute("""INSERT INTO feedback (kind, anchor_id, anchor_name, tag, reason,
                                                  picked_lines, filters, embed_model, ip)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                         (kind, card["oracle_id"], card["name"], tag, reason,
                          "\n".join(picked), json.dumps(snap), model, ip))
            #lead with what the USER is claiming, not with what the picker
            #thinks. saying "the picker thinks that line IS about X" back to
            #someone who just told you it is not reads as the site arguing
            if on_line:
                said = "Logged: you say that line is NOT about " + tag + ", the picker kept it."
            else:
                said = "Logged: you say that line IS about " + tag + ", the picker set it aside."
            return {"ok": True, "stored": True,
                    "msg": said + " Disagreements like this become the labelled cards "
                           "the line picker is graded against."}

        #misplaced: the flagged card plus a few words on why it doesn't belong
        try:
            got_id = str(uuid.UUID(str(body.get("got_id", ""))))
        except ValueError:
            return {"ok": False, "stored": False, "msg": "Lost track of which result you flagged, try reloading the page."}
        got = conn.execute("SELECT oracle_id, name FROM cards WHERE oracle_id = %s", (got_id,)).fetchone()
        if got is None:
            return {"ok": False, "stored": False, "msg": "Lost track of which result you flagged, try reloading the page."}
        if not reason:
            return {"ok": False, "stored": False, "msg": "Say a few words about why it's a bad match first."}

        got_pct = best_sim(conn, card["oracle_id"], got["oracle_id"], picked)
        #the same split the missing branch makes: the database keeps the mech
        #percent and the snapshot the concept half, the review needing the two
        #axes apart to route a report.
        #the sentence quotes the number the page BADGED. quoting the mech half
        #answers "shows at 92% right now" about a card the page badged 78%
        shown_pct = got_pct
        cpct = concept_between(conn, card["oracle_id"], got["oracle_id"], dropped, picked, forced)
        #a None cpct is the anchor having no vector, which is the ranking's own
        #signal to score on rules text alone. a None got_pct is a card with no
        #searchable lines, which cannot happen for a card that was ON the page,
        #but blending it would 500 rather than say something odd
        if cpct is not None:
            snap["concept_pct"] = cpct
            if got_pct is not None:
                shown_pct = int(round((1 - BLEND) * got_pct + BLEND * cpct))
        conn.execute("""INSERT INTO feedback (kind, anchor_id, anchor_name, got_id, got_name,
                                              got_pct, reason, picked_lines, filters, embed_model, ip)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                     (kind, card["oracle_id"], card["name"], got["oracle_id"], got["name"],
                      got_pct, reason, "\n".join(picked), json.dumps(snap), model, ip))
        return {"ok": True, "stored": True,
                "msg": "Logged. " + got["name"] + " shows at " + str(shown_pct) +
                       "% right now, and reports like this become the test cases the matcher is graded against."}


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


@app.route("/admin")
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


@app.route("/admin/act", methods=["POST"])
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


if __name__ == "__main__":
    app.run(debug=True)
