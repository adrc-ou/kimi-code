"""Settings: that a preference round-trips, and that a typo is refused rather than honoured.

The claim worth testing is not "a file is written" but the two failure directions a settings layer
has:

*A saved value comes back.* Trivial-sounding, and the place where a silent default hides: if a
writer
drops a key and the reader defaults it, every assertion of the form "it is a valid value" still
passes. The tests therefore assert the specific value that was set, and one of them deliberately
sets
something *different from the default* so a broken round-trip cannot pass by both sides agreeing on
the default.

*An unknown key raises.* This file is not hand-edited, so an unrecognised name means stale or
corrupt
rather than aspirational. Silently ignoring it produces the worst interactive failure there is: an
operator who believes they enabled something. The harness's own config merge is default-deny for the
same reason, and this mirrors it.

Also pinned is the split itself. A glyph tier stored per-workspace would have to be re-selected
every
time the same operator opened a new project in the same terminal, which is the mistake the two-file
design exists to avoid.
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.app import settings as S  # noqa: E402

CARDS = ("capacity", "throughput", "requests", "lanes", "alarms", "stack", "module")


class Scratch(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _terminal_path(self):
        return self.root / ".local" / S.TERMINAL_FILE


class TerminalScope(Scratch):
    def test_absent_file_is_defaults_not_an_error(self):
        # First launch is the common case; raising here would make the board unstartable.
        loaded = S.load_terminal(self.root)
        self.assertEqual(loaded.glyph_tier, "plain",
                         "most operators have no Nerd Font, so plain must be the default")
        self.assertFalse(loaded.nerd_font)

    def test_a_non_default_value_round_trips(self):
        """Deliberately not the default: a writer that drops the key and a reader that defaults it
        would agree with each other and this would pass having lost the setting."""
        S.save_terminal(self.root, {"glyph_tier": "nerd", "colour_tier": "16",
                                    "notifications": {"enabled": False, "kinds": ["alarm"]}})
        loaded = S.load_terminal(self.root)
        self.assertEqual(loaded.glyph_tier, "nerd")
        self.assertEqual(loaded.colour_tier, "16")
        self.assertFalse(loaded.notifications_enabled)

    def test_an_unknown_setting_is_refused(self):
        S.save_terminal(self.root, {"glyph_tier": "nerd", "notifcations": {}})
        with self.assertRaises(S.SettingsError) as caught:
            S.load_terminal(self.root)
        self.assertIn("notifcations", str(caught.exception),
                      "the error should name the key so the operator can fix the file")

    def test_an_out_of_range_tier_is_refused(self):
        S.save_terminal(self.root, {"glyph_tier": "comic-sans"})
        with self.assertRaises(S.SettingsError):
            S.load_terminal(self.root)

    def test_a_corrupt_file_raises_with_the_remedy(self):
        path = self._terminal_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(S.SettingsError) as caught:
            S.load_terminal(self.root)
        self.assertIn("fix or delete", str(caught.exception))

    def test_no_secret_ever_lands_in_the_settings_file(self):
        """The bearer token is displayed on the board by design; storing it would be a new copy on
        disk with no function, in a file read on every launch and attached to bug reports.
        """
        S.save_terminal(self.root, {"glyph_tier": "nerd"})
        body = self._terminal_path().read_text(encoding="utf-8")
        for fragment in ("token", "key", "secret", "Bearer"):
            self.assertNotIn(fragment, body)


class FileHygiene(Scratch):
    def test_the_file_is_private(self):
        S.save_terminal(self.root, {"glyph_tier": "nerd"})
        mode = self._terminal_path().stat().st_mode & 0o777
        self.assertEqual(mode, 0o600, f"settings are world-readable at {oct(mode)}")

    def test_a_failed_write_leaves_the_old_file_intact_and_no_litter(self):
        """A settings file truncated by a crash is worse than an absent one.

        The original version of this test patched `tempfile.NamedTemporaryFile` and asserted a
        `TypeError`, which proved nothing: the mock replaced the very machinery under test, and the
        exception it expected came from the mock rather than from the code. This forces a genuine
        failure -- a value JSON cannot serialise -- inside the real write path, and then asks the
        two
        questions that matter: is the previous file still readable, and did a temp file get left
        in a
        directory the operator browses.
        """
        path = self._terminal_path()
        S.save_terminal(self.root, {"glyph_tier": "plain"})
        original = path.read_text(encoding="utf-8")
        target = path.parent
        before = set(target.iterdir())

        with self.assertRaises(TypeError):
            # frozenset is not JSON-serialisable, so this fails part-way through the real write.
            S.save_terminal(self.root, {"glyph_tier": "nerd",
                                        "notifications": {"kinds": frozenset()}})

        self.assertEqual(path.read_text(encoding="utf-8"), original,
                         "a failed write damaged the existing settings")
        left = sorted(item.name for item in set(target.iterdir()) - before)
        self.assertEqual([n for n in left if n.endswith(".tmp")], [],
                         f"temporary litter left behind: {left}")

    def test_the_written_file_is_valid_json_after_a_good_save(self):
        S.save_terminal(self.root, {"glyph_tier": "nerd",
                                    "notifications": {"enabled": True, "kinds": ["alarm"]}})
        doc = json.loads(self._terminal_path().read_text(encoding="utf-8"))
        self.assertEqual(doc["glyph_tier"], "nerd")


class WorkspaceScope(Scratch):
    def test_a_card_can_be_turned_off_and_stays_off(self):
        S.save_workspace(self.runtime, {"cards": {name: name != "module" for name in CARDS},
                                        "notification_kinds": {}})
        loaded = S.load_workspace(self.runtime, known_cards=CARDS)
        self.assertTrue(loaded.shows("capacity"))
        self.assertFalse(loaded.shows("module"))

    def test_a_card_not_offered_by_this_launch_is_refused(self):
        """A hidden state for a module that was deselected is not a preference, it is a ghost."""
        S.save_workspace(self.runtime, {"cards": {"nonexistent": False}, "notification_kinds": {}})
        with self.assertRaises(S.SettingsError) as caught:
            S.load_workspace(self.runtime, known_cards=CARDS)
        self.assertIn("nonexistent", str(caught.exception))

    def test_new_kinds_default_sensibly_when_older_files_lack_them(self):
        S.save_workspace(self.runtime, {"cards": {n: True for n in CARDS},
                                        "notification_kinds": {"alarm": False}})
        loaded = S.load_workspace(self.runtime, known_cards=CARDS)
        self.assertNotIn("alarm", loaded.notification_kinds)
        self.assertIn("policy_drift", loaded.notification_kinds,
                      "a kind added later must keep its default rather than vanish")


class TheSplitIsReal(unittest.TestCase):
    def test_the_two_files_are_different_files_in_different_places(self):
        """If both landed in the instance directory, a glyph tier would be re-asked per
        workspace."""
        self.assertNotEqual(S.TERMINAL_FILE, S.WORKSPACE_FILE)
        root = Path(tempfile.mkdtemp())
        try:
            runtime = root / "runtime"
            runtime.mkdir()
            S.save_terminal(root, {"glyph_tier": "nerd"})
            S.save_workspace(runtime, {"cards": {n: True for n in CARDS},
                                       "notification_kinds": {}})
            self.assertTrue((root / ".local" / S.TERMINAL_FILE).is_file())
            self.assertTrue((runtime / S.WORKSPACE_FILE).is_file())
            # The terminal file is outside the instance directory, so sweeping the instance away
            # cannot erase it. That is the whole reason for the split.
            shutil.rmtree(runtime)
            self.assertEqual(S.load_terminal(root).glyph_tier, "nerd",
                             "deleting the instance directory erased a terminal preference")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_the_workspace_file_is_persistently_exempt_from_the_sweep(self):
        """The sweep names what to DELETE, so persistence is by omission and easy to lose.

        Asserted in both directions on purpose. Only checking "not in the list" would keep passing
        if
        someone added the name there by analogy with a neighbour, which is the exact mistake the
        comment in tools/runtime.sh warns against; only checking "documented" would pass while the
        file sat in the delete list too.
        """
        text = (ROOT / "tools" / "runtime.sh").read_text(encoding="utf-8")
        self.assertIn(S.WORKSPACE_FILE, text,
                      f"{S.WORKSPACE_FILE} is neither documented nor exempt: a relaunch could "
                      f"delete the operator's card preferences")
        block = text[text.index("HARNESS_SESSION_RESIDUE=("):]
        block = block[:block.index("\n)")]
        self.assertNotIn("dashboard-workspace.json", block,
                         "the dashboard's preferences were added to the delete list, so they "
                         "would not survive a launch")

if __name__ == "__main__":
    unittest.main()
