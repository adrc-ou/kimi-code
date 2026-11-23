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
and
the escape key at the bottom of the stack does nothing at all rather than quitting, because quitting
from a terminal is a deliberate act with its own key.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any


@dataclasses.dataclass(frozen=True)
class Overlay:
    """A view that replaces the dashboard until dismissed.

    `title` is a ladder like everything else: an overlay opened on a 104-column laptop must lose
    words
    before it loses its frame.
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


MODES: dict[str, Mode] = {
    "drain": Mode("drain",
                  ("Stopping harness when all requests are finished, press x to cancel",
                   "Stopping when requests finish, x to cancel",
                   "stop when idle, x cancels"),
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


@dataclasses.dataclass
class UIState:
    """The parts of the interface's own state that are not facts about the stack."""

    overlays: OverlayStack = dataclasses.field(default_factory=OverlayStack)
    modes: ModeState = dataclasses.field(default_factory=ModeState)


def dispatch(state: UIState, action: str, *, shell: Callable[[], Any] | None = None) -> str:
    """Apply an action to the interface state. Returns the reach of the change.

    Read-only is enforced here rather than at each call site, because a mode that has to be honoured
    by remembering to check is a mode that will be forgotten by the next action added.

    `shell` is the one action that does something rather than change something, so it arrives as a
    callable from the loop that owns the terminal: only that caller knows which screen to hand over
    and which to take back. Routing it through here anyway -- rather than intercepting the key
    before dispatch -- is what keeps the read-only rule above the only place the mode is honoured.
    """
    if action == "quit":
        return "none"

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

    if action == "drain":
        state.modes.toggle("drain")
        return "layout"                       # the banner row appears or goes away
    if action == "cancel_drain":
        if state.modes.on("drain"):
            state.modes.toggle("drain")
            return "layout"
        return "none"
    if action == "shell":
        # The board is not on screen while the shell is. The handoff releases the terminal, the
        # child owns it, and coming back is a full repaint whatever the child did to it -- which is
        # why this reports `layout` rather than `paint`: the stored grid cannot be trusted.
        if shell is not None:
            shell()
        return "layout"
    if action in {"requests", "stack", "events", "alarms", "logs", "comfy_restart", "keepawake"}:
        state.overlays.push(Overlay(name=action, title=(action.replace("_", " "),)))
        return "layout"
    if action == "help":
        state.overlays.push(Overlay("help", ("keys",)))
        return "layout"
    return "none"
