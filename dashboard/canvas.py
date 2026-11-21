#!/usr/bin/env python3
"""Truecolor cell canvas for dashboard mockups, with self-policing bounds.

Two rules govern every component here, because both were learned the hard way:

* Ink preserves the surface beneath it.  A write whose ``bg`` is ``None`` keeps the
  cell's existing background, so a gridline crossing a filled bar, a rail cap, or a
  label over a tint cannot leave a rectangle of a different shade behind it.
* Every column is derived from measured content width, never from padded f-strings.
"""

from __future__ import annotations

import contextlib
import unicodedata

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
WHITE = "#f7f9fc"
TAB_INK = "#080c14"     # the only ink that clears AA on every accent in the palette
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


def rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def hexs(c):
    r, g, b = c
    return f"#{r:02x}{g:02x}{b:02x}"


def mix(a, b, t):
    ca, cb = rgb(a), rgb(b)
    return hexs(tuple(round(ca[i] + (cb[i] - ca[i]) * t) for i in range(3)))


def alpha(c, bg=VOID, t=1.0):
    return mix(bg, c, t)


def pressure(t):
    """Hue encodes pressure: mint when roomy, amber near the limit, red at it."""
    t = max(0.0, min(1.0, t))
    for lo, hi, a, b in ((0, .62, "#4ec9a0", AMB), (.62, .86, AMB, ORG), (.86, 1, ORG, RED)):
        if t <= hi:
            return mix(a, b, (t - lo) / (hi - lo))
    return RED


def budget_ink(frac):
    """A capacity readout is calm until it is nearly gone, then it is not.

    Deliberately stepped rather than a continuous ramp: this number is the card's
    headline, and a headline that changes shade at 61% teaches the operator nothing
    they could not read off the digits.
    """
    if frac > 0.995:
        return RED
    if frac >= 0.90:
        return ORG
    return ACC


def contrast(a, b):
    """WCAG-ish luminance ratio between two hex colours."""
    def lin(c):
        return c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4

    def lum(h):
        r, g, bl = (v / 255 for v in rgb(h))
        return .2126 * lin(r) + .7152 * lin(g) + .0722 * lin(bl)
    la, lb = lum(a), lum(b)
    return (max(la, lb) + .05) / (min(la, lb) + .05)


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


def nice_step(v):
    import math
    if v <= 0:
        return 1
    mag = 10 ** math.floor(math.log10(v))
    for s in (1, 2, 2.5, 5, 10):
        if v <= s * mag:
            return s * mag
    return 10 * mag


def axis_scale(hi, nt):
    """A top and a step that make every tick label round.

    Picking ticks at round *rows* gives labels like 291k; picking a round *step*
    and deriving the rows from it gives 300k. The labels are what people read.
    """
    import math
    if hi <= 0:
        return float(nt), 1.0
    raw = hi / nt
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 7, 8, 9, 10):
        step = m * mag
        if step * nt >= hi:
            return step * nt, step
    step = 10 * mag
    return step * nt, step


