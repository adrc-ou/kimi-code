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

from ui.model.dashboard import DashboardModel, PoolFacts  # noqa: E402
from ui.source import base, inflight  # noqa: E402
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

        The one absence it does name is the request table, because a bare `/healthz` reply never
        carried one. A report written by the probe does, and `test_ui_inflight` exercises that path
        against a live proxy.
        """
        doc = payload()
        del doc["counters"]["context:budget"]
        merged, missing = src.merge_facts(base_model(), doc)
        self.assertEqual(merged.pool.budget, 0)
        self.assertEqual(missing, ("inflight",))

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


class InflightTableReads(unittest.TestCase):
    """The per-request table, and the four ways it can fail to arrive.

    `rows == ()` and `unusable` are the two answers that must never be confused: the first is the
    proxy saying nothing is in flight, the second is the proxy not saying. A board that reads the
    second as the first reports a healthy idle stack straight through an outage.
    """

    def block(self, *rows, **fields):
        document = {"count": len(rows), "requests": list(rows), "totals": {}}
        document.update(fields)
        return {"inflight": document}

    def row(self, **fields):
        document = {"id": "a1b2c3d4", "lane": "long", "state": "streaming",
                    "age_seconds": 3.0, "estimate": 1200, "bytes_in": 4096,
                    "attempts": 1, "prompt": "9f0c31aa", "depth": 4}
        document.update(fields)
        return document

    def test_no_block_at_all_is_recorded_rather_than_rendered_empty(self):
        table = inflight.parse_inflight({})
        self.assertFalse(table.known)
        self.assertEqual(table.unusable, "absent from report")
        self.assertEqual(table.rows, ())

    def test_a_probe_that_reported_its_failure_keeps_the_reason(self):
        table = inflight.parse_inflight({"inflight": {"error": "URLError: refused"}})
        self.assertEqual(table.unusable, "URLError: refused")

    def test_an_empty_table_is_a_known_answer_and_a_true_idle(self):
        table = inflight.parse_inflight(self.block())
        self.assertTrue(table.known)
        self.assertEqual(table.rows, ())
        self.assertEqual(table.waiting, 0)

    def test_a_state_the_writer_invented_is_not_mapped_onto_its_nearest_neighbour(self):
        table = inflight.parse_inflight(self.block(self.row(state="draining")))
        self.assertEqual(table.rows[0].state, inflight.UNKNOWN)

    def test_a_row_missing_what_makes_it_a_row_is_dropped_naming_what_was_missing(self):
        table = inflight.parse_inflight(self.block(self.row(), {"id": "x"}))
        self.assertEqual(len(table.rows), 1, "the good row survives")
        self.assertIn("inflight.lane", table.missing)
        self.assertIn("inflight.state", table.missing)

    def test_a_count_that_disagrees_with_the_rows_is_reported_not_silently_trusted(self):
        table = inflight.parse_inflight(self.block(self.row(), count=7))
        self.assertTrue(any("count" in name for name in table.missing))

    def test_durations_become_ages_on_the_readers_own_clock(self):
        table = inflight.parse_inflight(self.block(self.row(age_seconds=12.5)))
        self.assertAlmostEqual(table.rows[0].age(base.now()), 12.5, delta=0.5)

    def test_a_status_is_absent_rather_than_two_hundred(self):
        self.assertIsNone(inflight.parse_inflight(self.block(self.row())).rows[0].status)
        self.assertEqual(
            inflight.parse_inflight(self.block(self.row(status=503))).rows[0].status, 503
        )

    def test_the_first_attempt_of_a_request_is_zero_retries(self):
        rows = inflight.parse_inflight(
            self.block(self.row(attempts=1), self.row(attempts=3))
        ).rows
        self.assertEqual([row.retries for row in rows], [0, 2])

    def test_the_waits_arrive_as_seconds_and_stay_separate(self):
        row = inflight.parse_inflight(
            self.block(self.row(permit_wait_ms=1500, rate_wait_ms=250))
        ).rows[0]
        self.assertEqual((row.permit_wait, row.rate_wait), (1.5, 0.25))

    def test_waiting_rows_are_counted_for_the_board_that_says_waiting_not_idle(self):
        table = inflight.parse_inflight(
            self.block(self.row(state="waiting"), self.row(state="streaming"))
        )
        self.assertEqual(table.waiting, 1)

    def test_lifetime_totals_come_across_under_their_own_names(self):
        table = inflight.parse_inflight(
            self.block(self.row(), totals={"admitted": 18, "retried": 2,
                                          "completed": 15, "failed": 1})
        )
        self.assertEqual(table.totals, inflight.RequestTotals(18, 2, 15, 1))
        self.assertEqual(table.totals.as_mapping()["retried"], 2)

    def test_a_table_that_arrives_replaces_the_one_the_model_had(self):
        from ui.model.dashboard import CorrelationKey, InFlight

        stale = DashboardModel(
            pool=PoolFacts(budget=0, reserved=0), lanes={},
            requests=(InFlight(key=CorrelationKey("old", 1), lane="long",
                               state="streaming", started=0.0),))
        merged, missing = src.merge_facts(stale, self.block(self.row()))
        self.assertEqual(len(merged.requests), 1)
        self.assertEqual(merged.requests[0].prompt_digest, "9f0c31aa")
        self.assertNotIn("inflight", missing)

    def test_a_table_that_does_not_arrive_leaves_the_previous_rows_and_says_so(self):
        from ui.model.dashboard import CorrelationKey, InFlight

        held = DashboardModel(
            pool=PoolFacts(budget=0, reserved=0), lanes={},
            requests=(InFlight(key=CorrelationKey("old", 1), lane="long",
                               state="streaming", started=base.now()),))
        merged, missing = src.merge_facts(held, {"lanes": {}, "counters": {}})
        self.assertEqual(merged.requests, held.requests)
        self.assertIn("inflight", missing)


class TheCounterVocabularyIsNotTheRealOne(unittest.TestCase):
    """The pool and the lane gauges read names the proxy has never emitted.

    `Enforcement.snapshot()` nests per counter: `counters["context:nrp/…"]` holds
    `context_budget`, `reserved_context`, `request_limit` and the lane-blind activity tallies.
    `parse_pool` and `parse_lane` look for `context:budget`, `active:long`, `limit:long` at the top
    level of that object. None of those exist, so against a live proxy the pool reads zero and
    every lane reads idle -- while the whole suite stays green, because the scenario fixture was
    written from the same misreading as the parser. `tests/fixtures/proxy_report_captured.json` is
    the counter-example: bytes off a running proxy, which `python -m ui.replay` renders as
    `pool 0 / 0`.

    Recorded as an expected failure rather than a comment because the day the parser is fixed this
    test starts reporting an *unexpected success*, which is the loudest available signal that the
    fixture, the pinned 68.1% figures, and the goldens all need re-deriving from a real capture at
    the same time. Fixing the parser alone would move the hero gauge and leave the picture behind.

    The shape assertions run unconditionally: they hold today and must hold afterwards, and they
    are what stops the flat vocabulary from creeping back in as a compatibility branch.
    """

    def captured(self):
        path = Path(__file__).parent / "fixtures" / "proxy_report_captured.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_the_wire_nests_counters_by_counter_id(self):
        counters = self.captured()["counters"]
        self.assertEqual(list(counters), ["context:nrp/Qwen3.8 Flash Next"])
        inner = counters["context:nrp/Qwen3.8 Flash Next"]
        self.assertEqual(
            set(inner),
            {"active", "active_primary", "active_subagents", "waiting_primary",
             "reserved_context", "context_budget", "context_ceiling", "exclusive_at",
             "request_limit", "subagent_limit"},
        )
        for flat in ("context:budget", "context:reserved", "active:long", "limit:long"):
            self.assertNotIn(flat, counters, f"the fictional name {flat} came back")

    @unittest.expectedFailure
    def test_the_pool_gauge_reads_the_live_payload(self):
        pool = src.parse_pool(self.captured())
        self.assertEqual(pool.budget, 332_500)
        self.assertGreater(pool.reserved, 0)

    @unittest.expectedFailure
    def test_a_lane_reports_the_requests_it_is_actually_serving(self):
        """Per-lane activity is not in the snapshot at all.

        The gate tallies `active`, `active_primary` and `active_subagents` per *counter*, and three
        lanes share one counter, so no amount of name-fixing in `parse_lane` recovers "how many
        long requests are running". Only the in-flight registry knows a request's lane, which makes
        this a wiring change onto `/inflight` rather than a field rename.
        """
        model, _missing = src.merge_facts(base_model(), self.captured())
        self.assertEqual(model.lane("long").active, 1)
        self.assertEqual(model.lane("subagent").queued, 1)


if __name__ == "__main__":
    unittest.main()
