"""The component contract: that a widget is a widget, and that both forms draw the same cells.

`ModuleCard` and `module_card` coexist on purpose -- the registry still stores plain painter
callables, and step 7 flips the board over once every card has a widget form. That is exactly the
situation where two implementations of one idea quietly diverge, so the central test here renders
the
same surface both ways and compares every cell and every colour, rather than trusting that one calls
the other.

`conformance()` is also tested by feeding it things that are *not* widgets. A checker that returns
no
problems for `object()` would certify anything at all, and the whole value of a protocol is that it
can refuse.
"""

import dataclasses
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.glyph.tier import NF_G  # noqa: E402
from ui.grid.canvas import Canvas  # noqa: E402
from ui.widget.modulecard import (  # noqa: E402
    ModuleCard,
    ModuleRow,
    ModuleSurface,
    module_card,
)
from ui.widget.protocol import Size, Widget, WidgetProps, conformance  # noqa: E402


def _surface(**kw):
    base = dict(module_id="quasar", card_title="MODULES",
                title_ladder=("Quasar   v1.0", "Quasar v1", "Quasar"),
                healthy=True, action_ladder=("[x] do", "[x]"),
                rows=(ModuleRow(("queue 3", "3 queued"), ("2 active", "2"), ink="emphasis"),
                      ModuleRow(("MPS",), ("sandbox on", "sandbox"), ink="detail")),
                accent="#7aa2f7")
    return ModuleSurface(**{**base, **kw})


class ProtocolIsReal(unittest.TestCase):
    def test_the_reference_widget_satisfies_the_protocol(self):
        self.assertEqual(conformance(ModuleCard()), [])
        self.assertIsInstance(ModuleCard(), Widget)

    def test_an_object_that_is_not_a_widget_is_refused_by_name(self):
        problems = conformance(object())
        self.assertEqual(sorted(problems),
                         ["object has no measure()", "object has no render()"],
                         "the checker passed a non-widget, so it certifies nothing")

    def test_a_partial_widget_names_the_missing_half(self):
        class NoRender:
            def measure(self, avail, props):
                return Size(1, 1)

        self.assertEqual(conformance(NoRender()), ["NoRender has no render()"])
        self.assertNotIsInstance(NoRender(), Widget)

    def test_a_non_callable_member_is_not_mistaken_for_conformance(self):
        class AttributeNotMethod:
            measure = 7                       # type: ignore[assignment]

            def render(self, area, surface, props, theme):
                pass

        self.assertIn("AttributeNotMethod.measure is not callable",
                      conformance(AttributeNotMethod()))

    def test_props_are_frozen_by_contract(self):
        # Named exception, not bare `Exception`: a blind assertRaises passes when the assignment
        # fails for any reason at all -- a misspelled field, an unrelated AttributeError -- and
        # would
        # keep passing if props stopped being frozen but happened to reject writes another way.
        # Freezing is the property under test, so ask for what freezing actually raises.
        surface = _surface()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            surface.card_title = "changed"     # type: ignore[misc]
        self.assertIsInstance(surface, WidgetProps)


class SizeMath(unittest.TestCase):
    def test_an_empty_size_is_falsy(self):
        self.assertFalse(Size(0, 5))
        self.assertFalse(Size(5, 0))
        self.assertTrue(Size(1, 1))

    def test_measure_never_asks_for_more_than_exists(self):
        card = ModuleCard()
        offered = Size(12, 3)
        self.assertLessEqual(card.measure(offered, _surface()).width, offered.width)
        self.assertLessEqual(card.measure(offered, _surface()).height, offered.height)

    def test_a_taller_request_grows_with_declared_rows(self):
        card = ModuleCard()
        few = card.measure(Size(200, 200), _surface(rows=()))
        many = card.measure(Size(200, 200),
                            _surface(rows=tuple(ModuleRow(("x",)) for _ in range(4))))
        self.assertGreater(many.height, few.height,
                           "measure ignores rows the renderer will try to draw")


class BothFormsAgree(unittest.TestCase):
    def test_the_widget_and_the_function_produce_identical_cells_and_colours(self):
        surface = _surface()
        via_widget = Canvas(60, 10)
        via_function = Canvas(60, 10)
        ModuleCard().render((1, 1, 58, 8), via_widget, surface)
        module_card(via_function, 1, 1, 58, 8, NF_G, surface)
        self.assertEqual(via_widget.plain(), via_function.plain(),
                         "the widget and the function it wraps render different text")
        self.assertEqual(via_widget.fingerprint(), via_function.fingerprint(),
                         "they differ in colour while agreeing in text")

    def test_the_widget_draws_nothing_outside_its_rectangle(self):
        cv = Canvas(40, 8)
        ModuleCard().render((1, 1, 38, 6), cv, _surface())
        self.assertEqual(cv.overflow, [])
        self.assertEqual(cv.collide, [])

    def test_the_register_on_the_props_selects_the_glyphs(self):
        nerd, plain = Canvas(60, 10), Canvas(60, 10)
        card = ModuleCard()
        card.render((1, 1, 58, 8), nerd, _surface())
        card.render((1, 1, 58, 8), plain, _surface(register="plain"))
        self.assertNotEqual(nerd.glyphs(), plain.glyphs(),
                            "both registers drew the same characters, so the field is ignored")
        # Colours and geometry must still match: only glyphs may differ (M13).
        self.assertEqual(nerd.fingerprint(), plain.fingerprint())

    def test_a_narrow_render_degrades_without_crashing(self):
        """A widget that throws at an awkward size is a widget the layout cannot offer a slot to."""
        for width, height in ((30, 8), (24, 5), (18, 4), (12, 3), (8, 2)):
            with self.subTest(size=f"{width}x{height}"):
                cv = Canvas(width, height)
                ModuleCard().render((1, 1, width - 2, height - 2), cv, _surface())


if __name__ == "__main__":
    unittest.main()
