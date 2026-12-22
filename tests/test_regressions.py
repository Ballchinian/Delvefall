import pytest

import app
from logic.cards import CARD_FIELDS
from logic.concepts import concept_between
from logic.deck_figures import DECK_EVIDENCE_MAX, metric_cards
from logic.similar import find_similar
from logic.swaps import swap_candidates
import seed
from conftest import needs_db

pytestmark = needs_db


@pytest.fixture(autouse=True)
def _always_seeded(seeded):
    return seeded


@pytest.fixture
def conn(seeded):
    import db
    with db.pool.connection() as c:
        yield c


def plain_filters(cur="usd"):
    return {"errors": [], "colors": "", "cmode": "atmost", "pmin": None, "pmax": None,
            "mvmin": None, "mvmax": None, "smin": None, "smax": None, "types": [],
            "cmdr": False, "gc": False, "illegal": True, "cur": cur,
            "fq_sql": None, "fq_params": []}


class TestConceptOnlyCardsSortOnSalt:
    def test_a_concept_only_find_sorts_among_the_salted(self):
        #0 puts every card in the strong matches
        results, _, _ = find_similar(seed.ANCHOR, [], plain_filters(), 0, "salty", how_many=20)
        names = [r["name"] for r in results]
        ghost = next(r for r in results if r["name"] == "Fixture Ghost")

        assert ghost["concept_only"], "the fixture stopped exercising the concept path"
        assert ghost["salt"] == "2.00"
        #2.00, between the twin's 2.50 and the stranger's 0.50
        assert names.index("Fixture Ghost") < names.index("Fixture Stranger")
        assert names.index("Fixture Twin") < names.index("Fixture Ghost")
        assert names[-1] != "Fixture Ghost"

    def test_the_mild_direction_agrees(self):
        results, _, _ = find_similar(seed.ANCHOR, [], plain_filters(), 0, "mild", how_many=20)
        names = [r["name"] for r in results]
        assert names.index("Fixture Ghost") > names.index("Fixture Stranger")
        assert names.index("Fixture Ghost") < names.index("Fixture Twin")

    def test_an_unvoted_card_still_sinks(self, conn):
        conn.execute("UPDATE cards SET salt = NULL WHERE oracle_id = %s", (seed.COUSIN,))
        conn.commit()
        try:
            for sort in ("salty", "mild"):
                results, _, _ = find_similar(seed.ANCHOR, [], plain_filters(), 0, sort, how_many=20)
                assert results[-1]["name"] == "Fixture Cousin", sort
        finally:
            conn.execute("UPDATE cards SET salt = 0.10 WHERE oracle_id = %s", (seed.COUSIN,))
            conn.commit()


class TestDeckPanelsReadBothEnds:
    def test_the_bottom_end_is_the_real_bottom(self, conn):
        ids = [seed.deck_id(i) for i in range(seed.DECK_FILLER)]
        rows = metric_cards(conn, ids, "salt", "usd")
        assert len(rows) == DECK_EVIDENCE_MAX * 2

        true_mildest = conn.execute("""
            SELECT name FROM cards WHERE oracle_id = ANY(%s::uuid[]) AND salt IS NOT NULL
            ORDER BY salt ASC, name DESC LIMIT 1
        """, (ids,)).fetchone()["name"]
        assert rows[-1]["name"] == true_mildest

    def test_the_top_end_is_still_the_top(self, conn):
        ids = [seed.deck_id(i) for i in range(seed.DECK_FILLER)]
        rows = metric_cards(conn, ids, "salt", "usd")
        saltiest = conn.execute("""
            SELECT name FROM cards WHERE oracle_id = ANY(%s::uuid[]) AND salt IS NOT NULL
            ORDER BY salt DESC, name LIMIT 1
        """, (ids,)).fetchone()["name"]
        assert rows[0]["name"] == saltiest

    def test_a_small_deck_keeps_everything(self, conn):
        #the two ends overlap
        ids = [seed.deck_id(i) for i in range(10)]
        rows = metric_cards(conn, ids, "salt", "usd")
        assert len(rows) == 10


