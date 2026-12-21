"""The modal: a widget's detail, shown at the size of the board rather than the size of a tooltip.

A card is one figure glimpsed from across the room. The modal is what that figure was summarising --
the full alarm list, the whole request table, a container's log, every preference. Two properties
make that safe on a glanceable surface, and both are enforced here rather than left to the caller.

**It occludes every widget and keeps the chrome.** The modal takes the board's whole interior, so a
detail view reads as a view rather than as a card that grew legs and landed on its neighbour --
which is what an earlier revision of this widget did, floating content-sized in the bottom-right of
the card grid while the STACK card showed through its own border. It stops at the header and the
legend, though, and that limit is not a style choice: the legend is how an operator finds the key
that leaves, so a modal that covered it would be an inescapable one. The launch flow holds the same
line for the same reason (``tui.app`` paints its panel "after the list and before the chrome").

**It is drawn by the same `card()` as every widget.** Rail, corner rounding, accent tab and wedge,
and a title in the same register as the cards -- `LOGS`, not `logs`. A panel that dresses
differently from the things it covers reads as a defect in the interface, and the operator stops
trusting the frame rather than the number.

Height is given up in a stated order: the region's rows are the budget, the tail becomes a count
when there is more than fits, and only a region too short for a title plus one row makes the modal
decline to appear at all. There is no fixed row ceiling any more. The earlier
:data:`MAX_OVERLAY_ROWS` of eight was inherited from the launch flow, where a small panel floats
over a list it must not hide; on a board with a 40-row interior it meant the detail view showed five
lines of a log and counted the rest.

Colour arrives as resolved roles from the theme, never as literals: the modal has to read on
truecolour and on sixteen colours with the same code, and that is the theme's problem to solve, not
this widget's.
"""

from __future__ import annotations

from collections.abc import Sequence

from ui.chroma.theme import THEME
from ui.widget.panel import card

#: What the modal's own overflow count is called, after the row it sits on.
TAIL = "more"


def interior(m: dict, W: int, H: int) -> tuple[int, int, int, int]:
    """The rectangle a modal may occupy: the board's whole interior, chrome excepted.

    Read out of the layout's own measurements rather than recomputed, so a drain banner appearing or
    the footer degrading to two rows moves the modal with them -- the arithmetic of "between the
    header and the legend" is the planner's, and a second copy of it here would be a second opinion
    about where the footer is.
    """
    top = m["header"] + m["banner"]
    bottom = H - m["ticker"] - m["footer"]
    return 1, top, max(0, W - 2), max(0, bottom - top)


def title_for(ladder: Sequence[str], width: int) -> str:
    """The widest rung of a view's title ladder that the modal can carry, in the cards' register.

    Uppercased here rather than in each view because every widget on the board titles itself in caps
    and this one alone did not -- the difference the operator saw as "it doesn't look like a
    widget". Doing it in the one place that resolves the ladder means a view keeps authoring
    readable short forms and still cannot render out of register.
    """
    budget = max(4, width - 8)
    for rung in ladder:
        if len(rung) <= budget:
            return rung.upper()
    return str(ladder[-1]).upper()


def panel(cv, x: int, y: int, w: int, h: int, g, *, title: str, rows: Sequence,
          accent, foot: str = "") -> bool:
    """Draw ``rows`` in a modal that fills the rectangle.

    ``rows`` is a sequence of ``(text, ink)`` pairs -- already-formatted lines, because a widget
    that formats a number is a widget that has started owning the model's arithmetic. ``foot`` is
    the one line drawn on the modal's last interior row: the keys that leave, which is the only
    thing an operator inside a view needs and the only thing the board's legend cannot always afford
    to say.

    Returns whether anything was drawn. A region too short for a title plus one row is refused
    rather than squeezed, because a modal whose title has eaten its content is worse than the
    keypress that did nothing.
    """
    if not rows or h < 4 or w < 12:
        return False
    faint = THEME.ink["tertiary"]
    # The interior `card` hands back is three rows shorter than the rectangle: the title strip, the
    # rule above the content and the clear row under it. Budgeting from `h` instead is how a modal
    # quietly loses its last two lines -- and the last line is the overflow count.
    available = h - 3
    lines = list(rows[:available])
    if len(rows) > len(lines):
        # The count costs a row, and it is worth one: "… +12 more" is what tells the operator there
        # is more here instead of letting the list look finished.
        lines = lines[:max(1, available - 1)]
        lines.append((f"  … +{len(rows) - len(lines)} {TAIL}", faint))
    inner_x, inner_y, inner_w, inner_h = card(cv, x, y, w, h, g, title=title, accent=accent)
    try:
        for offset, (text, ink) in enumerate(lines[:inner_h]):
            cv.fit(inner_x, inner_y + offset, text, fg=ink)
        if foot and inner_h > len(lines[:inner_h]):
            # Only when a row is genuinely spare: content outranks the hint. The board's legend
            # names the same keys at every size this could fail to fit.
            cv.right(inner_x + inner_w - 1, inner_y + inner_h - 1, foot, fg=faint)
    finally:
        cv.pop()
    return True
