"""Verify the authenticated registration contract without operator state."""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
# The repository root, so that `tests.helpers` resolves under every way of running the suite.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.helpers import tracked_files  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "register_workspace", ROOT / "tools/register_workspace.py"
)
registration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registration)


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        (home / "server.token").write_text("fixture-private-token\n")
        # The scratch directory is an absolute path in the container; a test that ran main()
        # unpointed would rebuild the real one and take any in-flight session's notes with it.
        self.env = patch.dict(
            os.environ,
            {
                "KIMI_CODE_HOME": str(home),
                "KIMI_AGENT_STATE_DIR": str(home / "agent-state"),
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def run_registration(self, payload):
        with patch.object(registration.urllib.request, "build_opener") as build:
            build.return_value.open.return_value = io.BytesIO(json.dumps(payload).encode())
            with (
                contextlib.redirect_stdout(io.StringIO()) as out,
                contextlib.redirect_stderr(io.StringIO()) as err,
            ):
                status = registration.main()
            request = build.return_value.open.call_args.args[0]
            return status, out.getvalue() + err.getvalue(), request, build.call_args.args

    def test_authenticated_registration_uses_fixed_workspace_and_no_proxy(self):
        status, output, request, handlers = self.run_registration(
            {"code": 0, "data": {"root": "/workspace", "id": "workspace-id"}}
        )
        self.assertEqual(status, 0)
        self.assertEqual(request.full_url, "http://127.0.0.1:5494/api/v1/workspaces")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), {"root": "/workspace"})
        self.assertEqual(request.get_header("Authorization"), "Bearer fixture-private-token")
        self.assertEqual(handlers[0].proxies, {})
        self.assertIsNone(
            handlers[1].redirect_request(request, None, 302, "", {}, "https://example.invalid")
        )
        self.assertNotIn("fixture-private-token", output)

    def test_error_envelopes_and_wrong_workspace_fail_without_response_disclosure(self):
        for payload in (
            {"code": 40101, "msg": "fixture-private-token"},
            {"code": 0, "data": {"root": "/home/agent", "id": "other"}},
            {"code": 0, "data": {}},
            [],
        ):
            with self.subTest(payload=payload):
                status, output, _, _ = self.run_registration(payload)
                self.assertEqual(status, 1)
                self.assertNotIn("fixture-private-token", output)

    def test_missing_credential_fails_without_request(self):
        Path(os.environ["KIMI_CODE_HOME"], "server.token").unlink()
        with patch.object(registration.urllib.request, "build_opener") as build:
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(registration.main(), 1)
            build.assert_not_called()


