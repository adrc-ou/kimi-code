#!/usr/bin/env python3
"""Assembling the board: readings in, model out, and the rules that make a reading an alarm.

The layers below this one each answer a narrower question. `ui.source` asks something and reports
what came back. `ui.model` holds facts. `ui.shell.loop` decides when to paint. None of them owns the
step in between -- a poll returned a payload, so what is now true, and does the operator need to
know -- and without an owner that step gets written wherever the last feature was added, which is
how a dashboard ends up with its alarm logic distributed across six widgets.

Three properties are deliberate.

**Alarms are derived, never emitted.** Every alarm here is a function of current state, so one
clears by the condition stopping, not by being acknowledged or scrolled past. An `Event` is the
opposite kind of thing and lives in `ui.model.dashboard`, which is why M21 keeps them apart: a
transient that owed the operator a response would be noise forever, and a persistent condition
that vanished when read would be a lie.

**A rule that cannot be backed by a field does not exist.** There is no rule for refused requests or
for gateway timeouts, because the model does not carry those figures yet. A guessed threshold would
raise an alarm whose text could not be defended when it fired, and the operator's only remedy for a
board that cries wolf is to stop reading it.

**Whether the board can still see a source is a fact about the readings, not the model.** A failed
poll is an absence of facts, so nothing computed over the model can notice it: `source_sight` reads
the poll log instead and hands the answer to the widgets as its own field. It is kept out of
`alarms` because the two kinds of statement rank differently -- a lost input is a reason to distrust
the number, not a condition to act on -- and `board.sight` is where each of them gets said.
"""

from __future__ import annotations

import dataclasses
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from ui import units
from ui.model.dashboard import (
    SAMPLE_DT,
    SAMPLE_LIMIT,
    Alarm,
    DashboardModel,
    Event,
    HostAction,
    Sample,
    SourceSight,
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
#: missing it every single poll, and marking four cards `partial` once a second forever would teach
#: the operator to read that mark as weather.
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
    #: A second, shorter phrasing for the widths the card cannot give a sentence. Optional: a rule
    #: without one still works, it just clips on a narrow board.
    short: Callable[[DashboardModel], str] | None = None

    def describe(self, model: DashboardModel) -> Alarm | None:
        if not self.when(model):
            return None
        # `reason` stays in this table on purpose: it says why the *rule* is shaped as it is -- its
        # severity, its threshold -- which is a note for whoever edits the table. Everything an
        # operator sees is in `text` and `short`, and a rule whose evidence does not fit those two
        # strings is a rule whose evidence is not worth showing.
        return Alarm(alarm_id=self.alarm_id, severity=self.severity, text=self.text(model),
                     first_seen=0.0, label=self.label,
                     short=self.short(model) if self.short is not None else "")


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
        short=lambda m: f"{m.pool.percentage:.0f}% of the allowance in flight",
        reason="at this level the next request waits for one to finish, which is indistinguishable "
               "from a hang unless the board says so",
    ),
    Rule(
        alarm_id="pool-nearly-full",
        label="in-flight pool",
        severity="warn",
        when=lambda m: POOL_WARN <= _pool_fraction(m) < POOL_ALARM,
        text=lambda m: f"{m.pool.percentage:.0f}% of the in-flight allowance is reserved",
        short=lambda m: f"allowance {m.pool.percentage:.0f}% full",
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
        short=lambda m: "the proxy cannot verify its own policy",
        reason="fail-closed is the whole point of routing through a proxy; while it cannot verify, "
               "no number on this board is a guarantee of anything",
    ),
    Rule(
        alarm_id="service-failed",
        label="services failing",
        severity="alarm",
        when=lambda m: bool([n for n in _failing(m) if n != "policy"]),
        text=lambda m: "failing: " + ", ".join(n for n in _failing(m) if n != "policy"),
        short=lambda m: (", ".join(n for n in _failing(m) if n != "policy")
                         or "a service is failing"),
        reason="a container that died takes its lane with it, and the request that was queued for "
               "it will simply never start",
    ),
    Rule(
        alarm_id="host-refused",
        label="host refused",
        severity="warn",
        when=lambda m: bool(_refused(m)),
        text=_refused_text,
        short=lambda m: "; ".join(f"{a.action} refused" for a in _refused(m)),
        reason="the operator asked the host for something through the board and the host said it "
               "could not do it. The panel it was asked from shows the same sentence; this is what "
               "makes it visible after the panel is closed, which is when it matters",
    ),
    # No rule here for "the board stopped hearing from the stack". That condition reaches no part of
    # the model -- a failed poll is an absence of facts, not a fact -- so no function over the model
    # can see it, and `source_sight` reads the readings instead. It stays out of this tuple for a
    # second reason: a rule's severity ranks the operator's trouble, and no amount of reserved
    # allowance is explained by a source that did not answer.
)


