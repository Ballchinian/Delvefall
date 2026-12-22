import uuid
import json
from collections import namedtuple

from flask import Blueprint, request

from db import pool
from visitors import client_ip, visitor_token
from logic.cards import find_card
from logic.concepts import BLEND, concept_between
from logic.filter_reasons import best_sim, filter_reasons
from logic.filters import read_filters
from logic.picked import build_lines, json_body, read_dropped, read_forced, read_picked
from logic.similar import TIER_CUT
from logic.sorting import read_sort

bp = Blueprint("feedback", __name__)


REPORTS_AN_HOUR = 20

LOST_RESULT = "Lost track of which result you flagged, try reloading the page."

#snap is what the page was showing, so a report can be read later
Report = namedtuple("Report", "kind card reason picked dropped forced filters snap ip")


def answer(ok, stored, msg):
    return {"ok": ok, "stored": stored, "msg": msg}


def refuse(msg):
    return answer(False, False, msg)


def explain(msg):
    return answer(True, False, msg)


def thank(msg):
    return answer(True, True, msg)


@bp.route("/feedback", methods=["POST"])
def feedback():
    body = json_body()
    kind = body.get("kind", "")
    if kind not in ("missing", "misplaced", "tag"):
        return refuse("That report didn't make sense to the server, sorry.")
    card = find_card(request.args.get("q", ""))
    if card is None:
        return refuse("Lost track of which card you searched, try reloading the page.")

    filters = read_filters()
    _, picked = build_lines(card, read_picked())
    dropped = read_dropped()
    forced = read_forced()
    #before a connection is borrowed, because this can borrow one: four at once would block for good
    ip = visitor_token(client_ip())
    report = Report(kind, card, str(body.get("reason", "")).strip()[:500], picked, dropped, forced,
                    filters, snapshot(filters, dropped, forced), ip)

    with pool.connection() as conn:
        if reports_this_hour(conn, ip) >= REPORTS_AN_HOUR:
            return refuse("That's a lot of reports for one hour. Thank you, but please come back later.")
        if kind == "missing":
            return report_missing(conn, report, str(body.get("expected", "")).strip()[:200])
        if kind == "tag":
            return report_tag(conn, report, str(body.get("tag", "")).strip()[:100])
        return report_misplaced(conn, report, str(body.get("got_id", "")))


#anyone can post here, so this is the only limit
def reports_this_hour(conn, ip):
    return conn.execute("SELECT count(*) AS n FROM feedback WHERE ip = %s AND ip <> '' AND created_at > now() - interval '1 hour'",
                        (ip,)).fetchone()["n"]


def snapshot(filters, dropped, forced):
    snap = dict(filters)
    snap["min"] = TIER_CUT
    snap["sort"] = read_sort()
    #a percent scored with tags switched off cannot be read later without knowing which
    if dropped:
        snap["notags"] = sorted(dropped)
    if forced:
        snap["yestags"] = sorted(forced)
    #marks calibrated percents: reports before 2026-07-15 stored raw ones
    snap["cal"] = 1
    #an unknown value is dropped, so the url cannot write into the database
    src = request.args.get("from", "")
    if src in ("swap",):
        snap["from"] = src
    return snap


def store(conn, report, **about):
    model = conn.execute("SELECT value FROM meta WHERE key = 'embed_model'").fetchone()
    row = {"kind": report.kind, "anchor_id": report.card["oracle_id"], "anchor_name": report.card["name"],
           **about, "reason": report.reason, "picked_lines": "\n".join(report.picked),
           "filters": json.dumps(report.snap), "embed_model": model["value"] if model else "",
           "ip": report.ip}
    conn.execute("INSERT INTO feedback (" + ", ".join(row) + ") VALUES ("
                 + ", ".join(["%s"] * len(row)) + ")", list(row.values()))


#the page's number goes in the sentence, and the two halves of it are stored
def percent_on_page(conn, report, other_id, rules_pct):
    concept_pct = concept_between(conn, report.card["oracle_id"], other_id, report.dropped,
                                  report.picked, report.forced)
    #with no tags to compare, the page ranked on rules text alone
    if concept_pct is None:
        return rules_pct
    report.snap["concept_pct"] = concept_pct
    if rules_pct is None:
        return None
    return int(round((1 - BLEND) * rules_pct + BLEND * concept_pct))


