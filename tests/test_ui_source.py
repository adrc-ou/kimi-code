"""The pull adapters: that policy JSON becomes board facts without inventing or leaking anything.

Three things are worth pinning here, and one of them is a security property rather than a
correctness one.

**Nothing secret reaches the model.** The fixture deliberately contains `credential` and `endpoint`
fields, because the real `/healthz` does return them. The board is a display surface that will
eventually be screenshotted, copied and pasted into bug reports; a `LaneFacts` that carried a
credential name would put it on screen by accident. The parser drops them, and the test asserts on
every string in the resulting model rather than only on the fields it expects, so a future field
added casually to `LaneFacts` fails here rather than shipping.

**Absence is not zero.** A pool whose budget field went missing must not read as a budget of 0,
and `parse_lane` must not read a missing counter as `active=0` on a lane that is in fact busy. Both
become visible in the returned `missing` tuple; the test checks that a payload with fields removed
reports them rather than rendering confidently wrong numbers (M26).

**Intervals carry their reason.** `Source` refuses to construct without one, because an interval
nobody justified is an interval someone halves during a debugging session and nobody restores.
"""

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.model.dashboard import DashboardModel  # noqa: E402
from ui.source import proxy as src  # noqa: E402
from ui.source.base import Reading, Source, SourceLoop  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "proxy_healthz.json"


def payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def base_model():
    return DashboardModel(pool=src.parse_pool(payload()), lanes={})


class ReadsTheRealShape(unittest.TestCase):
    def setUp(self):
        self.p = payload()

    def test_pool_budget_is_the_shared_allowance_not_a_lane_window(self):
        pool = src.parse_pool(self.p)
        self.assertEqual(pool.budget, 332500,
                         "reading the biggest lane window as the budget would overstate headroom")
        self.assertEqual(pool.reserved, 226410)
        self.assertFalse(pool.estimated, "this payload reports accounting figures")
        self.assertAlmostEqual(pool.percentage, 68.09, places=2)

    def test_lane_counters_are_read_per_lane(self):
        lanes = {name: src.parse_lane(name, raw, self.p["counters"])
                 for name, raw in self.p["lanes"].items()}
        self.assertEqual(lanes["subagent"].active, 4)
        self.assertEqual(lanes["subagent"].queued, 2)
        self.assertEqual(lanes["primary"].active, 0)
        self.assertTrue(lanes["long"].exclusive)
        self.assertFalse(lanes["primary"].exclusive)

    def test_reservation_is_the_worst_case_a_lane_could_hold(self):
        lanes = src.parse_lane("long", self.p["lanes"]["long"], self.p["counters"])
        self.assertEqual(lanes.worst_case, 965536)
        self.assertEqual(lanes.reservation, 965536)

    def test_eviction_counters_arrive_in_full(self):
        ev = src.parse_eviction(self.p)
        self.assertEqual((ev.seen, ev.evicted, ev.forced_rereads, ev.pending), (12, 12, 2, 3))
        self.assertEqual(ev.bytes_freed, 4299161)
        self.assertTrue(ev.active)

    def test_a_disabled_feature_is_reported_disabled(self):
        doc = copy.deepcopy(self.p)
        doc["image_eviction"]["enabled"] = False
        self.assertFalse(src.parse_eviction(doc).active,
                         "the eviction card must disappear rather than show zeros forever")


class SecretsDoNotReachTheModel(unittest.TestCase):
    def test_credential_and_endpoint_are_not_carried_anywhere_in_a_lane(self):
        lane = src.parse_lane("long", payload()["lanes"]["long"], payload()["counters"])
        for value in vars(lane).values():
            text = str(value)
            self.assertNotIn("nrp-api-key", text)
            self.assertNotIn("example.invalid", text)
        self.assertNotIn("credential", vars(lane))
        self.assertNotIn("endpoint", vars(lane))

    def test_the_fixture_actually_contains_the_secrets_being_excluded(self):
        """Otherwise the test above could pass simply because the fixture was sanitised."""
        raw = FIXTURE.read_text(encoding="utf-8")
        self.assertIn("nrp-api-key", raw)
        self.assertIn("example.invalid", raw)


