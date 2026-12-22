#would the type line improve the chips? both answers are written to out/

import os
import statistics as st

from autotag_data import HERE
from autotag_marks import read_marks
from autotag_rules import both_scores, chips

#in reading order: an Artifact Creature is a creature
TYPES = ("Land", "Creature", "Instant", "Sorcery", "Artifact", "Enchantment", "Planeswalker", "Battle")


def card_type(d, c):
    head = (d.type_line[c] or "").split("//")[0]
    for t in TYPES:
        if t in head:
            return t
    return "other"


def typeline_report(d, rule):
    kind = {c: card_type(d, c) for c in range(len(d.card_ids))}
    carry = {}
    for c, ts in d.rolled.items():
        for t in ts:
            carry.setdefault(t, {}).setdefault(kind[c], 0)
            carry[t][kind[c]] += 1
    dealt, right = {}, {}
    cards = [c for c in d.population if d.half(c) == "dev"]
    for i, c in enumerate(cards):
        for t in rule(d, c):
            dealt.setdefault(t, {}).setdefault(kind[c], 0)
            dealt[t][kind[c]] += 1
            if t in d.rolled[c]:
                right.setdefault(t, {}).setdefault(kind[c], 0)
                right[t][kind[c]] += 1
        if i % 2000 == 0:
            print("  %d/%d" % (i, len(cards)))
    rows = []
    for t, per in dealt.items():
        n = sum(per.values())
        if n < 20:
            continue
        mine = right.get(t, {})
        held = carry.get(t, {})
        total = sum(held.values()) or 1
        off = sum(v for k, v in per.items() if held.get(k, 0) / total < 0.02)
        rows.append((off / n, t, n, sum(mine.values()) / n, per, mine, held, total))
    out = ["what share of each tag's chips land on a card type the tag hardly ever appears on.",
           "dev half, " + str(len(cards)) + " cards, " + str(len(rows)) + " tags with 20 chips or more.", ""]
    for off, t, n, prec, per, mine, held, total in sorted(rows, reverse=True)[:80]:
        out.append("%-38s %4d chips  %3.0f%% right  off-type %3.0f%%" % (d.tags[t], n, 100 * prec, 100 * off))
        out.append("    chips by type:  " + "  ".join(
            "%s %d/%d" % (k, mine.get(k, 0), per[k]) for k in TYPES + ("other",) if per.get(k)))
        out.append("    really on:      " + "  ".join(
            "%s %d%%" % (k, round(100 * held[k] / total)) for k in TYPES + ("other",)
            if held.get(k, 0) / total >= 0.02))
    path = os.path.join(HERE, "out", "autotag_typeline.txt")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    print("wrote " + path)


TYPE_FLOOR = 0.005


