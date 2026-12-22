#!/usr/bin/env python3
"""The launcher's snapshot collector: host facts in, board requests out, one cycle at a time.

The board runs inside the agent container and the container has exactly one host bind -- the
workspace -- by design. So the facts that only the host can see (what Compose thinks the containers
are doing, when the service check last ran, the URL Kimi printed at startup) have to be carried
across by something that *is* on the host, and the actions that only the host can take (restart a
module supervisor, hold the machine awake) have to be carried back. This is that something.

Three rules shape it:

**One round trip per direction.** A payload is delivered with `exec -T … cat > tmp && mv -f` rather
than `cp` followed by `mv`: two calls per cycle, every cycle, for as long as the stack runs, is a
launcher that spends more time talking to the daemon than drawing a frame. The rename is what makes
the file the board reads change all at once -- a poll that caught a half-written snapshot would
report a failed read, which is a blind board caused by a working collector.

**Absence is said, not filled in.** If `compose ps` fails, the services block is omitted rather than
delivered empty: the board already distinguishes "no containers" from "nobody answered" (that is why
`merge_services` takes an `origin`), and a collector that invents an empty answer destroys the
difference at the source.

**It cannot take the launch down.** Every failure is written into the snapshot as a complaint and
the cycle continues. The board keeps polling the proxy in-network and shows the stack facts going
stale, which is the correct degraded state; a collector that exited on a hiccup would leave the
operator with a permanently frozen STACK card and no reason on screen.

Run it from ``start.sh`` as a background process; it exits when the launcher kills it, which is why
the loop has no self-imposed deadline.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Sequence

#: Where the snapshot lands inside the container, and where the board leaves its requests. Both are
#: on the container's tmpfs: session material, never persisted, never in the workspace.
SNAPSHOT_PATH = "/tmp/agent-state/harness-snapshot.json"
REQUESTS_PATH = "/tmp/agent-state/board-requests.jsonl"

#: The options this program owns. Named here rather than spelled twice -- once in the parser, once
#: in the separator check below -- because a flag added to the parser and not to this tuple would
#: be a flag the launcher could again append to the wrong side of `--` unnoticed.
#: `tests.test_harness_snapshot` asserts this set equals the parser's own long options.
OWNED_FLAGS = ("--runtime-dir", "--interval", "--once")

#: Why ten seconds. Container state changes when a service starts, dies, or is restarted -- minutes
#: apart -- and the STACK card is a glance, not a trace. One second would buy nothing visible and
#: would cost a daemon round trip and a `compose logs` read every tick, next to a board that already
#: polls the proxy itself at one second and does not need this file to move.
INTERVAL_SECONDS = 10.0

#: Kimi's own ready line. The token is in it, so it is read into memory, handed to the board, and
#: never written to a file -- the same rule `tools/open_kimi_browser.py` records for an
#: authenticated URL, applied to a process that outlives the moment it was parsed.
BANNER = re.compile(r"Local:\s+(http://\S+/api/v1/[^\s]*|http://\S+/#token=\S+|http://\S+)")
INSTANCE_ID = re.compile(r"Instance:\s+(\S+)")

#: How many lines of container output one `logs` request brings back. Enough to tell an operator
#: what a service is doing, and small enough to ride inside a snapshot the board re-reads on a
#: timer; a longer window belongs in `compose.log`, which the launcher already writes for exactly
#: that, not in a frame.
LOG_TAIL = 60

#: What the host can do on the board's behalf. Anything else is refused rather than run: the
#: collector executes with the launcher's privileges, and a request file the container writes is not
#: a place to improvise a shell. Of these, only `logs` is a thing this process can do by itself --
#: the rest name the launcher's own children, and they come back as a refusal until the launcher
#: hands the handles over.
ALLOWED_ACTIONS = frozenset({"drain", "cancel_drain", "keepawake", "module_restart", "logs"})


#: What every step here uses to talk to Docker: the shape of `subprocess.run`, injected so the suite
#: can answer without a daemon and so a cycle can hand its own runner down to the drain.
Runner = Callable[..., subprocess.CompletedProcess]

#: One call into Compose, with the launcher's argv already in front of it. `compose_services`,
#: the banner read, and the log fetch all take this, so a caller can hand any of them the same
#: stub it hands the others.
Step = Callable[[Sequence[str]], subprocess.CompletedProcess]


@dataclasses.dataclass(frozen=True)
class Gathered:
    """One cycle's host facts. Empty blocks mean the host did not answer, not that all is well."""

    services: tuple[dict[str, Any], ...] = ()
    session: dict[str, Any] = dataclasses.field(default_factory=dict)
    service_check: dict[str, Any] = dataclasses.field(default_factory=dict)
    problems: tuple[str, ...] = ()

    def as_payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {"at": time.time()}
        if self.services:
            out["services"] = list(self.services)
        if self.session:
            out["session"] = self.session
        if self.service_check:
            out["service_check"] = self.service_check
        if self.problems:
            out["problems"] = list(self.problems)
        return out


