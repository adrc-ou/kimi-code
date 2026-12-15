#!/usr/bin/env python3
"""Tell a session what the launcher already knows is wrong with its own stack.

A ``UserPromptSubmit`` hook. The service check is advisory and its launcher line is one block of
scrollback among many, so a degraded stack can be in front of an agent that was never told: it
discovers the outage mid-task, by failing, and spends the turn working out whether the fault is
its own. This hands the same verdict over once per pass, in the model's own context, and then gets
out of the way.

Read-only by construction. It never restarts, repairs, or re-probes anything -- the launcher owns
that, and :func:`tools.check_report.attention` owns the classification, so the two surfaces cannot
disagree about what is broken. Hooks are fail-open upstream: an error or a timeout here is logged
and the prompt proceeds, which is the right shape for a message that must never become a gate.

Nothing in the injected text comes from a server's own error output. The report holds the redacted
``detail`` and ``why`` strings the checker wrote, and this adds status words and counts.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

if __package__:
    from . import check_report
else:
    import check_report

#: Where the launcher's checker writes its verdict inside this container, and where this reads it
#: from. The host copy under the instance directory is unreachable from here on purpose: the agent
#: receives no bind that names it.
REPORT = Path("/tmp/service-check.json")
#: Reviewed suppressions, staged beside this file by ``tools/modules.py assemble``.
EXCEPTIONS = Path(__file__).resolve().parent.parent / "service-check-exceptions.json"
#: One marker per session per verdict, on the container's tmpfs, so the notice is said once and a
#: new pass gets to say it again. Nothing here needs to outlive the stack.
STATE_GLOB = "/tmp/service-check-notice."
#: Enough to name a broken stack in one short block. A wider cap would be a second copy of a report
#: the agent can already read out of the file named at the end of the text.
MAX_LINES = 6
MAX_DETAIL = 160


def signature(report, rows):
    """What this pass said, in a form a marker file can compare.

    Mode and run id are in it because the background pass replaces the quick one: a verdict that
    got worse while the operator was working is worth a second sentence, and one that repeated
    itself is not.
    """
    payload = json.dumps(
        {
            "run_id": report.get("run_id"),
            "mode": report.get("mode"),
            "exit_code": report.get("exit_code"),
            "rows": [[row["name"], row["status"], row["action"]] for row in rows],
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def state_path(session_id):
    who = hashlib.sha256(session_id.encode()).hexdigest()[:12] if session_id else "unknown"
    return Path(f"{STATE_GLOB}{who}")


def attention_rows(today):
    """The verdict this container holds, classified. Names, not paths, so a test can redirect both.

    A missing or unreadable exceptions file accepts nothing rather than failing the notice: the
    checker on the host applies the same file to the same report, and a session deserves the warning
    even when it cannot say which part of it somebody already signed off.
    """
    try:
        return check_report.attention(Path(REPORT), Path(EXCEPTIONS), today)
    except OSError:
        return check_report.attention(Path(REPORT), None, today)


def text(report, rows):
    named = rows[:MAX_LINES]
    lines = [
        f"Harness service check ({report.get('mode')} pass) reports {len(rows)} "
        "degraded service(s) on this stack:"
    ]
    for row in named:
        detail = " ".join(f"{row['status']}: {row['detail']}".split())[:MAX_DETAIL]
        why = " ".join(row["why"].split())[:MAX_DETAIL]
        lines.append(f"- {row['name']} ({row['kind']}) {detail}" + (f" -- {why}" if why else ""))
    if len(rows) > len(named):
        lines.append(f"- and {len(rows) - len(named)} more in {REPORT}")
    lines.append(
        f"Full verdict: {REPORT}. This is the harness's state, not a fault in the request being "
        "attempted, and re-probing the service tells you nothing the check has not already said."
    )
    return "\n".join(lines)


def main():
    try:
        payload = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    except ValueError:
        payload = {}
    session_id = str(payload.get("session_id", "")) if isinstance(payload, dict) else ""
    today = datetime.now(UTC).date().isoformat()
    report, rows = attention_rows(today)
    if not rows:
        return 0
    stamp = signature(report, rows)
    marker = state_path(session_id)
    # Once per verdict per session, and again the moment the verdict changes: UserPromptSubmit fires
    # on every message, and re-reading the same four lines each turn costs context to say nothing
    # new. The signature carries the pass mode and the run id, so the background pass landing a
    # worse result is a different verdict and does get said.
    try:
        if marker.read_text(encoding="utf-8").strip() == stamp:
            return 0
    except OSError:
        pass
    # Private, and on tmpfs: it holds a verdict and no credential, but the agent's umask is not
    # this file's business. A marker this file cannot write only costs the deduplication, so the
    # notice still goes out -- saying it twice beats not saying it.
    try:
        marker.write_text(stamp + "\n", encoding="utf-8")
        os.chmod(marker, 0o600)
    except OSError:
        pass
    print(json.dumps({"hookSpecificOutput": {"additionalContext": text(report, rows)}}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
