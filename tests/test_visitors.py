import datetime

import pytest

import app
import db
import visitors
from visitors import (ACT_ENDPOINTS, CRAWL_ENDPOINTS, PAGE_ENDPOINTS, signal_for,
                      ua_lies, usage_row)
from conftest import needs_db

DAY = datetime.date(2026, 9, 14)

#the rollup only takes finished days
SEEDED = datetime.date(2019, 5, 4)
SEEDED_B = datetime.date(2019, 5, 5)

CHROME = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/141.0.0.0 Safari/537.36")
BROWSER_HEADERS = {"User-Agent": CHROME, "Sec-Fetch-Dest": "document",
                   "Accept-Language": "en-GB,en;q=0.9"}


def kind_of(path, method="GET", **headers):
    with app.app.test_request_context(path, method=method, headers=headers):
        return signal_for()


def counts(uniques, bots=0, suspect=0, acted=0, rendered=0):
    return {"uniques": uniques, "bots": bots, "suspect_n": suspect,
            "acted_n": acted, "rendered_n": rendered}


class TestTheCountedNamesAreReal:
    def test_every_name_the_counter_watches_is_a_route(self):
        #a renamed route goes on working and stops being counted
        known = {rule.endpoint for rule in app.app.url_map.iter_rules()}
        for name in PAGE_ENDPOINTS | ACT_ENDPOINTS | CRAWL_ENDPOINTS:
            assert name in known, name + " is counted and is not a route"


class TestWhatARequestCountsAs:
    def test_a_page_is_the_gate(self):
        assert kind_of("/search?q=Sol+Ring") == "html"

    def test_a_head_is_nobody(self):
        #link checkers send HEAD
        assert kind_of("/suggest?q=so", method="HEAD") is None

    def test_the_font_is_the_render(self):
        #a script that never draws the page does not fetch it
        assert kind_of("/static/fonts/YoungSerif.woff2?v=1a2b3c4d") == "font"

    def test_the_stylesheet_says_nothing(self):
        #its address changes on every deploy
        assert kind_of("/static/css/site.css?v=1a2b3c4d") is None

    def test_a_suggestion_is_an_action(self):
        assert kind_of("/suggest?q=so") == "act"

    def test_a_pasted_decklist_is_an_action(self):
        assert kind_of("/deck/open", method="POST") == "act"

    def test_the_swap_tools_own_fetch_is_not_an_action(self):
        #swap.js posts this as the page loads
        assert kind_of("/deck/swap/cards", method="POST") is None

    def test_robots_txt_is_what_a_crawler_reads(self):
        assert kind_of("/robots.txt") == "crawl"

    def test_a_url_that_does_not_exist_is_nobody(self):
        assert kind_of("/wp-login.php") is None


class TestTheHeaderCheck:
    def lies(self, **headers):
        with app.app.test_request_context("/", headers=headers):
            return ua_lies()

    def test_a_browser_sending_what_browsers_send_is_believed(self):
        assert self.lies(**BROWSER_HEADERS) is False

    @pytest.mark.parametrize("missing", ["Sec-Fetch-Dest", "Accept-Language"])
    def test_a_chrome_string_without_a_header_browsers_send_is_a_lie(self, missing):
        assert self.lies(**{k: v for k, v in BROWSER_HEADERS.items() if k != missing}) is True

    def test_a_client_that_claims_nothing_is_not_lying(self):
        #curl never claimed to be a browser
        assert self.lies(**{"User-Agent": "curl/8.4.0"}) is False


class TestTheDayRow:
    def test_the_four_columns_divide_the_day(self):
        row = usage_row(DAY, counts(30, bots=12, suspect=6, acted=3, rendered=5), True, True)
        assert row["acted"] + row["rendered"] + row["unproven"] + row["suspect"] == 30
        assert row["unproven"] == 16

    def test_a_suspect_is_kept_out_of_both_ends_of_the_range(self):
        row = usage_row(DAY, counts(30, suspect=6, acted=3, rendered=5), True, True)
        assert row["floor"] == 3
        assert row["ceiling"] == 24

    def test_a_day_from_before_the_flags_offers_a_ceiling_and_no_floor(self):
        row = usage_row(DAY, counts(34, bots=29), True, False)
        assert row["ceiling"] == 34
        assert row["bots"] == 29
        assert "floor" not in row


