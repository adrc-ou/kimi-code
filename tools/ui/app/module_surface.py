"""Read a module's declared dashboard surface out of its manifest.

The harness's module contract says a module needs no core edit (docs/modules.md) and that a folder
without `module.json` is ignored. The interface had not caught up: `d_module` was ComfyUI written in
Python, so its name, its version line, its restart action and its queue/backend facts all lived in
core. This reads them from the module instead.

A module declares an optional `dashboard` block:

    "dashboard": {
      "card": {
        "card_id": "module",
        "card_title": "MODULES",
        "title": ["ComfyUI   v0.21.4", "ComfyUI", "Comfy"],
        "action": ["[c] restart ...", "[c] restart"],
        "rows": [{"ink": "emphasis", "columns": [["queue 3", "3 queued"], ...]}, ...]
      }
    }

Three things are deliberately *not* accepted, each because it would break a guarantee elsewhere:
colours (core owns the palette, a module names a role -- M11), glyphs (the two registers must stay
cell-identical, and a module-supplied character could exist in one register only -- M13), and
free-form text with no ladder (a row that cannot shorten is a row that gets truncated mid-word --
M16).

Module state arrives through the optional `module_dashboard` shell hook, not the manifest: the
manifest is what a module *is*, the hook is what it is *doing*, and conflating them would mean a
static file has to be rewritten whenever a queue depth changes.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from ui.app.registry import CardDef
from ui.widget.modulecard import ModuleSurface, from_declaration, module_card

#: Roles a declared row may name. Mirrors `modulecard.ROW_INK`; re-declared here so a manifest is
#: rejected at load with a message that names the file, rather than at paint time.
ROW_INKS = ("emphasis", "detail", "muted")


class ModuleSurfaceError(ValueError):
    pass


def read_declaration(manifest_path: Path) -> dict[str, Any] | None:
    """The `dashboard` block of one module manifest, or None if the module declares none."""
    try:
        doc = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ModuleSurfaceError(f"{manifest_path}: unreadable manifest ({exc})") from exc
    block = doc.get("dashboard")
    if block is None:
        return None
    if not isinstance(block, dict):
        raise ModuleSurfaceError(
            f"{manifest_path.parent.name}: 'dashboard' must be an object, found "
            f"{type(block).__name__}")
    module_id = doc.get("_module_id") or manifest_path.parent.name
    card = block.get("card")
    if card is None:
        return None
    if not isinstance(card, dict):
        raise ModuleSurfaceError(
            f"{module_id}: 'dashboard.card' must be an object, found {type(card).__name__}")
    _reject_presentation(module_id, card, block.get("actions", ()))
    return {"module_id": module_id, "card": card,
            # Carried, not scheduled: no source in `ui.source` polls a module today, so an
            # interval declared here is not what any timer reads. See `docs/modules.md`.
            "sources": block.get("sources", ()), "actions": block.get("actions", ())}


def _reject_presentation(module_id: str, card: dict[str, Any], actions: Any = ()) -> None:
    """Refuse colour and glyph fields with a message that says why, not just that."""
    for key in ("accent", "colour", "color", "glyph", "icon"):
        if key in card:
            raise ModuleSurfaceError(
                f"{module_id}: dashboard.card may not declare {key!r}. Core owns the palette "
                f"and the glyph registers: a module choosing its own colour breaks the identity "
                f"guarantee (M12), and one choosing its own glyph can name a character that exists "
                f"register and not the other (M13).")
    ink = {row.get("ink") for row in card.get("rows", ()) if isinstance(row, dict)}
    unknown = {i for i in ink if i is not None and i not in ROW_INKS}
    if unknown:
        raise ModuleSurfaceError(
            f"{module_id}: row ink roles {sorted(unknown)} are not declared; choose from "
            f"{list(ROW_INKS)}")
    for row in card.get("rows", ()) or ():
        # Checked here as well as in `from_declaration`. Validation split across two entry points is
        # how a manifest passes the loader and then fails at paint time, which is the worst moment
        # to
        # discover it: the board is already drawn and the message names a widget, not a file.
        columns = row.get("columns") if isinstance(row, dict) else row
        if isinstance(columns, dict) or not columns:
            raise ModuleSurfaceError(
                f"{module_id}: a declared row must carry at least one column, found "
                f"{columns!r}")
    for action in [*actions, *(card.get("actions", ()) or ())]:
        # `actions` is the list the loader actually registers, and it lives *beside* `card`; the
        # nested spelling is checked too so a manifest cannot park an unconfirmed action where the
        # loader does not look. The rule is only real if it cannot be satisfied by placement.
        if isinstance(action, dict) and "confirm" not in action:
            raise ModuleSurfaceError(
                f"{module_id}: action {action.get('id')!r} declares no confirmation. Every "
                f"dashboard action is confirmed by the core before it runs (M20); an action that "
                f"forgets to be careful is still careful, and that guarantee is only real if it "
                f"cannot be turned off.")


def card_defs(selected: list[tuple[str, Path]], accents: dict[str, str],
              surfaces: dict[str, ModuleSurface],
              by_card_id: bool = False) -> tuple[CardDef, ...]:
    """`CardDef`s for the modules that declared a card.

    `selected` is (module_id, module_dir) in selection order, because identity is dealt in
    registration order and the operator's module list order is the only sensible tiebreaker.
    """
    out = []
    for module_id, path in selected:
        declared = read_declaration(path / "module.json")
        if declared is None:
            continue
        card = declared["card"]
        # `accents` is keyed by module id by default, which is what a caller enumerating modules
        # naturally has. Core asks for by_card_id instead, because core may know a card's colour
        # without knowing which module owns it (M4).
        key = (card.get("card_id") or f"module_{module_id}") if by_card_id else module_id
        surface = from_declaration(module_id, card, accent=accents.get(key, ""))
        surfaces[module_id] = surface
        card_id = card.get("card_id") or f"module_{module_id}"
        out.append(CardDef(card_id, (surface.card_title,), "mod",
                           _painter_for(surface),
                           weight=float(card.get("weight", 0.50)),
                           min_w=int(card.get("min_w", 22)),
                           min_h=int(card.get("min_h", 6)),
                           tier=int(card.get("tier", 2)),
                           band=int(card.get("band", 2)),
                           accent=surface.accent, origin=module_id))
    return tuple(out)


def _painter_for(surface: ModuleSurface):
    """Bind one surface to the generic renderer.

    A closure rather than a lookup table keyed by module id, which is the whole point: core must not
    contain a branch that names a module (M4).
    """
    def paint(cv, x, y, w, h, g, p):
        module_card(cv, x, y, w, h, g, surface)
    paint.__name__ = f"module_card[{surface.module_id}]"
    return paint


def probe(module_dir: Path, timeout: float = 2.0) -> dict[str, Any] | None:
    """Ask a module for its live state through `module_dashboard`.

    Read-only, bounded and non-interactive, matching the rule the compatibility probe already
    follows: a hook that hangs must not be able to hang the board with it.

    Nothing calls this yet. `ui.source` has no module source, so the board's poll of the hook is
    the unwired half of this contract -- see `docs/modules.md`, "What is wired today, and what is
    not". The shell side of the rule is tested (`tests/test_module_dashboard_hook.py`); this is the
    entry point that test does not reach.
    """
    script = module_dir / "module.sh"
    if not script.is_file():
        return None
    try:
        proc = subprocess.run(["bash", "-c",
                               f'set -u; source "{script}"; declare -F module_dashboard >/dev/null '
                               f'&& module_dashboard'],
                              capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        parsed = json.loads(proc.stdout)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None
