from db import pool

#a locked table costs one skipped statement: waiting on one took the site down on 2026-09-22
BOOT_LOCK_TIMEOUT = "1s"


def boot_ddl(conn, sql):
    #LOCAL, so the timeout does not follow the connection back into the pool
    try:
        with conn.transaction():
            conn.execute("SET LOCAL lock_timeout = '" + BOOT_LOCK_TIMEOUT + "'")
            conn.execute(sql)
    except Exception as e:
        #lock_not_available, read off the error because the tests run without psycopg
        if getattr(e, "sqlstate", None) != "55P03":
            raise
        print("boot: skipped a locked " + " ".join(sql.split())[:60] + "...", flush=True)


def boot_column(conn, table, column, sql):
    #ADD COLUMN IF NOT EXISTS locks the table even when the column is there, so the catalog is asked first
    with conn.transaction():
        there = conn.execute("""
            SELECT 1 FROM pg_attribute
            WHERE attrelid = to_regclass(%s) AND attname = %s AND NOT attisdropped
        """, (table, column)).fetchone()
    if not there:
        boot_ddl(conn, sql)


#these also live in common/schema.sql, which only the daily update runs, and the site can deploy before it
with pool.connection() as _conn:
    boot_ddl(_conn, """
        CREATE TABLE IF NOT EXISTS feedback (
            id            bigserial PRIMARY KEY,
            kind          text NOT NULL,
            anchor_id     uuid NOT NULL,
            anchor_name   text NOT NULL,
            expected_id   uuid,
            expected_name text,
            got_id        uuid,
            got_name      text,
            expected_pct  int,
            got_pct       int,
            reason        text NOT NULL DEFAULT '',
            picked_lines  text NOT NULL DEFAULT '',
            filters       text NOT NULL DEFAULT '',
            embed_model   text NOT NULL DEFAULT '',
            ip            text NOT NULL DEFAULT '',
            status        text NOT NULL DEFAULT 'pending',
            created_at    timestamptz DEFAULT now()
        )
    """)
    boot_column(_conn, "feedback", "tag", "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS tag text NOT NULL DEFAULT ''")
    boot_column(_conn, "feedback", "decided_at", "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS decided_at timestamptz")
    boot_column(_conn, "decks", "source_ok",
                "ALTER TABLE decks ADD COLUMN IF NOT EXISTS source_ok boolean NOT NULL DEFAULT true")
    boot_ddl(_conn, """CREATE TABLE IF NOT EXISTS update_runs (
        id          bigserial PRIMARY KEY,
        started_at  timestamptz NOT NULL DEFAULT now(),
        finished_at timestamptz,
        step        text NOT NULL DEFAULT '',
        failure     text
    )""")
    boot_ddl(_conn, "CREATE TABLE IF NOT EXISTS visit_salt (day date PRIMARY KEY, salt text NOT NULL)")
    boot_ddl(_conn, """CREATE TABLE IF NOT EXISTS visit_seen (
        day   date NOT NULL,
        token text NOT NULL,
        bot   boolean NOT NULL DEFAULT false,
        html  boolean NOT NULL DEFAULT true,
        font  boolean NOT NULL DEFAULT false,
        act   boolean NOT NULL DEFAULT false,
        crawl boolean NOT NULL DEFAULT false,
        lies  boolean NOT NULL DEFAULT false,
        PRIMARY KEY (day, token)
    )""")
    boot_ddl(_conn, """CREATE TABLE IF NOT EXISTS visit_daily (
        day        date PRIMARY KEY,
        uniques    int NOT NULL,
        bots       int NOT NULL DEFAULT 0,
        suspect_n  int,
        acted_n    int,
        rendered_n int
    )""")
    boot_column(_conn, "visit_seen", "bot",
                "ALTER TABLE visit_seen ADD COLUMN IF NOT EXISTS bot boolean NOT NULL DEFAULT false")
    boot_column(_conn, "visit_daily", "bots",
                "ALTER TABLE visit_daily ADD COLUMN IF NOT EXISTS bots int NOT NULL DEFAULT 0")
    #true, because the rows already there only ever counted page views
    boot_column(_conn, "visit_seen", "html",
                "ALTER TABLE visit_seen ADD COLUMN IF NOT EXISTS html boolean NOT NULL DEFAULT true")
    for _flag in ("font", "act", "crawl", "lies"):
        boot_column(_conn, "visit_seen", _flag, "ALTER TABLE visit_seen ADD COLUMN IF NOT EXISTS " +
                    _flag + " boolean NOT NULL DEFAULT false")
    #no default, so NULL means the day was never measured and 0 means it had none
    for _split in ("suspect_n", "acted_n", "rendered_n"):
        boot_column(_conn, "visit_daily", _split,
                    "ALTER TABLE visit_daily ADD COLUMN IF NOT EXISTS " + _split + " int")
    #a token is 64 characters and no address is, so this clears any stored address
    boot_ddl(_conn, "UPDATE feedback SET ip = '' WHERE ip <> '' AND length(ip) <> 64")
    boot_ddl(_conn, """CREATE TABLE IF NOT EXISTS tag_probe (
        tag    text PRIMARY KEY,
        w      vector(768),
        b      real,
        banned boolean NOT NULL DEFAULT false,
        types  jsonb NOT NULL DEFAULT '{}'
    )""")
    boot_column(_conn, "cards", "text_changed_at",
                "ALTER TABLE IF EXISTS cards ADD COLUMN IF NOT EXISTS text_changed_at timestamptz")
    #last, because a read opens a transaction and would turn every statement after it into a savepoint
    _row = _conn.execute("""
        SELECT atttypmod FROM pg_attribute
        WHERE attrelid = to_regclass('card_tag_vecs') AND attname = 'vec'
    """).fetchone()
    TAG_VEC_WIDTH = _row["atttypmod"] if _row else 8192
