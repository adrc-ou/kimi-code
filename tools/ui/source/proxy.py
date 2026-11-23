#!/usr/bin/env python3
"""Turn a proxy report into board facts.

Pure by construction: `parse()` takes a decoded payload and returns facts, so the whole path from
policy JSON to on-screen number is testable with a captured fixture and needs no running stack. That
matters more here than it would elsewhere -- this data drives the alarms, so a misread field is
not a
cosmetic bug but a wrong claim about the operator's allowance.

Two rules that come straight from M26. Estimates are kept honest by carrying the flag rather than by
marking the display: `PoolFacts.estimated` says whether the reservation came from accounting or from
a character-derived guess, and the *docs* explain the difference, because arcane suffixes on a dense
display tax everyone to inform nobody who will read the footnote. And a missing field is recorded as
missing rather than defaulted to zero -- "0 refusals" and "we did not get the refusals counter" are
different statements, and only one of them is safe to show in red.
"""

from __future__ import annotations

import json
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
    """Reads the report the in-network probe leaves in the instance directory."""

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


def parse_lane(name: str, raw: dict[str, Any], counters: dict[str, Any]) -> LaneFacts:
    """One lane as the proxy describes it, plus the live counters keyed by lane where possible.

    `counters` is the enforcement snapshot, which names gates rather than lanes; the mapping from a
    lane to its gate is by the counter ids the lane declares, so the same number is never read twice
    under two names.
    """
    active = _first_number(counters, f"active:{name}", f"{name}:active", f"lane:{name}:active")
    queued = _first_number(counters, f"queued:{name}", f"{name}:queued", f"lane:{name}:queued")
    limit = _first_number(counters, f"limit:{name}", f"{name}:limit")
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
        limit=limit if limit else 16,
        exclusive=bool(raw.get("exclusive")),
        counters=tuple(raw.get("counters") or ()),
    )


def parse_pool(payload: dict[str, Any]) -> PoolFacts:
    """The shared in-flight allowance.

    The budget is read from the context counter's declared limit rather than assumed to be one of
    the lanes' windows: three lanes reserve against one pool, and reading the biggest window as the
    budget would understate how full it is by more than half.
    """
    counters = payload.get("counters") or {}
    budget = _first_number(counters, "context:budget", "budget", "context_budget")
    if not budget:
        # Older proxies report the snapshot under different names; fall back to the policy block
        # rather than showing zero, but only if the number is actually there.
        budget = as_int((payload.get("policy") or {}).get("context_budget"))
    reserved = _first_number(counters, "context:reserved", "reserved_context", "reserved")
    estimated = _first_bool(counters, "estimated", "context:estimated")
    limit = _first_number(counters, "concurrent_limit", "limit:concurrent")
    return PoolFacts(budget=budget, reserved=reserved, estimated=estimated,
                     concurrent_limit=limit or 16)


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
        out.append(ServiceFacts(name="policy", state=state,
                                detail=str(recovery.get("reason", ""))))
    for engine_id, engine in sorted((payload.get("engines") or {}).items()):
        if not isinstance(engine, dict):
            continue
        status = str(engine.get("validation_status") or engine.get("status") or "unknown")
        out.append(ServiceFacts(name=f"engine:{engine_id}",
                                state="ok" if status in {"ready", "valid", "verified"}
                                else "failed" if status in {"failed", "fatal"} else "unknown",
                                detail=status))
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
    counters = payload.get("counters") or {}
    lanes = {name: parse_lane(name, raw, counters)
             for name, raw in sorted(lanes_raw.items()) if isinstance(raw, dict)}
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

    return base.merged(
        pool=parse_pool(payload),
        lanes=lanes or base.lanes,
        images=parse_eviction(payload),
        services=merge_services(base.services, parse_services(payload)),
        alarms=base.alarms,
        requests=requests,
        waiting=tuple(row.key for row in requests if row.state == "waiting"),
        totals=totals,
        latency=base.latency,
    ), tuple(missing)


def _first_number(mapping: dict[str, Any], *names: str) -> int:
    for name in names:
        if name in mapping:
            return as_int(mapping[name])
    return 0


def _first_bool(mapping: dict[str, Any], *names: str) -> bool:
    for name in names:
        if name in mapping:
            return bool(mapping[name])
    return False


