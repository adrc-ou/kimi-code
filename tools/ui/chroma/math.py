"""Colour arithmetic: blending, alpha over a ground, and contrast ratios.

Every derived colour in the interface is produced here from a tier-1 reference value, which is
what lets step 3 resolve the whole system once at startup instead of recomputing the same mix
every frame. That recomputation is a measured cost, not a stylistic one (M9).

Every function here is pure and its domain is a few hundred values -- a palette, not a continuum --
so each is bounded-memoised. That is not the same as the caches in `ui.glyph.width`: those exist
because the same string is measured hundreds of times per frame, while these exist because a
`mix()` is two hex parses and a format, and the frame asked 18 times for one constant blend of two
constant colours. Both are bounded, because a dashboard paints values that never repeat (M9, M10).
"""

from __future__ import annotations

import functools

from ui.chroma.tokens import ACC, AMB, ORG, RED, ROOMY, VOID


@functools.lru_cache(maxsize=4096)
def rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


@functools.lru_cache(maxsize=4096)
def hexs(c):
    r, g, b = c
    return f"#{r:02x}{g:02x}{b:02x}"


@functools.lru_cache(maxsize=8192)
def mix(a, b, t):
    ca, cb = rgb(a), rgb(b)
    return hexs(tuple(round(ca[i] + (cb[i] - ca[i]) * t) for i in range(3)))


@functools.lru_cache(maxsize=8192)
def alpha(c, bg=VOID, t=1.0):
    return mix(bg, c, t)


@functools.lru_cache(maxsize=2048)
def pressure(t):
    """Hue encodes pressure: mint when roomy, amber near the limit, red at it."""
    t = max(0.0, min(1.0, t))
    for lo, hi, a, b in ((0, .62, ROOMY, AMB), (.62, .86, AMB, ORG), (.86, 1, ORG, RED)):
        if t <= hi:
            return mix(a, b, (t - lo) / (hi - lo))
    return RED


@functools.lru_cache(maxsize=1024)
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


@functools.lru_cache(maxsize=8192)
def contrast(a, b):
    """WCAG-ish luminance ratio between two hex colours."""
    def lin(c):
        return c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4

    def lum(h):
        r, g, bl = (v / 255 for v in rgb(h))
        return .2126 * lin(r) + .7152 * lin(g) + .0722 * lin(bl)
    la, lb = lum(a), lum(b)
    return (max(la, lb) + .05) / (min(la, lb) + .05)


@functools.lru_cache(maxsize=4096)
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


@functools.lru_cache(maxsize=2048)
def best_on(bg, cands):
    """The candidate ink with the most separation from whatever is underneath."""
    return max(cands, key=lambda c: contrast(c, bg or VOID))
