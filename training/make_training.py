#builds the training set for the model the site uses: a card line paired with the
#tags a human typed on it.
#
#anything in bakeoff_lines.py's triplets or exams/exam_pairs.md is EXCLUDED: the
#model must never train on its own exam.
#
#    python training/make_training.py
#reads DATABASE_URL or the repo .env. tagger's labels are only in the database.
#writes train_tag_pairs.jsonl, train_tag_triplets.jsonl, tag_testset.jsonl and
#tag_learnability.json into traindata/

import os
import sys
import json
import random

#oracle text is full of characters the windows console cant print ({T}, the
#real minus sign in loyalty costs, bullets in modal spells)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bakeoff_lines import TRIPLETS
from common.cards import clean_line

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(OUT_DIR, "traindata")


def find_db_url():
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    env_path = os.path.join(OUT_DIR, "..", ".env")
    if os.path.exists(env_path):
        for raw in open(env_path, encoding="utf-8"):
            raw = raw.strip()
            if raw.startswith("DATABASE_URL="):
                return raw.split("=", 1)[1].strip().strip('"').strip("'")
    return None


#---- line <-> tag: the supervision tagger already did ----

#a card whose whole text is one line, paired with the tags a human typed on it,
#is unambiguous supervision. 11,680 such cards carry 52,708 links.
#
#not every tag is learnable from text though. color-break is about the mana cost,
#vanity-card about the artist, wth-storyline-in-cards is set flavour, and no
#model reads "Destroy target permanent." and concludes "meme". this asks whether
#a tag is separable at all: held out, are its cards nearer the tag's centroid
#than cards without it? the ones that fail are the flavour and cost tags
LEARNABLE_AUC = 0.75
TAG_TEST_FRACTION = 0.15   #single-line cards held back to measure attribution

#one draw of that test is not a measurement: holding back a third of a tag's
#cards and sampling 800 negatives swings the answer by +/-0.066 between seeds at
#10 to 19 cards and +/-0.050 at 20 to 49, while 114 of the 706 tags sit within
#0.05 of the bar. on a sixth of the pool a single draw decides the verdict by
#seed rather than by tag, and averaging costs seconds
AUC_SEEDS = 15


