import time
import random

from db import pool
from logic.concepts import BLEND

UNIQUE_BLEND_SQL = "coalesce((1 - %r) * c.uniqueness + %r * c.concept_uniqueness, c.uniqueness)" % (BLEND, BLEND)

UNIQUE_POOL_SQL = "c.uniqueness IS NOT NULL AND c.concept_uniqueness IS NOT NULL"


#float4 rounding leaves a fully duplicated card a step either side of zero, and the first real one is 9.5e-06
UNIQUE_NOISE = 1e-6


def unique_standing(conn, blended, illegal=False, legal=True):
    #counted each time, because two separate jobs write the two scores and a stored rank would go stale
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
    #floored, because 99.677% would round up to 99.7
    if below == 0:
        return "other cards already do everything it does"
    if rank == 1:
        return "the most unique card in Magic"
    if rank <= UNIQUE_TOP:
        return "#%d most unique card in Magic" % rank
    return "more original than %.1f%% of Magic cards" % (1000 * below // total / 10)


HOME_UNIQUE = 4


def home_unique():
    ranked = [dict(c, place=i) for i, c in enumerate(unique_top(), 1)]
    return sorted(random.sample(ranked, min(HOME_UNIQUE, len(ranked))), key=lambda c: c["place"])


UNIQUE_TOP = 100

#a failed read waits this long, or every home page visit queues for a database that is down
UNIQUE_RETRY = 60

_unique_top = {"at": 0.0, "rows": []}


def unique_top():
    #the same pool as unique_standing, so a card's place here is the rank it is dealt with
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
        _unique_top["at"] = time.time() - 3600 + UNIQUE_RETRY
        return _unique_top["rows"]
    _unique_top["at"] = time.time()
    _unique_top["rows"] = rows
    return rows
