CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

--ADD COLUMN IF NOT EXISTS locks the table even when the column is there, so the catalog is asked first
CREATE OR REPLACE FUNCTION pg_temp.add_column(tab text, col text, decl text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_attribute
                   WHERE attrelid = to_regclass(tab) AND attname = col AND NOT attisdropped) THEN
        EXECUTE format('ALTER TABLE %I ADD COLUMN IF NOT EXISTS %I ', tab, col) || decl;
    END IF;
END $$;

--oracle_id is the same across every printing
CREATE TABLE IF NOT EXISTS cards (
    oracle_id    uuid PRIMARY KEY,
    name         text NOT NULL,
    mana_cost    text,
    type_line    text,
    oracle_text  text,
    image        text,
    scryfall_uri text,
    text_hash    text NOT NULL,
    updated_at   timestamptz DEFAULT now(),
    color_identity  text NOT NULL DEFAULT '',
    price_usd       numeric,  --the cheapest paper printing, in any finish
    price_eur       numeric,  --the same in euros
    cmc             numeric NOT NULL DEFAULT 0,
    game_changer    boolean NOT NULL DEFAULT false,
    legal_commander boolean NOT NULL DEFAULT true,
    layout          text NOT NULL DEFAULT 'normal',
    image_back      text NOT NULL DEFAULT '',
    colors          text NOT NULL DEFAULT ''
);

SELECT pg_temp.add_column('cards', 'color_identity', $$text NOT NULL DEFAULT ''$$);
SELECT pg_temp.add_column('cards', 'price_usd', $$numeric$$);
SELECT pg_temp.add_column('cards', 'price_eur', $$numeric$$);
SELECT pg_temp.add_column('cards', 'cmc', $$numeric NOT NULL DEFAULT 0$$);
SELECT pg_temp.add_column('cards', 'game_changer', $$boolean NOT NULL DEFAULT false$$);
SELECT pg_temp.add_column('cards', 'legal_commander', $$boolean NOT NULL DEFAULT true$$);

--1 minus the best match of the card's most isolated line. NULL: no searchable lines
SELECT pg_temp.add_column('cards', 'uniqueness', $$real$$);
SELECT pg_temp.add_column('cards', 'unique_line', $$text$$);

--the same over tags. NULL: untagged, which is not the same as unique
SELECT pg_temp.add_column('cards', 'concept_uniqueness', $$real$$);

--1 is the most played. NULL: unranked
SELECT pg_temp.add_column('cards', 'edhrec_rank', $$int$$);

--the earliest printing
SELECT pg_temp.add_column('cards', 'released_at', $$date$$);

--votes as cast, protest votes included. NULL: nobody voted
SELECT pg_temp.add_column('cards', 'salt', $$real$$);

SELECT pg_temp.add_column('cards', 'layout', $$text NOT NULL DEFAULT 'normal'$$);
SELECT pg_temp.add_column('cards', 'image_back', $$text NOT NULL DEFAULT ''$$);
SELECT pg_temp.add_column('cards', 'colors', $$text NOT NULL DEFAULT ''$$);

--a printed power makes a Vehicle or Spacecraft a commander, and no other column holds it
SELECT pg_temp.add_column('cards', 'can_command', $$boolean NOT NULL DEFAULT false$$);

--when the rules text last changed. NULL: never seen to
SELECT pg_temp.add_column('cards', 'text_changed_at', $$timestamptz$$);

CREATE INDEX IF NOT EXISTS cards_name_trgm ON cards USING gin (name gin_trgm_ops);

--halfvec fits in the row, where a full vector is stored apart. nn_sim is the closest line on any other card
CREATE TABLE IF NOT EXISTS lines (
    id        bigserial PRIMARY KEY,
    oracle_id uuid NOT NULL REFERENCES cards(oracle_id) ON DELETE CASCADE,
    line_text text NOT NULL,
    embedding halfvec(768) NOT NULL,
    nn_sim    real,
    face      smallint NOT NULL DEFAULT 0
);

--no embedding_v2 here: this runs every day and would put it back. backfill_embeddings.py adds it
SELECT pg_temp.add_column('lines', 'nn_sim', $$real$$);

--0 front, 1 back
SELECT pg_temp.add_column('lines', 'face', $$smallint NOT NULL DEFAULT 0$$);

--a card's whole text in one row. everything that works per line filters on NOT whole
SELECT pg_temp.add_column('lines', 'whole', $$boolean NOT NULL DEFAULT false$$);

CREATE INDEX IF NOT EXISTS lines_oracle_id ON lines (oracle_id);

--64 and 400, or identical lines trap the search. the operator class is read off the column, so either type works
DO $$
BEGIN
    EXECUTE format(
        'CREATE INDEX IF NOT EXISTS lines_embedding_hnsw ON lines USING hnsw (embedding %s_cosine_ops) '
        'WITH (m = 64, ef_construction = 400) WHERE (NOT whole)',
        (SELECT split_part(format_type(atttypid, atttypmod), '(', 1) FROM pg_attribute
         WHERE attrelid = 'lines'::regclass AND attname = 'embedding'));
END $$;

--keyed by exact text, counted with mana symbols collapsed: "Overload {4}{R}" and "Overload {2}{R}" share a count
CREATE TABLE IF NOT EXISTS line_stats (
    line_text text PRIMARY KEY,
    count     int NOT NULL
);

--what each job last processed, plus both calibration maps
CREATE TABLE IF NOT EXISTS meta (
    key   text PRIMARY KEY,
    value text
);

