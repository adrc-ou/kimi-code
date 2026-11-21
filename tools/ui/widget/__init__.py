"""Molecules and organisms: geometry and behaviour, with no content and no colour literals.

A widget is asked what it wants, told where it goes, and given its content as a value. It
never reads
a global, never names a hex colour, and never decides which phrasing to use when it is too narrow --
those are the model's, the theme's, and the ladder's respectively, which is what makes the two glyph
registers and every terminal size one code path rather than several (M1, M11, M13).
"""

from __future__ import annotations
