"""The closed set of things that can happen to the board.

A source never repaints anything. It publishes one of these, the loop applies it to the model, and
the model says what that invalidates. That indirection is what makes the idle session cost nothing:
Bubble Tea waits for a message rather than polling to redraw, and Textual coalesces several reactive
writes in one turn into a single refresh. The board currently re-asserts its frame every twenty
seconds
whether or not anything changed, which is a poll loop wearing an event loop's coat (M5, M6).

`affects` is the field that earns these types their keep. It says how far a change reaches:

    "none"      nothing a reader can see moved -- the frame is not rebuilt at all
    "paint"     a value changed at the same geometry -- dirty the card that owns it
    "layout"    the shape of the board may differ -- re-place before painting

Without it every message implies a full rebuild, and the retained surfaces of step 4b can only be
consulted if something knows they may be reused.
"""

from __future__ import annotations

import dataclasses
import time
from typing import Any, Literal

Affects = Literal["none", "paint", "layout"]


@dataclasses.dataclass(frozen=True)
class Message:
    """Base of every message. Immutable, because a handler that can edit a message creates a second
    source of truth about what happened."""

    #: Keyword-only, and that is not a style preference. As an ordinary defaulted field it sat at
    #: position zero of every subclass, so constructing one positionally -- ServiceChanged("proxy",
    #: "ok", "failed") -- bound the service *name* to the timestamp and left `name` to its default.
    #: That constructs without error and reads back as a service called '' that changed at time
    #: 'proxy'. The first test written for this model caught it; the dataclass cannot.
    at: float = dataclasses.field(default_factory=time.monotonic, kw_only=True)

    @property
    def affects(self) -> Affects:
        return "paint"


@dataclasses.dataclass(frozen=True)
class StatsUpdated(Message):
    """The proxy's counters moved. The common case, and the one that must stay cheap."""

    pool: Any = None
    lanes: Any = None

    @property
    def affects(self) -> Affects:
        # A poll that found the same numbers is not an event. Sources are allowed to publish
        # unconditionally; the model decides whether that was news (M7).
        return "paint"


@dataclasses.dataclass(frozen=True)
class RequestStarted(Message):
    key: Any = None
    lane: str = ""

    @property
    def affects(self) -> Affects:
        # The in-flight table grows, which can push a row past the card's height and change what the
        # `+n more` line says. Treating that as "paint" is how a table silently drops a row.
        return "layout"


@dataclasses.dataclass(frozen=True)
class RequestFinished(Message):
    key: Any = None
    outcome: str = "complete"

    @property
    def affects(self) -> Affects:
        return "layout"


@dataclasses.dataclass(frozen=True)
class ServiceChanged(Message):
    name: str = ""
    was: str = ""
    now: str = ""

    @property
    def affects(self) -> Affects:
        return "paint"


@dataclasses.dataclass(frozen=True)
class AlarmRaised(Message):
    """Something the operator must see and cannot dismiss by scrolling.

    Alarms and events are different things and stay separate: an alarm persists until resolved and
    holds its card's space, an event is a timestamped line in a ring buffer that no one has to
    acknowledge. Merging them is how an interface ends up either nagging or hiding a fault (M21).
    """

    alarm_id: str = ""
    severity: str = "warn"
    text: str = ""

    @property
    def affects(self) -> Affects:
        # The alarms card swaps between its calm artwork and its list, which changes how much room
        # the card's inner bound holds for everything else.
        return "layout"


@dataclasses.dataclass(frozen=True)
class AlarmResolved(Message):
    alarm_id: str = ""

    @property
    def affects(self) -> Affects:
        return "layout"


@dataclasses.dataclass(frozen=True)
class ModuleStatus(Message):
    """Whatever a module declared it wanted shown, refreshed.

    The payload is opaque to core by design: the core renders a module's rows with the core's
    widgets and never interprets them, which is what keeps the two-register parity guarantee from
    becoming every module's problem (M4, M13).
    """

    module_id: str = ""
    values: Any = None
    state: str = "ok"

    @property
    def affects(self) -> Affects:
        return "paint"


@dataclasses.dataclass(frozen=True)
class Resized(Message):
    cols: int = 80
    rows: int = 24

    @property
    def affects(self) -> Affects:
        return "layout"


@dataclasses.dataclass(frozen=True)
class ThemeChanged(Message):
    """The operator changed a persistent setting that repaints everything."""

    setting: str = ""

    @property
    def affects(self) -> Affects:
        return "layout"


@dataclasses.dataclass(frozen=True)
class ModeChanged(Message):
    """Drain, keepawake, notification scope: a mode is visible across the whole surface (M20)."""

    mode: str = ""
    enabled: bool = False

    @property
    def affects(self) -> Affects:
        return "layout"


@dataclasses.dataclass(frozen=True)
class SourceRead(Message):
    """One source answered a poll.

    Carries the reading rather than the facts, so the fold stays in `ui.app.live` and this module
    keeps being a vocabulary instead of a second place where policy is interpreted.

    `affects` is the pessimistic answer, and the reason it is pessimistic is the same as for every
    other message here: a handler that returns nothing would otherwise be indistinguishable from a
    handler that forgot to say. `ui.app.live.LiveBoard.apply` returns the real reach -- usually
    `none`, which is what keeps a board polling four sources a second from painting once a second.
    """

    reading: Any = None

    @property
    def affects(self) -> Affects:
        return "paint"
