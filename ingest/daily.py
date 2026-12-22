#the whole daily update in one go, for railway's scheduled job:
#    python -m ingest.daily
#with DATABASE_URL and EMBED_MODEL_DIR set.
#
#each step is its own process, so the memory one took is handed back before the
#next starts, and a hung one can be killed. railway never ends a run by itself
#and skips the next ones while it is still going

import subprocess
import sys

#in minutes. update is long because a model swap embeds every line again, 86
#minutes on the first seed. the rest have never passed 4, so 20 is a hang.
#
#the order matters: decks has a foreign key into the cards update writes, and
#attribute reads what both update and tags wrote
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