def why_hidden(conn, oracle_id, filters):
    full = conn.execute("""SELECT color_identity, price_usd, price_eur, cmc, type_line, game_changer, legal_commander,
                                  oracle_text, salt, can_command
                           FROM cards WHERE oracle_id = %s""", (oracle_id,)).fetchone()
    reasons = filter_reasons(full, filters)
    if filters.get("fq_sql") and not conn.execute(
            "SELECT 1 FROM cards c WHERE c.oracle_id = %s AND (" + filters["fq_sql"] + ")",
            [oracle_id] + filters["fq_params"]).fetchone():
        reasons.append("your filter query hides it")
    return reasons


def report_missing(conn, report, name):
    expected = find_card(name) if name else None
    if expected is None:
        return refuse('Couldn\'t find a card called "' + name + '", check the spelling?')
    if expected["oracle_id"] == report.card["oracle_id"]:
        return refuse(expected["name"] + " is the card you searched for.")
    pct = best_sim(conn, report.card["oracle_id"], expected["oracle_id"], report.picked)
    if pct is None:
        return refuse(expected["name"] + " has no rules text the matcher can search, so it can never appear.")

    #a card hidden by a filter is explained on the spot and never stored as a fault of the model
    shown = percent_on_page(conn, report, expected["oracle_id"], pct)
    reasons = why_hidden(conn, expected["oracle_id"], report.filters)
    if reasons:
        return explain(expected["name"] + " matches at " + str(shown) + "%, but your filters hide it: " + "; ".join(reasons) + ".")
    if shown >= TIER_CUT:
        return explain(expected["name"] + " is in the results at " + str(shown) + "%, it may just be further down the list.")
    store(conn, report, expected_id=expected["oracle_id"], expected_name=expected["name"], expected_pct=pct)
    return thank("Thanks for the input. Reports like this grade the next model.")


#which way the tag is wrong is looked up, not asked
def report_tag(conn, report, tag):
    card = report.card
    if not tag:
        return refuse("Pick which tag looks wrong first.")
    if not conn.execute("""SELECT 1 FROM card_tags WHERE oracle_id = %s AND tag = %s
                           AND NOT inherited""", (card["oracle_id"], tag)).fetchone():
        return refuse("That tag isn't on " + card["name"] + ", try reloading the page.")
    if not report.picked:
        return refuse("Highlight the line you think this tag belongs to (or doesn't) first.")
    on_line = conn.execute("""
        SELECT 1 FROM line_tags lt JOIN lines l ON l.id = lt.line_id
        WHERE l.oracle_id = %s AND NOT l.whole AND l.line_text = ANY(%s) AND lt.tag = %s
    """, (card["oracle_id"], list(report.picked), tag)).fetchone() is not None
    report.snap["tag_was"] = "kept" if on_line else "aside"
    store(conn, report, tag=tag)
    if on_line:
        said = "Logged: you say that line is NOT about " + tag + ", the picker kept it."
    else:
        said = "Logged: you say that line IS about " + tag + ", the picker set it aside."
    return thank(said + " Disagreements like this become the labelled cards "
                 "the line picker is graded against.")


def report_misplaced(conn, report, got_id):
    try:
        got_id = str(uuid.UUID(got_id))
    except ValueError:
        return refuse(LOST_RESULT)
    got = conn.execute("SELECT oracle_id, name FROM cards WHERE oracle_id = %s", (got_id,)).fetchone()
    if got is None:
        return refuse(LOST_RESULT)
    if not report.reason:
        return refuse("Say a few words about why it's a bad match first.")

    pct = best_sim(conn, report.card["oracle_id"], got["oracle_id"], report.picked)
    shown = percent_on_page(conn, report, got["oracle_id"], pct)
    store(conn, report, got_id=got["oracle_id"], got_name=got["name"], got_pct=pct)
    return thank("Logged. " + got["name"] + " shows at " + str(shown) +
                 "% right now, and reports like this become the test cases the matcher is graded against.")
