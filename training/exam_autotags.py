#the dev half is for tuning, the test half for the final numbers only

import os
import sys
import time
import argparse
import statistics as st

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from autotag_data import BLEND, UNIQUE_NOISE, Data
from autotag_marks import score_marks, write_marks
from autotag_rules import CHIPS_HIGH, CHIPS_LOW, RULES
from autotag_typeline import typefilter_report, typeline_report

#copies of web/, because importing it needs a database
TIER_CUT = 70
CONCEPT_LIMIT = 300
TOP = 20


def display(points, raw):
    xs = np.array([p[0] for p in points])
    ys = np.array([p[1] for p in points])
    return np.rint(np.interp(np.clip(raw, 0.0, 1.0), xs, ys))


def raw_gate(points, pct):
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return float(np.interp(pct, ys, xs))


def standing(pool, x):
    x = x if x >= UNIQUE_NOISE else 0.0
    below = int(np.searchsorted(pool, x, side="left"))
    return (1000 * below // len(pool)) / 10


class Lists:
    def __init__(self, d, c):
        self.d = d
        self.c = c
        owners, scores, sims = [], [], []
        for q in d.card_lines[c]:
            idx, sim = d.neighbours(q)
            owners.append(d.owner[idx])
            scores.append(sim * d.weight[q])
            sims.append(sim)
        owners = np.concatenate(owners)
        scores = np.concatenate(scores)
        sims = np.concatenate(sims)
        order = np.lexsort((-sims, -scores))
        owners, scores, sims = owners[order], scores[order], sims[order]
        _, first = np.unique(owners, return_index=True)
        first = np.sort(first)
        self.mech_owner = owners[first]
        self.mech_pct = display(d.mech_cal, sims[first])

    def rules_only(self):
        keep = self.mech_pct >= TIER_CUT
        return list(self.mech_owner[keep][:TOP]), dict(zip(self.mech_owner, self.mech_pct))

    def blended(self, vec):
        d = self.d
        raw = d.card_vecs @ vec
        raw[self.c] = -np.inf
        gate = raw_gate(d.concept_cal, TIER_CUT)
        near = np.argsort(-raw, kind="stable")[:CONCEPT_LIMIT]
        near = [int(o) for o in near if raw[o] >= gate]
        have = set(int(o) for o in self.mech_owner)
        entries = [(int(o), p) for o, p in zip(self.mech_owner, self.mech_pct)]
        entries += [(o, 0.0) for o in near if o not in have]
        conc = display(d.concept_cal, np.array([max(raw[o], 0.0) for o, _ in entries]))
        score = (1 - BLEND) * np.array([p for _, p in entries]) + BLEND * conc
        order = np.argsort(-score, kind="stable")
        strong = [entries[i][0] for i in order if np.rint(score[i]) >= TIER_CUT]
        return strong[:TOP], {entries[i][0]: np.rint(score[i]) for i in range(len(entries))}


def evaluate(d, rule, half, limit=None, show=0, quiet=False, cards=None):
    cards = cards if cards is not None else [c for c in d.population if d.half(c) == half]
    if limit:
        cards = cards[::max(1, len(cards) // limit)][:limit]
    rows = {"new": [], "twin": []}
    spent = 0.0
    shown = 0
    for c in cards:
        t0 = time.perf_counter()
        picked = rule(d, c)
        spent += time.perf_counter() - t0
        got = set(picked)
        typed, rolled = d.typed[c], d.rolled[c]
        r = {"n": len(got), "hit": len(got & rolled), "typed_hit": len(got & typed), "typed": len(typed)}

        truth_vec = d.card_vecs[c].toarray().ravel()
        vec = d.anchor(got) if got else None
        u = d.uniq[c]
        truth_pct = standing(d.pool_blend, (1 - BLEND) * u + BLEND * d.cu[c])
        r["base_gap"] = abs(standing(d.pool_rules, u) - truth_pct)
        if vec is not None:
            raw = d.card_vecs @ vec
            raw[c] = -np.inf
            cu = 1 - raw.max()
            r["cu_err"] = cu - d.cu[c]
            r["gap"] = abs(standing(d.pool_blend, (1 - BLEND) * u + BLEND * cu) - truth_pct)
        else:
            r["gap"] = r["base_gap"]

        lists = Lists(d, c)
        human, hpct = lists.blended(truth_vec)
        if human:
            base, _ = lists.rules_only()
            r["base_overlap"] = len(set(base) & set(human)) / len(human)
            if vec is not None:
                mine, mpct = lists.blended(vec)
                r["overlap"] = len(set(mine) & set(human)) / len(human)
                r["badge"] = [abs(mpct.get(o, 0) - hpct[o]) for o in human if o in mpct]
            else:
                r["overlap"] = r["base_overlap"]
        rows["twin" if d.twin[c] else "new"].append(r)

        if shown < show and not d.twin[c]:
            shown += 1
            print("\n== " + d.names[c] + "   " + (d.type_line[c] or ""))
            for q in d.card_lines[c]:
                print("   | " + d.line_text[q])
            print("   human: " + ", ".join(sorted(d.tags[t] for t in typed)))
            print("   chips: " + ", ".join(
                d.tags[t] + ("" if t in rolled else " (x)")
                for t in sorted(got, key=lambda t: -picked[t])))
    rows["ms"] = 1000 * spent / max(len(cards), 1)
    if not quiet:
        report(rows, spent / max(len(cards), 1))
    return rows


def summarize(R):
    def q(xs, p):
        return float(np.percentile(xs, p)) if xs else float("nan")

    def mean(xs):
        return st.mean(xs) if xs else float("nan")
    cu = [r["cu_err"] for r in R if "cu_err" in r]
    return {
        "cards": len(R),
        "chips": st.median([r["n"] for r in R]),
        "band": sum(1 for r in R if CHIPS_LOW <= r["n"] <= CHIPS_HIGH) / len(R),
        "none": sum(1 for r in R if not r["n"]) / len(R),
        "prec": mean([r["hit"] / r["n"] for r in R if r["n"]]),
        "micro": sum(r["hit"] for r in R) / max(sum(r["n"] for r in R), 1),
        "recall": mean([r["typed_hit"] / r["typed"] for r in R]),
        "cu_bias": mean(cu),
        "cu_err": st.median([abs(x) for x in cu]) if cu else float("nan"),
        "gap50": q([r["gap"] for r in R], 50),
        "gap90": q([r["gap"] for r in R], 90),
        "base50": q([r["base_gap"] for r in R], 50),
        "base90": q([r["base_gap"] for r in R], 90),
        "overlap": mean([r["overlap"] for r in R if "overlap" in r]),
        "base_overlap": mean([r["base_overlap"] for r in R if "base_overlap" in r]),
        "badge": st.median([b for r in R for b in r.get("badge", [])] or [float("nan")]),
    }


def report(rows, per_card):
    print()
    print("%-5s %6s %6s %6s %6s %6s %6s %6s %8s %8s %7s %7s %8s %8s"
          % ("", "cards", "chips", "2-10", "none", "prec", "micro", "recall", "cu bias", "cu |err|",
             "gap50", "gap90", "overlap", "badge"))
    for kind in ("new", "twin"):
        if not rows[kind]:
            continue
        s = summarize(rows[kind])
        print("%-5s %6d %6.1f %5.0f%% %5.0f%% %5.0f%% %5.0f%% %5.0f%% %+8.3f %8.3f %7.1f %7.1f %8.3f %8.1f"
              % (kind, s["cards"], s["chips"], 100 * s["band"], 100 * s["none"], 100 * s["prec"],
                 100 * s["micro"], 100 * s["recall"], s["cu_bias"], s["cu_err"], s["gap50"], s["gap90"],
                 s["overlap"], s["badge"]))
    s = summarize(rows["new"])
    print("rules text alone, new cards: gap50 %.1f  gap90 %.1f  overlap %.3f"
          % (s["base50"], s["base90"], s["base_overlap"]))
    print("rule time %.2fms a card" % (1000 * per_card))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rule", default="plan", choices=sorted(RULES))
    ap.add_argument("--half", default="dev", choices=["dev", "test"])
    ap.add_argument("--limit", type=int, default=None, help="an even sample of this many cards")
    ap.add_argument("--show", type=int, default=0, help="print this many cards with their chips")
    ap.add_argument("--write-marks", type=int, default=0, help="write that many test cards to mark by hand")
    ap.add_argument("--marks", action="store_true", help="score against the marked file instead")
    ap.add_argument("--typeline", action="store_true", help="write out/autotag_typeline.txt")
    ap.add_argument("--typefilter", action="store_true",
                    help="a type line filter, eight types against land / non-land: out/autotag_typefilter.txt")
    args = ap.parse_args()
    d = Data()
    if args.write_marks:
        write_marks(d, RULES[args.rule], args.write_marks)
    elif args.marks:
        score_marks(d, RULES[args.rule])
    elif args.typeline:
        typeline_report(d, RULES[args.rule])
    elif args.typefilter:
        typefilter_report(d)
    else:
        evaluate(d, RULES[args.rule], args.half, args.limit, args.show)


if __name__ == "__main__":
    main()
