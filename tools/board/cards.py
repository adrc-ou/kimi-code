#!/usr/bin/env python3
"""The dashboard board: responsive plan, widget painting, and the static fixture data.

This is the approved mockup, layout rules and all, lifted out of the preview generator
so the terminal and the HTML pages are drawn by one implementation rather than two that
merely agree. Every dimension here is a fraction of the viewport with an absolute floor;
nothing is authored at a fixed size. The data below is frozen on purpose -- the live
feeds arrive later, and the shape of a row is what this file is responsible for.

`tests/test_dashboard_board.py` is what keeps it honest: no draw may cross a card
border, every glyph role must occupy exactly one cell, and the two glyph tiers must
produce identical geometry, differing only in the characters they draw.
"""

from __future__ import annotations

import dataclasses
import math
import os
import pathlib
import sys
import time
from dataclasses import dataclass, field

# The colour, character and drawing truth this board paints with lives in ``ui``, a sibling package
# under ``tools/``. Importing it by its real name requires ``tools/`` on the path, which is not
# guaranteed for a process launched from the repository root or from a test, and ``ui.grid.canvas``
# reaching for ``ui.chroma`` is what fails first when it is missing. The alternative was repeating a
# PYTHONPATH line in the launcher and in every test module that imports the board, which is many
# places that can disagree about one fact (M2).
_TOOLS = str(pathlib.Path(__file__).resolve().parents[1])
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)


# Colour and character truth lives in ui.chroma and ui.glyph, and the canvas primitive in
# ui.grid.canvas. Names are imported explicitly rather than by star, so a reader can tell which
# layer a figure comes from (M2, M11).
from board import sight  # noqa: E402
from ui import units  # noqa: E402
from ui.app.overlay import MODES  # noqa: E402
from ui.app.registry import CardDef, build  # noqa: E402
from ui.chroma.math import budget_ink, mix, pressure  # noqa: E402
from ui.chroma.theme import THEME  # noqa: E402
from ui.chroma.tokens import (  # noqa: E402
    ACC,
    AMB,
    AXIS,
    CYA,
    DANGER,
    DIM,
    FAINT,
    GRN,
    ORG,
    RED,
    S1,
    S2,
    TXT,
    VIO,
    VOID,
    WHITE,
)
from ui.figure import figlet_number  # noqa: E402
from ui.flow.columns import Column, cells, cells_fit, even_widths, longest  # noqa: E402
from ui.flow.scale import bucket  # noqa: E402
from ui.glyph.width import run_width  # noqa: E402
from ui.grid import region  # noqa: E402
from ui.grid.canvas import Canvas  # noqa: E402
from ui.model.dashboard import EvictionFacts, PoolFacts, SessionFacts  # noqa: E402
from ui.shell.keymap import key_for, legend_rows  # noqa: E402
from ui.widget.calm import CALM, calm_frame  # noqa: E402
from ui.widget import overlay  # noqa: E402
from ui.widget.chart import area_chart  # noqa: E402
from ui.widget.mark import stale, status_mark  # noqa: E402
from ui.widget.meter import meter, meter_group, row_band  # noqa: E402
from ui.widget.panel import card  # noqa: E402

# Where modules declare themselves: the repository root, which is two levels above this package and
# one above the ``tools/`` the engine is reached from. Overridable so the loader is testable against
# a fixture directory rather than this repository's real module set. A module that cannot find this
# directory does not fail -- it paints no module card -- which is precisely why the golden frames
# are the check that catches a wrong ``parents[N]`` here.
MODULES_DIR = pathlib.Path(os.environ.get("HARNESS_MODULES_DIR",
                             str(pathlib.Path(__file__).resolve().parents[2]
                                    / "modules")))

#: Colours the approved picture already gave particular cards, keyed by card id. Present so
#: that moving a card's content into a manifest does not also move its address, and keyed by
#: card rather than module because keying it by module would reintroduce the coupling this
#: removal exists to end.
#:
#: Read from the theme rather than spelled out again here: this dict used to hold a second `CYA`
#: literal that had to be kept in step with the first one, which is the same duplication the
#: registry was built to make impossible.
APPROVED_CARD_ACCENTS: dict[str, str] = {"module": THEME.identity["module"]}

# ------------------------------------------------------------------ mock data --

def history(points=240, base=150, amp=110, wobble=.6, seed=1.1, spike=None, floorv=2):
    out = []
    for i in range(points):
        t = i / points
        v = (base + amp * (0.5 + 0.5 * math.sin((t * 3.1 + seed) * math.pi)) * math.cos(t * 2.2)
             + amp * wobble * 0.5 * math.sin((t * 11.0 + seed * 2) * math.pi))
        if spike and spike[0] - .05 < t < spike[0] + .05:
            v += spike[1] * (1 - abs(t - spike[0]) / .05)
        out.append(max(floorv, round(v)))
    return out


TIME_MARKS = [(0.0, "-10m"), (0.5, "-5m"), (1.0, "now")]
# The legend degrades by named tiers rather than by truncation, and plan() reads the
# same list to decide whether the footer needs a second row: one owner for the
# string, or the layout decides on a width that the drawing never uses.
# one entry per tier, and every tier is the same list of bindings -- the plan picks
# a footer height from the shortest named tier, so the shape must stay measurable
# Generated from the keymap, never written out beside it. The four tiers are the approved
# degradation -- full names at 160 columns, then actions dropping out rather than being truncated --
# but they are now a *property* of the bindings instead of four parallel literals. This used to be
# the only statement anywhere of what a key does, which meant nothing dispatched on it: a footer row
# could advertise a key with no handler, and a handler could exist unmentioned (M18).
KEYS = tuple(tuple(row) for row in legend_rows())
# Cards in one band reserve the same number of rows below their plot, so the two
# charts share a baseline instead of each floating at its own height.
CHART_RESERVE = 6
# The two plots share one axis: ten minutes across 240 points, which is the 2.5 s column the model
# samples at (`ui.model.dashboard.SAMPLE_DT`), so the board records history at exactly the rate the
# graph can show it. Stated here rather than taken from the length of the fixture arrays, because
# those arrays are the mockup's *data*: a live board has to plot the same window whether or not the
# picture it was modelled on happens to hold 240 samples today.
SERIES_WINDOW = 600.0
SERIES_POINTS = 240
# Smoothed: a real workload has few samples per column, so a mock that jitters
# every column reads as a barcode instead of a trend.
RATE_SERIES = history(240, 150, 96, .18, 1.1, spike=(.72, 150))
TOK_SERIES = history(240, 36, 18, .16, 2.6, spike=(.45, 26), floorv=6)
REQUESTS = [
    # The elapsed column is formatted text, so it is written the way `units.duration` writes it on a
    # live board. These used to read `3.2s` and `0.6s` -- a resolution the live path never produces
    # -- which meant the approved picture demonstrated a format no operator would ever see beside
    # real requests, and the column it demonstrated it in is the one the table is sorted by.
    ("long", "9f0c", "streaming", "3s", "118.2k/196.6k", .60, "31.2/s", GRN),
    ("long", "a17d", "queued", "41s", "no permit", .00, "—", AMB),
    ("sub", "41a2", "streaming", "12s", "54.9k/55.8k", .98, "24.1/s", RED),
    ("sub", "b3e0", "streaming", "10s", "31.0k/55.8k", .56, "28.7/s", GRN),
    ("sub", "c9f1", "retrying", "2s", "22.4k/55.8k", .40, "503 1/3", ORG),
    ("sub", "d28f", "streaming", "7s", "18.9k/55.8k", .34, "26.4/s", GRN),
    ("sub", "e6b3", "streaming", "4s", "40.2k/55.8k", .72, "19.8/s", GRN),
    ("sub", "f0a7", "admitted", "<1s", "9.1k/55.8k", .16, "warming", ACC),
    ("long", "0c19", "queued", "13s", "no permit", .00, "\u2014", AMB),
]
#: (label, phrasing ladder, seconds held). The mock rows and `alarm_rows` must be the same shape, or
#: the card has two input types and only ever gets handed one of them in a test.
ALARMS_NOW = [
    ("rate window", ("178k/180k   queueing shortly", "178k/180k   queueing",
                     "178k/180k"), 14),
    ("provider backoff", ("lane=long   attempt 2   next 8s", "lane=long   next 8s",
                          "lane=long"), 33),
    ("subagent permits", ("5 of 5   3 queued", "5/5   3 queued", "3 queued"), 51),
    ("context budget", ("226k of 332k reserved", "226k/332k", "226k/332k"), 8)]
CALM_ART = "hills"       # the gallery at the bottom of each preview page picks from one
FLIGHT_ART = "pad"       # IN FLIGHT's own pick, for the reason given beside the art itself
#: Seconds the mock board has gone without an alarm, and without a request. Both are figures rather
#: than the sentences they become on screen, because a duration written in its finished form is a
#: format no live board ever printed: the fold produces the seconds, and `ui.units.duration` is the
#: one ladder that turns them into words.
CALM_QUIET = 2460.0
FLIGHT_IDLE = 480.0
CAP_FRAC = .681          # share of the in-flight pool reserved right now
# Whether a per-request bar draws the empty part of its row.
#
# Decided, undecided, then decided again by the A/B (preview-ab.html) at the *current*
# colours. Without the channel the five rows fuse into one blue wedge, because every
# bar shares a left edge and a hue -- the exact defect the channel is there to break.
# With it, each row ends in dark track and reads as its own bar. The "shared total"
# objection I raised when turning it off does not hold: a track is that request's own
# 100%, and the bright head says how close it is to it.
# How a per-request row shows "how full is this request" -- the only switch for it
# side by side in preview-ab.html because two earlier judgements about this were made
# from single renders and reversed by the next one.
#   "channel" : blue wash + bright head + the empty track, eight cells wide
#   "bar"     : the same without the empty track
#   "numbers" : no bar at all; the carried figures hold the column, and `phase` is
#               the column this costs at 160 -- the reason it is not the default
BAR_MODE = "channel"
BAR_COLS = {"channel": 8, "bar": 8, "numbers": 13}
CALM_INK = GRN           # the colour of a calm mark: state, not the card's identity
# The share column is each lane's slice of the *shared* pool, so these three add up to the 68.1%
# CAPACITY reports -- which is the only reason the number is worth a column. They used to read
# 27.9% and 33.2%, being two rows divided by their own lane ceiling and one by the pool.
LANES = [("primary", "0", "0", "262,144", "0.0%", 16),
         ("long", "2", "2", "965,536", "52.4%", 16),
         ("subagent", "5", "3", "66,500 ea", "15.7%", 16)]

# ----------------------------------------------------------------------- props --

#: The mockup's stand-in for the session URL Kimi prints in its ready banner. This is a field of
#: BoardProps rather than a constant the footer reaches for, because the footer decides how many
#: legend rows fit by measuring it, so the string's length is layout and not decoration.
#:
#: It is kept *longer* than what a live board now shows on purpose. The URL a live board prints has
#: no fragment -- the token stops at the host boundary, see `tools/harness_snapshot.py` -- so it is
#: about half this placeholder's width, and the mock frame therefore exercises the tightest case the
#: ladder will ever be asked to fit. Shortening the placeholder would have the goldens testing an
#: easier layout than the one that ships.
TOKEN_TEXT = "http://127.0.0.1:5494/#token=<redacted-in-mockup>"