@needs_db
class TestTheRollup:
    @pytest.fixture(autouse=True)
    def clean(self):
        visitors._visit = {"day": None, "salt": None}
        visitors._visit_memo = {"day": None, "kinds": {}}
        yield
        with db.pool.connection() as conn:
            for day in (SEEDED, SEEDED_B, visitors._utc_day()):
                conn.execute("DELETE FROM visit_seen WHERE day = %s", (day,))
                conn.execute("DELETE FROM visit_daily WHERE day = %s", (day,))
                conn.execute("DELETE FROM visit_salt WHERE day = %s", (day,))
            conn.commit()

    def seen(self, conn, day, token, **flags):
        row = dict(bot=False, html=True, font=False, act=False, crawl=False, lies=False)
        row.update(flags)
        conn.execute("""INSERT INTO visit_seen (day, token, bot, html, font, act, crawl, lies)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                     (day, token, row["bot"], row["html"], row["font"], row["act"],
                      row["crawl"], row["lies"]))

    def rolled(self, day):
        visitors.todays_salt()
        with db.pool.connection() as conn:
            return conn.execute("SELECT * FROM visit_daily WHERE day = %s", (day,)).fetchone()

    def test_a_visitor_lands_in_one_column_and_the_strongest_doubt_wins(self):
        with db.pool.connection() as conn:
            self.seen(conn, SEEDED, "person", font=True, act=True)
            self.seen(conn, SEEDED, "reader", font=True)
            self.seen(conn, SEEDED, "quiet")
            self.seen(conn, SEEDED, "sitemap-reader", crawl=True)
            #a script can call /suggest
            self.seen(conn, SEEDED, "liar", font=True, act=True, lies=True)
            self.seen(conn, SEEDED, "declared", bot=True, font=True, act=True)
            conn.commit()
        row = self.rolled(SEEDED)
        assert row["uniques"] == 5
        assert row["bots"] == 1
        assert row["suspect_n"] == 2
        assert row["acted_n"] == 1
        assert row["rendered_n"] == 1

    def test_a_visitor_that_never_loaded_a_page_is_not_one_of_the_days_people(self):
        #a link preview, and a read of robots.txt
        with db.pool.connection() as conn:
            self.seen(conn, SEEDED_B, "reader", font=True, act=True)
            self.seen(conn, SEEDED_B, "share-image", html=False, font=True)
            self.seen(conn, SEEDED_B, "robots-only", html=False, crawl=True)
            conn.commit()
        row = self.rolled(SEEDED_B)
        assert row["uniques"] == 1
        assert row["suspect_n"] == 0

    def test_a_row_written_after_its_day_was_taken_changes_nothing(self):
        #a request that straddles midnight
        with db.pool.connection() as conn:
            self.seen(conn, SEEDED, "person", font=True, act=True)
            self.seen(conn, SEEDED, "reader", font=True)
            conn.commit()
        assert self.rolled(SEEDED)["uniques"] == 2
        visitors._visit = {"day": None, "salt": None}
        with db.pool.connection() as conn:
            self.seen(conn, SEEDED, "straddler")
            conn.commit()
        row = self.rolled(SEEDED)
        assert (row["uniques"], row["acted_n"], row["rendered_n"]) == (2, 1, 1)
        with db.pool.connection() as conn:
            assert conn.execute("SELECT count(*) AS n FROM visit_seen WHERE day = %s",
                                (SEEDED,)).fetchone()["n"] == 0

    def test_a_visitors_kinds_gather_into_one_row(self):
        headers = dict(BROWSER_HEADERS, **{"X-Forwarded-For": "203.0.113.9"})
        for path in ("/search?q=Sol+Ring", "/static/fonts/YoungSerif.woff2", "/suggest?q=so"):
            with app.app.test_request_context(path, headers=headers):
                visitors.count_visit()
        token = visitors.visitor_token("203.0.113.9")
        with db.pool.connection() as conn:
            row = conn.execute("SELECT * FROM visit_seen WHERE day = %s AND token = %s",
                               (visitors._utc_day(), token)).fetchone()
        assert (row["html"], row["font"], row["act"]) == (True, True, True)
        assert row["lies"] is False


SECRET = "only cloudflare and the site know this"
VISITOR = "203.0.113.9"
#what railway sees when cloudflare passes a request on, or when anyone calls from a cloudflare worker
CLOUDFLARE = "172.64.0.5"


def address(monkeypatch, secret=SECRET, **headers):
    monkeypatch.setattr(visitors, "ORIGIN_SECRET", secret)
    headers.setdefault("X-Forwarded-For", CLOUDFLARE)
    with app.app.test_request_context("/", headers=headers):
        return visitors.client_ip()


class TestWhoseAddressItIs:
    def test_with_the_secret_it_is_the_visitor_cloudflare_names(self, monkeypatch):
        assert address(monkeypatch, **{"X-Origin-Secret": SECRET, "CF-Connecting-IP": VISITOR}) == VISITOR

    @pytest.mark.parametrize("sent", [{}, {"X-Origin-Secret": ""}, {"X-Origin-Secret": "a guess"},
                                      {"X-Origin-Secret": "caf\u00e9"}])
    def test_without_it_a_named_visitor_is_not_believed(self, monkeypatch, sent):
        assert address(monkeypatch, **{"CF-Connecting-IP": VISITOR}, **sent) == CLOUDFLARE

    @pytest.mark.parametrize("sent", [{}, {"X-Origin-Secret": ""}, {"X-Origin-Secret": "a guess"}])
    def test_with_no_secret_set_nobody_is_believed(self, monkeypatch, sent):
        assert address(monkeypatch, secret="", **{"CF-Connecting-IP": VISITOR}, **sent) == CLOUDFLARE

    def test_the_secret_with_no_visitor_named_falls_back(self, monkeypatch):
        assert address(monkeypatch, **{"X-Origin-Secret": SECRET}) == CLOUDFLARE

    def test_one_ipv6_connection_cannot_pass_for_many(self, monkeypatch):
        #a provider hands one home a whole /64, 18 quintillion addresses
        def named(ip):
            return address(monkeypatch, **{"X-Origin-Secret": SECRET, "CF-Connecting-IP": ip})
        home = named("2001:db8:1:2::1")
        assert home == named("2001:db8:1:2:ffff:ffff:ffff:ffff")
        assert home != named("2001:db8:1:3::1")
