#!/usr/bin/env python3
"""Drive the board from a captured report, so the data path is demonstrated rather than asserted.

`--replay` takes a payload in the shape `tools/proxy_stats.py` writes, runs it through the same
parsers the live sources use, and paints the board from the resulting facts. It exists to answer a
question that unit tests cannot: whether the numbers on the screen are actually reachable from what
the stack already reports, end to end, with no fixture in the middle inventing them.

This is not a fake-live mode. The data is a snapshot, and the snapshot says so in its filename. What
is real is every line between the payload and the cells: `parse_pool`, `parse_lane`,
`parse_eviction`, `merge_facts`, `props_from_model`. If the proxy renames a counter, replay stops
showing it, which is precisely the behaviour the static mockup could not exhibit.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# .../tools/ui/replay.py -> parents[2] is the repository root, so parents[2]/"tools" is the
# directory `ui` is imported from. parents[1] would be tools/ itself and the import below
# would fail with "No module named ui", which is how this line first read.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from ui.model.dashboard import DashboardModel, PoolFacts  # noqa: E402
from ui.source import proxy as proxy_source  # noqa: E402


def model_from_report(payload: dict) -> tuple[DashboardModel, tuple[str, ...]]:
    """Decode one report into a model. Returns the model and any fields the report did not carry."""
    base = DashboardModel(pool=PoolFacts(budget=0, reserved=0), lanes={})
    return proxy_source.merge_facts(base, payload)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="replay")
    ap.add_argument("report", help="a payload written by tools/proxy_stats.py")
    ap.add_argument("--show-missing", action="store_true",
                    help="list expected fields the report did not contain")
    args = ap.parse_args(argv)

    payload = json.loads(Path(args.report).read_text(encoding="utf-8"))
    model, missing = model_from_report(payload)

    print(f"pool     {model.pool.reserved:,} / {model.pool.budget:,} "
          f"({model.pool.percentage:.1f}%)"
          + ("  [estimated]" if model.pool.estimated else ""))
    for name, lane in model.lanes.items():
        print(f"lane     {name:<9} active={lane.active} queued={lane.queued} "
              f"limit={lane.limit} reservation={lane.reservation:,}"
              + ("  exclusive" if lane.exclusive else ""))
    ev = model.images
    print(f"images   seen={ev.seen} evicted={ev.evicted} forced={ev.forced_rereads} "
          f"freed={ev.bytes_freed / 1e6:.1f} MB enabled={ev.enabled}")
    if model.services:
        summary = ", ".join(f"{s.name}={s.state}" for s in model.services)
        print(f"services {summary}")
    if args.show_missing:
        print("missing  " + (", ".join(missing) if missing else "nothing"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
