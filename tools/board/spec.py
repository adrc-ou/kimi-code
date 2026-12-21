"""Conformance: the checks the approved mockup passed, run against the shipped board.

These are not unit tests of internals. Each one asserts something about the picture --
that no glyph crosses a card border, that a chart actually drew its axis, that the two
glyph tiers occupy identical cells, that every frame survives the round trip through the
terminal encoding -- and each exists because that specific thing went wrong during
design and nothing else noticed. The build runs them; ``python3 -m board --check`` runs
them too, so the deliverable can be verified on a machine that has never seen this repo.

Both modules are imported wholesale on purpose: a checker that names each helper it
needs would still have to be kept in step with the board's vocabulary, and this file is
the one place where reaching for everything is clearer than enumerating it.
"""

from __future__ import annotations

from ui.shell import emit
from board.cards import *  # noqa: F401,F403
from ui.audit.picture import *  # noqa: F401,F403

# The board's vocabulary is split across `ui` by layer; the checker's whole argument is that it sees
# the vocabulary under test without naming it, so each new layer joins the import list rather
# than the list being enumerated by hand (see this module's docstring for why that is deliberate).
from ui.chroma.math import *
from ui.chroma.theme import THEME  # noqa: F401,F403
from ui.chroma.tokens import *  # noqa: F401,F403
from ui.figure import *  # noqa: F401,F403
from ui.flow.columns import *  # noqa: F401,F403
from ui.flow.scale import *  # noqa: F401,F403
from ui.glyph.tier import *  # noqa: F401,F403
from ui.glyph.width import *  # noqa: F401,F403
from ui.grid.canvas import *  # noqa: F401,F403
from ui.model.dashboard import *  # noqa: F401,F403
from ui.widget.calm import *  # noqa: F401,F403
from ui.widget.chart import *  # noqa: F401,F403
from ui.widget.mark import *  # noqa: F401,F403
from ui.widget.meter import *  # noqa: F401,F403
from ui.widget.panel import *  # noqa: F401,F403


def frames():
    """(label, canvas) for every shape the spec was approved at, both tiers, both alarm states.

    The calm state is a shape the board takes, not a colour it wears: the `--quiet`
    frame leak was invisible for a whole conversion pass because every check here drew
    the alarmed board and nothing else.

    Repainted on every call, deliberately. Sharing one cached list would save about 5s
    of a 91s run, and it turned out to be the wrong trade twice over: the boards are
    mutable, and the falsifiability suite paints sabotaged ones on purpose, so a cache
    hands a poisoned board to whichever check runs next. A small win bought with shared
    mutable state is not a win (M1, M24).
    """
    out = []
    for tier, g in (("nerd", NF_G), ("plain", PLAIN_G)):
        for label, note, W, H, dr in SHAPES:
            for quiet in (False, True):
                out.append((f"{tier} {label} {note}{'' if not quiet else ' calm'}",
                            W, H, dr,
                            draw_board(W, H, g, draining=dr, quiet=quiet)))
    return out


def frame_states():
    """(label, canvas) over the size ladder, for the checks that only need one tier."""
    for label, _note, W, H, dr in SHAPES:
        for quiet in (False, True):
            for tier, g in (("nerd", NF_G), ("plain", PLAIN_G)):
                name = f"{tier} {label}{'' if not quiet else ' calm'}"
                yield name, W, H, dr, draw_board(W, H, g, draining=dr, quiet=quiet)


def resize_ladder(rows_step=2, cols_step=7):
    """Every size from under the floor to an extreme, both tiers, drain on and off.

    The approved shapes are seven; this walks the whole range so a layout bug cannot
    hide between two of them. The step sizes are the only reason the suite samples it:
    a coarser sweep still covers every band-height transition, because a band changes
    size one row at a time.

    `blind` walks the same ladder a second time with a lost input on the model. It is a
    geometry state of its own -- a card that marks its title is a card with a longer title, and
    the ALARMS card gains a row it only reserves when it can afford one -- and the state an
    operator meets during an outage is exactly the one a layout bug would want to hide in.
    """
    for tier, g in (("nerd", NF_G), ("plain", PLAIN_G)):
        for rows in range(6, 64, rows_step):
            for cols in range(20, 240, cols_step):
                for dr in (False, True):
                    for quiet in (False, True):
                        for blind in (False, True):
                            yield tier, cols, rows, dr, g, quiet, blind


