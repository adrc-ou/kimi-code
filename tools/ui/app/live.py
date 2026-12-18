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
import time
from collections import deque
from collections.abc import Callable, Sequence
from typing import Any

from ui.model.dashboard import (
    SAMPLE_DT,
    SAMPLE_LIMIT,
    Alarm,
    DashboardModel,
    Event,
    HostAction,
    Sample,
    empty,
)
from ui.source.base import Reading, SourceLoop, now

#: The two rungs at which the shared in-flight pool is worth telling the operator about. Amber at
#: 90% because a lane can still be admitted and is about to be queued behind something large; alarm
#: at 99.5% because at that point the next request has no context left to reserve and will wait.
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

    #: Stable across a restart because acknowledgement is keyed on it, and an alarm that renames
    #: itself clears its own history by accident.
    alarm_id: str
    severity: str
    #: The row's left column. Spelled here rather than derived from `alarm_id` at paint time, so
    #: the words an operator reads stay this file's to own and a rename cannot retitle a card.
    label: str
    when: Callable[[DashboardModel], bool]
    text: Callable[[DashboardModel], str]
    reason: str

    def describe(self, model: DashboardModel) -> Alarm | None:
        if not self.when(model):
            return None
        return Alarm(alarm_id=self.alarm_id, severity=self.severity, text=self.text(model),
                     first_seen=0.0, label=self.label)


def _pool_fraction(model: DashboardModel) -> float:
    return model.pool.percentage / 100.0 if model.pool.budget else 0.0


def _failing(model: DashboardModel) -> tuple[str, ...]:
    return tuple(s.name for s in model.services if s.failed)


def _services_named(model: DashboardModel, name: str) -> tuple:
    return tuple(s for s in model.services if s.name == name)


def _refused_text(model: DashboardModel) -> str:
    """The host's own words for each refusal, joined onto one row."""
    return "; ".join(f"{a.action}: {a.error or 'no reason given'}" for a in _refused(model))


def _refused(model: DashboardModel) -> tuple:
    """Host answers that said no.

    A refusal outlives its panel on purpose: an action the operator asked for and never saw complete
    is the kind of thing a session loses an hour to, and the row that named it is one keypress away
    from being closed.
    """
    return tuple(a for a in model.host_actions if not a.ok)


