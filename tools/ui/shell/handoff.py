#!/usr/bin/env python3
"""Handing the terminal to a child process and getting the board back intact.

`open shell` replaces `./shell.sh`: instead of a second program the operator starts alongside a
running harness, the dashboard lends the terminal to a login shell and resumes when it exits. The
user's requirement was explicit that this must feel seamless -- *"what I don't want is a situation
where there's a noticeable seam between our TUI and the shell, and I worry that the repaint might
occasionally not work as expected, leaving the application in a weird broken state."*

That worry is the specification. A handoff has three ways to end badly and all three are addressed
here rather than hoped away:

**The seam.** The alternate screen is released before the child starts and reclaimed after it exits,
so the shell gets the operator's real scrollback and their own prompt colours -- it is not a
subprocess inside a painted region. Nothing is drawn between the two escapes. The line discipline
travels with the terminal rather than with the buffer, and the board holds it in cbreak, which means
`ECHO` is off, so it is handed back for the length of the child -- the shell the operator lands in
does not put it back, and they would otherwise type blind.

**The repaint.** After reclaiming, the board is rebuilt from scratch, unconditionally. The screen
has
no memory of what we painted; a diff would compare against a grid the terminal discarded and leave a
board that is half one frame and half another, which is precisely the "weird broken state" that
makes
an operator kill a healthy stack.

**The exit path.** A child that is killed, that crashes, or that raises on its own way out must
still
leave the terminal in a usable state. So reclaim happens in a `finally`, and the release is
idempotent, because a cleanup path that assumes it is the only caller is a cleanup path that leaves
the cursor hidden when the happy path already ran.

One hazard is inherited from the launcher rather than discovered here, and it is the reason this
function returns a status instead of raising: leaving the alternate screen **discards everything
painted on it**, so a message produced while the board is held must be buffered and read out after
the release, or the operator never sees it. `tools/tui/screen.py` and `start.sh` already solve this
with a notes file; the same discipline applies -- anything this function would want to print goes to
`notes`, not to the screen.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from typing import Any


@dataclasses.dataclass(frozen=True)
class HandoffResult:
    """What happened. Reported rather than raised, because a failed child is a normal outcome."""

    ok: bool
    exit_code: int
    released: bool
    reclaimed: bool
    error: str = ""
    #: Whether the board's cbreak was given back for the child, and taken again after it.
    suspended: bool = False
    resumed: bool = False

    @property
    def clean(self) -> bool:
        """Every escape we wrote was answered by the matching one, and every mode we took too."""
        return self.released == self.reclaimed and self.suspended == self.resumed


def shell_command(override: Sequence[str] | None = None) -> list[str]:
    """The user's shell, the way a login shell would have started it.

    `$SHELL` first, because an operator's `.zshrc` is part of what "open shell" means to them; the
    default here would not be. Falling back to `/bin/sh` rather than to the running interpreter
    keeps
    the promise that this gives them a shell and not something resembling one.
    """
    if override:
        return list(override)
    candidate = os.environ.get("SHELL") or ""
    if candidate and os.access(candidate, os.X_OK):
        return [candidate]
    for fallback in ("/bin/bash", "/bin/sh"):
        if os.access(fallback, os.X_OK):
            return [fallback]
    found = shutil.which("sh")
    return [found] if found else [sys.executable, "-i"]


def run_handoff(screen, *, command: Sequence[str] | None = None,
                stdin_fd: int | None = None,
                on_reclaim: Callable[[], None] | None = None,
                runner: Callable[..., Any] | None = None) -> HandoffResult:
    """Release the terminal, run a child in the real terminal, reclaim, repaint.

    `screen` is anything with `release()`, `reclaim()`, `suspend()` and `resume()`; `runner`
    defaults to `subprocess.run`, injected so the sequence can be tested without a shell and
    without a tty.
    """
    argv = shell_command(command)
    runner = runner or subprocess.run

    released = False
    reclaimed = False
    suspended = False
    resumed = False
    code = -1
    problem = ""
    try:
        released = bool(screen.release())
        # The discipline is on loan with the buffer, not beneath it: leaving cbreak in place hands
        # the child a terminal that does not echo what is typed into it.
        suspended = bool(screen.suspend())
        # Between the release above and the child below, nothing is written. Any output this
        # function might want to emit belongs in `on_reclaim`'s payload, because it would otherwise
        # land in the operator's own scrollback and be attributed to their shell.
        completed = runner(argv, check=False)
        code = int(getattr(completed, "returncode", 0) or 0)
        if code != 0:
            problem = f"{argv[0]} exited {code}"
    except (OSError, ValueError) as exc:
        # An exec failure is the worst case for the seam: the child never ran, so the operator is
        # sitting in their normal buffer with nothing drawn. Reclaiming and repainting below is what
        # makes that recoverable rather than fatal.
        problem = f"{type(exc).__name__}: {exc}"
    finally:
        if suspended:
            resumed = bool(screen.resume())
        reclaimed = bool(screen.reclaim())
        if on_reclaim is not None:
            # Full rebuild, unconditionally -- see the module docstring.
            on_reclaim()

    return HandoffResult(ok=not problem, exit_code=code, released=released,
                         reclaimed=reclaimed, error=problem,
                         suspended=suspended, resumed=resumed)