def alarms_for(model: DashboardModel) -> tuple[Alarm, ...]:
    """Every rule that currently holds, as alarms with no history yet."""
    return tuple(rule.describe(model) for rule in RULES if rule.describe(model) is not None)


#: How the board describes the loss of a source, in words an operator can act on.
#:
#: Keyed by the source name, but never *built* from it. `host` and `compose` are keys that appear in
#: the snapshot JSON; the first phrase ever shown here was `f"{reading.source}: {error}"`, which put
#: `host: the host collector has not run yet` on the card. That is a field name and an internal
#: component, not a symptom, and it told the operator nothing about what their screen had lost.
#:
#: Seven keys per source, because one lost input is described at four lengths and in two tenses, and
#: a card mark and a modal sentence are not the same string:
#:
#: * `label` -- the noun, for the modal's "`stack status`: the full sentence" line, and for any
#:   aggregate that has to name the input rather than its symptom;
#: * `marker` -- the affected card's title mark, two words at most ("no data"), because one lost
#:   source feeds four cards and a longer phrase on each reads as a renderer fault;
#: * `lost` -- the ALARMS card's one row, sized to sit in a 26-column card ("no container status");
#: * `lost_long` / `stale_long` -- the full sentence per tense, for the modal, where there is room
#:   to say what is affected rather than only that something is;
#: * `stale` -- how this source ages in the operator's head, and the prefix of both the ALARMS row
#:   and the modal's age line: "last answered 45s ago" for a poll, "last refreshed" for a file.
#:
#: `marker` and `lost` are both overridden for a source that answered but omitted a field, which is
#: a third state: that record marks `partial` and never `no data`, because its figures are live.
#:
#: `grace` is how long a source may stay silent before its loss is treated as real. The container
#: facts ride a collector on a ten-second cycle that starts *beside* the container rather than
#: before it, so without grace the first frame of every launch opened by declaring the interface
#: broken -- and a warning that always fires at startup is one the operator learns to ignore, which
#: is worse than no warning at all. The proxy gets none: it is reachable from the first frame, and
#: its silence is genuinely news.
SOURCE_MEANING = {
    "proxy": {
        "label": "live figures",
        "lost": "no live figures", "marker": "no data",
        "lost_long": "the proxy is not answering, so no counter on this board is current",
        "stale_long": "the proxy has gone quiet, so every counter here is as of the last answer",
        "stale": "last answered",
        "grace": 0.0,
    },
    "host": {
        "label": "stack status",
        "lost": "no container status", "marker": "no data",
        "lost_long": ("containers, the session URL and the service checks are all read on the "
                      "host, and none of it has arrived"),
        "stale_long": ("containers, the session URL and the service checks come from the host, "
                       "and nothing new has arrived from it"),
        "stale": "last refreshed",
        "grace": 25.0,
    },
    "compose": {
        "label": "stack status",
        "lost": "no container status", "marker": "no data",
        "lost_long": "the containers in this stack are not being reported",
        "stale_long": "the container list has not been refreshed",
        "stale": "last refreshed",
        "grace": 25.0,
    },
    "session": {
        "label": "session details",
        "lost": "no session details", "marker": "no data",
        "lost_long": "the session URL, uptime and platform are not being reported",
        "stale_long": "the session URL, uptime and platform have not been refreshed",
        "stale": "last reported",
        "grace": 25.0,
    },
}
#: Used when a source arrives that this table has never heard of. The fallback must not be the
#: identifier -- that is the defect this dictionary was introduced to fix -- so an unknown source is
#: described by its effect and given a generic noun rather than named like a field.
UNKNOWN_SOURCE = {"label": "board input", "lost": "an input is missing", "marker": "no data",
                  "lost_long": "a source the board polls has stopped answering",
                  "stale_long": "a source the board polls has gone quiet",
                  "stale": "last answered", "grace": 25.0}


