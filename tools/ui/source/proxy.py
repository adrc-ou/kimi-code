#!/usr/bin/env python3
"""Turn a proxy report into board facts.

Pure by construction: `parse()` takes a decoded payload and returns facts, so the whole path from
policy JSON to on-screen number is testable with a captured fixture and needs no running stack. That
matters more here than it would elsewhere -- this data drives the alarms, so a misread field is not
a cosmetic bug but a wrong claim about the operator's allowance.

Two rules that come straight from M26. Estimates are kept honest by carrying the flag rather than by
marking the display: `PoolFacts.estimated` says whether the reservation came from accounting or from
a character-derived guess, and the *docs* explain the difference, because arcane suffixes on a dense
display tax everyone to inform nobody who will read the footnote. And a missing field is recorded as
missing rather than defaulted to zero -- "0 refusals" and "we did not get the refusals counter" are
different statements, and only one of them is safe to show in red.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ui.model.dashboard import (
    DashboardModel,
    EvictionFacts,
    LaneFacts,
    PoolFacts,
    ServiceFacts,
    merge_services,
)
from ui.source.base import Reading, Source, as_int
from ui.source.inflight import parse_inflight


class ProxySource(Source):
    """The file-backed half of the proxy read: a report `tools/proxy_stats.py` wrote.

    The live board no longer uses this -- it calls the same `collect()` in-network, one source per
    second, with no writer to wait on (`board.sources.NetworkProxySource`). This remains the path
    that answers the *same* question out of a file, which is what makes `--replay` and `--live
    REPORT` exercise the real fold against a captured session instead of a second, weaker code path.
    Both carry `name = "proxy"` so the fold cannot tell them apart, and that is the point.
    """

    name = "proxy"
    interval = 1.0
    reason = ("one second keeps the counters legible as counters while bounding how late the board "
              "is; faster makes the numbers unreadable and slower makes a stall look like idleness")

    def __init__(self, report_path: Path | str, *, interval: float | None = None) -> None:
        super().__init__(interval=interval)
        self.path = Path(report_path)

    def read(self) -> Reading:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return Reading(source=self.name, ok=False, error="no report yet")
        except (OSError, ValueError) as exc:
            return Reading(source=self.name, ok=False, error=f"{type(exc).__name__}: {exc}")
        if not isinstance(payload, dict):
            return Reading(source=self.name, ok=False, error="report is not an object")
        if not payload.get("ok", True):
            return Reading(source=self.name, ok=False, error=str(payload.get("error", "refused")))
        return Reading(source=self.name, ok=True, value=payload)


def counters_of(payload: Mapping[str, Any], family: str) -> dict[str, dict[str, Any]]:
    """Every enforcement counter of one family, keyed by its counter id.

    A counter id is `<family>:<subject>`, so the family is readable without knowing any model's
    name. Everything the board shows about capacity comes through here, which is the point: the
    proxy nests its tallies per counter, and a reader that looks for `active:long` at the top level
    of that object finds nothing and reports an idle system with a straight face.
    """
    counters = payload.get("counters") or {}
    return {
        str(key): value
        for key, value in counters.items()
        if isinstance(value, Mapping) and str(key).split(":", 1)[0] == family
    }


def pool_gate(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The context counter every lane reserves against, which is what "the pool" means.

    Chosen by agreement rather than by position: a lane declares the counter ids it is charged to,
    and the one all lanes name is the allowance they share. When no single context counter is common
    to every lane, the plan has more than one pool and the board has one gauge -- the widest is
    shown, which under-reports how full the headline figure is rather than borrowing another
    allowance's arithmetic and over-reporting it. A second plan with a second pool needs a second
    card, and that is a design change, not a rename.
    """
    gates = counters_of(payload, "context")
    if not gates:
        return {}
    shared: set[str] | None = None
    for raw in (payload.get("lanes") or {}).values():
        if not isinstance(raw, Mapping):
            continue
        declared = set(str(name) for name in (raw.get("counters") or ())) & set(gates)
        shared = declared if shared is None else shared & declared
    if shared:
        return gates[sorted(shared)[0]]
    return gates[sorted(gates)[0]]


def gate_for(raw: Mapping[str, Any], gates: Mapping[str, Mapping[str, Any]]) -> Mapping[str, Any]:
    """The context counter one lane is charged to, by the id that lane declares."""
    for key in raw.get("counters") or ():
        if key in gates:
            return gates[key]
    return {}