#: The sight a blinded board is drawn with: one source not answering, one gone quiet. Both states
#: at once, because the ranking between them is a rule that only a frame can prove.
BLIND_SIGHT = (
    SourceSight(source="proxy", state="silent", noun="live figures",
                lost="no live figures", marker="no data",
                lost_long="the proxy is not answering, so no counter on this board is current",
                detail="connection refused"),
    SourceSight(source="host", state="stale", noun="stack status",
                lost="last refreshed 45s ago", marker="45s old",
                lost_long="containers, the session URL and the service checks come from the host, "
                          "and nothing new has arrived from it",
                age_seconds=45.0),
)


def ansi_round_trip(label, cv):
    """paint() -> vm() must reproduce the grid, cell for cell.

    This is the check that replaced the mock's HTML round trip. It is the stronger test
    as well as the relevant one: it exercises the encoder this program actually ships,
    so an escape sequence that a terminal would read differently from my own reader
    fails here instead of on a user's screen.
    """
    stream = emit.paint(cv)
    got = emit.vm(stream, cv.w, cv.h, base=cv.base)
    bad = []
    for y in range(cv.h):
        for x in range(cv.w):
            want = (cv.g[y][x][0], cv.g[y][x][1] or cv.base, cv.g[y][x][2] or cv.base)
            have = (got[y][x][0], got[y][x][1] or cv.base, got[y][x][2] or cv.base)
            if want != have:
                bad.append(f"{label}: cell {x},{y} painted {want!r} reads back {have!r}")
                if len(bad) > 4:
                    return bad
    # and the diff path, which is what a repaint after a resize-independent change uses
    partial = emit.paint(cv, None)
    if emit.vm(partial, cv.w, cv.h, base=cv.base) != got:
        bad.append(f"{label}: full and incremental encodes disagree")
    return bad


def incremental_matches_full(label, cv):
    """A diff repaint from a blank grid must equal the full repaint."""
    blank = Canvas(cv.w, cv.h, base=cv.base)
    stream = emit.paint(cv, blank)
    got = emit.vm(stream, cv.w, cv.h, base=cv.base)
    bad = []
    for y in range(cv.h):
        for x in range(cv.w):
            want = (cv.g[y][x][0], cv.g[y][x][1] or cv.base, cv.g[y][x][2] or cv.base)
            have = (got[y][x][0], got[y][x][1] or cv.base, got[y][x][2] or cv.base)
            if want != have and want[0] != " ":
                bad.append(f"{label}: diff path lost {want!r} at {x},{y}")
                if len(bad) > 4:
                    break
    return bad


SHAPES = [("232 × 58", "ultrawide", 232, 58, False),
         ("160 × 48", "the shape you described", 160, 48, False),
         ("160 × 48", "drain mode", 160, 48, True),
         ("128 × 38", "laptop", 128, 38, False),
         ("104 × 30", "small", 104, 30, False),
         ("86 × 62", "portrait", 86, 62, False),
         ("80 × 24", "support floor", 80, 24, True)]

def parity(nf, pl):
    """The two tiers must be identical in style and geometry; only glyphs may differ."""
    diffs = []
    for (la, _ma, cv1), (_lb, _mb, cv2) in zip(nf, pl, strict=True):
        if (cv1.w, cv1.h) != (cv2.w, cv2.h):
            diffs.append(f"{la}: size {cv1.w}x{cv1.h} vs {cv2.w}x{cv2.h}")
            continue
        f1, f2 = cv1.fingerprint(), cv2.fingerprint()
        for y in range(cv1.h):
            for x in range(cv1.w):
                if f1[y][x] != f2[y][x]:
                    diffs.append(f"{la}: style at {x},{y} {f1[y][x]} vs {f2[y][x]}")
        if cv1.content_extent() != cv2.content_extent():
            diffs.append(f"{la}: content extent {cv1.content_extent()} vs "
                         f"{cv2.content_extent()}")
    return diffs


def tone_audit(cv):
    """Two failures the eye reports and the bounds check cannot: a rule drawn on top
    of data, and any cell inside a card left with no background of its own."""
    rules = set("─│┄╌┆┤┴┼╍")
    on_data, unset = [], []
    for y, row in enumerate(cv.g):
        for x, (ch, _fg, bg) in enumerate(row):
            # a threshold that crosses the data is doing its job; a gridline is not
            if cv.owner[y][x] in ("reference", "axis"):
                continue
            if ch in rules and bg not in (S1, VOID, S2, S3, None) and bg is not None:
                on_data.append((x, y, ch, bg))
            if bg is None and ch != " ":
                unset.append((x, y, ch))
    return on_data, unset


