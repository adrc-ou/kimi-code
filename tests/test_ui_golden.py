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


def palette_module():
    """The module that *declares* the palette -- the only place a colour can be sabotaged.

    Reached by name rather than through the board, because after step 1 the board does not own these
    values. Step 3 moves them again into `ui.chroma.theme`, resolved once at startup, and this
    is the
    single line that has to follow, which is the argument for keeping the seam in one place.
    """
    from ui.chroma import tokens

    return tokens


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
        """Patch the colour *where a painter reads it*, not where it is declared.

        That distinction is a finding, not a preference. `ui.chroma.tokens.ACC` changes zero pixels:
        every consumer bound the value into its own namespace at import, so the declaring module is
        no longer a live source of truth for anything. `ui.widget.chart.ACC` changes 24 frames,
        because that is the global the chart actually consults while painting. The same asymmetry
        is what makes
        the third test below necessary, and what step 3 removes -- a resolved theme object looked up
        per frame is a seam that either works or fails loudly, instead of forty imports that froze.
        """
        from ui.widget import chart

        original = chart.ACC
        chart.ACC = "#123456"
        try:
            problems = golden.verify()
        finally:
            chart.ACC = original
        self.assertTrue(problems,
                        "recolouring the chart accent changed nothing the goldens can see")
        sample = problems[0]
        self.assertRegex(sample, r"r\d+ c\d+ ", f"the report gives no position: {sample}")
        self.assertIn("colour", sample, f"the report does not say what differs: {sample}")

    def test_a_data_change_is_rejected(self):
        """The other half: a changed *number* must move the picture, not just a colour.

        Two of the fixture names are reachable this way and two are not, and the difference is the
        defect the next test characterises: `LANES` and `RATE_SERIES` are consulted while painting,
        `CAP_FRAC` and `CALM_ART` were frozen into a signature at import.
        """
        import board

        original = board.LANES
        board.LANES = [("only", "1", "2", "3", "4%", 5)]
        try:
            problems = golden.verify()
        finally:
            board.LANES = original
        self.assertTrue(problems, "replacing the lane table changed nothing the goldens can see")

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

    def test_a_widget_can_be_painted_in_a_state_other_than_its_default(self):
        """M1, checked in both directions.

        This replaces a characterisation test that asserted the *opposite* -- that `CAP_FRAC` and
        `CALM_ART` were invisible to the goldens because they were bound as default arguments, which
        froze each of those painters into exactly one legal state. It was written to fail when that
        was fixed, and step 4a made it fail, which is the only reason anyone will believe it worked.

        Both directions matter now. Mutating the module fixtures must change nothing for a painter
        that was handed props -- otherwise the fixtures are still ambient state and M1 is still
        violated. Handing a painter different props must change the picture -- otherwise the props
        are decorative and the widget still has one legal state. A test that checked only the second
        half would pass on a painter that ignored its arguments entirely.
        """
        import dataclasses

        import board
        from ui.glyph.tier import NF_G

        probe = (160, 48)
        fixed = board.props_from_fixtures()
        reference = golden.picture_of(board.draw_board(*probe, NF_G, p=fixed))

        # (1) a painter handed props ignores everything ambient. The fixture *builder* reading
        # the module globals is correct -- that is where static mock data lives -- so this is
        # tested at the painter, which is what M1 is actually about.
        for attribute, value in (("CAP_FRAC", 0.5), ("CALM_ART", "cat"), ("LANES", ())):
            original = getattr(board, attribute)
            setattr(board, attribute, value)
            try:
                after = golden.picture_of(board.draw_board(*probe, NF_G, p=fixed))
            finally:
                setattr(board, attribute, original)
            self.assertEqual(reference, after,
                             f"{attribute} still reaches a painter that was given props")

        # (2)+(3) the props drive the picture, and each field drives only its own card. The alarms
        # card draws its artwork only when it has nothing to report, so the calm-path checks start
        # from an empty alarm list; with the default fixtures populated, swapping the artwork moves
        # no pixel and the assertion would have failed for a misleading reason.
        quiet = dataclasses.replace(fixed, alarms=())
        calm = golden.picture_of(board.draw_board(*probe, NF_G, p=quiet))
        for field, value in (("capacity_frac", 0.05), ("calm_art", "cat")):
            altered = golden.picture_of(board.draw_board(
                *probe, NF_G, p=dataclasses.replace(quiet, **{field: value})))
            self.assertNotEqual(calm, altered,
                                f"a painter ignored props.{field}; the props are decorative")

        # locality: props that leak between subjects are the same defect as a painter reading a
        # global -- both mean the arguments stopped being the whole input.
        cat = golden.picture_of(board.draw_board(
            *probe, NF_G, p=dataclasses.replace(quiet, calm_art="cat")))
        self.assertNotEqual(calm[26:36], cat[26:36], "the alarms card ignored its own artwork")
        self.assertEqual(calm[2:24], cat[2:24], "the alarms artwork leaked into the capacity card")


if __name__ == "__main__":
    unittest.main()
