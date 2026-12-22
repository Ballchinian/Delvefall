import os
import sys

import numpy as np
import psycopg
from pgvector.psycopg import register_vector

from common import locks
from common.connection import KEEPALIVE
from common.vectors import unit_rows

#wide enough for a common line, narrow enough that a rare one stays in its family
NEIGHBOURS = 200

#low, because the ratio decides and this only drops tags the neighbours are indifferent to
FLOOR = 1.5

#1.0 is no evidence, so a tag near it goes on no line
NOISE = 1.15

#tuned for precision: 93% against 88% at 0.4, on a hand labelled card
RATIO = 0.6

#a copy of web/mirror.py's, compared by tools/check_sync.py
EMBED_COLUMNS = ("embedding", "embedding_v2")


def embed_column():
    col = os.environ.get("EMBED_COLUMN", "").strip() or "embedding"
    if col not in EMBED_COLUMNS:
        raise ValueError("EMBED_COLUMN must be one of " + ", ".join(EMBED_COLUMNS))
    return col


def main():
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        print("set DATABASE_URL first (the postgres connection string)")
        sys.exit(1)

    conn = psycopg.connect(db_url, **KEEPALIVE)
    #the schema is the first write, so the lock comes before it
    if not locks.claim(conn):
        print("something else holds the ingest lock, waiting for it...")
        locks.hold(conn)
    register_vector(conn)  #without this the embeddings arrive as strings
    schema_path = os.path.join(os.path.dirname(__file__), "..", "common", "schema.sql")
    with open(schema_path, encoding="utf-8") as f:
        conn.execute(f.read())
    conn.commit()

    total_cards = conn.execute("SELECT count(*) FROM cards").fetchone()[0]
    if not total_cards:
        print("no cards yet, nothing to attribute")
        return

    print("reading tags...")
    all_tags = {}
    typed_tags = {}
    for oid, tag, inherited in conn.execute("SELECT oracle_id, tag, inherited FROM card_tags"):
        oid = str(oid)
        all_tags.setdefault(oid, set()).add(tag)
        if not inherited:
            typed_tags.setdefault(oid, set()).add(tag)
    base_rate = {}
    for tag, count in conn.execute("SELECT tag, card_count FROM tags"):
        base_rate[tag] = max(count, 1) / total_cards
    print("  " + str(len(typed_tags)) + " cards carry at least one typed tag")

    print("reading line embeddings...")
    ids = []
    owners = []
    vecs = []
    col = embed_column()
    if col != "embedding":
        print("  reading " + col + " rather than the live column")
    for lid, oid, vec in conn.execute(
            "SELECT id, oracle_id, " + col + " FROM lines WHERE NOT whole AND "
            + col + " IS NOT NULL ORDER BY id"):
        ids.append(lid)
        owners.append(str(oid))
        vecs.append(vec.to_numpy())  #pgvector returns its own Vector class
    if not ids:
        print("no lines yet, nothing to attribute")
        return
    emb = unit_rows(vecs)
    del vecs
    print("  pulled " + str(len(ids)) + " embeddings")

    rows_of_card = {}
    for i, oid in enumerate(owners):
        rows_of_card.setdefault(oid, []).append(i)

    #in blocks, or the similarity matrix takes 13gb
    print("finding neighbourhoods...")
    k = min(NEIGHBOURS, len(ids) - 1)
    neighbours = np.zeros((len(ids), k), dtype=np.int32)
    block = 512
    for start in range(0, len(ids), block):
        sims = emb[start:start + block] @ emb.T
        for r in range(sims.shape[0]):
            sims[r, rows_of_card[owners[start + r]]] = -2.0  #a card never votes on itself
        neighbours[start:start + block] = np.argpartition(sims, -k, axis=1)[:, -k:]
        if start % (block * 20) == 0:
            print("  " + str(start) + "/" + str(len(ids)))
    del emb

    lines_on_card = {oid: len(idxs) for oid, idxs in rows_of_card.items()}

    def assign(lift_of):
        #a tag no line shows evidence for goes on none, because it describes the card
        out = {}
        for oid, line_idxs in rows_of_card.items():
            for tag in typed_tags.get(oid, ()):
                lifts = [(i, lift_of.get((i, tag), 0.0)) for i in line_idxs]
                best = max(l for _, l in lifts)
                if best < NOISE:
                    continue
                #a fraction of a weak best would let nearly every line through
                bar = max(best * RATIO, FLOOR) if best >= FLOOR else best * 0.9
                for i, l in lifts:
                    if l >= bar:
                        out[(i, tag)] = l
        return out

    #each vote is divided by the card's lines, because its tag may belong to any of them
    print("scoring, pass one (cards vote)...")
    lift_of = {}
    for i in range(len(ids)):
        mine = typed_tags.get(owners[i])
        if not mine:
            continue
        votes = {}
        for j in neighbours[i]:
            cid = owners[j]
            if cid != owners[i]:
                votes[cid] = 1.0 / lines_on_card.get(cid, 1)
        if not votes:
            continue
        total_vote = sum(votes.values())
        for tag in mine:
            hit = 0.0
            for cid, w in votes.items():
                if tag in all_tags.get(cid, ()):
                    hit += w
            lift_of[(i, tag)] = (hit / total_vote) / base_rate.get(tag, 1.0)
    first = assign(lift_of)

    #lines vote with their own tags from pass one, which lifts precision from 60% to 88%
    print("scoring, pass two (lines vote)...")
    line_tags_now = {}
    for (i, tag) in first:
        line_tags_now.setdefault(i, set()).add(tag)
    lift2 = {}
    for i in range(len(ids)):
        mine = typed_tags.get(owners[i])
        if not mine:
            continue
        nb = [j for j in neighbours[i] if owners[j] != owners[i]]
        if not nb:
            continue
        for tag in mine:
            hits = 0
            for j in nb:
                if tag in line_tags_now.get(j, ()):
                    hits += 1
            lift2[(i, tag)] = (hits / len(nb)) / base_rate.get(tag, 1.0)

    #pass two wins where it found anything. a rare tag may have no tagged neighbour yet
    print("assigning...")
    second = assign(lift2)
    seen_in_second = {(owners[i], tag) for i, tag in second}
    final = dict(second)
    for (i, tag), l in first.items():
        if (owners[i], tag) not in seen_in_second:
            final[(i, tag)] = l

    rows = [(ids[i], tag, l, False) for (i, tag), l in final.items()]

    print("writing " + str(len(rows)) + " line-tag rows...")
    with conn.cursor() as cur:
        cur.execute("TRUNCATE line_tags")
        with cur.copy("COPY line_tags (line_id, tag, lift, card_level) FROM STDIN") as copy:
            for r in rows:
                copy.write_row(r)
    conn.commit()

    covered = conn.execute("SELECT count(DISTINCT line_id) FROM line_tags").fetchone()[0]
    conn.close()
    print("done! " + str(covered) + "/" + str(len(ids)) + " lines carry tags")


if __name__ == "__main__":
    main()
