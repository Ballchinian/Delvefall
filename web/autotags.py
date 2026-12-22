#a port of rule_both in training/exam_autotags.py: the precision was measured there, so change both
PROBE_SHARE = 0.7

SHARE_K = 10
SHARE_POWER = 16

#the exam only kept each line's top 60, so this does too
PROBE_KEEP = 60

CHIP_BAR = 0.40
CHIP_FLOOR = 0.15
CHIPS_LOW, CHIPS_HIGH = 2, 10


def share_scores(per_line):
    best = {}
    for neighbours in per_line:
        weights = [max(sim, 0.0) ** SHARE_POWER for sim, _ in neighbours]
        total = sum(weights) or 1.0
        carried = {}
        for weight, (_, tags) in zip(weights, neighbours):
            for tag in tags:
                carried[tag] = carried.get(tag, 0.0) + weight
        for tag, got in carried.items():
            if got / total > best.get(tag, 0.0):
                best[tag] = got / total
    return best


def probe_scores(per_line):
    best = {}
    for scores in per_line:
        for tag, p in sorted(scores.items(), key=lambda kv: -kv[1])[:PROBE_KEEP]:
            if p > best.get(tag, 0.0):
                best[tag] = p
    return best


def blend(probe, share):
    #a tag with no probe tops out below CHIP_BAR, so it only arrives through the floor
    return {tag: PROBE_SHARE * probe.get(tag, 0.0) + (1 - PROBE_SHARE) * share.get(tag, 0.0)
            for tag in set(probe) | set(share)}


def chips(scores, banned=()):
    #banned tags go before ranking, so they cannot take a slot
    banned = set(banned)
    ranked = [(score, tag) for tag, score in scores.items() if tag not in banned]
    ranked.sort(key=lambda st: (-st[0], st[1]))

    keep = [(s, t) for s, t in ranked if s >= CHIP_BAR][:CHIPS_HIGH]
    if len(keep) < CHIPS_LOW:
        keep = [(s, t) for s, t in ranked if s >= CHIP_FLOOR][:CHIPS_LOW] or keep
    return {t: s for s, t in keep}
