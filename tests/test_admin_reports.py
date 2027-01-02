import re

import pytest

import app
from conftest import needs_db
from views import admin_sign_in

pytestmark = needs_db

HTTPS = "https://localhost"
CARD = "00000000-0000-4000-8000-00000000abcd"


@pytest.fixture
def owner(monkeypatch):
    monkeypatch.setattr(admin_sign_in, "ADMIN_KEY", "a-test-password")
    monkeypatch.setattr(app.app, "secret_key", "a fixed signing key")
    admin_sign_in._wrong.clear()
    client = app.app.test_client()
    client.post("/admin/sign-in", base_url=HTTPS, data={"password": "a-test-password"})
    return client


@pytest.fixture
def report():
    import db

    def add(name, status="pending"):
        with db.pool.connection() as conn:
            return conn.execute("""INSERT INTO feedback (kind, anchor_id, anchor_name, tag, status)
                                   VALUES ('tag', %s, %s, 'ramp', %s) RETURNING id""",
                                (CARD, name, status)).fetchone()["id"]

    yield add
    with db.pool.connection() as conn:
        conn.execute("DELETE FROM feedback WHERE anchor_id = %s", (CARD,))


@pytest.fixture
def latest_update():
    import db

    def add(failure):
        with db.pool.connection() as conn:
            conn.execute("""INSERT INTO update_runs (finished_at, step, failure)
                            VALUES (now(), 'fixture', %s)""", (failure,))

    yield add
    with db.pool.connection() as conn:
        conn.execute("DELETE FROM update_runs WHERE step = 'fixture'")


def page(owner):
    return owner.get("/admin", base_url=HTTPS).get_data(as_text=True)


def act(owner, fid, action):
    assert owner.post("/admin/act", base_url=HTTPS, data={"id": fid, "action": action}).status_code == 302


def section(html, title):
    parts = re.split(r"<h2[^>]*>", html)
    return next((p for p in parts if p.startswith(title)), "")


def order(text, names):
    return sorted((n for n in names if n in text), key=text.index)


@pytest.mark.parametrize("status, action, home", [
    ("pending", "rejected", "Pending"), ("accepted", "archived", "Accepted")])
def test_a_report_taken_off_the_page_can_be_put_back_where_it_was(owner, report, status, action, home):
    fid = report("Mistaken Click", status)
    act(owner, fid, action)
    decided = section(page(owner), "Recently decided")
    assert "Mistaken Click" not in section(page(owner), home)
    assert "Mistaken Click" in decided and action in decided
    form = next(f for f in re.findall(r"<form.*?</form>", decided, re.S) if 'value="%d"' % fid in f)
    act(owner, fid, re.search(r'name="action" value="(\w+)"', form).group(1))
    assert "Mistaken Click" in section(page(owner), home)
    assert "Mistaken Click" not in section(page(owner), "Recently decided")


def test_the_ten_latest_decisions_are_listed_newest_decision_first(owner, report):
    ids = {"Card %02d." % n: report("Card %02d." % n) for n in range(11)}
    decided = ["Card %02d." % n for n in (5, 3, 9, 0, 7, 1, 10, 2, 8, 4, 6)]
    for name in decided:
        act(owner, ids[name], "rejected")
    assert order(section(page(owner), "Recently decided"), ids) == decided[:0:-1]


def test_a_report_decided_before_dates_were_kept_comes_after_dated_ones(owner, report):
    report("Undated", "rejected")
    act(owner, report("Dated"), "rejected")
    assert order(section(page(owner), "Recently decided"), ["Undated", "Dated"]) == ["Dated", "Undated"]


def test_the_page_reads_visitors_then_reports_then_updates(owner, report):
    report("Waiting Card")
    html = page(owner)
    parts = ["Daily visitors", "Waiting Card", "<h2>Nightly update"]
    assert order(html, parts) == parts


@pytest.mark.parametrize("failure, warned", [("ValueError: bad file", True), (None, False)])
def test_only_a_failed_update_is_shown_above_the_visitors(owner, latest_update, failure, warned):
    latest_update(failure)
    above = page(owner).split("Daily visitors")[0]
    assert ("The last update failed" in above and "ValueError: bad file" in above) is warned
    assert ('class="ui-message"' in above) is warned


def test_every_report_button_names_its_report(owner, report):
    ids = [report("Same Card"), report("Same Card"), report("Same Card", "accepted"), report("Same Card", "rejected")]
    forms = re.findall(r'<form method="post" action="/admin/act".*?</form>', page(owner), re.S)
    named = [re.sub(r"<[^>]+>", "", f).split() for f in forms if any('value="%d"' % i in f for i in ids)]
    assert len(named) == 7
    assert len({" ".join(words) for words in named}) == 7
