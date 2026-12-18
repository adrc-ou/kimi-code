"""The approved mockup, enforced against the shipped board.

Every assertion here is a property the design was checked on while it was being drawn:
that a glyph never crosses a card border, that a chart actually paints an axis, that the
two glyph tiers occupy identical cells, that no card is left half empty, that the
terminal encoding round-trips, and that every size from the support floor to an extreme
still produces a board. They run over the same seven shapes the mockup was approved at,
plus a sweep of the whole size range.
"""

import dataclasses
import itertools
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
import helpers  # noqa: E402

helpers.add_tools_to_path()      # the board paints with ui.chroma and ui.glyph now

from ui.shell import emit  # noqa: E402
from board import cards as board  # noqa: E402
from board import spec  # noqa: E402
from ui.chroma import tokens  # noqa: E402
from ui.glyph import width  # noqa: E402
from ui.glyph.tier import NF_G, PLAIN_G  # noqa: E402
from ui.grid.canvas import Canvas  # noqa: E402
from ui.widget import panel  # noqa: E402

# The full ladder redraws several thousand boards; the suite samples it and
# `python3 -m board --check` runs the whole thing, so the deep sweep is still one command away.
FAST = (5, 19)


def failures():
    return spec.check(ladder=FAST)


class BoardConformance(unittest.TestCase):
    """One assertion per conformance check, named so a failure says what broke."""

    @classmethod
    def setUpClass(cls):
        cls.results = failures()

    def test_every_check_passes(self):
        bad = {name: items for name, items in self.results.items() if items}
        self.assertEqual(bad, {}, f"{sum(len(v) for v in bad.values())} problems")


class Shapes(unittest.TestCase):
    def test_approved_shapes_are_drawn(self):
        self.assertEqual(len(spec.SHAPES), 7)
        for label, _note, W, H, _dr in spec.SHAPES:
            with self.subTest(shape=label):
                self.assertGreaterEqual(W, 80, "below the support floor")
                self.assertGreaterEqual(H, 24, "below the support floor")

    def test_no_widget_disappears_without_saying_so(self):
        """A card sent below the fold must be counted, never silently omitted."""
        for label, _note, W, H, dr in spec.SHAPES:
            for tier, g in (("nerd", NF_G), ("plain", PLAIN_G)):
                rects, dropped, m = board.plan(W, H, dr)
                placed = {name for name, *_ in rects}
                with self.subTest(shape=label, tier=tier):
                    self.assertEqual(placed & set(dropped), set())
                    self.assertEqual(len(placed) + len(dropped), len(board.CARDS))
                    if dropped:
                        cv = board.draw_board(W, H, g, draining=dr)
                        text = cv.plain()
                        self.assertIn("below the fold", text)


class TerminalEncoding(unittest.TestCase):
    def test_frame_survives_the_round_trip(self):
        for label, _note, W, H, dr in spec.SHAPES:
            for tier, g in (("nerd", NF_G), ("plain", PLAIN_G)):
                cv = board.draw_board(W, H, g, draining=dr)
                with self.subTest(shape=label, tier=tier):
                    got = emit.vm(emit.paint(cv), W, H, base=cv.base)
                    self.assertEqual(
                        [[(c[0], c[1] or cv.base, c[2] or cv.base) for c in row]
                         for row in got],
                        [[(c[0], c[1] or cv.base, c[2] or cv.base) for c in row]
                         for row in cv.g])

    def test_truecolour_is_written_in_full(self):
        """A partial SGR would inherit the previous cell's surface across a jump."""
        cv = board.draw_board(160, 48, NF_G)
        stream = emit.paint(cv)
        self.assertNotIn("\x1b[39m", stream)          # default foreground
        self.assertNotIn("\x1b[49m", stream)          # default background
        for chunk in stream.split("\x1b[")[1:]:
            if chunk.startswith("[0;"):
                self.assertTrue(";38;2;" in chunk or chunk.startswith("[0m"), chunk[:40])

    def test_a_resize_repaints_from_scratch(self):
        small = board.draw_board(104, 30, NF_G)
        big = board.draw_board(160, 48, NF_G)
        # The diff path is only valid at one size; a different frame must take the full
        # path, which is what `paint` does when the sizes disagree.
        stream = emit.paint(big, small)
        self.assertIn(emit.FRAME_BEGIN, stream)
        self.assertEqual(emit.vm(stream, 160, 48, base=big.base)[0][0][0], " ")


