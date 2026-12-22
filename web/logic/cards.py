from db import pool

CARD_FIELDS = "oracle_id, name, mana_cost, type_line, oracle_text, color_identity, image, scryfall_uri, price_usd, price_eur, layout, image_back, edhrec_rank, salt, released_at"

#also the whitelist that keeps the url's text out of a LIKE pattern
CARD_TYPES = ["Creature", "Instant", "Sorcery", "Artifact", "Enchantment", "Planeswalker", "Battle", "Land"]


def find_card(query):
    #%% is psycopg's escape for the trigram operator %
    #colors is read through to_jsonb because the site can deploy before the daily update adds the column
    q = query.strip()
    with pool.connection() as conn:
        return conn.execute("""
            SELECT """ + CARD_FIELDS + """,
                   to_jsonb(cards) ->> 'colors' AS colors,
                   CASE WHEN lower(name) = lower(%s) THEN 0
                        WHEN name ILIKE %s THEN 1
                        WHEN name ILIKE %s THEN 2
                        ELSE 3 END AS tier
            FROM cards
            WHERE lower(name) = lower(%s) OR name ILIKE %s OR name ILIKE %s OR name %% %s
            ORDER BY tier, CASE WHEN name ILIKE %s THEN name END, name <-> %s, name
            LIMIT 1
        """, (q, q + "%", "%" + q + "%", q, q + "%", "%" + q + "%", q, "%" + q + "%", q)).fetchone()


def sideways(layout, type_line):
    return layout == "split" or "Battle" in (type_line or "")


#how many basics a deck runs says nothing about how annoying it is
SALT_SKIP_BASICS = True


def is_basic_land(type_line):
    #both words, because one card is a "Basic Creature"
    t = type_line or ""
    return t.startswith("Basic") and "Land" in t


#must match is_basic_land, or a pasted deck is measured differently from the board
SALT_BASIC_SQL = "(c.type_line LIKE 'Basic%%' AND c.type_line LIKE '%%Land%%')"

#never below zero, or an unreleased card takes years off its deck's total
AGE_YEARS_SQL = "greatest(0, extract(epoch FROM (now() - c.released_at)) / 31557600.0)"
