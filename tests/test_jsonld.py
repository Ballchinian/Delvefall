#parsed, because a broken block shows no error anywhere

import json
import re

import app

BLOCK = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)

HOME = "https://delvefall.com/"


def render(call, **ctx):
    tpl = app.app.jinja_env.from_string('{% import "partials/jsonld.html" as j %}' + call)
    with app.app.test_request_context("/"):
        return json.loads(BLOCK.search(tpl.render(**ctx)).group(1))


class TestTheBreadcrumbs:
    def test_a_two_step_trail_parses_and_keeps_its_order(self):
        got = render('{{ j.crumbs([("Delvefall", home), ("Sol Ring", None)]) }}', home=HOME)
        assert got["@type"] == "BreadcrumbList"
        assert [i["name"] for i in got["itemListElement"]] == ["Delvefall", "Sol Ring"]
        assert [i["position"] for i in got["itemListElement"]] == [1, 2]

    def test_the_last_crumb_names_itself_and_gives_no_url(self):
        got = render('{{ j.crumbs([("Delvefall", home), ("Sol Ring", None)]) }}', home=HOME)
        assert "item" not in got["itemListElement"][-1]
        assert got["itemListElement"][0]["item"] == HOME

    def test_a_three_step_trail_keeps_the_middle_link(self):
        got = render('{{ j.crumbs([("Delvefall", home), ("Commander precons", home ~ "precons"),'
                     ' ("Mind Seize", None)]) }}', home=HOME)
        assert [i["position"] for i in got["itemListElement"]] == [1, 2, 3]
        assert got["itemListElement"][1]["item"].endswith("/precons")
        assert "item" not in got["itemListElement"][-1]

    def test_a_card_name_cannot_break_out_of_the_json(self):
        for name in ("Ghoulcaller's Bell", 'Ach! Hans, Run!', 'Rakdos, Lord of Riots // Nothing',
                     'A "quoted" name', "back\\slash"):
            got = render('{{ j.crumbs([("Delvefall", home), (name, None)]) }}',
                         home=HOME, name=name)
            assert got["itemListElement"][-1]["name"] == name


class TestTheRankedList:
    def test_the_count_matches_the_entries(self):
        got = render('{{ j.ranked("Three cards", ["a", "b", "c"]) }}')
        assert got["@type"] == "ItemList"
        assert got["numberOfItems"] == 3 == len(got["itemListElement"])

    def test_the_positions_run_from_one(self):
        got = render('{{ j.ranked("Three cards", ["a", "b", "c"]) }}')
        assert [i["position"] for i in got["itemListElement"]] == [1, 2, 3]
        assert [i["url"] for i in got["itemListElement"]] == ["a", "b", "c"]

    def test_a_single_entry_carries_no_trailing_comma(self):
        #the comma is written per item
        got = render('{{ j.ranked("One card", ["only"]) }}')
        assert got["numberOfItems"] == 1

    def test_it_claims_no_direction(self):
        #/precons reads its boards from either end
        got = render('{{ j.ranked("Three cards", ["a", "b", "c"]) }}')
        assert "itemListOrder" not in got
