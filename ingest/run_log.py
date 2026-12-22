#the admin page reads this table. a run goes on when it cannot be written

import os

import psycopg

from common.connection import KEEPALIVE


def write(sql, args=()):
    url = os.environ.get("DATABASE_URL")
    if not url:
        return None
    try:
        with psycopg.connect(url, connect_timeout=10, **KEEPALIVE) as conn:
            conn.execute("SET lock_timeout = '5s'")
            return conn.execute(sql + " RETURNING id", args).fetchone()
    except psycopg.Error as e:
        print("this run could not be recorded: " + type(e).__name__, flush=True)
        return None


def start():
    row = write("INSERT INTO update_runs DEFAULT VALUES")
    return row and row[0]


def begin_step(run_id, step):
    if run_id:
        write("UPDATE update_runs SET step = %s WHERE id = %s", (step, run_id))


def finish(run_id, failure):
    if run_id:
        write("UPDATE update_runs SET finished_at = now(), failure = %s WHERE id = %s", (failure, run_id))