def _auc(pos, neg):
    import numpy as np
    allv = np.concatenate([pos, neg])
    order = allv.argsort()
    ranks = np.empty_like(order, dtype=np.float64)
    ranks[order] = np.arange(1, len(allv) + 1)
    n1, n0 = len(pos), len(neg)
    return (ranks[:n1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)


def learnable_tags(conn):
    #scored on the vectors already in the database. the current model is the
    #RULER here, not the product: it only picks which labels are worth training
    #on, and a hand verdict overrides it. exams/make_tagreview.md ranks
    #every tag and explains each call.
    #
    #typed applications only, so a tag is judged on the population it is trained
    #on. counting inherited rows would score it over its whole subtree
    import numpy as np
    rows = conn.execute("""
        WITH one AS (SELECT oracle_id FROM lines WHERE NOT whole GROUP BY oracle_id HAVING count(*) = 1)
        SELECT l.oracle_id, l.embedding FROM lines l JOIN one o ON o.oracle_id = l.oracle_id
        WHERE NOT l.whole
    """).fetchall()
    ix, vecs = {}, []
    for oid, emb in rows:
        ix[oid] = len(vecs)
        vecs.append(np.asarray(emb.to_list() if hasattr(emb, "to_list") else emb, dtype=np.float32))
    V = np.vstack(vecs)
    V /= np.linalg.norm(V, axis=1, keepdims=True) + 1e-9
    bytag = {}
    for oid, tag in conn.execute("SELECT oracle_id, tag FROM card_tags WHERE NOT inherited"):
        if oid in ix:
            bytag.setdefault(tag, []).append(ix[oid])
    keep, scores = set(), {}
    for tag, members in sorted(bytag.items()):
        if len(members) < 10:
            continue   #too few to judge, and too few to teach
        draws = []
        for s in range(AUC_SEEDS):
            #a fresh generator per draw, so a tag's score does not depend on how
            #many tags were scored before it. seeded off the draw NUMBER: python
            #randomizes string hashing per process, so hash(tag) would not
            #reproduce between runs
            rng = np.random.default_rng(1000 + s)
            m = np.array(sorted(members))
            rng.shuffle(m)
            cut = max(3, len(m) // 3)
            centroid = V[m[cut:]].mean(axis=0)
            centroid /= np.linalg.norm(centroid) + 1e-9
            member = np.zeros(len(V), dtype=bool)
            member[m] = True
            neg = rng.choice(np.flatnonzero(~member), size=800, replace=False)
            draws.append(_auc(V[m[:cut]] @ centroid, V[neg] @ centroid))
        a = float(np.mean(draws))
        scores[tag] = a
        if a >= LEARNABLE_AUC:
            keep.add(tag)
    return keep, scores


def mine_tag_pairs(conn, exam):
    #(line, tag) positives from cards whose whole text is one line, so the tag
    #belongs to that line with no inference.
    #
    #seeded here, so the held out split does not depend on random calls made
    #anywhere else
    random.seed(1113)

    from make_tagreview import trainable_tags
    _, scores = learnable_tags(conn)
    keep, rescued, removed = trainable_tags(scores, LEARNABLE_AUC)
    print("  " + str(len(keep)) + " of " + str(len(scores)) + " tags are trainable ("
          + str(len({t for t, a in scores.items() if a >= LEARNABLE_AUC})) + " cleared AUC "
          + str(LEARNABLE_AUC) + ", the review rescued " + str(len(rescued))
          + " and pulled " + str(len(removed)) + ")")
    desc = {r[0]: r[1] for r in conn.execute("SELECT tag, description FROM tags")}

    def tag_text(t):
        d = (desc.get(t) or "").strip()
        return t + ": " + d if d else t

    rows = conn.execute("""
        WITH one AS (SELECT oracle_id, min(line_text) AS lt FROM lines
                     WHERE NOT whole GROUP BY oracle_id HAVING count(*) = 1)
        SELECT o.oracle_id, o.lt, ct.tag
        FROM one o JOIN card_tags ct ON ct.oracle_id = o.oracle_id AND NOT ct.inherited
    """).fetchall()
    bycard = {}
    for oid, lt, tag in rows:
        if lt in exam or tag not in keep:
            continue
        bycard.setdefault((oid, lt), set()).add(tag)

    #split by LINE TEXT, not by card. 305 of the held out lines print text
    #another single-line card also prints (functional reprints, the odd rename),
    #so splitting by card puts the same sentence on both sides and the model
    #trains on 18% of its own exam
    bytext = {}
    for (oid, lt), tags in bycard.items():
        bytext.setdefault(lt, []).append((str(oid), tags))
    groups = sorted(bytext.items())
    random.shuffle(groups)
    cut = int(len(groups) * TAG_TEST_FRACTION)
    test, train = groups[:cut], groups[cut:]

    pos = []
    for lt, cards in train:
        #one positive per (line, tag) however many cards print that line, the
        #lesson being about the sentence
        for t in sorted(set().union(*(tags for _, tags in cards))):
            pos.append((lt, tag_text(t), "line/tag"))
    #the test side stays one row per CARD, tags unmerged: two cards printing the
    #same line can carry different tags, and merging them would invent
    #supervision no human typed. the oracle_id is what keeps a row traceable back
    #to its line_tags rows, the text being ambiguous here by definition
    held = [{"oracle_id": oid, "line": lt, "tags": sorted(tags)}
            for lt, cards in test for oid, tags in cards]
    print("  " + str(len(groups)) + " distinct single-line texts over "
          + str(len(bycard)) + " cards, split " + str(len(train)) + " train / "
          + str(len(test)) + " test")
    trips = mine_sibling_negatives(conn, train, keep, tag_text)
    return pos, held, scores, trips


#how many triplets one line may contribute. a line carrying five tags with five
#siblings each would otherwise donate 25 rows and drown out lines with one
SIBS_PER_LINE = 4

#a sibling pair is only a real either/or if the two rarely share a card. above
#this the family is overlapping facets rather than a partition (removal-bounce
#sits with spot-removal on 87% of its cards, draw-engine with
#repeatable-pure-draw on 96%), so a card typed with one and not the other is
#decent odds of being an untyped gap and "this line is not spot-removal" would be
#false as often as not. 15.2% of unfiltered triplets come from pairs above 10%
SIB_COOCCUR = 0.10


def mine_sibling_negatives(conn, train, keep, tag_text):
    #(line, its tag, a sibling tag it does not have). siblings share a parent in
    #tagger's tree, so they are the near misses most in need of separating, and a
    #tagger choosing between children of one parent picks the right child: the
    #absence of a sibling is a DECISION rather than a gap.
    #
    #two exceptions, both filtered below:
    #  - the tree can contradict the negative. a card typed with a grandchild
    #    inherits the sibling (mill-any carries mill-opponent), 2.7% of triplets,
    #    so the exclusion set is every tag carried, typed or inherited
    #  - hub families overlap instead of partitioning, see SIB_COOCCUR
    #
    #only TRAINABLE siblings count: teaching "this line is not X" for an X the
    #model never learns to recognise spends capacity on nothing
    kids = {}
    for tag, parents in conn.execute("SELECT tag, parents FROM tags"):
        for p in (parents or ()):
            kids.setdefault(p, set()).add(tag)
    sibs = {}
    for children in kids.values():
        for c in children:
            if c in keep:
                sibs.setdefault(c, set()).update((children - {c}) & keep)

    #inheritance included, and checked against instead of the typed trainable
    #view the positives use: a tag does not have to be trainable, or typed by a
    #human, to make "is not" a lie
    all_of = {}
    for lt, tag in conn.execute("""
        WITH one AS (SELECT oracle_id, min(line_text) AS lt FROM lines
                     WHERE NOT whole GROUP BY oracle_id HAVING count(*) = 1)
        SELECT o.lt, ct.tag FROM one o JOIN card_tags ct ON ct.oracle_id = o.oracle_id
    """):
        all_of.setdefault(lt, set()).add(tag)

    #over every typed card in the corpus, not just the single-line ones
    tagged = {}
    for oid, tag in conn.execute("SELECT oracle_id, tag FROM card_tags WHERE NOT inherited"):
        tagged.setdefault(oid, set()).add(tag)
    count, co = {}, {}
    for tags in tagged.values():
        for t in tags:
            count[t] = count.get(t, 0) + 1
            for s in sibs.get(t, ()):
                if s in tags:
                    co[(t, s)] = co.get((t, s), 0) + 1

    out = []
    dropped_co = 0
    for lt, cards in train:
        mine = set().union(*(tags for _, tags in cards))
        carried = all_of.get(lt, mine)
        picked = []
        for t in sorted(mine):
            for s in sorted(sibs.get(t, set()) - carried):
                if co.get((t, s), 0) / max(count.get(t, 1), 1) > SIB_COOCCUR:
                    dropped_co += 1
                    continue
                picked.append((lt, tag_text(t), tag_text(s), "sibling tag"))
        random.shuffle(picked)
        out.extend(picked[:SIBS_PER_LINE])
    random.shuffle(out)
    print("  " + str(len(out)) + " sibling triplets over "
          + str(len(sibs)) + " tags with a trainable sibling ("
          + str(dropped_co) + " candidates dropped for co-occurrence over "
          + str(SIB_COOCCUR) + ")")
    return out


def pairs_exam(db_url):
    #the anchor's line is quoted in the file, the other card only named
    from exam_pairs import parse_reports, PAIRS_MD
    entries = parse_reports(PAIRS_MD)
    held = set()
    named = set()
    for section, anchor_name, anchor_line, other_name in entries:
        held.add(clean_line(anchor_line, anchor_name))
        named.add(anchor_name)
        named.add(other_name)
    import psycopg
    conn = psycopg.connect(db_url)
    rows = conn.execute("""
        SELECT l.line_text FROM lines l
        JOIN cards c ON c.oracle_id = l.oracle_id
        WHERE NOT l.whole AND c.name = ANY(%s)
    """, (sorted(named),)).fetchall()
    conn.close()
    for r in rows:
        held.add(r[0])
    print("holding out " + str(len(held)) + " lines from " + str(len(entries))
          + " exam_pairs.md entries across " + str(len(named)) + " cards")
    return held


def main():
    db_url = find_db_url()
    if not db_url:
        print("needs DATABASE_URL, tagger's labels are only in the database")
        sys.exit(1)

    #the exam stays out of the textbook
    exam = set()
    for num, name, anchor, pos, neg in TRIPLETS:
        exam.add(clean_line(anchor[1], anchor[0]))
        for card, ls in (pos, neg):
            for l in ls:
                exam.add(clean_line(l, card))
    exam |= pairs_exam(db_url)

    os.makedirs(DATA_DIR, exist_ok=True)

    def dump(name, rows, keys):
        path = os.path.join(DATA_DIR, name)
        with open(path, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(dict(zip(keys, row)), ensure_ascii=False) + "\n")
        print("wrote " + str(len(rows)) + " -> " + path)

    print("mining line -> tag pairs (tagger's own labelling)...")
    import psycopg
    from pgvector.psycopg import register_vector
    conn = psycopg.connect(db_url)
    register_vector(conn)
    tag_pos, tag_held, tag_scores, tag_trips = mine_tag_pairs(conn, exam)
    conn.close()
    dump("train_tag_pairs.jsonl", tag_pos, ["anchor", "positive", "why"])
    dump("train_tag_triplets.jsonl", tag_trips, ["anchor", "positive", "negative", "why"])
    path = os.path.join(DATA_DIR, "tag_testset.jsonl")
    with open(path, "w", encoding="utf-8") as f:
        for row in tag_held:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print("wrote " + str(len(tag_held)) + " held out cards -> " + path)

    #written down rather than recomputed by whoever needs it next: exam_tags
    #reads it to know which tags a model is even being asked to predict, and
    #two callers agreeing beats two AUC passes quietly disagreeing
    path = os.path.join(DATA_DIR, "tag_learnability.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"threshold": LEARNABLE_AUC,
                   "model": "the vectors in the database at generation time",
                   "auc": {t: round(a, 4) for t, a in sorted(tag_scores.items())}}, f, indent=1)
    print("wrote " + str(len(tag_scores)) + " tag auc scores -> " + path)


if __name__ == "__main__":
    main()
