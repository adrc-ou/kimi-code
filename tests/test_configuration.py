import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The repository root as well as tools/, so that `tests.helpers` resolves under every way of
# running the suite; this file also shells out to the tools, so it needs both on the path.
for _directory in (ROOT, ROOT / "tools"):
    if str(_directory) not in sys.path:
        sys.path.insert(0, str(_directory))

import policy  # noqa: E402

import models as model_setup  # noqa: E402
from tests.helpers import shipped_plan, tracked_files  # noqa: E402


def _front_matter_list(text: str, key: str) -> list[str]:
    """Read one ``key:`` sequence out of a role file's front matter.

    The files are YAML, but PyYAML is not a dependency of this repository and a role listing is
    a flat block of ``- item`` lines, so reading it directly is cheaper than acquiring one.
    """
    body = text.split("---", 2)
    if len(body) < 3:
        raise AssertionError("role file has no front matter")
    entries: list[str] = []
    inside = False
    for line in body[1].splitlines():
        if not line.startswith(" "):
            inside = line.strip() == f"{key}:"
            continue
        if inside and line.strip().startswith("- "):
            entries.append(line.strip()[2:].strip())
    return entries


class ConfigurationTests(unittest.TestCase):
    def test_checked_in_json_and_toml_parse(self):
        for path in tracked_files(".json"):
            json.loads(path.read_text())
        for path in tracked_files(".toml"):
            with path.open("rb") as source:
                tomllib.load(source)

    def test_browser_sandbox_is_not_disabled(self):
        document = json.loads((ROOT / "runtime" / "mcp.json").read_text())
        args = document["mcpServers"]["chrome-devtools"]["args"]
        self.assertFalse(any("no-sandbox" in arg for arg in args))
        profile = json.loads((ROOT / "container" / "chromium-seccomp.json").read_text())
        allowed = [
            call
            for call in profile["syscalls"]
            if call.get("action") == "SCMP_ACT_ALLOW"
            and {"clone", "chroot", "setns", "unshare"}.issubset(call.get("names", []))
            and not call.get("includes")
        ]
        self.assertTrue(allowed)

    def test_every_role_grants_only_an_enabled_mcp_server(self):
        """A grant naming a disabled server is not inert - it is a hole in the role's contract.

        ``repo-researcher`` shipped four ``mcp__*`` wildcards for three servers that were
        switched off or absent, so the role advertised reach it did not have and the panel
        could not tell the operator which tools were real.
        """
        document = json.loads((ROOT / "runtime" / "mcp.json").read_text())
        enabled = {
            name for name, server in document["mcpServers"].items() if server.get("enabled")
        }
        self.assertTrue(enabled)
        for path in sorted((ROOT / "runtime" / "agents").glob("*.md")):
            for grant in _front_matter_list(path.read_text(), "tools"):
                if not grant.startswith("mcp__"):
                    continue
                server = grant.split("__")[1]
                self.assertIn(
                    server, enabled, f"{path.name} grants the disabled server {server!r}"
                )

    def test_context7_is_mountable_without_a_credential(self):
        """A server documented as keyless must not name a bearer variable.

        Kimi's remote MCP client throws CONFIG_INVALID when ``bearerTokenEnvVar`` names a variable
        that is unset or empty, and ``.env.example`` ships ``CONTEXT7_API_KEY=`` blank. Naming the
        variable therefore removed every Context7 tool from the session while the anonymous probe,
        which does not apply Kimi's gate, still reported a pass.
        """
        document = json.loads((ROOT / "runtime" / "mcp.json").read_text())
        server = document["mcpServers"]["context7"]
        self.assertTrue(server["enabled"], "Context7 needs no credential, so nothing gates it off")
        self.assertNotIn("bearerTokenEnvVar", server)

    def test_every_role_file_carries_the_contract(self):
        """A file-discovered profile inherits nothing.

        Kimi's built-in role prefix is interpolated into its own literals at module load and
        never applied to a profile loaded from a file, so a role that does not ask for
        ``${agents_md}`` runs without the operating contract - and asking for ``${base_prompt}``
        instead would hand it the main agent's voice.
        """
        for path in sorted((ROOT / "runtime" / "agents").glob("*.md")):
            text = path.read_text()
            with self.subTest(role=path.name):
                self.assertIn("${agents_md}", text)
                self.assertNotIn("${base_prompt}", text)
                self.assertIn("handoff", text.lower(), "a role must state its own handoff")

    def test_all_base_images_are_digest_pinned(self):
        for relative in (
            "container/Dockerfile",
            "proxy/Dockerfile",
            "search-adapter/Dockerfile",
        ):
            for line in (ROOT / relative).read_text().splitlines():
                if line.startswith("FROM ") and "${" not in line:
                    image = line.split()[1]
                    self.assertRegex(image, r"@sha256:[0-9a-f]{64}$")

    def test_read_env_uses_last_resolved_value(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as output:
            output.write("VALUE=first\nVALUE=second\n")
            path = Path(output.name)
        try:
            result = subprocess.run(
                ["python3", str(ROOT / "scripts" / "read_env.py"), str(path), "VALUE"],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.stdout.strip(), "second")
        finally:
            path.unlink()

    def test_dependency_lock_has_only_digests_and_commits(self):
        lock = json.loads((ROOT / "dependencies.lock.json").read_text())
        self.assertTrue(lock["images"])
        self.assertTrue(
            all(re.fullmatch(r"sha256:[0-9a-f]{64}", value) for value in lock["images"].values())
        )
        self.assertTrue(
            all(re.fullmatch(r"[0-9a-f]{40}", value) for value in lock["sources"].values())
        )
        # A host binary is the one dependency class no container build fetches, so it is pinned
        # by digest here or it is not pinned anywhere. Same rule, checked in the same words.
        for name, entry in lock.get("downloads", {}).items():
            with self.subTest(download=name):
                self.assertRegex(entry["digest"], r"^sha256:[0-9a-f]{64}$")
                self.assertIn(entry["version"], entry["url"])
                self.assertTrue(
                    entry["url"].startswith(("https://github.com/", "https://huggingface.co/")),
                    f"{name} is not fetched from an official upstream host",
                )

    def test_final_capacity_is_resolved_after_selection_before_rendering(self):
        # Local sizing needs the selected workload and verified weights. The
        # finalized envelope must precede the panel and protected configuration.
        launcher = (ROOT / "start.sh").read_text()
        needles = {
            "select": "tools/models.py select",
            "resolve": "tools/models.py resolve",
            "modules": "tools/modules.py select",
            "version": "select_versions.py",
            "install": "tools/models.py install",
            "panel": "panel=(python3 tools/prompt_panel.py",
        }
        for name, needle in needles.items():
            self.assertIn(needle, launcher, f"start.sh no longer invokes {name}")
        positions = {name: launcher.index(needle) for name, needle in needles.items()}
        self.assertLess(positions["select"], positions["resolve"])
        self.assertLess(positions["select"], positions["version"])
        self.assertLess(positions["modules"], positions["install"])
        self.assertLess(positions["version"], positions["install"])
        self.assertLess(positions["install"], positions["resolve"])
        self.assertLess(positions["resolve"], positions["panel"])

    def test_a_command_that_can_render_is_never_routed_through_the_notes_spool(self):
        # Half of the print-over-the-modal failure is that the launcher painted over its own
        # modal; the other half is the trap the fix could walk into. A step's interface *is* its
        # stdout, so spooling one would hide the one question the operator is supposed to be able
        # to see -- a silent failure
        # where the launch waits for an input nobody was asked for. The split is therefore worth
        # pinning per command rather than by comment, and both lists are checked so that a new
        # step added to the pass cannot land on the wrong side of it.
        launcher = (ROOT / "start.sh").read_text()
        body = launcher[launcher.index("harness_flow_pass() {") :]
        body = body[: body.index("\n}\n")]
        # Commands that draw a screen: they must run live, with their stdout on the terminal.
        rendering = (
            "tools/models.py select",
            "tools/modules.py select",
            "harness_modules select_version",
            "tools/modules.py environment",
            '"${selector[@]}"',
            '"${panel[@]}"',
            "tools/render_runtime.py",
        )
        # Commands that only print: their output waits in the notes and is read out after.
        quiet = (
            "tools/models.py resolve",
            "harness_modules configure",
            "tools/safe_workspace_init.py",
            "tools/resource_check.py",
            "tools/modules.py assemble",
        )
        for needle in rendering:
            line = next(line for line in body.splitlines() if needle in line)
            self.assertTrue(
                line.strip().startswith("harness_flow_step "),
                f"{needle} can put up a screen and must not be spooled",
            )
        for needle in quiet:
            line = next(line for line in body.splitlines() if needle in line)
            self.assertTrue(
                line.strip().startswith("harness_flow_work "),
                f"{needle} prints without asking and should wait for the window",
            )
        # And the work function is the one that redirects, so a pass line cannot be reworded into
        # a live print by accident.
        work = launcher[launcher.index("harness_flow_work() {") :]
        work = work[: work.index("\n}\n")]
        self.assertIn('>>"${flow_notes}" 2>&1', work)
        self.assertIn('if [[ "${screen_held:-false}" == true ]]; then', work)

    def test_the_notes_are_read_out_before_the_launch_says_anything_else(self):
        # Leaving the alternate screen discards what was painted on it, so a diagnostic written
        # while the modal was still up would be gone before anyone could read it -- the failure
        # path is exactly where the operator most needs the sentence that waited.
        launcher = (ROOT / "start.sh").read_text()
        report = launcher[launcher.index("harness_flow_report() {") :]
        report = report[: report.index("\n}\n")]
        self.assertLess(report.index("harness_flow_unhold"), report.index("printf"))
        unhold = launcher[launcher.index("harness_flow_unhold() {") :]
        unhold = unhold[: unhold.index("\n}\n")]
        self.assertLess(unhold.index("leave"), unhold.index("harness_flow_notes"))
        self.assertIn('unset HARNESS_TUI_SCREEN', unhold)
        # The trap is the other way out of a launch, and it owes the same two things.
        cleanup = launcher[launcher.index("cleanup() {") : launcher.index("trap cleanup EXIT")]
        self.assertIn('python3 tools/tui/screen.py', cleanup)
        self.assertIn('cat "${flow_notes', cleanup)
        self.assertLess(cleanup.index("screen.py"), cleanup.index("MODULE_PIDS"))
        # A killed launch's notes are not this launch's news.
        self.assertIn(': >"${flow_notes}"', launcher)

    def test_the_measurement_job_waits_for_this_launch_and_leaves_nothing_behind(self):
        # A profile.bind record only exists after the operator's first request, so the job is
        # deferred; and the tree it streams holds conversation text, so the order of its operations
        # is a security property rather than a style one.
        #
        # What it must never do again is export the agent's whole Kimi home. That directory is a
        # named volume nothing prunes, so every session the machine has ever run rides along: the
        # copy was measured at 2.56 GB over 53,044 files on a volume a few weeks old, and it fired
        # three seconds into the launch because every one of those old sessions already carries a
        # profile.bind record for the poll to find. The properties below are the fix stated as a
        # test - the wait is bounded by a marker this launch creates, and the only bytes that
        # cross the boundary are the wire logs that answered it.
        launcher = (ROOT / "start.sh").read_text()
        job = launcher[launcher.index("measure_prompts_after_first_request()"):]
        job = job[: job.index("\n}\n") + 3]
        self.assertLess(job.index("profile.bind"), job.index("harness_copy_logs"),
                        "poll before copying")
        self.assertLess(job.index("harness_copy_logs"), job.index("prompt_measure.py"))
        self.assertLess(job.index("prompt_measure.py"), job.rindex("rm -rf"), "copy is deleted")
        for absent in ("compose cp", "cp kimi-agent:"):
            with self.subTest(export=absent):
                self.assertNotIn(absent, job, "the home directory must stay in the container")
        self.assertIn('--newer-than "${MEASURE_BASELINE}"', job,
                      "the wait is this launch's, not any session's")
        self.assertIn("[ -f ${MEASURE_BASELINE} ] || touch ${MEASURE_BASELINE}", job)
        self.assertIn("/opt/kimi-runtime/tools/session_logs.py", job,
                      "one selector for both readers of this tree")
        self.assertIn('--require \'"profile.bind"\'', job)
        self.assertIn('harness_copy_logs "${KIMI_AGENT_HOME}" "${staging}" "${paths[@]}"', job,
                      "only the logs that answered")
        # And nothing in it may reach the launcher's own traps, which is what made a refused poll
        # fatal: `harness_traps` sets `set -E`, so the job inherits the ERR trap that reports a
        # failure and the EXIT trap that stops the stack, and it polls a container that is not up
        # yet by design. Disarming them is only safe inside a subshell, so the `&` at the one call
        # site is part of the same property and is asserted with it.
        self.assertIn("set +e\n  trap - ERR EXIT INT TERM", job)
        self.assertIn("\nmeasure_prompts_after_first_request &\n", launcher)
        # A failing command has to be an operand of a test, never the last thing a subshell of this
        # job runs: neither a command substitution nor a pipeline component counts as tested on
        # every bash this launcher has to survive.
        self.assertIn('2>>"${log}" || true)', job, "inside the substitution, not outside it")
        # One transport, defined once. Both entry points that read session logs used to open their
        # own path out of the container, which is how one of them ended up exporting the entire
        # volume while the other did not; a second `tar` in either script means the sharing broke.
        for script in ("start.sh", "prompts.sh"):
            with self.subTest(script=script):
                self.assertNotIn("tar -cf", (ROOT / script).read_text())
        shared = (ROOT / "tools/runtime.sh").read_text()
        self.assertEqual(shared.count("tar -cf -"), 1, "harness_copy_logs owns the archive stream")
        self.assertIn("KIMI_AGENT_HOME=/home/agent/.kimi-code", shared,
                      "one name for the home both entry points read")
        self.assertIn("--plan \"${HARNESS_RUNTIME_DIR}/model-policy.json\"", job)
        self.assertIn("prompt-measurements.jsonl", job)
        # A finished measurement job is not a crashed module: the watchdog at the end of start.sh
        # treats any MODULE_PIDS exit as a reason to tear the stack down.
        self.assertNotIn("MODULE_PIDS", job)
        killed = launcher[launcher.index("cleanup() {"): launcher.index("trap cleanup EXIT")]
        self.assertIn('"${PROMPT_MEASURE_PID}"', killed)
        self.assertEqual(killed.count("PROMPT_MEASURE_PID"), 2, "kill and wait")
        # The bundle scan is a job of the launcher now, not an orphan inside another job, so
        # `cleanup` has to be able to reach it -- and reaching it is not the same as treating a
        # finished scan as a failed module launch.
        self.assertIn('"${PROMPT_BUNDLE_PID}"', killed)
        self.assertEqual(killed.count("PROMPT_BUNDLE_PID"), 2, "kill and wait")
        # The history persists; the scratch tree and its log do not. The static name ledger now
        # lives in tools/runtime.sh so that both ends of a launch sweep the same list, which means
        # this property spans two files and has to be read from both.
        sweep = (ROOT / "tools/runtime.sh").read_text()
        ledger = sweep[sweep.index("HARNESS_SECRET_RESIDUE=(") :]
        ledger = ledger[: ledger.index("harness_sweep_secrets()")]
        deleted = launcher[launcher.index("  for file in"): launcher.index("harness_unlock")]
        self.assertIn("prompt-measure.log", ledger)
        self.assertIn("prompt-sessions", deleted)
        for survivor in ("prompt-measurements.jsonl", "prompt-context.json", "service-check.json",
                         "modules.json"):
            with self.subTest(preserved=survivor):
                self.assertNotIn(survivor, ledger)
                self.assertNotIn(survivor, deleted)

    def test_picker_ordering_is_alphabetical_by_the_label_the_operator_reads(self):
        # Directory ids deliberately sort the opposite way to the labels: an implementation
        # that ordered by id would return alpha, bravo, delta, mike, zeta and fail here. The
        # bravo/delta pair shares a casefolded label, so it also pins the id tie-break and
        # proves the comparison is case-insensitive.
        if str(ROOT / "tools") not in sys.path:
            sys.path.insert(0, str(ROOT / "tools"))
        import models as model_setup

        def entry(model_id: str, label: str, lane: str = "primary") -> dict:
            return {"id": model_id, "label": label, "lanes": [lane]}

        chosen = model_setup.selectable(
            [
                entry("zeta", "Alpha"),
                entry("mike", "beta"),
                entry("delta", "charlie"),
                entry("bravo", "Charlie"),
                entry("alpha", "Zulu"),
                entry("offlane", "Not offered", "subagent"),
            ],
            "primary",
        )
        self.assertEqual(
            [model["id"] for model in chosen],
            ["zeta", "mike", "bravo", "delta", "alpha"],
            "labels must sort case-insensitively, ties broken by id, other lanes filtered out",
        )


COMPOSE_SOURCE = (ROOT / "compose.yaml").read_text()
BOOTSTRAP_SOURCE = (ROOT / "compose.bootstrap.yaml").read_text()
ENV_EXAMPLE = (ROOT / ".env.example").read_text()
LANES = ("primary", "long", "subagent")


def compose_value(key: str) -> int:
    """The numeric fallback a compose environment entry is defaulted to."""
    match = re.search(rf'^\s*{key}: "\$\{{[A-Z_]+:?[-]?(-?\d+)\}}"', COMPOSE_SOURCE, re.MULTILINE)
    if match is None:
        raise AssertionError(f"{key} is not defaulted to a number in compose.yaml")
    return int(match.group(1))


#: A compose fallback and the code's own fallback for the same variable are one decision written
#: twice, in two syntaxes. They agree today; nothing kept them agreeing.
_COMPOSE_FALLBACK = re.compile(
    r'^\s*([A-Z][A-Z0-9_]{3,}): "\$\{[A-Z][A-Z0-9_]+:-(-?\d+)\}"', re.MULTILINE
)
_CODE_FALLBACK = (
    re.compile(r"""environ\.get\(\s*["']([A-Z][A-Z0-9_]{3,})["']\s*,\s*(\d+)\s*\)"""),
    # The dominant spelling in the shipped services: the value is read as text and widened by the
    # caller, so the fallback is a quoted number rather than a bare one.
    re.compile(r"""environ\.get\(\s*["']([A-Z][A-Z0-9_]{3,})["']\s*,\s*["']([\d\s*]+)["']\s*\)"""),
    re.compile(
        r"""environ\.get\(\s*["']([A-Z][A-Z0-9_]{3,})["']\s*,\s*str\(\s*(\d[\d\s*/+-]*)\s*\)\s*\)"""
    ),
    re.compile(r"""environ\.get\(\s*["']([A-Z][A-Z0-9_]{3,})["']\s*,\s*(\d[\d\s*/+-]*)\s*\)"""),
    re.compile(
        r"""environ\.get\(\s*["']([A-Z][A-Z0-9_]{3,})["']\s*,\s*str\(\s*([\d\s*/+-]+)\s*\)\s*\)"""
    ),
)


def _arithmetic(expression: str) -> int:
    """Evaluate a plain integer expression, or refuse.

    Deliberately an AST walk rather than ``eval``: this must get ``**``, ``//`` and precedence
    right, and a helper that evaluated them wrongly would report agreement where there was none -
    the only way this check could fail to fail.
    """
    import ast as _ast

    binary = {
        _ast.Add: lambda a, b: a + b,
        _ast.Sub: lambda a, b: a - b,
        _ast.Mult: lambda a, b: a * b,
        _ast.FloorDiv: lambda a, b: a // b,
        _ast.Pow: lambda a, b: a**b,
    }

    def walk(node):
        if isinstance(node, _ast.Expression):
            return walk(node.body)
        if isinstance(node, _ast.Constant) and isinstance(node.value, int):
            return node.value
        if isinstance(node, _ast.BinOp) and type(node.op) in binary:
            return binary[type(node.op)](walk(node.left), walk(node.right))
        if isinstance(node, _ast.UnaryOp) and isinstance(node.op, _ast.USub):
            return -walk(node.operand)
        raise AssertionError(f"unsupported fallback expression: {expression!r}")

    return walk(_ast.parse(expression, mode="eval"))


class ImageDigestPinTests(unittest.TestCase):
    """``dependencies.lock.json`` states the digest every image is actually pulled at.

    The lock's ``images`` block is the record the security-exception process reasons over, so an
    entry left behind when a Dockerfile moves to a newer index describes a base that never ships -
    which is what happened to ``python:3.14-alpine``, bumped in ``65b138c`` in both Dockerfiles and
    in ``files`` and not in ``images``. Checked through ``scripts/check_locks.py`` itself rather
    than by repeating its patterns here, so this test cannot go green while the gate it covers is
    the thing that is broken.
    """

    @classmethod
    def setUpClass(cls):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "harness_check_locks", ROOT / "scripts" / "check_locks.py"
        )
        cls.gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.gate)
        cls.lock = json.loads((ROOT / "dependencies.lock.json").read_text())

    def test_the_lock_matches_every_digest_pin_in_the_tree(self):
        self.assertTrue(self.gate.image_pins(), "no image is pinned by digest anywhere")
        self.gate.check_image_pins(self.lock)

    def test_a_stale_digest_is_refused(self):
        """The gate has to be able to fail, or it reports a clean sheet it never checked."""
        drifted = json.loads(json.dumps(self.lock))
        image = sorted(self.gate.image_pins())[0]
        drifted["images"][image] = "sha256:" + "ab" * 32
        with self.assertRaises(SystemExit):
            self.gate.check_image_pins(drifted)

    def test_an_image_nothing_pulls_is_refused(self):
        orphaned = json.loads(json.dumps(self.lock))
        orphaned["images"]["example.invalid/nothing:pinned"] = "sha256:" + "cd" * 32
        with self.assertRaises(SystemExit):
            self.gate.check_image_pins(orphaned)

    def test_one_image_pinned_at_two_digests_is_refused(self):
        """Two pins of one name are two bases claiming one record, whichever one the lock holds."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for directory in ("a", "b"):
                (root / directory).mkdir()
                digest = "ab" * 32 if directory == "a" else "cd" * 32
                (root / directory / "Dockerfile").write_text(f"FROM widget:1@sha256:{digest}\n")
            self.gate.ROOT = root
            try:
                with self.assertRaises(SystemExit):
                    self.gate.image_pins()
            finally:
                self.gate.ROOT = ROOT


class DocLinkTests(unittest.TestCase):
    """A relative link in a document is a promise about a file, and files and headings move.

    Two links in `docs/verification.md` were written root-relative
    (`[interface drift absorption](docs/mcp-compatibility.md)`) from inside `docs/`, so every
    reader following them resolved `docs/docs/mcp-compatibility.md`; every other link in this
    repository is same-directory. Anchored links are resolved against the target's headings,
    because renaming a heading silently unlinks a cross-reference without touching either side of
    it, which no other guard here would notice.
    """

    LINK = re.compile(r"\]\(([^)\s]+)\)")

    def slug(self, heading: str) -> str:
        return re.sub(r"[^a-z0-9 -]", "", heading.lower()).replace(" ", "-")

    def headings(self, path: Path) -> set:
        return {self.slug(line.lstrip("#").strip())
                for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
                if re.match(r"^#{1,6}\s", line)}

    def label(self, path: Path) -> str:
        try:
            return str(path.relative_to(ROOT))
        except ValueError:
            return str(path)

    def broken(self, docs) -> list:
        problems = []
        for doc in docs:
            for number, line in enumerate(
                    doc.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                for match in self.LINK.finditer(line):
                    target = match.group(1)
                    if target.startswith(("http://", "https://", "mailto:")):
                        continue
                    path, _, anchor = target.partition("#")
                    resolved = (doc.parent / path).resolve() if path else doc.resolve()
                    if not resolved.exists():
                        problems.append(f"{self.label(doc)}:{number}: {target} (no such file)")
                    elif anchor and resolved.suffix == ".md" \
                            and anchor not in self.headings(resolved):
                        problems.append(f"{self.label(doc)}:{number}: {target} (no such heading)")
        return problems

    def test_every_relative_link_in_a_document_resolves(self):
        docs = tracked_files(".md")
        self.assertTrue(docs, "no markdown is tracked; the document set changed shape")
        self.assertEqual(self.broken(docs), [], "\n".join(self.broken(docs)))

    def test_the_scan_actually_finds_a_broken_link(self):
        """Without this, a scan narrowed by one bad `startswith` would certify everything."""
        with tempfile.TemporaryDirectory() as tmp:
            doc = Path(tmp) / "a.md"
            doc.write_text("[gone](missing.md)\n[section](#nope)\n[ok](b.md)\n", encoding="utf-8")
            (Path(tmp) / "b.md").write_text("## Keep me\n", encoding="utf-8")
            found = self.broken([doc])
        self.assertEqual(len(found), 2, found)
        self.assertTrue(any("missing.md" in f for f in found), found)
        self.assertTrue(any("#nope" in f for f in found), found)

    def test_an_unchanged_heading_still_resolves(self):
        """The companion half of the previous case: the scan must not fire on good links."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "b.md").write_text("## Keep me\n", encoding="utf-8")
            doc = Path(tmp) / "a.md"
            doc.write_text("[fine](b.md#keep-me)\n", encoding="utf-8")
            self.assertEqual(self.broken([doc]), [])


