"""The colour system as a contract: roles equal what they replaced, guarantees can be violated, and
no colour literal escapes the palette.

Three claims, each with the evidence that makes it mean something.

*The theme is a refactor, not a redesign.* Every resolved role is compared against the inline
expression it replaced, at the byte level. This is the only kind of test that can distinguish "I
moved the guarantees into one place" from "I quietly changed a colour while doing so", and the
golden grids back it up from the other side: 28 frames, identical.

*The guarantees can fail.* A resolver that always returns a theme is not checking anything, so
each of the three classes is handed a palette built to break it, and asked to refuse. This is
M24 applied to the mechanism that is supposed to protect every other claim (M11).

*No literal escapes.* The rule that makes a design system a design system rather than a naming
scheme is that only tier 1 may state a colour. That is checkable with a scan, so it is checked
with a scan -- and the scan is itself proven to find something, by pointing it at a file that
has a colour in it.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.chroma import tokens  # noqa: E402
from ui.chroma.math import alpha, mix  # noqa: E402
from ui.chroma.theme import (  # noqa: E402
    GRAPHIC,
    SEPARATION,
    TEXT,
    THEME,
    ThemeError,
    resolve,
)

#: Each entry is (role path, resolved value, the expression that used to be written inline).
#: Hard-coded on purpose: importing the old expression from where it used to live would only prove
#: that two callers of one function agree with each other.
EXPECTED = [
    (("surface", "plot"), mix(tokens.S1, tokens.PAPER, .10)),
    (("surface", "ticker"), mix(tokens.S2, tokens.VOID, .45)),
    (("surface", "card"), tokens.S1),
    (("surface", "page"), tokens.VOID),
    (("surface", "sunken"), tokens.S3),
    (("surface", "raised"), tokens.S2),
    (("surface", "drain"), tokens.DANGER),
    (("ink", "primary"), tokens.TXT),
    (("ink", "secondary"), tokens.DIM),
    (("ink", "tertiary"), tokens.FAINT),
    (("ink", "axis"), tokens.AXIS),
    (("ink", "on_tab"), tokens.TAB_INK),
    (("ink", "on_drain"), tokens.WHITE),
    (("ink", "brand"), mix(tokens.VIO, tokens.TXT, .2)),
    (("ink", "meta"), mix(tokens.TXT, tokens.S1, .28)),
    (("ink", "log_line"), mix(tokens.TXT, tokens.S1, .30)),
    (("ink", "token"), mix(tokens.TXT, tokens.S1, .05)),
    (("ink", "fold_note"), mix(tokens.AMB, tokens.TXT, .3)),
    (("ink", "quiet"), mix(tokens.TXT, tokens.S1, .22)),
    (("component", "rail_alarm"), alpha(tokens.DANGER, tokens.S1, .62)),
    (("component", "gridline"), tokens.GRID_SOFT),
    (("component", "gridline_bright"), mix(tokens.GRID, tokens.TXT, .70)),
    (("component", "baseline"), tokens.GRID),
    (("component", "ring"), tokens.S2),
    (("component", "meter_reading"), mix(tokens.ACC, tokens.TXT, .3)),
]


class RolesAreTheOldExpressions(unittest.TestCase):
    def test_every_resolved_role_equals_what_it_replaced(self):
        for (group, role), value in EXPECTED:
            self.assertEqual(getattr(THEME, group)[role], value,
                             f"{group}.{role} changed while being moved into the theme")

    def test_every_identity_is_a_tier_one_value(self):
        # Scoped to REFERENCE, the declared palette, rather than the module's whole namespace: that
        # holds __loader__ and friends, and a name that is not hashable is a bug in the test, not a
        # finding about the theme.
        from ui.chroma.theme import REFERENCE
        declared = set(REFERENCE.values())
        for name, colour in THEME.identity.items():
            self.assertIn(colour, declared,
                          f"{name}'s accent is not a tier-1 value; it cannot be rethemeed")


class GuaranteesAreReal(unittest.TestCase):
    def test_the_shipped_theme_satisfies_everything_it_claims(self):
        broken = [g.label for g in THEME.guarantees if g.violation()]
        self.assertEqual(broken, [], f"resolved theme violates {broken}")

    def test_all_three_classes_are_represented(self):
        kinds = {g.kind for g in THEME.guarantees}
        self.assertEqual(kinds, {TEXT, GRAPHIC, SEPARATION},
                         "a class with no member is a class that is not being checked")

    def test_the_tab_ink_promise_covers_every_accent_it_sits_on(self):
        """The single guarantee most likely to be silently broken, because it is one ink on many
        grounds and nothing but this check enumerates the grounds."""
        tabs = [g for g in THEME.guarantees if g.label.startswith("ink.on_tab")]
        self.assertEqual(len(tabs), len(THEME.identity),
                         "an accent was added without a legibility claim against it")
        for g in tabs:
            self.assertGreaterEqual(g.measure(), g.floor, g.label)

    def test_the_resolver_refuses_a_text_guarantee_broken(self):
        with self.assertRaises(ThemeError) as caught:
            resolve(TAB_INK=tokens.S1)          # tab ink equal to the card: invisible titles
        self.assertIn("ink.on_tab", str(caught.exception))

    def test_the_resolver_refuses_a_separation_guarantee_broken(self):
        with self.assertRaises(ThemeError) as caught:
            resolve(S3=tokens.S1)               # groove the same as the card: no track at all
        self.assertIn("surface.sunken", str(caught.exception))

    def test_the_resolver_refuses_a_graphic_guarantee_broken(self):
        with self.assertRaises(ThemeError) as caught:
            resolve(GRN=tokens.S1)              # calm marks the colour of nothing
        self.assertIn("state.calm", str(caught.exception))

    def test_violations_are_all_reported_not_just_the_first(self):
        with self.assertRaises(ThemeError) as caught:
            resolve(TAB_INK=tokens.S1, S3=tokens.S1)
        body = str(caught.exception)
        self.assertIn("ink.on_tab", body)
        self.assertIn("surface.sunken", body)


class IdentityIsStable(unittest.TestCase):
    def test_an_undealt_card_raises_rather_than_defaulting(self):
        """M12: a widget painted in a neighbour's colour is as lost as one painted in grey."""
        with self.assertRaises(KeyError):
            THEME.accent_of("no-such-card")

    def test_no_two_cards_share_an_identity(self):
        """M12: colour is an address, and two cards at one address is one card too many to find.

        This used to assert the opposite -- that CYA was dealt to both `throughput` and `module`,
        a collision inherited from the first mockup when six hues covered six cards. The seventh
        card needed a seventh hue, so `MAG` exists and this is the guard that keeps it from being
        spent twice.
        """
        dealt = list(THEME.identity.values())
        dupes = {colour for colour in dealt if dealt.count(colour) > 1}
        self.assertEqual(dupes, set(), "colour is an address, not a decoration")

    def test_an_identity_survives_a_retheme_with_its_card(self):
        """The map is keyed by card, so a card that renames its hue keeps its address.

        Guarded because the palette is shared with the state colours by design -- `stack` and
        `calm` are the same green -- which means a retheme can quietly put two cards on one
        colour while every name in the file still looks distinct.
        """
        self.assertEqual(len(set(THEME.identity)), len(THEME.identity))
        self.assertEqual(THEME.accent_of("module"), THEME.identity["module"])


