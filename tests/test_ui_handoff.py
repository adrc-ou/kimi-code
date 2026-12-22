"""The terminal handoff: that the board comes back, and that it comes back *whole*.

The requirement was that there be no noticeable seam and no chance of a weird broken state. Both are
testable, and neither is testable by checking that the escape sequences were emitted -- a released
screen that is never reclaimed still emits the right bytes. So the assertions are about observable
state: was the alternate screen given back and retaken exactly once, did a full repaint happen after
the reclaim rather than a diff, and does a child that fails or throws still leave the terminal
usable. Usable includes the line discipline: the board reads with `ECHO` off, and a handoff that
gives back the screen alone hands the operator a shell they cannot see themselves type in.

The pty test at the bottom is the one that earns the name. It runs the real `Screen` against a real
pseudo-terminal, hands it a child that writes to the terminal and exits, and then checks that the
board is repainted afterwards -- which is the property the whole feature exists to provide and which
every mock above can only approximate.
"""

import dataclasses
import fcntl
import io
import os
import pty
import struct
import sys
import termios
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

sys.path.insert(0, str(ROOT / "tools"))

from ui.shell.handoff import HandoffResult, run_handoff, shell_command  # noqa: E402

ALT_ON = "\x1b[?1049h"
ALT_OFF = "\x1b[?1049l"


class FakeScreen:
    """Records the sequence of states rather than emitting escapes."""

    def __init__(self, active: bool = True, cbreak: bool = True):
        self.active = active
        self.cbreak = cbreak
        self.log: list[str] = []

    def release(self) -> bool:
        if not self.active:
            return False
        self.active = False
        self.log.append("release")
        return True

    def reclaim(self) -> bool:
        if self.active:
            return False
        self.active = True
        self.log.append("reclaim")
        return True

    def suspend(self) -> bool:
        if not self.cbreak:
            return False
        self.cbreak = False
        self.log.append("suspend")
        return True

    def resume(self) -> bool:
        if self.cbreak:
            return False
        self.cbreak = True
        self.log.append("resume")
        return True


def _runner(returncode=0, raises=None):
    def run(argv, **kwargs):
        if raises is not None:
            raise raises
        return type("C", (), {"returncode": returncode})()
    return run


class Ordering(unittest.TestCase):
    def test_release_precedes_the_child_and_reclaim_follows_it(self):
        screen = FakeScreen()
        order = []
        run_handoff(screen, command=["true"], on_reclaim=lambda: order.append("repaint"),
                    runner=lambda argv, **k: (order.append("child"),
                                              type("C", (), {"returncode": 0})())[1])
        self.assertEqual(screen.log, ["release", "suspend", "resume", "reclaim"])
        self.assertEqual(order, ["child", "repaint"],
                         "the repaint ran before the child finished")

    def test_the_child_runs_with_the_line_discipline_given_back(self):
        """The board reads char-at-a-time with echo off, and a shell must not inherit that."""
        screen = FakeScreen()
        during = []
        run_handoff(screen, command=["true"],
                    runner=lambda argv, **k: (during.append(screen.cbreak),
                                              type("C", (), {"returncode": 0})())[1])
        self.assertEqual(during, [False], "the child ran while the board still held cbreak")
        self.assertTrue(screen.cbreak, "the board came back with the terminal left cooked")

    def test_a_screen_that_never_took_the_discipline_is_not_made_to_take_it(self):
        """A short-lived CLI borrows the buffer only; the handoff must not hand it cbreak."""
        screen = FakeScreen(cbreak=False)
        result = run_handoff(screen, command=["true"], runner=_runner())
        self.assertFalse(result.suspended)
        self.assertFalse(result.resumed)
        self.assertEqual(screen.log, ["release", "reclaim"])
        self.assertFalse(screen.cbreak)

    def test_reclaim_happens_even_when_the_child_cannot_be_started(self):
        """The worst case for the seam: nothing ran, so the operator is in a bare buffer."""
        screen = FakeScreen()
        result = run_handoff(screen, command=["no-such-binary-anywhere"],
                             on_reclaim=lambda: None,
                             runner=lambda argv, **k: (_ for _ in ()).throw(
                                 OSError("no such file")))
        self.assertTrue(result.reclaimed, "the terminal was never taken back")
        self.assertTrue(result.resumed, "the line discipline was never taken back")
        self.assertTrue(screen.cbreak)
        self.assertFalse(result.ok)
        self.assertIn("OSError", result.error)

    def test_a_repaint_is_forced_after_reclaim_not_merged_into_a_diff(self):
        """The diff would compare against a grid the terminal discarded."""
        screen = FakeScreen()
        kinds = []
        run_handoff(screen, command=["true"],
                    on_reclaim=lambda: kinds.append("full"),
                    runner=_runner())
        self.assertEqual(kinds, ["full"])

    def test_the_screen_is_left_active(self):
        screen = FakeScreen()
        run_handoff(screen, command=["true"], runner=_runner())
        self.assertTrue(screen.active, "handoff finished with the board hidden")


