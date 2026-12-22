#postgres never hands a table's empty space back, so the rows move to a fresh table that takes the name

import os
import sys
import time
import argparse

import psycopg
from psycopg import sql
from pgvector.psycopg import register_vector

from common import locks
from common.connection import KEEPALIVE
from ingest.embed_model import EMBED_TYPE

COLUMNS = ["id", "oracle_id", "line_text", "embedding", "nn_sim", "face", "whole"]

#schema.sql's indexes on lines. anything else there stops the tool, or the swap would lose it
INDEXES = {
    "_oracle_id": "CREATE INDEX {t}_oracle_id ON {t} (oracle_id)",
    "_embedding_hnsw": "CREATE INDEX {t}_embedding_hnsw ON {t} USING hnsw (embedding {ops}) "
                       "WITH (m = 64, ef_construction = 400) WHERE (NOT whole)",
}
CONSTRAINTS = {
    "_pkey": "ALTER TABLE {t} ADD CONSTRAINT {t}_pkey PRIMARY KEY (id)",
    "_oracle_id_fkey": "ALTER TABLE {t} ADD CONSTRAINT {t}_oracle_id_fkey FOREIGN KEY (oracle_id) "
                       "REFERENCES cards(oracle_id) ON DELETE CASCADE",
}

#every search behind a waiting swap queues for this long
LOCK_TIMEOUT = "3s"

#about 1,100 texts, each searched twice, in ten minutes
GROUPS, NEAR, RANDOM = 25, 40, 300
TOLERANCE = 1e-3
PASSED = "recall check passed"

#must match nearest_to in web/logic/similar.py, because its filters decide how far the walk goes
HUNT = ("SELECT 1 - (l.embedding <=> %s) AS sim FROM lines_new l JOIN cards c ON c.oracle_id = l.oracle_id "
        "WHERE l.oracle_id <> %s AND NOT l.whole AND l.embedding IS NOT NULL "
        "ORDER BY l.embedding <=> %s LIMIT 400")

#+ 0 rules the index out. enable_* is not enough, because a prepared plan outlives the setting
EXACT = HUNT.replace("ORDER BY l.embedding <=> %s", "ORDER BY (l.embedding <=> %s) + 0")


class Refused(Exception):
    pass


def exists(conn, table):
    return conn.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is not None


def fingerprint(conn, table):
    #the vectors are left out, because reading them is the slow part
    return conn.execute("""
        SELECT count(*), coalesce(max(id), 0),
               coalesce(sum(hashtextextended(id || '|' || line_text || '|' || coalesce(nn_sim::text, '') ||
                                             '|' || face || '|' || whole, 0)::numeric), 0)
        FROM """ + table).fetchone()


def expect_the_schema_shape(conn):
    columns = [r[0] for r in conn.execute("""
        SELECT attname FROM pg_attribute
        WHERE attrelid = 'lines'::regclass AND attnum > 0 AND NOT attisdropped ORDER BY attnum""")]
    if sorted(columns) != sorted(COLUMNS):
        raise Refused("lines has columns " + ", ".join(columns) + ", expected " + ", ".join(COLUMNS) +
                      ". a trial column (embedding_v2) is dropped or promoted before a rebuild")
    names = {r[0] for r in conn.execute("""
        SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
        WHERE i.indrelid = 'lines'::regclass""")}
    #postgres 18 lists NOT NULL here, and LIKE copies those
    names |= {r[0] for r in conn.execute("""SELECT conname FROM pg_constraint
                                            WHERE conrelid = 'lines'::regclass AND contype <> 'n'""")}
    wanted = {"lines" + k for k in list(INDEXES) + list(CONSTRAINTS)}
    if names != wanted:
        raise Refused("lines carries " + ", ".join(sorted(names)) + ", this tool rebuilds " + ", ".join(sorted(wanted)))
    pointing = {r[0] for r in conn.execute("SELECT conname FROM pg_constraint WHERE confrelid = 'lines'::regclass")}
    if pointing != {"line_tags_line_id_fkey"}:
        raise Refused("tables pointing at lines: " + ", ".join(sorted(pointing)) + ", this tool repoints line_tags only")


def alone(conn):
    #the ingest holds this lock while it runs
    if not locks.claim(conn):
        raise Refused("an ingest run holds the lock. it takes 7 to 12 minutes, so try again after that")


