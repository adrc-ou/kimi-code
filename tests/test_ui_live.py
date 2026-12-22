"""Folding readings into facts, and deciding what the operator has to be told.

The threshold rules get boundary tests rather than a test at each side of a convenient midpoint,
because an alarm that fires at 89.9% is as wrong as one that stays quiet at 99.9% -- the first
trains the operator to ignore the amber tier, the second lets a full allowance present as normal.
Both are one character of `<` from correct, and only a test on the exact figure tells them apart.

The board-level cases run the parsers over a payload captured from a live proxy rather than over a
dict assembled here, so a fold that "works" against a shape nobody emits cannot pass.
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from ui import units  # noqa: E402
from ui.app import live  # noqa: E402
from ui.model import dashboard  # noqa: E402
from ui.source.base import STALE_AFTER, Reading, Source  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"

BANNER = (  "  Local:    http://localhost:5494/#token=fixtureTokenValue000000000000000000\n")


def model_with(reserved, budget=332_500, services=()):
    return dashboard.empty().merged(
        pool=dashboard.PoolFacts(budget=budget, reserved=reserved),
        services=tuple(services),
    )


class ThresholdsAreExact(unittest.TestCase):
    """A budget of 1000 so a reserved figure *is* a fraction.

    Deriving the boundary by multiplying -- `int(332_500 * 0.995)` -- lands one token on the wrong
    side of the threshold because the product is not representable, and a boundary test that is
    really a floating-point test proves nothing about either.
    """

    BUDGET = 1000

    def ids(self, reserved):
        return {a.alarm_id for a in live.alarms_for(model_with(reserved, self.BUDGET))}

    def test_just_under_the_warn_floor_is_silent(self):
        self.assertEqual(self.ids(899), set())

    def test_the_warn_floor_fires_on_the_dot(self):
        self.assertEqual(self.ids(900), {"pool-nearly-full"})

    def test_the_alarm_tier_starts_at_995_and_not_one_step_earlier(self):
        self.assertEqual(self.ids(994), {"pool-nearly-full"})
        self.assertEqual(self.ids(995), {"pool-almost-gone"})

    def test_a_full_allowance_is_the_alarm_and_not_both_alarms(self):
        self.assertEqual(self.ids(1000), {"pool-almost-gone"})
        self.assertEqual(self.ids(1400), {"pool-almost-gone"}, "over-commit stays one alarm")

    def test_an_unknown_budget_raises_nothing(self):
        """A budget of zero means nobody answered, not that the allowance is empty.

        Dividing into it would either raise or, worse, read as 100% full and page the operator for
        a counter that simply never arrived.
        """
        self.assertEqual(live.alarms_for(model_with(0, budget=0)), ())

    def test_the_alarm_text_carries_the_figures_it_is_about(self):
        alarm, = live.alarms_for(model_with(332_400))
        self.assertIn("332,400 of 332,500", alarm.text)


class ConditionsComeFromState(unittest.TestCase):
    def test_a_failing_service_alarms_by_name(self):
        model = model_with(0, services=(dashboard.ServiceFacts("model-proxy", "failed"),))
        alarm, = live.alarms_for(model)
        self.assertEqual((alarm.alarm_id, alarm.severity), ("service-failed", "alarm"))
        self.assertIn("model-proxy", alarm.text)

    def test_a_degraded_service_is_not_a_failed_one(self):
        model = model_with(0, services=(dashboard.ServiceFacts("searxng", "degraded"),))
        self.assertEqual(live.alarms_for(model), ())

    def test_policy_drift_alarms_apart_from_a_dead_container(self):
        """Two red cards that need different answers, and one name would hide which."""
        model = model_with(0, services=(dashboard.ServiceFacts("policy", "failed",
                                                              detail="config moved"),))
        alarm, = live.alarms_for(model)
        self.assertEqual(alarm.alarm_id, "policy-drift")
        self.assertIn("config moved", alarm.text)

    def test_an_alarm_clears_when_the_condition_stops(self):
        full = model_with(332_500)
        self.assertTrue(live.alarms_for(full))
        self.assertEqual(live.alarms_for(model_with(1000)), (),
                         "an alarm that outlives its cause is the one that never gets trusted")


class HistorySurvivesTheFold(unittest.TestCase):
    def test_a_repeated_alarm_keeps_its_age_and_invents_no_recurrences(self):
        first = (dashboard.Alarm("pool-almost-gone", "alarm", "x", first_seen=100.0),)
        again = (dashboard.Alarm("pool-almost-gone", "alarm", "x", first_seen=0.0, count=1),)
        merged = live.merge_alarms(first, again, at=200.0)
        self.assertEqual((merged[0].first_seen, merged[0].count), (100.0, 1),
                         "polling an alarm that stays true is not three thousand recurrences")

    def test_a_steady_alarm_does_not_ask_for_a_repaint(self):
        """The idle-board-is-quiet property has to hold for an alarming board too.

        The age an operator reads is computed at paint time from `first_seen`, so a fold that
        mutated the alarm every poll would buy a redraw per second to animate a number the painter
        was going to derive anyway.
        """
        alarm = (dashboard.Alarm("pool-almost-gone", "alarm", "x", first_seen=100.0),)
        self.assertEqual(live.merge_alarms(alarm, alarm, at=200.0), alarm)

    def test_a_new_alarm_is_dated_at_this_poll_not_at_zero(self):
        merged = live.merge_alarms((), (dashboard.Alarm("n", "warn", "t", first_seen=0.0),),
                                   at=55.0)
        self.assertEqual(merged[0].first_seen, 55.0)

    def test_acknowledging_one_alarm_does_not_acknowledge_its_replacement(self):
        held = (dashboard.Alarm("a", "alarm", "t", first_seen=1.0, acknowledged=True),)
        merged = live.merge_alarms(held, (dashboard.Alarm("b", "alarm", "t", first_seen=0.0),),
                                   at=9.0)
        self.assertEqual([a.alarm_id for a in merged], ["b"])
        self.assertFalse(merged[0].acknowledged, "a different condition owes the operator again")

    def test_a_source_that_stops_answering_is_a_fact_about_the_boards_sight(self):
        """Nothing in the model records a poll that produced no model.

        This used to raise an alarm, which put "the proxy is down" in the same red tier as "your
        allowance is nearly gone" and made the ALARMS count mean two things at once. It is now a
        record the widgets read directly, and the count stays a count of the operator's own trouble.
        """
        sight = live.source_sight(
            (Reading(source="proxy", ok=False, error="no report yet"),), {}, at=10.0)
        self.assertEqual([(r.source, r.state) for r in sight], [("proxy", "silent")])
        # The card sentence is for an operator: what is lost, not which internal part is missing.
        # The reason is still there, one field down, for the modal that shows it on its own line.
        self.assertIn("proxy", sight[0].lost_long)
        self.assertEqual(sight[0].detail, "no report yet")
        self.assertTrue(sight[0].noun, "a degraded source with no noun cannot be named on a card")
        self.assertTrue(sight[0].marker, "a degraded source with no marker leaves its card silent")

    def test_a_reading_that_ages_out_is_marked_rather_than_shown_as_current(self):
        old = Reading(source="proxy", ok=True, value={}, taken_at=0.0)
        fresh = live.source_sight((old,), {}, at=1.0)
        aged = live.source_sight((old,), {}, at=STALE_AFTER + 5.0)
        self.assertEqual([(r.source, r.state) for r in fresh], [("proxy", "ok")])
        self.assertFalse(fresh[0].degraded, "a fresh answer is not a gap in the board's sight")
        self.assertEqual([(r.source, r.state) for r in aged], [("proxy", "stale")])
        self.assertTrue(aged[0].degraded)
        self.assertIn(units.duration(STALE_AFTER + 5.0), aged[0].marker,
                      "the age is the fact the operator acts on, so the mark has to carry it")


class EveryAlarmHasAShortForm(unittest.TestCase):
    """A rule that carries one sentence is a rule that clips mid-word at 80 columns.

    The ALARMS card is 26 columns wide at the board's support floor. Live alarms used to arrive as
    the same string three times, so the card's phrasing ladder had nothing to fall back to and "no
    counter on this board is coming from the proxy any more" was cut at "is com". Each rule and each
    source now states both forms, and this asserts it structurally -- a new rule that forgets one
    fails here rather than on someone's narrow terminal.
    """

    def test_every_rule_offers_two_phrasings(self):
        for rule in live.RULES:
            with self.subTest(rule=rule.alarm_id):
                self.assertIsNotNone(rule.short, f"{rule.alarm_id} has no short form")
                self.assertTrue(callable(rule.short))

    def test_the_short_form_is_actually_shorter(self):
        model = model_with(330_000).merged(services=(
            dashboard.ServiceFacts(name="policy", state="failed"),))
        alarms = live.alarms_for(model)
        self.assertTrue(alarms, "no rule fired, so this test would have proved nothing")
        for alarm in alarms:
            with self.subTest(alarm=alarm.alarm_id):
                self.assertLess(len(alarm.short), len(alarm.text),
                                f"{alarm.alarm_id}: the second phrasing is no shorter")

    def test_every_source_the_board_polls_states_every_phrase_sight_needs(self):
        """The table is the whole vocabulary, so a gap in it is a card that cannot speak.

        A sight record is read in three registers -- a two-word title marker, one line on the ALARMS
        card, and a sentence in the modal -- and a source whose table entry is missing one of them
        would render `CAPACITY  ·  ` with nothing after the dot. Asserting the keys structurally is
        what lets a new source be added by adding a row.
        """
        needed = ("label", "lost", "lost_long", "stale", "stale_long", "marker", "grace")
        for name, meaning in live.SOURCE_MEANING.items():
            with self.subTest(source=name):
                for key in needed:
                    self.assertIn(key, meaning, f"{name} has no {key!r}")
                    self.assertTrue(str(meaning[key]), f"{name}'s {key!r} is empty")
                silent = live.source_sight(
                    (Reading(source=name, ok=False, error="x"),), {}, at=999.0)
                self.assertEqual(silent[0].marker, meaning["marker"])
                self.assertLess(len(silent[0].marker), len(silent[0].lost_long),
                                f"{name}: the title mark is no shorter than the modal sentence")

    def test_the_unknown_source_row_is_not_an_exception(self):
        """A source added to the loop without a table row still has to be describable."""
        for key in ("label", "lost", "lost_long", "stale", "stale_long", "marker", "grace"):
            self.assertTrue(str(live.UNKNOWN_SOURCE[key]), f"UNKNOWN_SOURCE.{key} is empty")

    def test_the_card_shows_the_short_form_and_the_modal_the_full_one(self):
        """Measured by rendering, because the card's width is the layout's answer, not a constant.

        At the board's support floor the ALARMS card is a few columns narrower than its own minimum,
        and a guessed character count would have been wrong the first time the grid moved.
        """
        import dataclasses

        from board import cards as board_mod
        from board import views as views_mod
        from ui.app.overlay import UIState
        from ui.glyph.tier import PLAIN_G

        # `alarm_rows` reads the model's alarms, and a bare model has none: rules fire in the fold.
        model = model_with(330_000).merged(alarms=live.alarms_for(model_with(330_000)))
        self.assertTrue(model.alarms, "no rule fired, so this test would prove nothing")
        ladder = board_mod.alarm_rows(model, at=0.0)[0][1]
        self.assertEqual(len(ladder), 2, "the ladder holds both phrasings, not one repeated")
        self.assertGreater(len(ladder[0]), len(ladder[-1]))

        props = dataclasses.replace(board_mod.props_from_fixtures(),
                                    alarms=board_mod.alarm_rows(model, at=0.0))
        narrow = board_mod.draw_board(104, 30, PLAIN_G, p=props).plain()
        self.assertIn(ladder[-1], narrow, "the narrow card did not fall back to the short phrasing")
        modal = views_mod.build_views(None)["alarms"].rows(props, model, UIState())
        self.assertIn(ladder[0], modal[0][0], "the modal lost the full sentence")


    def test_the_modal_picks_its_rung_from_the_room_it_was_given(self):
        """The view only ever took rung [0], so the short form existed and was never used there.

        The card had been choosing by width all along; the modal fitted the same line into a
        narrower space and clipped it. `rows()` therefore now receives the width the modal will draw
        at -- a view cannot pick a phrasing without knowing its room, and guessing was how
        the clip got in.
        """
        import dataclasses

        from board import cards as board_mod
        from board import views as views_mod
        from ui.app.overlay import UIState

        fired = model_with(330_000)
        model = fired.merged(alarms=live.alarms_for(fired))
        props = dataclasses.replace(board_mod.props_from_fixtures(),
                                    alarms=board_mod.alarm_rows(model, at=0.0))
        view = views_mod.build_views(None)["alarms"]
        long, short = board_mod.alarm_rows(model, at=0.0)[0][1]
        wide, = [t for t, _i in view.rows(props, model, UIState(), width=120)]
        narrow, = [t for t, _i in view.rows(props, model, UIState(), width=52)]
        self.assertIn(long, wide, "the wide modal dropped the full sentence")
        self.assertNotIn(long, narrow, "the narrow modal clipped the full sentence")
        self.assertIn(short, narrow, "the narrow modal did not fall back to the short phrasing")

    def test_a_rule_without_a_short_form_still_paints_rather_than_crashing(self):
        """The field is optional in the type, so the card has to survive its absence."""
        import dataclasses

        model = model_with(1)
        lone = dashboard.Alarm(alarm_id="bare", severity="warn", text="one sentence only",
                               first_seen=0.0, label="bare rule")
        from board import cards as board_mod
        rows = board_mod.alarm_rows(dataclasses.replace(model, alarms=(lone,)), at=0.0)
        self.assertEqual(rows[0][1], ("one sentence only",),
                         "a missing short form must not invent a rung or drop the row")


class WhatTheBoardSaysWhenItCannotHearAnything(unittest.TestCase):
    """A statement about the board's own sight has to read well to someone who wrote none of it.

    The row an operator got was `source host   host: the host collector has not run yet`. Both
    halves are internal vocabulary: `source host` is an alarm id with the hyphen replaced, and the
    "host collector" is a process the operator has never been told exists. It also named no symptom,
    so there was nothing to act on. It is not an alarm any more, and the same properties are
    asserted on the sight record instead.
    """

    def reading(self, source="host", ok=False, error="the host collector has not run yet", **over):
        return Reading(source=source, ok=ok, error=error, **over)

    def prose(self, record) -> str:
        """Every field of a sight record a human can end up reading, lowered for one check."""
        return " ".join((record.noun, record.lost, record.lost_long, record.marker,
                         record.aged)).lower()

    def test_no_internal_component_name_reaches_the_sentence(self):
        for source in live.SOURCE_MEANING:
            with self.subTest(source=source):
                silent, = live.source_sight((self.reading(source),), {}, at=999.0)
                aged, = live.source_sight(
                    (self.reading(source, ok=True, value={}, taken_at=0.0),), {}, at=999.0)
                for record in (silent, aged):
                    for internal in ("collector", "source", "host:", "snapshot", "compose", "json"):
                        self.assertNotIn(internal, self.prose(record),
                                         f"{source} leaked {internal!r} into prose")

    def test_the_noun_names_the_effect_and_never_the_id(self):
        sight, = live.source_sight((self.reading("mystery"),), {}, at=999.0)
        self.assertEqual(sight.noun, live.UNKNOWN_SOURCE["label"])
        self.assertNotIn("mystery", self.prose(sight),
                         "an unknown source was named by its key instead of its effect")

    def test_the_technical_reason_survives_for_whoever_has_to_debug_it(self):
        sight, = live.source_sight((self.reading(),), {}, at=999.0)
        self.assertEqual(sight.detail, "the host collector has not run yet")

    def test_a_source_silent_since_before_the_grace_is_not_reported_as_lost(self):
        """Every launch opened with one; a complaint that always fires is one nobody reads."""
        r = (self.reading(),)
        self.assertFalse(live.source_sight(r, {}, at=0.0, since=0.0)[0].degraded,
                         "the board declared itself broken seconds after starting")
        self.assertEqual([s for s in live.source_sight(r, {}, at=24.9, since=0.0) if s.degraded],
                         [])
        self.assertEqual(len([s for s in live.source_sight(r, {}, at=26.0, since=0.0)
                              if s.degraded]), 1,
                         "grace never ends: a dead collector would go unreported forever")

    def test_the_reason_is_carried_through_the_grace_that_suppresses_it(self):
        """A modal opened in the first seconds of a launch still has something true to say."""
        held, = live.source_sight((self.reading(),), {}, at=0.0, since=0.0)
        self.assertEqual(held.state, "ok")
        self.assertEqual(held.detail, "the host collector has not run yet")

    def test_the_proxy_gets_no_grace_because_it_is_reachable_from_the_first_frame(self):
        """The grace is for the source that rides a slow cycle, not an excuse for every silence."""
        r = (self.reading("proxy", error="no report yet"),)
        self.assertEqual(live.source_sight(r, {}, at=0.0, since=0.0)[0].state, "silent")

    def test_a_silent_source_is_never_reported_as_a_missing_field(self):
        """One gap, one voice: `not answering` and `answered without X` are different sentences."""
        sight, = live.source_sight((self.reading(),), {"host": ["inflight"]}, at=999.0)
        self.assertEqual(sight.state, "silent")
        self.assertEqual(sight.missing, (), "the modal would have described one outage twice")

    def test_the_live_board_hands_its_own_start_to_the_grace(self):
        """The grace is measured from when this board began polling, not from the epoch.

        A board that passed `since=None` would report every container source as lost for the whole
        of its first cycle, which is the startup alarm this field exists to prevent; a board that
        passed the reading's own timestamp would never expire the grace at all.
        """
        board = live.LiveBoard((), clock=lambda: 5.0)
        board.apply(Reading(source="host", ok=False, error="the host collector has not run yet"))
        held, = board.sight(5.0)
        self.assertEqual(held.state, "ok", "a board that forgot its own start alarms at once")
        later, = board.sight(5.0 + live.SOURCE_MEANING["host"]["grace"] + 1)
        self.assertEqual(later.state, "silent", "the grace was a mute button, not a window")
class AlarmDurationsUseTheOneLadder(unittest.TestCase):
    """`held 270.2703822040057` was printed at an operator, and the number had no unit at all."""

    def test_the_modal_formats_the_time_a_condition_has_held(self):
        import dataclasses

        from board import cards as board_mod
        from board import views as views_mod
        from ui.app.overlay import UIState

        model = dashboard.DashboardModel(pool=dashboard.PoolFacts(budget=1, reserved=1),
                                              lanes={}, alarms=(
                dashboard.Alarm(alarm_id="pool-nearly-full", severity="warn", first_seen=0.0,
                                label="in-flight pool", text="91% reserved"),),)
        rows = views_mod.build_views(None)["alarms"].rows(
            dataclasses.replace(board_mod.props_from_fixtures(),
                                alarms=board_mod.alarm_rows(model, at=270.5)), model, UIState())
        text = " ".join(line for line, _ink in rows)
        self.assertIn("held 4m30s", text)
        self.assertNotRegex(text, r"\d\.\d{4,}", "a raw float reached the modal again")

    def test_the_internal_reason_is_a_separate_line_under_the_input_it_explains(self):
        """The card states a loss in operator words; the modal adds the mechanism.

        Retargeted when sight left the alarm list: the reason a source did not answer comes from the
        poll, so it belongs to the record that carries the poll's outcome, and the line above it
        stays the sentence a person reading the board can act on.
        """
        import dataclasses

        from board import cards as board_mod
        from board import views as views_mod
        from ui.app.overlay import UIState

        sight = (dashboard.SourceSight(
            source="host", state="silent", noun="stack status", lost="no container status",
            marker="no data", detail="the host collector has not run yet",
            lost_long="containers, the session URL and the service checks are all read on the "
                      "host, and none of it has arrived"),)
        rows = views_mod.build_views(None)["alarms"].rows(
            dataclasses.replace(board_mod.props_from_fixtures(), sight=sight), None, UIState())
        text = [line for line, _ink in rows]
        body = next(line for line in text if "read on the host" in line)
        self.assertNotIn("collector", body, "the internal reason is still on the main line")
        self.assertIn("technical: the host collector has not run yet",
                      text[text.index(body) + 1], "the reason never reached the modal")


class TheBoardFoldsALivePayload(unittest.TestCase):
    def setUp(self):
        # A fixture that is read once per test and then mutilated by it must not be shared.
        self._report = json.loads(
            (FIXTURES / "proxy_report_captured.json").read_text(encoding="utf-8"))

    def report(self):
        return json.loads(json.dumps(self._report))

    def test_the_first_report_is_a_layout_because_the_table_appears(self):
        board = live.LiveBoard(())
        effect = board.apply(Reading(source="proxy", ok=True, value=self.report()))
        self.assertEqual(effect, "layout")
        self.assertEqual(board.model.active_count, 2)
        self.assertGreater(board.model.pool.budget, 0)

    def test_the_same_report_twice_asks_for_no_paint_at_all(self):
        """The idle board must be quiet in bytes, not merely in ink.

        An unchanged poll that still returns a paint would repaint a full frame every second
        forever, and the whole argument for a message loop over a timer is that nothing happens
        when nothing has happened.
        """
        board = live.LiveBoard(())
        board.apply(Reading(source="proxy", ok=True, value=self.report()))
        self.assertEqual(board.apply(Reading(source="proxy", ok=True, value=self.report())), "none")

    def test_a_report_that_loses_its_table_is_recorded_rather_than_shown_idle(self):
        board = live.LiveBoard(())
        board.apply(Reading(source="proxy", ok=True, value=self.report()))
        doc = self.report()
        del doc["inflight"]
        board.apply(Reading(source="proxy", ok=True, value=doc))
        proxy, = [s for s in board.model.sight if s.source == "proxy"]
        self.assertIn("inflight", proxy.missing)
        self.assertTrue(proxy.degraded)
        self.assertEqual(board.model.active_count, 2, "the last known rows stay")

    def test_a_dead_proxy_marks_the_board_rather_than_the_workload(self):
        """The figures it last gave stay on screen, and the board says they are no longer live."""
        board = live.LiveBoard(())
        board.apply(Reading(source="proxy", ok=True, value=self.report()))
        effect = board.apply(Reading(source="proxy", ok=False, error="connection refused"))
        self.assertEqual(effect, "paint")
        self.assertEqual(board.model.active_count, 2, "the facts outlive the source that gave them")
        proxy, = [s for s in board.model.sight if s.source == "proxy"]
        self.assertEqual((proxy.state, proxy.detail), ("silent", "connection refused"))

    def test_a_lost_input_never_reaches_the_alarm_list(self):
        """The count on the ALARMS card is the operator's trouble, and nothing else.

        A board that alarms on its own wiring teaches the operator that `ALARMS 3` can mean "your
        allowance is gone" or "the network hiccuped", which is a number nobody can act on. Both
        halves are asserted from one fold: a proxy that died mid-session, and a rule that genuinely
        holds.
        """
        board = live.LiveBoard(())
        report = self.report()
        board.apply(Reading(source="proxy", ok=True, value=report))
        board.apply(Reading(source="proxy", ok=False, error="connection refused"))
        self.assertEqual([a.alarm_id for a in board.model.alarms if "source" in a.alarm_id
                          or "stale" in a.alarm_id or "missing" in a.alarm_id], [],
                         f"sight leaked into alarms: {[a.alarm_id for a in board.model.alarms]}")
        self.assertTrue([s for s in board.model.sight if s.degraded],
                        "and the board stopped recording what it cannot see")

    def test_a_policy_drift_reply_reaches_the_alarm_the_operator_acts_on(self):
        doc = self.report()
        doc["recovery"] = {"drift": True, "reason": "kimi config moved"}
        board = live.LiveBoard(())
        board.apply(Reading(source="proxy", ok=True, value=doc))
        self.assertIn("policy-drift", {a.alarm_id for a in board.model.alarms})


class TheCalmAgesComeFromTheWatch(unittest.TestCase):
    """When each empty stretch began, as this board observed it.

    Both ages used to arrive from the mock props -- `CALM_QUIET = "41m"` reached the screen on a
    live board too, printed beside requests the fold had itself counted idle. Nothing in a proxy
    reply states when a list *stopped* having things in it, so the figure cannot be read from a
    payload: it belongs to the fold, which is the only place holding both sides of the transition.

    Each test drives a board on its own clock, because the claim under test is about instants.
    """

    def setUp(self):
        # A fixture that is read once per test and then mutilated by it must not be shared.
        self._report = json.loads(
            (FIXTURES / "proxy_report_captured.json").read_text(encoding="utf-8"))
        self.at = [100.0]

    def report(self, **over):
        doc = json.loads(json.dumps(self._report))
        doc.update(over)
        return doc

    def idle_report(self):
        """The same payload with an empty table, which is what "idle" arrives as.

        Emptying it is not a matter of deleting the `inflight` block: a source that omits a section
        is not retracting its last answer, so the rows stay and only an answer that says *none*
        clears them.
        """
        return self.report(inflight={"count": 0, "waiting": 0, "requests": []})

    def board(self):
        return live.LiveBoard((), clock=lambda: self.at[0])

    @staticmethod
    def ages(model):
        return (model.alarms_quiet_at, model.requests_idle_at)

    def test_a_board_that_has_not_heard_yet_claims_no_age(self):
        """The first frame is the state this whole fixture exists to get right.

        Before any reading lands, `alarms` and `requests` are both empty because nothing was ever
        asked -- which is exactly the shape of a genuinely quiet stack, and the reason neither clock
        may start on an absence of facts.
        """
        board = self.board()
        self.assertEqual(self.ages(board.model), (None, None))
        board.apply(Reading(source="proxy", ok=False, error="connection refused"))
        self.assertEqual(self.ages(board.model), (None, None),
                         "a poll that did not answer was folded as an empty stack")

    def test_the_first_answer_starts_both_clocks_on_an_empty_board(self):
        board = self.board()
        board.apply(Reading(source="proxy", ok=True, value=self.idle_report()))
        self.assertEqual(self.ages(board.model), (100.0, 100.0))

    def test_a_busy_table_has_no_idle_age_while_the_alarm_list_stays_quiet(self):
        """The two clocks measure different lists, and one going busy says nothing about the
        other."""
        board = self.board()
        board.apply(Reading(source="proxy", ok=True, value=self.report()))
        self.assertEqual(self.ages(board.model), (100.0, None))

    def test_the_idle_clock_restarts_after_the_lanes_go_busy(self):
        board = self.board()
        board.apply(Reading(source="proxy", ok=True, value=self.idle_report()))
        self.at[0] = 200.0
        board.apply(Reading(source="proxy", ok=True, value=self.report()))
        self.assertIsNone(board.model.requests_idle_at,
                         "a running request did not stop the idle age")
        self.assertEqual(board.model.alarms_quiet_at, 100.0,
                         "a busy lane is not a loud alarm list")
        self.at[0] = 300.0
        board.apply(Reading(source="proxy", ok=True, value=self.idle_report()))
        self.assertEqual(board.model.requests_idle_at, 300.0,
                         "the second quiet stretch counted from the first")

    def test_an_unchanged_poll_does_not_reset_the_age(self):
        """The age has to grow while nothing happens, or the row measures the poll interval.

        The board polls once a second; a fold that re-stamped the instant would leave every card
        reading "idle for 0s" forever, which is the failure a frozen screen would show as success.
        """
        board = self.board()
        board.apply(Reading(source="proxy", ok=True, value=self.idle_report()))
        self.at[0] = 400.0
        board.apply(Reading(source="proxy", ok=True, value=self.idle_report()))
        self.assertEqual(self.ages(board.model), (100.0, 100.0))

    def test_a_firing_alarm_stops_the_calm_clock(self):
        """No card may age a calm its own rows contradict, in either direction.

        The full allowance is the cheapest way to raise a real alarm from a real payload, and the
        falsifiable half is the same fold without it: the clock starts, then stops, and would have
        to be seen not to restart on its own.
        """
        board = self.board()
        board.apply(Reading(source="proxy", ok=True, value=self.idle_report()))
        self.assertEqual(board.model.alarms_quiet_at, 100.0)
        busy = self.report()
        gate = busy["counters"][next(iter(busy["counters"]))]
        gate["reserved_context"] = gate["context_budget"]
        self.at[0] = 150.0
        board.apply(Reading(source="proxy", ok=True, value=busy))
        self.assertIn("pool-almost-gone", {a.alarm_id for a in board.model.alarms})
        self.assertIsNone(board.model.alarms_quiet_at)


class EventsAreTransitions(unittest.TestCase):
    def test_nothing_changed_produces_no_ticker_line(self):
        model = model_with(1000)
        self.assertEqual(live.events_from(model, model, at=1.0), (),
                         "a continuation is not an event")

    def test_a_service_transition_is_an_event_and_its_steady_state_is_not(self):
        before = model_with(0, services=(dashboard.ServiceFacts("kimi-agent", "ok"),))
        after = model_with(0, services=(dashboard.ServiceFacts("kimi-agent", "failed"),))
        events = live.events_from(before, after, at=4.0)
        self.assertEqual([(e.kind, e.severity) for e in events], [("service", "alarm")])
        self.assertIn("ok -> failed", events[0].text)
        self.assertEqual(live.events_from(after, after, at=5.0), ())


class FakeSource(Source):
    """A source whose answer is whatever the test says.

    Subclasses the real thing rather than duck-typing it, because `next_delay` -- the backoff a
    failing source is expected to apply -- is the behaviour two of these tests are about, and
    restating it here would have them check a copy instead of the mechanism.
    """

    reason = "test only"
    _serial = 0

    def __init__(self, value=None, ok=True):
        FakeSource._serial += 1
        # Distinct names, because SourceLoop keys its schedule and its failure count by name and
        # two sources called "fake" would share one backoff.
        self.name = f"fake-{FakeSource._serial}"
        self.value = value
        self.ok = ok
        self.asks = 0
        super().__init__()

    def read(self):
        self.asks += 1
        if self.ok:
            return Reading(source=self.name, ok=True, value=self.value)
        return Reading(source=self.name, ok=False, error="refused")


class FakeTerminal:
    """A `wait` that replays scripted messages and records the deadline it was given."""

    def __init__(self, script=()):
        self.script = list(script)
        self.timeouts = []

    def __call__(self, timeout=None):
        self.timeouts.append(timeout)
        return self.script.pop(0) if self.script else None


class ThePollerWakesWhenSourcesSaidTheyWould(unittest.TestCase):
    def board(self, *sources):
        return live.LiveBoard(sources, clock=lambda: 0.0)

    def test_a_source_at_its_deadline_produces_a_reading(self):
        source = FakeSource({"counters": {}, "lanes": {}})
        poller = live.Poller(self.board(source), FakeTerminal(), clock=lambda: 0.0)
        message = poller()
        self.assertIsNotNone(message, "a due source woke nothing")
        self.assertEqual(source.asks, 1)

    def test_a_terminal_wake_up_is_carried_before_any_poll(self):
        from ui.shell.loop import Keypress

        source = FakeSource({})
        terminal = FakeTerminal([Keypress(text="r")])
        poller = live.Poller(self.board(source), terminal, clock=lambda: 0.0)
        self.assertIsInstance(poller(), Keypress)
        self.assertEqual(source.asks, 0, "a keypress must not also cost a poll")

    def test_the_deadline_asked_of_the_terminal_is_the_sources_own(self):
        source = FakeSource({})
        source.interval = 4.0
        terminal = FakeTerminal()
        clock = {"t": 0.0}
        poller = live.Poller(self.board(source), terminal, clock=lambda: clock["t"])
        poller()
        self.assertEqual(terminal.timeouts[0], 0.0, "the first poll is due immediately")
        clock["t"] = 1.0
        poller()
        self.assertEqual(terminal.timeouts[-1], 3.0,
                         "the wait must be exactly what is left, not a fixed tick")

    def test_a_source_that_keeps_failing_is_asked_less_not_more(self):
        source = FakeSource(ok=False)
        poller = live.Poller(self.board(source), FakeTerminal(), clock=lambda: 0.0)
        poller()
        self.assertEqual(source.asks, 1)
        self.assertGreater(poller.next_wait(), 0.0,
                           "a refused source came back on the same cadence")

    def test_a_queued_reading_is_handed_over_without_asking_again(self):
        """Everything due is polled in one pass, then delivered one message at a time.

        The pass is what makes the second source's `asks` reach one before its reading is handed
        over; the point of the queue is that the *next* wake-up costs nothing, so a source that
        answers in milliseconds still gets exactly one request per interval.
        """
        first, second = FakeSource({}), FakeSource({})
        poller = live.Poller(self.board(first, second), FakeTerminal(), clock=lambda: 0.0)
        poller()
        self.assertEqual(poller.next_wait(), 0.0, "a queued reading must not cost a full interval")
        self.assertEqual((first.asks, second.asks), (1, 1), "one pass polled both")
        poller()
        self.assertEqual((first.asks, second.asks), (1, 1), "the queue was drained, not re-asked")


class TheSessionFoldsAlongsideTheProxy(unittest.TestCase):
    """Two sources, one model, and neither fold erasing the other.

    This is the case a per-source test cannot reach: the proxy poll arrives second and would
    overwrite the header if `merge_facts` rebuilt the whole model instead of the fields it owns.
    """

    def report(self):
        return json.loads(json.dumps({
            "counters": {}, "lanes": {}, "stats": {}, "image_eviction": {}, "recovery": {}}))

    def test_a_session_reading_lands_on_the_model(self):
        from ui.source.session import SessionSource

        source = SessionSource(lambda: BANNER, facts={"instance_id": "eda3f4",
                                                     "workspace": "/w", "agent_lane": "long"})
        board = live.LiveBoard((), clock=lambda: 5.0)
        board.apply(Reading(source="proxy", ok=True, value=self.report()))
        board.apply(Reading(source="session", ok=True, value=source.read().value))
        self.assertEqual(board.model.session.agent_lane, "long")
        self.assertEqual(board.model.session.token, BANNER.split("token=")[1].strip())
        self.assertIn("#token=", board.model.session.url)

    def test_the_proxy_poll_that_follows_does_not_erase_the_header(self):
        from ui.source.session import SessionSource

        facts = SessionSource(lambda: BANNER, facts={"instance_id": "i", "workspace": "/w",
                                                    "agent_lane": "long"}).read().value
        board = live.LiveBoard((), clock=lambda: 5.0)
        board.apply(Reading(source="session", ok=True, value=facts))
        board.apply(Reading(source="proxy", ok=True, value=self.report()))
        self.assertIsNotNone(board.model.session)
        self.assertEqual(board.model.session.agent_lane, "long")

    def test_an_unregistered_source_is_reported_not_swallowed(self):
        """A poll nobody folds for is still a poll, and the board says it read it incompletely."""
        board = live.LiveBoard((), clock=lambda: 5.0)
        board.apply(Reading(source="thermostat", ok=True, value={}))
        sight, = [s for s in board.model.sight if s.source == "thermostat"]
        self.assertTrue(sight.degraded,
                        "a source nobody folds for was accepted without saying so")
        self.assertIn("thermostat", ", ".join(sight.missing))
        self.assertEqual(sight.noun, live.UNKNOWN_SOURCE["label"],
                         "it was described by its key instead of by what the board lost")

    def test_a_source_the_board_has_no_card_for_marks_no_card(self):
        """`CARD_SOURCES` is a declaration, so an unlisted source cannot accuse an unrelated widget.

        The gap still reaches the ALARMS card and the modal, which is where a source nobody folds
        for belongs: stated once, on the card about the board's own condition.
        """
        import dataclasses

        from board import cards as board_mod
        from board import sight as sight_mod

        record = live.SourceSight(source="thermostat", state="ok", noun="board input",
                                  lost="board input incomplete", marker="partial",
                                  missing=("thermostat",))
        props = dataclasses.replace(board_mod.props_from_fixtures(), sight=(record,))
        for card_id in sight_mod.CARD_SOURCES:
            self.assertEqual(sight_mod.card_marker(props, card_id), "",
                             f"{card_id} blamed a source it never reads")
        self.assertIn("board input", sight_mod.card_line(props, 60))


class TheBoardSamplesItsOwnHistory(unittest.TestCase):
    """The two plots are the only part of the board that moves with elapsed time.

    No reply can contain a ten-minute curve -- `/healthz` answers what is true *now*, and the
    history is whatever the board remembered of the answers it has already had. These tests hold the
    clock, so the interval being asserted is the one named in the test and not the one the machine
    happened to take, and the boundary that matters (`SAMPLE_DT`, the width of one plotted column)
    is tested on both sides.
    """

    def setUp(self):
        self._report = json.loads((FIXTURES / "proxy_report_captured.json").read_text())
        self.now = {"t": 100.0}

    def board(self):
        return live.LiveBoard((), clock=lambda: self.now["t"])

    def report(self, **totals):
        """The captured bytes, with the registry's lifetime totals retold."""
        doc = json.loads(json.dumps(self._report))
        doc["inflight"]["totals"].update(totals)
        return doc

    def poll(self, board, doc):
        return board.apply(Reading(source="proxy", ok=True, value=doc))

    def test_the_first_reading_is_recorded_once(self):
        board = self.board()
        self.poll(board, self.report())
        self.assertEqual(len(board.model.samples), 1)
        sample = board.model.samples[0]
        self.assertEqual(sample.reserved, board.model.pool.reserved)
        self.assertEqual(sample.rate_used, board.model.pool.rate_used)
        # Nothing precedes it, so there is no interval to divide by: the first rate is `None`,
        # which the chart draws as blank. A zero here would be a reading of a quiet pool, and the
        # board has not observed one yet.
        self.assertIsNone(sample.tokens_per_second)

    def test_a_second_poll_inside_one_column_records_nothing_and_paints_nothing(self):
        """Sampling faster than the graph can show is the bug this cadence exists to refuse."""
        board = self.board()
        self.poll(board, self.report())
        self.now["t"] += dashboard.SAMPLE_DT - 0.001
        self.assertEqual(self.poll(board, self.report()), "none")
        self.assertEqual(len(board.model.samples), 1)

    def test_crossing_into_the_next_column_repaints_even_with_nothing_else_changed(self):
        """Time alone moves a plot, so a fold that answers `none` here would freeze the curve.

        This is the property the deleted twenty-second idle timer used to buy by force, and the
        reason the answer is `paint` rather than a repaint of everything: the counters did not move,
        one column's worth of history did.
        """
        board = self.board()
        self.poll(board, self.report())
        self.now["t"] += dashboard.SAMPLE_DT
        self.assertEqual(self.poll(board, self.report()), "paint")
        self.assertEqual(len(board.model.samples), 2)

    def test_the_speed_is_the_counter_differential_over_the_interval_that_elapsed(self):
        board = self.board()
        self.poll(board, self.report(output_tokens=0))
        self.now["t"] += 5.0
        self.poll(board, self.report(output_tokens=1000))
        self.assertAlmostEqual(board.model.samples[-1].tokens_per_second, 200.0)

    def test_a_counter_that_did_not_move_is_an_idle_interval_not_a_spurious_zero_speed(self):
        board = self.board()
        self.poll(board, self.report(output_tokens=1000))
        self.now["t"] += dashboard.SAMPLE_DT
        self.poll(board, self.report(output_tokens=1000))
        self.assertEqual(board.model.samples[-1].tokens_per_second, 0.0)

    def test_a_restarted_proxy_resets_the_baseline_rather_than_running_backwards(self):
        """The counter is cumulative and the process that owns it can die.

        Differencing without the clamp would report a collapse of 200 tokens per second for the
        interval, and the throughput plot would draw the largest spike of the session at the exact
        moment the least can be said.
        """
        board = self.board()
        self.poll(board, self.report(output_tokens=500_000))
        self.now["t"] += dashboard.SAMPLE_DT
        self.poll(board, self.report(output_tokens=10))
        self.assertEqual(board.model.samples[-1].tokens_per_second, 0.0)

    def test_a_plan_that_reports_no_tokens_leaves_the_rate_unmeasured(self):
        """A proxy predating the counter is not a pool that generated nothing.

        The captured fixture is that case -- it holds the four tallies the endpoint has always
        carried and none of the token pair -- so this asserts the plot's input stays `None` rather
        than collapsing into a flat zero line that looks like an idle session for ten minutes.
        """
        board = self.board()
        self.poll(board, self.report())
        self.now["t"] += dashboard.SAMPLE_DT
        self.poll(board, self.report())
        self.assertIsNone(board.model.samples[-1].tokens_per_second)
        self.assertIsNone(board.model.samples[-1].output_tokens)

    def nearly_full(self):
        """The captured bytes with the allowance 91% reserved, so a real rule holds.

        Derived from the fixture rather than invented, because the rule's threshold is a figure the
        proxy's own budget produces -- and a test that hand-built a `PoolFacts` would pass even if
        the fold stopped reading `reserved_context` altogether.
        """
        doc = self.report()
        doc["counters"]["context:nrp/Qwen3.8 Flash Next"]["reserved_context"] = 302_000
        return doc

    def test_the_age_of_an_alarm_survives_the_poll_that_repeats_it(self):
        """The regression the token tallies exposed.

        An outstanding alarm is re-derived on every poll, and if the merge rebuilds it from the
        cleared list the operator's `8s ago` column restarts at `0s ago` once a second -- and the
        changed tuple makes an unchanged board repaint forever. Both halves matter: this asserts the
        age holds *and* that the fold answers `none`.
        """
        board = self.board()
        self.poll(board, self.nearly_full())
        first = board.model.alarms[0].first_seen
        self.assertEqual(board.model.alarms[0].alarm_id, "pool-nearly-full")
        self.assertTrue(first)
        self.now["t"] += 30.0
        self.assertEqual(self.poll(board, self.nearly_full()), "paint")   # a column advanced
        self.now["t"] += 0.1
        self.assertEqual(self.poll(board, self.nearly_full()), "none")
        self.assertEqual(board.model.alarms[0].first_seen, first)

    def test_a_failed_poll_does_not_reset_the_age_of_a_condition_that_still_holds(self):
        """The bug the sight alarms used to carry, which outlived them.

        A poll that did not answer leaves the model alone -- so its alarms are re-derived from the
        model that is still true. Folding them into an empty list instead would have reset
        `first_seen` on every failed poll, which is the one figure the card's age column prints.
        """
        board = self.board()
        self.poll(board, self.nearly_full())
        first = board.model.alarms[0].first_seen
        self.now["t"] += 30.0
        board.apply(Reading(source="proxy", ok=False, error="connection refused"))
        self.assertEqual([a.alarm_id for a in board.model.alarms], ["pool-nearly-full"])
        self.assertEqual(board.model.alarms[0].first_seen, first,
                         "an outage restarted the clock on a condition the outage did not touch")
        # and the board's own blindness is stated where the operator can still see the figures age
        blind = [s for s in board.model.sight if s.degraded]
        self.assertEqual([(s.source, s.state) for s in blind], [("proxy", "silent")])

    def test_a_poll_that_did_not_answer_records_no_history(self):
        """Blank beats flat: continuing the trace through an outage claims the pool sat still."""
        board = self.board()
        self.poll(board, self.report())
        self.now["t"] += 60.0
        board.apply(Reading(source="proxy", ok=False, error="connection refused"))
        self.assertEqual(len(board.model.samples), 1)

    def test_a_source_that_reports_no_pool_figures_advances_no_plot(self):
        board = self.board()
        self.poll(board, self.report())
        self.now["t"] += 60.0
        board.apply(Reading(source="compose", ok=True, value=()))
        self.assertEqual(len(board.model.samples), 1)

    def test_the_history_is_bounded(self):
        """A board polled for eight hours holds one window, not every reading it has ever had."""
        board = self.board()
        self.poll(board, self.report())
        for _ in range(dashboard.SAMPLE_LIMIT * 3):
            self.now["t"] += dashboard.SAMPLE_DT
            self.poll(board, self.report())
        self.assertEqual(len(board.model.samples), dashboard.SAMPLE_LIMIT)
        self.assertEqual(board.model.samples[0].at, self.now["t"] - dashboard.SAMPLE_DT
                         * (dashboard.SAMPLE_LIMIT - 1))


if __name__ == "__main__":
    unittest.main()
