#a connection held through the wake is the 2026-09-22 outage

import ast
import os

import numpy as np
import pytest

from views.admin import PARITY_EVERY, parity_due
import model_client
from conftest import ROOT


def admin_route():
    with open(os.path.join(ROOT, "web", "views", "admin.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "admin":
            return node
    raise AssertionError("web/views/admin.py has no admin route to check")


def pool_blocks(fn):
    return [n for n in ast.walk(fn) if isinstance(n, ast.With)
            and any("pool.connection" in ast.unparse(i.context_expr) for i in n.items)]


def calls(node):
    return [ast.unparse(n.func) for n in ast.walk(node) if isinstance(n, ast.Call)]


class _Stored:
    #np.asarray raises on pgvector's types, so this has to as well
    def __init__(self, values):
        self.values = np.array(values, dtype=np.float32)

    def to_numpy(self):
        return self.values


class TestTheAdminWakeHoldsNoPooledConnection:
    def test_the_wake_is_outside_every_pool_block(self):
        fn = admin_route()
        assert "model_client.parity" in calls(fn), "the parity guard is gone from /admin"
        for block in pool_blocks(fn):
            assert "model_client.parity" not in calls(block), \
                "the wake is back inside a borrowed connection, and 90s of it"

    def test_the_sample_is_still_read_on_one(self):
        fn = admin_route()
        blocks = pool_blocks(fn)
        assert blocks, "/admin borrows no connection at all now"
        assert any("model_client.parity_rows" in calls(b) for b in blocks), \
            "the parity sample is not read on the pooled connection"


class TestParityWorksFromRowsAlone:
    def test_it_compares_without_a_connection(self, monkeypatch):
        monkeypatch.setattr(model_client, "EMBED_URL", "http://embed.test")
        monkeypatch.setattr(model_client, "embed",
                            lambda texts: [np.array([0.6, 0.8], dtype=np.float32)])
        got = model_client.parity([{"line_text": "Flying", "embedding": _Stored([0.6, 0.8])}])
        assert got["ok"]
        assert got["lines"] == 1
        assert got["worst"] == pytest.approx(1.0, abs=1e-6)

    def test_a_service_on_other_weights_shows_as_a_worse_cosine(self, monkeypatch):
        monkeypatch.setattr(model_client, "EMBED_URL", "http://embed.test")
        monkeypatch.setattr(model_client, "embed",
                            lambda texts: [np.array([1.0, 0.0], dtype=np.float32)])
        got = model_client.parity([{"line_text": "Flying", "embedding": _Stored([0.6, 0.8])}])
        assert got["worst"] == pytest.approx(0.6, abs=1e-6)

    def test_a_stored_vector_off_length_one_still_reads_as_agreement(self, monkeypatch):
        #0.9988 unless both sides are made length 1 again
        monkeypatch.setattr(model_client, "EMBED_URL", "http://embed.test")
        monkeypatch.setattr(model_client, "embed",
                            lambda texts: [np.array([0.6, 0.8], dtype=np.float32)])
        short = _Stored([0.6 * 0.9988, 0.8 * 0.9988])
        got = model_client.parity([{"line_text": "Flying", "embedding": short}])
        assert got["worst"] == pytest.approx(1.0, abs=1e-6)

    def test_a_vector_with_no_direction_is_a_failure_not_a_match(self, monkeypatch):
        #min(1.0, nan) is 1.0
        monkeypatch.setattr(model_client, "EMBED_URL", "http://embed.test")
        monkeypatch.setattr(model_client, "embed",
                            lambda texts: [np.array([0.0, 0.0], dtype=np.float32)])
        got = model_client.parity([{"line_text": "Flying", "embedding": _Stored([0.6, 0.8])}])
        assert not got["ok"]
        assert "Flying" in got["why"]

    def test_no_rows_never_wakes_anything(self, monkeypatch):
        monkeypatch.setattr(model_client, "EMBED_URL", "http://embed.test")

        def refuse(texts):
            raise AssertionError("woke the service with nothing to compare against")

        monkeypatch.setattr(model_client, "embed", refuse)
        assert model_client.parity([])["why"] == "no lines to compare against"

    def test_no_service_says_so_and_not_that_the_table_is_empty(self, monkeypatch):
        monkeypatch.setattr(model_client, "EMBED_URL", "")
        assert model_client.parity([])["why"] == "EMBED_URL is not set"


class TestParityRowsAsksForNothingItCannotUse:
    def test_no_service_means_no_query(self, monkeypatch):
        class Loud:
            def execute(self, *args, **kwargs):
                raise AssertionError("scanned lines with no service to ask")

        monkeypatch.setattr(model_client, "EMBED_URL", "")
        assert model_client.parity_rows(Loud()) == []

    def test_it_asks_for_the_sample_size_it_was_given(self, monkeypatch):
        seen = {}

        class Fake:
            def execute(self, sql, args):
                seen["sql"] = sql
                seen["args"] = args
                return self

            def fetchall(self):
                return [{"line_text": "Flying", "embedding": _Stored([1.0, 0.0])}]

        monkeypatch.setattr(model_client, "EMBED_URL", "http://embed.test")
        rows = model_client.parity_rows(Fake(), how_many=7)
        assert len(rows) == 1
        assert seen["args"] == (7,)
        assert "NOT whole" in seen["sql"]

    def test_it_reads_the_column_the_site_compares_against(self, monkeypatch):
        #a trial column is what /custom would be reading
        seen = {}

        class Fake:
            def execute(self, sql, args):
                seen["sql"] = sql
                return self

            def fetchall(self):
                return []

        monkeypatch.setattr(model_client, "EMBED_URL", "http://embed.test")
        monkeypatch.setattr(model_client, "EMBED_COL", "embedding_v2")
        model_client.parity_rows(Fake())
        assert "embedding_v2 AS embedding" in seen["sql"]


class TestParityIsNotAskedOnEveryLoad:
    class Clock:
        def __init__(self, now):
            self.now = now

        def monotonic(self):
            return self.now

    def test_the_first_load_asks(self, monkeypatch):
        monkeypatch.setattr("views.admin._parity", {"model": None, "at": 0.0})
        assert parity_due(False)

    def test_a_reload_inside_the_interval_does_not(self, monkeypatch):
        monkeypatch.setattr("views.admin._parity", {"model": {"ok": True}, "at": 1000.0})
        monkeypatch.setattr("views.admin.time", self.Clock(1000.0 + PARITY_EVERY - 1))
        assert not parity_due(False)

    def test_asking_by_hand_always_does(self, monkeypatch):
        monkeypatch.setattr("views.admin._parity", {"model": {"ok": True}, "at": 1000.0})
        monkeypatch.setattr("views.admin.time", self.Clock(1001.0))
        assert parity_due(True)

    def test_an_old_answer_is_asked_again(self, monkeypatch):
        monkeypatch.setattr("views.admin._parity", {"model": {"ok": True}, "at": 1000.0})
        monkeypatch.setattr("views.admin.time", self.Clock(1000.0 + PARITY_EVERY))
        assert parity_due(False)
