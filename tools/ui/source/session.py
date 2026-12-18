#!/usr/bin/env python3
"""Who this session is: the URL Kimi announced, and the facts the launcher knows.

Three rules shape this module, and the second used to contradict the first.

**The URL is shown, not hidden.** An operator pasting a session into another window, or reading it
off a second monitor, needs the string in plain text. Masking it on a terminal that is already the
same trust boundary as the browser tab buys nothing and costs the operator a lookup every time.

**It is never written down.** `tools/open_kimi_browser.py` states the rule for the authenticated URL
-- capture the logs in memory, do not copy them into a new file or diagnostic -- and a long-lived
board that persisted what it parsed would breach that further than the one-shot browser opener ever
does. So the facts arrive through a `fetch` callback the launcher supplies, and nothing here takes a
path to write to. That is also what makes it testable: the banner text is the input.

**The second rule won, once the board moved inside the container.** Reading `compose logs` in memory
was only ever possible on the host, and the board now runs in the agent container, so the only way
to give it the token was to write it into a file that container can read -- persisting a credential
past the one process that needs it, which is the thing the rule exists to prevent. So the collector
hands over the URL with its fragment removed (`tools/harness_snapshot.py`), this module's `token_of`
stays exactly as it is for a host-side reader, and the board's footer names *where* the session is.
The full authenticated URL is still one command away on the host -- `docker compose logs
kimi-agent`, or the browser the launcher already opened -- which is the lookup worth paying for a
credential that stops being copied around.

The token is not re-read either way. Kimi mints it when the agent starts and the harness tears the
container down when the board exits, so a second read could only ever find a different session's
banner or nothing at all -- and showing a stale token as current is the failure mode worth designing
against. One read, then held.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable, Mapping
from typing import Any

from ui.model.dashboard import SessionFacts
from ui.source.base import Reading, Source


def token_of(url: str) -> str:
    """The bearer fragment of an authenticated URL, or an empty string.

    This module takes a *parsed* URL rather than Kimi's raw log text, and that seam is deliberate.
    The banner's parser -- which refuses a URL whose port, path, query, or userinfo is anything
    other than what Kimi prints -- lives in `tools/open_kimi_browser.py`, where it is already
    written, already tested, and already the gate the browser tab goes through. Importing it here
    would make the engine depend on a launcher script; importing it by its flat name would load a
    second copy whose module state a test could patch without this one noticing. So the launcher
    hands over the one URL it already vetted, and the board's job stays the part nobody else can
    do: hold it, and show it.
    """
    fragment = urllib.parse.urldefrag(url or "").fragment
    return fragment[len("token="):] if fragment.startswith("token=") else ""


class SessionSource(Source):
    """Reads Kimi's ready banner once and reports the session it describes.

    `fetch` is injected because getting the URL means `docker compose logs` on the host, which
    needs the launcher's compose arguments and its Docker -- neither of which this module should
    know about, and neither of which exists in a test. A no-argument callable returning the vetted
    URL, or an empty string while the agent has not started, is the whole contract.

    Polls once and then stops asking: the answer cannot change while the stack is up, and a source
    that keeps fetching an authenticated URL keeps a secret in a buffer for no reason.
    """

    name = "session"
    interval = 3600.0
    reason = ("the banner is printed once per agent start and the token is not rotated while the "
              "container lives, so anything faster than an hour is a re-read of a static answer "
              "that carries a credential through the process each time")

    def __init__(self, fetch: Callable[[], str], *, facts: Mapping[str, Any] | None = None,
                 interval: float | None = None) -> None:
        super().__init__(interval=interval)
        self.fetch = fetch
        self.facts = dict(facts or {})
        self._done = False

    def read(self) -> Reading:
        if self._done:
            # SourceLoop would otherwise ask again in an hour; answered is answered.
            return Reading(source=self.name, ok=True, value=None)
        try:
            url = self.fetch()
        except Exception as exc:                       # a launcher failure is not a board failure
            return Reading(source=self.name, ok=False, error=f"{type(exc).__name__}: {exc}")
        token = token_of(url if isinstance(url, str) else "")
        if not token:
            # Not "no token, keep going": the board must be able to say it never learned the
            # session, rather than painting an empty field that reads like a layout quirk.
            return Reading(source=self.name, ok=False, error="Kimi has not advertised a session")
        self._done = True
        return Reading(source=self.name, ok=True,
                       value={**self.facts, "token": token, "url": url})


def parse_session(payload: Mapping[str, Any]) -> SessionFacts:
    """The launcher's own facts plus the banner's, into the one value the header shows.

    Kept separate from the source because the launcher already knows most of this -- instance id,
    workspace, which lane the main agent opened on -- from its own environment, and none of it comes
    off the wire. Merging the two here means the header has one input to trust.
    """
    return SessionFacts(
        token=str(payload.get("token", "")),
        url=str(payload.get("url", "")),
        instance_id=str(payload.get("instance_id", "")),
        workspace=str(payload.get("workspace", "")),
        agent_lane=str(payload.get("agent_lane", "")),
        keepawake=_keepawake(payload),
        drain=bool(payload.get("drain", False)),
        platform=str(payload.get("platform", "")),
        host_memory=str(payload.get("host_memory", "")),
        host_disk=str(payload.get("host_disk", "")),
    )


def _keepawake(payload: Mapping[str, Any]):
    """Reported yes, reported no, or not said at all -- three values, not two.

    `bool(payload.get("keepawake", True))` was the previous line, and it failed in both
    directions: an unreported state became a confident "awake on", and a reported `false` would
    have been indistinguishable from silence.
    """
    if "keepawake" not in payload:
        return None
    return bool(payload["keepawake"])


def fold_session(base, payload: Mapping[str, Any]):
    """Put the session facts on the model, leaving everything else the sources already filled in."""
    return base.merged(session=parse_session(payload))