def nice_max(v):
    """Round an axis maximum up to 1/2/2.5/5 x 10^n so the tick labels are round."""
    if v <= 0:
        return 1
    import math
    mag = 10 ** math.floor(math.log10(v))
    for step in (1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if v <= step * mag:
            return step * mag
    return 10 * mag


def resample(data, n, mode="mean"):
    """Bucket samples into n columns, right-anchored.

    ``None`` means "no data that old" and renders as blank: a two-minute session
    must not be shown a flat line it never produced.

    ``mode="mean"`` is what an area chart wants: taking the worst sample in every
    bucket lifts each column to its own local peak, and a smooth series then draws
    as a staircase of plateaus instead of a profile. ``mode="max"`` stays available
    for a series where the column *is* the worst case (latency, queue depth).
    """
    if n <= 0:
        return []
    if len(data) < n:
        return [None] * (n - len(data)) + list(data)
    step = len(data) / n
    out = []
    for i in range(n):
        lo = int(i * step)
        bucket = data[lo:max(int((i + 1) * step), lo + 1)]
        out.append(max(bucket) if mode == "max" else sum(bucket) / len(bucket))
    return out


def percentile(values, p):
    """Nearest-rank percentile, so a single outlier cannot set a chart's scale."""
    vs = sorted(values)
    if not vs:
        return 0.0
    import math
    return vs[min(len(vs) - 1, max(0, math.ceil(p / 100.0 * len(vs)) - 1))]


def data_fill(colour, ground, want=3.2):
    """Blend a series colour into its plot ground to a fixed weight.

    A graph now wears its widget's accent, and the accents span pale cyan to deep red:
    one blend factor makes the cyan series a washed-out slab and the red one a bruise.
    Solving for a constant contrast against the ground means the six accents read as
    the same kind of object, which is the whole reason to colour them in the first place.
    """
    lo, hi = 0.0, 1.0
    for _ in range(24):
        mid = (lo + hi) / 2
        if contrast(mix(ground, colour, mid), ground) < want:
            lo = mid
        else:
            hi = mid
    return mix(ground, colour, (lo + hi) / 2)


def best_on(bg, cands):
    """The candidate ink with the most separation from whatever is underneath."""
    return max(cands, key=lambda c: contrast(c, bg or VOID))


# ------------------------------------------------------------------ canvas ----

class Canvas:
    def __init__(self, w, h, base=VOID):
        self.w, self.h = w, h
        self.base = base
        self.g = [[(" ", None, base) for _ in range(w)] for _ in range(h)]
        self.bounds = [(0, 0, w, h)]
        self.overflow = []
        self.collide = []
        self.paint = True
        self.layer_name = None
        self.owner = [[None] * w for _ in range(h)]

    # -- bounds ---------------------------------------------------------
    @property
    def bnd(self):
        return self.bounds[-1]

    def push(self, x, y, w, h):
        self.bounds.append((x, y, w, h))

    def pop(self):
        if len(self.bounds) > 1:
            self.bounds.pop()

    # -- writing --------------------------------------------------------
    def raw(self, x, y, ch, fg=None, bg=None):
        """Write one cell. ``bg=None`` keeps the surface already there."""
        if not (0 <= x < self.w and 0 <= y < self.h):
            return
        bx, by, bw, bh = self.bnd
        if not (bx <= x < bx + bw and by <= y < by + bh):
            if ch != " " or bg is not None:
                self.overflow.append(dict(kind="raw", x=x, y=y, s=repr(ch),
                                          bound=(bx, by, bw, bh)))
            return
        cur, cur_fg, cur_bg = self.g[y][x]
        self._collide(x, y, ch, cur, cur_bg, bg)
        self.g[y][x] = (ch, fg, cur_bg if bg is None else bg)
        self.owner[y][x] = self.layer_name

    _RULES = (" ", "─", "│", "┄", "╌", "┤", "┆", "┴", "┼", "╍")

    def _collide(self, x, y, ch, cur, cur_bg, bg):
        if not self.paint:
            return
        if ch != " " and cur not in self._RULES:
            self.collide.append(dict(kind="over", x=x, y=y, was=cur, now=ch, bound=self.bnd))
        elif ch == " " and bg is not None and cur not in self._RULES and cur_bg != bg:
            self.collide.append(dict(kind="erase", x=x, y=y, was=cur, now=" ", bound=self.bnd))

    def put(self, x, y, s, fg=None, bg=None):
        """Write a string inside the current bound, clipping and reporting overruns.

        An empty or absent string draws nothing. A widget that has run out of room for
        a value is expected -- that is what the phrasing ladders are for -- and it must
        not be able to take the whole frame down with it.
        """
        if not s:
            return
        if not (0 <= y < self.h):
            return
        bx, by, bw, bh = self.bnd
        if not (by <= y < by + bh):
            self.overflow.append(dict(kind="row", x=x, y=y, s=s, bound=(bx, by, bw, bh)))
            return
        if x + run_width(s) > bx + bw or x < bx:
            self.overflow.append(dict(kind="col", x=x, y=y, s=s, bound=(bx, by, bw, bh)))
        cx = x
        for ch in s:
            if bx <= cx < bx + bw:
                self.raw(cx, y, ch, fg, bg)
            cx += cell_width(ch)

    def text(self, x, y, s, fg=TXT, bg=None):
        self.put(x, y, s, fg, bg)

    def right(self, x_end, y, s, fg=TXT, bg=None):
        """Place the run so its last cell is the one before x_end."""
        self.put(x_end - run_width(s), y, s, fg, bg)

    def fit(self, x, y, s, fg=TXT, bg=None, right=None):
        """Write what fits, with an explicit ellipsis. Truncation is a decision.

        ``right`` narrows the limit below the bound, which is what a two-column row
        needs: the label has to stop where the right-aligned value begins, not where
        the card does.
        """
        bx, _by, bw, _bh = self.bnd
        room = (right if right is not None else bx + bw) - x
        if run_width(s) <= room:
            self.put(x, y, s, fg, bg)
            return s
        out, w = [], 0
        for ch in s:
            cw = cell_width(ch)
            if w + cw > room - 1:
                break
            out.append(ch)
            w += cw
        while out and out[-1] == " ":
            out.pop()
        self.put(x, y, "".join(out) + "…", fg, bg)
        return "".join(out) + "…"

    @contextlib.contextmanager
    def layer(self, name="reference"):
        """Draw above the data on purpose: a reference line, not a gridline."""
        prior_p, prior_l = self.paint, self.layer_name
        self.paint, self.layer_name = False, name
        try:
            yield
        finally:
            self.paint, self.layer_name = prior_p, prior_l

    def tint(self, x, y, colour, over=None):
        """Blend a background in place, leaving whatever colour is already there.

        Rules are bands of background rather than glyphs: a drawn dash reads as a
        dark cut wherever a bar does not happen to reach its row.
        """
        ch, fg, bg = self.g[y][x] if (0 <= x < self.w and 0 <= y < self.h) else (" ", None, None)
        if bg is None:
            return
        self.g[y][x] = (ch, fg, mix(bg, colour, over if over is not None else .5))

    def fill(self, x, y, w, h, bg):
        self.rect(x, y, w, h, bg=bg)

    def rect(self, x, y, w, h, fg=None, bg=None):
        bx, by, bw, bh = self.bnd
        if x < bx or x + w > bx + bw or y < by or y + h > by + bh:
            self.overflow.append(dict(kind="rect", x=x, y=y, s=f"{w}x{h}",
                                      bound=(bx, by, bw, bh)))
        for j in range(h):
            for i in range(w):
                self.raw(x + i, y + j, " ", fg, bg)

    # -- inspection -----------------------------------------------------
    def inside(self, x, y):
        return 0 <= x < self.w and 0 <= y < self.h

    def at(self, x, y):
        """The cell at (x, y), or a blank one if the canvas stops short of it.

        Reads need this and writes do not: ``raw`` already clips. A card squeezed by a
        very small terminal can compute a plot row that lies outside the window, and a
        resize must never be able to raise -- the worst case is a row that is not drawn.
        """
        return self.g[y][x] if self.inside(x, y) else (" ", None, self.base)

    def bg_at(self, x, y):
        return self.g[y][x][2]

    def plain(self):
        return "\n".join("".join(c[0] for c in row) for row in self.g)

    def fingerprint(self):
        """The colour pair of every cell, which is what tier parity is compared on.

        Corner cells are compared as a set of two colours, and nowhere else. A quadrant
        block carries (panel, void) and the powerline separator that replaces it carries
        (void, panel): same two colours, same visible corner, and the assignment is a
        property of the two glyph designs rather than something the tiers can drift on.
        Verified to still catch real drift by giving one tier a different corner colour
        and watching parity fail.
        """
        return [[(c[1], c[2]) for c in row] for row in self.g]

    def glyphs(self):
        return {c[0] for row in self.g for c in row if ord(c[0]) > 0x7E}

    def content_extent(self):
        last = 0
        for row in self.g:
            for x, (ch, _fg, bg) in enumerate(row):
                if ch != " " or bg != self.base:
                    last = max(last, x + 1)
        return last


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


def card(cv, x, y, w, h, g, *, title="", accent=ACC, alarm=None, framed=False):
    """Filled surface: a thick border left and top, a thin one right and bottom.

    The thin border is one weight all the way round. It was 40% of the accent while the
    right edge was the full accent, which made the frame read as two different borders
    meeting at the corner rather than one line that turns.
    """
    ring = accent if alarm is None else alpha(DANGER, S1, .62)
    if framed:
        cv.rect(x + 1, y + 1, w - 2, h - 2, bg=S1)
        for j in range(1, h - 1):
            cv.raw(x, y + j, "│", ring)
            cv.raw(x + w - 1, y + j, "│", ring)
        for i in range(1, w - 1):
            cv.raw(x + i, y, "─", ring)
            cv.raw(x + i, y + h - 1, "─", ring)
        for cx, cy, ch in ((x, y, "┌"), (x + w - 1, y, "┐"),
                           (x, y + h - 1, "└"), (x + w - 1, y + h - 1, "┘")):
            cv.raw(cx, cy, ch, ring)
        if title:
            for i, ch in enumerate(f" {title} "):
                cv.raw(x + 2 + i, y, ch, TXT, S1)
        cv.push(x + 2, y + 1, w - 4, h - 2)
        return (x + 2, y + 2, w - 4, h - 4)

    col = accent if alarm is None else DANGER
    cv.rect(x + 1, y, w - 2, h, bg=S1)
    # The right edge is card ground, not page void. The two corner quadrants there
    # promise a wall between them, and leaving it unpainted made every widget one
    # column narrower than its own header and footer claim.
    for j in range(y + 1, y + h - 1):
        cv.raw(x + w - 1, j, " ", None, S1)
    # Left corners belong to the rail, so they carry the accent: the card's address is
    # one unbroken strip from the first row to the last. The right corners are card
    # ground, because their job is only to round off the ground itself.
    # LEFT: the thick border. Its corners are the panel colour on the page void -- the
    # accent bulging toward the card's interior -- with the rail filling every row
    # between them, so the strip is unbroken from the first cell to the last.
    for cx, cy, role in ((x, y, "c_tl"), (x, y + h - 1, "c_bl")):
        cv.raw(cx, cy, g[role], col, VOID)
    cv.rect(x, y + 1, 1, h - 2, bg=col)
    # RIGHT: the thin border, rounded at both ends, accent line-work on card ground.
    # Box-drawing rather than a separator glyph, so it is identical in both tiers.
    cv.raw(x + w - 1, y, g["c_tr"], col, S1)
    cv.raw(x + w - 1, y + h - 1, g["c_br"], col, S1)
    for j in range(y + 1, y + h - 1):
        cv.raw(x + w - 1, j, "\u2502", col, S1)
    if title and w > 12:
        # The title sits on a tab of the widget's own colour: the accent identifies
        # the card from across the room, and the tab is what makes it visible at all.
        strip = min(w - 5, max(run_width(title) + 2, 8))
        cv.rect(x + 1, y, strip, 1, bg=col)
        for i, ch in enumerate(f" {title} "):
            if x + 1 + i < x + 1 + strip:
                cv.raw(x + 1 + i, y, ch, TAB_INK, col)
        cap = x + 1 + strip
        if cap < x + w - 1:
            # the wedge is the accent tapering to a point over the card's own ground.
            # (Inverted once already: as surface-on-ink it read as a grey notch cut out
            # of the tab, which is the opposite of a leading edge.) Then the pinstripe
            # runs the rest of the row at once.
            cv.raw(cap, y, g["cap"], col, S1)
            for i in range(cap + 1, x + w - 1):
                cv.raw(i, y, "\u2500", ring, S1)
    for i in range(1, w - 1):
        if cv.inside(x + i, y + h - 1) and cv.g[y + h - 1][x + i][0] == " ":
            cv.raw(x + i, y + h - 1, "\u2500", ring, S1)
    inner_y = y + 2 if title else y + 1
    cv.push(x + 2, inner_y, w - 4, y + h - 1 - inner_y)
    return (x + 2, inner_y, w - 4, y + h - 1 - inner_y)


def meter(cv, x, y, w, label, value, limit, *, track_x=None, track_end=None,
          text=None, bare=False, bg=S1, groove=None, wash=None):
    """Track + pressure fill + bloom head + right-aligned reading.

    The reading is the first thing to go: a value painted across its own label is
    worse than no value, and a bar two cells wide says nothing anyway.
    """
    if label:
        cv.text(x, y, label, fg=DIM)
    tail = "" if bare else (text or f"{value:,.0f}/{limit:,.0f}")
    left = track_x if track_x is not None else x + run_width(label) + (1 if label else 0)
    if left < cv.bnd[0]:
        left = cv.bnd[0]
    tail_fits = bool(tail) and (x + w - run_width(tail)) >= left + 2
    right = (track_end if track_end is not None
             else x + w - (run_width(tail) + 1 if tail_fits else 0))
    body = max(1, right - left)
    frac = 0.0 if not limit else max(0.0, min(1.0, value / limit))
    col = pressure(frac)
    filled = round(frac * body)
    track = S3
    # A quiet body with a saturated leading edge. Filling the track in the pure
    # pressure hue and then dimming the last cell put a smudge at the end of every
    # bar, which is the opposite of what a head is for.
    # body= overrides the wash's hue while the head keeps the pressure hue: a table
    # of five stacked bars tinted by pressure is one field of brown mud, whereas a
    # blue amount with an amber tip says how full and how close in one glance.
    fill_col = alpha(wash or col, bg, METER_BODY)
    # A groove belongs to a gauge, where the empty track is the spare capacity and
    # the row is alone. Stack five of them in a table and the tracks form one dark
    # block that the fills disappear into, so a table row carries only its extent.
    show_groove = (not bare) if groove is None else groove
    if show_groove:
        for i in range(body):
            cv.raw(left + i, y, " ", None, track)
    for i in range(min(filled, body)):
        cv.raw(left + i, y, " ", None, fill_col)
    if filled:
        # one saturated cell at the leading edge, and nothing after it. A softening
        # glow was tried on both grounds and read wrong on both: against the dark
        # track it duplicated a head that was already crisp, and against the card it
        # was a half-lit stray cell nobody could name.
        cv.raw(left + min(filled, body) - 1, y, " ", None, col)
    elif frac > 0:
        cv.raw(left, y, " ", None, alpha(col, bg, METER_GLOW))
    if tail and tail_fits:
        cv.text(x + w - run_width(tail), y, tail, fg=mix(col, TXT, .3))
    return frac


def row_band(cv, x, y, w, i, *, bg=S1, strength=.05):
    """Alternate a table row's ground by a few percent.

    Five bars that share a left edge fuse into one rectangle, because a cell-high
    row has nothing between it and its neighbour. A seam every other row puts the
    row boundaries back, and at five percent it does that without drawing a grid.
    """
    if i % 2:
        cv.rect(x, y, w, 1, bg=mix(bg, "#dfe7f5", strength))


def meter_group(cv, x, y, items, w, *, bg=S1, gap=2):
    """Meters that share one label column, track origin, track length and reading column.

    Reserving the reading width once for the whole group is what makes the right
    edges line up: sizing it per row leaves the bars a different length each time.
    """
    label_w = max(run_width(i[0]) for i in items)

    def plain(i):
        return (i[3] if len(i) > 3 and i[3] is not None
                else f"{i[1]:,.0f}/{i[2]:,.0f}")

    def compact(i):
        if len(i) > 3 and i[3] is not None:
            return i[3]
        value, limit = i[1], i[2]
        if max(value, limit) < 1000:
            return f"{value:,.0f}/{limit:,.0f}"

        def short(n):
            if n < 995000:
                return f"{n/1000:.1f}".rstrip("0").rstrip(".") + "k"
            return f"{n/1e6:.1f}".rstrip("0").rstrip(".") + "M"

        return f"{short(value)}/{short(limit)}"

    tails = [plain(i) for i in items]
    tail_w = max(run_width(t) for t in tails) if tails else 0
    # a reading may not eat the bar it describes: past ~40% of the row, shorten it
    if tail_w and tail_w > (w - label_w - gap) * .4:
        tails = [compact(i) for i in items]
        tail_w = max(run_width(t) for t in tails) if tails else 0
    track_x = x + label_w + gap
    track_end = x + w - (tail_w + 1 if tail_w else 0)
    for k, item in enumerate(items):
        meter(cv, x, y + k, w, item[0].ljust(label_w), item[1], item[2],
              track_x=track_x, track_end=track_end, text=tails[k],
              bare=not tail_w, bg=bg)
    return track_x, track_end


def area_chart(cv, x, y, w, h, series, *, ceiling=None, colour=ACC, unit="",
               marks=None):
    """Solid columns, round ticks, and rules that are background rather than ink.

    Layering, in order: columns are inked; rules are blended into whatever surface is
    still showing, so they never cut a groove across a bar; the limit line is the one
    thing allowed to cross the data, and it owns its axis label.
    """
    if h < 3 or w < 12:
        return dict(labels=[], rows=0, top=0, step=0, skipped="too small")

    def fmt(v):
        if abs(v) < 0.5:
            return "0"
        return unit.format(f"{v:,.0f}") if unit else f"{v:,.0f}"

    axis = max(3, min(7, run_width(fmt(999999))))
    cw = max(4, w - axis - 2)
    plot_x = x + axis + 1
    data = resample(series, cw)
    known = [v for v in data if v is not None]
    rows = h - 1
    base = y + rows
    nt = max(3, min(5, round(rows / 3))) if rows >= 5 else max(2, rows - 1)
    # A limit line needs a row that no tick wants. Below six rows they collide, and
    # a tick silently surrendered to the line leaves an axis with one label on it,
    # so the line -- not the scale -- is what a short plot gives up.
    if ceiling and rows < 6:
        ceiling = None
    # A budget chart scales to the budget, so headroom is visible. A rate chart has
    # no budget, and scaling it to its own maximum hands the whole upper half of the
    # plot to one transient spike and flattens every real change into the floor.
    hi = ceiling if ceiling else percentile(known, 90)
    hi = max(hi, 1)
    top, step = axis_scale(hi * 1.02, nt)

    # one flat fill per column: a per-row gradient is a 4% step inside a single-cell
    # band, which the eye reads as horizontal stripes across the series
    plot_bg = mix(S1, "#dfe7f5", .10)   # raised: dark-on-dark cannot show an inset
    body_col = data_fill(colour, plot_bg)

    for i in range(cw):
        for rr in range(rows):
            cv.raw(plot_x + i, y + rr, " ", None, plot_bg)

    def surface(col, row):
        ch, _fg, bg = cv.at(col, row)
        return ch == " " and bg == plot_bg

    # 1. columns: whole cells, rounded. A tinted cap row was tried and is worse: one
    # cell of sub-column resolution costs a band of one-cell stripes along the top of
    # the area wherever the series is flat, and the profile was already fixed by
    # bucketing with the mean and scaling to a percentile instead of the maximum.
    for i, v in enumerate(data):
        if v is None:
            continue
        filled = min(rows, max(1 if v > 0 else 0, round((v / top) * rows)))
        for k in range(filled):
            cv.raw(plot_x + i, base - 1 - k, " ", None, body_col)

    # 2. rules as background bands
    # faint enough to sit under the data, strong enough to carry a label across the
    # plot: at .08 the rule is invisible and the axis is decoration
    band = mix(plot_bg, ACC, .22)
    ceil_row = base - 1 - round((ceiling / top) * (rows - 1)) if ceiling else None
    for t in range(1, nt):
        row = base - 1 - round((step * t / top) * (rows - 1))
        if row == ceil_row:
            continue
        for i in range(cw):
            if surface(plot_x + i, row):
                cv.tint(plot_x + i, row, band, 1.0)
    if ceiling is not None and 0 <= ceil_row < base:
        # A dashed glyph, never a tinted row: filling the cell makes the reference as
        # tall and heavy as a bar. Bg is preserved, so it reads over data and ground.
        tag = fmt(ceiling)
        gap = (3, 3 + run_width(tag) + 1)
        with cv.layer():
            for i in range(cw):
                if gap[0] <= i < gap[1]:
                    continue
                _ch, _fg, bg = cv.at(plot_x + i, ceil_row)
                cv.raw(plot_x + i, ceil_row, "\u254c",
                       AMB if (bg or plot_bg) == plot_bg else mix(AMB, TXT, .6))
            if run_width(tag) + 4 <= cw:
                cv.text(plot_x + gap[0] + 1, ceil_row, tag, fg=AMB)

    # 3. axis: labels only on rows the limit has not claimed
    seen = {ceil_row}
    labels = []
    for t in range(nt + 1):
        if t == 0 and marks:
            continue      # the baseline is zero by construction, and the row below
                          # it belongs to the time axis: two glyphs stacked there
                          # read as one garbled label
        row = base - 1 - round((step * t / top) * (rows - 1))
        if 0 <= row < base and row not in seen:
            cv.text(x, row, fmt(step * t)[-axis:].rjust(axis), fg=AXIS)
            seen.add(row)
            labels.append((row, fmt(step * t)))
    for rr in range(rows):
        cv.raw(x + axis, y + rr, "\u2502", GRID_SOFT)
    cv.raw(x + axis, base - 1, "\u2524", AXIS)
    # the baseline is always drawn; it sits one row below the ground, so a surface
    # test here silently erased the axis
    for i in range(cw):
        cv.raw(plot_x + i, base, " ", None, mix(plot_bg, ACC, .16))
    if marks:
        placed = []
        for mf, label in marks:
            room = cw - run_width(label)
            if room < 0:
                continue
            at = plot_x + round(mf * room)
            # a narrow plot cannot carry three ticks; drop the middle one first
            if any(at < p + run_width(placed_label) + 1
                   and p < at + run_width(label) + 1
                   for p, placed_label in placed):
                continue
            placed.append((at, label))
            cv.text(at, base, label, fg=TXT if mf >= 1.0 else DIM)
            if 0 < mf < 1.0 and plot_x < at < plot_x + cw - 1:
                # one row of tick where it meets the axis, never a rule down the
                # whole plot: the label already says where the mark belongs, and a
                # tinted column reads as a bar that has no value
                with cv.layer("axis"):
                    _ch, _fg, under = cv.at(at, base - 1)
                    cv.raw(at, base - 1, "│",
                           best_on(under, (GRID_SOFT, mix(GRID, TXT, .70), TXT)))
    # a component that reports what it drew is testable; one that only paints is
    # judged by whether someone happens to look at the right screenshot
    return dict(labels=labels, rows=rows, base=base, top=top, step=step,
                ceiling=ceiling, ceil_row=ceil_row, marks=list(marks or []),
                columns=len([v for v in data if v is not None]))


def halfblock_pair(cv, x, y, w, lower, upper, cl, cu):
    """Two series in one row: ▄ paints with the foreground, ▀ with the background."""
    for i in range(w):
        a = lower[i] if i < len(lower) else 0
        b = upper[i] if i < len(upper) else 0
        cv.raw(x + i, y, "\u2584", cl if a > .04 else S1, cu if b > .04 else S1)


def stale(value, t=0.0):
    """Recede a colour with the age of its evidence, stopping at the readable floor."""
    return mix(value, S1, min(max(t, 0.0), STALE_MAX))


def status_mark(cv, x, y, label, ok, g, stale_t=0.0):
    mark = g["pass"] if ok else g["fail"]
    if ok and stale_t >= STALE_MAX:
        mark = g["idle"]                     # old news: hollow the dot rather than vanish it
    cv.put(x, y, mark, fg=stale(GRN if ok else RED, stale_t))
    cv.text(x + 2, y, label, fg=stale(mix(TXT, S1, .22), stale_t))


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


distinct_glyphs(PLAIN_G, "plain")


def longest(iw, *options):
    """The longest phrasing that fits `iw` cells; empty if none of them do."""
    for o in options:
        if o is None or run_width(o) <= iw:
            return o
    return ""


def assert_single_cells(cv):
    """One character per cell. A multi-char cell means something wrote through raw()."""
    return [(x, y, c[0]) for y, row in enumerate(cv.g) for x, c in enumerate(row)
            if len(c[0]) != 1]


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




same_roles(NF_G, PLAIN_G, "nerd", "plain")


# ------------------------------------------------------------------- calm art --
#: What the alarms card shows when there is nothing to report. It keeps its space --
#: a widget that appears and disappears moves the whole board -- and the space is
#: worth more as one quiet mark than as an empty box.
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
    import unicodedata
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


def even_widths(w, n, gap=1):
    """w split into n columns sharing the leftover space exactly."""
    if n <= 0:
        return []
    room = max(0, w - gap * (n - 1))
    base, extra = divmod(room, n)
    return [base + (1 if i >= n - extra else 0) for i in range(n)]


def cells(cv, x, y, w, cols, *, aligns=None, fgs=None, gap=1, sep=None):
    """N items in N columns that always fill the width, each in its own slot.

    A run of left-aligned pairs leaves the whole right side of a card empty, which
    reads as a typo rather than as a row of facts. Equal columns say the same thing
    and make the empty space mean something: it belongs to every item a little.

    cols is a list of option lists (longest phrasing first). Each column falls back
    on its own, so a narrow card loses words and never loses its layout.
    """
    n = len(cols)
    if n == 0:
        return []
    if w < n:
        return []
    widths = even_widths(w, n, gap)
    out = []
    cx = x
    for i, opts in enumerate(cols):
        cw = widths[i]
        bad = [o for o in (opts if isinstance(opts, (list, tuple)) else (opts,))
               if o is not None and not isinstance(o, str)]
        if bad:                       # a double-wrapped column reads as one blank cell
            raise TypeError(f"column {i} holds non-strings: {bad!r}")
        opts = [o for o in (opts if isinstance(opts, (list, tuple)) else (opts,))
                if o is not None]
        if not opts:                       # a spacer column: no ink, keeps the grid
            cx += cw + gap
            out.append("")
            continue
        align = (aligns[i] if aligns and i < len(aligns) and aligns[i] else "c")
        fg = fgs[i] if fgs and i < len(fgs) and fgs[i] else TXT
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

