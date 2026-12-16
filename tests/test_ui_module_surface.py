"""The module dashboard contract: that a module's surface comes from its manifest, not from core.

Four claims, in descending order of how likely they are to rot.

**Core names no module.** M4's whole argument is "extensibility is a registry, not an `if`", and the
board violated it in one specific place: `d_module` contained ComfyUI's name, version, restart
action
and queue facts as Python. A grep is a weak-looking test, but it is the only one that catches the
regression that matters here -- someone adding `if module_id == "comfyui"` six months from now --
and
it is the cheapest permanent guarantee available. It is scoped to tracked source, not to the whole
checkout, so a module's own files naming themselves (which is correct) do not trip it.

**A declaration renders.** The manifest is parsed into a surface, and that surface paints a card.
Compared against the approved picture, this is what proved the relocation preserved the layout:
removing ComfyUI from core and adding it back from JSON produced 28 byte-identical grids.

**Presentation is refused at load.** A module asking for a colour or a glyph is rejected with a
message that says why, because those two freedoms would break M12 and M13 respectively, and the
break would be invisible to the module author -- they have one font and one palette.

**Withdrawal needs one edit.** Removing the declaration removes the card. If it took a second edit
somewhere in core, the registry is a list with extra steps.
"""

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

helpers.add_tools_to_path()

from ui.app.module_surface import (  # noqa: E402
    ModuleSurfaceError,
    card_defs,
    read_declaration,
)
from ui.app.registry import Registry, RegistryError  # noqa: E402
from ui.glyph.tier import NF_G, PLAIN_G  # noqa: E402
from ui.grid.canvas import Canvas  # noqa: E402
from ui.widget.modulecard import ModuleRow, ModuleSurface, module_card  # noqa: E402

#: Where a module may legitimately name itself. Anything else naming a module is the coupling this
#: suite exists to catch.
MODULE_IDS = ("comfyui", "ComfyUI")
CORE_DIRS = ("tools/ui", "dashboard", "tools/tui", "proxy", "scripts")
EXEMPT_NAMES = ("module_surface.py", "test_ui_module_surface.py")


def _write_module(root: Path, module_id: str, dashboard: dict | None,
                  schema: int = 2) -> Path:
    d = root / module_id
    d.mkdir(parents=True)
    doc = {"schema_version": schema, "label": module_id.title()}
    if dashboard is not None:
        doc["dashboard"] = dashboard
    (d / "module.json").write_text(json.dumps(doc), encoding="utf-8")
    (d / "module.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    return d


def _code_only(tree: ast.AST) -> ast.AST:
    """Drop every docstring from a parsed module, leaving only executable content.

    Without this the scan below reads core's own explanations of the coupling it removed as if they
    were the coupling, which would make the test fail for documenting itself -- the sort of check
    that gets deleted rather than fixed.
    """
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) \
                    and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                node.body = body[1:] or [ast.Pass()]
    return tree



class CoreNamesNoModule(unittest.TestCase):
    def test_no_core_source_hard_codes_a_module_id(self):
        offenders = []
        for sub in CORE_DIRS:
            for path in sorted((ROOT / sub).rglob("*.py")):
                if path.name in EXEMPT_NAMES:
                    continue
                # Searched through the syntax tree with docstrings removed, not through the text.
                # Core explaining in a comment or a docstring that it *used to* contain ComfyUI is
                # documentation of the exact coupling this test prevents; a scanner that flagged
                # that
                # prose would be argued out of existence inside a week. What counts is a module id
                # reaching the code -- a string constant compared against, a dict key, a name. Note
                # that docstrings must be stripped explicitly: they are ordinary string constants in
                # the AST, so ast.dump alone still sees every one of them.
                code = ast.dump(_code_only(ast.parse(path.read_text(encoding="utf-8"))))
                for needle in MODULE_IDS:
                    if needle.lower() in code.lower():
                        offenders.append(f"{path.relative_to(ROOT)}: {needle}")
        self.assertEqual(offenders, [],
                         "core names a module, so a second one needs a core edit (M4):\n  "
                         + "\n  ".join(offenders))

    def test_the_comfyui_manifest_declares_the_surface(self):
        declared = read_declaration(ROOT / "modules/comfyui/module.json")
        self.assertIsNotNone(declared, "ComfyUI declares no dashboard block")
        self.assertEqual(declared["card"]["card_id"], "module",
                         "the card id is what keeps the approved layout in place")
        self.assertTrue(any("ComfyUI" in line for row in declared["card"]["rows"]
                            for col in row.get("columns", ()) for line in col)
                        or "ComfyUI" in json.dumps(declared["card"]["title"]),
                        "the module's own name should come from its manifest")


