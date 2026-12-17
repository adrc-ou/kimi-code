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
from ui.source.base import STALE_AFTER, Reading, Source  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"

BANNER = (  "  Local:    http://localhost:5494/#token=fixtureTokenValue000000000000000000\n")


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


class FakeSource(Source):
    """A source whose answer is whatever the test says.

    Subclasses the real thing rather than duck-typing it, because `next_delay` -- the backoff a
    failing source is expected to apply -- is the behaviour two of these tests are about, and
    restating it here would have them check a copy instead of the mechanism.
    """

    reason = "test only"
    _serial = 0

    def __init__(self, value=None, ok=True):
        FakeSource._serial += 1
        # Distinct names, because SourceLoop keys its schedule and its failure count by name and
        # two sources called "fake" would share one backoff.
        self.name = f"fake-{FakeSource._serial}"
        self.value = value
        self.ok = ok
        self.asks = 0
        super().__init__()

    def read(self):
        self.asks += 1
        if self.ok:
            return Reading(source=self.name, ok=True, value=self.value)
        return Reading(source=self.name, ok=False, error="refused")


class FakeTerminal:
    """A `wait` that replays scripted messages and records the deadline it was given."""

    def __init__(self, script=()):
        self.script = list(script)
        self.timeouts = []

    def __call__(self, timeout=None):
        self.timeouts.append(timeout)
        return self.script.pop(0) if self.script else None


class ThePollerWakesWhenSourcesSaidTheyWould(unittest.TestCase):
    def board(self, *sources):
        return live.LiveBoard(sources, clock=lambda: 0.0)

    def test_a_source_at_its_deadline_produces_a_reading(self):
        source = FakeSource({"counters": {}, "lanes": {}})
        poller = live.Poller(self.board(source), FakeTerminal(), clock=lambda: 0.0)
        message = poller()
        self.assertIsNotNone(message, "a due source woke nothing")
        self.assertEqual(source.asks, 1)

    def test_a_terminal_wake_up_is_carried_before_any_poll(self):
        from ui.shell.loop import Keypress

        source = FakeSource({})
        terminal = FakeTerminal([Keypress(text="r")])
        poller = live.Poller(self.board(source), terminal, clock=lambda: 0.0)
        self.assertIsInstance(poller(), Keypress)
        self.assertEqual(source.asks, 0, "a keypress must not also cost a poll")

    def test_the_deadline_asked_of_the_terminal_is_the_sources_own(self):
        source = FakeSource({})
        source.interval = 4.0
        terminal = FakeTerminal()
        clock = {"t": 0.0}
        poller = live.Poller(self.board(source), terminal, clock=lambda: clock["t"])
        poller()
        self.assertEqual(terminal.timeouts[0], 0.0, "the first poll is due immediately")
        clock["t"] = 1.0
        poller()
        self.assertEqual(terminal.timeouts[-1], 3.0,
                         "the wait must be exactly what is left, not a fixed tick")

    def test_a_source_that_keeps_failing_is_asked_less_not_more(self):
        source = FakeSource(ok=False)
        poller = live.Poller(self.board(source), FakeTerminal(), clock=lambda: 0.0)
        poller()
        self.assertEqual(source.asks, 1)
        self.assertGreater(poller.next_wait(), 0.0,
                           "a refused source came back on the same cadence")

    def test_a_queued_reading_is_handed_over_without_asking_again(self):
        """Everything due is polled in one pass, then delivered one message at a time.

        The pass is what makes the second source's `asks` reach one before its reading is handed
        over; the point of the queue is that the *next* wake-up costs nothing, so a source that
        answers in milliseconds still gets exactly one request per interval.
        """
        first, second = FakeSource({}), FakeSource({})
        poller = live.Poller(self.board(first, second), FakeTerminal(), clock=lambda: 0.0)
        poller()
        self.assertEqual(poller.next_wait(), 0.0, "a queued reading must not cost a full interval")
        self.assertEqual((first.asks, second.asks), (1, 1), "one pass polled both")
        poller()
        self.assertEqual((first.asks, second.asks), (1, 1), "the queue was drained, not re-asked")


