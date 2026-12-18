"""The board's outbound half of the boundary: asking the host to do something.

Everything else in this package reads. This writes, and only because the container has no other way
to reach the host: there is no socket out to the launcher, no bind the agent may write through, and
a published port would widen two unauthenticated endpoints to every process on the machine. So a
request is one appended line in a file on the container's tmpfs that ``tools/harness_snapshot.py``
drains with ``compose exec``, which is the same one-way door the snapshot arrives through, walked
the other way.

Three rules this module keeps:

**Ask, never assert.** A request is a record that the operator pressed a key, not a claim that
anything happened. The answer comes back separately, carrying the id this wrote, and until it does
the panel says the host has not answered. The board has no way to know whether the collector is even
running, and inventing that knowledge is how an interface starts lying.

**The set of things to ask for is closed here as well as there.** The collector refuses an unknown
action; refusing on the way out too means a typo costs a keypress rather than a round trip.
``tests/test_harness_snapshot.py`` asserts the two sets agree, because a list that can only be
checked by hand eventually is.

**A refused write is a sentence, not an exception.** A board that cannot ask is still a board: the
row says the request did not go, and the terminal the operator is holding stays drawn.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

#: What the board will offer to ask for. The host's own list is ``ALLOWED_ACTIONS`` in
#: ``tools/harness_snapshot.py``, and the test named in the module docstring is what ties them.
REQUESTABLE = frozenset({"drain", "cancel_drain", "keepawake", "module_restart", "logs"})


@dataclasses.dataclass(frozen=True)
class Request:
    """One thing the operator asked the host to do, as it was written out.

    `id` is the board's own sequence number rather than a uuid: the only promise it has to keep is
    that an answer can be matched to the request it answers within this process, and a counter makes
    a request file a person can read.
    """

    action: str
    id: str
    service: str = ""


class RequestChannel:
    """Append requests; read nothing. The answers arrive through the snapshot source."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._sequence = 0

    def ask(self, action: str, *, service: str = "") -> tuple[Request | None, str]:
        """Send one request: returns it, or None plus the reason nothing was written."""
        if action not in REQUESTABLE:
            return None, f"{action} is not something the host takes requests for"
        self._sequence += 1
        entry = Request(action=action, id=f"{self._sequence:04d}", service=service)
        try:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(dataclasses.asdict(entry)) + "\n")
        except OSError as exc:
            # The name of the failure, not its text: a path that refuses usually says the same thing
            # twice a second, and the row has about forty columns to say it in.
            return None, f"not sent: {type(exc).__name__}"
        return entry, ""


def answer_for(answers: Any, action: str, pending_id: str) -> Any:
    """The answer to *this* request, or None while the host has not produced one.

    Matching on the id rather than taking the newest answer for the action is the difference between
    "the host restarted it" and "the host restarted something, some time ago". A fresh request
    therefore shows the waiting row again even though last minute's verdict is still in the model.
    """
    if not pending_id:
        return None
    for row in answers or ():
        if getattr(row, "action", None) == action and getattr(row, "id", None) == pending_id:
            return row
    return None
