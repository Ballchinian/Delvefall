from math import hypot, log

import pytest

from nightly import TAG_FILE, night

STRANGER = "00000000-0000-4000-8000-000000000001"
BLOCKED = ["card-names", "cycle", "alliteration", "flavors-of-vanilla", "type-errata",
           "unique-type-line", "namesake-spell", "intervening-if-clause"]


def tag(slug, on=(), under=()):
    return {"id": "id-" + slug, "slug": slug, "parent_ids": ["id-" + p for p in under],
            "taggings": [{"oracle_id": oid} for oid in on]}


def serve(night, day, *tags):
    for t in tags:
        t["child_ids"] = [c["id"] for c in tags if t["id"] in c["parent_ids"]]
    night.serve_tags("2026-12-%02dT10:00:00.000+00:00" % day, list(tags))


def tags_of(night, oid):
    return dict(night.rows("SELECT tag, inherited FROM card_tags WHERE oracle_id = %s", oid))


def weights_of(night, oid):
    return dict(night.rows("SELECT tag, weight FROM card_tags WHERE oracle_id = %s", oid))


def uniqueness(night, oid):
    return night.rows("SELECT concept_uniqueness FROM cards WHERE oracle_id = %s", oid)[0][0]


def vector_of(night, oid):
    text = night.rows("SELECT vec::text FROM card_tag_vecs WHERE oracle_id = %s", oid)[0][0]
    pairs = text[1:text.index("}")].split(",")
    return {dim: float(value) for dim, value in (pair.split(":") for pair in pairs)}


def cosine(a, b):
    return sum(a[d] * b.get(d, 0) for d in a) / (hypot(*a.values()) * hypot(*b.values()))


def close(value):
    return pytest.approx(value, abs=1e-5)


@pytest.fixture
def sol_ring(night):
    oid = night.card("Sol Ring")
    night.card("Untagged")
    serve(night, 1, tag("ramp", on=[oid]))
    night.run("tags")
    assert tags_of(night, oid) == {"ramp": False}
    return oid


class TestTree:
    def test_typed_tags_and_every_broader_tag_are_carried_and_told_apart(self, night):
        ring = night.card("Sol Ring")
        serve(night, 1, tag("mana-rock", on=[ring], under=["ramp"]), tag("ramp", on=[ring], under=["mana"]),
              tag("mana", under=["resources"]), tag("resources"))
        night.run("tags")
        assert tags_of(night, ring) == {"mana-rock": False, "ramp": False, "mana": True, "resources": True}

    def test_trivia_groups_are_blocked_with_everything_beneath_them(self, night):
        ring = night.card("Sol Ring")
        tags = [tag("ramp", on=[ring])]
        for group in BLOCKED:
            tags += [tag(group, on=[ring]), tag(group + "-child", on=[ring], under=[group]),
                     tag(group + "-grandchild", on=[ring], under=[group + "-child"])]
        serve(night, 1, *tags)
        night.run("tags")
        assert tags_of(night, ring) == {"ramp": False}

    def test_a_loop_in_the_tree_does_not_hang(self, night):
        ring = night.card("Sol Ring")
        serve(night, 1, tag("ramp", on=[ring], under=["mana"]), tag("mana", under=["ramp"]),
              tag("selfish", on=[ring], under=["selfish"]))
        night.run("tags")
        assert tags_of(night, ring) == {"ramp": False, "mana": True, "selfish": False}


class TestWeights:
    def test_weight_is_idf_over_all_cards_and_half_when_inherited(self, night):
        both, ramp, mana = night.card("Both"), night.card("Ramp"), night.card("Mana")
        night.card("Untagged")
        serve(night, 1, tag("ramp", on=[both, ramp], under=["mana"]), tag("rock", on=[both], under=["mana"]),
              tag("mana", on=[mana]))
        night.run("tags")
        assert weights_of(night, both) == {"ramp": close(log(4 / 2)), "rock": close(log(4 / 1)),
                                           "mana": close(log(4 / 3) / 2)}
        assert weights_of(night, mana) == {"mana": close(log(4 / 3))}

    def test_taggings_of_unknown_cards_are_ignored_and_not_counted(self, night):
        ring = night.card("Sol Ring")
        night.card("Untagged")
        serve(night, 1, tag("ramp", on=[ring, STRANGER]), tag("wipe", on=[STRANGER]))
        night.run("tags")
        assert night.rows("SELECT tag, weight FROM card_tags") == [("ramp", close(log(2)))]

    def test_stored_vectors_give_the_cosine_of_the_weights(self, night):
        ramp, mana = night.card("Ramp"), night.card("Mana")
        night.card("Untagged")
        serve(night, 1, tag("ramp", on=[ramp], under=["mana"]), tag("mana", on=[mana]))
        night.run("tags")
        half = log(3 / 2) / 2
        assert cosine(vector_of(night, ramp), vector_of(night, mana)) == close(half / hypot(log(3), half))


