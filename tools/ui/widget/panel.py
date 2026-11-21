"""The card: a card is one frame and one subject.

A thick rail and title band carry the widget's identity, a thin line rounds off the ground, and the
title sits on a tab of the subject's own colour because the accent alone is too subtle to read as an
address from across a room. The rail's colour is the card's name and never its mood: an alarm tints
the frame and leaves the identity alone, which is what lets the operator keep finding the card by
peripheral vision while it is telling them something is wrong (M12).
"""

from __future__ import annotations

from ui.chroma.theme import THEME
from ui.chroma.tokens import ACC, DANGER, S1, TAB_INK, TXT, VOID
from ui.glyph.width import run_width


def card(cv, x, y, w, h, g, *, title="", accent=ACC, alarm=None, framed=False):
    """Filled surface: a thick border left and top, a thin one right and bottom.

    The thin border is one weight all the way round. It was 40% of the accent while the
    right edge was the full accent, which made the frame read as two different borders
    meeting at the corner rather than one line that turns.
    """
    ring = accent if alarm is None else THEME.component["rail_alarm"]
    if framed:
        cv.rect(x + 1, y + 1, w - 2, h - 2, bg=S1)
        for j in range(1, h - 1):
            cv.raw(x, y + j, "│", ring)
            cv.raw(x + w - 1, y + j, "│", ring)
        for i in range(1, w - 1):
            cv.raw(x + i, y, "─", ring)
            cv.raw(x + i, y + h - 1, "─", ring)
        for cx, cy, ch in ((x, y, "┌"), (x + w - 1, y, "┐"),
                           (x, y + h - 1, "└"), (x + w - 1, y + h - 1, "┘")):
            cv.raw(cx, cy, ch, ring)
        if title:
            for i, ch in enumerate(f" {title} "):
                cv.raw(x + 2 + i, y, ch, TXT, S1)
        cv.push(x + 2, y + 1, w - 4, h - 2)
        return (x + 2, y + 2, w - 4, h - 4)

    col = accent if alarm is None else DANGER
    cv.rect(x + 1, y, w - 2, h, bg=S1)
    # The right edge is card ground, not page void. The two corner quadrants there
    # promise a wall between them, and leaving it unpainted made every widget one
    # column narrower than its own header and footer claim.
    for j in range(y + 1, y + h - 1):
        cv.raw(x + w - 1, j, " ", None, S1)
    # Left corners belong to the rail, so they carry the accent: the card's address is
    # one unbroken strip from the first row to the last. The right corners are card
    # ground, because their job is only to round off the ground itself.
    # LEFT: the thick border. Its corners are the panel colour on the page void -- the
    # accent bulging toward the card's interior -- with the rail filling every row
    # between them, so the strip is unbroken from the first cell to the last.
    for cx, cy, role in ((x, y, "c_tl"), (x, y + h - 1, "c_bl")):
        cv.raw(cx, cy, g[role], col, VOID)
    cv.rect(x, y + 1, 1, h - 2, bg=col)
    # RIGHT: the thin border, rounded at both ends, accent line-work on card ground.
    # Box-drawing rather than a separator glyph, so it is identical in both tiers.
    cv.raw(x + w - 1, y, g["c_tr"], col, S1)
    cv.raw(x + w - 1, y + h - 1, g["c_br"], col, S1)
    for j in range(y + 1, y + h - 1):
        cv.raw(x + w - 1, j, "\u2502", col, S1)
    if title and w > 12:
        # The title sits on a tab of the widget's own colour: the accent identifies
        # the card from across the room, and the tab is what makes it visible at all.
        strip = min(w - 5, max(run_width(title) + 2, 8))
        cv.rect(x + 1, y, strip, 1, bg=col)
        for i, ch in enumerate(f" {title} "):
            if x + 1 + i < x + 1 + strip:
                cv.raw(x + 1 + i, y, ch, TAB_INK, col)
        cap = x + 1 + strip
        if cap < x + w - 1:
            # the wedge is the accent tapering to a point over the card's own ground.
            # (Inverted once already: as surface-on-ink it read as a grey notch cut out
            # of the tab, which is the opposite of a leading edge.) Then the pinstripe
            # runs the rest of the row at once.
            cv.raw(cap, y, g["cap"], col, S1)
            for i in range(cap + 1, x + w - 1):
                cv.raw(i, y, "\u2500", ring, S1)
    for i in range(1, w - 1):
        if cv.inside(x + i, y + h - 1) and cv.g[y + h - 1][x + i][0] == " ":
            cv.raw(x + i, y + h - 1, "\u2500", ring, S1)
    inner_y = y + 2 if title else y + 1
    cv.push(x + 2, inner_y, w - 4, y + h - 1 - inner_y)
    return (x + 2, inner_y, w - 4, y + h - 1 - inner_y)
