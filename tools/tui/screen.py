#!/usr/bin/env python3
"""The launcher's command-line face on the engine's screen ownership.

The logic lives in :mod:`ui.shell.screen` -- the claim file, held mode, the notes spool, and why the
mode is cbreak rather than raw. What is added here is the two things that belong to the launcher
rather than to the drawing engine:

``animate``/``--owner-pid``, which drive the one spinner the launcher owns over a waiting step, and

the render lock from :mod:`tui.busy`, taken around every screen change so a spinner mid-frame cannot
interleave with an ``ALT_OFF``.

Keeping this file a shim is what stops the claim filename, the notes filename and the held-mode
sentinel from having two definitions -- a launcher and a step that disagree about which file records
the borrow is a launch that leaves the operator in the alternate screen.
"""

from __future__ import annotations

import argparse
import os
import sys

if __package__ in (None, ""):  # pragma: no cover - launched as a script, not imported
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    from tui import busy
    from ui.shell import screen as engine
elif __package__.startswith("tools."):
    # Imported as ``tools.tui.screen``, where the repository root -- not ``tools/`` -- is on the
    # path, so the engine is reached as a sibling package rather than an absolute one.
    from . import busy
    from ..ui.shell import screen as engine
else:
    # Imported as ``tui.screen``, which is how the launcher's own module graph resolves it.
    from . import busy
    from ui.shell import screen as engine

#: Re-exported so the launcher and every step keep resolving these names from one definition.
HELD = engine.HELD
HELD_VALUE = engine.HELD_VALUE
CLAIM = engine.CLAIM
NOTES = engine.NOTES
held = engine.held
note = engine.note
claim_path = engine.claim_path
claimed = engine.claimed
claim = engine.claim


def main(argv: list[str] | None = None) -> int:
    """Borrow the alternate screen, or hand it back."""
    parser = argparse.ArgumentParser(prog="screen.py", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("enter", "leave", "held", "animate"))
    parser.add_argument("--runtime-dir", default="")
    parser.add_argument("--owner-pid", type=int, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.command == "held":
        # The launcher asks rather than guesses, because a terminal that cannot do the alternate
        # screen must keep its existing per-step behaviour rather than hold a plain one open.
        return 0 if held() else 1

    if not sys.stdout.isatty():
        # Piped, redirected, or a --non-interactive launch: there is no window to borrow, and
        # writing the escapes would leave control codes in whatever file captured the output.
        return 1

    if args.command == "animate":
        busy.animate(args.runtime_dir, sys.stdout, args.owner_pid)
        return 0

    # ``is_held=False``, always, for this command. ``HARNESS_TUI_SCREEN`` is set *for the children*
    # of a launch that holds the screen, and the launcher that set it is the one process that does
    # own the borrow -- reading its own environment here would make ``leave`` decide it was a
    # borrower and give nothing back, stranding the operator in an alternate screen. The claim file
    # is the authority for a CLI whose enter and leave are different processes.
    #
    # And deliberately ``borrow``/``release`` rather than ``enter``/``leave``: this command changes
    # the window and nothing else. A short-lived process that took cbreak on the way out the door
    # would leave the operator's own shell without echo or line discipline, which is the one side
    # effect of a launcher that no amount of correct frame content excuses.
    screen = engine.Screen(sys.stdout, is_held=False, directory=args.runtime_dir,
                           serialize=busy.rendering)
    if args.command == "enter":
        # ``leave`` runs from the launcher's cleanup trap as well as from the happy path, so it must
        # be idempotent and must survive a step that died -- which is what the claim is for.
        screen.borrow()
        return 0
    return 0 if screen.release() else 0


if __name__ == "__main__":  # pragma: no cover - a terminal is not a test fixture
    sys.exit(main())
