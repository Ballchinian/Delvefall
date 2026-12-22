import re

import app


def render_results(results, **kwargs):
    return app.app.jinja_env.get_template("partials/results.html").render(
        results=results, focus="", has_more=False, next_band=None, **kwargs)


#no verdicts, because /custom has no card to compare against
ONE = [{"oracle_id": "0000", "name": "Shock", "image": "/i.jpg", "image_back": "",
        "scryfall_uri": "https://scryfall.com/x", "percent": 91, "sideways": False,
        "flip": False, "their_line": "this card deals 2 damage to any target.",
        "our_line": "this card deals 3 damage to any target."}]


class TestTheResultsGridIsSharedByTwoPages:
    def test_search_gets_the_report_flag(self):
        assert 'class="report-flag"' in render_results(ONE)

    def test_custom_does_not(self):
        out = render_results(ONE, report=False)
        assert "report-flag" not in out
        assert "Shock" in out and "91%" in out

    def test_a_missing_anchor_card_does_not_break_the_grid(self):
        out = render_results(ONE, report=False)
        assert "None" not in out


def heard(markup):
    shown = re.sub(r'<(\w+)[^>]*aria-hidden="true"[^>]*>.*?</\1>', "", markup, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", "", shown).split())


class TestAResultCardReadsWithoutItsTooltips:
    FIGURES = dict(ONE[0], price="$0.25", price_vs="much-cheaper", rank="#412",
                   rank_vs="more-played", salt="1.32", salt_vs="saltier",
                   age="13.6 years", age_vs="older", more_count=1,
                   more_text="Draw a card.")

    def test_every_figure_says_what_it_is_and_how_it_compares(self):
        out = heard(render_results([self.FIGURES], card={"name": "Lightning Bolt"}))
        assert "$0.25, much cheaper" in out
        assert "play rank #412, more played" in out
        assert "salt 1.32, saltier" in out
        assert "age 13.6 years, older" in out

    def test_an_arrow_is_never_read_out(self):
        out = heard(render_results([self.FIGURES], card={"name": "Lightning Bolt"}))
        assert "\u2191" not in out and "\u2193" not in out

    def test_the_other_matching_lines_are_on_the_page(self):
        assert "Draw a card." in heard(render_results([self.FIGURES], card={"name": "x"}))

    def test_the_cards_are_a_list_with_one_entry_each(self):
        out = render_results([self.FIGURES, ONE[0]], card={"name": "x"})
        assert out.count('role="list"') == 1
        assert out.count('role="listitem"') == 2
