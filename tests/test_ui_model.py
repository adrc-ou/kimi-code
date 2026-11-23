"""The state model: that it holds facts, derives the rest, and cannot drift.

Nothing paints from this yet, so these are ordinary unit tests rather than grid assertions -- M23
makes the picture the test surface for the *view*, and a data model has no picture. What is worth
pinning now is the property the rest of the design leans on: a figure, its percentage and its colour
must be three readings of one number, not three numbers.

The immutability test is the one that matters most. Step 4b's retained surfaces are only sound
because "same props" can mean "same pixels", and that needs a model that cannot change underneath a
cache key. A frozen dataclass with mutable list fields would satisfy `hash`-adjacent expectations
while quietly breaking that guarantee, which is why the collections are checked to be tuples.
"""

import dataclasses
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.model import dashboard as model  # noqa: E402
from ui.model import messages as msg  # noqa: E402


def _pool():
    return model.PoolFacts(budget=332500, reserved=226410)


def _lane(name="long"):
    return model.LaneFacts(name, f"qwen3-{name}", "Qwen3.8 Flash Next", 1000000,
                           900000, 65536, 965536)


class FactsNotStrings(unittest.TestCase):
    def test_numbers_are_numbers(self):
        lane = _lane()
        self.assertIsInstance(lane.context, int)
        self.assertIsInstance(lane.reservation, int)
        self.assertEqual(lane.worst_case, lane.max_input + lane.output_clamp)

    def test_the_worst_case_matches_the_policy_figure(self):
        # 900,000 input + 65,536 output, clamped against a 1,000,000 window: the value the
        # proxy actually reserves for the long lane. Asserted so a field rename cannot
        # silently redefine it.
        self.assertEqual(_lane().worst_case, 965536)

    def test_percentage_is_derived_not_stored(self):
        pool = _pool()
        self.assertAlmostEqual(pool.percentage, 68.09, places=2)
        with self.assertRaises((AttributeError, TypeError)):
            pool.percentage = 1.0          # type: ignore[misc]

    def test_headroom_never_goes_negative(self):
        self.assertEqual(model.PoolFacts(budget=100, reserved=140).headroom, 0)

    def test_a_zero_budget_does_not_divide_by_zero(self):
        self.assertEqual(model.PoolFacts(budget=0, reserved=0).percentage, 0.0)


class ModelIsImmutable(unittest.TestCase):
    def test_the_model_is_frozen(self):
        m = model.DashboardModel(pool=_pool(), lanes={"long": _lane()})
        with self.assertRaises(dataclasses.FrozenInstanceError):
            m.pool = _pool()               # type: ignore[misc]

    def test_the_collections_that_could_carry_drift_are_tuples(self):
        m = model.DashboardModel(pool=_pool(), lanes={}, requests=(), events=(), services=())
        for field in ("requests", "events", "services", "waiting"):
            self.assertIsInstance(getattr(m, field), tuple,
                                  f"{field} is mutable, so it must not be usable as a cache key")

    def test_merged_returns_a_new_value_rather_than_editing(self):
        m = model.DashboardModel(pool=_pool(), lanes={})
        later = m.merged(pool=model.PoolFacts(budget=100, reserved=1))
        self.assertIsNot(m, later)
        self.assertEqual(m.pool.budget, 332500, "the original model was edited")


class DerivedViewHelpers(unittest.TestCase):
    def test_idle_means_nothing_in_flight_and_nothing_queued(self):
        base = model.DashboardModel(pool=_pool(), lanes={})
        self.assertTrue(base.idle)
        req = model.InFlight(key=model.CorrelationKey("sess41a2", 1), lane="long",
                             state="streaming", started=10.0)
        self.assertFalse(base.merged(requests=(req,)).idle)
        self.assertFalse(base.merged(waiting=(req.key,)).idle)

    def test_service_counts_split_on_state_not_on_optimism(self):
        """Four states, three honest buckets.

        "Still starting" is not "broken", and "never heard from" is not "fine". Collapsing either
        into the failing count is what makes a health summary flash red during a normal boot, which
        is the fastest way to train an operator to ignore the one card meant to warn them.
        """
        services = (model.ServiceFacts("kimi-web", "ok"),
                    model.ServiceFacts("searxng", "failed"),
                    model.ServiceFacts("proxy", "degraded"),
                    model.ServiceFacts("notyet", "unknown"))
        m = model.DashboardModel(pool=_pool(), lanes={}, services=services)
        self.assertEqual(m.healthy_services, 1)
        self.assertEqual(m.degraded_services, 1)
        self.assertEqual(m.failing_services, 1,
                         "a service merely starting is not a failure the operator caused")
        self.assertEqual(m.healthy_services + m.degraded_services + m.failing_services, 3,
                         "the unknown service belongs to none of the three counts")

    def test_an_alarm_stays_outstanding_until_acknowledged(self):
        alarm = model.Alarm("policy-drift", "alarm", "policy revalidation failed", first_seen=1.0)
        self.assertTrue(alarm.outstanding)
        self.assertFalse(dataclasses.replace(alarm, acknowledged=True).outstanding)
        self.assertFalse(model.Alarm("x", "warn", "y", first_seen=1.0).outstanding,
                         "a warning is not an alarm: it must not hold the card open")

    def test_an_event_is_not_an_alarm(self):
        ev = model.Event(1.0, "request_complete", "long 3.2s")
        self.assertFalse(hasattr(ev, "acknowledged"))

    def test_a_conversation_label_is_short_and_is_not_the_key(self):
        key = model.CorrelationKey("session_deadbeef41a2", 63, 3)
        self.assertEqual(key.label(), "41a2")
        self.assertNotEqual(key.label(), key.session)

    def test_requests_group_by_conversation(self):
        k1 = model.CorrelationKey("sessAAA", 1)
        k2 = model.CorrelationKey("sessAAA", 2)
        reqs = (model.InFlight(k1, "long", "streaming", 1.0),
                model.InFlight(k2, "long", "streaming", 2.0),
                model.InFlight(model.CorrelationKey("sessBBB", 1), "primary", "waiting", 3.0))
        m = model.DashboardModel(pool=_pool(), lanes={}, requests=reqs)
        grouped = m.by_conversation()
        self.assertEqual(len(grouped), 2)
        self.assertEqual(max(len(v) for v in grouped.values()), 2)

    def test_empty_is_paintable_before_any_source_answers(self):
        m = model.empty()
        self.assertTrue(m.idle)
        self.assertEqual(m.outstanding_alarms, ())
        self.assertIsNone(m.lane("long"), "no data must read as no lane, not as a broken lane")


