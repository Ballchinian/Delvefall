import datetime

from logic.deck_standing import standing_band
from logic.figures import (age_label, age_verdict, price_verdict, rank_label, rank_verdict,
                           salt_label, salt_verdict)


class TestPriceVerdict:
    def test_the_pair_the_rule_was_written_for(self):
        #2.5 times the price, and only 15p apart
        assert price_verdict(0.25, 0.10) == "pricier"

    def test_a_real_gap_without_a_doubling_is_not_much_either(self):
        #5 apart, and not double
        assert price_verdict(15.0, 10.0) == "pricier"
        assert price_verdict(10.0, 15.0) == "cheaper"

    def test_both_conditions_together_earn_the_colour(self):
        assert price_verdict(20.0, 10.0) == "much-pricier"
        assert price_verdict(10.0, 20.0) == "much-cheaper"

    def test_the_corner_where_the_two_conditions_meet(self):
        #exactly double, and exactly 1 apart
        assert price_verdict(2.00, 1.00) == "much-pricier"
        assert price_verdict(1.99, 1.00) == "pricier"

    def test_the_same_two_cards_agree_whichever_one_was_searched(self):
        #0.00 is an unpriced promo, and the rest sit on a boundary
        mirror = {"pricier": "cheaper", "much-pricier": "much-cheaper",
                  "cheaper": "pricier", "much-cheaper": "much-pricier", "": ""}
        prices = (0.0, 0.10, 0.25, 1.00, 2.00, 10.00)
        for a in prices:
            for b in prices:
                assert price_verdict(a, b) == mirror[price_verdict(b, a)], (a, b)

    def test_an_identical_price_says_nothing(self):
        assert price_verdict(5.0, 5.0) == ""

    def test_an_unpriced_card_on_either_side_says_nothing(self):
        assert price_verdict(None, 5.0) == ""
        assert price_verdict(5.0, None) == ""

    def test_a_free_price_says_nothing_from_either_end(self):
        #a stored 0.00 is an unpriced promo, not a free card
        assert price_verdict(5.0, 0.0) == ""
        assert price_verdict(0.0, 5.0) == ""


class TestRankVerdict:
    def test_a_smaller_rank_is_the_more_played_card(self):
        assert rank_verdict(10, 1000) == "more-played"
        assert rank_verdict(1000, 10) == "less-played"

    def test_forty_places_apart_is_the_same_card(self):
        assert rank_verdict(1040, 1000) == ""

    def test_the_band_is_a_fifth_of_the_anchor(self):
        assert rank_verdict(1199, 1000) == ""
        assert rank_verdict(1201, 1000) == "less-played"

    def test_the_band_belongs_to_the_anchor_and_not_to_the_pair(self):
        #the band is a share of the searched card's rank, so it is one sided
        assert rank_verdict(121, 100) == "less-played"
        assert rank_verdict(100, 121) == ""

    def test_an_unranked_card_on_either_side_says_nothing(self):
        assert rank_verdict(None, 500) == ""
        assert rank_verdict(500, None) == ""


class TestSaltVerdict:
    def test_a_doubling_alone_never_earns_the_colour(self):
        #double, which is what the price rule colours
        assert not salt_verdict(0.2, 0.1).startswith("much")

    def test_a_gap_inside_the_band_says_nothing(self):
        assert salt_verdict(0.59, 0.50) == ""
        assert salt_verdict(0.41, 0.50) == ""

    def test_a_gap_past_the_band_earns_the_arrow(self):
        assert salt_verdict(0.61, 0.50) == "saltier"
        assert salt_verdict(0.39, 0.50) == "milder"

    def test_a_gap_wider_than_the_middle_half_of_the_game_earns_colour(self):
        assert salt_verdict(0.95, 0.50) == "much-saltier"
        assert salt_verdict(0.50, 0.95) == "much-milder"

    def test_a_salt_of_zero_is_a_reading_and_not_a_blank(self):
        #0.00 was voted on, and no votes is None
        assert salt_verdict(0.5, 0.0) == "much-saltier"
        assert salt_verdict(0.0, 0.5) == "much-milder"

    def test_an_unvoted_card_on_either_side_says_nothing(self):
        assert salt_verdict(None, 0.5) == ""
        assert salt_verdict(0.5, None) == ""


