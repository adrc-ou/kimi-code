"""The audit layer: checks that read the painted picture rather than the code that painted it.

Everything here asserts a property of a grid of cells, because that is the only surface both glyph
registers, every terminal size, and every future refactor share. A test of ``plan()``'s return
length says nothing about whether the board is legible at 104 columns; a test that paints it and
reads the rows does (M23).

Submodules are imported by name rather than re-exported here, so that ``python3 -m
ui.audit.golden`` runs the module the command line asked for instead of the one this ``__init__``
happened to load first.
"""

from __future__ import annotations

__all__: list[str] = []