def clear(conn):
    for t in ("lines_new", "lines_old"):
        if exists(conn, t):
            raise Refused(t + " already exists, from a rebuild that never finished. --swap, --rollback, "
                          "--drop-old or --discard it first")
    expect_the_schema_shape(conn)


def create(conn):
    alone(conn)
    clear(conn)
    conn.execute("CREATE TABLE lines_new (LIKE lines INCLUDING DEFAULTS INCLUDING STORAGE)")
    conn.execute("ALTER TABLE lines_new ALTER COLUMN embedding TYPE " + EMBED_TYPE)


#in three commits, because every search queues behind a schema change waiting on this
def fill(conn):
    create(conn)
    cols = ", ".join(COLUMNS)
    conn.execute("INSERT INTO lines_new (" + cols + ") SELECT " + cols + " FROM lines ORDER BY id")


def constrain(conn):
    for sql in CONSTRAINTS.values():
        conn.execute(sql.format(t="lines_new"))


def index(conn):
    #after the fill, or matches go missing. 0 workers: railway's /dev/shm is too small for one
    conn.execute("SET LOCAL max_parallel_maintenance_workers = 0")
    conn.execute("SET LOCAL maintenance_work_mem = '512MB'")
    ops = EMBED_TYPE.split("(")[0] + "_cosine_ops"
    for sql in INDEXES.values():
        conn.execute(sql.format(t="lines_new", ops=ops))
    conn.execute("ANALYZE lines_new")


def sample(conn):
    #a broken graph loses the texts next to the biggest groups of identical lines
    texts = set()
    for group, vec in conn.execute("""
            SELECT DISTINCT ON (line_text) line_text, embedding FROM lines_new
            WHERE NOT whole AND line_text IN (SELECT line_text FROM lines_new WHERE NOT whole
                                              GROUP BY line_text ORDER BY count(*) DESC LIMIT %s)
            ORDER BY line_text, id""", (GROUPS,)).fetchall():
        texts.update(r[0] for r in conn.execute("""
            SELECT line_text FROM lines_new WHERE NOT whole AND line_text <> %s
            GROUP BY line_text ORDER BY min(embedding <=> %s) LIMIT %s""", (group, vec, NEAR)))
    texts.update(r[0] for r in conn.execute("""
        SELECT line_text FROM (SELECT DISTINCT line_text FROM lines_new WHERE NOT whole) t
        ORDER BY random() LIMIT %s""", (RANDOM,)))
    return conn.execute("""
        SELECT DISTINCT ON (line_text) line_text, oracle_id, embedding FROM lines_new
        WHERE NOT whole AND line_text = ANY(%s) ORDER BY line_text, id""", (sorted(texts),)).fetchall()


def verdict(found, exact):
    #scores and not names, because tied lines come back in any order
    hits = sum(1 for a, b in zip(found[:20], exact[:20]) if abs(a - b) < TOLERANCE)
    blind = bool(exact) and (not found or found[0] < exact[0] - TOLERANCE)
    return hits, blind


def check(conn):
    #for the session and not LOCAL, so no snapshot stays open for ten minutes
    rows = sample(conn)
    if not rows:
        return {"texts": 0, "passed": False, "worst": [], "blind": 0, "below_20": 0,
                "reason": "lines_new has no searchable rows"}
    conn.execute("SET hnsw.ef_search = 400; SET hnsw.iterative_scan = 'strict_order'; "
                 "SET max_parallel_workers_per_gather = 0")
    try:
        exact = [[r[0] for r in conn.execute(EXACT, (vec, oid, vec))] for _, oid, vec in rows]
        #sort off too, or a small table is read whole and sorted. unprepared, so EXPLAIN shows the real plan
        conn.execute("SET enable_seqscan = off; SET enable_sort = off")
        _, oid, vec = rows[0]
        plan = " ".join(r[0] for r in conn.execute("EXPLAIN " + HUNT, (vec, oid, vec)))
        if "lines_new_embedding_hnsw" not in plan:
            return {"texts": len(rows), "passed": False, "worst": [], "blind": 0, "below_20": 0,
                    "reason": "the search did not walk lines_new_embedding_hnsw"}
        index = [[r[0] for r in conn.execute(HUNT, (vec, oid, vec), prepare=False)] for _, oid, vec in rows]
    finally:
        conn.execute("RESET enable_seqscan; RESET enable_sort; RESET max_parallel_workers_per_gather; "
                     "RESET hnsw.iterative_scan; RESET hnsw.ef_search")
    scored = []
    for (text, _, _), index_sims, exact_sims in zip(rows, index, exact):
        hits, blind = verdict(index_sims, exact_sims)
        scored.append((hits, blind, text, index_sims[0] if index_sims else 0.0, exact_sims[0] if exact_sims else 0.0))
    blind = sum(1 for s in scored if s[1])
    return {"texts": len(rows), "passed": blind == 0, "blind": blind,
            "below_20": sum(1 for s in scored if s[0] < 20),
            "worst": sorted((s for s in scored if s[0] < 20), key=lambda s: (not s[1], s[0]))[:10],
            "reason": "%d of the %d sampled texts miss their best match" % (blind, len(rows))}