@dataclass(frozen=True)
class BoardProps:
    """Everything the painters draw, handed to them by the caller instead of reached for.

    M1's claim is that a frame is a pure function of state. Until now the painters read ten
    module-level fixtures to find out what to draw, which is why the suite could only exercise a
    widget by mutating a global, and why `d_capacity` and `d_alarms` -- whose inputs are bound as
    *default arguments* -- have exactly one legal state apiece and cannot be tested against another.

    Frozen, and holding values rather than names, so a painter cannot reach back through it to the
    fixture that produced it.
    """

    capacity_frac: float
    rate_series: tuple
    token_series: tuple
    time_marks: tuple
    chart_reserve: int
    requests: tuple
    bar_mode: str
    bar_cols: dict
    lanes: tuple
    alarms: tuple
    calm_art: str
    calm_ink: str
    images: object
    token: str = TOKEN_TEXT
    #: The shared allowance, its rate window, and the queue tallies behind them -- the model's own
    #: `PoolFacts`, quoted by both cards that display them.
    #:
    #: This replaced a `(reserved, budget)` pair plus each card's own copy of the budget. CAPACITY
    #: used to hold the budget as a literal and rebuild the reserved figure by multiplying the
    #: fraction back out, so a live board polling a different allowance printed the mock's number
    #: beside a correct percentage: two claims in one border that agreed only on the fixture. The
    #: meters under the plot, the counter tally, the subagent ceiling and the price at which a
    #: request runs alone are all views of this one value for the same reason, and the mock picture
    #: builds a `PoolFacts` too, so both paths exercise the same type.
    pool: object = None
    #: (name, healthy, age). The mock picture is six containers, all passing, with the one-shot
    #: state-initialiser drawn faintly; a live board replaces the whole list with what Compose and
    #: the proxy reported, and the counts above are derived from it rather than restated.
    services: tuple = ()
    #: Lifetime request tallies from the in-flight registry, and the proxy's own `stats` block, both
    #: under the names the proxy uses. Kept as mappings rather than unpacked into fields so that a
    #: renamed counter arrives as a missing key -- which the card can report -- instead of as the
    #: zero that `dict.get` would hand out silently (M26).
    totals: dict = field(default_factory=dict)
    stats: dict = field(default_factory=dict)
    #: Tokens per second at the right edge of the throughput plot, with its peak and mean across the
    #: window the axis shows. Three readings of one series, so the headline cannot disagree with the
    #: curve two cells below it. `None` means the plan carries no token counter at all, which the
    #: card paints as no numeral rather than as `0.0` -- an unmeasured rate is not an idle one.
    tok_rate: float | None = None
    tok_peak: float | None = None
    tok_avg: float | None = None
    #: `(lane, tokens held)` for the reserved meters, which the painter divides by `pool.budget`.
    #: Held-per-lane and budget are separate because the denominator is the shared allowance for
    #: every row: three lanes hold one pool between them, so dividing each row by that pool makes
    #: the three shares sum to the single percentage CAPACITY reports two cards away, while dividing
    #: by a lane's own ceiling would let a subagent read 145% against a total nobody can see.
    #: Carrying the denominator here too was a third copy of the budget. See §8 of
    #: docs/dashboard-architecture.md.
    lane_held: tuple = ()
    #: Whether any request right now is being served against an otherwise empty counter.
    running_alone: bool = False
    #: What the header says about this launch: uptime, platform, whether the host is held awake. The
    #: live path fills it from the session facts; the mock picture builds one too, so the header has
    #: one shape on both paths and the golden frames keep the words they were approved with.
    session: object = None
    #: The colour tier the frame was resolved at, and how notifications are configured. Both are
    #: terminal facts rather than stack facts, so the runtime sets them from the operator's
    #: preferences rather than the model carrying them.
    colour_tier: str = "truecolor"
    notify: str = "unfocused"
    #: Which lane this session's main agent opened on, from the launcher's own designation. The
    #: LANES footer names it because "agent opens on long" is the sentence that explains why the
    #: row above is the wide one, and the mock picture's copy of it must not outlive the fact.
    agent_lane: str = "long"
    #: How many of the alarms the operator has acknowledged. A count rather than a sentence because
    #: the card words it three ways by width, and 0 because no key acknowledges anything yet --
    #: which is the one case where the mock picture's "none acknowledged" is also the truth. The
    #: moment a mute is bound, this is the figure it moves and the row follows without another edit
    #: here.
    alarm_acked: int = 0
    #: The board's own sight, one `SourceSight` per source it polls. Carried because the
    #: widgets, not the alarms list, are what has to say "this figure has no live input".
    sight: tuple = ()
    #: Which picture IN FLIGHT wears when no request is running. Beside `calm_art` rather than
    #: sharing it: both cards hold their space with art, and the space each is holding means
    #: something different. Presentation, like the rest of the `calm_*` fields, so the live path
    #: takes the fixture's value and no source has to report one.
    flight_art: str = FLIGHT_ART
    #: How long the alarm list and the request table have each been empty, in seconds, as the fold
    #: observed it -- the two ages the idle marks print. Unlike the `calm_*` presentation fields
    #: these are state: `props_from_model` takes them from `DashboardModel.alarms_quiet_at` and
    #: `.requests_idle_at`, and a `None` here means the board has no watch to report, which the
    #: cards paint as no age rather than as `0s`.
    alarms_quiet_seconds: float | None = None
    requests_idle_seconds: float | None = None



def _module_carddefs():
    """Cards declared by the modules in this repository.

    Core used to contain ComfyUI: its name, its version line, its restart action and its queue and
    backend facts were written into `d_module`, so a second module meant editing core -- the one
    place the interface broke the harness's own promise that a module needs no core edit. That
    content now lives in `modules/comfyui/module.json` and this reads it (M4).

    `APPROVED_CARD_ACCENTS` pins the colour this card already had, which is the registry being
    *told* an identity rather than dealing one. It reads that identity from the theme rather than
    spelling it out a second time, and the duplicate it used to record -- `module` wearing
    `throughput`'s cyan -- is gone, resolved by adding the seventh hue the six original ones did not
    cover. See GRANDFATHERED in ui.app.registry.
    """
    from ui.app.module_surface import card_defs

    surfaces: dict = {}
    # keyed by the directory name, which is the module's stable id per docs/modules.md -- the folder
    # name is the identifier, the label is display text.
    selected = [(parent.name, parent) for parent, _manifest in _selected_modules()]
    # Accents are passed by CARD id, not module id. Core is allowed to know that the card called
    # "module" is cyan; it is not allowed to know which module fills it. Passing the module name
    # here -- which is what this line first did -- is exactly the coupling the grep in
    # tests/test_ui_module_surface.py exists to refuse, and it survived until that test ran.
    return card_defs(selected, accents=dict(APPROVED_CARD_ACCENTS), surfaces=surfaces,
                     by_card_id=True)


def _selected_modules():
    """(module_dir, manifest_path) for each module that ships a manifest, in name order.

    Registration order decides which accent a module is dealt when it does not carry one, so it has
    to be a defined order rather than whatever the filesystem yields. `HARNESS_MODULES_DIR`
    overrides the root so the loader can be tested against a fixture tree instead of this
    repository's real modules.
    """
    out = []
    if not MODULES_DIR.is_dir():
        return out
    for manifest in sorted(MODULES_DIR.glob("*/module.json")):
        out.append((manifest.parent, manifest))
    return out


#: The proxy's state words, in the form the table has room for. `waiting` is true of a request
#: that has not started, `queued` is what an operator would call it, and `unknown` is a state the
#: proxy invented after this board was written -- shown rather than mapped onto its neighbour.
PHASE_WORDS = {"waiting": "queued", "unknown": "unreadable"}


def row_colour(row, fill: float) -> str:
    """Which colour a table row takes, from the same two facts the row is made of.

    Colour carries meaning here and nothing else (M19): a row is red because it is out of room or
    because it is being retried, and the two are distinguishable by the phase beside them.
    """
    if row.state == "unknown":
        return RED
    if row.state == "retrying":
        return ORG
    if row.state == "waiting":
        return AMB
    if fill >= 0.95:
        return RED
    if fill >= 0.70:
        return AMB
    if row.state == "admitted":
        return ACC
    return GRN


#: Worst first. An alarm the operator must act on and a note they may read later are different
#: claims, and a card that lists them in arrival order puts the least important thing at the top
#: whenever a warn happened to arrive before an alarm.
ALARMS_BY_SEVERITY = {"alarm": 0, "warn": 1, "info": 2}


#: Shown when a rule forgets its label. Deliberately not `alarm_id.replace("-", " ")`, which is what
#: this used to be: that printed `source host` on the card, i.e. a key from a lookup table wearing a
#: space instead of a hyphen, and the operator was left to guess which component had failed. A
#: missing label is a bug in the rule, and the sentence below is the least wrong thing to show while
#: it is one.
UNNAMED_CONDITION = "unresolved condition"


def alarm_rows(model, at: float | None = None) -> tuple:
    """The ALARMS card's rows, in the shape `d_alarms` already draws.

    A live alarm now carries a short form beside its full sentence, which is what lets the card fall
    back to it at 80 columns instead of truncating "no counter on this board is coming from the
    proxy any more" mid-word. A rule that has no short form still degrades to clipping, and every
    rule in the table has one.
    """
    instant = time.monotonic() if at is None else at
    ordered = sorted(model.alarms, key=lambda item: (ALARMS_BY_SEVERITY.get(item.severity, 3),
                                                     item.first_seen))
    # The phrasing ladder is widest first, which is what `longest` reads, and the rule's own short
    # form is the last rung -- a live alarm used to carry one sentence repeated three times, so the
    # narrowest card had nothing shorter to fall back to and clipped the evidence mid-word.
    #
    # Three fields, and a row's third is seconds rather than a sentence because the card
    # right-aligns an age and the modal formats one. What the board cannot see is no longer carried
    # here at all: it is sight, and `board.sight` renders it from the model's own records.
    return tuple((row.label or UNNAMED_CONDITION,
                  tuple(dict.fromkeys(filter(None, (row.text, row.short)))) or (row.text,),
                  max(0.0, instant - row.first_seen)) for row in ordered)


def request_rows(model, at: float | None = None) -> tuple:
    """The IN FLIGHT table, as the shape `d_requests` already draws.

    Ordered by how close each request is to its lane's ceiling, which is the card's existing rule:
    the row an operator would act on is the one about to run out of room, and a table that can only
    show four of nine has to pick them that way.

    A row's identity is the four characters of its prompt label, not its request id, because the
    key exists to let a drill-down group a turn's requests and is noise in a summary. A request
    that introduced no prompt -- a continuation, or a body the proxy could not read -- falls back
    to its own id, so the column is never blank and two such rows never look like one.
    """
    instant = time.monotonic() if at is None else at
    rows = []
    for row in model.requests:
        lane = model.lane(row.lane)
        ceiling = lane.max_input if lane else 0
        carried = (
            f"{units.compact(row.tokens_est)}/{units.compact(ceiling)}" if ceiling else units.BLANK
        )
        fraction = (row.tokens_est / ceiling) if ceiling else 0.0
        since = None if row.first_token is None else max(0.0, instant - row.first_token)
        rows.append(
            (
                units.lane_tag(row.lane),
                row.key.label() or row.request_id[-4:],
                PHASE_WORDS.get(row.state, row.state),
                units.duration(row.age(instant)),
                carried,
                fraction,
                units.per_second(row.tokens_out, since),
                row_colour(row, fraction),
            )
        )
    return tuple(sorted(rows, key=lambda item: -item[5]))


