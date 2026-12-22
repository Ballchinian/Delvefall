import math

#fitted by hand to eight judged pairs, over the rolled up vectors ingest/tags.py builds
CONCEPT_CALIBRATION = [(0.0, 0), (0.13, 35), (0.26, 55), (0.45, 70), (0.59, 82), (0.68, 90), (1.0, 100)]

#belongs to the live model: a new one needs its anchors fitted again
MECH_CALIBRATION = [(0.0, 0), (0.30, 30), (0.42, 45), (0.62, 65), (0.76, 80), (0.90, 92), (1.0, 100)]


def to_percent(raw, anchors):
    raw = max(0.0, min(1.0, raw))
    for (x0, y0), (x1, y1) in zip(anchors, anchors[1:]):
        if raw <= x1:
            return round(y0 + (y1 - y0) * (raw - x0) / (x1 - x0))
    return 100


def to_raw(pct, anchors):
    pct = max(0, min(100, pct))
    for (x0, y0), (x1, y1) in zip(anchors, anchors[1:]):
        if pct <= y1:
            return x0 + (x1 - x0) * (pct - y0) / (y1 - y0)
    return 1.0


#no penalty up to 5 cards: a line on two cards is a functional reprint, the best match there is
def line_weight(count):
    if count <= 5:
        return 1.0
    return 1.0 / (1.0 + math.log10(count / 5.0))
