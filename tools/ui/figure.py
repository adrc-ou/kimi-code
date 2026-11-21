"""Large numerals: the smblock figlet face, and the fixed-decimal anchor that steadies it.

A hero figure that jitters as its digits change is worse than a small one, so the decimal point is
the positional anchor and every digit is laid out relative to it rather than flowing left to right.
smblock reserves a fifth row for descenders; no glyph in use has one, so the face is four rows tall
and the fifth is discarded at load, not at draw.
"""

from __future__ import annotations

from ui.chroma.math import alpha
from ui.chroma.tokens import S1

# --------------------------------------------------------------- components --

# smblock.tlf by Sam Hocevar (WTFPL), from xero/figlet-fonts, 4 rows tall.
SMBLOCK = {
    "0": ("▞▀▖", "▌▞▌", "▛ ▌", "▝▀ "),
    "1": ("▗▌ ", " ▌ ", " ▌ ", "▝▀ "),
    "2": ("▞▀▖", " ▗▘", "▗▘ ", "▀▀▘"),
    "3": ("▞▀▖", " ▄▘", "▖ ▌", "▝▀ "),
    "4": ("▌ ▌", "▚▄▌", "  ▌", "  ▘"),
    "5": ("▛▀▘", "▙▄ ", "▖ ▌", "▝▀ "),
    "6": ("▞▀▖", "▙▄ ", "▌ ▌", "▝▀ "),
    "7": ("▛▀▌", " ▐ ", " ▌ ", " ▘ "),
    "8": ("▞▀▖", "▚▄▘", "▌ ▌", "▝▀ "),
    "9": ("▞▀▖", "▚▄▌", "▖ ▌", "▝▀ "),
    ".": ("   ", "   ", " ▗▖", " ▝▘"),
    "%": ("\u2584\u2596 \u2596", "\u2580\u2598\u259e ",
          " \u259e\u2597\u2584", "\u259d \u259d\u2580"),
    ",": ("   ", "   ", "▗▖ ", "▗▘ "),
    "-": ("   ", "   ", "▄▄▖", "   "),
    " ": ("   ", "   ", "   ", "   "),
}


SMBLOCK_H = 4


def _fit(pat):
    """Normalise a glyph: every row the same length, trailing blanks kept as blanks.

    The .tlf rows are not padded evenly, and drawing a four-cell row inside a
    three-cell advance overprints the next digit.
    """
    width = max(len(row) for row in pat)
    return tuple(row.ljust(width) for row in pat)


SMBLOCK = {k: _fit(v) for k, v in SMBLOCK.items()}


def smblock_width(text):
    return sum(len(SMBLOCK.get(ch, SMBLOCK[" "])[0]) for ch in text)


def figlet_number(cv, x, y, text, colour, *, dot_at=None, bg=S1, plate=.07, pad=1):
    """Draw a number in smblock on one continuous plate.

    ``dot_at`` pins the decimal point to an absolute column, so a live readout never
    slides sideways: the integer part grows left from the point, the fraction right.
    The plate is a single rect, not a tint per stroke, so the numeral sits on a
    surface instead of a checkerboard.
    """
    rows = SMBLOCK_H
    if dot_at is None or "." not in text:
        total = smblock_width(text)
        left, right = x, x + total
    else:
        ipart, _, fpart = text.partition(".")
        dw = len(SMBLOCK["."][0])
        # the anchor keeps the point still while the value changes shape, but an
        # eleven-wide worst case must not walk out of the card: when the integer part
        # is longer than the reservation, the readout grows right instead of clipping,
        # so the anchor is a promise for the normal range and not an absolute
        left = max(x, x + dot_at - smblock_width(ipart) - dw)
        right = left + smblock_width(text)
    if plate:
        # The plate is the height of the digits and no more: smblock reserves a fifth
        # line for descenders, no character this readout prints has one, and a blank
        # row inside the display area reads as a mistake rather than as padding.
        # Ornament clamps to the card; data reports instead of quietly shrinking.
        bx, by, bw, bh = cv.bnd
        px, py = max(left - pad, bx), max(y, by)
        pr = min(right + pad, bx + bw)
        pb = min(y + rows, by + bh)
        if pr > px and pb > py:
            cv.rect(px, py, pr - px, pb - py, bg=alpha(colour, bg, plate))
    cx = left
    for ch in (text if dot_at is None or "." not in text else
               text.partition(".")[0] + "." + text.partition(".")[2]):
        cx = _glyph(cv, cx, y, ch, colour, bg, 0)
    return right - x


def _glyph(cv, x, y, ch, colour, bg, plate):
    pat = SMBLOCK.get(ch, SMBLOCK[" "])
    w = len(pat[0])
    if plate:
        cv.rect(x, y, w, rows_of(pat), bg=alpha(colour, bg, plate))
    for r, row in enumerate(pat):
        for i, c in enumerate(row):
            if c != " ":
                cv.raw(x + i, y + r, c, colour, None)
    return x + w


def rows_of(pat):
    return len(pat)
