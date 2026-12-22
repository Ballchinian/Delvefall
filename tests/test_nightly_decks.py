import contextlib
import datetime

import pytest

from nightly import MTGJSON, night

DECK_LIST = MTGJSON + "DeckList.json"
STRANGER = "00000000-0000-4000-8000-000000000001"


def row(oid, count=1):
    return {"count": count, "identifiers": {"scryfallOracleId": oid}}


def deck(name, main, commander=(), kind="Commander Deck", source="https://wizards.test/article"):
    return {"name": name, "code": "C13", "releaseDate": "2013-11-01", "type": kind, "source": source,
            "commander": list(commander), "mainBoard": list(main)}


def file_url(slug):
    return MTGJSON + "decks/" + slug + ".json"


def slugs(night):
    return {slug for slug, in night.rows("SELECT slug FROM decks")}


def cards_of(night, slug):
    return {oid: (count, commander) for oid, count, commander in night.rows(
        "SELECT oracle_id::text, count, is_commander FROM deck_cards WHERE deck_slug = %s", slug)}


@pytest.fixture
def cards(night):
    night.page("https://wizards.test/article")
    return [night.card("Card %d" % i) for i in range(4)]


@pytest.fixture
def old_deck(night, cards):
    night.serve_decks("v1", {"Old": deck("Old", [row(cards[0])])})
    night.run("decks")
    assert slugs(night) == {"Old"}
    return cards[0]


class TestContents:
    def test_only_commander_decks_are_kept_with_their_details(self, night, cards):
        night.serve_decks("v1", {"MindSeize_C13": deck("Mind Seize", [row(cards[0])]),
                                 "Theme_C13": deck("Theme", [row(cards[1])], kind="Theme Deck")})
        night.run("decks")
        assert night.rows("SELECT slug, name, code, release_date, source FROM decks") == [
            ("MindSeize_C13", "Mind Seize", "C13", datetime.date(2013, 11, 1), "https://wizards.test/article")]

    def test_counts_are_stored_and_added_up_when_a_card_is_in_both_boards(self, night, cards):
        leader, both, forest, _ = cards
        night.serve_decks("v1", {"D": deck("D", [row(both, 2), row(forest, 30)], [row(leader), row(both)])})
        night.run("decks")
        assert cards_of(night, "D") == {leader: (1, True), both: (3, True), forest: (30, False)}

    def test_unknown_cards_are_left_out_without_losing_the_deck(self, night, cards):
        night.serve_decks("v1", {"D": deck("D", [row(STRANGER), row(cards[0])], [row(STRANGER)])})
        night.run("decks")
        assert cards_of(night, "D") == {cards[0]: (1, False)}

    def test_a_collectors_edition_goes_only_when_its_cards_are_the_same(self, night, cards):
        a, b, c, d = cards
        night.serve_decks("v1", {
            "ACollector": deck("Mind Seize Collector's Edition", [row(a)]), "BPlain": deck("Mind Seize", [row(a)]),
            "CPlain": deck("Eternal Bargain", [row(b)]),
            "DCollector": deck("Eternal Bargain Collector's Edition", [row(b)]),
            "EPlain": deck("Power Hungry", [row(c)]),
            "FCollector": deck("Power Hungry Collector's Edition", [row(c), row(d)])})
        night.run("decks")
        assert slugs(night) == {"BPlain", "CPlain", "EPlain", "FCollector"}


class TestSourceLinks:
    def test_only_a_404_or_410_marks_a_link_dead(self, night, cards, monkeypatch):
        import requests
        silent = "https://wizards.test/silent"
        statuses = {"404": False, "410": False, "403": True, "500": True, "200": True}
        decks = {"Silent": deck("Silent", [row(night.card("Silent"))], source=silent)}
        for status in statuses:
            link = "https://wizards.test/" + status
            night.page(link, status=int(status))
            decks[status] = deck("Deck " + status, [row(night.card(status))], source=link)
        answer = night.answer

        def answer_or_nothing(url):
            if url == silent:
                raise requests.ConnectionError("no answer")
            return answer(url)

        monkeypatch.setattr(night, "answer", answer_or_nothing)
        night.serve_decks("v1", decks)
        night.run("decks")
        assert dict(night.rows("SELECT slug, source_ok FROM decks")) == {**statuses, "Silent": True}

    def test_a_dead_link_stays_dead_and_is_not_asked_again(self, night, cards):
        gone = "https://wizards.test/gone"
        night.page(gone, status=404)
        decks = {"D": deck("D", [row(cards[0])], source=gone)}
        night.serve_decks("v1", decks)
        night.run("decks")
        night.page(gone, status=200)
        night.serve_decks("v2", decks)
        night.asked.clear()
        night.run("decks")
        assert file_url("D") in night.asked
        assert gone not in night.asked
        assert night.rows("SELECT source_ok FROM decks") == [(False,)]