CONTRAST_RULES = [
    ("primary text on card", TXT, S1, 7.0),
    ("secondary text on card", DIM, S1, 4.5),
    ("tertiary text on card", FAINT, S1, 3.0),
    ("axis text on card", AXIS, S1, 3.0),
    ("white on the drain banner", WHITE, DANGER, 4.5),
    ("banner distinct from the card surface", DANGER, S1, 2.5),
    ("alarm rail on the page void", RED, VOID, 3.0),
    ("signal red as ink", RED, S1, 4.5),
    ("calm meter fill on card", ACC, S1, 3.0),
    ("card lifts off the page", S1, VOID, 1.22),
    ("title strip separates from the card", S2, S1, 1.10),
    ("plot separates from the card", THEME.surface["plot"], S1, 1.25),
    # A channel is a boundary, not a value: the fill and its head carry the reading, so
    # the well only has to be findable. The floor used to be 1.15, which the lightest
    # readable groove could not beat without out-shouting the bar it was framing.
    ("meter groove separates from the card", S3, S1, 1.10),
    ("title text on the strip", TXT, S2, 7.0),
    # every series colour is solved to the same weight against its own ground, so a
    # pale accent can't wash out and a loud one can't shout (see data_fill)
    # The series colours are the dealt identities, not a second list of hex values: the table used
    # to restate the palette here, which meant a retheme had to be done in two places and the check
    # would pass either way -- passing on a value nobody paints is the failure mode M11 is about.
    *[("series on its plot ground", data_fill(a, THEME.surface["plot"]),
       THEME.surface["plot"], 3.0)
      for a in sorted(set(THEME.identity.values()))],
    ("rule on card", GRID_SOFT, S1, 1.5),
    ("meter body on its groove", alpha(ACC, S1, METER_BODY), S3, 1.5),
    ("meter head on its body", ACC, alpha(ACC, S1, METER_BODY), 1.4),
    ("meter head on the card", ACC, S1, 3.0),
]


def contrast_lint():
    from ui.chroma.math import contrast
    return [f"{name}: {contrast(a, b):.2f} < {want}"
            for name, a, b, want in CONTRAST_RULES if contrast(a, b) + 1e-9 < want]


def cell_audit(secs):
    """One character per cell: a multi-char cell means something wrote through raw()."""
    out = []
    for label, _m, cv in secs:
        for x, y, ch in assert_single_cells(cv)[:3]:
            out.append(f"{label}: multi-char cell {ch!r} at {x},{y}")
    return out


def surface_audit(W, H, g, draining):
    """Every cell inside a card rectangle must carry the card's own surface.

    A hole here paints the page void straight through the card, which is the one
    visual defect no overlap check can see.
    """
    cv = draw_board(W, H, g, draining=draining)
    holes = []
    for name, x, y, w, h in plan(W, H, draining)[0]:
        for j in range(y + 1, y + h - 1):
            for i in range(x + 1, x + w - 1):
                if cv.g[j][i][2] == VOID:
                    holes.append(f"{label_of(W, H)}: {name} void cell at {i},{j}")
    return holes


def fill_report(W, H, g, draining):
    """Rows inside each card that carry neither ink nor paint: dead space."""
    cv = draw_board(W, H, g, draining=draining)
    out = []
    for name, x, y, w, h in plan(W, H, draining)[0]:
        dead = 0
        for j in range(y + 2, y + h - 1):
            cells = cv.g[j][x + 1:x + w - 1]
            if all(c[0] == " " and c[2] in (S1, None) for c in cells):
                dead += 1
        out.append((name, dead, max(1, h - 3)))
    return out


def label_of(W, H):
    return f"{W}x{H}"


def token_visible(nf_secs):
    bad = [label for label, _m, cv in nf_secs
           if "token=" not in cv.plain().replace(" ", "")]
    return bad


