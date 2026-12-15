"""The session-facing half of the service check: one notice per verdict, and nothing else.

This is the part of the design that reaches the model rather than the terminal, so the assertions
are about what a session is told: which services, how often, and what it is deliberately not told
when the launcher owns the fix or somebody accepted the gap.
"""

import contextlib
import io
import json
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from tools import check_notice as notice
from tools.check_report import pending
from tools.check_services import write_report


def check(kind, name, status, detail, repair, **extra):
    return {"kind": kind, "name": name, "status": status, "detail": detail,
            "repair": repair, **extra}


@contextlib.contextmanager
def payload(text):
    """Feed the hook its event document on standard input, the way Kimi does."""
    with mock.patch.object(sys, "stdin", io.StringIO(text)):
        yield


class SessionNoticeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.report = self.root / "service-check.json"
        self.exceptions = self.root / "exceptions.json"
        self.exceptions.write_text(json.dumps({"schema_version": 1, "exceptions": []}),
                                   encoding="utf-8")
        def restore():
            notice.REPORT, notice.EXCEPTIONS, notice.STATE_GLOB = shipped
        shipped = (notice.REPORT, notice.EXCEPTIONS, notice.STATE_GLOB)
        self.addCleanup(restore)
        notice.REPORT = self.report
        notice.EXCEPTIONS = self.exceptions
        notice.STATE_GLOB = str(self.root / "marker.")

    def verdict(self, *checks, mode="quick", run_id="run"):
        write_report(self.report, mode, list(checks), 1, run_id, "complete")

    def say(self, session="session_a"):
        """One hook invocation, returning the text it injected (empty when it said nothing)."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), \
                payload(json.dumps({"hook_event_name": "UserPromptSubmit",
                                    "session_id": session})):
            self.assertEqual(notice.main(), 0)
        return out.getvalue()

    def context(self, session="session_a"):
        printed = self.say(session)
        self.assertTrue(printed, "the session was told nothing")
        return json.loads(printed)["hookSpecificOutput"]["additionalContext"]

    def test_a_stack_with_nothing_wrong_says_nothing(self):
        self.verdict(check("service", "model-proxy", "PASS", "policy enforced", "ok"))
        self.assertEqual(self.say(), "")

    def test_an_absent_or_unfinished_report_is_not_a_verdict(self):
        self.assertEqual(self.say(), "")
        pending(self.report, "run", "quick")
        self.assertEqual(self.say(), "")

    def test_every_left_problem_is_named_with_its_status(self):
        self.verdict(
            check("mcp", "context7", "FAIL", "HTTP 500", "remote", why="served off this host"),
            check("mcp", "github", "SETUP", "bearer unset", "operator",
                  why="needs a value only you can give it"),
        )
        text = self.context()
        self.assertIn("context7 (mcp) FAIL: HTTP 500 -- served off this host", text)
        self.assertIn("github (mcp) SETUP: bearer unset", text)
        self.assertIn("reports 2 degraded service(s)", text)

    def test_a_service_the_launcher_can_restart_is_named_without_being_called_unhandled(self):
        self.verdict(check("service", "search", "FAIL", "connection refused", "restart",
                           targets=["searxng", "search-adapter"]))
        self.assertIn("the launcher owns a restart for it (search-adapter searxng)",
                      self.context())

    def test_an_accepted_service_is_still_told_to_the_session_as_accepted(self):
        # Acceptance quiets the launcher's red block, not the knowledge: an agent that is never told
        # a service is signed-off-degraded discovers it by failing, which is the cost this notice
        # exists to remove. It is named with its expiry so the session can tell a gap from a fault.
        self.verdict(check("mcp", "context7", "FAIL", "HTTP 500", "remote",
                           why="served off this host"))
        self.exceptions.write_text(json.dumps({"schema_version": 1, "exceptions": [
            {"service": "context7", "owner": "adrc-ou", "reason": "upstream degraded",
             "expires": "2099-01-01"}]}), encoding="utf-8")
        self.assertIn("context7 (mcp) FAIL: HTTP 500 -- accepted until 2099-01-01",
                      self.context())

    def test_the_same_verdict_is_said_once_per_session(self):
        self.verdict(check("mcp", "context7", "FAIL", "HTTP 500", "remote",
                           why="served off this host"))
        self.assertTrue(self.say())
        self.assertEqual(self.say(), "", "every prompt repeating one verdict costs context to say "
                                         "nothing new")
        self.assertIn("context7", self.say("session_b"),
                      "a second session on the same stack has not been told yet")

    def test_a_worse_verdict_is_said_again(self):
        self.verdict(check("mcp", "context7", "FAIL", "HTTP 500", "remote",
                           why="served off this host"))
        self.assertTrue(self.say())
        self.assertEqual(self.say(), "")
        self.verdict(
            check("mcp", "context7", "FAIL", "HTTP 500", "remote", why="served off this host"),
            check("mcp", "serena", "FAIL", "no language server", "reprobe",
                  why="Kimi starts it inside the agent container"),
            mode="full",
        )
        self.assertIn("serena", self.context())

    def test_a_long_verdict_is_counted_not_dumped(self):
        self.verdict(*[check("mcp", f"server-{index}", "FAIL", "HTTP 500", "remote",
                             why="served off this host") for index in range(10)])
        text = self.context()
        self.assertIn("reports 10 degraded service(s)", text)
        self.assertIn("and 4 more in", text)
        self.assertLessEqual(len(text.splitlines()), 9)

    def test_an_unreadable_payload_still_notices(self):
        # A hook that cannot parse its own event document must still do its job: Kimi treats a hook
        # failure as fail-open, so silence here would hide the stack's state behind a payload
        # problem of no interest to anybody.
        self.verdict(check("mcp", "context7", "FAIL", "HTTP 500", "remote",
                           why="served off this host"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), payload("not json at all"):
            self.assertEqual(notice.main(), 0)
        self.assertIn("context7", out.getvalue())

    def test_one_server_cannot_write_the_session_context(self):
        # `detail` is the checker's own redacted summary, never a response body, and the cap is what
        # keeps a long one from becoming the notice's whole content.
        self.verdict(check("mcp", "context7", "FAIL", "x" * 4000, "remote",
                           why="served off this host"))
        text = self.context()
        self.assertLess(len(text), 1200)
        self.assertNotIn("x" * 200, text)

    def test_the_notice_names_the_report_the_agent_can_actually_open(self):
        self.verdict(check("mcp", "context7", "FAIL", "HTTP 500", "remote",
                           why="served off this host"))
        self.assertIn(str(notice.REPORT), self.context())

    def test_the_tool_stays_outside_the_reserved_probe_namespace(self):
        # check_services treats every service_*.py beside it as a module probe and reports each one
        # as a service. This is a host-side reader, not a probe, so the prefix is not available to
        # it -- the name that starts with service_ would show up in its own verdict.
        self.assertFalse(Path(notice.__file__).name.startswith("service_"))

    def test_the_shipped_baseline_hook_is_the_notice_and_nothing_else(self):
        import tomllib

        root = Path(__file__).resolve().parents[1]
        config = tomllib.loads((root / "runtime" / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(len(config["hooks"]), 1)
        # Kimi loads no other field in a hook rule, and fails the whole file on an extra one.
        self.assertEqual(set(config["hooks"][0]), {"event", "command", "timeout"})
        self.assertEqual(config["hooks"][0]["event"], "UserPromptSubmit")
        self.assertTrue(config["hooks"][0]["command"].endswith("check_notice.py"))
        self.assertLessEqual(config["hooks"][0]["timeout"], 10,
                             "the hook runs in front of every prompt the operator sends")

    def test_yesterday_is_already_expired_too(self):
        # The notice judges expiry by the day it runs, not a date written into a fixture, so a
        # suppression that lapsed overnight stops quieting the session on the next prompt.
        from datetime import timedelta

        self.verdict(check("mcp", "context7", "FAIL", "HTTP 500", "remote",
                           why="served off this host"))
        yesterday = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
        self.exceptions.write_text(json.dumps({"schema_version": 1, "exceptions": [
            {"service": "context7", "owner": "adrc-ou", "reason": "lapsed",
             "expires": yesterday}]}), encoding="utf-8")
        self.assertIn("context7", self.context())


if __name__ == "__main__":
    unittest.main()
