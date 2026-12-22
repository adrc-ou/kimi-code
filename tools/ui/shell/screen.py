"""The alternate screen as a resource somebody owns, borrows, and owes back.

A dashboard that runs for hours needs more than ``\\x1b[?1049h`` at the top of a program and the
matching off at the bottom. Three hazards are specific to owning a terminal for a long time, and all
three are handled here rather than hoped past:

**Someone else may already hold it.** The launcher borrows the alternate screen once for the whole
interactive sequence so that consecutive questions do not flicker between buffers, and a child that
hands the buffer back on exit undoes that. So holding is *declared*, by :data:`HELD` in the
environment, and a process running while the screen is held draws into it without ever writing the
two escapes. The claim file records that a borrow is outstanding, which is what makes the give-back
in a cleanup trap and the give-back in the happy path the same idempotent call rather than two
chances to write ``ALT_OFF`` into a buffer the process was never in.

**The borrow and the return can be different processes.** ``start.sh`` enters the screen before its
questions and leaves it after them, and the leave also runs from its ``EXIT`` trap -- so the process
that hands the window back never took it. :meth:`Screen.release` therefore reads the claim file when
this process has no history of its own, and :meth:`Screen.borrow`/``release`` change only the
buffer, never the line discipline, which is what lets a short-lived CLI call them at all.

**A message said while the screen is borrowed is invisible.** Leaving the alternate screen discards
everything painted on it, so a sentence printed by a step whose window is on loan scrolls away, or
is simply gone. :func:`note` spools to :data:`NOTES` while held and lets the launcher read it out
when the window is ordinary scrollback again. Anything that cannot be spooled is printed instead:
losing the notice is bad, losing it twice because the spool was unwritable is worse.

A program that reads keystrokes uses :meth:`Screen.enter`, which composes the borrow with cbreak --
deliberately not raw, because cbreak leaves ``ISIG`` set so Ctrl-C still arrives as ``SIGINT``,
unwinds normally, and restores the terminal on the way out. Once the board is the harness's
foreground process, that key is also how an operator stops a wedged interface, so the mode is chosen
by the cleanup contract rather than by convenience. Cbreak silences the kernel's echoing as well, so
a program that lends the terminal to a child has to give the discipline back with the buffer:
:meth:`Screen.suspend`/:meth:`Screen.resume` are that loan, and :func:`ui.shell.handoff.run_handoff`
is the only thing that takes it.

The claim and notes files are written with ``O_NOFOLLOW`` and mode ``0600`` directly rather than
through the launcher's private-file helper, because this module belongs to the drawing engine and
must not acquire a dependency on a launcher script to do its job.
"""

from __future__ import annotations

import os
import secrets
import sys
import termios
import tty
from types import TracebackType

from ui.shell import emit

#: Set by a launcher that has already borrowed the screen, read by every child that shares it.
HELD = "HARNESS_TUI_SCREEN"
#: The only value that means "the window is on loan from someone else".
HELD_VALUE = "held"
#: Recorded by :meth:`Screen.borrow` so a later give-back knows one is owed.
CLAIM = "screen-claim"
#: Sentences said while the window belongs to the modal, read out once it does not.
NOTES = "launch-notes.log"


def held(environ: dict[str, str] | None = None) -> bool:
    """Whether this process is drawing into a screen somebody else borrowed."""
    env = os.environ if environ is None else environ
    return env.get(HELD, "").strip() == HELD_VALUE


def runtime(environ: dict[str, str] | None = None) -> str:
    """The instance directory, or empty when this process was not launched by ``start.sh``."""
    env = os.environ if environ is None else environ
    return env.get("HARNESS_RUNTIME_DIR", "").strip()


def claim_path(directory: str) -> str:
    return os.path.join(directory, CLAIM)


def note_path(directory: str) -> str:
    return os.path.join(directory, NOTES)


def claimed(directory: str) -> bool:
    """Whether a borrow is recorded as outstanding."""
    return bool(directory) and os.path.exists(claim_path(directory))


def _write_private(path: str, text: str) -> bool:
    """Create a file already-private, refusing to follow a symlink planted at the name."""
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600),
                       "w", encoding="ascii") as handle:
            handle.write(text)
        return True
    except OSError:
        return False


def claim(directory: str, on: bool) -> bool:
    """Record or clear an outstanding borrow at ``directory``.

    Public because two processes need it: the one that borrows, and the launcher's cleanup trap,
    which may run in a process that never borrowed anything and has only this file to go on. Returns
    whether the record now matches ``on``; a directory that cannot be written answers false rather
    than raising, because the caller's next step is the same either way.
    """
    if not directory:
        return False
    try:
        if on:
            return _write_private(claim_path(directory), secrets.token_hex(16))
        os.unlink(claim_path(directory))
        return True
    except OSError:
        return False


