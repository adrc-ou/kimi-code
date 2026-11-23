"""That a captured report reaches the painted screen.

The design phase asked how the dashboard would source its information and wondered whether reading
the logs would be enough. This answers the second half: the numbers do not come from the logs at
all,
they come from the proxy's own policy endpoint, and here they travel from a payload on disk, through
the same parsers and painters the live board will use, to specific cells in a specific frame.

Two directions are asserted. A payload's value appears -- otherwise nothing is proven -- and
*changing only that value changes the frame*, which is the assertion that rules out a coincidence
where the mockup happened to show a similar number. The mock pool figure is 68.1% and the fixture is
68.09%, so a test that only checked for the first would pass with replay completely disconnected.

Also asserted: the big percentage is drawn as a smblock figure, not text. A grep for "68.1%" over
the
frame finds nothing and that is correct, which is exactly the sort of thing a naive test gets wrong
twice -- once by passing for the wrong reason, once by failing for one.
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui import units  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "proxy_healthz.json"


def _payload(**overrides):
    doc = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for path, value in overrides.items():
        node = doc
        parts = path.split(".")
        for part in parts[:-1]:
            node = node[part]
        node[parts[-1]] = value
    return doc


class ReplayPaintsReportData(unittest.TestCase):
    def test_the_reserved_figure_reaches_the_frame(self):
        out = self._render(_payload())
        self.assertIn("226,410 / 332,500", out,
                      "the pool readout did not come from the report")

    def test_changing_the_counter_changes_the_frame(self):
        before = self._render(_payload())
        after = self._render(_payload(**{"counters.context:reserved": 330000}))
        self.assertNotEqual(before, after, "the frame ignores its input")
        self.assertIn("330,000 / 332,500", after)
        self.assertNotIn("226,410", after)

    def test_lane_rows_come_from_the_report(self):
        doc = _payload()
        del doc["lanes"]["primary"]
        out = self._render(doc)
        self.assertNotIn("primary", out.split("LANES")[1][:400],
                         "a lane the report no longer has is still on screen")

    def test_the_percentage_is_a_figure_not_a_string(self):
        """Documented so nobody "fixes" the absence by asserting on it."""
        out = self._render(_payload())
        self.assertNotIn("68.1%", out,
                         "the smblock figure became plain text, which the readout above depends on")

    def test_eviction_bytes_arrive_as_megabytes(self):
        out = self._render(_payload())
        self.assertIn("4.3 MB", out, "image_bytes_freed did not reach the throughput card")

    def _render(self, doc: dict) -> str:
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(doc, handle)
            path = handle.name
        try:
            res = subprocess.run(
                [sys.executable, str(ROOT / "dashboard" / "app.py"), "--tier", "nerd",
                 "--replay", path, "--snapshot", "160x48", "--format", "text"],
                capture_output=True, text=True, check=True, cwd=ROOT, timeout=120)
            return res.stdout
        finally:
            Path(path).unlink(missing_ok=True)


class TheModelBridgeIsHonest(unittest.TestCase):
    def test_props_from_model_only_claims_the_fields_the_report_has(self):
        sys.path.insert(0, str(ROOT / "dashboard"))
        import board
        from ui.replay import model_from_report

        props = board.props_from_model(model_from_report(_payload())[0])
        self.assertAlmostEqual(props.capacity_frac, 0.6809, places=4)
        self.assertEqual([row[0] for row in props.lanes], ["long", "primary", "subagent"])
        # A bare `/healthz` payload carries no request table, so the card gets no rows. This used to
        # assert the opposite -- that `requests` fell back to the mockup's fixture, which was the
        # pending work standing in for a result. Now that `/inflight` exists the fallback is gone,
        # and its absence is what this pins: nothing on the board may be filled in from the mockup.
        self.assertEqual(props.requests, ())

    def test_a_report_with_a_table_paints_that_table_and_no_other(self):
        sys.path.insert(0, str(ROOT / "dashboard"))
        import board
        from ui.replay import model_from_report

        captured = json.loads(
            (Path(__file__).parent / "fixtures" / "proxy_report_captured.json").read_text()
        )
        props = board.props_from_model(model_from_report(captured)[0])
        self.assertEqual(
            [(row[0], row[2]) for row in props.requests],
            [("sub", "queued"), ("long", "streaming")],
            "the rows are the proxy's, in the short words the table has room for",
        )
        # Ordered by how near each row is to its own lane's ceiling, not by arrival: the subagent's
        # small estimate fills a larger share of a 55,808-token lane than the long request's larger
        # one does of a 900,000-token lane, and the row an operator would act on is the first one.
        self.assertGreater(props.requests[0][5], props.requests[1][5])
        self.assertTrue(all(row[3] != units.BLANK for row in props.requests))

    def test_the_captured_report_is_a_real_one(self):
        """A fixture transcribed by hand can only ever confirm the transcriber's reading.

        This one came off a live proxy, so the assertion worth having is that it parses with every
        expected field present: the field names in it are evidence about the program, not about
        what someone expected the program to say.
        """
        sys.path.insert(0, str(ROOT / "dashboard"))
        from ui.replay import model_from_report

        captured = json.loads(
            (Path(__file__).parent / "fixtures" / "proxy_report_captured.json").read_text()
        )
        _model, missing = model_from_report(captured)
        self.assertEqual(
            missing, ("engines",),
            "only a local engine is absent, which a remote-only plan genuinely has none of",
        )

    def test_a_zero_budget_does_not_divide_by_zero(self):
        sys.path.insert(0, str(ROOT / "dashboard"))
        import board
        from ui.replay import model_from_report

        props = board.props_from_model(model_from_report({"counters": {}, "lanes": {}})[0])
        self.assertEqual(props.capacity_frac, 0.0)


if __name__ == "__main__":
    unittest.main()
