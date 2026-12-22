#the uniqueness number /unique ranks and deals by.
#
#the blend is spelled once, as sql, and every query that ranks the table reads it
#from there. the first class holds it to that

import ast
import glob
import os
import re

import pytest

import app
from logic.uniqueness import (UNIQUE_BLEND_SQL, UNIQUE_TOP, _unique_top, unique_standing,
                              unique_top, unique_words)
from views.unique import card_json
from conftest import ROOT, needs_db


def owners_of(needle):
    #the top level name each string constant mentioning needle sits under
    owners = []
    for path in sorted(glob.glob(os.path.join(ROOT, "web", "**", "*.py"), recursive=True)):
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for top in tree.body:
            for node in ast.walk(top):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and needle in node.value:
                    if isinstance(top, ast.Assign):
                        owners.append(top.targets[0].id)
                    else:
                        owners.append(getattr(top, "name", type(top).__name__))
    return owners


class TestTheBlendIsWrittenOnce:

    def test_no_query_spells_the_formula_out_for_itself(self):
        #the concept column is only ever read through the blend and the pool, so
        #any other string naming it is a second copy of one of them
        assert owners_of("concept_uniqueness") == ["UNIQUE_BLEND_SQL", "UNIQUE_POOL_SQL"]


def blended(uniqueness, concept_uniqueness):
    #UNIQUE_BLEND_SQL over one row, the stored float4s as the columns hold them
    import db
    with db.pool.connection() as conn:
        return conn.execute("SELECT " + UNIQUE_BLEND_SQL + " AS b FROM (SELECT %s::real AS uniqueness, "
                            "%s::real AS concept_uniqueness) c", (uniqueness, concept_uniqueness)).fetchone()["b"]


@needs_db
class TestAnUntaggedCardSitsOutTheConceptAxis:
    #schema.sql stores concept_uniqueness NULL for a card with no tags: unknown,
    #not unique. read as zero it halved the card's score: Ogre Enforcer ranked
    #17,164th where its rules text alone puts it 4,822nd.
    #
    #UNIQUE_POOL_SQL keeps such a card off /unique, so this is the guard for a
    #query that forgets the pool: a NULL blend sorts FIRST in a descending order

    def test_its_score_is_its_rules_text_alone(self):
        #Ogre Enforcer: rules text 0.271, no tags
        assert blended(0.271, None) == pytest.approx(0.271, abs=1e-6)

    def test_a_concept_score_of_zero_is_not_a_missing_one(self):
        #a card whose exact tags another card shares has a real zero on that
        #axis, and it pulls the blend down
        assert blended(0.271, 0.0) == pytest.approx(0.1355, abs=1e-6)


@needs_db
class TestTheBlendIsEven:

    def test_a_tagged_card_is_half_of_each(self):
        #The Watcher in the Water: rules text 0.3076, concept 0.7235. BLEND is 0.5,
        #an even split, so 0.51555
        assert blended(0.3076, 0.7235) == pytest.approx(0.51555, abs=1e-6)


def strength(words):
    #orders the phrases the way a reader does: the superlative, then a named
    #rank, then a percentile, then the tie at the bottom
    if "the most unique" in words:
        return (3, 0)
    named = re.search(r"#(\d+)", words)
    if named:
        return (2, -int(named.group(1)))
    pct = re.search(r"([\d.]+)%", words)
    if pct:
        return (1, float(pct.group(1)))
    return (0, 0)


