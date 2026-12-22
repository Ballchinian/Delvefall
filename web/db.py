#one shared connection pool for the whole app. register_vector teaches a
#connection the pgvector column types, so embeddings come back as arrays that can
#go straight into the next query

import os

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pgvector.psycopg import register_vector

#what the first connection learned, handed to every later one. register_vector
#builds new classes on each call and psycopg caches those for the life of the
#process, about 22kb a connection, and the pool replaces connections all day
_vector_types = None


def connect_kwargs():
    return {"row_factory": dict_row, "context": _vector_types}


def setup(conn):
    global _vector_types
    if conn.adapters.types.get("vector") is None:
        register_vector(conn)
        _vector_types = conn.adapters
    #ef_search doubles as the scan's result CAP, so it has to cover the LIMIT
    #400. the iterative scan keeps walking the graph in order when filters
    #discard candidates
    conn.execute("SET hnsw.ef_search = 400")
    conn.execute("SET hnsw.iterative_scan = 'strict_order'")
    conn.commit()  #the type lookup opens a transaction, close it or the pool complains


#min_size keeps four open and WARM: opening one mid request costs a tls
#handshake the visitor waits on, and a multi-line search borrows up to three at
#once for its side-by-side scans.
#
#max is sized off the arithmetic: gunicorn runs 4 threads per worker and a search
#takes up to 3 connections, so one worker can want 12. a pool holding fewer
#queues against `timeout` (30s) and then raises PoolTimeout, which reaches the
#visitor as a 500 on a page that was only busy.
#
#TEN and not twelve, four threads each running a three-line search in the same
#instant being the worst case rather than the common one. the pool only opens
#past min_size when asked, so this costs nothing at rest. at 2 workers it is 20
#against the 97 connections this server leaves usable
#a dead connection looks live until something is sent down it, so without a check
#the pool hands out whatever it is holding, one 500 per held connection. measured
#by dropping the server end under a pool: 4 of 8 requests failed, exactly
#min_size, before it healed itself.
#
#WHAT CAUSES IT IN PRODUCTION IS UNMEASURED. a dropped link is what triggered it
#here, and a database restart or a proxy closing an idle client does the same
#thing. worth the guard either way: the requests it eats are the first after a
#quiet spell, which on this site is usually a crawler, and 5xx is what google
#reduces crawl rate on.
#
#one empty round trip per CHECKOUT, not per request. the card page and precon
#caches mean most hits never borrow a connection at all
#what a before_request hook waits for a connection before it skips its write or
#its reload. at the pool's own 30s a full pool holds every .woff2 and robots.txt
#for 30s, and with the calibration reload due a stylesheet too (the other two
#then run past 60s). three waits can line up on one request, the day's salt, the
#reload and the count, so 3 x 0.4s stays inside 1.5s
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
