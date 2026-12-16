"""Meters: a track, a pressure fill, a saturated head cell, and a right-aligned reading.

The reading is the first thing dropped when width runs out, because a value painted across its own
label is worse than no value and a two-cell bar says nothing anyway. The groove exists to show
capacity rather than mere length -- a filled run against an empty track is the difference between
"this much happened" and "this much of the allowance is gone" (M16).
"""

from __future__ import annotations

from ui.chroma.math import alpha, mix, pressure
from ui.chroma.theme import THEME
from ui.chroma.tokens import DIM, PAPER, S1, S3, TXT
from ui.glyph.width import run_width


def meter(cv, x, y, w, label, value, limit, *, track_x=None, track_end=None,
          text=None, bare=False, bg=S1, groove=None, wash=None):
    """Track + pressure fill + saturated head cell + right-aligned reading.

    The reading is the first thing to go: a value painted across its own label is
    worse than no value, and a bar two cells wide says nothing anyway.
    """
    if label:
        cv.text(x, y, label, fg=DIM)
    tail = "" if bare else (text or f"{value:,.0f}/{limit:,.0f}")
    left = track_x if track_x is not None else x + run_width(label) + (1 if label else 0)
    if left < cv.bnd[0]:
        left = cv.bnd[0]
    tail_fits = bool(tail) and (x + w - run_width(tail)) >= left + 2
    right = (track_end if track_end is not None
             else x + w - (run_width(tail) + 1 if tail_fits else 0))
    body = max(1, right - left)
    frac = 0.0 if not limit else max(0.0, min(1.0, value / limit))
    col = pressure(frac)
    filled = round(frac * body)
    track = S3
    # A quiet body with a saturated leading edge. Filling the track in the pure
    # pressure hue and then dimming the last cell put a smudge at the end of every
    # bar, which is the opposite of what a head is for.
    # body= overrides the wash's hue while the head keeps the pressure hue: a table
    # of five stacked bars tinted by pressure is one field of brown mud, whereas a
    # blue amount with an amber tip says how full and how close in one glance.
    fill_col = alpha(wash or col, bg, THEME.strength["meter_body"])
    # A groove belongs to a gauge, where the empty track is the spare capacity and
    # the row is alone. Stack five of them in a table and the tracks form one dark
    # block that the fills disappear into, so a table row carries only its extent.
    show_groove = (not bare) if groove is None else groove
    if show_groove:
        for i in range(body):
            cv.raw(left + i, y, " ", None, track)
    for i in range(min(filled, body)):
        cv.raw(left + i, y, " ", None, fill_col)
    if filled:
        # one saturated cell at the leading edge, and nothing after it. A softening
        # glow was tried on both grounds and read wrong on both: against the dark
        # track it duplicated a head that was already crisp, and against the card it
        # was a half-lit stray cell nobody could name.
        cv.raw(left + min(filled, body) - 1, y, " ", None, col)
    elif frac > 0:
        # Non-zero, but under half a cell. The smallest bar this widget may draw is one
        # cell: an empty groove is what a lane holding nothing looks like, and painting
        # nothing for a request that is holding real capacity would put the table and
        # the gauge in opposite places. Mock data never reached here -- every fixture row
        # filled at least one cell -- and the first version of this branch blended toward
        # a `METER_GLOW` constant that was `None`, because the glow described above had
        # already been rejected. That constant is gone; this cell is flat.
        cv.raw(left, y, " ", None, col)
    if tail and tail_fits:
        cv.text(x + w - run_width(tail), y, tail, fg=mix(col, TXT, .3))
    return frac


def row_band(cv, x, y, w, i, *, bg=S1, strength=.05):
    """Alternate a table row's ground by a few percent.

    Five bars that share a left edge fuse into one rectangle, because a cell-high
    row has nothing between it and its neighbour. A seam every other row puts the
    row boundaries back, and at five percent it does that without drawing a grid.
    """
    if i % 2:
        cv.rect(x, y, w, 1, bg=mix(bg, PAPER, strength))


def meter_group(cv, x, y, items, w, *, bg=S1, gap=2):
    """Meters that share one label column, track origin, track length and reading column.

    Reserving the reading width once for the whole group is what makes the right
    edges line up: sizing it per row leaves the bars a different length each time.
    """
    label_w = max(run_width(i[0]) for i in items)

    def plain(i):
        return (i[3] if len(i) > 3 and i[3] is not None
                else f"{i[1]:,.0f}/{i[2]:,.0f}")

    def compact(i):
        if len(i) > 3 and i[3] is not None:
            return i[3]
        value, limit = i[1], i[2]
        if max(value, limit) < 1000:
            return f"{value:,.0f}/{limit:,.0f}"

        def short(n):
            if n < 995000:
                return f"{n/1000:.1f}".rstrip("0").rstrip(".") + "k"
            return f"{n/1e6:.1f}".rstrip("0").rstrip(".") + "M"

        return f"{short(value)}/{short(limit)}"

    tails = [plain(i) for i in items]
    tail_w = max(run_width(t) for t in tails) if tails else 0
    # a reading may not eat the bar it describes: past ~40% of the row, shorten it
    if tail_w and tail_w > (w - label_w - gap) * .4:
        tails = [compact(i) for i in items]
        tail_w = max(run_width(t) for t in tails) if tails else 0
    track_x = x + label_w + gap
    track_end = x + w - (tail_w + 1 if tail_w else 0)
    for k, item in enumerate(items):
        meter(cv, x, y + k, w, item[0].ljust(label_w), item[1], item[2],
              track_x=track_x, track_end=track_end, text=tails[k],
              bare=not tail_w, bg=bg)
    return track_x, track_end
