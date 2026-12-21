"""The board's own sources: that a poll reports what happened, including when it did not.

`NetworkProxySource` is the one source that needs no launcher cooperation, so it is the one that can
be tested without Docker -- and the one whose failure modes matter most, because a board that dies
on a bad poll is worse than a board that says the poll failed. Every test here is about the *shape*
of a failed answer: which of "the proxy refused", "the proxy is not answering", and "nobody
implemented the call" reaches the fold, and whether any of them can take the loop down.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

from board import sources as board_sources  # noqa: E402
from board.sources import NetworkProxySource  # noqa: E402


def report(**over):
    base = {"ok": True, "counters": {}, "lanes": {}, "stats": {}, "missing": []}
    base.update(over)
    return base


class ASourceInTheNetwork(unittest.TestCase):
    def source(self, collect):
        return NetworkProxySource(collect, "http://model-proxy:8080/healthz")

    def test_a_good_answer_is_a_reading(self):
        reading = self.source(lambda url, token: report()).read()
        self.assertTrue(reading.ok, reading.error)
        self.assertEqual(reading.source, "proxy")

    def test_the_url_and_token_reach_the_collector(self):
        seen = []

        def collect(url, token):
            seen.append((url, token))
            return report()

        source = NetworkProxySource(collect, "http://host:1/healthz", token="t0ken")
        source.read()
        self.assertEqual(seen, [("http://host:1/healthz", "t0ken")])

    def test_a_refusal_is_reported_rather_than_shown_as_idle(self):
        refused = report(ok=False, error="connection refused")
        reading = self.source(lambda url, token: refused).read()
        self.assertFalse(reading.ok)
        self.assertIn("connection refused", reading.error)

    def test_a_payload_that_is_not_an_object_fails_loudly(self):
        reading = self.source(lambda url, token: []).read()
        self.assertFalse(reading.ok)
        self.assertIn("not an object", reading.error)

    def test_a_collector_that_raises_never_reaches_the_loop(self):
        """The board must survive a source, not be survived by it.

        `collect` is documented not to raise, and a source that let one through would take the loop
        down with it -- an interface failure that costs the operator the session the interface was
        showing them.
        """
        def explode(url, token):
            raise RuntimeError("the socket went")

        reading = self.source(explode).read()
        self.assertFalse(reading.ok)
        self.assertIn("RuntimeError", reading.error)

    def test_the_interval_states_its_reason(self):
        """`Source` refuses an unreasoned cadence; this proves the sentence survived the move."""
        source = self.source(lambda url, token: report())
        self.assertEqual(source.interval, 1.0)
        self.assertIn("one second", source.reason)

    def test_it_is_the_source_the_fold_already_knows(self):
        """Named `proxy`, so the existing FOLD table claims it without a new registration.

        A source the fold does not know is reported as a missing field rather than ignored --
        correct behaviour, wrong outcome for the only source that carries the pool.
        """
        from ui.app import live

        self.assertIn(NetworkProxySource.name, live.FOLD)

    def test_a_reading_from_it_folds_into_the_pool(self):
        from ui.app import live

        fixture = ROOT / "tests" / "fixtures" / "proxy_report_captured.json"
        document = json.loads(fixture.read_text(encoding="utf-8"))
        board = live.LiveBoard(())
        reading = self.source(lambda url, token: document).read()
        board.apply(reading)
        self.assertGreater(board.model.pool.budget, 0)
        self.assertEqual(board.model.pool.rate_capacity, 180_000)


class AHostSnapshotArrives(unittest.TestCase):
    """The file the launcher pushes in, read the way the board reads it."""

    def source(self, payload=None, *, exists=True):
        path = Path(self.dir.name) / "snapshot.json"
        if exists:
            path.write_text(json.dumps(payload if payload is not None else {}), encoding="utf-8")
        return board_sources.HostSnapshotSource(path)

    def setUp(self):
        import tempfile
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def test_a_missing_file_says_the_collector_has_not_run(self):
        reading = self.source(exists=False).read()
        self.assertFalse(reading.ok)
        self.assertIn("has not run yet", reading.error,
                      "an absent collector and an empty stack must not read the same")

    def test_a_good_snapshot_is_a_reading(self):
        reading = self.source({"services": [{"name": "kimi-agent", "state": "running"}]}).read()
        self.assertTrue(reading.ok, reading.error)

    def test_the_fold_separates_services_session_and_ages(self):
        from ui.app import live

        reading = self.source({
            "services": [{"name": "kimi-agent", "state": "running", "health": "healthy"},
                         {"name": "model-proxy", "state": "running", "health": "unhealthy"},
                         {"name": "searxng-init", "state": "exited", "health": ""}],
            "session": {"url": "http://127.0.0.1:5494/#token=t", "token": "t",
                        "platform": "Linux/x86_64", "agent_lane": "long"},
            "service_check": {"full_age_seconds": 2460.0},
        }).read()
        board = live.LiveBoard(())
        board.apply(reading)
        states = {s.name: s.state for s in board.model.services}
        self.assertEqual(states, {"kimi-agent": "ok", "model-proxy": "degraded",
                                  "searxng-init": "failed"},
                         "a container that is up and unhealthy is neither healthy nor dead")
        self.assertEqual(board.model.session.agent_lane, "long")
        self.assertEqual(board.model.stats["service_check_full_age_seconds"], 2460.0)

    def test_a_snapshot_with_no_services_leaves_the_previous_ones_alone(self):
        """Absence in the payload is not 'the host has nothing'."""
        from ui.app import live

        board = live.LiveBoard(())
        board.apply(self.source({"services": [{"name": "kimi-agent", "state": "running"}]}).read())
        board.apply(self.source({"session": {"url": "http://x"}}).read())
        self.assertEqual([s.name for s in board.model.services], ["kimi-agent"])

    def test_a_host_that_came_back_with_problems_names_them(self):
        from ui.app import live

        board = live.LiveBoard(())
        board.apply(self.source({"problems": ["compose ps exited 1"]}).read())
        # The problems ride on the board's own sight, not on the operator's alarm list: a host that
        # could not run `compose ps` has told us something about the collector, and the STACK card
        # says so beside the containers it did get. Nothing about the workload is being claimed.
        sight, = [s for s in board.model.sight if s.degraded]
        self.assertEqual((sight.source, sight.state, sight.marker), ("host", "ok", "partial"))
        self.assertIn("compose ps exited 1", ", ".join(sight.missing),
                      "the host's own words were dropped on the way to the model")
        self.assertEqual(board.model.alarms, ())

    def test_its_source_name_is_one_the_fold_knows(self):
        from ui.app import live

        self.assertIn(board_sources.HostSnapshotSource.name, live.FOLD)


class HostAnswersAreFactsTheBoardKeeps(unittest.TestCase):
    """The `actions` block: an answer arrives once, and has to outlive the poll that carried it.

    The collector reports an action only in the cycle that drained it, so a fold that cleared
    `host_actions` on every snapshot would blank the panel the operator is still looking at ten
    seconds later -- and an empty list arriving where a key is absent would say "the host retracted
    it", which nothing does.
    """

    def setUp(self):
        import tempfile

        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def source(self, payload):
        path = Path(self.dir.name) / "snap.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return board_sources.HostSnapshotSource(path)

    def fold(self, *payloads):
        from ui.app import live

        board = live.LiveBoard(())
        for payload in payloads:
            board.apply(self.source(payload).read())
        return board.model

    def test_an_answer_arrives_as_a_named_thing_not_a_mapping(self):
        model = self.fold({"actions": [{"id": "0001", "action": "keepawake", "ok": False,
                                        "error": "not wired"}]})
        self.assertEqual([(a.id, a.action, a.ok, a.error) for a in model.host_actions],
                         [("0001", "keepawake", False, "not wired")])

    def test_a_snapshot_that_says_nothing_about_actions_retracts_nothing(self):
        model = self.fold({"actions": [{"id": "1", "action": "logs", "ok": True, "lines": ["a"]}]},
                          {"services": [{"name": "kimi-agent", "state": "running"}]})
        self.assertEqual([a.action for a in model.host_actions], ["logs"],
                         "an unrelated poll wiped the answer a panel is showing")

    def test_the_newest_answer_per_action_is_the_one_kept(self):
        old = {"actions": [{"id": "1", "action": "logs", "ok": True, "lines": ["old"]}]}
        new = {"actions": [{"id": "2", "action": "logs", "ok": True, "lines": ["new"]}]}
        model = self.fold(old, new)
        self.assertEqual([(a.id, a.lines) for a in model.host_actions], [("2", ("new",))])

    def test_an_answer_that_names_no_action_is_dropped(self):
        model = self.fold({"actions": [{"ok": True, "lines": ["x"]}]})
        self.assertEqual(model.host_actions, (),
                         "an answer attributed to nothing cannot be shown as answering anything")

    def test_a_refusal_becomes_an_alarm_the_operator_sees_without_opening_a_panel(self):
        from ui.app import live

        model = self.fold({"actions": [{"id": "1", "action": "keepawake", "ok": False,
                                        "error": "not wired to a launcher handle yet"}]})
        fired = {a.alarm_id for a in live.alarms_for(model)}
        self.assertIn("host-refused", fired,
                      "a refusal that only lived inside its panel would be gone on Escape")

    def test_an_answer_that_said_yes_alarms_for_nothing(self):
        from ui.app import live

        model = self.fold({"actions": [{"id": "1", "action": "logs", "ok": True, "lines": ["up"]}]})
        self.assertNotIn("host-refused", {a.alarm_id for a in live.alarms_for(model)})


class TheLaunchersOwnSourceSelection(unittest.TestCase):
    """`--live` with no argument: the route `start.sh` takes and nothing above ever ran.

    Every other live test in this file hands a source a scripted `collect` or a file, so the
    composition step -- the one place the board decides *what* to poll in a real launch -- was
    covered by no test at all. That gap is how the shipped launcher path reached an operator
    raising `NameError` on its first frame: the file-backed branch was exercised for years and the
    in-network branch never was.
    """

    def test_bare_live_builds_a_network_source_from_the_probe(self):
        from board import runtime

        source = runtime._live_source("")
        self.assertIsInstance(source, NetworkProxySource)
        self.assertEqual(source.name, "proxy", "the fold keys on the source name")

    def test_the_probe_its_collect_came_from_is_the_launcher_script(self):
        # The whole reason for injecting `collect` is one definition of the report shape. A second
        # copy of the module would satisfy this test's types while disagreeing about field names.
        from board import runtime

        probe = runtime._probe()
        expected = (ROOT / "tools" / "proxy_stats.py").resolve()
        self.assertEqual(Path(probe.__file__).resolve(), expected)
        self.assertTrue(callable(probe.collect))
        self.assertTrue(probe.DEFAULT_URL)

    def test_the_source_and_the_probe_point_at_the_same_proxy(self):
        from board import runtime

        probe = runtime._probe()
        source = runtime._live_source("")
        self.assertEqual(source.url, probe.DEFAULT_URL,
                         "the board polled one proxy while reading another's field list")
        self.assertIs(source.collect, probe.collect)

    def test_a_named_report_file_selects_the_file_source_instead(self):
        from board import runtime
        from ui.source.proxy import ProxySource

        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "report.json"
            report_path.write_text(json.dumps(report(ok=True)), encoding="utf-8")
            source = runtime._live_source(str(report_path))
        self.assertIsInstance(source, ProxySource)

    def test_both_branches_agree_on_the_interval_they_publish(self):
        # The Poller wakes on the earliest deadline the sources publish. If the two proxy paths
        # disagreed about cadence, a replayed session would exercise a repaint rhythm nobody runs.
        from board import runtime
        from ui.source.proxy import ProxySource

        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "report.json"
            report_path.write_text(json.dumps(report(ok=True)), encoding="utf-8")
            file_source = ProxySource(report_path)
        self.assertEqual(runtime._live_source("").interval, file_source.interval)


class TheServiceCheckRowSaysWhatRan(unittest.TestCase):
    """The STACK card's verdict line, driven by reported ages."""

    def frame(self, **stats):
        import dataclasses

        from board import cards as board

        from ui.glyph.tier import NF_G

        props = dataclasses.replace(board.props_from_fixtures(), stats=stats)
        return board.draw_board(320, 96, NF_G, p=props).plain()

    def test_both_verdicts_appear_when_both_were_reported(self):
        out = self.frame(service_check_full_age_seconds=2460.0,
                         service_check_quick_age_seconds=7980.0)
        self.assertIn("full tool pass 41m0s ago", out)
        self.assertIn("quick 2h13m ago", out)

    def test_an_unreported_check_is_not_invented(self):
        out = self.frame(service_check_full_age_seconds=90.0)
        self.assertIn("full tool pass 1m30s ago", out,
                      "the reported age did not reach the card at its widest rung")
        self.assertNotIn("quick tool pass", out, "a check nobody ran was given an age")

    def test_no_ages_at_all_leaves_no_verdict_line(self):
        out = self.frame()
        self.assertNotIn("tool pass", out)
        self.assertNotIn("checks", out.split("STACK")[0], "the card painted a bare verdict row")


if __name__ == "__main__":
    unittest.main()
