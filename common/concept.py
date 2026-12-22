#fitted by hand to eight judged pairs, over the rolled up vectors ingest/tags.py builds
CALIBRATION = [(0.0, 0), (0.13, 35), (0.26, 55), (0.45, 70), (0.59, 82), (0.68, 90), (1.0, 100)]
MIN_CONCEPT = 80


def to_display(raw):
    raw = max(0.0, min(1.0, raw))
    for (x0, y0), (x1, y1) in zip(CALIBRATION, CALIBRATION[1:]):
        if raw <= x1:
            return round(y0 + (y1 - y0) * (raw - x0) / (x1 - x0))
    return 100


def from_display(pct):
    #a shown percent back to a raw cutoff for sql
    pct = max(0, min(100, pct))
    for (x0, y0), (x1, y1) in zip(CALIBRATION, CALIBRATION[1:]):
        if pct <= y1:
            return x0 + (x1 - x0) * (pct - y0) / (y1 - y0)
    return 1.0


def raw_sim(conn, oracle_a, oracle_b):
    norms = dict(conn.execute(
        "SELECT oracle_id, norm FROM card_tag_norms WHERE oracle_id IN (%s, %s)",
        (oracle_a, oracle_b)).fetchall())
    if len(norms) < 2:
        return 0.0
    shared = conn.execute("""
        SELECT coalesce(sum(ca.weight * cb.weight), 0)
        FROM card_tags ca
        JOIN card_tags cb ON cb.tag = ca.tag AND cb.oracle_id = %s
        WHERE ca.oracle_id = %s""", (oracle_b, oracle_a)).fetchone()[0]
    return shared / (norms[oracle_a] * norms[oracle_b])


def top_matches(conn, oracle_id, limit=20):
    #reads only the anchor's tags, so it stays cheap over every card
    return conn.execute("""
        WITH anchor AS (
            SELECT tag, weight FROM card_tags WHERE oracle_id = %s
        )
        SELECT ct.oracle_id,
               sum(a.weight * ct.weight) / (na.norm * nc.norm) AS raw
        FROM card_tags ct
        JOIN anchor a ON a.tag = ct.tag
        JOIN card_tag_norms nc ON nc.oracle_id = ct.oracle_id
        JOIN card_tag_norms na ON na.oracle_id = %s
        WHERE ct.oracle_id != %s
        GROUP BY ct.oracle_id, na.norm, nc.norm
        ORDER BY raw DESC
        LIMIT %s""", (oracle_id, oracle_id, oracle_id, limit)).fetchall()
