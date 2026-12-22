# Dashboard architecture

The build plan for the harness interface: one engine underneath the launch flow, the
running dashboard, the embedded shell, and every overlay between them. It is rooted in
[the interface manifesto](ui-manifesto.md) and cites principles by number (M1, M9, …);
where a decision below contradicts an instinct the manifesto does not state, the
manifesto wins and this document is wrong.

This document is the plan, and §8 records how much of it has landed: steps 0 through 6 are in the
tree, and step 7 is now the launch integration itself: §12 records its six phases as landed, with what
remains unverifiable from a sandbox named there. Sections 1 and 2
are the *baseline assessment of the mockup* at the moment the plan was written — they describe the
board as it then stood in `dashboard/`, which is the approved picture the goldens are still captured
from, not the engine in `tools/ui/` that was built to reproduce it. The mockup has since moved to
`tools/board/` and its files have been renamed (§12); where a sentence below names a path under
`dashboard/`, read it as the same content at its current home. Where a sentence is written in the
future tense about a step §8 marks landed, §8 is right and the sentence is stale.

---

## 1. What was asked and what the answer is

The question was whether the current mockup already follows the stated best practices:
a presentation layer decoupled from data, a reusable component library, idiomatic code,
a coherent design system, extensibility, and efficient granular updates.

**No, on five of six counts, for one structural reason.** The mockup was built as a
*faithful port of an approved picture*, and a picture is the wrong shape from which to
abstract a system: every decision was made once, in the place it happened to be
needed, and nothing was defined twice, so nothing was forced to become a general thing.
The efficiency question is the only one with a numerical answer, and it is a hard no
(§7). The saving answer — the reason this is a conversion and not a rewrite — is that
the mockup already contains the *invariants*, and invariants are the expensive part. The
parity check, the contrast table, the seventeen shape checks, the bounds reporting, the
constraint solver at the heart of `plan()`: those encode real decisions and they
survive intact. What does not survive is the file layout, the global variables, and the
absence of a component contract.

| Best practice | The mockup | The evidence |
| --- | --- | --- |
| Presentation decoupled from data | **No** | Six painters read ten module-level fixtures (M1) |
| Reusable composable components | **Partial** | 42 functions in one file, no contract, no composition, no registry (M3, M4) |
| Idiomatic, smell-free | **Mostly** | Star-imports, ambient reads, no layer boundary (M2) |
| Coherent design system | **No** | 21 hex constants, no tiers, legibility floors scattered (M11) |
| Extensible | **No** | `d_module` is hardcoded ComfyUI (M4) |
| Lightweight, granular updates | **No** | The wire is already granular (a live diff, 390 bytes for a one-cell change); the 49 ms of CPU to *produce* that grid is not (M9) |
| Responsive layout | **Yes** | `plan()` is proportional with floors; verified 80×24 → 320×96 (M15) |
| Two registers, one behaviour | **Yes** | `check_tier`/`same_roles` + grid-wide parity (M13) |
| Honest degradation | **Yes** | `+4 more`, dropped-legend marker, space-holding cards (M16) |
| Testability of the picture | **Yes** | 19 grid-level checks, two proven falsifiable (M23, M24) |

The last four rows matter more than they look. A grid that can be asserted on cell by
cell, and a rule that both glyph registers must produce the same grid modulo characters,
are the two things that make every later phase in §8 safe to execute. The first six rows
are all the same defect wearing six clothes: **there is no seam between what is true and
what is drawn, because nothing was ever asked to be reused.**

---

## 2. The current inventory

Two independent interface engines are in this repository. Neither knows the other
exists — `dashboard/` contains no reference to `tools/tui`, no `Caps`, no `NO_COLOR`,
no `COLORTERM`. This is the most important fact in the document.

### `tools/tui/` — the launch flow, 7,031 lines

| File | Lines | What it is |
| --- | --- | --- |
| `app.py` | 1,123 | The run loop and the `Step`/`View`/`Result` protocol; owns navigation |
| `layout.py` | 802 | `Rect`, `Segment`, `Line`, `Row`, `Window` viewport, `fit`/`cut`/`wrap`, box tables |
| `forest.py` | 745 | The tree-of-switches step (context blocks) |
| `workspaces.py` | 781 | The directory field with the remembered list |
| `flow.py` | 576 | Which steps have answered and where back-navigation lands |
| `menu.py` | 473 | The list-of-options step most steps are |
| `keys.py` | 445 | Byte→keypress `Decoder`, `Binding`, generated footer legend |
| `paths.py` | 424 | Workspace-directory validity and what `Tab` means in one |
| `term.py` | 397 | The terminal itself: raw mode, alt screen, capability probe |
| `caps.py` | 335 | Colour tier, glyph tier, `NO_COLOR`, semantic `_ROLES`, width |
| `input.py` | 294 | The one-field step, including secret entry |
| `cells.py` | 206 | Double-buffered cell grid and the run-coalescing diff |
| `screen.py` | 174 | The alt screen as a launcher-owned resource with a claim file |
| `busy.py` | 133 | One spinner, serialised handoff to each foreground painter |
| `__init__.py` | 123 | The package contract, in prose |

### `dashboard/` — the board, 3,144 lines

| File | Lines | What it is |
| --- | --- | --- |
| `canvas.py` | 1,260 | Colour math · UCD widths · text metrics · `Canvas` · 12 drawing helpers · chart scales · figlet · audits |
| `board.py` | 935 | Fixtures · `plan()` · seven painters · chrome · technique plates |
| `spec.py` | 558 | 19 conformance checks, the size ladder, the contrast table |
| `app.py` | 225 | Raw mode, `SIGWINCH` repaint, snapshot and conformance-run CLI |
| `ansi.py` | 166 | SGR emission, full and diffed, sync-update wrapped |

Entry points were `./dashboard/nerd` and `./dashboard/plain`; both are gone. The board is now
`python3 -m board` from `tools/`, and the two registers are selected by the operator's saved
preference rather than by which script was run. `start.sh` now launches it as the launch's terminal
output (§12 phase 6), and running it by hand remains the development path.

### The complementarity

This is not a case of one engine being better and the other being noise. Each has
precisely what the other lacks:

| Capability | `tools/tui` | `dashboard` |
| --- | --- | --- |
| Per-cell foreground **and** background | ✗ (one SGR string per cell) | ✓ `(char, fg, bg)` |
| Wide-glyph and zero-width handling | ✓ | ✓ + vendored UCD |
| East Asian Ambiguous threading | ✓ probed from the terminal | ✗ parameter exists, never exercised |
| Diff-and-coalesce emission | ✓ `BRIDGE=12`, sync-update | ✓ diff, no coalescing |
| Constraint/proportional layout | ✗ (row list + viewport) | ✓ `distribute`, bands, floors |
| Charts, meters, figures, cards | ✗ | ✓ |
| Text flow: wrap, fit, ellipsis, padding | ✓ | ✗ |
| Focus, paging, scrolling, help overlay | ✓ | ✗ |
| Keymap-as-data with generated legend | ✓ | ✗ (keys are prose in a tuple) |
| Semantic colour roles, `NO_COLOR` | ✓ (11 roles) | ✗ (34 literals) |
| Alt-screen lifecycle ownership | ✓ claim file | ✗ |
| Capability detection split colour/glyphs | ✓ | ✗ (assumes truecolor + a Nerd Font, by flag) |

`cells.py` and `canvas.py` are the same idea at different depths: `cells.py` has the
better *emitter* (run coalescing across a `BRIDGE` of 12 already-correct cells, so a
cursor jump is not paid for a small gap) and the weaker *cell* (a character plus one
attribute string, one cell per character, so no background wash except by painting
spaces with an attribute). `canvas.py` has the better cell and the weaker emitter.
Neither can be dropped without losing something the dashboard needs.

### The merge decision

**One engine, at `tools/ui/`, built by merging, and the merge favors `dashboard` for the
cell model and `tools/tui` for everything above and below it.** Specifically: the grid
is `Canvas`'s `(char, fg, bg)` triples; the writer is `cells.py`'s diff with `BRIDGE`
and `?2026` framing; the vocabulary is `caps.py`'s; the key and step discipline is
`keys.py`/`app.py`'s; the screen ownership is `screen.py`'s. `tools/tui/` is then
rebuilt on top of it and deleted as a parallel implementation, which the operator has
already authorised ("no qualms about deleting the existing implementation").

Refusing this and keeping two engines is the failure mode with the highest cost in this
document, because the two are *already* drifting on the questions that matter most: one
honours `NO_COLOR` and one does not; one refuses to assume a glyph is one cell and one
crashes when it turns out to be two.

The choice against a third-party framework is M27 and is not re-opened here. Textual
would supply the widget tree, the reactive layer, the CSS, and the theme system, and
would require aiohttp plus a dependency set in the agent image plus a port of a visual
language it was not designed for; Ratatui would require Rust in the build. Both are
studied and both are cited. Neither is adopted. Ink/React is a non-starter for a
container with no Node toolchain in the interface path.

---

## 3. Target architecture

Paths under `tools/ui/` in this section **do not exist yet** — they are the proposed
layout, and §8 is the order in which they get built. Every other path in this document
that resolves was cited from the working tree and points at the line described.

Nine packages, in the order of M2's one-way flow. A package may import from above it in
this list and never from below it.

```text
tools/ui/
├── glyph/        character truth
│   ├── ucd.py          vendored width table, attributed, versioned, generated
│   ├── width.py        cell_width, run_width, both memoised (M14)
│   ├── tier.py         NF_G / PLAIN_G role tables, check_tier, same_roles (M13)
│   └── phrase.py       the ladder: full / mid / short / drop, as data (M12, M16)
├── chroma/       colour truth
│   ├── math.py         rgb, mix, alpha, contrast, best_on, data_fill
│   ├── tokens.py       tier 1: reference — the 56 values, named, no aliases
│   ├── roles.py        tier 2: system — surface, ink, accent, state, chart
│   └── theme.py        resolution: one pass, all derived, guarantees checked (M11)
├── grid/         the cell truth
│   ├── cell.py         Cell(char, fg, bg)
│   ├── canvas.py       the grid, clip stack, bounds reporting (M25)
│   └── region.py       damage rects; retained per-widget surfaces (M9)
├── flow/         geometry
│   ├── rect.py         Rect, shrink, contains
│   ├── solve.py        Length / Min / Percentage / Ratio / Fill → rects (M15)
│   ├── flex.py         Start / Center / End / SpaceBetween / SpaceAround
│   └── bands.py        the board's band plan, expressed in the above
├── widget/       molecules and organisms (M3)
│   ├── protocol.py     measure() / render() / the stateful variant
│   ├── panel.py        card, frame, rail, tab, wedge, corners (M17)
│   ├── readout.py      smblock figure, fixed-decimal anchor
│   ├── meter.py        track, groove, pressure fill, bloom head
│   ├── chart.py        area/line, axes, gridlines, ticks, half-block caps
│   ├── table.py        Columns: declared widths, alignment, elastic-last (M15)
│   ├── text.py         fit, cut, wrap, pad, ladder-bound label
│   └── mark.py         status glyph pair per tier, non-colour channel (M12)
├── model/        state
│   ├── messages.py     the closed set of things that can happen
│   ├── signals.py      Signal / Computed / batch, lazy, one-way (M6, M7)
│   ├── dashboard.py    the DashboardModel: facts, not strings (M2)
│   └── units.py        bytes, tokens, instants, rates → display, in one place
├── source/       the only place clocks live (M5)
│   ├── base.py         Source: interval, backoff, staleness, one-shot
│   ├── proxy.py        /healthz and the new /inflight, via exec-cp (M26)
│   ├── compose.py      container state, health, restart counts
│   ├── modules.py      the declared dashboard surface of each module (§6)
│   └── selfcheck.py    service-check invocation
├── shell/        the terminal, owned
│   ├── caps.py         colour tier ⟂ glyph tier ⟂ ambiguous (probed once)
│   ├── term.py         raw mode, alt screen, SIGWINCH, SIGCONT
│   ├── keys.py         Decoder, Binding, lookup, legend_lines (M18)
│   ├── screen.py       claim/release, note(), the handoff (M22)
│   └── emit.py         diff, BRIDGE coalescing, ?2026, one write (M9)
├── app/          the loop
│   ├── loop.py         messages in, one paint out (M5, M6)
│   ├── focus.py        the ring, tab order, and the case where there is none
│   ├── overlay.py      the stack: confirm, detail, help
│   └── registry.py     widgets, actions, cards, keybindings (M4)
└── audit/        the picture as test surface
    ├── invariants.py   overflow, collision, frames, parity, tone, surface
    ├── contrast.py     the ratio table, run against the active tier (M11)
    ├── golden.py       approved grids, both tiers, both alarm states
    └── budget.py       the cost floor in §7, asserted in CI (M9)
```

`dashboard/board.py` becomes `tools/ui/showcase/` — fixtures plus the seven card
definitions, which is what it always was — and the launch flow's `menu`/`forest`/
`input`/`workspaces` become `tools/ui/step/`, peers of the dashboard under the same
`app/` loop rather than a separate program that exits into it.

**As built, three names in that tree never arrived**, and §8 is where the current state is recorded,
not here:

- `audit/budget.py` was not created. The §7 cost floor is asserted in
  `tests/test_ui_budget.py::FrameBudget`, which is the command CI actually runs, so the floor is
  enforced — just from the suite rather than from a script beside the goldens.
- `showcase/` and `step/` were not created. The board's fixture module — `board/cards.py` since the
  move, `dashboard/board.py` before it — still owns the fixtures and the approved shape list
  precisely because `tools/ui/audit/golden.py` captures the 28 grids from it, which is the safety
  device §8 depends on; deleting the mockup would delete the reference. The
  launch flow is still `tools/tui/`, and `tools/ui/shell/handoff.py` is the boundary between the
  two rather than one loop owning both.
- Step 1's "one emitter" clause **has since landed**, five steps later than planned.
  `tools/ui/shell/emit.py` owns the grid→bytes path: the board's `(char, fg, bg)` cells with the
  launch flow's `BRIDGE` run-coalescing and `?2026` framing, and `vm()` for the round trip the
  conformance suite asserts on. `dashboard/ansi.py` is deleted, and `tools/tui/cells.py` keeps only
  its own cell type until §12's last phase removes the package.

