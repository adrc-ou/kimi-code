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


class TheChartAxisCoversWhatItDraws(unittest.TestCase):
    """The scale comes from the window being drawn -- and it has to reach the top of it.

    `area_chart` used to scale an uncapped series to the 90th percentile of its window, which is a
    reasonable instinct against one transient spike and a serious defect underneath it: on a board
    that was busy a minute and idle nine, that percentile is *zero*, the axis topped out near 1.25
    under data reaching 500, and history ran off the top of the chart as the present went quiet.
    The symptom was the operator's -- "historical data gets chopped" -- and nothing tested the axis,
    so nothing could see it. On screen it was a flat slab: every busy column clamped to the top
    row. `top >= max(window)` is the bound that makes that impossible, so that is what the
    tests assert.
    """

    def chart(self, series, rows=13, width=64, ceiling=None):
        from ui.grid.canvas import Canvas
        from ui.widget.chart import area_chart

        cv = Canvas(width, rows + 3)
        out = area_chart(cv, 0, 1, width, rows, series, ceiling=ceiling)
        return cv, out

    def test_a_busy_minute_and_nine_idle_ones_keep_the_busy_minute_on_the_chart(self):
        series = [500.0] * 20 + [0.0] * 220
        _cv, out = self.chart(series)
        self.assertGreaterEqual(out["top"], 500.0,
                                f"the axis tops out at {out['top']} under data reaching 500")
        self.assertEqual([v for v in series if v > out["top"]], [])

    def test_no_column_is_clipped_by_its_own_axis(self):
        """The direct statement of the rule, across shapes of data that used to break it."""
        for name, series in (
                ("burst then idle", [900.0] * 10 + [0.0] * 230),
                ("late spike", [5.0] * 230 + [8000.0] * 10),
                ("steady", [40.0] * 240),
                ("rising", [float(i) for i in range(1, 241)]),
        ):
            with self.subTest(series=name):
                _cv, out = self.chart(series)
                self.assertGreaterEqual(out["top"], max(series),
                                        f"{name}: axis {out['top']} under peak {max(series)}")

    def test_a_policy_ceiling_still_sets_the_scale_below_the_data(self):
        # A budget chart exists to show headroom, so the budget outranks a small reservation...
        _cv, out = self.chart([226.0] * 240, ceiling=332.0)
        self.assertGreaterEqual(out["top"], 332.0)
        # ...but never eats a bar. An oversubscribed pool must read as over the line, not chopped
        # flat along the top of the plot.
        _cv, out = self.chart([400.0] * 240, ceiling=332.0)
        self.assertGreaterEqual(out["top"], 400.0)

    def test_a_quiet_window_labels_its_axis_without_repeating_itself(self):
        """An all-zero window scales to the floor of 1, so a step below 1 rounds to the same text.

        `0.3` and `0.6` both print "0" and `0.9`/`1.2` both print "1": an axis reading 0/1/1/2 over
        an empty plot looks like a measurement of something very small rather than a placeholder.
        """
        _cv, out = self.chart([0.0] * 240)
        texts = [label for _row, label in out["labels"]]
        self.assertEqual(len(texts), len(set(texts)), f"colliding axis labels: {texts}")

class PercentileOnThinData(unittest.TestCase):
    """A percentile is a rank, so the thin and the mostly-empty cases are where it is sharp."""

    def test_no_data_has_no_scale(self):
        self.assertEqual(percentile([], 90), 0.0)

    def test_one_sample_is_its_own_percentile(self):
        self.assertEqual(percentile([3.0], 50), 3.0)


if __name__ == "__main__":
    unittest.main()