def note(*lines: str, environ: dict[str, str] | None = None) -> None:
    """Say one sentence, wherever the window happens to be."""
    env = os.environ if environ is None else environ
    directory = env.get("HARNESS_RUNTIME_DIR", "").strip()
    if held(env) and directory:
        try:
            with open(note_path(directory), "a", encoding="utf-8") as spool:
                for line in lines:
                    spool.write(line + "\n")
            return
        except OSError:
            pass
    for line in lines:
        print(line)


class _Nothing:
    """A no-op context manager, so ``_serialised`` has one shape at its call sites."""

    def __enter__(self) -> bool:
        return True

    def __exit__(self, *_exc) -> bool:
        return False


NOTHING = _Nothing()


class Screen:
    """Ownership of the terminal for the lifetime of one program.

    ``serialize`` is an optional hook a launcher injects to keep its own spinner from drawing during
    a screen change; the engine has no spinner, so it passes none. Everything that touches the line
    discipline permanently lives in :meth:`enter`/:meth:`leave`, everything that touches only the
    buffer lives in :meth:`borrow`/:meth:`release`, and the discipline on loan to one child lives in
    :meth:`suspend`/:meth:`resume`, so a short-lived CLI can do the second without ever risking
    the first.
    """

    def __init__(self, stream=None, *, is_held: bool | None = None, directory: str | None = None,
                 serialize=None) -> None:
        self.stream = stream if stream is not None else sys.stdout
        self.fd = self.stream.fileno() if hasattr(self.stream, "fileno") else -1
        #: None means "ask the environment", which is what a process launched by ``start.sh`` needs:
        #: the answer is not this program's to guess. Named ``is_held`` at the boundary so it cannot
        #: shadow the module's own :func:`held`, which is what consults the environment.
        self.held = held() if is_held is None else is_held
        self.directory = runtime() if directory is None else directory
        self.serialize = serialize
        self.saved = None
        #: Whether the alternate buffer is currently this screen's to paint on.
        self.active = False
        #: Whether *this process* changed the line discipline. Distinct from ``active``, because the
        #: borrow and the release can belong to different processes and only one of them owns
        #: termios.
        self._cbreak = False

    @property
    def interactive(self) -> bool:
        """Whether a screen may be borrowed at all.

        Callers already have a non-interactive path and must take it: painting into a pipe leaves
        control codes in whatever captured the output, and blocking on input that can never arrive
        is a worse failure than the plain printout being replaced.
        """
        return self.fd >= 0 and os.isatty(self.fd)

    # -- context manager ------------------------------------------------------------------------

    def __enter__(self) -> Screen:
        self.enter()
        return self

    def __exit__(self, kind: type[BaseException] | None = None,
                 value: BaseException | None = None,
                 traceback: TracebackType | None = None) -> bool:
        """Hand the terminal back. Callable with no arguments, because a cleanup path that has to
        name the exception it is not holding is a cleanup path that gets skipped."""
        self.leave()
        return False

    # -- the buffer, without the line discipline -------------------------------------------------

    def borrow(self) -> bool:
        """Take the alternate buffer and blank it. Idempotent.

        Returns whether this process now owns the buffer. In held mode the answer is false: the
        window is already borrowed by someone else, and this process must never hand it back.
        """
        if self.active:
            return False
        with self._serialised():
            if self.held:
                # All that is owed is a blank window. A fresh process believes nothing is on screen
                # and paints a diff against that belief, so the clear is not decoration: without it
                # the previous frame shows straight through the gaps in the new one.
                self.write(emit.CLEAR + emit.HOME + emit.HIDE_CURSOR)
                return False
            self.write(emit.ALT_ON + emit.CLEAR + emit.HIDE_CURSOR)
        self.active = True
        self._claim(True)
        return True

    def release(self) -> bool:
        """Hand the buffer back, restoring colours and the cursor. Idempotent.

        Returns whether anything was released. A second call answers false, because only the first
        owns the escape sequence -- writing ``ALT_OFF`` twice would drop the operator out of a
        buffer they were never in.

        When this process never borrowed the buffer, the claim file decides instead: the launcher's
        give-back runs in a different process from its borrow, and getting that wrong in the
        pessimistic direction strands the operator in an alternate screen nobody owns.
        """
        if not self.active:
            if self.held or not claimed(self.directory):
                # Either nothing was ever borrowed, or an earlier give-back already returned it.
                # Writing ALT_OFF blindly is wrong for exactly one case worth naming: a launch that
                # never entered the alternate screen and is exiting through this same trap.
                return False
            with self._serialised():
                self.write(emit.RESET + emit.SHOW_CURSOR + emit.ALT_OFF)
            self._claim(False)
            return True
        with self._serialised():
            self.write(emit.RESET + emit.SHOW_CURSOR + emit.ALT_OFF)
        self.active = False
        self._claim(False)
        return True

    # -- the buffer and the line discipline -------------------------------------------------------

    def reclaim(self) -> bool:
        """The name :func:`ui.shell.handoff.run_handoff` calls :meth:`borrow`.

        Kept as its own spelling rather than renaming the handoff's protocol, because that module's
        contract is stated in the operator's terms -- release the terminal to a child, reclaim it
        when the child is done -- and a caller written against those two words reads better than one
        adapted to the engine's.
        """
        return self.borrow()

    def enter(self) -> None:
        """Take cbreak, then the alternate buffer.

        Raises :class:`OSError` when there is no terminal to take: a caller that cannot show a
        screen must take its non-interactive path rather than paint into a pipe.
        """
        if self._cbreak:
            return
        if not self.interactive:
            raise OSError("cannot take over a screen that is not a terminal")
        # Saved before anything is changed: from here on a failure still owes a restore, because a
        # half-entered screen is a borrowed one.
        self.saved = termios.tcgetattr(self.fd)
        # char-at-a-time, echo off, ISIG kept so Ctrl-C still raises and the finally runs.
        tty.setcbreak(self.fd)
        self._cbreak = True
        try:
            self.borrow()
        except BaseException:
            self._restore_modes()
            raise

    def leave(self) -> bool:
        """Hand the buffer back and restore the line discipline. Idempotent.

        Both the happy path and a cleanup trap call this, which is why neither half may assume it is
        the only caller.
        """
        try:
            return self.release()
        finally:
            self._restore_modes()

    def suspend(self) -> bool:
        """Give the line discipline back for the length of one child.

        The terminal a child inherits is the one this screen changed, and cbreak means ``ECHO`` and
        ``ICANON`` are off. Nothing downstream repairs that: measured against a pty, both ``sh`` and
        an interactive ``bash`` started into a terminal already in cbreak leave it there, so the
        operator types a command into the shell and sees no character of it. A handoff therefore
        gives back the discipline along with the buffer, and :meth:`resume` takes it again when the
        child is done.

        :attr:`saved` survives this call, unlike in :meth:`leave`: the snapshot ``enter`` took is
        what the board owes the operator at exit, whatever the child leaves behind.
        """
        if not self._cbreak or self.saved is None:
            return False
        if not self._apply_modes(self.saved):
            return False
        self._cbreak = False
        return True

    def resume(self) -> bool:
        """Take cbreak back once the child is done with the terminal.

        Re-applied over whatever the child left, rather than restored from the snapshot: the board
        needs char-at-a-time echo-off input, not a particular set of the other flags. The snapshot
        is what :meth:`leave` hands back at exit, so a child that mangled the terminal is repaired
        there rather than preserved by it.
        """
        if self._cbreak or not self.interactive:
            return False
        try:
            tty.setcbreak(self.fd)
        except (OSError, termios.error):
            return False
        self._cbreak = True
        return True

    def _restore_modes(self) -> None:
        if not self._cbreak:
            return
        self._cbreak = False
        saved, self.saved = self.saved, None
        if saved is None:
            return
        self._apply_modes(saved)

    def _apply_modes(self, modes) -> bool:
        """Set the line discipline, forgiving a terminal that went away."""
        try:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, modes)
        except OSError:
            # A terminal destroyed underneath this process cannot be handed back, and a traceback
            # here would bury the reason the run actually ended. The attributes died with the
            # device, so skipping the restore leaves nothing stuck in cbreak.
            return False
        except termios.error:
            # ``termios.error`` descends from Exception rather than OSError and carries no errno, so
            # the spelling of a failed call is not something to depend on.
            return False
        return True

    # -- output ------------------------------------------------------------------------------------

    def write(self, payload: str) -> bool:
        """Write a whole frame in one call.

        Splitting a frame across writes is how a repaint tears: the terminal can show the top of the
        new frame above the bottom of the old. A broken stdout is forgiven, because the restore in
        :meth:`leave` still has to run and the caller still needs its exit status.
        """
        try:
            self.stream.write(payload)
            self.stream.flush()
        except (OSError, ValueError):
            return False
        return True

    # -- internals
    # ------------------------------------------------------------------------------------

    def _serialised(self):
        return NOTHING if self.serialize is None else self.serialize(self.directory)

    def _claim(self, on: bool) -> None:
        """Record or clear the borrow, best effort.

        The claim is a hint about whether a give-back is owed, not a lock: a directory that cannot
        be written means a later ``release`` finds nothing, and the launcher's own trap still runs,
        which is the only place the screen is guaranteed back.
        """
        claim(self.directory, on)
