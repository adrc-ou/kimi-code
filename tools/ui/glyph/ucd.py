"""The published Unicode width classes, vendored as data.

Widths come from here and never from the host interpreter's `unicodedata`, because the host's
answer depends on which Unicode release its Python was built against. U+2630 is the proof: it
measured narrow on one machine and wide on another, the register table was built against
whichever interpreter happened to run first, and a reviewed picture crashed on a colleague's
Mac (M14).
"""

from __future__ import annotations

#: Codepoints that Unicode classifies as Wide or Fullwidth, for the Basic Multilingual
#: Plane. Generated from EastAsianWidth-18.0.0.txt (2026-06-29) and merged across
#: neighbours, so 61 ranges cover what used to be 202.
#:
#: It is a table and not a call to ``unicodedata`` because the check has to give the
#: same answer everywhere the dashboard is run. This file shipped a fallback glyph at
#: U+2630, which Unicode 14 classified as neutral and Unicode 18 as wide -- so the
#: program started fine on the machine that wrote it and raised ImportError-adjacent
#: assertions on the operator's newer Python. A character being double-width is not a
#: property of whichever database the host happens to carry, and a safety check that
#: reads one local table can only ever be as portable as that table.
#:
#: Regenerate with:
#:     curl -sS https://www.unicode.org/Public/UCD/latest/ucd/EastAsianWidth.txt
#: and keep only the BMP W/F ranges, merged.
WIDE_BMP = (
    (0x01100, 0x0115f),   # W
    (0x0231a, 0x0231b),   # W
    (0x02329, 0x0232a),   # W
    (0x023e9, 0x023ec),   # W
    (0x023f0, 0x023f0),   # W
    (0x023f3, 0x023f3),   # W
    (0x025fd, 0x025fe),   # W
    (0x02614, 0x02615),   # W
    (0x02630, 0x02637),   # W
    (0x02648, 0x02653),   # W
    (0x0267f, 0x0267f),   # W
    (0x0268a, 0x0268f),   # W
    (0x02693, 0x02693),   # W
    (0x026a1, 0x026a1),   # W
    (0x026aa, 0x026ab),   # W
    (0x026bd, 0x026be),   # W
    (0x026c4, 0x026c5),   # W
    (0x026ce, 0x026ce),   # W
    (0x026d4, 0x026d4),   # W
    (0x026ea, 0x026ea),   # W
    (0x026f2, 0x026f3),   # W
    (0x026f5, 0x026f5),   # W
    (0x026fa, 0x026fa),   # W
    (0x026fd, 0x026fd),   # W
    (0x02705, 0x02705),   # W
    (0x0270a, 0x0270b),   # W
    (0x02728, 0x02728),   # W
    (0x0274c, 0x0274c),   # W
    (0x0274e, 0x0274e),   # W
    (0x02753, 0x02755),   # W
    (0x02757, 0x02757),   # W
    (0x02795, 0x02797),   # W
    (0x027b0, 0x027b0),   # W
    (0x027bf, 0x027bf),   # W
    (0x02b1b, 0x02b1c),   # W
    (0x02b50, 0x02b50),   # W
    (0x02b55, 0x02b55),   # W
    (0x02e80, 0x02e99),   # W
    (0x02e9b, 0x02ef3),   # W
    (0x02f00, 0x02fd5),   # W
    (0x02ff0, 0x02fff),   # W
    (0x03000, 0x03000),   # F
    (0x03001, 0x0303e),   # W
    (0x03041, 0x03096),   # W
    (0x03099, 0x030ff),   # W
    (0x03105, 0x0312f),   # W
    (0x03131, 0x0318e),   # W
    (0x03190, 0x031e5),   # W
    (0x031ef, 0x0321e),   # W
    (0x03220, 0x03247),   # W
    (0x03250, 0x0a48c),   # W
    (0x0a490, 0x0a4c6),   # W
    (0x0a960, 0x0a97c),   # W
    (0x0ac00, 0x0d7a3),   # W
    (0x0f900, 0x0faff),   # W
    (0x0fe10, 0x0fe19),   # W
    (0x0fe30, 0x0fe52),   # W
    (0x0fe54, 0x0fe66),   # W
    (0x0fe68, 0x0fe6b),   # W
    (0x0ff01, 0x0ff60),   # F
    (0x0ffe0, 0x0ffe6),   # F
)
