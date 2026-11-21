"""Numeric scale arithmetic: axis ticks, resampling, and percentiles.

Deliberately free of any terminal knowledge, dealing in values rather than cells, so a chart can be
tested on the numbers it labels without painting it (M23).
"""

from __future__ import annotations


def nice_step(v):
    import math
    if v <= 0:
        return 1
    mag = 10 ** math.floor(math.log10(v))
    for s in (1, 2, 2.5, 5, 10):
        if v <= s * mag:
            return s * mag
    return 10 * mag


def axis_scale(hi, nt):
    """A top and a step that make every tick label round.

    Picking ticks at round *rows* gives labels like 291k; picking a round *step*
    and deriving the rows from it gives 300k. The labels are what people read.
    """
    import math
    if hi <= 0:
        return float(nt), 1.0
    raw = hi / nt
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 7, 8, 9, 10):
        step = m * mag
        if step * nt >= hi:
            return step * nt, step
    step = 10 * mag
    return step * nt, step


def nice_max(v):
    """Round an axis maximum up to 1/2/2.5/5 x 10^n so the tick labels are round."""
    if v <= 0:
        return 1
    import math
    mag = 10 ** math.floor(math.log10(v))
    for step in (1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if v <= step * mag:
            return step * mag
    return 10 * mag


def resample(data, n, mode="mean"):
    """Bucket samples into n columns, right-anchored.

    ``None`` means "no data that old" and renders as blank: a two-minute session
    must not be shown a flat line it never produced.

    ``mode="mean"`` is what an area chart wants: taking the worst sample in every
    bucket lifts each column to its own local peak, and a smooth series then draws
    as a staircase of plateaus instead of a profile. ``mode="max"`` stays available
    for a series where the column *is* the worst case (latency, queue depth).
    """
    if n <= 0:
        return []
    if len(data) < n:
        return [None] * (n - len(data)) + list(data)
    step = len(data) / n
    out = []
    for i in range(n):
        lo = int(i * step)
        bucket = data[lo:max(int((i + 1) * step), lo + 1)]
        out.append(max(bucket) if mode == "max" else sum(bucket) / len(bucket))
    return out


def percentile(values, p):
    """Nearest-rank percentile, so a single outlier cannot set a chart's scale."""
    vs = sorted(values)
    if not vs:
        return 0.0
    import math
    return vs[min(len(vs) - 1, max(0, math.ceil(p / 100.0 * len(vs)) - 1))]
