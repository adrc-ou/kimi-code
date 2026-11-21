"""Retained card surfaces, so an unchanged card is not repainted.

The measurement that motivated this (architecture §7) is that ~85% of a frame is the seven cards
being rebuilt, and in steady state most of them had nothing change. The emitter already diffs at the
byte level -- one changed cell costs 390 bytes -- so the wire was never the problem; the problem is
that the grid has to be built before it can be diffed, and building it costs 40 ms whether or not
anything moved.

The approach is deliberately not "paint into a sub-canvas at the origin". Painters address absolute
cells, and re-basing them would be a rewrite of every one of them, with all the pixel risk that
implies. Instead a card is painted exactly as it always was, into the shared canvas, and the
rectangle it owns is *captured* afterwards. On a later frame whose key matches, the captured
rectangle is blitted back instead of the painter being run. The blit is exact because the capture
came from the same painter at the same geometry, and it is safe because the plan gives every card a
disjoint rectangle -- a claim the `card frames` conformance check already enforces.

Two properties are load-bearing and both are tested:

**A hit must equal a cold render.** If a cached rectangle and a freshly painted one can differ, this
is a stale-pixel generator, which is a far worse class of bug than the 40 ms it saves. The test in
`tests/test_ui_region.py` paints the board cold and warm and compares every cell.

**The key must cover everything the painter reads.** A key of card name alone would serve a stale
card the moment its data moved, so the key includes the props value and the geometry. That makes the
props work of step 4a a prerequisite rather than a stylistic preference: with ten painters reading
ten module globals, there is nothing to hash.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Key:
    """Everything that could change what one card looks like.

    `props` is the card's own value, `geom` is where and how big it is, and `register` distinguishes
    the two glyph tables, which can legitimately differ in character while agreeing in colour.
    """

    card: str
    props: Any
    geom: tuple[int, int, int, int]
    register: str


@dataclass
class RegionCache:
    """Captured card rectangles, keyed by `Key`."""

    _cells: dict[Key, list[list[tuple]]] = field(default_factory=dict)
    _placed: dict[Key, tuple[int, int, int, int]] = field(default_factory=dict)
    hits: int = 0
    misses: int = 0

    def clear(self) -> None:
        self._cells.clear()
        self._placed.clear()
        self.hits = self.misses = 0

    def stats(self) -> dict[str, float]:
        total = self.hits + self.misses
        return {"hits": self.hits, "misses": self.misses,
                "hit_rate": (self.hits / total) if total else 0.0,
                "entries": len(self._cells)}

    def paint_card(self, cv, key: Key, x: int, y: int, w: int, h: int,
           render: Callable[[], None]) -> bool:
        """Fill the rectangle (x, y, w, h), by replay or by running `render`.

        Returns True when the painter actually ran, so a caller can count real work rather than
        asserting a saving it has not observed.
        """
        cached = self._cells.get(key)
        if cached is not None and len(cached) == h and all(len(row) == w for row in cached):
            # One slice assignment per row rather than one call per cell. The rectangle is known
            # to be in bounds and the cached rows were captured at exactly this width, so the
            # per-cell checks that Canvas.force exists to perform would be re-verifying the capture;
            # and at 160x48 those calls were most of what a cache hit still cost (see the budget
            # note in docs/dashboard-architecture.md).
            for row in range(h):
                dy = y + row
                if 0 <= dy < cv.h:
                    cv.g[dy][x:x + w] = cached[row]
            self.hits += 1
            return False
        render()
        # Capture only after the painter finished, so whatever it composed -- frame, rail, tab,
        # pinstripe, plot -- is stored as one answer rather than reassembled from intentions.
        self._cells[key] = [[cv.at(x + col, y + row) for col in range(w)] for row in range(h)]
        self.misses += 1
        return True


class BoardCache(RegionCache):
    """A cache that also notices two cards claiming the same cells.

    A rectangle that overlaps another card's rectangle would make two keys claim the same cells and
    the board would flicker between two states depending on paint order. That is not a slow-frame
    bug, it is a wrong-frame bug, so it is raised rather than left to a golden test to notice on the
    day the plan changes.
    """

    def note_rect(self, key: Key, x: int, y: int, w: int, h: int) -> None:
        """Record a card's rectangle and refuse one that overlaps another's."""
        for other in self._placed:
            if other.card == key.card:
                continue
            ox, oy, ow, oh = other.geom
            if x < ox + ow and ox < x + w and y < oy + oh and oy < y + h:
                raise ValueError(
                    f"cards {key.card!r} and {other.card!r} overlap; retained surfaces assume "
                    f"disjoint rectangles, so a shared cell would be served from the wrong cache")
        self._placed[key] = (x, y, w, h)