def run(argv: Sequence[str], timeout: float = 5.0,
        input: str | None = None) -> subprocess.CompletedProcess:
    """Run a host command, capture stdout, and never raise for a nonzero status.

    `input` is the payload `deliver()` pipes to `cat > file`, and it has to be a parameter of this
    function rather than an assumption about it: every test injects a runner that takes `**kwargs`,
    so a keyword accepted by all of them and by nobody in production raises only on a real host, on
    the one path whose failure means the board never learns what is running.

    Passing `input` alongside `capture_output=True` is what makes the write a write rather than an
    interactive `exec -T` that waits forever on a terminal nobody is typing into.
    """
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False,
                          input=input)


def compose_services(compose: Callable[[Sequence[str]], subprocess.CompletedProcess]) -> tuple[
        tuple[dict[str, Any], ...], tuple[str, ...]]:
    """Container states as the launcher's own `compose ps` reports them.

    Health is taken from the report rather than inferred from the running state: a container that is
    `running` and failing its healthcheck is the one case the operator needs to see, and it is
    exactly the case `running` hides.
    """
    problems: list[str] = []
    result = compose(["ps", "--format", "json"])
    if result.returncode != 0:
        return (), (f"compose ps exited {result.returncode}",)
    services: list[dict[str, Any]] = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            # Compose has printed one JSON document and an array of them across versions. Neither is
            # an error worth losing the other containers over, so the unparseable line is reported.
            problems.append(f"compose ps: unreadable line {line[:40]!r}")
            continue
        rows = row if isinstance(row, list) else [row]
        for entry in rows:
            if not isinstance(entry, dict):
                continue
            services.append({
                "name": str(entry.get("Service") or entry.get("Name") or ""),
                "state": str(entry.get("State") or "unknown"),
                "health": str(entry.get("Health") or ""),
            })
    return tuple(s for s in services if s["name"]), tuple(problems)


def service_check_verdict(runtime_dir: Path) -> dict[str, Any]:
    """The launcher's own last verdicts, as ages rather than as the board's guesses.

    Read from the log the launcher already writes. The file's timestamps are the fact; the wording
    is the board's to render, so this hands over seconds and no prose.
    """
    out: dict[str, Any] = {}
    log = runtime_dir / "service-check.log"
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    now = time.time()
    ages: dict[str, float] = {}
    for line in text.splitlines():
        stamp = re.match(r"^\[?(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)\]?\s*(.*)$", line)
        body = stamp.group(2) if stamp else line
        mode = "full" if "full" in body.lower() else ("quick" if "quick" in body.lower() else "")
        if not mode:
            continue
        if stamp:
            try:
                parsed = time.mktime(time.strptime(stamp.group(1)[:19], "%Y-%m-%dT%H:%M:%S"))
            except ValueError:
                try:
                    parsed = time.mktime(time.strptime(stamp.group(1)[:19], "%Y-%m-%d %H:%M:%S"))
                except ValueError:
                    continue
            ages[mode] = max(0.0, now - parsed)
    out.update({f"{mode}_age_seconds": age for mode, age in ages.items()})
    return out


