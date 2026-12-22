#!/usr/bin/env python3
"""Name the session wire logs worth reading out of the agent's Kimi home.

Two readers exist. The launcher measures what this launch's prompts actually cost, and
``./prompts.sh --live`` reports that measurement on request. Both want a handful of
``sessions/<work>/<session>/agents/<agent>/wire.jsonl`` files, and both used to obtain them the
expensive way: the launcher grepped every log on the volume for a ``profile.bind`` record, which
answers from last month's session before anyone has typed anything, and the readers then exported
the whole home to parse them. That home is a named volume nothing prunes -- measured at 2.5 GB over
53,044 files and 475 wire logs on a harness a few weeks old -- so a whole-directory read costs more
at every launch rather than a fixed amount, and it crosses the container boundary to do it.

Selection is therefore ordered by cost, which is the reason this is a program rather than a shell
pipeline: stat the tree, sort by mtime, drop anything that predates the caller's own baseline, and
only then open the survivors to test their contents. A caller that asks for nothing but the newest
logs never reads a byte of history it will not use.

Paths print relative to the home, one per line, so the caller can hand them straight to ``tar`` and
what unpacks lands where :data:`tools.prompt_measure.WIRE_GLOB` reads it.

Read-only. Nothing here writes, moves, or deletes, and no path is printed outside the home it was
given. It runs inside the agent container, where that home is a volume; the caller is the only
thing that carries a file across the boundary.
"""

from __future__ import annotations

import argparse
import stat
import sys
from pathlib import Path

#: Kimi owns this layout, so the name match walks the tree rather than assuming a depth: an
#: upgrade that re-nests a session must cost a missing row, never a failed launch. This is the
#: same tolerance ``tools/prompt_measure.py`` applies to its own glob for the same reason.
WIRE_NAME = "wire.jsonl"

#: What the walk costs on a volume holding years of sessions, expressed as a ceiling rather than a
#: promise: a caller that names no limit gets this many newest logs. The launcher passes a wider
#: cap because one launch can fan out into many agent logs; nobody wants an unbounded list, because
#: an unbounded list is the whole-home read wearing a different hat.
DEFAULT_LIMIT = 24


def wire_logs(home: Path) -> list[tuple[float, Path]]:
    """Every plain wire log under ``home/sessions`` as ``(mtime, path)``, newest first.

    Sorting on mtime is what makes a limit mean "the newest", and the stamp is carried out of the
    walk rather than taken again by the caller because a session directory can be removed while
    Kimi is writing: one entry that vanished between the stat and the read is a shorter answer, not
    an exception from a diagnostic.

    ``lstat`` rather than ``stat``, and regular files only, because the answer is a list of names
    the caller hands to ``tar``. A link, a directory, or a fifo wearing this name is not a log, and
    printing one would have the launcher copy something other than the file it meant to measure.
    """
    sessions = home / "sessions"
    if not sessions.is_dir():
        return []
    stamped = []
    for path in sessions.rglob(WIRE_NAME):
        try:
            info = path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        stamped.append((info.st_mtime, path))
    return sorted(stamped, key=lambda entry: (-entry[0], str(entry[1])))


def _holds(path: Path, marker: str) -> bool:
    """Whether one log's text contains ``marker``, treating an unreadable file as a no.

    A wire log is append-only and can be mid-write, and a torn tail or an unreadable file says
    nothing about the record type being looked for. Losing a row is the cost here, never the run:
    the launcher retries on its next poll and the measurement keeps whatever else answered.
    """
    try:
        return marker in path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def select(
    home: Path, *, newer_than: Path | None = None, require: str = "", limit: int = 0
) -> list[Path]:
    """The newest logs this caller may want, in the order that costs the least to work out.

    ``newer_than`` is a marker file, not a timestamp, so both ends of the comparison are read by
    the same clock: the launcher touches it the moment the container first answers, and "newer"
    then means exactly "written during this launch". It is applied before ``require`` because a
    stat is cheap and a read is not -- that ordering is the entire reason a launch no longer reads
    every session it has ever had in order to decide whether to read one of them.
    """
    entries = wire_logs(home)
    if newer_than is not None:
        try:
            baseline = newer_than.stat().st_mtime
        except OSError:
            return []
        entries = [entry for entry in entries if entry[0] > baseline]
    paths = [path for _mtime, path in entries]
    if require:
        paths = [path for path in paths if _holds(path, require)]
    return paths[:limit] if limit > 0 else paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools/session_logs.py", description=__doc__)
    parser.add_argument("--home", type=Path, default=Path("/home/agent/.kimi-code"),
                        help="The agent's Kimi home, as seen from inside the container.")
    parser.add_argument("--newer-than", type=Path, default=None, metavar="MARKER",
                        help="Only logs modified after this file's own modification time.")
    parser.add_argument("--require", default="", metavar="TEXT",
                        help="Only logs whose contents include TEXT. Reads the survivors, so "
                             "combine it with --newer-than rather than using it alone.")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT,
                        help="Cap the answer at this many newest logs (0 for no cap).")
    args = parser.parse_args(argv)
    if not args.home.is_dir():
        print(f"{args.home} is not a directory", file=sys.stderr)
        return 1
    for path in select(
        args.home, newer_than=args.newer_than, require=args.require, limit=args.limit
    ):
        print(path.relative_to(args.home))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
