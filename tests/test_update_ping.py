import http.server
import socket
import subprocess
import threading

import pytest

from conftest import needs_db
from ingest import daily
from test_daily import no_outside_services, step
from test_update_record import (CRASH, HANG, SHORT, closed_port, ends_within, record,
                                run_failing, silent_port)

SECRET = "c0ffee-secret"


class Pings(list):
    status = 200


@pytest.fixture
def pings(monkeypatch):
    got = Pings()

    class Handler(http.server.BaseHTTPRequestHandler):
        def answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            got.append((self.command, self.path, str(self.headers) + body.decode("latin-1")))
            self.send_response(got.status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST = do_HEAD = answer

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("UPDATE_PING_URL", "http://127.0.0.1:%d/%s" % (server.server_port, SECRET))
    yield got
    server.shutdown()
    server.server_close()


def test_a_good_run_pings_the_plain_address_once(step, pings):
    daily.run([(step("one"), 1), (step("two"), 1)])
    assert [ping[:2] for ping in pings] == [("GET", "/" + SECRET)]


@pytest.mark.parametrize("body, minutes, error", [
    (CRASH, 1, subprocess.CalledProcessError), (HANG, SHORT, subprocess.TimeoutExpired)],
    ids=["crash", "overrun"])
def test_a_failed_run_pings_only_the_fail_address_once(step, pings, body, minutes, error):
    run_failing([(step("fine"), 1), (step("broken", body), minutes)], error)
    assert [ping[:2] for ping in pings] == [("GET", "/" + SECRET + "/fail")]


def test_the_ping_does_not_carry_the_failure_reason(step, pings):
    run_failing([(step("broken", CRASH), 1)])
    assert len(pings) == 1
    assert "bad file" not in pings[0][2]


def test_nothing_is_requested_without_a_ping_address(step, monkeypatch):
    asked = []
    monkeypatch.setattr(socket.socket, "connect", lambda self, address: asked.append(address))
    daily.run([(step("one"), 1)])
    run_failing([(step("broken", CRASH), 1)])
    assert asked == []


def refused_address():
    return "http://127.0.0.1:%d/%s" % (closed_port(), SECRET)


@pytest.fixture(params=["refused", "error 500", "not an address"])
def broken_ping(request, monkeypatch, pings):
    if request.param == "error 500":
        pings.status = 500
    else:
        address = refused_address() if request.param == "refused" else SECRET
        monkeypatch.setenv("UPDATE_PING_URL", address)


def test_a_broken_ping_does_not_fail_a_good_update_or_show_its_address(step, broken_ping, capfd):
    daily.run([(step("one"), 1), (step("two"), 1)])
    assert step.ran() == ["one", "two"]
    assert SECRET not in "".join(capfd.readouterr())


def test_a_broken_ping_does_not_hide_a_failed_update_or_show_its_address(step, broken_ping, capfd):
    trace = run_failing([(step("broken", CRASH), 1)])
    assert SECRET not in trace + "".join(capfd.readouterr())


def test_a_ping_that_is_never_answered_does_not_hold_up_the_update(step, monkeypatch, silent_port):
    monkeypatch.setenv("UPDATE_PING_URL", "http://127.0.0.1:%d/%s" % (silent_port, SECRET))
    assert ends_within(90, [(step("one"), 1)])


@needs_db
def test_a_good_run_is_recorded_as_good_when_its_ping_fails(step, record, monkeypatch):
    monkeypatch.setenv("UPDATE_PING_URL", refused_address())
    daily.run([(step("one"), 1)])
    row, = record()
    assert row["finished_at"] is not None
    assert row["failure"] is None
