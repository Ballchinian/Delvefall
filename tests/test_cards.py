from common.cards import (REMINDER_KEYWORDS, can_command, clean_line, get_colors,
                          get_mana_cost, get_text, keep_card, reminder_is_the_rule, split_lines)


class TestCanCommand:
    def legend(self, types, **kw):
        return dict({"type_line": types, "oracle_text": ""}, **kw)

    def test_a_legendary_creature_still_leads(self):
        assert can_command(self.legend("Legendary Creature — Elf Warrior", power="1"))

    def test_a_plain_legend_with_no_body_cannot(self):
        #The Eternity Elevator
        assert not can_command(self.legend("Legendary Artifact — Spacecraft"))

    def test_a_spacecraft_with_a_printed_power_can(self):
        #the printed power is the only difference from the one above
        assert can_command(self.legend("Legendary Artifact — Spacecraft",
                                       power="4", toughness="5"))

    def test_a_legendary_vehicle_can(self):
        assert can_command(self.legend("Legendary Artifact — Vehicle",
                                       power="4", toughness="4"))

    def test_a_planeswalker_that_says_so_can(self):
        assert can_command(self.legend(
            "Legendary Planeswalker — Freyalise",
            oracle_text="Freyalise, Llanowar's Fury can be your commander."))

    def test_a_planeswalker_that_does_not_say_so_cannot(self):
        assert not can_command(self.legend("Legendary Planeswalker — Jace"))

    def test_a_background_can(self):
        assert can_command(self.legend("Legendary Enchantment — Background"))

    def test_a_nonlegendary_card_never_can(self):
        assert not can_command(self.legend("Creature — Elf Warrior", power="1"))
        assert not can_command(self.legend("Artifact — Vehicle", power="4"))

    def test_the_front_face_decides(self):
        #Akki Lavarunner // Tok-Tok, Volcano Born
        card = {"type_line": "Creature — Goblin Warrior // Legendary Creature — Goblin Spirit",
                "card_faces": [{"type_line": "Creature — Goblin Warrior", "power": "1",
                                "oracle_text": "Haste"},
                               {"type_line": "Legendary Creature — Goblin Spirit",
                                "power": "2", "oracle_text": "Protection from red"}]}
        assert not can_command(card)

    def test_a_legendary_front_face_still_leads(self):
        card = {"type_line": "Legendary Creature — Human // Legendary Planeswalker",
                "card_faces": [{"type_line": "Legendary Creature — Human", "power": "2",
                                "oracle_text": ""},
                               {"type_line": "Legendary Planeswalker", "oracle_text": ""}]}
        assert can_command(card)

    def test_grist_is_the_known_miss(self):
        #Grist, the Hunger Tide, the one card this gets wrong
        assert not can_command(self.legend(
            "Legendary Planeswalker — Grist",
            oracle_text="As long as Grist, the Hunger Tide isn't on the "
                        "battlefield, it's a 1/1 Insect creature."))


class TestGetManaCost:
    def test_a_card_with_its_own_cost_keeps_it(self):
        assert get_mana_cost({"mana_cost": "{1}{G}"}) == "{1}{G}"

    def test_a_split_card_keeps_both_halves(self):
        assert get_mana_cost({"mana_cost": "{1}{R} // {1}{U}", "card_faces": [
            {"mana_cost": "{1}{R}"}, {"mana_cost": "{1}{U}"}]}) == "{1}{R} // {1}{U}"

    def test_a_double_faced_card_costs_what_its_front_does(self):
        #Valki, God of Lies // Tibalt, Cosmic Impostor
        assert get_mana_cost({"card_faces": [
            {"mana_cost": "{1}{B}"}, {"mana_cost": "{5}{B}{R}"}]}) == "{1}{B}"

    def test_a_land_in_front_has_no_cost(self):
        #Westvale Abbey // Ormendahl, Profane Prince
        assert get_mana_cost({"card_faces": [{"mana_cost": ""}, {"mana_cost": ""}]}) == ""

    def test_a_card_with_no_cost_anywhere(self):
        assert get_mana_cost({}) == ""


class TestGetColors:
    def test_a_card_with_its_own_colours_keeps_them(self):
        assert get_colors({"colors": ["B", "R"]}) == "BR"

    def test_a_double_faced_card_is_the_colour_of_its_front(self):
        #Westvale Abbey // Ormendahl, Profane Prince
        assert get_colors({"card_faces": [{"colors": []}, {"colors": ["B"]}]}) == ""
        assert get_colors({"card_faces": [{"colors": ["U"]}, {"colors": ["R"]}]}) == "U"

    def test_a_card_with_no_colour_anywhere(self):
        assert get_colors({"colors": []}) == ""
        assert get_colors({}) == ""