class ProxyEnvironmentIsReachableTests(unittest.TestCase):
    """A setting the proxy reads is only a setting if something can hand it to the container.

    Three local-engine knobs -- the progress lease, the dispatch ceiling, and the hang-observation
    count -- were read by `model_proxy.py`, documented as armed from native measurement, and named
    by no compose file, no launcher script and no generated environment. The container therefore
    could not receive them, which made "arm it from evidence" an instruction with no path. Every
    other `MODEL_PROXY_*` the proxy reads is transported, so the family is worth the check.
    """

    READ = re.compile(r'"(MODEL_PROXY_[A-Z0-9_]+)"')

    def read_by_proxy(self) -> set:
        text = (ROOT / "proxy" / "model_proxy.py").read_text(encoding="utf-8", errors="replace")
        return set(self.READ.findall(text))

    def setters(self) -> str:
        """Everything outside the proxy that could name the variable: compose, launcher, scripts."""
        paths = [p for p in tracked_files(".py", ".sh", ".yaml", ".yml", ".toml", ".json")
                 if p.name != "model_proxy.py" and "proxy" not in p.parts]
        return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in paths)

    def test_every_proxy_setting_is_reachable_from_outside(self):
        names = self.read_by_proxy()
        # Guards the guard: a pattern that stopped matching would make the comparison below pass
        # over an empty set.
        self.assertGreaterEqual(len(names), 20, f"only {len(names)} reads matched")
        available = self.setters()
        missing = sorted(name for name in names if name not in available)
        self.assertEqual(missing, [],
                         "read by the proxy, set by nothing: " + ", ".join(missing))