class MessagesDeclareTheirReach(unittest.TestCase):
    """`affects` is what lets a frame be skipped, so each value is asserted by name."""

    def test_a_poll_that_changed_nothing_is_not_an_event(self):
        self.assertEqual(msg.StatsUpdated(pool=_pool()).affects, "paint")

    def test_the_layout_changing_messages_are_the_ones_that_change_shape(self):
        for kind, why in ((msg.RequestStarted, "a table row can push another past the card"),
                          (msg.RequestFinished, "the same, in reverse"),
                          (msg.AlarmRaised, "calm artwork becomes a list"),
                          (msg.AlarmResolved, "a list becomes calm artwork"),
                          (msg.Resized, "everything"),
                          (msg.ThemeChanged, "margins and detail tiers"),
                          (msg.ModeChanged, "a banner row appears")):
            self.assertEqual(kind().affects, "layout", f"{kind.__name__}: {why}")

    def test_a_module_report_only_repaints_its_own_card(self):
        self.assertEqual(msg.ModuleStatus(module_id="comfyui").affects, "paint")

    def test_messages_are_immutable_and_time_stamped(self):
        m = msg.ServiceChanged("proxy", "ok", "failed")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            m.now = "x"                    # type: ignore[attr-defined]
        self.assertIsInstance(m.at, float)


class ServicesMergeBySource(unittest.TestCase):
    """A health summary is only worth reading if absence can reach it.

    The interesting case is not two sources agreeing about a service, it is one source *stopping*
    to mention a container. Merging by name alone keeps the last row forever, so the board would go
    on promising "6 services healthy" about a stack that now runs five.
    """

    def facts(self, origin, *names, state="ok"):
        return tuple(model.ServiceFacts(name=n, state=state, origin=origin) for n in names)

    def merge(self, existing, incoming, origin=""):
        return model.merge_services(existing, incoming, origin=origin)

    def test_a_service_a_source_stopped_reporting_disappears(self):
        before = self.facts("compose", "kimi-agent", "model-proxy", "searxng")
        after = self.merge(before, self.facts("compose", "kimi-agent", "model-proxy"))
        self.assertEqual([s.name for s in after], ["kimi-agent", "model-proxy"])

    def test_one_source_losing_a_service_does_not_touch_another_sounds(self):
        before = self.facts("compose", "kimi-agent") + self.facts("proxy", "policy")
        after = self.merge(before, (), origin="compose")
        self.assertEqual([s.name for s in after], ["policy"])

    def test_an_unattributed_answer_replaces_nothing(self):
        """The one case where "not reported" must NOT mean gone.

        An incoming set carrying no origin says nothing about who reported what, so concluding
        that every previously-known service has vanished would blank the card on a single
        malformed poll. Absence is only evidence when it comes from a named source.
        """
        before = self.facts("compose", "kimi-agent") + self.facts("proxy", "policy", "engine:mlx")
        after = self.merge(before, ())
        self.assertEqual(len(after), 3)

    def test_merging_the_same_answer_twice_does_not_grow_the_list(self):
        once = self.merge((), self.facts("compose", "a", "b"))
        twice = self.merge(once, self.facts("compose", "a", "b"))
        self.assertEqual([s.name for s in twice], ["a", "b"])

    def test_a_service_that_started_failing_is_replaced_not_appended(self):
        before = self.facts("compose", "searxng")
        after = self.merge(before, self.facts("compose", "searxng", state="failed"))
        self.assertEqual((len(after), after[0].state), (1, "failed"))

    def test_the_health_counts_add_up_after_a_replacement(self):
        before = self.facts("compose", "a", "b", "c")
        merged_state = model.empty().merged(services=self.merge(
            before, self.facts("compose", "a", "b", state="failed"), origin="compose"))
        # `c` is gone because compose stopped reporting it, so it is neither healthy nor failing --
        # it is absent, and a summary that counted it as healthy is the bug this whole merge is for.
        self.assertEqual((merged_state.healthy_services, merged_state.failing_services), (0, 2))


if __name__ == "__main__":
    unittest.main()
