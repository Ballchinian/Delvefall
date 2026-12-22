import time

from db import pool
from logic.cards import SALT_BASIC_SQL, SALT_SKIP_BASICS
from logic.currency import price_col

#a deck is original because of its WEIRDEST cards, not its average one: the mean
#over a whole list is dominated by the mana base and the removal every deck
#shares, and squashes the spread between first and last from 0.143 to 0.103.
#
#a FRACTION and not a fixed count, because precons hold 53 to 66 nonland cards:
#a fixed top 20 scored a small deck on 38% of itself against a big one's 30%, and
#the bias grew with the count (r=+0.34 against deck size at top 50, +0.26 at top
#20). a fraction is size independent by construction, and takes that to +0.19.
#
#half rather than a third, because a third of a commander deck is about the
#lands and the staples above them. reading DEEPER does not make it more accurate:
#every step costs discrimination (spread 0.143 at a third, 0.103 using every
#card), and the ranking's ends do not move at all
PRECON_TOP_FRAC = 0.5

#one query, both numbers. originality is the mean of the top N nonland
#uniqueness scores; salt is the plain sum over everything the rule above
#leaves in. each carries its own top 3 cards, because whichever column the
#board is sorted by, the row should show what MADE that number
PRECON_SQL = """
--every reading below used to open with its own `deck_cards JOIN cards`, five
--scans of the same 13,887 rows to read a different column off each. ONE scan
--here, MATERIALIZED so the five readings walk the result instead of the tables.
--the two type line tests come along as flags for the same reason: they were
--being recomputed per scan
WITH base AS MATERIALIZED (
    SELECT dc.deck_slug, dc.is_commander, c.name, c.uniqueness, c.salt,
           __PRICE__ AS price, c.edhrec_rank, c.released_at,
           c.type_line NOT LIKE '%%Land%%' AS nonland,
           NOT """ + SALT_BASIC_SQL + """ AS notbasic
    FROM deck_cards dc
    JOIN cards c ON c.oracle_id = dc.oracle_id
),
scored AS (
    SELECT deck_slug, name, uniqueness,
           row_number() OVER (PARTITION BY deck_slug ORDER BY uniqueness DESC) AS n,
           count(*) OVER (PARTITION BY deck_slug) AS held
    FROM base
    WHERE uniqueness IS NOT NULL
      AND nonland
),
rolled AS (
    --the fraction becomes a per-deck count here, so every deck is scored on
    --the same share of itself. greatest(1, ...) so a deck of one card still
    --gets a score rather than dividing by nothing.
    --
    --the top 3 come out of this SAME grouping pass. they used to be a correlated
    --subquery in the final select, which is a full scan of this CTE once per
    --deck: 166 scans each, and the five of them were 399ms of a 561ms query
    SELECT deck_slug,
           avg(uniqueness) FILTER (WHERE n <= greatest(1, round(held * %s))) AS originality,
           array_agg(name ORDER BY n) FILTER (WHERE n <= 3) AS drivers
    FROM scored GROUP BY deck_slug
),
salted AS (
    SELECT deck_slug, name, salt,
           row_number() OVER (PARTITION BY deck_slug ORDER BY salt DESC) AS sn
    FROM base
    WHERE salt IS NOT NULL""" + (" AND notbasic" if SALT_SKIP_BASICS else "") + """
),
salt_rolled AS (
    SELECT deck_slug, sum(salt) AS salt,
           array_agg(name ORDER BY sn) FILTER (WHERE sn <= 3) AS salt_drivers
    FROM salted GROUP BY deck_slug
),
--money counts EVERYTHING, basics included, unlike salt. the two are different
--kinds of number: salt is an opinion about a card and nine Islands are not
--nine times the annoyance, where price is an amount of money and a deck's
--cost genuinely includes the lands you have to own to play it
priced AS (
    SELECT deck_slug, name, price,
           row_number() OVER (PARTITION BY deck_slug ORDER BY price DESC NULLS LAST) AS pn
    FROM base
),
price_rolled AS (
    SELECT deck_slug, sum(price) AS price,
           array_agg(name ORDER BY pn) FILTER (WHERE pn <= 3) AS price_drivers
    FROM priced GROUP BY deck_slug
),
--how staple-heavy a deck is. the MEDIAN rather than the mean, because
--edhrec_rank is ordinal over the whole format and one card at rank 31000
--drags a mean somewhere no card in the deck actually sits. nonland, matching
--the originality convention: every deck runs Command Tower and it says
--nothing about which deck this is
plays AS (
    SELECT deck_slug, name, edhrec_rank,
           row_number() OVER (PARTITION BY deck_slug ORDER BY edhrec_rank) AS rn
    FROM base
    WHERE edhrec_rank IS NOT NULL AND nonland
),
play_rolled AS (
    SELECT deck_slug, percentile_cont(0.5) WITHIN GROUP (ORDER BY edhrec_rank) AS play_median,
           array_agg(name ORDER BY rn) FILTER (WHERE rn <= 3) AS play_drivers
    FROM plays GROUP BY deck_slug
),
--age off the FIRST printing date, so a reprint does not make an old card new.
--basics are out for the same reason they are out of the salt tally: thirty
--Islands at three decades each is ~900 years that say nothing about a deck
aged AS (
    SELECT deck_slug, name, released_at,
           extract(epoch FROM (now() - released_at)) / 31557600.0 AS years,
           row_number() OVER (PARTITION BY deck_slug ORDER BY released_at) AS an
    FROM base
    WHERE released_at IS NOT NULL""" + (" AND notbasic" if SALT_SKIP_BASICS else "") + """
),
age_rolled AS (
    SELECT deck_slug, sum(years) AS age_total, avg(years) AS age_mean, count(*) AS age_cards,
           array_agg(name ORDER BY an) FILTER (WHERE an <= 3) AS age_drivers
    FROM aged GROUP BY deck_slug
)
SELECT d.slug, d.name, d.code, d.release_date,
       --BLANKED here rather than handed over beside a flag: source is read in
       --four places (the board, a deck's header, the neighbour rows, the
       --ctrl-click payload) and each already asks whether there is one. a second
       --field is a check every one of them could forget
       CASE WHEN d.source_ok THEN d.source ELSE '' END AS source, r.originality,
       sr.salt, pr.price, plr.play_median,
       ar.age_total, ar.age_mean, ar.age_cards,
       r.drivers, sr.salt_drivers, pr.price_drivers, plr.play_drivers, ar.age_drivers,
       --NOT off base: this one wants the (deck_slug, oracle_id) primary key, and
       --a CTE carries no index, so reading it from base cost a 13,887 row scan
       --per deck to find the one or two commanders
       (SELECT array_agg(c2.name ORDER BY c2.name) FROM deck_cards dc2
          JOIN cards c2 ON c2.oracle_id = dc2.oracle_id
         WHERE dc2.deck_slug = d.slug AND dc2.is_commander) AS leaders
FROM decks d
JOIN rolled r ON r.deck_slug = d.slug
LEFT JOIN salt_rolled sr ON sr.deck_slug = d.slug
LEFT JOIN price_rolled pr ON pr.deck_slug = d.slug
LEFT JOIN play_rolled plr ON plr.deck_slug = d.slug
LEFT JOIN age_rolled ar ON ar.deck_slug = d.slug
ORDER BY r.originality DESC, d.name
"""