class LiteralsStayInThePalette(unittest.TestCase):
    """Only tier 1 may state a colour; everything above it derives one (M11)."""

    EXEMPT = {"tokens.py", "theme.py", "ucd.py"}

    def _offenders(self, roots):
        import re
        hex_colour = re.compile(r'["\']#[0-9a-fA-F]{6}["\']')
        found = []
        for root in roots:
            for path in sorted(Path(root).rglob("*.py")):
                if path.name in self.EXEMPT:
                    continue
                for n, line in enumerate(path.read_text().splitlines(), 1):
                    if hex_colour.search(line):
                        found.append(f"{path}:{n}: {line.strip()[:70]}")
        return found

    def test_no_colour_literal_outside_tier_one(self):
        offenders = self._offenders([ROOT / "tools" / "ui", ROOT / "tools" / "board"])
        self.assertEqual(offenders, [], "colour literal escaped the palette:\n  "
                                        + "\n  ".join(offenders))

    def test_the_scan_actually_finds_one(self):
        """Without this, an over-broad exclusion list would make the scan above check nothing."""
        probe = ROOT / "tools" / "ui" / "_literal_probe_tmp.py"
        probe.write_text('X = "#123456"\n')
        try:
            self.assertEqual(len(self._offenders([ROOT / "tools" / "ui"])), 1)
        finally:
            probe.unlink()


if __name__ == "__main__":
    unittest.main()
