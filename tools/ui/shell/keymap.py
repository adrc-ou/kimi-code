"""The dashboard keymap, as data -- and the legend is generated from it rather than written beside
it.

`board.py` carried its footer help as four literal lists of finished strings: `"[r] requests"`,
`"[r] req"`, and so on. Those strings were the only statement anywhere of what a key does, so
nothing dispatched on them, a key could be advertised with no handler behind it, and a handler could
exist with nothing saying so. The launch engine had already solved this -- its own docstring reads
"The table is the interface's only statement of what a key does" -- and the board had simply not
read it (M18).

The four tiers survive, because they are the honest degradation the design was approved with: at 160
columns every action is named in full, and as space runs out actions drop out of the legend entirely
rather than being truncated mid-word. What changes is that the tier is now *computed* from what each
binding declared, so adding a binding adds a legend entry in every tier it asked to appear in, and
no second list can be forgotten.

Presence and absence per tier is declared, not derived from a fallback: `events` is deliberately
gone at tier one while `alarms` stays, and the help key appears only once the legend has got short
enough to afford it. Neither of those is expressible as "shorten the label", which is why a tier
index rather than a ladder length is the axis here.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from typing import Any

#: Number of degradation tiers, widest first. Four because the approved picture showed four.
TIER_COUNT = 4


@dataclasses.dataclass(frozen=True)
class Binding:
    """One key, what it does, and what it is called at every width."""

    action: str
    key: str
    #: Label per tier, or None where the action leaves the legend at that width. A binding whose
    #: tuple is shorter than TIER_COUNT is absent from the tiers it did not name.
    tiers: tuple[str | None, ...]
    when: Callable[[Any], bool] | None = dataclasses.field(default=None, repr=False)
    priority: int = 0

    def label_at(self, tier: int) -> str | None:
        return self.tiers[tier] if tier < len(self.tiers) else None

    def available(self, state: Any) -> bool:
        return True if self.when is None else bool(self.when(state))

    def render(self, tier: int) -> str | None:
        label = self.label_at(tier)
        return None if label is None else f"[{self.key}] {label}"


def bind(action: str, key: str, *tiers: str | None, when: Callable[[Any], bool] | None = None,
         priority: int = 0) -> Binding:
    """Readable constructor: `bind("requests", "r", "requests", "req", None, None)`."""
    return Binding(action=action, key=key, tiers=tuple(tiers), when=when, priority=priority)


#: The dashboard's bindings, in the order the approved legend printed them.
#:
#: `quit` and the help key survive to the narrowest tier because they are the only two the operator
#: cannot recover from by resizing: without `q` there is no way to leave, and without `?` there is
#: no way to discover the keys that were dropped to make room for `?`.
DASHBOARD: tuple[Binding, ...] = (
    bind("requests", "r", "requests", "req"),
    bind("stack", "s", "stack", "stack"),
    bind("events", "e", "events"),
    bind("alarms", "a", "alarms", "alarms"),
    bind("logs", "l", "logs", "logs"),
    # `o` rather than `s`: the stack view already owns that letter, and giving the shell the
    # keyboard is the one action here that cannot be undone by pressing escape.
    bind("shell", "o", "shell", "shell"),
    bind("comfy_restart", "c", "comfy", "comfy"),
    bind("keepawake", "k", "awake", "awake"),
    bind("drain", "x", "stop when finished", "stop idle", "stop idle"),
    # Leads the row wherever it appears. In the narrow tiers the help key is the only way to find
    # the actions that were dropped to make room for it, so burying it third would hide the escape
    # hatch behind the things still visible without it.
    bind("help", "?", None, None, "keys", "keys", priority=-1),
    bind("settings", ",", "settings", "set", "set", "set"),
    bind("quit", "q", "quit", "quit", "quit", "quit"),
)

#: The panel's numbered choices, bound but never labelled. A digit row belongs to whichever panel is
#: open, so advertising one in the footer would promise a key that does nothing on the bare board --
#: the exact inconsistency this module exists to prevent, one layer in.
VIEW_TOGGLES: tuple[Binding, ...] = tuple(
    bind(f"setting_{digit}", str(digit), None, None, None, None) for digit in range(1, 10))

#: Tables to consult for a keypress, in order. The dashboard's own map first, so a key that means
#: something on the bare board cannot be shadowed by a panel; the panel's toggles only answer while
#: a view is open, which the caller decides by which table it hands in.
TABLES = (DASHBOARD, VIEW_TOGGLES)


def active(bindings: Sequence[Binding], state: Any = None) -> tuple[Binding, ...]:
    """Bindings that apply right now. A conditional action leaves the legend, per M18."""
    return tuple(b for b in bindings if b.available(state))


def legend_rows(bindings: Sequence[Binding] = DASHBOARD, state: Any = None) -> list[list[str]]:
    """One row per tier: the rendered labels, in declaration order.

    Feeding this to `cells()` is what the footer does. Kept as plain strings rather than `Column`s
    because a legend row's alignment is a property of the legend, not of an individual key.
    """
    rows = []
    for tier in range(TIER_COUNT):
        present = [(b.priority, i, b) for i, b in enumerate(active(bindings, state))
                   if b.label_at(tier) is not None]
        # Stable on declaration order within a priority, so only an explicit priority reorders.
        present.sort(key=lambda item: (item[0], item[1]))
        rows.append([b.render(tier) for _p, _i, b in present])
    return rows


def lookup(bindings: Sequence[Binding], key: str, state: Any = None) -> str | None:
    """The action a keypress means, or None. The dispatcher's only source of truth.

    Every binding here is a single lower-case letter, and a shift-held press answers the same
    action: the previous quit set accepted both ``q`` and ``Q`` explicitly, and folding the case at
    the one place keys are resolved keeps that for every action rather than adding a shadow binding
    per letter -- a shadow binding would also break the rule that every row in the table earns a
    legend entry at some width.
    """
    fold = key.lower() if len(key) == 1 else key
    for binding in active(bindings, state):
        if binding.key == key or binding.key == fold:
            return binding.action
    return None


def key_for(action: str, bindings: Sequence[Binding] = DASHBOARD) -> str | None:
    """The key that means `action`, or None. The inverse of :func:`lookup`.

    Needed because a modal has to name its own way out. "esc to close" was all it said, which left
    the operator to remember which key they had pressed -- and the key that opened a view also
    closes it, so the row can only be generated from the table rather than remembered by the view.
    """
    for binding in bindings:
        if binding.action == action:
            return binding.key
    return None


def actions(bindings: Sequence[Binding] = DASHBOARD) -> tuple[str, ...]:
    return tuple(b.action for b in bindings)
