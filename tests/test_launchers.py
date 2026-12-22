"""Exercise host entrypoints without operator credentials or a running stack."""

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _directory in (ROOT, ROOT / "tools"):
    if str(_directory) not in sys.path:
        sys.path.insert(0, str(_directory))

import prompt_context  # noqa: E402
import workspace_registry  # noqa: E402

from tests.helpers import (  # noqa: E402
    SHIPPED_MODEL,
    run_in_pty,
    stage_cross_tree_imports,
    tracked_files,
)


class PlatformTests(unittest.TestCase):
    def detect(self, system, machine, *, wsl=False):
        script = '''
set -euo pipefail
source "$TEST_ROOT/tools/runtime.sh"
uname() { case "$1" in -s) echo "$TEST_SYSTEM";; -m) echo "$TEST_MACHINE";; esac; }
grep() { [[ "$TEST_WSL" == true ]]; }
harness_platform
bash -c 'printf "%s\\n" "$HARNESS_PLATFORM" "$HARNESS_DOCKER_PLATFORM" "$HARNESS_KIMI_ASSET"'
'''
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False,
                              env={**os.environ, "TEST_ROOT": str(ROOT), "TEST_SYSTEM": system,
                                   "TEST_MACHINE": machine, "TEST_WSL": str(wsl).lower(),
                                   "HARNESS_DOCKER_PLATFORM": "linux/wrong"})

    def test_container_platform_matches_host_cpu_and_kimi_asset(self):
        for system, machine, wsl, host, platform, asset in (
            ("Darwin", "arm64", False, "darwin-arm64", "linux/arm64", "arm64"),
            ("Darwin", "x86_64", False, "darwin-x86_64", "linux/amd64", "x64"),
            ("Linux", "aarch64", False, "linux-arm64", "linux/arm64", "arm64"),
            ("Linux", "arm64", False, "linux-arm64", "linux/arm64", "arm64"),
            ("Linux", "x86_64", False, "linux-x86_64", "linux/amd64", "x64"),
            ("Linux", "x86_64", True, "wsl2-x86_64", "linux/amd64", "x64"),
        ):
            with self.subTest(system=system, machine=machine, wsl=wsl):
                result = self.detect(system, machine, wsl=wsl)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(),
                                 [host, platform, f"kimi-code-linux-{asset}.tar.gz"])

    def warn(self, *, system, pinned, server_arch, docker_fails=False):
        """The arch notice, from the real ``harness_warn_arch_mismatch``, on a stubbed daemon.

        Run under ``set -e`` and ``set -E`` because that is the state of the shell that calls it:
        ``start.sh`` has already installed the launcher's traps by then, so a refusal from the
        daemon has to be absorbed inside the function rather than becoming an exited launch.
        """
        script = '''
set -euo pipefail
set -E
trap 'echo "ERR-TRAP" >>"${TEST_TRAPS}"' ERR
trap 'echo "EXIT-TRAP" >>"${TEST_TRAPS}"' EXIT
source "$TEST_ROOT/tools/runtime.sh"
uname() { case "$1" in -s) echo "$TEST_SYSTEM";; -m) echo "$TEST_MACHINE";; esac; }
docker() { if [[ "$*" == "info --format {{.Architecture}}" ]]; then
             [[ "$TEST_DOCKER_FAILS" == true ]] && return 1; echo "$TEST_SERVER_ARCH"; return 0;
           fi; return 1; }
HARNESS_DOCKER_PLATFORM="$TEST_PINNED"
harness_warn_arch_mismatch
'''
        with tempfile.TemporaryDirectory() as scratch:
            traps = str(Path(scratch) / "traps")
            result = subprocess.run(
                ["bash", "-c", script], capture_output=True, text=True, check=False,
                env={**os.environ, "TEST_ROOT": str(ROOT), "TEST_SYSTEM": system,
                     "TEST_MACHINE": "x86_64" if pinned.endswith("amd64") else "arm64",
                     "TEST_PINNED": pinned, "TEST_SERVER_ARCH": server_arch,
                     "TEST_TRAPS": traps,
                     "TEST_DOCKER_FAILS": str(docker_fails).lower()})
            # True whatever the case: the launcher calls this under `set -e` with its ERR trap
            # armed, so a refusal the function does not absorb becomes a dead launch.
            self.assertEqual(result.returncode, 0, f"{result.stderr}\n{result.stdout}")
            fired = Path(traps).read_text().splitlines() if Path(traps).exists() else []
            self.assertNotIn("ERR-TRAP", fired, "the launcher's ERR trap fired for a diagnostic")
            return result

    def test_an_emulated_stack_is_named_instead_of_just_running_slow(self):
        # An x86-translated shell on Apple silicon pins every container to linux/amd64 and the VM
        # runs them under emulation; the operator sees a harness that got slower for no reason.
        result = self.warn(system="Darwin", pinned="linux/amd64", server_arch="aarch64")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("emulated", result.stderr)
        self.assertIn("Rosetta", result.stderr)

    def test_a_native_match_stays_silent(self):
        for pinned, server_arch in (("linux/arm64", "aarch64"), ("linux/arm64", "arm64"),
                                    ("linux/amd64", "x86_64"), ("linux/amd64", "amd64")):
            with self.subTest(pinned=pinned, server_arch=server_arch):
                result = self.warn(system="Darwin", pinned=pinned, server_arch=server_arch)
                self.assertEqual("", result.stderr, result.stdout)

    def test_an_off_host_or_unreadable_daemon_prose_says_nothing(self):
        # Linux and WSL2 run containers natively in their own distro or VM, and a daemon that will
        # not answer -- or answers with something this cannot classify -- must not add a warning to
        # a launch. The launcher's own test stub returns empty here, which is this case too.
        for system, pinned, server_arch, fails in (
                ("Linux", "linux/amd64", "aarch64", False),
                ("Darwin", "linux/amd64", "", False),
                ("Darwin", "linux/amd64", "riscv64", False),
                ("Darwin", "linux/amd64", "aarch64", True)):
            with self.subTest(system=system, server_arch=server_arch, docker_fails=fails):
                result = self.warn(system=system, pinned=pinned, server_arch=server_arch,
                                   docker_fails=fails)
                self.assertEqual("", result.stderr, result.stdout)
                self.assertEqual(result.returncode, 0)

    def test_unsupported_host_stops_before_selecting_an_image(self):
        result = self.detect("Linux", "riscv64")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsupported host architecture", result.stderr)
        self.assertEqual(result.stdout, "")


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.root = self.base / "harness with spaces"
        self.workspace = self.base / "workspace with spaces"
        for relative in (
            "start.sh",
            "shell.sh",
            "extensions.sh",
            "prompts.sh",
            "tools/runtime.sh",
            "tools/modules.py",
            "tools/private_file.py",
            "tools/extension_volume.py",
            "tools/mcp_compatibility.py",
            "tools/check_report.py",
            "tools/safe_workspace_init.py",
            "tools/workspace_choice.py",
            "tools/workspace_registry.py",
            "scripts/read_env.py",
        ):
            destination = self.root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, destination)
        # Model selection runs before the version menu, so a launcher fixture needs the
        # definition trees and every module the resolver imports.
        for relative in (
            "tools/models.py",
            "tools/capacity.py",
            "tools/host_caps.py",
            "tools/local_llm.py",
            "tools/model_config.py",
            "tools/policy.py",
            "tools/definitions.py",
            "tools/compose_hygiene.py",
            "tools/env_values.py",
            "tools/git_query.py",
            "runtime/config.toml",
            "runtime/config-policy.json",
            "compose.bootstrap.yaml",
        ):
            destination = self.root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, destination)
        for tree in ("models", "providers"):
            shutil.copytree(
                ROOT / tree, self.root / tree, ignore=shutil.ignore_patterns("weights")
            )
        # The module picker renders through the shared modal engine, so a launcher fixture has to
        # carry it: tools/modules.py is run as a script, which puts tools/ alone on the path. And
        # since the launch flow's screen ownership moved into ui.shell, `tui` no longer stands
        # alone -- it reads the claim-file name and the held-mode sentinel from the engine, so a
        # fixture that stages one without the other fails at import rather than in behaviour.
        for tree in ("tui", "ui"):
            shutil.copytree(
                ROOT / "tools" / tree,
                self.root / "tools" / tree,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        # Last, so a tree the fixture staged deliberately is never a collision: tools/local_llm.py
        # imports the shared local-engine vocabulary from proxy/ and tools/capacity.py needs the
        # local_engines package, and a launcher that cannot import them fails inside start.sh.
        stage_cross_tree_imports(self.root)
        self.workspace.mkdir(parents=True, exist_ok=True)
        (self.root / ".env").touch()
        (self.root / "scripts/select_versions.py").write_text(
            'print("VERSION_SELECTION_REACHED", flush=True)\nraise SystemExit(42)\n'
        )
        self.bin = self.base / "bin"
        self.bin.mkdir()
        (self.bin / "python3").symlink_to(sys.executable)
        self.command("uname", 'case "$1" in -s) echo Darwin;; -m) echo arm64;; esac\n')
        self.command(
            "docker",
            """
if [[ "$*" == "compose version" || "$*" == "info" ]]; then exit 0; fi
if [[ "$*" == *"config --environment" ]]; then
  cat "$TEST_BOOTSTRAP"
  exit 0
fi
echo "Unexpected Docker call" >&2
exit 99
""",
        )
        self.bootstrap = self.base / "bootstrap-fixture"
        self.bootstrap.write_text("")
        self.remember(self.workspace)
        # Keep operator configuration out of test subprocesses.
        self.env = {
            "PATH": f"{self.bin}:{os.defpath}",
            "HOME": str(self.base),
            "TEST_BOOTSTRAP": str(self.bootstrap),
            "HARNESS_PRIMARY_MODEL": SHIPPED_MODEL,
            "HARNESS_SUBAGENT_MODEL": SHIPPED_MODEL,
        }
        self.require_executable_fixtures()

    def require_executable_fixtures(self):
        # These tests drive the entrypoints through stub commands in self.bin, which the
        # launcher runs by name through bash. On a noexec filesystem (a tmpfs /tmp is the
        # common case) every such call exits 126, indistinguishable from a real regression.
        probe = self.bin / "harness-exec-probe"
        probe.write_text("#!/bin/bash\nexit 0\n")
        probe.chmod(0o700)
        try:
            unreachable = subprocess.run(
                ["/bin/bash", "-c", "harness-exec-probe"],
                capture_output=True,
                env={**self.env, "PATH": str(self.bin)},
            ).returncode == 126
        except OSError:
            unreachable = True
        if unreachable:
            self.skipTest(
                f"{self.base} is on a noexec filesystem, so the launcher stubs cannot run; "
                "set TMPDIR to a writable executable directory"
            )

    def command(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/bash\nset -euo pipefail\n" + body)
        path.chmod(0o700)

    def remember(self, *paths):
        """Seed the workspace the way an interactive launch would have left it.

        The answer is no longer a line in :file:`.env`, so a fixture cannot name it in the resolved
        bootstrap any more; it belongs to the remembered list, and a launcher run with
        ``--non-interactive`` reads exactly that. Written through the real registry rather than by
        hand, because a fixture that drifts from the document it imitates tests the fixture.
        """
        for path in paths:
            workspace_registry.touch(self.root, str(path))

    def run_script(self, name, *args):
        return subprocess.run(
            ["/bin/bash", str(self.root / name), *args],
            cwd=self.base,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_start_reaches_selector_and_reports_failure(self):
        result = self.run_script("start.sh", "--non-interactive")
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertIn("VERSION_SELECTION_REACHED", result.stdout)
        self.assertIn("Harness failed at", result.stderr)
        self.assertFalse(list((self.root / ".local/runtime").glob("*/bootstrap.*")))
        # A failed start must leave the same instance available to init.
        self.assertEqual(self.run_script("start.sh", "--non-interactive").returncode, 42)

    def test_start_reports_unavailable_docker_before_version_selection(self):
        self.command(
            "docker",
            """
if [[ "$*" == "compose version" ]]; then exit 0; fi
if [[ "$*" == *"config --environment" ]]; then cat "$TEST_BOOTSTRAP"; exit 0; fi
exit 1
""",
        )
        result = self.run_script("start.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Docker is not ready", result.stderr)
        self.assertNotIn("VERSION_SELECTION_REACHED", result.stdout)

    def test_start_rejects_extra_arguments(self):
        result = self.run_script("start.sh", "--non-interactive", "unexpected")
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)

    def test_shell_reports_missing_runtime_instead_of_silent_exit(self):
        result = self.run_script("shell.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No running runtime", result.stderr)

    def test_failed_command_diagnostic_does_not_echo_its_arguments(self):
        self.command("docker", "exit 17\n")
        result = self.run_script("start.sh", "--non-interactive")
        self.assertEqual(result.returncode, 17)
        self.assertIn("Harness failed at", result.stderr)
        self.assertNotIn("config --environment", result.stderr)


class SessionFlowTests(unittest.TestCase):
    """Use fake Docker/services to verify startup ordering without operator state."""

    setUp = LauncherTests.setUp
    command = LauncherTests.command
    remember = LauncherTests.remember
    run_script = LauncherTests.run_script
    require_executable_fixtures = LauncherTests.require_executable_fixtures

    def test_module_session_then_core_session_preserves_workspace(self):
        for directory in ("tools", "runtime"):
            shutil.copytree(ROOT / directory, self.root / directory, dirs_exist_ok=True)
        stage_cross_tree_imports(self.root)
        (self.root / "scripts/select_versions.py").write_text("""
import os
from pathlib import Path
path = Path(os.environ['HARNESS_SESSION_FILE'])
path.write_text('KIMI_CODE_VERSION=0.42.0\\n'
                'KIMI_CODE_ASSET_URL=https://example.invalid/asset\\n'
                'KIMI_CODE_ASSET_SHA256=' + 'a'*64 + '\\n')
with open(os.environ['TEST_EVENTS'], 'a') as output: output.write('kimi-version\\n')
""")
        module = self.root / "modules/demo"
        module.mkdir(parents=True)
        (module / "module.json").write_text(
            '{"schema_version":1,"label":"Demo","workspace_directories":["demo/user"]}'
        )
        (module / "AGENTS.md").write_text("Demo instructions")
        (module / "module.sh").write_text("""
if [[ "${1:-}" == compatible ]]; then exit 0; fi
module_configure() { echo configure >>"${TEST_EVENTS}"; }
module_select_version() { echo module-version >>"${TEST_EVENTS}"; }
module_prepare() { echo prepare >>"${TEST_EVENTS}"; }
module_install() { echo install >>"${TEST_EVENTS}"; }
module_start() { echo start >>"${TEST_EVENTS}"; }
""")
        self.bootstrap.write_text("NRP_API_KEY=fixture-key\n")
        self.env["TEST_EVENTS"] = str(self.base / "events")
        self.env["HARNESS_MODULES"] = "demo"
        (self.bin / "python3").unlink()
        self.env["TEST_REAL_PYTHON"] = sys.executable
        self.command(
            "python3",
            """
if [[ -n "${URL_TO_CHECK:-}" ]]; then cat >/dev/null; exit 0; fi
exec "$TEST_REAL_PYTHON" "$@"
""",
        )
        # The launcher asserts confinement against the resolved configuration before it starts
        # anything, so the stub has to describe a real one: the workspace bind, the staged
        # volumes, and the five read-only extension subpaths approve_extensions.py emits.
        self.command(
            "resolved-config-clean",
            """
exec "$TEST_REAL_PYTHON" - <<'PY'
import json, os


def bind(source, target, read_only=True):
    return {
        "type": "bind",
        "source": source,
        "target": target,
        "read_only": read_only,
        "bind": {"create_host_path": False},
    }


volumes = [
    bind(os.environ["WORKSPACE_PATH"], "/workspace", False),
    {"type": "volume", "source": "kimi-state", "target": "/home/agent/.kimi-code"},
    {"type": "volume", "source": "serena-state", "target": "/home/agent/.serena"},
    {"type": "volume", "source": "harness-state", "target": "/home/agent/.local"},
    {"type": "volume", "source": "kimi-assets", "target": "/opt/kimi-runtime"},
]
volumes += [
    {"type": "volume", "source": "approved-extensions", "target": f"/workspace/{relative}",
     "read_only": True, "volume": {"nocopy": True, "subpath": relative}}
    for relative in (
        ".kimi-code/agents",
        ".agents/agents",
        ".kimi-code/skills",
        ".agents/skills",
        ".kimi-code/mcp.json",
    )
]
print(
    json.dumps(
        {
            "services": {
                "model-proxy": {"read_only": True, "secrets": [{"source": "proxy_internal_token"}]},
                "kimi-agent": {
                    "read_only": True,
                    "volumes": volumes,
                    "ports": [{"host_ip": "127.0.0.1", "published": "5494", "target": 5494}],
                },
            }
        }
    )
)
PY
""",
        )
        self.command(
            "docker",
            """
if [[ "$*" == "compose version --format json" ]]; then
  echo '{"version":"v5.0.2+fixture"}'; exit 0
fi
if [[ "$*" == *"config --environment" ]]; then cat "$TEST_BOOTSTRAP"; exit 0; fi
if [[ "$*" == *"config --format json" ]]; then "${RESOLVED_STUB:-resolved-config-clean}"; exit 0; fi
if [[ "$*" == *"extension-state-init"* ]]; then
  if [[ "$*" == *--clear* ]]; then
    echo clear-extensions >>"$TEST_EVENTS"
  else
    "$TEST_REAL_PYTHON" -c '
import sys, tarfile
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as source:
    assert any(member.name == ".kimi-code/mcp.json" for member in source)
'
    echo stage-extensions >>"$TEST_EVENTS"
    if [[ "${TEST_FAIL_EXTENSION_STAGE:-false}" == true ]]; then exit 17; fi
  fi
  exit 0
fi
if [[ "$*" == *"kimi --version" ]]; then
  # The version check needs the built executable alone, with none of the service mounts.
  [[ "$1" == run ]] || { echo 'version check must use the image alone' >&2; exit 1; }
  case "$*" in
    *--mount*|*--volume*|*--env-file*) echo 'version check inherited mounts' >&2; exit 1;;
  esac
  # A fresh assets volume has no preload until agent-state-init runs. Model the
  # service's inherited NODE_OPTIONS and Compose's per-run environment override.
  node_options='--require /opt/kimi-runtime/tools/abort_listener_floor.cjs'
  while (( $# )); do
    if [[ "$1" == -e || "$1" == --env ]]; then
      shift
      case "$1" in NODE_OPTIONS=*) node_options="${1#NODE_OPTIONS=}";; esac
    fi
    shift
  done
  if [[ -n "$node_options" ]]; then
    echo 'MODULE_NOT_FOUND: runtime preload is not staged yet' >&2
    exit 1
  fi
  echo version-smoke >>"$TEST_EVENTS"
  echo 0.42.0
  exit 0
fi
if [[ "$*" == *"/register_workspace.py" ]]; then
  echo register-workspace >>"$TEST_EVENTS"; exit 0
fi
if [[ "$*" == *"/check_services.py"* ]]; then
  echo check-services >>"$TEST_EVENTS"
  run_id=''
  for ((i=1; i<=$#; i++)); do
    if [[ "${!i}" == --run-id ]]; then j=$((i+1)); run_id=${!j}; fi
  done
  echo "$run_id" >"$TEST_EVENTS.run-id"
  exit 0
fi
if [[ "$*" == *"cp kimi-agent:"* ]]; then
  run_id=$(cat "$TEST_EVENTS.run-id")
  cat >"${@: -1}" <<EOF
{"mode":"quick","run_id":"$run_id","state":"complete",
 "exit_code":0,"checks":[],"counts":{}}
EOF
  exit 0
fi
if [[ "$*" == *"logs --no-color"* ]]; then echo browser >>"$TEST_EVENTS"; exit 0; fi
if [[ "$*" == *"up --remove-orphans"* ]]; then sleep 1; exit 0; fi
exit 0
""",
        )
        result = self.run_script("start.sh", "--non-interactive")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.base / "events").read_text().splitlines(),
            [
                "configure", "kimi-version", "module-version", "prepare", "install",
                "version-smoke", "stage-extensions", "start", "register-workspace",
                "check-services", "browser", "clear-extensions",
            ],
        )
        data = self.workspace / "demo/user/data"
        data.write_text("keep")
        runtime = next((self.root / ".local/runtime").iterdir())
        # The check runs before the browser is opened, so a probe never competes with the first
        # session it displaces, and its report is carried out of the container and left private.
        report = runtime / "service-check.json"
        self.assertEqual(os.stat(report).st_mode & 0o777, 0o600)
        recorded = json.loads(report.read_text())
        self.assertEqual(recorded["mode"], "quick")
        self.assertEqual(recorded["state"], "complete")
        self.assertEqual(recorded["run_id"], (self.base / "events.run-id").read_text().strip())
        # A module's own guidance has exactly one route to the agent, and it is the all-lane
        # contract rather than the main agent's voice.
        contract = (runtime / "AGENTS.md").read_text()
        self.assertIn("Demo instructions", contract)
        self.assertIn("Model usage limits", contract)
        staged = (runtime / "SYSTEM.md").read_text()
        self.assertIn("Model runtime envelope", staged)
        self.assertNotIn("Demo instructions", staged)
        # The workspace's own guidance file belongs to the project being worked on, so the
        # harness must never write inside it - not for the envelope, and not for module text.
        self.assertFalse((self.workspace / "AGENTS.md").exists())
        self.env["HARNESS_MODULES"] = ""
        (self.base / "events").write_text("")
        # A launch that died mid-pass leaves its state machine and its secret answers behind,
        # and the next one must sweep both rather than mistake the first for progress and the
        # second for memory. Seeded here because the headless path creates neither file.
        (runtime / "flow-state.json").write_text(
            '{"live":true,"steps":["model"],"committed":{"model":"stub"}}'
        )
        (runtime / "module-values.json").write_text('{"DEMO_KEY":"stub-secret"}')
        # A key from that dead launch too. Neither name is one the exit cleanup below would
        # recognise, which is the point of sweeping at startup rather than only at shutdown.
        (runtime / "nrp-api-key").write_text("stub-secret\n")
        (runtime / "bootstrap.Zzzzzz").write_text("NRP_API_KEY=stub-secret\n")
        result = self.run_script("start.sh", "--non-interactive")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.base / "events").read_text(),
            "kimi-version\nversion-smoke\nstage-extensions\nregister-workspace\n"
            "check-services\nbrowser\nclear-extensions\n",
        )
        self.assertEqual(data.read_text(), "keep")
        self.assertNotIn("Demo instructions", (runtime / "AGENTS.md").read_text())
        self.assertIn("Model usage limits", (runtime / "AGENTS.md").read_text())
        self.assertIn("Model runtime envelope", (runtime / "SYSTEM.md").read_text())
        self.assertFalse((self.workspace / "AGENTS.md").exists())
        self.assertEqual((runtime / "last-modules.json").read_text().strip(), "[]")
        self.assertFalse((runtime / "module.env").exists())
        # Session material is deleted on exit, but the selection survives in the "last used"
        # copy so the next launch can label and pre-select it.
        self.assertFalse(list((runtime / "credentials").glob("*")))
        self.assertFalse((runtime / "model-policy.json").exists())
        self.assertFalse((runtime / "model.env").exists())
        self.assertFalse((runtime / "model-selection.json").exists())
        # The two files seeded above are gone, so the next launch starts from the answers it can
        # actually see rather than from a dead launch's notion of how far it got.
        self.assertFalse((runtime / "flow-state.json").exists())
        self.assertFalse((runtime / "module-values.json").exists())
        # And so is the residue a killed launch leaves behind: the legacy flat key, and the
        # resolved .env copy that mktemp wrote before the lock was even held.
        self.assertFalse((runtime / "nrp-api-key").exists())
        self.assertFalse((runtime / "bootstrap.Zzzzzz").exists())
        self.assertIn("primary", (runtime / "last-model-selection.json").read_text())
        # The panel's choices are memory: they survive the launch that made them and are honoured
        # by the next, which is the only way a headless session can express a selection at all.
        # An empty prompt file is the operator asking for no prompt, and Kimi Code throws a blank
        # one away, so what must reach the volume is the one-token sentinel rather than nothing.
        (self.root / "SYSTEM.md").write_text("")
        prompt_context.save_prefs(
            runtime / prompt_context.PREFS_FILE,
            dict.fromkeys(prompt_context.OPTION_IDS, False),
        )
        self.bootstrap.write_text("NRP_API_KEY=fixture-key\n")
        result = self.run_script("start.sh", "--non-interactive")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((runtime / "SYSTEM.md").read_text(), ".\n")
        self.assertFalse((self.workspace / "AGENTS.md").exists())
        # Remembered choices are not wiped by the launch that read them.
        self.assertTrue((runtime / prompt_context.PREFS_FILE).is_file())
        # A partial extension transfer must clear its private volume and never start the agent.
        (self.base / "events").write_text("")
        self.env["TEST_FAIL_EXTENSION_STAGE"] = "true"
        failed = self.run_script("start.sh", "--non-interactive")
        self.env.pop("TEST_FAIL_EXTENSION_STAGE")
        self.assertEqual(failed.returncode, 17, failed.stderr)
        events = (self.base / "events").read_text().splitlines()
        self.assertIn("stage-extensions", events)
        self.assertEqual(events[-1], "clear-extensions")
        self.assertNotIn("register-workspace", events)
        self.assertEqual(data.read_text(), "keep")
        # A resolved configuration that hands the agent an arbitrary host path has to stop
        # the launch before anything is started.
        self.command(
            "resolved-config-rogue",
            """
resolved-config-clean | "$TEST_REAL_PYTHON" -c '
import json, sys
configuration = json.load(sys.stdin)
configuration["services"]["kimi-agent"]["volumes"].append(
    {"type": "bind", "source": "/etc", "target": "/mnt/etc", "read_only": True,
     "bind": {"create_host_path": False}}
)
print(json.dumps(configuration))
'
""",
        )
        (self.base / "events").write_text("")
        self.env["RESOLVED_STUB"] = "resolved-config-rogue"
        result = self.run_script("start.sh", "--non-interactive")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("exposes host bind", result.stderr)
        self.assertNotIn("register-workspace", (self.base / "events").read_text())


