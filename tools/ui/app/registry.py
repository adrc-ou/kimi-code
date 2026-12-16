"""The card registry: what the board can show, declared rather than hard-coded.

The harness's module contract already says a module needs "no central registry or core edit" to
exist (`docs/modules.md`), and the interface did not honour that: `d_module` was ComfyUI written in
code, so a second module meant editing core. This is the seam that fixed it -- a module
contributes a
`CardDef` and the core draws whatever was declared, which is the same shape pcp-htop uses when it
reads extra meters and columns from config at startup (M4).

Two jobs beyond simple registration.

**Identities are dealt, and a collision is refused.** A card's colour is its address (M12), so two
cards sharing one is not a cosmetic lapse but a broken addressing scheme. `deal_identity()` hands
out from a finite palette in registration order and raises rather than repeating itself.
`GRANDFATHERED` is the list of cards allowed to keep a colour another already holds, and it is
empty: the palette
gained the seventh identity `MAG` so the module card could be dealt its own. It stays because
silently permitting duplicates would make the guard decorative -- and silently *fixing* a real
collision would move a pixel on a picture the operator approved, which is a decision to ask for
rather than to take.

**Geometry hints are data.** `CARDS` in the board already held weights and minimums; those move here
so the layout engine asks the registry what may go where instead of consulting a dict that happens
to
live beside the painters.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable, Sequence
from typing import Any


@dataclasses.dataclass(frozen=True)
class CardDef:
    """One card's whole declaration: how to name it, colour it, size it and draw it."""

    id: str
    title: tuple[str, ...]                  #: phrasing ladder, longest first (M16)
    glyph: str                              #: role name in the register table, never a literal
    paint: Callable[..., Any]
    weight: float = 1.0
    min_w: int = 24
    min_h: int = 6
    tier: int = 1
    band: int = 1                           #: which row of the layout this card sits in
    accent: str | None = None               #: filled in by `deal_identity`
    origin: str = "core"                    #: "core" or a module id, for diagnostics

    def title_for(self, room: int) -> str:
        from ui.flow.columns import longest

        return longest(room, *self.title)


class RegistryError(RuntimeError):
    pass