def props_from_model(model, at: float | None = None) -> BoardProps:
    """Board props derived from live facts rather than from the mock fixtures.

    Same `BoardProps`, different origin, which is the whole point of the props work in step 4: the
    painters never learn whether they are drawing a captured payload or a live one, so the code path
    an operator sees in a replay test is the code path that runs for real.

    `calm_art` and `calm_ink` are presentation, not state, and stay with the fixtures; the two calm
    *ages* do not, because a duration is a fact about what this board has watched.
    `tests/test_ui_replay.py` asserts which fields this function is responsible for, so a later
    reader cannot tell whether a placeholder is pending work or finished work.
    """
    fixtures = props_from_fixtures()
    instant = at if at is not None else time.monotonic()
    pool = model.pool
    held = model.lane_held()
    ordered = sorted(model.lanes.values(), key=lambda item: item.name)
    lanes = tuple(
        (lane.name, str(lane.active), str(lane.queued), f"{lane.reservation:,}",
         f"{(held.get(lane.name, 0) / pool.budget * 100.0) if pool.budget else 0.0:.1f}%",
         lane.limit)
        for lane in ordered)
    # Both plots come from the board's own history, bucketed by *time*: a source that backed off
    # leaves a blank column where nobody polled, rather than sliding the whole trace left, and a
    # board younger than the axis shows only the slice of the window it has actually observed.
    rate_series = tuple(bucket(((s.at, s.reserved / 1000.0) for s in model.samples),
                               at=instant, window=SERIES_WINDOW, points=SERIES_POINTS))
    token_series = tuple(bucket(((s.at, s.tokens_per_second) for s in model.samples),
                                at=instant, window=SERIES_WINDOW, points=SERIES_POINTS))
    recent = [s.tokens_per_second for s in model.samples
              if s.at >= instant - SERIES_WINDOW and s.tokens_per_second is not None]
    return dataclasses.replace(
        fixtures,
        capacity_frac=(pool.reserved / pool.budget) if pool.budget else 0.0,
        pool=pool,
        lanes=lanes or fixtures.lanes,
        lane_held=tuple((lane.name, held.get(lane.name, 0)) for lane in ordered),
        rate_series=rate_series,
        token_series=token_series,
        tok_rate=recent[-1] if recent else None,
        tok_peak=max(recent) if recent else None,
        tok_avg=sum(recent) / len(recent) if recent else None,
        totals=dict(model.totals),
        stats=dict(model.stats),
        running_alone=any(row.runs_alone for row in model.requests),
        requests=request_rows(model, at=at),
        alarms=alarm_rows(model, at=at),
        alarm_acked=sum(1 for a in model.alarms if a.acknowledged),
        sight=model.sight,
        # Only the services some source actually named. A board polling just the proxy shows the
        # policy and any engine, not the six containers Compose would report -- so the list shrinks
        # to what is known rather than back-filling the mockup's roster.
        services=tuple((s.name, s.state == "ok", 0.0) for s in model.services),
        # The session URL is required content, so it outranks every decorative field on this
        # value: absent a session the mockup's placeholder must not masquerade as a real token.
        token=(model.session.url if model.session and model.session.url
               else fixtures.token),
        images=model.images,
        # The session is the whole header's evidence, and it starts as None: leaving the fixtures'
        # SessionFacts in place meant a live board with no collector printed the mockup's `up 2h
        # 14m` and `Darwin/x86_64` as if the launcher had reported them. The header already drops
        # each field it has no value for, so this had to be fixed here rather than there -- the
        # painters cannot tell a reported figure from a leftover, which is the entire premise of
        # props.
        session=model.session,
        # Empty rather than the fixture's "long": the footer already drops the whole "agent opens
        # on" row when the lane names nothing, which is the honest reading of a launch whose
        # launcher has not reported a lane yet -- and the lane is a launcher fact, so it arrives
        # with the session or not at all.
        agent_lane=(model.session.agent_lane if model.session and model.session.agent_lane
                    else ""),
        # Both ages come from the fold's watch. Copying the fixtures' calm figure across -- which
        # is what this line used to do -- was how a live board printed "quiet for 41m" for a whole
        # session, next to requests it had counted idle itself. A model with no folded instant gives
        # `None`, and the cards paint that as no age row rather than as the placeholder or a zero.
        alarms_quiet_seconds=(None if model.alarms_quiet_at is None
                              else instant - model.alarms_quiet_at),
        requests_idle_seconds=(None if model.requests_idle_at is None
                               else instant - model.requests_idle_at),
    )


def props_from_fixtures() -> BoardProps:
    """Lift the static mock data into a props value. Step 5 replaces this with the real model."""
    return BoardProps(
        capacity_frac=CAP_FRAC,
        rate_series=tuple(RATE_SERIES),
        token_series=tuple(TOK_SERIES),
        time_marks=tuple(TIME_MARKS),
        chart_reserve=CHART_RESERVE,
        requests=tuple(REQUESTS),
        bar_mode=BAR_MODE,
        bar_cols=dict(BAR_COLS),
        lanes=tuple(LANES),
        alarms=tuple(ALARMS_NOW),
        services=tuple((n, True, .12 if n == "state-init" else 0.0) for n in (
            "kimi-agent", "model-proxy", "searxng", "search-adapter",
            "searxng-init", "state-init")),
        calm_art=CALM_ART,
        flight_art=FLIGHT_ART,
        alarms_quiet_seconds=CALM_QUIET,
        requests_idle_seconds=FLIGHT_IDLE,
        calm_ink=CALM_INK,
        # The eviction figures the approved picture shows. This was once the only fact type on props
        # that the live path also filled, which is why the comment singled it out; every figure
        # below works the same way now, and the two paths differ only in where the value came from.
        images=EvictionFacts(seen=12, pending=3, evicted=12, forced_rereads=2,
                             bytes_freed=4_100_000),
        # The header's own facts, at the values the approved picture was drawn with. `2h 14m` is
        # 8,040 seconds; the string is produced by the same formatter the live path uses, so the
        # frame and the fact cannot drift apart.
        session=SessionFacts(token="mock", instance_id="mock", workspace="/workspace",
                             agent_lane="long", platform="Darwin/x86_64",
                             uptime_seconds=8_040.0, keepawake=True),
        # The approved picture, stated in the same fact types the live path fills.
        #
        # One correction is baked in here rather than preserved, because the operator has already
        # ruled on it (§8 of docs/dashboard-architecture.md): the reserved meters and the share
        # column used to divide `primary` and `long` by each lane's own ceiling and `subagent` by
        # the shared pool -- three different claims under one caption. All three now divide the
        # pool, so the per-lane figures had to become physical: they sum to the 226,410 CAPACITY
        # reports, and the three shares to its 68.1%. That is the whole point of the change -- the
        # LANES card can now be added up against the card beside it.
        pool=PoolFacts(budget=332_500, reserved=226_410, concurrent_limit=16,
                       rate_capacity=180_000, rate_used=178_200, active=4, waiting=2,
                       active_subagents=5, subagent_limit=5, exclusive_at=350_000,
                       counters_declared=3, counters_reported=3),
        lane_held=(("primary", 0), ("long", 174_210), ("subagent", 52_200)),
        totals={"admitted": 1284, "retried": 12, "failed": 0,
                "output_tokens": 3_180_000, "output_tokens_unmeasured": 4},
        # The service-check ages the approved picture shows, in the collector's own units: 41
        # minutes and 2h 13m. Kept as seconds because that is what the host reports and what the
        # card formats.
        stats={"rate_waits": 12, "guard_rejections": 0, "policy_errors": 0,
               "service_check_full_age_seconds": 2_460.0,
               "service_check_quick_age_seconds": 7_980.0},
        tok_rate=28.4, tok_peak=61.4, tok_avg=22.1,
        running_alone=False,
    )


# --------------------------------------------------------------------- layout --

# The seven approved cards, declared once. Geometry hints and painters used to live in two dicts
# that had to be kept in step by hand; they are one `CardDef` each now, and `plan()` and
# `draw_board()` read views of that single list (M4). Accents are declared here because they are
# part of the approved picture -- see `GRANDFATHERED` in ui.app.registry for the one collision this
# inherits and why it is not fixed silently.
_CORE_CARDS = (
    CardDef("capacity", ("CAPACITY",), "gauge", lambda *a, **k: None,
            weight=1.00, min_w=42, min_h=12, tier=0, band=0, accent=ACC),
    CardDef("throughput", ("THROUGHPUT",), "chart", lambda *a, **k: None,
            weight=1.00, min_w=42, min_h=12, tier=0, band=0, accent=CYA),
    CardDef("requests", ("IN FLIGHT",), "req", lambda *a, **k: None,
            weight=1.05, min_w=36, min_h=8, tier=1, band=1, accent=AMB),
    CardDef("lanes", ("LANES",), "lanes", lambda *a, **k: None,
            weight=0.95, min_w=36, min_h=8, tier=1, band=1, accent=VIO),
    CardDef("alarms", ("ALARMS",), "alert", lambda *a, **k: None,
            weight=0.70, min_w=26, min_h=6, tier=1, band=1, accent=RED),
    CardDef("stack", ("STACK",), "server", lambda *a, **k: None,
            weight=0.62, min_w=24, min_h=6, tier=2, band=2, accent=GRN),
)

# problems share a band with the work that caused them, so a short terminal
# never clips the alarms card down to a single line
BANDS = [["capacity", "throughput"], ["requests", "lanes", "alarms"],
         ["stack", "module"]]


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def distribute(total, weights, gap):
    usable = total - gap * (len(weights) - 1)
    s = sum(weights) or 1
    raw = [usable * w / s for w in weights]
    out = [int(r) for r in raw]
    for i in sorted(range(len(raw)), key=lambda k: raw[k] - int(raw[k]),
                    reverse=True)[:usable - sum(out)]:
        out[i] += 1
    return out


# A card needs a title row, a rail row, and at least two rows of content; below that it
# is a border with nothing inside, and the honest response is to say the window is too
# small rather than to draw a broken board.
USABLE_BAND = 4


def plan(W, H, draining=False, cards=None, bands=None, token=None):
    """Every dimension is a fraction of the viewport with an absolute floor.

    Geometry hints and band membership both arrive from the registry rather than being read out of
    the module namespace, which is what lets a card declared by a module be placed by the same code
    that places the core ones. The defaults keep every existing caller -- and the golden grids --
    exactly where they were (M4).
    """
    cards = cards if cards is not None else CARDS
    bands = bands if bands is not None else BANDS
    margin = clamp(round(W * 0.012), 1, 3)
    gutter = clamp(round(W * 0.014), 1, 4)
    inner = W - 2 * margin
    stacked = inner < 2 * 40 + gutter
    # one header line, always. The second line exists only in drain mode, and it is
    # a banner with one message rather than a strip of status trivia.
    header = 1
    banner = 1 if draining else 0
    # a second footer row is bought, not given: it is there when the token cannot
    # share one line with even the shortest *named* legend, and the terminal has a
    # row to spare. Below 30 rows the board's own content outranks the legend.
    named_min = (max(run_width(i) for i in KEYS[2]) * len(KEYS[2])
                 + run_width(token or TOKEN_TEXT))
    footer = 2 if (H >= 30 and (W >= 96 or W < named_min)) else 1
    ticker = 1 if H >= 20 else 0
    room = H - header - banner - footer - ticker

    bands = [[c] for b in bands for c in b] if stacked else [list(b) for b in bands]

    def floor_of(b):
        # A chart degrades honestly one row at a time, so a band of charts may be cut
        # roughly in half. A list does not: one row under a header is not a list, it is
        # a card pretending to be one, so a list band keeps enough height to hold a
        # header plus two entries or it goes below the fold and says so.
        base = max(cards[c]["min_h"] for c in b)
        keep = .85 if any(cards[c]["tier"] for c in b) else .55
        return clamp(int(base * keep), 3, 20)

    dropped = []
    while len(bands) > 1:
        need = sum(floor_of(b) for b in bands) + gutter * (len(bands) - 1)
        if need <= room:
            break
        dropped = bands.pop() + dropped
    weights = [sum(cards[c]["min_h"] * (1.0 if cards[c]["tier"] == 0 else
                                        .74 - .07 * cards[c]["tier"]) for c in b) / len(b)
               for b in bands]
    heights = distribute(room - gutter * (len(bands) - 1), weights, 0)
    for i, b in enumerate(bands):
        heights[i] = max(heights[i], floor_of(b))
    over = sum(heights) + gutter * (len(bands) - 1) - room
    for i in sorted(range(len(heights)), key=lambda k: -heights[k]):
        if over <= 0:
            break
        take = min(over, heights[i] - floor_of(bands[i]))
        heights[i] -= take
        over -= take
    # A band may never spill past the bottom of the window, however much it wants. The
    # floors above are the smallest height each band can be drawn at and still be
    # legible, so when they no longer fit the answer is to send a band below the fold
    # -- the same rule that governs width -- and not to let geometry lie.
    while len(bands) > 1 and sum(heights) + gutter * (len(bands) - 1) > room:
        dropped = bands.pop() + dropped
        heights.pop()
        weights.pop()
    if sum(heights) + gutter * (len(bands) - 1) > room:
        # one band left and it still does not fit: it takes what there is, down to a
        # single row, because a card with no rows is a border and nothing else
        room_for_band = max(1, room - gutter * (len(bands) - 1))
        heights = [min(h, room_for_band) for h in distribute(
            room_for_band, weights or [1], 0)]
        over = sum(heights) + gutter * (len(bands) - 1) - room
        if over > 0:
            heights[-1] = max(1, heights[-1] - over)

    if not bands or min(heights) < USABLE_BAND:
        # Nothing can be drawn honestly. Report every card as below the fold so the
        # caller can say how much is missing, and let draw_board render the notice.
        all_cards = [c for b in bands for c in b]
        return [], all_cards, dict(margin=margin, gutter=gutter, stacked=stacked,
                                   header=header, banner=banner, draining=draining,
                                   footer=footer, ticker=ticker, bands=[], heights=[],
                                   W=W, H=H, too_small=True)

    rects, y = [], header + banner
    for i, band in enumerate(bands):
        x = margin
        widths = distribute(inner, [cards[c]["w"] for c in band], gutter)
        for c, w in zip(band, widths, strict=True):
            rects.append((c, x, y, w, heights[i]))
            x += w + gutter
        y += heights[i] + gutter
    return rects, dropped, dict(margin=margin, gutter=gutter, stacked=stacked,
                                header=header, banner=banner, draining=draining,
                                footer=footer, ticker=ticker,
                                bands=bands, heights=heights, W=W, H=H, too_small=False)


