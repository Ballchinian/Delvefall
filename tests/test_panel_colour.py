import pytest

import app
from conftest import needs_db


def panel(**card):
    card = dict({"name": "Card", "type_line": "Creature", "mana_cost": "", "color_identity": "",
                 "oracle_text": "", "image": "/i.jpg", "image_back": "", "layout": "normal",
                 "scryfall_uri": "https://scryfall.com/x"}, **card)
    with app.app.test_request_context("/search?q=Card"):
        return app.app.jinja_env.get_template("partials/anchorcard.html").render(
            card=card, card_lines=[], tag_chips=[], mode="search")


@pytest.mark.parametrize("name, cost, identity, colour", [
    ("Druid of the Anima", "{1}{G}", "GRW", "g"),
    ("Boros Charm", "{R}{W}", "RW", "m"),
    ("Swords to Plowshares", "{W}", "W", "w"),
    #hybrid is both of its colours
    ("Kitchen Finks", "{1}{G/W}{G/W}", "GW", "m"),
    ("Dismember", "{1}{B/P}{B/P}", "B", "b"),
    ("Spectral Procession", "{2/W}{2/W}{2/W}", "W", "w"),
    ("Tamiyo, Compleated Sage", "{2}{G}{G/U/P}{U}", "GU", "m"),
    ("Sol Ring", "{1}", "", "c"),
    ("Kozilek's Return", "{2}{R}", "R", "r"),
    ("Thought-Knot Seer", "{3}{C}", "", "c"),
    #the front face: Fire is red
    ("Fire // Ice", "{1}{R} // {1}{U}", "RU", "r"),
])
def test_the_panel_is_the_colour_of_the_mana_cost(name, cost, identity, colour):
    html = panel(name=name, mana_cost=cost, color_identity=identity)
    assert 'card-hero split hero-%s"' % colour in html


@pytest.mark.parametrize("name, cost, printed, colour", [
    ("Ancestral Vision", "", "U", "u"),
    ("Asmoranomardicadaistinaculdacar", "", "BR", "m"),
    ("Living End", "", "B", "b"),
    ("Dryad Arbor", "", "G", "g"),
    ("Boros Garrison", "", "", "c"),
    #devoid: the cost is red and the card is colourless
    ("Kozilek's Return", "{2}{R}", "", "r"),
    ("Pact of Negation", "{0}", "U", "u"),
    ("Rograkh, Son of Rohgahh", "{0}", "R", "r"),
    ("Ornithopter", "{0}", "", "c"),
])
def test_the_printed_colour_is_used_only_when_the_card_costs_nothing(name, cost, printed, colour):
    assert 'card-hero split hero-%s"' % colour in panel(name=name, mana_cost=cost, colors=printed)


def test_a_card_with_no_stored_colour_is_grey():
    assert 'hero-c"' in panel(mana_cost="", color_identity="U", colors=None)


def test_black_is_the_only_panel_with_light_text():
    assert "searched-info ui-dark" in panel(mana_cost="{B}", color_identity="BG")
    assert "searched-info ui-dark" not in panel(mana_cost="{G}", color_identity="B")
    assert "searched-info ui-dark" in panel(mana_cost="", colors="B")


@needs_db
class TestTheStoredColour:
    @pytest.fixture
    def anchor(self, seeded):
        import db
        import seed
        with db.pool.connection() as conn:
            row = conn.execute("SELECT * FROM cards WHERE oracle_id = %s", (seed.ANCHOR,)).fetchone()
        yield dict(row)
        with db.pool.connection() as conn:
            seed.build(conn)

    def scryfall_card(self, row, **changed):
        return dict({"oracle_id": str(row["oracle_id"]), "name": row["name"], "mana_cost": "",
                     "type_line": row["type_line"], "oracle_text": row["oracle_text"]}, **changed)

    def save(self, card):
        import db
        from ingest.update import card_row, write_cards
        with db.pool.connection() as conn:
            write_cards(conn, [card_row(card, "hash", {}, {})])

    def test_the_update_fills_it_in_when_nothing_else_changed(self, anchor):
        from logic.cards import find_card
        self.save(self.scryfall_card(anchor))
        assert find_card(anchor["name"])["colors"] == ""
        self.save(self.scryfall_card(anchor, colors=["U"]))
        assert find_card(anchor["name"])["colors"] == "U"

    def test_the_search_page_loads_before_the_update_has_added_the_column(self, anchor):
        import db
        from views.search import _card_pages
        with db.pool.connection() as conn:
            conn.execute("ALTER TABLE cards DROP COLUMN colors")
        try:
            _card_pages.clear()
            page = app.app.test_client().get("/search", query_string={"q": anchor["name"]},
                                                follow_redirects=True)
        finally:
            _card_pages.clear()
            with db.pool.connection() as conn:
                conn.execute("ALTER TABLE cards ADD COLUMN colors text NOT NULL DEFAULT ''")
        assert page.status_code == 200
        assert 'hero-u"' in page.get_data(as_text=True)
