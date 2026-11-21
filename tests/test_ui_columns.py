"""The `Column` declaration: that it carries its own intent, and that legacy tables are unmoved.

Two claims, and the second matters most right now. `cells()` grew a richer input while
fourteen call sites still pass the older shape, so the test that matters is not "does Column work"
but "do the sites that never heard of Column still paint as they did" -- a conversion
that quietly recolours or re-centres an existing table is worse than no conversion, and only
a test written against the legacy form can tell the difference.

The `align=None` sentinel is load-bearing for the same reason and is called out by name below.
It is not a stylistic choice: the first version defaulted `align` to `"c"`, which cannot be told
apart from "this column asked to be centred", so every legacy call site passing an `aligns`
side-list lost that alignment at once and all 28 golden frames moved on the first try. A default
that is indistinguishable from an explicit value is a bug with a sensible-looking spelling.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.chroma.tokens import AXIS, TXT  # noqa: E402
from ui.flow.columns import Column, cells, columns_of, even_widths  # noqa: E402
from ui.grid.canvas import Canvas  # noqa: E402


def _row(width, cols, **kw):
    cv = Canvas(width, 1)
    got = cells(cv, 0, 0, width, cols, **kw)
    return cv, got


class ColumnDeclarative(unittest.TestCase):
    def test_a_column_takes_its_ladder_positionally(self):
        col = Column("reservation", "reserve", "resv")
        self.assertEqual(col.options(), ("reservation", "reserve", "resv"))
        self.assertEqual(col.align, None, "absent must not read as an explicit centre")

    def test_a_declared_alignment_beats_a_side_list(self):
        cv, got = _row(21, [Column("lane", align="l"), Column("act", align="r")],
                       aligns=["r", "l"])
        self.assertEqual(got, ["lane", "act"])
        self.assertEqual(cv.plain().startswith("lane"), True,
                         "the column's own align lost to the side-list")

    def test_a_declared_colour_beats_a_side_list(self):
        _cv, got = _row(21, [Column("a", fg=AXIS), Column("b")], fgs=[TXT, TXT])
        self.assertEqual(got, ["a", "b"])

    def test_a_hidden_column_frees_its_slot_for_the_rest(self):
        """A column switched off must leave the same grid as one never written."""
        hidden, got = _row(21, [Column("a"), Column("b", when=False), Column("c")])
        absent, got2 = _row(21, [Column("a"), Column("c")])
        self.assertEqual(got, ["a", "c"])
        self.assertEqual(got2, ["a", "c"])
        self.assertEqual(hidden.plain(), absent.plain(),
                         "a hidden column left a gap instead of redistributing the width")
        self.assertNotEqual(even_widths(21, 3), even_widths(21, 2),
                            "the two shapes are identical, so this test proves nothing")

    def test_columns_of_normalises_all_three_input_shapes(self):
        out = columns_of(["solo", ["long", "short"], Column("declared")])
        self.assertEqual([c.options() for c in out], [("solo",), ("long", "short"),
                                                      ("declared",)])

    def test_a_double_wrapped_column_is_refused_not_drawn_blank(self):
        with self.assertRaises(TypeError):
            columns_of([[["nested"]]])


class LegacyCallSitesAreUnmoved(unittest.TestCase):
    """The regression that actually happened, pinned."""

    def test_option_lists_with_side_lists_still_win_over_the_defaults(self):
        """Every legacy table passes `aligns`; none of them asked for a centre."""
        widths = [14, 21, 40]
        for w in widths:
            legacy, a = _row(w, [["lane"], ["act"], ["q"]], aligns=["l", "r", "r"])
            explicit, b = _row(w, [Column("lane", align="l"), Column("act", align="r"),
                                   Column("q", align="r")])
            self.assertEqual(a, b)
            self.assertEqual(legacy.plain(), explicit.plain(),
                             f"a declared table and the legacy form disagree at width {w}")
            self.assertEqual(legacy.fingerprint(), explicit.fingerprint(),
                             f"colour differs between forms at width {w}")

    def test_a_legacy_row_with_no_alignment_is_still_centred(self):
        legacy, _got = _row(21, [["a"], ["b"]])
        centred, _b = _row(21, [Column("a", align="c"), Column("b", align="c")])
        self.assertEqual(legacy.plain(), centred.plain())

    def test_a_legacy_colour_list_is_still_honoured(self):
        """`plain()` is one joined string, so find the column in it rather than in a row."""
        cv, _got = _row(21, [["a"], ["b"]], fgs=[AXIS, TXT])
        at = cv.plain().find("a")
        self.assertGreater(at, -1, "nothing was drawn")
        self.assertEqual(cv.g[0][at][1], AXIS, "the legacy fgs side-list was ignored")


if __name__ == "__main__":
    unittest.main()
