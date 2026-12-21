"""What each key opens: the drill-downs, the help, and the settings.

A view is a function from what the board already knows -- and how much room it has -- to lines of
text, plus the keys it answers. Three rules fall out of that contract and all are enforced here:

**A view reads props, never globals.** Every view takes the same ``BoardProps`` the painters are
handed, so a drill-down shows the same fact its card showed and cannot disagree with it -- which is
the defect class this conversion has spent seven steps removing.

**A view is told its width.** ``rows(props, model, state, width)`` is handed the interior the modal
will actually draw into, because phrasing has to be chosen against the room it has. The alarms view
takes a ladder per condition -- a full sentence and a short one -- and picking rung [0]
unconditionally was how a 58-character explanation arrived at a 52-column fit and read
`...are unavaila…`, which is the clip the short phrasing exists to stop. A view that
guesses at its own width will be wrong at the support floor and right in every test drawn at 160.

**A key that is advertised must do something.** Every action the footer can name has a view here,
including the one whose data is not reachable yet: an unwired view says so on screen rather than
swallowing the press, because a key that appears to do nothing is indistinguishable from a hung
program, and the operator's next action is to press it again, harder.

Settings is the only view that changes *this machine*, and what it changes is interface state -- the
glyph register and the colour tier -- through the files that already own those preferences. It
writes on each toggle rather than behind a commit key, because a modal with an unlabelled "apply" is
a modal where an operator can press Escape and never learn whether their choice took.

The other view that acts is a panel for a host action, and the difference between the two is the
whole point of writing it down: Settings changes a file this process owns and knows immediately
whether it worked, while a host action leaves through `board.outbound` and its answer comes back on
somebody else's schedule. Those panels therefore show three states, not two -- not asked, asked and
waiting, and answered -- and a refusal is painted as loudly as a success.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Callable, Sequence
from typing import Any

from pathlib import Path

from board import outbound, sight
from ui import units
from ui.app import settings as settings_module
from ui.chroma.theme import THEME
from ui.flow.columns import longest
from ui.shell import keymap


#: The keys a panel answers with a numbered choice. Digits rather than a cursor because a selection
#: model costs focus state, an arrow-key table, and a cursor that has to be legible in both glyph
#: registers -- for a panel that never holds more than a screenful.
TOGGLES = tuple(f"setting_{digit}" for digit in range(1, 10))

PRIMARY = THEME.ink["primary"]
SECONDARY = THEME.ink["secondary"]
AXIS = THEME.ink["axis"]
ALARM = THEME.component["rail_alarm"]


class TerminalStore:
    """The operator's terminal preferences, read and written through ``ui.app.settings``.

    Every write rebuilds the whole record rather than the two keys being changed, because the same
    file also holds the notification preferences: a partial write would silently drop them for the
    next launch, which is a preference lost by the mechanism whose whole purpose is preserving
    preferences. The loader already refuses an unknown key rather than defaulting it; this is the
    other half of the same discipline on the way out.

    ``root`` is the directory whose ``.local`` holds the file. It is persistent and it is not the
    instance directory, because a glyph register is a fact about the person and their terminal, not
    about the workspace that happens to be open -- the reasoning in ``settings.py``, which this
    class exists to keep out of the panel.
    """

    def __init__(self, root: Path | str | None = None) -> None:
        if root is not None:
            self.root = Path(root)
        else:
            # Resolution order: ``HARNESS_SETTINGS_ROOT``, then ``HARNESS_ROOT`` as the launcher
            # sets it, then the account's home. The first variable exists because a test must not
            # write to the operator's real preferences -- a board that quietly edited them from a
            # test run is a side effect no assertion would ever catch.
            chosen = (os.environ.get("HARNESS_SETTINGS_ROOT")
                      or os.environ.get("HARNESS_ROOT") or str(Path.home()))
            self.root = Path(chosen)

    def load(self):
        return settings_module.load_terminal(self.root, create=True)

    def save(self, values: dict[str, Any]):
        current = settings_module.load_terminal(self.root)
        given = values.get("notifications")
        merged = {"glyph_tier": values.get("glyph_tier", current.glyph_tier),
                  "colour_tier": values.get("colour_tier", current.colour_tier),
                  "notifications": {
                      "enabled": given.get("enabled", current.notifications_enabled)
                      if given else current.notifications_enabled,
                      "kinds": list(given.get("kinds", current.notification_kinds))
                      if given else list(current.notification_kinds)}}
        return settings_module.save_terminal(self.root, merged)


def _line(text: str, ink: str = PRIMARY) -> tuple[str, str]:
    return (text, ink)


def _note(text: str) -> tuple[str, str]:
    return (text, SECONDARY)


def _table2(headers: Sequence[str], widths: Sequence[int],
            rows: Sequence[Sequence[Any]]) -> list[tuple[str, str]]:
    """A column table as lines, header first, each cell clipped to its own column.

    Fixed widths rather than the ``Columns`` widget, because a panel is exactly as wide as the
    board's card area and has no slack to give an elastic last column. The card tables keep their
    own widget.
    """
    def render(cells):
        return "".join(str(cell).ljust(width)[:width]
                       for cell, width in zip(cells, widths, strict=True)).rstrip()

    return [(render(headers), AXIS)] + [(render(row), PRIMARY) for row in rows]


def requests_view(props, model, state, width=None):
    """Every request the proxy named, in the order the card used."""
    rows = props.requests
    if not rows:
        return [_note("nothing is in flight")]
    return _table2(("lane", "id", "phase", "age", "carried", "rate"),
                   (6, 6, 11, 8, 14, 9),
                   [(r[0][:5], r[1], r[2], r[3], r[4], r[6]) for r in rows])


def stack_view(props, model, state, width=None):
    """Containers and engines, with the state the last poll actually reported."""
    if not props.services:
        return [_note("no service has reported yet")]
    out = [_note("state as of the last poll; absence means gone")]
    for name, healthy, _age in props.services:
        out.append((f" {'ok' if healthy else '!!'}  {name}", PRIMARY if healthy else ALARM))
    return out


def alarms_view(props, model, state, width=None):
    """Every condition on the card, with the evidence the card had no room for.

    How long each condition has held -- formatted, because this row used to print `str(row[2])` and
    a real elapsed time is a float, so the modal opened with `270.2703822040057` where a person
    expected to read a duration. Each condition's own sentence is already its evidence: a rule
    states its numbers in `text` and the card chooses the rung the width can carry.

    What the board cannot *see* is listed after the alarms, under its own heading, in the same place
    the card puts it. This is the one view with room for the full sentence behind each marker on the
    other cards, and for the internal reason a source did not answer -- "the host collector has not
    run yet" names a part nobody operating the harness has ever been told about, so it appears only
    here, below the plain-language line it explains, where it cannot be mistaken for it. A board
    with no alarms and a dead proxy therefore says "no alarms" and then what it is missing, both of
    which are true where "all quiet" would have been neither.
    """
    sighted = [(text, SECONDARY if not ink else ink) for text, ink in sight.sight_lines(props)]
    if not props.alarms:
        return ([_note("no alarms")] + sighted) if sighted else [_note("all quiet")]
    lines = []
    for row in props.alarms:
        label = str(row[0])
        # An alarm's phrasing arrives as a ladder, widest rung first -- the same shape the card
        # chooses from -- and printing the tuple would show the operator a Python literal.
        # The ladder is widest first, and the modal picks the longest one the room can carry -- the
        # same rule the card applies. Taking rung [0] unconditionally meant a 58-character sentence
        # went to a 52-column fit and the alarm's own evidence arrived clipped mid-word: the defect
        # the short phrasing exists to prevent.
        detail = row[1]
        if isinstance(detail, (tuple, list)):
            room = width if width else 200
            detail = str(longest(max(8, room - 24), *detail) if detail else "")
        held = units.duration(row[2]) if len(row) > 2 else ""
        lines.append((f" {label:<16} {detail}   held {held}".rstrip(), PRIMARY))
    if not sighted:
        return lines
    return lines + [("", SECONDARY)] + sighted


def events_view(props, model, state, width=None):
    """Transitions the board recorded, oldest first within the panel's own budget.

    Read from the model rather than the props: an event is a thing that happened, not a thing that
    is true, and the model is the only place that keeps both kinds apart (M21).
    """
    events = tuple(getattr(model, "events", ()) or ())
    if not events:
        return [_note("no transitions since the board opened")]
    return [(f" {event.kind:<18}{event.text}", SECONDARY) for event in events][-12:]


def _answers(model) -> tuple:
    """The host's answers so far, or nothing on a board that has no model yet.

    The first frame is painted before any source has answered, and the mock path has no model at
    all, so a view that reached for `model.host_actions` directly would be a panel that cannot be
    opened until a poll lands.
    """
    return getattr(model, "host_actions", ()) or ()


def _services(model) -> tuple[str, ...]:
    """The service names the host reported, which is the only set a log request may name."""
    return tuple(s.name for s in getattr(model, "services", ()) or () if getattr(s, "name", ""))


#: What a panel says after it has asked and before the host has answered. About the request, on
#: purpose: this process cannot see the collector, so "working on it" would be a claim about a
#: program it has no way to interrogate.
WAITING = "asked the host  \u00b7  waiting for the answer"

#: Where to look when the wait does not end. The board cannot see the collector -- it has no pid, no
#: socket, and nothing to ping -- so the honest sentence names the symptom's other half instead of
#: claiming the answer is merely late. A collector that stopped is already an alarm on the card the
#: operator is reading this row under.
LATE = "nothing back after a few seconds means the collector is not running"

#: What is offered when there is nobody to ask. The mock path has no collector, and a key that wrote
#: to a file no process reads would be the same lie in a new place.
NO_CHANNEL = "no host channel on this path"


@dataclasses.dataclass
class HostActionView:
    """A panel for a key whose action belongs to the host: it can ask, and it reports the answer.

    Asking sits behind a digit rather than on the key that opened the panel, because these actions
    restart things -- a stray keystroke taking a supervisor down mid-work is not what a footer
    legend promises. The panel is deliberately nameless about *which* module: core may know that a
    card is called "module", never which product fills it, which is the rule
    ``tests/test_ui_module_surface.py`` holds.
    """

    name: str
    action: str
    describe: str
    channel: Any | None = None
    title: tuple[str, ...] = ("host action", "host", "host")
    accent: str = ""
    #: Which glyph the modal's title strip wears, named in the same table the cards read. A view
    #: that titled itself bare would be the one thing on the board without an address.
    mark: str = "info"

    def rows(self, props, model, state, width=None):
        asked = state.asked_id(self.action)
        answer = outbound.answer_for(_answers(model), self.action, asked)
        lines = [_line(self.describe),
                 _note("press 1 to ask the host" if self.channel is not None else NO_CHANNEL)]
        if answer is not None:
            lines.append(_line(f"the host: {'done' if answer.ok else (answer.error or 'refused')}",
                               PRIMARY if answer.ok else ALARM))
        elif asked:
            lines.extend((_note(WAITING), _note(LATE)))
        if state.request_error(self.action):
            lines.append(_note(state.request_error(self.action)))
        return lines

    def handle(self, action: str, state) -> bool:
        if action != "setting_1":
            return False
        if self.channel is None:
            state.request_failed(self.action, NO_CHANNEL)
            return True
        entry, why = self.channel.ask(self.action)
        if entry is None:
            state.request_failed(self.action, why)
        else:
            state.ask(self.action, entry.id)
        return True


@dataclasses.dataclass
class LogsView:
    """The tail of one container's log, asked for rather than streamed.

    The container cannot reach Docker -- one host bind, the workspace, by design -- so the panel
    names the services the host reported and a digit asks the collector for that one's tail. The
    widget caps how many rows a panel takes and counts the rest, which is why the whole window can
    be handed over here: the panel decides what fits, the source decides what is true.
    """

    channel: Any | None = None
    name: str = "logs"
    title: tuple[str, ...] = ("container logs", "logs", "logs")
    accent: str = ""
    mark: str = "term"
    #: The services this panel last drew, remembered so a digit pressed against it can name one.
    #: `handle` gets the interface state and no model, and re-deriving the list would mean giving
    #: the engine a way to ask a view for facts -- a wider change than remembering what was painted.
    _shown: tuple[str, ...] = ()

    def rows(self, props, model, state, width=None):
        if self.channel is None:
            return [_line("container logs are not reachable from inside the agent"),
                    _note("they arrive with the launcher's snapshot collector"),
                    _note("the host path is printed by the launch itself")]
        # Refreshed before any early return, so a service that left the stack cannot stay pickable
        # here after the card behind this panel stopped naming it.
        self._shown = _services(model)
        if not self._shown:
            return [_note("the host has not named a service yet"),
                    _note("nothing to ask for until it answers the collector")]
        lines = [_line("  ".join(f"[{n + 1}] {name}" for n, name in enumerate(self._shown)),
                       PRIMARY)]
        asked = state.asked_id("logs")
        answer = outbound.answer_for(_answers(model), "logs", asked)
        if answer is None:
            lines.append(_note(WAITING if asked else "press a number to ask the host"))
            if asked:
                lines.append(_note(LATE))
            return lines
        if not answer.ok:
            lines.append(_line(f"the host: {answer.error or 'refused'}", ALARM))
            return lines
        lines.append(_line(f"{answer.service}  \u00b7  {len(answer.lines)} lines", PRIMARY))
        lines.extend((text, SECONDARY) for text in answer.lines)
        if state.request_error("logs"):
            lines.append(_note(state.request_error("logs")))
        return lines

    def handle(self, action: str, state) -> bool:
        """Ask for the log tail of the service this digit named on the panel's first row.

        The digits are the panel's own, so a number pressed when the picker had six services names
        the same service the operator read, even if the stack has since changed underneath it -- the
        row they are looking at is the one that is answered.
        """
        if self.channel is None or action not in TOGGLES:
            return False
        pick = TOGGLES.index(action)
        if pick >= len(self._shown):
            return False
        entry, why = self.channel.ask("logs", service=self._shown[pick])
        if entry is None:
            state.request_failed("logs", why)
        else:
            state.ask("logs", entry.id)
        return True


def help_view(props, model, state, width=None):
    """Every binding that answers right now, generated from the table the footer is generated from.

    Overlaid rather than a separate screen because a key reference you must navigate *to* is one
    fewer than anyone reads -- and because the footer truncates on a narrow window, so this is also
    where the names dropped to make room for ``?`` still exist.
    """
    lines = []
    for binding in keymap.active(keymap.DASHBOARD):
        label = binding.label_at(0) or binding.action.replace("_", " ")
        lines.append((f"  {binding.key}    {label}", PRIMARY))
    return lines or [_note("no keys are bound at this width")]


@dataclasses.dataclass
class SettingsView:
    """The preference panel: reads the terminal settings, writes them on every toggle.

    ``store`` is the settings module, injected so a test can point the panel at a temporary
    directory instead of the operator's real preferences. The rows name their own keys, because a
    panel whose choices are invisible until arrowed through is a panel nobody reads.
    """

    store: Any
    name = "settings"
    title = ("settings", "settings", "set")
    accent = THEME.identity["lanes"]
    mark = "key"

    def rows(self, props, model, state, width=None) -> list[tuple[str, str]]:
        # Settings is the only view that needs the interface state: which register the board is
        # drawing in is a fact about the frame, not about the stack, so it cannot come from props.
        # An absent terminal means nothing ever loaded it, and saying so beats an AttributeError
        # inside a panel the operator cannot close because the crash ate the frame.
        terminal = getattr(state, "terminal", None)
        if terminal is None:
            return [_note("no terminal preferences are loaded")]
        # Every element is already a (text, ink) pair; the panel takes no other shape. Wrapping
        # these in a second pass is what turned the two notes into nested tuples and crashed the
        # frame on a width measurement of a string that was actually a pair.
        lines = [_note("nerd fonts needs a terminal font that carries the glyphs"),
                 _line(""),
                 _line(f"  1   nerd fonts   {terminal.glyph_tier}"),
                 _line(f"  2   colour       {terminal.colour_tier}")]
        if state.settings_error:
            lines.append((f"  ! {state.settings_error}", ALARM))
        else:
            lines.append(_note("saved as you change them"))
        return lines

    def handle(self, action: str, state) -> bool:
        """Apply a numbered toggle. True when something changed that the screen should show."""
        terminal = getattr(state, "terminal", None)
        if terminal is None:
            return False
        if action == "setting_1":
            return self._write(state, glyph=("nerd" if terminal.glyph_tier == "plain" else "plain"),
                               colour=terminal.colour_tier)
        if action == "setting_2":
            order = ("truecolor", "256", "16")
            try:
                nxt = order[(order.index(terminal.colour_tier) + 1) % len(order)]
            except ValueError:
                nxt = "truecolor"
            return self._write(state, glyph=terminal.glyph_tier, colour=nxt)
        return False

    def _write(self, state, *, glyph: str, colour: str) -> bool:
        try:
            self.store.save({"glyph_tier": glyph, "colour_tier": colour})
        except Exception as exc:                       # noqa: BLE001 - reported, never fatal
            # A preference that could not be persisted has to be said out loud on the row that asked
            # for it. Raising would take the board down over a read-only settings file, and staying
            # silent would leave the operator believing the change was remembered.
            state.settings_error = f"not saved: {type(exc).__name__}"
            return True
        state.settings_error = None
        state.terminal = self.store.load()
        return True


def build_views(settings_store, channel=None) -> dict[str, Any]:
    """Every action a footer key can name, mapped to the view it opens.

    A function rather than a module constant because Settings needs the settings store and the
    host-action panels need the request channel, and both belong to the process that was launched
    rather than to the import. `channel` is None on the mock path, where the panels say there is
    nobody to ask instead of offering a key that would write to a file nothing reads.
    """
    settings = SettingsView(settings_store)
    named = {
        "requests": requests_view,
        "stack": stack_view,
        "alarms": alarms_view,
        "events": events_view,
        "help": help_view,
    }
    titles = {"requests": ("in flight", "in flight", "flight"),
              "stack": ("stack", "stack", "services"),
              "alarms": ("alarms", "alarms", "alarms"),
              "events": ("events", "events", "events"),
              "help": ("keys", "keys", "keys")}
    marks = {"requests": "req", "stack": "stack", "alarms": "warn",
             "events": "clock", "help": "help"}
    views = {name: _SimpleView(name, titles[name], _accent(name), fn, mark=marks[name])
             for name, fn in named.items()}
    views["logs"] = LogsView(channel=channel, accent=_accent("logs"))
    views["comfy_restart"] = HostActionView(
        name="comfy_restart", action="module_restart", channel=channel, mark="mod",
        describe="a module supervisor restarts on the host, outside this container",
        accent=_accent("comfy_restart"))
    views["keepawake"] = HostActionView(
        name="keepawake", action="keepawake", channel=channel, mark="power",
        describe="holding the host awake is switched on the host, not here",
        accent=_accent("keepawake"))
    views["settings"] = settings
    return views


def _accent(name: str) -> str:
    """The view wears the identity of its card, so opening it is not a colour change."""
    return THEME.identity.get(name, THEME.identity["lanes"])


@dataclasses.dataclass(frozen=True)
class _SimpleView:
    """A read-only view: rows from props, and no keys of its own."""

    name: str
    title: tuple[str, ...]
    accent: str
    _rows: Callable[[Any, Any], list[tuple[str, str]]]
    #: The glyph key the modal wears, so a drill-down is addressed like the card it came from.
    mark: str = "info"

    def rows(self, props, model, state, width=None) -> list[tuple[str, str]]:
        return self._rows(props, model, state, width)

    def handle(self, action: str, state) -> bool:
        return False