def source_sight(readings: Sequence[Reading], missing: Mapping[str, Sequence[str]], *,
                 at: float, since: float | None = None) -> tuple[SourceSight, ...]:
    """What the board can see of each source it polls, as a fact rather than as an alarm.

    Every source gets a record, including the healthy ones, because the widgets need to distinguish
    "this figure is current" from "this figure is old" from "there is no figure" -- and a list of
    problems cannot make that third distinction, since a source that is simply absent from it could
    be healthy or never polled.

    `since` is the moment this board started polling, and it is what the per-source grace is
    measured against. During grace a silent source reports `ok` with its reason in `detail`: the
    widget it feeds states the gap itself ("no container status reported yet"), which is where the
    operator is already looking, and the interface does not open by claiming it is broken. Left as
    None, no grace applies -- which is what a caller asserting "silence is reported" wants, and what
    makes the parameter's absence from a test mean "not tested" rather than the quieter "quietly
    swallowed".
    """
    out = []
    for reading in readings:
        meaning = SOURCE_MEANING.get(reading.source, UNKNOWN_SOURCE)
        omitted = tuple(name for name in missing.get(reading.source, ())
                        if name not in OPTIONAL_MISSING)
        words = {"noun": meaning["label"], "lost": meaning["lost"], "marker": meaning["marker"],
                 "lost_long": meaning["lost_long"], "aged": meaning["stale"]}
        stale_words = {**words, "lost_long": meaning["stale_long"]}
        if not reading.ok:
            in_grace = since is not None and at - since < meaning["grace"]
            # The reason is carried even when grace suppresses the state, so a modal opened during
            # the first seconds of a launch can still say what is pending instead of saying nothing.
            # `missing` stays empty here: a source that did not answer did not omit a field, and
            # reporting both would let the modal describe one gap in two contradictory voices.
            out.append(SourceSight(source=reading.source,
                                   state="ok" if in_grace else "silent",
                                   detail=reading.error or "no answer", **words))
        elif reading.stale(at):
            # "no live figures" would be a lie: the figures exist, they are just old. The card
            # states the age, because that is the fact the operator acts on -- a counter 15 seconds
            # stale is noise, one 20 minutes stale means the thing it reports has stopped being
            # observed.
            age_phrase = units.duration(reading.age(at))
            stale_words = {**stale_words,
                           "lost": f"{meaning['stale']} {age_phrase} ago",
                           # The title marker carries the age and drops the words, because "45s old"
                           # fits beside a card title and "last answered 45s ago" does not. An old
                           # answer that is also incomplete marks itself by its age: the age is what
                           # the operator would act on, and the gaps are listed in the modal.
                           "marker": f"{age_phrase} old"}
            out.append(SourceSight(source=reading.source, state="stale",
                                   age_seconds=reading.age(at),
                                   # `detail` is only ever the internal reason. The age is a field
                                   # the modal formats itself, so restating it here would be a
                                   # second copy of the same number in the same row.
                                   missing=omitted, **stale_words))
        elif omitted:
            # The source answered, so nothing is lost -- it just did not carry a figure the probe
            # asked for. Marking a card "no data" beside figures that are live is worse than marking
            # nothing, so an incomplete answer names itself as incomplete and the modal says which.
            partial = {**words, "lost": f"{meaning['label']} incomplete", "marker": "partial",
                       "lost_long": f"{meaning['label']} is missing figures it was asked for"}
            out.append(SourceSight(source=reading.source, state="ok",
                                   age_seconds=reading.age(at), missing=omitted, **partial))
        else:
            out.append(SourceSight(source=reading.source, state="ok",
                                   age_seconds=reading.age(at), **words))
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

    Sight records never pass through here. An alarm's age is evidence about a condition that is
    still true; a lost input's age is a fact the source itself reports, recomputed at every fold, so
    carrying it forward would freeze the one number that has to move.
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