RULES: tuple[Rule, ...] = (
    Rule(
        alarm_id="pool-almost-gone",
        label="in-flight pool",
        severity="alarm",
        when=lambda m: _pool_fraction(m) >= POOL_ALARM,
        text=lambda m: f"{m.pool.reserved:,} of {m.pool.budget:,} in flight",
        reason="at this level the next request waits for one to finish, which is indistinguishable "
               "from a hang unless the board says so",
    ),
    Rule(
        alarm_id="pool-nearly-full",
        label="in-flight pool",
        severity="warn",
        when=lambda m: POOL_WARN <= _pool_fraction(m) < POOL_ALARM,
        text=lambda m: f"{m.pool.percentage:.0f}% of the in-flight allowance is reserved",
        reason="warn and not alarm: a full allowance is still compliant, it is only slow, and the "
               "operator should not be trained to ignore the red tier",
    ),
    Rule(
        alarm_id="policy-drift",
        label="policy drift",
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
        label="services failing",
        severity="alarm",
        when=lambda m: bool([n for n in _failing(m) if n != "policy"]),
        text=lambda m: "failing: " + ", ".join(n for n in _failing(m) if n != "policy"),
        reason="a container that died takes its lane with it, and the request that was queued for "
               "it will simply never start",
    ),
    Rule(
        alarm_id="host-refused",
        label="host refused",
        severity="warn",
        when=lambda m: bool(_refused(m)),
        text=_refused_text,
        reason="the operator asked the host for something through the board and the host said it "
               "could not do it. The panel it was asked from shows the same sentence; this is what "
               "makes it visible after the panel is closed, which is when it matters",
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


#: How each source's answer becomes facts. A table rather than a branch chain inside the fold, so a
#: new source is one registration and not a third `elif` a later reader has to find.
#:
#: A folder returns ``(model, missing_names)``. The second value exists because `merge_facts` is the
#: only folder that can report which counters a payload left out; a source with nothing to say about
#: absence returns an empty tuple rather than being special-cased where it is called.
def _fold_proxy(model, reading: Reading):
    from ui.source.proxy import merge_facts

    merged, missing = merge_facts(model, reading.value)
    # merge_facts carries the previous alarms forward because it must not lose an alarm another
    # source raised; this fold re-derives the board's own from scratch a few lines later.
    return merged.merged(alarms=()), tuple(missing)


def _fold_session(model, reading: Reading):
    from ui.source.session import fold_session

    return fold_session(model, reading.value or {}), ()


def _fold_compose(model, reading: Reading):
    """Merge container facts by service name, so a poll never doubles the list.

    Compose and the proxy both report services and they overlap -- the proxy names the policy and
    any local engine, Compose names the containers those live in -- which is why this is a merge by
    name rather than a concatenation. A board that polled both on a timer and appended would grow
    its health summary by a dozen rows a minute until the count meant nothing.
    """
    from ui.model.dashboard import merge_services

    # The origin is passed, not read off the rows: an empty answer from Compose must still be
    # attributable, or "no containers" would be indistinguishable from "did not reply".
    return model.merged(services=merge_services(
        model.services, tuple(reading.value or ()), origin=reading.source)), ()


def _fold_host(model, reading: Reading):
    """Split one host snapshot into the three parts of the model it can legitimately fill.

    The collector carries services, session facts and the service-check ages in a single delivery,
    because the round trip across the container boundary is the expensive part and one call is what
    makes it cheap. Folding them apart here -- rather than at each source -- keeps the transport's
    convenience out of the model's shape, and keeps every block's own merge rule intact: services
    replace by origin, session facts merge, absence is reported as a missing field.

    A block that is *not in the payload* is left alone rather than cleared. The collector omits what
    the host did not answer, and the board must not turn that omission into a claim that the host
    has nothing.
    """
    from ui.model.dashboard import ServiceFacts
    from ui.source.session import fold_session

    payload = reading.value or {}
    missing: list[str] = []
    folded = model

    services = payload.get("services")
    if isinstance(services, list) and services:
        from ui.model.dashboard import merge_services

        facts = tuple(
            ServiceFacts(
                name=str(row.get("name", "")),
                # `running` with a failing healthcheck is `degraded`, and that distinction is the
                # only reason this card beats `docker ps` output on a scrollback: a container that
                # is up and wrong is neither healthy nor dead.
                state=("failed" if str(row.get("state", "")).lower()
                       in {"exited", "dead", "created"}
                       else "degraded" if str(row.get("health", "")).lower() == "unhealthy"
                       else "ok" if str(row.get("state", "")).lower() == "running"
                       else "unknown"),
                detail=str(row.get("health") or row.get("state") or ""),
                origin="host")
            for row in services if isinstance(row, dict) and row.get("name"))
        folded = folded.merged(
            services=merge_services(folded.services, facts, origin="host"))
    elif "services" not in payload:
        missing.append("host.services")

    session = payload.get("session")
    if isinstance(session, dict) and session:
        folded = fold_session(folded, session)
    elif "session" not in payload:
        missing.append("host.session")

    check = payload.get("service_check")
    if isinstance(check, dict) and check:
        folded = folded.merged(stats={**folded.stats,
                                      **{f"service_check_{key}": float(value)
                                         for key, value in check.items()}})
    answers = payload.get("actions")
    if isinstance(answers, list) and answers:
        newest = {}
        for row in answers:
            action = HostAction.from_report(row)
            if action is not None:
                newest[action.action] = action
        if newest:
            held = [row for row in folded.host_actions if row.action not in newest]
            folded = folded.merged(host_actions=(*held, *newest.values()))
    for problem in payload.get("problems") or ():
        missing.append(f"host:{problem}")
    return folded, tuple(missing)


FOLD = {"proxy": _fold_proxy, "session": _fold_session, "compose": _fold_compose,
        "host": _fold_host}


def fold_reading(model, reading: Reading):
    """Apply one source's folder, or report that no folder was registered for it.

    An unregistered source is recorded as a missing field rather than passed over quietly. A board
    that silently ignores a poll would show exactly the facts it already had and look entirely
    healthy, which is the one outcome this fold exists to make impossible.
    """
    folder = FOLD.get(reading.source)
    if folder is None:
        return model, (f"no-folder-for-{reading.source}",)
    return folder(model, reading)


def note_sample(model: DashboardModel, at: float) -> tuple[DashboardModel, bool]:
    """Record this reading of the pool into the board's own history.

    Returns the model and whether the plot actually moved, which is the answer the fold needs: a
    poll inside the same 2.5 s column appended nothing, so nothing on screen can differ, and
    reporting `paint` for it would put the deleted idle timer back in through the side door (M5).

    Only a reading that arrived is recorded. A failed poll would append the *last known* reservation
    again, and a chart that continues flat through an outage is claiming the pool sat still when all
    the board knows is that nobody answered -- leaving the column blank says the true thing instead.
    """
    previous = model.samples[-1] if model.samples else None
    if previous is not None and at - previous.at < SAMPLE_DT:
        return model, False
    reported = model.totals.get("output_tokens")
    total = None if reported is None else int(reported)
    rate = None
    if (total is not None and previous is not None
            and previous.output_tokens is not None and at > previous.at):
        # The counter is cumulative, so the speed is the difference over the interval that actually
        # elapsed. `max` carries the one remaining case: a proxy that restarted starts counting
        # again from zero, and the new baseline is 0/s until the total climbs back above it -- never
        # a negative speed, and never the spike a raw difference would draw.
        rate = max(0, total - previous.output_tokens) / (at - previous.at)
    sample = Sample(at=at, reserved=model.pool.reserved, rate_used=model.pool.rate_used,
                    output_tokens=total, tokens_per_second=rate)
    return model.merged(samples=(model.samples + (sample,))[-SAMPLE_LIMIT:]), True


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
        #: The last answer each source gave, and the field names it said it was missing. Held here
        #: because they are the board's own memory rather than a fact about the stack: no source
        #: knows about the others, and only the thing folding them together can say which source a
        #: silence belongs to. See :meth:`source_alarms`.
        self.readings: dict[str, Reading] = {}
        self.missing: dict[str, tuple[str, ...]] = {}

    def source_alarms(self, at: float) -> tuple[Alarm, ...]:
        """What the board can say about its own sight, across every source it polls.

        Derived from the last reading of *each* source and not from the one being folded, which is
        the difference between a one-source board that works and a two-source board that thrashes.
        `merge_alarms` drops whatever the new list omits -- that is how an alarm gets cleared -- so
        a question asked as "what is wrong, given this reading" answers completely about the proxy
        and not at all about the host, and the host's alarm was therefore cleared and re-raised on
        every alternate poll. Each re-raise resets `first_seen`, so the age the card prints changed
        every second and an idle board with two sources never stopped repainting.
        """
        out = list(unavailable_alarms(tuple(self.readings.values()), at=at))
        for source, names in self.missing.items():
            # A source that did not answer has said nothing about which fields it omits, and its
            # blindness is already an alarm above. Saying both would be two rows about one problem.
            reading = self.readings.get(source)
            if reading is None or not reading.ok:
                continue
            out.extend(Alarm(alarm_id=f"missing-{name}", severity="warn",
                             text=f"the report did not carry {name}", first_seen=at,
                             label="incomplete report")
                       for name in names if name not in OPTIONAL_MISSING)
        return tuple(out)

    def apply(self, reading: Reading) -> str:
        """Fold one reading in. Returns the reach of the change, in the loop's own vocabulary.

        `layout` rather than `paint` whenever the row count moves, because the IN FLIGHT card's
        geometry depends on how many rows survive the width ladder, and a diff against a grid whose
        rows have moved would redraw the wrong cells in the right colours.

        A reading that arrived is also recorded in the board's history, and filling a plotted column
        is itself a reason to repaint: the two charts are the only part of the board that moves with
        elapsed time rather than with a counter, so `note_sample` is what keeps them from freezing
        in place the moment the pool stops changing.
        """
        at = self.clock()
        self.readings[reading.source] = reading
        self.missing.pop(reading.source, None)
        if not reading.ok:
            # The rules still hold or still do not, whatever this poll said: the model underneath
            # them is unchanged, so its alarms are re-derived rather than dropped. The two-step this
            # replaced folded the previous alarms into an empty `wanted` -- which yields nothing --
            # and merged the blindness into that, so every failed poll reset the age of the very
            # alarm it was raising. `first_seen` is the figure the card prints.
            self.model = self.model.merged(
                alarms=merge_alarms(self.model.alarms,
                                    alarms_for(self.model) + self.source_alarms(at), at=at))
            self.renditions += 1
            return "paint"

        before = self.model
        folded, missing = fold_reading(self.model, reading)
        self.model = folded
        if missing:
            self.missing[reading.source] = missing

        self.model = self.model.merged(
            # `before.alarms`, not `self.model.alarms`: the proxy fold clears the board's derived
            # alarms on its way out -- it must not lose a different source's, and re-deriving its
            # own from scratch is how it avoids that -- so merging against the cleared list would
            # reset every `first_seen` once a second. That churn was not only a wrong age on the
            # card: an alarm whose identity tuple differs each poll makes an unchanged board repaint
            # forever, which is the property `tests/test_ui_idle.py` exists to hold.
            alarms=merge_alarms(before.alarms,
                                alarms_for(self.model) + self.source_alarms(at), at=at))
        # Only the poll that carries pool figures advances the plot. A session or Compose reading
        # answers a different question, and letting it append a sample would claim a fresh
        # reading of an allowance nobody was just asked about -- and repaint the frame to show it.
        plotted = False
        if reading.source == "proxy":
            self.model, plotted = note_sample(self.model, at)
        moved_rows = len(self.model.requests) != len(before.requests)
        moved_lanes = self.model.lanes != before.lanes
        self.renditions += 1
        if moved_rows or moved_lanes:
            return "layout"
        if plotted or self.model.alarms != before.alarms or self.model.pool != before.pool:
            return "paint"
        return "none"


class Poller:
    """The loop's `wait`: a keypress if there is one, otherwise a source that is due.

    Exists so that M5's two halves stay separable in code rather than in prose. Polling sources on a
    schedule is correct and unavoidable -- the proxy cannot tell the board that a counter moved --
    and polling the renderer is the bug. This wakes the process on the earliest deadline the
    *sources themselves* published, and what stops that from being the deleted idle timer under a
    new name is that the fold usually answers `none`, so waking and painting stay different events.

    Readings are queued rather than collapsed into one message. Each source has its own interval and
    its own failure history, and `SourceLoop` already backs off the ones that are not answering;
    folding them together here would lose which one a stale-reading alarm is about.
    """

    def __init__(self, board: LiveBoard, terminal, *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.board = board
        self.terminal = terminal
        self.clock = clock
        self.sources = SourceLoop(board.sources)
        self.pending: deque[Reading] = deque()

    def next_wait(self) -> float | None:
        """How long the terminal may block before a source must be asked. `None` means forever."""
        if self.pending:
            return 0.0
        due = self.sources.next_due(self.clock())
        return max(0.0, due - self.clock())

    def __call__(self):
        from ui.model.messages import SourceRead

        timeout = self.next_wait()
        message = self.terminal(timeout) if timeout is not None else self.terminal()
        if message is not None:
            return message
        if not self.pending:
            self.pending.extend(self.sources.collect(self.clock()))
        if self.pending:
            return SourceRead(reading=self.pending.popleft())
        return None
