"""That a captured report reaches the painted screen.

The design phase asked how the dashboard would source its information and wondered whether reading
the logs would be enough. This answers the second half: the numbers do not come from the logs at
all, they come from the proxy's own policy endpoint, and here they travel from a payload on disk,
through the same parsers and painters the live board will use, to specific cells in a specific
frame.

Two directions are asserted. A payload's value appears -- otherwise nothing is proven -- and
*changing only that value changes the frame*, which is the assertion that rules out a coincidence
where the mockup happened to show a similar number. The mock pool figure is 68.1% and the fixture is
68.09%, so a test that only checked for the first would pass with replay completely disconnected.

Also asserted: the big percentage is drawn as a smblock figure, not text. A grep for "68.1%" over
the frame finds nothing and that is correct, which is exactly the sort of thing a naive test gets
wrong twice -- once by passing for the wrong reason, once by failing for one.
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

#: The one context counter in this plan. Spelled rather than discovered because the tests below
#: address a value inside it, and "the counter named after the model pool" is the fact they mean.
COUNTER = "context:nrp/Qwen3.8 Flash Next"


def _payload(*overrides):
    """The scenario report, with values replaced by ``((path, to, key), value)`` pairs.

    Paths are tuples, not dotted strings. A counter id is ``context:nrp/Qwen3.8 Flash Next``, which
    contains a dot, so a dotted-path helper would walk into a key that has never existed, add it,
    and leave the real value untouched -- and the test that then asserted "the frame moved" would
    have been passing on some *other* difference. That is how this helper first read, and the
    falsifiability case below is the only reason it would not have stayed that way silently.
    """
    doc = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for path, value in overrides:
        node = doc
        for part in path[:-1]:
            node = node[part]
        node[path[-1]] = value
    return doc


class ReplayPaintsReportData(unittest.TestCase):
    def test_the_reserved_figure_reaches_the_frame(self):
        out = self._render(_payload())
        self.assertIn("226,410 / 332,500", out,
                      "the pool readout did not come from the report")

    def test_changing_the_counter_changes_the_frame(self):
        before = self._render(_payload())
        after = self._render(_payload((("counters", COUNTER, "reserved_context"), 330_000)))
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
                [sys.executable, "-m", "board", "--tier", "nerd",
                 "--replay", path, "--snapshot", "160x48", "--format", "text"],
                capture_output=True, text=True, check=True, cwd=ROOT / "tools", timeout=120)
            return res.stdout
        finally:
            Path(path).unlink(missing_ok=True)


class TheModelBridgeIsHonest(unittest.TestCase):
    def test_props_from_model_only_claims_the_fields_the_report_has(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board
        from ui.replay import model_from_report

        props = board.props_from_model(model_from_report(_payload())[0])
        self.assertAlmostEqual(props.capacity_frac, 0.6809, places=4)
        self.assertEqual([row[0] for row in props.lanes], ["long", "primary", "subagent"])
        # The report carries a request table, so the card has rows. What this pins is that they are
        # the report's rows and not the mockup's: the fixture's nine begin with a `long` request
        # labelled 9f0c, and no request in this report carries that label.
        self.assertEqual(len(props.requests), 7)
        self.assertNotIn("9f0c", [row[1] for row in props.requests])
        self.assertEqual({row[0] for row in props.requests}, {"long", "sub"})

    def test_a_report_without_a_table_paints_no_rows_rather_than_the_mockup(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board
        from ui.replay import model_from_report

        doc = _payload()
        del doc["inflight"]
        props = board.props_from_model(model_from_report(doc)[0])
        self.assertEqual(props.requests, (),
                         "a placeholder stood in for a fact the report did not carry")

    def test_the_bridge_invents_no_calm_age_the_fold_never_observed(self):
        """The mock props carry a 41-minute quiet spell, and the live path used to print it.

        That was the whole defect: `calm_quiet` arrived as a finished string from the fixtures on
        every path, so a board that had been open twenty seconds claimed a calm it had not watched,
        next to requests it had counted idle itself. A replay is one answer rather than a watch, so
        the honest bridge reports no age and the cards drop the row.
        """
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board
        from ui.replay import model_from_report

        props = board.props_from_model(model_from_report(_payload())[0])
        self.assertIsNone(props.alarms_quiet_seconds,
                          "the mockup's quiet spell reached a live frame")
        self.assertIsNone(props.requests_idle_seconds,
                          "the mockup's idle spell reached a live frame")

    def test_an_instant_the_fold_recorded_arrives_as_an_age(self):
        """The other half: the figure is a subtraction the bridge makes, not a string it copies."""
        import dataclasses

        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board
        from ui.replay import model_from_report

        model = dataclasses.replace(model_from_report(_payload())[0],
                                    alarms_quiet_at=10.0, requests_idle_at=20.0)
        props = board.props_from_model(model, at=70.0)
        self.assertEqual((props.alarms_quiet_seconds, props.requests_idle_seconds), (60.0, 50.0))

    def test_a_report_with_no_session_invents_no_uptime_platform_or_awake_state(self):
        """`props_from_model` used to leave the fixtures' `SessionFacts` on the live props.

        The header was already written to drop any field nobody reported, so the lie came from the
        bridge: a board with no collector at all printed the approved mockup's `up 2h 14m`,
        `Darwin/x86_64` and `awake on` as if the launcher had measured them this second. The
        painters cannot tell a reported figure from a leftover -- that inability is the whole point
        of passing props -- so this had to be pinned at the one place that decides what a live frame
        is made of.
        """
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board
        from ui.replay import model_from_report

        props = board.props_from_model(model_from_report(_payload())[0])
        self.assertIsNone(props.session,
                          "a live frame inherited the mockup's session, uptime and platform")
        self.assertNotEqual(props.agent_lane, "long",
                            "the fixture's lane designation outlived the session it belonged to")

    def test_the_session_a_report_does_name_reaches_the_props(self):
        import dataclasses

        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board
        from ui.model.dashboard import SessionFacts
        from ui.replay import model_from_report

        model = dataclasses.replace(
            model_from_report(_payload())[0],
            session=SessionFacts(token="", instance_id="ed", workspace="/w", agent_lane="primary",
                                 url="http://127.0.0.1:5494", platform="Linux/x86_64"))
        props = board.props_from_model(model)
        self.assertEqual(props.agent_lane, "primary")
        self.assertEqual(props.token, "http://127.0.0.1:5494")
        self.assertEqual(props.session.platform, "Linux/x86_64")

    def test_a_report_with_a_table_paints_that_table_and_no_other(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board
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
        sys.path.insert(0, str(ROOT / "tools"))
        from ui.replay import model_from_report

        captured = json.loads(
            (Path(__file__).parent / "fixtures" / "proxy_report_captured.json").read_text()
        )
        _model, missing = model_from_report(captured)
        self.assertEqual(
            missing,
            # `engines` is a remote-only plan, which genuinely has none. The token pair is
            # absent for a different and more interesting reason: this file is bytes from a proxy
            # that predates the counter, and it is kept that way deliberately. It is the only test
            # fixture in the repository that exercises "an older proxy answered", which is the state
            # every stack is in the hour before it restarts -- and the case where a card must print
            # nothing rather than a zero.
            ("engines", "inflight.totals.output_tokens",
             "inflight.totals.output_tokens_unmeasured"),
            "the captured report should disagree with the parsers in named, explicable ways only",
        )

    def test_a_zero_budget_does_not_divide_by_zero(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board
        from ui.replay import model_from_report

        props = board.props_from_model(model_from_report({"counters": {}, "lanes": {}})[0])
        self.assertEqual(props.capacity_frac, 0.0)


class AlarmsReachTheCard(unittest.TestCase):
    """A derived alarm must land on the ALARMS card, or the fold is a private diary entry."""

    def props_with(self, *alarms):
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board
        from ui.replay import model_from_report

        model, _missing = model_from_report(_payload())
        return board.props_from_model(model.merged(alarms=alarms), at=100.0)

    def test_a_real_alarm_replaces_the_mockup_rows(self):
        from ui.model.dashboard import Alarm

        props = self.props_with(Alarm("pool-almost-gone", "alarm", "332,400 of 332,500",
                                      first_seen=40.0, label="in-flight pool"))
        self.assertEqual(len(props.alarms), 1, "the mock rows came back alongside a real one")
        # Three fields: label, phrasing ladder, seconds held. A row's third is a number because the
        # card right-aligns an age and the modal formats one; what the board cannot see is no longer
        # carried here at all, since a lost input is sight and rides on the model separately.
        label, text, age = props.alarms[0]
        self.assertEqual((label, text[0]), ("in-flight pool", "332,400 of 332,500"))
        self.assertEqual(age, 60.0, "the age is measured against the fold, not stored stale")

    def test_the_worst_condition_is_listed_first(self):
        from ui.model.dashboard import Alarm

        props = self.props_with(
            Alarm("a", "info", "late but first seen", first_seen=1.0, label="first"),
            Alarm("b", "alarm", "the one to read", first_seen=90.0, label="second"),
            Alarm("c", "warn", "middle", first_seen=2.0, label="third"))
        self.assertEqual([row[0] for row in props.alarms], ["second", "third", "first"])

    def test_an_alarm_with_no_label_shows_words_not_a_key(self):
        """Hyphen-to-space was not the fix this replaced.

        `policy-drift` rendering as `policy drift` still put a lookup-table key on the screen and
        asked the operator to infer a symptom from it -- which is how `source host` got read as
        though it were an English phrase. An unlabelled alarm is a bug in the rule, and the card now
        says so in ordinary words rather than guessing at the identifier.
        """
        from board import cards as board
        from ui.model.dashboard import Alarm

        props = self.props_with(Alarm("policy-drift", "alarm", "detail", first_seen=1.0))
        self.assertNotIn("policy", props.alarms[0][0])
        self.assertEqual(props.alarms[0][0], board.UNNAMED_CONDITION)

    def test_no_alarms_leaves_the_card_calm_rather_than_empty(self):
        from ui.model.dashboard import Alarm

        quiet = self.props_with()
        noisy = self.props_with(Alarm("x", "alarm", "t", first_seen=1.0))
        self.assertEqual(quiet.alarms, ())
        self.assertEqual(len(noisy.alarms), 1, "the card holds its space either way")


class TheTokenIsOnTheScreen(unittest.TestCase):
    """The session URL is required content: the legend shrinks for it, never the reverse.

    It is also the one figure on the board that a test could satisfy by accident, because the
    mockup's placeholder is a plausible-looking URL. So the assertion is on the *report's* string
    replacing the mock's, and on the mock's placeholder surviving when there is no session at all
    rather than an empty field being drawn where a credential belongs.
    """

    def props_with(self, session=None):
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board
        from ui.replay import model_from_report

        model, _missing = model_from_report(_payload())
        return board.props_from_model(model.merged(session=session))

    def test_the_real_url_replaces_the_placeholder(self):
        from ui.model.dashboard import SessionFacts

        real = "http://localhost:5494/#token=AbCdEf0123456789AbCdEf0123456789AbCdEf01234"
        props = self.props_with(SessionFacts(token="AbCdEf", url=real, instance_id="i",
                                             workspace="/w", agent_lane="long"))
        self.assertEqual(props.token, real)
        self.assertNotIn("redacted-in-mockup", props.token)

    def test_no_session_keeps_the_placeholder_rather_than_blanking_the_row(self):
        props = self.props_with(None)
        self.assertIn("redacted-in-mockup", props.token,
                      "an empty token slot reads as a layout bug, not as an unknown session")

    def test_the_token_length_drives_the_footer_budget(self):
        """A 44-character token does not fit where a 22-character placeholder did.

        `plan` decides between one footer row and two partly by measuring the token, so a header
        that painted the real string while laying out against the mock would clip the legend.
        """
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board

        # 90 columns: the placeholder leaves the legend one row, a long token buys a second.
        narrow = board.plan(90, 30, False, token="x" * 20)[2]["footer"]
        wide = board.plan(90, 30, False, token="x" * 120)[2]["footer"]
        self.assertEqual((narrow, wide), (1, 2),
                         "plan laid out against a token it was never given")


class TheStackCardSaysWhatTheStackDid(unittest.TestCase):
    """The card used to carry its own list and mark every entry healthy.

    Asserted at the props level and again on a drawn frame, because the first proves the fold and
    only the second proves the painter reads it -- a card wired to the model that still painted
    `True` for every row would pass the first test and lie on screen.
    """

    def props_with(self, *services):
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board
        from ui.model.dashboard import ServiceFacts
        from ui.replay import model_from_report

        model, _missing = model_from_report(_payload())
        return board.props_from_model(
            model.merged(services=tuple(ServiceFacts(n, s, origin="compose")
                                        for n, s in services)))

    def test_only_the_services_a_source_named_reach_the_card(self):
        props = self.props_with(("kimi-agent", "ok"), ("searxng", "failed"))
        self.assertEqual([row[0] for row in props.services], ["kimi-agent", "searxng"])
        self.assertEqual([row[1] for row in props.services], [True, False])

    def test_a_failing_service_changes_the_drawn_frame(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board
        from ui.glyph.tier import NF_G

        quiet = self.props_with(("kimi-agent", "ok"), ("searxng", "ok"))
        broken = self.props_with(("kimi-agent", "ok"), ("searxng", "failed"))
        before = board.draw_board(160, 48, NF_G, p=quiet).fingerprint()
        after = board.draw_board(160, 48, NF_G, p=broken).fingerprint()
        self.assertNotEqual(before, after,
                            "the card took the service list and ignored it")

    def test_the_mock_picture_is_unchanged_by_the_wiring(self):
        """The golden grids are the contract; the mock roster must survive the refactor exactly."""
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board

        props = board.props_from_fixtures()
        self.assertEqual([row[0] for row in props.services],
                         ["kimi-agent", "model-proxy", "searxng", "search-adapter",
                          "searxng-init", "state-init"])
        self.assertTrue(all(row[1] for row in props.services))


class ThePlotsComeFromHistory(unittest.TestCase):
    """Both charts used to be frozen fixtures no live frame could change.

    `props_from_model` starts from the mockup's props and overrides what the report supplies -- and
    it never overrode the two series. So every live frame repainted `RATE_SERIES` and `TOK_SERIES`,
    the synthetic arrays the approved picture was drawn with, beside counters that were genuinely
    live. A board can be wrong in a way its own goldens cannot see precisely when the wrong value is
    a constant: the mock path and the live path agreed because both read the same literal.
    """

    AT = 1000.0

    def model_with(self, samples=(), **fields):
        from ui.model.dashboard import PoolFacts, empty

        model = empty().merged(pool=PoolFacts(budget=332_500, reserved=226_410), **fields)
        return model.merged(samples=tuple(samples))

    def sample(self, at, reserved=0, tokens_per_second=None):
        """A reading with no token figure unless the test names one.

        `None` rather than `0.0` for both token fields, because that is what the fold records when
        the proxy never reported a counter: an unmeasured rate, not an idle one.
        """
        from ui.model.dashboard import Sample

        return Sample(at=at, reserved=reserved, rate_used=0,
                      output_tokens=None, tokens_per_second=tokens_per_second)

    def props(self, model):
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board

        return board.props_from_model(model, at=self.AT)

    def test_a_board_with_no_history_paints_no_curve(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from board import cards as board

        props = self.props(self.model_with())
        self.assertEqual(set(props.rate_series), {None})
        self.assertEqual(set(props.token_series), {None})
        self.assertNotEqual(props.rate_series, tuple(board.RATE_SERIES),
                            "the live path is still drawing the mockup's curve")

    def test_the_right_edge_is_the_latest_reading(self):
        props = self.props(self.model_with([self.sample(self.AT - 5.0, 50_000),
                                            self.sample(self.AT, 100_000)]))
        # The plot is in thousands because that is the unit its axis is labelled with.
        self.assertAlmostEqual(props.rate_series[-1], 100.0)
        self.assertAlmostEqual(props.rate_series[-2], 50.0)

    def test_a_sample_older_than_the_axis_is_plotted_nowhere(self):
        props = self.props(self.model_with([self.sample(self.AT - 5_000.0, 300_000),
                                            self.sample(self.AT, 100_000)]))
        self.assertAlmostEqual(props.rate_series[-1], 100.0)
        self.assertNotIn(300.0, props.rate_series,
                         "a reading from beyond the window was squeezed into it")

    def test_the_headline_peak_and_mean_are_readings_of_the_same_series(self):
        props = self.props(self.model_with([
            self.sample(self.AT - 5.0, tokens_per_second=10.0),
            self.sample(self.AT - 2.5, tokens_per_second=60.0),
            self.sample(self.AT, tokens_per_second=35.0)]))
        self.assertEqual(props.tok_rate, 35.0)
        self.assertEqual(props.tok_peak, 60.0)
        self.assertAlmostEqual(props.tok_avg, 35.0)

    def test_a_live_frame_does_not_restate_the_mockups_tallies(self):
        import dataclasses

        from board import cards as board
        from ui.glyph.tier import NF_G
        from ui.model.dashboard import PoolFacts

        pool = dataclasses.replace(
            PoolFacts(budget=332_500, reserved=226_410),
            counters_declared=2, counters_reported=1, rate_capacity=180_000,
            rate_used=154_820, subagent_limit=5, exclusive_at=350_000)
        model = self.model_with(samples=[self.sample(self.AT, tokens_per_second=18.0)],
                                totals={"admitted": 7, "retried": 1, "failed": 0,
                                        "output_tokens": 4000,
                                        "output_tokens_unmeasured": 2},
                                stats={"rate_waits": 3, "guard_rejections": 1,
                                       "policy_errors": 0}).merged(pool=pool)
        out = board.draw_board(320, 96, NF_G,
                               p=board.props_from_model(model, at=self.AT)).plain()
        self.assertIn("7 requests this session", out)
        self.assertIn("1 retried", out)
        self.assertIn("2 unmeasured", out)
        self.assertIn("counters 1/2", out)
        self.assertIn("rate waits 3", out)
        self.assertNotIn("1,284 requests", out,
                         "the mockup's request tally survived into a live frame")
        self.assertNotIn("counters 3/3", out,
                         "the mockup's counter tally survived into a live frame")
        self.assertNotIn("rate waits 12", out,
                         "the mockup's own counters survived into a live frame")

    def test_a_board_with_no_token_source_paints_no_rate_at_all(self):
        """No headline, no peak, no mean, and no axis pretending to a scale.

        This is the state of every stack between this change and its restart. The alternative -- a
        confident `0.0 tok/s` beside a flat line -- is the same claim an idle session would make,
        and an operator who cannot tell "nothing happened" from "nobody measured" has to guess which
        card to believe (M16, M26).
        """
        from board import cards as board
        from ui.glyph.tier import NF_G

        props = self.props(self.model_with(samples=[self.sample(self.AT)]))
        self.assertIsNone(props.tok_rate)
        out = board.draw_board(320, 96, NF_G, p=props).plain()
        self.assertNotIn("tok/s", out)
        self.assertNotIn("tokens/sec", out)
        self.assertNotIn("peak", out)
        self.assertIn("THROUGHPUT", out, "the card vanished rather than degrading")

    def test_the_pool_trace_still_shows_its_limit_with_no_history(self):
        """The pool figure is measured even when no tokens are, so the budget line stays honest."""
        props = self.props(self.model_with(samples=[self.sample(self.AT, reserved=166_250)]))
        self.assertEqual(props.rate_series[-1], 166.25)
        self.assertIsNone(props.token_series[-1])


if __name__ == "__main__":
    unittest.main()