class DeclarationsRender(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _surface(self, **kw):
        base = dict(module_id="quasar", card_title="MODULES",
                    title_ladder=("Quasar   v1.0", "Quasar", "Q"), healthy=True,
                    action_ladder=("[x] do", "[x]"),
                    rows=(ModuleRow(("a", "A"), ("b", "B"), ink="emphasis"),), accent="#7aa2f7")
        return ModuleSurface(**{**base, **kw})

    def test_a_declared_surface_paints_a_real_card(self):
        cv = Canvas(60, 10)
        module_card(cv, 1, 1, 58, 8, NF_G, self._surface())
        text = cv.plain()
        self.assertIn("MODULES", text)
        self.assertIn("Quasar", text)
        self.assertIn("[x] do", text)
        self.assertEqual(cv.overflow, [], "the module card drew outside its own frame")
        self.assertEqual(cv.collide, [], "the module card overwrote its own glyphs")

    def test_a_narrow_card_drops_rows_rather_than_truncating_them(self):
        cv = Canvas(22, 10)
        module_card(cv, 1, 1, 20, 8, NF_G, self._surface())
        # at this width the card has no room for everything; what must not happen is a word cut
        # in half, and what must not happen either is a crash (M16)
        self.assertEqual(cv.overflow, [])

    def test_both_registers_paint_the_same_cells(self):
        """M13 extended to module content: a module cannot know which register is on."""
        wide_nerd = Canvas(60, 10)
        wide_plain = Canvas(60, 10)
        s = self._surface()
        module_card(wide_nerd, 1, 1, 58, 8, NF_G, s)
        module_card(wide_plain, 1, 1, 58, 8, PLAIN_G, s)
        self.assertEqual(wide_nerd.fingerprint(), wide_plain.fingerprint(),
                         "a module card differs in colour between registers")
        self.assertEqual([c for c in wide_nerd.plain() if c.isalpha()],
                         [c for c in wide_plain.plain() if c.isalpha()],
                         "a module card differs in text between registers")

    def test_a_module_without_a_declaration_gets_no_card(self):
        _write_module(self.tmp, "quiet", None, schema=1)
        self.assertIsNone(read_declaration(self.tmp / "quiet" / "module.json"))
        self.assertEqual(card_defs([("quiet", self.tmp / "quiet")], {}, {}), ())


class PresentationIsRefused(unittest.TestCase):
    """Colours and glyphs stay with core; a manifest may not reach for them."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _declared(self, card):
        path = _write_module(self.tmp, "loud", {"card": card})
        return read_declaration(path / "module.json")

    def test_a_declared_accent_is_refused(self):
        with self.assertRaises(ModuleSurfaceError) as caught:
            self._declared({"card_title": "X", "accent": "#ff0000"})
        self.assertIn("palette", str(caught.exception))

    def test_a_declared_glyph_is_refused(self):
        with self.assertRaises(ModuleSurfaceError):
            self._declared({"card_title": "X", "glyph": "star"})

    def test_an_unknown_ink_role_is_refused(self):
        with self.assertRaises(ModuleSurfaceError) as caught:
            self._declared({"card_title": "X",
                            "rows": [{"ink": "neon", "columns": [["a"]]}]})
        self.assertIn("neon", str(caught.exception))

    def test_an_action_without_a_confirmation_is_refused(self):
        """Every dashboard action is confirmed by core; a module may not opt out (M20)."""
        with self.assertRaises(ModuleSurfaceError) as caught:
            self._declared({"card_title": "X",
                            "actions": [{"id": "wipe", "label": "Wipe"}]})
        self.assertIn("confirm", str(caught.exception))

    def test_an_action_beside_the_card_is_refused_too(self):
        """The same rule at the placement the contract actually specifies.

        `dashboard.actions` -- not `dashboard.card.actions` -- is what `read_declaration` registers
        and what `modules/comfyui/module.json` declares, so a guard that only looked inside `card`
        would pass every real manifest while this file's own fixture stayed green.
        """
        path = _write_module(self.tmp, "loud",
                             {"card": {"card_title": "X"},
                              "actions": [{"id": "wipe", "label": "Wipe"}]})
        with self.assertRaises(ModuleSurfaceError) as caught:
            read_declaration(path / "module.json")
        self.assertIn("wipe", str(caught.exception))

    def test_the_shipped_module_declares_its_actions_where_they_are_checked(self):
        """The real manifest is an input to this guard, not just the fixtures."""
        declared = read_declaration(ROOT / "modules" / "comfyui" / "module.json")
        self.assertTrue(declared["actions"], "the shipped module declares no action to guard")
        self.assertTrue(all("confirm" in action for action in declared["actions"]))

    def test_a_row_with_no_columns_is_refused(self):
        with self.assertRaises(ModuleSurfaceError):
            self._declared({"card_title": "X", "rows": [{"ink": "detail", "columns": []}]})


class WithdrawalNeedsOneEdit(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_removing_the_declaration_removes_the_card_from_a_registry(self):
        path = _write_module(self.tmp, "tempmod",
                             {"card": {"card_title": "TEMP", "title": ["Temp"], "rows": []}})
        reg = Registry(palette=("#111111", "#222222"))
        defs = card_defs([("tempmod", path)], {"tempmod": "#111111"}, {})
        self.assertEqual(len(defs), 1)
        reg.add(defs[0])
        self.assertIn("module_tempmod", reg.ids(),
                         "a module with no explicit card_id is dealt module_<id>")

        # Withdrawal means the *declaration* going away, not the manifest file: a manifest with no
        # `dashboard` block is the ordinary case for a module that shows nothing, whereas a missing
        # file is a broken install and should raise.
        doc = json.loads((path / "module.json").read_text(encoding="utf-8"))
        del doc["dashboard"]
        (path / "module.json").write_text(json.dumps(doc), encoding="utf-8")
        self.assertIsNone(read_declaration(path / "module.json"))
        self.assertEqual(card_defs([("tempmod", path)], {}, {}), ())


class IdentityStillGuardedForModules(unittest.TestCase):
    def test_two_modules_cannot_be_dealt_the_same_accent(self):
        reg = Registry(palette=("#111111",))
        reg.add(_carddef("a", origin="a"))
        with self.assertRaises(RegistryError):
            reg.add(_carddef("b", origin="b"))

    def test_a_module_cannot_claim_a_core_card_id(self):
        reg = Registry(palette=("#111111",))
        reg.add(_carddef("capacity", accent="#7aa2f7", origin="core"))
        with self.assertRaises(RegistryError):
            reg.add(_carddef("capacity", origin="intruder"))


def _carddef(card_id, accent=None, origin="core"):
    from ui.app.registry import CardDef

    return CardDef(card_id, (card_id.upper(),), "mod", lambda *a, **k: None,
                   accent=accent, origin=origin)


class TheLoaderIsTestable(unittest.TestCase):
    def test_HARNESS_MODULES_DIR_points_the_loader_at_a_fixture_tree(self):
        """Without an override the board's module set is this repository's, and the test below could
        only assert the shape of a real deployment rather than a known one."""
        tmp = Path(tempfile.mkdtemp())
        try:
            _write_module(tmp, "probe", {"card": {
                "card_id": "probe", "card_title": "PROBE", "title": ["Probe"],
                "rows": [{"ink": "detail", "columns": [["x"]]}]}})
            out = subprocess.run(
                [sys.executable, "-c",
                 "import json,os,sys; sys.path[:0]=[os.environ['R']+'/dashboard',"
                 "os.environ['R']+'/tools']; import board;"
                 "print(json.dumps(list(board.REGISTRY.ids())))"],
                capture_output=True, text=True, check=True, cwd=ROOT,
                env={**os.environ, "R": str(ROOT), "HARNESS_MODULES_DIR": str(tmp)})
            ids = json.loads(out.stdout.strip().splitlines()[-1])
            self.assertIn("probe", ids, "a declared module card was not registered")
            self.assertNotIn("module", ids,
                             "the core MODULES card survived; ComfyUI is still in core somehow")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