def banner_session(compose: Callable[[Sequence[str]], subprocess.CompletedProcess],
                   runtime_dir: Path) -> dict[str, Any]:
    """The session facts only the host can reach: Kimi's own ready line, and the instance id.

    **The token does not travel.** `tools/open_kimi_browser.py` states the rule for this exact
    string: an authenticated URL must not be copied into a new file. That rule was written against
    this copy. The payload below is written into the *agent's own* filesystem, where the process
    reading it is an LLM session the credential must not reach; the board's job is to say *where*
    the session is, and the base URL answers that. The browser opener still gets the fragment -- in
    memory, on the host, in the one process that uses it and exits.
    """
    out: dict[str, Any] = {"instance_id": "", "url": "", "workspace": "",
                           "platform": "", "agent_lane": ""}
    result = compose(["logs", "--no-log-prefix", "--tail", "200", "kimi-agent"])
    text = result.stdout or ""
    banner = BANNER.search(text)
    if banner:
        # Cut at the fragment rather than deleting a token by name: the rule is "no fragment
        # leaves the host", and a URL whose fragment holds something else is no safer to ship.
        out["url"] = banner.group(1).split("#", 1)[0]
    instance = INSTANCE_ID.search(text)
    if instance:
        out["instance_id"] = instance.group(1)
    try:
        out["workspace"] = str(Path(os.environ.get("WORKSPACE_PATH", "")).resolve()) \
            if os.environ.get("WORKSPACE_PATH") else ""
    except OSError:
        out["workspace"] = ""
    out["platform"] = f"{os.uname().sysname}/{os.uname().machine}"
    out["agent_lane"] = os.environ.get("HARNESS_AGENT_LANE", "")
    return {key: value for key, value in out.items() if value}


def collect(argv_prefix: Sequence[str], runtime_dir: Path,
            runner: Runner = run) -> Gathered:
    """One cycle. Everything the host knows that the board cannot find out for itself."""
    def compose(extra: Sequence[str]):
        return runner([*argv_prefix, *extra], timeout=8.0)

    problems: list[str] = []
    services, service_problems = compose_services(compose)
    problems.extend(service_problems)
    try:
        session = banner_session(compose, runtime_dir)
    except Exception as exc:  # noqa: BLE001 - a banner is never worth ending a cycle
        session = {}
        problems.append(f"session: {type(exc).__name__}")
    payload = Gathered(services=services, session=session,
                       service_check=service_check_verdict(runtime_dir),
                       problems=tuple(problems))
    return payload


#: How much of a failed command's own output reaches the log. Compose writes a progress stream to
#: stderr, so "the last line" is usually the useful one, and a cap keeps a panic from filling a file
#: the operator has to open by hand. The payload never appears here: it travels on stdin, and only
#: the command line and the container path can come back.
DIAGNOSTIC_CHARS = 200


def _last_line(text: str) -> str:
    """The last non-empty line of a command's output, whitespace-collapsed and bounded.

    Blank matters because compose's final line is very often an empty progress update, and a message
    ending in ": " teaches the operator less than no message at all.
    """
    for line in reversed((text or "").splitlines()):
        collapsed = " ".join(line.split())
        if collapsed:
            return collapsed[:DIAGNOSTIC_CHARS]
    return "the command wrote nothing"


def deliver(compose_argv: Sequence[str], path: str, payload: dict[str, Any],
            runner: Runner = run,
            report: Callable[[str], None] = lambda message: None) -> bool:
    """Write the snapshot into the container in one call, atomically, private from creation.

    `cat > tmp && mv -f` inside the container is the whole transport: it needs no bind mount, opens
    no port, and the rename is what stops the board reading a half-written file. The tmpfs target
    means it cannot outlive the container, which is correct for a file whose only meaning is *this
    launch*. The payload travels on stdin rather than in argv for the same reason it stays out of
    anything a `ps` can read.

    `report` says *why* a write did not land. Returning a bool and keeping the reason was a real
    defect: `run()` captures the command's stderr and this function dropped it, so every failure
    on a host with Docker -- the only place this can fail -- printed one unspecific sentence once
    per cycle forever. The three ways this fails are genuinely different answers (compose is not on
    PATH, the exec ran and the container refused it, the exec never came back inside the timeout),
    and the operator cannot tell them apart without the exit status and the last line written.
    """
    body = json.dumps(payload).encode("utf-8")
    script = (f'umask 077; mkdir -p "$(dirname "{path}")"; '
              f'cat > "{path}.tmp" && mv -f "{path}.tmp" "{path}"')
    # `-T` allocates no TTY and `-i` attaches the container process's stdin, and both are needed
    # here: this is the one transport in the launch that carries a body, and `exec -T` without `-i`
    # leaves `cat` reading a stdin the daemon never connected, which at best writes an empty file
    # and reports success. Every other `exec -T` in start.sh runs a command that reads nothing, so
    # nothing else in the stack would have noticed the missing half of the pair.
    argv = [*compose_argv, "exec", "-i", "-T", "kimi-agent", "sh", "-c", script]
    try:
        completed = runner(argv, timeout=8.0, input=body.decode("utf-8"))
    except FileNotFoundError:
        # The launcher checked Docker before it started the stack, so this is docker going away
        # mid-session rather than an unsupported host, and it says which half of the command went.
        report(f"delivery could not start: {compose_argv[0] if compose_argv else 'docker'} "
               "is not on this PATH")
        return False
    except subprocess.TimeoutExpired:
        report("delivery timed out after 8s: the exec never came back, so the container is "
               "running but not answering")
        return False
    except (OSError, subprocess.SubprocessError) as exc:
        report(f"delivery could not run: {type(exc).__name__}: {exc}")
        return False
    status = getattr(completed, "returncode", 1)
    if status == 0:
        return True
    noise = getattr(completed, "stderr", "") or getattr(completed, "stdout", "") or ""
    report(f"the container refused the write (exit {status}): {_last_line(noise)}")
    return False


