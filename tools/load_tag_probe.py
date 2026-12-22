#DELETE and not TRUNCATE, which would make /custom wait

import os
import sys
import argparse

import numpy as np
import psycopg
from pgvector.psycopg import register_vector

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "training"))

from common import locks
from common.connection import KEEPALIVE

PROBE = os.path.join(ROOT, "training", "tagdata", "tagprobe.npz")

#needs the type line, which typed text lacks
UNSEEN = ("single-target-instant-sorcery",)


def read_probe(path):
    z = np.load(path, allow_pickle=True)
    trained = (str(z["model"]), str(z["sha256"])) if "sha256" in z.files else (None, None)
    return list(z["tags"]), z["weight"].astype(np.float32), z["bias"].astype(np.float32), trained


def mismatch(trained, weights):
    #loading the same file again stamps the same old weights, so only a new probe helps
    retrain = ("refreeze (training/freeze_tagdata.py), retrain (training/make_tagprobe.py), "
               "then load")
    if not trained:
        return "the probe records no weights it was trained against: " + retrain
    if not weights:
        return "meta has no embed_sha256: run the ingest against this database first"
    if trained != weights:
        return ("the probe was trained against weights " + trained[:12] + " and the vectors are " +
                weights[:12] + ": " + retrain)
    return ""


def read_banned():
    from make_tagreview import read_verdicts
    banned = {t for t, v in read_verdicts().items() if v in ("card", "junk")}
    return banned | set(UNSEEN)


def carried(conn):
    #tags with no probe too, because tag_chips reads descriptions through this table
    return {r[0] for r in conn.execute("SELECT DISTINCT tag FROM card_tags")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", default=PROBE, help="the npz make_tagprobe.py wrote")
    ap.add_argument("--dry-run", action="store_true", help="say what would be written and stop")
    args = ap.parse_args()

    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        print("set DATABASE_URL first (the postgres connection string)")
        sys.exit(1)
    if not os.path.exists(args.probe):
        print(args.probe + " is not there. train it first: python training/make_tagprobe.py")
        sys.exit(1)

    tags, weight, bias, (trained_on, trained) = read_probe(args.probe)
    banned = read_banned()
    print("probe: %d tags, %d dims" % (len(tags), weight.shape[1]))
    print("never a chip: %d tags" % len(banned))

    conn = psycopg.connect(db_url, **KEEPALIVE)
    register_vector(conn)
    if not locks.claim(conn):
        print("something else holds the ingest lock, waiting for it...")
        locks.hold(conn)

    on_cards = carried(conn)
    print("tags on cards: %d" % len(on_cards))

    #what views/custom.py checks before it shows a chip
    said = dict(conn.execute("SELECT key, value FROM meta WHERE key IN ('embed_model', 'embed_sha256')"))
    weights = said.get("embed_sha256")
    print("vectors: %s at %s" % (said.get("embed_model") or "no embed_model",
                                 (weights or "no embed_sha256")[:12]))
    print("probe trained against: %s at %s" % (trained_on or "no model", (trained or "no sha256")[:12]))
    why = mismatch(trained, weights)
    if why:
        print(why)

    every = sorted(set(tags) | on_cards | banned)
    probe_of = {t: i for i, t in enumerate(tags)}
    rows = []
    for tag in every:
        i = probe_of.get(tag)
        rows.append((tag,
                     None if i is None else weight[i],
                     None if i is None else float(bias[i]),
                     tag in banned))
    print("%d rows: %d with a probe, %d without" %
          (len(rows), sum(1 for r in rows if r[1] is not None),
           sum(1 for r in rows if r[1] is None)))

    if args.dry_run:
        print("dry run, nothing written")
        conn.close()
        return

    #schema.sql or web/ creates the table, and neither may have run yet
    if conn.execute("SELECT to_regclass('tag_probe')").fetchone()[0] is None:
        print("tag_probe is not in this database yet: deploy web, or let the daily "
              "ingest run, and try again")
        conn.close()
        sys.exit(1)

    #or noise would be shown as chips
    if why:
        print("refused, nothing written")
        conn.close()
        sys.exit(1)

    #the first SELECT opened a transaction, so conn.transaction() here would commit nothing
    conn.execute("DELETE FROM tag_probe")
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO tag_probe (tag, w, b, banned) "
                        "VALUES (%s, %s, %s, %s)", rows)
    #with the rows, so the stamp always names the right weights
    for key, value in (("tag_probe_model", trained_on), ("tag_probe_sha256", trained)):
        conn.execute("INSERT INTO meta (key, value) VALUES (%s, %s) "
                     "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (key, value))
    conn.commit()
    print("wrote %d rows to tag_probe, stamped %s at %s" % (len(rows), trained_on, trained[:12]))
    conn.close()


if __name__ == "__main__":
    sys.exit(main())
