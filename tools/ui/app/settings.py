"""Persistent settings, in the two places they belong.

The operator asked for a Settings control panel whose changes survive sessions. "Survive sessions"
turns out to mean two different things depending on the setting, and storing them in one file gets
one
of them wrong:

**Terminal facts** belong to the person and their machine, not to a workspace. Whether a Nerd Font
is
available, and how many colours the terminal can address, are properties of the emulator in front of
them. The instance directory is keyed by a digest of harness root + workspace + platform, so a tier
stored there must be re-selected for every new workspace the same operator opens in the same
terminal.
These go beside `.local/workspaces.json`, which is the file the harness already designates as the
one
thing that deliberately outlives an instance.

**Workspace facts** belong to a project. Which cards are shown, whether notifications fire for this
stack's event kinds -- these are opinions about a workload, and two workloads legitimately differ.
These go in the instance directory.

That second location has a trap written down in `tools/runtime.sh`: four names are excluded from the
startup sweep and the comment says explicitly they "must not be added by analogy with a neighbour",
because being sweep-exempt is a claim that a file is meant to persist, and the sweep exists to
delete
session material that survived a killed launcher. Adding a name there is therefore a decision to
make
deliberately, which is why `WORKSPACE_FILE` below is one constant with this comment pointing at that
file rather than a string literal buried in a writer.

Two rules the loaders enforce rather than assume:

*Unknown keys are refused, not ignored.* A typo in a settings file silently doing nothing is the
worst
possible failure for a preference -- the operator believes they enabled something. The harness's
config merge is default-deny for the same reason.

*Nothing secret is ever stored here.* The session bearer token is shown on the board because the
operator asked for it in plaintext, and it arrives from Kimi's own startup output. It is not written
to a settings file, because that file is read on every launch, copied in bug reports, and has no
reason to exist on disk at all.
"""

from __future__ import annotations

import dataclasses
import json
import os
import tempfile
from pathlib import Path
from typing import Any

#: Terminal-scoped settings. Lives beside workspaces.json, not inside an instance directory.
TERMINAL_FILE = "dashboard-terminal.json"
#: Workspace-scoped settings, written under the instance runtime directory.
WORKSPACE_FILE = "dashboard-workspace.json"

GLYPH_TIERS = ("plain", "nerd")
COLOUR_TIERS = ("none", "16", "256", "truecolor")

#: Defaults for the terminal file. `plain` is the default because most operators do not have a Nerd
#: Font installed; the ones who do turn it on once and it persists from then on (M13).
TERMINAL_DEFAULTS: dict[str, Any] = {
    "glyph_tier": "plain",
    "colour_tier": "truecolor",
    "notifications": {"enabled": True, "kinds": ["alarm"]},
}

# Defaults for the workspace file. Every approved card is on, because the approved picture shows
# all
#: seven and a setting that hides one by default would repaint the board on first launch.
WORKSPACE_DEFAULTS: dict[str, Any] = {
    "cards": {
        "capacity": True, "throughput": True, "requests": True, "lanes": True,
        "alarms": True, "stack": True, "module": True,
    },
    "notification_kinds": {
        "alarm": True, "service_failed": True, "policy_drift": True,
        "request_refused": False, "drain_started": False,
    },
}


class SettingsError(ValueError):
    """A settings file said something this build does not understand."""


@dataclasses.dataclass(frozen=True)
class TerminalSettings:
    glyph_tier: str = "plain"
    colour_tier: str = "truecolor"
    notifications_enabled: bool = True
    notification_kinds: tuple[str, ...] = ("alarm",)

    @property
    def nerd_font(self) -> bool:
        return self.glyph_tier == "nerd"


@dataclasses.dataclass(frozen=True)
class WorkspaceSettings:
    cards: frozenset[str]
    notification_kinds: frozenset[str]

    def shows(self, card_id: str) -> bool:
        return card_id in self.cards


