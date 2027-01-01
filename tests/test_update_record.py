import json
import os
import socket
import subprocess
import threading
import time
import traceback
import urllib.parse

import pytest

from conftest import ROOT, TEST_DB, needs_db
from ingest import daily
from test_daily import no_outside_services, step

REFUSED = "refused, nothing changed: the download would leave cards empty"
CRASH = "raise ValueError('bad file')"
DEADLOCK = "deadlock detected\nDETAIL:  Process 1 waits.\nProcess 2 waits.\nHINT:  See server log for query details."
HANG = "import time; print('still downloading', flush=True); time.sleep(30)"
SHORT = 0.05


def query(sql, *args):
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(TEST_DB, autocommit=True, row_factory=dict_row) as conn:
        done = conn.execute(sql, args)
        return done.fetchall() if done.description else []


@pytest.fixture
def record(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", TEST_DB)
    query("DELETE FROM update_runs")
    yield lambda: query("SELECT * FROM update_runs ORDER BY id")
    query("DELETE FROM update_runs")


@pytest.fixture
def silent_port():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        yield listener.getsockname()[1]


def closed_port():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        return listener.getsockname()[1]


def run_failing(steps, error=subprocess.CalledProcessError):
    with pytest.raises(error) as caught:
        daily.run(steps)
    return "".join(traceback.format_exception(caught.value))


def ends_within(seconds, steps):
    ended = []
    worker = threading.Thread(target=lambda: ended.append(daily.run(steps)), daemon=True)
    worker.start()
    worker.join(seconds)
    return bool(ended)


@needs_db
def test_a_good_run_leaves_one_finished_row_without_a_failure(step, record):
    daily.run([(step("one"), 1), (step("two"), 1)])
    row, = record()
    assert row["finished_at"] is not None
    assert row["failure"] is None


@needs_db
def test_a_run_does_not_touch_the_row_of_an_earlier_killed_run(step, record):
    query("INSERT INTO update_runs (started_at, step) VALUES (now() - interval '1 day', 'killed')")
    daily.run([(step("one"), 1)])
    killed, latest = record()
    assert (killed["step"], killed["finished_at"]) == ("killed", None)
    assert latest["finished_at"] is not None


@needs_db
@pytest.mark.parametrize("body, reason", [
    ("raise SystemExit(" + repr(REFUSED) + ")", REFUSED),
    ("print(" + repr(REFUSED + "\n\n   ") + "); raise SystemExit(1)", REFUSED),
    #a piped stdout is flushed at exit, after the traceback
    ("print('downloading')\n" + CRASH, "ValueError: bad file"),
    ("import sys; print('a warning', file=sys.stderr); print('the reason'); sys.exit(1)", "the reason"),
    ("raise ValueError(" + repr(DEADLOCK) + ")", "ValueError: deadlock detected"),
    ("try:\n    raise ValueError('first\\nHINT:  one')\nfinally:\n    raise KeyError('second')", "KeyError: 'second'"),
], ids=["exit message", "blank lines after", "crash after printing", "stdout after stderr",
        "error with a hint under it", "error while handling another"])
def test_a_failed_run_keeps_the_step_and_its_reason(step, record, body, reason):
    run_failing([(step("fine"), 1), (step("broken", body), 1), (step("later"), 1)])
    row, = record()
    assert row["finished_at"] is not None
    assert (row["step"], row["failure"]) == ("broken", reason)


@needs_db
def test_a_step_that_fails_silently_still_gets_a_failure(step, record):
    run_failing([(step("mute", "raise SystemExit(3)"), 1)])
    row, = record()
    assert row["failure"] and row["failure"].strip()


@needs_db
def test_a_last_line_postgres_cannot_store_still_ends_as_a_failed_run(step, record):
    run_failing([(step("odd", "print('bad' + chr(0) + 'file'); raise SystemExit(1)"), 1)])
    row, = record()
    assert row["finished_at"] is not None
    assert row["failure"]


@needs_db
def test_an_overrun_is_recorded_as_out_of_time_not_as_the_last_line(step, record):
    run_failing([(step("hang", HANG), SHORT)], subprocess.TimeoutExpired)
    row, = record()
    assert row["finished_at"] is not None
    assert row["step"] == "hang"
    assert "time" in row["failure"].lower()


def test_an_overrun_step_does_not_carry_on_in_the_background(step):
    run_failing([(step("slow", "import time; time.sleep(5)"), 0.02)], subprocess.TimeoutExpired)
    time.sleep(5)
    assert step.ran() == []


@needs_db
def test_the_row_names_the_step_that_is_running(step, record, tmp_path):
    seen = tmp_path / "seen.txt"
    look = ("import json, os, psycopg\n"
            "with psycopg.connect(os.environ['DATABASE_URL']) as conn:\n"
            "    rows = conn.execute('SELECT step, finished_at IS NULL FROM update_runs').fetchall()\n"
            "open(" + repr(str(seen)) + ", 'a').write(json.dumps(rows) + '\\n')")
    daily.run([(step("first", look), 1), (step("second", look), 1)])
    assert [json.loads(line) for line in seen.read_text().splitlines()] == [
        [["first", True]], [["second", True]]]


def test_both_streams_of_a_step_reach_the_log(step, capfd):
    daily.run([(step("talks", "import sys; print('to stdout'); print('to stderr', file=sys.stderr)"), 1)])
    shown = "".join(capfd.readouterr())
    assert "to stdout" in shown and "to stderr" in shown


def test_what_an_overrun_step_printed_reaches_the_log(step, capfd):
    run_failing([(step("hang", HANG), SHORT)], subprocess.TimeoutExpired)
    assert "still downloading" in "".join(capfd.readouterr())


@pytest.mark.parametrize("body", [
    "import sys; sys.stdout.buffer.write(bytes([255, 254, 129, 10]))",
    "import sys; sys.stderr.write('x' * 1000000); sys.stdout.write('y' * 1000000)",
], ids=["bytes that are not text", "a megabyte on each stream"])
def test_reading_what_a_step_prints_never_stops_the_update(step, body):
    daily.run([(step("noisy", body), 1), (step("later"), 1)])
    assert step.ran() == ["noisy", "later"]


@pytest.mark.skipif(os.path.exists(os.path.join(ROOT, ".env")), reason=".env names the live database")
def test_every_step_runs_without_a_database_address(step, monkeypatch):
    monkeypatch.delenv("DATABASE_URL")
    daily.run([(step("one"), 1), (step("two"), 1)])
    assert step.ran() == ["one", "two"]


def test_every_step_runs_when_the_database_refuses(step, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:%d/none" % closed_port())
    daily.run([(step("one"), 1), (step("two"), 1)])
    assert step.ran() == ["one", "two"]


def test_a_database_that_never_answers_does_not_hold_up_the_update(step, monkeypatch, silent_port):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:%d/none" % silent_port)
    assert ends_within(90, [(step("one"), 1)])
    assert step.ran() == ["one"]


@needs_db
def test_every_step_runs_without_the_table(step, monkeypatch):
    options = urllib.parse.quote("-c search_path=no_such_schema")
    monkeypatch.setenv("DATABASE_URL", TEST_DB + ("&" if "?" in TEST_DB else "?") + "options=" + options)
    daily.run([(step("one"), 1), (step("two"), 1)])
    assert step.ran() == ["one", "two"]


@needs_db
def test_every_step_runs_when_the_database_drops_the_connection_midway(step, record):
    drop = ("import os, psycopg\n"
            "with psycopg.connect(os.environ['DATABASE_URL']) as conn:\n"
            "    conn.execute(\"SELECT pg_terminate_backend(pid) FROM pg_stat_activity \"\n"
            "                 \"WHERE query ILIKE '%update_runs%' AND pid <> pg_backend_pid()\")")
    daily.run([(step("drops", drop), 1), (step("later"), 1)])
    assert step.ran() == ["drops", "later"]
