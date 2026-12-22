import http.client
import io
import json
import re
import urllib.error

import numpy as np
import pytest

import app
from logic.filters import read_filters
from logic.similar import similar_from_lines
from logic.uniqueness import UNIQUE_NOISE
import model_client
from conftest import needs_db
from views.custom import (MAX_CHARS, MAX_LINES, Rejected, custom_words, read_custom,
                          rules_standing, typed_lines)


def cleaned(text, name=""):
    return [c for _, c in read_custom(text, name) if c]


def render_results(results, **kwargs):
    return app.app.jinja_env.get_template("partials/results.html").render(
        results=results, focus="", has_more=False, next_band=None, **kwargs)


#no verdicts, because /custom has no card to compare against
ONE = [{"oracle_id": "0000", "name": "Shock", "image": "/i.jpg", "image_back": "",
        "scryfall_uri": "https://scryfall.com/x", "percent": 91, "sideways": False,
        "flip": False, "their_line": "this card deals 2 damage to any target.",
        "our_line": "this card deals 3 damage to any target."}]


class TestTheResultsGridIsSharedByTwoPages:
    def test_search_gets_the_report_flag(self):
        assert 'class="report-flag"' in render_results(ONE)

    def test_custom_does_not(self):
        out = render_results(ONE, report=False)
        assert "report-flag" not in out
        assert "Shock" in out and "91%" in out

    def test_a_missing_anchor_card_does_not_break_the_grid(self):
        out = render_results(ONE, report=False)
        assert "None" not in out


