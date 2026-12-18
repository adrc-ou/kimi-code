"""A view that floats over the board without taking it.

The overlay is the difference between a dashboard and a wall of numbers: the board shows one figure
per card, and the card's own detail is a keypress away. Two properties make that safe to do on a
glanceable surface, and both are enforced here rather than left to the caller:

**The chrome stays visible.** A panel is drawn inside the region the layout hands it, which stops at
the footer, so the legend keeps naming the keys that leave the view. This is the launch flow's rule
(``tui.app`` paints its floating panel "after the list and before the chrome, so it covers rows
without displacing them") and it earns its place here for the same reason: a help overlay that hides
the help key is a trap.

**It gives up height in a stated order.** Rows beyond :data:`MAX_OVERLAY_ROWS` are dropped, then the
panel's own tail becomes a count, and only a region too short for a rule plus one row makes it
decline to appear at all. A detail view that ate the screen it was called from would be a worse
answer than no detail view -- and unlike the mockup, this board has to survive a 24-row terminal,
where every row is already spoken for.

Colour arrives as resolved roles from the theme, never as literals: the panel has to read on
truecolour and on sixteen colours with the same code, and that is the theme's problem to solve, not
this widget's.
"""

from __future__ import annotations

from collections.abc import Sequence

from ui.chroma.theme import THEME
from ui.flow.columns import longest
from ui.widget.panel import card

#: Rows of content a panel will take before it starts counting instead of drawing. Eight because
#: that is the launch flow's budget, and a panel taller than this is a second board rather than a
#: detail.
MAX_OVERLAY_ROWS = 8
#: What the panel's own overflow count is called, after the row it sits on.
TAIL = "more"


def panel(cv, x: int, y: int, w: int, h: int, g, *, title: str, rows: Sequence,
          accent, foot: str = "") -> bool:
    """Draw ``rows`` in a bordered panel inside the rectangle, clipped to it.

    ``rows`` is a sequence of ``(text, ink)`` pairs -- already-formatted lines, because a widget
    that formats a number is a widget that has started owning the model's arithmetic. ``foot`` is
    the one line drawn on the panel's last interior row: the key that leaves, which is the only
    thing an operator inside a view needs and the only thing a footer cannot always afford to say
    twice.

    Returns whether anything was drawn. A region too short for a frame plus one row is refused
    rather than squeezed, because a panel whose title has eaten its content is worse than the
    keypress that did nothing.
    """
    if not rows or h < 4 or w < 12:
        return False
    faint = THEME.ink["tertiary"]
    budget = min(len(rows), MAX_OVERLAY_ROWS)
    lines = list(rows[:budget])
    if len(rows) > budget:
        # The count costs a row, and it is worth one: "… +12 more" is what tells the operator to
        # press a key again instead of assuming they had reached the end.
        lines = lines[:max(1, budget - 1)]
        lines.append((f"  … +{len(rows) - len(lines)} {TAIL}", faint))
    # Content-sized and bottom-anchored, so the panel is visibly *in* a window rather than being the
    # window: the cards above it stay readable, which is how an operator knows what they opened the
    # view from and what they will come back to. The height is the content plus four because
    # ``card(framed=True)`` returns an interior four rows shorter than the rectangle it is handed --
    # two rules, a title strip, and a clear row. Asking for content plus two is how a panel quietly
    # loses its last two lines, and the last line is the overflow count.
    height = min(h, len(lines) + 4)
    top = y + h - height
    # ``card`` clips to its own interior and returns it, which is what makes "cannot reach the
    # legend" a property of this widget rather than a promise the caller has to keep.
    inner_x, inner_y, inner_w, inner_h = card(cv, x, top, w, height, g, title=title,
                                              accent=accent, framed=True)
    try:
        for offset, (text, ink) in enumerate(lines[:inner_h]):
            cv.fit(inner_x, inner_y + offset, text, fg=ink)
        if foot and inner_h > len(lines[:inner_h]):
            # Only when a row is genuinely spare: content outranks the hint, and the footer of the
            # board still names the keys at every width this could fail to fit.
            cv.right(inner_x + inner_w - 1, inner_y + inner_h - 1, foot, fg=faint)
    finally:
        cv.pop()
    return True


def region(plan_meta: dict, rects) -> tuple[int, int, int, int]:
    """The largest rectangle a panel may occupy: everything the cards had, and nothing else.

    Derived from the layout rather than recomputed, so the panel cannot drift out of the frame the
    cards are in -- and so a banner appearing, or the footer degrading to two rows, moves the panel
    with them for free.
    """
    if not rects:
        return 1, plan_meta["header"] + plan_meta["banner"], 0, 0
    left = min(x for _n, x, _y, _w, _h in rects)
    top = min(y for _n, _x, y, _w, _h in rects)
    right = max(x + w for _n, x, _y, w, _h in rects)
    bottom = max(y + h for _n, _x, y, _w, h in rects)
    return left, top, right - left, bottom - top


def title_for(ladder: Sequence[str], width: int) -> str:
    """The longest rung of a title that fits the panel, or the shortest rung.

    A truncated title is the one thing a panel cannot be: the operator needs to know which card they
    opened, and at the narrowest layouts the rungs exist precisely so nothing has to be cut
    mid-word.
    """
    return longest(max(4, width - 6), *ladder) or (ladder[-1] if ladder else "")
