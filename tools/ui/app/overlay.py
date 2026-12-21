"""Overlays, modes, and the rule that nothing may steal the operator's attention.

The board is watched in the background and glanced at while something else is being investigated.
That single fact decides most of this module: an interface that interrupts is an interface the
operator will learn to distrust, and one that queues a backlog of acknowledgements turns a dashboard
into an inbox.

**M21 -- never steal focus, never queue a lecture.** An alarm raises its card in a fixed place. It
does not open a modal, does not move anything, and if the operator is inside a drill-down when it
arrives it waits there as a count on the overlay's border rather than opening over the top of the
thing they were reading. Nothing requires an acknowledgement to keep working.

**M20 -- a mode says so, and read-only means read-only.** Drain mode is "stop the harness when the
queue empties". While it is on, the whole surface is read-only except the one key that cancels it.
Input is not silently swallowed -- silently discarding a keypress is indistinguishable from a hung
program, and the operator's next action would be to press it again, harder. Instead every ignored
keypress is acknowledged with a single flash of the frame, which costs one partial repaint and
answers the only question the operator actually has: did that register.

The overlay stack is a stack and not a modal flag because drill-downs nest in practice: requests ->
one request -> its prompt summary. `pop` returns to the level below rather than to the dashboard,
and the escape key at the bottom of the stack does nothing at all rather than quitting, because
quitting from a terminal is a deliberate act with its own key.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any


@dataclasses.dataclass(frozen=True)
class Overlay:
    """A view that replaces the dashboard until dismissed.

    `title` is a ladder like everything else: an overlay opened on a 104-column laptop must lose
    words before it loses its frame.
    """

    name: str
    title: tuple[str, ...]
    body: Any = None
    #: Keys this view answers, layered over the dashboard's own map. Kept as data so an overlay
    #: cannot advertise a key it does not handle -- the same rule M18 applies to the footer.
    bindings: tuple[str, ...] = ()
    #: Whether this level can be left with Escape. The bottom of the stack always can.
    escapable: bool = True


@dataclasses.dataclass
class OverlayStack:
    stack: list[Overlay] = dataclasses.field(default_factory=list)

    def push(self, overlay: Overlay) -> None:
        self.stack.append(overlay)

    def pop(self) -> Overlay | None:
        return self.stack.pop() if self.stack else None

    @property
    def top(self) -> Overlay | None:
        return self.stack[-1] if self.stack else None

    @property
    def showing(self) -> bool:
        return bool(self.stack)

    def close_all(self) -> None:
        self.stack.clear()

    def badge(self, count: int) -> str:
        """What an arriving alarm looks like while an overlay is open: a count, not an interrupt."""
        return f" +{count}" if count else ""


#: Which action enters each mode. Its toggle action is also the only way out while it is on.
_TOGGLE_ACTION = {"drain": "drain"}


#: The dashboard's modes. Each is visible on the surface while enabled, and each declares whether it
#: suppresses input -- which is the difference between a setting and a mode (M20).
@dataclasses.dataclass(frozen=True)
class Mode:
    name: str
    label: tuple[str, ...]
    suppresses_input: bool = False
    #: The one key that still works while this mode is on, named in the mode's own banner so the
    #: operator is never left guessing how to get control back.
    escape_key: str | None = None


#: The drain banner states what the board did -- asked, on the board's own authority -- rather than
#: what it hopes the stack will do. The wording used to promise "Stopping harness when all requests
#: are finished", which the proxy cannot honour: it has no drain concept at all, so pressing `x` set
#: a banner that asserted an effect nothing could produce. The request now leaves through the host
#: channel and the answer comes back in the snapshot, and until the day that answer is a real one
#: the honest sentence on screen is the one that says *asked*.
MODES: dict[str, Mode] = {
    "drain": Mode("drain",
                  ("Asked the harness to stop when requests finish, press x to cancel",
                   "Stop when idle requested, x cancels",
                   "drain requested, x cancels"),
                  suppresses_input=True, escape_key="x"),
}


def _is_escape(mode: Mode, action: str) -> bool:
    """The one action that still works inside a mode that suppresses everything else.

    Keyed on the mode's own declaration rather than on a name, because a single key legitimately
    *is* the way in and the way out: the footer advertises `[x] stop when finished`, and pressing
    `x` again has to cancel rather than be refused. The first version compared only against
    `cancel_<mode>`, which made drain inescapable by keyboard -- the exact trap M20 exists to
    avoid, and the reason the mode itself names its escape key instead of the dispatcher guessing.
    """
    if action == "refresh":
        return True
    return action in {f"cancel_{mode.name}", _TOGGLE_ACTION.get(mode.name)}



@dataclasses.dataclass
class ModeState:
    enabled: set[str] = dataclasses.field(default_factory=set)
    #: Keypresses received and refused while a read-only mode was on. `shown` is the value the
    #: banner displays and only ever grows while the mode lasts; `refused` is the pending change.
    #: Kept apart because the banner has to say something stable -- a count that resets on the next
    #: frame would be a number the operator cannot read.
    refused: int = 0
    shown: int = 0

    def on(self, name: str) -> bool:
        return name in self.enabled

    def toggle(self, name: str) -> bool:
        if name in self.enabled:
            self.enabled.discard(name)
            self.shown = 0          # leaving the mode retires its counter with it
        else:
            self.enabled.add(name)
        return self.on(name)

    @property
    def read_only(self) -> Mode | None:
        """The active input-suppressing mode, if any."""
        for name in sorted(self.enabled):
            mode = MODES.get(name)
            if mode is not None and mode.suppresses_input:
                return mode
        return None

    def note_refused(self) -> None:
        self.refused += 1
        self.shown += 1

    def take_refusal(self) -> bool:
        """Consume a pending refusal. True when the frame should flash."""
        if self.refused:
            self.refused = 0
            return True
        return False


#: How long a first `q` stays armed. Long enough to press it again deliberately, short enough that a
#: keypress abandoned -- because the operator stood up, or because the terminal lost focus -- cannot
#: end a hours-long session when they come back and tap a key. The loop owns the clock, so this is a
#: duration rather than a deadline: nothing repaints merely because it expired.
QUIT_WINDOW = 5.0


@dataclasses.dataclass
class UIState:
    """The parts of the interface's own state that are not facts about the stack."""

    overlays: OverlayStack = dataclasses.field(default_factory=OverlayStack)
    modes: ModeState = dataclasses.field(default_factory=ModeState)
    #: When a lone `q` armed the quit, on the loop's monotonic clock; None when nothing is armed.
    #: Held here rather than in the loop because it is interface state -- a mode the operator is in
    #: -- and because the frame has to be able to show it.
    quit_armed_at: float | None = None
    #: The terminal preferences the board is drawing with. Held on the interface state rather than
    #: read per frame, because a glyph register is not re-probed every repaint and because Settings
    #: changes it mid-session: the next frame has to use the new one, and the frame has to be able
    #: to show which one it used.
    terminal: Any = None
    #: Why the last preference write failed, or None. Displayed on the row that asked.
    settings_error: str | None = None
    #: The request id the board put up for each host action, and why each one failed to leave. Keyed
    #: by action rather than a single slot, because the actions are asked for from different panels:
    #: a drain write that failed has no business being shown as the reason a logs request is silent.
    #: This is the interface's memory of *asking*, which is the only thing that can tell "the host
    #: has not answered yet" apart from "the host answered no" -- the answers themselves are facts
    #: and live in the model, where a source put them.
    asked: dict[str, str] = dataclasses.field(default_factory=dict)
    request_errors: dict[str, str] = dataclasses.field(default_factory=dict)

    def ask(self, action: str, request_id: str) -> None:
        """Record that this action was requested, and forget any answer to the previous one."""
        self.asked[action] = request_id
        self.request_errors.pop(action, None)

    def asked_id(self, action: str) -> str:
        return self.asked.get(action, "")

    def request_failed(self, action: str, why: str) -> None:
        self.request_errors[action] = why

    def request_error(self, action: str) -> str:
        return self.request_errors.get(action, "")

    @property
    def quitting(self) -> bool:
        """Whether the confirm banner should be on screen."""
        return self.quit_armed_at is not None

    def arm_quit(self, now: float) -> None:
        self.quit_armed_at = now

    def cancel_quit(self) -> None:
        self.quit_armed_at = None

    def expire_quit(self, now: float) -> bool:
        """Drop a stale arm. True when that changed what the screen should say."""
        if self.quit_armed_at is None or now - self.quit_armed_at < QUIT_WINDOW:
            return False
        self.quit_armed_at = None
        return True


