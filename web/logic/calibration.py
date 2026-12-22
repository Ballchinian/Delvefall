import json
import time

from common.embedding import EMBED_COL
from common.percent import CONCEPT_CALIBRATION, MECH_CALIBRATION, to_percent, to_raw
from db import HOOK_WAIT, pool

#False until the database answers, so a boot during a blip retries instead of keeping the seeds
CALIBRATED = False

#a new model writes new maps without redeploying web, so they are read again
RELOAD_EVERY = 300.0

#set on every attempt, so a dead database costs one read per interval
_LOADED_AT = 0.0


def load_calibration(wait=None):
    #a trial column needs its own map, because each model's scores sit in a different band
    global CONCEPT_CALIBRATION, MECH_CALIBRATION, CALIBRATED, _LOADED_AT
    _LOADED_AT = time.monotonic()
    suffix = "" if EMBED_COL == "embedding" else "_" + EMBED_COL
    try:
        got = {}
        with pool.connection(timeout=wait) as conn:
            for key in ("concept_calibration", "mech_calibration"):
                row = None
                if suffix:
                    row = conn.execute("SELECT value FROM meta WHERE key = %s",
                                       (key + suffix,)).fetchone()
                if row is None:
                    row = conn.execute("SELECT value FROM meta WHERE key = %s", (key,)).fetchone()
                if row:
                    got[key] = [(float(x), float(y)) for x, y in json.loads(row["value"])]
        #both or neither, so two models' maps never mix
        CONCEPT_CALIBRATION = got.get("concept_calibration", CONCEPT_CALIBRATION)
        MECH_CALIBRATION = got.get("mech_calibration", MECH_CALIBRATION)
        CALIBRATED = True
    except Exception:
        pass


def refresh_calibration():
    #the time is set before the read, so two threads arriving together cost one extra read at most
    if not CALIBRATED or time.monotonic() - _LOADED_AT >= RELOAD_EVERY:
        load_calibration(HOOK_WAIT)


load_calibration()


def concept_display(raw):
    return to_percent(raw, CONCEPT_CALIBRATION)


def concept_raw_gate(pct):
    return to_raw(pct, CONCEPT_CALIBRATION)


def mech_display(raw):
    return to_percent(raw, MECH_CALIBRATION)