class TestReminderIsTheRule:
    def test_keyword_whose_reminder_is_the_rule(self):
        assert reminder_is_the_rule("Overload {6}{U}")
        assert reminder_is_the_rule("Cycling {2}")
        assert reminder_is_the_rule("Storm")

    def test_evergreen_keywords_are_deliberately_absent(self):
        #2,442 cards print a bare Flying, and 75 spell it out
        assert not reminder_is_the_rule("Flying")
        assert not reminder_is_the_rule("Trample")
        assert not reminder_is_the_rule("Menace")

    def test_a_real_sentence_kept_its_meaning(self):
        assert not reminder_is_the_rule("Draw a card, then discard a card.")
        assert not reminder_is_the_rule("Cascade, then draw 2 cards.")
        assert not reminder_is_the_rule("Discard this card: Draw a card.")

    def test_keyword_led_prose_with_nothing_but_letters_reads_as_keywords(self):
        #letters and spaces alone look like a keyword list. harmless, because the line has no brackets
        assert reminder_is_the_rule("Overload the target and draw a card")
        assert clean_line("Overload the target and draw a card.", "X") == \
            "Overload the target and draw a card."

    def test_the_leading_keyword_is_the_one_that_decides(self):
        assert not reminder_is_the_rule("Flying, double strike")

    def test_a_cost_spelled_out_after_a_dash_is_still_a_cost(self):
        #Street Wraith
        assert reminder_is_the_rule("Cycling—Pay 2 life")
        assert reminder_is_the_rule("Morph—Discard a card")
        assert reminder_is_the_rule("Buyback—Sacrifice a land")
        assert reminder_is_the_rule("Flashback—{1}{U}, Exile X blue cards from your graveyard")
        assert reminder_is_the_rule("Splice onto Arcane—An opponent gains 5 life")

    def test_a_sentence_after_the_cost_still_counts_as_meaning(self):
        #Visions of Glory and Fugitive Codebreaker
        assert not reminder_is_the_rule(
            "Flashback {8}{W}{W}. This spell costs {X} less to cast this way")
        assert not reminder_is_the_rule(
            "Disguise {5}{R}. This cost is reduced by {1} for each instant")

    def test_a_dash_cost_under_an_unlisted_keyword_is_still_false(self):
        assert not reminder_is_the_rule("Flying—Pay 2 life")
        assert not reminder_is_the_rule("Landfall—Draw a card")

    def test_empty_is_false_rather_than_an_error(self):
        assert not reminder_is_the_rule("")
        assert not reminder_is_the_rule("   ")

    def test_every_listed_keyword_answers_to_its_own_name(self):
        for kw in REMINDER_KEYWORDS:
            assert reminder_is_the_rule(kw.title()), kw


class TestCleanLineReminders:
    def test_reminder_that_is_the_rule_keeps_its_text(self):
        #Cyclonic Rift
        out = clean_line("Overload {6}{U} (You may cast this spell for its overload cost. "
                         "If you do, change its targets.)", "Cyclonic Rift")
        assert out.startswith("Overload {6}{U} You may cast")
        assert "(" not in out and ")" not in out

    def test_ordinary_reminder_is_dropped(self):
        out = clean_line("Flying (This creature can't be blocked except by creatures "
                         "with flying or reach.)", "Bird")
        assert out == "Flying"

    def test_line_with_no_parens_is_untouched(self):
        assert clean_line("Draw a card.", "X") == "Draw a card."


class TestCleanLineTableRows:
    def test_em_dash_range_the_commonest_by_far(self):
        assert clean_line("1—9 | Draw a card.", "X") == "Draw a card."

    def test_threshold_row(self):
        assert clean_line("10+ | Draw a card.", "X") == "Draw a card."

    def test_bare_number_row(self):
        assert clean_line("20 | Draw a card.", "X") == "Draw a card."

    def test_plain_hyphen_range(self):
        assert clean_line("1-9 | Draw a card.", "X") == "Draw a card."

    def test_the_row_that_made_the_case(self):
        assert clean_line("8+ | Flying, deathtouch", "X") == "Flying, deathtouch"


class TestCleanLinePrefixes:
    def test_saga_chapter_markers_go(self):
        assert clean_line("I, II — Draw a card.", "X") == "Draw a card."
        assert clean_line("III — Draw a card.", "X") == "Draw a card."

    def test_ability_words_go(self):
        assert clean_line("Landfall — Whenever a land enters, draw.", "X") == \
            "Whenever a land enters, draw."

    def test_a_dash_that_is_not_a_prefix_word_stays_whole(self):
        assert clean_line("Basic Creature — Shapeshifter", "X") == "Basic Creature — Shapeshifter"