class ComposeFallbackMatchesCodeFallbackTests(unittest.TestCase):
    """The number in ``compose.yaml`` is what a container gets, and the number in Python is what
    every other run gets. Diverging them means the suite and a manual start exercise a bound
    production never applies - three sibling invariants of exactly this shape
    (``LOCAL_METADATA_BYTES``, the engine status field lists, the TUI column gaps) each drifted once
    before being given a single owner.
    """

    def _compose_fallbacks(self) -> dict[str, int]:
        found: dict[str, int] = {}
        for source in (COMPOSE_SOURCE, BOOTSTRAP_SOURCE):
            for name, value in _COMPOSE_FALLBACK.findall(source):
                found[name] = int(value)
        return found

    def _code_fallbacks(self) -> dict[str, int]:
        """Every numeric ``os.environ.get(NAME, <default>)`` in the shipped services.

        Scoped to readers rather than to the proxy alone, because the same shape is used by the
        search adapter and by the ComfyUI bridge, and a compose default disagrees just as badly
        whichever of them it is meant to match.
        """
        found: dict[str, int] = {}
        skip = {"tests", "node_modules", "__pycache__", ".local", ".ruff_cache", ".serena"}
        for path in sorted(ROOT.rglob("*.py")):
            if skip & set(path.parts):
                continue
            for pattern in _CODE_FALLBACK:
                for name, expression in pattern.findall(
                    path.read_text(encoding="utf-8", errors="replace")
                ):
                    found[name] = _arithmetic(expression)
        return found

    def test_the_fallbacks_are_parsed_from_both_languages_at_all(self):
        # Guards the guard: if either pattern stops matching, the comparison below would run over
        # an empty intersection and pass, which is the one outcome this file must not produce.
        # Floors are set below the real inventory (20 compose, 32 code, 16 shared today) so they
        # fire on a pattern that has stopped matching rather than on an ordinary edit.
        self.assertGreaterEqual(len(self._compose_fallbacks()), 15)
        self.assertGreaterEqual(len(self._code_fallbacks()), 25)

    def test_every_shared_fallback_is_one_number(self):
        compose = self._compose_fallbacks()
        code = self._code_fallbacks()
        shared = sorted(set(compose) & set(code))
        self.assertGreaterEqual(len(shared), 12, f"only {len(shared)} fallbacks compared")
        for name in shared:
            self.assertEqual(
                compose[name],
                code[name],
                f"{name}: compose falls back to {compose[name]} but the code falls back to "
                f"{code[name]}, and only one of them is what a launched container uses",
            )