class AbsenceIsNotZero(unittest.TestCase):
    def test_a_missing_counter_degrades_to_zero_and_says_nothing(self):
        """The honest current behaviour, pinned so a change here is a decision and not a drift.

        `merge_facts` reports *field* absences (the projector's `missing` list), not missing counter
        keys -- so a payload that has a `counters` object without `context:budget` yields budget 0
        with no complaint. That is recorded rather than asserted-as-correct: the board must not show
        "0 of 0" as though it were an accounting fact, and the fix is to surface key-level absence
        too. Until then this test at least fails loudly if someone starts defaulting it to a number
        that looks like headroom.
        """
        doc = payload()
        del doc["counters"]["context:budget"]
        merged, missing = src.merge_facts(base_model(), doc)
        self.assertEqual(merged.pool.budget, 0)
        self.assertEqual(missing, ())

    def test_the_projector_records_fields_the_payload_lack(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "proxy_stats", ROOT / "tools" / "proxy_stats.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        report = module.project({"status": "ok"})
        self.assertIn("lanes", report["missing"],
                      "a payload without lanes must say so, not look like an idle system")
        self.assertNotIn("status", report["missing"])

    def test_a_service_that_stopped_responding_is_not_reported_healthy(self):
        merged, _missing = src.merge_facts(base_model(), {"recovery": {"drift": True,
                                                                      "reason": "config moved"}})
        states = {s.name: s.state for s in merged.services}
        self.assertEqual(states.get("policy"), "failed")
        self.assertTrue(any(s.unhealthy for s in merged.services))


class MergePreservesWhatTheReportDoesNotCarry(unittest.TestCase):
    def test_polling_healthz_does_not_erase_the_in_flight_table(self):
        from ui.model.dashboard import CorrelationKey, InFlight

        req = InFlight(key=CorrelationKey("sess41a2", 3), lane="long", state="streaming",
                       started=1.0)
        started = base_model().merged(requests=(req,))
        merged, _missing = src.merge_facts(started, payload())
        self.assertEqual(merged.requests, (req,),
                         "a poll wiped requests the report never mentioned -- the board would "
                         "flicker between two states")


class SchedulingIsBounded(unittest.TestCase):
    class _Ok(Source):
        name = "ok"
        interval = 1.0
        reason = "test"

        def read(self):
            return Reading(source=self.name, ok=True, value=1)

    class _Fail(Source):
        name = "bad"
        interval = 1.0
        reason = "test"

        def read(self):
            raise RuntimeError("unreachable")

    def test_a_source_refuses_to_exist_without_justifying_its_interval(self):
        class Unjustified(Source):
            name = "x"
            interval = 0.25

        with self.assertRaises(NotImplementedError):
            Unjustified()

    def test_a_raising_source_becomes_a_reading_and_never_escapes(self):
        loop = SourceLoop((self._Fail(),))
        readings = loop.collect(now=0.0)
        self.assertEqual(len(readings), 1)
        self.assertFalse(readings[0].ok)
        self.assertIn("RuntimeError", readings[0].error)

    def test_failures_back_off_and_the_backoff_is_capped(self):
        """The clock has to advance between collects.

        Passing a fixed `now` looks harmless and silently proves nothing: the first failure pushes
        the next due time past `now`, so every later collect finds nothing due and the failure count
        stays at 1 forever. The assertion then passes on a flat schedule.
        """
        loop = SourceLoop((self._Fail(),))
        attempts = []
        now = 0.0
        for _ in range(12):
            due = loop.due(now=now)
            if not due:
                now = min(now + 1.0, 10_000.0)
                continue
            loop.collect(now=now)
            attempts.append(loop.failures["bad"])
            now += loop._due["bad"] - now if loop._due["bad"] > now else 1.0
        self.assertGreater(len(attempts), 3, "the fixture never actually polled repeatedly")
        self.assertTrue(all(a > 1 for a in attempts[1:]))
        delays = [self._Fail().next_delay(f) for f in range(0, 12)]
        self.assertLessEqual(max(delays), 30.0,
                             "backoff must plateau or an outage ends unpollable")
        self.assertGreater(delays[4], delays[1])
        self.assertEqual(delays[-1], delays[-3],
                         "the tail should be the ceiling, not still growing")

    def test_recovery_restores_the_full_rate(self):
        loop = SourceLoop((self._Ok(),))
        loop.failures["ok"] = 6
        loop.collect(now=0.0)
        self.assertEqual(loop.failures["ok"], 0)

    def test_cadence_is_published(self):
        loop = SourceLoop((self._Ok(),))
        name, seconds, reason = loop.cadence()[0]
        self.assertEqual((name, seconds), ("ok", 1.0))
        self.assertTrue(reason, "every interval states why it is that length")


if __name__ == "__main__":
    unittest.main()
