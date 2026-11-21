"""Column layout: distribute a width across declared columns, and place values in them.

The board's tables and its evenly-spaced fact rows all come through here, which is what lets the
two glyph registers and every terminal width share one answer. An elastic column goes last --
htop states the rule outright for its command column, and it is why a row of facts keeps a stable
left edge as the window grows (M15).
"""

from __future__ import annotations

from ui.chroma.tokens import TXT
from ui.glyph.width import cell_width, run_width


def longest(iw, *options):
    """The longest phrasing that fits `iw` cells; empty if none of them do."""
    for o in options:
        if o is None or run_width(o) <= iw:
            return o
    return ""


def even_widths(w, n, gap=1):
    """w split into n columns sharing the leftover space exactly."""
    if n <= 0:
        return []
    room = max(0, w - gap * (n - 1))
    base, extra = divmod(room, n)
    return [base + (1 if i >= n - extra else 0) for i in range(n)]


def cells(cv, x, y, w, cols, *, aligns=None, fgs=None, gap=1, sep=None):
    """N items in N columns that always fill the width, each in its own slot.

    A run of left-aligned pairs leaves the whole right side of a card empty, which
    reads as a typo rather than as a row of facts. Equal columns say the same thing
    and make the empty space mean something: it belongs to every item a little.

    cols is a list of option lists (longest phrasing first). Each column falls back
    on its own, so a narrow card loses words and never loses its layout.
    """
    n = len(cols)
    if n == 0:
        return []
    if w < n:
        return []
    widths = even_widths(w, n, gap)
    out = []
    cx = x
    for i, opts in enumerate(cols):
        cw = widths[i]
        bad = [o for o in (opts if isinstance(opts, (list, tuple)) else (opts,))
               if o is not None and not isinstance(o, str)]
        if bad:                       # a double-wrapped column reads as one blank cell
            raise TypeError(f"column {i} holds non-strings: {bad!r}")
        opts = [o for o in (opts if isinstance(opts, (list, tuple)) else (opts,))
                if o is not None]
        if not opts:                       # a spacer column: no ink, keeps the grid
            cx += cw + gap
            out.append("")
            continue
        align = (aligns[i] if aligns and i < len(aligns) and aligns[i] else "c")
        fg = fgs[i] if fgs and i < len(fgs) and fgs[i] else TXT
        cv.push(cx, y, cw, 1)
        s = longest(cw, *opts)
        if not s and cw >= 3:
            # a column too narrow for any phrasing still gets its shortest one, cut
            # short with an ellipsis: the label is half the information, and dropping
            # the whole cell is how a row ends up silently lying about what it holds
            s = opts[-1]
            room = cw
            keep = ""
            for ch in s:
                if run_width(keep) + cell_width(ch) > room - 1:
                    break
                keep += ch
            s = keep.rstrip() + "\u2026"
        if s:
            at = cx if align == "l" else (
                cx + cw - run_width(s) if align == "r"
                else cx + (cw - run_width(s)) // 2)
            cv.put(at, y, s, fg, None)
        cv.pop()
        out.append(s)
        cx += cw + gap
    return out


def cells_fit(w, cols, gap=1):
    """True when every column can show at least its shortest phrasing.

    Used to choose how many columns a row can honestly carry. Equal columns that are
    too narrow for their own text do not degrade, they truncate everything at once,
    which is worse than showing fewer facts.
    """
    n = len(cols)
    if not n:
        return True
    for opts, cw in zip(cols, even_widths(w, n, gap), strict=False):
        opts = [o for o in (opts if isinstance(opts, (list, tuple)) else [opts])
                if isinstance(o, str) and o]
        if opts and min(run_width(o) for o in opts) > cw:
            return False
    return True
