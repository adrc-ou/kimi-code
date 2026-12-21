"""Formatting a fact into a cell, including the cases where there is no fact to format.

The interesting inputs here are all the shapes of absent: a request that has not dispatched has no
status, a stream that has produced nothing has no rate, and a field a proxy renamed has neither.
Each has to be distinguishable on screen from a measured zero, which is why the tests spend most of
their space on `None` and only a little on the pretty numbers.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from ui import units  # noqa: E402


class CompactTests(unittest.TestCase):
    def test_thousands_read_in_thousands_and_millions_in_millions(self):
        self.assertEqual(units.compact(118_200), "118.2k")
        self.assertEqual(units.compact(1_240_000), "1.2M")
        self.assertEqual(units.compact(350_000), "350k", "a provider's 350,000 stays 350k")

    def test_a_trailing_zero_is_not_carried_into_the_column(self):
        self.assertEqual(units.compact(196_000), "196k")
        self.assertEqual(units.compact(2_000_000), "2M")

    def test_small_numbers_stay_plain_integers(self):
        self.assertEqual(units.compact(0), "0")
        self.assertEqual(units.compact(999), "999")

    def test_decimal_not_binary_because_the_provider_is_decimal(self):
        # The budgets on this board come from a published document that says 332,500. A binary
        # threshold would show 324.7k beside that document and make the dashboard the liar.
        self.assertEqual(units.compact(1000), "1k")
        self.assertNotIn("Ki", units.compact(1024))

    def test_absent_is_a_dash_and_zero_is_a_zero(self):
        self.assertEqual(units.compact(None), units.BLANK)
        self.assertEqual(units.compact(0), "0")


class DurationTests(unittest.TestCase):
    def test_under_a_minute_reads_as_whole_seconds(self):
        # No fractional rungs. The board's own poll is one second, so a tenth on an elapsed figure
        # is a digit the reader cannot check, and `12.4s` next to `41.0s` in the same column reads
        # as precision the measurement does not have.
        self.assertEqual(units.duration(3.24), "3s")
        self.assertEqual(units.duration(59.9), "59s")

    def test_inside_the_first_second_it_says_so_rather_than_zero(self):
        """`0s` in an elapsed column reads as a stalled request: a false alarm on screen."""
        self.assertEqual(units.duration(0.0), "<1s")
        self.assertEqual(units.duration(0.6), "<1s")
        self.assertEqual(units.duration(0.999), "<1s")

    def test_past_a_minute_the_seconds_join_the_minutes(self):
        self.assertEqual(units.duration(60.0), "1m0s")
        self.assertEqual(units.duration(64.0), "1m4s")
        self.assertEqual(units.duration(1084.0), "18m4s")
        self.assertEqual(units.duration(3599.0), "59m59s")

    def test_past_an_hour_the_minutes_are_enough_and_they_are_not_padded(self):
        self.assertEqual(units.duration(3600.0), "1h0m")
        self.assertEqual(units.duration(7_440.0), "2h4m")
        self.assertEqual(units.duration(7_620.0), "2h7m")
        self.assertEqual(units.duration(86_399.0), "23h59m")

    def test_past_a_day_the_hours_are_enough(self):
        self.assertEqual(units.duration(86_400.0), "1d0h")
        self.assertEqual(units.duration(100_800.0), "1d4h")
        self.assertEqual(units.duration(604_800.0), "7d0h")

    def test_every_rung_carries_a_unit(self):
        # The defect that produced `270.2703822040057` on a modal row: a float difference printed
        # straight out, unit-less, at a reader who had no way to tell seconds from hours.
        for value in (0.0, 0.4, 5.0, 47.0, 60.0, 270.0, 3600.0, 90_000.0):
            with self.subTest(value=value):
                text = units.duration(value)
                self.assertTrue(text[-1] in "shmd", f"{value} -> {text!r} has no unit")
                self.assertNotIn(".", text, f"{value} -> {text!r} carries a fractional part")

    def test_a_negative_age_reads_as_the_youngest_rung_and_not_as_a_crash(self):
        self.assertEqual(units.duration(-5.0), "<1s")

    def test_no_measurement_is_not_the_same_as_no_time_elapsed(self):
        self.assertEqual(units.duration(None), units.BLANK)


class RateTests(unittest.TestCase):
    def test_a_rate_is_tokens_over_the_window_that_produced_them(self):
        self.assertEqual(units.per_second(320, 10.0), "32.0/s")

    def test_an_unstarted_stream_has_no_rate_to_report(self):
        # 0.0/s on a streaming row reads as "the engine has stalled", which is a claim about
        # hardware. Absent output has no denominator, so it gets no rate.
        self.assertEqual(units.per_second(0, 10.0), units.BLANK)
        self.assertEqual(units.per_second(None, 10.0), units.BLANK)
        self.assertEqual(units.per_second(210, None), units.BLANK)
        self.assertEqual(units.per_second(210, 0.0), units.BLANK)


class LaneTagTests(unittest.TestCase):
    def test_the_names_that_fit_the_column(self):
        self.assertEqual(units.lane_tag("subagent"), "sub")
        self.assertEqual(units.lane_tag("primary"), "pri")
        self.assertEqual(units.lane_tag("long"), "long")

    def test_an_unplanned_lane_is_shown_as_it_was_spelled(self):
        # A lane a future provider adds must not be silently renamed to something this table has
        # never heard of; the column clips, and the operator still reads the real word.
        self.assertEqual(units.lane_tag("batch"), "batch")


class CoercionTests(unittest.TestCase):
    """The three shapes every source needs, since a JSON field can arrive any of them."""

    def test_as_int_tolerates_strings_floats_and_absence(self):
        from ui.source.base import as_float, as_int

        self.assertEqual(as_int("332,500"), 332500)
        self.assertEqual(as_int(12.9), 12)
        self.assertEqual(as_int(None), 0)
        self.assertEqual(as_int(True), 0, "a boolean in a number field is not a one")
        self.assertEqual(as_float("0.4"), 0.4)
        self.assertEqual(as_float("nonsense"), 0.0)

    def test_as_optional_int_keeps_absence_separate_from_zero(self):
        from ui.source.base import as_optional_int

        self.assertIsNone(as_optional_int(None))
        self.assertEqual(as_optional_int(0), 0)
        self.assertIsNone(as_optional_int(True))
        self.assertEqual(as_optional_int("429"), 429)

    def test_as_float_survives_the_same_shapes_as_as_int(self):
        from ui.source.base import as_float

        self.assertEqual(as_float(True), 0.0)
        self.assertEqual(as_float(None), 0.0)
        self.assertEqual(as_float([1]), 0.0)
