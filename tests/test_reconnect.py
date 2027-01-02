import os
import socket
import subprocess
import sys
import threading
import time

import pytest
from conftest import ROOT


def test_a_database_address_that_never_answers_is_given_up_on_in_seconds():
    #after a restart the old address goes silent, and every pool worker can be waiting on it
    for needed in ("psycopg_pool", "pgvector"):
        pytest.importorskip(needed)
    tries = []
    silent = socket.create_server(("127.0.0.1", 0))

    def accept():
        while True:
            try:
                tries.append(silent.accept()[0])
            except OSError:
                return

    threading.Thread(target=accept, daemon=True).start()
    url = "postgresql://nobody@127.0.0.1:%d/none" % silent.getsockname()[1]
    site = subprocess.Popen([sys.executable, "-c", "import db, time; time.sleep(60)"],
                            cwd=os.path.join(ROOT, "web"), env=dict(os.environ, DATABASE_URL=url),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        started = time.monotonic()
        while not tries and time.monotonic() - started < 20:
            time.sleep(0.1)
        assert tries, "the pool never tried to connect"
        time.sleep(1)
        waiting = len(tries)
        first = time.monotonic()
        while len(tries) == waiting and time.monotonic() - first < 15:
            time.sleep(0.1)
        assert len(tries) > waiting, "still waiting on the silent address after 15 seconds"
    finally:
        site.kill()
        site.wait()
        silent.close()
        for s in tries:
            s.close()