class TestFeedbackQuotesThePageNumber:
    def test_a_picked_line_narrows_the_vector(self, conn):
        #the twin shares both tags, so one line has to score less
        line = "Whenever this card attacks, draw a card."
        wide = concept_between(conn, seed.ANCHOR, seed.TWIN)
        narrow = concept_between(conn, seed.ANCHOR, seed.TWIN, (), [line], ())
        assert wide is not None and narrow is not None
        assert narrow != wide
        assert narrow < wide

    def test_a_forced_tag_comes_back(self, conn):
        line = "Whenever this card attacks, draw a card."
        narrow = concept_between(conn, seed.ANCHOR, seed.TWIN, (), [line], ())
        forced = concept_between(conn, seed.ANCHOR, seed.TWIN, (), [line], ["sac-outlet"])
        assert forced > narrow

    def test_a_picked_keyword_line_drops_the_axis(self, conn):
        assert concept_between(conn, seed.ANCHOR, seed.TWIN, (), ["Flying"], ()) is None

    def test_none_and_zero_are_different_answers(self, conn):
        #0 is an answer, None is not
        assert concept_between(conn, seed.ANCHOR, seed.STRANGER) == 0

    def test_dropping_every_tag_drops_the_axis(self, conn):
        dropped = [t["tag"] for t in conn.execute(
            "SELECT tag FROM card_tags WHERE oracle_id = %s", (seed.ANCHOR,)).fetchall()]
        assert concept_between(conn, seed.ANCHOR, seed.TWIN, dropped) is None


class TestSwapToolAlwaysAnswers:
    def anchor(self, conn):
        row = conn.execute("SELECT " + ", ".join("c." + f for f in CARD_FIELDS.split(", ")) +
                           ", c.cmc, c.price_usd AS price FROM cards c WHERE c.oracle_id = %s",
                           (seed.ANCHOR,)).fetchone()
        return dict(row)

    def test_it_suggests_with_the_tags_on(self, conn):
        cards, _, _ = swap_candidates(conn, self.anchor(conn), [seed.ANCHOR], None,
                                          "salt", "asc", currency="usd")
        assert [c["name"] for c in cards] == ["Fixture Cousin"]
        assert cards[0]["blended"] is True

    def test_it_still_suggests_with_every_tag_dropped(self, conn):
        dropped = [t["tag"] for t in conn.execute(
            "SELECT tag FROM card_tags WHERE oracle_id = %s", (seed.ANCHOR,)).fetchall()]
        cards, _, _ = swap_candidates(conn, self.anchor(conn), [seed.ANCHOR], None,
                                          "salt", "asc", currency="usd", dropped=dropped)
        assert [c["name"] for c in cards] == ["Fixture Cousin"]

    def test_and_says_it_did_not_blend(self, conn):
        dropped = [t["tag"] for t in conn.execute(
            "SELECT tag FROM card_tags WHERE oracle_id = %s", (seed.ANCHOR,)).fetchall()]
        cards, _, _ = swap_candidates(conn, self.anchor(conn), [seed.ANCHOR], None,
                                          "salt", "asc", currency="usd", dropped=dropped)
        assert cards[0]["blended"] is False
        assert cards[0]["match"] == cards[0]["mech_pct"]


class TestAFullPoolDoesNotHoldStaticFiles:
    def test_a_font_robots_and_a_stylesheet_answer_with_every_connection_taken(self, monkeypatch):
        import time

        import db
        import visitors
        from logic import calibration
        #the worst request of a day: the maps are due and today's salt is unread
        monkeypatch.setattr(calibration, "RELOAD_EVERY", 0.0)
        monkeypatch.setitem(visitors._visit, "salt", None)
        held = [db.pool.getconn() for _ in range(db.pool.max_size)]
        try:
            client = app.app.test_client()
            for path in ("/static/fonts/YoungSerif.woff2", "/robots.txt", "/static/css/site.css"):
                started = time.perf_counter()
                assert client.get(path).status_code == 200, path
                assert time.perf_counter() - started < 1.5, path
        finally:
            for c in held:
                db.pool.putconn(c)
