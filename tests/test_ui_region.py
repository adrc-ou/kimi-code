"""Retained card surfaces: that they save the work, and that they do not lie.

The order of these tests is the order of their importance. Correctness first, because a stale
rectangle is a wrong pixel, and a wrong pixel that appears only on the *second* frame is one of the
worst bugs this project could ship: the golden grids and every snapshot path paint cold, so a cache
that is right on the first frame and wrong on the second would pass the entire existing conformance
suite. The central test paints the board twice and compares every cell; another changes exactly one
card's data, which is where a too-coarse cache key would serve something stale.

The performance claim comes last, and only after correctness holds, because a fast wrong answer is
worse than a slow right one.
"""

import dataclasses
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.audit import golden  # noqa: E402
from ui.glyph.tier import NF_G, PLAIN_G  # noqa: E402
from ui.grid import region  # noqa: E402

PROBE = (160, 48)


def _board():
    """The board module, reached through the goldens' seam so it keeps working after the move."""
    golden.spec()
    from board import cards as board

    return board


def _differ(a, b):
    return sum(1 for ra, rb in zip(a, b, strict=True)
               for ca, cb in zip(ra, rb, strict=True) if ca != cb)


class AHitEqualsAColdRender(unittest.TestCase):
    def test_a_warm_cache_reproduces_the_cold_frame_exactly(self):
        board = _board()
        cache = region.BoardCache()
        cold = golden.picture_of(board.draw_board(*PROBE, NF_G, cache=cache))
        warm = golden.picture_of(board.draw_board(*PROBE, NF_G, cache=cache))
        self.assertEqual(cold, warm,
                         "the second frame differs from the first: retained surfaces lie")
        self.assertEqual((cache.hits, cache.misses), (7, 7),
                         "expected seven cold misses then seven warm hits")

    def test_a_warm_frame_matches_a_cache_that_never_existed(self):
        """Not merely "stable across two frames" but identical to the path that does no caching."""
        board = _board()
        plain = golden.picture_of(board.draw_board(*PROBE, NF_G))
        cache = region.BoardCache()
        board.draw_board(*PROBE, NF_G, cache=cache)
        cached = golden.picture_of(board.draw_board(*PROBE, NF_G, cache=cache))
        self.assertEqual(plain, cached, "caching changed the picture")

    def test_changing_one_card_invalidates_only_that_card(self):
        board = _board()
        props = board.props_from_fixtures()
        cache = region.BoardCache()
        board.draw_board(*PROBE, NF_G, p=props, cache=cache)
        before = cache.hits

        moved = dataclasses.replace(props, capacity_frac=0.42)
        frame = golden.picture_of(board.draw_board(*PROBE, NF_G, p=moved, cache=cache))
        reference = golden.picture_of(board.draw_board(*PROBE, NF_G, p=moved))
        self.assertEqual(frame, reference,
                         "a changed capacity figure produced a stale or short frame")
        self.assertEqual(cache.hits - before, 6,
                         "only the six cards that did not change should have hit")

    def test_a_key_too_coarse_to_notice_data_would_be_caught(self):
        """Falsifiability for the test above.

        Both frames must be painted *under* the useless key. Patching it only for the second frame
        gives the two frames different keys, so the second misses, repaints honestly, and the
        comparison finds nothing -- which is how this case first "passed" while proving nothing.
        """
        board = _board()
        props = board.props_from_fixtures()
        original = board._card_props
        board._card_props = lambda name, p: (name,)      # ignores the data entirely
        try:
            cache = region.BoardCache()
            board.draw_board(*PROBE, NF_G, p=props, cache=cache)
            stale = golden.picture_of(board.draw_board(
                *PROBE, NF_G, p=dataclasses.replace(props, capacity_frac=0.42), cache=cache))
            blind_hits = cache.hits
        finally:
            board._card_props = original
        honest = golden.picture_of(board.draw_board(
            *PROBE, NF_G, p=dataclasses.replace(props, capacity_frac=0.42)))
        self.assertEqual(blind_hits, 7, "a constant key did not actually make every card hit")
        self.assertGreater(_differ(stale, honest), 0,
                           "a stale frame is indistinguishable from an honest one, so the cache "
                           "tests above prove nothing")


class GeometryIsGuarded(unittest.TestCase):
    def test_overlapping_card_rectangles_are_refused(self):
        """A shared cell would be served from a cache another card also writes, so the board would
        flicker by paint order rather than failing loudly."""
        cache = region.BoardCache()
        a = region.Key("a", None, (0, 0, 10, 4), "nf")
        b = region.Key("b", None, (9, 0, 10, 4), "nf")
        cache.note_rect(a, 0, 0, 10, 4)
        with self.assertRaises(ValueError):
            cache.note_rect(b, 9, 0, 10, 4)

    def test_disjoint_rectangles_are_accepted(self):
        cache = region.BoardCache()
        a = region.Key("a", None, (0, 0, 10, 4), "nf")
        b = region.Key("b", None, (10, 0, 10, 4), "nf")
        cache.note_rect(a, 0, 0, 10, 4)
        cache.note_rect(b, 10, 0, 10, 4)     # adjacent, sharing an edge but no cell
        self.assertEqual(len(cache._placed), 2)

    def test_a_register_change_is_not_a_cache_hit(self):
        """The registers differ in character, so a key that ignored the register would paint Nerd
        glyphs into a plain frame -- and parity would never see it, since parity paints cold."""
        probe = (128, 38)
        cache = region.BoardCache()
        golden.picture_of(_board().draw_board(*probe, NF_G, cache=cache))
        warm_plain = golden.picture_of(_board().draw_board(*probe, PLAIN_G, cache=cache))
        honest_plain = golden.picture_of(_board().draw_board(*probe, PLAIN_G))
        self.assertEqual(warm_plain, honest_plain,
                         "the cache served Nerd-register cells to the plain register")


class CostIsActuallySaved(unittest.TestCase):
    def test_a_one_card_repaint_beats_a_full_rebuild(self):
        """The point of the whole exercise, asserted as a ratio so a loaded runner cannot fail it
        for the wrong reason."""
        board = _board()
        props = board.props_from_fixtures()
        cache = region.BoardCache()
        board.draw_board(*PROBE, NF_G, p=props, cache=cache)
        altered = dataclasses.replace(props, calm_art="cat")

        def rebuild():
            board.draw_board(*PROBE, NF_G, p=props)

        def one_card():
            board.draw_board(*PROBE, NF_G, p=altered, cache=cache)

        rebuild(), one_card()
        full = min(_time(rebuild) for _ in range(7))
        part = min(_time(one_card) for _ in range(7))
        self.assertLess(part, full * 0.85,
                        f"one-card repaint {part:.1f} ms against a full rebuild {full:.1f} ms")


def _time(fn):
    start = time.perf_counter()
    fn()
    return (time.perf_counter() - start) * 1000


if __name__ == "__main__":
    unittest.main()