def load_terminal(root: Path | str, *, create: bool = False) -> TerminalSettings:
    """Read terminal-scoped settings, falling back to defaults when absent.

    Absent is normal -- first launch -- and is not an error. Present-but-wrong is an error, and is
    raised rather than silently defaulted, because silently defaulting is how a typo'd preference
    becomes an operator who believes they turned something on.
    """
    path = Path(root) / ".local" / TERMINAL_FILE
    if not path.is_file():
        if create:
            save_terminal(root, TERMINAL_DEFAULTS)
        return TerminalSettings()
    raw = _read(path)
    unknown = sorted(set(raw) - set(TERMINAL_DEFAULTS))
    if unknown:
        raise SettingsError(
            f"{path.name}: unknown setting(s) {unknown}; this file is not edited by hand, so an "
            f"unknown key means a stale or corrupt file, not a preference")
    tier = str(raw.get("glyph_tier", TERMINAL_DEFAULTS["glyph_tier"]))
    if tier not in GLYPH_TIERS:
        raise SettingsError(f"{path.name}: glyph_tier {tier!r} is not one of {list(GLYPH_TIERS)}")
    colour = str(raw.get("colour_tier", TERMINAL_DEFAULTS["colour_tier"]))
    if colour not in COLOUR_TIERS:
        raise SettingsError(f"{path.name}: colour_tier {colour!r} is not in "
                            f"{list(COLOUR_TIERS)}")
    notes = raw.get("notifications", TERMINAL_DEFAULTS["notifications"])
    if not isinstance(notes, dict):
        raise SettingsError(f"{path.name}: notifications must be an object")
    kinds = notes.get("kinds", TERMINAL_DEFAULTS["notifications"]["kinds"])
    if not isinstance(kinds, list) or any(not isinstance(k, str) for k in kinds):
        raise SettingsError(f"{path.name}: notifications.kinds must be a list of strings")
    return TerminalSettings(glyph_tier=tier, colour_tier=colour,
                            notifications_enabled=bool(notes.get("enabled", True)),
                            notification_kinds=tuple(sorted(str(k) for k in kinds)))


def load_workspace(runtime_dir: Path | str, *,
                   known_cards: tuple[str, ...] = ()) -> WorkspaceSettings:
    """Read workspace-scoped settings from an instance runtime directory."""
    path = Path(runtime_dir) / WORKSPACE_FILE
    defaults = {**WORKSPACE_DEFAULTS,
                "cards": {name: True for name in known_cards} or WORKSPACE_DEFAULTS["cards"]}
    if not path.is_file():
        return _workspace_from(defaults)
    raw = _read(path)
    unknown = sorted(set(raw) - set(WORKSPACE_DEFAULTS))
    if unknown:
        raise SettingsError(f"{path.name}: unknown setting(s) {unknown}")
    cards = raw.get("cards", defaults["cards"])
    if not isinstance(cards, dict):
        raise SettingsError(f"{path.name}: cards must be an object")
    unexpected = sorted(set(cards) - set(defaults["cards"]))
    if unexpected:
        # A card that is not registered is not a preference to remember: it is a module that was
        # deselected, and honouring its hidden state forever would leave the board configured for a
        # stack that no longer exists.
        raise SettingsError(f"{path.name}: cards not offered by this launch: {unexpected}")
    kinds = raw.get("notification_kinds", WORKSPACE_DEFAULTS["notification_kinds"])
    merged = {**WORKSPACE_DEFAULTS["notification_kinds"],
              **(kinds if isinstance(kinds, dict) else {})}
    return _workspace_from({**defaults, "cards": cards, "notification_kinds": merged})


def save_terminal(root: Path | str, values: dict[str, Any]) -> Path:
    return _atomic_write(Path(root) / ".local" / TERMINAL_FILE, values)


def save_workspace(runtime_dir: Path | str, values: dict[str, Any]) -> Path:
    return _atomic_write(Path(runtime_dir) / WORKSPACE_FILE, values)


def _workspace_from(values: dict[str, Any]) -> WorkspaceSettings:
    cards = frozenset(k for k, on in dict(values["cards"]).items() if on)
    kinds = frozenset(k for k, on in dict(values["notification_kinds"]).items() if on)
    return WorkspaceSettings(cards=cards, notification_kinds=kinds)


def _read(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SettingsError(f"{path.name}: unreadable ({type(exc).__name__}); "
                            f"fix or delete the file") from exc
    if not isinstance(doc, dict):
        raise SettingsError(f"{path.name}: expected an object, found {type(doc).__name__}")
    return doc


def _atomic_write(path: Path, values: dict[str, Any]) -> Path:
    """Write via a temporary file and rename.

    A settings file truncated by a crash mid-write is worse than an absent one: it parses as an
    error
    the operator did not cause, and the natural remedy is to delete it, taking their preferences
    with
    it. Rename is atomic on every platform this harness targets. Mode 0600 because the file lives
    under a user's home and the harness's own rule is that generated files there are private.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp",
        delete=False)
    try:
        with handle:
            os.chmod(handle.name, 0o600)
            json.dump(values, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
    except BaseException:
        # The temp file is the only artefact this function owns; leaving it behind means a second
        # launch finds `.dashboard-terminal.json.abc123.tmp` in a directory the operator browses.
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise
    return path
