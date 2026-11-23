"""Tier 1 of the colour system: the reference values, and nothing above them.

These are the only colour literals in the engine. A module below `ui.chroma` may name them; a
widget may not, because a widget that says `#4c9aff` cannot be rethemeed, cannot be checked, and
can only be eyeballed (M11).

Held as a flat set of names rather than a table on purpose, for this step only: step 3 puts the
system and component tiers above these and moves the legibility guarantees now scattered through
the painters into the contract of one resolve function.
"""

from __future__ import annotations

FONT_STACK = ('"Hack Nerd Font Mono", "Hack Nerd Font", "SFMono-Regular", monospace')


# ---------------------------------------------------------------- palette ----
VOID = "#04060a"        # outside the cards


S1 = "#1a2233"          # card surface


S2 = "#243049"          # title strip: an accent tab, not a level


S3 = "#101724"          # the meter track: a shallow well. At #0e131c the empty part of


                        # five stacked tracks out-voiced the fills that were the point
RING = "#2c374e"


GRID = "#4a5a7c"        # baseline: brighter than an interior rule, dimmer than data


GRID_SOFT = "#33405c"   # interior rules: present, but never louder than a bar


AXIS = "#8291ad"


TXT = "#d5dced"


DIM = "#8a95aa"


FAINT = "#6c7b9b"      # tertiary text: still quiet, but readable


ACC = "#7aa2f7"


CYA = "#7dcfff"


GRN = "#9ece6a"


AMB = "#e0af68"


ORG = "#ff9e64"


RED = "#f7768e"       # signal red: used as ink


DANGER = "#b62f3c"    # surface red for the banner: white text clears AA on it


VIO = "#bb9af7"


#: The seventh identity, and the reason there is a seventh: the six original hues -- blue, cyan,
#: amber, purple, red, green -- are all spoken for by core cards, so the first module card could
#: only have been dealt a duplicate. Orchid sits in the one region of the wheel nothing else
#: occupies, clears AA against `TAB_INK` and every surface it is drawn on, and is far enough from
#: both `VIO` and `RED` to stay a separate memory. It is an identity and not a state: no gauge,
#: band or mark may take this colour, because the moment it means "headroom" it stops meaning
#: "the modules card".
MAG = "#d78cba"


WHITE = "#f7f9fc"


TAB_INK = "#080c14"     # the only ink that clears AA on every accent in the palette

#: The light ink every "raise this surface a little" blend mixes toward. It was written out as a
#: literal inside two painters, which is how a palette value escapes the palette (M11).
PAPER = "#dfe7f5"

#: The coolest end of the pressure ramp. It was spelled out twice -- once inside
#: `pressure`, once inside the theme -- which is two values waiting to disagree.
ROOMY = "#4ec9a0"

#: bottom-anchored fractions of a cell, used for the top row of an area chart
EIGHTH = {1: "\u2581", 2: "\u2582", 3: "\u2583", 4: "\u2584",
          5: "\u2585", 6: "\u2586", 7: "\u2587"}


SURFACES = frozenset()   # extra surface colours, if a theme adds any


#: A meter is a dark groove, a wash of the pressure hue, and one saturated cell at
#: the leading edge. Stacked in a table, a saturated body turns five rows into one
#: brown mass; the head alone carries the reading and the wash only carries the extent.
METER_BODY = .42


METER_GLOW = None      # unused: see the note on the head cell in meter()


#: Sub-cell blending of an area chart's top row is deliberately absent: one cell of
#: extra resolution costs a band of one-cell stripes wherever the series is flat.
#: Dimming past this point drops a value below 3:1 on the card, so age beyond it
#: has to be carried by a marker rather than by fading further.
STALE_MAX = .5
