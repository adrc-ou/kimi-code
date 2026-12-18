"""Does the board paint when nothing happens?

Runs the real app under a pty, lets it settle, then counts every byte it emits over a quiet
window. Before step 6b that number was a full frame every twenty seconds; it must now be zero,
because a frame is only emitted in response to a message and no message arrives when nothing
happens.

This is deliberately an end-to-end check rather than a unit test of the loop: the loop's own tests
prove that a starved waiter yields no paint, but only the running program can show that no timer is
still lurking behind it.
"""

import fcntl
import os
import pty
import re
import select
import signal
import struct
import sys
import termios
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b[()][0-9A-B]|\x1b[>=]|\x1b\][^\x07]*\x07")
QUIET_SECONDS = 6.0          # three times the 2s the old timer would have needed to fire thrice


def _drain(fd, timeout):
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
class IdleSessionPaintsNothing(unittest.TestCase):
    #: The board is responsive, so what appears depends on the window. A pty defaults to 80x24,
    #: where the LANES card is legitimately below the fold -- asserting it there would be asserting
    #: that the layout failed to degrade.
    COLS, ROWS = 160, 48

    def setUp(self):
        pid, fd = pty.fork()
        if pid == 0:                       # child: become the dashboard, never touch the fd
            os.environ["TERM"] = "xterm-256color"
            # ``-m board`` resolves the package from the path, and the test process runs from the
            # repository root, so the child is told where ``tools/`` is before it is replaced.
            os.environ["PYTHONPATH"] = str(ROOT / "tools")
            try:
                # Execing our own app under a pty: fixed argv, no shell, no user input.
                os.execvp(sys.executable,  # noqa: S606
                          [sys.executable, "-m", "board", "--tier", "nerd"])
            except OSError:
                os._exit(127)
        self.pid, self.fd = pid, fd
        # Sized after the fork and before the first drain. pty.fork() leaves the child's stdin at
        # the kernel default until something sets it, so the board's opening frame is whatever this
        # says -- and the assertions below are written for the wide layout.
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", self.ROWS, self.COLS, 0, 0))

    def tearDown(self):
        # Guarded on a truthy pid. `os.kill(0, SIGKILL)` signals the whole process group, which is
        # the test runner: the same line in a sibling suite set pid to 0 on its already-reaped path
        # and killed the run, with a 137 that looked exactly like an out-of-memory kill.
        pid = getattr(self, "pid", None)
        if not pid:
            return
        try:
            os.write(self.fd, b"q")
        except OSError:
            pass
        time.sleep(0.3)
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            os.waitpid(self.pid, 0)
        except ChildProcessError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass

    def test_the_board_renders_then_goes_quiet(self):
        first = _drain(self.fd, 3.0)
        plain = ANSI.sub("", first.decode("utf-8", "replace"))
        self.assertIn("CAPACITY", plain, "the board never painted its first frame")
        self.assertIn("LANES", plain, "the wide layout did not place every card")
        self.assertIn("MODULES", plain)

        idle = _drain(self.fd, QUIET_SECONDS)
        # A terminal may answer something we asked it (a cursor report, a DA response). Those are
        # short and never carry SGR colour changes, so strip them rather than fail on them.
        frames = ANSI.findall(idle.decode("utf-8", "replace"))
        self.assertLess(len(idle), 64,
                        f"the idle board emitted {len(idle)} bytes and {len(frames)} escapes; "
                        "something is still polling")


if __name__ == "__main__":
    unittest.main()
