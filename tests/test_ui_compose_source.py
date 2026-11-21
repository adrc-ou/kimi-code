"""Container state to service facts, with the one-shot distinction treated as the bug it is.

The failure this file exists to prevent is not a crash. It is a red card for `agent-state-init`,
which ran, did its job and left -- an outcome the stack requires. A dashboard that marks a normal
completion as a failure teaches the operator to ignore that card inside a day, which is worse than
having no card at all. The fixture therefore contains both an exited-0 initialiser and an
exited-1 one, and the test insists they read differently.

Also pinned: an unmapped state becomes `unknown` rather than `ok`. A state this parser has not seen
is not evidence that everything is fine.
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.source import compose as src  # noqa: E402
from ui.source.base import Source, SourceLoop  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "compose_ps.jsonl"
ONE_SHOTS = ("agent-state-init", "searxng-init")


def _facts(text=None, one_shot=ONE_SHOTS):
    return {f.name: f for f in src.parse(text if text is not None else FIXTURE.read_text(),
                                        one_shot)}


class OneShotsAreNotFailures(unittest.TestCase):
    def test_a_container_that_finished_cleanly_is_ok(self):
        facts = _facts()
        self.assertEqual(facts["agent-state-init"].state, "ok",
                         "a run-once job that did its job must not be a red card")
        self.assertIn("completed", facts["agent-state-init"].detail)
        self.assertFalse(facts["agent-state-init"].unhealthy)

    def test_a_container_that_finished_badly_is_a_failure(self):
        facts = _facts()
        self.assertEqual(facts["searxng-init"].state, "failed")
        self.assertTrue(facts["searxng-init"].unhealthy)
        self.assertNotEqual(facts["searxng-init"].detail, facts["agent-state-init"].detail,
                            "exit 0 and exit 1 read identically, so the counter is meaningless")

    def test_a_long_running_service_that_exited_is_a_failure(self):
        """Without the one-shot exemption the same exit code means the opposite thing."""
        row = json.dumps({"Service": "model-proxy", "State": "exited", "ExitCode": 0,
                          "Status": "Exited (0) 2 hours ago"})
        facts = _facts(row, one_shot=())
        self.assertEqual(facts["model-proxy"].state, "failed",
                         "a proxy that stopped is not a job that finished")


class RunningContainers(unittest.TestCase):
    def test_healthy_running_is_ok(self):
        self.assertEqual(_facts()["kimi-agent"].state, "ok")

    def test_up_but_unhealthy_is_a_failure_not_a_pass(self):
        facts = _facts()
        self.assertEqual(facts["searxng"].state, "failed",
                         "a live container whose own healthcheck fails is not healthy")

    def test_still_starting_is_degraded_not_failed(self):
        """Flashable during every normal boot if this is wrong."""
        facts = _facts()
        adapter = facts["search-adapter"]
        self.assertEqual(adapter.state, "degraded")
        self.assertFalse(adapter.failed,
                         "a service on its way up must not be counted as failing")
        self.assertFalse(adapter.working, "nor as working: it has not proved itself yet")

    def test_an_unknown_state_is_unknown_not_ok(self):
        facts = _facts()
        ghost = facts["ghost-service"]
        self.assertEqual(ghost.state, "unknown")
        self.assertFalse(ghost.failed,
                         "unproven is not the same as broken, and treating it so cries wolf")


class MalformedInput(unittest.TestCase):
    def test_a_single_array_document_parses_too(self):
        rows = [{"Service": "a", "State": "running", "Health": "healthy"},
                {"Service": "b", "State": "exited", "ExitCode": 0}]
        facts = _facts(json.dumps(rows), one_shot=("b",))
        self.assertEqual(facts["a"].state, "ok")
        self.assertEqual(facts["b"].state, "ok")

    def test_one_bad_line_does_not_blank_the_card(self):
        text = FIXTURE.read_text() + "\nthis is not json\n"
        facts = _facts(text)
        self.assertIn("kimi-agent", facts)

    def test_empty_output_is_no_services_rather_than_a_crash(self):
        self.assertEqual(src.parse(""), ())

    def test_a_non_object_record_is_skipped(self):
        self.assertEqual(src.parse('"just a string"'), ())


class TheSourceShell(unittest.TestCase):
    def test_a_failing_compose_cli_reports_the_status_not_its_stderr(self):
        """Compose's own error text can name host paths; the board must not echo them."""

        def runner(argv, **kwargs):
            return type("P", (), {"returncode": 1, "stdout": "",
                                  "stderr": "cannot open /home/someone/.secret"})()

        source = src.ComposeSource(runner=runner)
        reading = source.read()
        self.assertFalse(reading.ok)
        self.assertNotIn("secret", reading.error)
        self.assertIn("exited 1", reading.error)

    def test_a_timeout_becomes_a_reading_rather_than_an_exception(self):
        def runner(argv, **kwargs):
            raise TimeoutError("compose ps hung")

        reading = src.ComposeSource(runner=runner).read()
        self.assertFalse(reading.ok)
        self.assertIn("TimeoutError", reading.error)

    def test_the_command_includes_the_files_it_was_given(self):
        argv = src.ComposeSource(files=("compose.yaml", "compose.search.yaml")).command()
        self.assertIn("compose.search.yaml", argv)
        self.assertIn("ps", argv)

    def test_it_joins_the_scheduling_loop(self):
        loop = SourceLoop((src.ComposeSource(runner=lambda argv, **k: type(
            "P", (), {"returncode": 0, "stdout": FIXTURE.read_text(), "stderr": ""})()),))
        readings = loop.collect(now=0.0)
        self.assertTrue(readings[0].ok)
        self.assertIsInstance(readings[0].value, tuple)


class EverySourceJustifiesItself(unittest.TestCase):
    def test_intervals_have_reasons(self):
        for kind in (src.ComposeSource,):
            instance = kind()
            self.assertTrue(instance.reason, f"{kind.__name__} polls at an unexplained rate")
            self.assertGreaterEqual(instance.interval, 1.0,
                                    f"{kind.__name__} polls faster than a person can read")

    def test_a_source_without_a_reason_is_refused_at_construction(self):
        class Nameless(Source):
            name = "n"
            interval = 2.0

        with self.assertRaises(NotImplementedError):
            Nameless()


if __name__ == "__main__":
    unittest.main()
