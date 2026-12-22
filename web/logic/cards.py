from db import pool

#the display columns the frontend needs, so every query grabs the same set
CARD_FIELDS = "oracle_id, name, mana_cost, type_line, oracle_text, color_identity, image, scryfall_uri, price_usd, price_eur, layout, image_back, edhrec_rank, salt, released_at"

#the choices in the type filter dropdown. also acts as a whitelist so
#nothing weird from the url ends up inside a LIKE pattern
CARD_TYPES = ["Creature", "Instant", "Sorcery", "Artifact", "Enchantment", "Planeswalker", "Battle", "Land"]


def find_card(query):
    #one query instead of four round trips: every way a name can match becomes a
    #tier and the best-tiered card wins. inside the substring tiers ALPHABETICAL
    #order decides, because trigram closeness favours short names and "delver"
    #must find Delver of Secrets, not Delver's Torch. the fuzzy tier goes closest
    #first, its alphabetical CASE key being NULL, which sorts after every real
    #name. the % operator means "similar enough to bother", so garbage queries
    #still return nothing. %% because psycopg uses % for parameters
    q = query.strip()
    with pool.connection() as conn:
        return conn.execute("""
            SELECT """ + CARD_FIELDS + """,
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
    #battles and split cards are printed sideways, so their frames offer the
    #rotate button. battles dont get their own layout from scryfall (theyre
    #transform cards), but Battle always leads the type line
    return layout == "split" or "Battle" in (type_line or "")


#BASIC lands are left out of the salt tally, and nothing else is. not a judgement
#about the votes, which stay untouched in the database: a DECK-LEVEL SUM cannot
#use them fairly, because how many basics a deck holds is a fact about its mana
#base.
#
#the giveaway is that the distortion runs in OPPOSITE DIRECTIONS depending on an
#arbitrary choice of arithmetic, measured over the 166 precons:
#
#  counting distinct cards  r = +0.29 against the number of basic land types
#  counting every copy      r = -0.15 against the same thing
#
#so five colour decks were charged for being five colours, and under the other
#rule mono decks for running thirty Islands. basics were 11% of the average
#distinct total and 30% counting copies, all of it noise.
#
#BASIC only, NEVER lands in general: The Tabernacle at Pendrell Vale (2.68),
#Gaea's Cradle (2.17) and Strip Mine (1.48) stay counted.
SALT_SKIP_BASICS = True


def is_basic_land(type_line):
    #'Basic Land - Island' and 'Basic Snow Land - Forest', but NOT the one
    #'Basic Creature - Shapeshifter' in the pool, hence both words
    t = type_line or ""
    return t.startswith("Basic") and "Land" in t


#the same rule as is_basic_land, in sql. the two HAVE to agree, or a pasted
#deck's tally disagrees with the board it is ranked against
SALT_BASIC_SQL = "(c.type_line LIKE 'Basic%%' AND c.type_line LIKE '%%Land%%')"
