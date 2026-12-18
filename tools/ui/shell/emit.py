"""The one encoder: a cell grid to terminal bytes, and back again.

:mod:`ui.grid.canvas` is the approved grid model -- ``(char, fg, bg)`` triples, so a background wash
is a first-class cell rather than a space carrying an attribute -- and this module is the only thing
that knows how such a grid becomes a sequence a terminal reads.

It is also the only encoder. Until now there were two, each with the half the other lacked: the
dashboard's wrote triples but emitted a cursor move per row and per run, and the launch flow's kept
a retained front buffer and *bridged* short gaps of already-correct cells into the run being
written, because a cursor-address escape costs about as many bytes as the handful of cells it skips.
A monospace grid repaint is dominated by that decision, so one module now owns it: triples in,
coalescing out.

Two properties the tests below hold, both of which the split nearly lost:

**Every sequence sets both colours in full.** No default-foreground (``39``) or default-background
(``49``) sequence, and no omission: the grid is written out of order whenever a repaint is partial,
so inherited state is how a cell ends up wearing its neighbour's surface.

**A diff and a full write must agree.** ``vm`` reconstructs a grid from exactly what ``paint``
emits, understanding only CUP, SGR truecolour, printable characters and erase-display. If writer and
reader disagree about one escape, that fails here loudly rather than shipping a screen where one
widget has its neighbour's colours -- which is also why :func:`incremental_matches_full` exists in
the board's conformance suite rather than only as a sentence here.
"""

from __future__ import annotations

ESC = "\x1b"
RESET = f"{ESC}[0m"
HOME = f"{ESC}[H"
CLEAR = f"{ESC}[2J"
ALT_ON = f"{ESC}[?1049h"
ALT_OFF = f"{ESC}[?1049l"
HIDE_CURSOR = f"{ESC}[?25l"
SHOW_CURSOR = f"{ESC}[?25h"
MOUSE_ON = f"{ESC}[?1000h{ESC}[?1006h"
MOUSE_OFF = f"{ESC}[?1000l{ESC}[?1006l"
# Bracketing a frame in a synchronized-update request makes the terminal show the whole new frame at
# once instead of scrolling a repaint down the screen. Terminals that do not implement the mode
# ignore it, which is the desirable failure: no flicker where it is supported, no garbage where it
# is not. The launch flow's names for these two survive as aliases because its spinner imports them.
FRAME_BEGIN = f"{ESC}[?2026h"
FRAME_END = f"{ESC}[?2026l"
SYNC_ON, SYNC_OFF = FRAME_BEGIN, FRAME_END

#: How many already-correct cells a run steps over instead of emitting a cursor jump for. A jump
#: costs about ten bytes, so a short gap is cheaper to rewrite than to skip -- and keeping a run
#: contiguous is what lets anything downstream match on the text a row actually displays. Long gaps
#: still jump, because repainting a wide blank to avoid one escape is the worse trade.
BRIDGE = 12


def _rgb(hex_colour: str) -> tuple[int, int, int]:
    h = hex_colour.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def sgr(fg: str | None, bg: str | None) -> str:
    """The escape sequence that selects exactly this ink and surface pair.

    Both are always emitted in full, for the reason in the module docstring: the caller resolves
    each half against the frame's base surface before asking, so a cell that specifies nothing still
    says so explicitly instead of inheriting.
    """
    f = _rgb(fg) if fg else None
    b = _rgb(bg) if bg else None
    parts = ["0"]
    if f is not None:
        parts.append(f"38;2;{f[0]};{f[1]};{f[2]}")
    if b is not None:
        parts.append(f"48;2;{b[0]};{b[1]};{b[2]}")
    return f"{ESC}[" + ";".join(parts) + "m"


def move(x: int, y: int) -> str:
    return f"{ESC}[{y + 1};{x + 1}H"


def _pair(cell, base):
    """A cell's surface pair with the frame's void resolved into it.

    Never ``None`` on either side, which is what keeps every emitted sequence a complete statement.
    """
    return (cell[1] or base, cell[2] or base)


def paint(cv, previous=None) -> str:
    """The frame for ``cv`` as escape sequences.

    Two paths, because they fail differently and both are needed. With ``previous`` at the same
    size, only cells that actually changed are written -- that is the cheap refresh, and the one the
    retained card surfaces exist to keep short. Without it (first frame, or any resize, where every
    coordinate means something different) the whole grid is written from the top left.

    Colour state is tracked and emitted only when it changes within a pass, so a run of identical
    ink over one surface costs a single sequence.
    """
    if previous is not None and (previous.w, previous.h) == (cv.w, cv.h):
        return _diff(cv, previous)
    return _full(cv)


