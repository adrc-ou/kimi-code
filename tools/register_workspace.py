#!/usr/bin/env python3
"""Get a freshly started agent container ready for a session.

Three things, all of them only meaningful from inside the container.

First, register the sandbox workspace through Kimi's authenticated local API. Kimi Code 0.43.1:
POST /api/v1/workspaces is idempotent on root. The web client uses the first visible workspace
unless it restores another selection. Keep the server credential inside the container and out of
diagnostics.

Second, lay out the agent's scratch directory. It is deliberately not in /workspace: the project
tree belongs to whoever checked it out, and working memory that outlives its session becomes a junk
drawer nobody recognises. /tmp is the container's own tmpfs, so the directory is empty at the start
of every launch by construction and disappears entirely when the container does. The layout is the
one the operating contract names, so an agent can append to a known file instead of inventing a
name under pressure.

Third, and only when the operator asks for it, bound how much session history the agent volume
keeps. See :func:`prune_history` for what that touches, what it refuses to touch, and why the
default is nothing at all.
"""

import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# Not a mktemp target: this is the fixed path of the tmpfs the agent container already mounts
# at /tmp, so the scratch is per-launch by construction and never visible on a shared host path.
AGENT_STATE_DIR = Path("/tmp/agent-state")  # noqa: S108
STATE_FILE = "STATE.md"
LOGS_DIR = "logs"
#: Retention, in days, for the agent volume's own session history. ``0`` -- the unset default --
#: means keep everything, which is what this harness did until the volume was measured at 2.5 GB:
#: nothing pruned it, and every launch pays for that size in Kimi's own startup indexing. Only
#: conversation logs are in scope, never project files, and never while someone has not asked.
RETENTION_ENV = "HARNESS_STATE_RETENTION_DAYS"
#: The newest session in every workspace survives whatever the window says, because a launch that
#: resumes a conversation must not arrive to find the thing it resumed deleted.
KEEP_PER_WORKSPACE = 1
#: A session count past which the launch says something about the volume it is starting on. This
#: is a count and not a size on purpose: counting directories is free, and measuring the tree would
#: cost every launch exactly the walk this job exists to avoid.
NOTICE_SESSIONS = 40
LEDGER_FILES = (
    "DEBUG_LEDGER.md",
    "TENSOR_CONTRACTS.md",
    "UPSTREAM_SOURCES.md",
    "BENCHMARKS.jsonl",
)
STATE_TEMPLATE = """# Agent State

## Objective

## Current failure / work item

## Important requirements

## Last known-good state

## Minimal reproduction

## Current evidence

## Active hypothesis

## Eliminated hypotheses

## Important files

## Upstream references

## Commands/tests already run

## Next three experiments
1.
2.
3.
"""


def retention_days(environment) -> int:
    """The requested window in days, or 0 for "keep everything" when it is unset or unusable.

    A value this job cannot make sense of is treated as the safe one rather than guessed at, and
    said out loud: the alternative is that a typo in a host file silently deletes a month of
    conversations on the next launch.
    """
    raw = (environment.get(RETENTION_ENV) or "").strip()
    if not raw:
        return 0
    try:
        days = int(raw)
    except ValueError:
        print(f"{RETENTION_ENV}={raw!r} is not a day count; keeping all session history.")
        return 0
    if days < 0:
        print(f"{RETENTION_ENV}={days} is negative; keeping all session history.")
        return 0
    return days


def _children_by_mtime(directory: Path) -> list[tuple[float, Path]]:
    """The entries of one directory as ``(mtime, path)``, newest first, unreadable ones skipped.

    A session directory can disappear while Kimi is writing, and a link is never followed: this
    walks a volume that holds other people's paths, and the answer it needs is only about plain
    directories the agent itself created.
    """
    entries = []
    try:
        names = list(directory.iterdir())
    except OSError:
        return entries
    for path in names:
        try:
            entries.append((path.stat().st_mtime, path))
        except OSError:
            continue
    return sorted(entries, key=lambda entry: (-entry[0], str(entry[1])))


def prune_history(home: Path, days: int, *, now: float | None = None) -> dict:
    """Delete session history older than ``days``, and report what left.

    Scope is exactly two things, both of them logs the agent wrote and neither of them the project:
    ``sessions/<workspace>/<session>/`` directories, and ``server/events/session_<id>.jsonl``.
    Anything else under the home -- configuration, the staged documents and their immutable flags,
    the server credential, the search index, a workspace's own files -- is out of reach by
    construction, and the newest ``KEEP_PER_WORKSPACE`` sessions of every workspace survive whatever
    the window says, so resuming a conversation cannot arrive to find it pruned.

    ``days <= 0`` returns without touching anything, which is the default: this volume is the
    operator's history, and a harness that quietly reclaims it is worse than one that grows slow.
    Deleting a session's directory does remove it from Kimi's own history list, which is the
    operator's trade to make and is why the knob is opt-in and named.

    Returns counts and a byte total for the launch line; every entry it reports, it removed.
    """
    moment = time.time() if now is None else now
    cutoff = moment - days * 86400 if days > 0 else None
    counts = {"sessions": 0, "event_logs": 0, "bytes": 0,
              "sessions_seen": 0, "sessions_kept": 0, "workspaces": 0}
    sessions = home / "sessions"
    if sessions.is_dir():
        for workspace in sorted(p for p in sessions.iterdir()
                                if p.is_dir() and not p.name.startswith(".")):
            counts["workspaces"] += 1
            found = [entry for entry in _children_by_mtime(workspace)
                     if not entry[1].name.startswith(".") and entry[1].is_dir()]
            counts["sessions_seen"] += len(found)
            counts["sessions_kept"] += min(len(found), KEEP_PER_WORKSPACE)
            if cutoff is None:
                continue
            for stamp, path in found[KEEP_PER_WORKSPACE:]:
                if stamp > cutoff:
                    continue
                counts["bytes"] += _tree_size(path)
                if path.is_symlink():
                    path.unlink(missing_ok=True)
                else:
                    shutil.rmtree(path, ignore_errors=True)
                counts["sessions"] += 1
    events = home / "server" / "events"
    if cutoff is not None and events.is_dir():
        for stamp, path in _children_by_mtime(events):
            if not path.name.startswith("session_") or path.is_symlink() or not path.is_file():
                continue
            if stamp > cutoff:
                continue
            try:
                counts["bytes"] += path.stat().st_size
                path.unlink()
                counts["event_logs"] += 1
            except OSError:
                continue
    return counts