class TestCleanLineCardNames:
    def test_the_card_refers_to_itself_generically(self):
        assert clean_line("Shivan Dragon deals 2 damage.", "Shivan Dragon") == \
            "this card deals 2 damage."

    def test_a_legendary_first_name_counts_too(self):
        out = clean_line("Jacob, the Great deals 2 damage. Jacob attacks.", "Jacob, the Great")
        assert out == "this card deals 2 damage. this card attacks."

    def test_result_is_stripped(self):
        assert clean_line("   Draw a card.   ", "X") == "Draw a card."

    def test_no_name_leaves_the_line_alone(self):
        #"".split(" // ") is [""], which matches between every character
        assert clean_line("Flying", "") == "Flying"
        assert clean_line("Shivan Dragon deals 2 damage.", "") == \
            "Shivan Dragon deals 2 damage."


class TestSplitLines:
    def faced(self, name, *faces):
        return {"name": name,
                "card_faces": [{"name": n, "oracle_text": t} for n, t in faces]}

    def test_a_single_faced_card_loses_its_name(self):
        card = {"name": "Lightning Bolt",
                "oracle_text": "Lightning Bolt deals 3 damage to any target."}
        assert split_lines(card) == [("this card deals 3 damage to any target.", 0)]

    def test_an_adventure_half_loses_its_own_name(self):
        card = self.faced("Bonecrusher Giant // Stomp",
                          ("Bonecrusher Giant", "Trample"),
                          ("Stomp", "Stomp deals 2 damage to any target."))
        assert split_lines(card) == [("Trample", 0),
                                     ("this card deals 2 damage to any target.", 1)]

    def test_a_split_card_cleans_each_half_against_its_own_name(self):
        #Turn // Burn: neither half prints the joined name
        card = self.faced(
            "Turn // Burn",
            ("Turn", "Until end of turn, target creature loses all abilities and becomes "
                     "a red Weird with base power and toughness 0/1.\n"
                     "Fuse (You may cast one or both halves of this card from your hand.)"),
            ("Burn", "Burn deals 2 damage to any target.\n"
                     "Fuse (You may cast one or both halves of this card from your hand.)"))
        assert split_lines(card) == [
            ("Until end of turn, target creature loses all abilities and becomes "
             "a red Weird with base power and toughness 0/1.", 0),
            ("Fuse", 0),
            ("this card deals 2 damage to any target.", 1),
            ("Fuse", 1)]

    def test_a_name_holding_slashes_is_not_two_faces(self):
        #the one card with slashes in its own name
        card = {"name": "SP//dr, Piloted by Peni",
                "oracle_text": "Vigilance\n"
                               "When SP//dr enters, put a +1/+1 counter on target creature."}
        assert split_lines(card) == [
            ("Vigilance", 0),
            ("When this card enters, put a +1/+1 counter on target creature.", 0)]

    def test_a_line_that_cleans_down_to_nothing_is_dropped(self):
        card = {"name": "Bird",
                "oracle_text": "Flying\n(You may cast this any time you could cast an "
                               "instant.)\nDraw a card."}
        assert split_lines(card) == [("Flying", 0), ("Draw a card.", 0)]


class TestThePickerAsksForWhatTheIngestStored:
    #a line the two sides clean differently can never be selected
    def card(self):
        return {"name": "Turn // Burn",
                "card_faces": [
                    {"name": "Turn",
                     "oracle_text": "Until end of turn, target creature loses all abilities "
                                    "and becomes a red Weird with base power and toughness 0/1."},
                    {"name": "Burn", "oracle_text": "Burn deals 2 damage to any target."}]}

    def both_sides(self, card):
        #imported here, so a broken app fails one test and not the whole file
        from logic.picked import build_lines

        stored = [text for text, face in split_lines(card)]
        page = {"name": card["name"], "oracle_text": get_text(card)}
        _, asked = build_lines(page, set(range(len(page["oracle_text"].split("\n")))))
        return stored, asked

    def test_a_split_card_cleans_the_same_on_both_sides(self):
        stored, asked = self.both_sides(self.card())
        assert asked == stored


class TestKeepCard:
    def printing(self, **kw):
        return dict({"oracle_id": "abc", "oracle_text": "Draw a card.",
                     "set_type": "expansion", "layout": "normal"}, **kw)

    def test_a_digital_printing_of_a_paper_card_is_kept(self):
        #Ancestral Recall arrives as a digital printing
        assert keep_card(self.printing(digital=True, set_type="masters",
                                       legalities={"vintage": "restricted"}))

    def test_an_arena_only_card_drops(self):
        #Davriel, Soul Broker
        assert not keep_card(self.printing(digital=True, set_type="draft_innovation",
                                           legalities={"vintage": "not_legal"}))

    def test_a_digital_card_with_no_legalities_at_all_drops(self):
        assert not keep_card(self.printing(digital=True, legalities={}))

    def test_a_null_legalities_block_fails_closed_too(self):
        #a null key, which .get's default does not cover
        assert not keep_card(self.printing(digital=True, legalities=None))

    def test_a_card_with_no_rules_text_has_nothing_to_compare(self):
        assert not keep_card(self.printing(oracle_text=""))
        assert not keep_card(self.printing(oracle_text="   "))
