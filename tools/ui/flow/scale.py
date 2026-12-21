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

    A bucket whose samples are all ``None`` comes back ``None`` rather than as zero. The left-hand
    padding is only half of the blank case: a live series is time-anchored, so a source that backed
    off or had not been polled yet leaves a gap in the *middle* of the data, and averaging a
    no-observation bucket into a number is how a chart invents an idle interval.
    """
    if n <= 0:
        return []
    if len(data) < n:
        return [None] * (n - len(data)) + list(data)
    step = len(data) / n
    out = []
    for i in range(n):
        lo = int(i * step)
        bucket = [value for value in data[lo:max(int((i + 1) * step), lo + 1)]
                  if value is not None]
        if not bucket:
            out.append(None)
        else:
            out.append(max(bucket) if mode == "max" else sum(bucket) / len(bucket))
    return out


def bucket(pairs, at, window, points):
    """Time-anchored resampling: the mean of every sample inside each column, right edge at ``at``.

    ``pairs`` is a sequence of ``(instant, value)`` on the same monotonic clock as ``at``. This is
    ``resample``'s job for data whose spacing is not guaranteed: ``resample`` divides by *index*,
    which is correct for a fixed-cadence array and quietly wrong for a polled one -- a thirty-second
    gap while a source backed off would be squeezed into the columns of a one-second poll, sliding
    the whole trace left of where it happened. Here a column owns ``window/points`` seconds, and a
    column with no sample in it is ``None``, which the chart already draws as blank rather than
    zero.
    """
    if points <= 0 or window <= 0:
        return []
    start = at - window
    width = window / points
    totals = [0.0] * points
    counts = [0] * points
    for instant, value in pairs:
        if value is None:
            # A figure that was never measured is not an observation of zero, and counting it as one
            # would both fill the column and pull its mean down.
            continue
        if not start <= instant <= at:
            continue
        index = min(int((instant - start) / width), points - 1)
        totals[index] += value
        counts[index] += 1
    return [None if not count else totals[index] / count
            for index, count in enumerate(counts)]


def percentile(values, p):
    """Nearest-rank percentile of `values`.

    A percentile is a *position* in the distribution, not a bound on it: `percentile([500]*20 +
    [0]*220, 90)` is `0.0`, because the 90th rank of a mostly-empty series lands inside the empty
    part. That is why no chart here takes its axis from this function -- see
    :func:`ui.widget.chart.area_chart` -- and why a caller wanting "the big values, minus the freak"
    needs `max()` together with a cap of its own.
    """
    vs = sorted(values)
    if not vs:
        return 0.0
    import math
    return vs[min(len(vs) - 1, max(0, math.ceil(p / 100.0 * len(vs)) - 1))]