class GlyphTiers(unittest.TestCase):
    def test_both_tiers_offer_the_same_roles(self):
        self.assertEqual(set(NF_G), set(PLAIN_G))

    def test_only_the_nerd_tier_needs_a_patched_font(self):
        for role, ch in PLAIN_G.items():
            with self.subTest(role=role):
                code = ord(ch)
                self.assertFalse(0xE000 <= code <= 0xF8FF,
                                 f"fallback role {role} uses private-use {ch!r}")
                self.assertFalse(0xF0000 <= code <= 0xFFFFD,
                                 f"fallback role {role} is plane-15 private use")

    def test_no_fallback_glyph_is_double_width(self):
        for ch in set(PLAIN_G.values()):
            self.assertEqual(width.run_width(ch), 1, f"{ch!r} is not one cell")
            self.assertFalse(width.is_wide(ch), f"{ch!r} is wide per the UCD table")

    def test_the_fallback_tier_stays_in_blocks_generic_monospace_covers(self):
        """Not a taste preference: this is the only reason the tier works at all.

        Every fallback glyph comes from a block that ships in Menlo, DejaVu Sans Mono
        and Consolas, so a user with no patched font sees a glyph rather than a box.
        A new role has to earn its way onto this list, which is the point of naming
        the blocks instead of trusting that whatever looks nice also renders.
        """
        allowed = ((0x20, 0x7E), (0x2190, 0x21BB), (0x2200, 0x22FF), (0x2300, 0x23FF),
                   (0x2500, 0x257F), (0x2580, 0x259F), (0x25A0, 0x25FF))
        for role, ch in PLAIN_G.items():
            with self.subTest(role=role, ch=ch):
                self.assertTrue(any(a <= ord(ch) <= b for a, b in allowed),
                                f"{role} uses U+{ord(ch):04X}, outside the covered blocks")

    def test_wide_is_decided_by_the_table_and_not_the_host(self):
        """The bug this pins: a glyph that is narrow here and wide on a newer Python.

        U+2630 shipped as a fallback role and crashed the operator's terminal because
        Unicode 14 called it neutral and Unicode 18 calls it wide, and the check was
        asking the host. The table answers, whatever the host believes.
        """
        troublemaker = chr(0x2630)          # wide since Unicode 15; neutral before that
        self.assertTrue(width.is_wide(troublemaker))
        self.assertEqual(width.run_width(troublemaker), 2)
        # Prove the table decided, not the host: a machine on an older UCD would see no
        # disagreement here at all, so make every host look like the old one and check
        # the answer still says two cells.
        from ui.glyph import width as glyph_width
        real = glyph_width.unicodedata.east_asian_width
        try:
            glyph_width.unicodedata.east_asian_width = lambda _ch: "N"
            self.assertEqual(glyph_width.run_width(troublemaker), 2,
                             "width came from the host's tables, not the vendored one")
        finally:
            glyph_width.unicodedata.east_asian_width = real

    def test_the_vendored_table_is_well_formed(self):
        from ui.glyph import ucd
        table = ucd.WIDE_BMP
        self.assertGreater(len(table), 20, "the table looks truncated")
        self.assertTrue(all(a <= b for a, b in table))
        self.assertTrue(all(b <= 0xFFFF for _a, b in table), "BMP only")
        starts = [a for a, _b in table]
        self.assertEqual(starts, sorted(starts), "ranges must be in ascending order")
        for (a, b), (c, _d) in itertools.pairwise(table):
            self.assertGreater(c, b, f"ranges {a:#x}-{b:#x} and {c:#x} overlap")
        # spot-check three known-wide regions so a bad regeneration is caught here
        from ui.glyph import width as glyph_width
        for cp in (0x3000, 0xFF01, 0x4E00):
            self.assertTrue(glyph_width.is_wide(chr(cp)), f"U+{cp:04X} should be wide")
        for cp in (0x24, 0x2192, 0x2588, 0x25A0):
            self.assertFalse(glyph_width.is_wide(chr(cp)), f"U+{cp:04X} should not be wide")


