"""Colour truth: reference values, the arithmetic between them, and the roles from step 3.

Nothing outside this package names a colour literal, and nothing in it knows what a cell is. The
split is `tokens` (tier 1, the handful of values anyone is allowed to declare), `math` (the
arithmetic between them), and — once step 3 lands — `theme`, which resolves every role the painters
ask for exactly once and refuses to start if a legibility guarantee cannot be met (M11).
"""

from __future__ import annotations
