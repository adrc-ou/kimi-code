"""Sources the board polls for itself, in the network it runs in.

The board runs inside the agent container, which is attached to the proxy's network while the proxy
itself is published nowhere. That is not a limitation to route around -- it is the reason the board
can read `/healthz` and `/inflight` directly, at the cadence it wants, with no port opened and no
file passed across a boundary:

    `docker compose` exposes no proxy port because `tools/compose_hygiene.py` forbids it, and the
    two endpoints answer inside the network by design (architecture doc, §10 item 2). Anything
    in that network can ask; nothing outside it can.

So this module holds the one source that needs no launcher cooperation. Everything the container
*cannot* see -- container states, Kimi's ready banner, host keep-awake -- arrives from the host
through the snapshot collector instead, and that split is the whole architecture of the boundary.

`NetworkProxySource` deliberately calls the same `collect()` the standalone probe runs, rather than
re-implementing the fetch: one definition of which fields the board expects, of what "the proxy
refused" means, and of the report shape the parsers were written against. A second implementation
here would be a second vocabulary to keep in step, and the reason
`tests/fixtures/proxy_report_captured.json`
exists at all is that a hand-copied vocabulary once hid a field rename from every test in the suite.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ui.source.base import Reading, Source


class NetworkProxySource(Source):
    """Poll the proxy's two operator endpoints, in-network, on the board's own clock."""

    name = "proxy"
    interval = 1.0
    reason = ("one second keeps the counters legible as counters while bounding how late the board "
              "is; faster makes the numbers unreadable and slower makes a stall look like idleness")

    def __init__(self, collect: Any, url: str, *, interval: float | None = None,
                 token: str = "") -> None:
        """`collect` is ``proxy_stats.collect`` -- injected, not imported at the top of the module.

        The probe is a launcher script that happens to be importable, and this is an engine-side
        source: taking the callable keeps the dependency visible in the signature and lets a test
        hand in a scripted answer instead of a socket. `url` arrives with it rather than defaulting
        here, so one caller supplies both halves and the board cannot be pointed at one proxy while
        reading another's field list.
        """
        super().__init__(interval=interval)
        self.collect = collect
        self.url = url
        self.token = token

    def read(self) -> Reading:
        try:
            report = self.collect(self.url, self.token)
        except Exception as exc:                       # noqa: BLE001 - reported, never propagated
            # `collect` is written not to raise, and this is the belt rather than the braces: a
            # source that lets an exception out takes the loop down, and a board that dies on a bad
            # poll is a worse outcome than a board that says the poll failed.
            return Reading(source=self.name, ok=False, error=f"{type(exc).__name__}: {exc}")
        if not isinstance(report, dict):
            return Reading(source=self.name, ok=False, error="report is not an object")
        if not report.get("ok", True):
            return Reading(source=self.name, ok=False, error=str(report.get("error", "refused")))
        return Reading(source=self.name, ok=True, value=report)


class HostSnapshotSource(Source):
    """The host's own facts, delivered by ``tools/harness_snapshot.py`` into this container.

    Container states, the last service-check verdicts, and the session facts the banner holds are
    all things a container cannot ask about itself: the docker CLI is not in here by design, and
    Kimi's ready line goes to the host's terminal. So one file is the whole channel, and it is the
    reason the STACK card and the header have anything true to say at all.

    A missing file is a failure *with a name*. That is not pedantry: an absent snapshot and an empty
    one are different claims -- "the collector never ran" against "the plan has no containers" --
    and the board already refuses to collapse them anywhere else (see ``merge_services``'
    ``origin``).
    """

    name = "host"
    #: The collector writes on the launcher's cadence; reading faster would only re-serve the same
    #: bytes, and the fold already answers `none` when nothing moved, so a tighter interval costs a
    #: file open for no visible change. Kept above the collector's interval so a delivery in flight
    #: is never mistaken for a stale one.
    interval = 5.0
    reason = ("container facts change on the scale of a service starting, not of a second; the "
              "collector delivers on a ten-second cycle and reading sooner would only re-serve the "
              "same bytes")

    def __init__(self, path: Path | str, *, interval: float | None = None) -> None:
        super().__init__(interval=interval)
        self.path = Path(path)

    def read(self) -> Reading:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return Reading(source=self.name, ok=False, error="the host collector has not run yet")
        except (OSError, ValueError) as exc:
            return Reading(source=self.name, ok=False, error=f"{type(exc).__name__}: {exc}")
        if not isinstance(payload, dict):
            return Reading(source=self.name, ok=False, error="snapshot is not an object")
        return Reading(source=self.name, ok=True, value=payload)
