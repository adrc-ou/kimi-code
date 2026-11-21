"""The event loop: that it paints because something happened, and never because time passed.

M5's acceptance criterion is a render counter, and this file is that counter's evidence. The board
previously re-emitted its whole frame every twenty seconds whether or not anything had changed, on
the theory that a console switch or a reattached multiplexer pane can hand the program a blank
screen
with no signal at all. The hazard was genuine; the response was not, because the three ways it
happens
are all observable -- `SIGCONT`, `SIGWINCH`, and the operator pressing refresh -- and htop, which
has
the same problem and decades more field experience, redraws on demand rather than on a clock.

`wait` is injected. That is not contortion for testability: the claim under test is "no message, no
paint", and the only way to observe it is a source of events you can starve on purpose.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.model import messages as msg  # noqa: E402
from ui.shell import loop  # noqa: E402


class FakeWait:
    """A queue pretending to be a terminal. `None` means idle, which must not end the loop."""

    def __init__(self, items=()):
        self.items = list(items)
        self.ended = False

    def __call__(self, *, non_blocking: bool = False):
        if not self.items:
            return None
        item = self.items.pop(0)
        if item is StopIteration:
            raise loop.Quit
        return item


class NothingHappens(unittest.TestCase):
    def test_an_idle_loop_never_paints(self):
        """The criterion step 6 states as 'a quiet session paints zero times'."""
        wait = FakeWait()
        painted = []
        L = loop.Loop(wait=wait, on_message=lambda m: None, paint=painted.append)
        for _ in range(200):
            self.assertTrue(L.step())
        self.assertEqual(painted, [], "the loop painted without being told anything")
        self.assertEqual(L.counts.total, 0)

    def test_a_message_that_changes_nothing_visible_skips_the_paint(self):
        painted = []
        wait = FakeWait([msg.StatsUpdated()])

        # a handler that reports "none" overrides the message's own default reach
        L = loop.Loop(wait=wait, on_message=lambda m: "none", paint=painted.append)
        L.step()
        self.assertEqual(painted, [])
        self.assertEqual(L.counts.skipped, 1)


class ManyMessagesOneFrame(unittest.TestCase):
    def test_a_burst_of_updates_costs_one_repaint(self):
        """One poll moves the pool, three lanes and a rate ledger. That is one frame, not six."""
        painted = []
        wait = FakeWait([msg.StatsUpdated(), msg.StatsUpdated(), msg.StatsUpdated(),
                         msg.ServiceChanged("proxy", "ok", "ok")])
        L = loop.Loop(wait=wait, on_message=lambda m: None, paint=painted.append)
        L.step()
        self.assertEqual(painted, ["paint"],
                         f"a four-message burst caused {len(painted)} frames")

    def test_layout_wins_when_merged_with_paint(self):
        painted = []
        wait = FakeWait([msg.StatsUpdated(), msg.Resized(120, 40)])
        L = loop.Loop(wait=wait, on_message=lambda m: None, paint=painted.append)
        L.step()
        self.assertEqual(painted, ["layout"],
                         "a resize folded under a paint would reuse stale card rectangles")

    def test_coalescing_can_be_turned_off_and_each_message_then_paints(self):
        painted = []
        wait = FakeWait([msg.StatsUpdated(), msg.StatsUpdated()])
        L = loop.Loop(wait=wait, on_message=lambda m: None, paint=painted.append, coalesce=False)
        L.step()
        self.assertEqual(painted, ["paint"])


class ReachIsConsistent(unittest.TestCase):
    def test_every_message_type_is_classified_and_agrees_with_itself(self):
        self.assertEqual(loop.check_reach_table(), [],
                         "the loop's table and the messages' own declarations disagree")

    def test_a_message_that_changes_shape_is_not_typed_as_a_repaint(self):
        """The one mistake that silently reuses a stale retained surface."""
        for kind in loop.LAYOUT_MESSAGES:
            self.assertEqual(kind().affects, "layout",
                             f"{kind.__name__} would reuse a stale retained surface")
        for kind in loop.PAINT_MESSAGES:
            self.assertEqual(kind().affects, "paint", f"{kind.__name__} forces a needless relayout")


class Stopping(unittest.TestCase):
    def test_quit_ends_the_loop_without_painting(self):
        painted = []
        wait = FakeWait([StopIteration])
        L = loop.Loop(wait=wait, on_message=lambda m: None, paint=painted.append)
        counts = L.run()
        self.assertFalse(L.running)
        self.assertEqual(painted, [])
        self.assertEqual(counts.total, 0)

    def test_stop_is_honoured_at_the_next_step(self):
        L = loop.Loop(wait=FakeWait(), on_message=lambda m: None, paint=lambda k: None)
        L.stop()
        self.assertFalse(L.step())


class Falsifiability(unittest.TestCase):
    def test_a_loop_that_painted_on_idle_would_be_caught(self):
        """Otherwise `test_an_idle_loop_never_paints` passes simply because nothing was recorded."""
        calls = []

        def broken_paint(kind):
            calls.append(kind)

        L = loop.Loop(wait=FakeWait(), on_message=lambda m: None, paint=broken_paint)
        L.submit(msg.StatsUpdated())            # the smallest real reason to repaint
        self.assertTrue(L.flush(), "flush reported no frame while one was pending")
        self.assertEqual(calls, ["paint"],
                         "the recorder cannot observe a paint, so the idle test proves nothing")

    def test_the_counter_counts_only_real_frames(self):
        L = loop.Loop(wait=FakeWait(), on_message=lambda m: None, paint=lambda k: None)
        for _ in range(100):
            L.step()
        self.assertEqual(L.counts.total, 0)
        self.assertEqual(L.counts.skipped, 0,
                         "idle turns are not 'skipped paints'; they are nothing")


if __name__ == "__main__":
    unittest.main()