class TestDimensions:
    def test_a_number_is_kept_for_good_and_never_given_to_another_tag(self, night, sol_ring):
        serve(night, 2, tag("ramp", on=[sol_ring]), tag("draw", on=[sol_ring]))
        night.run("tags")
        before = dict(night.rows("SELECT tag, dim FROM tag_dims"))
        serve(night, 3, tag("aaa", on=[sol_ring]), tag("ramp", on=[sol_ring]))
        night.run("tags")
        serve(night, 4, tag("draw", on=[sol_ring]), tag("aaa", on=[sol_ring]))
        night.run("tags")
        after = dict(night.rows("SELECT tag, dim FROM tag_dims"))
        assert {t: after[t] for t in ("ramp", "draw")} == before
        assert after["aaa"] not in before.values()


class TestUniqueness:
    def test_twins_read_0_a_loner_reads_1_and_an_untagged_card_is_unknown(self, night):
        twin, other, loner, untagged = [night.card(n) for n in ("Twin", "Other", "Loner", "Untagged")]
        serve(night, 1, tag("ramp", on=[twin, other]), tag("wipe", on=[loner]))
        night.run("tags")
        assert [uniqueness(night, c) for c in (twin, other, loner, untagged)] == [close(0), close(0), close(1), None]

    def test_it_is_measured_against_the_closest_card(self, night):
        both, ramp, ramp_too, wipe = [night.card(n) for n in ("Both", "Ramp", "Ramp too", "Wipe")]
        serve(night, 1, tag("ramp", on=[both, ramp, ramp_too]), tag("wipe", on=[both, wipe]))
        night.run("tags")
        assert uniqueness(night, both) == close(1 - log(4 / 2) / hypot(log(4 / 3), log(4 / 2)))

    def test_sharing_only_a_tag_that_every_card_has_still_reads_1(self, night):
        plain, ring = night.card("Plain"), night.card("Sol Ring")
        serve(night, 1, tag("everywhere", on=[plain, ring]), tag("ramp", on=[ring]))
        night.run("tags")
        assert (uniqueness(night, plain), uniqueness(night, ring)) == (close(1), close(1))


class TestFiles:
    def test_only_a_newer_file_is_downloaded_and_it_replaces_everything(self, night, sol_ring):
        night.asked.clear()
        night.run("tags")
        assert TAG_FILE not in night.asked
        other = night.card("Other")
        serve(night, 2, tag("wipe", on=[other]))
        night.run("tags")
        assert (tags_of(night, sol_ring), tags_of(night, other)) == ({}, {"wipe": False})
        assert night.rows("SELECT tag FROM tags") == [("wipe",)]
        assert uniqueness(night, sol_ring) is None

    def test_a_failed_download_fails_the_step_and_keeps_the_tags(self, night, sol_ring):
        serve(night, 2, tag("artifact", on=[sol_ring]))
        night.fail(TAG_FILE)
        with pytest.raises((Exception, SystemExit)):
            night.run("tags")
        assert tags_of(night, sol_ring) == {"ramp": False}


class TestShortFiles:
    @pytest.fixture
    def ten(self, night):
        cards = [night.card("Card %d" % i) for i in range(10)]
        night.card("Untagged")
        serve(night, 1, tag("ramp", on=cards))
        night.run("tags")
        assert self.tagged(night) == 10
        return cards

    def tagged(self, night):
        return night.rows("SELECT count(*) FROM card_tags")[0][0]

    @pytest.mark.parametrize("left", [0, 8])
    def test_it_fails_the_step_keeps_the_tags_and_is_tried_again(self, night, ten, left):
        serve(night, 2, *[tag("wipe", on=ten[:left])][:left])
        with pytest.raises(SystemExit) as stopped:
            night.run("tags")
        assert stopped.value.code == 1
        assert night.rows("SELECT DISTINCT tag FROM card_tags") == [("ramp",)]
        assert self.tagged(night) == 10
        assert uniqueness(night, ten[0]) == close(0)
        serve(night, 2, tag("wipe", on=ten))
        night.run("tags")
        assert night.rows("SELECT DISTINCT tag FROM card_tags") == [("wipe",)]

    def test_a_tenth_fewer_is_an_ordinary_night(self, night, ten):
        serve(night, 2, tag("ramp", on=ten[:9]))
        night.run("tags")
        assert self.tagged(night) == 9

    def test_a_real_drop_can_be_accepted_by_hand(self, night, ten, monkeypatch):
        serve(night, 2, tag("ramp", on=ten[:5]))
        monkeypatch.setattr("sys.argv", ["tags", "--accept-smaller"])
        night.run("tags")
        assert self.tagged(night) == 5

    def test_an_empty_file_is_never_accepted(self, night, ten, monkeypatch):
        serve(night, 2)
        monkeypatch.setattr("sys.argv", ["tags", "--accept-smaller"])
        with pytest.raises(SystemExit):
            night.run("tags")
        assert self.tagged(night) == 10
