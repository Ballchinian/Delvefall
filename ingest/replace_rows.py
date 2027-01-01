#TRUNCATE waits for every open search and blocks the next ones, and a deadlock with one failed the run of 2026-12-28


def replace_rows(conn, table, staged, key, rest):
    #searches read the old rows until the caller commits. only rows that differ are written
    keys = ", ".join(key)
    columns = ", ".join(key + rest)
    conn.execute("DELETE FROM " + table + " AS old WHERE NOT EXISTS (SELECT 1 FROM " + staged + " AS new WHERE " +
                 " AND ".join("new." + c + " = old." + c for c in key) + ")")
    conn.execute("INSERT INTO " + table + " AS old (" + columns + ") SELECT " + columns + " FROM " + staged +
                 " ON CONFLICT (" + keys + ") DO UPDATE SET " +
                 ", ".join(c + " = EXCLUDED." + c for c in rest) +
                 " WHERE (" + ", ".join("old." + c for c in rest) + ") IS DISTINCT FROM (" +
                 ", ".join("EXCLUDED." + c for c in rest) + ")")
