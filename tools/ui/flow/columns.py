"""Column layout: distribute a width across declared columns, and place values in them.

The board's tables and its evenly-spaced fact rows all come through here, which is what lets the
two glyph registers and every terminal width share one answer. An elastic column goes last --
htop states the rule outright for its command column, and it is why a row of facts keeps a stable
left edge as the window grows (M15).
"""

from __future__ import annotations

from dataclasses import dataclass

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


@dataclass(frozen=True)
class Column:
    """One column's whole intent: what it can say, how it sits, and how small it may get.

    Before this a table was three parallel structures -- option lists, a list of alignment
    characters, a list of colours -- that had to agree in length by the author's attention alone. A
    fourth column added to the ladder without a fourth alignment silently inherited the default
    centre alignment and looked intentional. Bundling them makes that unrepresentable (M2).

    `ladder` is ordered longest-first and the column falls back along it as width runs out, so a
    narrow card loses words and never loses its slot: the row keeps its shape and the reader can see
    that the space is allocated to this fact even when the fact has been abbreviated (M16).

    `when` marks a column that only exists in some layouts, which is how a responsive table declares
    its narrow variant as data instead of maintaining two parallel literals two lines apart.
    """

    ladder: tuple[str, ...]
    align: str | None = None
    fg: str | None = None
    min_width: int = 1
    when: bool = True

    def __init__(self, *options: str, align: str | None = None, fg: str | None = None,
                 min_width: int = 1, when: bool = True) -> None:
        # Positional options read as a ladder at the call site -- Column("lane") rather than
        # Column(ladder=("lane",)) -- which is the whole reason this hand-rolled __init__ exists on
        # an otherwise-declarative frozen dataclass.
        object.__setattr__(self, "ladder", tuple(options))
        object.__setattr__(self, "align", align)
        object.__setattr__(self, "fg", fg)
        object.__setattr__(self, "min_width", min_width)
        object.__setattr__(self, "when", when)

    def visible(self) -> bool:
        return self.when

    def options(self) -> tuple[str, ...]:
        return self.ladder


def columns_of(cols):
    """Normalise a row of `Column`, plain strings, or option ladders into `(Column, ...)`.

    Accepting all three is deliberate: `cells()` has fourteen call sites today and rewriting them in
    one pass is how this kind of conversion introduces a pixel change. Legacy shapes still work, the
    new shape is preferred, and each site can be lifted as it is next touched.
    """
    out = []
    for col in cols:
        if isinstance(col, Column):
            out.append(col)
        elif isinstance(col, str):
            out.append(Column(col))
        elif isinstance(col, (list, tuple)):
            bad = [o for o in col if not isinstance(o, str)]
            if bad:                       # a double-wrapped column reads as one blank cell
                raise TypeError(f"column holds non-strings: {bad!r}")
            out.append(Column(*[o for o in col if o is not None]))
        else:
            raise TypeError(f"unsupported column {col!r}")
    return tuple(out)


def cells(cv, x, y, w, cols, *, aligns=None, fgs=None, gap=1, sep=None):
    """N items in N columns that always fill the width, each in its own slot.

    A run of left-aligned pairs leaves the whole right side of a card empty, which
    reads as a typo rather than as a row of facts. Equal columns say the same thing
    and make the empty space mean something: it belongs to every item a little.

    cols is a list of option lists (longest phrasing first). Each column falls back
    on its own, so a narrow card loses words and never loses its layout.
    """
    # A `Column` carries its own alignment and ink, so the side-lists below are only consulted for
    # legacy call sites that still pass them; when both are given, the column's own value wins
    # because it is the one that travels with the content it describes.
    decls = columns_of(cols)
    kept = [c for c in decls if c.visible()]
    dropped = len(decls) - len(kept)
    n = len(kept)
    if n == 0:
        return []
    if w < n:
        return []
    if dropped:
        w = w  # the freed width is redistributed by even_widths over the columns that remain
    widths = even_widths(w, n, gap)
    out = []
    cx = x
    for i, decl in enumerate(kept):
        opts = decl.options()
        cw = widths[i]
        if not opts:                       # a spacer column: no ink, keeps the grid
            cx += cw + gap
            out.append("")
            continue
        # `None` means "not declared here", which is what keeps a legacy call site passing `aligns`
        # working unchanged. Defaulting align to "c" instead would make an explicit centre and an
        # absent choice indistinguishable, so every old table would silently lose its alignment --
        # which is exactly what this code did on its first attempt, moving all 28 golden frames.
        align = decl.align if decl.align is not None else (
            aligns[i] if aligns and i < len(aligns) and aligns[i] else "c")
        fg = decl.fg if decl.fg is not None else (
            fgs[i] if fgs and i < len(fgs) and fgs[i] else TXT)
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