def parse_lane(
    name: str,
    raw: Mapping[str, Any],
    gate: Mapping[str, Any],
    activity: tuple[int, int] = (0, 0),
) -> LaneFacts:
    """One lane as policy describes it, plus what it is holding right now.

    The activity pair does not come from `gate`. A gate tallies `active`, `active_primary` and
    `active_subagents` per counter, and three lanes share the one counter, so the snapshot cannot
    answer "how many long requests are running" at any depth -- only the in-flight registry knows
    which lane a request arrived on. Reading the gate's `active` as a lane's would have been the
    same mistake in a shape that looks plausible.

    What the gate *does* answer is the lane's ceiling, and `request_limit` is the counter's own
    published number rather than a default the board asserts when nobody says otherwise.
    """
    active, queued = activity
    return LaneFacts(
        name=name,
        alias=str(raw.get("alias", name)),
        model=str(raw.get("model", "")),
        provider=str(raw.get("provider", "")),
        context=as_int(raw.get("context")),
        max_input=as_int(raw.get("max_input")),
        output_clamp=as_int(raw.get("output_clamp")),
        reservation=as_int(raw.get("reservation")),
        active=active,
        queued=queued,
        limit=as_int(gate.get("request_limit")),
        exclusive=bool(raw.get("exclusive")),
        counters=tuple(str(key) for key in (raw.get("counters") or ())),
    )


