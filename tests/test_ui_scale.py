"""Turning a series into plot columns: `resample` by index, `bucket` by time.

Both functions decide what one painted column *means*, so a defect here is a wrong shape on
screen rather than a wrong number in a table, and the two shapes this suite exists to hold are
the ones that cost real debugging time:

- A bucket with no observations is `None`, never zero. The left-hand padding was always handled, but
  a live series is time-anchored, which leaves gaps in the *middle* of the data -- and averaging a
  no-observation bucket into a number both crashed on `None` and, had it not, would have drawn an
  idle interval where the truth is that nobody answered.
- `bucket` places a sample by its clock reading rather than by its position in the list, because the
  board's polls are not evenly spaced: a source that failed backs off to thirty seconds, and index
  bucketing slides everything after the gap left, so the trace shows the spike at the wrong minute.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from ui.flow.scale import bucket, percentile, resample  # noqa: E402


class ResampleIgnoresNoObservationBuckets(unittest.TestCase):
    def test_a_bucket_of_known_values_is_averaged(self):
        self.assertEqual(resample([1, 3, 10, 20], 2), [2.0, 15.0])

    def test_a_bucket_of_only_nothings_is_nothing(self):
        """The crash: `sum([None, None])` is a TypeError, and the chart called it every frame."""
        self.assertEqual(resample([None] * 8, 4), [None] * 4)

    def test_a_mixed_bucket_averages_the_values_it_has(self):
        self.assertEqual(resample([None, 4.0, None, 8.0], 1), [6.0])

    def test_max_mode_ignores_nothings_too(self):
        self.assertEqual(resample([None, 2.0, 9.0, None], 2, mode="max"), [2.0, 9.0])

    def test_short_data_is_still_left_padded(self):
        self.assertEqual(resample([5, 6], 4), [None, None, 5, 6])


class BucketPlacesSamplesOnATimeAxis(unittest.TestCase):
    WINDOW = 10.0
    POINTS = 4        # so one column is 2.5 seconds wide

    def at(self, instant, value):
        return ((instant, value),)

    def test_a_column_owns_its_own_slice_of_the_window(self):
        # window ends at 100, so 90..100 is the span and 98.75..100 is the last column.
        got = bucket(self.at(99.0, 5.0), at=100.0, window=self.WINDOW, points=self.POINTS)
        self.assertEqual(len(got), self.POINTS)
        self.assertEqual(got[-1], 5.0)
        self.assertEqual(got[:-1], [None] * (self.POINTS - 1))

    def test_a_gap_in_the_middle_stays_a_gap(self):
        """The property index bucketing cannot express: two polls ninety seconds apart."""
        got = bucket([(10.0, 1.0), (100.0, 2.0)], at=100.0, window=100.0, points=10)
        self.assertEqual(got[1], 1.0)      # 10.0 is one 10-second column into the window
        self.assertEqual(got[-1], 2.0)
        self.assertEqual({value for index, value in enumerate(got)
                          if index not in (1, 9)}, {None})

    def test_values_outside_the_window_are_dropped_rather_than_wrapped(self):
        got = bucket([(1.0, 99.0), (100.0, 1.0)], at=100.0, window=self.WINDOW,
                     points=self.POINTS)
        self.assertNotIn(99.0, got)

    def test_a_sample_at_the_right_edge_lands_in_the_last_column(self):
        """`instant == at` divides to one index past the end without the clamp."""
        got = bucket([(100.0, 7.0)], at=100.0, window=self.WINDOW, points=self.POINTS)
        self.assertEqual(got[-1], 7.0)

    def test_a_window_is_averaged_within_its_column(self):
        got = bucket([(90.0, 2.0), (91.0, 4.0)], at=100.0, window=self.WINDOW,
                     points=self.POINTS)
        self.assertEqual(got[0], 3.0)

    def test_degenerate_geometry_answers_nothing(self):
        self.assertEqual(bucket([(1.0, 2.0)], at=1.0, window=0.0, points=4), [])
        self.assertEqual(bucket([(1.0, 2.0)], at=1.0, window=10.0, points=0), [])


class PercentileOnThinData(unittest.TestCase):
    """The charts scale themselves to a percentile of what they have, so the thin case is common."""

    def test_no_data_has_no_scale(self):
        self.assertEqual(percentile([], 90), 0.0)

    def test_one_sample_is_its_own_percentile(self):
        self.assertEqual(percentile([3.0], 50), 3.0)


if __name__ == "__main__":
    unittest.main()
