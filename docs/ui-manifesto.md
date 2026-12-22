# Interface manifesto

The governing principles for every interactive surface the harness draws: the launch
flow, the running dashboard, the embedded shell, and any confirmation or overlay on
the way between them. It exists because those surfaces have already been built twice
in this repository — `tools/tui/` (7,031 lines) for the launch flow and `dashboard/`
(3,144 lines) for the board — and the two share a purpose but not a single primitive.
Nothing below is aspirational vocabulary. Each principle is numbered so that
[dashboard architecture](dashboard-architecture.md) can cite it, each is earned by a
failure this project actually had, and each names the check that keeps it true.

Two bodies of prior art are cited throughout. [Textual](https://textual.textualize.io/guide/design/),
[Ratatui](https://ratatui.rs/concepts/layout/), [Bubble Tea](https://github.com/charmbracelet/bubbletea)
and [Ink](https://github.com/vadimdemedes/ink) are the mature TUI frameworks; Material 3,
Radix and [Atomic Design](https://atomicdesign.bradfrost.com/chapter-2/) are the design-system
ones. Adopting an idea from them is noted at the principle that carries it. Where a
principle deliberately goes against one of them, the reason is stated, because an
unexplained divergence from good practice is indistinguishable from ignorance of it.

## 0. The one sentence

**A frame is a pure function of state, painted through a declared design system, in a
terminal the operator resized, at a cost proportional to what changed.**

Every principle below is that sentence unpacked one clause at a time.

## 1. Structure

### M1 — A frame is a pure function of state

Nothing that draws may read ambient or module-level configuration, and nothing that
draws may keep a secret. Give a painter the same state twice and it must produce the
same cells; give it different state and it must not reach outside its arguments to
find out.

*Earned by:* six of the board's painter functions read ten module-level fixtures —
`d_capacity` reaches for `CAP_FRAC`, `CHART_RESERVE`, `RATE_SERIES` and `TIME_MARKS`;
`d_throughput` for `TOK_SERIES` and two of the same; `d_requests` for `REQUESTS`,
`BAR_COLS` and `BAR_MODE`; `d_alarms` for `ALARMS_NOW` and `CALM_ART`; `calm_mark` for
`CALM_INK` and `CALM_QUIET`; and `draw_board` itself for `DRAW`, `KEYS` and
`TOKEN_TEXT`. The consequence is not stylistic. The conformance checker is infected the
same way — `spec.py` star-imports `BAR_MODE` and then branches its assertions on it — so
a check that depends on ambient configuration cannot be run against two configurations
in one process, and a widget can only be exercised by mutating a global and hoping the
next call reads the new value.

*Kept by:* the painter type signature (no zero-argument data reads), plus a source
check that fails on a free-variable reference into the fixture namespace.

*And demonstrated, in the act of writing this:* step 0's golden store was tested by
patching module globals to prove the check can fail (M24). Patching `canvas.ACC` was
caught with coordinates. Patching `board.CAP_FRAC` and `board.CALM_ART` was **invisible** —
not because the goldens were weak, but because those names are bound as *default
arguments* (`def d_capacity(cv, x, y, w, h, g, frac=CAP_FRAC)`), so the value the painter
actually uses was frozen at import time and no caller, test or otherwise, can reach it.
That is M1 not as a style preference but as a hard untestability: a widget whose inputs
are default arguments has exactly one legal state, and the fixture has fused with the
code so thoroughly that the difference between "the board shows 68.1%" and "the board is
a board that shows 68.1%" has been erased. Step 4's acceptance criterion is therefore not
"the painters take props" but "the two sabotage patches above are detected".

### M2 — State flows one way, through named seams

Sources feed a model. The model feeds geometry. Geometry feeds a cell grid. The grid
feeds bytes. Each layer may read the layer above it and never reads below, sideways,
or into the layer after it. A painter that computes a percentage is a painter that
will disagree with the widget beside it that computed the same percentage differently.

*Earned by:* `board.py` stores `"66,500 ea"` and `"27.9%"` inside its fixture rows —
presentation baked into the data at the boundary where the data is declared. The real
dashboard will receive numbers from the proxy and have to un-format them to compare,
sort or scale them.

*Kept by:* the seam types in the architecture document, and the rule that a
formatting function is called by exactly one of the two layers on either side of it.

### M3 — The five-stage hierarchy is vocabulary, not a diagram

Borrowed wholesale from [Atomic Design](https://atomicdesign.bradfrost.com/chapter-2/):
atoms combine into molecules, molecules into organisms, organisms into templates,
templates into pages, and the point of the naming is that *the hierarchy is legible
from the name*, which "component" and "module" cannot both mean at once. In a terminal
the stages are:

| Stage | Here it is | Rule |
| --- | --- | --- |
| atom | a glyph, a colour token, a duration string | knows nothing of layout |
| molecule | a meter, a sparkline, a figure, a label ladder | declares how it wants, gets what it can |
| organism | a card | owns a frame and one subject |
| template | the band plan | owns placement, knows no subject |
| page | a painted screen at a size | a fixture, and the thing the tests assert on |

Brad Frost's own caveat applies and is adopted with it: this is a mental model, not a
build order, and "it would be foolish to design buttons and other elements in
isolation, then cross our fingers" — which is exactly how `dashboard/canvas.py` came to
be one 1,260-line file holding 42 functions, 34 constants and a canvas class, in which
the colour mathematics, the Unicode width table, the cell grid, twelve drawing helpers,
the chart scales, the figlet renderer and the conformance audits sit at one level with
no boundary between any of them. Nothing in it is unreachable, and nothing in it is
reusable either, because nothing in it has a declared stage.

### M4 — Extensibility is a registry, never an `if`

The harness's module philosophy already says this in shell: *no central registry or
core edit is needed* to add a module
([`docs/modules.md`](modules.md)). The interface must honour it. A module contributes
declared surface — a card, meters, an action — and the core draws whatever was
declared. The core that contains `if module_id == "comfyui"` cannot gain a second
module without an edit to core, and today's board does contain exactly that: `d_module`
is hardcoded ComfyUI.

*Precedent:* pcp-htop reads additional meter, column and screen-tab definitions from
config files at startup, and htop's own setup screen lets the operator choose which
meters appear in which order. Both are registry-driven, and both predate this project.
Radix Primitives make the same argument for the web: ship the behaviour, decline to
ship a look.

*Kept by:* a conformance check that paints a board from a registry containing a
module the core has never heard of, and requires it to appear.

## 2. Time and change

### M5 — Poll the sources on a schedule; never poll the renderer

The renderer is woken by state, not by a clock. Bubble Tea states the discipline
plainly: it *does not poll for redraws* — a message arrives, `Update` returns a new
model, the view is rendered, and between messages it waits
([bubbletea](https://github.com/charmbracelet/bubbletea)). Timers belong to the thing
that is being timed: the proxy's stats poller schedules itself, and if nothing it
reports changed, it changes no state and the screen never repaints.

*Earned by:* `app.py` used to set `IDLE_REPAINT = 20.0` and select on stdin with a
20-second timeout purely to re-assert a frame nobody asked for -- a poll loop wearing
an event loop's coat. Step 6b deleted it. The size of the thing was measured rather
than argued: with the timer restored, an idle board emits 171,402 bytes over six quiet
seconds; without it, under 64. `tests/test_ui_idle.py` asserts the second number and is
proven to fail on the first, because an idle-session guarantee nobody can observe is a
comment, not a contract.

*Kept by:* `RenderCount` in `ui.shell.loop`, and `tests/test_ui_idle.py`, which runs the
real program under a pty and counts bytes rather than trusting the code path. The loop's
own unit tests prove a starved waiter yields no paint; only the running program proves no
timer is still hiding behind it.

### M6 — Coalesce; never paint the same frame twice

An update that changes three figures is one repaint, not three. Textual makes this a
language feature: a reactive attribute carries `repaint=` and `layout=` flags and
*several changes in one turn collapse into one refresh*
([design guide](https://textual.textualize.io/guide/design/)). Preact Signals calls the
same mechanism `batch()` and notes that nested batches flush only after the outermost
callback returns ([signals](https://preactjs.com/guide/v10/signals/)).

*Kept by:* the message loop being the only place a paint can be issued, and a test
that sets five values inside one batch and asserts one paint.

### M7 — Derive everything that can be derived

State that exists in two places drifts apart, so the model holds the inputs and
computed values, never a figure a widget could have produced. This is Preact's stated
key principle — "deriving as much state as possible ensures that your state always
has a single source of truth... as there are less places to worry about" — and it is
also the cheapest possible insurance for a dashboard where a rate, its percentage,
and its colour all describe one number.

A consequence worth stating because it will surprise someone: derived values are lazy,
so a derived figure nobody looks at costs nothing. A card the operator has never
opened should not be paying for its own statistics.

### M8 — The layout does not move under the operator

An interface that re-arranges itself in response to conditions the operator cannot
see and did not ask for is worse than an interface that shows less. This is not taste,
it is the answer to a specific question in the design phase: a dashboard whose hero
swapped between "speed" and "problems" depending on a heuristic would make the
operator hunt for the figure they were already looking at, which defeats the purpose
of having a fixed display at all. So:

- position is stable while the terminal size is stable, without exception;
- what changes is *detail within a slot*, not *which slot holds what*;
- a state change may recolor, annotate, or raise an alarm card, and an alarm card
  holds its own space rather than pushing neighbours;
- the operator may opt into automatic emphasis, in Settings, and the default is off.

*Kept by:* the same golden grids at the same size twice, with a mutating model between
them, asserting that the set of card rectangles is unchanged.

## 3. Cost

### M9 — Recompute cheap, transmit little

Both halves, and they are independent. Textual caches what a widget renders and marks
`_dirty_regions`; Ratatui instead rebuilds the whole buffer and then `Buffer::diff`s
it against the previous frame and writes only what changed
([ratatui](https://ratatui.rs/concepts/layout/)). Ink takes the third route: it skips
the update entirely when the frame string equals the last one
([ink](https://github.com/vadimdemedes/ink)).

The measurements decide which of these a pure-Python board can afford, and they are
not close (160×48, this repository, one machine, repeatable with the commands in
§7 of the architecture document):

| What was measured | Cost |
| --- | --- |
| full immediate-mode rebuild | 48.2 ms/frame |
| …of which the seven cards, repainted into one shared canvas | **40 ms (≈85%)** |
| …of which allocating the grid | 1.2 ms |
| …of which text-metric calls, overlapping the above | 23.3 ms (47.6%) |
| `ansi.paint` full frame, no previous | 8.4 ms, 54,934 bytes |
| same frame, one cell actually changed | 4.2 ms, **390 bytes** |

A digit changing already costs 390 bytes on the wire — the diff is live in production,
`run()` passes the previous grid — and it should not cost 48 ms to *find out* that
only a digit changed. That is the diagnosis, and it is narrower and worse than "adopt
diffing", because the good half is already done: **83% of every frame is repainting seven
cards, and in steady state most of them had nothing to repaint.** Immediate mode is
affordable when the whole buffer is a C struct; in Python the work is 7,680 tuples
examined and mostly rewritten, by hand, per frame. So the honest choice is **Ratatui's
byte-level diffing — kept — with Textual's dirty-region bookkeeping added underneath**:
retain each card's surface, invalidate by card, and stop rebuilding the six that did not
move. The earlier instinct in this project's notes was that a flat buffer is simpler and
therefore better here; what the measurements show is that a flat buffer was never the
problem, and that flattening it was mistaken for not rebuilding it.

*Earned by:* the table above, by `is_wide` scanning 61 Unicode ranges linearly per
character 484,380 times per frame — written to fix a real crash, its cost never measured
until now — and by `spec.py`'s `resize_ladder`, which paints 7,424 of these frames, so
that validating one change against both tiers takes seven and a half measured minutes.
That is the price of the principle being ignored, paid by the person who has to decide
whether to run the checks at all (M24).

*Kept by:* a performance budget asserted in CI at a fixed cell count, not a wall-clock
assertion a loaded runner could fail for reasons unrelated to the code.

### M10 — Bound the work, then bound the burst

Every source has a stated interval and every interval has a reason. A figure that
moves 60 times a second is not more informative than one that moves twice a second;
it is harder to read and more expensive to produce. The operator should be able to
predict the cost of the interface from its documentation, which means the frame
budget is a published property of the design, not an emergent one.

## 4. Appearance

### M11 — Three token tiers, and legibility is computed, not proofread

Material 3's answer to "when is a colour allowed to be referenced by name" is a strict
three-tier ladder — reference tokens, then system tokens, then component tokens — and
its colour system is organised into *roles* that come in pairs, a container and the
`on-container` ink that is legible on it
([design tokens](https://m3.material.io/foundations/design-tokens),
[roles](https://m3.material.io/styles/color/roles)). Textual solves the same problem
mechanically: a theme declares eleven base colours and the framework *generates* the
lightened and darkened shades, the muted variants blended 70% into the background, and
a `$text-*` series guaranteed legible on its own muted background
([design guide](https://textual.textualize.io/guide/design/)).

This project already does that work ad hoc and in the wrong order: `TAB_INK` is computed
so title text survives its own accent strip, `data_fill` solves for a 3.2:1 ratio against
whatever the card is, the meter groove has a 1.10 luminance floor and the plot a 1.25
one. Every one of those is a legibility *guarantee* written as a constant at the place it
happened to be needed, and every one is recomputed at paint time rather than proven once
at startup. Adopt them as the contract of the theme layer: **ask for a role, receive a
colour that is legible on the surface that role lives on, and have the guarantee fail
loudly at resolve time if it cannot be met.**

The ladder has exactly three rungs, and the count of values at the bottom is finite and
measured: `canvas.py` today declares 21 hex constants and 34 constants altogether, which
is the entire vocabulary a painted board uses — 86 distinct `(fg, bg)` pairs reach the
terminal out of those 21 values. That is a small enough palette to define properly, and
"small enough to define properly" is not the same as "small", because the number of
*relationships* between them — each with its own legibility floor — is what has to be
right. **No colour literal may appear below the theme layer**; `board.py` may not contain
`"#f7768e"`, and the check for that is a grep, which is the cheapest test in this
document.

### M12 — Hue carries identity; hue never carries state alone

These two rules look like each other and are not the same rule, and conflating them
cost the design phase a genuine argument.

Identity is which card you are looking at, and it is stable, so a colour is an
excellent address for it: CAPACITY is blue, IN FLIGHT is orange, ALARMS is red,
whether or not anything is wrong. **A widget's colour is its address, and an address
that changes with the weather is how you lose the ability to find a thing by
peripheral vision.** That is an operator ruling, and it is why the alarm state tints a
card's rail and never its identity.

State is whether something is wrong, and it is transient, so it may never depend on
discriminating one hue from another. The launch engine already had this right and
documented why: magenta carries the second kind of link *"so that separating them
never depends on telling red from green"*, a superseded row is *"dim **and** its mark
is hollow"*, and weight and underline deliberately survive `NO_COLOR` because *"the
interface never lets hue carry meaning alone"* (`tools/tui/caps.py`). The board, which
was written without reading that comment, currently has alarms distinguished by red
plus an icon plus position — which passes — and a calm meter fill that is
distinguished by green plus shape. Keep the rule, and check every new state pair for
the non-colour channel before it merges.

### M13 — Two registers, one behaviour

Nerd Fonts is an affordance, not a feature, and the honest way to build it is to
treat the glyph register as a template variable rather than a branch. The plain
register is the default, because most operators do not have a Nerd Font installed and
the ones who do will turn it on once in Settings and it will persist.

Textual's `rich` heritage and the existing `caps.glyph(caps, unicode_value,
ascii_value)` both implement this as *pick the register once, so no caller has to
remember*, and `cells.py:box()` draws a border from a glyph table with the same
justification: *"so the ASCII tier is a table swap, not a code path."* The board's
`NF_G`/`PLAIN_G` pair follows the same discipline and validates at import time that
both tables carry the same roles and the same narrow-cell widths.

Parity is therefore not a nicety. Two code paths that are allowed to differ are two
code paths where only one is ever looked at, and the plain register is the one that
ships to everyone by default. **The check compares the painted grids cell by cell and
permits only the character to differ — never the colour pair, never the geometry.**
Corollary, from the same ruling that forced it: emoji belong to the plain register.
Where Nerd Fonts offers a glyph for something the plain register can only express as
an emoji, the Nerd register takes the glyph; the two remain behaviourally identical.

### M14 — Glyph width comes from the published standard, and layout survives both answers

The board crashed on a colleague's Mac with `plain: roles must be one narrow cell ->
{'req': '☰'}`, because the host's Python reported U+2630 as narrow and the Unicode
database that has since shipped reports it as wide, and the tier table had been
written against whichever interpreter built it. Widths therefore come from a vendored,
versioned copy of the Unicode data — never `unicodedata` — so that a picture reviewed
on one machine is the picture on every machine.

Then handle the answer that is not yours. East Asian Ambiguous characters — `●▌─│` and
most of the box-drawing set — are one cell in a Western terminal and two in a CJK one,
which is why `caps.py` refuses to assume and the checkbox in use is ASCII `[x]`. The
board threads an `ambiguous` parameter through `cell_width` and then never exercises
it: no check plans a layout with ambiguous-wide set to 2. A layout that only works at
one locale is a layout with a bug in it, so the size ladder runs in both settings.

### M15 — Negative space is designed, at every size

The board is meant to be looked at from across a room and to be readable when the
operator has a 200-column window, which means generous margins and large figures at
the top end and a *declared* reduction at the bottom end, not a gradual squeeze.
Every dimension is a fraction of the viewport with an absolute floor beneath it, so
proportions hold and nothing goes to zero. Breakpoints are consequences of those
floors meeting the width, discovered by the tests and never authored as magic numbers.
The 80×24 floor is a supported size, not a graceful-degradation footnote, and so is a
portrait window.

*Precedent:* responsive web practice, and htop's flat statement of the same idea for
the one column that must stretch: *"the Command column should always be the last
column… [it] profits from being able to extend its length dynamically."* An elastic
column goes last, because everything before it needs a stable left edge.

### M16 — A fact is dropped, abbreviated, or marked. It is never silently truncated

Under pressure a widget loses detail in a declared order, and what it lost is
visible. `+4 more [r] all` is the model: the count of what is absent, and the key that
shows it. The anti-pattern is a label cut mid-word, and the worse anti-pattern is a
row that disappears and leaves the operator to infer that a thing is zero from the fact
that their window is 96 columns wide. The legend builder in `keys.py` already assembles
the footer *"across at most `rows` lines, marking whatever it still had to drop"*, and
`layout.py`'s clipping carries the same rule into its docstring: an ellipsis is the
only honest rendering of content that does not fit.

The quiet corollary: **holding space is not wasted space.** The ALARMS card renders its calm artwork
at zero alarms, and IN FLIGHT its own at zero requests, rather than vanishing, because a card that
appears and disappears is M8 violated through the back door. And the degradation order is declared,
not improvised: `board.py`'s `KEYS` ladder is four rungs — nine legend entries, then
seven, then three, then two — which is the shape this principle wants, missing only the
rule that the same table must be the one that dispatches the keys (M18).

### M17 — Weight is information; decoration is the first casualty

A thick left rail and title band is the card's identity; the thin line round the rest
is courtesy. When a window is tight the courtesy goes and the identity does not, and
in the plain register the stepped quadrant corners stand in for the powerline angles —
different drawing, same meaning, per M13. The rule generalises: every ornament must be
classifiable as load-bearing or as decoration, and the classification is recorded in
the component, not rediscovered at each squeeze.

## 5. Interaction

### M18 — Bindings are data, and the legend is generated from them

One table states what a key does; the footer, the help overlay, and the dispatcher all
read that table. `keys.py` puts it best: *"The table is the interface's only statement
of what a key does"*, and the reason is that a legend which can drift from the keymap
is a legend that will advertise a dead key. The engine already guarantees that a
footer cannot name a key a step does not answer, and the board inherits that
guarantee rather than restating keys in prose — which is how `[r] requests` in a
string came to be a claim nothing checks.

### M19 — Navigation is keyboard-first, and the mouse does exactly one thing

The operator's ruling: keyboard for everything, mouse for scroll. The launch engine
deliberately does not enable mouse reporting, because *"enabling them suppresses the
terminal's own click-and-drag text selection, and a configuration screen is exactly
where someone copies a model identifier out of it"* (`app.py`). For the same reason the
board keeps that default; if scroll-wheel is wanted without losing selection, it is an
opt-in in Settings, and the copy-the-token affordance must survive whichever way it is
set — which is also why the token is painted as plaintext on one cell-run, so
double-click selects it.

### M20 — A mode says so, and read-only means read-only

Drain mode is the harness finishing its work while the operator watches. The ruling
that came with it is the general rule: while a mode that suppresses input is on, the
suppression is visible across the whole surface — banner, tinted frame, or both — the
one key that cancels it is named in that banner, and any other keypress *acknowledges*
the input visibly without acting on it. Silent rejection is indistinguishable from a
hung program, and a dimming flash on a dead key costs nothing and answers the only
question the operator has.

### M21 — Never steal focus, never queue a lecture

The dashboard runs in the background and is glanced at while investigating something
else. An alert therefore raises a card in a fixed place rather than opening a modal,
and a message that arrives while the operator is drilling into a request waits as a
count, not a takeover. Nothing may demand an acknowledgment to continue working, and
there is no backlog the operator must clear before the interface is usable again —
both of those are the notification-badge failure this design specifically rejected.

### M22 — Interrupting the terminal is a handoff, with an owner

The embedded shell and the browser-opening step both leave the alternate screen, and
the launch flow has already learned the hard part: the alt screen is a resource the
launcher owns for a whole run (`tools/tui/screen.py`), it writes a claim file so a
nested caller knows whether it is drawing on a borrowed window, and *"leaving the
alternate screen discards everything painted on it, so a sentence written while the
modal was still up would be gone by the time anyone could read it"* (`start.sh`, on
why failure text must be buffered until the screen is released). Any handoff therefore
follows: stop drawing → release → run the child on the real tty → reclaim → **full**
repaint, never a diff. The seam must be invisible, which is only guaranteed by a test
that performs the round trip and compares the grid before with the grid after.

Release is only half the handoff, because the buffer and the line discipline are
separate things. The board reads with `ECHO` off, and the shell on the other side of the
seam does not put it back — measured against a pty, neither `sh` nor an interactive
`bash` does — so an operator handed the screen without the discipline types a command and
sees nothing.
`ui/shell/screen.py` therefore lends the discipline as its own pair,
*suspend*/*resume*, which `run_handoff` takes around the child, and `HandoffResult` says
whether the loan was both given and taken back.

## 6. Trust

### M23 — The picture is the test surface

Geometry invariants, colour invariants, and golden grids — not unit tests of the
helpers that produce them. A test that asserts `plan()` returns a tuple of the right
length tells you nothing about whether the dashboard is legible at 104 columns; a test
that paints it and reads the rows does. Every check that caught a real bug in this
board is a check on the rendered grid.

### M24 — A check never seen to fail is not evidence

Two of these already caught nothing while looking like they caught something. A new
check must be demonstrated falsifiable by breaking the thing it guards and quoting the
failure — the frame check was proven by deleting card corners and watching it report 36
problems; the space-holding check by removing the calm artwork and watching it report
24. A check that cannot fail is removed rather than kept for comfort.

### M25 — Writes that cannot land say so

A draw call that lands outside its card is a bug in the caller, and a renderer that
clips silently is a renderer that hides it until the picture is wrong in a way nobody
can point at. Bounds-checked writes *report* — the canvas accumulates overflow and
collision counts and the conformance run fails on a nonzero. The resize path is the
exception and is deliberately tolerant, because a resize can invalidate a computed
coordinate through no one's fault, and the correct worst case there is a row not drawn,
never an exception in front of the operator.

### M26 — Estimate what is estimated, honestly, in the docs and not the dashboard

Token counts on the wire are character-derived until real usage comes back, and the
operator's ruling is that the display will not mark the difference, because arcane
suffixes on a dense display tax everyone to inform nobody who will read the footnote.
The obligation moves to the documentation and to the drill-down, where there is room
for a sentence. What is *not* negotiable is that the number's provenance exists at all
and is queryable, because "the pool is 92% full" is a different claim when it is an
estimate than when it is an accounting figure, and the alarm rules depend on which.

### M27 — No dependencies in the core, and no vendored third-party source

The engine is the Python the container has. `repository policy` forbids vendoring
dependencies into this repository, so what the engine carries from outside itself is a
*data table* — the Unicode width classes, generated, attributed, versioned — and not
another project's code. This is what makes `dashboard/` runnable by an operator with no
toolchain and what keeps a security review out of the interface's critical path. The
corollary is a duty, not a licence: Textual, Ratatui, Ink and htop are studied for
their ideas, and the ideas are implemented here under this project's own names.

## 7. Where these came from

Adopted, with attribution: Textual's generated theme shades and its
guaranteed-legible text-on-muted variants, its `repaint`/`layout` reactivity flags, and
the eleven-colour theme contract (M6, M11). Ratatui's `Buffer::diff`-then-write model
and its constraint-solver layout with `Min`/`Percentage`/`Ratio`/`Fill` and
`Flex::SpaceBetween` (M9, M15). Bubble Tea's message-driven loop that explicitly does
not poll to redraw (M5). Ink's identical-frame skip and its incremental update path
(M9). Preact Signals' derived-state-as-single-source-of-truth and `batch()` (M6, M7).
Material 3's three-tier tokens and container/`on-container` role pairs (M11). Radix's
behaviour-without-presentation split (the component protocol). Atomic Design's five
stages and its warning that the stages are concurrent, not sequential (M3). htop and
pcp-htop's registry-driven meters, their operator-reconfigurable layout, and the
elastic-last-column rule (M4, M15).

Refused, deliberately: Ratatui's immediate-mode full rebuild (M9's measurements make
it 40 ms of card repainting in Python); Ratatui's Cassowary solver, whose documented
behaviour when constraints are unsatisfiable is *"close to what you expected"* and
non-deterministic, which is the wrong property for an interface that must be
byte-reproducible in a golden test; Textual and Ink as dependencies (M27); a
notification-badge model for alerts (M21); and mouse text-selection suppression as a
default (M19).

Carried forward from this repository's own earlier work, because it was right the first
time: the generated-footer-from-the-keymap rule, the "hue never alone" accessibility
rule, the glyph-register table swap, the alt-screen-as-owned-resource lifecycle,
capability detection that separates colour from glyphs, and `NO_COLOR` honoured with
weight and underline intact. All five are in `tools/tui/` already. The failure of the
last three months is not that they were missing; it is that the board was written
without reading them.
