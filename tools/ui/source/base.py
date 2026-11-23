"""Where clocks live. Nothing else in the engine schedules work.

M5 splits two things that are easy to conflate. Polling a *source* on a schedule is correct and
unavoidable: the proxy has no way to tell the board that a counter moved, so the board asks. Polling
the *renderer* is the bug -- repainting because a timer fired rather than because a fact changed.
Every timer in this conversion therefore lives here, at the bottom of the dependency order, and each
one's only product is a message that says what it learned.

A source is also where staleness is decided. A dashboard that quietly keeps showing numbers from
before a container died is worse than one that says it stopped knowing, and "how long since this was
true" is a property of the reading, not of the widget drawing it (M16: a fact is never
implied-absent).
"""

from __future__ import annotations

import dataclasses
import time
from typing import Any

#: A reading older than this is reported as stale rather than shown as though it were current.
STALE_AFTER = 10.0


def now() -> float:
    """The one clock the source layer converts against. Sources report durations, not instants."""
    return time.monotonic()


def as_int(value: Any) -> int:
    """Coerce a reported number to an int, treating anything unparseable as absent.

    Living at the bottom of the layer because every source reads a JSON document somebody else
    owns, and each one needs the same answer to "the field is a string / a float / null / gone".
    Zero is the fallback and it is a deliberate one: the callers that must not guess record
    the gap in `missing` rather than relying on this to signal it.
    """
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.replace(",", "").strip())
        except ValueError:
            return 0
    return 0


def as_float(value: Any) -> float:
    """`as_int` for durations, where truncating 0.4s to 0 would report an instant as a no-op."""
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return 0.0
    return 0.0


def as_optional_int(value: Any) -> int | None:
    """Keep `None` a separate answer from `0`.

    A request that has not been given a status yet and a request that was answered `200` are both
    expressible here, and collapsing them is the exact substitution M26 forbids.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    try:
        return int(str(value).strip())
    except ValueError:
        return None


@dataclasses.dataclass(frozen=True)
class Reading:
    """One attempt at a source. `ok` and `value` stay separate: a failed poll has a shape."""

    source: str
    ok: bool
    value: Any = None
    error: str = ""
    taken_at: float = dataclasses.field(default_factory=time.monotonic)

    def age(self, now: float | None = None) -> float:
        return max(0.0, (now or time.monotonic()) - self.taken_at)

    def stale(self, now: float | None = None, limit: float = STALE_AFTER) -> bool:
        return self.ok and self.age(now) > limit


class Source:
    """A named thing the board asks about, with a cadence and a reason for that cadence.

    `interval` is not tuned for liveliness. A figure that moves sixty times a second is not more
    informative than one that moves twice a second, it is harder to read and more expensive to
    produce, and the operator should be able to predict the cost of the interface from its
    documentation (M10). Every interval here therefore carries a `reason`.
    """

    name: str = "source"
    interval: float = 1.0
    reason: str = ""

    def __init__(self, *, interval: float | None = None) -> None:
        if interval is not None:
            self.interval = float(interval)
        if not self.reason:
            raise NotImplementedError(
                f"{type(self).__name__} must say why it polls at this rate; an interval that is "
                f"is one someone will halve during a debugging session and never restore")

    def read(self) -> Reading:
        raise NotImplementedError

    # -- backoff ------------------------------------------------------------------
    def next_delay(self, failures: int) -> float:
        """Exponential with a ceiling. A source that is down is polled less, not more.

        The ceiling matters more than the growth: without it a long outage ends with the board
        asking once an hour and taking an hour to notice recovery.
        """
        if failures <= 0:
            return self.interval
        return min(self.interval * (2 ** min(failures, 5)), 30.0)


class SourceLoop:
    """Drives sources and emits their readings. Kept separate from `ui.shell.loop` on purpose.

    The shell loop decides *whether to paint*; this decides *when to ask*. Merging them would mean a
    source that is slow to answer can delay a frame, and a resize would be queued behind a poll of
    something that has already stopped responding.
    """

    def __init__(self, sources: tuple[Source, ...]) -> None:
        self.sources = sources
        self.failures: dict[str, int] = {s.name: 0 for s in sources}
        self._due: dict[str, float] = {s.name: 0.0 for s in sources}

    def due(self, now: float | None = None) -> tuple[Source, ...]:
        now = now if now is not None else time.monotonic()
        return tuple(s for s in self.sources if self._due[s.name] <= now)

    def collect(self, now: float | None = None) -> list[Reading]:
        """Poll everything due. Returns readings; the caller turns them into messages."""
        out: list[Reading] = []
        now = now if now is not None else time.monotonic()
        for source in self.due(now):
            try:
                reading = source.read()
            except Exception as exc:            # a source must not be able to stop the board
                reading = Reading(source=source.name, ok=False,
                                  error=f"{type(exc).__name__}: {exc}")
            if reading.ok:
                self.failures[source.name] = 0
                self._due[source.name] = now + source.interval
            else:
                self.failures[source.name] += 1
                self._due[source.name] = now + source.next_delay(self.failures[source.name])
            out.append(reading)
        return out

    def cadence(self) -> tuple[tuple[str, float, str], ...]:
        """(name, seconds, why) for every source -- the published cost of the interface."""
        return tuple((s.name, s.interval, s.reason) for s in self.sources)

    def next_due(self, now: float | None = None) -> float:
        """The earliest instant any source will next accept a poll, or `now` if one is due.

        Asked for by `ui.app.live.Poller` so the terminal wait can sleep exactly that long and no
        longer. A deadline computed any other way -- a fixed tick, a constant -- is the deleted idle
        timer coming back with a new name, because it wakes the process on a schedule that has
        nothing to do with when the sources said they would be ready.
        """
        instant = now if now is not None else time.monotonic()
        return max(instant, min(self._due[s.name] for s in self.sources)) \
            if self.sources else instant
