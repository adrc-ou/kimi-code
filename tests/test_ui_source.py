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

#: The single context counter this plan declares. Its id contains a dot, which is why every reader
#: below takes it as a whole key rather than as a path built by splitting one.
COUNTER = "context:nrp/Qwen3.8 Flash Next"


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

    def test_lane_activity_is_counted_from_the_requests_not_the_counter(self):
        """Per-lane figures come from the table, because the counter does not have them.

        Three lanes name one counter, so the snapshot's `active` is every lane at once: reading it
        as a lane's own would have put five requests on `long` where exactly one is running, and
        the number would have looked reasonable in a way a zero never does.
        """
        model, _missing = src.merge_facts(base_model(), self.p)
        self.assertEqual((model.lane("subagent").active, model.lane("subagent").queued), (4, 2))
        self.assertEqual((model.lane("long").active, model.lane("long").queued), (1, 0))
        self.assertEqual((model.lane("primary").active, model.lane("primary").queued), (0, 0))
        self.assertTrue(model.lane("long").exclusive)
        self.assertFalse(model.lane("primary").exclusive)

    def test_the_shared_counter_is_not_mistaken_for_a_lane_figure(self):
        """The guard the wrong reading would have needed, stated as its own case."""
        gates = src.counters_of(self.p, "context")
        self.assertEqual(gates[COUNTER]["active"], 5, "one long and four subagents")
        model, _missing = src.merge_facts(base_model(), self.p)
        self.assertNotEqual(model.lane("subagent").active, gates[COUNTER]["active"])
        self.assertEqual(model.lane("subagent").limit, gates[COUNTER]["request_limit"])

    def test_reservation_is_the_worst_case_a_lane_could_hold(self):
        lanes = src.parse_lane("long", self.p["lanes"]["long"], src.pool_gate(self.p))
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
    def test_a_counter_that_lost_its_budget_key_says_so(self):
        """Key-level absence, which used to be the gap and is now the rule.

        `merge_facts` once reported only *field* absences, so a payload whose shared context counter
        had lost `context_budget` yielded a budget of 0 with no complaint, and the card painted
        "0 of 0" as though it were an accounting fact. This test pinned that behaviour rather than
        hiding it; the surface-the-key fix is in, so it now pins the fix, and it still fails if a
        renamed counter is allowed to degrade into a number that looks like headroom.
        """
        doc = payload()
        del doc["counters"][COUNTER]["context_budget"]
        merged, missing = src.merge_facts(base_model(), doc)
        self.assertEqual(merged.pool.budget, 0)
        self.assertIn("counters.context_budget", missing)

    def test_a_counter_that_lost_its_reading_says_so_too(self):
        """`reserved` is the other half of the gauge, and 0 reserved is a claim of an idle pool."""
        doc = payload()
        del doc["counters"][COUNTER]["reserved_context"]
        _merged, missing = src.merge_facts(base_model(), doc)
        self.assertIn("counters.reserved_context", missing)

    def test_a_plan_with_no_context_counter_at_all_is_not_blamed_on_a_key(self):
        """Absence of the whole counter is already reported as the counter; no duplicate name."""
        doc = payload()
        doc["counters"] = {}
        _merged, missing = src.merge_facts(base_model(), doc)
        self.assertNotIn("counters.context_budget", missing)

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
    def test_polling_without_a_table_does_not_erase_the_in_flight_rows(self):
        from ui.model.dashboard import CorrelationKey, InFlight

        req = InFlight(key=CorrelationKey("sess41a2", 3), lane="long", state="streaming",
                       started=1.0)
        started = base_model().merged(requests=(req,))
        doc = payload()
        del doc["inflight"]
        merged, missing = src.merge_facts(started, doc)
        self.assertEqual(merged.requests, (req,),
                         "a poll wiped requests the report never mentioned -- the board would "
                         "flicker between two states")
        self.assertIn("inflight", missing)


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
                                          "completed": 15, "failed": 1,
                                          "output_tokens": 9_100,
                                          "output_tokens_unmeasured": 3})
        )
        self.assertEqual(table.totals,
                         inflight.RequestTotals(18, 2, 15, 1, 9_100, 3))
        self.assertEqual(table.missing, ())
        self.assertEqual(table.totals.as_mapping()["retried"], 2)

    def test_a_tally_the_endpoint_never_named_is_absent_rather_than_zero(self):
        """A proxy from before the token counter must not be read as a session that made nothing.

        `as_mapping` is what reaches `model.totals`, so the names it leaves out are the names the
        card then declines to print -- and `missing` carries them to the operator as a disagreement
        between the two revisions, which is what it is.
        """
        table = inflight.parse_inflight(
            self.block(self.row(), totals={"admitted": 18, "retried": 2,
                                          "completed": 15, "failed": 1})
        )
        self.assertEqual(table.totals.absent,
                         ("output_tokens", "output_tokens_unmeasured"))
        self.assertNotIn("output_tokens", table.totals.as_mapping())
        self.assertIn("inflight.totals.output_tokens", table.missing)
        self.assertEqual(table.totals.as_mapping()["admitted"], 18)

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


