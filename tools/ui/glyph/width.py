"""How many cells a character occupies, and how wide a run of them is.

Private-use codepoints are the Nerd Font icons and occupy one cell; combining marks occupy none; and
the East Asian Ambiguous class occupies one or two depending on the terminal, which is why nothing
may be assumed narrow and why the plain register's checkbox is ASCII `[x]` (M14).

The shapes here are chosen for cost, because this is the hottest code in the engine: one frame of
the approved board asked for a character's width about half a million times, which was 47% of the
paint. Two things fix it, and both keep the answer identical.

`is_wide` used to walk 61 range tuples per character. The ranges are now folded into a byte per
codepoint once, at import, from the same vendored table -- so the answer still comes from the
published UCD rather than from the host's copy, which was the entire reason for vendoring it, and
the scan becomes an index.

`cell_width` and `run_width` are memoised with *bounded* caches. Bounded matters here more than it
usually would: a dashboard paints strings that never repeat -- an age becomes `41.0s` then `41.1s`,
a request id is fresh every time -- and an unbounded cache over those is a memory leak with a
latency win attached, against a budget that says 40 MB (M9, M10).
"""

from __future__ import annotations

import functools
import unicodedata

from ui.glyph.ucd import WIDE_BMP

#: One byte per BMP codepoint: 2 where the UCD says Wide or Fullwidth, 1 elsewhere. The astral
#: planes are answered by the range scan below, which is correct and cold -- nothing in either
#: glyph register reaches past the BMP except the plane-15 Material icons, and those are private
#: use anyway.
_WIDE_TABLE = bytearray(0x10000)
for _start, _end in WIDE_BMP:
    _WIDE_TABLE[_start:_end + 1] = b"\x02" * (_end - _start + 1)

#: Categories that occupy no advance of their own: combining marks, format characters, and the
#: control/surrogate/unassigned classes this renderer must never emit a cell for.
_ZERO_CATEGORY = frozenset({"Mn", "Me", "Cf", "Cc", "Cs", "Cn"})


def is_wide(ch):
    """True when the published UCD says this codepoint occupies two cells."""
    cp = ord(ch)
    if cp < 0x10000:
        return _WIDE_TABLE[cp] == 2
    return any(start <= cp <= end for start, end in WIDE_BMP)


@functools.lru_cache(maxsize=8192)
def _cell_width_cached(ch, ambiguous):
    """The width of one character, memoised. Split out so the public function stays the doc."""
    category = unicodedata.category(ch)
    # `combining()` and the category set are not the same question. A spacing combining mark is
    # `Mc`, which is not in the zero-width categories, but carries a non-zero canonical combining
    # class -- U+1715 KHMER SIGN BELOKING COCANTIC is one -- and the renderer has always counted
    # those as no
    # advance of their own. Dropping the call because "the categories already cover it" changes the
    # answer for 30-odd codepoints, which an exhaustive sweep over the whole UCD caught.
    if unicodedata.combining(ch) or category in _ZERO_CATEGORY:
        return 0
    if category == "Co":                   # private use: a Nerd Font icon, one cell
        return 1
    if is_wide(ch):                        # the published UCD, not the host's copy
        return 2
    if unicodedata.east_asian_width(ch) == "A":
        return ambiguous
    return 1


def cell_width(ch, ambiguous=1):
    return _cell_width_cached(ch, ambiguous)


def _plain_run(ch):
    """True when a browser will not substitute a different advance for this glyph."""
    o = ord(ch)
    return o < 0x7F or (0xA0 < o < 0x2500)


@functools.lru_cache(maxsize=16384)
def _run_width_cached(s, ambiguous):
    return sum(_cell_width_cached(c, ambiguous) for c in s)


def run_width(s, ambiguous=1):
    return _run_width_cached(s, ambiguous)


def cache_info():
    """Hit and miss counts, so the budget check can assert the caches are doing their job.

    Exposed as plain data rather than leaving callers to reach through the private function names,
    because a test that touches an underscore breaks on any rename and these numbers are part of the
    performance contract (M9).
    """
    out = {}
    for label, fn in (("cell_width", _cell_width_cached), ("run_width", _run_width_cached)):
        info = fn.cache_info()
        out[label] = {"hits": info.hits, "misses": info.misses, "maxsize": info.maxsize}
    return out


def cache_clear():
    """Drop both caches. For tests that must measure a cold path, and for nothing else."""
    _cell_width_cached.cache_clear()
    _run_width_cached.cache_clear()
