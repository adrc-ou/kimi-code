#!/usr/bin/env python3
"""Read the proxy's live-request table into rows the board can show.

Split out of `ui.source.proxy` for the reason the manifesto gives for every split: the health
report answers "what is in force and how full is it", and this answers "which requests are the
ones filling it". They arrive from two endpoints, they age at different rates, and a board that
can state one while the other is unavailable has to be able to say so separately.

The proxy reports durations, never instants, because its monotonic clock and the board's do not
share an origin. Converting a duration into a local instant happens here, once, at the boundary --
which is also why `age()` on a row keeps counting upward after the last poll: a row that has gone
stale announces itself by aging rather than by looking normal.

One field is a judgement rather than a measurement, and is worth naming: the `session` half of a
row's correlation key is the proxy's label for the newest user prompt, not an identifier of a
Kimi session, because nothing in the request says which session sent it. It is stable across every
request of one turn and changes on the next prompt, which is enough to group a turn's traffic and
not enough to reconstruct a conversation. The `turn` half is that prompt's depth in the history, so
it increases monotonically and the two together order the rows without pretending to more.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

from ui.model.dashboard import CorrelationKey, InFlight
from ui.source.base import as_float, as_int, as_optional_int, now

#: The states the proxy emits. Anything else becomes `UNKNOWN` rather than the nearest known word,
#: because a row that reads `admitted` when the proxy meant something new would be the board
#: making a claim it has no evidence for (M26).
STATES = frozenset({"waiting", "admitted", "streaming", "retrying"})
UNKNOWN = "unknown"

#: The names every row must carry for the table to be worth drawing. The rest of the fields have
#: honest defaults -- an attempt that has not dispatched genuinely has no status -- but these four
#: are what a row *is*.
REQUIRED = ("id", "lane", "state", "age_seconds")


@dataclasses.dataclass(frozen=True)
class RequestTotals:
    """Lifetime counts for this proxy process, as the in-flight endpoint reports them.

    Only the names the endpoint actually carried are returned by `as_mapping`, and the rest are
    reported in `absent`. That is the whole reason this is a dataclass rather than a dict copy: a
    proxy older than the token tally prints "0 requests this session" if a missing key and an empty
    counter are the same thing, and the board would be stating a fact it never heard (M26).
    """

    admitted: int = 0
    retried: int = 0
    completed: int = 0
    failed: int = 0
    #: Cumulative output tokens, and how many attempts contributed an estimate to it because the
    #: gateway reported no usage for them. Both are totals rather than rates: see
    #: `InFlightRegistry`, which owns them.
    output_tokens: int = 0
    output_tokens_unmeasured: int = 0
    absent: tuple[str, ...] = ()

    NAMES = ("admitted", "retried", "completed", "failed", "output_tokens",
             "output_tokens_unmeasured")

    @classmethod
    def parse(cls, block: Any) -> RequestTotals:
        raw = block if isinstance(block, Mapping) else {}
        present = {name: as_int(raw.get(name)) for name in cls.NAMES if name in raw}
        return cls(absent=tuple(name for name in cls.NAMES if name not in raw), **present)

    def as_mapping(self) -> Mapping[str, int]:
        return {name: value for name, value in dataclasses.asdict(self).items()
                if name != "absent" and name not in self.absent}


@dataclasses.dataclass(frozen=True)
class InFlightTable:
    """One read of the live-request table, plus what the reader could not make of it.

    `unusable` is not the same as an empty `rows`: the first is "the proxy would not tell us", the
    second is "nothing is in flight". Folding them together is how a board ends up reporting a
    healthy idle stack through an outage.
    """

    rows: tuple[InFlight, ...] = ()
    totals: RequestTotals = dataclasses.field(default_factory=RequestTotals)
    missing: tuple[str, ...] = ()
    unusable: str = ""
    waiting: int = 0

    @property
    def known(self) -> bool:
        return not self.unusable

def parse_row(row: Any) -> tuple[InFlight | None, tuple[str, ...]]:
    """One row, and the required names it did not carry.

    A row missing something essential is dropped rather than drawn wrong: a table with four of
    five requests in it is a table an operator can still reason about, and one with a blank lane
    or a zero age on a request that has been queued for minutes is a table that misleads about
    the thing it exists to show.
    """
    if not isinstance(row, Mapping):
        return None, ("row is not an object",)
    absent = tuple(name for name in REQUIRED if name not in row)
    if absent:
        return None, absent

    state = str(row["state"])
    age = as_float(row["age_seconds"])
    header_ms = as_float(row.get("header_ms"))
    attempts = as_int(row.get("attempts"))
    return InFlight(
        key=CorrelationKey(
            session=str(row.get("prompt", "")),
            turn=as_int(row.get("depth")),
            sequence=attempts,
        ),
        lane=str(row["lane"]),
        state=state if state in STATES else UNKNOWN,
        started=now() - age,
        bytes_in=as_int(row.get("bytes_in")),
        tokens_est=as_int(row.get("estimate")),
        reservation=as_int(row.get("reservation")),
        tokens_out=as_int(row.get("output_tokens")),
        first_token=(now() - header_ms / 1000.0) if header_ms else None,
        retries=max(0, attempts - 1),
        rate_wait=as_float(row.get("rate_wait_ms")) / 1000.0,
        permit_wait=as_float(row.get("permit_wait_ms")) / 1000.0,
        prompt_digest=str(row.get("prompt", "")),
        request_id=str(row.get("id", "")),
        status=as_optional_int(row.get("status")),
        failure=(str(row["failure"]) if row.get("failure") else None),
        stalled=bool(row.get("stalled")),
        runs_alone=bool(row.get("runs_alone")),
        recovery_id=str(row.get("recovery", "")),
        prompt_chars=as_int(row.get("prompt_chars")),
    ), ()


def parse_inflight(payload: Mapping[str, Any]) -> InFlightTable:
    """Fold the report's `inflight` block into rows, totals, and a verdict on the read."""
    if "inflight" not in payload:
        return InFlightTable(missing=("inflight",), unusable="absent from report")
    block = payload["inflight"]
    if not isinstance(block, Mapping):
        return InFlightTable(missing=("inflight",), unusable="not an object")
    if block.get("error"):
        return InFlightTable(
            missing=("inflight",), unusable=str(block["error"]),
        )
    if "requests" not in block or "count" not in block:
        return InFlightTable(
            missing=tuple(name for name in ("requests", "count") if name not in block),
            unusable="incomplete",
        )

    rows: list[InFlight] = []
    missing: list[str] = []
    for entry in block["requests"]:
        row, absent = parse_row(entry)
        if row is not None:
            rows.append(row)
        else:
            # Named by what was absent, so a proxy that renames a field shows up as that rename in
            # the report rather than as a silently shorter table.
            missing.extend(f"inflight.{name}" for name in absent)

    count = as_int(block.get("count"))
    if count != len(rows):
        missing.append(f"inflight.count:{count}!={len(rows)}")

    totals = RequestTotals.parse(block.get("totals"))
    # A tally the endpoint never named is a different statement from one that read zero, and it has
    # to reach the board as absence: a proxy from before the token counter would otherwise be shown
    # as a session that admitted nothing and generated nothing.
    missing.extend(f"inflight.totals.{name}" for name in totals.absent)

    waiting = sum(1 for row in rows if row.state in {UNKNOWN, "waiting"})
    return InFlightTable(
        rows=tuple(rows),
        totals=totals,
        missing=tuple(missing),
        waiting=waiting,
    )
