#web/db.py is stubbed for the other tests, so the real one runs in a process of
#its own, opening every connection the way the pool does

import json
import os
import subprocess
import sys

from conftest import ROOT, TEST_DB, needs_db

SCRIPT = """
import gc, json, sys
import db
from psycopg.adapt import Dumper

def kinds():
    gc.collect()
    return sum(1 for o in gc.get_objects() if isinstance(o, type) and Dumper in o.__mro__)

def replace_connections(times):
    #a closed connection handed back is what the pool swaps for a new one, as it
    #does with each connection once an hour
    read = set()
    for _ in range(times):
        with db.pool.connection() as c:
            v = c.execute("SELECT '[1,2]'::halfvec AS half, '[3,4]'::vector AS full").fetchone()
            again = c.execute("SELECT %s <=> %s AS far", (v["half"], v["half"])).fetchone()
            read.add((type(v["half"]).__name__, type(v["full"]).__name__, round(again["far"], 6)))
            pid = c.info.backend_pid
            seen.add(pid)
            c.close()
    return read

seen = set()
db.pool.wait()
read = replace_connections(12)
before = kinds()
read |= replace_connections(12)
print(json.dumps({"grew": kinds() - before, "read": sorted(read), "connections": len(seen)}))
db.pool.close()
"""


@needs_db
def test_a_replaced_connection_leaves_nothing_behind_and_still_reads_vectors():
    env = dict(os.environ, DATABASE_URL=TEST_DB)
    run = subprocess.run([sys.executable, "-c", SCRIPT], cwd=os.path.join(ROOT, "web"),
                         env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-2000:]
    out = json.loads(run.stdout.strip().splitlines()[-1])
    assert out["connections"] == 24
    assert out["read"] == [["HalfVector", "Vector", 0.0]]
    assert out["grew"] == 0
