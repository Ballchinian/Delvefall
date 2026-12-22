#a process each, so memory is handed back and a hung step can be killed, which railway never does

import subprocess
import sys

#minutes. update is long because a model swap embeds every line. decks needs its cards, attribute needs both
STEPS = (
    ("ingest.update", 180),
    ("ingest.tags", 20),
    ("ingest.salt", 20),
    ("ingest.decks", 20),
    ("ingest.attribute", 20),
)


def run(steps):
    for module, minutes in steps:
        print("== " + module, flush=True)
        subprocess.run([sys.executable, "-m", module], check=True, timeout=minutes * 60)


if __name__ == "__main__":
    run(STEPS)