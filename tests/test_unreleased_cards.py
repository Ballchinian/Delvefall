import pytest

import db
from conftest import needs_db
from logic.deck_figures import metric_cards
from logic.deck_standing import deck_metrics
from logic.precon_board import PRECON_SQL, PRECON_TOP_FRAC
from seed import ANCHOR, TWIN

pytestmark = needs_db


@pytest.fixture
def conn(seeded):
    #rolled back, so the other tests keep the twin's own date
    with db.pool.connection() as conn:
        conn.execute("UPDATE cards SET released_at = current_date + 35 WHERE oracle_id = %s", (TWIN,))
        yield conn
        conn.rollback()


class TestAnUnreleasedCardHasNoAgeYet:
    def test_it_takes_nothing_off_a_pasted_deck(self, conn):
        alone = deck_metrics(conn, [ANCHOR], "usd")
        both = deck_metrics(conn, [ANCHOR, TWIN], "usd")
        assert both["age_total"] == alone["age_total"]
        assert float(both["age_mean"]) == pytest.approx(float(alone["age_total"]) / 2)

    def test_it_takes_nothing_off_a_precon(self, conn):
        conn.execute("INSERT INTO decks (slug, name) VALUES ('fixture', 'Fixture')")
        for card in (ANCHOR, TWIN):
            conn.execute("INSERT INTO deck_cards (deck_slug, oracle_id) VALUES ('fixture', %s)", (card,))
        rows = conn.execute(PRECON_SQL.replace("__PRICE__", "c.price_usd"), (PRECON_TOP_FRAC,)).fetchall()
        row = next(r for r in rows if r["slug"] == "fixture")
        assert row["age_total"] == deck_metrics(conn, [ANCHOR], "usd")["age_total"]

    def test_the_deck_page_lists_it_last_with_its_release_in_words(self, conn):
        rows = metric_cards(conn, [TWIN, ANCHOR], "age", "usd")
        assert [r["name"] for r in rows] == ["Fixture Anchor", "Fixture Twin"]
        assert rows[1]["figure"] == "Out in 5 weeks"