class NoHardcodedModelFactsTests(unittest.TestCase):
    """The point of ./models and ./providers: nothing else may restate them."""

    def test_env_example_names_no_model_or_policy_number(self):
        forbidden = re.compile(
            r"^(LITELLM_|NRP_(MODEL|FAIR|PARALLEL|OUTPUT|PRIMARY|LONG|SUBAGENT|UPSTREAM)"
            r"|KIMI_SUBAGENT_CONCURRENCY=)",
            re.MULTILINE,
        )
        # MODEL_PROXY_* tunables and endpoint overrides are allowed; a retired model or policy
        # variable is not.
        offenders = [
            line.split("=", 1)[0] for line in ENV_EXAMPLE.splitlines() if forbidden.match(line)
        ]
        self.assertEqual(offenders, [])
        # Blank means "derive it from the selected definitions".
        self.assertRegex(ENV_EXAMPLE, r"(?m)^KIMI_BACKGROUND_TASK_SLOTS=$")

    def test_env_example_explains_key_scopes_without_naming_a_key_variable(self):
        # Which variables hold model keys depends on which models and providers are installed
        # and on how the operator scopes their keys, so the template must name none: it sends
        # the reader to the definitions instead. An operator who copies this file and greps for
        # a name must still find out how to get one.
        section = ENV_EXAMPLE.split("# Model provider credentials", 1)[1].split(
            "# Kimi background capacity", 1
        )[0]
        assignments = [
            line.split("=", 1)[0].strip()
            for line in section.splitlines()
            if "=" in line and not line.lstrip().startswith("#")
        ]
        self.assertEqual(
            assignments,
            # Endpoint overrides only. A second provider adds its own; a key or a token name
            # belongs to no section of this file, because which ones exist is a fact about the
            # definitions the operator installed.
            ["NRP_BASE_URL", "LOCAL_MPS_BASE_URL"],
            "the credentials section may declare an endpoint override but never a key variable",
        )
        self.assertNotIn("_API_KEY", section)
        for needle in (
            "key_env",
            "[[credential]]",
            "models/<provider>/<id>/model.toml",
            "providers/<id>",
        ):
            self.assertIn(needle, section, "the two key scopes are no longer described")
        self.assertIn("grep", section, "the template no longer says how to find the names")

    def test_env_example_has_no_context_opt_out_variable(self):
        """The launch panel is the only control, so `.env` must not offer a second one."""
        self.assertNotIn("KIMI_SYSTEM_PROMPT_OMIT_ENVELOPE", ENV_EXAMPLE)
        self.assertNotRegex(ENV_EXAMPLE, r"(?m)^KIMI_(OMIT|[A-Z_]*OMIT[A-Z_]*)=")
        section = ENV_EXAMPLE.split("# Kimi session context", 1)[1].split(
            "# Optional GitHub MCP", 1
        )[0]
        for needle in ("panel", "./prompts.sh", "SYSTEM.md", "CONTEXT.md", "remembered"):
            self.assertIn(needle, section, "the template no longer says where context is chosen")

    def test_no_tracked_file_mentions_litellm_except_the_nrp_endpoint(self):
        # LiteLLM is one gateway an operator might happen to have behind the endpoint, and the
        # harness must not assume it. Four mentions are deliberately recorded here rather than
        # left to drift, each for a stated reason.
        allowed = {
            "providers/nrp/provider.toml": "the real endpoint and key-issuing URLs",
            "docs/models-providers.md": "the definition example, quoted from the file above",
            "README.md": "the migration table, which names the variable being retired",
            "tools/runtime.sh": "the retired-variable list, which warns an operator off it",
        }
        for path in tracked_files():
            try:
                text = path.read_text()
            except (UnicodeDecodeError, OSError):
                continue
            where = path.relative_to(ROOT).as_posix()
            if where == "tests/test_configuration.py":
                continue  # the allow list above
            if "litellm" not in text.lower():
                continue
            self.assertIn(where, allowed, f"{where} assumes which gateway is behind the endpoint")
            if where != "providers/nrp/provider.toml":
                continue
            for line in text.splitlines():
                if "litellm" in line.lower():
                    self.assertTrue(
                        line.startswith(("base_url =", "key_url =", "# ")),
                        f"{where}: only the endpoint URL, key URL, and comments may name it: "
                        f"{line}",
                    )

    def test_runtime_agents_md_carries_no_model_number(self):
        text = (ROOT / "runtime" / "AGENTS.md").read_text()
        for token in ("262,144", "1,000,000", "320,000", "350,000", "64,000", "200,000"):
            self.assertNotIn(token, text)
        # The contract must name the two generated blocks after the headings it actually
        # composes them under, and never point into the workspace's AGENTS.md, which the
        # harness does not write. The lane table lives in the main prompt only; the limits
        # section is the one every lane receives.
        self.assertIn("Model runtime envelope", text)
        self.assertIn("Model usage limits", text)
        self.assertNotIn("workspace `AGENTS.md`", text)

    def test_bootstrap_declares_every_name_the_definitions_read(self):
        """Every name in the tree, not only the ones this host happened to select.

        Reading the resolved plan would make this host-dependent: ``LOCAL_MPS_API_KEY`` is in a
        plan on a Mac and absent everywhere else, so a missing declaration would pass here and
        fail the one launch that needed it - which is exactly the failure mode the declaration
        file exists to prevent. The model-scoped ``key_env`` names are collected the same way,
        because Compose drops a variable it never declared and the model then silently falls back
        to the provider key.
        """
        names = set(model_setup.HARNESS_BOOTSTRAP_NAMES)
        for path in sorted((ROOT / "providers").iterdir()):
            manifest = path / "provider.toml"
            if not manifest.is_file():
                continue
            text = manifest.read_text(encoding="utf-8")
            names.update(re.findall(r'^env = "(.+)"$', text, re.MULTILINE))
            names.update(re.findall(r'^base_url_env = "(.+)"$', text, re.MULTILINE))
        for manifest in sorted((ROOT / "models").glob("*/*/model.toml")):
            text = manifest.read_text(encoding="utf-8")
            names.update(re.findall(r'^key_env = "(.+)"$', text, re.MULTILINE))
        self.assertTrue(names, "no definition reads a variable, which is not a pass")
        for name in sorted(names):
            self.assertIn(f"{name}:", BOOTSTRAP_SOURCE)

    def test_compose_declares_no_provider_credential(self):
        # Credential names come from the generated fragment, so compose.yaml cannot name one
        # and mount hygiene stays independent of which providers are installed.
        for path in sorted((ROOT / "providers").iterdir()):
            if not path.is_dir():
                continue
            for credential in re.findall(
                r'^env = "(.+)"$', (path / "provider.toml").read_text(), re.MULTILINE
            ):
                self.assertNotIn(
                    credential,
                    COMPOSE_SOURCE,
                    f"compose.yaml interpolates {credential} directly; the fragment should own it",
                )


