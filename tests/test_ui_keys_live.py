"""Keys pressed into a real terminal, answered by the real app.

The unit tests prove the dispatcher's rules. They cannot prove the wiring: that a byte
read from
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
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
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
        pid, fd = pty.fork()
        if pid == 0:
            os.environ["TERM"] = "xterm-256color"
            try:
                os.execvp(  # noqa: S606  (our own app, fixed argv, no shell)
                    sys.executable,
                    [sys.executable, str(ROOT / "dashboard" / "app.py"), *self.argv()])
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
                os.write(self.fd, b"q")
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

    def test_x_brings_up_the_drain_banner(self):
        # not already showing
        self.assertNotIn("Stopping harness when all requests are finished", self.plain)
        after = self.press("x")
        self.assertIn("Stopping harness when all requests are finished", after,
                      "pressing x did not put the mode banner on the screen")

    def test_x_again_takes_it_away(self):
        """The trap the unit tests found: a mode whose only exit is suppressed by itself."""
        self.press("x")
        after = self.press("x")
        self.assertNotIn("Stopping harness when all requests are finished", after,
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
        self.assertIn("Stopping harness", later,
                      "Escape quit the app instead of closing the overlay")

    def test_q_quits(self):
        os.write(self.fd, b"q")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            done, _status = os.waitpid(self.pid, os.WNOHANG)
            if done:
                return                        # reaped; tearDown sees pid still set but harmless
            time.sleep(0.1)
        self.fail("q did not end the app")


FIXTURES = Path(__file__).parent / "fixtures"
COUNTER = "context:nrp/Qwen3.8 Flash Next"
FIRST = "76,288 / 332,500"


@unittest.skipUnless(hasattr(os, "forkpty"), "needs a pty")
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
        shutil.copy(FIXTURES / "proxy_report_captured.json", self.report)
        super().setUp()

    def argv(self):
        return ["--tier", "nerd", "--live", str(self.report)]

    def revise(self, **counters):
        doc = json.loads(self.report.read_text(encoding="utf-8"))
        doc["counters"][COUNTER].update(counters)
        self.report.write_text(json.dumps(doc), encoding="utf-8")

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

    def test_a_report_that_vanishes_alarms_and_keeps_the_last_numbers(self):
        """The alarm has to reach the screen, not just the model.

        A derived condition nobody renders is a private diary entry, and this is the failure the
        card exists for: the file the board reads disappears, which is the one state where an
        idle-looking dashboard is actively lying about an idle stack.
        """
        self.assertIn(FIRST, self.plain)
        self.report.unlink()
        self.wait_idle(2.0)
        full = self.press("\x0c", wait=1.5)
        self.assertNotIn("0 / 0", full, "a missing file was rendered as an empty pool")
        self.assertIn("no report yet", full, "the board went blind quietly")
        self.assertIn("ALARMS  1", full, "the alarm never reached the card")


if __name__ == "__main__":
    unittest.main()