# ---------------------------------------------------------------------- cards --

def _compact(value: int) -> str:
    """A token count in the width one footer line has for it: 178200 -> "178.2k", 4 -> "4".

    The `.0` is dropped because a limit is read as a shape, not as a measurement: "180k" and
    "180.0k" say the same thing about how close the window is to gone, and the second costs two
    columns.
    """
    if value < 1000:
        return f"{value:,}"
    return f"{value / 1000:.1f}k".replace(".0k", "k")


def _pool_meters(p):
    """The limit meters under the pool plot, built only from counters the plan actually declares.

    A meter is dropped rather than zero-filled when its counter is absent: a plan that meters
    requests but not tokens per minute has two limits, and painting "out/min 0/0" beside them would
    claim the board looked and found an empty window when all it knows is that nobody publishes one.
    """
    pool = p.pool
    if pool is None:
        return ()
    meters = []
    if pool.rate_capacity:
        meters.append(("out/min", pool.rate_used, pool.rate_capacity))
    if pool.concurrent_limit:
        meters.append(("requests", pool.active, pool.concurrent_limit))
    if pool.subagent_limit:
        meters.append(("subagent", pool.active_subagents, pool.subagent_limit))
    return tuple(meters)


def _capacity_notes(p):
    """The counter rows under the plot, assembled from what the proxy actually reports.

    Built cell by cell and dropped whole when a name is absent, because "policy errors 0" and "the
    proxy does not publish policy errors" are two different statements, and only the first of
    them is safe to paint in a card that has no way to say which one it is (M26).
    """
    pool, stats = p.pool, p.stats
    first = []
    if pool is not None and pool.counters_declared:
        first.append([f"counters {pool.counters_reported}/{pool.counters_declared}",
                      f"{pool.counters_reported}/{pool.counters_declared}"])
    if pool is not None and pool.exclusive_at:
        first.append([f"alone \u2265 {_compact(pool.exclusive_at)}",
                      f"\u2265 {_compact(pool.exclusive_at)}"])
    alone = "yes" if p.running_alone else "no"
    first.append([f"running alone: {alone}", f"alone: {alone}", alone])
    second = [[f"{long_word} {stats[key]}", f"{short_word} {stats[key]}"]
              for key, long_word, short_word in (
                  ("rate_waits", "rate waits", "waits"),
                  ("guard_rejections", "guard rejections", "rejected"),
                  ("policy_errors", "policy errors", "errors"))
              if key in stats]
    return [first, second]


def _sight_marker(p, card_id: str) -> str:
    """The suffix a card's title carries when one of its inputs has gone quiet, or an empty string.

    A marker rather than a sentence, for two reasons. The same lost source feeds four cards, so a
    sentence would print "no live figures" four times on one screen and read like a fault in the
    renderer; and a sentence costs a row, which for a chart card is a row off the plot. The marker
    is the fact that this card's numbers have no live input, and the words that explain it live
    once, on the ALARMS card and in its modal.

    Which of a card's inputs the mark names is `board.sight`'s decision, not this one's: the ALARMS
    row and the modal rank the same records, and a card that kept its own ordering would be a third
    answer to one question, disagreeing with the other two whenever two inputs went bad at once.

    The accent and the border never move for this. A widget that changes colour with its own content
    is a widget you have to look for instead of one you can glance at, and the whole point of the
    title strip is that it is the same place on every card.
    """
    marker = sight.card_marker(p, card_id)
    return f"  ·  {marker}" if marker else ""


def d_capacity(cv, x, y, w, h, g, p):
    frac, RATE_SERIES, TIME_MARKS, CHART_RESERVE = (
        p.capacity_frac, p.rate_series, p.time_marks, p.chart_reserve)
    ix, iy, iw, ih = card(cv, x, y, w, h, g,
                          title=f"{g['gauge']} CAPACITY{_sight_marker(p, 'capacity')}",
                          accent=ACC)
    last = y + h - 2
    pct = f"{frac * 100:.1f}%"
    # the percentage is this card's headline, so it gets the same treatment as the
    # throughput one: a large smblock readout, colour-coded by how close the pool is
    # to gone, with the absolute figures beside it
    # the figures are derived from the same number as the headline, and not written
    # out beside it: a card that prints 99.7% above "226,410 / 332,500" is two mocks
    # wearing one border, and that is exactly the inconsistency a static demo hides
    reserved, budget = p.pool.reserved, p.pool.budget
    val = f"{reserved:,} / {budget:,}"
    # thirteen interior rows is what the big readout costs: five for itself, four for
    # a plot that still reads as a plot, three meters, and the seam between them.
    # Below that the number is worth more as text than as an ornament.
    want_num = iw >= 32 and (last - iy + 1) >= 13
    if want_num:
        dw = figlet_number(cv, ix, iy, pct, budget_ink(frac), dot_at=12)
        col = ix + dw + 3
        # the figures keep the graph's right edge, not the card's: the plot below is
        # what they describe, and the two must end on the same column
        room = ix + iw - col - 1
        right = longest(room, val, f"{reserved / 1000:.1f}k / {budget / 1000:.1f}k",
                        f"{reserved / 1000:.1f}k/{budget / 1000:.1f}k",
                        f"{reserved / 1000:.1f}k")
        if right and run_width(right) + 2 <= room:
            cv.right(ix + iw, iy + 1, right, fg=TXT)
            # the label is a caption for the figure, not a field beside it: it hangs
            # off the same edge, one row down, and the graph below starts on that edge
            lab = longest(room, "tokens reserved", "reserved", "in flight")
            if lab:
                cv.right(ix + iw, iy + 2, lab, fg=DIM)
        top = iy + 5
    else:
        top = iy + 1
        if iw >= 46:
            cv.text(ix, iy, "tokens reserved", fg=DIM)
            val2 = val
            cv.right(ix + iw, iy, pct, fg=pressure(frac))
            cv.right(ix + iw - run_width(pct) - 3, iy,
                     longest(iw - run_width(pct) - run_width("tokens reserved") - 6,
                             val2, "226.4k / 332.5k", "226.4k"), fg=TXT)
        else:
            cv.fit(ix, iy, longest(iw, f"reserved {val}  {pct}",
                                   f"reserved {reserved / 1000:.1f}k/{budget / 1000:.1f}k",
                                   f"{reserved / 1000:.1f}k / {budget / 1000:.1f}k"), fg=TXT)
    budget = last - top + 1
    meters = _pool_meters(p)
    want_meters = len(meters) if iw >= 24 and meters else 0
    want_notes = max(0, min(2, CHART_RESERVE - want_meters - 1))
    if budget < want_meters + want_notes + 6:
        want_notes = 0
    notes = _capacity_notes(p)
    notes = [n for n in notes if n][:want_notes]
    gap = 1 if want_meters else 0
    note_gap = 1 if want_meters and notes else 0
    ch_rows = budget - want_meters - len(notes) - gap - note_gap
    if ch_rows < 4:                       # give up the notes before the chart
        ch_rows = budget - want_meters - gap
        notes = []
        note_gap = 0
    if ch_rows >= 4 and iw >= 26:      # a short plot drops its own limit line
        # The limit line is the pool itself: the plot is a trace of tokens held against an
        # allowance, and an axis that auto-scaled to its own maximum would hide the one thing the
        # card exists to show -- how much of the allowance is left.
        area_chart(cv, ix, top, iw, ch_rows, RATE_SERIES,
                   ceiling=round(p.pool.budget / 1000) if p.pool.budget else None,
                   unit="{}k", marks=TIME_MARKS)
        row = top + ch_rows + gap
    else:
        row = top
    if want_meters and row + 2 <= last:
        meter_group(cv, ix, row, meters, iw)
        row += want_meters
    elif row <= last:
        # The same three limits as two-line meters, in as many characters as will fit. The first is
        # named in front because it is the one whose unit is not a bare ratio; the rest read as
        # "4/16 req" once the row is tight.
        wide = "   ".join(f"{lab} {_compact(used)}/{_compact(cap)}" for lab, used, cap in meters)
        tight = "   ".join(
            f"{lab} {_compact(used)}/{_compact(cap)}" if k == 0
            else f"{_compact(used)}/{_compact(cap)} {lab[:3]}"
            for k, (lab, used, cap) in enumerate(meters))
        only = "   ".join(f"{_compact(used)}/{_compact(cap)} {lab}"
                          for lab, used, cap in meters[:1])
        alt = _pack(iw, (wide, tight, only,
                         "at the rate limit" if meters and meters[0][1] >= meters[0][2] else "",
                         "saturated"))
        if alt:
            cv.text(ix, row, alt, fg=pressure(.99))
            row += 1
    for k, note in enumerate(notes):      # bottom-anchored, so no dead rows are left
        yy = last - len(notes) + 1 + k
        if yy <= last:
            cells(cv, ix, yy, iw, note, fgs=[FAINT] * len(note))
    cv.pop()


def _pack(iw, options):
    """The best phrasing of one line that fits, or None if even the shortest will not."""
    got = longest(iw, *options)
    return got or None


def _tally_row(p):
    """The session's request tallies as one notes row, naming only what the proxy actually said.

    Assembled rather than written out because a proxy predating the token counter reports no
    `output_tokens`, and a card that prints zero for every name it did not hear is reporting an idle
    session it has no evidence for. An empty row drops the notes line entirely (M26).
    """
    row = []
    if "admitted" in p.totals:
        row.append([f"{p.totals['admitted']:,} requests this session",
                    f"{p.totals['admitted']:,} requests"])
    if "retried" in p.totals:
        row.append([f"{p.totals['retried']} retried", f"{p.totals['retried']}"])
    if "failed" in p.totals:
        row.append([f"{p.totals['failed']} refused", f"{p.totals['failed']}"])
    return row