class TheCounterVocabularyIsTheRealOne(unittest.TestCase):
    """Both fixtures are shaped the way the proxy shapes its reply.

    This class existed to record the opposite: `parse_pool` and `parse_lane` were reading flat
    names -- `context:budget`, `active:long`, `limit:long` -- that the proxy has never emitted, so
    the capacity gauge read zero and every lane read idle against a live stack while the whole
    suite stayed green. The scenario fixture had been transcribed from the same misreading as the
    parser, which is the reason three unit tests could agree with each other and disagree with the
    program.

    What keeps that from returning is not the assertions below, it is `proxy_report_captured.json`
    -- bytes written by a probe against a running proxy -- and the shape test that requires the
    hand-staged fixture to use exactly its vocabulary. A fixture can be wrong; two independent
    sources of the same document cannot both be wrong about its keys in the same way.
    """

    def captured(self):
        path = Path(__file__).parent / "fixtures" / "proxy_report_captured.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_both_fixtures_nest_counters_by_counter_id(self):
        for document in (payload(), self.captured()):
            counters = document["counters"]
            self.assertEqual(list(counters), [COUNTER])
            for flat in ("context:budget", "context:reserved", "concurrent_limit",
                         "active:long", "queued:long", "limit:long", "context:estimated"):
                self.assertNotIn(flat, counters, f"the fictional name {flat} came back")

    def test_a_counter_that_published_no_request_limit_answers_zero(self):
        """The concurrency ceiling is read, never assumed.

        `parse_pool` used to fall back to 16, which was harmless while nothing printed it -- and
        then the card grew a `requests n/16` meter, at which point the fallback became a limit the
        board invented for a provider that had stated none. Zero means the meter is omitted.
        """
        doc = payload()
        del doc["counters"][COUNTER]["request_limit"]
        self.assertEqual(src.parse_pool(doc).concurrent_limit, 0)

    def test_the_scenario_fixture_uses_the_live_vocabulary_exactly(self):
        """Same keys, not merely the same shape -- a renamed field must fail here first."""
        live = set(self.captured()["counters"][COUNTER])
        staged = set(payload()["counters"][COUNTER])
        self.assertEqual(staged, live)

    def test_the_pool_reads_the_live_payload(self):
        pool = src.parse_pool(self.captured())
        self.assertEqual(pool.budget, 332_500)
        self.assertGreater(pool.reserved, 0)
        self.assertLess(pool.reserved, pool.budget)

    def test_the_pool_is_not_read_as_a_lane_window(self):
        """Three lanes share one allowance, and the widest window is 965,536 of it."""
        pool = src.parse_pool(payload())
        self.assertEqual(pool.budget, 332_500, "the counter's number, not any lane's")

    def test_a_lane_reports_the_requests_it_is_actually_serving(self):
        model, _missing = src.merge_facts(base_model(), self.captured())
        self.assertEqual(model.lane("long").active, 1)
        self.assertEqual(model.lane("subagent").queued, 1)
        self.assertEqual(model.lane("primary").active, 0)

    def test_a_reserve_of_estimate_is_marked_as_guessed(self):
        """The pool figure is priced from a character count until the response reports tokens.

        Reported only when there is something in the pool to be an estimate *of*: a zero reserved
        is an exact zero, and stamping it [estimated] would hedge a measurement that needs no
        hedging, teaching the operator to read the marker as noise.
        """
        with_table, _ = src.merge_facts(base_model(), self.captured())
        self.assertTrue(with_table.pool.estimated)

        idle = dict(self.captured())
        idle["inflight"] = {"count": 0, "waiting": 0, "requests": [],
                            "totals": {"admitted": 0, "retried": 0, "completed": 0, "failed": 0}}
        idle["counters"] = {COUNTER: {**idle["counters"][COUNTER], "reserved_context": 0}}
        without_table, _ = src.merge_facts(base_model(), idle)
        self.assertFalse(without_table.pool.estimated)


