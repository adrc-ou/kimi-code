"""The card registry: that a module can add surface without core knowing it exists.

M4 says extensibility is a registry and not an `if`. The check that earns that claim is not
registration works" but the one below named for it: paint a board containing a card whose id
appears
nowhere in the repository's own code, and require it to appear -- then remove it from the registry
and
require it to be gone with no second edit. A registry that only ever holds the seven cards core
already lists is a list with extra steps, and the harness's module contract promises "no central
registry or core edit is needed", which the interface had not honoured: `d_module` was ComfyUI
written
in code.

The identity guard is tested in both directions too, including the direction that bit first. The
inherited duplicate -- `module` sharing an accent with `throughput` -- is exempted, and the
exemption
is keyed on the card being *added*, not the one already holding the colour. Keyed the other way
round
it refused the very registration it existed to permit, which looked like a broken guard rather
than a
misplaced condition.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.app import registry as reg_mod  # noqa: E402
from ui.app.registry import CardDef, Registry, RegistryError, dealable_palette  # noqa: E402
from ui.audit import golden  # noqa: E402
from ui.chroma.theme import THEME  # noqa: E402


def _card(card_id, accent=None, origin="core", weight=1.0, min_w=24, min_h=6, tier=1):
    return CardDef(card_id, (card_id.upper(),), "mod", lambda *a, **k: None,
                   weight=weight, min_w=min_w, min_h=min_h, tier=tier,
                   accent=accent, origin=origin)


class ForeignModuleSurface(unittest.TestCase):
    """The acceptance criterion step 5 states, tested rather than asserted."""

    def test_core_places_a_card_it_has_never_heard_of(self):
        """M4's acceptance criterion, asserted positively.

        A card whose id appears nowhere in this repository must be *placed* by the layout engine, at
        the size its own declaration asked for. That the assertion can be positive is the point:
        `plan()` originally read a module-level dict, so a foreign card was registered and then
        ignored, and the honest version of this test asserted its absence -- which is the shape a
        registry takes when it is a list with extra steps.
        """
        board = golden.spec()
        painted = []

        def paint(cv, x, y, w, h, g, p):
            painted.append((x, y, w, h))

        foreign = CardDef("quasar", ("QUASAR",), "mod", paint, weight=0.5, min_w=20,
                          min_h=6, tier=2, origin="quasar")
        reg = reg_mod.build({c.id: c for c in board.REGISTRY}, module_cards=(foreign,))
        self.assertIsNotNone(reg.get("quasar").accent,
                             "a module card must be dealt an address, not left colourless")

        rects, dropped, _m = board.plan(232, 58, False, cards=reg.layout(),
                                    bands=reg.bands())
        placed = {name for name, *_rest in rects}
        self.assertIn("quasar", placed,
                      "the registry accepted the card but the layout never saw it")

        # and dropping it from the declaration removes it with no second edit anywhere
        core_only = reg_mod.build({c.id: c for c in board.REGISTRY})
        rects2, _d2, _m2 = board.plan(232, 58, False, cards=core_only.layout(),
                               bands=core_only.bands())
        self.assertNotIn("quasar", {name for name, *_rest in rects2})

    def test_removing_the_declaration_removes_the_card_and_nothing_else_changes(self):
        """The half that proves it is a registry: withdrawing must need exactly one edit."""
        board = golden.spec()
        with_extras = reg_mod.build({c.id: c for c in board.REGISTRY},
                                    module_cards=(_card("extra", origin="extra"),))
        self.assertEqual(len(with_extras.ids()), len(board.REGISTRY) + 1)
        plain = reg_mod.build({c.id: c for c in board.REGISTRY})
        self.assertEqual(plain.ids(), board.REGISTRY.ids(),
                         "the core board's card set is not reproducible from the core declarations")

    def test_a_module_cannot_take_a_core_card_id(self):
        """Duplicate names fail closed elsewhere in the harness; the mirror rule applies."""
        reg = Registry(palette=dealable_palette())
        reg.add(_card("capacity", accent=THEME.identity["capacity"]))
        with self.assertRaises(RegistryError):
            reg.add(_card("capacity", origin="sneaky"))


class IdentitiesAreGuarded(unittest.TestCase):
    def test_a_new_card_never_receives_a_taken_accent(self):
        reg = Registry(palette=dealable_palette())
        reg.add(_card("a", accent=THEME.identity["capacity"]))
        reg.add(_card("b", accent=THEME.identity["lanes"]))
        first = reg.add(_card("m1", origin="mod"))
        second = reg.add(_card("m2", origin="mod"))
        self.assertNotEqual(first.accent, second.accent)
        self.assertNotIn(first.accent, {THEME.identity["capacity"], THEME.identity["lanes"]})

    def test_asking_for_someone_elses_accent_is_refused(self):
        reg = Registry(palette=dealable_palette())
        reg.add(_card("a", accent=THEME.identity["capacity"]))
        with self.assertRaises(RegistryError):
            reg.add(_card("b", accent=THEME.identity["capacity"], origin="mod"))

    def test_the_exemption_is_what_permits_a_declared_collision(self):
        """Falsifiability, now that no real card needs exempting.

        With `GRANDFATHERED` empty, the board itself cannot demonstrate that the exemption does
        anything -- so the mechanism is demonstrated on a synthetic pair instead. Refused on its
        own, admitted once named. An exemption that permits nothing is dead code, and dead code in
        a guard is how a guard stops being one without anyone noticing.
        """
        held = THEME.identity["capacity"]
        strict = Registry(palette=dealable_palette())
        strict.add(_card("held", accent=held))
        with self.assertRaises(RegistryError):
            strict.add(_card("dup", accent=held, origin="mod"))

        original = reg_mod.GRANDFATHERED
        reg_mod.GRANDFATHERED = frozenset({"dup"})
        try:
            lenient = Registry(palette=dealable_palette())
            lenient.add(_card("held", accent=held))
            lenient.add(_card("dup", accent=held, origin="mod"))
            self.assertEqual((len(strict), len(lenient)), (1, 2),
                             "the exemption admitted a card the guard had refused")
        finally:
            reg_mod.GRANDFATHERED = original

    def test_no_card_on_the_approved_board_shares_an_identity(self):
        """The collision this exemption used to declare is gone, and only it was ever declared."""
        board = golden.spec()
        accents = [c.accent for c in board.REGISTRY if c.accent]
        dupes = {a for a in accents if accents.count(a) > 1}
        self.assertEqual(dupes, set(),
                         "two cards at one colour is one card an operator cannot look up")
        self.assertEqual(reg_mod.GRANDFATHERED, frozenset(),
                         "an exemption came back; emptying the palette gap is the fix, not this")

    def test_an_exhausted_palette_raises_instead_of_reusing_a_colour(self):
        reg = Registry(palette=(THEME.state["roomy"],))
        reg.add(_card("m1", origin="mod"))
        with self.assertRaises(RegistryError):
            reg.add(_card("m2", origin="mod"))


class ViewsAreConsistent(unittest.TestCase):
    def test_layout_and_painters_agree_with_the_cards(self):
        board = golden.spec()
        reg = board.REGISTRY
        self.assertEqual(set(reg.layout()), set(reg.painters()),
                         "a card can be placed but never painted, or the reverse")
        self.assertEqual(set(reg.layout()), set(board.CARDS))
        self.assertEqual(reg.layout(), board.CARDS,
                         "plan()'s hints are no longer the registry's own numbers")

    def test_an_unregistered_card_is_reported_with_what_does_exist(self):
        reg = golden.spec().REGISTRY
        with self.assertRaises(RegistryError) as caught:
            reg.get("nope")
        self.assertIn("capacity", str(caught.exception),
                      "the error should help the reader find the name they mistyped")

    def test_title_ladder_degrades_with_room(self):
        card = CardDef("x", ("IN FLIGHT", "FLIGHT", "req"), "req", lambda *a, **k: None)
        self.assertEqual(card.title_for(40), "IN FLIGHT")
        self.assertEqual(card.title_for(8), "FLIGHT")
        self.assertEqual(card.title_for(5), "req")


class PaintersAreTheOnesDeclared(unittest.TestCase):
    def test_every_painter_is_reachable_through_the_registry(self):
        """The registry replaced two dicts that had to be kept in step by hand."""
        board = golden.spec()
        for card in board.REGISTRY:
            self.assertTrue(callable(card.paint), f"{card.id} has no painter")
            self.assertIsNot(card.paint.__name__ if hasattr(card.paint, "__name__") else None,
                             None)
        self.assertEqual(sorted(board.REGISTRY.painters()),
                         sorted(["capacity", "throughput", "requests", "lanes", "alarms",
                                 "stack", "module"]))

    def test_a_frame_painted_through_the_registry_is_the_approved_one(self):
        """Behaviour-preserving wiring, which is what lets step 5 land without a re-capture."""
        self.assertEqual(golden.verify(), [])


if __name__ == "__main__":
    unittest.main()
