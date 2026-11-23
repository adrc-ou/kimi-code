"""Folding readings into facts, and deciding what the operator has to be told.

The threshold rules get boundary tests rather than a test at each side of a convenient midpoint,
because an alarm that fires at 89.9% is as wrong as one that stays quiet at 99.9% -- the first
trains the operator to ignore the amber tier, the second lets a full allowance present as normal.
Both are one character of `<` from correct, and only a test on the exact figure tells them apart.

The board-level cases run the parsers over a payload captured from a live proxy rather than over a
dict assembled here, so a fold that "works" against a shape nobody emits cannot pass.
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from ui.app import live  # noqa: E402
from ui.model import dashboard  # noqa: E402
from ui.source.base import STALE_AFTER, Reading  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def model_with(reserved, budget=332_500, services=()):
    return dashboard.empty().merged(
        pool=dashboard.PoolFacts(budget=budget, reserved=reserved),
        services=tuple(services),
    )


class ThresholdsAreExact(unittest.TestCase):
    """A budget of 1000 so a reserved figure *is* a fraction.

    Deriving the boundary by multiplying -- `int(332_500 * 0.995)` -- lands one token on the wrong
    side of the threshold because the product is not representable, and a boundary test that is
    really a floating-point test proves nothing about either.
    """

    BUDGET = 1000

    def ids(self, reserved):
        return {a.alarm_id for a in live.alarms_for(model_with(reserved, self.BUDGET))}

    def test_just_under_the_warn_floor_is_silent(self):
        self.assertEqual(self.ids(899), set())

    def test_the_warn_floor_fires_on_the_dot(self):
        self.assertEqual(self.ids(900), {"pool-nearly-full"})

    def test_the_alarm_tier_starts_at_995_and_not_one_step_earlier(self):
        self.assertEqual(self.ids(994), {"pool-nearly-full"})
        self.assertEqual(self.ids(995), {"pool-almost-gone"})

    def test_a_full_allowance_is_the_alarm_and_not_both_alarms(self):
        self.assertEqual(self.ids(1000), {"pool-almost-gone"})
        self.assertEqual(self.ids(1400), {"pool-almost-gone"}, "over-commit stays one alarm")

    def test_an_unknown_budget_raises_nothing(self):
        """A budget of zero means nobody answered, not that the allowance is empty.

        Dividing into it would either raise or, worse, read as 100% full and page the operator for
        a counter that simply never arrived.
        """
        self.assertEqual(live.alarms_for(model_with(0, budget=0)), ())

    def test_the_alarm_text_carries_the_figures_it_is_about(self):
        alarm, = live.alarms_for(model_with(332_400))
        self.assertIn("332,400 of 332,500", alarm.text)


class ConditionsComeFromState(unittest.TestCase):
    def test_a_failing_service_alarms_by_name(self):
        model = model_with(0, services=(dashboard.ServiceFacts("model-proxy", "failed"),))
        alarm, = live.alarms_for(model)
        self.assertEqual((alarm.alarm_id, alarm.severity), ("service-failed", "alarm"))
        self.assertIn("model-proxy", alarm.text)

    def test_a_degraded_service_is_not_a_failed_one(self):
        model = model_with(0, services=(dashboard.ServiceFacts("searxng", "degraded"),))
        self.assertEqual(live.alarms_for(model), ())

    def test_policy_drift_alarms_apart_from_a_dead_container(self):
        """Two red cards that need different answers, and one name would hide which."""
        model = model_with(0, services=(dashboard.ServiceFacts("policy", "failed",
                                                              detail="config moved"),))
        alarm, = live.alarms_for(model)
        self.assertEqual(alarm.alarm_id, "policy-drift")
        self.assertIn("config moved", alarm.text)

    def test_an_alarm_clears_when_the_condition_stops(self):
        full = model_with(332_500)
        self.assertTrue(live.alarms_for(full))
        self.assertEqual(live.alarms_for(model_with(1000)), (),
                         "an alarm that outlives its cause is the one that never gets trusted")


class HistorySurvivesTheFold(unittest.TestCase):
    def test_a_repeated_alarm_keeps_its_age_and_invents_no_recurrences(self):
        first = (dashboard.Alarm("pool-almost-gone", "alarm", "x", first_seen=100.0),)
        again = (dashboard.Alarm("pool-almost-gone", "alarm", "x", first_seen=0.0, count=1),)
        merged = live.merge_alarms(first, again, at=200.0)
        self.assertEqual((merged[0].first_seen, merged[0].count), (100.0, 1),
                         "polling an alarm that stays true is not three thousand recurrences")

    def test_a_steady_alarm_does_not_ask_for_a_repaint(self):
        """The idle-board-is-quiet property has to hold for an alarming board too.

        The age an operator reads is computed at paint time from `first_seen`, so a fold that
        mutated the alarm every poll would buy a redraw per second to animate a number the painter
        was going to derive anyway.
        """
        alarm = (dashboard.Alarm("pool-almost-gone", "alarm", "x", first_seen=100.0),)
        self.assertEqual(live.merge_alarms(alarm, alarm, at=200.0), alarm)

    def test_a_new_alarm_is_dated_at_this_poll_not_at_zero(self):
        merged = live.merge_alarms((), (dashboard.Alarm("n", "warn", "t", first_seen=0.0),),
                                   at=55.0)
        self.assertEqual(merged[0].first_seen, 55.0)

    def test_acknowledging_one_alarm_does_not_acknowledge_its_replacement(self):
        held = (dashboard.Alarm("a", "alarm", "t", first_seen=1.0, acknowledged=True),)
        merged = live.merge_alarms(held, (dashboard.Alarm("b", "alarm", "t", first_seen=0.0),),
                                   at=9.0)
        self.assertEqual([a.alarm_id for a in merged], ["b"])
        self.assertFalse(merged[0].acknowledged, "a different condition owes the operator again")

    def test_a_source_that_stops_answering_becomes_an_alarm_about_the_board(self):
        """Nothing in the model records a poll that produced no model."""
        blind = live.unavailable_alarms(
            (Reading(source="proxy", ok=False, error="no report yet"),), at=10.0)
        self.assertEqual([(a.alarm_id, a.severity) for a in blind],
                         [("source-proxy", "alarm")])
        self.assertIn("no report yet", blind[0].text)

    def test_a_reading_that_ages_out_is_warned_about_not_left_on_screen_as_current(self):
        old = Reading(source="proxy", ok=True, value={}, taken_at=0.0)
        fresh = live.unavailable_alarms((old,), at=1.0)
        aged = live.unavailable_alarms((old,), at=STALE_AFTER + 5.0)
        self.assertEqual(fresh, ())
        self.assertEqual([(a.alarm_id, a.severity) for a in aged], [("stale-proxy", "warn")])


class TheBoardFoldsALivePayload(unittest.TestCase):
    def setUp(self):
        # A fixture that is read once per test and then mutilated by it must not be shared.
        self._report = json.loads(
            (FIXTURES / "proxy_report_captured.json").read_text(encoding="utf-8"))

    def report(self):
        return json.loads(json.dumps(self._report))

    def test_the_first_report_is_a_layout_because_the_table_appears(self):
        board = live.LiveBoard(())
        effect = board.apply(Reading(source="proxy", ok=True, value=self.report()))
        self.assertEqual(effect, "layout")
        self.assertEqual(board.model.active_count, 2)
        self.assertGreater(board.model.pool.budget, 0)

    def test_the_same_report_twice_asks_for_no_paint_at_all(self):
        """The idle board must be quiet in bytes, not merely in ink.

        An unchanged poll that still returns a paint would repaint a full frame every second
        forever, and the whole argument for a message loop over a timer is that nothing happens
        when nothing has happened.
        """
        board = live.LiveBoard(())
        board.apply(Reading(source="proxy", ok=True, value=self.report()))
        self.assertEqual(board.apply(Reading(source="proxy", ok=True, value=self.report())), "none")

    def test_a_report_that_loses_its_table_is_recorded_rather_than_shown_idle(self):
        board = live.LiveBoard(())
        board.apply(Reading(source="proxy", ok=True, value=self.report()))
        doc = self.report()
        del doc["inflight"]
        board.apply(Reading(source="proxy", ok=True, value=doc))
        self.assertIn("missing-inflight", {a.alarm_id for a in board.model.alarms})
        self.assertEqual(board.model.active_count, 2, "the last known rows stay")

    def test_a_dead_proxy_alarms_and_keeps_the_facts_it_last_gave(self):
        board = live.LiveBoard(())
        board.apply(Reading(source="proxy", ok=True, value=self.report()))
        effect = board.apply(Reading(source="proxy", ok=False, error="connection refused"))
        self.assertEqual(effect, "paint")
        self.assertIn("source-proxy", {a.alarm_id for a in board.model.alarms})
        self.assertEqual(board.model.active_count, 2)

    def test_a_policy_drift_reply_reaches_the_alarm_the_operator_acts_on(self):
        doc = self.report()
        doc["recovery"] = {"drift": True, "reason": "kimi config moved"}
        board = live.LiveBoard(())
        board.apply(Reading(source="proxy", ok=True, value=doc))
        self.assertIn("policy-drift", {a.alarm_id for a in board.model.alarms})


class EventsAreTransitions(unittest.TestCase):
    def test_nothing_changed_produces_no_ticker_line(self):
        model = model_with(1000)
        self.assertEqual(live.events_from(model, model, at=1.0), (),
                         "a continuation is not an event")

    def test_a_service_transition_is_an_event_and_its_steady_state_is_not(self):
        before = model_with(0, services=(dashboard.ServiceFacts("kimi-agent", "ok"),))
        after = model_with(0, services=(dashboard.ServiceFacts("kimi-agent", "failed"),))
        events = live.events_from(before, after, at=4.0)
        self.assertEqual([(e.kind, e.severity) for e in events], [("service", "alarm")])
        self.assertIn("ok -> failed", events[0].text)
        self.assertEqual(live.events_from(after, after, at=5.0), ())


if __name__ == "__main__":
    unittest.main()
