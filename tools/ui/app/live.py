#!/usr/bin/env python3
"""Assembling the board: readings in, model out, and the rules that make a reading an alarm.

The layers below this one each answer a narrower question. `ui.source` asks something and reports
what came back. `ui.model` holds facts. `ui.shell.loop` decides when to paint. None of them owns the
step in between -- a poll returned a payload, so what is now true, and does the operator need to
know -- and without an owner that step gets written wherever the last feature was added, which is
how a dashboard ends up with its alarm logic distributed across six widgets.

Two properties are deliberate.

**Alarms are derived, never emitted.** Every alarm here is a function of current state, so one
clears by the condition stopping, not by being acknowledged or scrolled past. An `Event` is the
opposite kind of thing and lives in `ui.model.dashboard`, which is why M21 keeps them apart: a
transient that owed the operator a response would be noise forever, and a persistent condition
that vanished when read would be a lie.

**A rule that cannot be backed by a field does not exist.** There is no rule for refused requests or
for gateway timeouts, because the model does not carry those figures yet. A guessed threshold would
raise an alarm whose text could not be defended when it fired, and the operator's only remedy for a
board that cries wolf is to stop reading it.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from typing import Any

from ui.model.dashboard import Alarm, DashboardModel, Event, empty
from ui.source.base import Reading, now

#: What a poll's failure has to say. The id is stable across a restart because acknowledgement is
#: keyed on it, and an alarm that renames itself clears its own history by accident.
POOL_WARN = 0.90
POOL_ALARM = 0.995

#: Fields the probe is told to expect that a given plan may legitimately not emit. `engines` is
#: reported by `/healthz` only when the plan declares a local engine, so a remote-only stack is
#: missing it every single poll, and warning about that once a second forever would teach the
#: operator to read the amber tier as weather.
OPTIONAL_MISSING = frozenset({"engines"})


@dataclasses.dataclass(frozen=True)
class Rule:
    """One condition the operator should be told about, and the words for it when it fires."""

    alarm_id: str
    severity: str
    when: Callable[[DashboardModel], bool]
    text: Callable[[DashboardModel], str]
    reason: str

    def describe(self, model: DashboardModel) -> Alarm | None:
        if not self.when(model):
            return None
        return Alarm(alarm_id=self.alarm_id, severity=self.severity, text=self.text(model),
                     first_seen=0.0)


def _pool_fraction(model: DashboardModel) -> float:
    return model.pool.percentage / 100.0 if model.pool.budget else 0.0


def _failing(model: DashboardModel) -> tuple[str, ...]:
    return tuple(s.name for s in model.services if s.failed)


def _services_named(model: DashboardModel, name: str) -> tuple:
    return tuple(s for s in model.services if s.name == name)


RULES: tuple[Rule, ...] = (
    Rule(
        alarm_id="pool-almost-gone",
        severity="alarm",
        when=lambda m: _pool_fraction(m) >= POOL_ALARM,
        text=lambda m: f"{m.pool.reserved:,} of {m.pool.budget:,} in flight",
        reason="at this level the next request waits for one to finish, which is indistinguishable "
               "from a hang unless the board says so",
    ),
    Rule(
        alarm_id="pool-nearly-full",
        severity="warn",
        when=lambda m: POOL_WARN <= _pool_fraction(m) < POOL_ALARM,
        text=lambda m: f"{m.pool.percentage:.0f}% of the in-flight allowance is reserved",
        reason="warn and not alarm: a full allowance is still compliant, it is only slow, and the "
               "operator should not be trained to ignore the red tier",
    ),
    Rule(
        alarm_id="policy-drift",
        severity="alarm",
        when=lambda m: any(s.failed for s in _services_named(m, "policy")),
        text=lambda m: "the proxy can no longer verify the policy it is enforcing"
                       + (f": {_services_named(m, 'policy')[0].detail}"
                          if _services_named(m, "policy") and
                          _services_named(m, "policy")[0].detail else ""),
        reason="fail-closed is the whole point of routing through a proxy; while it cannot verify, "
               "no number on this board is a guarantee of anything",
    ),
    Rule(
        alarm_id="service-failed",
        severity="alarm",
        when=lambda m: bool([n for n in _failing(m) if n != "policy"]),
        text=lambda m: "failing: " + ", ".join(n for n in _failing(m) if n != "policy"),
        reason="a container that died takes its lane with it, and the request that was queued for "
               "it will simply never start",
    ),
    # No rule here for "the board stopped hearing from the stack". That condition reaches no
    # part of the model -- a failed poll is an absence of facts, not a fact -- so no function
    # model can see it, and `unavailable_alarms` reads the readings instead. A rule whose `when`
    # cannot fire would only advertise a severity nobody can trigger.
)


def alarms_for(model: DashboardModel) -> tuple[Alarm, ...]:
    """Every rule that currently holds, as alarms with no history yet."""
    return tuple(rule.describe(model) for rule in RULES if rule.describe(model) is not None)


def unavailable_alarms(readings: Sequence[Reading], *, at: float) -> tuple[Alarm, ...]:
    """Alarms about the board's own sight, which no model field can express.

    Kept apart from `RULES` because their input is the readings rather than the facts folded from
    them: a source that fails contributes nothing to the model, so there is nothing in the model for
    a rule to look at. This is the only honest place to notice it.
    """
    out = []
    for reading in readings:
        if not reading.ok:
            out.append(Alarm(alarm_id=f"source-{reading.source}", severity="alarm",
                             text=f"{reading.source}: {reading.error or 'no answer'}",
                             first_seen=at))
        elif reading.stale(at):
            out.append(Alarm(alarm_id=f"stale-{reading.source}", severity="warn",
                             text=f"{reading.source} last answered {reading.age(at):.0f}s ago",
                             first_seen=at))
    return tuple(out)


def merge_alarms(previous: Sequence[Alarm], current: Sequence[Alarm], *,
                 at: float) -> tuple[Alarm, ...]:
    """Carry each live alarm's age forward; drop the ones that stopped being true.

    `first_seen` is what makes an alarm worth reading: one that has been true for nine minutes is a
    different problem from one that started with this poll, and losing it on every repaint would
    reset that evidence once a second.

    `count` is deliberately not incremented here. The tempting reading -- one per poll -- would make
    an alarm that has been true for an hour claim it recurred three thousand and sixty times, and
    then keep the board repainting every second to animate a number that means nothing. Counting
    episodes (cleared, then came back) needs a memory of recently-cleared alarms this board does not
    have, so the field stays at the one the rule gave it rather than holding a figure nobody should
    act on.
    """
    held = {alarm.alarm_id: alarm for alarm in previous}
    merged = []
    for alarm in current:
        earlier = held.get(alarm.alarm_id)
        if earlier is None:
            merged.append(dataclasses.replace(alarm, first_seen=at, acknowledged=False))
        else:
            merged.append(dataclasses.replace(
                alarm, first_seen=earlier.first_seen, count=earlier.count,
                acknowledged=alarm.acknowledged or earlier.acknowledged))
    return tuple(merged)


def events_from(before: DashboardModel, after: DashboardModel, *, at: float) -> tuple:
    """What changed between two models, as ticker lines.

    Derived from the pair rather than emitted at the point of change, so a fold that never runs
    cannot invent history, and so the same function answers both directions of a falsifiability
    test. Only transitions count: an unchanged pool that keeps reserving is not an event, and a
    ticker full of nothing but continuations is how the footer becomes texture rather than text.
    """
    out = []
    if before.pool.reserved != after.pool.reserved and after.requests:
        out.append(Event(at=at, kind="pool", severity="info",
                         text=f"{after.pool.reserved:,} reserved"))
    if before.requests != after.requests:
        started = len(after.requests) - len(before.requests)
        out.append(Event(at=at,
                         kind="request_started" if started > 0 else "request_finished",
                         severity="info",
                         text=f"{abs(started)} request" + ("s" if abs(started) != 1 else "")))
    for service in after.services:
        was = next((s for s in before.services if s.name == service.name), None)
        if was is not None and was.state != service.state:
            out.append(Event(at=at, kind="service",
                             severity="alarm" if service.failed else "info",
                             text=f"{service.name} {was.state} -> {service.state}"))
    return tuple(out)


class LiveBoard:
    """The model, the sources that fill it, and the fold from one to the other.

    Deliberately not a loop and not a renderer: `ui.shell.loop` decides when to paint and this
    decides whether anything moved. Keeping them apart is what lets a test drive a hundred polls
    through the same `apply` the terminal uses, without a terminal.
    """

    def __init__(self, sources: Sequence[Any], *, model: DashboardModel | None = None,
                 clock: Callable[[], float] = now) -> None:
        self.sources = tuple(sources)
        self.clock = clock
        self.model = model if model is not None else empty()
        self.renditions = 0

    def apply(self, reading: Reading) -> str:
        """Fold one reading in. Returns the reach of the change, in the loop's own vocabulary.

        `layout` rather than `paint` whenever the row count moves, because the IN FLIGHT card's
        geometry depends on how many rows survive the width ladder, and a diff against a grid whose
        rows have moved would redraw the wrong cells in the right colours.
        """
        at = self.clock()
        if not reading.ok:
            alarms = merge_alarms(self.model.alarms, (), at=at)
            blind = unavailable_alarms((reading,), at=at)
            self.model = self.model.merged(alarms=merge_alarms(alarms, blind, at=at))
            self.renditions += 1
            return "paint"

        before = self.model
        missing: tuple[str, ...] = ()
        if reading.source == "proxy":
            from ui.source.proxy import merge_facts

            merged, absent = merge_facts(before, reading.value)
            # `merge_facts` carries the previous alarms forward because it must not lose what
            # another source raised; this object re-derives its own from scratch a few lines down.
            self.model = merged.merged(alarms=())
            missing = absent
        else:
            self.model = before.merged()

        wanted = (alarms_for(self.model)
                  + unavailable_alarms((reading,), at=at)
                  + tuple(Alarm(alarm_id=f"missing-{name}", severity="warn",
                                text=f"the report did not carry {name}", first_seen=at)
                          for name in missing if name not in OPTIONAL_MISSING))
        self.model = self.model.merged(
            alarms=merge_alarms(self.model.alarms, wanted, at=at))
        moved_rows = len(self.model.requests) != len(before.requests)
        moved_lanes = self.model.lanes != before.lanes
        self.renditions += 1
        if moved_rows or moved_lanes:
            return "layout"
        if self.model.alarms != before.alarms or self.model.pool != before.pool:
            return "paint"
        return "none"
