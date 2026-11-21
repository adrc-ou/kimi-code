"""State: the facts the board displays, and the messages that change them.

The model holds *facts* and derivations of facts, never formatted strings. `board.py` used to store
`"66,500 ea"` and `"27.9%"` in its own fixtures, which means the number had already been chosen-for-
display at the moment it was declared, and anything that wanted to compare, sort or scale it would
have to parse its own text back out. Formatting happens in exactly one place, at the edge where a
value meets a cell (M2).

Derivations are computed rather than stored. A rate, its percentage of the pool, and the colour that
expresses its pressure all describe one number; holding three copies of it is three chances to
disagree. This is Preact's stated reason for deriving as much as possible -- a single source of
truth
leaves fewer places to look when something is wrong -- and its derived values are lazy, so a figure
no open card displays costs nothing (M7).
"""

from __future__ import annotations
