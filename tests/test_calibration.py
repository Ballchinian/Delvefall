#the stub returns no rows, so these read the seed maps

import json
import math

import pytest

from conftest import needs_db
from common.percent import CONCEPT_CALIBRATION, MECH_CALIBRATION, line_weight
from logic import calibration
from logic.boot import TAG_VEC_WIDTH
from logic.concepts import anchor_sparsevec


ANCHORS = CONCEPT_CALIBRATION


class TestTheSeeds:
    def test_the_stub_database_left_the_seed_in_place(self):
        #a live map here would make every number below wrong
        assert calibration.CONCEPT_CALIBRATION == [(0.0, 0), (0.13, 35), (0.26, 55),
                                                   (0.45, 70), (0.59, 82), (0.68, 90), (1.0, 100)]

    def test_the_mech_seed_survived_the_stub_too(self):
        #the anchors below come from this map, so only this checks the map
        assert calibration.MECH_CALIBRATION == [(0.0, 0), (0.30, 30), (0.42, 45),
                                                (0.62, 65), (0.76, 80), (0.90, 92), (1.0, 100)]


class TestConceptDisplay:
    @pytest.mark.parametrize("raw,pct", ANCHORS)
    def test_every_anchor_lands_on_its_own_percent(self, raw, pct):
        assert calibration.concept_display(raw) == pct

    def test_the_judged_pairs_read_the_way_they_were_judged(self):
        assert calibration.concept_display(0.59) == 82   #Shadrix/Gluntch, a real match
        assert calibration.concept_display(0.68) == 90   #Boots/Greaves, near substitutes
        assert calibration.concept_display(0.45) == 70   #close but generic
        assert calibration.concept_display(0.26) == 55   #same family, different everything
        assert calibration.concept_display(0.13) == 35   #shared-tag noise

    def test_monotone_so_orderings_survive_the_translation(self):
        last = -1
        for i in range(0, 101):
            got = calibration.concept_display(i / 100.0)
            assert got >= last
            last = got

    def test_out_of_range_is_clamped_not_extrapolated(self):
        assert calibration.concept_display(-0.5) == 0
        assert calibration.concept_display(1.5) == 100
        assert calibration.concept_display(0.0) == 0
        assert calibration.concept_display(1.0) == 100


class TestTheGateIsTheInverse:
    @pytest.mark.parametrize("raw,pct", ANCHORS)
    def test_each_anchor_round_trips(self, raw, pct):
        assert calibration.concept_raw_gate(pct) == pytest.approx(raw)

    def test_the_cutoff_the_search_actually_uses(self):
        #where find_similar cuts
        assert calibration.concept_raw_gate(70) == pytest.approx(0.45)

    def test_a_gate_never_admits_what_it_should_exclude(self):
        for pct in range(0, 101):
            raw = calibration.concept_raw_gate(pct)
            assert calibration.concept_display(raw) >= pct - 1

    def test_out_of_range_is_clamped(self):
        assert calibration.concept_raw_gate(-10) == 0.0
        assert calibration.concept_raw_gate(200) == 1.0


class TestMechDisplay:
    @pytest.mark.parametrize("raw,pct", MECH_CALIBRATION)
    def test_every_anchor_lands_on_its_own_percent(self, raw, pct):
        assert calibration.mech_display(raw) == pct

    def test_monotone_and_clamped(self):
        last = -1
        for i in range(0, 101):
            got = calibration.mech_display(i / 100.0)
            assert got >= last
            last = got
        assert calibration.mech_display(-1) == 0
        assert calibration.mech_display(2) == 100


class TestLineWeight:
    def test_a_rare_line_counts_full(self):
        for count in (0, 1, 3, 5):
            assert line_weight(count) == 1.0

    def test_the_curve_starts_at_the_boundary(self):
        assert line_weight(5) == 1.0
        assert line_weight(6) < 1.0
        assert line_weight(6) == pytest.approx(1.0 / (1.0 + math.log10(6 / 5.0)))

    def test_a_decade_of_cards_halves_the_weight(self):
        assert line_weight(50) == pytest.approx(0.5)

    def test_strictly_decreasing_past_the_boundary(self):
        last = 1.0
        for count in range(6, 5000, 37):
            got = line_weight(count)
            assert got < last
            last = got
        assert last > 0


class TestAnchorSparsevec:
    def rows(self, *pairs):
        return [{"dim": d, "weight": w} for d, w in pairs]

    def test_pairs_come_out_in_ascending_dim_order(self):
        got = anchor_sparsevec(self.rows((90, 1.5), (2, 2.0), (40, 0.5)))
        assert got.startswith("{2:2.0,40:0.5,90:1.5}/")

    def test_it_declares_the_width_the_column_does(self):
        #pgvector refuses to compare two widths
        got = anchor_sparsevec(self.rows((1, 1.0)))
        assert got.endswith("/" + str(TAG_VEC_WIDTH))

    def test_weights_survive_the_round_trip_exactly(self):
        #a float4 printed short reads back as another number
        w = 1.1936421394348145
        got = anchor_sparsevec(self.rows((7, w)))
        assert float(got.split(":")[1].split("}")[0]) == w

    def test_an_empty_anchor_is_still_a_legal_literal(self):
        #a cosine against a zero vector is nan
        assert anchor_sparsevec([]) == "{}/" + str(TAG_VEC_WIDTH)


class _Clock:
    def __init__(self, now):
        self.now = now

    def monotonic(self):
        return self.now