def _full(cv) -> str:
    out = [FRAME_BEGIN, HOME]
    state = None
    for y in range(cv.h):
        # Each row starts with an explicit cursor position. Letting the cursor wrap at the end of
        # the previous row works only when the terminal is exactly as wide as the frame -- and on a
        # resize it is not, which is the one moment the frame has to be right.
        out.append(move(0, y))
        x = 0
        while x < cv.w:
            cell = cv.g[y][x]
            pair = _pair(cell, cv.base)
            end = x + 1
            # One run: the longest stretch of identical cells at this coordinate.
            while end < cv.w and cv.g[y][end] == cell:
                end += 1
            if pair != state:
                out.append(sgr(*pair))
                state = pair
            out.append(move(x, y))
            out.append(cell[0] * (end - x))
            x = end
    out.append(RESET)
    out.append(FRAME_END)
    return "".join(out)


def _diff(cv, previous) -> str:
    """Only what moved, coalesced into runs that bridge short gaps."""
    chunks: list[str] = []
    start: tuple[int, int] | None = None
    run: list[str] = []
    carried = 0
    #: The surface pair the open run is drawn with, and the pair the terminal is currently set to.
    #: Kept apart because the first belongs to a run that may not be emitted yet, and deciding
    #: whether an SGR is owed depends on the second alone.
    run_pair: tuple[str, str] | None = None
    emitted: tuple[str, str] | None = None

    def flush() -> None:
        nonlocal start, run, carried, run_pair, emitted
        if start is not None and carried:
            del run[len(run) - carried:]
        if start is not None and run:
            chunks.append(move(start[0], start[1]))
            if run_pair != emitted:
                chunks.append(sgr(*run_pair))
                emitted = run_pair
            chunks.append("".join(run))
        start, run, carried, run_pair = None, [], 0, None

    for y in range(cv.h):
        row, was = cv.g[y], previous.g[y]
        for x in range(cv.w):
            cell, before = row[x], was[x]
            pair = _pair(cell, cv.base)
            if cell == before:
                if start is not None and carried < BRIDGE and pair == run_pair:
                    carried += 1
                    run.append(cell[0])
                    continue
                flush()
                continue
            carried = 0
            if start is not None and pair != run_pair:
                flush()
            if start is None:
                start = (x, y)
                run_pair = pair
            run.append(cell[0])
        flush()
    flush()
    if not chunks:
        # Nothing moved. Wrapping an empty diff in a sync pair would still be a write and a terminal
        # round trip to say nothing, and the loop's idle guarantee is that saying nothing costs
        # nothing.
        return ""
    return "".join([FRAME_BEGIN, *chunks, RESET, FRAME_END])


def vm(text: str, cols: int, rows: int, base: str | None = None):
    """Rebuild a grid from the bytes :func:`paint` produced.

    Understands only what this module emits -- CUP, SGR truecolour, printable characters,
    erase-display -- which is exactly the point: writer and reader are independent readings of the
    same contract, and a disagreement fails here rather than on a user's screen.
    """
    grid = [[(" ", None, base) for _ in range(cols)] for _ in range(rows)]
    x = y = 0
    fg = bg = None
    i = 0
    while i < len(text):
        if text[i] != ESC:
            if text[i] == "\n":
                y, x = min(y + 1, rows - 1), 0
            elif x < cols and y < rows:
                grid[y][x] = (text[i], fg, bg)
                x += 1
            i += 1
            continue
        if text.startswith("[H", i + 1):
            x = y = 0
            i += 3
            continue
        if text.startswith("[2J", i + 1):
            grid = [[(" ", None, base) for _ in range(cols)] for _ in range(rows)]
            x = y = 0
            i += 4
            continue
        j = text.find("m", i)
        k = text.find("H", i)
        if 0 <= j < k if k >= 0 else j >= 0:
            params = text[i + 2:j].split(";")
            fg, bg = _apply_sgr(params, fg, bg)
            i = j + 1
            continue
        if k >= 0 and text[i + 2:k].replace(";", "").isdigit():
            nums = [int(n) for n in text[i + 2:k].split(";") if n]
            y = (nums[0] - 1) if nums else 0
            x = (nums[1] - 1) if len(nums) > 1 else 0
            i = k + 1
            continue
        i += 1
    return grid


def _apply_sgr(params, fg, bg):
    n = 0
    while n < len(params):
        p = params[n]
        if p in ("", "0"):
            fg = bg = None
        elif p == "38" and params[n + 1:n + 2] == ["2"]:
            r, g, b = (int(v) for v in params[n + 2:n + 5])
            fg = f"#{r:02x}{g:02x}{b:02x}"
            n += 4
        elif p == "48" and params[n + 1:n + 2] == ["2"]:
            r, g, b = (int(v) for v in params[n + 2:n + 5])
            bg = f"#{r:02x}{g:02x}{b:02x}"
            n += 4
        n += 1
    return fg, bg
