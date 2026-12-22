import pytest

import app
import model_client
from views.custom import MAX_CHARS, MAX_LINES, Rejected, read_custom, typed_lines


def cleaned(text, name=""):
    return [c for _, c in read_custom(text, name) if c]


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
        from common.cards import split_lines
        text = "Flying\u2028Trample\x0bMenace\nHaste"
        assert len(read_custom(text)) == len(split_lines({"oracle_text": text, "name": ""})) == 2
        assert len(typed_lines(text)) == 2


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


class TestTypedLinesPairWithWhatTheModelReads:
    LINES = ["Flying", "Whenever this creature attacks, draw a card.", "{T}: Add {G}.",
             "ab", "Menace"]

    def test_the_splitter_is_per_line_so_the_pairing_holds(self):
        from common.cards import split_lines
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