def record(conn, report):
    #on the table itself, so only a checked lines_new can vouch for itself
    note = "%s: %d texts, %d missing their best match, %d below 20/20" % (
        PASSED if report["passed"] else "recall check FAILED", report["texts"], report["blind"], report["below_20"])
    conn.execute(sql.SQL("COMMENT ON TABLE lines_new IS {}").format(sql.Literal(note)))


def describe(report):
    print("recall over %d texts: %d miss their best match, %d fall below 20/20"
          % (report["texts"], report["blind"], report["below_20"]))
    for hits, blind, text, best, true in report["worst"]:
        print("  %2d/20  best %.4f of %.4f%s  %s" % (hits, best, true, "  MISSES ITS BEST" if blind else "", text[:60]))


def show(conn, report):
    size = lambda t: conn.execute("SELECT pg_total_relation_size(%s)", (t,)).fetchone()[0] / 1e6
    print("rows: lines %d, lines_new %d" % (fingerprint(conn, "lines")[0], fingerprint(conn, "lines_new")[0]))
    print("size: lines %.0fmb, lines_new %.0fmb" % (size("lines"), size("lines_new")))
    describe(report)
    if report["passed"]:
        print("\nif that all reads right: python -m ingest.rebuild_lines --swap")
    else:
        print("\ndo not swap, --swap will refuse: " + report["reason"])


def exchange(conn, incoming, outgoing, check=True, also=()):
    #SHARE lets searches run while the rows are compared. the renames take every lock at once, or a search deadlocks
    alone(conn)
    conn.execute("SET LOCAL lock_timeout = '" + LOCK_TIMEOUT + "'")
    conn.execute("LOCK TABLE lines IN SHARE MODE")
    #asked again under the lock, because a key added since would stay on the old table
    expect_the_schema_shape(conn)
    if check and fingerprint(conn, "lines") != fingerprint(conn, incoming):
        raise Refused("lines has changed since " + incoming + " was copied from it")
    note = conn.execute("SELECT obj_description(%s::regclass, 'pg_class')", (incoming,)).fetchone()[0]
    if incoming == "lines_new" and not (note or "").startswith(PASSED):
        raise Refused("lines_new has not passed the recall check (" + (note or "never run") +
                      "). python -m ingest.rebuild_lines --check runs it again")
    seq = conn.execute("SELECT pg_get_serial_sequence('lines', 'id')").fetchone()[0]
    asked = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    conn.execute("LOCK TABLE " + ", ".join(("lines", incoming, "line_tags") + tuple(also)) +
                 " IN ACCESS EXCLUSIVE MODE")
    held = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    conn.execute("ALTER TABLE line_tags DROP CONSTRAINT line_tags_line_id_fkey")
    for old, new in (("lines", outgoing), (incoming, "lines")):
        conn.execute("ALTER TABLE " + old + " RENAME TO " + new)
        for suffix in CONSTRAINTS:
            conn.execute("ALTER TABLE " + new + " RENAME CONSTRAINT " + old + suffix + " TO " + new + suffix)
        for suffix in INDEXES:
            conn.execute("ALTER INDEX " + old + suffix + " RENAME TO " + new + suffix)
    conn.execute("ALTER SEQUENCE " + seq + " OWNED BY lines.id")
    #the verdict was for this copy only
    conn.execute("COMMENT ON TABLE lines IS NULL")
    #NOT VALID skips the scan under the lock. validate() does it after
    conn.execute("ALTER TABLE line_tags ADD CONSTRAINT line_tags_line_id_fkey FOREIGN KEY (line_id) "
                 "REFERENCES lines(id) ON DELETE CASCADE NOT VALID")
    done = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    return (held - asked).total_seconds(), (done - held).total_seconds()


