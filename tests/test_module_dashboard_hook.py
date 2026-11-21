"""The `module_dashboard` hook: one JSON object, or silence and a non-zero status.

This is the live half of the module contract, and it is the half that can lie most easily. A hook
that
prints a progress line before its payload corrupts the parse; one that reports `state: ok` when the
service was never reached puts a green tick on an assumption. Both are tested here against a
stand-in HTTP server that answers the way ComfyUI does, so the contract is checked rather than
assumed -- including what happens when nothing is listening.

The hook is invoked through `bash -c` with the module sourced, the same way `tools/runtime.sh`
sources it for every other phase, so a failure here is a failure the launcher would actually hit.
"""

import json
import shutil
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_SH = ROOT / "modules" / "comfyui" / "module.sh"

STATS = {
    "system": {"comfyui_version": "0.21.4"},
    "devices": [{"name": "mps", "device": "mps", "type": "mps"}],
}
QUEUE = {"queue_running": [["1", {}]], "queue_pending": [["2", {}], ["3", {}]]}


class Comfy(BaseHTTPRequestHandler):
    """Minimal stand-in: two endpoints, and nothing else answers."""

    mode = "healthy"

    def do_GET(self):                                  # noqa: N802 - http.server API
        if Comfy.mode == "down":
            self.send_error(503)
            return
        body = {"system_stats": STATS, "queue": QUEUE}.get(self.path.lstrip("/"))
        if body is None:
            self.send_error(404)
            return
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass                                            # keep the test output about the hook


def _serve():
    server = HTTPServer(("127.0.0.1", 0), Comfy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _run_hook(url):
    """Source module.sh the way the launcher does and call the hook."""
    script = (f'set -u\nsource "{MODULE_SH}"\n'
              f'COMFYUI_DASHBOARD_URL="{url}" module_dashboard')
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                          timeout=30, cwd=str(ROOT))


class HookContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if shutil.which("python3") is None:
            raise unittest.SkipTest("module hook needs python3")

    def setUp(self):
        Comfy.mode = "healthy"
        self.server = _serve()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_it_prints_exactly_one_json_object(self):
        result = _run_hook(self.url)
        self.assertEqual(result.returncode, 0, result.stderr[-400:])
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1,
                         f"expected one line of payload, got {len(lines)}: {result.stdout[:200]!r}")
        doc = json.loads(lines[0])
        self.assertEqual(doc["state"], "ok")
        self.assertEqual(doc["version"], "0.21.4")
        self.assertEqual(doc["backend"], "mps")
        self.assertEqual((doc["queue"], doc["active"]), (2, 1),
                         "queue depth is not what the endpoint reported")

    def test_nothing_but_json_reaches_stdout(self):
        """A stray echo here would corrupt the parse, and the caller cannot see it to apologise."""
        result = _run_hook(self.url)
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            json.loads(line)                      # raises if any line is not the payload

    def test_an_unreachable_service_is_reported_as_unknown_not_ok(self):
        Comfy.mode = "down"
        result = _run_hook(self.url)
        self.assertNotEqual(result.returncode, 0,
                            "a service that refused the probe reported success")
        self.assertEqual(result.stdout.strip(), "",
                         "a failed probe must not print a payload at all")

    def test_a_port_with_nothing_listening_is_also_silence_and_nonzero(self):
        self.server.shutdown()
        self.server.server_close()
        free = f"http://127.0.0.1:{self.server.server_address[1]}"
        result = _run_hook(free)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "")

    def test_the_probe_is_bounded(self):
        """Must not be able to hang the board. The 25s guard here is generous;
        the probe returns in about a second."""
        try:
            result = subprocess.run(
                ["bash", "-c",
                 f'set -u\nsource "{MODULE_SH}"\nCOMFYUI_DASHBOARD_URL="http://10.255.255.1:8188" '
                 "module_dashboard"],
                capture_output=True, text=True, timeout=25, cwd=str(ROOT))
        except subprocess.TimeoutExpired:
            self.fail("module_dashboard hung against an unroutable address")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "")


class ActionContract(unittest.TestCase):
    def test_an_unknown_action_is_refused_with_a_distinct_status(self):
        """Exit 2 says "no such action"; a caller must not read it as "action ran and failed"."""
        script = f'set -u\nsource "{MODULE_SH}"\nmodule_dashboard_action wipeout'
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                timeout=20, cwd=str(ROOT))
        self.assertEqual(result.returncode, 2, result.stderr[-200:])
        self.assertIn("wipeout", result.stderr)

    def test_the_module_declares_only_actions_it_implements(self):
        """Every declared action needs a case, and every case should be declared."""
        declared = json.loads(
            (ROOT / "modules" / "comfyui" / "module.json").read_text(encoding="utf-8"))
        names = {a["id"] for a in declared["dashboard"]["actions"]}
        text = MODULE_SH.read_text(encoding="utf-8")
        implemented = {"restart"}
        self.assertEqual(names, implemented,
                         "the manifest and the hook disagree about what can be asked for")
        for name in names:
            self.assertIn(f"    {name})", text, f"{name} is declared but has no case")


class LoaderAgreement(unittest.TestCase):
    def test_the_core_reads_the_block_this_module_writes(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from ui.app.module_surface import read_declaration

        declared = read_declaration(ROOT / "modules" / "comfyui" / "module.json")
        self.assertIsNotNone(declared)
        self.assertEqual({a["id"] for a in declared["actions"]}, {"restart"})
        self.assertTrue(all("confirm" in a for a in declared["actions"]),
                        "every action must carry the confirmation text the core shows")


if __name__ == "__main__":
    unittest.main()