def rate_ledger(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The output-token rate window behind the pool, or `{}` when the plan has none.

    Picked by unit rather than by counter id: the id names a credential and a model, both of which
    change when the operator re-points a lane, while `out/min` on the card is a claim about tokens
    per minute whatever mints them. A plan that meters requests or input tokens instead gets an
    empty answer, and the card shows no rate meter rather than borrowing another unit's number.
    """
    for key in sorted((payload.get("rates") or {})):
        raw = (payload.get("rates") or {})[key]
        if str(key).startswith("rate:") and isinstance(raw, Mapping) \
                and raw.get("unit") == "output_tokens":
            return dict(raw)
    return {}


def counter_tally(payload: Mapping[str, Any]) -> tuple[int, int]:
    """How many enforcement counters the lanes name, and how many of those answered.

    Counted from the lanes' own declarations rather than from the snapshot's length, because the
    snapshot can only report what exists. A counter the plan declares and `/healthz` omits is the
    failure this pair exists to show, and it is invisible to a card that prints one number.
    """
    declared: set[str] = set()
    for raw in (payload.get("lanes") or {}).values():
        if isinstance(raw, Mapping):
            declared.update(str(key) for key in (raw.get("counters") or ()))
    seen = set(payload.get("counters") or {}) | set(payload.get("rates") or {})
    return len(declared), len(declared & seen)


def parse_pool(payload: Mapping[str, Any]) -> PoolFacts:
    """The shared in-flight allowance, and the rate window it is metered beside.

    The budget comes from the context counter's `context_budget`, not from any lane's window:
    three lanes reserve against one pool, and reading the widest window as the budget would
    understate how full it is by more than half.

    `estimated` is left false here because no counter reports it. Whether the reservation in force
    is an accounting fact or a character-derived guess is a property of the requests currently
    holding it, so `merge_facts` sets it once the request table is known -- see that function.
    """
    gate = pool_gate(payload)
    ledger = rate_ledger(payload)
    declared, reported = counter_tally(payload)
    return PoolFacts(
        budget=as_int(gate.get("context_budget")),
        reserved=as_int(gate.get("reserved_context")),
        estimated=False,
        concurrent_limit=as_int(gate.get("request_limit")),
        rate_capacity=as_int(ledger.get("capacity")),
        rate_used=as_int(ledger.get("committed")),
        active=as_int(gate.get("active")),
        waiting=as_int(gate.get("waiting_primary")),
        active_subagents=as_int(gate.get("active_subagents")),
        subagent_limit=as_int(gate.get("subagent_limit")),
        exclusive_at=as_int(gate.get("exclusive_at")),
        counters_declared=declared,
        counters_reported=reported,
    )


def parse_eviction(payload: dict[str, Any]) -> EvictionFacts:
    """Image-trimming counters. Only meaningful when the feature is on, which is also reported."""
    stats = payload.get("stats") or {}
    config = payload.get("image_eviction") or {}
    return EvictionFacts(
        seen=as_int(stats.get("images_seen")),
        pending=as_int(stats.get("images_pending")),
        evicted=as_int(stats.get("images_evicted")),
        forced_rereads=as_int(stats.get("images_forced")),
        bytes_freed=as_int(stats.get("image_bytes_freed")),
        enabled=bool(config.get("enabled", True)),
    )


def parse_services(payload: dict[str, Any]) -> tuple[ServiceFacts, ...]:
    """Recovery and fatal-engine state, as services the operator can see go wrong."""
    out: list[ServiceFacts] = []
    recovery = payload.get("recovery") or {}
    if recovery:
        state = "ok"
        if recovery.get("drift") or recovery.get("fatal"):
            state = "failed"
        elif recovery.get("reloading") or recovery.get("backoff"):
            state = "degraded"
        out.append(ServiceFacts(name="policy", state=state, detail=str(recovery.get("reason", "")),
                                origin="proxy"))
    for engine_id, engine in sorted((payload.get("engines") or {}).items()):
        if not isinstance(engine, dict):
            continue
        status = str(engine.get("validation_status") or engine.get("status") or "unknown")
        out.append(ServiceFacts(name=f"engine:{engine_id}",
                                state="ok" if status in {"ready", "valid", "verified"}
                                else "failed" if status in {"failed", "fatal"} else "unknown",
                                detail=status, origin="proxy"))
    return tuple(out)


def merge_facts(base: DashboardModel, payload: dict[str, Any]
              ) -> tuple[DashboardModel, tuple[str, ...]]:
    """Fold one report into the model, leaving fields the report does not carry untouched.

    Merge rather than replace: the board's model also holds what no proxy endpoint knows -- the
    session facts the launcher wrote, the services Compose reported, the modules' own surfaces --
    and wholesale replacement would erase whichever source did not answer this poll, so the board
    would flicker between two states depending on which file was read last.

    Returns the model *and* the expected fields the payload did not carry. The second value is why
    the signature is a tuple: a caller that ignores it is choosing to render a board where a missing
    counter and a counter that really is zero look the same (M26).
    """
    lanes_raw = payload.get("lanes") or {}
    missing = list(str(name) for name in (payload.get("missing") or ()))

    table = parse_inflight(payload)
    if not table.known:
        # The rows stay as they were rather than clearing to an empty table. An empty table is the
        # board saying "nothing is in flight", which is a different and less true statement than
        # "the proxy stopped telling us"; the last known rows keep aging on the reader's own clock,
        # so a stalled view announces itself instead of posing as an idle one.
        missing.append("inflight")
        requests, totals = base.requests, base.totals
    else:
        requests = table.rows
        totals = table.totals.as_mapping()
        missing.extend(table.missing)

    # Counted from the rows rather than read from a counter, because the counter is shared and the
    # lane is not. When the table is unavailable these are the same stale rows the card will draw,
    # so the gauge and the table disagree with each other in exactly the same direction instead of
    # one of them silently refreshing to zero.
    activity = lane_activity(requests)
    gates = counters_of(payload, "context")
    lanes = {name: parse_lane(name, raw, gate_for(raw, gates), activity.get(name, (0, 0)))
             for name, raw in sorted(lanes_raw.items()) if isinstance(raw, Mapping)}

    pool = parse_pool(payload)
    gate = pool_gate(payload)
    if gate:
        # Key-level absence, not just field-level: `parse_pool` reads `context_budget` and
        # `reserved_context` out of the one counter every lane shares, and a payload whose counter
        # has lost either name yields a budget of 0 -- which the card then paints as an empty
        # pool in calm colours, the one reading of a full allowance that is safe to be wrong
        # about. A renamed key has to reach the operator as a rename, the same way a missing
        # block already does.
        for name in ("context_budget", "reserved_context"):
            if name not in gate:
                missing.append(f"counters.{name}")
    if requests:
        # A reservation is priced from a character-derived estimate on every remote lane and from
        # the engine's own count on a local one, and the difference is invisible in the number.
        # Whether the pool's fill is measured or guessed is therefore a property of what is in it
        # right now, which is why it is settled here and not inside `parse_pool`.
        pool = dataclasses.replace(
            pool,
            estimated=any("engine_id" not in (lanes_raw.get(row.lane) or {}) for row in requests),
        )

    return base.merged(
        pool=pool,
        lanes=lanes or base.lanes,
        images=parse_eviction(payload),
        services=merge_services(base.services, parse_services(payload), origin="proxy"),
        alarms=base.alarms,
        requests=requests,
        waiting=tuple(row.key for row in requests if row.state == "waiting"),
        totals=totals,
        stats=(dict(payload["stats"]) if isinstance(payload.get("stats"), Mapping)
               else base.stats),
        latency=base.latency,
    ), tuple(missing)


def lane_activity(requests) -> dict[str, tuple[int, int]]:
    """How many of a lane's requests hold capacity, and how many are still queued for it.

    Admitted and streaming are the two states in which a request is holding a permit, so they are
    `active`; waiting and retrying are both a request that wants one it does not have, so they are
    `queued`. `unknown` counts as queued: a state this board has no word for is a request whose
    permit it cannot see, and guessing either way would put a number on the gauge that the table
    below it does not support.
    """
    held = {"admitted", "streaming"}
    tally: dict[str, list[int]] = {}
    for row in requests:
        active, _queued = tally.setdefault(row.lane, [0, 0])
        if row.state in held:
            tally[row.lane][0] += 1
        else:
            tally[row.lane][1] += 1
    return {lane: (counts[0], counts[1]) for lane, counts in tally.items()}


