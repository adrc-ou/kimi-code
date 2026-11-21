"""The two glyph registers, and the rules that keep them telling the same story.

Nerd Fonts is an affordance and not a feature, so a register is a table of roles rather than a
branch in the painters: the plain register is what ships by default, and both must occupy identical
cells or the layout underneath them would differ per user (M13). The checks here run at import,
because a
table that drifted is caught by the interpreter rather than by someone noticing a border is one
cell off in a font they do not own.
"""

from __future__ import annotations

from ui.glyph.width import is_wide, run_width

# -------------------------------------------------------------- glyph tiers --

# Corner pairing is now identical in both tiers, so parity needs no exemption: it
# compares every cell as an ordered (ink, surface) pair, with nothing forgiven.
def check_tier(g, name):
    """Every role must be exactly one cell. A wide glyph shifts a whole column."""
    bad = {k: v for k, v in g.items() if run_width(v) != 1}
    wide = {k: v for k, v in g.items() if len(v) == 1 and is_wide(v)}
    if bad or wide:
        raise AssertionError(f"{name}: roles must be one narrow cell -> {bad} {wide}")
    return g


def same_roles(a, b, an, bn):
    """The tiers must offer the same vocabulary, or one of them renders a blank."""
    if set(a) != set(b):
        raise AssertionError(f"role sets differ: {an} only "
                             f"{sorted(set(a) - set(b))}, {bn} only {sorted(set(b) - set(a))}")
    return True


NF_G = check_tier({
    "cap": "\ue0b0",
    # The thick border's left corners, painted as accent ink on the page void: the
    # triangle points inward and down at the top, inward and up at the bottom. Paired
    # with the stepped ▟/▜ of the fallback tier, which describe the same two corners
    # without the font. The right corners are shared box-drawing, identical either way.
    "c_tl": "\ue0ba", "c_bl": "\ue0be",
    "c_tr": "\u256e", "c_br": "\u256f",    # ╮ ╯
    "pass": "\uf058", "fail": "\uf057", "alert": "\uf06d",
    # six plane-15 Material Design Icons; authored as single codepoints, never as the
    # surrogate pairs they were sent as -- a lone surrogate is not one character and
    # every width check in this file would then be a lie
    "gauge": "\U000F150A", "chart": "\U000F04C5", "server": "\uf233",
    "spin": "\uf110", "stack": "\uf1c0", "req": "\U000F001D",
    "lanes": "\U000F0461", "mod": "\U000F0431", "warn": "\U000F1238",
    "key": "\uf084", "clock": "\uf017", "refresh": "\uf021", "term": "\uf120",
    "bell": "\uf0f3", "power": "\uf240",
    "bolt": "\uf0e7", "dot": "\uf111", "idle": "\uf10c", "play": "\uf04b",
    "info": "\uf05a", "help": "\uf059", "stop": "\uf04d", "tag": "\uf02b",
    "drain": "\uf04c",
}, "nerd")


PLAIN_G = check_tier({
    "cap": "\u25b8",     # ▸  powerline cap
    "c_tl": "\u259f", "c_bl": "\u259c",     # ▟ ▜ stepped rounds
    "c_tr": "\u256e", "c_br": "\u256f",    # ╮ ╯ same as the other tier: not PUA
    "pass": "\u25cf",     # ●  healthy
    "fail": "\u25b2",     # ▲  failing
    "warn": "\u25b3",     # △  warning
    "alert": "\u25c6",    # ◆  an active alarm
    "gauge": "\u25d5",    # ◕  capacity
    "chart": "\u25d0",    # ◐  throughput
    "spin": "\u25cc",     # ◌  in progress
    "lanes": "\u2263",    # ≣  parallel channels
    "req": "\u2237",      # ∷  several parallel items -- a list of live requests. Chosen
                           #    over the obvious ☰ (U+2630), which Unicode 18 reclassified
                           #    as wide, and over ≡, which reads as a bigger ≣ from a seat
    "stack": "\u25a4",    # ▤  stacked layers, distinct from the rack grid beside it
    "mod": "\u25fb",      # ◻  a packaged module
    "server": "\u25a6",   # ▦  a rack of machines
    "key": "\u2318",      # ⌘  credential
    "clock": "\u25f7",    # ◷  elapsed
    "refresh": "\u21bb",  # ↻  restart
    "term": "$",           # $  a shell
    "bell": "\u25d9",     # ◙  notifications
    "power": "\u25c9",    # ◉  awake
    "bolt": "\u21af",     # ↯  brand / activity
    "dot": "\u25ce",      # ◎  an event, distinct from a status dot
    "idle": "\u25cb",     # ○  hollow: not currently used
    "play": "\u25b9",     # ▹  running
    "info": "\u25a1",     # □  informational
    "help": "?",
    "stop": "\u25aa",     # ▪  stopped
    "tag": "\u25ad",      # ▭  a swatch
    "drain": "\u25a0",    # ■  draining
}, "plain")


def distinct_glyphs(g, name):
    """Two roles wearing the same glyph is a legibility bug in a different costume."""
    seen = {}
    for k, v in g.items():
        if v in seen and not (v.isascii() and v in ("?", "$")):
            raise AssertionError(f"{name}: roles {seen[v]} and {k} both render {v!r}")
        seen[v] = k


def assert_single_cells(cv):
    """One character per cell. A multi-char cell means something wrote through raw()."""
    return [(x, y, c[0]) for y, row in enumerate(cv.g) for x, c in enumerate(row)
            if len(c[0]) != 1]


# Self-validation at import, so a register that drifted is caught by the interpreter rather than by
# someone noticing a border sits one cell off in a font they do not happen to have installed.
distinct_glyphs(PLAIN_G, "plain")
same_roles(NF_G, PLAIN_G, "nerd", "plain")