### 3.1 The component contract

Every widget, from a card to a single meter, is one of these two. There is no third
shape, and a function that is not one of these two is a helper, may not paint.

```python
class Widget(Protocol):
    def measure(self, avail: Size) -> Size:
        """What this widget would like, needs, and refuses to go below.

        Declares, never decides: it is asked, and the answer is used by the solver.
        """
    def render(self, area: Rect, surface: Surface, props: Props) -> None:
        """Paint into `area`. Pure in `props`, pure against `surface`.

        `surface` is the damage-recording grid, so a widget cannot repaint outside its
        own rectangle even by accident, and cannot read outside it either.
        """
```

```python
class StatefulWidget(Protocol):
    def render(self, area, surface, props, state: WidgetState) -> None: ...
```

The split is Ratatui's `Widget`/`StatefulWidget` and it earns its place by the reason
Ratatui gives it: scroll offset, selection, and focus belong to the *application*, not
to the widget, so a widget cannot own them and stay a pure function. Radix makes the
same separation for the web — ship behaviour, decline to ship a look — and here it
becomes: **a widget owns geometry and drawing; a `Props` dataclass owns content; a
`WidgetState` owns position within content; the `theme` owns colour.** A widget body
contains no colour literal and no phrasing choice.

Three consequences that are the actual work:

1. **`measure` replaces the phrasing ladder's `if`s.** The ladder is not abstracted at
   all today: `longest`/`_pack` is called from **34 sites in 10 functions**, each in the
   same expression that positions the text it chose — and `d_capacity` goes further and
   re-derives a figure from a budget literal inside a painter,
   `f"{332500 * frac / 1000:.1f}k / 332.5k"`, which is M2 violated from the other
   direction. Under the contract a `Columns` widget is given `[Col(label="carried",
   want=6, min=4, align="right"), …]` and the *solver* decides which columns survive, in
   declaration order, so the ladder becomes data that a test can assert on without
   painting, and every number in a string arrives already formatted from the model.
2. **`surface` replaces `cv.push/pop`.** The clip stack is already correct and the frame
   check already proves the bound stack empties, but a widget that can `pop` a bound it
   did not push can also pop its neighbour's. A `Surface` scoped to one `Rect` makes
   that unrepresentable, which is what removed the `--quiet` defect class (§9).
3. **`props` are values, so M1 becomes type-enforced.** `RequestCardProps(requests:
   tuple[Request, …], mode: BarMode)` has no way to read `BAR_MODE`.

### 3.2 Geometry: constraint solving, not Cassowary

Ratatui's `Layout` is the model to copy: `Layout::vertical(constraints).split(area)`
returns an indexed list of `Rect`s, constraints are `Min(n)`, `Length(n)`,
`Percentage(p)`, `Ratio(a, b)`, `Max(n)` and `Fill`, and `Flex` chooses what happens to
the slack — `Start`, `End`, `Center`, `SpaceBetween`, `SpaceAround`.

The solver itself is not copied. Cassowary is the wrong tool here for a reason Ratatui's
own documentation states: when the constraints cannot all be satisfied, the result is
*"close to what you would have expected"* and **not deterministic**. A golden-image test
suite cannot tolerate that, and neither can a layout rule that must produce the identical
grid on a colleague's machine. `plan()`'s current algorithm — allocate floors, then
share the remainder by weight, then re-run if a band failed — is deterministic,
explainable in a comment, and already verified across 200+ shapes. It is generalised,
not replaced:

```python
solve([Min(12), Fill(3), Fill(2)], span=156, gap=2) -> [12, 86, 56]
```

with three documented rules, all already true in `plan()` and `layout_columns()`:
floors are absolute and unsatisfiable floors are *reported*, not negotiated (M25);
weights are fractions of the remainder, so every dimension is a ratio with a floor
beneath it (M15); and an elastic item goes last unless it is the only one, per htop's
command-column rule.

### 3.3 Colour: three tiers, resolved once

Material 3's ladder — reference, system, component — with Textual's generation rules
and this repository's already-written legibility arithmetic.

```text
tier 1  reference   ink.void #0a0e16 · ink.page #0d1117 · accent.blue #4c9aff · …
                    (the 21 hex constants canvas.py declares today; nothing else names them)
tier 2  system      surface.page · surface.card · surface.raised · surface.sunken
                    ink.primary · ink.secondary · ink.tertiary · ink.axis
                    state.alarm · state.calm · state.warn · state.idle
                    accent.identity[capacity|throughput|…|module.<id>]
tier 3  component   tab.ink · rail.idle · rail.alarm · groove · plot.gridline ·
                    meter.body · meter.head · figure.digits · drain.banner
```

Tier 2 and tier 3 are **never authored as hex values.** They are functions of tier 1
plus a guarantee, computed once at startup and frozen — and the arithmetic is already
doing real work, since a painted frame reaches 56 distinct colour values and 86 distinct
`(fg, bg)` pairs out of 21 declared inputs:

| Derived role | Guarantee it must satisfy | Today, ad hoc |
| --- | --- | --- |
| `tab.ink` | ≥ 7:1 on its own `accent.identity[i]`, whichever it is | `TAB_INK` |
| `plot.series` | ≥ 3.2:1 on `surface.card`, hue preserved | `data_fill` |
| `surface.sunken` | ≥ 1.10 luminance separation from `surface.card` | groove floor |
| `plot.ground` | ≥ 1.25 separation from `surface.card` | plot floor |
| `ink.tertiary` | ≥ 3.0:1 on `surface.card` | `FAINT` |
| `rail.alarm` | distinct from `rail.idle` **without colour** | M12's second channel |

`theme.resolve()` raises if a guarantee cannot be met, and the CI check runs the
guarantee table against *every supported colour tier*, not only truecolor. This is what
makes the ANSI-16 fallback real rather than decorative: the operator who has 16 colours
gets a theme in which the same promises hold, derived from the palette they chose, which
is exactly the argument `caps.py` makes for defaulting to slots — *"a program that only
picks slots inherits whatever contrast they configured, instead of authoring contrast it
has no way to measure."*

That argument is also the reason §10 records truecolor-everywhere as an open question
rather than a settled ruling: the operator chose truecolor for the dashboard, and the
launch engine currently defaults to ANSI-16 on the same terminal for a documented
reason. Two surfaces with two colour models on one terminal is the outcome to avoid.

### 3.4 State: sources, signals, one loop

The model holds facts. Every figure the board displays is either a fact from a source or
a computed derivation of facts, and nothing else — M7, so that "reserved context" is
counted in one place and the percentage, the colour, and the alarm all read it.

```python
@dataclass(frozen=True)
class DashboardModel:
    lanes: Mapping[str, LaneFacts]      # context, input cap, output clamp, reserved, in flight
    pool: PoolFacts                     # budget, reserved, admitted-at-full-size, rate ledger
    requests: tuple[InFlight, ...]      # correlation key, lane, state, timings, retries, waits
    images: EvictionFacts               # seen/pending/evicted/forced, bytes freed, by conversation
    services: tuple[ServiceFacts, ...]  # name, state, last change, evidence
    alarms: tuple[Alarm, ...]           # stable id, severity, first-seen, acknowledged
    events: tuple[Event, ...]           # ring buffer, severity-tagged, never blocks
    modules: tuple[ModuleFacts, ...]    # whatever a module declared (§6)
    session: SessionFacts               # token, instance id, workspace, keepawake, drain
    caps: Caps                          # colour tier, glyph tier, ambiguous, size
```

Sources publish messages; messages write signals; signals declare what they dirty. Every
source carries a stated interval and a reason for it (M10), and the reason is written
where the interval is declared, because an interval nobody can justify is an interval
someone will halve during a debugging session.

```python
class Message: ...
class StatsUpdated(Message):   pool: PoolFacts; lanes: ...
class RequestStarted(Message): key: CorrelationKey; lane: str
class ServiceChanged(Message): name: str; was: State; now: State
class Resized(Message):        cols: int; rows: int
class KeyPressed(Message):     key: Key
```

The `affects` field is the whole point and it is Textual's `repaint`/`layout` flag with
a third value: `"layout"` invalidates placement (a resize, a card appearing), `"paint"`
invalidates cells (a digit changing), `"none"` is state the UI does not display (a
poll that found nothing new). A batch commits once (M6); three digits moving in one
`StatsUpdated` is one repaint, not three.

Then `region.py` makes the repaint cheap, which is the correction to the plan written in
this project's own notes. Immediate mode was chosen earlier on the theory that diffing a
flat buffer is trivially verifiable; the measurement in §7 says that theory costs 40 ms
of repainting seven cards — roughly 85% of every frame — and that the diff, which is already live
and already reduces a one-cell change to 390 bytes on the wire, cannot recover any of it,
because the cost is in building the grid rather than in emitting it. So **each card keeps
a retained `Surface` and publishes damage rects**, and `emit.py`'s existing flat diff walks
only the union of damaged rects against the front buffer. Rebuilding everything remains,
but becomes what it should have been: a fallback, taken on resize, after a handoff, after
a `SIGCONT`, and on any mismatch. That combination is not what either framework does; it
is what the numbers say this one can afford, and it keeps Ratatui's verifiable byte-diff
while dropping its per-frame rebuild.

### 3.5 A finding from step 1: import freezes a name, so the declaration stops being the source

`from ui.chroma.tokens import ACC` does not create a reference to a live value. It binds the string
into the importing module's namespace once, at import, and after that the declaring module is a
historical record rather than a source of truth. The consequence was measured during the split, not
argued: patching `ui.chroma.tokens.ACC` to a wrong colour changes **0 of 28** golden frames, while
patching `ui.chroma.widget.chart.ACC` — the global the chart consults while it paints — changes 24.

This is the same defect as the baked default arguments in M1, one level up, and it has three effects
on the plan:

- **Step 3 becomes load-bearing rather than tidy.** A theme *object* resolved once and looked up per
  frame is the first colour seam in the system that a test can actually move. Forty modules that
  each froze their own copy of a hex string is a design system in name only, and the check that
  proves legibility is a check on a value nobody reads.
- **The falsifiability tests must patch the reader, not the declaration**, and one of them now says so
  in its docstring, because the obvious thing to patch is the wrong thing and the failure is silent.
- **`spec.py`'s star-imports need care through the transition.** The checker's stated argument is that
  it sees the vocabulary under test without enumerating it; when that vocabulary spreads across
  fourteen modules, "without enumerating" turns into fourteen star-imports, and a name added to a new
  layer is invisible to the checker until someone remembers to add its line. Step 4 replaces this with
  the checker importing the *model* and asserting on the painted grid, which cannot go stale in that
  way (M23).

---

## 4. What the operator sees, and where each number comes from

The approved board is seven cards in three bands, a header, an optional drain banner,
and a footer. Under the manifest rule that a source is only added when the card needs
it, here is the whole of it — no row in this table is speculation about data that
might exist, and the two cells marked **new** are the only new production code outside
the interface in the entire plan.

| Card | Figure | Origin | Status |
| --- | --- | --- | --- |
| CAPACITY | reserved / budget, %, in flight | `/healthz` → `enforcement.snapshot()` counters, nested under the counter id | **verified live** |
| | rate waits, guard rejections, policy errors | `/healthz` → `stats.*` | **exists** |
| | "alone ≥ 350k", running alone | `/healthz` → `lanes.*.exclusive`, `reservation` | **exists** |
| | whether the fill is measured or estimated | **`/inflight`** — priced from a character count on remote lanes, from the engine's count on local ones | **new endpoint** |
| | series history | dashboard-side ring buffer (`DashboardModel.samples`); samples are events, not state | **built** |
| THROUGHPUT | tokens/s now, session mean, peak | **`/inflight` → `totals.output_tokens`, differenced by the board** | **new counter** |
| | busy window | nothing yet: uptime is `SessionFacts`, and no busy-time counter exists | **no source** |
| | first-token p50/p95/p99 | **`/inflight`** — needs timings per request | **new endpoint** |
| | images evicted, MB freed, forced, pending | `/healthz` → `stats.images_*`, `image_bytes_freed` | **exists** |
| | requests this session, retried, refused | `/inflight` → `totals.admitted/retried/failed` | **verified live** |
| IN FLIGHT | per-request lane, age, retries, throttle | `/inflight` | **new endpoint** |
| LANES | per-lane in flight / queued, share | **`/inflight`, counted by lane** — the gate tallies per counter and three lanes share one, so the snapshot cannot say which lane a request arrived on | **verified live** |
| | per-lane ceiling | `/healthz` → the context counter's `request_limit` | **verified live** |
| | subagent concurrency ceiling | `/healthz` → `subagent_limit` | **exists** |
| | conversation-scoped roll-up | `/inflight`, keyed (§5) | **new endpoint** |
| ALARMS | alarm list, ages, acknowledgments | rules over the model (`ui.app.live.RULES`), which read the pool, the services and the host's answers | **exists** |
| | `data sources` row: what the board cannot see | `DashboardModel.sight`, derived from the readings (`source_sight`) -- and marked on each affected card's own title | **new, this section** |
| STACK | per-container state, health, restarts | `docker compose ps --format json` | **exists** |
| | service-check verdict | the `service-check.json` report the launcher already writes | **exists** |
| MODULES | whatever each module declares | `module.json` → `dashboard` (M4, §6) | new contract |
| header | token | Kimi's own ready banner, parsed once, never re-read | **exists** |
| | instance id, workspace, keepawake | launcher state files | **exists** |
| banner | drain mode | the app's own mode (M20) | new, local |

The status column in that table is the design phase's, not the tree's, and it is now three revisions
behind in the same direction every time: **`/inflight` is no longer "new"** — it is registered on the
proxy, parsed by `ui.source.inflight`, and driven end to end by `tests/test_ui_inflight.py` against a
proxy that test starts itself. Nor is `totals.output_tokens`: the proxy credits it per attempt and the
board differences it, and a proxy that predates the counter simply omits the name, which the parsers
report as absence rather than as zero. §8 records what has landed.
"`new contract`" for MODULES is likewise historical: the loader is `ui.app.module_surface` and the
state hook is `module_dashboard`.