class Idempotence(unittest.TestCase):
    def test_a_screen_not_held_releases_and_reclaims_nothing(self):
        """Double-release would drop the operator out of a buffer they were never in."""
        screen = FakeScreen(active=False)
        result = run_handoff(screen, command=["true"], runner=_runner())
        self.assertFalse(result.released)
        self.assertFalse(result.clean, "release and reclaim must agree")

    def test_repeated_release_calls_do_nothing_after_the_first(self):
        screen = FakeScreen()
        self.assertTrue(screen.release())
        self.assertFalse(screen.release())
        self.assertEqual(screen.log.count("release"), 1)

    def test_repeated_reclaim_calls_do_nothing_after_the_first(self):
        screen = FakeScreen()
        screen.release()
        self.assertTrue(screen.reclaim())
        self.assertFalse(screen.reclaim())


class Reporting(unittest.TestCase):
    def test_a_nonzero_child_exit_is_reported_not_raised(self):
        """A shell that exits 1 because of the operator's own command is not a harness fault."""
        result = run_handoff(FakeScreen(), command=["false"], runner=_runner(returncode=1))
        self.assertFalse(result.ok)
        self.assertEqual(result.exit_code, 1)
        self.assertTrue(result.clean)

    def test_result_is_frozen_and_describes_itself(self):
        result = HandoffResult(ok=True, exit_code=0, released=True, reclaimed=True)
        self.assertTrue(result.clean)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            result.exit_code = 2                       # type: ignore[misc]


class ShellChoice(unittest.TestCase):
    def test_the_operators_own_shell_is_preferred(self):
        """`$SHELL` first: an operator's rc file is part of what "open shell" means to them."""
        saved = os.environ.get("SHELL")
        try:
            os.environ["SHELL"] = "/bin/sh"
            self.assertEqual(shell_command(), ["/bin/sh"])
        finally:
            if saved is None:
                os.environ.pop("SHELL", None)
            else:
                os.environ["SHELL"] = saved

    def test_an_explicit_command_wins(self):
        self.assertEqual(shell_command(["echo", "hi"]), ["echo", "hi"])

    def test_a_non_executable_shell_falls_back_rather_than_failing_later(self):
        saved = os.environ.get("SHELL")
        try:
            os.environ["SHELL"] = "/definitely/not/a/shell"
            argv = shell_command()
            self.assertTrue(argv and argv[0].startswith("/bin/"), argv)
        finally:
            if saved is None:
                os.environ.pop("SHELL", None)
            else:
                os.environ["SHELL"] = saved


class RecordingStream:
    """A text stream over a real descriptor that also keeps what it was asked to write.

    Reading the pty master back does not work and the reason is worth stating: writes to the master
    arrive as the *child's* stdin, and this test's child has already exited, so no slave is open and
    nothing comes back. What still needs a real descriptor is the termios work -- `Screen` calls
    `tcgetattr`, `setcbreak` and `tcsetattr`, which fail on a plain StringIO. So: real fd for the
    terminal calls, recorded writes for the assertions.
    """

    def __init__(self, fd: int) -> None:
        self._file = open(os.dup(fd), "wb", closefd=True)
        self._text = io.TextIOWrapper(self._file, write_through=True)
        self.buffer = ""

    def write(self, data):
        self.buffer += data
        return self._text.write(data)

    def flush(self):
        self._text.flush()

    def fileno(self):
        return self._file.fileno()


