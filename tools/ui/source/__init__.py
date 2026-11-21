"""Pull adapters: the only place the engine touches the running stack.

Each module here turns something external into `ui.model` facts, and nothing in this package knows
what a cell is. That direction is what makes the board testable without a stack: the adapters are
pure
functions of a payload, and the payloads are captured fixtures.

The transport is the harness's existing one. `compose_hygiene.py` confines every published port to
loopback and forbids extra binds, and the proxy's port is deliberately *not* published at all -- its
health endpoint is reachable from the agent container, which is why that endpoint redacts the host
log
directory. So the board does not open a new path into the network. It reuses the pattern the service
check already uses: run a short-lived probe inside the network with `compose exec -T`, have it
write a
report, copy that out, and read it. See `docs/dashboard-architecture.md` §4.

Nothing here imports aiohttp. The proxy may; this runs on the operator's host with whatever the
container's Python has (M27).
"""

from __future__ import annotations