#: The actions that open a view. Named once, so the dispatcher, the legend and the tests agree on
#: which keys are supposed to do something.
#:
#: ``comfy_restart`` and ``keepawake`` open a panel rather than acting, because the thing they would
#: do belongs to the host: a module supervisor and ``caffeinate`` are host processes, and this
#: container has no way to signal either. They are here so the footer never advertises a dead key;
#: the request channel in the launch collector turns them into the actions they name.
_OPENABLE = frozenset({"requests", "stack", "events", "alarms", "logs", "help", "settings",
                       "comfy_restart", "keepawake"})

#: The numbered choice keys a panel may answer. Declared here rather than imported from the app, so
#: the engine's dispatcher does not learn what a settings row is.
TOGGLES = frozenset(f"setting_{digit}" for digit in range(1, 10))


def dispatch(state: UIState, action: str, *, shell: Callable[[], Any] | None = None,
             now: float = 0.0, views: dict[str, Any] | None = None) -> str:
    """Apply an action to the interface state. Returns the reach of the change.

    Read-only is enforced here rather than at each call site, because a mode that has to be honoured
    by remembering to check is a mode that will be forgotten by the next action added.

    `shell` is the one action that does something rather than change something, so it arrives as a
    callable from the loop that owns the terminal: only that caller knows which screen to hand over
    and which to take back. Routing it through here anyway -- rather than intercepting the key
    before dispatch -- is what keeps the read-only rule above the only place the mode is honoured.

    `now` is the loop's monotonic clock, needed only by the quit confirm's window; a caller without
    a clock can leave it at zero and the two presses still behave.

    Returns `"quit"` to mean "this program is finished, by request". It is a reach like the others
    rather than an exception, because a dispatcher that raises through a read-only check is a
    dispatcher whose cleanup path depends on which handler threw.
    """
    if action == "quit":
        # Handled ahead of the read-only rule below, deliberately: `quit` is the way out of the
        # program, and a mode that suppresses the only key that leaves it is the inescapable mode
        # this module already refused once (see `_is_escape`). Stopping is not a change to the
        # stack, which is what read-only exists to prevent -- and the confirmation still stands
        # between a keypress and the session.
        #
        # `q` is the only quit verb, and it asks once. The previous behaviour treated bare Escape
        # and Ctrl-D as quitting, checked before the keymap so nothing else could see them; harmless
        # while the board closed a window, and a way to lose a session once it stops the harness.
        if state.overlays.showing:
            # Inside a view, `q` leaves the view. The alternative is a key that does nothing while
            # the operator is trying to get out of exactly this overlay, and an escalation ladder
            # that starts by swallowing Escape's own job.
            state.overlays.pop()
            state.cancel_quit()
            return "layout"
        if state.quitting:
            return "quit"
        state.arm_quit(now)
        return "paint"

    read_only = state.modes.read_only
    if read_only is not None and not _is_escape(read_only, action):
        # Received, understood, and deliberately not acted on -- said out loud with a flash.
        state.modes.note_refused()
        # Always a paint, whether or not a view is open. The ruling was that the whole surface
        # acknowledges a refused keypress, and a refusal that is invisible whenever no overlay
        # happens to be up is precisely the silent rejection that reads as a hung program.
        # This is not the idle timer returning by another name: a timer repaints with nothing
        # happening, and this repaints once because the operator did something.
        return "paint"

    # Any other keypress answers the question the banner asked, and "no" is the safe reading: an arm
    # that survived an unrelated action could be completed by accident a minute later.
    state.cancel_quit()

    if action == "drain":
        state.modes.toggle("drain")
        return "layout"                       # the banner row appears or goes away
    if action == "cancel_drain":
        if state.modes.on("drain"):
            state.modes.toggle("drain")
            return "layout"
        return "none"
    if action == "escape":
        if state.overlays.showing:
            state.overlays.pop()
            return "layout"
        # At the bottom of the stack, Escape does nothing at all rather than quitting. Quitting from
        # a terminal is a deliberate act with its own key -- and now its own confirmation.
        return "none"
    if action == "shell":
        # The board is not on screen while the shell is. The handoff releases the terminal, the
        # child owns it, and coming back is a full repaint whatever the child did to it -- which is
        # why this reports `layout` rather than `paint`: the stored grid cannot be trusted.
        if shell is not None:
            shell()
        return "layout"
    if action in _OPENABLE:
        # The key that opened a modal closes it. Without this, `a` on an open alarms modal pushed a
        # second copy of the same view onto the stack, so the operator pressed the key again and saw
        # nothing change -- the one interaction (`q` twice) where repetition is deliberate is the
        # quit confirm, and every other key should behave like a toggle the way every other panel
        # does.
        top = state.overlays.top
        if top is not None and top.name == action:
            state.overlays.pop()
            return "layout"
        view = (views or {}).get(action)
        state.overlays.push(Overlay(name=action,
                                    title=tuple(view.title) if view is not None
                                    else (action.replace("_", " "),),
                                    body=view))
        return "layout"
    if action in TOGGLES:
        # A numbered choice belongs to whatever panel is open, and only to that panel: the same
        # digit pressed on the bare board is an unbound key, not a hidden way to change a setting.
        top = state.overlays.top
        if top is not None and top.body is not None and top.body.handle(action, state):
            return "paint"
        return "none"
    return "none"
