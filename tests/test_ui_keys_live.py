"""Keys pressed into a real terminal, answered by the real app.

The unit tests prove the dispatcher's rules. They cannot prove the wiring: that a byte read from
stdin reaches `keymap.lookup`, that the returned reach actually reaches the loop, and that the loop
then repaints. Only driving the live process does that, and this uses the same pty harness
idle-session guarantee, for the same reason -- the code path a unit test constructs is the code path
it assumes.

Each test asserts on *what the terminal now shows*, not on internal state, because "the banner row
appeared" is the operator's observation and `modes.on("drain")` is only our inference about it.
"""

import fcntl
import json
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from board import runtime  # noqa: E402  (the two exit statuses are asserted, not retyped)
from ui.app.overlay import MODES  # noqa: E402  (the drain banner's own words, not a copy of them)

ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b[()][0-9A-B]|\x1b[>=]|\x1b\][^\x07]*\x07")


def _drain(fd, timeout=1.5):
    out = bytearray()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        ready, _, _ = select.select([fd], [], [], max(0.0, end - time.monotonic()))
        if not ready:
            break
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    return bytes(out)


@unittest.skipUnless(hasattr(os, "forkpty"), "needs a pty")
class KeysReachTheApp(unittest.TestCase):
    COLS, ROWS = 160, 48

    #: What the child is started with. A method rather than a constant so a subclass can point the
    #: same harness at a different mode without reimplementing the pty.
    def argv(self):
        return ["--tier", "nerd"]

    def setUp(self):
        # Created by the parent, read by the child: the board under test writes its preferences here
        # rather than wherever this developer happens to keep theirs.
        self.settings_root = tempfile.mkdtemp(prefix="board-settings-")
        self.addCleanup(shutil.rmtree, self.settings_root, True)
        pid, fd = pty.fork()
        if pid == 0:
            os.environ["TERM"] = "xterm-256color"
            os.environ["PYTHONPATH"] = str(ROOT / "tools")
            # A board that writes its preferences where the developer keeps them is a test with a
            # side effect no assertion catches: turning on a font from a test run would change the
            # next real launch.
            os.environ["HARNESS_SETTINGS_ROOT"] = self.settings_root
            try:
                os.execvp(  # noqa: S606  (our own app, fixed argv, no shell)
                    sys.executable,
                    [sys.executable, "-m", "board", *self.argv()])
            except OSError:
                os._exit(127)
        self.pid, self.fd = pid, fd
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", self.ROWS, self.COLS, 0, 0))
        opening = _drain(self.fd, 3.0)
        self.plain = ANSI.sub("", opening.decode("utf-8", "replace"))
        self.assertIn("CAPACITY", self.plain, "the board did not paint on start")

    def wait_idle(self, seconds=1.0):
        """Drain until the child goes quiet, which is how "it has caught up" is observed."""
        out = bytearray()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            chunk = _drain(self.fd, 0.25)
            if chunk:
                out += chunk
        return ANSI.sub("", bytes(out).decode("utf-8", "replace"))

    def tearDown(self):
        # `os.kill(0, SIGKILL)` means "kill my process group", and the group is the test runner.
        # An earlier version of this teardown set self.pid = 0 on the already-reaped path and then
        # signalled it, which made the suite die with 137 and looked exactly like an out-of-memory
        # kill. Every pid used here is now checked to be a real child before anything is sent.
        pid = getattr(self, "pid", None)
        if pid:
            try:
                os.write(self.fd, b"qq")     # the confirm ladder: one press only asks
                time.sleep(0.2)
            except OSError:
                pass
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
            self.pid = None
        try:
            os.close(self.fd)
        except OSError:
            pass

    def press(self, key, wait=1.0):
        os.write(self.fd, key.encode() if isinstance(key, str) else key)
        return ANSI.sub("", _drain(self.fd, wait).decode("utf-8", "replace"))

    #: The widest rung of the drain banner, read from the table that draws it. Spelled as a literal
    #: here, these three tests failed the day the wording changed for honesty's sake -- and passed
    #: nothing but their own text. `TheBannerSaysWhatItMeans` owns the wording; these own the
    #: wiring.
    DRAIN = MODES["drain"].label[0]

    def test_x_brings_up_the_drain_banner(self):
        # not already showing
        self.assertNotIn(self.DRAIN, self.plain)
        after = self.press("x")
        self.assertIn(self.DRAIN, after, "pressing x did not put the mode banner on the screen")

    def test_x_again_takes_it_away(self):
        """The trap the unit tests found: a mode whose only exit is suppressed by itself."""
        self.press("x")
        after = self.press("x")
        self.assertNotIn(self.DRAIN, after,
                         "drain mode could not be left with the key that entered it")

    def test_a_refused_key_still_produces_a_frame(self):
        """M20's acknowledgement: input is ignored, but never silently."""
        self.press("x")                       # enter read-only drain
        seen = self.press("a")                # alarms is suppressed...
        self.assertNotIn("ALARMS", seen, "a suppressed action still opened its view")
        self.assertGreater(len(seen), 0, "the refusal drew nothing at all -- silent rejection")

    def test_escape_does_not_quit_while_a_view_is_open(self):
        self.press("r")                       # ask for the requests overlay
        escape = self.press("\x1b", wait=1.0)
        self.assertGreater(len(escape), 0,
                           "Escape produced no frame at all -- it likely ended the app")
        # The decisive check: a later key still reaches a live process and repaints.
        later = self.press("x")
        self.assertIn(self.DRAIN, later,
                      "Escape quit the app instead of closing the overlay")

    def running(self):
        """Whether the board is still alive, without blocking on it."""
        done, _status = os.waitpid(self.pid, os.WNOHANG)
        return done == 0

    def wait_exit(self, seconds=3.0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if not self.running():
                self.pid = 0                  # reaped here; tearDown must not signal a stranger
                return True
            time.sleep(0.1)
        return False

    def test_q_asks_and_the_second_q_stops(self):
        """The ladder, on a real terminal, because the unit tests cannot see the banner row.

        One press must leave the process alive: that is the whole content of the change, and the
        previous behaviour -- a byte set consulted ahead of the keymap, so ``q``, ``Q``, Escape,
        Ctrl-C and Ctrl-D all quit -- had no second press to get wrong.
        """
        armed = self.press("q")
        self.assertIn("press q again to stop the harness", armed,
                      "the first q did not ask")
        self.assertTrue(self.running(), "a single q stopped the harness")
        os.write(self.fd, b"q")
        self.assertTrue(self.wait_exit(), "the second q did not end the board")

    def test_another_key_cancels_the_question(self):
        """An unrelated keypress answers "no", and nothing stays armed underneath it.

        The decisive frame is the one after the cancel: `r` opens a view, so a later `q` has to
        leave the view rather than finish a confirmation the operator already declined. Asserting
        the banner is *gone* is what proves the arm did not survive -- asserting only that the
        process is alive would pass with the arm intact and the view merely on top of it.
        """
        self.press("q")
        opened = self.press("r")
        self.assertNotIn("press q again", opened, "the banner outlived the key that cancelled it")
        after = self.press("q")
        self.assertNotIn("press q again", after,
                         "q finished a confirmation the operator had already declined")
        self.assertTrue(self.running())

    def test_escape_and_ctrl_d_do_not_stop_the_board(self):
        """Two keys that used to be quit verbs, on the path where a mistake costs the session."""
        for key, name in ((b"\x1b", "Escape"), (b"\x04", "Ctrl-D")):
            with self.subTest(key=name):
                self.press("q")               # arm first: an unarmed Escape is a weaker assertion
                self.press(key)
                self.assertTrue(self.running(), f"{name} still ended the board")

    def test_the_second_q_exits_with_the_status_the_launcher_stops_on(self):
        """A confirmed quit ends the process with 0, because 0 is what tells ``start.sh`` to stop.

        The number is an interface between a Python process and a shell script, and no unit test can
        see it: those call `main()` and read a returned int, while the launcher reads the exit
        status of a child that had a real terminal and a `compose exec` between the two.
        """
        self.assertIn("press q again", self.press("q", wait=0.5),
                      "the first press did not ask")
        os.write(self.fd, b"q")
        deadline = time.monotonic() + 10.0
        status = None
        while time.monotonic() < deadline:
            pid, waited = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                status = waited
                break
            time.sleep(0.05)
        # Reaped here, so tearDown neither signals an unrelated process nor waits on one that is
        # gone.
        self.pid = None
        self.assertIsNotNone(status, "a confirmed quit never ended the process")
        self.assertTrue(os.WIFEXITED(status), f"the board ended on a signal: {status}")
        self.assertEqual(os.waitstatus_to_exitcode(status), runtime.STOPPED)


FIXTURES = Path(__file__).parent / "fixtures"
COUNTER = "context:nrp/Qwen3.8 Flash Next"
FIRST = "76,288 / 332,500"


@unittest.skipUnless(hasattr(os, "forkpty"), "needs a pty")
class PanelsReachTheRealProcess(KeysReachTheApp):
    """The overlay stack, the renderer and the loop, on a terminal a person would use.

    The unit tests can prove a panel draws; only a live process proves the key that opens it reaches
    the dispatcher, the frame asks for the open view, and closing it leaves the board exactly as it
    was. That last part is the one that bites: a panel that paints over cells the diff then forgets
    would look fine until the next repaint.
    """

    def argv(self):
        return ["--tier", "plain"]

    def test_a_key_opens_a_panel_and_escape_closes_it_cleanly(self):
        opened = self.press(",")
        self.assertIn("nerd fonts", opened, "the settings key opened nothing")
        self.assertTrue(self.running())
        closed = self.press("\x1b")
        self.assertIn("CAPACITY", closed, "closing the panel did not restore the board")
        # A repaint after the close must agree with a board that never opened a panel at all. The
        # cheapest honest check: the legend is intact and the panel's own words are gone.
        self.assertNotIn("nerd fonts", closed)

    def test_a_digit_changes_the_preference_it_names(self):
        opened = self.press(",")
        self.assertIn("nerd fonts   plain", opened,
                      "the panel did not open showing the saved preference")
        after = self.press("1")
        # Asserted on the repaint rather than on a whole line: a diff emits the cells that changed,
        # and the only thing that changed is the word. Requiring the full row here would be a test
        # that fails when the encoder is working correctly.
        self.assertIn("nerd", after, "the toggle did not reach the panel that shows it")
        self.assertNotIn("plain", after, "the panel still reads the old preference")

    def test_an_unbound_key_is_not_silently_swallowed_while_a_panel_is_open(self):
        """A panel answers digits and Escape; anything else has to leave the screen answering."""
        self.press(",")
        seen = self.press("v")
        self.assertTrue(self.running(), "an unknown key inside a panel ended the process")
        self.assertNotIn("setting", seen.lower())


class TheLiveBoardReactsToTheReport(KeysReachTheApp):
    """The process repaints because a fact changed, which no other test in here can show.

    Every other frame test hands a painter a value and asks what it drew. This one starts the
    program against a file, rewrites the file behind it, and reads the terminal. It is therefore the
    only test that would notice a poll loop that never starts, a source pointed at the wrong path, a
    fold that reports `none` when something did move, or a repaint that happens but writes bytes
    nobody can see.

    Assertions are on the two figures that must trade places, never on a substring that appears in
    both frames: checking only that the new number arrived would pass against a program that
    repainted the old one.
    """

    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.report = Path(storage.name) / "report.json"
        self.requests = Path(storage.name) / "board-requests.jsonl"
        # A snapshot that answered nothing is still an answer: absent this file the host source
        # fails, and every inherited frame would carry an extra "the collector has not run" alarm
        # that has nothing to do with what those tests are about.
        self.snapshot = Path(storage.name) / "harness-snapshot.json"
        # One service named, because `--snapshot-host` is otherwise a flag this file passes and
        # never checks: the earlier bug in this family was a CLI argument that quietly reached
        # nothing, and a service the fixture invents is the only way to see the host file actually
        # arrive.
        self.snapshot.write_text(json.dumps({
            "services": [{"name": "fixture-container", "state": "running", "health": "healthy"}],
            "session": {"instance_id": "cafe1234", "agent_lane": "long",
                        "url": "http://127.0.0.1:5494", "platform": "TestOS/x1"},
            "service_check": {}}), encoding="utf-8")
        shutil.copy(FIXTURES / "proxy_report_captured.json", self.report)
        super().setUp()

    def argv(self):
        # Both host paths are redirected, because a live board has both. Left at their defaults the
        # child would append to the launcher's real request file -- a test run asking somebody's
        # host to stop their session -- and read whatever snapshot that launcher happens to be
        # delivering, which would make this frame depend on the state of a running stack rather than
        # on a fixture.
        return ["--tier", "nerd", "--live", str(self.report),
                "--requests", str(self.requests), "--snapshot-host", str(self.snapshot)]

    def revise(self, **counters):
        doc = json.loads(self.report.read_text(encoding="utf-8"))
        doc["counters"][COUNTER].update(counters)
        self.report.write_text(json.dumps(doc), encoding="utf-8")

    def test_the_host_snapshot_path_the_launcher_names_is_the_one_that_is_read(self):
        """`--snapshot-host` and `--requests` have to reach their consumers, not just parse.

        Both exist for this test class and for `start.sh`, and nothing else reads them. A flag that
        is accepted and ignored is worse than no flag: the launcher would look configured while the
        board polled a path nobody writes.
        """
        seen = self.wait_idle(2.5)
        self.assertIn("fixture-container", seen,
                      "--snapshot-host was parsed and then ignored")
        self.assertIn("TestOS/x1", seen, "the session block did not reach the header")

    def test_the_drain_key_asks_the_host_and_the_cancel_key_withdraws_it(self):
        """What the drain banner is entitled to say, proved on the wire rather than on screen.

        The row reads "asked", and the only thing that makes that sentence true is a line in the
        file the collector drains. Pressing the key twice has to produce a withdrawal rather than a
        second drain, or the host is told to stop by the one keystroke whose job was to un-tell it.
        """
        self.press("x")
        self.wait_idle(1.0)
        entries = [json.loads(line) for line in
                   self.requests.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual([row["action"] for row in entries], ["drain"],
                         "the banner promised a request that was never written")
        self.assertTrue(all(row["id"] for row in entries),
                        "an answer cannot be matched back to a request with no id")
        self.press("x")
        self.wait_idle(1.0)
        entries = [json.loads(line) for line in
                   self.requests.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual([row["action"] for row in entries], ["drain", "cancel_drain"])

    def test_a_changed_reservation_reaches_the_screen(self):
        self.assertIn(FIRST, self.plain, "the first poll never reached the frame")
        self.revise(reserved_context=111_111)
        changed = self.wait_idle(3.0)
        # A correct repaint emits only the cells that moved, so it is not a readable frame and must
        # not be asserted on as one -- the assertion that matters here is that *some* bytes went out
        # without the operator touching a key. Then Ctrl-L forces the whole grid back so the new
        # figure can be read in one piece.
        self.assertTrue(changed.strip(), "the file changed and the screen did not")
        full = self.press("\x0c", wait=1.5)
        self.assertIn("111,111 / 332,500", full)
        self.assertNotIn("76,288", full, "the old figure survived into the new frame")

    def test_an_unchanged_file_costs_no_frames(self):
        """The poll wakes the process; only a change may wake the screen.

        Two and a half seconds is more than twice the source's published interval, so a board that
        repainted on every poll would emit several frames here and this assertion would fail. A
        board that polls and correctly concludes nothing moved emits about nothing.
        """
        self.assertIn(FIRST, self.plain)
        quiet = self.wait_idle(2.5)
        self.assertLess(len(quiet), 256,
                        f"the idle board wrote {len(quiet)} bytes; it should write none")

    def test_a_report_that_vanishes_is_said_on_the_cards_and_keeps_the_last_numbers(self):
        """The board's own blindness has to reach the screen, not just the model.

        A derived condition nobody renders is a private diary entry, and this is the failure the
        cards exist for: the file the board reads disappears, which is the one state where an
        idle-looking dashboard is actively lying about an idle stack.

        It no longer arrives as an alarm. The cards that read the vanished source mark themselves,
        the ALARMS card states the gap under its own heading, and the count on that card stays what
        it was, because nothing about the operator's workload changed.
        """
        self.assertIn(FIRST, self.plain)
        self.report.unlink()
        self.wait_idle(2.0)
        full = self.press("\x0c", wait=1.5)
        self.assertNotIn("0 / 0", full, "a missing file was rendered as an empty pool")
        # Each card names its own loss rather than one shared sentence being painted four times: at
        # this width the mark is the two-word form, and the words that explain it appear once.
        self.assertIn("CAPACITY  ·  no data", full, "the card went stale quietly")
        self.assertIn("LANES  ·  no data", full, "only one card noticed the source was gone")
        self.assertIn("data sources: no live figures", full,
                      "nothing on the board said which input the marks are about")
        self.assertNotIn("no report yet", full, "the internal error string reached the card")
        # The alarms title carries no count at all: what follows the name is the tab's cap, and no
        # digit there means no lost input was counted as the operator's own trouble. It has to be a
        # "no numeral" assertion rather than a "none" one -- the card stopped wording its zero when
        # the calm mark became the only place emptiness is said.
        self.assertNotRegex(full, r"ALARMS[^\S\n]*\d",
                            "a lost input was counted as the operator's problem")


class WhenTheBoardHasNoTerminal(unittest.TestCase):
    """The other half of the launcher's branch: a board that cannot paint must never return 0.

    ``start.sh`` keeps the stack running on any non-zero status, so the risk on this path is the
    inverse of the one above -- a launch whose exec handshake lost the TTY would otherwise take the
    harness down while the operator was still working in it. No pty is involved, so this runs even
    where the tests above are skipped.
    """

    def spawn(self, *args):
        env = dict(os.environ, PYTHONPATH=str(ROOT / "tools"), TERM="xterm-256color")
        return subprocess.run([sys.executable, "-m", "board", *args], cwd=str(ROOT), env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=90)

    def test_a_pipe_exits_with_the_status_that_means_could_not_run(self):
        result = self.spawn()
        self.assertEqual(result.returncode, runtime.COULD_NOT_RUN,
                         f"stdout was a pipe; the board said: {result.stderr[:200]}")
        self.assertIn("not a terminal", result.stderr,
                      "the refusal has to name what the launcher cannot see")

    def test_the_refusal_names_the_way_to_draw_without_a_screen(self):
        # An operator running this over `ssh host -T` gets one line, and it is the only help they
        # get.
        self.assertIn("--snapshot", self.spawn().stderr)


if __name__ == "__main__":
    unittest.main()