def typefilter_report(d):
    #the shares leave the test half out, so no card votes on its own chips
    kind = {c: card_type(d, c) for c in range(len(d.card_ids))}
    counts = {}
    for c, ts in d.rolled.items():
        if d.half(c) == "test":
            continue
        for t in ts:
            counts.setdefault(t, {}).setdefault(kind[c], 0)
            counts[t][kind[c]] += 1
    shares = {t: {k: n / sum(per.values()) for k, n in per.items()} for t, per in counts.items()}

    everything = TYPES + ("other",)
    group = {"eight": {k: k for k in everything},
             "land": {k: k == "Land" for k in everything},
             "creature": {k: k == "Creature" for k in everything},
             "spell": {k: k in ("Instant", "Sorcery") for k in everything},
             "lcso": {k: k if k in ("Land", "Creature") else
                      "spell" if k in ("Instant", "Sorcery") else "other" for k in everything}}

    def share(t, c, arm):
        #a tag with no count is too new to have been counted
        if t not in shares or (arm == "eight" and kind[c] == "other"):
            return 1.0
        mine = group[arm][kind[c]]
        return sum(v for k, v in shares[t].items() if group[arm][k] == mine)

    arms = ("none",) + tuple(group)

    def dealt(c, scores):
        return {arm: set(chips(d, scores if arm == "none" else
                               {t: s for t, s in scores.items() if share(t, c, arm) >= TYPE_FLOOR}))
                for arm in arms}

    cards = [c for c in d.population if d.half(c) == "test" and not d.twin[c]]
    got = {}
    for i, c in enumerate(cards):
        got[c] = dealt(c, both_scores(d, c))
        if i % 2000 == 0:
            print("  %d/%d" % (i, len(cards)))

    out = ["a type line filter, TYPE_FLOOR %g, rule_both on the test half: %d non-twin cards."
           % (TYPE_FLOOR, len(cards)),
           "right and wrong are against tagger, ancestors counted, as the exam counts precision.", ""]
    prec = {}
    out.append("%-8s %7s %6s %7s %7s" % ("arm", "chips", "mean", "prec", "micro"))
    for arm in arms:
        n = [len(got[c][arm]) for c in cards]
        hit = [len(got[c][arm] & d.rolled[c]) for c in cards]
        prec[arm] = st.mean([h / k for h, k in zip(hit, n) if k])
        out.append("%-8s %7d %6.2f %6.2f%% %6.2f%%" % (arm, sum(n), st.mean(n), 100 * prec[arm],
                                                      100 * sum(hit) / max(sum(n), 1)))
    out.append("")

    removed = {}
    for arm in arms[1:]:
        removed[arm] = [(c, t) for c in cards for t in got[c]["none"] - got[c][arm] - d.rolled[c]]
    for arm in arms[1:]:
        right_out = sum(len((got[c]["none"] - got[c][arm]) & d.rolled[c]) for c in cards)
        back_right = sum(len((got[c][arm] - got[c]["none"]) & d.rolled[c]) for c in cards)
        back_wrong = sum(len(got[c][arm] - got[c]["none"] - d.rolled[c]) for c in cards)
        by = {}
        for c, _ in removed[arm]:
            by[kind[c]] = by.get(kind[c], 0) + 1
        out.append("%s against none: removed %d wrong, %d right. put back %d right, %d wrong. precision %+.2f points"
                   % (arm, len(removed[arm]), right_out, back_right, back_wrong, 100 * (prec[arm] - prec["none"])))
        out.append("    wrong removed by card type: " + "  ".join(
            "%s %d" % (k, by[k]) for k in everything if by.get(k)))
        out.append("    catches %.0f%% of the wrong chips eight types removes"
                   % (100 * len(set(removed[arm]) & set(removed["eight"])) / max(len(removed["eight"]), 1)))
    out.append("")

    eight, land = set(removed["eight"]), set(removed["land"])
    caught = len(eight & land) / max(len(eight), 1)
    gap = 100 * (prec["land"] - prec["eight"])
    out.append("land / non-land removes %d of the %d wrong chips eight types removes (%.0f%%), and %d eight types does not"
               % (len(eight & land), len(eight), 100 * caught, len(land - eight)))
    out.append("precision land %+.2f points against eight types" % gap)
    missed = {}
    for c, t in eight - land:
        missed[kind[c]] = missed.get(kind[c], 0) + 1
    out.append("    eight types' removals land / non-land misses, by card type: " + "  ".join(
        "%s %d" % (k, missed[k]) for k in TYPES + ("other",) if missed.get(k)))
    gain = 100 * (prec["eight"] - prec["none"])
    out.append("PASS: land / non-land replaces the eight types" if caught >= 0.8 and gap >= -0.5 else
               "FAIL: land / non-land falls short of the eight types")
    if gain < 0.5:
        out.append("the eight types gain %.2f points over no type, under 0.5: any type input earns little" % gain)
    out.append("")

    marks, _, _ = read_marks(d)
    out.append("the %d hand-marked cards: marked-wrong chips, and marked-right chips, each arm removes" % len(marks))
    for arm in arms[1:]:
        wrong_gone, right_gone = [], []
        for c, wrong in marks:
            dealt_c = dealt(c, both_scores(d, c))
            gone = dealt_c["none"] - dealt_c[arm]
            wrong_gone += [d.names[c] + " " + d.tags[t] for t in gone & wrong]
            right_gone += [d.names[c] + " " + d.tags[t] for t in gone - wrong]
        out.append("  %s: wrong %d (%s)" % (arm, len(wrong_gone), ", ".join(wrong_gone) or "none"))
        out.append("  %s: right %d (%s)" % (arm, len(right_gone), ", ".join(right_gone) or "none"))

    path = os.path.join(HERE, "out", "autotag_typefilter.txt")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    print("\n".join(out))
    print("wrote " + path)
