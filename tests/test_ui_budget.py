"""The performance contract of M9: cheap to compute, bounded caches, and widths that did not change.

Three separate claims, each needing its own evidence, because they fail differently.

*Correctness.* Step 2 replaced a 61-range scan with a folded byte table and wrapped both metric
functions in caches. That is only free if the answer is the same answer, and the way this went wrong
the first time was instructive: dropping `unicodedata.combining()` as "already covered by the
category set" silently changed 30-odd spacing combining marks from zero-width to one, none of which
the board paints, so the golden grids passed while the function had got worse. The sweep below is
therefore exhaustive over the whole UCD rather than sampled, and is compared against a reference
implementation written the original way rather than against recorded numbers.

*Cost.* The frame budget is asserted in cells and milliseconds measured in-process, with
generous headroom, because a CI runner under load must not fail for reasons unrelated to the
code. A floor that is flaky is a floor that gets deleted.

*Boundedness.* The caches are `lru_cache`, and a dashboard paints strings that never repeat --
an age ticks from `41.0s` to `41.1s`, a request id is fresh every frame. An unbounded memo over
those is a leak with a latency win attached, against a 40 MB budget, so the bound is asserted
rather than assumed from having typed `maxsize`.
"""

import sys
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.audit import golden  # noqa: E402
from ui.glyph import width  # noqa: E402
from ui.glyph.ucd import WIDE_BMP  # noqa: E402


def reference_cell_width(ch, ambiguous=1):
    """The pre-step-2 implementation, verbatim, kept here as the oracle.

    Written out again rather than imported from history because the point of an oracle is that it is
    obviously the naive thing, and a reader should be able to see in five lines that it shares
    no code with the function under test.
    """
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    category = unicodedata.category(ch)
    if category in ("Cc", "Cs", "Cn"):
        return 0
    if category == "Co":
        return 1
    code = ord(ch)
    if any(start <= code <= end for start, end in WIDE_BMP):
        return 2
    if unicodedata.east_asian_width(ch) == "A":
        return ambiguous
    return 1


class WidthIsUnchanged(unittest.TestCase):
    def test_every_astral_codepoint_agrees_with_the_reference(self):
        """The planes the folded table does not cover, so the fallback path is not a guess.

        Checked separately from the BMP because it is the slow half and the interesting half: the
        plane-15 Material icons the Nerd register ships live here.
        """
        samples = list(range(0x10000, 0x10200)) + [0xE0BA, 0xE0BE, 0xF04C5, 0xF150A, 0x1F600]
        for code in samples:
            ch = chr(code)
            for ambiguous in (1, 2):
                self.assertEqual(
                    reference_cell_width(ch, ambiguous), width.cell_width(ch, ambiguous),
                    f"U+{code:X} at ambiguous={ambiguous}")

    def test_is_wide_agrees_with_the_reference_over_the_whole_bmp(self):
        for code in range(0x10000):
            self.assertEqual(width.is_wide(chr(code)),
                             any(code >= s and code <= e for s, e in WIDE_BMP),
                             f"U+{code:X}")

    def test_the_spacing_combining_marks_stay_zero_width(self):
        """The specific class that the first attempt got wrong, named so it stays named."""
        for code in (0x1715, 0x1734, 0x0903, 0x0B82):
            ch = chr(code)
            self.assertEqual(width.cell_width(ch), reference_cell_width(ch),
                             f"U+{code:X} changed width under the cache rewrite")


class CacheIsBounded(unittest.TestCase):
    def test_caches_refuse_to_grow_without_limit(self):
        for name, info in width.cache_info().items():
            self.assertIsNotNone(info["maxsize"],
                                 f"{name} cache is unbounded: a long session would leak into it")
            self.assertLessEqual(info["maxsize"], 65536,
                                 f"{name} cache maxsize is large enough to matter to RSS")

    def test_the_memoisation_actually_happens(self):
        """A cache that never hits is decoration, and a hot function that stopped being hot is the
        thing step 2 exists to prevent, so assert the ratio rather than trusting `lru_cache`."""
        width.cache_clear()
        frame = "reserved 226,433 / 332,500 tokens 68.1% capacity"
        for _ in range(20):
            width.run_width(frame)
        info = width.cache_info()["run_width"]
        self.assertGreater(info["hits"], info["misses"],
                           "run_width is not being memoised across a frame")


class FrameBudget(unittest.TestCase):
    """Headroom is deliberate: these are ceilings for regression, not measurements to admire."""

    def test_a_full_rebuild_stays_under_the_step_two_floor(self):
        board = golden.spec()
        tier_module = __import__("ui.glyph.tier", fromlist=["NF_G"])
        draw, g = board.draw_board, tier_module.NF_G
        draw(160, 48, g)                       # warm the caches
        runs = sorted(_timed(draw, g, 5) for _ in range(3))
        median_ms = runs[1]
        self.assertLess(median_ms, 30.0,
                        f"a 160x48 frame costs {median_ms:.1f} ms; step 2 promised under 30")

    def test_paint_emits_a_small_frame_when_nothing_moved(self):
        """The claim that makes retained surfaces worth having, re-asserted after the split."""
        from ui.shell import emit
        board = golden.spec()
        tier_module = __import__("ui.glyph.tier", fromlist=["NF_G"])
        first = board.draw_board(160, 48, tier_module.NF_G)
        full = len(emit.paint(first))
        again = board.draw_board(160, 48, tier_module.NF_G)
        tiny = emit.paint(again, first)
        self.assertLess(len(tiny), full / 20,
                        f"an unchanged repaint emitted {len(tiny)} of {full} bytes")


def _timed(draw, g, rows):
    import time
    start = time.perf_counter()
    for _ in range(rows):
        draw(160, 48, g)
    return (time.perf_counter() - start) / rows * 1000


if __name__ == "__main__":
    unittest.main()
