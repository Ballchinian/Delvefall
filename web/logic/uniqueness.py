import time
import random

from db import pool
from logic.concepts import BLEND

#the uniqueness /unique ranks and deals by, reading a cards row aliased c.
#
#a card with no tags has a NULL concept score and UNIQUE_POOL_SQL keeps it off
#/unique, so the coalesce is a guard: a query that forgot the pool would
#otherwise sort every untagged card first, NULL leading a descending order
UNIQUE_BLEND_SQL = "coalesce((1 - %r) * c.uniqueness + %r * c.concept_uniqueness, c.uniqueness)" % (BLEND, BLEND)

#the cards /unique deals, lists and counts among, reading a cards row aliased c.
#an untagged card has half its blend unknown rather than low, so it sits out
#until it is tagged. 344 of 31,295 legal scored cards in the 09-17 freeze: none
#reach the top 1,000 on the blend (best #4,624), and a percentile fill put Ogre
#Enforcer at #534, above every tagged card with its rules score
UNIQUE_POOL_SQL = "c.uniqueness IS NOT NULL AND c.concept_uniqueness IS NOT NULL"


#scores are stored as float4, so a card whose every line and tag is printed
#elsewhere comes back a step either side of zero, -2.4e-07 to 6e-07 measured.
#the first real near copy, Disorient, scores 9.5e-06. everything under this ties
UNIQUE_NOISE = 1e-6


def unique_standing(conn, blended, illegal=False, legal=True):
    #(rank, below, total), rank 1 the most unique. counted, never stored: update.py
    #writes uniqueness and tags.py writes concept_uniqueness, so a column built
    #from both is stale whenever one runs without the other. a 26ms scan.
    #
    #against commander-legal cards unless illegal asks, the pool the dealer
    #deals from. counting playtest cards, The Watcher in the Water is fifth.
    #a card outside that pool is counted among everything, the one pool it is in
    everything = illegal or not legal
    x = blended if blended >= UNIQUE_NOISE else 0.0
    row = conn.execute("""
        SELECT count(*) FILTER (WHERE b > %(x)s) AS above,
               count(*) FILTER (WHERE b < %(x)s) AS below,
               count(*) AS total
        FROM (SELECT CASE WHEN u < %(noise)s THEN 0 ELSE u END AS b
              FROM (SELECT """ + UNIQUE_BLEND_SQL + """ AS u FROM cards c
                    WHERE """ + UNIQUE_POOL_SQL + ("" if everything else " AND c.legal_commander") + """) s) t
    """, {"x": x, "noise": UNIQUE_NOISE}).fetchone()
    return row["above"] + 1, row["below"], row["total"]


def unique_words(rank, below, total):
    #named down to UNIQUE_TOP, the ranks the list under the dealer prints. floored
    #rather than rounded: 101st of 31,295 beats 99.677%, which rounds up to 99.7.
    #the tie at the bottom gets no number, being thousands of cards wide
    if below == 0:
        return "other cards already do everything it does"
    if rank == 1:
        return "the most unique card in Magic"
    if rank <= UNIQUE_TOP:
        return "#%d most unique card in Magic" % rank
    return "more original than %.1f%% of Magic cards" % (1000 * below // total / 10)


#how many of the most unique cards the home page draws, out of the UNIQUE_TOP
#ranked ones, and a different handful on every visit
HOME_UNIQUE = 4


def home_unique():
    ranked = [dict(c, place=i) for i, c in enumerate(unique_top(), 1)]
    return sorted(random.sample(ranked, min(HOME_UNIQUE, len(ranked))), key=lambda c: c["place"])


#how many cards the standing list under the dealer names. the dealer is the
#page for a person and it is javascript, so a crawler reading /unique met a
#title, one paragraph and an empty div: 213 words and not a single card name,
#on the page whose entire subject is which cards are unique. /precons has been
#server rendered from the start for this exact reason and it is the page that
#ranks. a hundred is enough to be a real answer to the question and enough
#internal links to matter, without turning the page into a table nobody reads
UNIQUE_TOP = 100

#a failed read is asked again after this rather than on the next request: the home
#page reads the list too, and each request would wait on the pool while the
#database is down
UNIQUE_RETRY = 60

_unique_top = {"at": 0.0, "rows": []}


def unique_top():
    #cached an hour like the precon board, and for the same reason: the scores
    #only move when the ingest reruns and the list is identical for everyone.
    #
    #the DEALER's ranking, because the list is a description of what the button
    #above it hands out: both axes at BLEND, and legal_commander, which is what
    #filter_sql applies unless illegal=1 asks. ranking this on the rules-text
    #axis alone filled it with partners and un-set cards, see web/history.md.
    #
    #a card's place in this list is the rank unique_standing prints when it is
    #dealt, so the two pools have to stay the same
    if time.time() - _unique_top["at"] < 3600:
        return _unique_top["rows"]
    try:
        with pool.connection() as conn:
            rows = [dict(r) for r in conn.execute("""
                SELECT name, unique_line, image, """ + UNIQUE_BLEND_SQL + """ AS blended
                FROM cards c
                WHERE """ + UNIQUE_POOL_SQL + """ AND coalesce(unique_line, '') <> ''
                  AND legal_commander
                ORDER BY blended DESC, name
                LIMIT %s
            """, (UNIQUE_TOP,)).fetchall()]
    except Exception:
        #whatever was there last stays
        _unique_top["at"] = time.time() - 3600 + UNIQUE_RETRY
        return _unique_top["rows"]
    _unique_top["at"] = time.time()
    _unique_top["rows"] = rows
    return rows