def _tree_size(path: Path) -> int:
    """Total size of one subtree, giving up on anything that cannot be read.

    Only ever called on a directory about to be deleted, and only to say how much the launch
    reclaimed -- an estimate that omits an unreadable file is honest about the number it prints.
    """
    total = 0
    for directory, _names, files in os.walk(path):
        for name in files:
            try:
                total += (Path(directory) / name).stat().st_size
            except OSError:
                continue
    return total


def agent_home() -> Path:
    """The agent's own Kimi home, which is a named volume rather than a path in the image."""
    return Path(os.environ.get("KIMI_CODE_HOME", "/home/agent/.kimi-code"))


def report_history(home: Path, days: int) -> None:
    """Say what this launch reclaimed, or what is accumulating when nothing is being reclaimed.

    Printed and never raised. This is housekeeping reported from a readiness step, and a volume
    whose contents cannot be read is not a reason for a workspace to fail to register.
    """
    try:
        counts = prune_history(home, days)
    except OSError as error:
        print(f"Could not inspect the agent volume's session history: {error}")
        return
    if days > 0 and (counts["sessions"] or counts["event_logs"]):
        print(f"Pruned {counts['sessions']} session(s) and {counts['event_logs']} event log(s) "
              f"older than {days} days ({counts['bytes'] / 1e6:.0f} MB) from the agent volume; "
              f"{RETENTION_ENV}=0 keeps all of it.")
    elif days <= 0 and counts["sessions_seen"] > NOTICE_SESSIONS:
        print(f"The agent volume holds {counts['sessions_seen']} sessions across "
              f"{counts['workspaces']} workspaces, which Kimi re-reads at every startup. "
              f"{RETENTION_ENV}=DAYS prunes logs older than DAYS, always keeping the newest "
              "session per workspace; a pruned session leaves Kimi's own history list, which is "
              "the trade to make deliberately rather than by surprise.")


def prepare_agent_state(directory: Path) -> str:
    """Rebuild the scratch directory from empty, and say what it ended up holding.

    Removal is unconditional because that is the point: whatever a previous session left in here
    is not this session's context, and /tmp survives a container that is restarted without being
    recreated. A path that is not a plain directory - a link, a file - is replaced rather than
    followed.
    """
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        directory.unlink()
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
    (directory / STATE_FILE).write_text(STATE_TEMPLATE, encoding="utf-8")
    (directory / "logs").mkdir(mode=0o700, exist_ok=True)
    for name in LEDGER_FILES:
        directory.joinpath(name).touch()
    return str(directory)


def register_workspace():
    home = agent_home()
    token = (home / "server.token").read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError("Missing server credential")
    request = urllib.request.Request(
        "http://127.0.0.1:5494/api/v1/workspaces",
        data=json.dumps({"root": "/workspace"}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    # Never send the local credential through an environment-configured proxy
    # or follow a redirect to another endpoint.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=10) as response:
        result = json.load(response)
    if not isinstance(result, dict) or result.get("code") != 0:
        raise ValueError("Registration rejected")
    workspace = result.get("data")
    if (
        not isinstance(workspace, dict)
        or workspace.get("root") != "/workspace"
        or not workspace.get("id")
    ):
        raise ValueError("Unexpected registration response")


def main():
    # First and separately tolerated: a scratch directory that cannot be built costs an agent its
    # working memory, not its stack, so this reports and carries on. Registration failing is a
    # different matter - without a registered workspace the UI has nothing to open - so that one
    # still decides the exit status. The variable exists for tests; no launch sets it, and the
    # operating contract names the default path, so changing one without the other is the failure
    # this sentence is here to prevent.
    directory = Path(os.environ.get("KIMI_AGENT_STATE_DIR", str(AGENT_STATE_DIR)))
    try:
        prepared = prepare_agent_state(directory)
    except OSError:
        prepared = ""
        print(f"Could not prepare {directory}; the agent will make its own.", file=sys.stderr)
    try:
        register_workspace()
    except (OSError, ValueError, urllib.error.URLError):
        # Do not print response bodies or exception details: they may contain
        # credentials or private server state.
        print(
            "Could not register /workspace with Kimi. "
            "Check server readiness and API compatibility.",
            file=sys.stderr,
        )
        return 1
    print("Registered /workspace with Kimi.")
    if prepared:
        print(f"Prepared agent scratch in {prepared}.")
    report_history(agent_home(), retention_days(os.environ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
