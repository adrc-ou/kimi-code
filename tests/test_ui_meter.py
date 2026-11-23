"""The meter: a bar that must never paint "nothing" for a value that is not nothing.

The widget has no goldens of its own -- it appears inside cards that do -- which is exactly why the
one case here is a regression rather than a specification. Every row in the approved mockup filled
at least one cell, so the branch for a value that is non-zero but rounds to zero cells had never
run. Real traffic reached it within minutes of the first live payload, and its first version mixed
a colour toward a constant that was `None`.

Testing a primitive rather than a frame also means testing it at widths the layout happens not to
pick today. A bar two cells wide is a narrow-terminal state, and one cell is the floor.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from ui.chroma.tokens import S3, VOID  # noqa: E402
from ui.grid.canvas import Canvas  # noqa: E402
from ui.widget.meter import meter  # noqa: E402


def paint(value, limit, width=10):
    """One meter's row, as the background colour of each cell across the track."""
    cv = Canvas(width, 1)
    meter(cv, 0, 0, width, "", value, limit, bare=True)
    return [cv.bg_at(c, 0) for c in range(width)]


def lit(cells):
    """The cells that carry a reading -- neither the page nor the groove."""
    return [c for c in cells if c not in (None, VOID, S3)]


class SmallestHonestBar(unittest.TestCase):
    def test_zero_paints_an_empty_track(self):
        cells = paint(0, 100)
        self.assertEqual(lit(cells), [], "nothing to show should show nothing")

    def test_a_value_under_half_a_cell_still_draws_one_cell(self):
        # 0.4% of a 10-cell track rounds to zero. Drawing zero would make a lane holding real
        # capacity look identical to a lane holding none.
        cells = paint(0.4, 100)
        self.assertEqual(len(lit(cells)), 1, f"expected one cell, saw {lit(cells)}")

    def test_the_one_cell_sits_at_the_leading_edge(self):
        cells = paint(1, 1000)
        self.assertEqual(len(lit(cells)), 1)
        self.assertIn(cells[0], lit(cells), "the reading belongs at the left, not floating")

    def test_the_cell_is_a_colour_not_a_crash(self):
        """The regression: this branch blended toward a constant that was None and raised."""
        for value in (0.01, 0.4, 4.9, 5.0):
            with self.subTest(value=value):
                self.assertEqual(len(lit(paint(value, 1000))), 1)

    def test_a_full_bar_is_full_and_no_wider(self):
        for limit, value in ((100, 100), (100, 140)):
            with self.subTest(value=value):
                self.assertEqual(len(lit(paint(value, limit, width=6))), 6)

    def test_a_zero_limit_draws_nothing_rather_than_dividing(self):
        self.assertEqual(lit(paint(5, 0)), [])

    def test_the_pressure_hue_deepens_toward_the_limit(self):
        """Colour is the reading, so two different fills must not be the same colour."""
        self.assertNotEqual(lit(paint(20, 100))[0], lit(paint(95, 100))[0])


class LabelledMeter(unittest.TestCase):
    def test_the_reading_survives_when_bare_is_not_set(self):
        """A bare meter is a table row; a labelled one carries its own figures."""
        cv = Canvas(24, 1)
        meter(cv, 0, 0, 24, "", 66_500, 965_536)
        text = cv.plain()
        self.assertIn("66,500", text)
        self.assertIn("965,536", text)


if __name__ == "__main__":
    unittest.main()