#same shape as the seed cache: the board is identical for everyone and only
#moves when the ingest reruns, so it is worth an hour of not asking.
#
#the query costs ~600ms against railway from home, measured 2026-07-26. it was
#~130ms when it computed two numbers, and five aggregates over deck_cards is what
#the other 470 bought. that is far too much to pay per visit and nothing to pay
#once an hour, which is the whole reason this cache exists, but it does mean a
#cold board is a visibly slow page rather than an imperceptibly slow one.
#
#keyed by currency, and only the three in CURRENCY_SIGNS can ever get in, so
#three entries is the ceiling and the url cannot grow this without bound
_precon_cache = {}


def precon_board(currency="usd"):
    #keyed by currency because the price total is a real sum in ONE currency
    #rather than a number that can be converted afterwards: pounds are derived
    #per CARD from whichever of the two prices that card has, so a pound total
    #is not the dollar total times a rate
    hit = _precon_cache.get(currency)
    if hit and time.time() - hit["at"] < 3600:
        return hit["rows"]
    try:
        with pool.connection() as conn:
            #filled at query time, never baked into the constant: price_col
            #builds the pound expression out of the DAY'S rates, and a module
            #level string would freeze whatever they were at import
            sql = PRECON_SQL.replace("__PRICE__", price_col(currency))
            rows = [dict(r) for r in conn.execute(sql, (PRECON_TOP_FRAC,)).fetchall()]
    except Exception:
        return hit["rows"] if hit else []
    _precon_cache[currency] = {"at": time.time(), "rows": rows}
    return rows
