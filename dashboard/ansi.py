"""Rendering a cell grid to a terminal, and back again.

The grid model in ``ui.grid.canvas`` is the approved spec; this module is the only thing that
knows how a grid becomes bytes on a terminal. It exists as a separate file so the
round trip can be tested: :func:`vm` reconstructs a grid from the bytes this module
emits, which is what lets ``tests/test_dashboard_board.py`` assert that the terminal
shows the same picture the browser showed rather than trusting the escape codes to be
right.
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
# Bracketing a frame in a synchronized-update request makes the terminal show the whole
# new frame at once instead of scrolling a repaint down the screen. Terminals that do
# not implement the mode ignore it, which is the desirable failure: no flicker where it
# is supported, no garbage where it is not.
FRAME_BEGIN = f"{ESC}[?2026h"
FRAME_END = f"{ESC}[?2026l"


def _rgb(hex_colour: str) -> tuple[int, int, int]:
    h = hex_colour.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def sgr(fg: str | None, bg: str | None) -> str:
    """The escape sequence that selects exactly this ink and surface pair.

    Both are always emitted in full. A relative sequence ("brighter", "alternate
    font") or an omission would inherit state from the previous cell, and the grid is
    written out of order whenever a repaint is partial, so inherited state is how a
    cell ends up with the colour of its neighbour.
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


def paint(cv, previous=None) -> str:
    """The frame for ``cv`` as escape sequences.

    Two paths, because they fail differently and both are needed. With ``previous`` at
    the same size, only cells that actually changed are written, each behind an
    absolute cursor move -- that is the cheap refresh. Without it (first frame, or any
    resize, where every coordinate means something different) the whole grid is written
    row by row from the top left.

    Colour state is tracked and emitted only when it changes within a pass. A run of
    identical ink over one surface then costs a single sequence instead of one per cell,
    and because every sequence sets both colours in full, a partial write can never
    inherit the previous cell's surface and end up with its neighbour's background.
    """
    diff = previous is not None and (previous.w, previous.h) == (cv.w, cv.h)
    out = [FRAME_BEGIN, HOME]
    state = None
    for y in range(cv.h):
        # Each row starts with an explicit cursor position. Letting the cursor wrap at
        # the end of the previous row works only when the terminal is exactly as wide
        # as the frame -- and on a resize it is not, which is the one moment the frame
        # has to be right.
        out.append(move(0, y))
        x = 0
        while x < cv.w:
            ch, fg, bg = cv.g[y][x]
            pair = (fg or cv.base, bg or cv.base)
            unchanged = diff and previous.g[y][x] == cv.g[y][x]
            if unchanged:
                x += 1
                continue
            # one run: the longest stretch at this coordinate pair that a diff pass
            # would have written anyway, so both paths emit the same colours
            end = x + 1
            if not diff:
                while end < cv.w and cv.g[y][end] == cv.g[y][x]:
                    end += 1
            if pair != state:
                out.append(sgr(*pair))
                state = pair
            out.append(move(x, y))
            out.append(ch * (end - x))
            x = end
    out.append(RESET)
    out.append(FRAME_END)
    return "".join(out)


def vm(text: str, cols: int, rows: int, base: str | None = None):
    """Rebuild a grid from the bytes :func:`paint` produced.

    Understands only what this module emits -- CUP, SGR truecolour, printable
    characters, erase-display -- which is exactly the point: if the writer and the
    reader disagree about an escape, the round trip fails loudly instead of shipping a
    screen where one widget has its neighbour's colours.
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