def drain_requests(compose_argv: Sequence[str], path: str,
                   runner: Runner = run) -> list[dict[str, Any]]:
    """Read and clear the board's outstanding host actions.

    Clearing in the same call is what stops a request being replayed: read-without-truncate would
    hand the same action back every cycle, and an action is a restart of something with work in it.
    The pair is not atomic, so a line appended between the `cat` and the `: >` is truncated unread
    -- this is therefore at-most-once, and deliberately in that direction. Losing a keystroke is
    recoverable (the panel says it is waiting, and the operator presses the key again); restarting a
    module supervisor every ten seconds because an action never stopped being pending is not.

    It stays silent about its own failures on purpose, and unlike `deliver()` that is not an
    oversight: the read and the write cross the same `compose exec`, so a broken exec would
    otherwise print the same diagnosis twice per cycle forever, and a request that was not picked up
    is already reported by the panel still waiting for it.
    """
    script = f'cat "{path}" 2>/dev/null; : > "{path}"'
    try:
        completed = runner([*compose_argv, "exec", "-T", "kimi-agent", "sh", "-c", script],
                           timeout=8.0)
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in (completed.stdout or "").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("action") in ALLOWED_ACTIONS:
            out.append(entry)
    return out


def fetch_logs(entry: dict[str, Any], compose: Step,
               services: Sequence[str]) -> dict[str, Any]:
    """The tail of one service's own log, as the daemon has it.

    The service has to be one this cycle actually saw in `compose ps`, rather than any word the
    container thought to ask for: the set is derived from the stack instead of listed here, so a
    service a module adds later is readable without editing this file, and a name invented in the
    container still gets a refusal.
    """
    service = str(entry.get("service") or "")
    if not service:
        return {"ok": False, "error": "no service named"}
    if service not in set(services):
        return {"ok": False, "error": f"{service} is not a service in this stack"}
    result = compose(["logs", "--no-log-prefix", "--tail", str(LOG_TAIL), service])
    if result.returncode != 0:
        return {"ok": False, "error": f"compose logs exited {result.returncode}"}
    return {"ok": True, "service": service,
            "lines": (result.stdout or "").splitlines()[-LOG_TAIL:]}


def execute(entry: dict[str, Any], argv_prefix: Sequence[str], *, services: Sequence[str] = (),
            runner: Runner = run) -> dict[str, Any]:
    """Carry out one approved request, and report the outcome for the next snapshot.

    No shell, and no argument the container controls beyond the action name and a service name that
    is checked against what this cycle's `compose ps` reported. This process runs with the
    operator's privileges on their host; the trust placed in that is exactly the reason the set is
    closed.
    """
    action = str(entry.get("action") or "")
    if action not in ALLOWED_ACTIONS:
        return {"id": entry.get("id"), "action": action, "ok": False, "error": "unknown action"}

    def compose(extra: Sequence[str]):
        return runner([*argv_prefix, *extra], timeout=8.0)

    if action == "logs":
        outcome = fetch_logs(entry, compose, services)
        return {"id": entry.get("id"), "action": action, **outcome}
    # Known, and still not performed. The processes these actions name -- a module supervisor, a
    # keep-awake assertion, the stack's own drain -- are the launcher's children, and the launcher
    # has not handed this collector the handles to them yet. Reporting `ok: true` for something that
    # did not happen is the exact lie this file exists to avoid, so the answer is a refusal the
    # board can show, and the panel that names the key says the same thing before anything is asked.
    return {"id": entry.get("id"), "action": action, "ok": False,
            "error": "host actions are not wired to a launcher handle yet"}


