#a blocklist, because rare tags are the useful ones and idf mutes the broad ones

import os
import sys
import math
from collections import Counter


from common.cards import read_bulk
from ingest.downloads import BULK_URL, get_with_retries, download_bulk
from ingest.refusal import refuse_if_shrunken
from ingest.start import open_database

TAGS_FILE = "oracle-tags.jsonl.gz"

#"cycle" is a set's design cycle, not cycling
BLOCKED_ROOTS = [
    "card-names",
    "cycle",
    "alliteration",
    "flavors-of-vanilla",
    "type-errata",
    "unique-type-line",
    "namesake-spell",
    "intervening-if-clause",
]

#changing this means refitting CALIBRATION in common/concept.py
INHERITED_WEIGHT = 0.5


def tag_file():
    print("asking scryfall where the tag bulk file lives...")
    for item in get_with_retries(BULK_URL).json()["data"]:
        if item["type"] == "oracle_tags":
            return item


#read from the table, so schema.sql is the only place it is written
def vector_width(conn):
    return conn.execute("""
        SELECT atttypmod FROM pg_attribute
        WHERE attrelid = 'card_tag_vecs'::regclass AND attname = 'vec'
    """).fetchone()[0]


def already_processed(conn, updated_at):
    row = conn.execute("SELECT value FROM meta WHERE key = 'tagger_updated_at'").fetchone()
    width = conn.execute("SELECT value FROM meta WHERE key = 'tag_vec_width'").fetchone()
    return (row and row[0] == updated_at
            and conn.execute("SELECT 1 FROM card_tags LIMIT 1").fetchone()
            and conn.execute("SELECT 1 FROM card_tag_norms LIMIT 1").fetchone()
            #a weight of 0 means schema.sql has just added the column
            and not conn.execute("SELECT 1 FROM card_tags WHERE weight = 0 LIMIT 1").fetchone()
            #empty when schema.sql has just added the table
            and conn.execute("SELECT 1 FROM card_tag_vecs LIMIT 1").fetchone()
            #a widened column needs every vector rebuilt
            and width and width[0] == str(vector_width(conn))
            and conn.execute("SELECT 1 FROM cards WHERE concept_uniqueness IS NOT NULL LIMIT 1").fetchone())


def read_tags(bulk):
    download_bulk(bulk, TAGS_FILE)
    tags = list(read_bulk(TAGS_FILE))
    os.remove(TAGS_FILE)
    print("scryfall gave us " + str(len(tags)) + " oracle tags")
    return tags


def without_trivia(all_tags):
    by_id = {t["id"]: t for t in all_tags}
    blocked_ids = set()
    frontier = [t["id"] for t in all_tags if t["slug"] in BLOCKED_ROOTS]
    while frontier:
        tid = frontier.pop()
        if tid in blocked_ids:
            continue
        blocked_ids.add(tid)
        frontier.extend(by_id[tid].get("child_ids", []))
    kept = [t for t in all_tags if t["id"] not in blocked_ids]
    print("blocked " + str(len(blocked_ids)) + " trivia tags, kept " + str(len(kept)))
    return kept


def parents_by_slug(tags):
    slug_of = {t["id"]: t["slug"] for t in tags}
    return {t["slug"]: [slug_of[p] for p in t.get("parent_ids", []) if p in slug_of] for t in tags}


def typed_links(tags, our_cards):
    #tagger knows cards this database leaves out
    return {(tagging["oracle_id"], t["slug"])
            for t in tags for tagging in t.get("taggings", [])
            if tagging["oracle_id"] in our_cards}


def with_parent_tags(links, parents):
    known = {}

    def ancestors(slug):
        if slug in known:
            return known[slug]
        out = {slug}
        #the set goes in before the climb, so a cycle ends
        known[slug] = out
        for p in parents.get(slug, []):
            out |= ancestors(p)
        return out

    rolled = {(oid, a) for oid, slug in links for a in ancestors(slug)}
    print("rolled " + str(len(links)) + " taggings into " + str(len(rolled)) + " card-tag rows")
    return rolled


#worked out here, because an UPDATE inside the swap holds every search for 3.6s
def weigh(rolled, links, idf):
    return {link: idf[link[1]] * (1.0 if link in links else INHERITED_WEIGHT) for link in rolled}


#staged first, so the lock in swap_in only covers the swap
def stage(conn, weights, links, tag_rows):
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE new_card_tags (LIKE card_tags)")
        cur.execute("CREATE TEMP TABLE new_tags (LIKE tags)")
        with cur.copy("COPY new_card_tags (oracle_id, tag, inherited, weight) FROM STDIN") as copy:
            for (oid, slug), weight in weights.items():
                copy.write_row((oid, slug, (oid, slug) not in links, weight))
        with cur.copy("COPY new_tags (tag, parents, card_count, idf, description) FROM STDIN") as copy:
            for r in tag_rows:
                copy.write_row(r)


def number_new_tags(conn):
    #append only, so stored vectors keep their meaning
    conn.execute("""
        INSERT INTO tag_dims (tag, dim)
        SELECT n.tag, (SELECT coalesce(max(dim), 0) FROM tag_dims)
                      + row_number() OVER (ORDER BY n.tag)
        FROM new_tags n
        WHERE NOT EXISTS (SELECT 1 FROM tag_dims d WHERE d.tag = n.tag)
    """)
    return conn.execute("SELECT max(dim) FROM tag_dims").fetchone()[0]