def chart_audit():
    """Every plot must actually carry an axis.

    area_chart places its tick labels using the step it derived from the data, so a
    component that quietly lost its scale still paints a perfect-looking rectangle --
    and a missing axis is invisible in a screenshot until you go looking for it. This
    reads the report the chart returns rather than trusting the picture.
    """
    bad = []
    for series, ceil, unit, hue in ((RATE_SERIES, 332, "{}k", ACC),
                                    (TOK_SERIES, None, "{}", GRN)):
        for W in (108, 73, 57, 40, 26):
            for rows in (14, 11, 9, 7, 5, 4):
                cv = Canvas(W + 12, rows + 6)
                rep = area_chart(cv, 2, 1, W, rows, series, ceiling=ceil, unit=unit,
                                 marks=TIME_MARKS, colour=hue)
                labs, rr = rep["labels"], rep["rows"]
                if rr < 3:
                    continue
                want = 3 if rr >= 9 else 2
                if len(labs) < want:
                    bad.append(f"W={W} rows={rows} ceiling={ceil}: {len(labs)} axis "
                               f"labels, want {want} -> {labs}")
                    continue
                vals = [float(_t.replace("k", "") or 0) for _r, _t in labs]
                if any(b <= a for a, b in zip(vals, vals[1:], strict=False)):
                    bad.append(f"W={W} rows={rows}: axis not rising -> {labs}")
                ys = [_r for _r, _t in labs]
                if any(b >= a for a, b in zip(ys, ys[1:], strict=False)):
                    bad.append(f"W={W} rows={rows}: axis rows collide -> {labs}")
                step = rep["step"]
                if step <= 0 or step > rep["top"]:
                    bad.append(f"W={W} rows={rows}: step {step} of top {rep['top']}")
                for v in vals:
                    if abs(v / step - round(v / step)) > 1e-6:
                        bad.append(f"W={W} rows={rows}: label {v} is not a multiple "
                                   f"of the step {step}")
                eff = rep["ceiling"]
                if eff is None and ceil and rr >= 6:
                    bad.append(f"W={W} rows={rows}: a {rr}-row plot dropped its limit "
                               f"line for no reason")
                if eff and vals and vals[-1] < eff:
                    bad.append(f"W={W} rows={rows}: top label {vals[-1]} below the "
                               f"ceiling {eff}, so the limit line is off the scale")
    return bad


def bar_channel_audit():
    """The switch and the pixels must agree.

    A default was flipped, the build stayed green, and the board was unchanged --
    the edit had not applied, and nothing looked at the rendered cells. This does.

    It takes its `bar_mode` and its rows from the props the painter takes them from,
    not from the module globals, so a board painted from any other props can be
    audited too (step 4's rule: a check receives its data like everything else).
    """
    bad = []
    p = props_from_fixtures()
    mode = p.bar_mode
    cv = draw_board(160, 48, NF_G, p=p)
    x, y, w, h = [r for r in plan(160, 48)[0] if r[0] == "requests"][0][1:5]
    hdr = "".join(cv.g[y + 2][c][0] for c in range(x, x + w))
    want_col = "carried" if mode == "numbers" else "bar"
    if want_col not in hdr:
        return [f"bar_mode={mode}: the {want_col!r} column is not in the header"]
    if mode != "numbers" and "carried" in hdr:
        return [f"bar_mode={mode}: both a bar and its numbers are claimed"]
    bx = x + hdr.index(want_col)
    rows = [sum(1 for c in (cv.g[yy][t2][2] for t2 in range(bx, bx + 9)) if c == S3)
            for yy in range(y + 3, y + 8)]
    heads = [any((cv.g[yy][t2][2] or S1) not in (S1, S3) for t2 in range(bx, bx + 9))
             for yy in range(y + 3, y + 8)]
    if mode == "channel":
        # a bar at 98% of its own column has no spare track left, so "no grooves in
        # that row" is correct there; what would be wrong is a row that is nowhere
        # near full and still shows no channel, or channels that do not grow as the
        # fills shrink (the rows are sorted by pressure, so the counts must follow)
        fracs = [r[5] for r in sorted(p.requests, key=lambda r: -r[5])][:len(rows)]
        for f, g in zip(fracs, rows, strict=False):
            if g == 0 and f < 0.93:
                bad.append(f"channel mode: a {f:.0%} bar drew no empty track")
        if any(b < a for a, b in zip(rows, rows[1:], strict=False)):
            bad.append(f"channel mode: grooves do not grow as fills shrink {rows}")
    if mode == "bar" and any(rows):
        bad.append(f"bar_mode=bar but {rows} groove cells were painted")
    if mode != "numbers" and not any(heads):
        bad.append("no bar fill rendered at all in the bar column")
    return bad