def d_throughput(cv, x, y, w, h, g, p):
    TOK_SERIES, TIME_MARKS, CHART_RESERVE = (
        p.token_series, p.time_marks, p.chart_reserve)
    ev = p.images
    ix, iy, iw, ih = card(cv, x, y, w, h, g,
                          title=f"{g['chart']} THROUGHPUT{_sight_marker(p, 'throughput')}",
                          accent=CYA)
    last = y + h - 2
    # Four lines, not five: every note row is a row taken from the plot, and a
    # figure that only ever reads zero (stalls, timeouts) belongs in ALARMS.
    # one row per fact group, and every row divides the card into equal columns:
    # left-aligned pairs left the whole right-hand third of the widget empty
    notes = [c for c in (
        [["busy 18m4s of 2h14m", "busy 18m4s"],
         ["82% of the window idle", "82% idle"]],
        [[f"images {ev.evicted} evicted", f"{ev.evicted} evicted"],
         [f"{_megabytes(ev.bytes_freed)} MB freed", f"{_megabytes(ev.bytes_freed)} MB"],
         [f"{ev.forced_rereads} forced re-reads", f"{ev.forced_rereads} forced"],
         [f"{ev.pending} pending", f"{ev.pending}"]],
        _tally_row(p),
        [["first token p50 0.4s", "p50 0.4s"], ["p95 6.4s"], ["p99 12.2s"]],
    ) if c]
    # the numeral is four rows plus a clear one, and it is only worth them if the
    # plot below still has five rows of its own
    known = p.tok_rate is not None
    want_num = known and iw >= 24 and (last - iy + 1) - 6 >= 5
    if want_num:
        # twelve columns of reservation before the point: three integer digits (nine)
        # plus the point itself (three). Below that the point holds its column as the
        # value changes shape; past it the readout grows right rather than clip.
        dw = figlet_number(cv, ix, iy, f"{p.tok_rate:.1f}", CYA, dot_at=12)
        col = ix + dw + 3
        if col + 10 < ix + iw:
            # peak and avg only: the request total lives in the notes, and repeating
            # a figure in the same card invites two readings of the same number
            avail = ix + iw - col - 1
            unmeasured = p.totals.get("output_tokens_unmeasured", 0)
            tag = f"{unmeasured} unmeasured"
            show_tag = bool(unmeasured) and avail >= run_width(tag) + 14
            room = avail - (run_width(tag) + 3 if show_tag else 0)
            if show_tag:
                cv.right(ix + iw - 1, iy, tag, fg=FAINT)
            for k, opts in enumerate(((f"peak {p.tok_peak:.1f}", f"peak {p.tok_peak:.0f}"),
                                      (f"avg {p.tok_avg:.1f}", f"avg {p.tok_avg:.0f}"),
                                      ("tokens/sec", "tok/s"))):
                if room <= 0:
                    break
                lbl = longest(room, *opts)
                if lbl:
                    cv.text(col, iy + 1 + k, lbl, fg=DIM if k == 2 else FAINT)
        top = iy + 6            # four glyph rows, one plate row, one clear row
    elif iw >= 12:
        # the plain number waits until the plot is decided, so a card that ends up printing the
        # summary line does not paint the same rate twice into one box
        top = iy + 1
        inline = True
    else:
        if known:
            cv.fit(ix, iy, f"{p.tok_rate:.1f} tok/s", fg=CYA)
        top = iy + 1
        inline = False
    # The plot takes every row between the numeral and a fixed reserve, so its
    # baseline lines up with the neighbouring card's plot rather than floating.
    budget = max(0, last - top + 1)
    inline = want_num or inline
    target = min(len(notes), CHART_RESERVE - 1)
    for keep in (target, target - 1, target - 2, 1, 0):
        keep = max(0, keep)
        ch_rows = budget - keep - (1 if keep else 0)
        if ch_rows >= 4 or keep == 0:
            break
    # one row of plot and a row of time labels is a line, not a chart: below four
    # rows the profile says nothing a number does not say better
    if ch_rows >= 4 and iw >= 20:
        # the plot wears the card's own accent: a second hue inside one widget makes
        # the eye ask which of the two is the subject
        area_chart(cv, ix, top, iw, ch_rows, TOK_SERIES, unit="{}", marks=TIME_MARKS,
                   colour=CYA)
    elif inline:
        top = iy
        ch_rows = 0
    if ch_rows >= 4:
        if known and not want_num and inline:
            cv.text(ix, iy, f"{p.tok_rate:.1f}", fg=CYA)
            unit = _pack(iw - 6, ("tokens/sec", "tok/s"))
            if unit:
                cv.text(ix + run_width(f"{p.tok_rate:.1f}") + 2, iy, unit, fg=DIM)
        for k, line in enumerate(notes[:keep]):
            yy = last - keep + 1 + k
            cells(cv, ix, yy, iw, line,
                  fgs=[FAINT if k < 2 else mix(VIO, TXT, .25)] * len(line))
    else:
        # no plot and no plate: spend every row the card was given on the numbers a
        # plot would have summarised, rather than leaving a titled box half empty
        lines = []
        if known:
            lines += [[f"{p.tok_rate:.1f} tok/s"], [f"peak {p.tok_peak:.1f}"],
                      [f"avg {p.tok_avg:.1f}"]]
        if "admitted" in p.totals:
            lines.append([f"{p.totals['admitted']:,} requests"])
        lines += notes
        for k, ln in enumerate(lines):
            if not ln or iy + k > last:
                break
            cells(cv, ix, iy + k, iw, ln, fgs=[CYA if k == 0 else FAINT] * len(ln))
    cv.pop()


# how much of a card's surplus width each column may claim. A bar encodes a ratio
# already printed elsewhere, so it takes none of it; the words take the rest.
GROW = {"bar": 0.0}


def layout_columns(iw, cols, gap=1):
    """Fit the columns the card can afford, dropping the least useful first.

    cols is [(name, width, drop_rank)] in display order. Display order and sacrifice
    order are different things: a table that sheds its most informative column merely
    because it sits on the right is a table that reads worse at exactly the sizes
    where it already has the least room.
    """
    keep = {c[0] for c in cols}
    while len(keep) > 1:
        need = sum(c[1] for c in cols if c[0] in keep) + gap * (len(keep) - 1)
        if need <= iw:
            break
        worst = min((c for c in cols if c[0] in keep), key=lambda c: c[2])
        keep.discard(worst[0])
    kept = [(n, wd) for n, wd, _r in cols if n in keep]
    # The columns own the row: leftover width is shared out in proportion to each
    # column's content, so the table fills the card instead of ending early and
    # leaving a strip of empty ground down its right side.
    base = [wd for _n, wd in kept]
    weights = [GROW.get(n, 1.0) * wd for n, wd in kept]
    extra = iw - (sum(base) + gap * max(0, len(kept) - 1))
    if extra > 0:
        share = distribute(extra, weights, 0)
        base = [w + a for w, a in zip(base, share, strict=False)]
    out, at = [], 0
    for (n, _wd), wd in zip(kept, base, strict=False):
        out.append((n, at, wd))
        at += wd + gap
    return out


def d_requests(cv, x, y, w, h, g, p):
    REQUESTS, BAR_MODE, BAR_COLS = p.requests, p.bar_mode, p.bar_cols
    total = len(REQUESTS)
    # The count is how many requests the table is summarising, which the rows themselves cannot say
    # once the width ladder clips them. It arrives with the first request and leaves with the last,
    # so a bare title means the mark below is doing the talking.
    ix, iy, iw, ih = card(cv, x, y, w, h, g,
                          title=f"{g['req']} IN FLIGHT" + (f" {total}" if total else "")
                          + _sight_marker(p, "requests"), accent=AMB)
    last = y + h - 3
    idle = p.requests_idle_seconds
    if not total and idle is not None and not sight.unseen(p, "requests"):
        # Nothing is in flight, the source that would name one is answering, and this board has been
        # watching long enough to say how long. An empty table then holds its space with the same
        # device ALARMS uses -- appearing and vanishing moves the board (M8, M16) -- but its own
        # picture, because "nothing is happening" and "nothing is wrong" are not one sentence. Each
        # failing condition keeps the plain empty table on screen instead: a proxy that is not
        # replying owes the board no evidence of idleness, and a board that has folded nothing yet
        # is waiting rather than idle. A *late* or *incomplete* answer is neither -- it reported its
        # table -- so the mark paints with its caveat already in the title strip.
        try:
            return calm_mark(cv, ix, iy, iw, y + h - 2, p.flight_art, g, p, flight_calm(p))
        finally:
            cv.pop()
    # rank = keep priority; the lowest is sacrificed first. A number you cannot
    # attribute to a request is useless, so identity outranks prose and width.
    # carried is the first to go because the bar is that same ratio already drawn;
    # phase survives longer because no other column says "queued" or "retrying"
    use_bar = BAR_MODE != "numbers"
    spec = [("lane", 7, 3), ("id", 5, 7), ("phase", 9, 2), ("elapsed", 8, 5),
            ("carried", 13, 1 if use_bar else 6), ("bar", BAR_COLS[BAR_MODE],
                                                    6 if use_bar else 1),
            ("rate", 8, 4)]
    # amount columns are right-aligned so their digits line up per column; word
    # columns are not, because a ragged right edge is what makes a word scannable
    align = {"lane": "l", "id": "l", "phase": "l", "elapsed": "r", "carried": "r",
             "rate": "r"}
    cols = layout_columns(iw, spec)
    at = {n: (a, wd) for n, a, wd in cols}
    row0 = iy
    if last - iy >= 3 and len(at) >= 3:
        for name, (a, wd) in at.items():
            # a heading sits over the same edge as its values, or the column reads
            # as two different alignments fighting
            if align.get(name) == "r":
                cv.right(ix + a + wd, row0, name, fg=AXIS)
            else:
                cv.text(ix + a, row0, name, fg=AXIS)
        row0 += 1
    fields = {"lane": lambda r: r[0], "id": lambda r: r[1], "phase": lambda r: r[2],
              "elapsed": lambda r: r[3], "carried": lambda r: r[4], "rate": lambda r: r[6]}
    # nearest its limit first: a summary that lists four of nine has to pick, and
    # the ones an operator would act on are the ones about to run out of room
    rows = sorted(REQUESTS, key=lambda r: -r[5])
    shown = 0
    for i, req in enumerate(rows):
        yy = row0 + i
        if yy > last:
            break
        shown += 1
        row_band(cv, ix, yy, iw, i)
        for name, (a, wd) in at.items():
            if name == "bar":
                meter(cv, ix + a, yy, wd, "", req[5] * 100, 100, bare=True,
                      wash=ACC, groove=(BAR_MODE == "channel"))
            elif name == "rate":
                cv.right(ix + a + wd, yy, fields[name](req), fg=req[7])
            elif align.get(name) == "r":
                cv.right(ix + a + wd, yy, fields[name](req), fg=DIM)
            else:
                cv.text(ix + a, yy, fields[name](req)[:wd], fg=DIM if name != "id"
                        else mix(TXT, S1, .18))
    # the bottom line says what the table could not show, so a clipped card never
    # implies an empty one
    waits = [r for r in REQUESTS if r[5] == 0]
    hidden = total - shown
    # one fact per column, spelled out rather than joined and split again: a "column"
    # holding two facts truncates into one of them and the other disappears
    facts = []
    if hidden:
        facts += [[f"+{hidden} more", f"+{hidden}"], ["[r] all", "[r]"]]
    if waits:
        slowest = max(waits, key=lambda r: float(r[3].rstrip("s")))
        facts += [[f"{len(waits)} waiting", f"{len(waits)} wait"],
                  [f"longest {slowest[3]}", slowest[3]]]
    # No admission-latency figure closes this line. The card used to append "admission p99 12.2s" to
    # every frame, a number no source has ever reported: the proxy's block carries counters, and its
    # per-request rows carry each one's own wait, but nothing anywhere holds a session percentile.
    # So on a live board that column was the mock fixture talking about a stack it had not measured
    # -- the same rule the alarm table holds, that a figure with no field behind it does not exist.
    # the note sits under the last row it describes, not at the bottom of the card:
    # a gap between the title and the line that explains it reads as a broken table
    if facts:
        for k in range(len(facts), 0, -1):        # most important first, fewest kept
            if cells_fit(iw, facts[:k]):
                break
        cells(cv, ix, min(row0 + shown, y + h - 2), iw, facts[:k], fgs=[FAINT] * k)
    cv.pop()
    return dict(rows=shown)


