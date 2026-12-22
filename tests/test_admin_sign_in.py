import os
import re
import subprocess
import sys
import time
from email.utils import parsedate_to_datetime
from http.cookies import SimpleCookie
from types import SimpleNamespace
from urllib.parse import urljoin, urlsplit

import itsdangerous
import pytest

import app
import db
from conftest import ROOT, _Connection
from views import admin_sign_in

HTTPS = "https://localhost"
PASSWORD = "correct-horse-battery-9"
HOME = "203.0.113.7"
ELSEWHERE = "198.51.100.20"
ARCHIVE = {"id": "1", "action": "archived"}
MINUTE = 60
DAY = 86400


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    #monotonic can start near zero on a fresh machine
    clock = SimpleNamespace(now=10.0, monotonic=lambda: clock.now)
    monkeypatch.setattr(admin_sign_in, "ADMIN_KEY", PASSWORD)
    monkeypatch.setattr(admin_sign_in, "time", clock)
    monkeypatch.setattr(app.app, "secret_key", "a fixed signing key")
    admin_sign_in._wrong.clear()
    return clock


@pytest.fixture
def client():
    return app.app.test_client()


@pytest.fixture
def owner(client):
    assert goes_to(sign_in(client), "/admin")
    return client


def get(client, path):
    return client.get(path, base_url=HTTPS)


def post(client, path, data=None, **kwargs):
    return client.post(path, base_url=HTTPS, data=data or {}, **kwargs)


def sign_in(client, password=PASSWORD, forwarded=HOME):
    return post(client, "/admin/sign-in", {"password": password},
                headers={"X-Forwarded-For": forwarded})


def goes_to(response, path):
    return response.status_code in (302, 303) and urlsplit(response.location).path == path


def is_signed_in(client, **kwargs):
    return goes_to(post(client, "/admin/act", ARCHIVE, **kwargs), "/admin")


def fail(client, times, forwarded=HOME):
    for _ in range(times):
        assert sign_in(client, "wrong", forwarded).status_code == 401


def password_forms(response):
    forms = re.findall(r"<form\b.*?</form>", response.get_data(as_text=True), re.S)
    return [form for form in forms if 'type="password"' in form]


def attributes(tag, markup):
    return [dict(re.findall(r'([\w-]+)="([^"]*)"', found))
            for found in re.findall("<" + tag + r"\b([^>]*)>", markup)]


def session_cookie(response):
    name = app.app.config["SESSION_COOKIE_NAME"]
    for header in response.headers.getlist("Set-Cookie"):
        cookie = SimpleCookie(header)
        if name in cookie:
            return cookie[name]
    return None


def accepts(value):
    #a client with no jar, so the cookie is sent exactly as given
    client = app.app.test_client(use_cookies=False)
    cookie = app.app.config["SESSION_COOKIE_NAME"] + "=" + value
    return is_signed_in(client, headers={"Cookie": cookie})


class TestSignedOutNothingOpens:
    def test_the_admin_page_redirects_to_the_sign_in_page(self, client):
        assert goes_to(get(client, "/admin"), "/admin/sign-in")

    @pytest.mark.parametrize("form", [ARCHIVE, {}, {"id": "x", "action": "nonsense"}])
    def test_any_post_to_act_redirects_to_the_sign_in_page(self, client, form):
        assert goes_to(post(client, "/admin/act", form), "/admin/sign-in")

    def test_a_signed_out_post_changes_nothing(self, client, monkeypatch):
        ran = []
        class Recording(_Connection):
            def execute(self, sql, *args, **kwargs):
                ran.append(str(sql))
                return super().execute(sql, *args, **kwargs)

        monkeypatch.setattr(db.pool, "connection", lambda timeout=None: Recording())
        post(client, "/admin/act", ARCHIVE)
        assert not [sql for sql in ran if "feedback" in sql]
        #the same post signed in, so the check above is known to see a write
        sign_in(client)
        post(client, "/admin/act", ARCHIVE)
        assert [sql for sql in ran if "feedback" in sql]

    def test_the_password_in_the_address_opens_nothing(self, client):
        assert goes_to(get(client, "/admin?key=" + PASSWORD), "/admin/sign-in")
        assert goes_to(post(client, "/admin/act?key=" + PASSWORD, ARCHIVE), "/admin/sign-in")
        assert not is_signed_in(client)


