"""Character truth: which codepoints are wide, and which glyph each register uses for a role.

`ucd` and `width` answer how much room a string needs; `tier` answers which character stands in for
which role in each register. The registers are data rather than branches in the painters, so the
parity guarantee is a table comparison and not a code path (M13).
"""

from __future__ import annotations
