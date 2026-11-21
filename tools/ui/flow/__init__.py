"""Geometry and scale: how space is divided, and how values become ticks.

`scale` is pure arithmetic with no terminal knowledge in it at all, which is what lets a chart be
tested on the numbers it labels without painting it (M23). `solve` — step 4 — turns proportions and
absolute floors into rectangles, deterministically, which is what makes a golden grid a meaningful
assertion (M15).
"""

from __future__ import annotations
