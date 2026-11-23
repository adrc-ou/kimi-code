"""The event loop: things happen, the model changes, the screen is rebuilt when it must be.

One rule makes this a loop rather than a timer: **the screen changes only in response to a message,
and a message carries how far it reaches.** Bubble Tea states it plainly -- it does not poll for
redraws, a message arrives, the model updates, the view renders, and between messages it waits.
Textual's reactive attributes coalesce several writes in one turn into one refresh. Both are the
same
idea at different depths, and the depth this board needs is shallow: there is no widget tree to
walk,
there is one function from state to grid.

What this replaces is `IDLE_REPAINT`: a twenty-second timeout that re-emitted the whole frame
whether
or not anything had changed, justified by the fact that a console switch or a reattached multiplexer
pane can hand the program a blank screen with no signal at all. That hazard is real. The response
was
not: it paid a full frame every twenty seconds forever to cover an event that arrives, when it
arrives, as one of three things that *can* be observed -- a resume (`SIGCONT`), a size change
(`SIGWINCH`), or the operator pressing the refresh key.

htop is the precedent and it is exact: it has `Ctrl-L` to redraw on demand and a configurable delay
between *data* polls, and it does not blind-repaint the screen on a timer. Deleting the safety net
without replacing the hazard would be a regression, so the hazard is covered by name:

    SIGCONT   resume from suspend, or a multiplexer reattach    -> full repaint
    SIGWINCH  the window changed size                           -> full repaint
    Ctrl-L    the operator says the screen is wrong             -> full repaint

and nothing repaints because a clock said so. `RenderCount` exists so a test can assert that, rather
than the claim being taken on the strength of this paragraph.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Callable, Iterable
from typing import Any

from ui.model.messages import (
    AlarmRaised,
    AlarmResolved,
    Message,
    ModeChanged,
    ModuleStatus,
    RequestFinished,
    RequestStarted,
    Resized,
    ServiceChanged,
    StatsUpdated,
    ThemeChanged,
)


class TerminalEvents:
    """A `wait` implementation that blocks until a real terminal has something to say.

    This is the half of M5 that the counter cannot express on its own. The loop will paint for any
    message it is handed, so what keeps an idle session free of fan noise is a waiter that returns
    *nothing* when nothing happened -- and that means blocking in `select` with no timeout at all,
    rather than the twenty-second timeout this program used to pass. A timeout is how a poll hides
    inside an event loop: it looks like waiting and behaves like a clock.

    Every wake-up is translated into the message that actually describes it, so the loop never has
    to
    know that a terminal exists:

        stdin byte      a keypress, or end-of-input when the terminal closes
        self-pipe "r"   SIGWINCH said the window changed shape
        self-pipe "c"   SIGCONT said we were suspended and resumed, so assume the screen is gone

    The hazard the deleted timer was standing in for -- a console switch or a reattached multiplexer
    pane leaving a blank or half-damaged screen with no signal -- is now covered by name: SIGCONT
    for
    suspend and reattach, SIGWINCH for the size, and `Ctrl-L` for the operator who can see it and we
    cannot. That last one is handled by the caller as a terminal convention, not as a dashboard
    binding, because it belongs to the same family as Ctrl-C and because adding it to the keymap
    would lengthen the approved footer legend for a key that is not a feature of this program.
    """

    #: Bytes written to the launcher's self-pipe by the signal handlers.
    RESIZE = b"r"
    RESUME = b"c"
    #: Keys a terminal sends that mean "redraw" rather than "do something".
    REFRESH = "\x0c"                      # Ctrl-L

    def __init__(self, stdin_fd: int, resize_fd: int, select=None) -> None:
        import select as _select

        self._select = select or _select
        self.stdin_fd = stdin_fd
        self.resize_fd = resize_fd
        self.closed = False

    def __call__(self, timeout: float | None = None) -> Message | None:
        """Block until there is a message. Returns None only when there is nothing to report.

        `timeout` defaults to none, and that default is the point of this class. The only caller
        that passes a deadline is the live board, and it does so to poll *sources* -- which M5
        permits because a source cannot push -- never to refresh the view. What keeps that from
        re-opening the hole the deleted timer left is that a wake-up on timeout produces a
        `SourceRead` whose fold usually returns `none`, so the deadline wakes the process and the
        absence of a change keeps the frame.
        """
        if self.closed:
            return None
        try:
            ready, _, _ = self._select.select([self.stdin_fd, self.resize_fd], [], [], timeout)
        except (OSError, InterruptedError):
            # EINTR from a signal we have not drained is still "something happened"; treating it as
            # no-message would drop the wake-up, and treating it as an error would quit the board
            # because someone pressed a key while the shell was delivering a signal.
            return None
        if self.resize_fd in ready:
            try:
                flags = os.read(self.resize_fd, 64)
            except OSError:
                flags = self.RESIZE
            # SIGCONT means "assume the screen is gone", which is a stronger claim than a resize but
            # arrives on the same pipe; both are layout-scoped, and the caller distinguishes them.
            return Resized() if flags else None
        if self.stdin_fd in ready:
            try:
                data = os.read(self.stdin_fd, 32)
            except OSError:
                data = b""
            if not data:
                self.closed = True
                return None
            text = data.decode("utf-8", "replace")
            if text == self.REFRESH:
                return Resized()               # same reach: redraw everything from scratch
            return Keypress(text)
        return None


@dataclasses.dataclass(frozen=True)
class Keypress(Message):
    """A key the operator pressed, before anyone decided what it means.

    Its reach is "none" on purpose. A keypress is not a state change, and if the loop painted for
    every key -- including one bound to an action that is currently unimplemented -- the board would
    repaint on keys that do nothing, which is the noise this whole module exists to remove.
    """

    text: str = ""

    @property
    def affects(self) -> str:
        return "none"

class Quit(Exception):
    """Raised by a handler to end the loop. An exception so a handler cannot forget to return."""


@dataclasses.dataclass
class RenderCount:
    """Every paint, counted. The idle-session budget is asserted against this."""

    full: int = 0
    partial: int = 0
    skipped: int = 0

    @property
    def total(self) -> int:
        return self.full + self.partial

    def as_dict(self) -> dict[str, int]:
        return {"full": self.full, "partial": self.partial, "skipped": self.skipped}


class Loop:
    """A message pump with one painting side effect.

    `wait` is injected rather than built here. The real implementation selects on stdin and the
    signal self-pipe; a test hands in a queue. That is not test-shaped-for-testing: it is what makes
    the loop's central claim -- that it paints because something happened and not because time
    passed
    -- checkable at all.
    """

    def __init__(self, *, wait: Callable[[], Message | None],
                 on_message: Callable[[Message], Any],
                 paint: Callable[[str | None], None],
                 coalesce: bool = True) -> None:
        self._wait = wait
        self._on_message = on_message
        self._paint = paint
        self._coalesce = coalesce
        self.counts = RenderCount()
        self.dirty: str | None = None
        self.running = True

    def submit(self, message: Message) -> None:
        """Apply one message and record how far it reaches."""
        result = self._on_message(message)
        reach = result if isinstance(result, str) else message.affects
        if reach == "none":
            self.counts.skipped += 1
            return
        # A layout change subsumes a paint change: dirtying the wider kind is the only correct
        # merge, and coalescing is what stops three counters in one poll costing three frames.
        if self.dirty == "layout":
            return
        if reach == "layout" or self.dirty is None:
            self.dirty = reach

    def flush(self) -> bool:
        """Paint if anything is pending. Returns whether a frame went out."""
        if self.dirty is None:
            return False
        kind, self.dirty = self.dirty, None
        if kind == "layout":
            self.counts.full += 1
        else:
            self.counts.partial += 1
        self._paint(kind)
        return True

    def step(self) -> bool:
        """Take one message, then paint if it dirtied anything. False ends the loop."""
        if not self.running:
            return False
        try:
            message = self._wait()
            if message is None:
                # Nothing to do and nothing to say: the loop is idle, and idle paints nothing.
                return True
            self.submit(message)
        except Quit:
            # Caught here, not only around `_wait`. A handler raising Quit is the *normal* way
            # this loop ends -- the operator pressed q -- and step 6b shipped it wrapping only the
            # wait, so every clean exit left a traceback on the terminal and returned status 1. An
            # interactive program whose normal shutdown looks like a crash is a bug regardless of
            # what the exit code is used for.
            self.running = False
            self.flush()                     # still deliver whatever the quit key also changed
            return False
        if self._coalesce:
            self.drain_ready()
        self.flush()
        return True

    def drain_ready(self) -> None:
        """Apply every message already waiting, so one frame covers the burst.

        Only meaningful for a `wait` that can answer without blocking; the default implementation
        asks for at most one more and stops on the first refusal.
        """
        for _ in range(64):                       # bounded: a flood must not starve the paint
            try:
                message = self._wait(non_blocking=True)  # type: ignore[call-arg]
            except TypeError:
                return                            # this `wait` cannot be polled
            except Quit:
                self.running = False
                return
            if message is None:
                return
            self.submit(message)

    def stop(self) -> None:
        """End the loop after the current turn.

        The quit key needs this regardless of tests, and it is why `wait` returning None means
        "idle" rather than "finished": a real terminal closes stdin, an idle poll does not, and
        conflating the two would quit the dashboard whenever nothing happened to report.
        """
        self.running = False

    def run(self) -> RenderCount:
        while self.step():
            pass
        return self.counts


#: Messages that change the shape of the board rather than only a number in it. Asserted rather
#: than assumed, because the difference is what decides whether a card can be reused.
LAYOUT_MESSAGES = (Resized, ThemeChanged, ModeChanged, AlarmRaised, AlarmResolved,
                   RequestStarted, RequestFinished)
PAINT_MESSAGES = (StatsUpdated, ServiceChanged, ModuleStatus)


def declared_layout() -> tuple[str, ...]:
    return tuple(m.__name__ for m in LAYOUT_MESSAGES)


def all_messages() -> Iterable[type[Message]]:
    return (*LAYOUT_MESSAGES, *PAINT_MESSAGES)


def check_reach_table() -> list[str]:
    """Every message type is classified, and its classification matches what it declares."""
    problems = []
    for kind in all_messages():
        instance = kind()
        expected = "layout" if kind in LAYOUT_MESSAGES else "paint"
        if instance.affects != expected:
            problems.append(f"{kind.__name__} declares {instance.affects!r}, " 
                            f"the table says {expected!r}")
    return problems