def forget_what_was_missed(conn):
    #cards changed since the swap: an emptied hash makes the next run embed them again
    return conn.execute("""
        UPDATE cards SET text_hash = '' WHERE oracle_id IN (
            SELECT oracle_id FROM (SELECT oracle_id, line_text, face, whole FROM lines_new
                                   EXCEPT SELECT oracle_id, line_text, face, whole FROM lines) missed
            UNION
            SELECT oracle_id FROM (SELECT oracle_id, line_text, face, whole FROM lines
                                   EXCEPT SELECT oracle_id, line_text, face, whole FROM lines_new) stale)
    """).rowcount


def validate(conn):
    conn.execute("ALTER TABLE line_tags VALIDATE CONSTRAINT line_tags_line_id_fkey")


def drop(conn, table):
    #the foreign key makes this lock cards, and every card page waits behind it
    alone(conn)
    if not exists(conn, table):
        raise Refused("there is no " + table)
    conn.execute("SET LOCAL lock_timeout = '" + LOCK_TIMEOUT + "'")
    conn.execute("DROP TABLE " + table)


def main():
    ap = argparse.ArgumentParser()
    act = ap.add_mutually_exclusive_group()
    act.add_argument("--check", action="store_true")
    act.add_argument("--swap", action="store_true")
    act.add_argument("--rollback", action="store_true")
    act.add_argument("--drop-old", action="store_true")
    act.add_argument("--discard", action="store_true")
    ap.add_argument("--force", action="store_true", help="roll back over writes the new table has taken")
    args = ap.parse_args()

    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        print("set DATABASE_URL first (the postgres connection string)")
        sys.exit(1)
    conn = psycopg.connect(db_url, **KEEPALIVE)
    register_vector(conn)
    try:
        if args.swap or args.rollback:
            incoming, outgoing = ("lines_new", "lines_old") if args.swap else ("lines_old", "lines_new")
            if not exists(conn, incoming):
                raise Refused("there is no " + incoming)
            if exists(conn, outgoing):
                raise Refused(outgoing + " already exists")
            waited, held = exchange(conn, incoming, outgoing, check=args.swap or not args.force)
            forgotten = forget_what_was_missed(conn) if args.rollback and args.force else 0
            conn.commit()
            print("%s is live as lines: waited %.0fms for searches to finish, then held them %.0fms"
                  % (incoming, waited * 1000, held * 1000))
            if forgotten:
                print("%d cards changed after the swap, and the next ingest embeds them again" % forgotten)
            validate(conn)
            conn.commit()
            print("line_tags' foreign key validated")
        elif args.drop_old or args.discard:
            t = "lines_old" if args.drop_old else "lines_new"
            drop(conn, t)
            conn.commit()
            print("dropped " + t)
        else:
            if args.check:
                alone(conn)
                if not exists(conn, "lines_new"):
                    raise Refused("there is no lines_new")
                conn.commit()
            else:
                for step, what in ((fill, "copying lines into lines_new at " + EMBED_TYPE),
                                   (constrain, "adding its keys"),
                                   (index, "building its indexes, the hnsw graph takes minutes")):
                    started = time.time()
                    print(what + "...")
                    step(conn)
                    conn.commit()
                    print("  %.0fs" % (time.time() - started))
            started = time.time()
            print("checking lines_new's recall against exact searches, about ten minutes...")
            conn.autocommit = True
            report = check(conn)
            record(conn, report)
            print("  %.0fs" % (time.time() - started))
            show(conn, report)
    except Refused as e:
        conn.rollback()
        print("refused, nothing changed: " + str(e))
        sys.exit(1)
    except psycopg.errors.LockNotAvailable:
        conn.rollback()
        print("refused, nothing changed: a query held the table past the " + LOCK_TIMEOUT +
              " lock timeout. try again")
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