class TestTheStandingInWords:
    #31,295 is the live count of commander-legal cards with a score

    def test_the_top_card_gets_the_superlative(self):
        assert "the most unique" in unique_words(1, 31294, 31295)

    def test_the_second_card_does_not(self):
        words = unique_words(2, 31293, 31295)
        assert "the most unique" not in words
        assert "#2" in words

    def test_named_ranks_stop_where_the_list_does(self):
        #the list under the dealer names the top UNIQUE_TOP, so a card dealt from
        #inside it gets the same number the list gives it
        last = UNIQUE_TOP
        assert "#%d" % last in unique_words(last, 31295 - last, 31295)
        assert "%" in unique_words(last + 1, 31295 - last - 1, 31295)

    def test_the_tie_at_the_bottom_gets_no_rank_on_hover_either(self):
        #the words say no number for it, and the tooltip said "#24,043 of 31,295"
        card = {"oracle_id": "0000", "name": "Groundbreaker", "mana_cost": "", "type_line": "",
                "image": "", "image_back": "", "layout": "normal", "scryfall_uri": "",
                "price_usd": None, "price_eur": None, "edhrec_rank": None, "salt": None,
                "released_at": None, "unique_line": ""}
        assert card_json(card, "usd", (24043, 0, 31295))["unique_rank"] == ""
        assert card_json(card, "usd", (24042, 1, 31295))["unique_rank"] == "#24,042 of 31,295 cards"

    def test_the_tie_at_the_bottom_gets_no_number(self):
        #4,392 legal cards tie there, and "more original than 0%" or a rank
        #shared by thousands says nothing
        words = unique_words(26904, 0, 31295)
        assert "%" not in words and "#" not in words

    def test_a_percentile_never_claims_more_than_the_count(self):
        #101st of 31,295 beats 99.677% of cards, which rounds up to 99.7
        total = 31295
        for rank in range(UNIQUE_TOP + 1, total):
            below = total - rank
            printed = float(re.search(r"([\d.]+)%", unique_words(rank, below, total)).group(1))
            assert printed <= 100 * below / total, rank

    def test_a_better_standing_never_reads_worse(self):
        #1,000 cards, the bottom 140 tied the way the float noise ties them
        total, tied = 1000, 140
        standings = [(rank, total - rank) for rank in range(1, total - tied + 1)]
        standings += [(total - tied + 1, 0)] * tied
        read = [strength(unique_words(rank, below, total)) for rank, below in standings]
        assert all(a >= b for a, b in zip(read, read[1:]))


@needs_db
class TestTheStandingIsCountedFromTheTable:
    #a temp table named cards shadows the real one inside this transaction, so
    #the population is exactly these rows. real values, measured.
    #
    #Ogre Enforcer has no tags, so it is in no pool: its rules text alone would
    #put it second among legal cards and in every total
    CARDS = [
        ("Oddric, Lunar Marquis", 0.3474, 0.7277, False),
        ("The Watcher in the Water", 0.3076, 0.7235, True),
        ("Ogre Enforcer", 0.271, None, True),
        ("Disorient", 1.9073486e-05, -1.1920929e-07, True),
        ("Groundbreaker", 0.0, 0.0, True),
        ("Soul Warden", -1.1920929e-07, 1.1920929e-07, True),
        ("Kaijin of the Vanishing Touch", 1.1920929e-07, -1.1920929e-07, True),
        ("the widest noise measured", 5.9604645e-07, 0.0, True),
    ]
    NOISE = ["Groundbreaker", "Soul Warden", "Kaijin of the Vanishing Touch", "the widest noise measured"]

    @pytest.fixture
    def conn(self):
        import db
        with db.pool.connection() as c:
            c.execute("CREATE TEMP TABLE cards (name text, uniqueness real, concept_uniqueness real, "
                      "legal_commander boolean) ON COMMIT DROP")
            for row in self.CARDS:
                c.execute("INSERT INTO cards VALUES (%s, %s, %s, %s)", row)
            yield c
            c.rollback()

    def standing(self, conn, name, illegal=False):
        #the blend as the dealer reads it back, a float8 off the wire
        row = conn.execute("SELECT " + UNIQUE_BLEND_SQL + " AS b, legal_commander FROM cards c WHERE name = %s",
                           (name,)).fetchone()
        return unique_standing(conn, row["b"], illegal, row["legal_commander"])

    def test_the_top_legal_card_is_first_among_legal_cards(self, conn):
        assert self.standing(conn, "The Watcher in the Water") == (1, 5, 6)

    def test_including_illegal_cards_counts_the_one_above_it(self, conn):
        assert self.standing(conn, "The Watcher in the Water", illegal=True) == (2, 5, 7)

    def test_an_illegal_card_is_counted_among_everything(self, conn):
        #left in a trail after the illegal box is unticked. counted against legal
        #cards alone it read "the most unique card in Magic" beside Watcher
        assert self.standing(conn, "Oddric, Lunar Marquis") == (1, 6, 7)

    def test_float_noise_around_zero_is_one_tie(self, conn):
        for name in self.NOISE:
            assert self.standing(conn, name) == (3, 0, 6), name

    def test_the_first_real_near_copy_clears_the_tie(self, conn):
        #Watcher above, the four noise cards below, and never itself
        assert self.standing(conn, "Disorient") == (2, 4, 6)


