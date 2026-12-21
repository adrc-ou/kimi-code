"""Area charts and half-block pairs: series drawn as ground, not as decoration.

Gridlines take the colour of whatever is behind them and are dropped rather than truncated at the
plot's outer edge, and a series cap is a whole cell: any non-zero value paints at least one row, so
a rise smaller than a row still shows. Sub-cell caps were tried and rejected -- one cell of extra
resolution costs a band of one-cell stripes along the top of the area wherever the series is flat --
and the shape of the profile is carried instead by mean-bucketing. Both choices came out of the same
review: a chart whose ink disagrees with the ground it sits on reads as a compression artefact, and
an interface that looks damaged is one the operator stops trusting (M11, M15).

The axis always reaches past the tallest column it is drawing, or past the policy line when there is
one. An earlier revision scaled an uncapped chart to the 90th percentile of its window to stop one
spike flattening everything, and it did that -- by clipping history the moment a session went quiet,
which is the worse of the two errors. See :func:`area_chart`.
"""

from __future__ import annotations

from ui.chroma.math import best_on, data_fill, mix
from ui.chroma.theme import THEME
from ui.chroma.tokens import ACC, AMB, AXIS, DIM, GRID, GRID_SOFT, S1, TXT, WHITE
from ui.flow.scale import axis_scale, resample
from ui.glyph.width import run_width