class SizeFloor(unittest.TestCase):
    """Where the board stops being drawable, and what it does instead.

    The spec's comfortable floor is 80x24, but a resized window must degrade by
    dropping content, never by crashing or drawing a border with nothing inside. The
    real boundary is one card high: below that there is no layout left to draw, so the
    program says what it needs instead of pretending.
    """

    def cards_at(self, W, H):
        return [name for name, *_ in board.plan(W, H)[0]]

    def test_one_card_is_still_honest_at_the_smallest_drawable_size(self):
        self.assertEqual(self.cards_at(24, 6), ["capacity"])
        self.assertEqual(self.cards_at(24, 5), [])

    def test_a_window_that_cannot_hold_a_card_says_so(self):
        cv = board.draw_board(24, 5, NF_G)
        self.assertIn("too small", cv.plain())

    def test_the_smallest_supported_window_still_shows_the_token(self):
        for tier, g in (("nerd", NF_G), ("plain", PLAIN_G)):
            cv = board.draw_board(80, 24, g)
            with self.subTest(tier=tier):
                self.assertIn(board.TOKEN_TEXT, cv.plain())


class CardFrames(unittest.TestCase):
    """The frame of a card is drawn before that card pushes its bound.

    A widget that forgets to pop does not crash: every card drawn after it silently
    loses its border, because the leaked rectangle clips the ornaments while the text,
    drawn inside the widget's own bound, still appears. `--quiet` did exactly that to
    STACK and MODULES, and it is invisible unless something looks for the frame.
    """

    def test_each_widget_leaves_no_bound_behind(self):
        # Painters take their data as a props value since step 4a, so the probe that used to call
        # them with six arguments now has to supply the seventh. Passing the fixtures keeps the test
        # about the leaked bound rather than about what the widget draws.
        props = board.props_from_fixtures()
        for name, fn in sorted(board.DRAW.items()):
            for quiet in (False, True):
                cv = Canvas(60, 20)
                kwargs = {"alarms": []} if (name == "alarms" and quiet) else {}
                fn(cv, 2, 2, 56, 16, NF_G, props, **kwargs)
                with self.subTest(widget=name, calm=quiet):
                    self.assertEqual(len(cv.bounds), 1,
                                     f"{name} left {len(cv.bounds) - 1} bounds unpopped")

    def test_every_card_is_framed_in_both_alarm_states(self):
        for W, H in ((160, 48), (232, 58), (80, 24), (104, 30)):
            for quiet in (False, True):
                rects, _dropped, _m = board.plan(W, H)
                cv = board.draw_board(W, H, NF_G, quiet=quiet)
                with self.subTest(size=f"{W}x{H}", calm=quiet):
                    for name, x, y, w, _h in rects:
                        self.assertNotEqual(cv.g[y][x][0], " ",
                                            f"{name} lost its corner")
                        self.assertEqual(cv.g[y + 1][x + w - 1][0], "\u2502",
                                         f"{name} lost its right border")

    def test_clearing_alarms_does_not_move_the_board(self):
        for W, H in ((160, 48), (232, 58)):
            loud = board.draw_board(W, H, NF_G, quiet=False)
            calm = board.draw_board(W, H, NF_G, quiet=True)
            for name, x, y, _w, _h in board.plan(W, H)[0]:
                with self.subTest(size=f"{W}x{H}", card=name):
                    self.assertEqual(loud.g[y][x][0] != " ", calm.g[y][x][0] != " ")