class TheSessionFoldsAlongsideTheProxy(unittest.TestCase):
    """Two sources, one model, and neither fold erasing the other.

    This is the case a per-source test cannot reach: the proxy poll arrives second and would
    overwrite the header if `merge_facts` rebuilt the whole model instead of the fields it owns.
    """

    def report(self):
        return json.loads(json.dumps({
            "counters": {}, "lanes": {}, "stats": {}, "image_eviction": {}, "recovery": {}}))

    def test_a_session_reading_lands_on_the_model(self):
        from ui.source.session import SessionSource

        source = SessionSource(lambda: BANNER, facts={"instance_id": "eda3f4",
                                                     "workspace": "/w", "agent_lane": "long"})
        board = live.LiveBoard((), clock=lambda: 5.0)
        board.apply(Reading(source="proxy", ok=True, value=self.report()))
        board.apply(Reading(source="session", ok=True, value=source.read().value))
        self.assertEqual(board.model.session.agent_lane, "long")
        self.assertEqual(board.model.session.token, BANNER.split("token=")[1].strip())
        self.assertIn("#token=", board.model.session.url)

    def test_the_proxy_poll_that_follows_does_not_erase_the_header(self):
        from ui.source.session import SessionSource

        facts = SessionSource(lambda: BANNER, facts={"instance_id": "i", "workspace": "/w",
                                                    "agent_lane": "long"}).read().value
        board = live.LiveBoard((), clock=lambda: 5.0)
        board.apply(Reading(source="session", ok=True, value=facts))
        board.apply(Reading(source="proxy", ok=True, value=self.report()))
        self.assertIsNotNone(board.model.session)
        self.assertEqual(board.model.session.agent_lane, "long")

    def test_an_unregistered_source_is_reported_not_swallowed(self):
        board = live.LiveBoard((), clock=lambda: 5.0)
        board.apply(Reading(source="thermostat", ok=True, value={}))
        self.assertIn("missing-no-folder-for-thermostat",
                      {a.alarm_id for a in board.model.alarms},
                      "a source nobody folds for was accepted without saying so")

