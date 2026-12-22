import os

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pgvector.psycopg import register_vector

#register_vector builds new classes on each call and psycopg keeps them all, 22kb a connection
_vector_types = None


def connect_kwargs():
    return {"row_factory": dict_row, "context": _vector_types}


def setup(conn):
    global _vector_types
    if conn.adapters.types.get("vector") is None:
        register_vector(conn)
        _vector_types = conn.adapters
    #ef_search also caps the results, so it has to cover the LIMIT of 400
    conn.execute("SET hnsw.ef_search = 400")
    conn.execute("SET hnsw.iterative_scan = 'strict_order'")
    conn.commit()


#a full pool must not hold up every font and stylesheet, so a request hook gives up early
HOOK_WAIT = 0.4

pool = ConnectionPool(
    os.environ["DATABASE_URL"],
    min_size=4,
    max_size=10,
    kwargs=connect_kwargs,
    configure=setup,
    check=ConnectionPool.check_connection,
    open=True,
)
