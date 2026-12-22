#which model made the vectors, and how a new one goes live

import os
import json
import time

import psycopg

from common.concept import CALIBRATION as CONCEPT_CALIBRATION
from ingest.line_scores import line_counts

#the name. embed/model_release.json pins the weights, and a change in either embeds every line again
EMBED_MODEL = "BallchinianMan/mtg-tagtuned-embeddinggemma-300m"
EMBED_PROMPT = "task: sentence similarity | query: "
RELEASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "embed", "model_release.json")
#must match schema.sql, because a model swap builds the column from this
EMBED_TYPE = "halfvec(768)"

#belongs to this model: a new one needs its anchors fitted again
MECH_CALIBRATION = [(0.0, 0), (0.30, 30), (0.42, 45), (0.62, 65), (0.76, 80), (0.90, 92), (1.0, 100)]


def set_meta(conn, key, value):
    conn.execute("""
        INSERT INTO meta (key, value) VALUES (%s, %s)
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
    """, (key, value))


def publish_calibration(conn):
    #the site reads these every 5 minutes, so they must land with the vectors they were fitted to
    for key, cal in (("mech_calibration", MECH_CALIBRATION),
                     ("concept_calibration", CONCEPT_CALIBRATION)):
        set_meta(conn, key, json.dumps(cal))


def model_release():
    #checked by sha256, because a retrained model can keep its name
    with open(RELEASE, encoding="utf-8") as f:
        rel = json.load(f)
    if rel["hf_repo"] != EMBED_MODEL:
        raise SystemExit("embed/model_release.json is a release of " + rel["hf_repo"] +
                         " and EMBED_MODEL is " + EMBED_MODEL)
    folder = os.environ.get("EMBED_MODEL_DIR")
    if folder:
        try:
            with open(os.path.join(folder, ".sha256"), encoding="utf-8") as f:
                stamp = f.read().strip()
        except OSError:
            stamp = ""
        if stamp != rel["sha256"]:
            raise SystemExit(folder + " holds " + ("weights " + stamp[:12] if stamp else "no .sha256 stamp") +
                             " and model_release.json names " + rel["sha256"][:12] +
                             ": python embed/fetch_model.py --dest " + folder)
    return rel


def swapping_models(conn, sha256):
    #no sha means a database from before it was recorded, whose vectors are this release's
    said = dict(conn.execute("""SELECT key, value FROM meta WHERE key IN
        ('embed_model', 'embed_sha256', 'tag_probe_model', 'tag_probe_sha256')""").fetchall())
    if said.get("embed_model") == EMBED_MODEL and not said.get("embed_sha256"):
        print("meta names " + EMBED_MODEL + " and no weights, recording " + sha256[:12])
        set_meta(conn, "embed_sha256", sha256)
        said["embed_sha256"] = sha256
        if said.get("tag_probe_model") == EMBED_MODEL and not said.get("tag_probe_sha256"):
            set_meta(conn, "tag_probe_sha256", sha256)
    changed = said.get("embed_model") != EMBED_MODEL or said.get("embed_sha256") != sha256
    if not changed:
        publish_calibration(conn)
    conn.commit()
    return changed


def record_run(conn, updated_at, model_changed, sha256):
    #not committed here: this and the new vectors go live in main's commit
    set_meta(conn, "scryfall_updated_at", updated_at)
    set_meta(conn, "embed_model", EMBED_MODEL)
    set_meta(conn, "embed_sha256", sha256)
    if model_changed:
        publish_calibration(conn)


def build_aside(conn):
    from ingest import rebuild_lines
    rebuild_lines.constrain(conn)
    print("building lines_new's indexes, the hnsw graph takes minutes...")
    rebuild_lines.index(conn)
    print("checking lines_new's recall against exact searches, about ten minutes...")
    report = rebuild_lines.check(conn)
    rebuild_lines.record(conn, report)
    rebuild_lines.describe(report)
    return report["passed"]


SWAP_TRIES = 5


def swap_in(conn):
    #in the run's transaction, so the vectors and the model's name go live together. counted before the locks
    from ingest import rebuild_lines
    conn.execute("CREATE TEMP TABLE line_stats_new ON COMMIT DROP AS " + line_counts("lines_new"))
    for attempt in range(SWAP_TRIES):
        try:
            with conn.transaction():
                waited, _ = rebuild_lines.exchange(conn, "lines_new", "lines_old", check=False,
                                                   also=("line_stats",))
                conn.execute("TRUNCATE line_tags")
                conn.execute("TRUNCATE line_stats")
                conn.execute("INSERT INTO line_stats SELECT * FROM line_stats_new")
            print("lines_new is live as lines, after waiting %.0fms for searches to finish" % (waited * 1000))
            return
        except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected):
            if attempt == SWAP_TRIES - 1:
                raise
            print("searches held lines past the lock timeout, trying again in 10s")
            time.sleep(10)