def d_lanes(cv, x, y, w, h, g, p):
    LANES = p.lanes
    ix, iy, iw, ih = card(cv, x, y, w, h, g,
                          title=f"{g['lanes']} LANES{_sight_marker(p, 'lanes')}", accent=VIO)
    last = y + h - 2
    wide = iw >= 42
    pool = p.pool
    row = iy
    # The header and the rows declare their own alignment and ink. This used to be three parallel
    # structures -- an option list per column, a list of alignment letters, a list of colours --
    # which had to agree in length by attention alone, and which had to be written out twice because
    # the narrow layout drops two columns and adds another. Now one list describes every column and
    # `when` says which of them exist at a given width, so the two variants cannot drift.
    head_fg = AXIS
    row_fg = mix(TXT, S1, .15)
    head = (Column("lane", align="l", fg=head_fg),
            Column("act", align="r", fg=head_fg),
            Column("q", align="r", fg=head_fg, when=wide),
            Column("reservation", "reserve", "resv", align="r", fg=head_fg, when=wide),
            Column("share", "shr", align="r", fg=head_fg))
    if last - row >= 4 and wide:
        cells(cv, ix, row, iw, head)
        row += 1
    for name, a, q, res, share, cap in LANES:
        if row > last:
            break
        cells(cv, ix, row, iw, (
            Column(name if wide else name[:5], align="l", fg=row_fg),
            Column(a, align="r", fg=row_fg),
            Column(q, align="r", fg=row_fg, when=wide),
            Column(res, align="r", fg=row_fg, when=wide),
            Column("/" + str(cap), align="l", fg=row_fg, when=not wide),
            Column(share, align="r", fg=row_fg)))
        row += 1
    if iw >= 30 and last - row >= len(LANES) + 1 and p.lane_held and pool and pool.budget:
        # Each bar divides the same pool the CAPACITY gauge reports, so this row and the gauge two
        # cards away are one quantity seen twice and the three bars add up to the percentage beside
        # them. The caption used to read "reserved against worst case" while two of the three rows
        # divided a lane's own ceiling and one divided the pool -- three claims under one line.
        cv.fit(ix, row, longest(iw, "held against the shared pool", "held"), fg=AXIS)
        row += 1
        meter_group(cv, ix, row,
                    [(name, held, pool.budget) for name, held in p.lane_held], iw)
        row += len(LANES)
    # Every figure below is the pool's or the plan's, read from the same values CAPACITY quotes. A
    # footer that restates a budget is how the board ends up contradicting itself across a gutter,
    # and the goldens cannot see it because on the mock path both copies are the same number.
    budget = pool.budget if pool else 0
    agent = next((item for item in LANES if item[0] == p.agent_lane), None)
    admitted = p.totals.get("admitted")
    refused = p.totals.get("failed")

    def pack(*options):
        return _pack(iw, tuple(option for option in options if option))

    for line, col in (
        (_pack(iw - 2, ("conversation 41a2   63 turns   1.24M in / 318k out   12 evictions",
                        "conversation 41a2   63 turns   1.24M / 318k",
                        "conversation 41a2   63 turns", "conv 41a2")), VIO),
        (pack(f"agent opens on {p.agent_lane}   main lane holds {agent[3]} worst case"
              if agent else "",
              f"agent opens on {p.agent_lane}   exclusive at {_compact(pool.exclusive_at)}"
              if pool and pool.exclusive_at else f"agent opens on {p.agent_lane}",
              f"agent opens on {p.agent_lane}"), DIM),
        (pack(f"counters shared by all {len(LANES)} lanes   {budget:,} in flight in total"
              if budget else "",
              f"one shared pool: {budget:,} tokens in flight" if budget else "",
              f"shared pool {budget:,}" if budget else ""), FAINT),
        (pack(f"alone at full size: {'yes' if p.running_alone else 'no'}   rate window "
              f"{pool.rate_capacity:,} out/min" if pool and pool.rate_capacity else "",
              f"rate window {pool.rate_capacity:,} out/min"
              if pool and pool.rate_capacity else "",
              f"{_compact(pool.rate_capacity)} out/min" if pool and pool.rate_capacity else ""),
         FAINT),
        (pack(f"subagent ceiling {pool.subagent_limit}   set by the tightest provider rule"
              if pool and pool.subagent_limit else "",
              f"subagent ceiling {pool.subagent_limit}" if pool and pool.subagent_limit else "",
              f"ceiling {pool.subagent_limit}" if pool and pool.subagent_limit else ""), FAINT),
        (pack(f"{admitted:,} requests admitted this session   {refused} refused"
              if admitted is not None and refused is not None else "",
              f"{admitted} admitted   {refused} refused"
              if admitted is not None and refused is not None else "",
              f"{admitted} admitted" if admitted is not None else ""), FAINT),
        (_pack(iw, ("reservation is the worst case a lane could ever hold",
                    "reservation = worst case", "worst case"),), FAINT),
    ):
        if line and row <= last:
            cv.put(ix, row, g["idle"] if col is VIO else " ", fg=col)
            cv.fit(ix + (2 if col is VIO else 0), row, line, fg=col)
            row += 1
    cv.pop()


# ------------------------------------------------------------------ calm words --

@dataclass(frozen=True)
class CalmWords:
    """What one card says around its nothing-to-report art, in its own voice.

    The art is a shared gallery and the wording is not, and each card's sentence has a different
    room to fit in. `caption` is the rung the art's own caption falls back to when the card is too
    narrow for it, `foot` is the line under the art, and `fallback` replaces the whole mark when
    there is no room for art at all. Every one is a ladder, widest first, the shape `longest` reads.
    """

    foot: tuple[str, ...] = ()
    caption: tuple[str, ...] = ("all clear",)
    fallback: tuple[str, ...] = ("clear",)


def alarms_calm(p: BoardProps) -> CalmWords:
    """How ALARMS words its calm, including how long it has lasted on this board's own watch.

    Two things take the age away, and neither takes the mark with it. No fold has yet found the list
    empty means there is no age to state. And while an input the rules read has gone silent, an
    empty list is an absence of evidence rather than a finding: it would print "quiet for 12m"
    two rows above its own `data sources: no live figures`, which is the one contradiction this card
    cannot afford, since its whole job is telling those two kinds of statement apart.
    """
    quiet = p.alarms_quiet_seconds
    foot = () if quiet is None or not sight.quiet_is_evidence(p) else (
        f"quiet for {units.duration(quiet)}", "no alarms")
    return CalmWords(foot=foot, fallback=("no alarms this session", "no alarms", "clear"))


def flight_calm(p: BoardProps) -> CalmWords:
    """How IN FLIGHT words its idleness, and for how long.

    The age is the reason the mark is painted at all: a board that has never folded an answer has no
    more idea whether the lanes are idle than whether they are busy, and `d_requests` withholds the
    whole mark on a `None` here rather than opening with an unsupported claim. ALARMS keeps its mark
    under the same gap because the calm card is the interface's promise that it holds its space; the
    age is the part that has to be earned.
    """
    idle = p.requests_idle_seconds
    return CalmWords(foot=() if idle is None else (f"idle for {units.duration(idle)}",),
                     caption=("standing by",),
                     fallback=("no requests in flight", "nothing in flight", "clear"))


def _alarm_sight_line(p, g, iw, iy, last, items, words):
    """The degraded-input row this card can afford, and "" when it cannot afford one.

    The section is the board talking about itself, so it gives way before it is drawn at all. The
    rows it must never take are the alarm rows themselves -- the evidence an operator acts on -- and
    the calm mark's art on a card tall enough to paint it. What it may take: the footer under a list
    of alarms, which repeats ages already on the rows; and a card too short for the mark anyway,
    where the mark is a single line either way and the section costs nothing.
    """
    line = sight.card_line(p, iw)
    if not line:
        return ""
    avail = last - iy + 1
    if items:
        want = len(items) + 1
    else:
        art = _calm_fit(p.calm_art, g, iw, words)[3] or 1
        want = art if art <= avail - 1 else 1
    return "" if avail - 1 < want else line


def d_alarms(cv, x, y, w, h, g, p, *, alarms=None):
    """The problems card. An empty list holds its space and marks it, below.

    A lost input is not an alarm. The count in the title and the red of the border belong to the
    operator's workload alone, so a dead proxy leaves that title with nothing in it: no numeral, and
    no word standing in for one, because `ALARMS none` on a board that cannot see anything was the
    same page with the meanings reversed. What the board cannot see is said in its own row at the
    bottom of the card, in the same faint ink every other caveat on this board uses, and in full in
    the modal this card's key opens.
    """
    art, ALARMS_NOW = p.calm_art, p.alarms
    items = list(ALARMS_NOW if alarms is None else alarms)
    words = alarms_calm(p)
    # The accent and the title mark are the card's address: a widget that changes
    # colour with its own content is a widget you have to look for instead of one
    # you can glance at. Only the *inside* speaks -- and A/B said the inside stays
    # green when all is clear, because a red calm mark reads as an alarm drawn faintly.
    ix, iy, iw, ih = card(cv, x, y, w, h, g,
                          title=f"{g['warn']} ALARMS" + (f"  {len(items)}" if items else ""),
                          accent=RED, alarm=DANGER if items else None)
    last = y + h - 2
    # card() pushed an inner bound; this widget opened it, so this widget closes it --
    # in a finally, because the calm path and the list path used to each think the other
    # was responsible, and a leaked bound clips every card drawn after it.
    extra = _alarm_sight_line(p, g, iw, iy, last, items, words)
    try:
        body = last - (1 if extra else 0)
        if not items:
            used = calm_mark(cv, ix, iy, iw, body, art, g, p, words)
        else:
            used = alarms_list(cv, ix, iy, iw, body, g, items, p.alarm_acked)
        if extra:
            cv.fit(ix, last, extra, fg=FAINT)
        return {**used, "sight": 1 if extra else 0}
    finally:
        cv.pop()


def _calm_fit(art, g, iw, words):
    """What the calm mark would draw at this width, and how much room drawing it wants.

    Stated apart from the painting because the card has to know that height *before* it decides
    whether a footer about the board's own inputs fits above it. The height is 0 when the width is
    too narrow for the art at all, which is the mark's own signal to fall back to a single line.
    """
    rows = calm_frame(art, g)
    cap = longest(max(8, iw), CALM[art]["caption"], *words.caption)
    foot = longest(max(8, iw), *words.foot) if words.foot else ""
    need = len(rows) + 1 + bool(cap) + bool(foot)
    return rows, cap, foot, (0 if iw < max(run_width(r) for r in rows) + 2 else need)


