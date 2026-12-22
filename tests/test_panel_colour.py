import pytest

import app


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
    ("Boros Garrison", "", "RW", "c"),
    ("Ancestral Vision", "", "U", "c"),
])
def test_the_panel_is_the_colour_of_the_mana_cost(name, cost, identity, colour):
    html = panel(name=name, mana_cost=cost, color_identity=identity)
    assert 'card-hero split hero-%s"' % colour in html


def test_black_is_the_only_panel_with_light_text():
    assert "searched-info on-dark" in panel(mana_cost="{B}", color_identity="BG")
    assert "searched-info on-dark" not in panel(mana_cost="{G}", color_identity="B")
