"""The generic module card: renders what a module declared, and nothing it did not.

Core used to contain ComfyUI. `d_module` spelled out "ComfyUI v0.21.4", its restart line and its
queue/backend/images facts in code, so a second module required editing core -- against the
harness's
own module promise of "no central registry or core edit is needed", and against M4. A module now
declares a `dashboard` block in its manifest and this module renders any such declaration.

Two rules kept while generalising.

**A module supplies values, never presentation.** Rows are ladders of short phrases plus a *role
name*
for their ink, not a colour and not a glyph, because the two-register parity guarantee (M13) only
scales if a module cannot ship a character that exists in one register and not the other. A module
that drew its own chart would also have to draw the plain-register version, and nobody would notice
until an operator without a Nerd Font saw a hole where a widget was.

**The layout mirrors the approved picture exactly.** Header mark, action line, emphasised first row,
dimmed detail rows -- placed as they were, with the same ladders at the same widths. This is a
relocation of knowledge from code to data, so the golden grids are the test that it stayed a
relocation.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from ui.chroma.tokens import DIM, FAINT
from ui.flow.columns import Column, cells, longest
from ui.widget.mark import status_mark
from ui.widget.panel import card
from ui.widget.protocol import Area, Size, WidgetProps

#: Ink per declared row role. Modules name a role; core owns what the role looks like (M11).
ROW_INK: dict[str, str] = {"emphasis": DIM, "detail": FAINT, "muted": FAINT}


@dataclasses.dataclass(frozen=True)
class ModuleRow:
    """One line inside a module card: its columns, and how loud the line is."""

    columns: tuple[tuple[str, ...], ...]
    ink: str = "detail"

    def __init__(self, *columns: tuple[str, ...], ink: str = "detail") -> None:
        object.__setattr__(self, "columns", tuple(columns))
        object.__setattr__(self, "ink", ink)


@dataclasses.dataclass(frozen=True)
class ModuleSurface(WidgetProps):
    """What one module asked the dashboard to show.

    `title_ladder` is the text inside the card (module *name* and version), while `card_title` is
    the
    word in the card's tab -- kept apart because the header of the approved picture says "MODULES"
    while its first line names the module, and collapsing them would move a pixel.
    """

    module_id: str
    card_title: str                         #: tab label, e.g. "MODULES"
    title_ladder: tuple[str, ...]           #: first line, longest phrasing first
    healthy: bool = True
    action_ladder: tuple[str, ...] = ()
    rows: tuple[ModuleRow, ...] = ()
    accent: str | None = None
    #: Which glyph register to draw with. Defaulted so existing construction is unchanged; the board
    # sets it from the resolved capability. A widget handed the register as a separate argument is
    # a
    # widget whose call sites can forget to pass the right one, which is how two registers drift
    # (M13).
    register: str = "nerd"

    @property
    def title(self) -> str:
        return self.card_title


def module_card(cv, x: int, y: int, w: int, h: int, g: dict, p: ModuleSurface) -> None:
    """Draw one module's card from its declaration."""
    ix, iy, iw, ih = card(cv, x, y, w, h, g, title=f"{g['mod']} {p.card_title}", accent=p.accent)
    last = y + h - 2
    row = iy
    if row <= last:
        status_mark(cv, ix, row, longest(iw - 2, *p.title_ladder), p.healthy, g)
        row += 1
    if p.action_ladder and row <= last:
        cv.put(ix, row, g["refresh"], fg=FAINT)
        cv.fit(ix + 2, row, longest(iw - 2, *p.action_ladder), fg=FAINT)
        row += 1
    for declared in p.rows:
        if row > last:
            break                       # dropped whole, never truncated mid-phrase (M16)
        cols = [Column(*options) for options in declared.columns]
        ink = ROW_INK.get(declared.ink, FAINT)
        cells(cv, ix, row, iw, cols, fgs=[ink] * len(cols))
        row += 1
    cv.pop()


def from_declaration(module_id: str, declared: dict[str, Any], accent: str) -> ModuleSurface:
    """Build a `ModuleSurface` from a manifest's `dashboard.card` block.

    Validation happens here rather than at paint time: a manifest naming an ink role that does not
    exist, or a row with no columns, is a mistake the module author can fix, and it is far easier to
    diagnose at load than as a blank line on a board.
    """
    rows = []
    for raw in declared.get("rows", ()):
        if not raw:
            raise ValueError(f"{module_id}: a declared row has no columns")
        ink = raw.get("ink", "detail") if isinstance(raw, dict) else "detail"
        if ink not in ROW_INK:
            raise ValueError(f"{module_id}: row ink role {ink!r} is not one of "
                             f"{sorted(ROW_INK)}; core owns the palette, a module names a role")
        columns = raw.get("columns", ()) if isinstance(raw, dict) else raw
        if not columns:
            raise ValueError(f"{module_id}: row with ink {ink!r} declares no columns")
        rows.append(ModuleRow(*[tuple(c) for c in columns], ink=ink))
    title = declared.get("title") or (declared.get("label", module_id),)
    return ModuleSurface(
        module_id=module_id,
        card_title=declared.get("card_title", "MODULES"),
        title_ladder=tuple(title),
        healthy=bool(declared.get("healthy", True)),
        action_ladder=tuple(declared.get("action", ()) or ()),
        rows=tuple(rows),
        accent=accent,
    )

class ModuleCard:
    """The protocol form of `module_card`, and the reference implementation of `ui.widget.protocol`.

    Chosen as the reference because its content comes entirely from outside core, so it is the
    widget where "props own content" has to be true or the module contract is decorative. It wraps
    the function rather than replacing it: the registry still stores a plain painter callable
    (`CardDef.paint`), and step 7 switches the board over once every card has a widget form, which
    is why both exist at once and why they are compared cell by cell in
    `tests/test_ui_protocol.py::test_the_widget_and_the_function_produce_identical_cells_and_colours`.

    It takes `theme` as an argument to satisfy the contract but does not yet read from it. That is
    stated rather than hidden: this widget still resolves ink through `ROW_INK`, which names a role
    and looks the colour up in the same table the loader validates against. Moving those lookups
    onto the theme object is a one-line change per site and is deliberately not smuggled into a
    commit whose purpose is establishing the protocol.
    """

    def measure(self, avail: Size, props: WidgetProps) -> Size:
        """Two lines of frame, one for the status mark, one for the action, one per declared row."""
        surface: ModuleSurface = props
        want_h = 2 + 1 + (1 if surface.action_ladder else 0) + len(surface.rows)
        want_w = max(
            [2 + max((len(_longest_phrase(o)) for row in surface.rows for o in row.columns),
                     default=8)]
            + [len(_longest_phrase(surface.title_ladder)) + 4])
        return Size(want_w, want_h).clipped_to(avail)

    def render(self, area: Area, surface, props: WidgetProps, theme=None) -> None:
        x, y, w, h = area
        module_card(surface, x, y, w, h, _register(props), props)


def _longest_phrase(options) -> str:
    """Widest phrasing in a ladder, which is what a measure() must ask room for."""
    return max(options, key=len) if options else ""


def _register(props: ModuleSurface) -> dict:
    """The glyph table this surface must be drawn with.

    Carried on the props rather than passed separately, because a widget's caller already has the
    props and cannot be expected to also know which register the board is using; a second argument
    every call site must remember is how the two registers drift apart in the first place (M13).
    """
    from ui.glyph.tier import NF_G, PLAIN_G

    return PLAIN_G if getattr(props, "register", "nerd") == "plain" else NF_G