class WorkspaceChoiceTests(unittest.TestCase):
    """The workspace the launch works in, which is no longer a line in :file:`.env`.

    Three things are worth pinning here rather than in the screen's own suite: that the question is
    asked with a terminal attached (it is the first thing ``start.sh`` does, before the launcher
    borrows the screen for the flow), that its answer reaches the environment the rest of the
    launch reads, and that the answer is *checked* on the way through. The refusal of anything that
    holds ``$HOME`` or the checkout is the one thing standing between a mistyped path and an agent
    that can read the operator's credentials, and it is enforced here as well as on the screen: the
    environment is a hand-written thing.
    """

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.root = self.base / "harness"
        self.root.mkdir()
        self.workspace = self.base / "project"
        self.workspace.mkdir()
        # The helpers the launcher reaches for by name under ``$HARNESS_ROOT``, staged in a tree of
        # our own: pointing HARNESS_ROOT at the real checkout would write the remembered list into
        # the repository it is supposed to be testing.
        (self.root / "tools").mkdir(parents=True, exist_ok=True)
        for name in ("workspace_registry.py", "workspace_choice.py", "private_file.py"):
            shutil.copy2(ROOT / "tools" / name, self.root / "tools" / name)
        for tree in ("tui", "ui"):
            # See the note in the launcher fixture above: `tui` reads screen-ownership names from
            # `ui.shell`, so the two are staged together or the launcher dies on import.
            shutil.copytree(
                ROOT / "tools" / tree,
                self.root / "tools" / tree,
                ignore=shutil.ignore_patterns("__pycache__"),
                dirs_exist_ok=True,
            )
        self.home = self.base / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.env = {
            # Use the suite's interpreter; macOS's system Python predates the harness.
            "PATH": f"{Path(sys.executable).parent}:{os.defpath}:/bin:/usr/bin",
            "HOME": str(self.home),
            "TERM": "xterm-256color",
        }

    def shell(self, body: str, **extra):
        """Run ``body`` with the launcher's own helpers sourced and nothing else inherited."""
        script = f"""
set -euo pipefail
source {shlex.quote(str(ROOT / "tools" / "runtime.sh"))}
HARNESS_ROOT={shlex.quote(str(self.root))}
{body}
"""
        return subprocess.run(
            ["/bin/bash", "-c", script],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=self.base,
            env={**self.env, **extra},
            check=False,
        )

    def remember(self, *paths):
        """Seed the remembered list the way an earlier interactive launch would have."""
        for path in paths:
            workspace_registry.touch(self.root, str(path))

    def test_the_remembered_workspace_is_the_one_an_unasked_launch_mounts(self):
        other = self.base / "older"
        other.mkdir()
        self.remember(other, self.workspace)
        result = self.shell('harness_resolve_workspace && printf "%s" "$WORKSPACE_PATH"')
        self.assertEqual(result.returncode, 0, result.stderr)
        # Newest first, and that newest is what every read-only entry point will act on.
        self.assertEqual(result.stdout, str(self.workspace))

    def test_an_answer_named_in_the_environment_outranks_the_memory(self):
        # The launcher exports what the screen answered, so an explicitly named directory wins over
        # whatever the last launch left behind — and a relative one is still resolved against the
        # checkout, which is how ``../workspace`` was meant in the first place.
        result = self.shell(
            'harness_resolve_workspace && printf "%s" "$HARNESS_WORKSPACE"',
            WORKSPACE_PATH=str(self.workspace),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, str(self.workspace))
        relative = self.shell(
            'harness_resolve_workspace && printf "%s" "$HARNESS_WORKSPACE"',
            WORKSPACE_PATH="../project",
        )
        self.assertEqual(relative.stdout, str(self.workspace))

    def test_nothing_chosen_and_nothing_asked_is_a_refusal_with_a_remedy(self):
        result = self.shell("harness_resolve_workspace")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("./start.sh", result.stderr)

    def test_the_roots_that_would_expose_the_host_are_refused(self):
        for name, value in (
            ("filesystem root", "/"),
            ("the account home", str(self.home)),
            ("the harness checkout", str(self.root)),
        ):
            with self.subTest(root=name):
                result = self.shell(
                    "harness_resolve_workspace && printf %s \"$WORKSPACE_PATH\"",
                    WORKSPACE_PATH=value,
                )
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("Refusing unsafe workspace", result.stderr)

    def test_an_ancestor_of_the_checkout_is_refused_like_the_checkout(self):
        # The trap this closes: a workspace at the account's home mounts the directory that holds
        # .env and every generated key, and it is one keystroke from being typed.
        for value in (str(self.base.parent), str(self.base), str(self.home.parent)):
            with self.subTest(value=value):
                result = self.shell(
                    "harness_resolve_workspace && printf %s \"$WORKSPACE_PATH\"",
                    WORKSPACE_PATH=value,
                )
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("Refusing unsafe workspace", result.stderr)
                if value != "/":
                    # Naming what the workspace would have held is the point of the sentence: the
                    # operator has to be able to see which directory they nearly mounted.
                    self.assertIn("holds", result.stderr)

    def test_a_sibling_of_the_checkout_is_still_a_normal_workspace(self):
        # Guard the guard: containment is not "shares a prefix", and a project beside the harness is
        # the ordinary layout this repository documents.
        sibling = self.base / "harness-with-spaces-project"
        sibling.mkdir()
        result = self.shell(
            "harness_resolve_workspace && printf %s \"$WORKSPACE_PATH\"",
            WORKSPACE_PATH=str(sibling),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, str(sibling))

    def choose_in_pty(self, keys, *, expect=b"Choose a workspace directory"):
        """Run the launcher's own first step on a real terminal, and report what happened.

        ``harness_choose_workspace`` reads the answer from a command substitution, so this is
        the one shape a launch ever has: standard input is the terminal, standard output is a pipe.
        """
        script = f"""
set -euo pipefail
source {shlex.quote(str(ROOT / "tools" / "runtime.sh"))}
HARNESS_ROOT={shlex.quote(str(self.root))}
harness_choose_workspace
printf 'CHOSEN:%s\\n' "$WORKSPACE_PATH"
"""
        return run_in_pty(
            ["bash", "-c", script],
            keys=keys,
            cwd=self.base,
            env={**self.env, "COLUMNS": "80", "LINES": "24"},
            expect=expect,
        )

    def test_a_workspace_asked_on_a_terminal_reaches_the_environment_and_the_memory(self):
        # The screen takes its keystrokes from the launcher's own stdin, exactly like a module's
        # version menu does, and Enter on the newest row is the whole interaction.
        self.remember(self.workspace)
        session = self.choose_in_pty(b"\r")
        self.assertEqual(session.status, 0, session.screen[-400:])
        self.assertIn(f"CHOSEN:{self.workspace}", session.screen)
        self.assertTrue(session.restored)
        # And the choice is recorded for the launches that will not be asked.
        self.assertEqual(workspace_registry.newest(self.root), str(self.workspace))

    def test_a_checkout_with_nothing_remembered_is_asked_on_its_first_launch(self):
        # The first launch of a fresh checkout is the case the remembered list cannot serve, so the
        # question has to be drawn even though the launcher has already captured the stream this
        # step would otherwise print on. Answering it by typing a path is what an operator with no
        # history has to be able to do.
        typed = b"/" + self.workspace.as_posix().lstrip("/").encode()
        session = self.choose_in_pty([typed, b"\r"])
        self.assertEqual(session.status, 0, session.screen[-400:])
        self.assertIn(f"CHOSEN:{self.workspace}", session.screen)
        self.assertTrue(session.restored)
        # Nothing here may claim there was no terminal to ask with: the capture is not a missing
        # terminal, and the sentence used to be the only output a first launch ever produced.
        self.assertNotIn("No terminal to ask with", session.screen)
        self.assertEqual(workspace_registry.newest(self.root), str(self.workspace))

    def test_a_captured_answer_is_the_path_alone(self):
        # Whatever the screen paints must stay off the launcher's pipe, or the escape sequences are
        # read back as part of the directory name. The remembered row is answered with one Return,
        # and the only thing the launcher's substitution receives is the path.
        self.remember(self.workspace)
        script = (
            "set -euo pipefail\n"
            f"chosen=$(cd {shlex.quote(str(self.base))} && "
            f"HARNESS_ROOT={shlex.quote(str(self.root))} "
            f"python3 {shlex.quote(str(self.root / 'tools' / 'workspace_choice.py'))} "
            f"--root {shlex.quote(str(self.root))})\n"
            'printf "GOT[%s]\\n" "$chosen"'
        )
        session = run_in_pty(
            ["bash", "-c", script],
            keys=b"\r",
            cwd=self.base,
            env={**self.env, "COLUMNS": "80", "LINES": "24"},
            expect=b"Choose a workspace directory",
        )
        self.assertEqual(session.status, 0, session.screen[-400:])
        self.assertIn(f"GOT[{self.workspace}]", session.screen)


