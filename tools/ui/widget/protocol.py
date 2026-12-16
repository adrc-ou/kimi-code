"""The component contract: geometry and behaviour here, content and colour elsewhere.

Ratatui separates `Widget::render(self, area, buf)` from `StatefulWidget::render(self, area, buf,
state)` for a reason worth stating rather than copying: scroll offset, selection and focus belong to
the application, not the widget, so a widget that owned them could not stay a pure function of its
inputs. Radix draws the same line for the web -- ship the behaviour, decline to ship a look. Here it
becomes three rules a reviewer can check by reading a signature:

    a widget owns geometry and drawing
    a props value owns content
    the theme owns colour

Two things this deliberately is not.

It is not a retained scene graph with per-widget caching, which is Textual's model. The measurements
in `docs/dashboard-architecture.md` §7 priced an immediate-mode rebuild at 40 ms per frame in Python
and put the saving in retaining *cards* -- seven of them, non-overlapping, each owning one subject
-- so card-level retention is the natural grain of invalidation here and a finer one would cost more
in bookkeeping than it returns.

It is not a base class. `Widget` is a `Protocol`, so nothing has to inherit from anything to be a
widget, and a function that already draws correctly can be adapted rather than rewritten. Structural
typing is the point: the board's seven painters became props-taking callables in step 4a and will
become widgets one at a time, and a required superclass would force all seven at once.

`render` takes the theme as an argument instead of importing it. That is not ceremony -- after the
board was split by layer it was measured that patching a colour where it is *declared* changes zero
of the 28 golden frames, because every consumer had copied the string into its own namespace at
import. An object handed in per call is a seam a test can move; a list of names frozen into painter
modules is not.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Protocol, runtime_checkable

#: A rectangle in screen cells: (x, y, width, height). A plain tuple rather than a class because the
#: layout engine already produces and consumes these, and a second name for the same shape would be
#: a third thing to keep in step.
Area = tuple[int, int, int, int]


@dataclasses.dataclass(frozen=True)
class Size:
    """A measured request. Zero in either axis means "this cannot be drawn here at all"."""

    width: int
    height: int

    def __bool__(self) -> bool:
        return self.width > 0 and self.height > 0

    def clipped_to(self, avail: Size) -> Size:
        return Size(min(self.width, avail.width), min(self.height, avail.height))


@dataclasses.dataclass(frozen=True)
class WidgetProps:
    """Base for every props value.

    Frozen and value-typed because a props object doubles as the payload of a retained-surface cache
    key (`ui.grid.region.Key`). Mutable props would make that key change identity without changing
    bytes, which is a stale frame waiting to happen, and would also mean two tests could not paint
    the same widget two different ways in one process -- the exact defect step 4a removed.
    """


@runtime_checkable
class Widget(Protocol):
    """Something measurable and drawable, with no memory of its own."""

    def measure(self, avail: Size, props: WidgetProps) -> Size:
        """What this would like, given what is offered. Declares; never decides."""
        ...

    def render(self, area: Area, surface: Any, props: WidgetProps, theme: Any) -> None:
        """Draw into `area`.

        `surface` is the bounds-checked, damage-recording grid, so a widget cannot draw outside the
        rectangle it was handed even by accident. `theme` resolves every colour the widget uses;
        nothing in a widget body is allowed to name a hex value (M11).
        """
        ...


def conformance(widget: Any) -> list[str]:
    """What, if anything, stops this object from being a `Widget`.

    Returns problems rather than a bool so a failing test names the missing half instead of
    reporting
    `isinstance` was false, which tells a reader nothing about `measure` versus `render`.
    """
    problems: list[str] = []
    for name in ("measure", "render"):
        member = getattr(widget, name, None)
        if member is None:
            problems.append(f"{type(widget).__name__} has no {name}()")
        elif not callable(member):
            problems.append(f"{type(widget).__name__}.{name} is not callable")
    return problems
