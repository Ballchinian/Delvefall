from datetime import timedelta

SHOWN = 10

#longer than every step's limit in ingest/daily.py together
LONGEST_RUN = timedelta(hours=5)

OVERDUE_AFTER = timedelta(hours=25)


def state_of(run, now):
    if run["finished_at"]:
        return "worked" if run["failure"] is None else "failed"
    return "running" if now - run["started_at"] < LONGEST_RUN else "stopped"


def describe(run, now):
    minutes = None
    if run["finished_at"]:
        minutes = round((run["finished_at"] - run["started_at"]).total_seconds() / 60)
    return {"started": run["started_at"], "state": state_of(run, now),
            "step": run["step"], "failure": run["failure"],
            "minutes": minutes}


def read_updates(conn, now):
    rows = conn.execute("""SELECT started_at, finished_at, step, failure FROM update_runs
                           ORDER BY started_at DESC, id DESC LIMIT %s""", (SHOWN,)).fetchall()
    good = conn.execute("""SELECT max(finished_at) AS at FROM update_runs
                           WHERE failure IS NULL""").fetchone()
    cards = conn.execute("SELECT value FROM meta WHERE key = 'scryfall_updated_at'").fetchone()
    return {"runs": [describe(r, now) for r in rows],
            "last_good": good["at"],
            "overdue": not rows or now - rows[0]["started_at"] > OVERDUE_AFTER,
            "cards_from": cards and cards["value"]}
