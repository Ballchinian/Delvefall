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


def page(owner):
    return owner.get("/admin", base_url=HTTPS).get_data(as_text=True)


def test_reports_come_before_the_visitor_table(owner, report):
    report("Waiting Card")
    html = page(owner)
    assert html.index("Waiting Card") < html.index("Daily visitors")


def test_every_report_button_names_its_report(owner, report):
    ids = [report("Same Card"), report("Same Card"), report("Same Card", "accepted")]
    forms = re.findall(r'<form method="post" action="/admin/act".*?</form>', page(owner), re.S)
    named = [re.sub(r"<[^>]+>", "", f).split() for f in forms if any('value="%d"' % i in f for i in ids)]
    assert len(named) == 6
    assert len({" ".join(words) for words in named}) == 6
