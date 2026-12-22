import os

import numpy as np

from autotag_data import DATA

CHIPS_LOW, CHIPS_HIGH = 2, 10


def rule_plan(d, c):
    #the rule that failed, kept to compare against
    out = {}
    for q in d.card_lines[c]:
        idx, _ = d.neighbours(q, 200)
        hits = {}
        for j in idx:
            for t in d.line_tags.get(int(j), ()):
                hits[t] = hits.get(t, 0) + 1
        for t, h in hits.items():
            lift = (h / len(idx)) / (max(d.card_count[t], 1) / d.n_cards_total)
            if lift >= 1.5:
                out[t] = max(out.get(t, 0), lift)
    return out


#the power makes a near copy outvote a loose match
SHARE_K = 10
SHARE_POWER = 16

#a card short of chips reaches down to CHIP_FLOOR
CHIP_BAR = 0.40
CHIP_FLOOR = 0.15

PROBE_SHARE = 0.7

#needs the type line, which typed text lacks. not in make_tagreview.md, which would stop training on it
UNSEEN = {"single-target-instant-sorcery"}

_probe = {}


def banned(d):
    if "ban" not in _probe:
        from make_tagreview import read_verdicts
        _probe["ban"] = {d.tag_of[t] for t, v in read_verdicts().items()
                         if v in ("card", "junk") and t in d.tag_of}
        _probe["ban"] |= {d.tag_of[t] for t in UNSEEN if t in d.tag_of}
    return _probe["ban"]


def share_scores(d, c):
    best = {}
    for q in d.card_lines[c]:
        idx, sim = d.neighbours(q, SHARE_K)
        w = np.maximum(sim, 0.0) ** SHARE_POWER
        total = float(w.sum()) or 1.0
        acc = {}
        for j, x in zip(idx, w):
            for t in d.line_tags.get(int(j), ()):
                acc[t] = acc.get(t, 0.0) + x
        for t, a in acc.items():
            if a / total > best.get(t, 0.0):
                best[t] = a / total
    return best


def probe_scores(d, c):
    #predicted by the half this card is not in
    if "idx" not in _probe:
        z = np.load(os.path.join(DATA, "probe_crossfit.npz"))
        _probe["idx"], _probe["p"] = z["idx"].astype(np.int64), z["p"].astype(np.float32)
    best = {}
    for q in d.card_lines[c]:
        for t, p in zip(_probe["idx"][q], _probe["p"][q]):
            if p > best.get(int(t), 0.0):
                best[int(t)] = float(p)
    return best


def chips(d, scores):
    ban = banned(d)
    ranked = sorted(((s, t) for t, s in scores.items() if t not in ban), reverse=True)
    keep = [(s, t) for s, t in ranked if s >= CHIP_BAR][:CHIPS_HIGH]
    if len(keep) < CHIPS_LOW:
        keep = [(s, t) for s, t in ranked if s >= CHIP_FLOOR][:CHIPS_LOW] or keep
    return {t: s for s, t in keep}


def rule_share(d, c):
    return chips(d, share_scores(d, c))


def rule_probe(d, c):
    return chips(d, probe_scores(d, c))


def both_scores(d, c):
    ps, ss = probe_scores(d, c), share_scores(d, c)
    return {t: PROBE_SHARE * ps.get(t, 0.0) + (1 - PROBE_SHARE) * ss.get(t, 0.0)
            for t in set(ps) | set(ss)}


def rule_both(d, c):
    return chips(d, both_scores(d, c))


RULES = {"plan": rule_plan, "share": rule_share, "probe": rule_probe, "both": rule_both}