class TheBoardSamplesItsOwnHistory(unittest.TestCase):
    """The two plots are the only part of the board that moves with elapsed time.

    No reply can contain a ten-minute curve -- `/healthz` answers what is true *now*, and the
    history is whatever the board remembered of the answers it has already had. These tests hold the
    clock, so the interval being asserted is the one named in the test and not the one the machine
    happened to take, and the boundary that matters (`SAMPLE_DT`, the width of one plotted column)
    is tested on both sides.
    """

    def setUp(self):
        self._report = json.loads((FIXTURES / "proxy_report_captured.json").read_text())
        self.now = {"t": 100.0}

    def board(self):
        return live.LiveBoard((), clock=lambda: self.now["t"])

    def report(self, **totals):
        """The captured bytes, with the registry's lifetime totals retold."""
        doc = json.loads(json.dumps(self._report))
        doc["inflight"]["totals"].update(totals)
        return doc

    def poll(self, board, doc):
        return board.apply(Reading(source="proxy", ok=True, value=doc))

    def test_the_first_reading_is_recorded_once(self):
        board = self.board()
        self.poll(board, self.report())
        self.assertEqual(len(board.model.samples), 1)
        sample = board.model.samples[0]
        self.assertEqual(sample.reserved, board.model.pool.reserved)
        self.assertEqual(sample.rate_used, board.model.pool.rate_used)
        # Nothing precedes it, so there is no interval to divide by: the first rate is `None`,
        # which the chart draws as blank. A zero here would be a reading of a quiet pool, and the
        # board has not observed one yet.
        self.assertIsNone(sample.tokens_per_second)

    def test_a_second_poll_inside_one_column_records_nothing_and_paints_nothing(self):
        """Sampling faster than the graph can show is the bug this cadence exists to refuse."""
        board = self.board()
        self.poll(board, self.report())
        self.now["t"] += dashboard.SAMPLE_DT - 0.001
        self.assertEqual(self.poll(board, self.report()), "none")
        self.assertEqual(len(board.model.samples), 1)

    def test_crossing_into_the_next_column_repaints_even_with_nothing_else_changed(self):
        """Time alone moves a plot, so a fold that answers `none` here would freeze the curve.

        This is the property the deleted twenty-second idle timer used to buy by force, and the
        reason the answer is `paint` rather than a repaint of everything: the counters did not move,
        one column's worth of history did.
        """
        board = self.board()
        self.poll(board, self.report())
        self.now["t"] += dashboard.SAMPLE_DT
        self.assertEqual(self.poll(board, self.report()), "paint")
        self.assertEqual(len(board.model.samples), 2)

    def test_the_speed_is_the_counter_differential_over_the_interval_that_elapsed(self):
        board = self.board()
        self.poll(board, self.report(output_tokens=0))
        self.now["t"] += 5.0
        self.poll(board, self.report(output_tokens=1000))
        self.assertAlmostEqual(board.model.samples[-1].tokens_per_second, 200.0)

    def test_a_counter_that_did_not_move_is_an_idle_interval_not_a_spurious_zero_speed(self):
        board = self.board()
        self.poll(board, self.report(output_tokens=1000))
        self.now["t"] += dashboard.SAMPLE_DT
        self.poll(board, self.report(output_tokens=1000))
        self.assertEqual(board.model.samples[-1].tokens_per_second, 0.0)

    def test_a_restarted_proxy_resets_the_baseline_rather_than_running_backwards(self):
        """The counter is cumulative and the process that owns it can die.

        Differencing without the clamp would report a collapse of 200 tokens per second for the
        interval, and the throughput plot would draw the largest spike of the session at the exact
        moment the least can be said.
        """
        board = self.board()
        self.poll(board, self.report(output_tokens=500_000))
        self.now["t"] += dashboard.SAMPLE_DT
        self.poll(board, self.report(output_tokens=10))
        self.assertEqual(board.model.samples[-1].tokens_per_second, 0.0)

    def test_a_plan_that_reports_no_tokens_leaves_the_rate_unmeasured(self):
        """A proxy predating the counter is not a pool that generated nothing.

        The captured fixture is that case -- it holds the four tallies the endpoint has always
        carried and none of the token pair -- so this asserts the plot's input stays `None` rather
        than collapsing into a flat zero line that looks like an idle session for ten minutes.
        """
        board = self.board()
        self.poll(board, self.report())
        self.now["t"] += dashboard.SAMPLE_DT
        self.poll(board, self.report())
        self.assertIsNone(board.model.samples[-1].tokens_per_second)
        self.assertIsNone(board.model.samples[-1].output_tokens)

    def test_the_age_of_an_alarm_survives_the_poll_that_repeats_it(self):
        """The regression the token tallies exposed.

        An outstanding alarm is re-derived on every poll, and if the merge rebuilds it from the
        cleared list the operator's `8s ago` column restarts at `0s ago` once a second -- and the
        changed tuple makes an unchanged board repaint forever. Both halves matter: this asserts the
        age holds *and* that the fold answers `none`.
        """
        board = self.board()
        self.poll(board, self.report())
        first = board.model.alarms[0].first_seen
        self.assertTrue(first)
        self.now["t"] += 30.0
        self.assertEqual(self.poll(board, self.report()), "paint")   # a column advanced
        self.now["t"] += 0.1
        self.assertEqual(self.poll(board, self.report()), "none")
        self.assertEqual(board.model.alarms[0].first_seen, first)

    def test_a_blind_board_keeps_the_age_of_its_own_complaint(self):
        board = self.board()
        board.apply(Reading(source="proxy", ok=False, error="connection refused"))
        first = board.model.alarms[0].first_seen
        self.now["t"] += 30.0
        board.apply(Reading(source="proxy", ok=False, error="connection refused"))
        self.assertEqual(board.model.alarms[0].first_seen, first)

    def test_a_poll_that_did_not_answer_records_no_history(self):
        """Blank beats flat: continuing the trace through an outage claims the pool sat still."""
        board = self.board()
        self.poll(board, self.report())
        self.now["t"] += 60.0
        board.apply(Reading(source="proxy", ok=False, error="connection refused"))
        self.assertEqual(len(board.model.samples), 1)

    def test_a_source_that_reports_no_pool_figures_advances_no_plot(self):
        board = self.board()
        self.poll(board, self.report())
        self.now["t"] += 60.0
        board.apply(Reading(source="compose", ok=True, value=()))
        self.assertEqual(len(board.model.samples), 1)

    def test_the_history_is_bounded(self):
        """A board polled for eight hours holds one window, not every reading it has ever had."""
        board = self.board()
        self.poll(board, self.report())
        for _ in range(dashboard.SAMPLE_LIMIT * 3):
            self.now["t"] += dashboard.SAMPLE_DT
            self.poll(board, self.report())
        self.assertEqual(len(board.model.samples), dashboard.SAMPLE_LIMIT)
        self.assertEqual(board.model.samples[0].at, self.now["t"] - dashboard.SAMPLE_DT
                         * (dashboard.SAMPLE_LIMIT - 1))


if __name__ == "__main__":
    unittest.main()
