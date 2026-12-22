import time

from db import pool
from logic.cards import SALT_BASIC_SQL, SALT_SKIP_BASICS
from logic.currency import price_col

PRECON_TOP_FRAC = 0.5

PRECON_SQL = """
--materialized, so deck_cards is scanned once and not once per ranking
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
    --greatest, so a one card deck still gets a score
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
--basics count here, because lands still have to be bought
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
--the median, because one card ranked 31,000th drags a mean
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
       --blanked here, so no page has to check source_ok
       CASE WHEN d.source_ok THEN d.source ELSE '' END AS source, r.originality,
       sr.salt, pr.price, plr.play_median,
       ar.age_total, ar.age_mean, ar.age_cards,
       r.drivers, sr.salt_drivers, pr.price_drivers, plr.play_drivers, ar.age_drivers,
       --not from base, which has no index and would be scanned once per deck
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

#the query takes about 0.6s
_precon_cache = {}


def precon_board(currency="usd"):
    #per currency, because pounds are worked out per card and not from the dollar total
    hit = _precon_cache.get(currency)
    if hit and time.time() - hit["at"] < 3600:
        return hit["rows"]
    try:
        with pool.connection() as conn:
            #at query time, or the pound rates would freeze at import
            sql = PRECON_SQL.replace("__PRICE__", price_col(currency))
            rows = [dict(r) for r in conn.execute(sql, (PRECON_TOP_FRAC,)).fetchall()]
    except Exception:
        return hit["rows"] if hit else []
    _precon_cache[currency] = {"at": time.time(), "rows": rows}
    return rows