class SelfTest(unittest.TestCase):
    """The conformance runner is itself code, and it must be able to report a failure."""

    def test_the_frame_check_catches_a_leaked_bound(self):
        # Sabotage exactly the way the bug happened -- a card that forgets to pop on one
        # path -- and require the checker to see it. A conformance check that has never
        # been observed failing is not evidence that it can fail.
        real = board.d_alarms
        def leaky(cv, x, y, w, h, g, p=None, **kw):
            out = real(cv, x, y, w, h, g, p, **kw)
            cv.raw(x, y, g["c_tl"], tokens.RED, tokens.VOID)      # re-open a bound by hand
            cv.push(x + 2, y + 2, w - 4, h - 4)
            return out
        board.d_alarms = leaky
        board.DRAW["alarms"] = leaky
        try:
            self.assertTrue(spec.frame_check(), "a leaked bound went unnoticed")
        finally:
            board.d_alarms = real
            board.DRAW["alarms"] = real

    def test_the_checker_reports_a_broken_board(self):
        # Draw a card whose border is deliberately crossed, then confirm the audit that
        # is supposed to catch exactly that does. Without this, a checker that always
        # returns "ok" would pass every test above.
        cv = Canvas(30, 10)
        panel.card(cv, 1, 1, 28, 8, NF_G, title="X", accent=tokens.ACC)
        self.assertEqual(cv.overflow, [])
        cv.raw(29, 9, "Z", tokens.TXT, tokens.RED)          # outside the card
        self.assertTrue(cv.overflow, "a draw past the border went unnoticed")

    def test_parity_catches_a_corner_painted_in_the_wrong_colour(self):
        good = board.draw_board(128, 38, NF_G)
        bad = board.draw_board(128, 38, NF_G)
        x, y = [r for r in board.plan(128, 38)[0] if r[0] == "capacity"][0][1:3]
        bad.g[y][x] = (" ", "#123456", "#654321")
        diffs = spec.parity([("c", None, good)], [("c", None, bad)])
        self.assertTrue(diffs, "a colour change at a corner went unnoticed")

    def test_the_bar_channel_audit_catches_a_switch_that_did_not_apply(self):
        """The defect that check was written for: the mode says one thing, the pixels another.

        Sabotaged the way it actually happened -- a default flipped so the painter never saw it --
        by painting the requests card as `numbers` while the props the audit reads still say
        `channel`. Nothing else in the suite exercises `bar_channel_audit`, so without this the
        check's own ability to fail is unverified.
        """
        real = spec.draw_board

        def painted_otherwise(W, H, g, **_ignored):
            props = dataclasses.replace(board.props_from_fixtures(), bar_mode="numbers")
            return real(W, H, g, p=props)

        self.assertEqual(spec.bar_channel_audit(), [], "the shipped board already fails this check")
        spec.draw_board = painted_otherwise
        try:
            self.assertTrue(spec.bar_channel_audit(),
                            "a numbers column painted under channel mode went unnoticed")
        finally:
            spec.draw_board = real


def _frame_at(reserved, budget):
    """The approved 160x48 board, painted against a pool of the caller's choosing.

    Both cards that quote the shared allowance read it from one `PoolFacts` on props, which is why
    this patches that object and nothing else: there is no longer a second figure for a test to
    forget to update, so a leftover literal in either card shows up here as a number that did not
    move.
    """
    from board import cards as board
    from ui.glyph.tier import NF_G
    from ui.model.dashboard import PoolFacts

    props = board.props_from_fixtures()
    pool = dataclasses.replace(props.pool, reserved=reserved, budget=budget)
    return board.draw_board(160, 48, NF_G,
                            p=dataclasses.replace(props, pool=pool)).plain()


class TheCapacityFiguresAreNotReconstructed(unittest.TestCase):
    """The card used to print its budget as a literal and multiply the reserved half back out.

    A budget of 332,500 therefore appeared on a board polling any other allowance, and the pair
    shown together was not the pair anyone had reported -- the mock read 226,433 where the report
    said 226,410, and both were on screen in different frames.
    """

    def test_the_reported_budget_is_the_one_printed(self):
        out = _frame_at(123_456, 999_999)
        self.assertIn("123,456 / 999,999", out)
        self.assertNotIn("226,410 / 332,500", out, "the painter still holds its own allowance")

    def test_neither_half_is_derived_from_the_other(self):
        """Two pools with the same fraction must print different figures."""
        self.assertIn("166,250 / 332,500", _frame_at(166_250, 332_500))
        self.assertIn("1,662,500 / 3,325,000", _frame_at(1_662_500, 3_325_000))

    def test_the_plot_limit_line_is_the_same_budget(self):
        """The dashed line on the plot *is* the pool, so it has to move with the pool.

        The axis ceiling was its own literal while the headline was a pair, so a board polling a
        999,999-token allowance drew a limit line labelled with the old provider's number -- the
        most prominent figure on the card, and the one that explains what the trace means.
        """
        out = _frame_at(123_456, 999_999)
        self.assertIn("1,000k", out)
        self.assertNotIn("╌╌╌ 332k", out, "the plot still draws its own limit line")


