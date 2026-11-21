"""Modes and overlays: that read-only is real, that it says so, and that nothing interrupts.

Three properties, each tied to a ruling made during the design rather than invented here.

**Drain mode suppresses input and refuses to do so silently (M20).** The operator asked for the
whole
surface to become read-only except the cancel key, with visible acknowledgement of anything ignored.
The reason given was that silent rejection is indistinguishable from a hung program, and the
operator's
next action would be to press the key harder. So "refused" is a countable event, and this asserts
both
that input is suppressed and that the suppression was *observed*.

**An alarm does not steal focus (M21).** The board is watched from across the room while something
else is being investigated. An arriving alarm therefore increments a badge on whatever is open
rather
than replacing it, and there is no queue the operator must clear before the interface is usable
again.

**Read-only is enforced in the dispatcher, not at call sites.** A mode that depends on every future
action remembering to check is a mode that the next action added will forget. That is tested by
dispatching an action that exists and confirming it was refused, which a per-site check could not
guarantee.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.app.overlay import Overlay, UIState, dispatch  # noqa: E402
from ui.shell import keymap  # noqa: E402


class DrainModeIsReadOnly(unittest.TestCase):
    def setUp(self):
        self.ui = UIState()

    def test_entering_drain_flips_the_mode_and_dirties_layout(self):
        self.assertEqual(dispatch(self.ui, "drain"), "layout",
                         "the banner row is a structural change, not a repaint")
        self.assertTrue(self.ui.modes.on("drain"))

    def test_every_other_action_is_refused_while_it_is_on(self):
        dispatch(self.ui, "drain")
        for action in ("requests", "stack", "events", "alarms", "logs", "keepawake",
                       "comfy_restart", "help"):
            with self.subTest(action=action):
                before = len(self.ui.overlays.stack)
                dispatch(self.ui, action)
                self.assertEqual(len(self.ui.overlays.stack), before,
                                 f"{action} acted while the board was read-only")

    def test_a_refused_key_is_recorded_rather_than_dropped(self):
        """The acknowledgement half of the ruling: received, and visibly so."""
        dispatch(self.ui, "drain")
        dispatch(self.ui, "requests")
        self.assertEqual(self.ui.modes.refused, 1, "the refusal was silent")
        self.assertTrue(self.ui.modes.take_refusal(), "nothing to flash")
        self.assertEqual(self.ui.modes.refused, 0, "the flash must be consumed, not accumulate")

    def test_many_refusals_flash_once_not_many_times(self):
        dispatch(self.ui, "drain")
        for _ in range(9):
            dispatch(self.ui, "stack")
        self.assertTrue(self.ui.modes.take_refusal())
        self.assertFalse(self.ui.modes.take_refusal(),
                         "a held key would otherwise strobe the frame for every repeat")

    def test_the_cancel_key_still_works(self):
        dispatch(self.ui, "drain")
        dispatch(self.ui, "cancel_drain")
        self.assertFalse(self.ui.modes.on("drain"))
        # and control is back
        dispatch(self.ui, "requests")
        self.assertTrue(self.ui.overlays.showing)

    def test_cancelling_when_not_in_drain_changes_nothing(self):
        self.assertEqual(dispatch(self.ui, "cancel_drain"), "none")

    def test_the_escape_key_is_named_by_the_mode_that_needs_it(self):
        """An operator in a mode they did not choose must never have to guess how to leave it."""
        mode = self.ui.modes.read_only
        dispatch(self.ui, "drain")
        self.assertIsNotNone(self.ui.modes.read_only)
        self.assertEqual(self.ui.modes.read_only.escape_key, "x")
        self.assertIsNone(mode, "a fresh board is not in any mode")

    def test_the_mode_cannot_be_entered_twice_into_a_stuck_state(self):
        dispatch(self.ui, "drain")
        dispatch(self.ui, "drain")     # read-only suppresses it... which would be a trap
        # ...so drain toggles rather than being suppressed by itself
        self.assertFalse(self.ui.modes.on("drain"),
                         "the only key that leaves the mode stopped working inside the mode")


class AlarmsDoNotInterrupt(unittest.TestCase):
    def test_an_open_view_keeps_its_place_and_only_gains_a_count(self):
        ui = UIState()
        ui.overlays.push(Overlay("requests", ("in flight", "requests", "req")))
        depth = len(ui.overlays.stack)
        top = ui.overlays.top
        badge = ui.overlays.badge(3)
        self.assertEqual(badge, " +3")
        self.assertEqual(len(ui.overlays.stack), depth)
        self.assertIs(ui.overlays.top, top, "an alarm replaced what the operator was reading")

    def test_nothing_is_owed_an_acknowledgement(self):
        ui = UIState()
        self.assertEqual(ui.overlays.badge(0), "",
                         "a quiet board must not show a zero badge")

    def test_the_escape_key_at_the_bottom_of_the_stack_does_not_quit(self):
        """Quitting is a deliberate act with its own key; Escape closes a view or does nothing."""
        ui = UIState()
        self.assertIsNone(ui.overlays.pop(), "Escape on the dashboard must be inert, not fatal")
        ui.overlays.push(Overlay("requests", ("in flight",)))
        self.assertIsNotNone(ui.overlays.pop())
        self.assertFalse(ui.overlays.showing)


class OverlaysNest(unittest.TestCase):
    def test_a_drill_down_returns_to_its_parent_not_to_the_dashboard(self):
        ui = UIState()
        ui.overlays.push(Overlay("requests", ("in flight",)))
        ui.overlays.push(Overlay("request_detail", ("one request",)))
        self.assertEqual(ui.overlays.pop().name, "request_detail")
        self.assertEqual(ui.overlays.top.name, "requests")

    def test_closing_all_returns_to_the_board(self):
        ui = UIState()
        ui.overlays.push(Overlay("a", ("a",)))
        ui.overlays.push(Overlay("b", ("b",)))
        ui.overlays.close_all()
        self.assertFalse(ui.overlays.showing)


class TheTableIsConsistent(unittest.TestCase):
    def test_every_dashboard_action_is_understood_by_the_dispatcher(self):
        """A binding that dispatches to nothing is the dead key M18 forbids, one layer in."""
        unknown = []
        for binding in keymap.DASHBOARD:
            ui = UIState()
            reach = dispatch(ui, binding.action)
            if reach == "none" and binding.action not in {"quit", "refresh"}:
                unknown.append(binding.action)
        self.assertEqual(unknown, [], f"bound keys with no dispatcher case: {unknown}")

    def test_a_refusal_while_an_overlay_is_open_asks_for_a_repaint(self):
        """The flash has to be drawn, so a refusal while a view is showing is a real paint."""
        ui = UIState()
        dispatch(ui, "drain")
        ui.overlays.push(Overlay("requests", ("in flight",)))
        self.assertEqual(dispatch(ui, "stack"), "paint")   # same answer, different reason

    def test_a_refusal_acknowledges_on_the_bare_board_too(self):
        """No view is open, so nothing *has* to change -- and the operator still gets an answer.

        An earlier version of this test asserted `"none"` here, reasoning that a repaint with
        nothing visible on it was the idle timer returning under a new name. That was the wrong
        trade: the timer painted because a clock said so, and this paints once because the operator
        pressed a key and the program is in a mode that will not honour it. Silent rejection is
        what M20 forbids, and it is no less silent for happening while the dashboard is showing.
        """
        ui = UIState()
        dispatch(ui, "drain")
        self.assertEqual(dispatch(ui, "stack"), "paint")
        self.assertEqual(ui.modes.refused, 1)


if __name__ == "__main__":
    unittest.main()
