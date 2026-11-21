"""Small status marks, and the staleness rule that decides when a figure stops being true.

A mark never carries state by colour alone -- the calm mark's shape differs as well as its hue --
which is the rule the launch engine had already written down and the board had to re-learn (M12).
"""

from __future__ import annotations

from ui.chroma.math import mix
from ui.chroma.theme import THEME
from ui.chroma.tokens import GRN, RED, S1, STALE_MAX


def stale(value, t=0.0):
    """Recede a colour with the age of its evidence, stopping at the readable floor."""
    return mix(value, S1, min(max(t, 0.0), STALE_MAX))


def status_mark(cv, x, y, label, ok, g, stale_t=0.0):
    mark = g["pass"] if ok else g["fail"]
    if ok and stale_t >= STALE_MAX:
        mark = g["idle"]                     # old news: hollow the dot rather than vanish it
    cv.put(x, y, mark, fg=stale(GRN if ok else RED, stale_t))
    cv.text(x + 2, y, label, fg=stale(THEME.ink["quiet"], stale_t))
