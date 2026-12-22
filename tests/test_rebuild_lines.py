#each test has its own schema and is rolled back

import os
import re

import numpy as np
import pytest

from conftest import ROOT, TEST_DB, needs_db


def statements_about_lines():
    with open(os.path.join(ROOT, "common", "schema.sql"), encoding="utf-8") as f:
        sql = "\n".join(line for line in f.read().splitlines() if not line.lstrip().startswith("--"))
    #a $$ body holds its own semicolons
    statements = re.findall(r"(?:\$\$.*?\$\$|[^;])+", sql, re.S)
    wanted = re.compile(r"(CREATE TABLE IF NOT EXISTS (lines|line_tags|line_stats) |"
                        r"CREATE OR REPLACE FUNCTION pg_temp\.add_column|"
                        r"SELECT pg_temp\.add_column\('lines'|"
                        r"CREATE INDEX IF NOT EXISTS \w+ ON (lines|line_tags) |DO \$\$)")
    return [s.strip() for s in statements if wanted.match(s.strip())]


def shape(conn):
    indexes = sorted(r[0] for r in conn.execute(
        "SELECT pg_get_indexdef(indexrelid) FROM pg_index WHERE indrelid = 'lines'::regclass"))
    keys = sorted(conn.execute("""
        SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint
        WHERE conrelid = 'lines'::regclass OR confrelid = 'lines'::regclass""").fetchall())
    return indexes, keys


def embedding_type(conn):
    return conn.execute("""SELECT format_type(atttypid, atttypmod) FROM pg_attribute
                           WHERE attrelid = 'lines'::regclass AND attname = 'embedding'""").fetchone()[0]


def let_go_of_the_ingest_lock(conn):
    conn.execute("SELECT pg_advisory_unlock_all()")


def wait_for_the_ingest_lock_to_be_free(conn):
    #postgres can still hold a closed connection's lock for a few milliseconds
    from common import locks
    conn.execute("SET lock_timeout = '10s'")
    locks.hold(conn)
    let_go_of_the_ingest_lock(conn)
    conn.execute("RESET lock_timeout")


