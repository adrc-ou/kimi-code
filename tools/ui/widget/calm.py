"""The artwork a card shows when it has nothing to report.

An alarm card holds its space at zero alarms rather than vanishing: a widget that appears and
disappears moves the layout under the operator, which is the one thing the whole design
agreed not to
do (M8, M16). The art is small, quiet, and reads as relief rather than as an empty table -- the
operator's word for it was *whimsy*, and it is the only decoration on the board that carries
that meaning.

ALARMS and IN FLIGHT both use it, on different pictures, because one is saying nothing is wrong and
the other that nothing is happening.
"""

from __future__ import annotations

import unicodedata

from ui.glyph.tier import NF_G, PLAIN_G
from ui.glyph.width import cell_width, is_wide, run_width

# ------------------------------------------------------------------- calm art --
#: What a card shows when it has nothing to report. It keeps its space -- a widget that appears and
#: disappears moves the whole board -- and the space is worth more as one quiet mark than as an
#: empty box. Each card picks from this gallery with its own fixture constant.
#:
#: Every frame is (nerd glyph, plain glyph) per cell, so both tiers fill the *same*
#: cells and only the pictures differ. Nothing here may use a codepoint the fallback
#: font is not known to carry, which is why the structural characters are box-drawing,
#: blocks, and ASCII: they are the same set the rest of the interface already depends on.
CALM = {
    "moon": {
        "frame": [("  \u00b7  \uf186  \u00b7  ", "  \u00b7  \u25d1  \u00b7  ")],
        "caption": "nothing to look at",
    },
    "hills": {
        "frame": (("       \uf186        ", "       \u25d1        "),
                  ("   /\\      /\\   ", "   /\\      /\\   "),
                  ("  /  \\____/  \\  ", "  /  \\____/  \\  ")),
        # the mark is a picture, the caption is typography: the two calm ideas that
        # tested best, in one card
        "caption": "a l l   q u i e t",
    },
    "cat": {
        "frame": [(" /\\_\\/\\ ", " /\\_\\/\\ "),
                  ("(\uf111.\uf111)", "(\u25cf.\u25cf)"),
                  (" > ^ < ", " > ^ < ")],
        "caption": "nothing to keep watch over",
    },
    "tea": {
        "frame": [("  \u2248   \u2248  ", "  \u2248   \u2248  "),
                  (" \u256d\u2500\u2500\u2500\u2500\u2500\u256e ",
                   " \u256d\u2500\u2500\u2500\u2500\u2500\u256e "),
                  (" \u2570\u2500\u2500\u2500\u2500\u2500\u256f ",
                   " \u2570\u2500\u2500\u2500\u2500\u2500\u256f ")],
        "caption": "nothing is failing",
    },
    "zen": {
        "frame": [("\uf111 \u2248\u2248\u2248\u2248\u2248 \uf06c",
                   "\u25cf \u2248\u2248\u2248\u2248\u2248 \u25d0"),
                  (" \u2248\u2248\u2248\u2248\u2248\u2248\u2248 ",
                   " \u2248\u2248\u2248\u2248\u2248\u2248\u2248 "),
                  ("\uf111 \u2248\u2248\u2248\u2248\u2248 \uf111",
                   "\u25cf \u2248\u2248\u2248\u2248\u2248 \u25cf")],
        "caption": "raked sand, no footprints",
    },
    "type": {
        "frame": [("a l l   q u i e t", "a l l   q u i e t")],
        "caption": "no alarm has fired this session",
    },
    "check": {
        "frame": [(" \uf058  a l l   c l e a r ", " \u2713  a l l   c l e a r ")],
        "caption": "every check passing",
    },
    "sky": {
        "frame": [("   \uf185    \u00b7 \u00b7", "   \u25d0    \u00b7 \u00b7"),
                  ("  \u00b7  \uf0c2  \u00b7  ", "  \u00b7  \u25cc  \u00b7  "),
                  (" \u256d\u2500\u2500\u2500\u2500\u2500\u2500\u256e ",
                   " \u256d\u2500\u2500\u2500\u2500\u2500\u2500\u256e ")],
        "caption": "a fine day for no incidents",
    },
    # IN FLIGHT's own mark, and the reason it is not one of the others above: an empty card here
    # means nothing is *happening*, not that nothing is wrong, and the picture the widget's name
    # offers is a rocket standing on its pad -- ready, waiting, and unmistakably not flying.
    "pad": {
        "frame": (("     _/\\_     ", "     _/\\_     "),
                  ("    |####|    ", "    |####|    "),
                  ("   /|####|\\   ", "   /|####|\\   "),
                  ("  __________  ", "  __________  ")),
        "caption": "nothing on the pad",
    },
}


def calm_frame(key, g):
    """The art's rows for one glyph tier, centred in a box both tiers agree on.

    Hand-padded art drifts by a column between tiers and between rows -- the audit
    below caught three of seven doing exactly that. Width comes from measurement.
    """
    raw = CALM[key]["frame"]
    w = max(max(run_width(a) for a, _b in raw), max(run_width(b) for _a, b in raw))
    out = []
    for a, b in raw:
        s = a if g is NF_G else b
        pad = w - run_width(s)
        out.append(" " * (pad // 2) + s + " " * (pad - pad // 2))
    return out


def calm_audit():
    """Art must be square, one cell per column, and free of wide characters."""
    bad = []
    for key, spec in CALM.items():
        for nf_row, pl_row in spec["frame"]:
            if run_width(nf_row) != run_width(pl_row):
                bad.append(f"{key}: tiers differ in width {run_width(nf_row)} vs "
                           f"{run_width(pl_row)} (centring cannot hide this)")
            for ch in nf_row + pl_row:
                if unicodedata.category(ch) == "Co":
                    continue               # private use: one cell by agreement
                if is_wide(ch):
                    bad.append(f"{key}: {ch!r} is East Asian wide per the UCD table")
                if ch != " " and cell_width(ch) != 1 and not (0xE000 <= ord(ch) <= 0xF8FF):
                    bad.append(f"{key}: {ch!r} is not one cell")
        nf, pl = calm_frame(key, NF_G), calm_frame(key, PLAIN_G)
        if len(nf) != len(pl):
            bad.append(f"{key}: tiers have different row counts")
        if {len(r) for r in nf} != {len(r) for r in pl}:
            bad.append(f"{key}: rows disagree on width {sorted({len(r) for r in nf})} "
                       f"vs {sorted({len(r) for r in pl})}")
    return bad