class ModuleHookTerminalTests(unittest.TestCase):
    """``harness_modules`` calls a hook with the launcher's own stdin, not with its module list.

    Every phase runs in the launcher's shell, and one of them draws a screen: the version menu a
    module's ``select_version`` hook puts up takes its keystrokes from stdin. Reading the list into
    the loop that runs the hooks replaces that stdin with the rest of a text file, and the selector
    answers by refusing to draw a menu it cannot get keys from. It is a module-only failure and an
    interactive one, so nothing else in a suite that runs everything through pipes can see it.
    """

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        base = Path(self.temporary.name).resolve()
        self.root = base / "harness"
        self.runtime = base / "runtime"
        self.runtime.mkdir(parents=True)
        # Both halves of the contract a hook needs from its caller: that the terminal is still
        # there to read keys from, and that MODULE_DIR names the module being asked.
        hook = """
module_select_version() {
  python3 -c 'import sys; print("TTY" if sys.stdin.isatty() else "REDIRECTED", flush=True)'
  echo "HOOK:${MODULE_DIR##*/}"
}
"""
        for name in ("demo", "second"):
            module = self.root / "modules" / name
            module.mkdir(parents=True)
            (module / "module.sh").write_text(hook)

    def run_phase(self, listing: str, phase: str = "select_version"):
        """Run one hook phase over ``listing`` with the launcher's terminal attached to stdin."""
        (self.runtime / "modules.list").write_text(listing)
        script = f"""
set -euo pipefail
source {shlex.quote(str(ROOT / "tools" / "runtime.sh"))}
HARNESS_ROOT={shlex.quote(str(self.root))}
HARNESS_RUNTIME_DIR={shlex.quote(str(self.runtime))}
harness_modules {phase}
"""
        return run_in_pty(["bash", "-c", script], timeout=20)

    def test_every_module_is_asked_and_keeps_the_terminal(self):
        session = self.run_phase("demo\nsecond\n")
        self.assertEqual(session.status, 0, session.screen)
        self.assertEqual(
            session.screen.split(), ["TTY", "HOOK:demo", "TTY", "HOOK:second"]
        )

    def test_last_module_needs_no_trailing_newline(self):
        session = self.run_phase("demo")
        self.assertEqual(session.status, 0, session.screen)
        self.assertEqual(session.screen.split(), ["TTY", "HOOK:demo"])

    def test_no_module_selected_is_not_a_failure(self):
        # ``tools/modules.py`` writes an empty list when nothing is selected, and the launcher
        # still runs every phase against it.
        session = self.run_phase("")
        self.assertEqual(session.status, 0, session.screen)
        self.assertEqual(session.screen.split(), [])

    def test_invalid_identifier_stops_the_launch(self):
        session = self.run_phase("demo\nBad Module\n")
        self.assertNotEqual(session.status, 0)
        self.assertIn("Invalid module identifier", session.screen)
        self.assertEqual(session.screen.split()[:2], ["TTY", "HOOK:demo"])

    def test_a_module_that_implements_the_phase_is_not_a_failure(self):
        # ``configure`` runs on every launch and most modules have nothing to say in it; an empty
        # module.sh is the shape of that, and it must stay quiet rather than trip ``set -e``.
        (self.root / "modules" / "demo" / "module.sh").write_text("")
        session = self.run_phase("demo\n", phase="configure")
        self.assertEqual(session.status, 0, session.screen)
        self.assertEqual(session.screen.split(), [])