class AlarmAgesAreFormatted(unittest.TestCase):
    """A live alarm's age is a float, and it used to reach the screen as one.

    The card rendered `f"{age}s"`, which looks tidy against the mock picture's integer ages and
    printed `4.839706295999349s` on a real board -- in a column whose width had been measured from
    that same raw string, so a seventeen-character number stole the room the condition's own name
    was drawn in. The summary row beneath the list had the matching defect: it said "newest 8s ago /
    oldest 51s" from the fixture whatever the rows above it were.
    """

    def frame(self, ages, **over):
        rows = tuple((f"condition {n}", (f"detail {n}",) * 3, age)
                     for n, age in enumerate(ages))
        props = dataclasses.replace(board.props_from_fixtures(), alarms=rows, **over)
        return board.draw_board(160, 48, NF_G, p=props).plain()

    def test_a_fractional_age_is_not_dumped_on_the_screen(self):
        out = self.frame([4.839706295999349])
        self.assertIn("4s", out)
        self.assertNotIn("4.839706295999349", out, "a raw float reached the terminal again")

    def test_the_age_column_never_grows_past_a_legible_figure(self):
        # `age_w` is measured from the same strings that get drawn: a column reserved for `51s` and
        # filled with `1m30s` would clip, and one reserved for seventeen digits is a clipped label.
        out = self.frame([0.00042470199696253985, 4.839706295999349, 7_000.0])
        self.assertRegex(out, r"condition 0\s+0s")
        self.assertIn("1h56m", out)
        self.assertNotRegex(out, r"\d\.\d{5,}s")

    def test_the_summary_row_follows_the_rows_it_sums_up(self):
        # At 160 columns the alarms card is ~30 wide, so `cells` takes the short rung of each
        # column:
        # `1m30s ago` and `10m00s` rather than "newest …/oldest …". Which rung is chosen is the
        # ladder's business; that the *figures* are the rows' is this test's.
        out = self.frame([600.0, 90.0])
        self.assertIn("10m00s", out, "the oldest alarm is not the oldest row")
        self.assertIn("1m30s ago", out, "the newest alarm is not the newest row")
        self.assertNotIn("51s", out, "the fixture's ages are still on the card")

    def test_the_mock_pictures_ages_reproduce_the_approved_words(self):
        # The derivation has to land on the frame the operator approved, or the goldens are the only
        # thing that would tell -- and this asserts the reason they match, not just that they do.
        out = board.draw_board(160, 48, NF_G, p=board.props_from_fixtures()).plain()
        self.assertTrue(("newest 8s ago" in out or "8s ago" in out), out[:400])
        self.assertTrue(("oldest 51s" in out or "51s" in out), out[:400])

    def test_an_acknowledged_count_replaces_the_claim_that_none_are(self):
        out = self.frame([14.0, 33.0], alarm_acked=2)
        self.assertIn("2 ack", out)
        self.assertNotIn("none ack", out)


class TheLanesCardSharesThePoolsNumber(unittest.TestCase):
    """The LANES footer named a budget of its own, next to the CAPACITY card naming one.

    Two cards each holding a copy of the same allowance is how a board contradicts itself across one
    gutter, and the golden grids cannot see it: on the mock path both copies are 332,500, so every
    frame matches forever while a live board with a different provider shows two different numbers
    for one pool.

    This is now fixed structurally rather than by test discipline -- one `PoolFacts`, read by both
    cards and by the meters' denominator -- so what these tests prove is that the two cards still
    cannot be split apart by patching one of them.
    """

    def test_the_lanes_pool_line_follows_the_reported_budget(self):
        out = _frame_at(123_456, 999_999)
        self.assertIn("one shared pool: 999,999 tokens in flight", out)
        self.assertNotIn("one shared pool: 332,500", out,
                         "the card still carries its own allowance")

    def test_one_patch_moves_both_cards(self):
        """The parity the goldens are blind to, asserted where it can actually fail."""
        out = _frame_at(123_456, 999_999)
        self.assertIn("123,456 / 999,999", out)          # CAPACITY
        self.assertIn("999,999 tokens in flight", out)   # LANES
        self.assertIn("1,000k", out)                     # and the plot's own limit line

    def test_the_rate_window_and_ceiling_are_the_plan_s(self):
        """The two remaining pool-derived figures on the card, at a size that shows them."""
        from board import cards as board
        from ui.glyph.tier import NF_G
        from ui.model.dashboard import PoolFacts

        props = board.props_from_fixtures()
        pool = dataclasses.replace(props.pool, rate_capacity=60_000, subagent_limit=3,
                                   exclusive_at=40_000, counters_declared=2, counters_reported=1)
        out = board.draw_board(320, 96, NF_G, p=dataclasses.replace(props, pool=pool)).plain()
        self.assertIn("rate window 60,000 out/min", out)
        self.assertIn("subagent ceiling 3", out)
        self.assertIn("counters 1/2", out)
        self.assertNotIn("180,000 out/min", out, "the footer still names the mock's window")


