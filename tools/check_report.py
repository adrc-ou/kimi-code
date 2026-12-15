#!/usr/bin/env python3
"""Publish only completed reports from this launch and pass, never a stale container file.

The service_*.py namespace is reserved for module probes discovered by check_services.py.
This host-side report publisher must remain outside it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

if __package__:
    from .private_file import write_private_json
else:
    from private_file import write_private_json

MAX_REPORT_BYTES = 8 * 1024 * 1024
#: The version of the exceptions document this tool reads, and the date form its expiry is written
#: in. Both are compared exactly: a suppression whose lapse cannot be parsed does not lapse, so it
#: must not be honoured.
SCHEMA_VERSION = 1
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def pending(path, run_id, mode):
    write_private_json(path, {
        "run_id": run_id, "mode": mode, "state": "pending", "exit_code": None,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "counts": {}, "checks": [],
    })


def load(path):
    """Return a report document, or None when it is absent, oversized, or malformed.

    ``collect`` and ``query`` read the same files, and a report that cannot be trusted must not be
    half-read by one of them: the shape test lives here so neither caller can forget a field.
    """
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_REPORT_BYTES + 1)
        if len(raw) > MAX_REPORT_BYTES:
            return None
        report = json.loads(raw)
        if (not isinstance(report, dict)
                or type(report.get("exit_code")) is not int
                or report.get("exit_code") not in (None, 0, 1, 2)
                or not isinstance(report.get("checks"), list)
                or not isinstance(report.get("counts"), dict)
                or report.get("state") not in ("pending", "complete")):
            return None
    except (OSError, ValueError, AttributeError, RecursionError):
        return None
    return report


def collect(source, target, run_id, mode):
    report = load(source)
    if (report is None or report.get("run_id") != run_id or report.get("mode") != mode
            or report.get("state") != "complete"
            # A finished pass always stamps its own verdict; a null here would mean a document that
            # ``pending`` wrote and something else completed, which is not a result to publish.
            or report.get("exit_code") is None):
        return False
    write_private_json(target, report)
    return True


#: The statuses that mean something is wrong, as opposed to checked-and-fine or not-checked.
PROBLEM_STATUSES = frozenset({"FAIL", "SETUP", "MANUAL"})


def accepted(path, today):
    """The services whose problems this launch has agreed not to shout about, until they expire.

    The shape mirrors ``vulnerability-exceptions.json`` deliberately, including ``owner`` and a
    per-entry ``expires``: a suppression that cannot lapse becomes the reason nobody trusts the
    warning any more. Malformed entries are announced on standard error rather than honoured, so a
    typo silences nothing.
    """
    if path is None or not path.is_file():
        return {}, []
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"note: {path} is unreadable, so nothing is accepted: {exc}", file=sys.stderr)
        return {}, []
    if not isinstance(document, dict) or document.get("schema_version") != SCHEMA_VERSION:
        print(f"note: {path} is not schema version {SCHEMA_VERSION}, so nothing is accepted",
              file=sys.stderr)
        return {}, []
    entries = document.get("exceptions")
    if not isinstance(entries, list):
        print(f"note: {path} has no exceptions list, so nothing is accepted", file=sys.stderr)
        return {}, []
    names, notes = {}, []
    for number, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            notes.append(f"entry {number} is not an object")
            continue
        service, expires = entry.get("service"), entry.get("expires")
        if not isinstance(service, str) or not service.strip():
            notes.append(f"entry {number} names no service")
            continue
        if not isinstance(expires, str) or not DATE_RE.fullmatch(expires):
            notes.append(f"entry for {service} has no YYYY-MM-DD expires")
            continue
        if expires < today:
            notes.append(f"entry for {service} expired on {expires}")
            continue
        if not str(entry.get("reason", "")).strip() or not str(entry.get("owner", "")).strip():
            notes.append(f"entry for {service} names no owner or reason")
            continue
        names[service.strip()] = entry
    for note in notes:
        print(f"note: {path} {note}, and is not honoured", file=sys.stderr)
    return names, notes


def problems(report):
    """Every check that says something is wrong, in the order a reader would want them."""
    return [item for item in report["checks"]
            if isinstance(item, dict) and item.get("status") in PROBLEM_STATUSES]


def attention(report_path, exceptions_path, today, repaired=()):
    """Classify every problem once, so the launcher's warning and the session's notice agree.

    Returns ``(report, rows)``. A row carries the check's own fields plus ``action`` -- ``restart``
    for a container the launcher owns, ``blocked`` for a problem a person has to look at,
    ``accepted`` for one somebody signed off with an expiry -- and the ``why`` sentence that goes
    beside it. A report that is absent, malformed or still pending yields no rows: an unfinished
    check is not a verdict, and neither caller may turn one into a claim.

    ``repaired`` names the checks whose restart the launcher has already spent. It is not the
    launcher's opinion but a fact the second pass cannot report by itself, and it is what turns
    "restartable" into "restarted and still failing".
    """
    report = load(report_path) if report_path and Path(report_path).is_file() else None
    if report is None or report.get("state") != "complete":
        return None, []
    allowed, _ = accepted(exceptions_path, today)
    already = {name.strip() for name in (repaired or "").split(",") if name.strip()}
    rows = []
    for item in problems(report):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", ""))
        kind = str(item.get("kind", ""))
        repair = str(item.get("repair", ""))
        targets = sorted(str(target) for target in item.get("targets", []))
        row = {
            "kind": kind,
            "name": name,
            "status": str(item.get("status", "")),
            "detail": str(item.get("detail", "")),
            "repair": repair,
            "targets": targets,
        }
        if name in allowed:
            entry = allowed[name]
            row["action"] = "accepted"
            row["why"] = f"accepted until {entry['expires']}: {entry['reason']}"
        elif repair == "restart" and name not in already:
            row["action"] = "restart"
            # Present tense on purpose: the container's report is written by the checker, which
            # cannot know whether the launcher has already spent its restart, so a promise that it
            # "will" restart could be read after a repair had already failed.
            row["why"] = ("the launcher owns a restart for it (" + " ".join(targets) + ")")
        else:
            row["action"] = "blocked"
            if name in already and repair == "restart":
                # Sorted, because this sentence names the same containers the restart command did,
                # and two spellings of one action reads as two actions.
                row["why"] = (
                    f"restarted {' '.join(targets)} and it still fails, so the cause is inside "
                    "that service rather than in its being up"
                )
            else:
                row["why"] = str(item.get("why") or "no repair is declared for this result")
        rows.append(row)
    return report, rows


def query(report_path, select, exceptions_path, repaired, today):
    """Print one projection of a report, for the launcher to act on without parsing JSON itself.

    Keeping the parsing here is what stops the shell from holding a second idea of what a problem
    is; the classification itself lives in :func:`attention`, shared with the session's notice.
    """
    report, rows = attention(report_path, exceptions_path, today, repaired)
    # An absent, malformed or still-pending report yields no rows, but it is not the same as a
    # verdict with nothing wrong in it: printing the zero counts would say "all clear" about a pass
    # that has not finished, which is the one misreading this whole projection exists to prevent.
    if report is None:
        return 0
    counts = {"restart": 0, "blocked": 0, "accepted": 0}
    for row in rows:
        counts[row["action"]] += 1
    if select == "summary":
        print(" ".join(f"{key}={counts[key]}" for key in ("restart", "blocked", "accepted")))
        return 0
    if select == "restart":
        names = [row["name"] for row in rows if row["action"] == "restart"]
        if names:
            # The container list ready to pass to compose, with the check names beside it: the
            # set arithmetic belongs here rather than in a shell read loop rebuilding an array.
            targets = sorted({target for row in rows if row["action"] == "restart"
                              for target in row["targets"]})
            print("names\t" + ",".join(names))
            print("targets\t" + " ".join(targets))
        return 0
    for row in rows:
        if select == "blocked" and row["action"] == "blocked":
            print(f"{row['kind']}\t{row['name']}\t{row['why']}")
        elif select == "accepted" and row["action"] == "accepted":
            print(f"{row['name']}\t{row['why'].removeprefix('accepted ')}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("pending", "collect", "query"))
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--run-id")
    parser.add_argument("--mode", choices=("quick", "full"))
    parser.add_argument("--select", choices=("restart", "blocked", "accepted", "summary"))
    parser.add_argument("--exceptions", type=Path, default=None,
                        help="defaults to service-check-exceptions.json at the repository root")
    parser.add_argument("--repaired", default="", help=argparse.SUPPRESS)
    parser.add_argument("--today", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.command == "query":
        if args.select is None:
            parser.error("query requires --select")
        today = args.today or datetime.now(UTC).date().isoformat()
        exceptions = args.exceptions or (
            Path(__file__).resolve().parents[1] / "service-check-exceptions.json")
        return query(args.report, args.select, exceptions, args.repaired, today)
    if args.run_id is None or args.mode is None:
        parser.error(f"{args.command} requires --run-id and --mode")
    if args.command == "pending":
        pending(args.report, args.run_id, args.mode)
        return 0
    if args.source is None:
        parser.error("collect requires --source")
    return 0 if collect(args.source, args.report, args.run_id, args.mode) else 1


if __name__ == "__main__":
    raise SystemExit(main())
