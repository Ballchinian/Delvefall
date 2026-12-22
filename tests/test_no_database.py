#the check installs no database driver, so the plain run must not need one

import sys

import pytest

import app
from conftest import TEST_DB
from logic import calibration, similar

#with TEST_DATABASE_URL a real driver is expected
no_db_only = pytest.mark.skipif(bool(TEST_DB),
                                reason="TEST_DATABASE_URL makes the seam real on purpose")


@no_db_only
def test_the_database_driver_was_never_imported():
    assert "psycopg" not in sys.modules
    assert "pgvector" not in sys.modules


@no_db_only
def test_the_stub_is_what_the_app_is_holding():
    assert sys.modules["db"].__name__ == "db"
    assert type(similar.pool).__name__ == "_NullPool"
    assert similar.pool is calibration.pool


@no_db_only
def test_the_stub_answers_with_nothing_rather_than_raising():
    with similar.pool.connection() as conn:
        assert conn.execute("SELECT 1").fetchone() is None
        assert conn.execute("SELECT 1").fetchall() == []


def test_every_module_shares_one_pool_either_way():
    assert similar.pool is calibration.pool