def cycle(argv_prefix: Sequence[str], runtime_dir: Path,
          runner: Runner = run,
          report: Callable[[str], None] = lambda message: print(
              message, file=sys.stderr)) -> dict[str, Any]:
    """One gather-and-deliver pass, with the complaints handed to `report` instead of a stream.

    Separated from the loop so a test can run a whole cycle against a scripted host, and so the
    launcher's stderr is the only place the printing decision is made.
    """
    try:
        gathered = collect(argv_prefix, runtime_dir, runner=runner)
        payload = gathered.as_payload()
        # Drained after the gather, so a request that names a service is checked against what this
        # same cycle saw running rather than against last cycle's stack.
        known = tuple(str(row.get("name", "")) for row in gathered.services)
        done = [execute(entry, argv_prefix, services=known, runner=runner)
                for entry in drain_requests(argv_prefix, REQUESTS_PATH, runner=runner)]
        if done:
            payload["actions"] = done
        delivered = deliver(argv_prefix, SNAPSHOT_PATH, payload, runner=runner, report=report)
        if not delivered:
            # `deliver` has already said *why* on the line above; this says what it costs, which is
            # the part the operator acts on. Two lines, because the reason and the consequence are
            # different questions and only one of them has a fix.
            report("snapshot collector: the board will show stale stack facts until this clears")
        # Carried in the payload rather than only reported, because the launcher wants to know
        # whether its `--once` warm-up landed before it hands the terminal to the board, and an exit
        # code of 0 means "a cycle ran", not "the container received it". Absent on a cycle that
        # raised, which is why the exit test reads the key rather than defaulting it -- a crash is
        # not a delivery. The fold ignores any key it has no meaning for, so a diagnostic field here
        # is free.
        payload["delivered"] = delivered
        return payload
    except Exception as exc:  # noqa: BLE001 - a cycle must not end the launch
        report(f"snapshot collector: {type(exc).__name__}: {exc}")
        return {}


def build_parser() -> argparse.ArgumentParser:
    """This program's command line, with the launcher's compose argv on the far side of `--`.

    The compose prefix is taken as words rather than as a string to re-split. A quoted prefix would
    have to survive `printf %q` in and `shlex.split` out, and the harness root is allowed to contain
    spaces -- the launcher's own test fixture is named "harness with spaces" -- so the round trip is
    exactly where that breaks.
    """
    parser = argparse.ArgumentParser(prog="harness_snapshot.py")
    parser.add_argument("--runtime-dir", required=True)
    parser.add_argument("--interval", type=float, default=INTERVAL_SECONDS)
    parser.add_argument("--once", action="store_true",
                        help="run one cycle and exit; the launcher warms the snapshot up with this "
                             "before it hands the terminal to the board, and reads the exit status "
                             "to learn whether the container actually received it")
    parser.add_argument("compose_argv", nargs=argparse.REMAINDER, metavar="-- COMPOSE ...",
                        help="the launcher's compose invocation, after `--`")
    return parser


def main(argv: list[str] | None = None, *, runner: Runner = run) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # Everything after `--` is a word for docker, so a launcher that appends one of THIS program's
    # flags there gets its error from a completely different program -- `unknown flag: --once`, exit
    # 1, and on the repeating process once per cycle forever. Checked here because the alternative
    # is reading a docker complaint about a flag docker has never heard of and working backwards.
    stray = sorted({a for a in args.compose_argv if a in OWNED_FLAGS})
    if stray:
        joined = " and ".join(stray)
        parser.error(f"{joined} arrived after `--`, which addresses it to docker compose; "
                     "put this program's options before the separator")
    prefix = [a for a in args.compose_argv if a != "--"] or ["docker", "compose"]
    runtime_dir = Path(args.runtime_dir)

    def report(message: str) -> None:
        # stderr, flushed. The launcher redirects this process's output into a log, and that file is
        # the only place a collector's complaint can go: on screen the board can only show the
        # *absence* of fresh facts, and an absence cannot be debugged. Without the flush a block
        # buffer would hold every complaint until the process exited -- which is never, by design.
        print(message, file=sys.stderr, flush=True)

    while True:
        payload = cycle(prefix, runtime_dir, runner=runner, report=report)
        if args.once:
            # Non-zero only for a warm-up that produced nothing the board can read, which is what
            # the launcher tests before it starts the repeating process.
            return 0 if payload.get("delivered") else 1
        time.sleep(max(1.0, args.interval))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
