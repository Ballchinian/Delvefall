import os

import numpy as np

from common.vectors import unit_rows
from ingest.start import open_database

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


def read_tags(conn):
    print("reading tags...")
    all_tags = {}
    typed_tags = {}
    for oid, tag, inherited in conn.execute("SELECT oracle_id, tag, inherited FROM card_tags"):
        oid = str(oid)
        all_tags.setdefault(oid, set()).add(tag)
        if not inherited:
            typed_tags.setdefault(oid, set()).add(tag)
    print("  " + str(len(typed_tags)) + " cards carry at least one typed tag")
    return all_tags, typed_tags


def read_lines(conn):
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
    return ids, owners, vecs


def nearest_lines(emb, owners, rows_of_card):
    print("finding neighbourhoods...")
    total = len(owners)
    k = min(NEIGHBOURS, total - 1)
    neighbours = np.zeros((total, k), dtype=np.int32)
    #in blocks, or the similarity matrix takes 13gb
    block = 512
    for start in range(0, total, block):
        sims = emb[start:start + block] @ emb.T
        for r in range(sims.shape[0]):
            sims[r, rows_of_card[owners[start + r]]] = -2.0  #a card never votes on itself
        neighbours[start:start + block] = np.argpartition(sims, -k, axis=1)[:, -k:]
        if start % (block * 20) == 0:
            print("  " + str(start) + "/" + str(total))
    return neighbours


def lift_from_cards(neighbours, owners, rows_of_card, all_tags, typed_tags, base_rate):
    lift_of = {}
    for i, owner in enumerate(owners):
        mine = typed_tags.get(owner)
        if not mine:
            continue
        #each vote is divided by the card's lines, because its tag may belong to any of them
        votes = {owners[j]: 1.0 / len(rows_of_card[owners[j]])
                 for j in neighbours[i] if owners[j] != owner}
        if not votes:
            continue
        total_vote = sum(votes.values())
        for tag in mine:
            hit = 0.0
            for cid, w in votes.items():
                if tag in all_tags.get(cid, ()):
                    hit += w
            lift_of[(i, tag)] = (hit / total_vote) / base_rate.get(tag, 1.0)
    return lift_of


#lines vote with their own tags from pass one, which lifts precision from 60% to 88%
def lift_from_lines(neighbours, owners, assigned, typed_tags, base_rate):
    tags_of_line = {}
    for i, tag in assigned:
        tags_of_line.setdefault(i, set()).add(tag)
    lift_of = {}
    for i, owner in enumerate(owners):
        mine = typed_tags.get(owner)
        if not mine:
            continue
        voters = [j for j in neighbours[i] if owners[j] != owner]
        if not voters:
            continue
        for tag in mine:
            hits = sum(tag in tags_of_line.get(j, ()) for j in voters)
            lift_of[(i, tag)] = (hits / len(voters)) / base_rate.get(tag, 1.0)
    return lift_of


#a tag no line shows evidence for goes on none, because it describes the card
def assign(lift_of, rows_of_card, typed_tags):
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


#pass two wins where it found anything. a rare tag may have no tagged neighbour yet
def combine(first, second, owners):
    placed = {(owners[i], tag) for i, tag in second}
    final = dict(second)
    for (i, tag), l in first.items():
        if (owners[i], tag) not in placed:
            final[(i, tag)] = l
    return final


def write_line_tags(conn, rows):
    print("writing " + str(len(rows)) + " line-tag rows...")
    with conn.cursor() as cur:
        cur.execute("TRUNCATE line_tags")
        with cur.copy("COPY line_tags (line_id, tag, lift, card_level) FROM STDIN") as copy:
            for r in rows:
                copy.write_row(r)
    conn.commit()


def main():
    conn = open_database()
    total_cards = conn.execute("SELECT count(*) FROM cards").fetchone()[0]
    if not total_cards:
        print("no cards yet, nothing to attribute")
        return
    all_tags, typed_tags = read_tags(conn)
    base_rate = {tag: max(count, 1) / total_cards
                 for tag, count in conn.execute("SELECT tag, card_count FROM tags")}
    ids, owners, vecs = read_lines(conn)
    if not ids:
        print("no lines yet, nothing to attribute")
        return
    emb = unit_rows(vecs)
    del vecs
    print("  pulled " + str(len(ids)) + " embeddings")

    rows_of_card = {}
    for i, oid in enumerate(owners):
        rows_of_card.setdefault(oid, []).append(i)
    neighbours = nearest_lines(emb, owners, rows_of_card)
    del emb

    print("scoring, pass one (cards vote)...")
    first = assign(lift_from_cards(neighbours, owners, rows_of_card, all_tags, typed_tags, base_rate),
                   rows_of_card, typed_tags)
    print("scoring, pass two (lines vote)...")
    lift = lift_from_lines(neighbours, owners, first, typed_tags, base_rate)
    print("assigning...")
    final = combine(first, assign(lift, rows_of_card, typed_tags), owners)

    write_line_tags(conn, [(ids[i], tag, l, False) for (i, tag), l in final.items()])
    covered = conn.execute("SELECT count(DISTINCT line_id) FROM line_tags").fetchone()[0]
    conn.close()
    print("done! " + str(covered) + "/" + str(len(ids)) + " lines carry tags")


if __name__ == "__main__":
    main()