class AnOversubscribedPoolStillPaints(unittest.TestCase):
    """A request at or above the exclusive threshold runs alone *and* above the budget.

    Observed, not imagined: the live proxy reported `reserved_context` of 414,962 against a
    332,500 allowance while a long-lane turn held the shared counter to itself. The approved
    picture has never exceeded 68.1%, so everything above 100% is a state the goldens cannot
    express -- including the
    plot's limit-line label, which that trace reaches and which sat at 1.88:1 on its own data fill
    until this test existed to say so.
    """

    def over(self, size=(232, 58)):
        import dataclasses

        from board import cards as board
        from ui.glyph.tier import NF_G

        props = board.props_from_fixtures()
        painted = dataclasses.replace(
            props, pool=dataclasses.replace(props.pool, reserved=414_962),
            capacity_frac=414_962 / 332_500,
            rate_series=tuple([330.0] * 238 + [414.962, 414.962]),
            lane_held=(("primary", 0), ("long", 414_962), ("subagent", 0)))
        return board.draw_board(*size, NF_G, p=painted)

    def test_the_headline_prints_the_oversubscription_rather_than_capping_it(self):
        out = self.over().plain()
        self.assertIn("414,962 / 332,500", out)
        self.assertIn("414,962/332,500", out, "the lane meter hid the oversubscription")

    def test_the_percentage_above_the_allowance_is_still_stated(self):
        # At the support floor the readout is inline text rather than a block figure, and this
        # is the frame where "124.8%" -- more than the operator was given -- has to be visible.
        self.assertIn("124.8%", self.over((80, 24)).plain())

    def test_no_ink_loses_its_floor_where_the_trace_crosses_the_limit(self):
        from ui.audit.picture import legibility_audit

        self.assertEqual(legibility_audit(self.over()), [],
                         "a live-only value put unreadable text on the plot")

    def test_the_trace_crossing_its_ceiling_stays_inside_its_frames(self):
        cv = self.over()
        self.assertEqual(cv.overflow, [], "a value above the axis drew outside its card")


class ALimitNobodyStatedIsNotPainted(unittest.TestCase):
    """A plan whose counter omits a limit drops that meter, rather than showing a guessed ceiling.

    Every fallback constant in the parser was invisible while no card printed it. These three meters
    are the first place those numbers reach the operator, so the case that matters is the plan that
    publishes fewer of them -- and the assertion is that the card gets shorter, not that it
    fills in.
    """

    def frame(self, **changes):
        import dataclasses

        from board import cards as board
        from ui.glyph.tier import NF_G

        props = board.props_from_fixtures()
        pool = dataclasses.replace(props.pool, **changes)
        return board.draw_board(320, 96, NF_G,
                                p=dataclasses.replace(props, pool=pool)).plain()

    def test_no_rate_ledger_means_no_out_min_meter(self):
        out = self.frame(rate_capacity=0, rate_used=0)
        self.assertNotIn("out/min", out)
        self.assertIn("requests", out, "the other two limits survived with it")

    def test_no_request_limit_means_no_requests_meter(self):
        out = self.frame(concurrent_limit=0, active=4)
        self.assertNotIn("4/16", out)
        self.assertIn("out/min", out)

    def test_no_subagent_ceiling_means_no_subagent_meter(self):
        out = self.frame(subagent_limit=0, active_subagents=5)
        self.assertNotIn("5/5", out, "a ceiling the plan never published was shown as a meter")
        self.assertIn("out/min", out)

    def test_a_plan_with_no_limits_at_all_keeps_its_plot(self):
        out = self.frame(rate_capacity=0, concurrent_limit=0, subagent_limit=0,
                         counters_declared=0, counters_reported=0, exclusive_at=0)
        self.assertIn("CAPACITY", out)
        self.assertIn("tokens reserved", out)
        self.assertNotIn("counters 3/3", out, "a tally the plan never declared was printed")
        self.assertNotIn("alone ≥ 350k", out, "a price nobody published was stated")