class WeightTreeTests(unittest.TestCase):
    """Downloaded weights must be invisible to git and to any build context.

    The harness downloads hundreds of gigabytes into the definition that pins it, inside a
    checkout the operator commits from. One missing pattern would make ``git status`` unreadable
    and a ``git add -A`` catastrophic, so both halves are checked: the weights tree is ignored,
    and the lock that describes it is not.
    """

    MODEL = "models/local_mps/qwen3_8_27b"

    def check_ignore(self, path: str) -> bool:
        return (
            subprocess.run(
                ["git", "-C", str(ROOT), "check-ignore", "-q", path], check=False
            ).returncode
            == 0
        )

    def test_weights_are_ignored(self):
        for path in (
            f"{self.MODEL}/weights/Qwen3.8-27B-UD-Q4_K_XL.gguf",
            f"{self.MODEL}/weights/UD-Q4_K_XL/nested-shard-00002-of-00004.gguf",
            f"{self.MODEL}/weights/install.json",
        ):
            with self.subTest(path=path):
                self.assertTrue(self.check_ignore(path))

    def test_the_lock_that_pins_them_is_not_ignored(self):
        # A rule broad enough to swallow weights.lock.json would hide the one tracked artifact
        # that makes the download verifiable - and it would do so silently, on every machine.
        for path in (f"{self.MODEL}/model.toml", f"{self.MODEL}/weights.lock.json"):
            with self.subTest(path=path):
                self.assertFalse(self.check_ignore(path))

    def test_an_appearing_weight_tree_leaves_git_status_silent(self):
        weights = ROOT / self.MODEL / "weights"
        weights.mkdir(parents=True, exist_ok=True)
        # This checkout may contain the operator's installed model. Own only a
        # unique probe subtree; never recursively clean the real weights root.
        probe = Path(tempfile.mkdtemp(prefix="ignore-probe-", dir=weights))
        self.addCleanup(shutil.rmtree, probe, ignore_errors=True)
        (probe / "probe.gguf").write_bytes(b"\0" * 1024)
        status = subprocess.run(
            [
                "git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=all",
                "--", str(probe),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(status.stdout, "", "git flagged downloaded weights")

    def test_only_definitions_and_locks_are_tracked_under_models(self):
        tracked = [
            path
            for path in (item.relative_to(ROOT) for item in tracked_files())
            if path.parts[0] == "models"
        ]
        self.assertTrue(tracked, "nothing is tracked under models/, which is not a pass")
        for path in tracked:
            with self.subTest(path=str(path)):
                self.assertIn(path.suffix, {".toml", ".json"})
                self.assertIn(path.name, {"model.toml", "weights.lock.json"})

    def test_dockerignore_excludes_the_same_tree(self):
        dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
        self.assertIn("/models/*/*/weights/", dockerignore)
        self.assertIn("/models/*/*/weights/", (ROOT / ".gitignore").read_text(encoding="utf-8"))


class ResolvedEnvelopeTests(unittest.TestCase):
    """The shipped definitions must still resolve to the envelope we advertise."""

    @classmethod
    def setUpClass(cls):
        cls.plan = shipped_plan()
        cls.lanes = cls.plan["lanes"]
        cls.counters = cls.plan["counters"]

    def context_counter(self) -> dict:
        return next(c for c in self.counters.values() if c["family"] == "context")

    def shipped_slug(self, model_id: str) -> str:
        """The slug the checked-in definition declares, read independently of the plan.

        Deriving the expectation from the plan itself would make the alias assertion
        unfalsifiable: renaming a model moves both sides at once.
        """
        if str(ROOT / "tools") not in sys.path:
            sys.path.insert(0, str(ROOT / "tools"))
        import definitions

        _, models = definitions.load_definitions(ROOT)
        return next(model["slug"] for model in models if model["id"] == model_id)

    def test_three_lanes_exist_and_bind_to_their_own_route(self):
        self.assertEqual(set(self.lanes), set(LANES))
        for lane, entry in self.lanes.items():
            with self.subTest(lane=lane):
                self.assertEqual(entry["route"], f"/{lane}/v1")
                self.assertEqual(
                    entry["alias"], f"{self.shipped_slug(entry['model_id'])}-{lane}"
                )
                self.assertLessEqual(
                    entry["input_tokens"] + entry["output_clamp_tokens"],
                    entry["context_tokens"],
                )
                self.assertLessEqual(entry["input_tokens"] + self.plan["reserved_context_size"],
                                     entry["context_tokens"])

    def test_one_model_in_all_lanes_shares_one_context_counter(self):
        counter = self.context_counter()
        self.assertEqual(len(counter["lanes"]), len(LANES))
        self.assertTrue(self.plan["limits"]["shared_context_counters"])
        # One model serving three lanes must contend for one budget, not three.
        self.assertEqual(len([c for c in self.counters.values() if c["family"] == "context"]), 1)

    def test_aggregate_budget_is_the_threshold_times_the_margin(self):
        counter = self.context_counter()
        provider = self.plan["providers"][counter["provider"]]
        percent = min(
            rule["value"]
            for rule in provider["rules"]
            if rule["kind"] == "aggregate_context_fraction"
        )
        self.assertEqual(
            counter["ceiling"], counter["advertised_tokens"] * percent // 100
        )
        self.assertEqual(
            counter["budget"],
            min(counter["ceiling"], counter["ceiling"] * provider["context_margin_percent"] // 100),
        )
        self.assertLessEqual(counter["budget"], counter["ceiling"])

    def test_fanout_is_the_largest_the_budget_allows(self):
        subagent = self.lanes["subagent"]
        counter = self.context_counter()
        self.assertEqual(
            self.plan["limits"]["subagent_concurrency"],
            counter["budget"] // subagent["reservation"],
        )
        self.assertEqual(
            self.plan["limits"]["subagent_concurrency_basis"], "the tightest provider rule"
        )
        # Greedy: one more would genuinely not fit, rather than being a hand-picked cap.
        self.assertGreaterEqual(
            (self.plan["limits"]["subagent_concurrency"] + 1) * subagent["reservation"],
            counter["budget"],
        )
        declared = next(
            rule["value"]
            for rule in self.plan["providers"]["nrp"]["rules"]
            if rule["kind"] == "max_concurrent_requests"
        )
        # The context budget, not the provider's own request cap, must be what limits fan-out.
        # Named in the failure so a future cap change reports which rule became binding.
        self.assertLess(
            self.plan["limits"]["subagent_concurrency"],
            declared,
            f"the provider count rule ({declared}) is binding, not the context budget "
            f"({counter['budget']})",
        )

    def test_long_lane_is_exclusive_and_primary_is_not(self):
        self.assertTrue(self.lanes["long"]["exclusive"])
        for lane in ("primary", "subagent"):
            self.assertFalse(self.lanes[lane]["exclusive"])

    def test_the_primary_lane_overlaps_one_subagent_but_not_the_whole_swarm(self):
        budget = self.context_counter()["budget"]
        primary = self.lanes["primary"]["reservation"]
        subagent = self.lanes["subagent"]["reservation"]
        fan_out = self.plan["limits"]["subagent_concurrency"]
        # The margin exists to buy exactly this: one subagent concurrent with a primary request.
        self.assertLessEqual(primary + subagent, budget)
        # A full swarm beside a primary request is not, so the proxy queues it instead.
        self.assertGreater(fan_out * subagent + primary, budget)

    def test_only_the_subagent_lane_overrides_the_model_effort(self):
        # Effort is per lane so a child can be asked to think less than the agent that spawned
        # it: thinking blocks were 12-38% of what five audit children appended to their own
        # context on this lane. The two agent-facing lanes must keep the model's own default,
        # or the child's bargain quietly becomes the parent's.
        self.assertEqual(self.lanes["subagent"]["default_effort"], "low")
        for lane in ("primary", "long"):
            self.assertEqual(self.lanes[lane]["default_effort"], "xhigh")
        for entry in self.lanes.values():
            self.assertIn(entry["default_effort"], entry["support_efforts"])

    def test_rate_ledger_is_booked_in_the_provider_unit(self):
        rates = [c for c in self.counters.values() if c["family"] == "rate"]
        self.assertTrue(rates)
        for rate in rates:
            self.assertEqual(rate["unit"], "output_tokens")
            provider = self.plan["providers"][rate["provider"]]
            limit = next(
                rule["value"]
                for rule in provider["rules"]
                if rule["kind"] == rate["kind"] and rule["scope"] == rate["scope"]
            )
            self.assertEqual(
                rate["capacity"], limit * provider["output_rate_margin_percent"] // 100
            )

    def test_readme_quotes_the_plan_it_claims_to_quote(self):
        # README.md and docs/verification.md restate derived numbers in prose. This is the
        # only thing that notices when a margin edit in providers/nrp makes that prose stale.
        if str(ROOT / "tools") not in sys.path:
            sys.path.insert(0, str(ROOT / "tools"))
        readme = (ROOT / "README.md").read_text()
        verification = (ROOT / "docs" / "verification.md").read_text()
        counter = self.context_counter()
        rate = next(c for c in self.counters.values() if c["family"] == "rate")
        figures = {
            "advertised context": counter["advertised_tokens"],
            "aggregate ceiling": counter["ceiling"],
            "in-flight budget": counter["budget"],
            "rate ledger": rate["capacity"],
        }
        for lane in ("primary", "long", "subagent"):
            figures[f"{lane} reservation"] = self.lanes[lane]["reservation"]
        for name, value in figures.items():
            with self.subTest(figure=name):
                self.assertIn(f"{value:,}", readme, f"README does not state the {name}")
        fan_out = self.plan["limits"]["subagent_concurrency"]
        self.assertIn(f"which is {fan_out} at once", readme)
        # The condensed line the launcher prints is documented with the same budget, lane and
        # permit count.
        self.assertIn(f"context budget {counter['budget']}", verification)
        self.assertIn(f"{fan_out} subagent permits", verification)
        self.assertIn(f"{len(self.lanes)} lanes", verification)

    def test_background_capacity_does_not_steal_a_subagent_lane(self):
        if str(ROOT / "tools") not in sys.path:
            sys.path.insert(0, str(ROOT / "tools"))
        import models as model_setup

        derived = model_setup.model_environment(self.plan, {})
        self.assertEqual(
            derived["KIMI_SUBAGENT_CONCURRENCY"],
            str(self.plan["limits"]["subagent_concurrency"]),
        )
        self.assertGreaterEqual(
            int(derived["KIMI_BACKGROUND_TASK_SLOTS"]),
            self.plan["limits"]["subagent_concurrency"],
        )
        self.assertEqual(
            compose_value("KIMI_CODE_BACKGROUND_BASH_TASK_TIMEOUT_S"),
            0,
            "background Bash must default to no wall-clock timeout",
        )

    def test_subagent_wall_clock_is_unlimited_and_policy_pinned(self):
        # Unlimited has to live here: the equivalent environment variables outrank
        # this file and reject 0, so expressing it in compose.yaml would fail startup.
        with (ROOT / "runtime" / "config.toml").open("rb") as source:
            config = tomllib.load(source)
        self.assertEqual(config["subagent"]["timeout_ms"], 0)
        self.assertEqual(config["swarm"]["timeout_ms"], 0)
        policy_document = json.loads((ROOT / "runtime" / "config-policy.json").read_text())
        for table in ("subagent", "swarm", "secondary_model", "default_model",
                      "models", "hooks"):
            self.assertNotIn(table, policy_document["user_owned"])
        for key in ("KIMI_SUBAGENT_TIMEOUT_MS", "KIMI_CODE_SWARM_TIMEOUT_MS"):
            self.assertIsNone(re.search(rf'^\s*{key}\s*:', COMPOSE_SOURCE, re.MULTILINE))

    def test_no_client_request_carries_a_wall_clock(self):
        # The third clock of the same family: the proxy's own per-request deadline. Unlimited is
        # this knob's own spelling of 0, so unlike the subagent timeouts it can live in
        # compose.yaml, where an operator may still name a positive number to bound one debugging
        # session. The provider's published advice is to retry indefinitely, and the UI already
        # owns cancelling a request the operator no longer wants.
        self.assertEqual(compose_value("MODEL_PROXY_MAX_REQUEST_SECONDS"), 0)
        example = (ROOT / ".env.example").read_text()
        self.assertIn("MODEL_PROXY_MAX_REQUEST_SECONDS=0", example)

    def test_abort_listener_floor_is_staged_and_generous(self):
        # Kimi re-arms a 64-listener budget on its own turn signal every step, which a single
        # unlimited turn can now cross. The harness re-scales that budget from outside the bundle
        # rather than silencing the warning, so the assertion still fires - just at a number that
        # means runaway rather than ordinary. The preload travels in the assets volume, the same
        # route check_services.py takes, so no new host bind is involved.
        preload = ROOT / "tools" / "abort_listener_floor.cjs"
        # Staged from the repository's own tools/ directory, which is what makes it an image path.
        self.assertTrue(preload.is_file(), "the preload must sit beside the other staged tools")
        self.assertEqual(compose_value("KIMI_ABORT_LISTENER_FLOOR"), 2048)
        self.assertIn(
            "NODE_OPTIONS: \"--require /opt/kimi-runtime/tools/abort_listener_floor.cjs\"",
            COMPOSE_SOURCE,
        )
        self.assertIn("KIMI_ABORT_LISTENER_FLOOR=2048", ENV_EXAMPLE)
        text = preload.read_text()
        # 0 has to mean "hands off", or an operator could not turn this off without editing
        # compose.yaml, and the file is loaded by every Node process in the container.
        self.assertIn("KIMI_ABORT_LISTENER_FLOOR", text)
        self.assertIn("delete process.env.KIMI_ABORT_LISTENER_FLOOR", text)

    def test_guidance_publishes_the_envelope_and_tells_the_agent_to_fill_it(self):
        if str(ROOT / "tools") not in sys.path:
            sys.path.insert(0, str(ROOT / "tools"))
        import policy as policy_module

        limit = self.plan["limits"]["subagent_concurrency"]
        main = policy_module.render_guidance(self.plan, "main")
        lane = policy_module.render_guidance(self.plan, "lane")
        # This text is appended to a prompt that Kimi Code renders with a global template
        # substitution, so a dollar-brace here would expand into whatever the session defines.
        for text in (main, lane):
            self.assertNotIn("${", text)
        self.assertIn("Model runtime envelope", main)
        self.assertIn(f"up to {limit} subagents concurrently", main)
        self.assertIn("## Parallel work", main)
        for lane_entry in self.plan["lanes"].values():
            self.assertIn(lane_entry["alias"], main)
        # The lane core is what a subagent gets, and it is the part that is true of it: the
        # provider's published terms, and the budget every request spends whoever sends it.
        self.assertIn(self.plan["providers"]["nrp"]["policy_url"], lane)
        self.assertIn("## Model usage limits", lane)
        # What a subagent cannot act on must not be in its prompt. Roughly six hundred tokens of
        # parallelism advice reached every lane before the split, and none of it was usable.
        self.assertNotIn(f"up to {limit} subagents concurrently", lane)
        self.assertNotIn("## Parallel work", lane)
        for lane_entry in self.plan["lanes"].values():
            self.assertNotIn(lane_entry["alias"], lane)
        # Nothing names an opt-out variable any more: the startup panel is the only control.
        for text in (main, lane):
            self.assertNotIn("KIMI_SYSTEM_PROMPT_OMIT_ENVELOPE", text)


COUNT_PROVIDER = """
schema_version = 1
label = "Count Fixture"
policy_url = "https://fixture.invalid/policy"

[endpoint]
base_url = "https://fixture.invalid"
base_url_env = "FIXTURE_BASE_URL"
protocol = "openai"

[[credential]]
id = "default"
label = "Fixture API token"

[safety]
context_margin_percent = 95
output_rate_margin_percent = 90
{rules}
"""


def count_model(wire_name: str, slug: str) -> str:
    """One 1,000,000-token model with a 66,500-token subagent lane.

    The lane *window* is the shipped model's, and it has to stay that way: this fixture exists
    to prove the aggregate budget divides a subagent reservation exactly five times, and
    332,500 // 66,500 == 5 with no remainder, which is the saturated edge the shipped lane now
    sits on. A resolution that reimposes a provider-wide ceiling on a model that has its own
    shows up as a fan-out that stops being 5, which is easy to assert and hard to misread. If
    the shipped window moves, move this with it; if only the input/clamp split inside it moves,
    this fixture has nothing to follow.
    """
    return f"""
schema_version = 1
label = "{wire_name}"
provider = "counts"
model = "{wire_name}"
slug = "{slug}"
credential = "default"

[context]
advertised_tokens = 1000000

[lane.primary]
context_tokens = 262144
input_tokens = 196608
output_clamp_tokens = 65536

[lane.subagent]
context_tokens = 66500
input_tokens = 55808
output_clamp_tokens = 10692
"""


def rule_table(*rules: str) -> str:
    return "".join(f"\n[[rule]]\n{rule}\n" for rule in rules)


LISTED = 'kind = "max_concurrent_requests"\nscope = "model"\nmodels = ["Listed Model"]\nlimit = 16'
FALLBACK = 'kind = "max_concurrent_requests"\nscope = "provider"\nlimit = 2\ndefault = true'
AGGREGATE = 'kind = "aggregate_context_fraction"\nscope = "model"\npercent = 35'
ACCOUNT_WIDE = 'kind = "max_concurrent_requests"\nscope = "provider"\nlimit = 3'
#: An exclusivity threshold above its own aggregate ceiling. Between the two a request is
#: too big to share the pool and not big enough to be licensed to run alone, which is a pair
#: of provider rules with no admission answer at all.
EXCLUSIVE_ABOVE = (
    'kind = "exclusive_above_context_fraction"\nscope = "model"\npercent = 50'
)


class CountRulePrecedenceTests(unittest.TestCase):
    """How the resolver reconciles a provider's fallback ceiling against a model's own.

    NRP publishes concurrency per model -- 16 for one, 8 for another, 2 for a third -- so the
    tightest row is a safe floor for a model nobody transcribed yet and a false ceiling for every
    model that was. Taking the minimum of both, which is what every other counter pair in this
    resolver correctly does, would silently reduce a 5-deep swarm to 2 on the strength of a
    figure the provider never stated for that model.
    """

    def resolve(self, rules: str, primary: str = "counts/listed", subagent: str = "counts/listed"):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            provider = root / "providers" / "counts"
            provider.mkdir(parents=True)
            (provider / "provider.toml").write_text(COUNT_PROVIDER.format(rules=rules))
            for directory, wire_name, slug in (
                ("listed", "Listed Model", "listed"),
                ("unlisted", "Unlisted Model", "unlisted"),
            ):
                # Filed under the provider's own id: models nest by provider, and the directory
                # name that remains free is the model id these tests select by.
                model = root / "models" / "counts" / directory
                model.mkdir(parents=True)
                (model / "model.toml").write_text(count_model(wire_name, slug))
            if str(ROOT / "tools") not in sys.path:
                sys.path.insert(0, str(ROOT / "tools"))
            import definitions
            import policy

            providers, models = definitions.load_definitions(root)
            return policy.resolve(
                providers,
                {model["id"]: model for model in models},
                {"primary": primary, "subagent": subagent},
                reserved_context_size=8192,
                # The fixture models declare no long lane, and this class is about counters.
                agent_lane="primary",
            )

    def counters(self, plan: dict, family: str) -> list[dict]:
        return [c for c in plan["counters"].values() if c["family"] == family]

    def test_an_exclusivity_threshold_above_its_own_ceiling_is_refused(self):
        # The shipped provider puts both figures at the same 35%, so this pair never occurs
        # together in a real definition — which is the point: a provider that ever republishes
        # them apart must stop the launch here rather than strand every lane on that counter.
        with self.assertRaisesRegex(policy.ResolutionError, "neither share the pool nor run alone"):
            self.resolve(rule_table(AGGREGATE, EXCLUSIVE_ABOVE, LISTED))

    def test_a_reservation_no_ceiling_or_threshold_can_admit_is_refused(self):
        # 5% of the fixture's advertised window budgets less than the subagent lane reserves, and
        # with no exclusivity rule there is nothing left to license running it alone.
        tiny = 'kind = "aggregate_context_fraction"\nscope = "model"\npercent = 5'
        with self.assertRaisesRegex(policy.ResolutionError, "could ever be admitted"):
            self.resolve(rule_table(tiny, LISTED))

    def test_a_default_yields_to_the_model_it_would_have_capped(self):
        plan = self.resolve(rule_table(AGGREGATE, LISTED, FALLBACK))
        context = self.counters(plan, "context")[0]
        self.assertEqual(context["max"], 16)
        self.assertEqual(plan["limits"]["subagent_concurrency"], 5)
        self.assertFalse(plan["limits"]["subagent_concurrency_basis"].startswith("harness"))

    def test_a_default_applies_only_where_nothing_specific_does(self):
        # One selection, two models: the listed one keeps 16, the unlisted one falls back to 2,
        # so the fallback cannot leak across the table the provider actually published.
        plan = self.resolve(rule_table(AGGREGATE, LISTED, FALLBACK), subagent="counts/unlisted")
        by_subject = {c["subject"]: c for c in self.counters(plan, "context")}
        self.assertEqual(by_subject["Listed Model"]["max"], 16)
        self.assertEqual(by_subject["Unlisted Model"]["max"], 2)
        self.assertTrue(by_subject["Unlisted Model"]["count_basis"].startswith("harness"))
        # The subagent lane is the unlisted model, so the tightest rule now bounds the fan-out.
        self.assertEqual(plan["limits"]["lane_concurrency"]["subagent"], 2)
        self.assertLessEqual(plan["limits"]["subagent_concurrency"], 2)

    def test_a_default_never_borrows_a_separate_counter(self):
        # A count counter of its own would be held beside the model's, and the min that collapses
        # counters would reimpose exactly the cap displacing was meant to avoid.
        plan = self.resolve(rule_table(AGGREGATE, LISTED, FALLBACK))
        self.assertEqual(self.counters(plan, "count"), [])

    def test_a_genuine_account_wide_ceiling_still_stacks(self):
        # Not every loose-scope rule is a fallback. A provider that caps the whole account has
        # stated a second, simultaneously true limit about a different subject, and both hold.
        plan = self.resolve(rule_table(AGGREGATE, LISTED, ACCOUNT_WIDE))
        counts = self.counters(plan, "count")
        self.assertEqual([c["max"] for c in counts], [3])
        self.assertEqual(self.counters(plan, "context")[0]["max"], 16)
        self.assertEqual(plan["limits"]["lane_concurrency"]["primary"], 3)
        self.assertLessEqual(plan["limits"]["subagent_concurrency"], 3)

    def test_a_fallback_survives_a_provider_that_publishes_no_context_rule(self):
        # With no aggregate rule there is no context counter to fold a ceiling into, and the
        # fallback would vanish -- leaving an untranscribed model entirely unbounded.
        plan = self.resolve(rule_table(LISTED, FALLBACK), subagent="counts/unlisted")
        self.assertEqual(self.counters(plan, "context"), [])
        by_subject = {c["subject"]: c for c in self.counters(plan, "count")}
        self.assertEqual(by_subject["Unlisted Model"]["max"], 2)
        self.assertEqual(by_subject["Listed Model"]["max"], 16)

    def test_the_shipped_provider_resolves_exactly_as_before_the_fallback(self):
        # The NRP fallback must cost this selection nothing: 16 still governs, no count counter
        # appears, and the fan-out stays at the largest the published budget allows.
        plan = shipped_plan()
        self.assertEqual(self.counters(plan, "count"), [])
        context = self.counters(plan, "context")[0]
        self.assertEqual(context["max"], 16)
        self.assertEqual(context["count_basis"], "the provider's own rule for this model")
        self.assertEqual(plan["limits"]["subagent_concurrency"], 5)


class LineCitationTests(unittest.TestCase):
    """A citation by line number is a citation to a moment in time.

    Every such reference in this repository had already drifted from what its own prose
    claimed: nine in the prompt docs pointed at unrelated lines, several moved by edits to
    the very files they named, and two code comments described a writer and a reader tens of
    lines away from the numbers they carried. Symbol references were the only form that
    survived every one of those moves, so the rule is enforced rather than preferred.
    """

    CITATION = re.compile(r"([A-Za-z0-9_./-]+\.(?:py|sh|md|toml|json|ya?ml|lock|in)):(\d+)")

    def test_no_tracked_file_cites_an_our_own_file_by_line_number(self):
        tracked = {path.resolve() for path in tracked_files()}
        offenders = []
        for path in tracked_files():
            if path.suffix not in {".md", ".py", ".sh", ".toml", ".yaml", ".yml"}:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for number, line in enumerate(text.splitlines(), 1):
                for target, _ in self.CITATION.findall(line):
                    # Only names this repository actually tracks count: a fixture path a product
                    # message is asserted to print (``x.lock:10``) is data, not a citation.
                    for base in (Path(target), path.parent / target, ROOT / target):
                        if base.resolve() in tracked:
                            offenders.append(f"{path.relative_to(ROOT)}:{number}: {target}")
                            break
        self.assertEqual(offenders, [], "\n".join(offenders))


class PositionalActionCitationTests(unittest.TestCase):
    """A subcommand is not an option, and argparse answers as if it were."""

    #: An argparse positional that enumerates its actions, which is how every CLI here spells a
    #: subcommand. Options carrying their own ``choices=`` are excluded: those are values a flag
    #: takes, and a document naming one as ``--value`` would be right.
    POSITIONAL = re.compile(
        r"add_argument\(\s*\"(?!-)[a-z_]+\"[^)]*?choices=\[([^\]]*)\]", re.DOTALL
    )
    OPTION = re.compile(r"add_argument\(\s*\"(--[^\"]+)\"")
    WORD = re.compile(r'"([a-z][a-z-]*)"')
    SPAN = re.compile(r"`([^`]+)`")
    DASH = re.compile(r"--([a-z][a-z0-9-]*)")
    SCRIPT = re.compile(r"([A-Za-z0-9_./-]+\.(?:py|sh))")

    def surfaces(self) -> tuple[set[str], dict[str, set[str]], dict[str, set[str]]]:
        """Every action name anywhere, then each script's own options and positional actions."""
        every: set[str] = set()
        options: dict[str, set[str]] = {}
        actions: dict[str, set[str]] = {}
        for path in tracked_files(".py", ".sh"):
            text = path.read_text(encoding="utf-8", errors="replace")
            here_options = set(self.OPTION.findall(text))
            here_actions = set()
            for group in self.POSITIONAL.findall(text):
                here_actions.update(self.WORD.findall(group))
            options[path.name] = here_options
            actions[path.name] = here_actions
            every |= here_actions
        return every, options, actions

    def test_no_document_writes_a_positional_action_as_a_flag(self):
        # Two documents named `--resolve` and `--check` for what the CLIs declare as positional
        # ``choices=[...]`` actions, so an operator following the prose got a usage error. Only two
        # shapes are refused: a span that is nothing but the flag, and a flag written against the
        # very script that makes it a subcommand. Anything else is some other program's interface --
        # `xcode-select --install` and a real ``--check`` option both belong in the second class.
        every, options, actions = self.surfaces()
        # The guard must prove it can see a real action before it is allowed to report none: a
        # discovery regex that quietly stops matching would turn this into a test that
        # always passes.
        self.assertIn("resolve", every)
        self.assertNotIn("alpha", every)
        offenders = []
        for doc in tracked_files(".md"):
            text = doc.read_text(encoding="utf-8", errors="replace")
            for number, line in enumerate(text.splitlines(), 1):
                for span in self.SPAN.findall(line):
                    scripts = [self.SCRIPT.fullmatch(part) for part in span.split()]
                    named = [m.group(1) for m in scripts if m]
                    for token in self.DASH.findall(span):
                        if not named:
                            if span.strip() == f"--{token}" and token in every:
                                offenders.append(f"{doc.relative_to(ROOT)}:{number}: {span}")
                            continue
                        script = Path(named[-1]).name
                        if token in actions.get(script, set()) and f"--{token}" not in options.get(
                            script, set()
                        ):
                            offenders.append(f"{doc.relative_to(ROOT)}:{number}: {span.strip()}")
        self.assertEqual(offenders, [], "\n".join(offenders))


class ShellCommandTargetTests(unittest.TestCase):
    """Shell scripts name Python CLIs by a word; nothing but a run would notice if it went stale."""

    CALL = re.compile(r"python3?\s+(?:\"\${?[A-Z_]*\}?/)?([a-z_/]+\.py)\"?\s+([a-z][a-z-]*)?")
    ACTION = re.compile(r'(?:argv\[\d+\]|command|mode|action)\s*==\s*"([a-z][a-z-]*)"')
    #: Same call shape as CALL, but capturing everything after the script so ``--options`` are
    #: visible; CALL's second group matches a bare action word and deliberately cannot see a flag.
    ARGS_CALL = re.compile(
        r"python3?\s+(?:\"\${?[A-Za-z_]*\}?/)?([a-z_/]+\.py)((?:\s+[\w\"\$\{\}/@.\-:=,]+)+)"
    )

    def accepts(self, path: Path) -> tuple[bool, set[str]] | None:
        """``(takes_a_bare_word, accepted_words)`` for one script, or ``None`` if undecidable.

        Four parser shapes have to be told apart; conflating them made an early version of
        this check blind in both directions. A positional that enumerates choices accepts only
        those words; a positional taking anything (a path, a model id) must not be flagged; a
        script with no positional but a real parser rejects every bare word, which argparse
        reports as an unrecognised argument the moment the launcher reaches that line; and a
        script with no parser at all is undecidable from here.
        """
        try:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
        except (OSError, SyntaxError):  # pragma: no cover - real files parse in the suite
            return None
        names: set[str] = set()
        positional = False
        computed = False
        uses_argparse = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument":
                uses_argparse = True
                first = node.args[0] if node.args else None
                is_positional = (
                    isinstance(first, ast.Constant)
                    and isinstance(first.value, str)
                    and not first.value.startswith("-")
                )
                positional = positional or is_positional
                for keyword in node.keywords:
                    if keyword.arg != "choices":
                        continue
                    value = keyword.value
                    if isinstance(value, (ast.List, ast.Tuple)):
                        names.update(
                            element.value
                            for element in value.elts
                            if isinstance(element, ast.Constant)
                            and isinstance(element.value, str)
                        )
                    else:
                        computed = True
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in {"actions", "COMMANDS", "HANDLERS"}
                and isinstance(node.value, ast.Dict)
            ):
                names.update(
                    key.value
                    for key in node.value.keys
                    if isinstance(key, ast.Constant) and isinstance(key.value, str)
                )
        names.update(self.ACTION.findall(text))
        if computed:
            return None
        # A script that never builds a parser reads sys.argv itself and accepts whatever its own
        # logic expects -- open_kimi_browser.py prepends its arguments to a docker command -- so
        # nothing may be concluded about the word it was handed.
        if not uses_argparse:
            return None
        # Enumerated choices and no positional at all means a bare word is never valid: argparse
        # reports it as an unrecognised argument the moment the launcher reaches that line.
        return (positional or bool(names), names)

    def resolves(self, target: str) -> Path | None:
        """The script a shell command names, from any of the roots the launchers use."""
        return next(
            (
                candidate
                for candidate in (Path(target), ROOT / target, ROOT / "tools" / target,
                                  ROOT / "modules/comfyui" / target)
                if candidate.is_file()
            ),
            None,
        )

    def declared_options(self, path: Path) -> set[str] | None:
        """The ``--options`` one script declares, or ``None`` if it parses no arguments at all."""
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):  # pragma: no cover - real files parse in the suite
            return None
        options: set[str] = set()
        declared = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_argument":
                declared = True
                first = node.args[0] if node.args else None
                if (
                    isinstance(first, ast.Constant)
                    and isinstance(first.value, str)
                    and first.value.startswith("-")
                ):
                    options.add(first.value)
        return options if declared else None

    def flag_calls(self) -> list[tuple[str, int, str, str]]:
        """Every ``(script, line, target, flag)`` where a shell file passes an option to a CLI."""
        found = []
        for script in tracked_files(".sh"):
            text = script.read_text(encoding="utf-8", errors="replace")
            for number, line in enumerate(text.splitlines(), 1):
                for match in self.ARGS_CALL.finditer(line):
                    for flag in sorted(set(re.findall(r"--[\w-]+", match.group(2) or ""))):
                        found.append(
                            (str(script.relative_to(ROOT)), number, match.group(1), flag)
                        )
        return found

    def calls(self) -> list[tuple[str, int, str, str]]:
        found = []
        for script in tracked_files(".sh"):
            text = script.read_text(encoding="utf-8", errors="replace")
            for number, line in enumerate(text.splitlines(), 1):
                for match in self.CALL.finditer(line):
                    target, word = match.group(1), match.group(2)
                    resolved = next(
                        (
                            candidate
                            for candidate in (
                                Path(target),
                                ROOT / target,
                                ROOT / "tools" / target,
                                ROOT / "modules/comfyui" / target,
                            )
                            if candidate.is_file()
                        ),
                        None,
                    )
                    if resolved is not None and word:
                        found.append((str(script.relative_to(ROOT)), number, target, word))
        return found

    def test_the_probe_finds_the_launcher_calls_it_exists_to_check(self):
        seen = {(Path(target).name, word) for _, _, target, word in self.calls()}
        for expected in (("modules.py", "select"), ("check_report.py", "collect")):
            self.assertIn(expected, seen, f"{expected} is no longer covered")
        self.assertGreaterEqual(len(seen), 6, "the shell-to-python call surface shrank")

    def test_the_flag_probe_sees_the_options_the_launchers_pass(self):
        # As above: a probe that matches nothing would report success.
        seen = {(Path(target).name, flag) for _, _, target, flag in self.flag_calls()}
        self.assertIn(("screen.py", "--runtime-dir"), seen, sorted(seen)[:6])
        self.assertGreaterEqual(len(seen), 8, f"only {len(seen)} distinct flag calls discovered")

    def test_every_shell_passes_an_option_the_script_declares(self):
        offenders = []
        for script, number, target, flag in self.flag_calls():
            resolved = self.resolves(target)
            if resolved is None:
                continue
            declared = self.declared_options(resolved)
            if declared is None:
                continue  # no argparse at all: it reads sys.argv, so nothing is decidable here
            if flag not in declared:
                offenders.append(
                    f"{script}:{number}: {target} {flag} (declares {sorted(declared)})"
                )
        self.assertEqual(offenders, [], "\n".join(offenders))

    def test_every_shell_named_python_action_is_one_the_script_accepts(self):
        offenders = []
        for script, number, target, word in self.calls():
            if word.startswith("-"):
                continue
            resolved = next(
                (
                    candidate
                    for candidate in (Path(target), ROOT / target, ROOT / "tools" / target,
                                      ROOT / "modules/comfyui" / target)
                    if candidate.is_file()
                ),
                None,
            )
            surface = self.accepts(resolved)
            if surface is None:
                continue
            bare_ok, accepted = surface
            if not bare_ok:
                offenders.append(f"{script}:{number}: {target} {word} (takes no positional)")
            elif accepted and word not in accepted:
                offenders.append(
                    f"{script}:{number}: {target} {word} (accepts {sorted(accepted)})"
                )
        self.assertEqual(offenders, [], "\n".join(offenders))



if __name__ == "__main__":
    unittest.main()
