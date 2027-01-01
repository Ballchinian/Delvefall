#how unusual each line is, and how many cards print it

from ingest.replace_rows import replace_rows


def recompute_uniqueness(conn):
    #from scratch, because one new card can lower an old one's score. in numpy, because sql takes hours
    print("recomputing uniqueness scores...")
    import numpy as np  #imported late, because most runs stop before this
    from common.vectors import unit_rows

    ids = []
    owners = []
    vecs = []
    for lid, oid, vec in conn.execute("SELECT id, oracle_id, embedding FROM lines WHERE NOT whole"):
        ids.append(lid)
        owners.append(oid)
        #pgvector returns its own Vector class
        vecs.append(vec.to_numpy())
    if not ids:
        return
    emb = unit_rows(vecs)
    print("  pulled " + str(len(ids)) + " embeddings, multiplying...")

    rows_of_card = {}
    for i, oid in enumerate(owners):
        rows_of_card.setdefault(oid, []).append(i)

    #in blocks, or the similarity matrix takes 13gb
    nn_sim = np.zeros(len(ids), dtype=np.float32)
    block = 512
    for start in range(0, len(ids), block):
        sims = emb[start:start + block] @ emb.T
        for r in range(sims.shape[0]):
            sims[r, rows_of_card[owners[start + r]]] = -2.0  #below any real cosine
        nn_sim[start:start + block] = sims.max(axis=1)

    #IS DISTINCT FROM leaves unchanged rows alone, which is nearly all of them
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE nn_tmp (id bigint PRIMARY KEY, nn_sim real) ON COMMIT DROP")
        with cur.copy("COPY nn_tmp (id, nn_sim) FROM STDIN") as copy:
            for i, lid in enumerate(ids):
                copy.write_row((lid, float(nn_sim[i])))
        cur.execute("""
            UPDATE lines l SET nn_sim = t.nn_sim
            FROM nn_tmp t
            WHERE l.id = t.id AND l.nn_sim IS DISTINCT FROM t.nn_sim
        """)

        #a card is as unique as its most isolated line
        cur.execute("""
            UPDATE cards c SET uniqueness = (1 - s.nn_sim)::real, unique_line = s.line_text
            FROM (SELECT DISTINCT ON (oracle_id) oracle_id, nn_sim, line_text
                  FROM lines
                  WHERE nn_sim IS NOT NULL
                  ORDER BY oracle_id, nn_sim ASC) s
            WHERE c.oracle_id = s.oracle_id
              AND (c.uniqueness IS DISTINCT FROM (1 - s.nn_sim)::real
                   OR c.unique_line IS DISTINCT FROM s.line_text)
        """)
    conn.commit()
    print("uniqueness done")


def recount_line_stats(conn):
    #mana symbols collapse first, or "Overload {4}{R}" counts as a rare line. still keyed by exact text
    print("recounting how common every line is...")
    conn.execute("CREATE TEMP TABLE new_line_stats ON COMMIT DROP AS " + line_counts("lines"))
    replace_rows(conn, "line_stats", "new_line_stats", ("line_text",), ("count",))


def line_counts(table):
    return r"""
        SELECT line_text, sum(n) OVER (PARTITION BY shape) AS count
        FROM (
            SELECT line_text, count(*) AS n,
                   regexp_replace(line_text, '(\{[^}]*\})+', '{C}', 'g') AS shape
            FROM """ + table + """ WHERE NOT whole GROUP BY line_text
        ) t
    """