class TestTheMapsAreReadAgainOnATimer:
    #nothing redeploys web/ after a model swap
    def armed(self, monkeypatch, now, calibrated=True):
        clock = _Clock(now)
        reads = []
        monkeypatch.setattr(calibration, "time", clock)
        monkeypatch.setattr(calibration, "CALIBRATED", calibrated)
        monkeypatch.setattr(calibration, "_LOADED_AT", now)
        monkeypatch.setattr(calibration, "load_calibration", lambda wait=None: reads.append(clock.now))
        return clock, reads

    def test_nothing_is_read_before_the_interval_is_up(self, monkeypatch):
        clock, reads = self.armed(monkeypatch, 1000.0)
        for _ in range(100):
            calibration.refresh_calibration()
        clock.now = 1000.0 + calibration.RELOAD_EVERY - 0.5
        calibration.refresh_calibration()
        assert reads == []

    def test_the_first_request_past_it_reads_again(self, monkeypatch):
        clock, reads = self.armed(monkeypatch, 1000.0)
        clock.now = 1000.0 + calibration.RELOAD_EVERY
        calibration.refresh_calibration()
        assert reads == [clock.now]

    def test_a_worker_that_never_got_an_answer_retries_every_request(self, monkeypatch):
        clock, reads = self.armed(monkeypatch, 1000.0, calibrated=False)
        for _ in range(3):
            calibration.refresh_calibration()
        assert len(reads) == 3


class TestASecondReadReplacesTheFirst:
    def served(self, monkeypatch, maps):
        class Rows:
            def __init__(self, value):
                self.value = value

            def fetchone(self):
                return None if self.value is None else {"value": json.dumps(self.value)}

        class Conn:
            def execute(self, sql, args):
                return Rows(maps.get(args[0]))

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class Pool:
            def connection(self, timeout=None):
                return Conn()

        monkeypatch.setattr(calibration, "pool", Pool())

    def test_new_maps_in_meta_overwrite_the_ones_in_memory(self, monkeypatch):
        monkeypatch.setattr(calibration, "CONCEPT_CALIBRATION", list(calibration.CONCEPT_CALIBRATION))
        monkeypatch.setattr(calibration, "MECH_CALIBRATION", list(calibration.MECH_CALIBRATION))
        monkeypatch.setattr(calibration, "CALIBRATED", False)
        monkeypatch.setattr(calibration, "_LOADED_AT", 0.0)
        self.served(monkeypatch, {"concept_calibration": [[0.0, 0], [0.5, 90], [1.0, 100]],
                                  "mech_calibration": [[0.0, 0], [0.5, 20], [1.0, 100]]})
        was = calibration.concept_display(0.5)
        calibration.load_calibration()
        assert calibration.concept_display(0.5) == 90
        assert calibration.mech_display(0.5) == 20
        #74 on the seed map, so only the reread can have moved it
        assert was == 74

    def test_a_read_that_dies_between_the_maps_changes_neither(self, monkeypatch):
        #half a read would put one model's map beside another's
        monkeypatch.setattr(calibration, "CONCEPT_CALIBRATION", [(0.0, 0.0), (1.0, 100.0)])
        monkeypatch.setattr(calibration, "MECH_CALIBRATION", [(0.0, 0.0), (1.0, 100.0)])
        monkeypatch.setattr(calibration, "CALIBRATED", True)

        class Rows:
            def fetchone(self):
                return {"value": json.dumps([[0.0, 0], [0.5, 90], [1.0, 100]])}

        class Conn:
            def execute(self, sql, args):
                if args[0].startswith("mech"):
                    raise RuntimeError("the connection dropped")
                return Rows()

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class Pool:
            def connection(self, timeout=None):
                return Conn()

        monkeypatch.setattr(calibration, "pool", Pool())
        calibration.load_calibration()
        assert calibration.CONCEPT_CALIBRATION == [(0.0, 0.0), (1.0, 100.0)]
        assert calibration.MECH_CALIBRATION == [(0.0, 0.0), (1.0, 100.0)]

    def test_a_read_that_throws_keeps_the_last_good_maps(self, monkeypatch):
        clock = _Clock(5000.0)
        monkeypatch.setattr(calibration, "time", clock)
        monkeypatch.setattr(calibration, "_LOADED_AT", 0.0)
        monkeypatch.setattr(calibration, "CALIBRATED", True)
        monkeypatch.setattr(calibration, "CONCEPT_CALIBRATION", [(0.0, 0.0), (1.0, 100.0)])

        class Dead:
            def connection(self, timeout=None):
                raise RuntimeError("the database is down")

        monkeypatch.setattr(calibration, "pool", Dead())
        calibration.load_calibration()
        assert calibration.CONCEPT_CALIBRATION == [(0.0, 0.0), (1.0, 100.0)]
        assert calibration.CALIBRATED is True
        assert calibration._LOADED_AT == 5000.0


@needs_db
class TestItReadsTheMetaRowsThatAreActuallyThere:
    #the only test that reads a real meta row
    def test_a_map_written_to_meta_is_the_one_the_site_serves(self, monkeypatch):
        import db
        monkeypatch.setattr(calibration, "CONCEPT_CALIBRATION", list(calibration.CONCEPT_CALIBRATION))
        monkeypatch.setattr(calibration, "CALIBRATED", False)
        monkeypatch.setattr(calibration, "_LOADED_AT", 0.0)
        written = [[0.0, 0], [0.4, 88], [1.0, 100]]
        with db.pool.connection() as conn:
            conn.execute("INSERT INTO meta (key, value) VALUES (%s, %s) "
                         "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                         ("concept_calibration", json.dumps(written)))
            conn.commit()
        try:
            calibration.load_calibration()
            assert calibration.CONCEPT_CALIBRATION == [(0.0, 0.0), (0.4, 88.0), (1.0, 100.0)]
            assert calibration.concept_display(0.4) == 88
            assert calibration.CALIBRATED is True
        finally:
            with db.pool.connection() as conn:
                conn.execute("DELETE FROM meta WHERE key = %s", ("concept_calibration",))
                conn.commit()
