"""The board's facts, and the derivations a painter is allowed to ask for.

One rule does the work here: a painter receives this, and nothing ambient. Steps 1 through 4 removed
the fixtures from the painters' reach; this is what replaces them. `board.props_from_fixtures()` is
the shape this grew out of and will be reduced to a function that builds one of these from mock
data.

Fields are values, not strings. `reserved` is an int, and `percentage` is computed from it, so the
figure, its share of the pool and the colour that expresses its pressure are three readings of one
number rather than three numbers that can disagree (M2, M7).

Correlation is a first-class field. A request belongs to `Key(session, turn, sequence)`, which is
what makes conversation-scoped eviction statistics and "which lane is this waiting behind"
answerable at all. The operator's ruling was that the key must exist but must not be prominent, so
the model carries it and the view renders a short label derived from it -- a label is a presentation
of the key, not a substitute for it.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any


@dataclasses.dataclass(frozen=True)
class CorrelationKey:
    """Which session, which turn of it, which request within that turn."""

    session: str
    turn: int
    sequence: int = 0

    def label(self) -> str:
        """The short form the view shows. Six characters, enough to disambiguate, never the key."""
        return self.session[-4:]


@dataclasses.dataclass(frozen=True)
class LaneFacts:
    """One lane as policy describes it, plus what it is holding right now.

    `provider` and `counters` are carried because the drill-down has to answer "why is this
    waiting", and the answer is a counter name rather than a number: a lane blocked on a shared
    context budget is a different problem from one blocked on its own ceiling, and in the numbers
    alone the two look identical.
    """

    name: str
    alias: str
    model: str
    context: int
    max_input: int
    output_clamp: int
    reservation: int
    # After the required fields, because a defaulted field before an undefaulted one is a TypeError
    # at class creation. Positional construction elsewhere in the suite relies on the required
    # order, so they move here rather than the callers changing.
    provider: str = ""
    counters: tuple[str, ...] = ()
    active: int = 0
    queued: int = 0
    limit: int = 16
    exclusive: bool = False

    @property
    def worst_case(self) -> int:
        return self.max_input + self.output_clamp

    @property
    def busy(self) -> bool:
        return (self.active + self.queued) > 0


@dataclasses.dataclass(frozen=True)
class PoolFacts:
    """The shared in-flight allowance every lane reserves against.

    `budget` is a policy figure the proxy enforces, not a number the board may infer: the difference
    between "the pool is 92% full" as an accounting figure and as an estimate is what alarm rules
    turn on, so the model carries which one it is (M26).
    """

    budget: int
    reserved: int
    #: Zero, not a plausible default, for every limit here: a ceiling the proxy did not report has
    #: no number to show, and the cards omit the figure rather than printing one invented for it.
    concurrent_limit: int = 0
    estimated: bool = False
    #: The rolling output-token rate window the pool is *also* metered by, and what is committed to
    #: it right now. A separate allowance in a separate unit from `budget` -- that one counts tokens
    #: in flight, this one counts tokens per minute -- which is why it is two pairs of numbers
    #: on one card rather than one gauge. Zero means the plan declares no such counter, which
    #: the painter has to be able to tell apart from a window that is genuinely empty.
    rate_capacity: int = 0
    rate_used: int = 0
    #: The context counter's own tallies. `budget` and `reserved` above are the money figures; these
    #: are the queue behind them, and they come from the same gate so the meters beside the pool
    #: gauge cannot disagree with it. `subagent_limit` is the ceiling the tightest provider rule
    #: sets, and `exclusive_at` the price at which a request runs alone -- both policy figures the
    #: card states as numbers, so both are read rather than asserted.
    active: int = 0
    waiting: int = 0
    active_subagents: int = 0
    subagent_limit: int = 0
    exclusive_at: int = 0
    #: How many enforcement counters the lanes declare, and how many of those the proxy actually
    #: reported. The card prints them as "counters 2/2" because the pair is the fact: a board that
    #: printed only the number it read cannot tell the operator that a counter went missing, which
    #: is the one thing that would explain why a full-looking gauge is not full.
    counters_declared: int = 0
    counters_reported: int = 0

    @property
    def percentage(self) -> float:
        return (self.reserved / self.budget * 100.0) if self.budget else 0.0

    @property
    def headroom(self) -> int:
        return max(0, self.budget - self.reserved)


@dataclasses.dataclass(frozen=True)
class Sample:
    """One observation of the pool, taken at the instant a source answered.

    Samples are the board's own history, not the proxy's: `/healthz` reports what is true now, and a
    ten-minute plot cannot be recovered from a sequence of nows that nobody wrote down. Each one
    therefore carries the clock reading it was taken at, so the chart can place it on a *time* axis
    rather than assume polls were evenly spaced -- they are not, because a failing source backs off.

    `output_tokens` is the cumulative counter the proxy reported, kept alongside the rate derived
    from it so the next sample has something to difference against, and so a restart that resets the
    counter is visible as a reset rather than painted as a negative speed.
    """

    at: float
    reserved: int
    rate_used: int
    #: The cumulative token counter as reported, or None when the proxy does not name it. Kept
    #: rather than folded into the rate because the next sample has to difference against it, and a
    #: value that was never reported has no successor -- guessing zero here would both freeze the
    #: plot and then spike when the real counter first arrived.
    output_tokens: int | None
    #: Tokens per second across the interval that ended at `at`, or None when the interval cannot be
    #: measured. A chart draws None as blank, which is the truth about a plan with no token source;
    #: a zero would be a reading.
    tokens_per_second: float | None


#: The board records one sample per plotted column, not one per poll. Polling faster cannot show
#: anything: the ten-minute axis is drawn at 240 points, so a column is 2.5 s wide, and at 160x48
#: the plot itself is ~40 cells, which averages ~15 s of samples into one painted pixel row. Two and
#: a half seconds is therefore the finest cadence the graph can express, and keeping samples at that
#: spacing is what lets `apply` answer `none` -- and paint nothing -- between them (M10's rule that
#: an interval must state its reason, M5's that a tick is not a change).
SAMPLE_DT = 2.5
#: One window's worth: 240 columns at that spacing is the axis's own ten minutes, exactly. The model
#: deliberately holds no more than the chart can plot, because the window the axis claims is the
#: chart's business (it is restated as `SERIES_WINDOW` beside the marks it has to agree with) and a
#: second, longer memory in the model would be a second answer to "over what span?".
SAMPLE_LIMIT = 240


@dataclasses.dataclass(frozen=True)
class InFlight:
    key: CorrelationKey
    lane: str
    state: str                      # waiting | admitted | streaming | retrying
    started: float
    bytes_in: int = 0
    tokens_est: int = 0
    tokens_out: int = 0
    first_token: float | None = None
    retries: int = 0
    rate_wait: float = 0.0
    permit_wait: float = 0.0
    prompt_digest: str = ""
    # What the drill-down answers when the top-level row's age alone does not explain a stall.
    # These are all facts the proxy observed about the current attempt, carried rather than
    # re-derived, because the board has no way to infer that a request was refused a permit
    # because it ran alone from anything else on screen.
    request_id: str = ""
    status: int | None = None
    failure: str | None = None
    stalled: bool = False
    runs_alone: bool = False
    recovery_id: str = ""
    prompt_chars: int = 0
    #: What this request was actually charged against the shared pool, which is its own estimate
    #: plus its output clamp capped by the lane's worst case -- not the lane's worst case. Carried
    #: because the per-lane figure the LANES meter wants is only reachable by summing these, and a
    #: board that reads `LaneFacts.reservation` instead would show every lane maxed out.
    reservation: int = 0

    def age(self, now: float) -> float:
        return max(0.0, now - self.started)


@dataclasses.dataclass(frozen=True)
class EvictionFacts:
    """Image-trimming counters, scoped to a conversation rather than to the process.

    Scoped deliberately: an operator asking "what did context reduction cost this session" means the
    session they are looking at, and process-lifetime totals mix conversations that happen to share
    a container (M9's note on correlation).
    """

    seen: int = 0
    pending: int = 0
    evicted: int = 0
    forced_rereads: int = 0
    bytes_freed: int = 0
    enabled: bool = True

    @property
    def active(self) -> bool:
        return self.enabled and self.seen > 0


@dataclasses.dataclass(frozen=True)
class ServiceFacts:
    """One thing the operator launched, and whether it is doing what it was asked to do.

    `degraded` is its own state rather than a synonym for failure, because the summary the board
    shows is "working / failing" and a container still passing its first healthcheck is neither.
    Folding them together either flashes red during every normal boot or hides a service that is
    genuinely wedged; keeping them apart lets the count say three things honestly.
    """

    name: str
    state: str                      # ok | degraded | failed | unknown
    since: float = 0.0
    detail: str = ""
    #: Which source reported this service. Needed because a merge that only replaces by name can
    #: never *remove* one: a container deleted from the plan would keep its last-known-healthy row
    #: on the board for the rest of the session, which is the specific lie a health summary exists
    #: not to tell. Each source replaces the whole set it owns and leaves its neighbours'.
    origin: str = ""

    @property
    def failed(self) -> bool:
        return self.state == "failed"

    @property
    def working(self) -> bool:
        return self.state == "ok"

    @property
    def unhealthy(self) -> bool:
        """Deprecated alias kept for the summary call sites: failed only, never merely degraded."""
        return self.failed


@dataclasses.dataclass(frozen=True)
class Alarm:
    """Something true that needs the operator, and does not stop being true when looked at."""

    alarm_id: str
    severity: str                   # info | warn | alarm
    text: str
    first_seen: float
    #: What the card calls this condition, in the few words a row has room for. Kept separate from
    #: the id because `pool-almost-gone` is a key and "pool nearly gone" is a sentence, and a widget
    #: that builds its own prose out of an identifier is one rename away from showing the operator
    #: a field name.
    label: str = ""
    #: A compact restatement of `text`, for the width a card cannot give a sentence. Rules are
    #: written at reading length and the ALARMS card is 26 columns wide at the board's support
    #: floor, so without a second phrasing the evidence is clipped mid-word -- `no counter on this
    #: board is com`. Empty means the rule has one phrasing and the card clips it, which is a defect
    #: in the rule.
    short: str = ""
    count: int = 1
    acknowledged: bool = False

    @property
    def outstanding(self) -> bool:
        return self.severity == "alarm" and not self.acknowledged


@dataclasses.dataclass(frozen=True)
class Event:
    """A timestamped line. Deliberately not an `Alarm`: no one owes it an acknowledgement (M21)."""

    at: float
    kind: str
    text: str
    severity: str = "info"


@dataclasses.dataclass(frozen=True)
class SessionFacts:
    """What this launch is: not metrics, but the things the operator reads off the board once."""

    token: str
    instance_id: str
    workspace: str
    agent_lane: str
    #: The full authenticated URL Kimi advertised, token fragment included. Kept beside the token
    #: rather than rebuilt at paint time so the header shows exactly the string the browser opener
    #: used, and a change to how the URL is assembled cannot silently change what is displayed.
    url: str = ""
    #: Three states, because absence and "no" are different sentences. None means nobody reported it
    #: -- which is every board whose launcher has not handed the keep-awake state to the collector
    #: -- and the header says nothing. False is a reported no, and the header says so rather than
    #: leaving the operator to read a gap as consent.
    keepawake: bool | None = None
    drain: bool = False
    platform: str = ""
    host_memory: str = ""
    host_disk: str = ""
    #: How long the stack has been up, as the launcher measured it. None until something reports it:
    #: the board's own clock started when the board started, and presenting that as the session's
    #: uptime would be a number that is wrong in a way nobody can see.
    uptime_seconds: float | None = None


@dataclasses.dataclass(frozen=True)
class SourceSight:
    """Whether the board can still see one source -- the board's condition, not the stack's.

    This existed as an `Alarm` and it should not have been one. "The proxy is not answering" and
    "the in-flight allowance is 91% reserved" are different kinds of statement: the second is
    something wrong with your workload, and the first is a reason to distrust the number in the
    second. Putting them in one list meant a missing input consumed the red tier, so the severity
    the operator acts on was competing with a state of the interface, and a board that could not see
    anything still claimed there was nothing wrong with the stack -- which is the same page with the
    meanings reversed.

    So it is a fact on the model, consumed by the widgets whose figures depend on it: they say what
    they can no longer show, the ALARMS count stays a count of workload conditions, and the modal
    lists what the board is missing under a heading that does not say "alarm".

    `state` is `ok`, `stale` or `silent`; `incomplete` is carried in `missing` alongside any of
    them, because a source can answer and still not carry a field. `detail` is the internal reason,
    shown only where the operator went looking for it.
    """

    source: str
    state: str
    #: The noun an aggregate line uses -- "live figures", "stack status". Never derived from the
    #: source key, because `host` is not a symptom.
    noun: str = ""
    #: What a dependent widget says about itself, short enough to sit in a 26-column card beside the
    #: content it is qualifying: "no live figures".
    lost: str = ""
    #: The same loss in a full sentence, for the modal, where there is room to say what is affected.
    lost_long: str = ""
    #: How the modal says "old" for this source, since a proxy answer and a container list age
    #: differently in the operator's head: "last answered" against "last refreshed".
    aged: str = "last answered"
    #: Two or three words for the affected card's title strip: "no data", "45s old". A marker rather
    #: than a sentence because one lost source feeds four cards, and a sentence repeated four times
    #: on one screen reads as a rendering fault. Built where the other phrasings are built so the
    #: card never has to invent vocabulary of its own.
    marker: str = ""
    #: Seconds since the reading this record describes was taken, measured at the fold. A source
    #: that did not answer reads 0, because the age of an attempt is not the age of an answer, and
    #: the board has no record of when the last good one landed.
    age_seconds: float = 0.0
    detail: str = ""
    missing: tuple[str, ...] = ()

    @property
    def degraded(self) -> bool:
        """Anything short of a fresh, complete answer."""
        return self.state != "ok" or bool(self.missing)


@dataclasses.dataclass(frozen=True)
class HostAction:
    """The host's answer to one action the operator asked for.

    A type rather than the collector's mapping, because the model is the board's cache key and a
    dict inside it would make that unhashable -- and because naming the fields is what turns `ok:
    false` plus some word the host invented into something a view can branch on and a test can
    assert. Unknown keys in the payload are ignored rather than kept, so a collector field the board
    has not adopted yet cannot reach the screen.
    """

    action: str
    #: The id the board put on the request. Matching an answer to the request it answers is what
    #: tells a fresh "waiting for the host" apart from last minute's verdict.
    id: str = ""
    ok: bool = False
    error: str = ""
    service: str = ""
    lines: tuple[str, ...] = ()

    @classmethod
    def from_report(cls, row: Any) -> "HostAction | None":
        """One entry of the collector's `actions` list, or None when it names nothing.

        An answer with no action is dropped rather than defaulted: it could not be matched to a
        request, and a panel that showed it would be attributing words to an action nobody took.
        """
        if not isinstance(row, dict) or not row.get("action"):
            return None
        lines = row.get("lines")
        return cls(action=str(row["action"]), id=str(row.get("id") or ""),
                   ok=bool(row.get("ok")), error=str(row.get("error") or ""),
                   service=str(row.get("service") or ""),
                   lines=tuple(str(line) for line in lines) if isinstance(lines, list) else ())


@dataclasses.dataclass(frozen=True)
class DashboardModel:
    """Everything the board can show, in one immutable value.

    Frozen with tuple members rather than lists so that a model can be a cache key. That is not
    incidental: step 4b's retained surfaces are only sound because "same props" means "same pixels",
    and it cannot mean that if the props are mutable (M1).
    """

    pool: PoolFacts
    lanes: Mapping[str, LaneFacts]
    requests: tuple[InFlight, ...] = ()
    waiting: tuple[CorrelationKey, ...] = ()
    images: EvictionFacts = dataclasses.field(default_factory=EvictionFacts)
    services: tuple[ServiceFacts, ...] = ()
    alarms: tuple[Alarm, ...] = ()
    events: tuple[Event, ...] = ()
    modules: Mapping[str, Mapping[str, Any]] = dataclasses.field(default_factory=dict)
    session: SessionFacts | None = None
    totals: Mapping[str, int] = dataclasses.field(default_factory=dict)
    #: The proxy's own `stats` block, passed through with its names intact. It is a report of
    #: counters, not board state, and the card that shows "rate waits 12" shows the proxy's number
    #: for that phrase -- copying it here rather than picking out three fields keeps a renamed
    #: counter visible as a missing one instead of quietly becoming a zero (M26).
    stats: Mapping[str, int] = dataclasses.field(default_factory=dict)
    latency: Mapping[str, float] = dataclasses.field(default_factory=dict)
    #: The host's answers to actions the board asked for, one per action, newest wins. Retained
    #: across polls rather than cleared by them, because the collector reports an answer only in the
    #: cycle that drained the request and absence is not a retraction.
    host_actions: tuple = ()
    #: The board's own sight, one record per source it has polled, derived by the fold rather than
    #: reported by anything. Healthy sources are included: a list of problems cannot tell "this
    #: figure is current" from "this figure is old" from "there is no figure", and the widgets that
    #: mark their own titles have to be able to tell those three apart. A source missing from this
    #: tuple was never polled at all, which is a fourth state and also not a reassurance.
    sight: tuple = ()
    #: The board's own recent history, oldest first. Appended by the fold, never by a source: a
    #: source answers "what is true", and only the loop knows *when* it last asked.
    samples: tuple[Sample, ...] = ()
    #: When the current empty stretch of two lists began, on the board's own watch:
    #: `alarms_quiet_at` is the instant `alarms` last went to nothing, `requests_idle_at` the
    #: instant the lanes last went idle. Both are None while the thing they count is not empty, and
    #: None until a fold has actually had an answer to fold -- because "waiting for the first poll"
    #: is not the same claim as "quiet" (see :func:`empty`). The age each one buys is therefore
    #: bounded by what this board has seen, which is the only bound it can honestly state: a board
    #: that opened twenty seconds ago says "quiet for 20s" and not "all was well before me".
    alarms_quiet_at: float | None = None
    requests_idle_at: float | None = None

    # -- derivations the view is allowed to ask for ------------------------------------
    @property
    def active_count(self) -> int:
        return len(self.requests)

    @property
    def idle(self) -> bool:
        return not self.requests and not self.waiting

    @property
    def healthy_services(self) -> int:
        return sum(1 for s in self.services if s.working)

    @property
    def degraded_services(self) -> int:
        return sum(1 for s in self.services if s.state == "degraded")

    @property
    def failing_services(self) -> int:
        return sum(1 for s in self.services if s.failed)

    @property
    def outstanding_alarms(self) -> tuple[Alarm, ...]:
        return tuple(a for a in self.alarms if a.outstanding)

    def lane_held(self) -> Mapping[str, int]:
        """Tokens each lane is holding right now, summed from the requests that hold them.

        Derived rather than stored, like `by_conversation`, so it cannot disagree with the table it
        is a view of: there is no per-lane reservation figure anywhere in the proxy's reply, because
        three lanes share one counter and only the request rows know which lane they arrived on.

        Requests in `waiting` are excluded. A queued request has *asked* for a permit and not been
        given one, so its price is not against the pool yet -- counting it would report capacity
        reserved that no generation is using, and the lane meters would disagree with the pool
        gauge beside them.
        """
        held: dict[str, int] = {}
        for row in self.requests:
            if row.state in ("admitted", "streaming"):
                held[row.lane] = held.get(row.lane, 0) + row.reservation
        return held

    def lane(self, name: str) -> LaneFacts | None:
        return self.lanes.get(name)

    def by_conversation(self) -> Mapping[CorrelationKey, tuple[InFlight, ...]]:
        """Requests grouped so the board can say what one conversation is costing.

        Grouped by the whole key's session rather than by turn: the operator's question is "this
        conversation", and the turn is how a request is found inside it.
        """
        grouped: dict[str, list[InFlight]] = {}
        for req in self.requests:
            grouped.setdefault(req.key.session, []).append(req)
        return {next(iter(items)).key: tuple(items) for items in grouped.values()}

    def merged(self, **changes: Any) -> DashboardModel:
        """A copy with fields replaced. The only sanctioned way a message mutates the model."""
        return dataclasses.replace(self, **changes)


def empty() -> DashboardModel:
    """A model the board can paint before a single source has answered.

    Required rather than convenient: the dashboard opens the moment setup finishes and must show an
    honest idle state rather than crash on missing data -- and "waiting for the first poll" is a
    different claim from "idle", which is why `services` is empty rather than optimistically
    healthy.
    """
    return DashboardModel(pool=PoolFacts(budget=0, reserved=0), lanes={})


def merge_services(
    existing: tuple[ServiceFacts, ...], incoming: tuple[ServiceFacts, ...], *,
    origin: str = ""
) -> tuple[ServiceFacts, ...]:
    """Replace one source's services wholesale, keeping the order they were first seen in.

    Two sources report services -- Compose names the containers, the proxy names the policy and any
    local engine -- so a merge must be per-source or a board polling both on a timer accumulates a
    fresh copy of every entry on every pass.

    It replaces rather than updates-by-name for the other half of the same reason: the *absence* of
    a service from a source's latest answer is a fact about that service. A container dropped from
    the plan stops appearing in `compose ps`, and an update-only merge would keep showing its
    last-known-healthy row on the board indefinitely. Within one source, "not reported this time"
    means gone -- which is why `origin` is a parameter and not inferred from the rows. An empty
    answer still has to say who gave it, or "compose reported no containers" and "compose did not
    answer" collapse into the same call, and the first would have to be treated as the second.
    """
    replaced = {origin} if origin else {item.origin for item in incoming if item.origin}
    merged: dict[str, ServiceFacts] = {
        item.name: item for item in existing if item.origin not in replaced}
    for item in incoming:
        merged[item.name] = item
    return tuple(merged.values())
