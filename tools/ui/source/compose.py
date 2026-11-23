#!/usr/bin/env python3
"""Container state, from `docker compose ps`, as service facts.

The STACK card answers "is the thing I launched still up", and the only honest source for that is
the
container runtime. This parses `compose ps --format json` -- the same command the harness already
uses for its resolved-config hygiene check -- and turns it into facts.

The distinction that matters, and that a naive reader gets wrong: **some of these containers are
supposed to exit.** `agent-state-init` and `searxng-init` are one-shot initialisers; they run, they
do their job, they leave, and the stack is healthy precisely because they did. A dashboard that
shows a container which exited 0 as a failure teaches the operator to ignore the card within a day.
So exit-with-zero on a declared one-shot is `ok`, exit-nonzero is `failed`, and a *long-running*
service that has exited is a genuine `failed` -- and the list of one-shots comes from the compose
file rather than being hardcoded here, because it is configuration, not knowledge.

Nothing here runs docker when it can avoid it: `parse()` is pure, and the `Source` subclass is the
thin shell around it. That is what makes the interesting cases testable without a daemon.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
from typing import Any

from ui.model.dashboard import ServiceFacts
from ui.source.base import Reading, Source

#: `compose ps` states, normalised. Anything unmapped becomes `unknown` rather than `ok`, because a
#: state this file has not seen is a state the operator should not be reassured about.
STATE_OK = {"running", "restarting", "created"}
STATE_FAILED = {"exited", "dead", "paused"}


class ComposeSource(Source):
    """Asks the compose project what it has running."""

    name = "compose"
    interval = 5.0
    reason = ("container state changes rarely and `compose ps` forks a CLI each call; five seconds "
              "is well inside the interval at which a dead container matters and costs little")

    def __init__(self, *, project_dir: str = ".", files: tuple[str, ...] = (),
                 one_shot_services: tuple[str, ...] = (), timeout: float = 4.0,
                 runner=None) -> None:
        super().__init__()
        self.project_dir = project_dir
        self.files = files
        self.one_shot = tuple(one_shot_services)
        self.timeout = timeout
        self._run = runner or subprocess.run

    def command(self) -> list[str]:
        argv = ["docker", "compose"]
        for path in self.files:
            argv += ["-f", path]
        return argv + ["ps", "--format", "json", "--all"]

    def read(self) -> Reading:
        try:
            proc = self._run(self.command(), capture_output=True, text=True,
                             timeout=self.timeout, check=False, cwd=self.project_dir)
        except (OSError, subprocess.SubprocessError) as exc:
            return Reading(source=self.name, ok=False, error=f"{type(exc).__name__}: {exc}")
        if proc.returncode != 0:
            # Compose's own error text can name host paths; report the status, not the prose.
            return Reading(source=self.name, ok=False,
                           error=f"compose ps exited {proc.returncode}")
        services = parse(proc.stdout, self.one_shot)
        # Tagged here rather than inside `parse`, which is pure and shared with the tests: the
        # origin is which *source* said it, and only the source knows that about itself.
        return Reading(source=self.name, ok=True,
                       value=tuple(dataclasses.replace(s, origin=self.name)
                                   for s in services))


def parse(text: str, one_shot: tuple[str, ...] = ()) -> tuple[ServiceFacts, ...]:
    """`compose ps --format json` output to service facts.

    Accepts both one object per line and a single JSON array, because Compose has emitted both
    shapes across versions and a dashboard that crashes on a format change is worse than one that
    shows fewer rows.
    """
    rows = _records(text)
    # Supplied by the caller rather than inferred. The launcher knows which services it declared as
    # run-once jobs; guessing from restart policy or a command prefix would be a heuristic
    # presenting itself as knowledge, and it would be the kind of guess that silently marks a
    # healthy stack as failed the first time someone adds `restart: "no"` to a long-lived service.
    one = set(one_shot)
    out: list[ServiceFacts] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        service = str(row.get("Service") or row.get("Name") or "unknown")
        out.append(_facts(row, service, service in one))
    return tuple(sorted(out, key=lambda s: s.name))


def _records(text: str) -> list[Any]:
    """Parse whatever `compose ps` emitted: one array, one object, or a stream of documents.

    Concatenated documents are decoded with `raw_decode` rather than by splitting on newlines,
    because Compose has pretty-printed the stream in some releases -- a record can span a dozen
    lines, so a line-oriented fallback silently yields nothing and the card goes blank on a tool
    upgrade. Each document is independent: one unreadable tail truncates the list instead of
    erasing it.
    """
    stripped = text.strip()
    if not stripped:
        return []
    try:
        decoded = json.loads(stripped)
    except ValueError:
        decoded = None
    if isinstance(decoded, list):
        return [row for row in decoded if isinstance(row, dict)]
    if isinstance(decoded, dict):
        return [decoded]

    decoder = json.JSONDecoder()
    rows: list[Any] = []
    index = 0
    length = len(stripped)
    while index < length:
        while index < length and stripped[index] in " \r\n\t":
            index += 1
        if index >= length:
            break
        try:
            value, index = decoder.raw_decode(stripped, index)
        except ValueError:
            break                       # keep what parsed; the rest is unknowable
        if isinstance(value, list):
            rows.extend(r for r in value if isinstance(r, dict))
        elif isinstance(value, dict):
            rows.append(value)
    return rows


def _facts(row: dict[str, Any], service: str, one_shot: bool) -> ServiceFacts:
    state = str(row.get("State") or "").lower()
    health = str(row.get("Health") or "").lower()
    status = str(row.get("Status") or "")
    exit_code = row.get("ExitCode")
    exit_code = exit_code if isinstance(exit_code, int) else None

    if state == "running":
        # A container can be up and its own healthcheck be failing. `starting` is not `unhealthy`:
        # treating it as such would flash a red card during every normal boot.
        if health == "unhealthy":
            return ServiceFacts(service, "failed", detail=f"running but unhealthy: {status}")
        if health == "starting":
            return ServiceFacts(service, "degraded", detail="starting")
        return ServiceFacts(service, "ok", detail=status or "running")

    if state in {"created"}:
        return ServiceFacts(service, "degraded", detail="created, not started")

    if state in {"exited", "dead"}:
        if one_shot and exit_code == 0:
            # Done its job and left. This is the healthy outcome for an initialiser.
            return ServiceFacts(service, "ok", detail="completed (exit 0)")
        if exit_code:
            return ServiceFacts(service, "failed", detail=f"exited {exit_code}")
        if one_shot:
            return ServiceFacts(service, "ok", detail="completed")
        return ServiceFacts(service, "failed", detail="not running")

    if state == "paused":
        return ServiceFacts(service, "degraded", detail="paused")

    return ServiceFacts(service, "unknown", detail=status or state or "no state reported")