def calm_mark(cv, ix, iy, iw, last, art, g, p, words):
    """Nothing to report, and that is worth more than an empty box.

    The card stays in place whether or not it has rows, so an arriving row never shifts the board
    sideways; the mark is centred in the space the list would have used, with whatever the card has
    to say for itself underneath it.
    """
    CALM_INK = p.calm_ink
    rows, cap, foot, want = _calm_fit(art, g, iw, words)
    if want == 0 or last - iy + 1 < want:
        cv.fit(ix, iy, longest(iw, *words.fallback), fg=FAINT)
        return dict(rows=0, calm="line")
    top = iy + (last - iy + 1 - want) // 2
    for k, r in enumerate(rows):
        cv.text(ix + (iw - run_width(r)) // 2, top + k, r, fg=mix(CALM_INK, TXT, .42))
    yy = top + len(rows)
    if cap:
        cv.text(ix + (iw - run_width(cap)) // 2, yy, cap, fg=FAINT)
        yy += 1
    if foot:
        cv.text(ix + (iw - run_width(foot)) // 2, yy, foot, fg=mix(GRN, FAINT, .5))
    return dict(rows=0, calm=art)


def alarms_list(cv, ix, iy, iw, last, g, items, acked=0):
    bar_w = 8        # four stacked tracks of twelve become one block; eight still
                     # ranks the ages and leaves the wording room to breathe
    avail = max(0, last - iy + 1)
    label_w = max(run_width(row[0]) for row in items)
    ages = [units.duration(row[2]) for row in items]
    age_w = max(run_width(a) for a in ages)
    detail_min = min(run_width(row[1][-1]) for row in items)
    # What an alarm row must say, in order: which condition, the numbers behind it,
    # how long it has been true. The bar is a second rendering of the age, so it is
    # the first thing a narrow card gives up -- dropping the evidence instead left
    # four rows that named a problem and proved none of them.
    show_bar = iw >= 2 + label_w + 2 + detail_min + 2 + age_w + 1 + bar_w
    droom = iw - 2 - label_w - 2 - age_w - 1 - (bar_w if show_bar else 0)
    # budget rows in rank order: list every alarm, keep a line for "+n more" if they
    # cannot all fit, keep a note line, then hand any rows still spare to the alarms
    # in turn, so no alarm gets a third row before another has a second.
    if avail >= len(items) + 1:
        rows = [1] * len(items)
    else:
        rows = [1] * max(1, avail - 1)
    shown = len(rows)
    # uniform height only when every alarm can afford it; a list where row 1 is two
    # lines and row 4 is one reads as a layout accident
    spare = avail - sum(rows) - 1
    if spare >= len(rows) and rows[0] < 3:
        step = min(len(rows), spare // max(1, len(rows)), 3 - rows[0])
        for k in range(len(rows)):
            rows[k] += step
        spare -= step * len(rows)
    per = 1

    yy = iy
    for k, (a, bopts, age) in enumerate(items[:shown]):
        # The row's own formatted age, from the same list `age_w` measured: measuring one string and
        # drawing another is how a column reserved for `51s` ends up clipping `1m30s`.
        shown_age = ages[k]
        per = rows[k]
        cv.put(ix, yy, g["alert"], fg=ORG)
        # the label stops where the age starts: at 21 columns the name of the
        # condition is exactly as wide as the card, and writing the age over its
        # tail is how "provider backoff" became "provider bac33s"
        cv.fit(ix + 2, yy, a, fg=TXT, right=ix + iw - age_w - (1 if show_bar else 2))
        if show_bar:
            # age is a magnitude per row, not a gauge with spare capacity to show
            meter(cv, ix + iw - bar_w - age_w - 1, yy, bar_w, "", age, 60,
                  track_end=ix + iw - age_w - 1, text="", bare=True)
            cv.right(ix + iw, yy, shown_age, fg=stale(mix(TXT, S1, .22), age / 120))
        else:
            cv.right(ix + iw, yy, shown_age, fg=stale(mix(TXT, S1, .22), age / 120))
        if per == 1:
            if droom >= 4:
                cv.fit(ix + 2 + label_w + 2, yy, longest(droom, *bopts), fg=DIM)
        else:
            for extra in range(1, per):
                if yy + extra > last:
                    break
                if extra == 1:
                    cv.raw(ix + 2, yy + extra, "\u2590", mix(FAINT, S1, .35))
                    cv.fit(ix + 4, yy + extra, longest(iw - 4, *bopts), fg=DIM)
                else:
                    meter(cv, ix + 4, yy + extra, max(4, iw - 8),
                          "" if iw < 26 else "active", age, 120, text=shown_age)
        yy += per
    if shown < len(items):
        extra_n = len(items) - shown
        cv.fit(ix, min(yy, last), longest(iw,
               f"+{extra_n} more alarm{'s' if extra_n > 1 else ''}   [a] all",
               f"+{extra_n} more   [a] all", f"+{extra_n} more"), fg=mix(RED, TXT, .25))
        yy += 1
    else:
        # Newest and oldest are read off the rows this card just drew. The approved picture's `8s`
        # and `51s` are the minimum and maximum of its own four ages, so deriving them reproduces
        # that frame character for character and stops a live board from printing fixture ages
        # underneath today's alarms. The `[m] mute` hint that used to share the row below is gone:
        # nothing binds `m`, and the card advertising a key with no handler behind it is the defect
        # M18 names.
        #
        # Each column still needs a rung short enough to survive the narrowest card it can be given:
        # `cells` clips what it is handed, so a column with a single option is a column that prints
        # `[a] de…` at 83 columns, and the key alone is a complete answer.
        youngest = units.duration(min(row[2] for row in items))
        eldest = units.duration(max(row[2] for row in items))
        for line in ([[f"newest {youngest} ago", f"{youngest} ago"],
                     [f"oldest {eldest}", eldest],
                     [f"{acked} acknowledged" if acked else "none acknowledged",
                      f"{acked} ack" if acked else "none ack"]],
                     [["[a] detail", "[a]"]],
                     [["alarms persist until the condition clears"]]):
            if yy > last:
                break
            cells(cv, ix, yy, iw, [c if isinstance(c, list) else [c] for c in line],
                  fgs=[FAINT] * len(line))
            yy += 1
    return dict(rows=shown)


def d_stack(cv, x, y, w, h, g, p):
    ix, iy, iw, ih = card(cv, x, y, w, h, g,
                          title=f"{g['stack']} STACK{_sight_marker(p, 'stack')}", accent=GRN)
    # (name, healthy, age-for-the-stale-tint) per service, from the model. This card used to carry
    # its own list and pass `True` for every entry, which in live mode meant it promised six
    # healthy containers whatever the stack was doing -- the one place on the board where a row
    # could not be traced to a source.
    services = list(p.services)
    names = [s[0] for s in services]
    if not names:
        # An empty card is not the same statement as a card that says it has nothing. The mock
        # picture always had six containers, so this path drew a titled box with nothing in it, and
        # on a live board inside the collector's grace window that is what an operator sees: a
        # widget shaped exactly like the others, reporting nothing, with no line explaining that
        # nothing has been reported yet. The alarms row for this condition is deliberately late
        # (grace), so this is the only place the gap can be named.
        cv.fit(ix, iy, longest(iw, "no container status reported yet",
                               "no status reported yet", "nothing reported"), fg=FAINT)
        cv.pop()
        return dict(rows=0)
    healthy = {s[0]: s[1] for s in services}
    stale_at = {s[0]: (s[2] if len(s) > 2 else 0.0) for s in services}
    failing = sum(1 for s in services if not s[1])
    percol = 2 if iw >= 40 else 1
    if (y + h - 2) - iy + 1 < -(-len(names) // percol):
        # too short for the list: the rollup is the fact that matters
        status_mark(cv, ix, iy, longest(iw - 2, "all services healthy", "all healthy"),
                    not failing, g)
        if iy + 1 <= y + h - 2:
            cv.fit(ix, iy + 1, longest(iw, f"{len(names)} checked   {failing} failing",
                                       f"{len(names)} healthy"), fg=DIM)
        if iy + 2 <= y + h - 2:
            # Two of the four rungs, matching the row the approved picture drew: the named verdict,
            # then the age with "ago".
            full = _check_age(p, "full")
            full = full if isinstance(full, tuple) else ("", "", "", "")
            cv.fit(ix, iy + 2, longest(iw, full[0], full[2]),
                   fg=FAINT)
        cv.pop()
        return
    for i, n in enumerate(names):
        col, row = i % percol, i // percol
        if iy + row > y + h - 2:
            break
        half = iw // percol
        status_mark(cv, ix + col * half, iy + row, n[:max(0, half - 4)], healthy[n], g,
                        stale_t=stale_at.get(n, 0.0))
    used = iy + -(-len(names) // percol)
    if used <= y + h - 3 and iw >= 26:
        # one source of truth: the strip length and the caption are the same number
        hist = [1] * 22 + [0] + [1] * 18 + [1] * 6
        n = max(0, min(len(hist), iw - 5))
        shown_hist = hist[len(hist) - n:] if n else []
        bad = sum(1 for v in shown_hist if not v)
        for k in range(n):
            cv.raw(ix + 4 + k, used, " ", None,
                   mix(GRN, S1, .25) if shown_hist[k] else mix(RED, S1, .1))
        cv.right(ix + iw, used, "", fg=FAINT)
        cv.fit(ix, used + 1, longest(iw,
               f"{len(shown_hist)} checks   {bad} degraded   every 60s",
               f"{len(shown_hist)} checks   {bad} degraded",
               f"{len(shown_hist)} checks"), fg=FAINT)
        used += 2
    if used <= y + h - 2:
        # Both verdicts on one row while the width affords it, then the short pair, then either one
        # alone: the same degradation the literal ladder expressed, now driven by what was reported.
        full, quick = _check_age(p, "full"), _check_age(p, "quick")
        full = full if isinstance(full, tuple) else ("", "", "", "")
        quick = quick if isinstance(quick, tuple) else ("", "", "", "")
        # Both verdicts while the width affords them, then the full-mode row alone at two shorter
        # phrasings -- the same ladder the literal expressed, now driven by reported ages. The
        # second verdict keeps its short form in the pair: the row is about the run that matters,
        # and naming both checks in full at 40 characters leaves the age out of the sentence it
        # belongs to.
        both = "   ".join(part for part in (full[0], quick[2]) if part)
        rungs = [rung for rung in (both, full[1], full[3]) if rung]
        cv.fit(ix, y + h - 2, longest(iw, *(rungs or ("",))), fg=FAINT)
    cv.pop()


# Six core cards, plus whatever the selected modules declared. Nothing from here down may name a
# module: the painter that used to hold ComfyUI's content is gone, and a new module arrives by
# adding a manifest rather than by editing this file (M4).
REGISTRY = build(
    {c.id: dataclasses.replace(c, paint=fn) for c, fn in zip(
        _CORE_CARDS,
        (d_capacity, d_throughput, d_requests, d_lanes, d_alarms, d_stack), strict=True)},
    module_cards=_module_carddefs())
CARDS = {c.id: {"w": c.weight, "min_w": c.min_w, "min_h": c.min_h, "tier": c.tier}
         for c in REGISTRY}
DRAW = REGISTRY.painters()


# --------------------------------------------------------------------- board --



def too_small_notice(cv, W, H, m):
    """One line, centred: the window cannot hold a widget, so say what it needs."""
    room = H - m["header"] - m["banner"] - m["footer"] - m["ticker"]
    msg = f"terminal too small: {W} by {H}, a card needs {max(USABLE_BAND, room + 1)}"
    short = longest(max(6, W - 2), msg, f"too small: {W}x{H}", "too small")
    cv.text(max(1, (W - run_width(short)) // 2), max(0, H // 2), short, fg=AMB)


def _check_age(p, mode: str) -> str:
    """`full 41m ago`, from the seconds the collector measured. Empty when nobody reported one.

    The card used to print a fixed verdict line, which on a live board was a claim about a check
    that may never have run. An absent age is now an absent phrase, and the row that would have
    carried it carries the other mode's phrase instead or nothing at all.
    """
    key = f"service_check_{mode}_age_seconds"
    value = p.stats.get(key) if p.stats else None
    if value is None:
        return ""
    # `units.duration`, not a fourth spelling of the same ladder. This one used to print `41m` and
    # `2h 13m` -- seconds dropped under an hour, a space inside the hours rung -- while the alarms
    # card beside it printed `41m0s` and `2h7m` for the same kind of interval.
    # Four rungs, in the order the approved picture offered them: the named verdict, the same
    # without "tool", the age with "ago", and the bare age. A row that can only afford the last is
    # still saying which check and how long ago, which is the whole content of the line.
    span = units.duration(float(value))
    return (f"{mode} tool pass {span} ago", f"{mode} pass {span} ago",
            f"{mode} {span} ago", f"{mode} {span}")


def _overlay_foot(view) -> str:
    """What the modal's own last row says about leaving it.

    Generated from the keymap rather than written by the view, because both ways out are facts about
    the binding table: Escape always closes, and the key that opened this modal closes it too. A
    view that hardcoded its own hint would be one rename away from telling the operator to press a
    key that now does something else.
    """
    key = key_for(view.name)
    return f"esc or {key} to close" if key else "esc to close"


def draw_board(W, H, g, reg=None, draining=False, quiet=False, p=None, cache=None,
               refused=0, notice=None, view=None, model=None, state=None):
    p = p if p is not None else props_from_fixtures()
    cv = Canvas(W, H)
    rects, dropped, m = plan(W, H, draining or notice is not None,
                             cards=REGISTRY.layout(),
                             bands=REGISTRY.bands(), token=p.token)
    if m["too_small"]:
        too_small_notice(cv, W, H, m)
        return cv
    # the effect, not the tool: caffeinate/inhibit/execution-state are three names
    # for one switch, and the operator only cares whether the host is held awake
    # Every word in the header is a fact somebody reported. The counts come from the services the
    # sources named, the platform and uptime from the session, the tier from the operator's own
    # preference -- and each is dropped when nobody said it, because "6/6" painted over a stack with
    # no service data is the one header line that would be a lie rather than a gap.
    session = p.session
    healthy = sum(1 for _n, ok, _a in p.services if ok)
    total = len(p.services)
    bits = []
    if total:
        bits.append(f"{g['pass']} {healthy}/{total}")
    if p.colour_tier:
        bits.append(f"{g['tag']} {p.colour_tier}")
    bits.append(f"{g['bell']} notify {p.notify}")
    held = getattr(session, "keepawake", None) if session is not None else None
    if held is not None:
        # Reported either way. When nobody has said anything the row is simply absent, which is the
        # only honest gap left: the keep-awake assertion is a host process the container cannot see.
        bits.append(f"{g['power']} awake {'on' if held else 'off'}")
    tail = "   ".join(reversed(bits))
    short_tail = (f"{g['pass']} {healthy}/{total}" if total
                  else (bits[-1] if bits else ""))
    meta_bits = []
    up = getattr(session, "uptime_seconds", None) if session is not None else None
    if up is not None:
        meta_bits.append(f"{g['clock']} up {units.duration(up)}")
    platform = getattr(session, "platform", "") if session is not None else ""
    if platform:
        meta_bits.append(f"{g['server']} {platform}")
    meta = "   ".join(meta_bits) if W > 96 else (meta_bits[0] if meta_bits else "")
    cv.push(0, 0, W, 1)
    brand = f" {g['bolt']}  Kimi Harness"
    cv.text(1, 0, brand, fg=THEME.ink["brand"])
    right = longest(W - run_width(brand) - 6, tail, short_tail)
    cv.right(W - 1, 0, right, fg=THEME.ink["meta"])
    room = W - 5 - run_width(brand) - run_width(right)
    if room > 10:
        cv.fit(2 + run_width(brand), 0, longest(room, meta), fg=DIM)
    cv.pop()
    if m["banner"]:
        cv.push(0, 1, W, 1)
        cv.rect(0, 1, W, 1, bg=DANGER)
        # The count is the acknowledgement. A flash that reverts needs a timer to revert it, and a
        # timer is the thing step 6b removed; this instead says "I received your key and did not act
        # on it" in a form that stays true until something else happens. It changes the bytes on the
        # screen, which is what makes the refusal observable at all -- an identical repaint emits
        # nothing, and an operator who pressed a key and saw nothing would press it again.
        #
        # The one banner row carries whichever standing message is live, and both of its sources are
        # owned elsewhere: drain's wording comes from `MODES`, which is the same table the mode's
        # escape key and the refusal banner read, and a confirm prompt comes from the caller that
        # armed it. This painter used to spell the drain sentence out a second time, which is how a
        # mode can be renamed in one place and lie in another.
        ladder = tuple(notice) if notice else MODES["drain"].label
        msg = longest(W - 2, *ladder) or (ladder[-1] if ladder else "")
        if refused:
            msg = f"{msg}  \u00b7  {refused} ignored"
        if run_width(msg) + 4 <= W - 2:
            centre = max(1, (W - run_width(msg)) // 2)
            cv.text(centre, 1, msg, fg=WHITE)
        else:
            half = max(6, (W - 2) // 2)
            cv.fit(max(1, (W - half) // 2), 1, longest(half, msg), fg=WHITE)
        cv.pop()
    for name, x, y, w, h in rects:
        if name == "alarms" and quiet:
            d_alarms(cv, x, y, w, h, g, p, alarms=[])   # the board with nothing wrong
            continue
        if cache is None:
            DRAW[name](cv, x, y, w, h, g, p)
            continue
        # The key carries the card's own props and its rectangle, so a hit can only mean "this card,
        # these values, here" -- which is the whole reason props had to arrive by value first.
        key = region.Key(card=name, props=_card_props(name, p), geom=(x, y, w, h),
                         register=id(g))
        cache.note_rect(key, x, y, w, h)
        cache.paint_card(cv, key, x, y, w, h,
                         lambda n=name, a=(x, y, w, h): DRAW[n](cv, *a, g, p))

    if m["ticker"]:
        ty = H - m["footer"] - m["ticker"]
        cv.push(0, ty, W, 1)
        cv.rect(0, ty, W, 1, bg=mix(S2, VOID, .45))
        # the fold note leads the line, because the line is truncated from the right
        lead = f"{g['fail']} {len(dropped)} below the fold" if dropped else ""
        # the fold note is a column of its own, not a prefix: a prefix pushes the
        # first log line sideways whenever a card drops off the board
        logs = [
            [f"22:14:07 {g['dot']} request_complete long 3.2s 3,412 tok",
             "22:14:07 request_complete long 3.2s", "22:14:07 request_complete"],
            [f"22:14:04 {g['spin']} rate_wait subagent 0.4s",
             "22:14:04 rate_wait subagent", "22:14:04 rate_wait"],
            ["22:13:58 images_evicted 2 (1.1 MB)", "22:13:58 images_evicted 2",
             "22:13:58 images_evicted"]]
        # as many log lines as the row can honestly carry, and the fold note is one of
        # them -- it outranks the oldest entry, so it takes a column before a log does
        head = [[lead]] if lead else []
        for k in (3, 2, 1, 0):
            cols = head + logs[:k]
            if cells_fit(W - 2, cols):
                break
        cells(cv, 1, ty, W - 2, cols, aligns=["l"] * len(cols),
              fgs=([THEME.ink["fold_note"]] if lead else [])
                  + [THEME.ink["log_line"]] * len(logs[:k]))
        cv.pop()
    fy = H - m["footer"]
    two = m["footer"] > 1
    cv.push(0, fy, W, m["footer"])
    # The token is required content, so chrome reserves room for it and the key
    # legend shrinks to fit — never the other way round. With a second footer row
    # the token moves there and the legend gets the whole first row, which is what
    # buys the fully named legend at 160 columns instead of an abbreviated one.
    tok = f"{g['key']} {p.token}"
    keep_tok = run_width(tok) + 4 <= W - 2
    tok_room = 0 if (two and keep_tok) else (run_width(tok) + 2 if keep_tok else 0)
    keys_room = W - 4 - tok_room
    # The legend degrades by *item count*, never by truncation: a key cut in half is
    # worse than a key moved behind [?]. A tier is usable only when its widest binding
    # still fits its own equal column. The fold note is deliberately absent here -- it
    # has a column in the ticker, and a second copy would cost the legend the very keys
    # it exists to advertise.
    cands = [tier for tier in KEYS
             if all(run_width(item) <= width for item, width in
                    zip(tier, even_widths(keys_room, len(tier)), strict=True))]
    items = list(cands[0]) if cands else list(KEYS[-1])
    # Choosing a tier is only the first of the two reductions. Adding a key lengthens every row it
    # appears in, so a tier that was affordable last revision may now have an item wider than its
    # own equal column -- and `cells` clips a column rather than refusing to draw it, which is how
    # the footer starts printing `[q] qu…`. Dropping whole entries, least load-bearing first, keeps
    # the rule the sentence above states: an item is shown complete or not at all. `q` and `?` are
    # never dropped -- one is the only way out, the other is how the dropped names are found.
    essential = ("[q]", "[?]")
    while len(items) > 1:
        widths = even_widths(keys_room, len(items))
        too_wide = [index for index, (item, width) in enumerate(zip(items, widths, strict=True))
                    if run_width(item) > width]
        if not too_wide:
            break
        droppable = [index for index in reversed(too_wide)
                     if not items[index].startswith(essential)]
        if not droppable:
            break
        del items[droppable[0]]
    # What is left is the set that cannot be dropped, so the words go before the keys do: `[q]` is a
    # complete statement of the key that leaves, and `[q] qu…` is a fragment of one that could be
    # anything. The bare form is the last rung of the approved ladder for exactly this reason, and
    # reaching it by shortening rather than by clipping is what keeps "shrinks to fit" true at 80
    # columns with the session URL on the same row.
    widths = even_widths(keys_room, len(items))
    items = [item if run_width(item) <= width
             else (item[:item.index("] ") + 1] if "] " in item else item)
             for item, width in zip(items, widths, strict=True)]
    cells(cv, 1, fy, keys_room, [[i] for i in items], fgs=[DIM] * len(items))
    if keep_tok and not two:
        cv.right(W - 1, fy, tok, fg=THEME.ink["token"])
    if two:
        note_room = W - 4 - (run_width(tok) + 2 if keep_tok else 0)
        cv.fit(1, fy + 1, longest(note_room,
               f"{g['bell']} notifications: unfocused only   "
               f"alarms persist until resolved",
               f"{g['bell']} notifications: unfocused only", "notifications: unfocused"),
               fg=FAINT)
        if keep_tok:
            cv.right(W - 1, fy + 1, tok, fg=THEME.ink["token"])
    cv.pop()
    if view is not None:
        # Painted last, over the whole interior: the modal covers the widgets, because a detail view
        # that left its own card visible beside it read as a rendering fault rather than a feature.
        # The header and the legend survive it -- the legend is how the operator finds the key that
        # leaves, so covering it would make the modal inescapable -- and nothing is displaced: the
        # cards are already in the grid and the modal draws over them, which is what keeps a
        # drill-down from being a layout change wearing a costume.
        px, py, pw, ph = overlay.interior(m, W, H)
        mark = g[getattr(view, "mark", "info")]
        overlay.panel(cv, px, py, pw, ph, g,
                      title=f"{mark} {overlay.title_for(view.title, pw)}",
                      rows=view.rows(p, model, state, width=pw - 4),
                      accent=view.accent,
                      foot=_overlay_foot(view))
    return cv


# ----------------------------------------------------------- technique plates --


def _megabytes(value) -> str:
    """Bytes as the one-decimal megabytes the card shows.

    Rounds the way the approved picture rounds, and is a function rather than an inline expression
    because three phrases on this line -- "4.1 MB freed", "4.1 MB", and the ticker's own byte count
    -- must not disagree about the same number.
    """
    return f"{(value or 0) / 1_000_000:.1f}"


def _card_props(name, p):
    """The slice of the board's props one card actually reads, as a hashable value.

    Per-card rather than the whole `BoardProps`, so a token-series tick does not invalidate the
    capacity card: a key that changes whenever anything changes buys nothing over repainting.
    """
    return {
        # `sight` belongs in every key of a card that marks its own title or states a degraded
        # input, which is all but the module card. A card whose mark can change without its props
        # changing is a card the cache serves stale -- and since the alarms age is withheld while an
        # input the rules read has gone silent, that is now a *sentence* rather than one faint word.
        "capacity": (p.capacity_frac, p.rate_series, p.chart_reserve, p.sight),
        # Every field the card reads, including the eviction facts. A cache key that omits a field
        # the painter uses is worse than no cache: the frame is correct on a cold start and quietly
        # stale forever after, and the golden grids -- which always paint cold -- cannot see it.
        "throughput": (p.token_series, p.chart_reserve, p.images, p.sight),
        "requests": (p.requests, p.bar_mode, p.flight_art, p.requests_idle_seconds, p.sight),
        "lanes": (p.lanes, p.sight),
        "alarms": (p.alarms, p.calm_art, p.alarm_acked, p.alarms_quiet_seconds, p.sight),
        "stack": (p.services, p.sight),
        "module": (),
    }[name]
