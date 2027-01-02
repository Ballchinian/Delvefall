#the stub finds no card, so a 200 is the cache and a 404 is not

import time

import pytest

import app
from logic import card_pages
from views.search import CARD_PAGE_MAX, CARD_PAGE_TTL, _card_pages
import seed
from conftest import needs_db


@pytest.fixture(autouse=True)
def _empty_cache():
    _card_pages.clear()
    card_pages.forget_cards()
    yield
    _card_pages.clear()
    card_pages.forget_cards()


def store(name, cur="usd", html="<cached page>", age=0):
    _card_pages[(name, cur)] = {"at": time.time() - age, "html": html}


def get(url):
    return app.app.test_client().get(url)


@pytest.fixture
def sol_ring_is_known(monkeypatch):
    known = dict(card_pages._cards, names={"sol-ring": "Sol Ring"})
    monkeypatch.setattr(card_pages, "cards", lambda ttl=0: known)


@pytest.mark.usefixtures("sol_ring_is_known")
class TestWhatTheCacheAnswers:
    def test_the_bare_url_is_served_from_it(self):
        store("Sol Ring")
        r = get("/cards/sol-ring")
        assert r.status_code == 200
        assert "<cached page>" in r.get_data(as_text=True)

    def test_a_filtered_url_is_not_served_the_unfiltered_page(self):
        store("Sol Ring")
        assert get("/cards/sol-ring?colors=R").status_code == 404

    def test_a_picked_line_is_not_served_the_whole_card(self):
        store("Sol Ring")
        assert get("/cards/sol-ring?lines=0").status_code == 404

    def test_another_currency_is_not_served_the_dollar_page(self):
        store("Sol Ring", "usd")
        assert get("/cards/sol-ring?cur=gbp").status_code == 404

    def test_the_currency_cookie_picks_the_entry_the_url_does_not(self):
        store("Sol Ring", "gbp", html="<pounds>")
        client = app.app.test_client()
        client.set_cookie("cur", "gbp")
        assert "<pounds>" in client.get("/cards/sol-ring").get_data(as_text=True)

    def test_a_stale_entry_is_not_served(self):
        store("Sol Ring", age=CARD_PAGE_TTL + 1)
        assert get("/cards/sol-ring").status_code == 404

    def test_an_entry_just_inside_the_hour_still_is(self):
        store("Sol Ring", age=CARD_PAGE_TTL - 5)
        assert get("/cards/sol-ring").status_code == 200


@pytest.mark.usefixtures("sol_ring_is_known")
class TestTheHeadersACardPageCarries:
    def test_it_says_how_long_it_is_good_for(self):
        store("Sol Ring")
        assert get("/cards/sol-ring").headers["Cache-Control"] == \
            "public, max-age=" + str(CARD_PAGE_TTL)

    def test_it_varies_on_the_cookie(self):
        #the currency is a cookie
        store("Sol Ring")
        assert "Cookie" in get("/cards/sol-ring").headers["Vary"]

    def test_the_etag_answers_a_conditional_request_with_a_304(self):
        store("Sol Ring")
        tag = get("/cards/sol-ring").headers["ETag"]
        r = app.app.test_client().get("/cards/sol-ring", headers={"If-None-Match": tag})
        assert r.status_code == 304
        assert not r.get_data()

    def test_a_card_that_matches_nothing_is_not_cacheable(self):
        r = get("/cards/zzqqxx")
        assert r.status_code == 404
        assert "Cache-Control" not in r.headers


class TestWhatGetsStored:
    pytestmark = needs_db

    @pytest.fixture(autouse=True)
    def _always_seeded(self, seeded):
        return seeded

    def test_the_canonical_spelling_is_stored_and_read_back(self):
        assert get("/cards/fixture-anchor").status_code == 200
        assert ("Fixture Anchor", "usd") in _card_pages

    def test_a_filtered_page_is_not_stored(self):
        assert get("/cards/fixture-anchor?colors=U").status_code == 200
        assert _card_pages == {}

    def test_the_cache_cannot_grow_past_its_cap(self):
        for i in range(CARD_PAGE_MAX + 20):
            store("filler " + str(i))
        get("/cards/fixture-anchor")
        assert len(_card_pages) <= CARD_PAGE_MAX
