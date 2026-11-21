"""The cell truth: a checked, bounds-reporting grid of characters and colours.

Deliberately the narrowest layer in the engine. It knows what a cell is and nothing about what a
card, a chart or a dashboard is, which is what makes the golden comparison a statement about pixels
rather than about the code that produced them.
"""

from __future__ import annotations
