import contextlib

import pytest

from nightly import MTGJSON, night

CARDS_FILE = MTGJSON + "AtomicCards.json.xz"


def face(oid, score=None):
    f = {"identifiers": {"scryfallOracleId": oid}}
    if score is not None:
        f["edhrecSaltiness"] = score
    return f


def salt(night, oid):
    return night.rows("SELECT salt FROM cards WHERE oracle_id = %s", oid)[0][0]


@pytest.fixture
def stasis(night):
    oid = night.card("Stasis")
    night.serve_salt("v1", {"Stasis": [face(oid, 1.5)]})
    night.run("salt")
    assert salt(night, oid) == 1.5
    return oid


class TestScores:
    def test_each_card_gets_the_score_of_its_oracle_id_not_of_its_name(self, night):
        stasis, bear = night.card("Stasis"), night.card("Runeclaw Bear")
        night.serve_salt("v1", {"Runeclaw Bear": [face(stasis, 2.5)], "Stasis": [face(bear, 0.25)]})
        night.run("salt")
        assert (salt(night, stasis), salt(night, bear)) == (2.5, 0.25)

    def test_no_votes_is_unknown_and_a_real_zero_stays_zero(self, night):
        unvoted, zero, voted = night.card("Unvoted"), night.card("Zero"), night.card("Voted")
        night.serve_salt("v1", {"Unvoted": [face(unvoted)], "Zero": [face(zero, 0)], "Voted": [face(voted, 1)]})
        night.run("salt")
        assert [salt(night, c) for c in (unvoted, zero, voted)] == [None, 0, 1]

    def test_two_faces_share_the_score_whichever_face_carries_it(self, night):
        front, back = night.card("Fire // Ice"), night.card("Wear // Tear")
        night.serve_salt("v1", {"Fire // Ice": [face(front, 0.5), face(front)],
                                "Wear // Tear": [face(back), face(back, 0.75)]})
        night.run("salt")
        assert (salt(night, front), salt(night, back)) == (0.5, 0.75)

    def test_unknown_cards_and_faces_without_an_id_are_ignored(self, night):
        known = night.card("Known")
        night.serve_salt("v1", {"Stranger": [face("00000000-0000-4000-8000-000000000001", 3)],
                                "No id": [{"edhrecSaltiness": 2}],
                                "Known": [face(known, 1)]})
        night.run("salt")
        assert night.rows("SELECT name, salt FROM cards") == [("Known", 1)]


class TestVersions:
    def test_only_a_new_version_is_downloaded_and_its_scores_land(self, night, stasis):
        night.asked.clear()
        night.run("salt")
        assert CARDS_FILE not in night.asked
        night.serve_salt("v2", {"Stasis": [face(stasis, 2)]})
        night.run("salt")
        assert salt(night, stasis) == 2


class TestBadNights:
    def test_a_failed_download_fails_the_step_keeps_scores_and_is_tried_again(self, night, stasis):
        night.serve_salt("v2", {"Stasis": [face(stasis, 2)]})
        night.fail(CARDS_FILE)
        with pytest.raises((Exception, SystemExit)):
            night.run("salt")
        assert salt(night, stasis) == 1.5
        night.fail(CARDS_FILE, times=0)
        night.run("salt")
        assert salt(night, stasis) == 2

    def test_a_brief_failure_is_retried(self, night):
        oid = night.card("Stasis")
        night.serve_salt("v1", {"Stasis": [face(oid, 1.5)]})
        night.fail(CARDS_FILE, times=1)
        night.run("salt")
        assert salt(night, oid) == 1.5

    def test_a_file_without_any_scores_wipes_nothing(self, night, stasis):
        night.serve_salt("v2", {"Stasis": [face(stasis)]})
        night.asked.clear()
        with contextlib.suppress(Exception, SystemExit):
            night.run("salt")
        assert CARDS_FILE in night.asked
        assert salt(night, stasis) == 1.5
