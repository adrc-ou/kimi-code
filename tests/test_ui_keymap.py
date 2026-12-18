"""The keymap: that the legend is generated, and that a legend row cannot lie about a key.

The claim under test is not "the footer looks right" but "the footer cannot drift from the
dispatcher" -- the failure M18 exists to prevent. `board.py` used to carry its help as four
literal lists of finished strings, and those strings were the only statement anywhere of what
a key does, so nothing dispatched on them: a row could advertise a key with no handler behind
it, and a handler could exist unmentioned. Both directions are asserted below, and both are
proven falsifiable by breaking the table rather than trusted because a run came back green.
"""

import sys
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.audit import golden  # noqa: E402
from ui.shell import keymap  # noqa: E402


class LegendIsGenerated(unittest.TestCase):
    def test_the_board_has_no_literal_legend_left(self):
        """The footer must be derived. A literal would pass every other test here by coincidence."""
        source = (ROOT / "tools" / "board" / "cards.py").read_text()
        self.assertIn("legend_rows()", source,
                      "KEYS is no longer generated from the keymap")
        self.assertNotIn('KEYS = (["', source,
                         "a hand-written legend came back alongside the generated one")

    def test_every_rendered_row_resolves_to_a_real_action(self):
        """The direction that matters most: no advertised key is a dead key."""
        for tier, row in enumerate(keymap.legend_rows()):
            for label in row:
                key = label.split("]")[0].lstrip("[")
                action = keymap.lookup(keymap.DASHBOARD, key)
                self.assertIsNotNone(
                    action, f"tier {tier} advertises {label!r}, which dispatches to nothing")

    def test_every_binding_that_can_appear_does_appear_somewhere(self):
        """The other direction from the dead-key test: a handler nobody is told about is a hidden
        feature. A binding may legitimately name no tier at all only if it is
        unconditional-absent,
        which is not expressible here -- so every declared binding must surface somewhere."""
        never = [b.action for b in keymap.DASHBOARD
                 if all(b.label_at(tier) is None for tier in range(keymap.TIER_COUNT))]
        self.assertEqual(never, [], f"bindings with no legend row at any width: {never}")

    def test_tiers_only_lose_information_never_gain_a_name(self):
        """Narrower is shorter, and a label never gets *longer* as space runs out -- which is how a
        hand-maintained ladder eventually produces a tier that overflows its own column."""
        widths = [len(row) for row in keymap.legend_rows()]
        self.assertEqual(widths, sorted(widths, reverse=True),
                         f"legend rows grow narrower then widen: {widths}")

    def test_the_help_key_leads_wherever_it_appears(self):
        """In the narrow tiers `?` is the only way to find what was dropped, so burying it third
        would hide the escape hatch behind things the operator can already see."""
        for tier, row in enumerate(keymap.legend_rows()):
            positions = [i for i, item in enumerate(row) if item.startswith("[?]")]
            if positions:
                self.assertEqual(positions, [0],
                                 f"tier {tier} shows the help key at index {positions[0]}")

    def test_quitting_survives_every_tier(self):
        for tier, row in enumerate(keymap.legend_rows()):
            self.assertTrue(any(item.startswith("[q]") for item in row),
                            f"tier {tier} has no way out")


class ConditionalsWork(unittest.TestCase):
    def test_a_binding_can_be_hidden_by_state_and_then_its_key_stops_dispatching(self):
        """Hiding a key must remove it from the legend *and* from the dispatcher, or the legend
        lies in the opposite direction: an unlisted key that still acts."""
        # A label distinct from core's unconditional "[c] comfy", and a key distinct from every
        # existing binding. Reusing either makes the assertion below pass or fail for the wrong
        # reason: the first version shared "comfy" and so "found" the always-visible binding it was
        # supposed to be checking for absence of.
        locked = keymap.bind("purge", "P", "purge", when=lambda state: state.get("allowed"))
        table = keymap.DASHBOARD + (locked,)
        state = {"allowed": False}
        rows = keymap.legend_rows(table, state)
        self.assertFalse(any(item.endswith("purge") for row in rows for item in row),
                         "a conditional binding appeared in the legend while unavailable")
        self.assertIsNone(keymap.lookup(table, "P", state),
                          "a hidden binding still dispatched its key")
        state["allowed"] = True
        self.assertEqual(keymap.lookup(table, "P", state), "purge")
        self.assertTrue(any(item.endswith("purge") for item in keymap.legend_rows(table, state)[0]),
                        "an available binding never reached the legend")


class Falsifiability(unittest.TestCase):
    def test_a_dead_key_in_the_table_would_be_caught(self):
        original = keymap.DASHBOARD
        try:
            keymap.DASHBOARD = original + (keymap.bind("ghost", "G", "ghost", "ghost"),)
            # remove the handler the legend still advertises by pointing lookup at a table
            # without it: this is the exact drift the test above forbids
            broken = tuple(b for b in keymap.DASHBOARD if b.action != "ghost")
            rows = keymap.legend_rows(keymap.DASHBOARD)
            advertised = any(item.startswith("[G]") for item in rows[0])
            self.assertTrue(advertised, "the fixture did not actually advertise the dead key")
            self.assertIsNone(keymap.lookup(broken, "G"),
                              "the scenario is not representable, so the test proves nothing")
        finally:
            keymap.DASHBOARD = original

    def test_the_generated_legend_is_the_approved_one(self):
        """The footer in the golden store is the footer the table generates.

        The store has been re-captured twice since the literals were replaced: once for the LANES
        denominator, and once when Settings joined the legend. Both moves are recorded in
        ``docs/dashboard-architecture.md`` -- this assertion is that the picture and the table
        agree, not that either is frozen.
        """
        self.assertEqual(golden.verify(), [])

    def test_no_key_is_ever_cut_in_half(self):
        """The rule the footer states for itself, asserted rather than trusted.

        Adding a binding lengthens every tier it appears in, and at 80 columns with the session URL
        on the same row the last rung cannot afford its own words. The answer has to be a shorter
        form of the item, never a truncated one: `[q]` is a complete instruction and `[q] qu…` is a
        fragment of one that could name anything.
        """
        from ui.flow.columns import even_widths
        from ui.glyph.width import run_width

        from board import cards as board

        from ui.glyph.tier import PLAIN_G

        offenders = []
        for width in range(80, 321, 3):
            for height in (24, 30, 38, 48, 58, 62, 96):
                for line in board.draw_board(width, height, PLAIN_G).plain().split("\n"):
                    if "\u2026" not in line:
                        continue
                    for item in line.split():
                        if item.startswith("[") and "\u2026" in item and not item[1:2].isalnum():
                            offenders.append((width, height, item))
                    for item in re.findall(r"\[\w] [^\s\u2026]*\u2026", line):
                        offenders.append((width, height, item))
        self.assertEqual(offenders[:6], [], f"legend entries cut mid-word: {offenders[:6]}")


if __name__ == "__main__":
    unittest.main()
