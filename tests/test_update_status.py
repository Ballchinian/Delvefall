from datetime import datetime, timedelta, timezone

import pytest

from conftest import needs_db
from logic.update_runs import read_updates

pytestmark = needs_db

#fixed, so a reader that uses the clock instead of the time it is given goes wrong
NOW = datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc)
SECOND = timedelta(seconds=1)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)


@pytest.fixture
def page():
    import db
    with db.pool.connection() as conn:
        conn.execute("DELETE FROM update_runs")
        conn.execute("DELETE FROM meta WHERE key = 'scryfall_updated_at'")
        yield Page(conn)
        #puts back what the test inserted and deleted
        conn.rollback()


class Page:
    def __init__(self, conn):
        self.conn = conn

    def ran(self, ago, took=None, step="", failure=None):
        started = NOW - ago
        finished = None if took is None else started + took
        self.conn.execute("INSERT INTO update_runs (started_at, finished_at, step, failure) "
                          "VALUES (%s, %s, %s, %s)", (started, finished, step, failure))
        return started

    def read(self):
        return read_updates(self.conn, NOW)


def test_only_the_newest_ten_runs_are_listed_newest_first(page):
    hours = [3, 11, 1, 7, 9, 2, 5, 10, 4, 8, 6]
    for h in hours:
        page.ran(h * HOUR, took=MINUTE)
    assert [run["started"] for run in page.read()["runs"]] == [NOW - h * HOUR for h in range(1, 11)]


@pytest.mark.parametrize("ago, took, failure, state", [
    (48 * HOUR, 6 * HOUR, None, "worked"),
    (48 * HOUR, MINUTE, "ValueError: bad file", "failed"),
    (5 * HOUR - SECOND, None, None, "running"),
    (5 * HOUR, None, None, "stopped"),
])
def test_the_state_of_a_run(page, ago, took, failure, state):
    page.ran(ago, took=took, failure=failure)
    assert page.read()["runs"][0]["state"] == state


def test_a_failed_run_shows_its_step_reason_and_whole_minutes(page):
    page.ran(3 * HOUR, took=75 * MINUTE, step="ingest.tags", failure="ValueError: bad file")
    run, = page.read()["runs"]
    assert (run["step"], run["failure"], run["minutes"]) == ("ingest.tags", "ValueError: bad file", 75)
    assert isinstance(run["minutes"], int)


def test_an_unfinished_run_has_no_minutes(page):
    page.ran(HOUR, step="ingest.tags")
    assert page.read()["runs"][0]["minutes"] is None


def test_the_last_good_update_is_found_behind_more_than_ten_failures(page):
    page.ran(400 * HOUR, took=MINUTE)
    good = page.ran(300 * HOUR, took=20 * MINUTE)
    for h in range(1, 13):
        page.ran(h * HOUR, took=MINUTE, failure="ValueError: bad file")
    assert page.read()["last_good"] == good + 20 * MINUTE


def test_failed_and_unfinished_runs_are_never_the_last_good_update(page):
    page.ran(2 * HOUR, took=MINUTE, failure="ValueError: bad file")
    page.ran(HOUR)
    assert page.read()["last_good"] is None


def test_a_table_without_runs_is_empty_and_overdue(page):
    updates = page.read()
    assert (updates["runs"], updates["last_good"], updates["overdue"]) == ([], None, True)


@pytest.mark.parametrize("ago, overdue", [(25 * HOUR - SECOND, False), (25 * HOUR + SECOND, True)])
def test_updates_are_overdue_once_no_run_started_for_25_hours(page, ago, overdue):
    page.ran(ago, took=MINUTE, failure="ValueError: bad file")
    assert page.read()["overdue"] is overdue


def test_the_card_data_date_is_the_text_kept_in_meta(page):
    page.conn.execute("INSERT INTO meta (key, value) VALUES ('scryfall_updated_at', %s)",
                      ("2026-03-10T09:05:12.345+00:00",))
    assert page.read()["cards_from"] == "2026-03-10T09:05:12.345+00:00"


def test_the_card_data_date_is_none_before_any_card_file(page):
    assert page.read()["cards_from"] is None
