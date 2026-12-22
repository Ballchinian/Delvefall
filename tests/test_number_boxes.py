#anyone can type any value into a url, so whatever is ignored has to be said

import math
import re

import app
from logic.filters import filter_sql, read_filters


def filters_for(query):
    #gbp is left out, because its rates come over the network
    with app.app.test_request_context("/?" + query):
        return read_filters()


def sql_for(query):
    f = filters_for(query)
    return filter_sql(f), f


class TestTheNumberBoxesSayWhatTheyIgnored:
    def test_an_empty_box_is_not_a_filter(self):
        f = filters_for("pmin=&pmax=")
        assert f["pmin"] is None and f["pmax"] is None
        assert f["errors"] == []

    def test_a_word_in_the_price_box_is_named(self):
        f = filters_for("pmin=cheap")
        assert f["pmin"] is None
        assert len(f["errors"]) == 1
        assert "cheap" in f["errors"][0]

    def test_a_real_number_is_a_filter_and_not_an_error(self):
        f = filters_for("pmin=2.50&mvmax=4&smin=0.5")
        assert (f["pmin"], f["mvmax"], f["smin"]) == (2.50, 4.0, 0.5)
        assert f["errors"] == []

    def test_an_inverted_range_explains_itself(self):
        for pair, word in (("pmin=10&pmax=1", "price"),
                           ("mvmin=6&mvmax=2", "mana value"),
                           ("smin=3&smax=1", "salt")):
            f = filters_for(pair)
            assert len(f["errors"]) == 1, pair
            assert word in f["errors"][0]

    def test_a_range_that_is_merely_narrow_is_not_an_error(self):
        assert filters_for("pmin=5&pmax=5")["errors"] == []

    def test_not_a_number_is_not_a_number(self):
        #nan fails every comparison, the inverted range check included
        f = filters_for("pmin=nan&pmax=5")
        assert f["errors"] != [], "a price box holding \"nan\" said nothing about it"

    def test_infinity_is_not_a_price_either(self):
        f = filters_for("pmax=inf")
        assert f["errors"] != [], "a price box holding \"inf\" said nothing about it"

    def test_a_number_the_search_cannot_use_never_reaches_the_query(self):
        #inf is not "no limit": it drops every card with no price
        for query in ("pmin=nan", "pmax=inf", "pmin=1e400"):
            (where, params), _ = sql_for(query)
            assert all(math.isfinite(p) for p in params if isinstance(p, float)), query


class TestTheWhitelistGuardsThePattern:
    def test_only_wubrg_reaches_the_character_class(self):
        #"]" or "^" would rewrite the pattern
        f = filters_for("colors=W&colors=x&colors=]&colors=^&colors=WU&colors=%25")
        assert f["colors"] == "W"

    def test_the_class_is_built_from_nothing_else(self):
        (where, params), _ = sql_for("colors=W&colors=]&cmode=atmost")
        assert params[0] == "^[W]*$"

    def test_a_type_we_do_not_offer_never_reaches_the_pattern(self):
        #"%" alone matches every row
        f = filters_for("type=Creature&type=Goblin&type=%25&type=_")
        assert f["types"] == ["Creature"]

    def test_the_colour_mode_is_one_of_three_and_never_a_fourth(self):
        assert filters_for("cmode=exact")["cmode"] == "exact"
        assert filters_for("cmode=include")["cmode"] == "include"
        assert filters_for("cmode=nonsense")["cmode"] == "atmost"
        assert filters_for("")["cmode"] == "atmost"

    def test_every_number_arrives_as_a_parameter(self):
        (where, params), _ = sql_for("pmin=1&pmax=2&mvmin=3&mvmax=4&smin=5&smax=6")
        assert "%s" in where
        for n in ("1", "2", "3", "4", "5", "6"):
            assert n not in where.replace("%s", "")
        assert params == [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]


class TestWhatTheColourModesMean:
    #run against real identities. re.search, because re.match would hide a missing "^"
    def conditions(self, query):
        (where, params), _ = sql_for(query)
        #one parameter per %s, because some conditions carry none
        pairs = []
        rest = list(params)
        for cond in where.split(" AND "):
            taken, rest = rest[:cond.count("%s")], rest[cond.count("%s"):]
            if "color_identity" in cond:
                pairs.append(("regex" if "~" in cond else "like", taken[0]))
        return pairs

    def fits(self, pairs, identity):
        for kind, param in pairs:
            if kind == "regex" and not re.search(param, identity):
                return False
            if kind == "like" and param.strip("%") not in identity:
                return False
        return True

    def test_at_most_is_the_deckbuilding_question(self):
        pairs = self.conditions("colors=W&colors=U&cmode=atmost")
        assert self.fits(pairs, "W")
        assert self.fits(pairs, "U")
        assert self.fits(pairs, "WU")
        assert not self.fits(pairs, "WB")
        assert not self.fits(pairs, "B")

    def test_colourless_fits_inside_every_pick(self):
        #a colourless card's identity is empty
        pairs = self.conditions("colors=W&colors=U&cmode=atmost")
        assert self.fits(pairs, "")

    def test_including_wants_them_all_present_and_welcomes_extras(self):
        pairs = self.conditions("colors=W&colors=U&cmode=include")
        assert self.fits(pairs, "WU")
        assert self.fits(pairs, "WUB")
        assert not self.fits(pairs, "W")
        assert not self.fits(pairs, "")

    def test_exactly_is_the_two_of_them_at_once(self):
        pairs = self.conditions("colors=W&colors=U&cmode=exact")
        assert self.fits(pairs, "WU")
        assert not self.fits(pairs, "W")
        assert not self.fits(pairs, "WUB")
        assert not self.fits(pairs, "")

    def test_exactly_does_not_rest_on_the_stored_letter_order(self):
        #either order, because "UW" is the same identity
        pairs = self.conditions("colors=W&colors=U&cmode=exact")
        assert self.fits(pairs, "UW")

    def test_no_colours_picked_is_no_colour_filter(self):
        (where, params), _ = sql_for("cmode=exact")
        assert "color_identity" not in where


class TestTheConditionsTheSearchAlwaysCarries:
    def test_illegal_cards_are_hidden_unless_asked_for(self):
        (where, _), _ = sql_for("")
        assert "c.legal_commander" in where
        (where, _), _ = sql_for("illegal=1")
        assert "legal_commander" not in where

    def test_the_snippet_always_starts_where_it_will_be_glued(self):
        #it is added after a WHERE
        for query in ("", "colors=W", "pmin=1", "gc=1&cmdr=1&type=Creature"):
            (where, _), _ = sql_for(query)
            assert where.startswith(" AND "), query

    def test_a_filter_nobody_set_adds_no_conditions(self):
        (where, params), _ = sql_for("")
        assert params == []
        assert where.count(" AND ") == 1
