import numpy as np
import pytest

import app
from logic.filters import read_filters
from logic.similar import similar_from_lines
from logic.uniqueness import UNIQUE_NOISE
import model_client
from conftest import needs_db
from views.custom import custom_words, rules_standing


class TestAProbeIsForOneColumn:
    def test_a_trial_column_shows_no_chips(self, monkeypatch):
        #the probe only fits the live column
        import views.custom

        class Unasked:
            def execute(self, *args):
                raise AssertionError("read meta for a column the stamps do not describe")

        monkeypatch.setattr(views.custom, "EMBED_COL", "embedding_v2")
        assert "embedding_v2" in views.custom.probe_stale(Unasked())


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
