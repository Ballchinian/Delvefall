#a process each, so memory is handed back and a hung step can be killed, which railway never does

import subprocess
import sys

from ingest import ping, run_log
from ingest.last_line import LastLine

#minutes. update is long because a model swap embeds every line. decks needs its cards, attribute needs both
STEPS = (
    ("ingest.update", 180),
    ("ingest.tags", 20),
    ("ingest.salt", 20),
    ("ingest.decks", 20),
    ("ingest.attribute", 20),
)


def run_step(module, minutes):
    #unbuffered, or a crash is printed before the lines that led to it
    command = [sys.executable, "-u", "-m", module]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as step:
        said = LastLine(step.stdout)
        try:
            code = step.wait(timeout=minutes * 60)
        except subprocess.TimeoutExpired:
            step.kill()
            raise
        finally:
            said.finish()
    if code:
        raise subprocess.CalledProcessError(code, command, output=said.text)


def why(e):
    #killed by the machine, which leaves whatever the step said last
    if e.returncode < 0:
        return "killed by signal " + str(-e.returncode) + ", last said: " + (e.output or "nothing")
    return e.output or "stopped with exit code " + str(e.returncode) + " and said nothing"


def end(run_id, failure=None):
    run_log.finish(run_id, failure)
    ping.send(failed=failure is not None)


def run(steps):
    run_id = run_log.start()
    for module, minutes in steps:
        print("== " + module, flush=True)
        run_log.begin_step(run_id, module)
        try:
            run_step(module, minutes)
        except subprocess.TimeoutExpired:
            end(run_id, "ran out of time after " + str(minutes) + " minutes")
            raise
        except subprocess.CalledProcessError as e:
            end(run_id, why(e))
            raise
    end(run_id)


if __name__ == "__main__":
    run(STEPS)