class TestThePassword:
    def test_the_page_has_one_labelled_password_field_that_posts_to_itself(self, client):
        [form] = password_forms(get(client, "/admin/sign-in"))
        [field] = [i for i in attributes("input", form) if i.get("type") == "password"]
        assert field["name"] == "password"
        assert field["autocomplete"] == "current-password"
        assert re.search('<label[^>]*for="' + field["id"] + r'"[^>]*>\s*[^<\s]', form)
        [opening] = attributes("form", form)
        assert opening["method"].lower() == "post"
        assert urljoin("/admin/sign-in", opening.get("action", "")) == "/admin/sign-in"

    def test_it_is_in_no_address_cookie_or_page(self, client):
        r = sign_in(client)
        reader = app.app.session_interface.get_signing_serializer(app.app)
        assert PASSWORD not in str(r.headers)
        assert PASSWORD not in str(reader.loads(session_cookie(r).value))
        fail(client, 5)
        assert PASSWORD not in sign_in(client).get_data(as_text=True)

    @pytest.mark.parametrize("form", [
        {"password": "wrong"}, {}, {"password": ""}, {"password": "p\u00e4ssw\u00f6rd\u2603"},
        {"password": PASSWORD[:-1]}, {"password": PASSWORD + " "}, {"password": PASSWORD.upper()},
        {"key": PASSWORD}])
    def test_anything_else_answers_401_with_the_form_and_an_alert(self, client, form):
        r = post(client, "/admin/sign-in", form)
        assert r.status_code == 401
        assert len(password_forms(r)) == 1
        assert re.search(r'role="alert"[^>]*>\s*(<[^>]+>\s*)*[^<\s]', r.get_data(as_text=True))
        assert not is_signed_in(client)

    def test_it_does_not_count_when_sent_in_the_address(self, client):
        assert post(client, "/admin/sign-in?password=" + PASSWORD).status_code == 401
        assert not is_signed_in(client)

    def test_without_one_set_every_admin_address_is_a_404(self, owner, monkeypatch):
        monkeypatch.setattr(admin_sign_in, "ADMIN_KEY", "")
        for client in (owner, app.app.test_client()):
            assert get(client, "/admin").status_code == 404
            assert get(client, "/admin/sign-in").status_code == 404
            for path in ("/admin/act", "/admin/sign-in", "/admin/sign-out"):
                assert post(client, path, ARCHIVE).status_code == 404, path

    def test_without_one_set_an_empty_one_never_signs_in(self, client, monkeypatch):
        monkeypatch.setattr(admin_sign_in, "ADMIN_KEY", "")
        assert sign_in(client, "").status_code == 404
        monkeypatch.setattr(admin_sign_in, "ADMIN_KEY", PASSWORD)
        assert not is_signed_in(client)


class TestTheSession:
    def test_the_cookie_is_locked_down_to_the_admin_pages(self, client):
        cookie = session_cookie(sign_in(client))
        assert cookie["httponly"] and cookie["secure"]
        assert cookie["samesite"] == "Lax"
        assert cookie["path"] == "/admin"

    def test_the_browser_is_told_to_keep_it_for_30_days(self, client):
        cookie = session_cookie(sign_in(client))
        left = parsedate_to_datetime(cookie["expires"]).timestamp() - time.time()
        assert abs(left - 30 * DAY) < MINUTE

    def test_it_is_accepted_for_30_days_and_no_longer(self, client, monkeypatch):
        value = session_cookie(sign_in(client)).value
        real = itsdangerous.TimestampSigner.get_timestamp
        for days, accepted in ((29, True), (31, False)):
            monkeypatch.setattr(itsdangerous.TimestampSigner, "get_timestamp",
                                lambda signer, days=days: real(signer) + days * DAY)
            assert accepts(value) is accepted, days

    def test_an_altered_or_made_up_one_does_not_sign_in(self, client):
        value = session_cookie(sign_in(client)).value
        assert accepts(value)
        unsigned = value.rsplit(".", 2)[0]
        for forged in (value[:4].swapcase() + value[4:], value[:-10] + value[-10:].swapcase(),
                       unsigned, unsigned + "..", "made-up", ""):
            assert not accepts(forged), forged

    def test_one_signed_with_another_key_does_not_sign_in(self, owner, monkeypatch):
        monkeypatch.setattr(app.app, "secret_key", "another signing key")
        assert not is_signed_in(owner)

    def test_a_post_signs_out_and_redirects_to_the_sign_in_page(self, owner):
        assert goes_to(post(owner, "/admin/sign-out"), "/admin/sign-in")
        assert not is_signed_in(owner)

    def test_a_get_does_not_sign_out(self, owner):
        assert get(owner, "/admin/sign-out").status_code == 405
        assert is_signed_in(owner)

    def test_a_restart_with_the_same_password_keeps_the_same_key(self):
        #a new process, because python salts hash() in each one
        code = "import conftest, app; print(repr(app.app.secret_key))"
        env = dict(os.environ, ADMIN_KEY=PASSWORD, TEST_DATABASE_URL="")
        out = subprocess.run([sys.executable, "-B", "-c", code], env=env, text=True,
                             cwd=os.path.join(ROOT, "tests"), capture_output=True, check=True)
        assert out.stdout.splitlines()[-1] == repr(admin_sign_in.signing_key(PASSWORD))

    def test_the_key_differs_by_password_and_never_contains_it(self):
        keys = [admin_sign_in.signing_key(p) for p in (PASSWORD, PASSWORD + "0")]
        assert keys[0] != keys[1]
        assert PASSWORD not in str(keys[0])