@pytest.fixture
def conn():
    import psycopg
    from pgvector.psycopg import register_vector

    c = psycopg.connect(TEST_DB)
    wait_for_the_ingest_lock_to_be_free(c)
    register_vector(c)
    c.execute("CREATE SCHEMA rebuild_check")
    #not LOCAL: a commit would drop it and build the tables in public
    c.execute("SET search_path TO rebuild_check, public")
    c.execute("CREATE TABLE cards (oracle_id uuid PRIMARY KEY)")
    for statement in statements_about_lines():
        c.execute(statement)
    c.fresh = shape(c)
    c.fresh_type = embedding_type(c)

    c.execute("DROP INDEX lines_embedding_hnsw")
    c.execute("ALTER TABLE lines ALTER COLUMN embedding TYPE vector(768)")
    c.execute("CREATE INDEX lines_embedding_hnsw ON lines USING hnsw (embedding vector_cosine_ops) "
              "WITH (m = 32, ef_construction = 200) WHERE (NOT whole)")
    rng = np.random.default_rng(11)
    for k in range(6):
        oid = "00000000-0000-4000-8000-0000000bb%03d" % k
        c.execute("INSERT INTO cards VALUES (%s)", (oid,))
        for j in range(3):
            v = rng.standard_normal(768).astype(np.float32)
            line_id = c.execute("""INSERT INTO lines (oracle_id, line_text, embedding, nn_sim, whole)
                                   VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                                (oid, "line %d of card %d" % (j, k), v / np.linalg.norm(v), 0.1 * j, j == 2)).fetchone()[0]
            c.execute("INSERT INTO line_tags (line_id, tag, lift) VALUES (%s, 'fixture', 2.0)", (line_id,))
    yield c
    c.rollback()
    c.execute("DROP SCHEMA IF EXISTS rebuild_check CASCADE")
    c.commit()
    c.close()


def build(conn):
    from ingest import rebuild_lines
    rebuild_lines.fill(conn)
    rebuild_lines.constrain(conn)
    rebuild_lines.index(conn)


def rebuild(conn):
    from ingest import rebuild_lines
    build(conn)
    rebuild_lines.record(conn, rebuild_lines.check(conn))
    rebuild_lines.exchange(conn, "lines_new", "lines_old")
    rebuild_lines.validate(conn)


def rows(conn):
    return {r[0]: r[1:] for r in conn.execute(
        "SELECT id, oracle_id, line_text, nn_sim, face, whole, embedding FROM lines ORDER BY id")}


@needs_db
class TestTheRebuiltTableIsTheOneSchemaSqlBuilds:
    def test_every_row_arrives_at_the_schema_type_with_its_vector(self, conn):
        before = rows(conn)
        rebuild(conn)
        after = rows(conn)
        assert embedding_type(conn) == conn.fresh_type
        assert sorted(after) == sorted(before)
        for line_id, row in before.items():
            assert after[line_id][:-1] == row[:-1]
            #the worst live vector measured 0.99999982
            assert float(np.dot(row[-1].to_numpy(), after[line_id][-1].to_numpy().astype(np.float32))) > 0.9999

    def test_it_carries_the_indexes_and_keys_schema_sql_hangs_on_lines(self, conn):
        rebuild(conn)
        assert shape(conn) == conn.fresh


@needs_db
class TestSchemaSqlAppliesEitherSideOfTheRebuild:
    def test_it_leaves_a_vector_column_and_its_index_alone(self, conn):
        #schema.sql runs before the rebuild as well as after
        for statement in statements_about_lines():
            conn.execute(statement)
        assert embedding_type(conn) == "vector(768)"
        assert "vector_cosine_ops" in conn.execute(
            "SELECT pg_get_indexdef('lines_embedding_hnsw'::regclass)").fetchone()[0]

    def test_it_leaves_the_rebuilt_halfvec_column_alone(self, conn):
        rebuild(conn)
        for statement in statements_about_lines():
            conn.execute(statement)
        assert shape(conn) == conn.fresh


@needs_db
class TestTheOldTableCanGo:
    def test_new_lines_still_get_ids_once_it_is_dropped(self, conn):
        #the sequence belongs to the old column
        rebuild(conn)
        highest = conn.execute("SELECT max(id) FROM lines").fetchone()[0]
        conn.execute("DROP TABLE lines_old")
        new_id = conn.execute("""INSERT INTO lines (oracle_id, line_text, embedding)
                                 VALUES ('00000000-0000-4000-8000-0000000bb000', 'Flying', %s) RETURNING id""",
                              (np.ones(768, dtype=np.float32),)).fetchone()[0]
        assert new_id > highest


@needs_db
class TestTheSwapOnlyHappensOverWhatWasCopied:
    def test_a_write_after_the_copy_refuses_the_swap(self, conn):
        from ingest import rebuild_lines
        build(conn)
        rebuild_lines.record(conn, rebuild_lines.check(conn))
        conn.execute("UPDATE lines SET nn_sim = 0.25 WHERE id = (SELECT min(id) FROM lines)")
        with pytest.raises(rebuild_lines.Refused):
            rebuild_lines.exchange(conn, "lines_new", "lines_old")
        assert embedding_type(conn) == "vector(768)"

    def test_a_forced_rollback_leaves_nothing_the_ingest_thinks_is_embedded(self, conn, monkeypatch,
                                                                            capsys):
        import sys
        import urllib.parse

        from ingest import rebuild_lines

        conn.execute("ALTER TABLE cards ADD COLUMN text_hash text NOT NULL DEFAULT 'embedded'")
        rebuild(conn)
        rewritten, added = "00000000-0000-4000-8000-0000000bb000", "00000000-0000-4000-8000-0000000bb006"
        vec = np.ones(768, dtype=np.float32) / 768 ** 0.5
        conn.execute("DELETE FROM lines WHERE oracle_id = %s", (rewritten,))
        conn.execute("INSERT INTO cards VALUES (%s, 'embedded')", (added,))
        for oid in (rewritten, added):
            conn.execute("INSERT INTO lines (oracle_id, line_text, embedding) VALUES (%s, 'new text', %s)",
                         (oid, vec))
        conn.commit()
        #the rebuild holds the lock on this connection, and main opens another
        let_go_of_the_ingest_lock(conn)

        monkeypatch.setenv("DATABASE_URL", TEST_DB + ("&" if "?" in TEST_DB else "?") + "options=" +
                           urllib.parse.quote("-c search_path=rebuild_check,public"))
        monkeypatch.setattr(sys, "argv", ["rebuild_lines", "--rollback", "--force"])
        rebuild_lines.main()
        assert "2 cards changed after the swap" in capsys.readouterr().out
        hashes = dict(conn.execute("SELECT oracle_id::text, text_hash FROM cards").fetchall())
        assert hashes[rewritten] == "" and hashes[added] == ""
        assert sum(1 for h in hashes.values() if h == "embedded") == 5

    def test_an_index_added_to_lines_since_the_copy_refuses_the_swap(self, conn):
        from ingest import rebuild_lines
        build(conn)
        rebuild_lines.record(conn, rebuild_lines.check(conn))
        conn.execute("CREATE INDEX lines_face ON lines (face)")
        with pytest.raises(rebuild_lines.Refused, match="lines_face"):
            rebuild_lines.exchange(conn, "lines_new", "lines_old")
        assert embedding_type(conn) == "vector(768)"

    def test_a_check_added_to_lines_refuses_it_too(self, conn):
        #postgres 18 lists NOT NULL here
        from ingest import rebuild_lines
        build(conn)
        rebuild_lines.record(conn, rebuild_lines.check(conn))
        conn.execute("ALTER TABLE lines ADD CONSTRAINT lines_face_check CHECK (face >= 0)")
        with pytest.raises(rebuild_lines.Refused, match="lines_face_check"):
            rebuild_lines.exchange(conn, "lines_new", "lines_old")

    def test_a_rollback_puts_the_old_table_back_and_the_new_one_can_go(self, conn):
        from ingest import rebuild_lines
        rebuild(conn)
        highest = conn.execute("SELECT max(id) FROM lines").fetchone()[0]
        rebuild_lines.exchange(conn, "lines_old", "lines_new")
        rebuild_lines.validate(conn)
        conn.execute("DROP TABLE lines_new")
        assert embedding_type(conn) == "vector(768)"
        new_id = conn.execute("""INSERT INTO lines (oracle_id, line_text, embedding)
                                 VALUES ('00000000-0000-4000-8000-0000000bb000', 'Flying', %s) RETURNING id""",
                              (np.ones(768, dtype=np.float32),)).fetchone()[0]
        assert new_id > highest


@needs_db
class TestTheIngestAndTheToolTakeTurns:
    def test_the_tool_refuses_while_the_ingest_holds_the_lock(self, conn):
        import psycopg

        from common import locks
        from ingest import rebuild_lines

        ingest = psycopg.connect(TEST_DB)
        try:
            locks.hold(ingest)
            with pytest.raises(rebuild_lines.Refused):
                rebuild_lines.fill(conn)
            let_go_of_the_ingest_lock(ingest)
        finally:
            ingest.close()
        assert conn.execute("SELECT to_regclass('lines_new')").fetchone()[0] is None
        rebuild_lines.fill(conn)
        assert conn.execute("SELECT count(*) FROM lines_new").fetchone()[0] == 18

    @pytest.mark.parametrize("action,tables", [
        ("--drop-old", ["lines_old"]), ("--discard", ["lines_new"]), ("--swap", ["lines_new"]),
        ("--rollback", ["lines_old"]), ("--check", ["lines_new"]), (None, []),
    ])
    def test_every_action_refuses_while_the_ingest_holds_the_lock(self, conn, monkeypatch, capsys,
                                                                  action, tables):
        #each gets only the tables it needs, so no other refusal can pass for this one
        import sys
        import urllib.parse

        import psycopg

        from common import locks
        from ingest import rebuild_lines

        def tables_now():
            return sorted(r[0] for r in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'rebuild_check'"))

        for t in tables:
            conn.execute("CREATE TABLE " + t + " (LIKE lines)")
        conn.commit()
        before = tables_now()
        monkeypatch.setenv("DATABASE_URL", TEST_DB + ("&" if "?" in TEST_DB else "?") + "options=" +
                           urllib.parse.quote("-c search_path=rebuild_check,public"))
        monkeypatch.setattr(sys, "argv", ["rebuild_lines"] + ([action] if action else []))
        ingest = psycopg.connect(TEST_DB)
        try:
            locks.hold(ingest)
            with pytest.raises(SystemExit):
                rebuild_lines.main()
        finally:
            ingest.close()
        assert "an ingest run holds the lock" in capsys.readouterr().out
        assert tables_now() == before

    def test_a_drop_waits_on_cards_no_longer_than_the_lock_timeout(self, conn, monkeypatch):
        #the foreign key makes the drop lock cards
        import psycopg

        from ingest import rebuild_lines
        monkeypatch.setattr(rebuild_lines, "LOCK_TIMEOUT", "200ms")
        build(conn)
        conn.commit()
        #so a missing lock timeout fails and does not hang
        conn.execute("SET statement_timeout = '10s'")
        page = psycopg.connect(TEST_DB)
        try:
            page.execute("SET search_path TO rebuild_check, public")
            page.execute("SELECT count(*) FROM cards")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                rebuild_lines.drop(conn, "lines_new")
            conn.rollback()
        finally:
            page.close()
        assert conn.execute("SELECT to_regclass('lines_new')").fetchone()[0] is not None
        rebuild_lines.drop(conn, "lines_new")
        assert conn.execute("SELECT to_regclass('lines_new')").fetchone()[0] is None


class TestTheRecallVerdict:
    def test_a_walk_that_never_reaches_the_twins_is_blind(self):
        #"Flying, trample" on the live m=32 index
        from ingest.rebuild_lines import verdict
        found = [0.6968 - 0.002 * k for k in range(20)]
        assert verdict(found, [1.0] * 20) == (0, True)

    def test_a_line_that_finds_its_best_but_loses_middle_ranks_is_not_blind(self):
        #"Web-slinging {U}" on an m=64 build: reported, not refused
        from ingest.rebuild_lines import verdict
        exact = [0.95 - 0.01 * k for k in range(21)]
        found = exact[:12] + exact[13:]
        assert verdict(found, exact[:20]) == (12, False)

    def test_a_walk_that_returns_nothing_is_blind(self):
        from ingest.rebuild_lines import verdict
        assert verdict([], [0.9] * 20) == (0, True)


@needs_db
class TestTheSwapNeedsAPassingRecallCheck:
    def test_a_lines_new_never_checked_is_refused(self, conn):
        from ingest import rebuild_lines
        build(conn)
        with pytest.raises(rebuild_lines.Refused):
            rebuild_lines.exchange(conn, "lines_new", "lines_old")
        assert embedding_type(conn) == "vector(768)"

    def test_a_failed_check_is_refused(self, conn):
        from ingest import rebuild_lines
        build(conn)
        rebuild_lines.record(conn, {"passed": False, "texts": 1096, "blind": 13, "below_20": 95})
        with pytest.raises(rebuild_lines.Refused):
            rebuild_lines.exchange(conn, "lines_new", "lines_old")
        assert embedding_type(conn) == "vector(768)"

    def test_a_search_that_does_not_walk_the_graph_fails_the_check(self, conn):
        #a sequential scan would compare the truth with itself
        from ingest import rebuild_lines
        build(conn)
        conn.execute("DROP INDEX lines_new_embedding_hnsw")
        assert not rebuild_lines.check(conn)["passed"]

    def test_the_exact_search_reads_every_row_whatever_the_settings(self, conn):
        #a prepared plan outlives the enable_* settings
        from ingest import rebuild_lines
        build(conn)
        vec = conn.execute("SELECT embedding FROM lines_new WHERE NOT whole LIMIT 1").fetchone()[0]
        conn.execute("SET enable_seqscan = off; SET enable_sort = off")
        plan = " ".join(r[0] for r in conn.execute(
            "EXPLAIN " + rebuild_lines.EXACT, (vec, "00000000-0000-4000-8000-0000000bb000", vec)))
        assert "lines_new_embedding_hnsw" not in plan

    def test_a_rolled_back_table_is_checked_again_before_it_returns(self, conn):
        from ingest import rebuild_lines
        rebuild(conn)
        rebuild_lines.exchange(conn, "lines_old", "lines_new")
        rebuild_lines.validate(conn)
        with pytest.raises(rebuild_lines.Refused):
            rebuild_lines.exchange(conn, "lines_new", "lines_old")


def new_model_rows():
    rng = np.random.default_rng(12)
    unit = lambda v: v / np.linalg.norm(v)
    flying = unit(rng.standard_normal(768).astype(np.float32))
    rows = []
    for k in range(6):
        oid = "00000000-0000-4000-8000-0000000bb%03d" % k
        rows.append((oid, "Flying", flying, 0, False))
        rows.append((oid, "new line of card %d" % k, unit(rng.standard_normal(768).astype(np.float32)), 0, False))
        rows.append((oid, "Flying\nnew line of card %d" % k, unit(rng.standard_normal(768).astype(np.float32)), 0, True))
    return rows


def build_aside(conn):
    from ingest import embed_model, rebuild_lines
    rebuild_lines.create(conn)
    with conn.cursor() as cur:
        with cur.copy("COPY lines_new (oracle_id, line_text, embedding, face, whole) FROM STDIN") as copy:
            for r in new_model_rows():
                copy.write_row(r)
    return embed_model.build_aside(conn)


def texts(conn):
    return sorted(conn.execute("SELECT oracle_id::text, line_text, whole FROM lines").fetchall())


@needs_db
class TestAModelSwapGoesThroughLinesNew:
    def test_the_site_reads_the_old_rows_until_the_swap_and_only_the_new_ones_after(self, conn):
        from ingest import embed_model, rebuild_lines
        before = {k: v[:-1] for k, v in rows(conn).items()}
        assert build_aside(conn)
        assert {k: v[:-1] for k, v in rows(conn).items()} == before
        embed_model.swap_in(conn)
        rebuild_lines.validate(conn)
        conn.execute("DROP TABLE lines_old")
        assert texts(conn) == sorted((r[0], r[1], r[4]) for r in new_model_rows())
        assert shape(conn) == conn.fresh
        assert conn.execute("SELECT count(*) FROM line_tags").fetchone()[0] == 0
        #whole card rows are not counted
        stats = dict(conn.execute("SELECT line_text, count FROM line_stats").fetchall())
        assert stats["Flying"] == 6
        assert stats["new line of card 0"] == 1
        assert not [t for t in stats if "\n" in t]

    def test_a_search_holding_lines_past_the_timeout_costs_a_retry_not_the_run(self, conn, monkeypatch):
        #another connection has to see the tables, so this commits
        import psycopg

        from ingest import embed_model
        assert build_aside(conn)
        conn.commit()
        conn.execute("INSERT INTO cards VALUES ('00000000-0000-4000-8000-0000000bb999')")
        search = psycopg.connect(TEST_DB)
        try:
            search.execute("SET search_path TO rebuild_check, public")
            search.execute("SELECT count(*) FROM lines")
            waits = []
            monkeypatch.setattr(embed_model.time, "sleep", lambda s: (waits.append(s), search.rollback()))
            embed_model.swap_in(conn)
        finally:
            search.close()
        assert len(waits) == 1
        assert conn.execute("SELECT count(*) FROM cards WHERE oracle_id = '00000000-0000-4000-8000-0000000bb999'"
                            ).fetchone()[0] == 1
        assert texts(conn) == sorted((r[0], r[1], r[4]) for r in new_model_rows())

    def test_a_request_that_read_line_stats_is_not_the_one_postgres_kills(self, conn, monkeypatch):
        #the pause widens the gap to 0.3s, inside postgres's 1s deadlock check
        import threading
        import time

        import psycopg

        from ingest import embed_model, rebuild_lines
        assert build_aside(conn)
        conn.commit()
        conn.execute("SELECT 1")
        nap = time.sleep
        real = rebuild_lines.exchange
        holding, done = threading.Event(), threading.Event()

        def exchange(*args, **kwargs):
            got = real(*args, **kwargs)
            holding.set()
            nap(0.3)
            return got

        monkeypatch.setattr(rebuild_lines, "exchange", exchange)
        monkeypatch.setattr(embed_model.time, "sleep", lambda s: done.wait(10))
        failed = []

        def swap():
            try:
                embed_model.swap_in(conn)
            except Exception as e:
                failed.append(e)

        request = psycopg.connect(TEST_DB)
        killed = False
        try:
            request.execute("SET search_path TO rebuild_check, public")
            request.execute("SELECT count(*) FROM line_stats")
            swapping = threading.Thread(target=swap)
            swapping.start()
            holding.wait(0.3)
            try:
                request.execute("SELECT count(*) FROM lines")
            except psycopg.errors.DeadlockDetected:
                killed = True
            request.rollback()
            done.set()
            swapping.join(30)
        finally:
            request.close()
        assert not killed
        assert not failed
        assert texts(conn) == sorted((r[0], r[1], r[4]) for r in new_model_rows())

    def test_skipping_the_fingerprint_does_not_skip_the_recall_check(self, conn):
        from ingest import embed_model, rebuild_lines
        assert build_aside(conn)
        rebuild_lines.record(conn, {"passed": False, "texts": 12, "blind": 1, "below_20": 1})
        before = texts(conn)
        with pytest.raises(rebuild_lines.Refused):
            embed_model.swap_in(conn)
        assert texts(conn) == before
