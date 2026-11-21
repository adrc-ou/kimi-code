"""How many cells a character occupies, and how wide a run of them is.

Private-use codepoints are the Nerd Font icons and occupy one cell; combining marks occupy none; and
the East Asian Ambiguous class occupies one or two depending on the terminal, which is why nothing
may be assumed narrow and why the plain register's checkbox is ASCII `[x]` (M14).
"""

from __future__ import annotations

import unicodedata

from ui.glyph.ucd import WIDE_BMP


def is_wide(ch):
    """True when the published UCD says this codepoint occupies two cells."""
    cp = ord(ch)
    for start, end in WIDE_BMP:
        if start <= cp <= end:
            return True
    return False


def cell_width(ch, ambiguous=1):
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    cat = unicodedata.category(ch)
    if cat in ("Cc", "Cs", "Cn"):
        return 0
    if cat == "Co":                       # private use: Nerd Font icon, one cell
        return 1
    if is_wide(ch):                       # the published UCD, not the host's copy
        return 2
    eaw = unicodedata.east_asian_width(ch)
    if eaw == "A":
        return ambiguous
    return 1


def _plain_run(ch):
    """True when a browser will not substitute a different advance for this glyph."""
    o = ord(ch)
    return o < 0x7F or (0xA0 < o < 0x2500)


def run_width(s, ambiguous=1):
    return sum(cell_width(c, ambiguous) for c in s)