def heard(markup):
    shown = re.sub(r'<(\w+)[^>]*aria-hidden="true"[^>]*>.*?</\1>', "", markup, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", "", shown).split())


class TestAResultCardReadsWithoutItsTooltips:
    FIGURES = dict(ONE[0], price="$0.25", price_vs="much-cheaper", rank="#412",
                   rank_vs="more-played", salt="1.32", salt_vs="saltier",
                   age="13.6 years", age_vs="older", more_count=1,
                   more_text="Draw a card.")

    def test_every_figure_says_what_it_is_and_how_it_compares(self):
        out = heard(render_results([self.FIGURES], card={"name": "Lightning Bolt"}))
        assert "$0.25, much cheaper" in out
        assert "play rank #412, more played" in out
        assert "salt 1.32, saltier" in out
        assert "age 13.6 years, older" in out

    def test_an_arrow_is_never_read_out(self):
        out = heard(render_results([self.FIGURES], card={"name": "Lightning Bolt"}))
        assert "\u2191" not in out and "\u2193" not in out

    def test_the_other_matching_lines_are_on_the_page(self):
        assert "Draw a card." in heard(render_results([self.FIGURES], card={"name": "x"}))

    def test_the_cards_are_a_list_with_one_entry_each(self):
        out = render_results([self.FIGURES, ONE[0]], card={"name": "x"})
        assert out.count('role="list"') == 1
        assert out.count('role="listitem"') == 2


class _Answer:
    def __init__(self, payload, status=200):
        self.status = status
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Raw(_Answer):
    def __init__(self, body):
        self.status = 200
        self._body = body


class _Cut(_Answer):
    def __init__(self):
        self.status = 200

    def read(self):
        raise http.client.IncompleteRead(b'{"vectors": [[0.1, ')


def http_error(code, payload=None):
    return urllib.error.HTTPError("http://x/embed", code, "", {},
                                  io.BytesIO(json.dumps(payload or {}).encode()))


@pytest.fixture
def served(monkeypatch):
    calls = []

    def serve(answers, budget=0.5):
        answers = list(answers)
        monkeypatch.setattr(model_client, "EMBED_URL", "http://embed.test")
        #the budget too, or a service that never answers spins for 90s
        monkeypatch.setattr(model_client, "RETRY_EVERY", 0.0)
        monkeypatch.setattr(model_client, "BUDGET", budget)

        def fake(req, timeout=None):
            req.waited = timeout
            calls.append(req)
            a = answers.pop(0) if len(answers) > 1 else answers[0]
            if isinstance(a, Exception):
                raise a
            return a

        monkeypatch.setattr(model_client.urllib.request, "urlopen", fake)
        return calls

    return serve


class TestTheClientForTheModelService:
    def test_no_service_configured_fails_at_once(self, monkeypatch):
        monkeypatch.setattr(model_client, "EMBED_URL", "")
        with pytest.raises(model_client.EmbedderDown):
            model_client.embed(["Flying"])

    def test_vectors_come_back_as_float32(self, served):
        served([_Answer({"vectors": [[0.5] * 768], "sha256": "abc123"})])
        got = model_client.embed(["Flying"])
        assert len(got) == 1 and got[0].dtype == np.float32 and got[0].shape == (768,)
        assert model_client._last_sha256 == "abc123"

    def test_a_waking_service_is_retried_and_then_answers(self, served):
        calls = served([http_error(503), http_error(502),
                        _Answer({"vectors": [[0.1] * 768], "sha256": "s"})])
        assert len(model_client.embed(["Flying"])) == 1
        assert len(calls) == 3

    def test_a_service_that_never_wakes_gives_up_inside_the_budget(self, served):
        calls = served([http_error(503)], budget=0.0)
        with pytest.raises(model_client.EmbedderDown):
            model_client.embed(["Flying"])
        assert len(calls) == 1

    def test_a_slow_answer_is_waited_on_once_rather_than_sent_again(self, served):
        #a timed out read stays in the service's queue
        calls = served([TimeoutError("timed out")], budget=5.0)
        with pytest.raises(model_client.EmbedderDown):
            model_client.embed(["Flying"])
        assert len(calls) == 1
        assert 4.0 < calls[0].waited <= 5.0

    def test_a_refusal_is_not_worded_as_a_wake(self, served):
        #the page checks the same limits, so a 400 is a bug and not a wake
        calls = served([http_error(400, {"error": "at most 20 texts, got 21"})])
        with pytest.raises(model_client.EmbedderRefused, match="at most 20 texts"):
            model_client.embed(["Flying"] * 21)
        assert len(calls) == 1

    def test_the_wrong_number_of_vectors_is_refused(self, served):
        served([_Answer({"vectors": [[0.1] * 768], "sha256": "s"})])
        with pytest.raises(model_client.EmbedderRefused):
            model_client.embed(["Flying", "Trample"])

    def test_a_body_cut_short_is_asked_again(self, served):
        #a dropped connection is the network, so it is tried again
        calls = served([_Cut(), _Answer({"vectors": [[0.1] * 768], "sha256": "s"})])
        assert len(model_client.embed(["Flying"])) == 1
        assert len(calls) == 2

    def test_a_page_that_is_not_json_is_a_service_that_is_down(self, served):
        #a proxy answering for a missing container
        served([_Raw(b"<html>Application failed to respond</html>")], budget=0.0)
        with pytest.raises(model_client.EmbedderDown):
            model_client.embed(["Flying"])

    def test_an_answer_that_is_not_an_object_is_refused(self, served):
        served([_Answer([[0.1] * 768])])
        with pytest.raises(model_client.EmbedderRefused, match="list"):
            model_client.embed(["Flying"])

    def test_a_vector_of_another_length_is_refused(self, served):
        #another model's width would be a 500 in the sql
        served([_Answer({"vectors": [[0.1] * 384], "sha256": "s"})])
        with pytest.raises(model_client.EmbedderRefused, match="768"):
            model_client.embed(["Flying"])

    def test_only_so_many_requests_wait_at_once(self, served, monkeypatch):
        served([_Answer({"vectors": [[0.1] * 768], "sha256": "s"})])
        monkeypatch.setattr(model_client, "_waiting", model_client.MAX_WAITING)
        with pytest.raises(model_client.EmbedderDown, match="already waiting"):
            model_client.embed(["Flying"])

    def test_the_counter_comes_back_down_after_a_failure(self, served):
        served([http_error(503)], budget=0.0)
        for _ in range(model_client.MAX_WAITING + 1):
            with pytest.raises(model_client.EmbedderDown):
                model_client.embed(["Flying"])
        assert model_client._waiting == 0

    def test_the_wake_ping_never_raises(self, served):
        served([http_error(502)])
        assert model_client.wake() is False


class TestReadingTheForm:
    def test_one_ability_a_line(self):
        assert cleaned("Flying\nTrample") == ["Flying", "Trample"]

    def test_blank_lines_are_not_lines(self):
        assert cleaned("Flying\n\n   \nTrample") == ["Flying", "Trample"]

    def test_windows_newlines_are_newlines(self):
        #the limit counts the raw line, so a stray "\r" puts a full one over
        assert cleaned("Flying\r\nTrample") == ["Flying", "Trample"]
        assert cleaned("x" * MAX_CHARS + "\r\nFlying") == ["x" * MAX_CHARS, "Flying"]

    def test_the_name_becomes_this_card(self):
        #6,558 stored lines say "this card"
        assert cleaned("Shivan Dragon deals 2 damage.", "Shivan Dragon") == \
            ["this card deals 2 damage."]

    def test_no_name_leaves_the_text_alone(self):
        assert cleaned("Shivan Dragon deals 2 damage.") == ["Shivan Dragon deals 2 damage."]

    def test_a_line_under_three_characters_is_dropped(self):
        #the floor is under three characters
        assert cleaned("Flying\nII\nTrample") == ["Flying", "Trample"]
        assert cleaned("{T}") == ["{T}"]

    def test_a_symbol_typed_in_lower_case_reaches_the_model_as_printed(self):
        #every printed symbol is upper case
        assert cleaned("{t}: add {g}.") == ["{T}: add {G}."]
        assert cleaned("Pay {2/w}{r/g/p}.") == ["Pay {2/W}{R/G/P}."]

    def test_nothing_to_score_is_rejected(self):
        for text in ("", "   ", "\n\n"):
            with pytest.raises(Rejected):
                read_custom(text)

    def test_text_that_cleans_away_to_nothing_is_rejected(self):
        with pytest.raises(Rejected):
            read_custom("(This is just a reminder.)")

    def test_too_many_lines_names_the_limit(self):
        ok = "\n".join(["Flying"] * MAX_LINES)
        assert len(cleaned(ok)) == MAX_LINES
        with pytest.raises(Rejected, match=str(MAX_LINES)):
            read_custom("\n".join(["Flying"] * (MAX_LINES + 1)))

    def test_too_long_a_line_names_the_limit(self):
        assert cleaned("x" * MAX_CHARS) == ["x" * MAX_CHARS]
        with pytest.raises(Rejected, match=str(MAX_CHARS)):
            read_custom("x" * (MAX_CHARS + 1))

    def test_the_length_check_is_on_the_raw_line(self):
        #cleaning shortens text, so the limit comes first
        with pytest.raises(Rejected):
            read_custom("Flying " + "(reminder) " * 200)

    def test_an_overlong_name_is_rejected(self):
        with pytest.raises(Rejected):
            read_custom("Flying", "x" * 151)

    def test_a_line_too_long_is_refused_before_anything_is_cleaned(self, monkeypatch):
        #clean_line is quadratic on unclosed brackets
        import views.custom

        def refuse(card):
            raise AssertionError("cleaned a line the limits turn away")

        monkeypatch.setattr(views.custom, "split_lines", refuse)
        with app.app.test_request_context("/custom", method="POST",
                                          data={"text": "(" * 20000, "name": "Test"}):
            page = views.custom.custom_post()
        assert "20000 characters" in page

    def test_a_stray_space_in_either_half_of_the_name_still_matches(self):
        assert cleaned("Fire deals 2 damage to any target.", "Fire  // Ice") == \
            ["this card deals 2 damage to any target."]

    def test_a_blank_half_of_the_name_replaces_nothing(self):
        #the middle half is one space, which matches every space on the card
        assert cleaned("Flying and first strike.", "A //   // B") == ["Flying and first strike."]

    def test_a_name_starting_with_a_comma_is_refused(self):
        #the part before the comma is empty, which matches everywhere
        for name in (",", "A // ,B"):
            with pytest.raises(Rejected):
                read_custom("Flying", name)

    def test_the_cleaned_line_has_to_fit_the_service_too(self):
        #"this card" is longer than "x", and the service refuses past 600. 66 make 594, 67 make 603
        assert cleaned("x" * 66, "x") == ["this card" * 66]
        with pytest.raises(Rejected, match=str(MAX_CHARS)):
            read_custom("x" * 67, "x")

    def test_only_a_newline_ends_a_line(self):
        #split_lines only breaks on "\n"
        from mirror import split_lines
        text = "Flying\u2028Trample\x0bMenace\nHaste"
        assert len(read_custom(text)) == len(split_lines({"oracle_text": text, "name": ""})) == 2
        assert len(typed_lines(text)) == 2


class TestAProbeIsForOneColumn:
    def test_a_trial_column_shows_no_chips(self, monkeypatch):
        #the probe only fits the live column
        import views.custom

        class Unasked:
            def execute(self, *args):
                raise AssertionError("read meta for a column the stamps do not describe")

        monkeypatch.setattr(views.custom, "EMBED_COL", "embedding_v2")
        assert "embedding_v2" in views.custom.probe_stale(Unasked())


class TestAnAnswerWithNoListKeepsTheControls:
    #with no EMBED_URL the page answers before any database read
    DATA = {"text": "Flying\nWhenever this card attacks, draw a card.", "lines": ["1"],
            "cur": "eur", "sort": "price", "dir": "desc", "colors": ["R"], "cmode": "exact"}

    def post(self, monkeypatch, **extra):
        from views.custom import custom_post
        monkeypatch.setattr(model_client, "EMBED_URL", "")
        with app.app.test_request_context("/custom", method="POST", data=dict(self.DATA, **extra)):
            got = custom_post()
        return got[0] if isinstance(got, tuple) else got

    def assert_controls(self, page):
        assert '<option value="eur" selected>' in page
        assert 'value="R" checked' in page
        assert '<option value="price" selected>' in page
        assert '<option value="desc" selected>' in page

    def test_a_matcher_that_did_not_wake_keeps_them_and_the_picks(self, monkeypatch):
        page = self.post(monkeypatch)
        assert "wake up in time" in page
        self.assert_controls(page)
        assert '<input type="hidden" name="lines" value="1">' in page
        assert 'class="oracle-line picked"' in page
        assert "no printed card says this" not in page

    def test_a_rejected_card_keeps_them(self, monkeypatch):
        page = self.post(monkeypatch, text="x" * (MAX_CHARS + 1))
        assert str(MAX_CHARS) in page
        self.assert_controls(page)


class TestTheDrawnCardShowsSymbols:
    def post(self, monkeypatch, text):
        from views.custom import custom_post
        monkeypatch.setattr(model_client, "EMBED_URL", "")
        with app.app.test_request_context("/custom", method="POST", data={"text": text}):
            got = custom_post()
        return got[0] if isinstance(got, tuple) else got

    def test_the_card_draws_what_the_model_read_and_the_box_what_was_typed(self, monkeypatch):
        page = self.post(monkeypatch, "{t}: add {g}.")
        assert "{t}: add {g}.</textarea>" in page
        assert 'alt="{T}"' in page
        assert 'alt="{G}"' in page
        assert 'aria-label="rank on this line only: {T}: add {G}."' in page

    def test_a_card_turned_away_draws_them_too(self, monkeypatch):
        page = self.post(monkeypatch, "{t}: add {g}.\n" + "x" * (MAX_CHARS + 1))
        assert str(MAX_CHARS) in page
        assert 'alt="{T}"' in page

    def test_a_run_of_open_braces_does_not_hold_the_worker(self, monkeypatch):
        #quadratic if a symbol may hold "{": 40,000 took 7s
        import time
        start = time.perf_counter()
        page = self.post(monkeypatch, "{" * 50000)
        assert time.perf_counter() - start < 1.5
        assert str(MAX_CHARS) in page


class TestTheOriginalitySentence:
    def test_nothing_below_it_reads_zero(self):
        assert custom_words(0, 31295) == "Its rules text is more original than 0.0% of Magic cards"

    def test_everything_below_it_reads_a_hundred(self):
        assert custom_words(31295, 31295) == \
            "Its rules text is more original than 100.0% of Magic cards"

    def test_the_percent_is_floored_not_rounded(self):
        #99.677% would round up to 99.7
        assert "99.6%" in custom_words(31194, 31295)

    def test_it_never_claims_a_rank_among_magic_cards(self):
        for below, total in ((0, 31295), (1, 31295), (31294, 31295), (31295, 31295), (0, 0)):
            said = custom_words(below, total)
            assert "already do everything it does" not in said
            assert "most unique card in Magic" not in said
            assert "#" not in said


@needs_db
class TestTheSentenceIsCountedOnRulesTextAlone:
    #a temp table hides the real one. the concept scores disagree on purpose, because this page ignores them
    CARDS = [
        #name, uniqueness, concept_uniqueness, legal_commander
        ("novel",       0.40,          0.01, True),
        ("middling",    0.20,          0.99, True),
        ("ordinary",    0.05,          0.50, True),
        ("tied at zero", 0.0,          0.90, True),
        ("also tied",   -1.1920929e-07, 0.10, True),
        ("noise tied",   5.9604645e-07, 0.00, True),
        ("not legal",   0.30,          0.30, False),
    ]

    @pytest.fixture
    def conn(self):
        import db
        with db.pool.connection() as c:
            c.execute("CREATE TEMP TABLE cards (name text, uniqueness real, "
                      "concept_uniqueness real, legal_commander boolean) ON COMMIT DROP")
            for row in self.CARDS:
                c.execute("INSERT INTO cards VALUES (%s, %s, %s, %s)", row)
            yield c
            c.rollback()

    def test_the_pool_is_commander_legal_cards_with_a_score(self, conn):
        assert rules_standing(conn, 1.0)[1] == 6

    def test_a_card_beating_everything_reads_the_whole_pool(self, conn):
        assert rules_standing(conn, 1.0) == (6, 6)

    def test_the_bottom_tie_counts_as_zero(self, conn):
        #three cards tie at zero
        assert rules_standing(conn, 0.0) == (0, 6)
        assert rules_standing(conn, UNIQUE_NOISE / 2) == (0, 6)

    def test_a_middling_card_beats_the_tie_and_the_ordinary_one(self, conn):
        assert rules_standing(conn, 0.20) == (4, 6)

    def test_the_concept_score_is_not_read(self, conn):
        #the highest concept score in the pool
        blended = rules_standing(conn, 0.20)
        conn.execute("UPDATE cards SET concept_uniqueness = 0.0")
        assert rules_standing(conn, 0.20) == blended


@pytest.fixture
def typed(monkeypatch, seeded):
    def score(vectors, **kwargs):
        monkeypatch.setattr(model_client, "embed",
                            lambda texts: [np.asarray(v, dtype=np.float32) for v in vectors])
        from views.custom import custom_score
        with app.app.test_request_context("/custom"):
            filters = read_filters()
        names = ["line %d" % i for i in range(len(vectors))]
        return custom_score(names, kwargs.pop("filters", filters), "match", **kwargs)

    return score


PROBE_MODEL = "test/model-a"
WEIGHTS = "d06f255a" + "0" * 56
RETRAIN = "e17a3c90" + "0" * 56


@needs_db
class TestTheChipsUnderTheForm:
    #40 and -20: a line on the axis scores about 1, and any other about 0
    @pytest.fixture
    def probe(self, seeded):
        #a database with a real probe loaded would answer with its tags
        import db
        import seed

        def clean(conn):
            conn.execute("DELETE FROM tag_probe")
            conn.execute("DELETE FROM meta WHERE key IN ('embed_model', 'tag_probe_model', "
                         "'embed_sha256', 'tag_probe_sha256')")

        with db.pool.connection() as conn:
            clean(conn)

        def load(rows, stamp=PROBE_MODEL, vectors_by=PROBE_MODEL, trained=None, weights=None):
            #None is a real state: loaded before stamps existed, or no ingest yet
            with db.pool.connection() as conn:
                for tag, axis, banned in rows:
                    w = np.asarray(seed.vec(axis), dtype=np.float32) * 40
                    conn.execute("INSERT INTO tag_probe (tag, w, b, banned) "
                                 "VALUES (%s, %s, %s, %s)", (tag, w, -20.0, banned))
                for key, value in (("embed_model", vectors_by), ("tag_probe_model", stamp),
                                   ("embed_sha256", weights), ("tag_probe_sha256", trained)):
                    if value is not None:
                        conn.execute("INSERT INTO meta (key, value) VALUES (%s, %s) "
                                     "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                                     (key, value))

        yield load
        with db.pool.connection() as conn:
            clean(conn)

    def test_an_empty_probe_shows_no_chips_at_all(self, typed, probe):
        import seed
        probe([])
        assert typed([seed.vec(1)])["chips"] == []

    def test_a_probe_with_no_model_stamp_shows_nothing(self, typed, probe):
        import seed
        probe([("draw-on-attack", 1, False)], stamp=None)
        assert typed([seed.vec(1)])["chips"] == []

    def test_a_probe_stamped_with_another_model_shows_nothing(self, typed, probe):
        #every number would still be between 0 and 1
        import seed
        probe([("draw-on-attack", 1, False)], stamp="test/model-b")
        assert typed([seed.vec(1)])["chips"] == []

    def test_a_stamp_with_no_vectors_to_match_shows_nothing(self, typed, probe):
        import seed
        probe([("draw-on-attack", 1, False)], vectors_by=None)
        assert typed([seed.vec(1)])["chips"] == []

    def test_the_reason_names_both_models(self, probe):
        import db
        from views.custom import probe_stale
        probe([("draw-on-attack", 1, False)], stamp="test/model-b")
        with db.pool.connection() as conn:
            why = probe_stale(conn)
        assert "test/model-b" in why
        assert PROBE_MODEL in why

    def test_matching_weights_show_chips(self, typed, probe):
        import seed
        probe([("draw-on-attack", 1, False)], trained=WEIGHTS, weights=WEIGHTS)
        assert [c["tag"] for c in typed([seed.vec(1)])["chips"]] == ["draw-on-attack"]

    def test_a_retrain_under_the_same_name_shows_nothing(self, typed, probe):
        #a new release of the same repo
        import seed
        probe([("draw-on-attack", 1, False)], trained=WEIGHTS, weights=RETRAIN)
        assert typed([seed.vec(1)])["chips"] == []

    def test_a_probe_with_no_weights_stamp_shows_nothing_once_the_vectors_have_one(self, typed, probe):
        import seed
        probe([("draw-on-attack", 1, False)], weights=WEIGHTS)
        assert typed([seed.vec(1)])["chips"] == []

    def test_the_reason_names_both_weights(self, probe):
        import db
        from views.custom import probe_stale
        probe([("draw-on-attack", 1, False)], trained=WEIGHTS, weights=RETRAIN)
        with db.pool.connection() as conn:
            why = probe_stale(conn)
        assert WEIGHTS[:12] in why and RETRAIN[:12] in why

    def test_a_tag_both_halves_name_is_the_first_chip(self, typed, probe):
        #the probe and every neighbour agree, so 1
        import autotags
        import seed
        probe([("draw-on-attack", 1, False), ("sac-outlet", 3, False)])
        chips = typed([seed.vec(1)])["chips"]
        assert [c["tag"] for c in chips][0] == "draw-on-attack"
        assert chips[0]["score"] == pytest.approx(1.0, abs=1e-3)
        assert chips[0]["score"] > autotags.CHIP_BAR
        assert "sac-outlet" not in [c["tag"] for c in chips]

    def test_a_tag_only_the_probe_can_name_still_arrives(self, typed, probe):
        #nothing is stored on axis 5, so only the probe counts
        import autotags
        import seed
        probe([("probe-only", 5, False)])
        chips = typed([seed.vec(5)])["chips"]
        assert [c["tag"] for c in chips] == ["probe-only"]
        assert chips[0]["score"] == pytest.approx(autotags.PROBE_SHARE, abs=1e-3)

    def test_a_chip_carries_what_the_tag_means(self, typed, probe):
        import seed
        probe([("draw-on-attack", 1, False)])
        chips = typed([seed.vec(1)])["chips"]
        assert chips[0]["description"] == "draws when it attacks"

    def test_a_banned_tag_is_never_a_chip(self, typed, probe):
        import seed
        probe([("draw-on-attack", 1, True)])
        assert [c["tag"] for c in typed([seed.vec(1)])["chips"]] == []

    def test_every_typed_line_gets_a_say(self, typed, probe):
        import seed
        probe([("draw-on-attack", 1, False), ("sac-outlet", 3, False)])
        chips = [c["tag"] for c in typed([seed.vec(1), seed.vec(3)])["chips"]]
        assert "draw-on-attack" in chips
        assert "sac-outlet" in chips

    def test_the_next_page_of_results_does_not_pay_for_them(self, typed, probe):
        import seed
        probe([("draw-on-attack", 1, False)])
        assert typed([seed.vec(1)], want_card=False)["chips"] is None

    def test_the_sentence_and_the_chips_ignore_which_line_is_picked(self, typed, probe):
        #the sentence and the chips were measured on whole cards
        import seed
        probe([("draw-on-attack", 1, False), ("sac-outlet", 3, False)])
        whole = typed([seed.vec(1), seed.vec(3)])
        one = typed([seed.vec(1), seed.vec(3)], rank_on={0})
        assert one["uniqueness"] == whole["uniqueness"]
        assert [c["tag"] for c in one["chips"]] == [c["tag"] for c in whole["chips"]]
        #or this passes on two empty lists
        assert len(whole["chips"]) >= 2

    def test_the_sentence_is_unchanged_by_the_chips(self, typed, probe):
        import seed
        probe([("draw-on-attack", 1, False)])
        assert typed([seed.vec(1)])["uniqueness"] == pytest.approx(0.0, abs=1e-6)
        assert typed([seed.vec(5)])["uniqueness"] == pytest.approx(1.0, abs=1e-6)


@needs_db
class TestScoringTypedTextAgainstTheTable:
    #axis 1 is on three cards, axis 2 on one, axis 5 on none
    def axis(self, i):
        import seed
        return seed.vec(i)

    def between(self, i, j):
        #1 / sqrt(2) from each
        import seed
        v = seed.vec(i)
        v[j] = 1.0
        return [x / (2 ** 0.5) for x in v]

    def test_a_line_already_in_the_table_is_not_original(self, typed):
        assert typed([self.axis(1)])["uniqueness"] == pytest.approx(0.0, abs=1e-6)

    def test_a_line_nothing_comes_near_is_wholly_original(self, typed):
        assert typed([self.axis(5)])["uniqueness"] == pytest.approx(1.0, abs=1e-6)

    def test_the_most_isolated_line_decides(self, typed):
        #the most isolated line decides: an average would read 0.5
        got = typed([self.axis(1), self.axis(5)])["uniqueness"]
        assert got == pytest.approx(1.0, abs=1e-6)

    def test_a_partial_match_scores_between(self, typed):
        got = typed([self.between(2, 5)])["uniqueness"]
        assert got == pytest.approx(1 - 2 ** -0.5, abs=1e-5)

    def test_with_nothing_to_exclude_the_results_still_come_back(self, typed):
        #the page passes no exclude_id
        assert typed([self.axis(1)])["results"]

    def test_excluding_a_card_drops_only_that_card(self, typed):
        import seed
        everyone = {r["name"] for r in typed([self.axis(1)])["results"]}
        without = {r["name"] for r in typed([self.axis(1)], exclude_id=seed.ANCHOR)["results"]}
        assert "Fixture Anchor" in everyone
        assert without == everyone - {"Fixture Anchor"}

    def test_a_filter_moves_the_list_and_never_the_sentence(self, typed):
        #every fixture card is blue, so red empties the list
        with app.app.test_request_context("/custom?colors=R&cmode=exact"):
            red = read_filters()
        wide = typed([self.between(2, 5)])
        narrow = typed([self.between(2, 5)], filters=red)
        assert narrow["results"] == []
        assert narrow["uniqueness"] == wide["uniqueness"]
        assert narrow["words"] == wide["words"]


class TestTypedLinesPairWithWhatTheModelReads:
    LINES = ["Flying", "Whenever this creature attacks, draw a card.", "{T}: Add {G}.",
             "ab", "Menace"]

    def test_the_splitter_is_per_line_so_the_pairing_holds(self):
        from mirror import split_lines
        text = "\n".join(self.LINES)
        whole = split_lines({"oracle_text": text, "name": "Test"})
        one_at_a_time = []
        for line in self.LINES:
            one_at_a_time += split_lines({"oracle_text": line, "name": "Test"})
        assert whole == one_at_a_time

    def test_a_line_the_splitter_drops_pairs_with_nothing(self):
        pairs = read_custom("ab\nWhenever this creature attacks, draw a card.", "Test")
        assert [cleaned is None for _, cleaned in pairs] == [True, False]
        assert pairs[0][0] == "ab"

    def test_the_rows_stay_in_the_order_typed(self):
        pairs = read_custom("Flying\nMenace\nTrample", "Test")
        assert [raw for raw, _ in pairs] == ["Flying", "Menace", "Trample"]

    def test_blank_lines_are_not_rows_at_all(self):
        #a blank row would shift every index below it
        pairs = read_custom("Flying\n\n   \nMenace", "Test")
        assert [raw for raw, _ in pairs] == ["Flying", "Menace"]


class TestReadingWhichLinesToScore:
    def kept(self, data, how_many):
        from views.custom import read_kept
        with app.app.test_request_context("/custom", method="POST", data=data):
            return read_kept(how_many)

    def test_nothing_posted_means_every_line(self):
        assert self.kept({}, 3) == {0, 1, 2}

    def test_the_boxes_left_on_are_what_gets_scored(self):
        assert self.kept({"lines": ["0", "2"]}, 3) == {0, 2}

    def test_an_index_past_the_end_is_dropped(self):
        assert self.kept({"lines": ["1", "9"]}, 3) == {1}

    def test_a_unicode_digit_is_not_a_500(self):
        #"²".isdigit() is True and int("²") raises
        assert self.kept({"lines": ["²"]}, 2) == {0, 1}


@needs_db
class TestPickingALineRanksOnIt:
    TWO = "Menace\nWhenever this creature attacks, draw a card."

    @pytest.fixture
    def asked(self, monkeypatch, seeded):
        #by substring, or this checks the cleaning against itself
        import seed
        embedded, ranked = [], []

        def fake(texts):
            embedded.append(list(texts))
            return [np.asarray(seed.vec(1), dtype=np.float32) for _ in texts]

        monkeypatch.setattr(model_client, "embed", fake)
        real = similar_from_lines

        def spy(qlines, *args, **kwargs):
            ranked.append([q["line_text"] for q in qlines])
            return real(qlines, *args, **kwargs)

        monkeypatch.setattr("views.custom.similar_from_lines", spy)

        def post(route="post", **extra):
            from views.custom import custom_more, custom_post
            data = dict({"text": self.TWO}, **extra)
            with app.app.test_request_context("/custom", method="POST", data=data):
                post.page = (custom_post if route == "post" else custom_more)()
            return {"embedded": embedded[-1], "ranked": ranked[-1]}

        return post

    def test_the_whole_card_is_ranked_on_by_default(self, asked):
        got = asked()
        assert len(got["ranked"]) == 2
        assert any("menace" in t.lower() for t in got["ranked"])
        assert any("draw a card" in t for t in got["ranked"])

    def test_the_line_not_picked_is_left_out_of_the_ranking(self, asked):
        got = asked(lines=["1"])
        assert len(got["ranked"]) == 1
        assert "draw a card" in got["ranked"][0]
        assert "menace" not in got["ranked"][0].lower()

    def test_the_keyword_can_be_the_one_picked(self, asked):
        got = asked(lines=["0"])
        assert len(got["ranked"]) == 1
        assert "menace" in got["ranked"][0].lower()

    def test_the_model_still_sees_every_line(self, asked):
        got = asked(lines=["1"])
        assert len(got["embedded"]) == 2
        assert any("menace" in t.lower() for t in got["embedded"])

    def test_a_line_not_picked_still_says_how_common_it_is(self, asked):
        #the seed puts Flying on 3,000 cards
        asked(text="Flying\nWhenever this card attacks, draw a card.", lines=["1"])
        page = asked.page
        assert "3,000" in page
        assert "printed cards" in page

    def test_the_picked_line_is_the_one_marked_on_the_card(self, asked):
        asked(text="Flying\nWhenever this card attacks, draw a card.", lines=["1"])
        assert 'class="oracle-line picked"' in asked.page
        assert '<input type="hidden" name="lines" value="1">' in asked.page

    def test_a_line_the_model_never_reads_is_not_a_control(self, asked):
        #under three characters, so there is nothing to rank on
        asked(text="ab\nWhenever this card attacks, draw a card.")
        assert '<div class="oracle-plain"' in asked.page
        assert 'data-idx="0"' not in asked.page
        assert 'data-idx="1"' in asked.page

    def test_nothing_picked_marks_nothing_and_says_how_to(self, asked):
        #the class, because the filters panel says picked too
        asked(text="Flying\nWhenever this card attacks, draw a card.")
        assert 'class="oracle-line picked"' not in asked.page
        assert 'class="oracle-line"' in asked.page
        assert "Click a line to rank on it alone" in asked.page

    def test_page_two_asks_for_no_chips_and_no_sentence(self, asked, monkeypatch):
        import views.custom

        def refuse(*args, **kwargs):
            raise AssertionError("page two worked out an answer about the card it never draws")

        for name in ("tag_chips", "line_neighbours", "rules_standing"):
            monkeypatch.setattr(views.custom, name, refuse)
        got = asked(route="more")
        assert got["ranked"]

    def test_page_two_is_ranked_on_the_same_lines(self, asked):
        got = asked(route="more", lines=["1"])
        assert len(got["ranked"]) == 1
        assert "draw a card" in got["ranked"][0]
        assert "menace" not in got["ranked"][0].lower()