class TestAgeVerdict:
    def date(self, y, m, d):
        return datetime.date(y, m, d)

    def test_the_older_card_is_the_one_printed_first(self):
        anchor = self.date(2020, 1, 1)
        assert age_verdict(self.date(2015, 1, 1), anchor) == "older"
        assert age_verdict(self.date(2024, 1, 1), anchor) == "newer"

    def test_half_a_year_apart_is_contemporary(self):
        anchor = self.date(2020, 7, 1)
        assert age_verdict(self.date(2020, 1, 1), anchor) == ""
        assert age_verdict(self.date(2020, 12, 1), anchor) == ""

    def test_the_boundary_sits_between_365_days_and_366(self):
        #the band is 365.25 days
        anchor = self.date(2020, 1, 1)
        assert age_verdict(self.date(2019, 1, 1), anchor) == ""       #365 days
        assert age_verdict(self.date(2018, 12, 31), anchor) == "older"  #366 days

    def test_age_never_wears_colour(self):
        anchor = self.date(2020, 1, 1)
        for offset in range(-4000, 4000, 31):
            got = age_verdict(anchor + datetime.timedelta(days=offset), anchor)
            assert got in ("", "older", "newer"), (offset, got)

    def test_an_undated_card_on_either_side_says_nothing(self):
        assert age_verdict(None, self.date(2020, 1, 1)) == ""
        assert age_verdict(self.date(2020, 1, 1), None) == ""


class TestTheFiguresUnderACard:
    def test_absent_prints_nothing_rather_than_zero(self):
        assert rank_label(None) == ""
        assert salt_label(None) == ""
        assert age_label(None) == ""

    def test_a_scored_zero_still_prints_its_zero(self):
        assert salt_label(0.0) == "0.00"

    def test_salt_keeps_two_decimals(self):
        assert salt_label(0.2) == "0.20"
        assert salt_label(0.375) != salt_label(0.325)

    def test_age_counts_from_the_first_printing(self):
        #ten years is 3653 days at 365.25
        today = datetime.date.today()
        assert age_label(today) == "0.0 years"
        assert age_label(today - datetime.timedelta(days=3653)) == "10.0 years"

    def test_an_unreleased_card_says_when_it_is_out(self):
        today = datetime.date.today()
        for days, words in ((1, "Out tomorrow"), (2, "Out in 2 days"), (13, "Out in 13 days"),
                            (14, "Out in 2 weeks"), (35, "Out in 5 weeks"), (37, "Out in 5 weeks")):
            assert age_label(today + datetime.timedelta(days=days)) == words


class TestStandingBand:
    def band(self, place, of):
        return standing_band({"place": place, "of": of})

    def test_the_best_deck_on_the_board_reads_from_the_top(self):
        assert self.band(1, 167)["band_end"] == "top"
        assert self.band(1, 167)["band_pct"] == 1

    def test_the_bottom_of_the_board_reads_from_the_bottom(self):
        got = self.band(167, 167)
        assert got["band_end"] == "bottom"
        assert got["band_pct"] == 1

    def test_the_two_readings_of_a_panel_are_the_same_fact(self):
        for of in (3, 4, 17, 100, 167, 168):
            for place in range(1, of + 1):
                here = self.band(place, of)
                there = self.band(of - place + 1, of)
                assert here["band_pct"] == there["band_pct"], (place, of)

    def test_a_large_share_is_never_offered_as_a_top(self):
        #by the share, because asking which half it is in repeats the code
        for of in (3, 17, 100, 167, 168):
            for place in range(1, of + 1):
                got = self.band(place, of)
                if got["band_end"] == "top":
                    assert got["band_pct"] <= 50, (place, of, got)
