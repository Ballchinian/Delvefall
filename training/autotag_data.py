#the frozen cards, lines and tags in tagdata/, with each line's nearest neighbours

import os
import json
import time
import hashlib

import numpy as np
import scipy.sparse as sp

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "tagdata")

#the search's LIMIT
K = 400

#copies of web/ and ingest/tags.py, because importing web/ needs a database
BLEND = 0.5
UNIQUE_NOISE = 1e-6
INHERITED_WEIGHT = 0.5
TWIN = 0.9999


def unit(m):
    return m / np.maximum(np.linalg.norm(m, axis=-1, keepdims=True), 1e-12)


def line_weight(count):
    if count <= 5:
        return 1.0
    return 1.0 / (1.0 + np.log10(count / 5.0))


class Data:
    def __init__(self):
        t0 = time.time()
        read = lambda name: json.load(open(os.path.join(DATA, name + ".json"), encoding="utf-8"))
        meta = read("meta")
        self.mech_cal = json.loads(meta["mech_calibration"])
        self.concept_cal = json.loads(meta["concept_calibration"])

        cards = read("cards")
        self.card_ids = cards["oracle_id"]
        self.card_of = {oid: i for i, oid in enumerate(self.card_ids)}
        self.names = cards["name"]
        self.text = cards["oracle_text"]
        self.type_line = cards["type_line"]
        self.legal = np.array(cards["legal_commander"], dtype=bool)
        self.uniq = np.array([np.nan if u is None else u for u in cards["uniqueness"]], dtype=np.float64)
        self.cu = np.array([np.nan if u is None else u for u in cards["concept_uniqueness"]], dtype=np.float64)
        n_cards = len(self.card_ids)

        lines = read("lines")
        self.emb = unit(np.load(os.path.join(DATA, "embeddings.npy")))
        self.line_ids = lines["id"]
        self.line_text = lines["line_text"]
        self.owner = np.array([self.card_of[o] for o in lines["oracle_id"]], dtype=np.int32)
        self.nn_sim = np.array([np.nan if s is None else s for s in lines["nn_sim"]], dtype=np.float32)
        self.card_lines = {}
        for i, c in enumerate(self.owner):
            self.card_lines.setdefault(int(c), []).append(i)
        stats = read("line_stats")
        count = dict(zip(stats["line_text"], stats["count"]))
        self.weight = np.array([line_weight(count.get(t, 1)) for t in self.line_text], dtype=np.float32)

        tags = read("tags")
        self.tags = tags["tag"]
        self.tag_of = {t: i for i, t in enumerate(self.tags)}
        self.idf = np.array(tags["idf"], dtype=np.float64)
        self.card_count = np.array(tags["card_count"], dtype=np.int64)
        self.description = tags["description"]
        self.parents = [[self.tag_of[p] for p in ps if p in self.tag_of] for ps in tags["parents"]]
        self.n_cards_total = n_cards
        self._anc = {}

        ct = read("card_tags")
        self.typed = {}
        self.rolled = {}
        rows, cols, vals = [], [], []
        for oid, tag, inherited, w in zip(ct["oracle_id"], ct["tag"], ct["inherited"], ct["weight"]):
            c = self.card_of.get(oid)
            t = self.tag_of.get(tag)
            if c is None or t is None:
                continue
            self.rolled.setdefault(c, set()).add(t)
            if not inherited:
                self.typed.setdefault(c, set()).add(t)
            rows.append(c)
            cols.append(t)
            vals.append(w)
        m = sp.csr_matrix((np.array(vals, dtype=np.float64), (rows, cols)), shape=(n_cards, len(self.tags)))
        norms = np.sqrt(np.asarray(m.multiply(m).sum(axis=1)).ravel())
        norms[norms == 0] = 1.0
        self.card_vecs = sp.diags(1.0 / norms) @ m

        lt = read("line_tags")
        row_of_line = {lid: i for i, lid in enumerate(self.line_ids)}
        self.line_tags = {}
        for lid, tag in zip(lt["line_id"], lt["tag"]):
            i = row_of_line.get(lid)
            t = self.tag_of.get(tag)
            if i is not None and t is not None:
                self.line_tags.setdefault(i, set()).add(t)

        pool = self.legal & ~np.isnan(self.uniq)
        u = self.uniq[pool]
        b = np.where(np.isnan(self.cu[pool]), u, (1 - BLEND) * u + BLEND * np.nan_to_num(self.cu[pool]))
        self.pool_rules = np.sort(np.where(u < UNIQUE_NOISE, 0.0, u))
        self.pool_blend = np.sort(np.where(b < UNIQUE_NOISE, 0.0, b))

        self.population = [c for c in range(n_cards)
                           if self.legal[c] and self.typed.get(c) and c in self.card_lines]
        self.twin = {c: bool(np.all(self.nn_sim[self.card_lines[c]] >= TWIN)) for c in self.population}
        self.load_neighbours()
        print("loaded in %.0fs: %d lines, %d cards, %d tags, %d examined"
              % (time.time() - t0, len(self.line_ids), n_cards, len(self.tags), len(self.population)))

    def half(self, c):
        return "dev" if int(hashlib.md5(self.card_ids[c].encode()).hexdigest(), 16) % 2 == 0 else "test"

    def load_neighbours(self):
        path = os.path.join(DATA, "neighbours_%d_%d.npz" % (K, len(self.line_ids)))
        want = sorted(i for c in self.population for i in self.card_lines[c])
        if os.path.exists(path):
            z = np.load(path)
            self.nb_row = {int(i): r for r, i in enumerate(z["lines"])}
            self.nb_idx, self.nb_sim = z["idx"], z["sim"]
            return
        print("neighbours for %d lines, once..." % len(want))
        idx = np.zeros((len(want), K), dtype=np.int32)
        sim = np.zeros((len(want), K), dtype=np.float32)
        block = 512
        t0 = time.time()
        for s in range(0, len(want), block):
            rows = want[s:s + block]
            sims = self.emb[rows] @ self.emb.T
            for r, i in enumerate(rows):
                sims[r, self.card_lines[int(self.owner[i])]] = -2.0
            part = np.argpartition(sims, -K, axis=1)[:, -K:]
            vals = np.take_along_axis(sims, part, axis=1)
            order = np.argsort(-vals, axis=1)
            idx[s:s + len(rows)] = np.take_along_axis(part, order, axis=1)
            sim[s:s + len(rows)] = np.take_along_axis(vals, order, axis=1)
            if s % (block * 10) == 0:
                print("  %d  %.0fs" % (s, time.time() - t0))
        np.savez(path, lines=np.array(want, dtype=np.int32), idx=idx, sim=sim)
        self.nb_row = {i: r for r, i in enumerate(want)}
        self.nb_idx, self.nb_sim = idx, sim

    def neighbours(self, line, k=K):
        r = self.nb_row[line]
        return self.nb_idx[r, :k], self.nb_sim[r, :k]

    def ancestors(self, t):
        if t in self._anc:
            return self._anc[t]
        out = {t}
        self._anc[t] = out
        for p in self.parents[t]:
            out |= self.ancestors(p)
        return out

    def anchor(self, direct):
        w = {}
        for t in direct:
            for a in self.ancestors(t):
                if a not in direct:
                    w[a] = self.idf[a] * INHERITED_WEIGHT
        for t in direct:
            w[t] = self.idf[t]
        vec = np.zeros(len(self.tags))
        for t, x in w.items():
            vec[t] = x
        n = np.linalg.norm(vec)
        return vec / n if n > 0 else None
