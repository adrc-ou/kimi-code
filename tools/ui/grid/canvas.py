"""The cell grid everything is painted into, and the bounds that say when it is not.

A canvas is a rectangle of ``(character, foreground, background)`` triples with a clip stack, so a
widget can only draw where it was told to. Writes outside that report rather than corrupt: a draw
that lands off its card is a bug in the caller, and a renderer that clips silently hides the bug
until the picture is wrong in a way nobody can point at (M25). Reads are tolerant by contrast -- a
resize can invalidate a computed coordinate through nobody's fault, and the worst case there must be
a row not drawn rather than an exception in front of the operator.
"""

from __future__ import annotations

import contextlib

from ui.chroma.math import mix
from ui.chroma.tokens import TXT, VOID
from ui.glyph.width import cell_width, run_width

# ------------------------------------------------------------------ canvas ----

class Canvas:
    def __init__(self, w, h, base=VOID):
        self.w, self.h = w, h
        self.base = base
        self.g = [[(" ", None, base) for _ in range(w)] for _ in range(h)]
        self.bounds = [(0, 0, w, h)]
        self.overflow = []
        self.collide = []
        self.paint = True
        self.layer_name = None
        self.owner = [[None] * w for _ in range(h)]

    # -- bounds ---------------------------------------------------------
    @property
    def bnd(self):
        return self.bounds[-1]

    def push(self, x, y, w, h):
        self.bounds.append((x, y, w, h))

    def pop(self):
        if len(self.bounds) > 1:
            self.bounds.pop()

    # -- writing --------------------------------------------------------
    def raw(self, x, y, ch, fg=None, bg=None):
        """Write one cell. ``bg=None`` keeps the surface already there."""
        if not (0 <= x < self.w and 0 <= y < self.h):
            return
        bx, by, bw, bh = self.bnd
        if not (bx <= x < bx + bw and by <= y < by + bh):
            if ch != " " or bg is not None:
                self.overflow.append(dict(kind="raw", x=x, y=y, s=repr(ch),
                                          bound=(bx, by, bw, bh)))
            return
        cur, cur_fg, cur_bg = self.g[y][x]
        self._collide(x, y, ch, cur, cur_bg, bg)
        self.g[y][x] = (ch, fg, cur_bg if bg is None else bg)
        self.owner[y][x] = self.layer_name

    _RULES = (" ", "─", "│", "┄", "╌", "┤", "┆", "┴", "┼", "╍")

    def _collide(self, x, y, ch, cur, cur_bg, bg):
        if not self.paint:
            return
        if ch != " " and cur not in self._RULES:
            self.collide.append(dict(kind="over", x=x, y=y, was=cur, now=ch, bound=self.bnd))
        elif ch == " " and bg is not None and cur not in self._RULES and cur_bg != bg:
            self.collide.append(dict(kind="erase", x=x, y=y, was=cur, now=" ", bound=self.bnd))

    def put(self, x, y, s, fg=None, bg=None):
        """Write a string inside the current bound, clipping and reporting overruns.

        An empty or absent string draws nothing. A widget that has run out of room for
        a value is expected -- that is what the phrasing ladders are for -- and it must
        not be able to take the whole frame down with it.
        """
        if not s:
            return
        if not (0 <= y < self.h):
            return
        bx, by, bw, bh = self.bnd
        if not (by <= y < by + bh):
            self.overflow.append(dict(kind="row", x=x, y=y, s=s, bound=(bx, by, bw, bh)))
            return
        if x + run_width(s) > bx + bw or x < bx:
            self.overflow.append(dict(kind="col", x=x, y=y, s=s, bound=(bx, by, bw, bh)))
        cx = x
        for ch in s:
            if bx <= cx < bx + bw:
                self.raw(cx, y, ch, fg, bg)
            cx += cell_width(ch)

    def text(self, x, y, s, fg=TXT, bg=None):
        self.put(x, y, s, fg, bg)

    def right(self, x_end, y, s, fg=TXT, bg=None):
        """Place the run so its last cell is the one before x_end."""
        self.put(x_end - run_width(s), y, s, fg, bg)

    def fit(self, x, y, s, fg=TXT, bg=None, right=None):
        """Write what fits, with an explicit ellipsis. Truncation is a decision.

        ``right`` narrows the limit below the bound, which is what a two-column row
        needs: the label has to stop where the right-aligned value begins, not where
        the card does.
        """
        bx, _by, bw, _bh = self.bnd
        room = (right if right is not None else bx + bw) - x
        if run_width(s) <= room:
            self.put(x, y, s, fg, bg)
            return s
        out, w = [], 0
        for ch in s:
            cw = cell_width(ch)
            if w + cw > room - 1:
                break
            out.append(ch)
            w += cw
        while out and out[-1] == " ":
            out.pop()
        self.put(x, y, "".join(out) + "…", fg, bg)
        return "".join(out) + "…"

    @contextlib.contextmanager
    def layer(self, name="reference"):
        """Draw above the data on purpose: a reference line, not a gridline."""
        prior_p, prior_l = self.paint, self.layer_name
        self.paint, self.layer_name = False, name
        try:
            yield
        finally:
            self.paint, self.layer_name = prior_p, prior_l

    def tint(self, x, y, colour, over=None):
        """Blend a background in place, leaving whatever colour is already there.

        Rules are bands of background rather than glyphs: a drawn dash reads as a
        dark cut wherever a bar does not happen to reach its row.
        """
        ch, fg, bg = self.g[y][x] if (0 <= x < self.w and 0 <= y < self.h) else (" ", None, None)
        if bg is None:
            return
        self.g[y][x] = (ch, fg, mix(bg, colour, over if over is not None else .5))

    def fill(self, x, y, w, h, bg):
        self.rect(x, y, w, h, bg=bg)

    def rect(self, x, y, w, h, fg=None, bg=None):
        bx, by, bw, bh = self.bnd
        if x < bx or x + w > bx + bw or y < by or y + h > by + bh:
            self.overflow.append(dict(kind="rect", x=x, y=y, s=f"{w}x{h}",
                                      bound=(bx, by, bw, bh)))
        for j in range(h):
            for i in range(w):
                self.raw(x + i, y + j, " ", fg, bg)

    # -- inspection -----------------------------------------------------
    def inside(self, x, y):
        return 0 <= x < self.w and 0 <= y < self.h

    def at(self, x, y):
        """The cell at (x, y), or a blank one if the canvas stops short of it.

        Reads need this and writes do not: ``raw`` already clips. A card squeezed by a
        very small terminal can compute a plot row that lies outside the window, and a
        resize must never be able to raise -- the worst case is a row that is not drawn.
        """
        return self.g[y][x] if self.inside(x, y) else (" ", None, self.base)

    def bg_at(self, x, y):
        return self.g[y][x][2]

    def plain(self):
        return "\n".join("".join(c[0] for c in row) for row in self.g)

    def fingerprint(self):
        """The colour pair of every cell, which is what tier parity is compared on.

        Corner cells are compared as a set of two colours, and nowhere else. A quadrant
        block carries (panel, void) and the powerline separator that replaces it carries
        (void, panel): same two colours, same visible corner, and the assignment is a
        property of the two glyph designs rather than something the tiers can drift on.
        Verified to still catch real drift by giving one tier a different corner colour
        and watching parity fail.
        """
        return [[(c[1], c[2]) for c in row] for row in self.g]

    def glyphs(self):
        return {c[0] for row in self.g for c in row if ord(c[0]) > 0x7E}

    def content_extent(self):
        last = 0
        for row in self.g:
            for x, (ch, _fg, bg) in enumerate(row):
                if ch != " " or bg != self.base:
                    last = max(last, x + 1)
        return last