class ComposeVersionFloorTests(unittest.TestCase):
    """``harness_validate_compose`` refuses a Compose whose config output it cannot read.

    Releases before v5.0.2 drop an explicit ``create_host_path: false`` from
    ``config --format json``, so the hygiene gate would report a confined launch as a bind
    violation. The floor fails earlier and names the version it found, because "may create a
    host path" is the wrong sentence to say about a config that said otherwise.
    """

    command = LauncherTests.command
    require_executable_fixtures = LauncherTests.require_executable_fixtures

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        (self.bin / "python3").symlink_to(sys.executable)
        self.env = {"PATH": f"{self.bin}:{os.defpath}", "HOME": str(self.base)}
        self.require_executable_fixtures()

    def probe(self, docker_body: str) -> subprocess.CompletedProcess:
        self.command("docker", docker_body)
        return subprocess.run(
            ["/bin/bash", "-c", 'source "$0" && harness_require_compose_version',
             str(ROOT / "tools" / "runtime.sh")],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

    def test_a_supported_compose_is_accepted(self):
        result = self.probe("""
[[ "$*" == "compose version --format json" ]] && echo '{"version":"v5.0.2+desktop-1"}' && exit 0
exit 1
""")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_an_older_compose_is_refused_by_name(self):
        result = self.probe("""
[[ "$*" == "compose version --format json" ]] && echo '{"version":"v2.40.3"}' && exit 0
exit 1
""")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("v2.40.3 is too old", result.stderr)
        self.assertIn("5.0.2", result.stderr)
        self.assertNotIn("host path", result.stderr)

    def test_a_plain_version_line_is_parsed_when_json_is_unsupported(self):
        result = self.probe("""
[[ "$*" == *"--format json"* ]] && exit 1
echo "Docker Compose version v5.1.0"
""")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_an_unreadable_version_fails_closed(self):
        result = self.probe("echo 'Docker Compose version unknown-build'\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cannot determine", result.stderr)


class ServiceSelfRepairTests(unittest.TestCase):
    """The launcher's repair cycle, and the warning it reserves for what repair could not do.

    ``harness_service_query`` runs this repository's own ``tools/check_report.py`` against a real
    report document, so only the Docker calls are stubbed: what is under test is which service the
    launcher restarts, how many times, and what it then says about the ones it left alone.
    """

    command = LauncherTests.command
    require_executable_fixtures = LauncherTests.require_executable_fixtures

    CHECKS = [
        {"kind": "service", "name": "model-proxy", "status": "PASS", "detail": "ok",
         "repair": "ok"},
        {"kind": "service", "name": "search", "status": "FAIL", "detail": "connection refused",
         "repair": "restart", "targets": ["searxng", "search-adapter"]},
        {"kind": "mcp", "name": "context7", "status": "FAIL", "detail": "HTTP 500",
         "repair": "remote",
         "why": "served off this host, so a failure here is an upstream outage or a credential"},
        {"kind": "mcp", "name": "github", "status": "SETUP", "detail": "bearer unset",
         "repair": "operator", "why": "needs a value only you can give it"},
    ]

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        (self.bin / "python3").symlink_to(sys.executable)
        self.env = {
            "PATH": f"{self.bin}:{os.defpath}",
            "HOME": str(self.base),
            "HARNESS_ROOT": str(ROOT),
            "RUNTIME": str(self.base),
            "REPORT": str(self.base / "service-check.json"),
        }
        self.require_executable_fixtures()
        self.command("docker", '[[ "$1" == inspect ]] && printf "healthy\\n"\nexit 0\n')

    def report(self, checks=None, state="complete", exit_code=1):
        document = {
            "state": state,
            "exit_code": exit_code if state == "complete" else None,
            "mode": "quick",
            "run_id": "run",
            "counts": {"PASS": 1, "FAIL": 2, "SETUP": 1},
            "checks": self.CHECKS if checks is None else checks,
        }
        (self.base / "service-check.json").write_text(json.dumps(document), encoding="utf-8")

    #: Each subject restarts nothing twice and records what it was asked to restart.
    PRELUDE = """
set -euo pipefail
source "${HARNESS_ROOT}/tools/runtime.sh"
SERVICE_REPORT_NAME=service-check.json
SERVICE_REPAIR_SECONDS=6
harness_compose() {
  case "$1" in
    restart) shift
             printf '%s\\n' "$*" >>"${RUNTIME}/compose.log"
             return 0 ;;
    ps) printf 'container\\n'
        return 0 ;;
  esac
  return 0
}
"""

    def launch(self, body):
        return subprocess.run(["/bin/bash", "-c", self.PRELUDE + body], env=self.env,
                              capture_output=True, text=True, timeout=60, check=False)

    def test_a_restartable_failure_restarts_its_services_once_and_says_so(self):
        self.report()
        result = self.launch(
            'repaired=$(harness_service_repair "${REPORT}" "${SERVICE_REPAIR_SECONDS}")\n'
            'printf "REPAIRED=%s\\n" "${repaired}"\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "REPAIRED=search")
        self.assertEqual((self.base / "compose.log").read_text().splitlines(),
                         ["search-adapter searxng"],
                         "one restart call naming both containers, in a stable order")
        self.assertIn("Restarting search-adapter searxng", result.stderr)
        self.assertIn("one attempt", result.stderr)

    def test_a_failure_the_launcher_cannot_touch_restarts_nothing(self):
        self.report(checks=[self.CHECKS[0], self.CHECKS[2]])
        result = self.launch(
            'repaired=$(harness_service_repair "${REPORT}" "${SERVICE_REPAIR_SECONDS}")\n'
            'printf "REPAIRED=[%s]\\n" "${repaired}"\n'
        )
        self.assertEqual(result.stdout.strip(), "REPAIRED=[]")
        self.assertFalse((self.base / "compose.log").exists())
        self.assertEqual(result.stderr, "")

    def test_the_warning_lists_what_was_left_alone_with_the_reason_it_was_left(self):
        self.report()
        result = self.launch('harness_service_notice "${REPORT}" ""')
        self.assertIn("could not be repaired by the launcher", result.stderr)
        self.assertIn("context7 (mcp): served off this host", result.stderr)
        self.assertIn("github (mcp): needs a value only you can give it", result.stderr)
        self.assertNotIn("search", result.stderr,
                         "search is still awaiting its restart, so it is not yet a leftover")

    def test_a_service_restarted_and_still_failing_is_reported_as_that(self):
        self.report()
        result = self.launch('harness_service_notice "${REPORT}" "search"')
        self.assertIn("search (service): restarted search-adapter searxng and it still fails",
                      result.stderr)

    def test_a_stack_with_nothing_wrong_hears_nothing(self):
        self.report(checks=[self.CHECKS[0]], state="complete", exit_code=0)
        result = self.launch('harness_service_notice "${REPORT}" ""')
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_an_unfinished_report_is_not_a_verdict(self):
        self.report(state="pending")
        for body in ('harness_service_notice "${REPORT}" ""',
                     'repaired=$(harness_service_repair "${REPORT}" 6); printf "%s" "${repaired}"'):
            with self.subTest(body=body):
                result = self.launch(body)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_a_broken_exceptions_file_silences_nothing_and_says_why(self):
        self.report()
        (self.base / "service-check-exceptions.json").write_text('{"schema_version": 99}',
                                                                 encoding="utf-8")
        result = self.launch(
            'python3 "${HARNESS_ROOT}/tools/check_report.py" query --report "${REPORT}"'
            ' --select blocked --exceptions "${RUNTIME}/service-check-exceptions.json" >/dev/null'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("is not schema version 1, so nothing is accepted", result.stderr)

    def test_colour_is_left_out_when_the_terminal_cannot_take_it(self):
        self.report()
        result = self.launch('harness_service_notice "${REPORT}" "search"')
        self.assertNotIn("\x1b", result.stderr, "piped output must carry no escape bytes")
        self.assertIn("!!", result.stderr, "the marker is what survives without colour")

    def test_colour_returns_for_a_terminal_that_advertises_one(self):
        script = ('source "${HARNESS_ROOT}/tools/runtime.sh"\n'
                  'printf "%s!! service checks failed%s\\n" "$(harness_sgr error)"'
                  ' "$(harness_sgr reset)"\n')
        environment = {**self.env, "TERM": "xterm-256color"}
        environment.pop("NO_COLOR", None)
        painted = run_in_pty(["/bin/bash", "-c", script], env=environment)
        self.assertIn(b"\x1b[1;31m", painted.output)
        self.assertIn(b"!! service checks failed", painted.output)
        plain = run_in_pty(["/bin/bash", "-c", script], env={**environment, "NO_COLOR": "1"})
        self.assertNotIn(b"\x1b[1;31m", plain.output)
        self.assertIn(b"!! service checks failed", plain.output)


class PromptsScriptTests(unittest.TestCase):
    """``./prompts.sh`` is a dispatcher, so these tests check the dispatch and the guards.

    A full panel render needs the resolved policy plan, which only a real launch writes. Rather
    than reproduce that here - ``test_prompt_panel.py`` already covers the drawing - these tests
    drive every mode reachable without a plan and hold the plan-hungry mode to the panel's own
    complaint, which is the behaviour an operator actually meets when they run it too early.
    """

    command = LauncherTests.command
    remember = LauncherTests.remember
    run_script = LauncherTests.run_script
    require_executable_fixtures = LauncherTests.require_executable_fixtures

    def setUp(self) -> None:
        LauncherTests.setUp(self)
        # The panel is a real program in this repo, so the stubbed launcher runs the real one.
        shutil.copytree(ROOT / "tools", self.root / "tools", dirs_exist_ok=True)
        shutil.copytree(ROOT / "runtime", self.root / "runtime", dirs_exist_ok=True)
        stage_cross_tree_imports(self.root)

    def instance_runtime_dir(self) -> Path:
        """The instance directory the launcher would compute for this fixture.

        Mirrors ``harness_instance()``: a digest of root, workspace and platform, truncated. The
        platform is what the ``uname`` stub in ``setUp`` reports.
        """
        material = b"\0".join(
            (str(self.root).encode(), str(self.workspace).encode(), b"darwin-arm64")
        )
        return self.root / ".local/runtime" / hashlib.sha256(material).hexdigest()[:16]

    def with_plan(self, plan: object) -> Path:
        runtime = self.instance_runtime_dir()
        runtime.mkdir(parents=True, exist_ok=True)
        (runtime / "model-policy.json").write_text(json.dumps(plan), encoding="utf-8")
        return runtime

    def test_unknown_mode_is_usage_not_a_crash(self):
        result = self.run_script("prompts.sh", "--nonsense")
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage: ./prompts.sh", result.stderr)

    def test_extra_arguments_are_refused_before_the_runtime_is_read(self):
        result = self.run_script("prompts.sh", "--vars", "spurious")
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)

    def test_missing_runtime_says_so_instead_of_printing_nothing(self):
        result = self.run_script("prompts.sh")
        self.assertEqual(result.returncode, 1)
        self.assertIn("No prepared runtime", result.stderr)

    def test_configure_lists_every_shipped_option_without_reading_the_plan(self):
        self.with_plan({})
        result = self.run_script("prompts.sh", "--configure", "--show")
        self.assertEqual(result.returncode, 0, result.stderr)
        for option_id in prompt_context.OPTION_IDS:
            self.assertIn(option_id, result.stdout)

    def test_configure_writes_the_file_the_launcher_composes_from(self):
        runtime = self.with_plan({})
        result = self.run_script("prompts.sh", "--configure", "--disable", "lane_table")
        self.assertEqual(result.returncode, 0, result.stderr)
        prefs = json.loads((runtime / prompt_context.PREFS_FILE).read_text(encoding="utf-8"))
        self.assertFalse(prefs["lane_table"])
        self.assertTrue(prefs["module_guidance"])

    def test_configure_rejects_an_option_it_does_not_own(self):
        self.with_plan({})
        result = self.run_script("prompts.sh", "--configure", "--disable", "not_an_option")
        self.assertEqual(result.returncode, 2)
        self.assertIn("valid ids", result.stderr)

    def test_show_refuses_to_price_a_plan_it_cannot_resolve(self):
        self.with_plan({})
        result = self.run_script("prompts.sh", "--show")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("the panel needs the resolved policy plan", result.stderr)

    def test_vars_names_both_placeholder_families_and_the_read_only_tables(self):
        self.with_plan({})
        result = self.run_script("prompts.sh", "--vars")
        self.assertEqual(result.returncode, 0, result.stderr)
        for expected in ("base_prompt", "harness.date", "kimi.coder_role"):
            self.assertIn(expected, result.stdout)
        # The operator's own config tables are evidence here, never a checkbox: they are not the
        # harness's to rewrite, so the listing has to say so in the operator's words.
        self.assertIn("[experimental]", result.stdout)

    def test_the_container_backed_modes_name_the_stack_as_the_missing_piece(self):
        self.command(
            "docker",
            """
if [[ "$*" == "compose version" || "$*" == "info" ]]; then exit 0; fi
if [[ "$*" == *"config --environment" ]]; then cat "$TEST_BOOTSTRAP"; exit 0; fi
if [[ "$1" == ps ]]; then exit 0; fi
echo "Unexpected Docker call" >&2
exit 99
""",
        )
        self.with_plan({})
        for mode in ("--live", "--extract"):
            with self.subTest(mode=mode):
                result = self.run_script("prompts.sh", mode)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("is not running", result.stderr)


class RetiredEntrypointTests(unittest.TestCase):
    """`./doctor.sh` was a habit, and habits are what the launch is supposed to replace."""

    def test_the_standalone_doctor_is_gone_and_unmentioned(self):
        # Its value - the deep pass, the stale-prompt notice, a check that runs without being asked
        # for - now happens on every launch. A reference that outlives the file would teach the
        # next reader to run a command that no longer exists, so none may remain.
        self.assertFalse((ROOT / "doctor.sh").exists(), "the retired launcher is back")
        for path in tracked_files():
            try:
                text = path.read_text()
            except (UnicodeDecodeError, OSError):
                continue
            where = path.relative_to(ROOT).as_posix()
            if where == "tests/test_launchers.py":
                continue  # this test, and only this one
            self.assertNotIn("doctor.sh", text, f"{where} still points at ./doctor.sh")



class DashboardHandoffTests(unittest.TestCase):
    """`start.sh`'s last act, asserted on the text because nothing short of Docker reaches it.

    The launcher's fixture stops at the version probe: the stub docker refuses any `compose up`, so
    no test in this file has ever executed the lines that start the collector, run the board, or
    interpret its exit status. That leaves the launch's most consequential seconds unverified by
    behaviour, and two of them are the kind of thing that fails silently in the field:

    **`set -e` and `$?` on the following line do not mix.** A bare command that exits non-zero ends
    the script there, before `status=$?` is ever reached, so the "keep the stack up when the board
    could not be drawn" branch cannot run -- the launcher would tear the session down on precisely the
    path written to preserve it.

    **A background process that is not in `cleanup`'s list outlives the launch.** Two new pids join
    the wait, and a loop that names one but not the other is invisible until someone's collector is
    still running an hour after their stack is not.

    **A flag appended to a whole command array lands on the far side of its `--` separator.** The
    warm-up was `"${collector[@]}" --once` where the array already ended with `-- docker compose
    ...`, so docker received `--once` as one of its own options and answered `unknown flag` with
    exit 1 -- a
    warm-up that could never succeed, on the only lines this file cannot execute. The arrays are now
    split at the separator, and the assertion below is what keeps them that way.
    """

    START = (ROOT / "start.sh").read_text()

    def test_the_collector_owns_nothing_after_its_separator(self):
        """Every collector invocation must put `--` last, with only compose words after it.

        The warm-up is the one that carries `--once`; the repeating process carries none, so what
        both must satisfy is the order -- this program's flags left of the separator, the compose
        array right of it.
        """
        invocations = [line.strip() for line in self.START.split("\n")
                       if 'collector_opts[@]}"' in line]
        self.assertEqual(len(invocations), 2,
                         f"expected the warm-up and the repeating process, saw {invocations}")
        for line in invocations:
            before, separator, after = line.partition(" -- ")
            self.assertTrue(separator, f"no `--` separator in {line}")
            self.assertIn('"${collector_compose[@]}"', after,
                          f"the compose argv is not on the far side of the separator: {line}")
            for flag in ("--once", "--interval", "--runtime-dir"):
                self.assertNotIn(flag, after, f"{flag} was addressed to docker in {line}")
        self.assertIn('"${collector_opts[@]}" --once -- ', self.START,
                      "the warm-up has to pass --once to the collector, before the separator")

    def test_the_board_status_is_captured_without_tripping_errexit(self):
        line = self.START.index("python3 -m board --live")
        statement = self.START[line - 200:line + 200]
        self.assertIn("|| board_status=$?", statement,
                      "a bare exec under `set -e` ends the launcher before it can read the status")
        self.assertIn("board_status=0", self.START,
                      "the success path has to leave the variable set, not unset")

    def test_the_stack_is_left_running_when_the_board_cannot_paint(self):
        # The asymmetry is the contract: 0 stops the harness, anything else keeps it up.
        self.assertIn('if [[ "${board_status}" != 0 ]]; then', self.START)
        self.assertIn("the harness is still running", self.START)
        self.assertIn("exit 0", self.START[self.START.index('board_status}" != 0'):],
                      "a confirmed q has to reach the teardown")

    def test_both_dashboard_processes_are_reaped_by_cleanup(self):
        # Scoped to `cleanup`, which is the function that owns the teardown; the watchdog and the
        # module helpers iterate over pids too and are not what this is about.
        body = self.START[self.START.index("cleanup() {"):]
        body = body[:body.index("\n}\n")]
        loops = [line for line in body.split("\n") if line.strip().startswith("for pid in")]
        self.assertEqual(len(loops), 2,
                         "cleanup is supposed to kill every pid in one loop and wait in another")
        for loop in loops:
            for name in ("${SNAPSHOT_PID}", "${MODULE_WATCH_PID}"):
                self.assertIn(name, loop, f"{name} is neither killed nor waited on")
        for name in ("SNAPSHOT_PID=", "MODULE_WATCH_PID="):
            self.assertIn(name, self.START, f"{name} is declared but never assigned")

    def test_a_board_cannot_be_entered_without_a_terminal(self):
        # A pipe cannot hold a frame, and `screen.py` refuses to write escapes into one; entering the
        # board anyway would leave an operator with a silent launcher.
        self.assertIn('[[ -t 1 && "${non_interactive}" != true ]]', self.START)

    def test_the_collector_the_launcher_names_exists(self):
        # The board's host facts come from this file; a rename that updates one side leaves the
        # launcher redirecting a Python traceback into a log nobody reads.
        self.assertIn("python3 tools/harness_snapshot.py", self.START)
        self.assertTrue((ROOT / "tools" / "harness_snapshot.py").exists())

    def test_the_launch_no_longer_tells_anyone_to_press_ctrl_c(self):
        # Ctrl-C is the fallback now, not the advertised way out, and the board says `q` instead. The
        # two may not both be printed as the primary instruction.
        self.assertNotIn("Press Ctrl-C to stop everything", self.START)


class MeasurementJobTrapTests(unittest.TestCase):
    """The backgrounded token-accounting job may never reach the launcher's teardown.

    It inherits ``set -E`` from ``harness_traps`` plus the ERR trap that reports a failure and the
    EXIT trap that is ``cleanup``, which stops the stack - and it polls a container that is not
    running yet on purpose. On a bash that does not carry "its status is being tested" into a
    command substitution or a pipeline component, that refused poll is fatal inside the
    substitution's own subshell, and the subshell then runs the inherited EXIT trap. The launch is
    taken down by its own measurement, once per retry. This runs the launcher's real function with
    a refused ``harness_compose`` and reads back the trap state at the moment of the call.
    """

    def test_a_refused_container_poll_stays_inside_its_own_job(self):
        launcher = (ROOT / "start.sh").read_text()
        # The function needs the two container paths its caller normally provides: the home from
        # tools/runtime.sh and the baseline from start.sh itself. Supplied here rather than sourced,
        # so the fixture stays hermetic -- and so that a missing one fails on `set -u` loudly at the
        # poll rather than silently before it.
        job = launcher[launcher.index("MEASURE_BASELINE="):]
        job = job[: job.index("\n}\n") + 3]
        # Read out of tools/runtime.sh rather than repeated here: it is the path the real launcher
        # expands, and a fixture with its own copy of it would keep passing after the two diverged.
        agent_home = re.search(r"(?m)^KIMI_AGENT_HOME=(\S+)$",
                               (ROOT / "tools/runtime.sh").read_text()).group(1)
        with tempfile.TemporaryDirectory() as home:
            runtime = Path(home) / "runtime"
            traps = Path(home) / "traps.log"
            events = Path(home) / "events.log"
            script = f"""
set -euo pipefail
set -E
trap 'echo "ERR-TRAP ${{BASHPID}}" >>"{traps}"' ERR
trap 'echo "EXIT-TRAP ${{BASHPID}}" >>"{traps}"' EXIT
echo "MAIN ${{BASHPID}}" >>"{traps}"
HARNESS_RUNTIME_DIR="{runtime}"
PROMPT_IMAGE_ID=fixture-image
KIMI_AGENT_HOME="{agent_home}"
mkdir -p "{runtime}"
harness_compose() {{
  printf 'AT-CALL ERR=[%s] EXIT=[%s]\\n' "$(trap -p ERR)" "$(trap -p EXIT)" >>"{traps}"
  echo 'service "kimi-agent" is not running' >&2
  echo poll >>"{events}"
  return 1
}}
cache_kimi_literals() {{ :; }}
{job}
measure_prompts_after_first_request &
job_pid=$!
# The job's first poll is three seconds in, so the wait is generous and exits on the event:
# a slow runner must not turn this into a verdict about its own scheduling.
for _ in $(seq 1 60); do
  if grep -q poll "{events}" 2>/dev/null; then break; fi
  sleep 0.25
done
kill "${{job_pid}}" 2>/dev/null || true
wait "${{job_pid}}" 2>/dev/null || true
exit 0
"""
            result = subprocess.run(["/bin/bash", "-c", script], capture_output=True,
                                    text=True, timeout=90, check=False)
            recorded = traps.read_text().splitlines() if traps.exists() else []
            lines = [line for line in recorded if line.startswith("AT-CALL")]
            # The job got as far as polling, so what follows is a verdict about a refused exec and
            # not about a script that never reached one.
            self.assertTrue(lines, f"no poll recorded: {result.stderr}")
            self.assertNotIn("Harness failed", result.stderr)
            self.assertEqual([], [line for line in recorded if line.startswith("ERR-TRAP")],
                             "a refused poll must not report a harness failure")
            main = [line.split()[1] for line in recorded if line.startswith("MAIN ")][0]
            self.assertEqual([f"EXIT-TRAP {main}"],
                             [line for line in recorded if line.startswith("EXIT-TRAP")],
                             "the job ran cleanup, which stops the stack")
            for line in lines:
                self.assertEqual("AT-CALL ERR=[] EXIT=[]", line,
                                 "the poll must run with both launcher traps disarmed")


if __name__ == "__main__":
    unittest.main()
