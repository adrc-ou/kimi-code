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
import dataclasses
import fcntl
import importlib.util
import json
import os
import signal
import struct
import sys
import termios
import time
from pathlib import Path  # noqa: E402

from board import cards as board
from board import outbound
from board import sources as board_sources
from board import views as board_views
from ui.app import live as live_poll
from ui.app.overlay import UIState, dispatch  # noqa: E402
from ui.glyph.tier import NF_G, PLAIN_G
from ui.model import messages
from ui.model.messages import Resized  # noqa: E402
from ui.replay import model_from_report  # noqa: E402
from ui.shell import (
    emit,  # noqa: E402
    handoff,  # noqa: E402
    keymap,  # noqa: E402
    loop,  # noqa: E402
)
from ui.shell.screen import Screen  # noqa: E402

TIOWINSZ = getattr(termios, "TIOCGWINSZ", 0x5413)
MIN_COLS, MIN_ROWS = 20, 6          # below this there is no layout left to draw

#: The board's two exit statuses, because ``start.sh`` is now the process that reads them: it stops
#: the harness on ``STOPPED`` and leaves it running on ``COULD_NOT_RUN``, printing what went wrong
#: instead. A defect in the interface must never cost the operator their session, so the asymmetry
#: has to be in the contract rather than in whoever is reading the code next.
#:
#: ``COULD_NOT_RUN`` is ``EX_TEMPFAIL`` (75) rather than a fresh number because a board that cannot
#: paint is exactly what that status means, and because the meaning survives someone else reading
#: the launcher. Anything else the process can exit with -- an uncaught exception, a signal -- is
#: treated by the launcher as a crash and gets the same treatment as this one.
STOPPED = 0
COULD_NOT_RUN = 75

#: Where ``tools/harness_snapshot.py`` leaves the host's facts inside this container. Overridable so
#: a test can hand the board a scripted snapshot; on the tmpfs by design, so it cannot outlive the
#: launch.
HOST_SNAPSHOT = os.environ.get("HARNESS_HOST_SNAPSHOT", "/tmp/agent-state/harness-snapshot.json")

#: The file the board appends host-action requests to, drained by the same collector that writes
#: `HOST_SNAPSHOT`. Same reasoning and same tmpfs: a request is session material, and it leaves the
#: container through no channel a port could be opened on.
HOST_REQUESTS = os.environ.get("HARNESS_HOST_REQUESTS", "/tmp/agent-state/board-requests.jsonl")

#: The loaded proxy probe, or None until the first live board asks for it. Declared here rather than
#: only inside `_probe` because a module global that a function reads before anything has assigned
#: it is a NameError on the launcher's only path -- see :func:`_probe`.
_PROBE = None

#: What the banner says while a lone `q` is waiting for its second press. A ladder like every other
#: string on the board, because at 80 columns the long rung simply does not fit and a truncated
#: confirmation is worse than a shorter one -- the operator would be confirming something they
#: cannot read. `Q` is included in the accepted keys by the keymap, not here.
#:
#: Every rung names the key, including the shortest: a banner that only asks a question is an
#: ambiguity, and the operator who cannot read *how* to answer it presses the key they just pressed.
QUIT_NOTICE = ("press q again to stop the harness  \u00b7  any other key cancels",
               "press q again to stop the harness", "q again to stop", "q again = stop")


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


def _drain_notice(reason: str) -> tuple[str, ...]:
    """The ladder a banner shows when a drain request came back refused.

    The longest rung quotes the host verbatim: "not wired to a launcher handle yet" says more than
    any paraphrase the board could invent. The shorter rungs drop the reason rather than clip it,
    because a truncated explanation reads as a bug in the board.
    """
    return (f"drain refused by the host  \u00b7  {reason}",
            "drain refused by the host", "drain refused")


def _notice(ui, model):
    """The banner this frame carries, or None when the board has nothing to say for itself.

    The quit question outranks everything: it is the only row that stops working if it is not
    answered. Below that sits whatever the host said about a drain, because the drain banner's slot
    is where an operator looks for the state of that request, and a refusal that only appeared in a
    panel they have since closed would leave the banner asserting a thing the host declined to do.
    """
    if ui.quitting:
        return QUIT_NOTICE
    if ui.modes.on("drain"):
        refused = outbound.answer_for(getattr(model, "host_actions", ()), "drain",
                                      ui.asked_id("drain"))
        if refused is not None and not refused.ok:
            return _drain_notice(refused.error or "no reason given")
        if ui.request_error("drain"):
            return _drain_notice(ui.request_error("drain"))
    return None