class TestWrongPasswordsAreLimited:
    def test_the_sixth_try_is_refused_even_with_the_right_password(self, client):
        fail(client, 5)
        assert sign_in(client, "wrong").status_code == 429
        assert sign_in(client).status_code == 429
        assert not is_signed_in(client)

    def test_only_the_last_forwarded_address_is_counted(self, client):
        #the client can write every entry but the last
        for n in range(5):
            fail(client, 1, "192.0.2." + str(n) + ", " + HOME)
        assert sign_in(client, forwarded="192.0.2.99, " + HOME).status_code == 429
        assert goes_to(sign_in(client, forwarded=HOME + ", " + ELSEWHERE), "/admin")

    def test_without_the_header_the_connecting_address_is_counted(self, client):
        def attempt(password, address):
            return post(client, "/admin/sign-in", {"password": password},
                        environ_overrides={"REMOTE_ADDR": address})
        for _ in range(5):
            attempt("wrong", HOME)
        assert attempt(PASSWORD, HOME).status_code == 429
        assert goes_to(attempt(PASSWORD, ELSEWHERE), "/admin")

    def test_it_opens_15_minutes_after_the_first_wrong_try(self, client, clock):
        start = clock.now
        fail(client, 1)
        clock.now = start + 10 * MINUTE
        fail(client, 4)
        clock.now = start + 15 * MINUTE - 1
        assert sign_in(client).status_code == 429
        clock.now = start + 15 * MINUTE
        assert goes_to(sign_in(client), "/admin")

    def test_wrong_tries_older_than_15_minutes_do_not_add_up(self, client, clock):
        fail(client, 4)
        clock.now += 15 * MINUTE + 1
        fail(client, 1)
        assert goes_to(sign_in(client), "/admin")

    def test_a_right_password_clears_the_count(self, client):
        fail(client, 4)
        sign_in(client)
        fail(client, 4)
        assert goes_to(sign_in(client), "/admin")


class TestCaching:
    def test_no_admin_response_is_stored(self, client, monkeypatch):
        monkeypatch.setitem(app.app.view_functions, "admin.admin", lambda: "the admin page")
        responses = [get(client, "/admin/sign-in"), post(client, "/admin/act", ARCHIVE),
                     sign_in(client, "wrong"), sign_in(client), get(client, "/admin"),
                     get(client, "/admin/sign-out"), get(client, "/admin/nothing-here"),
                     post(client, "/admin/sign-out"), get(client, "/admin")]
        fail(client, 5)
        responses.append(sign_in(client))
        monkeypatch.setattr(admin_sign_in, "ADMIN_KEY", "")
        responses.append(get(client, "/admin"))
        for r in responses:
            assert r.cache_control.no_store, (r.request.path, r.status_code)

    def test_other_pages_are_left_alone(self, owner):
        for client in (owner, app.app.test_client()):
            r = get(client, "/privacy")
            assert r.status_code == 200
            assert not r.cache_control.no_store
            assert session_cookie(r) is None
