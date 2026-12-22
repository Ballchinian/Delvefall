#the scheduled job's promises: the steps run in order, a step that fails stops
#the ones that read what it writes, and a step that hangs is ended, because
#railway skips every later run while one is still going

import os
import subprocess

import pytest

from conftest import ROOT
from ingest import daily


@pytest.fixture
def step(tmp_path, monkeypatch):
    #real modules in real processes, each noting that it ran
    ran = tmp_path / "ran.txt"
    ran.write_text("")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))

    def make(name, body=""):
        note = "open(" + repr(str(ran)) + ", 'a').write('" + name + " ')\n"
        (tmp_path / (name + ".py")).write_text(body + "\n" + note)
        return name

    make.ran = lambda: ran.read_text().split()
    return make


def test_steps_run_in_the_order_given(step):
    daily.run([(step("second_by_name"), 1), (step("a_first_by_name"), 1)])
    assert step.ran() == ["second_by_name", "a_first_by_name"]


def test_a_failed_step_stops_the_rest_and_fails_the_job(step):
    with pytest.raises(subprocess.CalledProcessError):
        daily.run([(step("broken", "raise SystemExit(1)"), 1), (step("later"), 1)])
    assert step.ran() == []


def test_a_hung_step_is_ended_and_fails_the_job(step):
    hang = step("hang", "import time; time.sleep(30)")
    with pytest.raises(subprocess.TimeoutExpired):
        daily.run([(hang, 0.02), (step("later"), 1)])
    assert step.ran() == []


def test_every_scheduled_step_exists_and_follows_what_it_reads():
    names = [module for module, minutes in daily.STEPS]
    assert names == ["ingest.update", "ingest.tags", "ingest.salt", "ingest.decks", "ingest.attribute"]
    for name in names:
        assert os.path.exists(os.path.join(ROOT, name.replace(".", os.sep) + ".py"))