class ScratchTests(unittest.TestCase):
    """The agent's working memory is container scratch, staged empty on every launch."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "agent-state"

    def test_stages_the_layout_the_operating_contract_names(self):
        prepared = registration.prepare_agent_state(self.directory)
        self.assertEqual(prepared, str(self.directory))
        self.assertIn("## Objective", (self.directory / "STATE.md").read_text())
        for name in registration.LEDGER_FILES:
            self.assertTrue((self.directory / name).is_file(), name)
        self.assertTrue((self.directory / "logs").is_dir())
        self.assertEqual(os.stat(self.directory).st_mode & 0o777, 0o700)

    def test_a_second_launch_drops_what_the_first_left(self):
        registration.prepare_agent_state(self.directory)
        (self.directory / "STATE.md").write_text("last session's notion of progress\n")
        (self.directory / "stale-run.log").write_text("evidence nobody asked for\n")
        registration.prepare_agent_state(self.directory)
        self.assertIn("## Objective", (self.directory / "STATE.md").read_text())
        self.assertFalse((self.directory / "stale-run.log").exists())

    def test_replaces_a_link_rather_than_following_it(self):
        outside = self.directory.parent / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("not scratch\n")
        self.directory.symlink_to(outside, target_is_directory=True)
        registration.prepare_agent_state(self.directory)
        self.assertTrue(self.directory.is_dir())
        # The point of unlinking the link instead of descending through it: whatever is on the
        # other side is not scratch and is not this function's to remove.
        self.assertTrue((outside / "keep.txt").exists())
        self.assertTrue((self.directory / "STATE.md").is_file())

    def test_the_container_path_is_the_one_the_contract_tells_agents_to_use(self):
        # The prose and the code have exactly one chance to agree, which is here. Every expected
        # string is built from the constant the seeder actually uses, so the assertion compares
        # the documents against the code rather than against a second copy of the same literal.
        scratch = str(registration.AGENT_STATE_DIR)
        contract = (ROOT / "runtime" / "AGENTS.md").read_text()
        self.assertIn(f"{scratch}/STATE.md", contract)
        self.assertIn(f"{scratch}/{registration.LOGS_DIR}", contract)
        for name in registration.LEDGER_FILES:
            self.assertIn(f"{scratch}/{name}", contract)
        self.assertNotIn(".agent-state", contract)
        for document in tracked_files(".md"):
            if document.name == "SKILL.md":
                self.assertNotIn(".agent-state", document.read_text(), str(document))


class RetentionTests(unittest.TestCase):
    """The opt-in bound on how much conversation history the agent volume keeps.

    The default is the interesting case: a volume nothing prunes grew to 2.5 GB and every launch
    reads it back, so this history now *can* be bounded -- and the price of doing it is a session
    disappearing from Kimi's own history list. That is the operator's decision, so these tests check
    the refusal as carefully as the deletion.
    """

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.now = time.time()
        (self.home / "server.token").write_text("fixture-private-token\n")
        (self.home / "config.toml").write_text("# settings\n")
        (self.home / "server" / "events").mkdir(parents=True)
        (self.home / "server" / "events" / "__global__.jsonl").write_text("global\n")

    def session(self, workspace: str, name: str, *, age_days: float, size: int = 4096) -> Path:
        directory = self.home / "sessions" / workspace / name
        directory.mkdir(parents=True)
        (directory / "agents").mkdir()
        (directory / "agents" / "main").mkdir()
        (directory / "agents" / "main" / "wire.jsonl").write_bytes(b"x" * size)
        self.backdate(directory, age_days)
        return directory

    def backdate(self, path: Path, age_days: float) -> None:
        stamp = self.now - age_days * 86400
        os.utime(path, (stamp, stamp))

    def event_log(self, name: str, *, age_days: float) -> Path:
        path = self.home / "server" / "events" / name
        path.write_text("events\n")
        self.backdate(path, age_days)
        return path

    def test_unset_or_zero_keeps_everything(self):
        for environment in ({}, {registration.RETENTION_ENV: "0"},
                            {registration.RETENTION_ENV: "   "}):
            with self.subTest(environment=environment):
                self.assertEqual(0, registration.retention_days(environment))
        old = self.session("wd_a", "session_old", age_days=400)
        counts = registration.prune_history(self.home, 0, now=self.now)
        self.assertEqual(0, counts["sessions"])
        self.assertTrue(old.is_dir(), "the default must not delete a single byte")

    def test_a_value_that_cannot_be_a_window_is_the_safe_answer_and_says_so(self):
        for raw in ("-4", "30d", "forever"):
            with self.subTest(value=raw), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(0, registration.retention_days(
                    {registration.RETENTION_ENV: raw}))
            self.assertIn("keeping all session history", out.getvalue())

    def test_the_window_prunes_only_what_is_older_than_it(self):
        recent = self.session("wd_a", "session_recent", age_days=1)
        old = self.session("wd_a", "session_old", age_days=90)
        recent_log = self.event_log("session_recent.jsonl", age_days=1)
        old_log = self.event_log("session_old.jsonl", age_days=90)
        counts = registration.prune_history(self.home, 30, now=self.now)
        self.assertEqual(1, counts["sessions"])
        self.assertEqual(1, counts["event_logs"])
        self.assertFalse(old.is_dir())
        self.assertFalse(old_log.exists())
        self.assertTrue(recent.is_dir())
        self.assertTrue(recent_log.exists())

    def test_the_newest_session_survives_every_workspace_even_when_all_of_it_is_old(self):
        # A month-old workspace whose operator might resume at any time is not a month of
        # deletable history: the newest session by mtime is what a resumed conversation reads, so
        # it survives even when every session in the workspace is past the window.
        newest = self.session("wd_a", "session_to_resume", age_days=100)
        older = self.session("wd_a", "session_superseded", age_days=200)
        other_workspace = self.session("wd_b", "session_alone", age_days=200)
        counts = registration.prune_history(self.home, 30, now=self.now)
        self.assertEqual(1, counts["sessions"])
        self.assertTrue(newest.is_dir())
        self.assertTrue(other_workspace.is_dir(), "the rule is per workspace, not global")
        self.assertFalse(older.is_dir())

    def test_nothing_outside_sessions_and_event_logs_is_reachable(self):
        for age in (400, 900):
            self.session("wd_a", f"session_{age}", age_days=age)
        self.event_log("__global__.jsonl", age_days=900)
        hidden = self.session("wd_a", ".session_hidden", age_days=900)
        index = self.home / "sessions" / ".index-cache"
        index.mkdir()
        (index / "whatever").write_text("x\n")
        self.backdate(index, 900)
        outside = self.home / "files"
        (outside / "keep").mkdir(parents=True)
        (outside / "keep" / "wire.jsonl").write_text("x\n")
        self.backdate(outside / "keep", 900)
        registration.prune_history(self.home, 30, now=self.now)
        for survivor in (self.home / "server.token", self.home / "config.toml",
                         self.home / "server" / "events" / "__global__.jsonl", index,
                         hidden, outside / "keep"):
            self.assertTrue(survivor.exists(), str(survivor))

    def test_a_link_in_place_of_a_session_directory_is_unlinked_not_walked(self):
        target = self.home / "somewhere-else"
        target.mkdir()
        self.session("wd_a", "session_real_keep", age_days=0)
        linked = self.home / "sessions" / "wd_a" / "session_link"
        os.symlink(target, linked)
        self.backdate(linked, 900)
        registration.prune_history(self.home, 30, now=self.now)
        self.assertFalse(linked.exists(), "the link should have been removed")
        self.assertTrue(target.is_dir(), "and nothing followed through it")

    def test_the_report_names_what_left_and_the_notice_names_the_knob(self):
        self.session("wd_a", "session_recent", age_days=1)
        self.session("wd_a", "session_old", age_days=90, size=20_000)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            registration.report_history(self.home, 30)
        printed = out.getvalue()
        self.assertIn("Pruned 1 session", printed)
        self.assertIn("older than 30 days", printed)
        self.assertIn(f"{registration.RETENTION_ENV}=0", printed)

        for index in range(registration.NOTICE_SESSIONS + 1):
            self.session("wd_b", f"session_{index:03d}", age_days=0)
        with contextlib.redirect_stdout(io.StringIO()) as notice:
            registration.report_history(self.home, 0)
        self.assertIn(f"{registration.NOTICE_SESSIONS + 2} sessions", notice.getvalue())
        self.assertIn(registration.RETENTION_ENV, notice.getvalue())

    def test_a_quiet_launch_is_silent(self):
        self.session("wd_a", "session_recent", age_days=0)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            registration.report_history(self.home, 30)
            registration.report_history(self.home, 0)
        self.assertEqual("", out.getvalue())

    def test_the_retention_value_reaches_the_agent_from_the_host_file(self):
        # A knob the container never receives is a knob that does nothing, and the two ends of it
        # live in different reviewed files: the default in compose.yaml, the documented switch in
        # .env.example, and the reader here.
        compose = (ROOT / "compose.yaml").read_text()
        self.assertIn('HARNESS_STATE_RETENTION_DAYS: "${HARNESS_STATE_RETENTION_DAYS:-0}"',
                      compose)
        # Between two other entries of the same block: the agent's own environment, where
        # KIMI_CODE_HOME (the path this prunes under) already lives, rather than a service that
        # would receive the variable and never read it.
        self.assertLess(compose.index("KIMI_CODE_HOME:"),
                        compose.index("HARNESS_STATE_RETENTION_DAYS:"))
        self.assertLess(compose.index("HARNESS_STATE_RETENTION_DAYS:"),
                        compose.index("GIT_CONFIG_COUNT:"))
        self.assertIn(f"{registration.RETENTION_ENV}=0", (ROOT / ".env.example").read_text())

    def test_housekeeping_never_decides_whether_the_workspace_registers(self):
        # An unreadable volume is a missing number in a table, not a failed launch: this is the
        # same rule the deferred measurement job is written under.
        self.session("wd_a", "session_1", age_days=1)
        with patch.object(registration, "prune_history",
                          side_effect=OSError("volume unavailable")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            registration.report_history(self.home, 30)
        self.assertIn("Could not inspect", out.getvalue())


if __name__ == "__main__":
    unittest.main()
