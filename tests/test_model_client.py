import http.client
import io
import json
import urllib.error

import numpy as np
import pytest

import model_client


class _Answer:
    def __init__(self, payload, status=200):
        self.status = status
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Raw(_Answer):
    def __init__(self, body):
        self.status = 200
        self._body = body


class _Cut(_Answer):
    def __init__(self):
        self.status = 200

    def read(self):
        raise http.client.IncompleteRead(b'{"vectors": [[0.1, ')


def http_error(code, payload=None):
    return urllib.error.HTTPError("http://x/embed", code, "", {},
                                  io.BytesIO(json.dumps(payload or {}).encode()))


@pytest.fixture
def served(monkeypatch):
    calls = []

    def serve(answers, budget=0.5):
        answers = list(answers)
        monkeypatch.setattr(model_client, "EMBED_URL", "http://embed.test")
        #the budget too, or a service that never answers spins for 90s
        monkeypatch.setattr(model_client, "RETRY_EVERY", 0.0)
        monkeypatch.setattr(model_client, "BUDGET", budget)

        def fake(req, timeout=None):
            req.waited = timeout
            calls.append(req)
            a = answers.pop(0) if len(answers) > 1 else answers[0]
            if isinstance(a, Exception):
                raise a
            return a

        monkeypatch.setattr(model_client.urllib.request, "urlopen", fake)
        return calls

    return serve


class TestTheClientForTheModelService:
    def test_no_service_configured_fails_at_once(self, monkeypatch):
        monkeypatch.setattr(model_client, "EMBED_URL", "")
        with pytest.raises(model_client.EmbedderDown):
            model_client.embed(["Flying"])

    def test_vectors_come_back_as_float32(self, served):
        served([_Answer({"vectors": [[0.5] * 768], "sha256": "abc123"})])
        got = model_client.embed(["Flying"])
        assert len(got) == 1 and got[0].dtype == np.float32 and got[0].shape == (768,)
        assert model_client._last_sha256 == "abc123"

    def test_a_waking_service_is_retried_and_then_answers(self, served):
        calls = served([http_error(503), http_error(502),
                        _Answer({"vectors": [[0.1] * 768], "sha256": "s"})])
        assert len(model_client.embed(["Flying"])) == 1
        assert len(calls) == 3

    def test_a_service_that_never_wakes_gives_up_inside_the_budget(self, served):
        calls = served([http_error(503)], budget=0.0)
        with pytest.raises(model_client.EmbedderDown):
            model_client.embed(["Flying"])
        assert len(calls) == 1

    def test_a_slow_answer_is_waited_on_once_rather_than_sent_again(self, served):
        #a timed out read stays in the service's queue
        calls = served([TimeoutError("timed out")], budget=5.0)
        with pytest.raises(model_client.EmbedderDown):
            model_client.embed(["Flying"])
        assert len(calls) == 1
        assert 4.0 < calls[0].waited <= 5.0

    def test_a_refusal_is_not_worded_as_a_wake(self, served):
        #the page checks the same limits, so a 400 is a bug and not a wake
        calls = served([http_error(400, {"error": "at most 20 texts, got 21"})])
        with pytest.raises(model_client.EmbedderRefused, match="at most 20 texts"):
            model_client.embed(["Flying"] * 21)
        assert len(calls) == 1

    def test_the_wrong_number_of_vectors_is_refused(self, served):
        served([_Answer({"vectors": [[0.1] * 768], "sha256": "s"})])
        with pytest.raises(model_client.EmbedderRefused):
            model_client.embed(["Flying", "Trample"])

    def test_a_body_cut_short_is_asked_again(self, served):
        #a dropped connection is the network, so it is tried again
        calls = served([_Cut(), _Answer({"vectors": [[0.1] * 768], "sha256": "s"})])
        assert len(model_client.embed(["Flying"])) == 1
        assert len(calls) == 2

    def test_a_page_that_is_not_json_is_a_service_that_is_down(self, served):
        #a proxy answering for a missing container
        served([_Raw(b"<html>Application failed to respond</html>")], budget=0.0)
        with pytest.raises(model_client.EmbedderDown):
            model_client.embed(["Flying"])

    def test_an_answer_that_is_not_an_object_is_refused(self, served):
        served([_Answer([[0.1] * 768])])
        with pytest.raises(model_client.EmbedderRefused, match="list"):
            model_client.embed(["Flying"])

    def test_a_vector_of_another_length_is_refused(self, served):
        #another model's width would be a 500 in the sql
        served([_Answer({"vectors": [[0.1] * 384], "sha256": "s"})])
        with pytest.raises(model_client.EmbedderRefused, match="768"):
            model_client.embed(["Flying"])

    def test_only_so_many_requests_wait_at_once(self, served, monkeypatch):
        served([_Answer({"vectors": [[0.1] * 768], "sha256": "s"})])
        monkeypatch.setattr(model_client, "_waiting", model_client.MAX_WAITING)
        with pytest.raises(model_client.EmbedderDown, match="already waiting"):
            model_client.embed(["Flying"])

    def test_the_counter_comes_back_down_after_a_failure(self, served):
        served([http_error(503)], budget=0.0)
        for _ in range(model_client.MAX_WAITING + 1):
            with pytest.raises(model_client.EmbedderDown):
                model_client.embed(["Flying"])
        assert model_client._waiting == 0

    def test_the_wake_ping_never_raises(self, served):
        served([http_error(502)])
        assert model_client.wake() is False
