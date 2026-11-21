"""The golden picture: that it reproduces, and — more importantly — that it can fail.

Step 0 of ``docs/dashboard-architecture.md`` freezes the approved mockup as 28 grids, and steps 1
through 5 are each accepted on "the golden grids are identical". That phrase is only a gate once the
grids are stored and compared, and the comparison is only a gate once it has been *seen* to reject a
change it is supposed to reject (M24). A check that has never failed is a decoration.

So the suite has two halves: the picture reproduces, and three deliberate perturbations of it do not
pass unnoticed. The third of those is the subtle one — renumbering the colour palette without moving
a pixel must be invisible, because palette order records the sequence in which cells happened to ask
for a colour, and step 3 moves derived colours from paint time to startup, which renumbers every one
of them. A golden that fails a refactor for the *wrong* reason trains everyone to regenerate the
fixtures without looking, which is how a safety device quietly stops being one.
"""

import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.audit import golden  # noqa: E402


def _canvas():
    """The board's drawing module, reached through the same seam the goldens use.

    Imported lazily because `golden` is what puts the board's directory on the path. The seam is
    here so this test keeps working when the board moves from ``dashboard/`` into ``ui/``.
    """
    golden.spec()
    import canvas

    return canvas


class StoredPicture(unittest.TestCase):
    def test_the_picture_is_on_disk(self):
        """A lost fixture is not a caught regression: an absent store must fail loudly."""
        self.assertTrue(golden.STORE.exists(), f"{golden.STORE} was never committed")
        self.assertGreater(golden.STORE.stat().st_size, 1000)

    def test_every_approved_shape_is_recorded(self):
        stored = golden.load()
        driver = golden.spec()
        self.assertEqual(len(stored["frames"]), 2 * 2 * len(driver.SHAPES),
                         "goldens are the approved shapes x two registers x two alarm states")
        self.assertEqual(stored["shapes"], [list(shape) for shape in driver.SHAPES])

    def test_both_registers_are_recorded(self):
        labels = list(golden.load()["frames"])
        self.assertTrue(any(label.startswith("nerd ") for label in labels))
        self.assertTrue(any(label.startswith("plain ") for label in labels))

    def test_the_anchor_revision_is_recorded(self):
        stored = golden.load()
        self.assertRegex(stored["approved_commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(stored["approved_commit"], golden.APPROVED_COMMIT)
        self.assertEqual(stored["protocol"], golden.PROTOCOL_VERSION)


class Reproduction(unittest.TestCase):
    def test_the_painted_board_is_the_approved_one(self):
        """The gate itself."""
        self.assertEqual(golden.verify(), [])


class Falsifiability(unittest.TestCase):
    """Each of these proves the comparison rejects something. If one passes silently, the goldens
    are decoration and the conversion has no safety net."""

    def _labels(self, problems):
        return {line.split(":", 1)[0] for line in problems}

    def test_a_colour_change_is_rejected_and_located(self):
        canvas = _canvas()
        original = canvas.ACC
        canvas.ACC = "#123456"
        try:
            problems = golden.verify()
        finally:
            canvas.ACC = original
        self.assertTrue(problems, "recolouring the accent changed nothing the goldens can see")
        self.assertLess(len(self._labels(problems)), 28,
                        "a single card's colour must not read as the whole board having moved")
        sample = problems[0]
        self.assertRegex(sample, r"r\d+ c\d+ ", f"the report gives no position: {sample}")
        self.assertIn("colour", sample, f"the report does not say what differs: {sample}")

    def test_a_single_cell_change_is_rejected(self):
        stored = golden.load()
        label = "nerd 160 × 48 the shape you described"
        frame = stored["frames"][label]
        tampered = copy.deepcopy(frame)
        row = tampered["attrs"][5]
        # Point one cell at a different palette entry: same character, different paint.
        row[30] = 0 if row[30] else 1
        self.assertNotEqual(golden.decode(tampered), golden.decode(frame),
                            "an edited cell did not reach the resolved comparison")

    def test_renumbering_the_palette_is_not_a_regression(self):
        """The tolerance that makes the comparison mean pixels rather than bytes."""
        stored = golden.load()
        for frame in stored["frames"].values():
            size = len(frame["palette"])
            remap = {old: size - 1 - old for old in range(size)}
            frame["palette"] = list(reversed(frame["palette"]))
            frame["attrs"] = [[remap[index] for index in row] for row in frame["attrs"]]
        self.assertEqual([golden.decode(frame) for frame in stored["frames"].values()],
                         [golden.decode(frame) for frame in golden.load()["frames"].values()],
                         "reordering the palette moved pixels, so the encoding is not canonical")

    def test_a_lost_row_is_reported_as_geometry(self):
        stored = golden.load()
        frame = stored["frames"]["nerd 160 × 48 the shape you described"]
        short = copy.deepcopy(frame)
        short["chars"] = short["chars"][:-1]
        short["attrs"] = short["attrs"][:-1]
        report = golden.describe(frame, short)
        self.assertIn("height", report, report)

    def test_baked_default_arguments_are_invisible_to_the_goldens(self):
        """A characterisation test: this passing is a reminder of a defect, not a goal.

        ``d_capacity`` and ``d_alarms`` take their inputs as default arguments
        (``frac=CAP_FRAC``, ``art=CALM_ART``), so those values were frozen at import time and
        patching the module name changes nothing the picture depends on. That is M1 in its
        hardest form: not untidy code but an input no caller can supply, so the widget has
        exactly one legal state and cannot be tested against another.

        Step 4 converts the painters to props-by-value. When it lands this test starts
        *failing*, and the fix is to invert it into the assertion it stands in for. Leaving it
        passing quietly is the outcome to avoid, which is why the name says so. See M1 in
        ``docs/ui-manifesto.md`` and step 4's acceptance criterion.
        """
        golden.spec()          # resolves the seam and puts the board's directory on the path
        import board

        for attribute, value in (("CAP_FRAC", 0.5), ("CALM_ART", "waves")):
            original = getattr(board, attribute)
            setattr(board, attribute, value)
            try:
                repaint = golden.capture()
            finally:
                setattr(board, attribute, original)
            stored = golden.load()["frames"]
            moved = [label for label, frame in repaint["frames"].items()
                     if golden.decode(frame) != golden.decode(stored[label])]
            self.assertEqual(
                moved, [],
                f"{attribute} is reachable after all - invert this test (step 4 landed?)")


if __name__ == "__main__":
    unittest.main()
