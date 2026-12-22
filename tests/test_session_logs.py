"""Which wire logs the launcher and ``./prompts.sh --live`` are allowed to read out of the agent.

The property that matters is cost order rather than answer shape: the old launcher grepped every
session log on a multi-gigabyte volume to decide whether to copy it, and copied the whole directory
when it decided yes. So these tests check *what got opened*, not only what got printed -- a
selector that returns the right paths after reading every file on the volume has fixed nothing.
"""

import contextlib
import io
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _directory in (ROOT, ROOT / "tools"):
    if str(_directory) not in sys.path:
        sys.path.insert(0, str(_directory))

import session_logs  # noqa: E402


class Fixture(unittest.TestCase):
    """One fake Kimi home, with the layout Kimi writes and ages that say who wrote them."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "kimi"
        self.now = time.time()

    def log(self, relative: str, *, age_days: float = 0.0, body: str = "") -> Path:
        path = self.home / "sessions" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body or '{"type":"llm.message"}\n', encoding="utf-8")
        stamp = self.now - age_days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def marker(self, *, age_days: float) -> Path:
        path = Path(self._tmp.name) / "marker"
        path.write_text("", encoding="utf-8")
        stamp = self.now - age_days * 86400
        os.utime(path, (stamp, stamp))
        return path


class SelectionTests(Fixture):
    def test_paths_print_relative_to_the_home_so_the_unpack_lands_where_the_glob_reads(self):
        self.log("wd_a/session_1/agents/main/wire.jsonl")
        found = session_logs.select(self.home)
        self.assertEqual([Path("sessions/wd_a/session_1/agents/main/wire.jsonl")],
                         [path.relative_to(self.home) for path in found])

    def test_newest_first_and_capped(self):
        for index, age in enumerate((9.0, 1.0, 5.0)):
            self.log(f"wd_a/session_{index}/agents/main/wire.jsonl", age_days=age)
        newest = session_logs.select(self.home)
        self.assertEqual([path.parts[-4] for path in newest],
                         ["session_1", "session_2", "session_0"])
        self.assertEqual([path.parts[-4] for path in session_logs.select(self.home, limit=2)],
                         ["session_1", "session_2"])

    def test_a_nested_layout_is_still_found_because_the_depth_is_kimis(self):
        self.log("wd_a/session_1/agents/main/sub/shadow/wire.jsonl")
        self.assertEqual(1, len(session_logs.select(self.home)))

    def test_no_sessions_directory_is_an_empty_answer_not_a_failure(self):
        self.home.mkdir()
        self.assertEqual([], session_logs.select(self.home))
        self.assertEqual(0, session_logs.main(["--home", str(self.home)]))

    def test_a_marker_bounds_the_answer_to_this_launch(self):
        old = self.log("wd_a/session_old/agents/main/wire.jsonl", age_days=3.0,
                       body='{"type":"profile.bind"}\n')
        fresh = self.log("wd_a/session_new/agents/main/wire.jsonl", age_days=0.0,
                         body='{"type":"profile.bind"}\n')
        found = session_logs.select(self.home, newer_than=self.marker(age_days=1.0))
        self.assertEqual([fresh], found)
        self.assertNotIn(old, found)

    def test_a_marker_that_does_not_exist_yields_nothing_rather_than_everything(self):
        # Falling back to the unbounded answer here is the exact regression this file exists to
        # prevent: "no baseline yet" must mean ask again, never "read the whole volume".
        self.log("wd_a/session_1/agents/main/wire.jsonl")
        missing = Path(self._tmp.name) / "no-such-marker"
        self.assertEqual([], session_logs.select(self.home, newer_than=missing))

    def test_the_record_test_reads_only_what_the_marker_already_narrowed(self):
        # The order is the point. Three weeks of history, one session from this launch: the
        # content test must touch the survivor alone, or selecting costs the same whole-tree read
        # that the old `grep -lq` over every session cost.
        opened = []
        real_read_text = Path.read_text

        def counting_read(self_path, *args, **kwargs):
            opened.append(self_path.parts[-4])
            return real_read_text(self_path, *args, **kwargs)

        for index in range(4):
            self.log(f"wd_a/session_old_{index}/agents/main/wire.jsonl", age_days=20.0,
                     body='{"type":"profile.bind"}\n')
        fresh = self.log("wd_a/session_new/agents/main/wire.jsonl", age_days=0.0,
                         body='{"type":"profile.bind"}\n')
        self.log("wd_a/session_other/agents/main/wire.jsonl", age_days=0.0,
                 body='{"type":"llm.message"}\n')
        Path.read_text = counting_read
        try:
            found = session_logs.select(self.home, newer_than=self.marker(age_days=1.0),
                                        require='"profile.bind"')
        finally:
            Path.read_text = real_read_text
        self.assertEqual([fresh], found)
        self.assertEqual(["session_new", "session_other"], sorted(opened),
                         "the four weeks of history were never opened")

    def test_a_log_that_vanishes_between_the_walk_and_the_read_is_just_a_shorter_answer(self):
        # Kimi appends and prunes while this runs; a diagnostic that raises has no business being
        # the reason a launch reports a failure it cannot act on.
        doomed = self.log("wd_a/session_gone/agents/main/wire.jsonl",
                          body='{"type":"profile.bind"}\n')
        self.log("wd_a/session_kept/agents/main/wire.jsonl", body='{"type":"profile.bind"}\n')
        real_holds = session_logs._holds

        def racing(path, marker):
            if path.parts[-4] == "session_gone":
                path.unlink()
            return real_holds(path, marker)

        session_logs._holds = racing
        try:
            found = session_logs.select(self.home, require='"profile.bind"')
        finally:
            session_logs._holds = real_holds
        self.assertEqual(["session_kept"], [path.parts[-4] for path in found])


class CommandLineTests(Fixture):
    def test_the_cli_prints_one_relative_path_per_line(self):
        self.log("wd_a/session_1/agents/main/wire.jsonl", body='{"type":"profile.bind"}\n')
        self.log("wd_a/session_2/agents/main/wire.jsonl", body='{"type":"llm.message"}\n')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = session_logs.main(["--home", str(self.home), "--require", '"profile.bind"'])
        self.assertEqual(0, code)
        self.assertEqual(["sessions/wd_a/session_1/agents/main/wire.jsonl"],
                         out.getvalue().split())

    def test_an_unreadable_home_is_the_one_refusal(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(1, session_logs.main(["--home", str(self.home / "absent")]))

    def test_a_link_wearing_the_name_is_not_a_log(self):
        # The answer is a list of names the caller tars, so a link is not merely a different kind
        # of file: it is the launcher copying something other than the log it meant to measure.
        outside = Path(self._tmp.name) / "elsewhere.jsonl"
        outside.write_text('{"type":"profile.bind"}\n', encoding="utf-8")
        directory = self.home / "sessions" / "wd_a" / "session_1" / "agents" / "main"
        directory.mkdir(parents=True)
        os.symlink(outside, directory / "wire.jsonl")
        os.symlink(self.home / "sessions", directory / "loop")
        self.assertEqual([], session_logs.select(self.home))


if __name__ == "__main__":
    unittest.main()