def _quiet_since(empty_now: bool, held: float | None, at: float) -> float | None:
    """When the current empty stretch began, or None while the list has anything in it.

    A list with items stops the clock, so no card ages a calm its own rows contradict; a list that
    just emptied starts it; a list that was already empty keeps the instant it started at. So a
    missing figure on an empty list -- `held is None` -- can only mean this is the first fold that
    could say the list was empty, which is where this board's knowledge of the quiet begins. That is
    the whole of its honesty: the age measures the watch, not the stack's history.
    """
    if not empty_now:
        return None
    return held if held is not None else at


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
        #: silence belongs to. See :meth:`sight`.
        self.readings: dict[str, Reading] = {}
        self.missing: dict[str, tuple[str, ...]] = {}
        #: When this board began polling, on its own clock. Some sources are allowed a grace period
        #: before their silence is treated as a loss, and that has to be measured from something the
        #: board owns rather than from a wall clock the test suite advances by hand.
        self.started_at = clock()

    def sight(self, at: float) -> tuple[SourceSight, ...]:
        """What the board can see of every source it polls, recomputed whole on each fold.

        Derived from the last reading of *each* source, not from the one being folded, and rebuilt
        rather than merged. An earlier revision asked "what is wrong, given this reading" and merged
        the answer into the alarm list, so on a two-source board each poll cleared the other
        source's condition and re-raised it a second later; every re-raise reset the age the widget
        printed and an idle board never stopped repainting. Recomputing the whole list is
        idempotent, so the same poll twice changes nothing on screen.
        """
        return source_sight(tuple(self.readings.values()), self.missing, at=at,
                            since=self.started_at)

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
                alarms=merge_alarms(self.model.alarms, alarms_for(self.model), at=at),
                # Sight is refreshed even on a failed poll, because a source going quiet is exactly
                # when the other widgets need to be told their figures have no live input.
                sight=self.sight(at))
            self.renditions += 1
            return "paint"

        before = self.model
        folded, missing = fold_reading(self.model, reading)
        self.model = folded
        if missing:
            self.missing[reading.source] = missing

        self.model = self.model.merged(
            # `before.alarms`, not `self.model.alarms`: the proxy fold clears the alarms field on
            # its way out, so merging against the cleared list would reset every `first_seen` once a
            # second. That churn was never only a wrong age on the card -- an alarm whose identity
            # tuple differs each poll makes an unchanged board repaint forever, which is the
            # property `tests/test_ui_idle.py` exists to hold. Sight no longer travels through here
            # at all; it has its own field, which is what lets a missing input be shown as a gap in
            # the widget it belongs to instead of as a condition competing for the red tier.
            alarms=merge_alarms(before.alarms, alarms_for(self.model), at=at),
            sight=self.sight(at))
        # The two ages follow the lists they measure, and this is the only place that holds both
        # sides of the transition. They fold *after* the alarms on purpose: it is the list this poll
        # leaves on the model, not the list it arrived with, that starts or stops each clock. A
        # failed poll reaches neither of them -- an unanswered source changed no fact, so the
        # quiet neither began nor ended, and the card that prints the age gates on sight itself.
        self.model = self.model.merged(
            alarms_quiet_at=_quiet_since(not self.model.alarms, self.model.alarms_quiet_at, at),
            requests_idle_at=_quiet_since(self.model.idle, self.model.requests_idle_at, at))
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
