#!/usr/bin/env python3
"""The approved picture, recorded, and the comparison that says when it has moved.

This is step 0 of the conversion in ``docs/dashboard-architecture.md``: before any layer is split,
moved or retokened, the approved mockup is captured as 28 grids and every later step must reproduce
them byte for byte. It is the load-bearing safety device of the whole plan. The conversion's
acceptance criterion for steps 1 through 5 is "the golden grids are identical", which is only an
executable statement once the grids are stored somewhere, and "identical" is the strongest possible
form of "I changed the architecture and not the picture".

Twenty-eight is ``spec.frames()``: seven approved terminal shapes from ``SHAPES``, in both glyph
registers, in both alarm states. The shapes are the ones the design was signed off at, including the
80x24 support floor, the 86x62 portrait window and the 232x58 ultrawide, so a refactor cannot pass
by happening to be right at one size.

What is recorded per cell is the character *and* the ``(foreground, background)`` pair, because a
grid that compares on characters alone would let a legibility regression through unchanged — a label
painted in the page colour over the page ground has the same text and no reader. Colour pairs are
interned into a per-frame palette, which is what keeps 28 full grids at roughly a tenth of a
megabyte: a frame uses around eighty of them and every cell then costs an integer.

The comparison reports the first differences with coordinates rather than a boolean, because the
failure this exists to catch is "something moved on row 31 of the plain register at 104 columns",
and a check that cannot say where is a check that costs an hour of bisection every time it fires.

Usage::

    python3 -m ui.audit.golden verify     # the gate; nonzero exit when the picture moved
    python3 -m ui.audit.golden write      # recapture, after a deliberate, reviewed change
    python3 -m ui.audit.golden report     # what is stored, per frame
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
if str(_HERE.parent.parent) not in sys.path:  # tools/ on the path, the way tools/tui is imported
    sys.path.insert(0, str(_HERE.parent.parent))

from ui import PROTOCOL_VERSION  # noqa: E402

#: The commit whose board is the approved picture. ``9606d10`` is the mockup exactly as the operator
#: signed it off. ``docs/dashboard-architecture.md`` calls it "the regression test for all of them",
#: and a named revision is the only form of that sentence which cannot quietly mean "whatever it
#: looked like last week". Recapturing does not change this line: ``write`` records a new working
#: tree's hash alongside it, so a diff of this constant is a diff of a deliberate re-approval.
APPROVED_COMMIT = "9606d10f0b54d593598ed8805a0a5e9efd9bce90"

#: Where the recorded picture lives. Inside the package rather than beside the tests, because it is
#: an input the engine reads, not an artefact a run produces.
STORE = _HERE / "approved.json.gz"

#: The module that owns the approved shape list today, and the one that will own it after step 1.
#: Resolved in order, so the goldens survive the move without a commit that is deliberately red:
#: ``dashboard`` is deleted by step 1's last edit, and the fallback is what lets the split land in
#: reviewable pieces rather than one unreviewable one.
#:
#: This is the *spec* module rather than the board, because the spec is what enumerates the approved
#: shapes and it imports the board itself. The current copy uses flat imports (``from board import
#: *``), so its own directory goes on the path with it; the ``ui.`` candidate needs no such help.
_SPECS = ("ui.showcase.spec", "spec")
_LEGACY_DIR = _HERE.parents[2] / "dashboard"

_cache: dict[str, Any] | None = None


def spec() -> Any:
    """The conformance driver, whichever layer the board currently lives in."""
    global _cache
    if _cache is not None:
        return _cache
    import importlib

    for name in _SPECS:
        try:
            _cache = importlib.import_module(name)
            return _cache
        except ImportError:
            continue
    if _LEGACY_DIR.is_dir() and str(_LEGACY_DIR) not in sys.path:
        sys.path.insert(0, str(_LEGACY_DIR))
        for name in _SPECS:
            try:
                _cache = importlib.import_module(name)
                return _cache
            except ImportError:
                continue
    raise RuntimeError(f"no board implementation importable from {_SPECS}")


def encode_grid(cv: Any) -> dict[str, Any]:
    """A grid as characters plus interned colour pairs.

    Interning is worth the two extra lines: ``fingerprint()`` hands back the same few dozen
    ``(fg, bg)`` tuples tens of thousands of times per frame, and writing each one out in full would
    buy nothing and cost an order of magnitude of fixture.
    """
    palette: dict[tuple[str | None, str | None], int] = {}
    order: list[str] = []
    attrs: list[list[int]] = []
    for row in cv.fingerprint():
        out: list[int] = []
        for pair in row:
            if pair not in palette:
                palette[pair] = len(order)
                order.append(f"{pair[0] or ''}|{pair[1] or ''}")
            out.append(palette[pair])
        attrs.append(out)
    return {
        "w": cv.w,
        "h": cv.h,
        "chars": cv.plain().split("\n"),
        "palette": order,
        "attrs": attrs,
    }


def capture() -> dict[str, Any]:
    """Paint every approved frame and encode it."""
    driver = spec()
    frames = {}
    for label, _W, _H, _dr, cv in driver.frames():
        frames[label] = encode_grid(cv)
    return {
        "protocol": PROTOCOL_VERSION,
        "approved_commit": APPROVED_COMMIT,
        "captured_from_module": getattr(driver, "__name__", "?"),
        "shapes": [list(shape) for shape in driver.SHAPES],
        "frames": frames,
    }


def write() -> str:
    """Recapture the approved picture. Deliberate, reviewed, and expected to be rare."""
    document = capture()
    body = json.dumps(document, separators=(",", ":"), sort_keys=True).encode()
    STORE.write_bytes(gzip.compress(body, 9, mtime=0))
    return f"{len(document['frames'])} frames, {STORE.stat().st_size:,} bytes"


def load() -> dict[str, Any]:
    """The stored picture, or an empty document when it has never been written."""
    if not STORE.exists():
        return {"frames": {}}
    with gzip.open(STORE, "rb") as handle:
        return json.loads(handle.read().decode())


def decode(frame: dict[str, Any]) -> list[list[tuple[str, str, str]]]:
    """A stored or captured frame as rows of ``(char, foreground, background)``.

    Comparison and reporting both work on this, never on the encoded form. Palette order is
    incidental state — it records the order cells happened to *ask* for a colour, so step 3's change
    from computing derived colours at paint time to resolving them once at startup will renumber the
    whole table without moving a single pixel. A golden that compared indices would fail that
    refactor for the wrong reason, and a check that fires on correct changes teaches its readers to
    ignore it.
    """
    palette = frame["palette"]
    rows: list[list[tuple[str, str, str]]] = []
    # Deliberately not strict: a stored frame whose rows and attributes disagree is corrupt input,
    # and decode must yield something the comparison can call different rather than raise.
    for text, attr in zip(frame["chars"], frame["attrs"], strict=False):
        rows.append([(char, *palette[index].split("|", 1))
                     for char, index in zip(text, attr, strict=False)])
    return rows


def picture_of(cv):
    """A freshly painted canvas as resolved rows, the same form the stored grids decode to.

    Tests that want to compare two boards they just drew need this, and going through
    ``decode(encode(cv))`` rather than reading the grid directly means they compare exactly what the
    golden comparison compares -- so a test cannot pass on a representation the gate does not use.
    """
    return decode(encode_grid(cv))


def describe(stored: dict[str, Any], actual: dict[str, Any]) -> str:
    """The first few cells that differ, with coordinates and both answers.

    Rows are compared one at a time and only a mismatching row is expanded into cells, because a
    resize bug changes every row and reporting 7,680 of them would hide the one sentence that says
    what happened.

    This never raises, including on a stored frame that is internally inconsistent. A reporter that
    crashes on a malformed fixture takes the diagnosis down with it, and "the golden store is
    corrupt" is itself the answer the caller needs (M25).
    """
    rows = min(len(stored["chars"]), len(stored["attrs"]),
               len(actual["chars"]), len(actual["attrs"]))
    if rows == 0:
        return "empty frame"
    if len(stored["chars"]) != len(actual["chars"]):
        return (f"height {len(stored['chars'])} -> {len(actual['chars'])} rows "
                f"(declared {stored['h']}/{actual['h']})")
    if stored["h"] != actual["h"]:
        return f"declared height {stored['h']} -> {actual['h']}"
    if stored["w"] != actual["w"]:
        return f"width {stored['w']} -> {actual['w']}"
    want = decode(stored)
    got = decode(actual)
    problems: list[str] = []
    for row in range(rows):
        want_row, got_row = want[row], got[row]
        if want_row == got_row:
            continue
        for col, (was, now) in enumerate(zip(want_row, got_row, strict=False)):
            if was == now:
                continue
            if was[0] != now[0]:
                problems.append(f"r{row} c{col} char {was[0]!r} -> {now[0]!r}")
            else:
                problems.append(f"r{row} c{col} colour "
                                f"{was[1] or '-'}/{was[2] or '-'} "
                                f"-> {now[1] or '-'}/{now[2] or '-'}")
            if len(problems) >= 4:
                return "; ".join(problems)
    if len(want) != len(got) or any(len(a) != len(b) for a, b in zip(want, got, strict=False)):
        problems.append("row lengths differ")
    return "; ".join(problems) or "differs without a differing cell"


def verify() -> list[str]:
    """Every way the painted picture has moved from the approved one. Empty means unchanged."""
    stored = load()
    if not stored["frames"]:
        return ["no golden picture is stored; run `python3 -m ui.audit.golden write`"]
    problems: list[str] = []
    if stored.get("protocol") != PROTOCOL_VERSION:
        problems.append(f"stored protocol {stored.get('protocol')!r} != {PROTOCOL_VERSION!r}")
    actual = capture()
    want, got = stored["frames"], actual["frames"]
    for label in sorted(set(want) - set(got)):
        problems.append(f"{label}: approved but no longer painted")
    for label in sorted(set(got) - set(want)):
        problems.append(f"{label}: painted but never approved")
    for label in sorted(set(want) & set(got)):
        if decode(want[label]) != decode(got[label]):
            problems.append(f"{label}: {describe(want[label], got[label])}")
    return problems


def report() -> str:
    """What is on record, so a reviewer can see the set without decompressing it by hand."""
    stored = load()
    lines = [
        f"approved commit {stored.get('approved_commit', APPROVED_COMMIT)}",
        f"protocol {stored.get('protocol')} · captured from {stored.get('captured_from_module')}",
        f"{len(stored['frames'])} frames, {STORE.stat().st_size if STORE.exists() else 0:,} bytes",
    ]
    for label in sorted(stored["frames"]):
        frame = stored["frames"][label]
        lines.append(f"  {label:<40} {frame['w']:>3}x{frame['h']:<3} "
                     f"{len(frame['palette']):>3} colour pairs")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    command = (argv or sys.argv[1:] or ["verify"])[0]
    if command == "write":
        print(f"wrote {write()}")
        return 0
    if command == "report":
        print(report())
        return 0
    if command != "verify":
        print(f"unknown command {command!r}; expected verify, write or report", file=sys.stderr)
        return 2
    problems = verify()
    for line in problems[:20]:
        print(f"  GOLDEN {line}")
    if problems:
        print(f"\nFAIL: the picture moved in {len(problems)} of the approved frames")
        return 1
    print(f"PASS: {len(load()['frames'])} approved frames reproduced exactly")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
