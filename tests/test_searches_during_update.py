import urllib.parse

import psycopg
import pytest

from nightly import IN_SCHEMA, night
from test_nightly_decks import deck, row
from test_nightly_tags import serve, tag

IMPATIENT = IN_SCHEMA + urllib.parse.quote(" -c lock_timeout=2s")
SEARCHED = ("cards", "lines", "line_stats", "line_tags", "card_tags", "tags", "card_tag_norms",
            "card_tag_vecs", "decks", "deck_cards")


@pytest.fixture
def search(night, monkeypatch):
    #a search keeps its hold on every table it has read until it ends
    monkeypatch.setenv("DATABASE_URL", IMPATIENT)
    with psycopg.connect(IN_SCHEMA) as conn:
        for table in SEARCHED:
            conn.execute("SELECT 1 FROM " + table + " LIMIT 1")
        yield conn


def line(night, oid, text, axis):
    vec = [0.0] * 768
    vec[axis] = 1.0
    night.conn.execute("INSERT INTO lines (oracle_id, line_text, embedding) VALUES (%s, %s, %s::halfvec)",
                       (oid, text, str(vec)))


def line_tags(night):
    return night.rows("SELECT l.line_text, lt.tag FROM line_tags lt JOIN lines l ON l.id = lt.line_id ORDER BY 1, 2")


@pytest.fixture
def tagged_lines(night, monkeypatch):
    from ingest import attribute
    #every other line would count as near
    monkeypatch.setattr(attribute, "NEIGHBOURS", 1)
    cards = [night.card("Card %d" % i) for i in range(6)]
    for i, oid in enumerate(cards):
        line(night, oid, "Draw %d" % i if i < 2 else "Other %d" % i, 0 if i < 2 else i)
    serve(night, 1, tag("draw", on=cards[:2]))
    night.run("tags")
    return cards


class TestAStepFinishesWhileASearchIsOpen:
    def test_tags(self, night, search):
        ring = night.card("Sol Ring")
        night.card("Untagged")
        serve(night, 1, tag("ramp", on=[ring]))
        night.run("tags")
        assert night.rows("SELECT tag FROM card_tags") == [("ramp",)]

    def test_decks(self, night, search):
        night.page("https://wizards.test/article")
        night.serve_decks("v1", {"D": deck("D", [row(night.card("Sol Ring"))])})
        night.run("decks")
        assert night.rows("SELECT deck_slug FROM deck_cards") == [("D",)]

    def test_line_tags(self, night, tagged_lines, search):
        night.run("attribute")
        assert line_tags(night) == [("Draw 0", "draw"), ("Draw 1", "draw")]

    def test_line_counts(self, night, tagged_lines, search):
        from ingest.line_scores import recount_line_stats
        with psycopg.connect(IMPATIENT) as conn:
            recount_line_stats(conn)
        assert night.rows("SELECT count(*) FROM line_stats") == [(6,)]


class TestASearchDuringTheSwap:
    def test_it_reads_the_old_tags_until_all_the_new_ones_are_in(self, night, monkeypatch):
        from ingest import tags
        ring = night.card("Sol Ring")
        night.card("Untagged")
        serve(night, 1, tag("ramp", on=[ring]))
        night.run("tags")
        seen = []
        real = tags.replace_rows

        def watched(*args, **kwargs):
            real(*args, **kwargs)
            with psycopg.connect(IMPATIENT) as conn:
                seen.append([conn.execute("SELECT tag FROM " + t).fetchall() for t in ("card_tags", "tags")])

        monkeypatch.setattr(tags, "replace_rows", watched)
        serve(night, 2, tag("wipe", on=[ring]))
        night.run("tags")
        assert seen and all(s == [[("ramp",)], [("ramp",)]] for s in seen)
        assert night.rows("SELECT tag FROM card_tags") == [("wipe",)]


class TestASecondNight:
    def test_a_weight_that_moved_is_stored_everywhere(self, night):
        from math import log
        a, b = night.card("A"), night.card("B")
        night.card("C")
        serve(night, 1, tag("ramp", on=[a]))
        night.run("tags")
        serve(night, 2, tag("ramp", on=[a, b]))
        night.run("tags")
        moved = pytest.approx(log(3 / 2), abs=1e-5)
        assert night.rows("SELECT weight FROM card_tags") == [(moved,), (moved,)]
        assert night.rows("SELECT norm FROM card_tag_norms") == [(moved,), (moved,)]
        assert night.rows("SELECT card_count, idf FROM tags") == [(2, moved)]

    def test_line_tags_and_counts_follow_their_lines(self, night, tagged_lines):
        from ingest.line_scores import recount_line_stats
        night.run("attribute")
        with psycopg.connect(IN_SCHEMA) as conn:
            recount_line_stats(conn)
        night.conn.execute("DELETE FROM lines WHERE line_text = 'Draw 1'")
        line(night, tagged_lines[1], "Draw 0", 0)
        night.run("attribute")
        with psycopg.connect(IN_SCHEMA) as conn:
            recount_line_stats(conn)
        assert line_tags(night) == [("Draw 0", "draw"), ("Draw 0", "draw")]
        counts = dict(night.rows("SELECT line_text, count FROM line_stats"))
        assert counts["Draw 0"] == 2 and "Draw 1" not in counts

    def test_rows_that_did_not_change_are_not_written_again(self, night, tagged_lines):
        #every rewritten row leaves a dead one on a disk that is paid for
        written = "SELECT xmin::text, ctid::text FROM line_tags ORDER BY line_id"
        night.run("attribute")
        before = night.rows(written)
        night.run("attribute")
        assert before and night.rows(written) == before
