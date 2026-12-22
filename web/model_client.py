#a sleeping service can refuse its first request while it starts, so calls retry

import os
import json
import time
import threading
import http.client
import urllib.error
import urllib.request

import numpy as np

from common.embedding import EMBED_COL

EMBED_URL = os.environ.get("EMBED_URL", "").strip().rstrip("/")

#must stay under railway's own request limit, or the visitor loses their text to its error page
BUDGET = float(os.environ.get("EMBED_BUDGET", "90"))
RETRY_EVERY = 2.0

#8 threads serve the whole site, and each one waiting here is one less for /search
MAX_WAITING = 3
_waiting = 0
_waiting_lock = threading.Lock()

_last_sha256 = ""


class EmbedderDown(Exception):
    pass


class EmbedderRefused(Exception):
    #read_custom checks the same limits, so this means the two have drifted apart
    pass


def _post(path, body, timeout):
    req = urllib.request.Request(EMBED_URL + path, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


#what railway's proxy answers while the service starts
WAKING = (502, 503, 504)

DIMS = 768


def embed(texts):
    if not EMBED_URL:
        raise EmbedderDown("EMBED_URL is not set")

    global _waiting
    with _waiting_lock:
        if _waiting >= MAX_WAITING:
            raise EmbedderDown("too many requests already waiting on the model")
        _waiting += 1
    try:
        deadline = time.monotonic() + BUDGET
        last = None
        while True:
            try:
                #one long wait: a timed out read stays in the service's queue, so retrying piles up more work
                body = _post("/embed", {"texts": list(texts)}, timeout=max(deadline - time.monotonic(), 0.1))
                break
            except urllib.error.HTTPError as e:
                if e.code not in WAKING:
                    detail = ""
                    try:
                        detail = json.loads(e.read()).get("error", "")
                    except Exception:
                        pass
                    raise EmbedderRefused("the model service said %d: %s" % (e.code, detail))
                last = e
            except TimeoutError as e:
                raise EmbedderDown("the model service did not answer inside %.0fs (%s)" % (BUDGET, e))
            except (urllib.error.URLError, ConnectionError, OSError) as e:
                last = e
            except (http.client.HTTPException, ValueError) as e:
                #a proxy answered for the service, so asking again queues nothing
                last = e
            if time.monotonic() + RETRY_EVERY >= deadline:
                raise EmbedderDown("the model service did not answer inside %.0fs (%s)" % (BUDGET, last))
            time.sleep(RETRY_EVERY)
    finally:
        with _waiting_lock:
            _waiting -= 1

    if not isinstance(body, dict):
        raise EmbedderRefused("the model service answered a %s, not an object" % type(body).__name__)
    global _last_sha256
    _last_sha256 = body.get("sha256", "") or _last_sha256
    vectors = body.get("vectors")
    if not isinstance(vectors, list) or len(vectors) != len(texts):
        raise EmbedderRefused("asked for %d vectors, got %s" % (len(texts), type(vectors).__name__))
    try:
        out = [np.asarray(v, dtype=np.float32) for v in vectors]
    except (TypeError, ValueError) as e:
        raise EmbedderRefused("the vectors are not numbers: %s" % e)
    wrong = [v.shape for v in out if v.shape != (DIMS,)]
    if wrong:
        raise EmbedderRefused("vectors of shape %s, and lines.embedding is %d dims" % (wrong[0], DIMS))
    return out


def wake(timeout=1.0):
    if not EMBED_URL:
        return False
    try:
        with urllib.request.urlopen(EMBED_URL + "/health", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def parity_rows(conn, how_many=20):
    #apart from parity, so no connection is held through the 90s wake: that is the 2026-09-22 outage
    if not EMBED_URL:
        return []
    return conn.execute("SELECT line_text, " + EMBED_COL + " AS embedding FROM lines "
                        "WHERE NOT whole AND " + EMBED_COL + " IS NOT NULL "
                        "ORDER BY random() LIMIT %s", (how_many,)).fetchall()


def parity(rows):
    if not EMBED_URL:
        return {"ok": False, "why": "EMBED_URL is not set"}
    if not rows:
        return {"ok": False, "why": "no lines to compare against"}
    try:
        fresh = embed([r["line_text"] for r in rows])
    except (EmbedderDown, EmbedderRefused) as e:
        return {"ok": False, "why": str(e)}
    #half precision vectors come back slightly off length 1
    worst = 1.0
    for row, got in zip(rows, fresh):
        #np.asarray raises on pgvector's types
        stored = row["embedding"].to_numpy().astype(np.float32)
        with np.errstate(divide="ignore", invalid="ignore"):
            cos = float(np.dot(stored / np.linalg.norm(stored), got / np.linalg.norm(got)))
        #min(1.0, nan) is 1.0, which would read as a perfect match
        if not np.isfinite(cos):
            return {"ok": False, "why": "no direction to compare for %r (cosine %s)" % (row["line_text"][:40], cos)}
        worst = min(worst, cos)
    return {"ok": True, "lines": len(rows), "worst": worst, "sha256": _last_sha256}
