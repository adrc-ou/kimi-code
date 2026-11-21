"""The harness interface engine: one set of primitives under the launch flow and the dashboard.

This package exists because the repository had two interface engines that shared no primitives —
``tools/tui`` for the launcher's modal flow and ``dashboard`` for the running board — and each was
missing exactly what the other had: the better cell (foreground *and* background per cell,
wide-glyph handling) on one side, the better emitter (a diff that coalesces runs and owns the
alternate screen) on the other. Everything here is one engine's layers, in the order the manifesto's
M2 puts them: a frame is a pure function of state, painted through a declared design system, at a
cost proportional to what changed.

Import this package as ``ui`` with ``tools/`` on the path, which is how ``tools/tui`` is imported.
There are no third-party dependencies and there will not be any (M27): what the engine carries from
outside itself is a generated *data table* — the Unicode width classes — never another project's
code, so an operator with no toolchain can still run it and a security review stays off the
interface's critical path.

The layers, and a package may read the ones above it and never one below:

``glyph``   character truth — widths from the published standard, the two register tables
``chroma``  colour truth — three token tiers, resolved once, legibility guaranteed at resolve time
``grid``    the cell truth — a checked, bounds-reporting buffer and its damage tracking
``flow``    geometry — proportional constraints with absolute floors
``widget``  molecules and organisms — geometry and behaviour, no content, no colour literals
``model``   state — facts and derivations, never formatted strings
``source``  the only place clocks live
``shell``   the terminal, owned: capabilities, keys, the alternate screen, the emitter
``app``     the loop, focus, overlays, and the registry that makes a module's surface possible
``audit``   the picture as the test surface

``ui.audit`` is the one layer with a standing job rather than a running one: it is how a change to
any layer above it is proven not to have moved the approved picture.
"""

from __future__ import annotations

__all__ = ["PROTOCOL_VERSION"]

#: Bumped whenever a golden grid must be recaptured rather than reverified. It is a number and not
#: a comment because a stale fixture that still decodes is the failure mode worth detecting: the
#: golden format, the set of approved shapes, or the picture itself changed, and the recorded
#: answer is no longer the one the plan approved.
PROTOCOL_VERSION = 1