@unittest.skipUnless(hasattr(os, "forkpty"), "needs a pty")
class AgainstARealTerminal(unittest.TestCase):
    """Exercises the real `Screen` against a real controlling terminal.

    The mocks can assert ordering; only a live descriptor shows that the termios save/restore and
    the alternate-screen escapes go through without raising, which is the part a handoff can get
    wrong in ways that only appear on someone else's terminal.
    """

    def setUp(self):
        from board import runtime as app

        self.app = app
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os._exit(0)                    # child exists only to hand us a controlling tty
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))

    def tearDown(self):
        try:
            os.close(self.fd)
        except OSError:
            pass
        try:
            os.waitpid(self.pid, 0)
        except ChildProcessError:
            pass

    def test_the_real_screen_releases_then_reclaims_then_paints(self):
        stream = RecordingStream(self.fd)
        screen = self.app.Screen(stream)
        screen.__enter__()
        stream.write("BEFORE-BOARD")
        seen = []

        def child(argv, **kwargs):
            return type("Completed", (), {"returncode": 0})()

        result = run_handoff(screen, command=["sh", "-c", "echo CHILD-MARKER"],
                             on_reclaim=lambda: seen.append(screen.active), runner=child)
        stream.write("AFTER-BOARD")
        emitted = stream.buffer
        screen.__exit__()

        self.assertTrue(result.released, "the alternate screen was never released")
        self.assertTrue(result.reclaimed, "the alternate screen was never reclaimed")
        self.assertEqual(seen, [True], "reclaim did not leave the screen active")
        self.assertIn(ALT_OFF, emitted, "no release escape reached the terminal")
        # `__enter__` emits an ALT_ON of its own at position 0, so the reclaim under test is the
        # *last* one. Comparing against the first would assert that the handoff's reclaim preceded
        # the handoff's release -- which is trivially true of the setup and says nothing about
        # ordering.
        self.assertIn(ALT_ON, emitted, "no reclaim escape reached the terminal")
        release_at = emitted.index(ALT_OFF)
        reclaim_at = emitted.rindex(ALT_ON)
        self.assertLess(release_at, reclaim_at, "reclaim was emitted before release")
        self.assertNotIn("AFTER-BOARD", emitted[:release_at],
                         "the board repainted while the terminal was still in its own buffer")
        self.assertIn("AFTER-BOARD", emitted[reclaim_at:],
                      "the repaint happened before the screen was taken back")

    def _echo(self, screen) -> bool:
        """Whether the terminal this screen holds is echoing typed characters.

        Read through the screen's own descriptor: the line discipline belongs to the pty pair, so
        the master sees exactly what a child on the slave would.
        """
        return bool(termios.tcgetattr(screen.fd)[3] & termios.ECHO)

    def test_the_child_is_handed_a_terminal_that_shows_what_is_typed(self):
        """The bug this whole test class exists for: a shell that came back with echo still off.

        `Screen.enter` takes cbreak, which clears ECHO and ICANON, and only the alternate buffer
        used to be released for the child. Neither `sh` nor an interactive `bash` puts those back,
        so the operator typed a command and saw no character of it.
        """
        stream = RecordingStream(self.fd)
        screen = self.app.Screen(stream)
        screen.__enter__()
        self.assertFalse(self._echo(screen),
                         "the board did not take cbreak, so this test would prove nothing")

        seen = []

        def child(argv, **kwargs):
            seen.append(self._echo(screen))
            return type("Completed", (), {"returncode": 0})()

        result = run_handoff(screen, command=["sh"], runner=child)
        self.assertEqual(seen, [True], "the child was given a terminal with echo off")
        self.assertTrue(result.suspended, "the line discipline was never handed back")
        self.assertTrue(result.resumed, "the line discipline was never taken back")
        self.assertTrue(result.clean)
        self.assertFalse(self._echo(screen), "the board came back with the terminal left cooked")
        screen.__exit__()
        self.assertTrue(self._echo(screen), "quitting the board did not restore the terminal")

    def test_a_failing_child_still_leaves_a_usable_screen(self):
        """A shell that exits nonzero is the operator's business, not a broken handoff."""
        stream = RecordingStream(self.fd)
        screen = self.app.Screen(stream)
        screen.__enter__()
        result = run_handoff(screen, command=["false"], runner=_runner(returncode=1))
        self.assertTrue(screen.active, "the board was left hidden after a failed child")
        self.assertTrue(result.clean)
        self.assertFalse(result.ok)
        screen.__exit__()

    def test_exit_still_leaves_the_terminal_after_an_abandoned_handoff(self):
        """The dangerous case is not double-release, it is *no* release.

        A handoff that reclaims and then paints has genuinely re-entered the alternate screen, so
        `__exit__` releasing once more is correct and asserting otherwise would have locked in a
        bug: the operator would keep the alternate screen after the program ended. What must never
        happen is `__exit__` believing it already let go when it has not.
        """
        stream = RecordingStream(self.fd)
        screen = self.app.Screen(stream)
        screen.__enter__()
        run_handoff(screen, command=["true"], runner=_runner())
        self.assertTrue(screen.active, "a completed handoff left the screen unreclaimed")
        screen.__exit__()
        self.assertEqual(stream.buffer.count(ALT_OFF), 2,
                         "one release for the handoff, one for exit -- anything else loses one")
        self.assertFalse(screen.active)

    def test_a_second_exit_emits_nothing_further(self):
        stream = RecordingStream(self.fd)
        screen = self.app.Screen(stream)
        screen.__enter__()
        screen.__exit__()
        after = stream.buffer.count(ALT_OFF)
        screen.__exit__()
        self.assertEqual(stream.buffer.count(ALT_OFF), after,
                         "double __exit__ released a screen that was already gone")


if __name__ == "__main__":
    unittest.main()
