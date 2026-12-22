#tied to the connection, so a crashed run lets go of it. the number only has to match on both sides
INGEST = 5308714


def hold(conn):
    conn.execute("SELECT pg_advisory_lock(%s)", (INGEST,))


def claim(conn):
    return conn.execute("SELECT pg_try_advisory_lock(%s)", (INGEST,)).fetchone()[0]