def legend_audit():
    """The quit affordance may shrink, but a footer with no legend in it is a trap."""
    bad = []
    for label, _m, W, H, dr in SHAPES:
        cv = draw_board(W, H, NF_G, draining=dr)
        _r, dropped, m = plan(W, H, dr)
        fy = H - m["footer"]
        row = "".join(cv.g[fy][x][0] for x in range(W)).strip()
        if "quit" not in row and "q]" not in row and len(row) > 12:
            bad.append(f"{label}: footer carries no quit key -> {row[:70]!r}")
    return bad


def meter_alignment_audit():
    """Every row of a meter group must share one track origin and one track end."""
    from ui.grid.canvas import Canvas as C
    from ui.widget.meter import meter_group as mg
    bad = []
    groups = [("capacity", [("out/min", 178200, 180000), ("requests", 4, 16),
                            ("subagent", 5, 5)]),
              ("compact", [("reserved", 178200, 180000), ("hold", 4, 16), ("subagent", 5, 5)])]
    for iw in (26, 30, 36, 50, 76, 110):
        for name, items in groups:
            cv = C(iw + 2, 6)
            cv.push(1, 1, iw, 4)
            mg(cv, 1, 1, items, iw)
            spans = []
            for k in range(len(items)):
                cells = [x for x in range(1, iw + 1)
                         if cv.g[1 + k][x][2] not in (None, S1, VOID)]
                spans.append((min(cells, default=None), max(cells, default=None)))
            lefts = {s[0] for s in spans}
            rights = {s[1] for s in spans}
            if len(lefts) != 1 or len(rights) != 1:
                bad.append(f"iw={iw} {name}: spans {spans}")
            elif spans[0][1] is not None and spans[0][1] - spans[0][0] < 2:
                bad.append(f"iw={iw} {name}: track only {spans[0][1]-spans[0][0]+1} wide")
    return bad


# ------------------------------------------------------------------ wrappers --
# The audits were written against the mock's build loop, which fed them lists of
# (label, canvas) pairs. These adapt them to `frames()` without changing what any of
# them looks for.

def _tone():
    bad = []
    for label, _W, _H, _dr, cv in frames():
        on_data, unset = tone_audit(cv)
        bad += [f"{label}: rule {ch!r} at {x},{y} sits on {bg}" for x, y, ch, bg in on_data[:3]]
        bad += [f"{label}: ink {ch!r} at {x},{y} has no background" for x, y, ch in unset[:3]]
    return bad


def _surface():
    bad = []
    for label, _W, _H, dr, cv in frames():
        tier = NF_G if label.startswith("nerd") else PLAIN_G
        bad += [f"{label}: {h}" for h in surface_audit(cv.w, cv.h, tier, dr)]
    return bad


def _legibility():
    bad = []
    for label, _W, _H, _dr, cv in frames():
        for hit in legibility_audit(cv)[:4]:
            bad.append(f"{label} {hit['ch']!r} {hit['fg']} on {hit['bg']} = "
                       f"{hit['got']} < {hit['want']}")
    return bad


