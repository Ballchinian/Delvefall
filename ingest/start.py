import os
import sys

import psycopg
from pgvector.psycopg import register_vector

from common import locks
from common.connection import KEEPALIVE

SCHEMA = os.path.join(os.path.dirname(__file__), "..", "common", "schema.sql")


def open_database():
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        print("set DATABASE_URL first (the postgres connection string)")
        sys.exit(1)

    conn = psycopg.connect(db_url, **KEEPALIVE)
    #the schema is the first write, so the lock comes before it
    if not locks.claim(conn):
        print("something else holds the ingest lock, waiting for it...")
        locks.hold(conn)
    with open(SCHEMA, encoding="utf-8") as f:
        conn.execute(f.read())
    conn.commit()
    register_vector(conn)
    return conn