The proxy's `/healthz` already returns per-lane context, max input, output clamp,
reservation, exclusivity, counter ids, engine liveness, the eviction statistics, the
recovery snapshot, and the enforcement counters. The dashboard is less of a data
engineering project than it looked in the design phase, and more of a rendering project.

**Transport.** The proxy is not published to the host and will not be: the `kimi-agent` service publishes exactly
one port, `127.0.0.1:5494`, and `tools/compose_hygiene.py` forbids
binds and non-loopback publishes for reasons documented in `AGENTS.md`. The sanctioned
host↔network path already exists for the service check — `harness_compose exec -T
kimi-agent python3 /opt/kimi-runtime/tools/check_services.py --report /tmp/…` and then
`cp` the report out of the container's tmpfs. The stats collector follows that
precedent rather than inventing a channel: a short-lived in-network poller writes a
0600 snapshot into the instance runtime directory, which the host-side dashboard reads.
`/healthz` deliberately omits the host log directory *because the agent container can
reach it* (the `log` block of `health()`), and that reasoning must not be quietly reversed
by publishing 8080 to make a chart smoother.

**`/inflight` is the one genuinely new upstream surface.** A new, authenticated,
loopback-only, in-network endpoint on the proxy:

```json
{"requests": [{"key": {"session": "…", "turn": 41, "seq": 3},
               "lane": "subagent", "state": "streaming",
               "bytes": 214842, "tokens_est": 53700,
               "started": 12.4, "first_token": 0.41,
               "retries": 1, "rate_wait": 0.4, "permit_wait": 0.0,
               "tokens_out": 1284, "prompt_digest": "sha256:…"}],
 "totals": {"accepted": 1284, "retried": 12, "refused": 0},
 "latency": {"first_token_p50": 0.4, "p95": 6.4, "p99": 12.2}}
```

It reports the requests the proxy is currently holding, which nothing does today.
Prompt *content* stays where it already is — in the prompt log on the host mount — and
this endpoint carries a digest, so the drill-down opens a file rather than exfiltrating
a body across a socket. `prompt_log` already writes per-request summaries to the
instance directory; the digest is the join key between the two.

---

## 5. Correlation, so a request belongs to something

The operator's ruling was that a key is needed but must not be prominent. The key is
`session / turn / sequence`, derived from the headers Kimi already sends and the
instance identity already known, and it appears nowhere on the board except as the last
six characters in a drill-down's header line. What it buys is the two things that were
otherwise unanswerable: conversation-scoped eviction statistics, and the ability to say
*which* of three lanes a waiting request is queued behind. The mapping is the
dashboard's, not the proxy's: the proxy reports the tuple, the model groups it, and the
UI shows a group label ("conversation 41a2") that is a rendering of a key rather than
the key.

---

## 6. Module-contributed surface

M4 is a contract before it is a refactor. It extends the schema-versioned manifest
already in `docs/modules.md` and adds one optional hook beside the eight that exist.

```jsonc
// modules/comfyui/module.json
{
  "schema_version": 2,                  // 1 stays readable; the new key is additive
  "label": "ComfyUI",
  "dashboard": {
    "card": {
      "title_key": "module.comfyui.title",
      "accent": "identity.module",       // a role, never a hex (M11)
      "glyph": {"nerd": "nf-custom-comfy", "plain": "*"},
      "rows": [
        {"label_key": "module.comfyui.queue",  "from": "queue"},
        {"label_key": "module.comfyui.backend","from": "backend"}
      ]
    },
    "sources": [{"id": "status", "hook": "module_dashboard", "interval_s": 2.0}],
    "actions": [{"id": "restart", "label_key": "module.comfyui.restart",
                 "confirm_key": "module.comfyui.restart.confirm",
                 "hook": "module_dashboard_action"}]
  }
}
```

```bash
module_dashboard() {           # print exactly one JSON object to stdout; read-only
  …                            # keys are the `from` names above, plus "state"
}
module_dashboard_action() {    # $1 = action id; a confirmation happened already
  [[ "$1" == restart ]] || return 2
  …
}
```

Five rules, each traceable to a manifesto principle, and each one a thing the core must
enforce rather than hope for:

- **Labels come from the module, strings from the harness.** `title_key` is a key into
  the interface's own string table because M16's phrasing ladders must be able to
  shorten a module's row labels too, and a module that ships a sentence the core cannot
  abbreviate breaks the 80-column floor. Modules already cannot inject control
  characters into labels (`docs/modules.md`), and that check extends to the whole
  payload.
- **A module may not paint.** The core renders a module's rows with the core's widgets.
  This is the Radix split, and it is the only way M13's parity guarantee scales: a
  module that draws its own braille chart has to draw the plain-tier version too, and
  nobody will.
- **An accent is a role.** Two modules cannot both get CAPACITY's blue, because the
  identity palette is dealt by the registry in registration order and is finite.
- **`state` is mandatory and drives the STACK card too.** A module that reports
  `failed` appears in the service summary and can raise an alarm without knowing what
  an alarm is.
- **No action without a declaration, no declaration without a confirmation.** The
  ComfyUI restart ruling — hard restart, confirm first, *"Restarting ComfyUI will
  terminate any jobs in progress. Are you sure?"* — is expressed as `confirm_key` and
  enforced by `app/overlay.py`, so a module that forgets to be careful is still
  careful. The operator's ruling that ComfyUI owns its own resource accounting is
  honoured by the same token: the core shows what `module_dashboard` reports and
  invents nothing.

`d_module` becomes the first consumer, and ComfyUI becomes its test case:
the core must render a card for a module that has no code in this repository at all,
which is check `foreign module` in §9's registry test. Until a second module exists the
contract is exercised by that fixture, and no more of ComfyUI's specifics migrate into
core than the schema requires.

---

## 7. Performance budget

Baseline, measured on this repository at the approved 160×48 shape (commands in §7.3):

| Measurement | Value |
| --- | --- |
| full immediate rebuild | **48.2 ms/frame** |
| …of which the seven cards, into one shared canvas | **40 ms (≈85%)** |
| …of which `Canvas(160,48)` allocation | 1.2 ms |
| …of which header, banner, ticker, footer | ~6.8 ms by subtraction |
| text-metric share of the whole frame (`is_wide` + `run_width`) | **23.3 ms (47.6%)** |
| per-card draw, one shared canvas (cheapest → dearest of 7) | 2.4 · 2.5 · 4.2 · 5.4 · 6.5 · 8.8 · 9.4 ms |
| a full-grid background rect, for contrast | 11.4 ms — and the board does **not** pay this, because allocation sets the page void and each card fills only its own interior |
| `ansi.paint`, full frame, no previous buffer | 8.4 ms → **54,934 bytes** |
| `ansi.paint`, one cell actually changed | 4.2 ms → **390 bytes** |
| scaling | 80×24 → 12.5 ms · 160×48 → 49 ms · 320×96 → 129 ms (≈5 µs/cell) |
| distinct (fg, bg) pairs / distinct values in a frame | 86 / 56 |

The frame decomposes honestly: **the seven cards are four fifths or more of it, and in
steady state most of them had nothing to repaint.** The 23.3 ms of text metrics lives
*inside* that repaint rather than beside it, so the two savings overlap and are not
added — which is why the targets below are stated per path. Repeated runs of §7.3 on one
machine spread the frame across 45.7–49.0 ms (±4%), so floors are set with that slack in
them and a CI assertion is written against a *cell count*, never against one number.

Two of these are the design. **390 bytes** is what the board already transmits when one
cell changes, because the diff in `run()` is live and correct — the emission half of
M9 is done. **40 ms** is what it costs to discover that, paid whether anything changed
or not: the problem is construction, not transmission. That is why §3.4 abandons
immediate-mode rebuild, and why nothing has to be invented to replace the diff.

Targets, all asserted in CI (§9), expressed against cell counts rather than wall-clock
so a loaded runner cannot fail them for unrelated reasons:

| Budget | Target | Basis |
| --- | --- | --- |
| Text metrics per frame | **< 0.3 ms** | memoised `run_width` + a 64 KiB class table: 23.3 ms of the frame measured away (17.4 + 6.0), and 1.1 → 0.1 ms on the isolated hot loop, 8.2× |
| Static *full* rebuild, 160×48 | **< 30 ms** after step 2, **< 20 ms** goal | **both met: 23.1 ms after step 2, 14.2 ms after step 4b** (was 45.7–49.0), with the 28 golden grids byte-identical throughout |
| Steady-state repaint, one card dirty | **< 6 ms**, goal **< 3 ms** | **met: 2.14 ms measured after step 4b**, against 14.2 ms for the same frame rebuilt (85% saved). The goal was reached by retaining whole cards rather than by the planned sub-region invalidation inside a card, because the residual turned out to be the *composite*, not the paint: blitting six unchanged cards one cell at a time cost more than painting one changed card. See §7.2 |
| Bytes per steady-state frame | **< 2 KiB** | measured 390 bytes for a one-cell change; a lane row changing is a few hundred more |
| Resize repaint | **< 40 ms, budget 100 ms** | full rebuild is correct here (M22's rule for any structural change) and a drag-resize coalesces to one paint per frame |
| Idle session | **0 paints** — **met** | M5: no source changes, no message, no frame. `IDLE_REPAINT` -- the twenty-second timeout that re-emitted the whole frame -- is gone, and `tests/test_ui_idle.py` asserts an idle session paints nothing |
| Conformance suite, both registers | **< 60 s**, **not yet met: 65 s** | the "7 m 26 s baseline" was measured wrong; see the correction after this table. The metrics work plus a cheaper `props_from_fixtures` brought 91 s to 65 s, still short of the floor |
| Steady-state RSS | **< 40 MB** | **target, never measured here.** The arithmetic is the argument — two 7,680-cell grids plus seven retained card surfaces plus ring buffers — and nothing in this repository reads the board's own RSS. Engine RSS is read and reported (`host_caps`, the adapters); board RSS has no instrument. |
| CPU while idle | **< 0.5 %** of one core | **target, never measured here**, and the stated reason is a justification for the bound rather than evidence about it. The idle-session row above is the measurable half of the same claim: zero paints is what keeps this one plausible. |

Read that table as a warning about ordering: **the metrics fix is nearly free and worth
47%, and everything after it comes from not painting the six cards that did not change.**
No amount of micro-optimisation substitutes for that, which is why step 2 and step 4a are
separate steps rather than one performance phase.

The same ~48 ms is paid twice more, in currencies that are easier to ignore and worse to
live with. `spec.py`'s `resize_ladder` paints **7,424 canvases** — two tiers × 29 heights
× 32 widths × drain × alarms — and both tiers' `app.py --check` runs measured **7 minutes 26
seconds** wall clock together, about 3.7 minutes each (that batch, plus 54.6 s for the 21
unit tests, was the whole 504.8 s). Which is exactly what it means for a conformance suite
to be too slow to run before committing: a check nobody runs is a check that does not
exist (M24). And `--snapshot`, the single-frame path an operator reaches for when a
picture looks wrong in front of them, pays 48 ms of rebuild plus 8.4 ms of emission to
print one static grid. Step 2's acceptance therefore covers the suite as well as the
frame: **`app.py --check` for both tiers completes in under 60 seconds at unchanged coverage**,
which the metrics fix gets most of the way there alone.

#### Correction after step 2: the published baseline was double the real work

`app.py --check` takes a `--tier` flag and then ignores it: `spec.check()` paints both glyph registers
itself, so running it once per tier computed the identical 19 checks twice. The "7 m 26 s for both
tiers" figure above is therefore **225 s of unique work done twice**, not 450 s of work. The
corrected comparison is 225 s → 91 s for a single run that still covers both registers.

Step 2 still missed `< 60 s`, recorded here rather than redefined after the fact. The remainder is
structural: `resize_ladder` paints 7,424 boards and that is most of the 91 s. Two levers exist, both
with a price --

- sampling the ladder more coarsely, which its own docstring argues still covers every band-height
  transition, but which is a genuine reduction in swept area; and
- parallelising the sweep, which keeps every board but adds a process pool to a suite whose current
  defining property is that it is one plain dependency-free script (M27).

What does *not* help is step 4a: a freshly allocated canvas at a new size has no unchanged card to
skip. That number only becomes operator-visible in step 6, where it stops being a test-suite cost.

An attempt to remove the smaller duplication -- eight checks each repainting the same 28 approved
frames -- was implemented, measured at roughly 5 s of the 91, and **reverted**. The boards are
mutable and the falsifiability suite sabotages them deliberately, so a shared cache hands a poisoned
frame to whichever check runs next: it broke three tests, two of them by *passing when they should
have failed*. A 5% win bought with shared mutable state is not a win (M1, M24).

### 7.1 The metric fix, specifically

`is_wide` walks 61 tuples comparing `start <= cp <= end`, 484,380 times per frame,
because the UCD work traded scan cost for version independence. Both are keepable:
build a `bytearray(0x11000)` of width classes once at import from the same table, and
index it. Verified equivalent here across ASCII, box-drawing, quadrant blocks,
Private Use, CJK and fullwidth — `table agrees with linear scan: True` — at 0.27 µs
against 2.23 µs. Then memoise `run_width` on the string: the same 200 label strings are
measured hundreds of times per frame, and a dict hit is not a 51-range scan. Neither
change alters a painted pixel, which is what makes it step 4a rather than a phase.

### 7.2 Step 4b: where the time actually went

The plan assumed the cost of a cache miss was painting a card, so the retained-surface work was
expected to land near the card's own 2.4–9.4 ms and the goal of < 3 ms was reserved for a later
sub-region scheme *inside* each card. The first implementation of the cache landed at **8.09 ms** —
inside target, short of goal — and the reason was not the paint.

A cache hit still has to put six unchanged rectangles onto the grid, and doing that with one Python
call per cell is the same class of work the painter was doing: at 160×48 the blit cost more than the
single card repaint that remained. Replacing it with one slice assignment per row dropped the whole
path to **2.14 ms**, so the goal was reached by fixing the compositor rather than by subdividing the
widgets — and it is the second time this conversion has found the expensive thing to be per-cell
Python calls made for safety rather than per-cell calls made for art (`is_wide` being the first).

Two consequences recorded so they are not rediscovered:

- The per-cell bounds and collision reporting on `Canvas` is a genuine diagnostic and stays, but the
  blit path bypasses it by construction, since a rectangle captured from a card at a geometry is
  already known to lie inside that card at that geometry. The overlap guard in
  `BoardCache.note_rect` is what makes that assumption checked once instead of per cell; with no
  caller left, `Canvas.force` was deleted rather than kept as plausible-looking API.
- Full rebuild improved to 14.2 ms as a side effect because the first frame of a warm process
  benefits from the caches that `paint_card` warms — the number to compare against the step-2
  23.1 ms figure is therefore not directly the same code path, and the honest claim is the ratio
  measured in one process: **85% less work for a frame in which one card changed.**

### 7.3 Reproducing every number in this document

```bash
python3 - <<'PY'
import time, sys; sys.path.insert(0, "dashboard")
import board, canvas, ansi
G, W, H, n = canvas.NF_G, 160, 48, 30
cards, _, _ = board.plan(W, H)

def bench(fn, n=n):
    fn(); t = time.perf_counter()
    for _ in range(n): fn()
    return (time.perf_counter() - t) / n * 1000

cv = board.draw_board(W, H, G)
print(f"full rebuild            {bench(lambda: board.draw_board(W, H, G)):6.2f} ms")
c = canvas.Canvas(W, H, base=canvas.VOID)
print(f"seven cards, shared     {bench(lambda: [board.DRAW[k](c, x, y, w, h, G) for k, x, y, w, h in cards]):6.2f} ms")
print(f"canvas allocation       {bench(lambda: canvas.Canvas(W, H, base=canvas.VOID)):6.2f} ms")
print(f"ansi.paint, no previous {bench(lambda: ansi.paint(cv)):6.2f} ms, {len(ansi.paint(cv)):,} bytes")
for (k, x, y, w, h) in cards:
    print(f"  {k:<11} {w}x{h}  {bench(lambda: board.DRAW[k](c, x, y, w, h, G)):6.2f} ms")
print("fg/bg pairs:", len({(a, b) for r in cv.g for _, a, b in r}),
      "values:", len({v for r in cv.g for c2 in r for v in c2[1:] if v}))
PY
```

For the metrics A/B, patch the two functions and re-run the first line — this is what
turns a claim into a delta:

```python
table = bytearray(0x11000)
for s, e in canvas.WIDE_BMP:
    for cp in range(s, e + 1): table[cp] = 2
canvas.is_wide = lambda ch: ord(ch) < 0x11000 and table[ord(ch)] == 2      # -> ~31 ms
cache = {}
def rw(s, ambiguous=1):
    if (s, ambiguous) not in cache:
        cache[(s, ambiguous)] = sum(canvas.cell_width(x, ambiguous) for x in s)
    return cache[(s, ambiguous)]
canvas.run_width = rw                                                      # -> ~25 ms
```

Do not read a profiler for this. `cProfile` reported `is_wide` as 54% of frame time
where the A/B measurement says 35%, because profiling overhead on half a million
micro-calls dominates the calls themselves — which is M24's rule applied to my own
earlier numbers, and the reason §7 quotes A/B deltas instead of profiles.

---

## 8. Conversion plan

**Status.** Steps 0 through 3 have landed. So have 4a (props by value), 4b (the widget contract and
retained surfaces), 4c (column declarations), 4d (the `Widget` protocol), 5 (registry, model, module
contract, ComfyUI out of core) and 6 (keymap as data, the message loop, overlay *state*, drain mode).
"Overlay state" is the honest wording: step 6 shipped the stack, the mode rules and the tests, and no
renderer, so five advertised keys pushed a panel that painted nothing. The renderer landed as §12's
phase 4, with the panels themselves specified rather than sketched.
Step 7 is part-made: the proxy's `/inflight` endpoint exists, the probe carries its table, the
parsers reach a painted frame, `open shell` is bound, Settings persists and is wired to the frame, and
**both plots are live** -- the board samples its own history and the proxy credits output tokens, so
the curves move (see "The live plots" below). The launcher is in the tree too — §12's phases 5 and 6 —
so what is left of step 7 is verification on a host with Docker, named in "Where step 7 stands".
Where a step's measured result differs from the target set here, the difference is recorded in §7
rather than the target being quietly rewritten.

Seven steps, each independently shippable, each ending with the board painting the
approved picture. Nothing in any step changes what the operator sees, because the
approved picture is the regression test for all of them. Steps 1–5 are the mockup
becoming a prototype; 6–7 are the prototype becoming the product.

### Where step 7 stands

The data path is real and demonstrated, which was the open question the design phase left
behind. A live request now travels from the handler that accepted it, through the in-memory
registry, out of `/inflight`, into the file the probe writes, through four parsers, and into
specific cells of a frame. `tests/test_ui_inflight.py` exercises all of it against a proxy it
starts itself, and it is the only test on that path that does not begin from a fixture someone
transcribed by hand.

Two things that path proved, and one it did not:

- The registry keys rows by the request id it generated, not by the one it was handed. The
  integration test caught this as a row that never left the table; a unit test could not have,
  because nothing short of a second request would have collided.
- `merge_services` had to be introduced. Concatenating the proxy's services onto the model
  duplicated every entry on every poll, which is invisible in a replay and unmistakable on a
  board polled once a second for eight hours.
- What it did *not* prove is the launcher's half. The probe is designed to run as
  `compose exec -T kimi-agent … --report /tmp/x.json` and be copied out; no test in this
  repository has ever run that command, because nothing in here has Docker.

The session facts used to arrive the same way, through `ui.source.session.SessionSource` reading
`docker compose logs kimi-agent` in a host-side process, and they still do for any reader on the host.
The token part changed when the board moved into the container (phase 5), because the only way to give
a container the token was to write it into a file that container can read -- which is exactly what
`tools/open_kimi_browser.py`'s rule forbids: *capture the logs in memory, do not copy them into a new
file*. So the collector ships the URL with its fragment cut off, and the credential stops at the
boundary. What the footer needs is where the session is, and `http://127.0.0.1:5494/` says that; the
full authenticated URL is still one host command away, and the launcher already opened the browser.
`tests/test_harness_snapshot.py::SessionFactsComeFromTheBanner` asserts the absence on the serialised
payload rather than on one field, and that a fragment which is *not* named `token` is stripped too.
The banner is still read once and held: Kimi mints the token at agent start, so a re-read could only
find a different session or nothing, and showing a stale token as current is the failure worth
designing against.

Three sources fold now -- proxy, compose, session -- through a table (`ui.app.live.FOLD`), and a
source with no registered folder is reported as a missing field rather than passed over. Services
merge per *origin* rather than by name alone, because a container dropped from the plan stops
appearing in `compose ps` and an update-only merge would leave its last-known-healthy row on the
board for the rest of the session; `origin` is a parameter rather than read off the rows so that an
empty answer is still attributable, or "no containers" and "did not reply" collapse together. A board that quietly ignored a poll would show exactly the
facts it already had and look entirely healthy.

Two pixel decisions the operator had left open are made, both reversible by re-capturing the
grids from the revision before this one:

- `open shell` is bound to `o`. `s` was taken by the stack view, and the shell is the one action
  whose result cannot be dismissed with escape.
- MODULES no longer shares `throughput`'s cyan. Six identities covered six cards, and a seventh
  card could only have been dealt a duplicate, so the palette gained `MAG`, an orchid in the one
  region of the hue wheel nothing else occupies. It clears the same AA floors as the rest of the
  identities, `GRANDFATHERED` is now empty, and the guard that used to assert the collision
  exists asserts its absence instead.

### The live plots, and what making them move actually required

The operator's first sight of a live board was two charts that never changed. The cause was not the
poll interval: `props_from_model()` starts from the fixture props and overrides what the report
supplies, and it simply never overrode `rate_series` or `token_series`. Every live frame repainted the
mockup's synthetic 240-point arrays beside genuinely live counters. It is the purest instance in this
conversion of why the goldens cannot be the whole check -- when the wrong value is a constant, the
approved picture and the live picture agree perfectly and both are green.

Four decisions came out of fixing it, and each is load-bearing beyond the charts:

- **History is the board's, not the proxy's.** No endpoint can answer "what was reserved ninety
  seconds ago", so `DashboardModel.samples` is a ring of `Sample` the fold appends once per reading
  (`ui.app.live.note_sample`). The proxy reports state; only the loop knows when it last asked.
- **The sample cadence is the graph's resolution, not the poll's.** The axis is ten minutes across 240
  points, so one column is 2.5 s (`SAMPLE_DT`), and a poll inside the same column records nothing and
  asks for no paint. The counters keep their one-second interval because their stated reason is
  legibility, not the plot. What this buys is M5 in its strictest form: time alone advances the plot,
  and `apply` answers `paint` when a column is filled and `none` when it is not -- so the curves move
  without the board regaining an idle timer.
- **Plots are bucketed by time, not by index.** `resample` divides by index, which is right for the
  fixture array and wrong for a polled one: a source that backs off to thirty seconds would slide
  everything after the gap left, drawing a real spike at the wrong minute. `ui.flow.scale.bucket`
  gives each column `window/points` seconds and leaves an unobserved column `None`, which the chart
  already draws as blank.
- **The proxy publishes a cumulative counter, never a rate.** `InFlightRegistry.output_tokens` is
  settled per attempt through `credited_output`, the same function `Cost.credit` uses for the rate
  ledger, so the two cannot disagree about what an attempt produced. A rate sampled between two polls
  is lost; a total cannot be. The board differences it, clamping a negative delta (a proxy that
  restarted) to zero rather than drawing the session's largest spike at the moment the least can be
  said. Requests with no reported usage still count, from the character estimate, and
  `output_tokens_unmeasured` is how the card says how much of the curve was never measured.

`None` is carried all the way to the painter for a reason. Until the stack restarts onto this proxy
revision, no token counter exists, and a board that read that as `0.0` would print a confident flat
line -- indistinguishable from an idle session. So the throughput numeral, its peak and mean, and the
plot's own tick labels are all *absent* rather than zero when nothing was measured.

Two defects the work uncovered, both pre-existing and both now fixed:

- **`resample` crashed on a bucket of nothing.** Its docstring promised that `None` renders as blank,
  but `sum(bucket)` on an all-`None` slice is a `TypeError`. The mock arrays have no `None` and the
  short-data path returns before bucketing, so no frame had ever built such a bucket. The live series
  produces them on every board younger than its axis.
- **Alarm ages reset on every poll.** `_fold_proxy` clears the board's derived alarms on the way out,
  and `apply` then merged the freshly derived set against that cleared list, so `first_seen` restarted
  once a second. The ALARMS card's `8s ago` column was therefore always wrong, and -- because the
  changed tuple made `model.alarms != before.alarms` -- a completely unchanged board repainted every
  poll. The idle-session test only held before because that fixture had no outstanding alarm at all.

`tests/fixtures/proxy_report_captured.json` gained the `rates` block it had never carried (the proxy
has always emitted it; the probe had never asked for it, which is why the out/min meter had no
source). It deliberately still lacks the two token names: that is what an un-upgraded proxy sends,
and it is the repository's only fixture for that state. **Re-capturing it needs care** -- the checked-in
copy carries `"endpoint": "https://endpoint-redacted.invalid"`, and raw live bytes name the real
provider host, which is not something to commit.

The 28 golden frames were re-captured once for this work. 24 moved, in one column each and for one
reason: the LANES `share` figures, which had been three rows divided by two different quantities
(`docs` §8's standing decision was that the shared pool is the denominator for all three). The
captured delta is `27.9% -> 52.4%` and `33.2% -> 15.7%`, and the three now sum to the 68.1% the
CAPACITY card reports two cards away. Reversible by re-capturing from the previous revision.

**The pool can be oversubscribed, and that is not an error.** A request priced at or above the
provider's exclusive threshold is admitted alone *even though its own reservation exceeds the shared
budget* -- the live proxy was read reporting 414,962 tokens reserved against a 332,500 allowance
while one long-lane turn held the counter to itself. The mock picture peaks at 68.1%, so nothing in
the approved set had ever drawn a value above its own limit line, and the first thing the live board
did was expose two defects in that unexercised region: the plot's limit-line label sits on the row the
trace reaches, and its amber went to 1.88:1 on the data fill underneath it (fixed by giving the label
the same ground-aware ink the dashes already chose, `best_on` over the cell it lands on), and every
figure above 100% needed to be printed rather than clamped -- `414,962 / 332,500` and `124.8%` are the
truth, and a gauge that caps at 100% hides how far outside the allowance a lone request has gone.
`tests/test_dashboard_board.py::AnOversubscribedPoolStillPaints` holds both, including that the trace
crossing its ceiling still draws inside its frames.

**The rate axis was clipped by its own cleverness, and the mock picture had been showing it.** A
budget chart scales to the budget, so headroom is readable; a rate chart has no budget, so `area_chart`
scaled it to the 90th percentile of its window -- the stated reason being that scaling to the maximum
lets one transient spike own the upper half of the plot and flatten every real change into the floor.
That reasoning has a hole in it, because a percentile is a *position* in a distribution rather than a
bound on it. Take a ten-minute window that was busy for one minute and idle for nine: the 90th rank of
that series lands inside the idle tail, so it is `0.0`, the axis collapses to about 1.25, and every
historical column is clamped to the top row. The operator saw exactly that -- "historical data gets
chopped as it runs off the scale when throughput drops to zero" -- and the mock had been confessing it
the whole time: the card prints `peak 61.4` beside an axis that stopped at `60`.

So the axis now covers the greater of the policy line and the tallest column it is drawing. A spike
costs vertical resolution instead of honesty, which is the correct trade -- a flattened profile is
still the profile that was measured, and a clipped one is a different series. Two corollaries came out
of the same edit:

- the ceiling is still the scale on a plot too short to draw the limit line. The old code cleared
  `ceiling` *before* choosing the scale, so a four-row CAPACITY chart measured its 226k reservation
  against an axis topping at 240k -- a 332k budget line that would have been off the chart entirely
  had there been room to draw it -- while the same pool in a taller plot read against 360k. What
  spread remains between those two is nice-number rounding across different tick counts (360 at four
  intervals, 450 at three), which is deliberate: round tick labels matter more than an identical
  ceiling value.
- a genuinely quiet window scales to the floor of 1, where `axis_scale` hands back a step below 1 and
  the integer-rounded tick labels collide as `0/1/1/2` -- text that reads like a measurement of
  something very small rather than a placeholder. Ticks now carry one decimal when the whole axis is
  under 2.

Nothing in the suite had ever tested `area_chart` directly, which is how this survived;
`tests/test_ui_scale.py::TheChartAxisCoversWhatItDraws` states the bound across burst, late-spike,
steady, rising and oversubscribed shapes, and asserts the collision-free axis. `percentile` stays a
`ui.flow.scale` primitive with its contract now written on it -- it returns `0.0` for the busy-then-idle
window above, which is precisely why no caller should take an axis from it.

This moved 20 of the 28 approved frames (the axis ticks and the gridline rows they move). The new
throughput axis reads 25/50/75 against that same `peak 61.4`. §12 keeps the running list of
re-captures and their reasons.

### Step 0 — Freeze the spec (capture only, nothing to change)

`dashboard/` is untracked, so the first act is committing it: the mockup becomes a named
revision, and its hash is recorded in `tools/ui/audit/golden.py` so every later grid diff
is against a specific picture rather than against "whatever it looked like last week".
Then capture golden grids from what `spec.py` already enumerates — `SHAPES`'s seven
approved entries (232×58 ultrawide, 160×48, 160×48 drain, 128×38 laptop, 104×30 small,
86×62 portrait, 80×24 support floor) × both tiers × both alarm states, which is the
28-canvas set `frames()` already paints, plus the `resize_ladder` sweep of 2–240 columns
against 6–64 rows as the property test that no single golden can be.
**Acceptance: 28 golden grids written and byte-stable across two runs.**

### Step 1 — Split `canvas.py` by layer, change no behaviour

Cut the 1,260-line file along the seam already visible in its own symbol list:
`glyph/width.py` (`is_wide`, `cell_width`, `run_width`, `_plain_run`), `glyph/tier.py`
(`NF_G`, `PLAIN_G`, `check_tier`, `same_roles`, `distinct_glyphs`, `assert_single_cells`),
`chroma/math.py` (`rgb`, `hexs`, `mix`, `alpha`, `contrast`, `best_on`, `data_fill`,
`pressure`, `budget_ink`), `flow/scale.py` (`nice_step`, `axis_scale`, `nice_max`,
`resample`, `percentile`), `grid/canvas.py` (`Canvas` and its 20 methods), `widget/*`
(`card`, `meter`, `row_band`, `meter_group`, `area_chart`, `halfblock_pair`,
`figlet_number`, `smblock_width`, `status_mark`, `calm_frame`), and
`tools/ui/audit/` (`legibility_audit`, `calm_audit`, `even_widths`, `cells`, `cells_fit`).

`grid/canvas.py` was to absorb `cells.py`'s `BRIDGE` coalescing so there is one emitter. It did not
happen here — the coalescing moved into `ui/shell/emit.py` in the launch-integration work instead,
which is where a diff that has to survive a resize and a handoff actually needs it (see §3 "As
built"). Of the names in the list above, `legibility_audit` landed in `ui/audit/picture.py`,
`calm_audit` and `calm_frame` in `ui/widget/calm.py`, and `even_widths` and `cells_fit` in
`ui/flow/columns.py` rather than in `ui/audit/`.
**Acceptance: golden grids byte-identical; the 19 checks unchanged and passing; ruff
clean; `import dashboard.canvas` raises `ModuleNotFoundError`.**

### Step 2 — Fix the metrics, then close the budget

§7.1. Land the measurement harness alongside it so the numbers are CI's, not mine.
**Acceptance: static full rebuild < 30 ms as the committed floor, with the measured
landing point around 25.7 ms recorded (§7); text metrics < 0.3 ms; `app.py --check` under
60 seconds at unchanged coverage (the "for both tiers / 7 m 26 s" baseline in that first draft was
double-counting -- `app.py --check` is tier-independent and computes the same 19 checks twice, so the
real unique work was 225 s and the landing point 91 s, still short of the floor; see §7.1's
correction); byte-identical grids; a committed cost floor that fails when any bound is
broken** -- that last one landed as `tests/test_ui_budget.py::FrameBudget` rather than the
`budget.py` this step named, which §3 "As built" records. The sub-10 ms figures belong to step 4a's
retained surfaces and must not be asserted here, because the metrics fix cannot reach them — and a
floor nobody can meet is a floor that gets deleted under pressure.

### Step 3 — `chroma/theme.py`: tokens as tiers, guarantees as code

Build the three-tier table from the 21 declared values; move `TAB_INK`, `data_fill`,
the 1.10 groove floor, the 1.25 plot floor and the contrast ratios into `resolve()`;
delete every hex below the theme layer, including `board.py`'s `"#f7768e"`.
**Acceptance: `grep -rn '#[0-9a-f]\{6\}' tools/ui/widget/ tools/ui/flow/` empty; the
contrast table passes at truecolor *and* ANSI-16; deliberately making a role
unreadable raises at resolve time, not a bad pixel at paint time (M11, M24).**

### Step 4 — The component contract, and the painters become cards

Define `Widget`/`StatefulWidget`/`Props`; wrap the seven approved cards as `Card`
compositions of `Panel` + `Readout`/`Meter`/`Chart`/`Columns`/`Text`; **delete the eight
fixture globals** so `d_capacity` receives `CapacityProps` and `d_requests` receives
`RequestProps`; move the phrasing ladders into `Columns` declarations. Step 4a is the
retained-surface/damage work from §3.4, because the contract is what makes it possible
to know which surface to invalidate. **Acceptance: the painters take no argument that is
not `area`, `surface`, or a props value; a unit test constructs two `RequestProps` with
different `BarMode` values in the same process and both paint correctly, which is
impossible today; golden grids identical; one-card-dirty repaint < 6 ms, goal < 3 ms; and
**the two sabotage patches recorded in the manifesto's M1 — `CAP_FRAC` and `CALM_ART`
today invisible to the goldens because they are bound as default arguments — are both
detected**, which is the executable form of "the painters take props by value".

### Step 5 — Registry, model, and the end of ambient everything

`app/registry.py` holds cards, widgets, actions and bindings; `d_module` is deleted and
`app/module_surface.py` renders whatever §6 declared, with live state arriving through a module's
`module_dashboard` hook; `model/dashboard.py` replaces the
fixtures; `source/*` gains the clock. The board's data is now a `DashboardModel`
instance, and the prototype's fixtures become `showcase/model()` returning one (that last move did
not happen — see §3 "As built"; the mockup still owns them because the goldens are captured from
it).
**Acceptance: a fixture module that core has never heard of produces a card and a
working action; removing it from the registry removes the card with no other edit;
`grep -n "comfyui" tools/ui/` hits only test fixtures.**

### Step 6 — The loop: keys, focus, overlays, modes

`shell/keys.py`'s `Binding` table becomes the board's keymap, and the footer legend is
generated from it (M18). This is subtler than deleting a constant, because `board.py`'s
`KEYS` is already a four-rung degradation ladder — nine entries, then seven, then
`[?] keys [x] stop idle [q] quit`, then just `[?]` and `[q]` — which is M16 done correctly
and is worth preserving as behaviour. What is missing is the other half: those strings are
the *only* statement of what a key does, so nothing dispatches on them, and a legend row
can advertise a key with no handler behind it. Under M18 the ladder is a list of
`Binding`s and the legend is rendered from whatever fits, which keeps the degradation and
removes the ability to lie. Add `app/loop.py` (messages in, one paint out),
`app/focus.py`, and `app/overlay.py` — where M21 becomes real: an arriving alarm raises
its card in its fixed place, and if the operator is inside a drill-down it waits there as
a count rather than opening over the top of them — plus M20's mode display. This is the
step where `q`, `[x]` drain, `[k]` awake, `[c]` restart, `[r]` requests, `[s]` stack,
`[e]` events and `[a]` alarms stop being prose in a tuple and become bindings with
descriptions, `when` guards, and a legend that cannot lie. **Acceptance: every
legend row is produced by a binding lookup test; a binding added to the table appears in
the legend without a second edit; drain mode's banner, read-only suppression, and
acknowledge-on-keypress all exist; the `IDLE_REPAINT` constant is gone and an idle
session paints zero times.**

### Step 7 — Live data, and the launch flow moves onto the engine

Wire `source/proxy.py` (with `/inflight` in the proxy), `source/compose.py`,
`source/modules.py`; then rebuild `tools/tui/menu.py`, `forest.py`, `input.py`,
`paths.py` and `workspaces.py` as `tools/ui/step/*` on the same loop, and delete
`tools/tui/`. **Acceptance: the launch flow and the dashboard are one process holding one
alt screen, the setup steps render at 80×24 and 320×96, the tier setting is applied to
the *next* launch as designed (it is persistent, so a first-run operator sees the plain
register and every later one sees what they chose), and the whole of `tools/tui/` is
gone.** Until this step the two engines coexist; that is the phase with the most risk of
re-divergence (M2's point about seams), and the mitigation is that step 7 is one step,
not a standing arrangement.

### Resuming this work

Verification that must accompany any further change here, in the order that catches the most:

```sh
python3 -m venv .venv && .venv/bin/pip install -r proxy/requirements.in PyYAML
.venv/bin/python -m unittest discover -s tests     # 2574 tests, ~5.4 min, OK with 40 skipped
(cd tools && ../.venv/bin/python -m ui.audit.golden verify)                  # 28 frames, byte-exact
(cd tools && python3 -m board --check)                                       # 19 checks, ~65 s
(cd tools && python3 -m board --snapshot 160x48 --tier nerd)                  # a frame, no terminal
(cd tools && python3 -m board)                                                 # the live board
```

Install from `requirements.in`, not the lock, when PyYAML rides along: the lock carries
`--require-hashes`, and one command naming both fails outright because the extra requirement has no
hash to check (`ERROR: In --require-hashes mode, all requirements must have their versions pinned
with ==`). Two separate `pip install` invocations work if you want the hashed set; `README.md`'s
Validation section owns the canonical prerequisite line.

`PyYAML` is a genuine second requirement, not a convenience: `tests/test_ci_workflow.py` and
`tests/test_isolated_python_modules.py` import it directly and nothing else pulls it.

Two traps worth knowing before the first edit. Narrowing the unittest filter hides regressions -- a
`-p` pattern once concealed four of them, including the test that proves a fixed bug cannot return.
And a missing dependency is only *half* loud: `tests/test_model_proxy.py` raises `SkipTest` at module
scope, so its rate, reservation, retry and route assertions thin out quietly, while
`tests/test_local_proxy.py`, `tests/test_proxy_recovery.py`, `tests/test_ci_workflow.py` and
`tests/test_isolated_python_modules.py` import `aiohttp`/`yaml` at module scope and fail the run
outright. Measured on a dependency-free interpreter: `FAILED (failures=1, errors=4)`, 2104 tests
counted instead of 2574. So a missing dependency reddens the suite -- but read *which* files
vanished before believing a green run, and never name one of those modules directly to check,
because a module-level `SkipTest` raised that way surfaces as a traceback rather than as a skip.

Next slice, smallest first, each ending with the goldens byte-identical or a stated reason they
moved: the `d_lanes` conversation roll-up plus the throughput card's busy-window and latency rows
(these need accumulators the board does not have yet), then the events ticker reading `model.events`.
The service-check ages on `d_stack` and the launcher cutover are done, so what remains of the launch
side is verification rather than construction: §12's four Docker-only unknowns, and `tools/tui/`'s
deletion.

`tools/proxy_stats.py --watch 1` is still there and still writes a report file, but it is no longer how
the live board is fed: the board now calls the same `collect()` in-process, over the container network,
one second at a time (§12 phase 5). The command's remaining job is a person's -- reading what a running
proxy reports without opening a terminal on the board.

### The remaining mock figures, by name

Six of the honesty defects found so far had one shape: a painter held a literal and the board looked
correct because nothing ever fed it a different value. They surface only when real data reaches the
screen, so this is the standing list of where that is still true -- checked by grep rather than by
memory. The right-hand column says which kind of fix each needs, and they are not all the same: some
only need a value threaded into the painter, and one needs a figure no endpoint produces yet.

| Where | Literal | The real value, and where it already is |
| --- | --- | --- |
| `d_lanes` conversation line | `conversation 41a2   63 turns   1.24M in / 318k out   12 evictions` | the correlation key and a per-conversation roll-up neither endpoint produces. `/inflight` gives the key per live request and nothing else: turns, cumulative tokens and evictions per conversation are history, and history is the one thing the proxy does not keep. Needs a board-side accumulator keyed on `CorrelationKey.session`, which is the same job the sample ring now does for the plots |
| `d_throughput` rate lines | `28.4 tok/s`, `peak 61.4`, `avg 22.1` | **sourced and wired.** The proxy credits output tokens per attempt (`InFlightRegistry.output_tokens`), `note_sample` differences the cumulative counter into a rate, and the card's numeral, peak and mean are three readings of the plotted series. `None` -- drawn as nothing at all -- when the counter is absent, which is every stack that has not yet restarted |
| `d_throughput` busy window | `busy 18m 04s of 2h 14m`, `82% of the window idle` | session uptime is `SessionFacts`, and the proxy's `stats` has no busy-time counter |
| `d_throughput` latency line | `first token p50 0.4s   p95 6.4s   p99 12.2s` | no source. `/inflight` reports per-request `header_ms` for requests still live, and nothing keeps a history of finished ones, so there is no distribution to take a percentile of. Either the proxy tallies them or the card drops the row |
| `d_alarms` summary row | `newest 8s ago   oldest 51s   none acknowledged   [m] mute for 30m` | **sourced and wired.** Newest and oldest are now the minimum and maximum of the ages the rows above were drawn with, which reproduces the approved frame character for character because those literals *were* that fixture's own min and max; the acknowledged count arrives as `BoardProps.alarm_acked`, 0 on both paths because no key acknowledges anything yet; and the `[m] mute` hint is gone rather than kept, because nothing binds `m` and the card advertising a dead key is the M18 defect the footer had already been fixed for. Age *text* also moved off `f"{age}s"` onto `units.age`, which is what the raw float on a live board needed |
| `d_stack` service-check ages | `full tool pass 41m ago   quick 2h 13m ago` | the `service-check.log` the launcher already writes; needs a source, which exists as `service_check` in plan |
| `d_header`, ticker | `up 2h 14m`, the three event lines | the header's uptime is launcher state -- **now absent rather than invented**: `props_from_model` passes `session=model.session`, so with no collector reporting one the header simply has no uptime, no platform and no awake mark. The events are `model.events`, which the fold appends but the ticker does not yet read |

Fixed since this list was first written, and left here so the shape of the fix is reusable: both
plots (`rate_series`, `token_series`) were fixture arrays that `props_from_model` never overrode, so
every live frame repainted the mockup's synthetic curve; the LANES reserved meters and their share
column divided two rows by a lane ceiling and one by the pool; the ALARMS card printed `f"{age}s"`, which
was invisible against the fixture's integer ages and dumped `4.839706295999349s` on a live board; the plot's own limit line was the
literal `332`; the CAPACITY meters, counter tally, rate window, subagent ceiling and alone-price were
mocks; and the throughput card's tallies were written out. All of them now read `PoolFacts`,
`model.totals` or `model.stats`. `d_capacity` was the first of these fixed: it held the budget as a
literal and multiplied the fraction back out for the reserved half, so the mock frame and the
replayed frame displayed different numbers for one allowance and both passed.

Two more came out with the idle marks, and they are the two shapes a figure can be wrong in. The
ALARMS card's `quiet for 41m` was a *finished string* on props, copied from the fixtures onto every
live frame, so a board twenty seconds old claimed a calm it had not watched beside requests it had
counted idle itself; both ages are now instants the fold observes
(`DashboardModel.alarms_quiet_at`, `.requests_idle_at`), subtracted at paint time and formatted by
`units.duration` like every other elapsed figure on the board -- which is why the approved frame now
reads `41m0s` rather than the hand-written `41m`, the old mock having demonstrated a resolution no
live board ever produced. Neither age prints at all until a fold has earned it, and the alarms one
additionally not while an input the rules read has gone silent: `quiet for 12m` above the card's own
`data sources: no live figures` is one border arguing with itself. The IN FLIGHT card's
`admission p99 12.2s` was the other shape -- a figure no endpoint reports at all, on a board whose
proxy keeps counters and per-request waits but no history to take a percentile of. It is gone rather
than sourced, and the width it occupied went to the two facts beside it that are read from real rows,
which the ladder had been shortening to `2 wait` and `41s` to make room for it.

Two structural notes from that sweep, both of which outlive the list:

- **The budget had three homes** (the `(reserved, budget)` pair on props, the LANES footer's own
  literal, and the chart's `ceiling=332`). It now has one: `BoardProps.pool`, a `PoolFacts` that both
  cards and the axis ceiling read. `tests/test_dashboard_board.py::_frame_at` patches that one object
  and asserts all three places moved together, which is the assertion the goldens structurally cannot
  make -- on the mock path every copy is 332,500, so the frames agree forever.
- **Absence and zero are different claims, and the parsers were blurring both.** `/healthz` naming a
  counter without its `context_budget` key produced a budget of 0 in silence (the gap
  `tests/test_ui_source.py::AbsenceIsNotZero` used to characterise; it now pins the fix), and an
  in-flight reply from before the token counter produced "0 requests, 0 tokens". Absent keys are now
  reported in `missing`, `RequestTotals.as_mapping()` omits them, and the cards decline to print a
  figure they never heard. `tests/fixtures/proxy_report_captured.json` is kept as such a reply on
  purpose: it is the only fixture that exercises an out-of-date proxy, which is every stack's state
  until it restarts.

The test that pinned the first fix deliberately asserts the reported *pair* rather than "the string
332,500 appears nowhere". The broader assertion would have failed on these six rows and been narrowed
until it passed, which is how an over-reach test turns a known gap into a hidden one.

### Verifying this on a machine that has Docker

Everything above was built and tested without one, which means the harness's own half of step 7 is
the part I cannot claim. The commands below are the ones that close that gap; the first group is
verified here, and the live read is now verified too -- from inside the network rather than from the
host, which is the point of the note under this list.

Run them from the repository root with an interpreter that has the proxy's dependencies. The
system Python on a developer machine usually does not, and the failure is only partly loud: a few
suites raise `SkipTest` at module scope and quietly thin out, while the ones that import `aiohttp`
or `yaml` at module scope error the run. Compare the test count against the number below rather
than trusting an `OK`.

```sh
python3 -m venv .venv && .venv/bin/pip install -r proxy/requirements.in PyYAML
.venv/bin/python -m unittest discover -s tests              # OK, 2574 tests, 40 skipped
(cd tools && ../.venv/bin/python -m ui.audit.golden verify) # PASS: 28 approved frames
(cd tools && python3 -m board --check)         # PASS: 19 checks, 0 problems
(cd tools && python3 -m board --snapshot 160x48 --tier nerd)   # one frame, either register
(cd tools && python3 -m board --snapshot 160x48 --tier plain)
```

**The live proxy read is no longer an unverified claim.** Both endpoints answer from inside the
compose network, and the agent container is in it -- which is the same reason `/healthz` withholds the
host log directory. So the probe can be run from in there with no `exec`, no `cp`, and no published
port:

```sh
python3 tools/proxy_stats.py --report /tmp/proxy-report.json          # one poll
python3 tools/proxy_stats.py --report /tmp/proxy-report.json --watch 1  # keep it current
(cd tools && python3 -m ui.replay /tmp/proxy-report.json --show-missing)
(cd tools && python3 -m board --tier plain --live /tmp/proxy-report.json)
```

Executed against a running stack, that returned `missing: engines` on a remote-only plan and the real
policy figures, and `--watch` is what makes the second form a moving board: `--live` polls the file,
and until the launcher owns a writer (step 7d) a one-shot probe leaves the board reporting the last
moment somebody asked. The host-side `exec`/`cp` pair below is therefore still a *proposal* about a
transport nobody has used, and item 5 remains the assumption to correct.

```sh
docker compose exec -T kimi-agent \
    python3 /opt/kimi-runtime/tools/proxy_stats.py --report /tmp/proxy-report.json
docker compose cp kimi-agent:/tmp/proxy-report.json /tmp/proxy-report.json
(cd tools && ../.venv/bin/python -m ui.replay /tmp/proxy-report.json --show-missing)
```

What to look for, in priority order:

1. `missing` should name nothing except `engines` on a remote-only plan -- and, until the stack
   restarts onto this revision, `inflight.totals.output_tokens` and
   `inflight.totals.output_tokens_unmeasured`, because a proxy that predates the token counter does
   not name it and the board declines to print a tally it never heard rather than a zero. Anything
   else — `counters`, `lanes`, `stats`, `rates`, `inflight` — means a field name in this repository
   disagrees with the proxy actually running, which is the class of defect the captured fixture exists
   to prevent and the one a hand-written fixture could hide forever.
2. `pool` should show a non-zero budget, and `rates` should carry the out/min window the CAPACITY
   meter prints. `pool` used to read `0 / 0 (0.0%)` no matter what the proxy was doing: `parse_pool`
   and `parse_lane` were reading a flat counter vocabulary (`context:budget`, `active:long`,
   `limit:long`) that the proxy has never emitted, and both stayed green under test because the
   scenario fixture had been transcribed from the same misreading as the parser. The parsers now read
   the nested form and the per-lane figures come from the request table, since three lanes share one
   counter and no depth of the snapshot says which lane a request arrived on. Absence is now reported
   at key level as well: a shared counter that has lost `context_budget` or `reserved_context` appears
   in `missing` rather than becoming a budget of 0 in calm colours, and the probe had never asked for
   `rates` at all, so the rate window had no source until it did.
   `tests/fixtures/proxy_report_captured.json` is the live bytes this is checked against; if your
   `missing` list names a counter field, that file is the one that is out of date, and re-capturing
   it is the fix -- **after re-applying its endpoint redaction.** The checked-in copy carries
   `"endpoint": "https://endpoint-redacted.invalid"`, and the real reply names your provider host,
   which is not something to commit.
3. `requests` should list one row per live generation, and `totals.output_tokens` should climb after
   one. Send a prompt, run the probe mid-turn, and check the row's `lane`, `state` and `reservation`
   against what you expect that turn to be charged; then poll again once it finishes and the tally
   should have moved by roughly the tokens it delivered. Two polls of that, a `--watch` file apart,
   are what the throughput plot's rate is made from -- so one prompt is enough to see the curve leave
   zero, and a `0.0` that never moves means the counter is not reaching the board.
4. The probe exits 0 even when both endpoints refuse: it writes a report saying so rather than
   failing, because the board must distinguish "the proxy refused" from "the probe never ran". An
   `exec` that succeeds while the board shows nothing is expected, not a bug.
5. Whether `exec` is even the right verb. The docstring in `tools/proxy_stats.py` says the probe runs
   the way the service check does, and the service check may start a container of its own instead.
   If the command above fights you, that is the assumption to correct — and it is the last
   unverified one on this path.

---

## 9. Conformance, continued

All 19 checks survive the conversion and each is re-expressed against the contract
rather than against `board.py`. Three of them are the reason the rest can be trusted:
`card frames` (proved falsifiable — delete a corner, get 36 problems), `calm holds
space` (proved — remove the artwork, get 24), and `tier parity` (proved — recolour one
tier's corner, watch it fail). `bar_channel_audit` was the one check that still depended on
ambient configuration — it read `BAR_MODE` and `REQUESTS` through a star-import while the painter
read them off the props — and that is now closed: the check takes the same `BoardProps` the painter
takes, and `tests/test_dashboard_board.py::SelfTest::test_the_bar_channel_audit_catches_a_switch_that_did_not_apply`
supplies the falsification the other eighteen borrowed from `frame_check`.

Of the checks this section proposed as things "the mockup cannot do today", most now exist, under
these names: `budget` is `tests/test_ui_budget.py::FrameBudget` (the floor CI runs), `idle zero
paints` is `tests/test_ui_idle.py::IdleSessionPaintsNothing`, `no module painting` is
`tests/test_ui_module_surface.py::PresentationIsRefused`, `legend is keymap` is
`tests/test_ui_keymap.py::LegendIsGenerated`, and `foreign module` is
`tests/test_ui_registry.py::ForeignModuleSurface`. M14's `ambiguous` parameter is exercised at the
glyph-width layer, over codepoint samples at both `ambiguous=1` and `ambiguous=2`
(`tests/test_ui_budget.py::WidthIsUnchanged`), rather than by re-planning the whole size ladder.

**One is still missing: `resize stability` as specified** — paint one model twice at one size and
assert the card rectangles are identical, which is M8 written as a test. What exists instead is the
`resize ladder` check in `tools/board/spec.py`, which sweeps sizes for integrity (nothing crosses a
border, no label loses its step) but never asks whether two paints at the *same* size agree. It walks
each size twice, once with every input answering and once with two of them gone, because a marker on a
title strip and a row the ALARMS card only reserves when it can afford one are both layout the healthy
sweep never reaches.

Two properties the live-path work added, at the level of the suite rather than the 19 picture checks,
because neither is a property of a frame: **a card's figure follows its fact**, asserted by patching
one `PoolFacts` and watching CAPACITY, LANES and the plot's own limit line move together
(`tests/test_dashboard_board.py`), and **the live path paints what the report said**, asserted both
ways -- a model with no history must paint no curve, and the frame must not contain the mockup's
tallies (`tests/test_ui_replay.py::ThePlotsComeFromHistory`). The second pair is the direct
descendant of the frozen-charts defect: a golden frame cannot catch a wrong value that is a constant,
so the check has to be a substitution rather than a picture.

---

## 10. Open questions

Recorded rather than answered, because each needs the operator rather than an argument.

1. **Colour tier.** The ruling was full truecolor for the dashboard; `caps.py` defaults
   the launch flow to ANSI-16 with a stated reason about inherited contrast. One
   terminal, two surfaces. Recommendation: keep the derivation-by-guarantee theme, run
   truecolor when the terminal claims it *and* the derived table passes, and let
   ANSI-16 be a real reduced theme rather than a re-mapping. That is now a local change
   rather than a re-plumbing — the resolved theme landed, so every derived colour is
   computed in one place — but no ANSI-16 tier has been declared: `theme.resolve()`
   still produces one palette.
2. **`/inflight`'s authentication.** Settled, against the recommendation above: the handler is
   deliberately unauthenticated, matching `/healthz`, reachable only from the agent network, and it
   exposes a truncated SHA-256 of the newest prompt as a grouping label and nothing else — no body,
   no headers, no credentials. The reasoning is in the handler's own docstring
   (`proxy/model_proxy.py`, `inflight_report`); reopening it is a security decision for the operator,
   not a cleanup. `tools/proxy_stats.py` already sends the session bearer to the endpoint, so the
   probe needs no change if the answer ever becomes "protect it".
3. **Focus rings on a glanceable board.** The operator was unconvinced tabbing is the
   right interaction mode. Recommendation: no visible ring at all on the board, with
   `[r]`-style jumps as the primary verbs and focus materialising only inside an opened
   drill-down, where there is genuinely a list to move through. That keeps M19 honest
   without spending a column on chrome nobody wanted.
4. **Does the launch flow keep its 80×24 floor?** It has never had one; the dashboard
   does. Raising the launcher to the same floor is a behaviour change for someone on a
   small terminal, and step 7 is where the two become one question.
5. **Where the golden grids live.** Settled by the tree: in-repository and compressed, at
   `tools/ui/audit/approved.json.gz`, with the revision they were captured from recorded as
   `APPROVED_COMMIT` beside them. A lost store fails loudly rather than silently
   (`StoredPicture::test_the_picture_is_on_disk`), which is the property the git-history
   alternative could not offer in a CI job that may not have it.

---

## 12. The launch integration

The operator's ruling, in their words: the board is to become "the harness's default terminal output
while running", with no flags and no static mock data in the user's path, and `q` replaces Ctrl-C as
the way to stop the harness. Two decisions they made explicitly, because both were theirs to make and
not mine to infer:

- **The board runs inside the agent container**, as the launcher's foreground child, reached with
  `docker compose exec -t kimi-agent python3 -m board`. The proxy is not published to the host and the
  agent container is already in its network, so the board reads both endpoints where they are
  reachable instead of widening a port for the sake of a GUI.
- **Host facts arrive on a slow collector, and `q` confirms.**

### Why that shape, and what it costs

`kimi-agent` has exactly one host bind — the workspace — and `tools/compose_hygiene.py` keeps it that
way. So there is no file the board writes that the host can read, and no socket on the host the proxy
answers. Everything across that boundary goes through `compose exec`/`cp`, in one direction per call.
Running the board inside converts the expensive half of that (the proxy's one-second poll) into no
call at all, and leaves only the cheap half (container and session facts, which change on the scale of
seconds) to be pushed in by the launcher.

The cost is the actions that mutate host state — `[x]` drain, `[k]` keep-awake, `[c]` a module restart.
Those processes are the launcher's children, invisible to the container, so they travel out as
requests the collector drains, and the panel shows the request as waiting until the next snapshot
confirms or fails it. The alternative — a board on the host — buys those three keys back at the price
of publishing `/healthz` and `/inflight` to every process on the machine, and both endpoints are
deliberately unauthenticated inside the network. A second of latency on a restart is the cheaper thing
to ship.

What that latency buys today is honesty rather than speed: the collector has no handle on the
launcher's children, so `keepawake` and `module_restart` come back `ok: false` with the reason, which
the panel prints and an alarm records. `execute()` refuses instead of returning a plausible success,
and that refusal is the point of the round trip — the day the launcher hands the handles over, the
board needs no change, and until then no key on it claims a thing the host did not do. `[l]` is
already real, because reading a container's log needs no handle, only Docker.

### What landed, in six phases

1. **One terminal layer.** `ui/shell/emit.py` is the single grid→bytes path (the board's cell model,
   the launch flow's `BRIDGE` coalescing, `?2026` framing, and `vm()` for the round trip).
   `ui/shell/screen.py` owns the alternate buffer, the claim file, held mode and the notes spool, and
   splits *borrow/release* (buffer only) from *enter/leave* (buffer plus cbreak) — the launcher's CLI
   has to use the first pair, because a short-lived process that took cbreak and exited would leave
   the operator's own shell without echo or line discipline. `dashboard/ansi.py` is deleted, and the
   board's local `Screen` class with it.
2. **The app became a package that ships.** `dashboard/` is `tools/board/`, entered with
   `python3 -m board`; `board.py`→`cards.py`, `app.py`→`runtime.py`, `spec.py` keeps its name. This was
   not tidiness: `tools/modules.py:assemble()` stages `root/tools/*` into the volume that mounts at
   `/opt/kimi-runtime`, so a board at the repository root **never reached the container at all**. The
   package deliberately re-exports nothing — a previous revision did, and every test that sabotages a
   fixture global by patching `board.CAP_FRAC` was silently patching an attribute nothing read, which
   is §3.5's frozen-name defect recreated at package scale and it made the falsifiability suite
   unfalsifiable.
3. **Quit means quit, and only `q` means it.** `QUIT_KEYS = {"q","Q","\x1b","\x03","\x04"}` was
   consulted *before* the keymap, so bare Escape (with no overlay open) and Ctrl-D ended the program —
   invisible while that closed a window, and a way to lose a session once it stops the harness. `q`
   now asks once (`press q again to stop the harness`), is cancelled by any other key, expires after
   five seconds, and inside a panel it leaves the panel rather than escalating. `Shift-Q` still works,
   folded at the one place keys resolve rather than by a shadow binding. The exit contract the launcher
   reads is **0 = the operator asked to stop**, **75 (`EX_TEMPFAIL`) = this program cannot paint**;
   anything else is a crash, and a crash keeps the stack up, because a defect in the interface must
   never cost the operator their session.
4. **Panels, preferences, and a header with no invented words.** `board/views.py` holds the
   drill-downs, the help, and Settings; every key the legend prints opens one of them, and the two
   that cannot act yet say so on screen instead of swallowing the press. `ui/app/settings.py` had
   implemented the operator's terminal preferences with **zero callers**; it is now wired, glyph tier
   applies on the next frame rather than the next launch, and `HARNESS_SETTINGS_ROOT` exists so a test
   never writes a real preference. The header's `up 2h 14m`, `Darwin/x86_64`, `truecolor` and `6/6`
   are all reported facts now, each dropped when nobody reported it.

5. **Both directions across the boundary.** `board/sources.py` holds the two things the board polls:
   `NetworkProxySource`, which calls the *same* `collect()` the standalone probe runs — injected rather
   than imported, because `tools/` is not a package and a flat `import proxy_stats` would bind a second
   copy of it beside the launcher's, which is the exact hazard
   `tests/test_capacity.py::test_no_tools_module_binds_a_sibling_by_its_flat_name` exists to catch — and
   `HostSnapshotSource`, which reads one file. `tools/harness_snapshot.py` is the host half: every ten
   seconds it gathers `compose ps`, the launcher's own service-check verdict ages, and Kimi's ready
   banner, and delivers the lot with a single `compose exec -i -T … cat > tmp && mv -f` — `-i`
   attaches the container's stdin and `-T` keeps a TTY out of front of it — atomic inside the
   container's tmpfs and needing no bind and no port. Outbound, `board/outbound.py` appends one JSON
   line per action to the sibling file the same collector drains at one second. Absence is a value
   throughout: a `compose ps` that fails omits the services block rather than delivering an empty one,
   because the fold already distinguishes "no containers" from "nobody answered", and a collector that
   invented the empty answer would destroy that difference at its source. `logs` is the one allowed
   action the collector can genuinely perform, and it names a service only from the set this cycle's
   `compose ps` reported — a derived set, so a module's container is readable without editing the
   collector, and a name invented in the agent is refused.
6. **The launch hands the terminal over.** `start.sh` redirects `compose up` to
   `${HARNESS_RUNTIME_DIR}/compose.log` (600: `compose logs` carries Kimi's ready banner and that line
   holds the session token), starts the collector as a tracked background pid, and replaces the
   `while kill -0 "$COMPOSE_PID"` wait with `compose exec -t kimi-agent env PYTHONPATH=… python3 -m
   board --live`. `0` from that exec is the operator's `q`, and the launcher falls through to the
   existing teardown; anything else leaves the stack up and prints the log paths, because a defect in
   the interface must not cost the session. The per-second module watchdog the wait-loop used to do
   inline became `module_watchdog`, a background process that ends the launch with `kill -TERM $$`
   rather than `exit` — a background subshell that exits only ends itself. Both new pids join the two
   kill-and-wait lists in `cleanup`, so every way out of the launcher reaps them. `--non-interactive`
   and any non-TTY stdout keep the text path untouched: a board cannot paint into a pipe, and
   `screen.py` already refuses to write escapes when stdout is not a terminal.

**Six golden re-captures, and every one of them is a stated reason rather than a quiet overwrite.**
This is the standing list, newest last, and each is described where the defect is:

1. the LANES `share` denominator, which had been three rows divided by two different quantities (§8);
2. `[,] set` joining the footer, which exposed the legend-truncation defect described below;
3. the drain banner's wording, which promised an effect nothing could produce;
4. the alarms card's summary row, which printed the fixture's ages over live rows, and the `[m] mute`
   hint it dropped, which no key bound;
5. the throughput and capacity axis scale, which clipped history (see §8's axis section);
6. the duration ladder, which moved 28 of 28 frames because every elapsed figure on the board changed
   format at once -- header uptime, service-check ages, the IN FLIGHT elapsed column, and the busy
   window -- and which also re-formatted the mock fixture's own elapsed literals so the approved
   picture demonstrates the format a live board actually emits rather than one it never produces.

The second exposed an unrelated latent defect — adding a binding can
make a tier's widest item exceed its own equal column, and `cells()` clips rather than refusing, which
is how the footer began printing `[q] qu…` at 80 columns. The legend now drops whole items before it
shortens one, and never abbreviates `[q]` or `[?]`, which are the two the operator cannot recover
without. `tests/test_ui_keymap.py::test_no_key_is_ever_cut_in_half` asserts that across 80–320 columns,
and it immediately caught the same defect already sitting in the alarms card's hint row, now fixed too.

### The collector warms up before the board is given the terminal

`start.sh` runs one synchronous `harness_snapshot.py --once` before it execs the board, and prints the
reason if it fails. The collector is on a ten-second cycle and the board polls its file at five, so a
purely background launch meant the first frame of every session went out with no container facts -- and
the board, correctly reporting what it could see, opened with an alarm on the operator's own screen
seconds after a launch that had done nothing wrong. Two mechanisms replaced that race, because a grace
period alone still leaves an empty first frame:

- the warm-up means the snapshot exists before frame one, and `--once` exits non-zero only when the
  container never received it. `cycle()` deliberately swallows every failure and keeps going -- a
  collector that dies on a hiccup leaves a frozen STACK card with no reason on screen -- so "the cycle
  ran" is not the same fact as "the board got the data", and `payload["delivered"]` is what carries the
  difference to a return value;
- `SOURCE_MEANING[name]["grace"]` suppresses the *alarm* for a source that is merely young, in case the
  warm-up is ever slow or absent. The proxy gets no grace, because it is reachable from the first frame
  and its silence is genuinely news. Suppressing the alarm is not suppressing the fact: an empty STACK
  card used to draw a titled box with nothing in it, which on a live board is the normal first second
  of every session, so it now says `no container status reported yet` (`AnEmptyCardSaysItIsEmpty`).
  Absence has to be stated by the widget it belongs to, or a grace period just relocates the confusion
  from the alarm row to the blank space where a card's content should be.

### What `a` is for, and why the drill-down is a modal

The alarm card is where an operator looks when something is wrong, so its detail view is the one they
are most likely to open in a bad mood. Four rules came out of the first real launch, where it produced
a row reading `source host   host: the host collector has not run yet   270.2703822040057` inside a
pink box overlapping STACK.

**No internal vocabulary on screen.** `host` is a source key; "the host collector" is a process the
operator has never been told about, and naming it as the symptom gives them nothing to act on. Each
source now states its own loss in the words a reader needs, at the three lengths the board asks for --
a noun for an aggregate line ("stack status"), a mark for a card title ("no data"), and a sentence for
the modal ("containers, the session URL and the service checks are all read on the host, and none of it
has arrived"). The technical reason is still kept, on the sight record rather than on the alarm, and
the modal prints it on its own line under the sentence it explains: the person debugging a launch needs
it, and there is no reason to make them open a log file three directories deep to get it.

**A label is never derived from an id.** The old fallback was `alarm_id.replace("-", " ")`, which is
how `source-host` became `source host` -- an English-looking phrase that names nothing. `Alarm.label`
is now required in practice, and the fallback is the fixed phrase `unresolved condition`, because a
missing label is a bug in the rule and the card should say that rather than launder a key.

**Every duration on the board uses one ladder.** `<1s`, `47s`, `1m0s`, `59m59s`, `1h0m`, `23h59m`,
`1d4h` -- unit always present, precision dropped as the span grows, no fractional rungs. Four separate
formatters existed (`duration`, an `age` differing only by suppressing the tenth, the header's
`format_uptime`, and inline `f"{age}s"` in the alarms row and the modal), so one screen could print
`2h 14m`, `2h14m` and `270.2703822040057` for three intervals of the same kind. `ui.units.duration`
is now the only one, and `tests/test_ui_units.py::DurationTests` pins every rung plus "no rung is ever
a bare number". Note the deliberate exception: a sub-second *measurement* -- time to first token, queue
admission latency -- is not elapsed time, must not route through this, and reads as garbage under it
(`p50 0.4s` would become `<1s`).

**Alarms have two phrasings, because the card is 26 columns wide at the support floor.** Live alarms
used to carry one sentence repeated as three ladder rungs, so the card had nothing to fall back to and
truncated `no counter on this board is coming from the proxy any more` mid-word. `Rule` states a short
form and the source table states a two-word mark, and
`tests/test_ui_live.py::EveryAlarmHasAShortForm` asserts both structurally: every rule has one, it is
genuinely shorter, it fits the narrow card *as rendered*, and the modal still shows the full sentence.

**The drill-down occludes the widgets.** It used to be a content-sized panel, bottom-anchored inside
the card region, drawn with `card(framed=True)` -- a plain rectangle, no rail, no accent tab, no glyph
mark, and a lower-case title while every card shouted. On screen that was indistinguishable from a
rendering bug, and it covered whichever card happened to be bottom-right. `overlay.panel` now fills
`overlay.interior()` (everything between the header and the legend, taken from the planner's own
measurements so a drain banner moves it for free), draws through the same `card()` every widget uses,
titles itself in the same register with the card's own glyph mark, and budgets rows from the region
instead of the inherited 8-row `MAX_OVERLAY_ROWS` -- which was a launch-flow number and meant a log
view showed five lines and counted the rest. The chrome is the one thing it still will not cover: the
legend is how you find the key that leaves, so a modal that hid it would be inescapable.

**The key that opens a modal closes it,** alongside Escape, and the modal's own footer says so --
`esc or a to close`, generated from the keymap via `key_for()` rather than written by the view, because
the view's name and its binding are facts about a table it does not own.

### Two kinds of bad news, and the three places one of them is said

The row quoted above was an alarm, and the reason it read so badly is that it was the wrong *kind* of
statement. `pool 91% reserved` is a condition of the operator's workload. `the proxy is not answering`
is a reason to distrust that number. They shared one list, one severity scale, and one count in the
ALARMS title, so the thing an operator acts on competed with the state of the interface -- and a board
that could see nothing at all still reported `ALARMS none`, which is the same page with the meanings
reversed.

They are separate now. `ui.model.dashboard.SourceSight` is a record of what the board can still see of
one source, and `DashboardModel.sight` holds one per polled source -- including the healthy ones,
because a list of problems cannot distinguish "this figure is current" from "nobody was asked".
`ui.app.live.source_sight` builds them from the readings, never from the model: a failed poll is an
absence of facts, so no rule over the model can see it, and that is why it was never a rule. The per
source grace that keeps a launch from opening by declaring itself broken now suppresses the *degraded
state* rather than an alarm, and still carries the reason, so a modal opened in the first seconds can
say what is pending.

`tools/board/sight.py` decides where each statement is said, in three registers:

* **the card that reads the lost source marks its own title** -- `CAPACITY  ·  no data`, or `45s old`
  for a source that has gone quiet. Which cards a source feeds is a declared table (`CARD_SOURCES`),
  not a derivation: nothing general can know that LANES reads the pool while STACK reads the collector,
  and a card not listed stays silent rather than accusing the wrong input.
* **the ALARMS card states the worst loss** on one row under a `data sources` heading, with the count
  of degraded inputs on the heading -- so two lost inputs read `data sources (2): no live figures`.
  Its title count stays a count of workload conditions, and a workload with none leaves that title
  with no numeral in it: the card words its zero with the calm mark inside the border, never with
  `none` in the strip, which is what makes a digit there something the operator can believe.
* **the modal lists every one**, each with its full sentence, its age where it has one, its internal
  reason, and the fields a source failed to report. The age appears only here in figures: the card's
  two-word mark has room for `45s old` but not for the sentence it qualifies, and "has gone quiet"
  with no number is not the fact anyone acts on.

All three choose *which* input to name through one function (`sight.pick`), because the ALARMS row, a
card's mark and the modal's first line are three renderings of one judgement. Three hand-written
orderings would disagree as soon as two inputs went bad at once, and the operator reads them side by
side.

A mark rather than a sentence on the cards, because one lost source feeds four of them: the same eight
words printed four times on one screen reads as a fault in the renderer, and a sentence costs a row --
which on a chart card is a row taken off the plot. Neither a card's accent nor its border moves for a
lost input, for the reason the calm mark already gives: a widget that changes colour with its own
content is a widget you have to look for instead of one you can glance at.

Two rules the wording had to earn. **Silent outranks stale** on a card fed by both, because an old
figure still says something and a figure with no input says nothing -- `STACK · 45s old` beside a dead
proxy reassures the wrong way. And **an answer that omitted a field is not a lost input**: it marks
`partial`, never `no data`, because the figures on that card are live and simply not exhaustive.

The section gives its row up before it is drawn. What it may never take is an alarm's own row, or the
calm mark's art on a card tall enough to paint it; the footer under a list of alarms, and a card too
short for the art anyway, both cost it nothing. `python3 -m board --check` walks the whole size ladder
twice, once sighted and once with two inputs gone, so that policy is measured at every geometry rather
than argued about -- and the approved frames are byte-identical through all of it, because the mock
path carries no sight records and a healthy board must draw exactly what it drew before.

### The two defects the live path turned up

Neither was visible on one source or on a mock frame, and both were live-only.

**The drain banner promised something nothing could do.** `x` painted "Stopping harness when all
requests are finished". The proxy has no drain concept — no endpoint, no flag, no queue that stops
admitting — so the sentence asserted an effect the board had no way to cause, and an operator who
believed it would wait for a stop that was never coming. The wording is now "Asked the harness to stop
when requests finish", at every rung, and the request is real: `x` appends `drain` to the channel and
`x` again appends `cancel_drain`. That makes the sentence true of the only thing the board controls.
`tests/test_ui_overlay.py::TheBannerSaysWhatItMeans` asserts the shape of the claim rather than
pinning the literal — every rung must name a request and name the key that undoes it, and no rung may
say the stack *is* stopping — so the next honest rewording is a review rather than a failure. It moved
the eight drain-bearing approved frames and nothing else.

**A second source made an idle board repaint forever.** `merge_alarms` clears every alarm the new list
omits — that is how an alarm gets resolved — and `LiveBoard.apply` built that list from *the reading it
was folding*: complete about the proxy, silent about the host. So each poll cleared the other source's
"nobody answered" and re-raised it a second later, each re-raise resetting `first_seen`, which is the
figure the ALARMS card prints. An unchanged board therefore wrote a new frame every second, and the
age in the row ran backwards (`3.8s`, `1.7s`, `0.0s`) because it was always the age of a fresh alarm.
`test_an_unchanged_file_costs_no_frames` caught it the moment the launcher's board gained its second
source; the fix is `LiveBoard.source_alarms`, which derives the board's own sight-alarms from the last
reading of *every* source. The same change stopped a failed poll from clearing the rule alarms: the
failing path used to merge against blindness alone, so a proxy that would not answer also silently
resolved "in-flight pool 91% reserved".

### Still unverified, and only a host with Docker can close it

The launcher change is written and `bash -n`-clean, but four things about it can only be observed on a
machine that runs the stack:

- whether `SIGWINCH` survives `compose exec -t` across a drag-resize. If it does not, the fallback is a
  resize poll on the loop's existing deadline mechanism — a second timer is not.
- whether `compose exec` reports the remote status faithfully when the remote process dies to a signal,
  since the launcher now branches on exactly one number;
- whether a one-second drain of the request file is responsive enough to feel direct, and whether the
  ten-second snapshot cadence makes a restarted container appear soon enough;
- whether the 80-line window the collector reads from `compose logs` is enough to catch Kimi's banner
  after a busy startup;
- and, still open as of this writing, whether `compose exec -i -T` lands the snapshot on the
  operator's daemon. The launches so far reached that call and failed it for reasons the collector
  could not previously name; the first such reason has been found and fixed (see below), and the next
  one -- if there is one -- will now be printed with its exit status and the command's own words.
  Until a launch reports `delivered`, treat every claim in this section about the *contents* of the
  first frame as unproven.

### The bug that reached an operator, and why no test saw it

The first real launch failed with `NameError: name '_PROBE' is not defined`: `_probe()` declared
`global _PROBE` and read it before any line had ever assigned it. Every test in the suite was green
because every live test passed `--live FILE`, which takes the other branch of `_live_source` and never
calls `_probe` at all. The launcher's own path -- the one line of code this whole integration exists to
run -- was the only untested line in it. `tests/test_board_sources.py::TheLaunchersOwnSourceSelection`
now covers bare `--live`: that it builds a network source, that the `collect` it holds is the same
object the probe module exports (a second load would be two vocabularies again, which is why the
single cached load stayed and gained its initialisation), and that the source's URL is the probe's own
`DEFAULT_URL`.

`DEFAULT_URL`.

The same blind spot then caught the collector three times in a row. The second time it was the
*reporting* that hid the cause; the third time, the reporting is what found it.

**`run()` rejected the one keyword that mattered.** `deliver()` called `runner(..., input=body)` while
the module's real `run(argv, timeout=5.0)` had no `input` parameter, so every delivery raised
`TypeError` before a command was ever built. It surfaced as one line repeating on the operator's
screen once per cycle, and no test saw it because **every** runner in `tests/test_harness_snapshot.py`
is `def __call__(self, argv, **kwargs)`: a stand-in that forgives any keyword cannot fail on a keyword
the real function lacks, and each half of the seam was only ever tested against something more
tolerant than the other. `tests/test_harness_snapshot.py::TheDefaultRunnerIsTheOneProductionUses` now
calls the module's *own* default runner with only `subprocess.run` stubbed, and one of its tests reads
the file's `runner(...)` calls out of the AST and checks every keyword against `run`'s real signature
-- so the next keyword is caught by the suite rather than by the next launch.

**A bool cannot carry a reason, and this one was being thrown away.** With `input` accepted, delivery
started actually running and started failing for a real reason -- which the collector discarded:
`run()` captures stderr under `capture_output=True`, `deliver()` reduced the result to
`returncode == 0`, and the operator got `delivery failed` forever with no cause. Three different
faults (docker absent from PATH, the exec refused by the daemon, the exec never returning inside 8s)
printed one identical sentence. `deliver()` now takes the reporter and names the status and the
command's own last line, and the failure that prompted it is why the flag pair is written down: the
transport needs `-i` to attach the container's stdin, and `-T` alone -- correct for every *reading*
exec in the launcher, none of which sends a body -- leaves `cat` reading a stdin nobody connected,
which at best writes an empty file and exits zero, reporting a success that delivered nothing.

**The launcher then addressed its own flag to docker.** With the reason finally printed, the next
launch said `unknown flag: --once`, exit 1 -- and `--once` is not a docker option. start.sh had built
one array ending in `-- docker compose …` and invoked it as `"${collector[@]}" --once`, so the flag
landed on docker's side of the separator, inside the passthrough argv. The warm-up could therefore
never succeed, on any host, and had never done so. Three things made that survivable: the module
ignored a tail it was never meant to hold rather than objecting; every launcher test runs
`--non-interactive`, which is exactly the branch that skips the collector; and the warm-up tests
called `main(["--runtime-dir", …, "--once"])` with **no tail at all**, so the compose prefix fell back
to its default and the separator was never in the picture. The arrays are now split at the separator,
`main` refuses its own flags on docker's side of it (exit 2, once, naming the flag), and the property
is pinned twice over: `tests/test_harness_snapshot.py::TheLauncherWarmUpAnswersOneQuestion` drives the
launcher's real command line including a root with spaces, and
`tests/test_launchers.py::DashboardHandoffTests::test_the_collector_owns_nothing_after_its_separator`
reads start.sh itself, because that class's own docstring already recorded that nothing short of
Docker executes those lines.

### Two more live-only lies, both from the props bridge

Both came from `props_from_model` starting at
`props_from_fixtures()` and replacing only the fields it knew about:

- it never set `session`, so a board with no collector printed the approved mockup's `up 2h 14m`,
  `Darwin/x86_64` and `awake on` as though the launcher had measured them. The header was already
  written to drop any unreported field, and the painters cannot tell a reported figure from a
  leftover -- that inability is the entire premise of props -- so the fix had to be in the bridge.
- it back-filled `agent_lane` from the fixtures, printing "agent opens on long" for a session nobody
  had designated. The footer already omits that row when the lane names nothing, so this too was one
  line.

`keepawake` had the mirrored defect in the parser: `bool(payload.get("keepawake", True))` turned
"unreported" into a confident yes and would have turned a reported `no` into silence as well. It is now
three-state -- `None`, `False`, `True` -- and the header renders "awake off" for the middle one, so an
absent row means exactly one thing. The mock picture states `keepawake=True` explicitly now instead of
relying on the default, which is what keeps its approved frames byte-identical.

The general lesson, applied to `props_from_model` and nowhere else: **a bridge that starts from the
fixtures has to be enumerated by what it overrides, not by what it remembers to override.** Every field
it fails to name silently keeps a mock value on a live board, and the goldens cannot see it because on
the mock path the mock value is correct.

One consequence of silencing the log stream is worth stating because it changes what the operator
sees: `docker compose up` writes the containers' log stream to stdout and its own orchestration to
stderr, so `>/dev/null 2>>compose.log` keeps the pull, the build and the refused-to-start reason while
dropping Kimi's ready banner -- the line whose URL carries the session token. That is the same rule as
above, applied to a file this time, and it is why the board's footer shows a URL with no fragment. The
banner is one host command away, and the browser was already opened.

Both halves of the channel live in `/tmp/agent-state/`, which is also the agent's own scratch
directory, and that sharing is deliberate: the seeder creates it, it is tmpfs, and nothing has to be
mounted to make it exist. The agent is told not to overwrite them -- three lines in
`runtime/AGENTS.md`, the contract every lane reads. Those lines had to be paid for: the same document
carries a ceiling of 2,500 tokens with a narrow band beneath it
(`tests/test_prompt_guidance.py::SizeFenceTests`), and it reached this work with 12 tokens left, so
adding a note meant tightening existing prose first, which the operator approved and which cost no
meaning -- 52 tokens came back out of phrasing like "which turns a limit it is enforcing into one it is
not". The reason that trade is worth stating rather than skipping is the size of the multiplier: every
token in that file is spent by every lane on every request, so the sentence explaining why a note is
needed is more expensive than the note. Maintenance prose about the two staged documents therefore
lives in the harness's own `AGENTS.md`, where a reader who is not an agent finds it for free.

The sharing is also self-healing, which is why the note is two clauses and not a warning label: a
snapshot the agent overwrites is rewritten on the collector's next ten-second cycle, and a request file
it deletes is recreated by the board's next `open(..., "a")`. The worst an accidental `rm` can do is one
blank panel and one lost keystroke.

`tools/harness_snapshot.py` has never touched a real daemon. Every one of its calls is scripted in
`tests/test_harness_snapshot.py`, including the shape of the `sh -c` payload, so it is tested against
what it will say rather than against Docker.

### Where §8's step 7 stands against this

Step 7's data path is unchanged and still the thing that made all of this testable. What §7 and §8
called "7d and 7e — the launcher and the launch flow, which need a host with Docker" is now done in the
tree: phases 5 and 6 above are the sources, the collector, the request channel and `start.sh`. What is
left of step 7 is one item with a Docker-shaped hole in the verification, not in the code — the
`tools/tui/` deletion, which cannot be proven from a sandbox because proving it means launching the
real flow and watching a real terminal come back.

## 13. What this document is not

It is not a schedule, and it does not contain an estimate of how long any step takes.
The steps are ordered by dependency and by risk, and each ends with the board painting
the approved picture; that is the whole of the sequencing logic. It does not specify the
drill-down screens' content beyond what the approved board already implies, nor the
Settings panel's schema, nor the timeline strip's rendering — those are the design
phase's remaining work and this document's §3.1 and §6 are what they will land on.
