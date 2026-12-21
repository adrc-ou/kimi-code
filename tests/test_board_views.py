"""The board's views: that they show what the board knows, and change only what they may.

Three claims hold this up, and each is checked where it can actually fail:

**A panel is drawn from props, the same values its card drew from.** A drill-down that re-derived a
number would be a second source for one fact, which is the defect class this whole conversion has
been removing -- so the assertions compare a view's line against the props it was handed, not
against a constant.

**Nothing a view paints escapes the card region.** The overflow and collision checks in the
conformance suite cover the approved frames; they do not open panels. These do, at the sizes where a
panel has to give up rows rather than cover the legend.

**Settings writes, and says when it could not.** A preference that silently failed is the worst
outcome available to a settings panel -- the operator believes the change was remembered -- so the
failure path is asserted with the same weight as the success path, including that a partial write
does not drop the keys the panel did not touch.
"""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

from board import cards as board  # noqa: E402
from board import views as board_views  # noqa: E402
from board.runtime import resolve_tier  # noqa: E402
from ui.app.overlay import Overlay, UIState, dispatch  # noqa: E402
from ui.glyph.tier import NF_G, PLAIN_G  # noqa: E402
from ui.model.dashboard import DashboardModel, Event, PoolFacts  # noqa: E402
from ui.shell import keymap  # noqa: E402
from ui.widget.overlay import TAIL, interior  # noqa: E402


def props():
    return board.props_from_fixtures()


def texts(lines):
    return [text for text, _ink in lines]


class ViewsShowWhatTheBoardKnows(unittest.TestCase):
    def setUp(self):
        self.views = board_views.build_views(None)

    def test_the_requests_panel_lists_the_table_the_card_listed(self):
        p = props()
        lines = texts(self.views["requests"].rows(p, None, UIState()))
        self.assertIn("lane", lines[0])
        # Every row, not the first eight. A modal sized to the board has room for the whole table on
        # any terminal the board supports, so "the view shows what the card showed" now means all of
        # it -- and the count is asserted too, because a view that quietly listed three of nine
        # would still satisfy the loop above.
        self.assertEqual(len(lines) - 1, len(p.requests))
        for row in p.requests:
            self.assertTrue(any(row[1] in line for line in lines[1:]),
                            f"{row[1]} is on the card and not in its view")

    def test_an_empty_table_says_so_rather_than_printing_a_header(self):
        import dataclasses

        lines = texts(self.views["requests"].rows(dataclasses.replace(props(), requests=()),
                                                  None, UIState()))
        self.assertEqual(lines, ["nothing is in flight"])

    def test_the_stack_panel_names_only_the_services_that_reported(self):
        lines = texts(self.views["stack"].rows(props(), None, UIState()))
        for name, _healthy, _age in props().services:
            self.assertTrue(any(name in line for line in lines), name)
        self.assertNotIn("no service has reported yet", lines)

    def test_a_service_that_stopped_answering_is_not_shown_healthy(self):
        import dataclasses

        dark = [tuple(row[:1]) + (False,) + tuple(row[2:]) for row in props().services]
        lines = texts(self.views["stack"].rows(dataclasses.replace(props(), services=dark),
                                               None, UIState()))
        self.assertTrue(all(not line.startswith(" ok ") for line in lines[1:]), lines)

    def test_events_come_from_the_model_and_nowhere_else(self):
        model = DashboardModel(pool=PoolFacts(budget=1, reserved=1), lanes={},
                               events=(Event(at=1.0, kind="pool", text="1,000 reserved"),))
        lines = texts(self.views["events"].rows(props(), model, UIState()))
        self.assertEqual(lines[0].split(), ["pool", "1,000", "reserved"],
                         "an event line is the kind and its text, laid out")
        # The point of the view: one event is one line, and a second event adds a line
        # rather than merging into a summary the ticker already is.
        two = DashboardModel(pool=PoolFacts(budget=1, reserved=1), lanes={},
                             events=(Event(at=1.0, kind="pool", text="a"),
                                     Event(at=2.0, kind="service", text="b")))
        self.assertEqual(len(texts(self.views["events"].rows(props(), two, UIState()))), 2)

    def test_an_unwired_view_says_what_is_missing(self):
        lines = texts(self.views["logs"].rows(props(), None, UIState()))
        self.assertTrue(any("not reachable" in line for line in lines), lines)
        # The honest half: it names where the capability will come from rather than shrugging.
        self.assertTrue(any("collector" in line for line in lines), lines)

    def test_no_view_names_a_module(self):
        """Core does not get to say what a module is called, not even in a fallback panel."""
        for name, view in self.views.items():
            lines = texts(view.rows(props(), None, UIState()))
            joined = " ".join(lines) + " " + " ".join(view.title)
            for module in ("comfyui", "ComfyUI"):
                self.assertNotIn(module, joined, f"{name} hard-codes a module id")


