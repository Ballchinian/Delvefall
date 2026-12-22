import os
import re

import numpy as np

import examfile

MARKS = "exam_autotags"


def marked_cards(d, rule, how_many, seed=11):
    #the same cards every run
    pool = sorted(c for c in d.population if d.half(c) == "test" and not d.twin[c])
    rng = np.random.default_rng(seed)
    picked = [pool[i] for i in rng.permutation(len(pool))[:how_many]]
    return [(c, rule(d, c)) for c in sorted(picked, key=lambda c: d.names[c])]


def write_marks(d, rule, how_many):
    #verdicts already in the file win
    old = {}
    if os.path.exists(examfile.path(MARKS)):
        for e in examfile.read(MARKS).get("Chips", []):
            old[e["fields"].get("Card", "")] = e["fields"].get("Wrong", "?")
    out = ["# Are these the right tags for this text?", "",
           "The chips `exam_autotags.py` infers for cards it never saw, for a person to judge.",
           "Read at runtime by that script's `--marks`.", "",
           "## Chips", "",
           "**Wrong:** lists only the chips that are wrong about what the card does. Empty or",
           "`(none)` means every chip is right, `?` means not judged yet and the card is not",
           "scored. Notes go in [square brackets] and are ignored. A chip that is true but tagger",
           "never typed it counts as RIGHT: this file is what precision against the community tags",
           "cannot see.", ""]
    for n, (c, chips) in enumerate(marked_cards(d, rule, how_many), 1):
        out.append("%d." % n)
        out.append("    **Card:** " + d.names[c])
        for q in d.card_lines[c]:
            out.append("    **Line:** `" + d.line_text[q] + "`")
        out.append("    **Chips:** " + ", ".join(sorted(d.tags[t] for t in chips)))
        out.append("    **Wrong:** " + old.get(d.names[c], "?"))
        out.append("")
    with open(examfile.path(MARKS), "w", encoding="utf-8") as f:
        f.write("\n".join(out))
    print("wrote " + examfile.path(MARKS) + ", %d cards" % how_many)


def read_marks(d):
    marks, unknown, unjudged = [], [], 0
    for e in examfile.read(MARKS).get("Chips", []):
        card = e["fields"].get("Card", "")
        mark = e["fields"].get("Wrong", "?").strip()
        if mark == "?" or card not in d.names:
            unjudged += 1
            continue
        wrong = set()
        #a name that is not a tag is a typo, which would score a wrong chip as right
        for part in re.sub(r"\[[^\]]*\]", "", mark).split(","):
            part = part.strip()
            if not part or part == "(none)":
                continue
            if part in d.tag_of:
                wrong.add(d.tag_of[part])
            else:
                unknown.append(card + ": " + part)
        marks.append((d.names.index(card), wrong))
    return marks, unjudged, unknown


def score_marks(d, rule):
    judged = tp = fp = 0
    tagger_tp = tagger_fp = 0
    gaps, called = [], []
    marks, unjudged, unknown = read_marks(d)
    for c, wrong in marks:
        card = d.names[c]
        chips = set(rule(d, c))
        judged += 1
        tp += len(chips - wrong)
        fp += len(chips & wrong)
        tagger_tp += len(chips & d.rolled[c])
        tagger_fp += len(chips - d.rolled[c])
        gaps += [d.tags[t] for t in chips - wrong - d.rolled[c]]
        called += [(card, d.tags[t]) for t in chips & wrong]
    if not judged:
        print("nothing judged yet in " + examfile.path(MARKS))
        return
    if unknown:
        print("NOT A TAG, so not counted: " + "; ".join(unknown))
    print("%d cards judged, %d not" % (judged, unjudged))
    print("precision as marked:  %.0f%% (%d right, %d wrong)" % (100 * tp / max(tp + fp, 1), tp, fp))
    print("precision by tagger:  %.0f%% (%d right, %d wrong)"
          % (100 * tagger_tp / max(tagger_tp + tagger_fp, 1), tagger_tp, tagger_fp))
    print("marked wrong: " + ", ".join(n + " " + t for n, t in called))
    print("%d chips are right but not on the card, so tagger missed them:" % len(gaps))
    print("  " + ", ".join(sorted(set(gaps))))
