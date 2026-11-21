"""The terminal front end: raw mode, size detection, resize repaint, quit.

Nothing in here decides what the dashboard looks like -- ``board.py`` owns that, and the
browser previews are generated from the same functions. This module's whole job is to
put a frame on a terminal and keep it correct when the window changes underneath it.

The data is static by design. There is no timer, no poll, and no redraw loop: the frame
is drawn on start, on resize, and on resume, and otherwise left alone, because a
dashboard that repaints 60 times a second while showing nothing new is just fan noise.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import select
import signal
import struct
import sys
import termios
import tty

import ansi
import board
from ui.glyph.tier import NF_G, PLAIN_G

TIOWINSZ = getattr(termios, "TIOCGWINSZ", 0x5413)
MIN_COLS, MIN_ROWS = 20, 6          # below this there is no layout left to draw
IDLE_REPAINT = 20.0                 # seconds before an idle frame is re-asserted
QUIT_KEYS = frozenset({"q", "Q", "\x1b", "\x03", "\x04"})


def term_size(fd):
    """Current window size: the kernel first, the environment second, a floor last.

    The ioctl is the only answer that tracks a live resize. ``COLUMNS``/``LINES`` exist
    for pipes and for shells that export a stale snapshot, and reading them after the
    ioctl is what makes the program usable when stdout is redirected for a snapshot.
    """
    try:
        packed = fcntl.ioctl(fd, TIOWINSZ, b"\0" * 8)
        rows, cols = struct.unpack("HH", packed[:4])
        if cols >= MIN_COLS and rows >= MIN_ROWS:
            return int(cols), int(rows)
    except OSError:
        pass
    env_cols = os.environ.get("COLUMNS", "")
    env_rows = os.environ.get("LINES", "")
    if env_cols.isdigit() and env_rows.isdigit():
        return max(MIN_COLS, int(env_cols)), max(MIN_ROWS, int(env_rows))
    return 80, 24


def frame(cols, rows, tier, draining=False, quiet=False):
    g = NF_G if tier == "nerd" else PLAIN_G
    return board.draw_board(cols, rows, g, draining=draining, quiet=quiet)


def render_text(cols, rows, tier, **kw):
    """A plain-text frame, for tests and for piping somewhere that has no colour."""
    cv = frame(cols, rows, tier, **kw)
    return "\n".join("".join(c[0] for c in row).rstrip() for row in cv.g)


def render_json(cols, rows, tier, **kw):
    """The frame as a cell grid: character, ink, surface.

    This is the shape the browser preview is built from, so a snapshot taken here can be
    compared, cell by cell, against a snapshot of the mockup. That comparison is the
    actual definition of "looks the same as the spec".
    """
    cv = frame(cols, rows, tier, **kw)
    return json.dumps(
        {"cols": cols, "rows": rows, "tier": tier, "base": cv.base,
         "cells": [[[c[0], c[1] or cv.base, c[2] or cv.base] for c in row]
                   for row in cv.g]})


class Screen:
    """Ownership of the terminal for the lifetime of one dashboard."""

    def __init__(self, stream):
        self.stream = stream
        self.fd = stream.fileno()
        self.saved = None
        self.active = False

    def __enter__(self):
        self.saved = termios.tcgetattr(self.fd)
        tty.setcbreak(self.fd)              # char-at-a-time, echo off, ISIG kept so
                                            # Ctrl-C still raises and the finally runs
        self.active = True
        self.write(ansi.ALT_ON + ansi.HIDE_CURSOR + ansi.CLEAR)
        return self

    def __exit__(self, *exc):
        if self.active:
            self.write(ansi.RESET + ansi.SHOW_CURSOR + ansi.ALT_OFF)
        if self.saved is not None:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
        return False

    def write(self, data):
        # One write per frame. Splitting a frame across writes is how a repaint tears:
        # the terminal can show the top of the new frame above the bottom of the old.
        self.stream.write(data)
        self.stream.flush()


def run(tier, drain=False, quiet=False, out=None):
    stream = out or sys.stdout
    screen = Screen(stream)
    resize = os.pipe()
    os.set_blocking(resize[0], False)
    os.set_blocking(resize[1], False)

    def on_winch(signum, _frame):
        try:
            os.write(resize[1], b"r")
        except OSError:
            pass          # a full pipe already means a resize is pending

    def on_cont(signum, _frame):
        try:
            os.write(resize[1], b"c")
        except OSError:
            pass

    prev_winch = signal.signal(signal.SIGWINCH, on_winch)
    prev_cont = signal.signal(signal.SIGCONT, on_cont)
    stdin_fd = sys.stdin.fileno()
    force_full = False
    try:
        with screen:
            previous = None
            while True:
                cols, rows = term_size(screen.fd)
                # A resize, a resume, or a lost terminal makes every stored coordinate
                # wrong, so the diff path is dropped and the grid is painted from scratch.
                resized = (previous is not None
                           and (previous.w, previous.h) != (cols, rows))
                if resized or force_full or previous is None:
                    screen.write(ansi.CLEAR)
                    previous = None
                force_full = False
                cv = frame(cols, rows, tier, draining=drain, quiet=quiet)
                screen.write(ansi.paint(cv, previous))
                previous = cv

                # Block until a key or a resize arrives, then come back here and settle
                # the size properly -- the signal only says "something changed".
                while True:
                    ready, _, _ = select.select([stdin_fd, resize[0]], [], [], IDLE_REPAINT)
                    if ready:
                        break
                    # Nothing happened for a while, so put the same frame back. A
                    # console switch or a reattached multiplexer pane can hand the
                    # program a blank or half-damaged screen with no signal at all,
                    # and an idle redraw is the only thing that recovers from it.
                    screen.write(ansi.CLEAR + ansi.paint(previous))
                if resize[0] in ready:
                    try:
                        flags = os.read(resize[0], 64)
                    except OSError:
                        flags = b"r"
                    force_full = b"c" in flags       # SIGCONT: assume the screen is gone
                    continue
                key = os.read(stdin_fd, 32).decode("utf-8", "replace")
                if not key:                          # stdin closed (detached, `yes | ...`)
                    return 0
                if any(ch in QUIT_KEYS for ch in key):
                    return 0
    finally:
        signal.signal(signal.SIGWINCH, prev_winch)
        signal.signal(signal.SIGCONT, prev_cont)
        os.close(resize[0])
        os.close(resize[1])


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="dashboard",
        description="The harness dashboard, frozen at the approved mockup. "
                    "Static data: this renders the layout, not the stack.")
    # Not `required`: `--check` covers both registers itself and ignores this, so demanding it
    # there made the flag that selects one register look like it selected which checks ran.
    ap.add_argument("--tier", choices=("nerd", "plain"),
                    help="glyph tier: nerd needs Hack Nerd Font Mono, plain needs nothing")
    ap.add_argument("--drain", action="store_true", help="show the stop-when-finished banner")
    ap.add_argument("--quiet", action="store_true", help="no active alarms (the calm card)")
    ap.add_argument("--check", action="store_true",
                    help="run the board's conformance checks and exit (no terminal "
                         "needed; covers BOTH registers, so --tier is ignored)")
    ap.add_argument("--snapshot", metavar="COLSxROWS",
                    help="print one frame at this size and exit (no terminal needed)")
    ap.add_argument("--format", choices=("text", "ansi", "json"), default="text")
    args = ap.parse_args(argv)

    if not args.check and args.tier is None:
        ap.error("--tier is required when rendering a frame (nerd or plain); "
                 "--check covers both registers and needs neither")

    if args.check:
        # Deliberately tier-independent, and `--tier` is ignored here on purpose: spec.check()
        # paints both glyph registers itself, so running this once per register computes the
        # identical nineteen checks twice over.
        import spec
        return spec.report()

    if args.snapshot:
        try:
            cols_s, rows_s = args.snapshot.lower().split("x")
            cols, rows = int(cols_s), int(rows_s)
        except ValueError:
            ap.error("--snapshot wants COLSxROWS, e.g. 160x48")
        if args.format == "json":
            print(render_json(cols, rows, args.tier, draining=args.drain, quiet=args.quiet))
        elif args.format == "ansi":
            sys.stdout.write(ansi.paint(frame(cols, rows, args.tier, draining=args.drain,
                                              quiet=args.quiet)))
        else:
            print(render_text(cols, rows, args.tier, draining=args.drain, quiet=args.quiet))
        return 0

    if not sys.stdout.isatty():
        print("dashboard: stdout is not a terminal; use --snapshot COLSxROWS",
              file=sys.stderr)
        return 2
    return run(args.tier, drain=args.drain, quiet=args.quiet)


if __name__ == "__main__":
    sys.exit(main())