def _framed(p, ui):
    """Stamp the operator's terminal preferences onto the props a frame is about to be drawn with.

    The colour tier and the notification mode are facts about the terminal, not about the stack, so
    the model never carries them and no source reports them -- but the header prints them. A header
    naming a tier the process is not drawing in is the same class of wrong number this conversion
    has been removing all the way through, and doing it per frame is what makes a Settings change
    show up without a restart.
    """
    if p is None or ui.terminal is None:
        return p
    return dataclasses.replace(
        p, colour_tier=ui.terminal.colour_tier,
        notify="unfocused" if ui.terminal.notifications_enabled else "off")


def frame(cols, rows, tier, draining=False, quiet=False, refused=0, props=None, notice=None,
          view=None, model=None, state=None):
    g = NF_G if tier == "nerd" else PLAIN_G
    return board.draw_board(cols, rows, g, draining=draining, quiet=quiet,
                          refused=refused, p=props, notice=notice, view=view, model=model,
                          state=state)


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


def run(tier=None, drain=False, quiet=False, out=None, props=None, live=None,
        store=None, channel=None):
    """Drive the board.

    `live` is a `ui.app.live.LiveBoard` already loaded with its sources. When it is absent the frame
    is painted from `props`, which is what the mockup and the golden frames do; when it is present
    the props come from the model the poll loop folds, and the first frame is painted before any
    source has answered -- an empty board that says so, rather than a delay before anything appears.

    `tier` is an override for development. Left unset, the glyph register comes from the operator's
    saved preference and is re-read on every frame, so a change made in Settings shows up without a
    restart.

    `channel` is the board's outbound half, a `board.outbound.RequestChannel`. Left None on the mock
    path, where the panels that could ask the host say there is nobody to ask; the golden frames are
    painted through it, so they stay reproducible without a collector.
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
    # The preferences the frame draws with, read once per run: a glyph register is not re-probed
    # every repaint, but Settings does change it deliberately, so each frame asks the state rather
    # than remembering this answer. ``--tier`` overrides it for development, which is how the golden
    # capture keeps demanding both registers explicitly.
    store = store or board_views.TerminalStore()
    # The interface's own state: which view is open, which modes are on, what the operator has
    # chosen for their terminal. Deliberately separate from the data model -- a mode is not a fact
    # about the stack, and a preference is not a measurement (M20).
    ui = UIState()
    ui.terminal = store.load()
    views = board_views.build_views(store, channel=channel)

    def on_action(action):
        """Put a drain request on the wire, and remember where it was written down.

        The banner the mode draws says the harness was *asked*, which is the only claim this process
        is entitled to make: whether the stack is willing to stop when idle belongs to the proxy,
        and whatever the host thought of the request arrives back in the snapshot and is shown,
        refusal included. A write that failed is said too -- the drain banner is where an operator
        looks.
        """
        if channel is None:
            return
        entry, why = channel.ask(action)
        if entry is None:
            ui.request_failed(action, why)
        else:
            ui.ask(action, entry.id)

    def on_message(message):
        """Translate a message into an action; the return value is what may skip a paint."""
        nonlocal want_refresh
        if isinstance(message, messages.SourceRead):
            return live.apply(message.reading)
        if isinstance(message, loop.Keypress):
            key = message.text
            # The quit window is measured against the loop's clock, and an expiry that changes the
            # banner is itself a reason to repaint: an armed board that quietly unarms leaves the
            # operator reading an invitation to press a key that no longer does what it says.
            expired = ui.expire_quit(time.monotonic())
            if key == "\x1b":
                # Escape closes a view, and at the bottom of the stack it does nothing rather than
                # quitting. It was in the quit set until the harness made `q` the way to stop the
                # stack, at which point a stray Escape on the way out of a drill-down became a way
                # to lose a session.
                reach = dispatch(ui, "escape", now=time.monotonic())
                return "paint" if expired else reach
            table = keymap.DASHBOARD
            if ui.overlays.showing and key in {b.key for b in keymap.VIEW_TOGGLES}:
                # A digit means "choice N of this panel" only inside a panel. On the bare board the
                # same keystroke is unbound, and an unadvertised key that mutates a preference from
                # behind the dashboard is worse than a key that does nothing.
                table = keymap.VIEW_TOGGLES
            action = keymap.lookup(table, key)
            if action is not None:
                draining_before = ui.modes.on("drain")
                reach = dispatch(ui, action, shell=lambda: handoff.run_handoff(screen),
                                 now=time.monotonic(), views=views)
                if reach == "quit":
                    raise loop.Quit
                if action in ("drain", "cancel_drain"):
                    # Only a flip asks: the same key pressed twice is a request and then its
                    # withdrawal, and a host told to drain twice over has been told one thing.
                    if ui.modes.on("drain") != draining_before:
                        on_action("drain" if ui.modes.on("drain") else "cancel_drain")
                return reach
            if expired:
                return "paint"
            if key == loop.TerminalEvents.REFRESH:
                # Ctrl-L: the operator can see a damaged screen before this program can. Handled
                # here rather than as a keymap binding because it is a terminal convention, in the
                # family of Ctrl-C, and adding it to the legend would lengthen the approved footer
                # for a key that is not a feature of this program.
                want_refresh = True
            # A key the board does not answer is not a state change. It is also not swallowed in
            # silence when it landed while a mode was on -- that case is answered by the refusal
            # count in the banner, above.
            return "none"
        return message.affects

    try:
        with screen:
            previous = None
            want_refresh = False

            def paint(kind):
                """Rebuild the frame and emit it. The only place this program writes a frame."""
                nonlocal previous, want_refresh
                cols, rows = term_size(screen.fd)
                # Everything here is read per frame rather than remembered at start-up, and two of
                # those reads are the whole point: a glyph register changed in Settings has to show
                # on the next frame, and an open panel has to be drawn by the loop that owns the
                # overlay stack. A frame that asked once would be a board that silently stops
                # reflecting the operator's own actions.
                model = live.model if live is not None else None
                cv = frame(cols, rows, tier or ui.terminal.glyph_tier,
                           draining=ui.modes.on("drain") or drain,
                           quiet=quiet, refused=ui.modes.shown,
                           notice=_notice(ui, model),
                           view=ui.overlays.top.body if ui.overlays.top is not None else None,
                           model=model, state=ui,
                           props=_framed(board.props_from_model(model) if model is not None
                                         else props, ui))
                # A layout change cannot trust the stored grid: every coordinate the diff compares
                # against may have moved. A paint change can, which is what keeps a ticking counter
                # at a few hundred bytes instead of a full redraw.
                #
                # Arming the quit is a `paint` and not a `layout`, and that is deliberate even
                # though the banner row shifts every card down: a diff against the previous grid
                # rewrites every cell that moved, which is the same bytes a full redraw would
                # produce less the clear, and the stored grid is still the grid on screen. The
                # frames the goldens capture are painted through this same path.
                if kind == "layout" or want_refresh or previous is None:
                    want_refresh = False
                    screen.write(emit.CLEAR)
                    screen.write(emit.paint(cv))
                else:
                    screen.write(emit.paint(cv, previous))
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
        return STOPPED
    finally:
        signal.signal(signal.SIGWINCH, prev_winch)
        signal.signal(signal.SIGCONT, prev_cont)
        os.close(resize[0])
        os.close(resize[1])


def resolve_tier(cli_tier=None, store=None):
    """Which glyph register to draw in: the command line's, or the operator's saved preference.

    The flag outranks the file, and only for a developer: the launcher passes no flag at all, so the
    persisted ``plain`` default is what an operator sees on a first run, and changing it in Settings
    takes effect on the next frame rather than the next launch. That immediate application is safe
    because ``check_tier``/``same_roles`` and the grid-wide parity check already prove both
    registers occupy the same cells -- the guarantee was bought for exactly this.
    """
    if cli_tier:
        return cli_tier
    terminal = (store or board_views.TerminalStore()).load()
    return terminal.glyph_tier


def _probe():
    """``tools/proxy_stats.py``, loaded by path rather than by name, once per process.

    The probe is a launcher script, not a package member, and ``tools/`` is not a package either, so
    ``import proxy_stats`` would bind a flat copy alongside whatever the launcher already loaded --
    two ``WANTED`` tables in one process, with the goldens reading one and a live board reading the
    other. Loading the file under a name this module owns keeps exactly one definition of which
    fields the board expects and what "the proxy refused" means, which is the whole reason the board
    calls the probe instead of writing its own fetch.

    The single load is the same guarantee one level in: re-running the file per call would hand back
    a different `collect` each time, so a source built from one and a reader holding another would
    be two vocabularies in one board again. `_PROBE` below is therefore load-bearing state, and it
    has to start out defined -- this function once read it before it existed and took the launcher's
    whole first frame down with a NameError.
    """
    global _PROBE
    if _PROBE is None:
        path = Path(__file__).resolve().parents[1] / "proxy_stats.py"
        spec = importlib.util.spec_from_file_location("board_proxy_stats", path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"the proxy probe is missing: {path}")
        module = importlib.util.module_from_spec(spec)
        # dataclasses inside the probe resolve their string annotations through sys.modules, so the
        # module has to be registered before it is executed.
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _PROBE = module
    return _PROBE


def _live_source(target):
    """The proxy source `--live` asked for: the network, or a file the probe left behind.

    The two answer the same question and differ only in who carried the answer across, so both
    return a `Source` and the fold cannot tell them apart -- which is the point. A board that polled
    a file in development and the proxy in production would be testing a path nobody runs.
    """
    if target:
        from ui.source.proxy import ProxySource

        return ProxySource(Path(target))
    probe = _probe()
    from board.sources import NetworkProxySource

    return NetworkProxySource(probe.collect, probe.DEFAULT_URL)


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="board",
        description="The harness dashboard. Live when given --live or --replay; the approved "
                    "static picture otherwise, which is what the golden frames are captured from.")
    # Not `required`: `--check` covers both registers itself and ignores this, so demanding it
    # there made the flag that selects one register look like it selected which checks ran. It is
    # also no longer needed for a real frame, because the saved preference answers it.
    ap.add_argument("--tier", choices=("nerd", "plain"),
                    help="override the saved glyph tier (nerd needs Hack Nerd Font Mono, plain "
                         "needs nothing); with no flag, Settings decides")
    ap.add_argument("--drain", action="store_true", help="show the stop-when-finished banner")
    ap.add_argument("--quiet", action="store_true", help="no active alarms (the calm card)")
    ap.add_argument("--check", action="store_true",
                    help="run the board's conformance checks and exit (no terminal "
                         "needed; covers BOTH registers, so --tier is ignored)")
    ap.add_argument("--replay", metavar="REPORT",
                    help="paint from a captured proxy report instead of the static fixtures; "
                         "proves the data path end to end without needing a running stack")
    # `nargs="?"` with an empty const: bare `--live` polls the proxy directly, which is what the
    # launcher passes and what an operator never sees; `--live FILE` polls a file the probe left
    # behind, which is how a captured session is replayed and how the collector's output is
    # inspected.
    ap.add_argument("--live", metavar="REPORT", nargs="?", const="",
                    help="poll for real and repaint when a fact changes. With no REPORT, reads "
                         "the proxy's own endpoints in-network (the launcher's mode); with one, "
                         "watches the file a probe rewrote")
    ap.add_argument("--snapshot-host", metavar="PATH", default="",
                    help="where the host snapshot lands, for --live (default: the launcher's path)")
    ap.add_argument("--requests", metavar="PATH", default="",
                    help="where to write host actions, for --live (default: the launcher's path)")
    ap.add_argument("--snapshot", metavar="COLSxROWS",
                    help="print one frame at this size and exit (no terminal needed)")
    ap.add_argument("--format", choices=("text", "ansi", "json"), default="text")
    args = ap.parse_args(argv)
    store = board_views.TerminalStore()

    replayed = props_from_report(args.replay)

    if args.check:
        # Deliberately tier-independent, and `--tier` is ignored here on purpose: spec.check()
        # paints both glyph registers itself, so running this once per register computes the
        # identical nineteen checks twice over.
        from board import spec
        return spec.report()

    if args.snapshot:
        try:
            cols_s, rows_s = args.snapshot.lower().split("x")
            cols, rows = int(cols_s), int(rows_s)
        except ValueError:
            ap.error("--snapshot wants COLSxROWS, e.g. 160x48")
        if args.format == "json":
            print(render_json(cols, rows, resolve_tier(args.tier, store), draining=args.drain,
                              quiet=args.quiet, props=replayed))
        elif args.format == "ansi":
            sys.stdout.write(emit.paint(frame(cols, rows, resolve_tier(args.tier, store),
                                              draining=args.drain, quiet=args.quiet)))
        else:
            print(render_text(cols, rows, resolve_tier(args.tier, store), draining=args.drain,
                              quiet=args.quiet, props=replayed))
        return 0

    if not sys.stdout.isatty():
        # Not a failure of the harness and not a request to stop one: this program has no screen to
        # draw on, and the launcher that asked for it should keep the stack up and say so.
        print("dashboard: stdout is not a terminal; use --snapshot COLSxROWS",
              file=sys.stderr)
        return COULD_NOT_RUN

    live_board = None
    channel = None
    if args.live is not None:
        # Named rather than shadowing `board`, which is this program's painting module.
        #
        # Two sources, on two cadences, because they cross the boundary differently: the proxy
        # answers in-network at one second, and the host's own facts arrive in a file the launcher
        # pushes in on a slower cycle. A board with only the first has nothing true to say about
        # containers.
        sources = [_live_source(args.live)]
        snapshot = Path(args.snapshot_host or HOST_SNAPSHOT)
        sources.append(board_sources.HostSnapshotSource(snapshot))
        live_board = live_poll.LiveBoard(tuple(sources))
        # The same collector that delivers the snapshot drains the requests out of it, so the
        # channel exists exactly when there is a host on the other end of one. On `--replay` and on
        # the mock path there is not, and the panels say so rather than writing to a file nobody
        # reads.
        channel = outbound.RequestChannel(Path(args.requests or HOST_REQUESTS))
    return run(args.tier, drain=args.drain, quiet=args.quiet, props=replayed,
               live=live_board, store=store, channel=channel)


if __name__ == "__main__":
    sys.exit(main())
