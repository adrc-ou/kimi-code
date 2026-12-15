"""A failed copy or a new launch must never inherit an older passing verdict."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from tools import check_report
from tools.check_services import write_report


class ServiceReportTests(unittest.TestCase):
    def test_only_current_run_and_pass_can_replace_private_pending_report(self):
        with tempfile.TemporaryDirectory() as directory:
            target, source = (Path(directory) / name for name in ("host.json", "container.json"))
            check_report.pending(target, "current", "full")
            before = target.read_bytes()
            for run_id, mode, state in (("old", "full", "complete"),
                                        ("current", "quick", "complete"),
                                        ("current", "full", "pending")):
                write_report(source, mode, [], 0, run_id, state)
                self.assertFalse(check_report.collect(source, target, "current", "full"))
                self.assertEqual(target.read_bytes(), before)
            write_report(source, "full", [], 0, "current")
            self.assertTrue(check_report.collect(source, target, "current", "full"))
            self.assertEqual(json.loads(target.read_text())["state"], "complete")
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_new_pending_report_invalidates_old_success_and_bad_copies_stay_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            target, source = (Path(directory) / name for name in ("host.json", "container.json"))
            write_report(target, "full", [], 0, "old")
            check_report.pending(target, "new", "quick")
            self.assertIsNone(json.loads(target.read_text())["exit_code"])
            for content in ("not json", "[]", "{}"):
                source.write_text(content)
                self.assertFalse(check_report.collect(source, target, "new", "quick"))
            self.assertEqual(json.loads(target.read_text())["state"], "pending")

class SelfRepairQueryTests(unittest.TestCase):
    """The projection the launcher reads, because the shell must not hold its own idea of a problem.

    Every assertion here is about what the operator ends up being told: which service the launcher
    will restart, which failures it will name as beyond repair, and which it will stay quiet about
    because somebody accepted them with an expiry.
    """

    TODAY = "2026-12-15"

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def report(self, *checks):
        path = self.root / "service-check.json"
        write_report(path, "quick", list(checks), 1, "run", "complete")
        return path

    def exceptions(self, *entries):
        path = self.root / "exceptions.json"
        path.write_text(json.dumps({"schema_version": 1, "exceptions": list(entries)}),
                        encoding="utf-8")
        return path

    def select(self, report, select, exceptions=None, repaired=""):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = check_report.query(report, select, exceptions, repaired, self.TODAY)
        return code, out.getvalue().splitlines(), err.getvalue()

    def test_only_a_restartable_problem_offers_a_target(self):
        report = self.report(
            {"kind": "service", "name": "search", "status": "FAIL", "detail": "refused",
             "repair": "restart", "targets": ["searxng", "search-adapter"]},
            {"kind": "mcp", "name": "context7", "status": "FAIL", "detail": "HTTP 401",
             "repair": "remote", "why": "served off this host"},
            {"kind": "service", "name": "model-proxy", "status": "PASS", "detail": "ok",
             "repair": "ok"},
            {"kind": "mcp", "name": "images", "status": "SKIP", "detail": "disabled",
             "repair": "skipped", "why": "disabled"},
        )
        self.assertEqual(
            self.select(report, "restart")[1],
            ["names\tsearch", "targets\tsearch-adapter searxng"],
            "the container list ready to pass to compose, with the check it came from beside it")
        self.assertEqual(self.select(report, "blocked")[1], ["mcp\tcontext7\tserved off this host"])
        self.assertEqual(self.select(report, "summary")[1], ["restart=1 blocked=1 accepted=0"])

    def test_a_restarted_service_that_still_fails_becomes_a_named_reason(self):
        report = self.report(
            {"kind": "service", "name": "search", "status": "FAIL", "detail": "refused",
             "repair": "restart", "targets": ["searxng", "search-adapter"]},
        )
        self.assertEqual(self.select(report, "restart", repaired="search")[1], [],
                         "the launcher gets no second restart to try")
        _code, lines, _err = self.select(report, "blocked", repaired="search")
        self.assertEqual(len(lines), 1)
        self.assertIn("restarted search-adapter searxng and it still fails", lines[0])

    def test_an_accepted_service_is_quiet_and_says_for_how_long(self):
        report = self.report(
            {"kind": "mcp", "name": "context7", "status": "FAIL", "detail": "HTTP 500",
             "repair": "remote", "why": "served off this host"},
        )
        exceptions = self.exceptions({"service": "context7", "owner": "adrc-ou",
                                      "reason": "upstream degraded", "expires": "2027-01-31"})
        self.assertEqual(self.select(report, "blocked", exceptions)[1], [])
        self.assertEqual(self.select(report, "accepted", exceptions)[1],
                         ["context7\tuntil 2027-01-31: upstream degraded"])
        self.assertEqual(self.select(report, "summary", exceptions)[1],
                         ["restart=0 blocked=0 accepted=1"])

    def test_an_exception_without_an_owner_reason_or_live_date_does_not_silence_anything(self):
        report = self.report(
            {"kind": "mcp", "name": "context7", "status": "FAIL", "detail": "HTTP 500",
             "repair": "remote", "why": "served off this host"},
            {"kind": "mcp", "name": "serena", "status": "FAIL", "detail": "no tools",
             "repair": "reprobe", "why": "Kimi owns the process"},
        )
        exceptions = self.exceptions(
            {"service": "context7", "owner": "adrc-ou", "reason": "expired",
             "expires": "2026-01-01"},
            {"service": "serena", "owner": "adrc-ou", "expires": "2027-01-31"},
        )
        _code, lines, err = self.select(report, "blocked", exceptions)
        self.assertEqual([line.split("\t")[1] for line in lines], ["context7", "serena"])
        self.assertIn("expired on 2026-01-01", err)
        self.assertIn("entry for serena names no owner or reason", err)

    def test_a_report_that_is_not_a_verdict_projects_nothing(self):
        pending = self.root / "pending.json"
        check_report.pending(pending, "run", "quick")
        for select in ("restart", "blocked", "accepted", "summary"):
            with self.subTest(select=select):
                code, lines, err = self.select(pending, select)
                self.assertEqual((code, lines, err), (0, [], ""))

    def test_the_shipped_exceptions_file_is_readable_and_current(self):
        shipped = Path(__file__).resolve().parents[1] / "service-check-exceptions.json"
        names, notes = check_report.accepted(shipped, self.TODAY)
        self.assertEqual(notes, [], f"a suppression that does not load is a warning the next "
                                    f"launch cannot explain: {notes}")
        self.assertTrue(all(name.strip() for name in names))