def area_chart(cv, x, y, w, h, series, *, ceiling=None, colour=ACC, unit="",
               marks=None):
    """Solid columns, round ticks, and rules that are background rather than ink.

    Layering, in order: columns are inked; rules are blended into whatever surface is
    still showing, so they never cut a groove across a bar; the limit line is the one
    thing allowed to cross the data, and it owns its axis label.
    """
    if h < 3 or w < 12:
        return dict(labels=[], rows=0, top=0, step=0, skipped="too small")

    def fmt(v, decimals=0):
        if abs(v) < 0.5 and not decimals:
            return "0"
        text = f"{v:,.{decimals}f}"
        return unit.format(text) if unit else text

    axis = max(3, min(7, run_width(fmt(999999))))
    cw = max(4, w - axis - 2)
    plot_x = x + axis + 1
    data = resample(series, cw)
    known = [v for v in data if v is not None]
    if not known and ceiling is None:
        # Nothing was measured and there is no policy limit to draw against. Every tick on such a
        # chart would come from the fallback scale below -- invented numbers under a
        # real-looking axis -- and a flat line labelled zero reads exactly like a session that did
        # nothing. The card
        # keeps its title, its notes and its blank plot, which is the honest shape of "unknown".
        return dict(labels=[], rows=0, top=0, step=0, skipped="no data")
    rows = h - 1
    base = y + rows
    nt = max(3, min(5, round(rows / 3))) if rows >= 5 else max(2, rows - 1)
    # A limit line needs a row that no tick wants. Below six rows they collide, and
    # a tick silently surrendered to the line leaves an axis with one label on it,
    # so the line -- not the scale -- is what a short plot gives up. Which is why the
    # drawing decision is kept apart from the scaling one: `ceiling` still sets the
    # axis on a plot too short to label the line, so the same series reads the same
    # height at 12 rows and at 4 instead of rescaling with the window.
    line = ceiling if (ceiling and rows >= 6) else None
    # The axis has to reach past the tallest thing it is showing. It used to scale a
    # rate chart to the 90th percentile of the window, which is a good defence against
    # one transient spike owning the upper half and a serious defect underneath it:
    # a percentile is a position, so a busy first minute followed by nine idle ones
    # puts the 90th percentile *inside the idle tail* -- at zero. The axis then topped
    # out around 1.25 under data reaching 500, every busy column was clamped to the top
    # row, and history ran off the scale as the present went quiet.
    #
    # So the scale is the window's own maximum, with the policy line outranking it when
    # there is one (a budget chart shows headroom, which is the point of drawing it). A
    # spike now costs vertical resolution instead of honesty, and that is the right
    # trade: a flattened profile is still the profile it measured, a clipped one is a
    # different series.
    visible = max(known) if known else 0.0
    hi = max(ceiling or 0.0, visible)
    hi = max(hi, 1)
    top, step = axis_scale(hi * 1.02, nt)
    # A quiet window has nothing to set the scale by, so `axis_scale` still hands back a
    # step below 1 and the labels collide as text on distinct rows: 0.3 and 0.6 both read
    # "0" and "1" once rounded to integers, and an axis of 0/1/1/2 over an empty plot looks
    # like a measurement rather than a placeholder. One decimal only where it is needed.
    decimals = 1 if top < 2 else 0

    # one flat fill per column: a per-row gradient is a 4% step inside a single-cell
    # band, which the eye reads as horizontal stripes across the series
    plot_bg = THEME.surface["plot"]   # a resolved role, not a blend performed per frame
    body_col = data_fill(colour, plot_bg)

    for i in range(cw):
        for rr in range(rows):
            cv.raw(plot_x + i, y + rr, " ", None, plot_bg)

    def surface(col, row):
        ch, _fg, bg = cv.at(col, row)
        return ch == " " and bg == plot_bg

    # 1. columns: whole cells, rounded. A tinted cap row was tried and is worse: one
    # cell of sub-column resolution costs a band of one-cell stripes along the top of
    # the area wherever the series is flat, and the profile was already fixed by
    # bucketing with the mean.
    for i, v in enumerate(data):
        if v is None:
            continue
        filled = min(rows, max(1 if v > 0 else 0, round((v / top) * rows)))
        for k in range(filled):
            cv.raw(plot_x + i, base - 1 - k, " ", None, body_col)

    # 2. rules as background bands
    # faint enough to sit under the data, strong enough to carry a label across the
    # plot: at .08 the rule is invisible and the axis is decoration
    band = mix(plot_bg, ACC, .22)
    ceil_row = base - 1 - round((line / top) * (rows - 1)) if line else None
    for t in range(1, nt):
        row = base - 1 - round((step * t / top) * (rows - 1))
        if row == ceil_row:
            continue
        for i in range(cw):
            if surface(plot_x + i, row):
                cv.tint(plot_x + i, row, band, 1.0)
    if line is not None and 0 <= ceil_row < base:
        # A dashed glyph, never a tinted row: filling the cell makes the reference as
        # tall and heavy as a bar. Bg is preserved, so it reads over data and ground.
        tag = fmt(line)
        gap = (3, 3 + run_width(tag) + 1)
        with cv.layer():
            for i in range(cw):
                if gap[0] <= i < gap[1]:
                    continue
                _ch, _fg, bg = cv.at(plot_x + i, ceil_row)
                cv.raw(plot_x + i, ceil_row, "\u254c",
                       AMB if (bg or plot_bg) == plot_bg else mix(AMB, TXT, .6))
            if run_width(tag) + 4 <= cw:
                # The label takes the same ground-aware ink the dashes get. The limit row is the
                # one place a column can arrive *over* its own reference: a reservation larger than
                # the budget is a real state rather than an error -- it is what a single request at
                # or above the exclusive threshold looks like while it runs alone -- and the amber
                # that reads on the plot ground goes to 1.88:1 on the data fill it lands on.
                col = plot_x + gap[0] + 1
                for ch in tag:
                    _c, _fg, bg = cv.at(col, ceil_row)
                    cv.raw(col, ceil_row, ch, AMB if (bg or plot_bg) == plot_bg
                           else best_on(bg, (AMB, TXT, WHITE)))
                    col += 1

    # 3. axis: labels only on rows the limit has not claimed
    seen = {ceil_row}
    labels = []
    for t in range(nt + 1):
        if t == 0 and marks:
            continue      # the baseline is zero by construction, and the row below
                          # it belongs to the time axis: two glyphs stacked there
                          # read as one garbled label
        row = base - 1 - round((step * t / top) * (rows - 1))
        if 0 <= row < base and row not in seen:
            cv.text(x, row, fmt(step * t, decimals)[-axis:].rjust(axis), fg=AXIS)
            seen.add(row)
            labels.append((row, fmt(step * t, decimals)))
    for rr in range(rows):
        cv.raw(x + axis, y + rr, "\u2502", GRID_SOFT)
    cv.raw(x + axis, base - 1, "\u2524", AXIS)
    # the baseline is always drawn; it sits one row below the ground, so a surface
    # test here silently erased the axis
    for i in range(cw):
        cv.raw(plot_x + i, base, " ", None, mix(plot_bg, ACC, .16))
    if marks:
        placed = []
        for mf, label in marks:
            room = cw - run_width(label)
            if room < 0:
                continue
            at = plot_x + round(mf * room)
            # a narrow plot cannot carry three ticks; drop the middle one first
            if any(at < p + run_width(placed_label) + 1
                   and p < at + run_width(label) + 1
                   for p, placed_label in placed):
                continue
            placed.append((at, label))
            cv.text(at, base, label, fg=TXT if mf >= 1.0 else DIM)
            if 0 < mf < 1.0 and plot_x < at < plot_x + cw - 1:
                # one row of tick where it meets the axis, never a rule down the
                # whole plot: the label already says where the mark belongs, and a
                # tinted column reads as a bar that has no value
                with cv.layer("axis"):
                    _ch, _fg, under = cv.at(at, base - 1)
                    cv.raw(at, base - 1, "│",
                           best_on(under, (GRID_SOFT, mix(GRID, TXT, .70), TXT)))
    # a component that reports what it drew is testable; one that only paints is
    # judged by whether someone happens to look at the right screenshot
    return dict(labels=labels, rows=rows, base=base, top=top, step=step,
                ceiling=line, ceil_row=ceil_row, marks=list(marks or []),
                columns=len([v for v in data if v is not None]))


def halfblock_pair(cv, x, y, w, lower, upper, cl, cu):
    """Two series in one row: ▄ paints with the foreground, ▀ with the background."""
    for i in range(w):
        a = lower[i] if i < len(lower) else 0
        b = upper[i] if i < len(upper) else 0
        cv.raw(x + i, y, "\u2584", cl if a > .04 else S1, cu if b > .04 else S1)