def stage_vectors(conn, width):
    conn.execute("CREATE TEMP TABLE new_vecs (LIKE card_tag_vecs)")
    conn.execute("""
        INSERT INTO new_vecs (oracle_id, vec)
        SELECT ct.oracle_id,
               ('{' || string_agg(d.dim || ':' || ct.weight::float8, ',' ORDER BY d.dim)
                    || '}/' || %s)::sparsevec
        FROM new_card_tags ct
        JOIN tag_dims d ON d.tag = ct.tag
        GROUP BY ct.oracle_id
    """, (width,))
    conn.execute("""
        CREATE TEMP TABLE new_norms AS
        SELECT oracle_id, sqrt(sum(weight * weight))::real AS norm
        FROM new_card_tags GROUP BY oracle_id
    """)


#one transaction of plain copies, so the lock is short and a crash keeps the old data
def swap_in(conn, updated_at, width):
    with conn.cursor() as cur:
        cur.execute("TRUNCATE card_tags, tags, card_tag_norms, card_tag_vecs")
        cur.execute("INSERT INTO card_tags (oracle_id, tag, inherited, weight) "
                    "SELECT oracle_id, tag, inherited, weight FROM new_card_tags")
        cur.execute("INSERT INTO tags (tag, parents, card_count, idf, description) "
                    "SELECT tag, parents, card_count, idf, description FROM new_tags")
        cur.execute("INSERT INTO card_tag_norms SELECT oracle_id, norm FROM new_norms")
        cur.execute("INSERT INTO card_tag_vecs SELECT oracle_id, vec FROM new_vecs")
        cur.execute("""
            INSERT INTO meta (key, value) VALUES ('tagger_updated_at', %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """, (updated_at,))
        cur.execute("""
            INSERT INTO meta (key, value) VALUES ('tag_vec_width', %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """, (str(width),))
    conn.commit()


def concept_uniqueness(weights, idf):
    print("computing concept uniqueness...")
    import numpy as np

    tag_col = {slug: i for i, slug in enumerate(sorted(idf))}
    card_row = {}
    for oid, slug in weights:
        card_row.setdefault(oid, len(card_row))
    m = np.zeros((len(card_row), len(tag_col)), dtype=np.float32)
    for (oid, slug), weight in weights.items():
        m[card_row[oid], tag_col[slug]] = weight
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    norms[norms == 0] = 1  #a tag on every card has an idf of 0, and nan spreads
    m /= norms

    best = np.zeros(len(card_row), dtype=np.float32)
    block = 256
    for start in range(0, len(card_row), block):
        sims = m[start:start + block] @ m.T
        for r in range(sims.shape[0]):
            sims[r, start + r] = -2.0  #a card is not its own neighbour
        best[start:start + block] = sims.max(axis=1)
    return {oid: float(1.0 - best[i]) for oid, i in card_row.items()}


def write_uniqueness(conn, scores):
    with conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE cu_tmp (oracle_id uuid PRIMARY KEY, cu real) ON COMMIT DROP")
        with cur.copy("COPY cu_tmp (oracle_id, cu) FROM STDIN") as copy:
            for row in scores.items():
                copy.write_row(row)
        cur.execute("UPDATE cards c SET concept_uniqueness = t.cu FROM cu_tmp t WHERE c.oracle_id = t.oracle_id")
        #untagged cards stay NULL, because unknown is not unique
        cur.execute("UPDATE cards SET concept_uniqueness = NULL WHERE oracle_id NOT IN (SELECT oracle_id FROM card_tags)")
    conn.commit()


def main():
    conn = open_database()
    bulk = tag_file()
    if already_processed(conn, bulk["updated_at"]):
        print("already processed the tag file from " + bulk["updated_at"] + ", nothing to do")
        conn.close()
        return

    #the tree needs every tag before any can be dropped
    tags = without_trivia(read_tags(bulk))
    our_cards = {str(oid) for (oid,) in conn.execute("SELECT oracle_id FROM cards")}
    links = typed_links(tags, our_cards)
    parents = parents_by_slug(tags)
    rolled = with_parent_tags(links, parents)
    refuse_if_shrunken(conn, "card_tags", len(rolled))

    #counted after the rollup, or a parent tag nobody types gets the highest weight
    count_of = Counter(slug for _, slug in rolled)
    idf = {t["slug"]: math.log(len(our_cards) / max(count_of[t["slug"]], 1)) for t in tags}
    weights = weigh(rolled, links, idf)
    tag_rows = [(t["slug"], parents[t["slug"]], count_of[t["slug"]], idf[t["slug"]],
                 t.get("description") or "") for t in tags]

    stage(conn, weights, links, tag_rows)
    highest = number_new_tags(conn)
    width = vector_width(conn)
    if highest > width:
        #nothing is committed yet, so the old data still stands
        print("the tag vocabulary outgrew card_tag_vecs: dim " + str(highest)
              + " against a declared " + str(width) + ". widen the column in "
              "common/schema.sql (it rewrites the table) and rerun")
        sys.exit(1)
    stage_vectors(conn, width)
    conn.commit()
    swap_in(conn, bulk["updated_at"], width)

    write_uniqueness(conn, concept_uniqueness(weights, idf))

    covered = conn.execute("SELECT count(DISTINCT oracle_id) FROM card_tags").fetchone()[0]
    total = conn.execute("SELECT count(*) FROM cards").fetchone()[0]
    vecs = conn.execute("SELECT count(*) FROM card_tag_vecs").fetchone()[0]
    conn.close()
    print("done! " + str(len(links)) + " card-tag links across " + str(len(tag_rows)) + " tags, "
          + str(covered) + "/" + str(total) + " cards have at least one tag, "
          + str(vecs) + " vectors over " + str(highest) + " dimensions")


if __name__ == "__main__":
    main()