--one row a run of ingest/daily.py. no finished_at: still going, or killed. no failure: it worked
CREATE TABLE IF NOT EXISTS update_runs (
    id          bigserial PRIMARY KEY,
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    step        text NOT NULL DEFAULT '',
    failure     text
);

--deleting a day's salt makes its tokens impossible to trace back
CREATE TABLE IF NOT EXISTS visit_salt (
    day  date PRIMARY KEY,
    salt text NOT NULL
);

--html decides: a visitor that never loaded a page is not counted
CREATE TABLE IF NOT EXISTS visit_seen (
    day   date NOT NULL,
    token text NOT NULL,
    bot   boolean NOT NULL DEFAULT false,
    html  boolean NOT NULL DEFAULT true,
    font  boolean NOT NULL DEFAULT false,
    act   boolean NOT NULL DEFAULT false,
    crawl boolean NOT NULL DEFAULT false,
    lies  boolean NOT NULL DEFAULT false,
    PRIMARY KEY (day, token)
);

--NULL: the day ended before this was measured
CREATE TABLE IF NOT EXISTS visit_daily (
    day        date PRIMARY KEY,
    uniques    int NOT NULL,
    bots       int NOT NULL DEFAULT 0,
    suspect_n  int,
    acted_n    int,
    rendered_n int
);

CREATE TABLE IF NOT EXISTS card_tags (
    oracle_id uuid NOT NULL REFERENCES cards(oracle_id) ON DELETE CASCADE,
    tag       text NOT NULL,
    PRIMARY KEY (oracle_id, tag)
);

CREATE INDEX IF NOT EXISTS card_tags_tag ON card_tags (tag);

--implied by the tag tree. NOT inherited is what a person typed
SELECT pg_temp.add_column('card_tags', 'inherited', $$boolean NOT NULL DEFAULT false$$);

--idf, halved when inherited, so two cards can weigh the same tag differently
SELECT pg_temp.add_column('card_tags', 'weight', $$real NOT NULL DEFAULT 0$$);

CREATE TABLE IF NOT EXISTS tags (
    tag         text PRIMARY KEY,
    parents     text[] NOT NULL DEFAULT '{}',
    card_count  int NOT NULL DEFAULT 0,
    idf         real NOT NULL DEFAULT 0,
    description text NOT NULL DEFAULT ''
);

SELECT pg_temp.add_column('tags', 'idf', $$real NOT NULL DEFAULT 0$$);

--only common/concept.py reads this
CREATE TABLE IF NOT EXISTS card_tag_norms (
    oracle_id uuid PRIMARY KEY REFERENCES cards(oracle_id) ON DELETE CASCADE,
    norm      real NOT NULL
);

--append only: a reused number would silently change the meaning of every stored vector
CREATE TABLE IF NOT EXISTS tag_dims (
    tag text PRIMARY KEY,
    dim int NOT NULL UNIQUE
);

--apart from tags, which is rebuilt daily and would wipe it. w NULL: too rare to train. types is unused
CREATE TABLE IF NOT EXISTS tag_probe (
    tag    text PRIMARY KEY,
    w      vector(768),
    b      real,
    banned boolean NOT NULL DEFAULT false,
    types  jsonb NOT NULL DEFAULT '{}'
);

--the cosine card_tags gives, in 8ms and not 65. no index, because the plain scan measured faster
CREATE TABLE IF NOT EXISTS card_tag_vecs (
    oracle_id uuid PRIMARY KEY REFERENCES cards(oracle_id) ON DELETE CASCADE,
    vec       sparsevec(8192) NOT NULL
);

--joined on oracle id, with no name matching
CREATE TABLE IF NOT EXISTS decks (
    slug         text PRIMARY KEY,  --mtgjson's fileName, such as MindSeize_C13
    name         text NOT NULL,
    code         text NOT NULL DEFAULT '',
    release_date date,
    type         text NOT NULL DEFAULT ''
);

--recent sets have one article for all their decks
SELECT pg_temp.add_column('decks', 'source', $$text NOT NULL DEFAULT ''$$);

--false only when the link was seen to 404
SELECT pg_temp.add_column('decks', 'source_ok', $$boolean NOT NULL DEFAULT true$$);

--no originality column, because it changes with every model
CREATE TABLE IF NOT EXISTS deck_cards (
    deck_slug    text NOT NULL REFERENCES decks(slug) ON DELETE CASCADE,
    oracle_id    uuid NOT NULL REFERENCES cards(oracle_id) ON DELETE CASCADE,
    count        int NOT NULL DEFAULT 1,
    is_commander boolean NOT NULL DEFAULT false,
    PRIMARY KEY (deck_slug, oracle_id)
);

CREATE INDEX IF NOT EXISTS deck_cards_oracle ON deck_cards (oracle_id);

--guessed from neighbouring lines, because tagger tags whole cards. card_level is always false
CREATE TABLE IF NOT EXISTS line_tags (
    line_id    bigint NOT NULL REFERENCES lines(id) ON DELETE CASCADE,
    tag        text NOT NULL,
    lift       real NOT NULL,
    card_level boolean NOT NULL DEFAULT false,
    PRIMARY KEY (line_id, tag)
);

CREATE INDEX IF NOT EXISTS line_tags_line ON line_tags (line_id);

--no foreign keys, so a report outlives its cards. the percents are what the site showed at the time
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
);

SELECT pg_temp.add_column('feedback', 'tag', $$text NOT NULL DEFAULT ''$$);

--NULL: still waiting, or decided before this was kept
SELECT pg_temp.add_column('feedback', 'decided_at', $$timestamptz$$);

--a token is 64 characters and no address is, so this clears any stored address
UPDATE feedback SET ip = '' WHERE ip <> '' AND length(ip) <> 64;