class TestVersions:
    def test_only_a_new_version_is_downloaded_and_it_replaces_the_decks(self, night, cards):
        night.serve_decks("v1", {"Gone": deck("Gone", [row(cards[0])]), "Kept": deck("Kept", [row(cards[1])])})
        night.run("decks")
        night.asked.clear()
        night.run("decks")
        assert not {file_url("Gone"), file_url("Kept")} & set(night.asked)
        night.serve_decks("v2", {"Kept": deck("Kept", [row(cards[2], 2)]), "New": deck("New", [row(cards[3])])})
        night.run("decks")
        assert slugs(night) == {"Kept", "New"}
        assert cards_of(night, "Kept") == {cards[2]: (2, False)}


class TestBadNights:
    def test_one_missing_deck_spares_the_others_and_is_tried_again(self, night, cards):
        night.serve_decks("v1", {"Bad": deck("Bad", [row(cards[0])]), "Good": deck("Good", [row(cards[1])])})
        night.fail(file_url("Bad"))
        with contextlib.suppress(Exception, SystemExit):
            night.run("decks")
        assert slugs(night) == {"Good"}
        night.fail(file_url("Bad"), times=0)
        night.run("decks")
        assert slugs(night) == {"Bad", "Good"}

    def test_a_failed_deck_list_fails_the_step_and_keeps_the_decks(self, night, old_deck):
        night.fail(DECK_LIST)
        with pytest.raises((Exception, SystemExit)):
            night.run("decks")
        assert cards_of(night, "Old") == {old_deck: (1, False)}


class TestShortLists:
    @pytest.fixture
    def ten(self, night, cards):
        decks = {"Deck%d" % i: deck("Deck %d" % i, [row(night.card("Only in %d" % i))]) for i in range(10)}
        night.serve_decks("v1", decks)
        night.run("decks")
        assert slugs(night) == set(decks)
        return decks

    def first(self, decks, count):
        return dict(list(decks.items())[:count])

    @pytest.mark.parametrize("left", [0, 8])
    def test_it_fails_the_step_keeps_the_decks_and_is_tried_again(self, night, ten, left):
        night.serve_decks("v2", {**self.first(ten, left), "Theme": deck("Theme", [], kind="Theme Deck")})
        with pytest.raises(SystemExit) as stopped:
            night.run("decks")
        assert stopped.value.code == 1
        assert slugs(night) == set(ten)
        new = {**ten, "New": deck("New", [row(night.card("New"))])}
        night.serve_decks("v2", new)
        night.run("decks")
        assert slugs(night) == set(new)

    def test_most_decks_failing_to_download_keeps_the_old_ones(self, night, ten):
        night.serve_decks("v2", ten)
        for slug in list(ten)[:5]:
            night.fail(file_url(slug))
        with pytest.raises(SystemExit):
            night.run("decks")
        assert slugs(night) == set(ten)

    def test_a_tenth_fewer_is_an_ordinary_night(self, night, ten):
        night.serve_decks("v2", self.first(ten, 9))
        night.run("decks")
        assert slugs(night) == set(self.first(ten, 9))

    def test_a_real_drop_can_be_accepted_by_hand(self, night, ten, monkeypatch):
        night.serve_decks("v2", self.first(ten, 5))
        monkeypatch.setattr("sys.argv", ["decks", "--accept-smaller"])
        night.run("decks")
        assert slugs(night) == set(self.first(ten, 5))
