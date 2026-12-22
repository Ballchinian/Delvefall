import os
import sys

import numpy as np
import pytest

from conftest import ROOT, needs_db

sys.path.insert(0, os.path.join(ROOT, "tools"))

#for the driver and not the rows, because the tool imports psycopg
pytestmark = needs_db

WEIGHTS = "d06f255a" + "0" * 56
RETRAIN = "e17a3c90" + "0" * 56


def npz(tmp_path, **trained):
    path = tmp_path / "tagprobe.npz"
    np.savez(path, tags=np.array(["draw-on-attack"]), weight=np.zeros((1, 768)), bias=np.zeros(1),
             **{k: np.array(v) for k, v in trained.items()})
    return str(path)


class TestWhatAProbeSaysItWasTrainedOn:
    def test_the_model_and_weights_come_back_as_text(self, tmp_path):
        #np.savez keeps a str as an array
        from load_tag_probe import read_probe
        got = read_probe(npz(tmp_path, model="test/model-a", sha256=WEIGHTS))[3]
        assert got == ("test/model-a", WEIGHTS)

    def test_a_probe_that_records_nothing_says_nothing(self, tmp_path):
        from load_tag_probe import read_probe
        assert read_probe(npz(tmp_path))[3] == (None, None)


class TestWhichProbesLoad:
    def test_the_same_weights_load(self):
        from load_tag_probe import mismatch
        assert mismatch(WEIGHTS, WEIGHTS) == ""

    def test_a_probe_trained_on_other_weights_is_refused_and_says_retrain(self):
        from load_tag_probe import mismatch
        why = mismatch(WEIGHTS, RETRAIN)
        assert WEIGHTS[:12] in why and RETRAIN[:12] in why
        assert "retrain" in why

    @pytest.mark.parametrize("trained,weights", [(None, WEIGHTS), (WEIGHTS, None)])
    def test_either_side_unknown_is_refused(self, trained, weights):
        from load_tag_probe import mismatch
        assert mismatch(trained, weights)
