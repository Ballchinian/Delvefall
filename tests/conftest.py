#app and db connect on import, so a stub named db goes in first. TEST_DATABASE_URL must never be the live one

import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#web/ first, because its modules import each other by bare name
sys.path.insert(0, os.path.join(ROOT, "web"))
sys.path.insert(0, ROOT)

TEST_DB = os.environ.get("TEST_DATABASE_URL", "").strip()

import pytest


class _Result:
    def fetchone(self):
        return None

    def fetchall(self):
        return []

    def __iter__(self):
        return iter(())


class _Connection:
    def execute(self, *args, **kwargs):
        return _Result()

    def transaction(self):
        return self

    def commit(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _NullPool:
    def connection(self, timeout=None):
        return _Connection()


#pgserver has no pg_trgm, and only the fuzzy name search needs it
TRGM_LINES = ("CREATE EXTENSION IF NOT EXISTS pg_trgm;",
              "CREATE INDEX IF NOT EXISTS cards_name_trgm ON cards USING gin (name gin_trgm_ops);")


def _load_schema(url):
    #before the pool, whose setup needs the vector extension
    import psycopg
    with psycopg.connect(url) as conn:
        with open(os.path.join(ROOT, "common", "schema.sql"), encoding="utf-8") as f:
            sql = f.read()
        #pgserver's pgvector has no sparsevec, and the error does not say so
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        if not conn.execute("SELECT 1 FROM pg_type WHERE typname = 'sparsevec'").fetchone():
            ver = conn.execute(
                "SELECT extversion FROM pg_extension WHERE extname = 'vector'").fetchone()
            raise RuntimeError("pgvector " + (ver[0] if ver else "?") + " has no sparsevec type, "
                               "which common/schema.sql needs. 0.7 or newer, the way the "
                               "pgvector/pgvector docker image ships it")
        have_trgm = conn.execute(
            "SELECT 1 FROM pg_available_extensions WHERE name = 'pg_trgm'").fetchone()
        if not have_trgm:
            for line in TRGM_LINES:
                if line not in sql:
                    raise RuntimeError("schema.sql moved " + line[:40] +
                                       ", update TRGM_LINES in tests/conftest.py")
                sql = sql.replace(line, "")
        conn.execute(sql)
        conn.commit()


def _real_pool(url):
    #find_similar borrows three connections at once
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool
    from pgvector.psycopg import register_vector

    def setup(conn):
        register_vector(conn)
        conn.commit()

    return ConnectionPool(url, min_size=1, max_size=4, kwargs={"row_factory": dict_row},
                          configure=setup, check=ConnectionPool.check_connection, open=True)


if "db" not in sys.modules:
    stub = types.ModuleType("db")
    #web/db.py's, which cannot be imported without connecting
    stub.HOOK_WAIT = 0.4
    if TEST_DB:
        _load_schema(TEST_DB)
        stub.pool = _real_pool(TEST_DB)
    else:
        stub.pool = _NullPool()
    sys.modules["db"] = stub


needs_db = pytest.mark.skipif(not TEST_DB, reason="needs TEST_DATABASE_URL (a throwaway postgres)")


@pytest.fixture(scope="session")
def seeded():
    if not TEST_DB:
        pytest.skip("needs TEST_DATABASE_URL")
    from seed import build, teardown
    import db
    with db.pool.connection() as conn:
        build(conn)
        conn.commit()
    yield
    with db.pool.connection() as conn:
        teardown(conn)
        conn.commit()
