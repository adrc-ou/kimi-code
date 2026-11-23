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
import signal
import struct
import sys
import termios
import tty
from pathlib import Path  # noqa: E402

import ansi
import board
from ui.app import live as live_poll
from ui.app.overlay import UIState, dispatch  # noqa: E402
from ui.glyph.tier import NF_G, PLAIN_G
from ui.model import messages
from ui.model.messages import Resized  # noqa: E402
from ui.replay import model_from_report  # noqa: E402
from ui.shell import (
    handoff,  # noqa: E402
    keymap,  # noqa: E402
    loop,  # noqa: E402
)

TIOWINSZ = getattr(termios, "TIOCGWINSZ", 0x5413)
MIN_COLS, MIN_ROWS = 20, 6          # below this there is no layout left to draw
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


def props_from_report(path):
    """Props built from a captured report, or None when no report was asked for.

    Read once, at start-up. A replay is a snapshot and says so; re-reading the file on every frame
    would make the board look live without it being live, which is the worse of the two options.
    """
    if not path:
        return None
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return board.props_from_model(model_from_report(payload)[0])


def frame(cols, rows, tier, draining=False, quiet=False, refused=0, props=None):
    g = NF_G if tier == "nerd" else PLAIN_G
    return board.draw_board(cols, rows, g, draining=draining, quiet=quiet,
                          refused=refused, p=props)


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
        self.release()
        if self.saved is not None:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
        return False

    def release(self) -> bool:
        """Hand the window back to the terminal's normal buffer. Idempotent.

        Returns whether anything was actually released. A second call is a no-op with a false
        answer, because the cleanup path and the happy path both call this and only the first owns
        the escape sequence -- writing ALT_OFF twice would drop the operator out of a buffer they
        were never in.
        """
        if not self.active:
            return False
        self.write(ansi.RESET + ansi.SHOW_CURSOR + ansi.ALT_OFF)
        self.active = False
        return True

    def reclaim(self) -> bool:
        """Take the alternate screen again after a `release`.

        The caller must follow this with a full repaint, never a diff: everything painted before the
        release is gone from the terminal's memory, so a diff would compare against a grid the
        screen no longer holds and show a half-rebuilt board.
        """
        if self.active:
            return False
        self.write(ansi.ALT_ON + ansi.HIDE_CURSOR + ansi.CLEAR)
        self.active = True
        return True

    def write(self, data):
        # One write per frame. Splitting a frame across writes is how a repaint tears:
        # the terminal can show the top of the new frame above the bottom of the old.
        self.stream.write(data)
        self.stream.flush()


def run(tier, drain=False, quiet=False, out=None, props=None, live=None):
    """Drive the board.

    `live` is a `ui.app.live.LiveBoard` already loaded with its sources. When it is absent the frame
    is painted from `props`, which is what the mockup and the golden frames do; when it is present
    the props come from the model the poll loop folds, and the first frame is painted before any
    source has answered -- an empty board that says so, rather than a delay before anything appears.
    """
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
    # The interface's own state: which view is open, which modes are on. Deliberately
    # separate from the data model -- a mode is not a fact about the stack (M20).
    ui = UIState()

    def on_message(message):
        """Translate a message into an action; the return value is what may skip a paint."""
        nonlocal want_refresh
        if isinstance(message, messages.SourceRead):
            return live.apply(message.reading)
        if isinstance(message, loop.Keypress):
            key = message.text
            if key == "\x1b" and ui.overlays.showing:
                # Escape closes a view, and at the bottom of the stack it does nothing rather than
                # quitting. Quitting from a terminal is a deliberate act with its own key; a user
                # backing out of a drill-down must not be able to end the harness by accident.
                ui.overlays.pop()
                return "layout"
            if any(ch in QUIT_KEYS for ch in key):
                raise loop.Quit
            action = keymap.lookup(keymap.DASHBOARD, key)
            if action is not None:
                return dispatch(ui, action, shell=lambda: handoff.run_handoff(screen))
            if key == loop.TerminalEvents.REFRESH:
                # Ctrl-L: the operator can see a damaged screen before this program can. Handled
                # here rather than as a keymap binding because it is a terminal convention, in the
                # family of Ctrl-C, and adding it to the legend would lengthen the approved footer
                # for a key that is not a feature of this program.
                want_refresh = True
            return "none"          # a keypress is not itself a state change
        return message.affects

    try:
        with screen:
            previous = None
            want_refresh = False

            def paint(kind):
                """Rebuild the frame and emit it. The only place this program writes a frame."""
                nonlocal previous, want_refresh
                cols, rows = term_size(screen.fd)
                cv = frame(cols, rows, tier, draining=ui.modes.on("drain") or drain,
                           quiet=quiet, refused=ui.modes.shown,
                           props=board.props_from_model(live.model) if live is not None
                           else props)
                # A layout change cannot trust the stored grid: every coordinate the diff compares
                # against may have moved. A paint change can, which is what keeps a ticking counter
                # at a few hundred bytes instead of a full redraw.
                if kind == "layout" or want_refresh or previous is None:
                    want_refresh = False
                    screen.write(ansi.CLEAR)
                    screen.write(ansi.paint(cv))
                else:
                    screen.write(ansi.paint(cv, previous))
                previous = cv

            terminal = loop.TerminalEvents(stdin_fd, resize[0])
            # A live board waits on its sources' own deadlines; the mockup blocks forever, which is
            # the M5 property the golden frames are measured against and must not silently change.
            waiter = (live_poll.Poller(live, terminal) if live is not None else terminal)
            driver = loop.Loop(wait=waiter, on_message=on_message, paint=paint)
            # The first frame is not caused by anything; it is the reason the program is running.
            driver.submit(Resized(*term_size(screen.fd)))
            driver.flush()
            driver.run()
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
    ap.add_argument("--replay", metavar="REPORT",
                    help="paint from a captured proxy report instead of the static fixtures; "
                         "proves the data path end to end without needing a running stack")
    ap.add_argument("--live", metavar="REPORT",
                    help="drive the board for real from the file the probe rewrites, polling it on "
                         "the published cadence; the one mode that repaints because something "
                         "changed rather than because the file was read at start-up")
    ap.add_argument("--snapshot", metavar="COLSxROWS",
                    help="print one frame at this size and exit (no terminal needed)")
    ap.add_argument("--format", choices=("text", "ansi", "json"), default="text")
    args = ap.parse_args(argv)

    replayed = props_from_report(args.replay)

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
            print(render_json(cols, rows, args.tier, draining=args.drain, quiet=args.quiet,
                              props=replayed))
        elif args.format == "ansi":
            sys.stdout.write(ansi.paint(frame(cols, rows, args.tier, draining=args.drain,
                                              quiet=args.quiet)))
        else:
            print(render_text(cols, rows, args.tier, draining=args.drain, quiet=args.quiet,
                          props=replayed))
        return 0

    if not sys.stdout.isatty():
        print("dashboard: stdout is not a terminal; use --snapshot COLSxROWS",
              file=sys.stderr)
        return 2

    live_board = None
    if args.live:
        # Named rather than shadowing `board`, which is this program's painting module.
        from ui.source.proxy import ProxySource

        live_board = live_poll.LiveBoard((ProxySource(Path(args.live)),))
    return run(args.tier, drain=args.drain, quiet=args.quiet, props=replayed,
               live=live_board)


if __name__ == "__main__":
    sys.exit(main())
