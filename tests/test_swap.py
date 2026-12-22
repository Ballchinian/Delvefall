import pytest

from logic.swaps import swap_mv_range


class TestInsideTheNarrowBand:
    @pytest.mark.parametrize("cmc,expected", [(2, (0, 4)), (3, (1, 5)), (4, (2, 6)), (5, (3, 7))])
    def test_the_window_is_the_band_either_side(self, cmc, expected):
        assert swap_mv_range(cmc) == expected


class TestPastTheBand:
    @pytest.mark.parametrize("cmc,expected", [(6, (3, 9)), (7, (4, 10)), (8, (5, 11)), (12, (5, 15))])
    def test_the_window_widens_but_the_floor_holds(self, cmc, expected):
        assert swap_mv_range(cmc) == expected


class TestShape:
    def test_cheap_cards_reach_below_zero(self):
        #nothing costs less than 0
        assert swap_mv_range(0) == (-2, 2)
        assert swap_mv_range(1) == (-1, 3)