def _dead():
    bad = []
    for label, _W, _H, dr, cv in frames():
        tier = NF_G if label.startswith("nerd") else PLAIN_G
        for name, n, total in fill_report(cv.w, cv.h, tier, dr):
            if n > max(1, total // 4):
                bad.append(f"{label}: {name} leaves {n} of {total} rows empty")
    return bad


def _parity():
    nf, pl = [], []
    for label, _W, _H, _dr, cv in frames():
        (nf if label.startswith("nerd") else pl).append((label, None, cv))
    return parity(nf, pl)


def _token():
    return token_visible([(label, None, cv) for label, _W, _H, _dr, cv in frames()
                          if label.startswith("nerd")])


def _ansi():
    bad = []
    for label, _W, _H, _dr, cv in frames():
        bad += ansi_round_trip(label, cv)
        bad += incremental_matches_full(label, cv)
    return bad


def _ladder(rows_step=2, cols_step=7):
    """Every size on the ladder must paint without crossing a border or crashing.

    Drawn twice per size -- once seeing everything, once missing two inputs -- because a marker and
    a reserved row are layout the healthy sweep never reaches.
    """
    bad = []
    for tier, cols, rows, dr, g, quiet, blind in resize_ladder(rows_step, cols_step):
        state = "blind" if blind else "sighted"
        try:
            props = (dataclasses.replace(props_from_fixtures(), sight=BLIND_SIGHT)
                     if blind else None)
            cv = draw_board(cols, rows, g, draining=dr, quiet=quiet, p=props)
        except Exception as exc:                        # a resize must never crash
            bad.append(f"{tier} {cols}x{rows} dr={dr} quiet={quiet} {state}: "
                   f"{type(exc).__name__}: {exc}")
            continue
        if cv.overflow:
            bad.append(f"{tier} {cols}x{rows} dr={dr} quiet={quiet} {state}: "
                       f"{len(cv.overflow)} draws outside their card, first {cv.overflow[0]}")
        if cv.collide:
            bad.append(f"{tier} {cols}x{rows} dr={dr} quiet={quiet} {state}: "
                       f"{len(cv.collide)} overwrites, first {cv.collide[0]}")
    return bad


def frame_check():
    """Every card that was placed must actually have a frame drawn around it.

    A widget that leaks the bound card() pushed does not raise -- it silently clips the
    ornaments of every card drawn after it, leaving their text floating unframed. That is
    what --quiet did to STACK and MODULES, and no other check in this file noticed.
    """
    bad = []
    for label, W, H, dr, cv in frame_states():
        rects, dropped, m = plan(W, H, dr)
        for name, x, y, w, h in rects:
            if h < 3 or w < 6:
                continue
            if cv.g[y][x][0] == " ":
                bad.append(f"{label}: {name} has no top-left corner -- a bound leaked "
                           f"earlier in this board")
            elif cv.g[y + 1][x + w - 1][0] != "\u2502":
                bad.append(f"{label}: {name} has no right border")
        if len(cv.bounds) != 1:
            bad.append(f"{label}: {len(cv.bounds) - 1} card bounds were never popped")
    return bad


def calm_holds_space_check():
    """The whole point of the calm mark: the board does not move when alarms clear."""
    bad = []
    for label, _note, W, H, dr in SHAPES:
        for tier, g in (("nerd", NF_G), ("plain", PLAIN_G)):
            loud = draw_board(W, H, g, draining=dr, quiet=False)
            calm = draw_board(W, H, g, draining=dr, quiet=True)
            rects, dropped, _m = plan(W, H, dr)
            for name, x, y, _w, _h in rects:
                same_box = (loud.g[y][x][0] != " ") == (calm.g[y][x][0] != " ")
                if not same_box:
                    bad.append(f"{tier} {label}: {name} is framed in one alarm state "
                               f"and not the other")
    return bad


CHECKS = (
    ("overflow", lambda: [(label, o) for label, *_rest in frames()
                         for o in _rest[-1].overflow]),
    ("collision", lambda: [(label, c) for label, _W, _H, _dr, cv in frames()
                          for c in cv.collide]),
    ("multi-char cell", lambda: cell_audit(
        [(label, None, cv) for label, _W, _H, _dr, cv in frames()])),
    ("tone", _tone),
    ("surface void", _surface),
    ("legibility", _legibility),
    ("dead space", _dead),
    ("contrast", contrast_lint),
    ("chart axis", chart_audit),
    ("key legend", legend_audit),
    ("bar channel", bar_channel_audit),
    ("meter alignment", meter_alignment_audit),
    ("calm art", calm_audit),
    ("card frames", frame_check),
    ("calm holds space", calm_holds_space_check),
    ("tier parity", _parity),
    ("token visible", _token),
    ("ansi round trip", _ansi),
    ("resize ladder", _ladder),
)


def check(ladder=(2, 7)):
    """Every conformance check, as {name: [failures]}.

    ``ladder`` is the (row, column) sampling stride for the size sweep; the default is
    the full sweep that ``--check`` runs.
    """
    out = {}
    for name, fn in CHECKS:
        out[name] = fn(*ladder) if name == "resize ladder" else fn()
    return out


def report():
    total = 0
    for name, items in check().items():
        total += len(items)
        print(f"  {'ok  ' if not items else 'FAIL'} {name:16} {len(items)}")
        for first in items[:3]:
            print("        ", str(first)[:96])
    print(f"\n  {'PASS' if not total else 'FAIL'}: {total} problems")
    return 1 if total else 0