class PerLaneHoldingsReconcileWithThePool(unittest.TestCase):
    """Summing each lane's live reservations must equal the figure the counter reports.

    This is arithmetic the proxy performs, not a convention: a gate adds the exact price it admitted
    a request at, and releases the same number. So if the board's per-lane view and its pool gauge
    disagree, one of them is reading the wrong field -- and the mistake available here is a subtle
    and plausible one, because `LaneFacts.reservation` sounds like what a lane holds but is what a
    lane could at most hold.

    The fixture was inconsistent with this when the view was first written: its counter total summed
    bare estimates while each row carried estimate + output clamp, so the two disagreed by the
    clamps of five requests.
    """

    def test_the_held_total_is_the_reserved_figure(self):
        model, _missing = src.merge_facts(base_model(), payload())
        held = model.lane_held()
        self.assertEqual(sum(held.values()), model.pool.reserved)
        self.assertEqual(set(held), {"long", "subagent"})

    def test_a_queued_request_is_not_counted_as_holding_capacity(self):
        from ui.model.dashboard import CorrelationKey, InFlight

        base = DashboardModel(pool=src.parse_pool(payload()), lanes={})
        base = base.merged(requests=(
            InFlight(key=CorrelationKey("a", 1), lane="long", state="streaming", started=0.0,
                     reservation=1000),
            InFlight(key=CorrelationKey("b", 1), lane="long", state="waiting", started=0.0,
                     reservation=5000),
            InFlight(key=CorrelationKey("c", 1), lane="subagent", state="retrying", started=0.0,
                     reservation=700)))
        self.assertEqual(dict(base.lane_held()), {"long": 1000},
                         "a request that has not been admitted has spent nothing")

    def test_the_lane_ceiling_is_not_mistaken_for_what_a_lane_holds(self):
        model, _missing = src.merge_facts(base_model(), payload())
        self.assertNotEqual(model.lane_held().get("long", 0), model.lane("long").reservation)
        self.assertLess(model.lane_held().get("long", 0), model.lane("long").reservation)

if __name__ == "__main__":
    unittest.main()


# The launcher hands over one vetted URL, so that is the input these tests supply. The banner
# itself -- ANSI escapes, both Local and Network lines, and the port/path/userinfo filter -- is
# exercised in tests/test_open_kimi_browser.py, which is where that parser lives.
TOKEN = "fixtureTokenValue000000000000000000000000"
BANNER = f"http://localhost:5494/#token={TOKEN}"


class SessionFactsArrive(unittest.TestCase):
    def test_the_token_is_the_authenticated_fragment(self):
        from ui.source.session import token_of

        self.assertEqual(token_of(BANNER), TOKEN)

    def test_a_url_with_no_token_fragment_is_not_a_session(self):
        from ui.source.session import token_of

        self.assertEqual(token_of("http://localhost:5494/"), "")
        self.assertEqual(token_of(""), "")

    def test_an_unadvertised_session_is_a_failure_not_an_empty_token(self):
        """An empty field in the header reads as a layout quirk; this is a real state."""
        from ui.source.session import SessionSource

        source = SessionSource(lambda: "")
        reading = source.read()
        self.assertFalse(reading.ok)
        self.assertIn("not advertised", reading.error)

    def test_the_banner_is_read_once_and_then_held(self):
        from ui.source.session import SessionSource

        calls = {"n": 0}

        def fetch():
            calls["n"] += 1
            return BANNER

        source = SessionSource(fetch)
        self.assertTrue(source.read().ok)
        source.read()
        source.read()
        self.assertEqual(calls["n"], 1,
                         "a credential re-fetched on a timer is a leak on a schedule")

    def test_a_fetch_that_raises_becomes_a_reading_not_a_crash(self):
        from ui.source.session import SessionSource

        def broken():
            raise RuntimeError("docker is not running")

        reading = SessionSource(broken).read()
        self.assertFalse(reading.ok)
        self.assertIn("docker is not running", reading.error)

    def test_keepawake_distinguishes_no_from_never_asked(self):
        """`bool(payload.get("keepawake", True))` failed in both directions at once.

        Unreported became a confident "awake on", and a reported `false` became indistinguishable
        from silence -- so the header could not tell the operator the difference between "the host
        is not being held awake" and "nobody told this board either way". The keep-awake assertion
        is a host process the container cannot see, so absence is the state a live board is actually
        in until the launcher reports otherwise.
        """
        from ui.source.session import parse_session

        self.assertIsNone(parse_session({"instance_id": "i"}).keepawake)
        self.assertIs(parse_session({"keepawake": False}).keepawake, False)
        self.assertIs(parse_session({"keepawake": True}).keepawake, True)

    def test_the_launchers_own_facts_travel_with_the_token(self):
        from ui.source.session import SessionSource, parse_session

        source = SessionSource(lambda: BANNER,
                               facts={"instance_id": "eda3f42afd", "workspace": "/w",
                                      "agent_lane": "long", "keepawake": True})
        facts = parse_session(source.read().value)
        self.assertEqual((facts.instance_id, facts.workspace, facts.agent_lane),
                         ("eda3f42afd", "/w", "long"))
        self.assertTrue(facts.keepawake)
        self.assertTrue(facts.token, "the header has nothing without this")

    def test_folding_a_session_leaves_every_other_source_alone(self):
        from ui.model.dashboard import PoolFacts
        from ui.source.session import fold_session

        base = DashboardModel(pool=PoolFacts(budget=332_500, reserved=1000), lanes={})
        base = base.merged(requests=(object(),))
        folded = fold_session(base, {"token": "t", "instance_id": "i", "agent_lane": "long"})
        self.assertEqual(folded.requests, base.requests)
        self.assertEqual(folded.pool, base.pool)
        self.assertEqual(folded.session.agent_lane, "long")
