import pytest

from autotags import CHIP_BAR, CHIP_FLOOR, blend, chips, probe_scores, share_scores


class TestWhatTheNeighboursSay:
    def test_a_tag_every_neighbour_carries_is_certain(self):
        assert share_scores([[(0.9, {"flying"}), (0.8, {"flying"})]]) == {"flying": 1.0}

    def test_two_equal_neighbours_split_it(self):
        got = share_scores([[(0.9, {"flying"}), (0.9, {"trample"})]])
        assert got == {"flying": 0.5, "trample": 0.5}

    def test_a_near_copy_outvotes_a_loose_match(self):
        got = share_scores([[(0.99, {"copy"}), (0.90, {"loose"})]])
        assert got["copy"] > 0.8
        assert got["loose"] < 0.2

    def test_a_neighbour_pointing_the_other_way_cannot_vote(self):
        got = share_scores([[(0.9, {"flying"}), (-0.5, {"nonsense"})]])
        assert got["flying"] == 1.0
        assert "nonsense" not in got

    def test_a_card_takes_each_tag_at_its_best_line(self):
        got = share_scores([[(0.9, {"flying"}), (0.9, {"other"})],
                            [(0.9, {"flying"})]])
        assert got["flying"] == 1.0

    def test_a_line_with_no_neighbours_says_nothing(self):
        assert share_scores([[]]) == {}


class TestWhatTheProbeSays:
    def test_a_card_takes_each_tag_at_its_best_line(self):
        assert probe_scores([{"flying": 0.4}, {"flying": 0.9}]) == {"flying": 0.9}

    def test_only_the_top_scores_of_a_line_count(self):
        #the exam keeps the same number
        line = {"tag%03d" % i: 0.9 - 0.001 * i for i in range(65)}
        got = probe_scores([line])
        assert len(got) == 60
        assert "tag000" in got
        assert "tag060" not in got


class TestBlendingTheTwo:
    def test_the_probe_takes_most_of_the_score(self):
        #what the precision was measured on, so written out
        assert blend({"flying": 1.0}, {}) == {"flying": pytest.approx(0.7)}

    def test_a_tag_the_probe_never_learned_cannot_reach_the_bar(self):
        alone = blend({}, {"rare": 1.0})["rare"]
        assert alone == pytest.approx(0.3)
        assert alone < CHIP_BAR
        assert alone > CHIP_FLOOR

    def test_both_halves_agreeing_is_a_perfect_score(self):
        assert blend({"flying": 1.0}, {"flying": 1.0}) == {"flying": 1.0}


class TestWhichScoresBecomeChips:
    def test_everything_at_the_bar_and_above_is_kept(self):
        got = chips({"a": CHIP_BAR, "b": 0.9, "c": CHIP_BAR - 0.01})
        assert set(got) == {"a", "b"}

    def test_the_best_come_first(self):
        assert list(chips({"a": 0.5, "b": 0.9, "c": 0.7})) == ["b", "c", "a"]

    def test_no_more_than_ten(self):
        got = chips({"tag%02d" % i: 0.9 - 0.001 * i for i in range(20)})
        assert len(got) == 10

    def test_a_card_with_one_good_tag_is_topped_up(self):
        got = chips({"a": 0.9, "b": 0.2, "c": 0.05})
        assert set(got) == {"a", "b"}

    def test_the_top_up_never_reaches_below_the_floor(self):
        got = chips({"a": 0.9, "b": CHIP_FLOOR - 0.01})
        assert set(got) == {"a"}

    def test_a_card_nothing_is_known_about_shows_nothing(self):
        assert chips({"a": 0.01, "b": 0.02}) == {}

    def test_the_top_up_stops_at_two(self):
        got = chips({"a": 0.2, "b": 0.19, "c": 0.18})
        assert len(got) == 2


class TestTagsThatAreNeverChips:
    def test_a_banned_tag_is_dropped_however_certain(self):
        got = chips({"doom-blade": 1.0, "flying": 0.9}, banned={"doom-blade"})
        assert set(got) == {"flying"}

    def test_it_does_not_take_a_slot_on_the_way_out(self):
        scores = {"tag%02d" % i: 0.9 - 0.001 * i for i in range(11)}
        got = chips(scores, banned={"tag00"})
        assert len(got) == 10
        assert "tag10" in got
