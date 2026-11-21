"""Audits that ask whether the painted grid is still legible, not whether the code ran.

These walk the finished cells rather than the values that produced them, because every guarantee in
the colour system is a claim about contrast between two things that are finally rendered, and a test
of the inputs cannot see an override, a blend, or an accidental collision.
"""

from __future__ import annotations

import unicodedata

from ui.chroma.math import contrast
from ui.chroma.tokens import S1, S2, S3, SURFACES, TXT, VOID


def legibility_audit(cv, floor=3.0, glyph_floor=1.2):
    """Every rendered glyph against the surface it actually sits on.

    Palette pairs are not enough: a label can be moved onto a tint, a wash or a
    meter head, and only the rendered cell knows. Icons get a looser floor because
    they are saturated shapes, but they still must not disappear.
    """
    out = []
    for y, row in enumerate(cv.g):
        for x, (ch, fg, bg) in enumerate(row):
            if ch == " " or len(ch) != 1:
                continue
            f = fg or TXT
            b = bg or VOID
            # A glyph whose own colour is a surface colour is geometry, not message:
            # corner arcs, the title cap dissolving into the card, half-block masks.
            if f in SURFACES or f in (S1, S2, S3, VOID):
                continue
            cat = unicodedata.category(ch)
            want = glyph_floor if cat in ("So", "Sk", "Co") else floor
            if ch in "─│┄╌┆┤┴┼":
                want = 1.15                      # rules are meant to recede
            got = contrast(f, b)
            if got + 1e-9 < want:
                out.append(dict(x=x, y=y, ch=ch, fg=f, bg=b, got=round(got, 2),
                                want=want))
    return out