class PanelsStayInsideTheirRegion(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = board_views.TerminalStore(Path(self.directory.name))
        self.terminal = self.store.load()
        self.views = board_views.build_views(self.store)

    def painted(self, width, height, name, g=NF_G):
        # A *loaded* terminal, so the settings panel takes its real path: an unloaded state returns
        # a one-line note from the guard, and a geometry test that only ever drew the note would
        # prove nothing about the panel an operator sees.
        state = UIState()
        state.terminal = self.terminal
        return board.draw_board(width, height, g, view=self.views[name], state=state, p=props())

    def test_a_panel_never_reaches_the_header_or_the_footer(self):
        for size in ((160, 48), (128, 38), (104, 30), (86, 62), (80, 24), (232, 58), (320, 96)):
            for name in self.views:
                with self.subTest(size=size, view=name):
                    cv = self.painted(*size, name)
                    self.assertEqual(cv.overflow, [], f"{name} drew outside its clip at {size}")

    def test_the_view_survives_the_narrowest_terminal_the_board_supports(self):
        # 80x24 is the support floor. A panel that cannot fit there must decline cleanly rather than
        # overwrite the legend, which is the only thing telling the operator how to leave.
        cv = self.painted(80, 24, "requests", g=PLAIN_G)
        footer = [line for line in cv.plain().split("\n") if "[q]" in line]
        self.assertTrue(footer, "the legend vanished under the panel")
        self.assertIn("[q]", footer[0])

    def test_a_long_view_counts_what_it_could_not_show(self):
        """The tail count has to be arithmetically right, whatever the region's height became.

        Derived from the frame rather than from a constant, because the budget is now the modal's
        own geometry: pinning a row count here would re-import the fixed ceiling this change
        removed.
        """
        total = 200
        long_view = board_views._SimpleView(
            "long", ("long", "long", "long"), "#ffffff",
            lambda p, m, s, width=None: [(f"row {n}", "#ffffff") for n in range(total)])
        out = board.draw_board(160, 48, NF_G, view=long_view, state=UIState(), p=props()).plain()
        shown = max(int(n) for n in re.findall(r"row (\d+)", out)) + 1
        self.assertIn(f"+{total - shown} {TAIL}", out,
                      "the modal did not count what it dropped, or counted wrong")
        self.assertNotIn(f"row {shown}", out, "the modal drew a row past the count it claimed")
        # The point of the change, asserted: a detail view is no longer capped at a tooltip's
        # height.
        self.assertGreater(shown, 8, "the modal still stops at the old eight-row ceiling")


class TheModalTakesTheBoard(unittest.TestCase):
    """The drill-down occludes the widgets and keeps the chrome, and looks like a widget doing it.

    The earlier behaviour was a content-sized panel bottom-anchored inside the card grid, drawn with
    a plainer border and a lower-case title than every card. On screen that read as a rendering
    fault: a pink box overlapping STACK, unrecognisable as either a card or a dialog. These assert
    the four properties that make it read as a modal instead.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = board_views.TerminalStore(Path(self.directory.name))
        self.views = board_views.build_views(self.store)
        self.state = UIState()
        self.state.terminal = self.store.load()

    def frame(self, name, width=160, height=48, g=NF_G):
        view = self.views[name]
        cv = board.draw_board(width, height, g, view=view, state=self.state, p=props())
        return cv, view

    def test_every_card_is_covered(self):
        for name in ("alarms", "requests", "stack", "logs"):
            with self.subTest(view=name):
                plain = props()
                cards = board.draw_board(160, 48, NF_G, p=plain).plain()
                covered = [title for title in ("CAPACITY", "THROUGHPUT", "LANES", "MODULES")
                           if title in cards]
                _cv, _v = None, None
                out = self.frame(name)[0].plain()
                for title in covered:
                    self.assertNotIn(title, out,
                                     f"{name} left {title} showing through: not a modal")

    def test_the_header_and_the_legend_survive_it(self):
        out = self.frame("alarms")[0].plain()
        self.assertIn("Kimi Harness", out, "the modal covered the header")
        self.assertIn("[q]", out, "the modal covered the legend: no visible way out")

    def test_its_title_is_in_the_same_register_as_a_cards(self):
        cv, view = self.frame("alarms")
        head = cv.plain().split("\n")
        title_row = next((line for line in head
                          if view.title[0].upper() in line.upper() and "ALARM" in line.upper()), "")
        self.assertTrue(title_row, f"no modal title row found; head was {head[:3]}")
        # The mark and the accent tab are what make it a card-family widget rather than a bordered
        # box.
        g = NF_G
        self.assertIn(g[view.mark], title_row, "the modal title carries no glyph mark")

    def test_the_foot_names_both_keys_that_leave(self):
        out = self.frame("alarms")[0].plain()
        self.assertTrue(any("esc or a to close" in line for line in out.split("\n")),
                        "the modal named only Escape, not the key the operator had just pressed")

    def test_the_interior_is_what_the_modal_occupies(self):
        # The region comes from the plan, so a drain banner must push the modal down rather than
        # have the modal overlap it.
        m = {"header": 1, "banner": 1, "ticker": 1, "footer": 2}
        x, y, w, h = interior(m, 160, 48)
        self.assertEqual((x, y), (1, 2), "the modal started above the banner")
        self.assertEqual(y + h, 48 - 3, "the modal reached into the ticker or the legend")

    def test_the_same_key_closes_the_view_it_opened(self):
        from ui.app.overlay import dispatch

        state = UIState()
        dispatch(state, "alarms", views=self.views)
        self.assertTrue(state.overlays.showing)
        dispatch(state, "alarms", views=self.views)
        self.assertFalse(state.overlays.showing, "pressing the key again stacked a second copy")

    def test_a_different_key_still_stacks(self):
        """Toggling is per-view. Closing the alarms modal by pressing `a` must not be a general
        behaviour that eats the first press of the next key."""
        from ui.app.overlay import dispatch

        state = UIState()
        dispatch(state, "alarms", views=self.views)
        dispatch(state, "stack", views=self.views)
        self.assertEqual(len(state.overlays.stack), 2,
                         [o.name for o in state.overlays.stack])


class SettingsWrites(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)
        self.store = board_views.TerminalStore(self.root)
        self.state = UIState()
        self.state.terminal = self.store.load()
        self.view = board_views.SettingsView(self.store)

    def file(self):
        return self.root / ".local" / "dashboard-terminal.json"

    def test_the_default_is_no_nerd_font(self):
        self.assertEqual(self.state.terminal.glyph_tier, "plain")

    def test_a_toggle_persists_and_comes_back(self):
        self.assertTrue(self.view.handle("setting_1", self.state))
        self.assertEqual(self.state.terminal.glyph_tier, "nerd")
        self.assertEqual(board_views.TerminalStore(self.root).load().glyph_tier, "nerd")

    def test_toggling_twice_returns_to_the_start(self):
        self.view.handle("setting_1", self.state)
        self.view.handle("setting_1", self.state)
        self.assertEqual(self.state.terminal.glyph_tier, "plain")

    def test_a_write_keeps_the_keys_the_panel_never_touched(self):
        """The reason the store rebuilds the record instead of writing two fields.

        The file also holds notification preferences. A partial write would delete them, and the
        operator would discover that turning on a font turned off their alarms.
        """
        self.store.save({"notifications": {"enabled": True, "kinds": ["alarm", "service_failed"]}})
        self.view.handle("setting_1", self.state)
        raw = json.loads(self.file().read_text())
        self.assertEqual(raw["notifications"]["kinds"], ["alarm", "service_failed"])
        self.assertEqual(raw["glyph_tier"], "nerd")

    def test_a_failing_write_is_shown_and_does_not_stop_the_board(self):
        class Broken:
            def load(self):
                return self.store.load()

            def save(self, values):
                raise OSError("read-only file system")

        state = UIState()
        state.terminal = self.store.load()
        view = board_views.SettingsView(Broken())
        self.assertTrue(view.handle("setting_1", state),
                        "a failed save reported nothing to paint")
        self.assertIn("not saved", state.settings_error)
        lines = texts(view.rows(props(), None, state))
        self.assertTrue(any("not saved" in line for line in lines), lines)

    def test_the_panel_shows_the_value_it_just_wrote(self):
        before = texts(self.view.rows(props(), None, self.state))
        self.view.handle("setting_1", self.state)
        after = texts(self.view.rows(props(), None, self.state))
        self.assertTrue(any("nerd" in line for line in after), after)
        self.assertTrue(any("plain" in line for line in before), before)


class TheKeysReachTheirViews(unittest.TestCase):
    def setUp(self):
        self.views = board_views.build_views(None)

    def test_every_bound_key_that_names_a_view_opens_it(self):
        """A key the footer prints must do something.

        `quit` is a two-press ladder, `shell` hands the terminal to a child, and `drain` is a mode
        -- none of them opens a panel, and the assertion would be wrong if they did.
        """
        dead = []
        for binding in keymap.DASHBOARD:
            if binding.action not in board_views.build_views(None):
                continue
            state = UIState()
            state.terminal = object()
            reach = dispatch(state, binding.action, views=self.views)
            if reach == "none" or not state.overlays.showing:
                dead.append(binding.action)
        self.assertEqual(dead, [], f"keys that still do nothing: {dead}")

    def test_a_digit_changes_a_setting_only_inside_the_panel(self):
        state = UIState()
        state.terminal = board_views.TerminalStore(Path(tempfile.mkdtemp())).load()
        state.settings_error = None
        self.assertEqual(dispatch(state, "setting_1", views=self.views), "none",
                         "a digit changed a preference from the bare dashboard")
        dispatch(state, "settings", views=self.views)
        self.assertTrue(state.overlays.showing)

    def test_escape_leaves_the_view_and_the_board_is_unchanged(self):
        state = UIState()
        dispatch(state, "alarms", views=self.views)
        dispatch(state, "escape")
        self.assertFalse(state.overlays.showing)
        self.assertEqual(board.draw_board(160, 48, NF_G, p=props(), state=state).fingerprint(),
                         board.draw_board(160, 48, NF_G, p=props()).fingerprint(),
                         "opening and closing a view left the board different")

    def test_the_help_panel_lists_every_key_the_footer_advertises(self):
        lines = texts(self.views["help"].rows(props(), None, UIState()))
        for binding in keymap.active(keymap.DASHBOARD):
            if binding.label_at(0):
                self.assertTrue(any(f"{binding.key} " in line or line.strip().endswith(
                    binding.key) for line in lines), f"{binding.key} bound but not listed")


class TheTierComesFromThePreference(unittest.TestCase):
    def test_the_saved_preference_answers_when_no_flag_is_given(self):
        with tempfile.TemporaryDirectory() as directory:
            store = board_views.TerminalStore(Path(directory))
            store.save({"glyph_tier": "nerd", "colour_tier": "truecolor"})
            self.assertEqual(resolve_tier(None, store), "nerd")
            # The override still has to win, or the golden capture cannot ask for a register.
            self.assertEqual(resolve_tier("plain", store), "plain",
                             "the override stopped outranking the file")

    def test_a_missing_file_answers_plain(self):
        with tempfile.TemporaryDirectory() as directory:
            fresh = board_views.TerminalStore(Path(directory))
            self.assertEqual(resolve_tier(None, fresh), "plain")


class PanelsThatAskTheHost(unittest.TestCase):
    """The board's only outbound keys, asserted in every state they can be in.

    These are the panels where the board claims to have *done* something rather than seen something,
    so the interesting cases are the two that would lie: an answer from a previous keystroke shown
    as this one's, and a request that never left the process reported as waiting for a host.
    """

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "requests.jsonl"
        self.channel = board_views.outbound.RequestChannel(self.path)
        self.views = board_views.build_views(None, channel=self.channel)

    def model(self, *answers, services=("kimi-agent", "model-proxy")):
        from ui.model.dashboard import ServiceFacts

        return DashboardModel(
            pool=PoolFacts(budget=1, reserved=0), lanes={},
            services=tuple(ServiceFacts(name=n, state="ok") for n in services),
            host_actions=tuple(answers))

    def asked(self):
        if not self.path.exists():
            return []
        return [json.loads(line) for line in
                self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_nothing_shows_waiting_before_the_operator_asks(self):
        lines = texts(self.views["keepawake"].rows(props(), self.model(), UIState()))
        self.assertTrue(any("press 1" in line for line in lines), lines)
        self.assertNotIn(board_views.WAITING, lines)

    def test_a_press_writes_one_request_and_the_panel_says_it_is_waiting(self):
        state = UIState()
        view = self.views["keepawake"]
        self.assertTrue(view.handle("setting_1", state))
        self.assertEqual([row["action"] for row in self.asked()], ["keepawake"])
        lines = texts(view.rows(props(), self.model(), state))
        self.assertIn(board_views.WAITING, lines)
        # The other half of honesty: the board cannot see the collector, so it says where to look
        # rather than implying the answer is merely late.
        self.assertIn(board_views.LATE, lines)

    def test_the_answer_that_matches_this_request_is_the_one_shown(self):
        from ui.model.dashboard import HostAction

        state = UIState()
        view = self.views["keepawake"]
        entry, _ = self.channel.ask("keepawake")
        state.ask("keepawake", entry.id)
        model = self.model(HostAction(action="keepawake", id=entry.id, ok=False,
                                      error="not wired to a launcher handle yet"))
        joined = " ".join(texts(view.rows(props(), model, state)))
        self.assertIn("not wired", joined)
        self.assertNotIn(board_views.WAITING, texts(view.rows(props(), model, state)))

    def test_a_refusal_is_painted_in_the_alarm_ink_not_the_body_ink(self):
        from ui.model.dashboard import HostAction

        state = UIState()
        view = self.views["keepawake"]
        entry, _ = self.channel.ask("keepawake")
        state.ask("keepawake", entry.id)
        rows = view.rows(props(), self.model(HostAction(action="keepawake", id=entry.id,
                                                        ok=False, error="refused")), state)
        verdict = [row for row in rows if "refused" in row[0]]
        self.assertEqual(len(verdict), 1, rows)
        self.assertEqual(verdict[0][1], board_views.ALARM,
                         "a refusal in body ink reads as a status line")

    def test_a_fresh_ask_earns_a_fresh_answer_rather_than_reusing_the_last_one(self):
        """The specific lie this whole matching exists to prevent.

        Last minute's verdict is still in the model -- it is retained so a closed panel's answer
        does not vanish -- so a panel that showed "the newest answer for this action" would tell the
        operator their keystroke had already been carried out.
        """
        from ui.model.dashboard import HostAction

        state = UIState()
        view = self.views["keepawake"]
        first, _ = self.channel.ask("keepawake")
        state.ask("keepawake", first.id)
        stale = self.model(HostAction(action="keepawake", id=first.id, ok=True))
        self.assertNotIn(board_views.WAITING, texts(view.rows(props(), stale, state)))
        entry, _ = self.channel.ask("keepawake")          # the operator presses 1 again
        state.ask("keepawake", entry.id)
        self.assertNotEqual(entry.id, first.id)
        self.assertIn(board_views.WAITING, texts(view.rows(props(), stale, state)),
                      "a new request was answered by the previous one")

    def test_a_request_the_channel_refused_is_said_and_nothing_is_claimed(self):
        blocked = Path(self.dir.name) / "blocked"
        blocked.mkdir()
        view = board_views.HostActionView(name="keepawake", action="keepawake",
                                          describe="hold the host awake",
                                          channel=board_views.outbound.RequestChannel(blocked))
        state = UIState()
        self.assertTrue(view.handle("setting_1", state))
        self.assertEqual(self.asked(), [], "a refused write still reached the file")
        lines = texts(view.rows(props(), self.model(), state))
        self.assertTrue(any("not sent" in line for line in lines), lines)
        self.assertNotIn(board_views.WAITING, lines,
                         "the panel is waiting on a host that was never told")

    def test_the_logs_picker_names_each_service_with_the_digit_that_asks_for_it(self):
        lines = texts(self.views["logs"].rows(props(), self.model(), UIState()))
        self.assertIn("[1] kimi-agent", lines[0])
        self.assertIn("[2] model-proxy", lines[0])

    def test_a_digit_asks_for_the_service_it_was_shown_beside(self):
        state = UIState()
        view = self.views["logs"]
        view.rows(props(), self.model(), state)         # the panel paints its picker first
        self.assertTrue(view.handle("setting_2", state))
        self.assertEqual([(row["action"], row["service"]) for row in self.asked()],
                         [("logs", "model-proxy")])

    def test_a_digit_with_no_service_behind_it_asks_for_nothing(self):
        state = UIState()
        view = self.views["logs"]
        view.rows(props(), self.model(), state)
        self.assertFalse(view.handle("setting_7", state))
        self.assertEqual(self.asked(), [])

    def test_the_lines_the_host_sent_are_the_lines_the_panel_draws(self):
        from ui.model.dashboard import HostAction

        state = UIState()
        view = self.views["logs"]
        entry, _ = self.channel.ask("logs", service="kimi-agent")
        state.ask("logs", entry.id)
        rows = texts(view.rows(props(), self.model(HostAction(action="logs", id=entry.id, ok=True,
                                                              service="kimi-agent",
                                                              lines=("started", "ready"))), state))
        self.assertIn("started", rows)
        self.assertIn("ready", rows)
        self.assertTrue(any("kimi-agent" in row for row in rows),
                        "the tail is on screen with no name saying which container it came from")

    def test_a_service_that_left_the_stack_cannot_be_asked_for(self):
        state = UIState()
        view = self.views["logs"]
        view.rows(props(), self.model(), state)
        view.rows(props(), self.model(services=("kimi-agent",)), state)
        self.assertFalse(view.handle("setting_2", state),
                         "a stale picker still names a container that is gone")

    def test_a_panel_with_no_channel_never_writes(self):
        view = board_views.build_views(None)["keepawake"]
        state = UIState()
        self.assertTrue(view.handle("setting_1", state), "the key was swallowed in silence")
        self.assertFalse(self.path.exists(), "the mock path wrote to a file nothing drains")
        self.assertIn(board_views.NO_CHANNEL,
                      texts(view.rows(props(), self.model(), state)))


if __name__ == "__main__":
    unittest.main()