@needs_db
class TestAHistoryArrowOnUnique:

    def test_a_card_with_no_score_is_a_dead_entry_not_a_500(self, seeded):
        #the deal only hands out scored cards, but an entry in the browser's trail
        #can outlive its score. unique_standing cannot rank None
        import db
        import seed
        with db.pool.connection() as conn:
            conn.execute("UPDATE cards SET uniqueness = NULL WHERE oracle_id = %s", (seed.STRANGER,))
            conn.commit()
        try:
            r = app.app.test_client().get("/unique/card?id=" + seed.STRANGER)
        finally:
            with db.pool.connection() as conn:
                conn.execute("UPDATE cards SET uniqueness = 0.5 WHERE oracle_id = %s", (seed.STRANGER,))
                conn.commit()
        assert r.status_code == 200
        assert r.get_json() == {"card": None}
        #and a scored card still comes back
        got = app.app.test_client().get("/unique/card?id=" + seed.STRANGER).get_json()
        assert got["card"]["name"] == "Fixture Stranger"


@needs_db
class TestAnUntaggedCardIsLeftOutOfUnique:
    #no tags leaves half its blend unknown rather than low, so /unique neither
    #deals, lists nor counts it, and it rejoins once it is tagged. the seed's
    #filler has no tags, and here one of them gets a rules score no tagged card
    #comes near: read as its rules text alone, it is the first card dealt and
    #the first listed

    @pytest.fixture
    def untagged(self, seeded, monkeypatch):
        import db
        import seed
        oid = seed.deck_id(0)
        with db.pool.connection() as conn:
            conn.execute("UPDATE cards SET uniqueness = 1.0 WHERE oracle_id = %s", (oid,))
            conn.execute("UPDATE cards SET unique_line = oracle_text WHERE oracle_id = ANY(%s)",
                         ([oid, seed.STRANGER],))
            conn.commit()
        #the list under the dealer is held an hour
        monkeypatch.setitem(_unique_top, "rows", [])
        monkeypatch.setitem(_unique_top, "at", 0.0)
        yield oid
        with db.pool.connection() as conn:
            conn.execute("UPDATE cards SET uniqueness = 0.4 WHERE oracle_id = %s", (oid,))
            conn.execute("UPDATE cards SET unique_line = NULL WHERE oracle_id = ANY(%s)",
                         ([oid, seed.STRANGER],))
            conn.commit()

    def test_it_is_never_dealt(self, untagged):
        got = app.app.test_client().post("/unique/cards", json={}).get_json()
        assert got["cards"]
        assert got["cards"][0]["oracle_id"] != untagged

    def test_it_is_not_listed(self, untagged):
        names = [row["name"] for row in unique_top()]
        assert "Fixture Stranger" in names
        assert "Fixture Filler 000" not in names

    def test_its_history_entry_is_dead(self, untagged):
        got = app.app.test_client().get("/unique/card?id=" + untagged).get_json()
        assert got == {"card": None}