class Registry:
    """The declared surface of the board."""

    def __init__(self, cards: Iterable[CardDef] = (), palette: Sequence[str] = ()) -> None:
        self._cards: dict[str, CardDef] = {}
        self._palette = tuple(palette)
        self._dealt: dict[str, str] = {}
        for card in cards:
            self.add(card)

    # -- registration ---------------------------------------------------------------
    def add(self, card: CardDef) -> CardDef:
        if card.id in self._cards:
            raise RegistryError(
                f"card {card.id!r} is already registered by {self._cards[card.id].origin!r}; a "
                f"module that reuses a core id must not silently replace it: duplicate names "
                f"fail closed elsewhere in the harness, and the asset mirror says so")
        dealt = self.deal_identity(card)
        placed = dataclasses.replace(card, accent=card.accent or dealt)
        self._cards[card.id] = placed
        return placed

    def deal_identity(self, card: CardDef) -> str | None:
        """Give a card a colour nobody else holds, or refuse.

        A card that arrives with an accent already chosen (every core card does today, because their
        accents are part of the approved picture) keeps it, and is checked against the others rather
        than trusted. A card that arrives without one -- which is every module -- is dealt the next
        free entry, and cannot be handed a duplicate.
        """
        if card.accent is not None:
            # The exemption is read on the card being *added*, not on the one already holding the
            # colour. Keying it the other way round looked equivalent and is not: the inherited
            # duplicate is `module`, which arrives second, so testing the incumbent for membership
            # refused the very registration the exemption exists to allow and the guard appeared to
            # be broken on its first run.
            if card.id in GRANDFATHERED:
                self._dealt.setdefault(card.accent, card.id)
                return card.accent
            clash = [other.id for other in self._cards.values() if other.accent == card.accent]
            taken = self._dealt.get(card.accent)
            if clash or (taken and taken != card.id):
                raise RegistryError(
                    f"{card.id!r} asks for accent {card.accent!r}, already the address of "
                    f"{clash or taken}. Colour is how the operator finds a card by peripheral "
                    f"vision: two cards with one address is M12 failing, not a shortage.")
            self._dealt[card.accent] = card.id
            return card.accent
        for candidate in self._palette:
            if candidate not in self._dealt:
                self._dealt[candidate] = card.id
                return candidate
        raise RegistryError(
            f"the identity palette is exhausted, so {card.id!r} cannot be given an address. Either "
            f"it shares a card with a neighbour or the palette is genuinely too small -- adding a "
            f"colour nobody can tell apart from an existing one is worse than either.")

    # -- reading --------------------------------------------------------------------
    def __contains__(self, card_id: object) -> bool:
        return card_id in self._cards

    def __iter__(self):
        return iter(self._cards.values())

    def __len__(self) -> int:
        return len(self._cards)

    def get(self, card_id: str) -> CardDef:
        try:
            return self._cards[card_id]
        except KeyError:
            known = ", ".join(sorted(self._cards)) or "none"
            raise RegistryError(f"no card {card_id!r} is registered; known: {known}") from None

    def ids(self) -> tuple[str, ...]:
        return tuple(self._cards)

    def layout(self) -> dict[str, dict[str, Any]]:
        """The geometry hints `plan()` consumes, in the shape it already expects."""
        return {c.id: {"w": c.weight, "min_w": c.min_w, "min_h": c.min_h, "tier": c.tier}
                for c in self._cards.values()}

    def painters(self) -> dict[str, Callable[..., Any]]:
        return {c.id: c.paint for c in self._cards.values()}

    def bands(self) -> list[list[str]]:
        """Cards grouped into layout rows: band order outer, registration order inner.

        The board kept a second list of which cards sat in which band, so a card could be registered
        and still never appear -- which is exactly what the first foreign-module test found. Band
        membership is a property of the card, so it lives on the card, and there is then one place
        to withdraw a card from rather than two that must agree (M4).
        """
        grouped: dict[int, list[str]] = {}
        for c in self._cards.values():
            grouped.setdefault(c.band, []).append(c.id)
        return [grouped[k] for k in sorted(grouped)]

    def describe(self) -> str:
        return "\n".join(f"  {c.id:<12} {c.origin:<10} {c.accent}  w={c.weight} "
                         f"min={c.min_w}x{c.min_h} tier={c.tier}"
                         for c in self._cards.values())


#: Cards whose shared accent predates this guard. Empty: the one entry it ever held was `module`
#: wearing `throughput`'s CYA, and the seventh hue `MAG` was added to the palette so that the
#: collision could be resolved instead of tolerated.
#:
#: The exemption path in `deal_identity` stays, because a future collision the operator chooses to
#: accept needs a place to say so, and `ui.chroma`'s tests falsify the mechanism on a synthetic
#: pair -- a guard that can only ever refuse is not a guard, it is a missing feature.
GRANDFATHERED: frozenset[str] = frozenset()


def dealable_palette() -> tuple[str, ...]:
    """The accents a module card may be given, in order.

    Deliberately short, because scarcity is the only thing that makes a fifth module ask whether it
    needs a card at all; an unbounded palette would let the board fill up with near-identical
    accents
    one harmless registration at a time. Sourced from the theme rather than restated here, so a
    retheme moves the palette with it instead of leaving a second list behind (M11).
    """
    from ui.chroma.theme import THEME

    # The accent pool, not the identity map: identities already spoken for are excluded by
    # `deal_identity` at the moment they are taken, so listing them here only has to be complete,
    # not careful.
    return tuple(dict.fromkeys(THEME.identity.values())) + tuple(
        colour for name, colour in THEME.state.items() if name not in {"alarm", "danger"}
        and colour not in set(THEME.identity.values()))


def build(core_cards: dict[str, CardDef],
          module_cards: Iterable[CardDef] = ()) -> Registry:
    """Register core first, then modules, so a module can never take a core card's address."""
    reg = Registry(palette=dealable_palette())
    for card in core_cards.values():
        reg.add(card)
    for card in module_cards:
        reg.add(card)
    return reg
