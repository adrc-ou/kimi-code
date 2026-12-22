import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools import check_services as checks
from tools import mcp_drift as drift


class ServiceCheckTests(unittest.TestCase):
    def test_discovery_runs_module_probes_without_treating_core_helpers_as_services(self):
        # Stage core helpers alongside a real module probe, as modules.assemble does. Only the
        # built-in network probes are stubbed; every discovered file goes through a real worker.
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            for source in Path(checks.__file__).parent.glob("*.py"):
                shutil.copy2(source, runtime / source.name)
            (runtime / "service_fixture.py").write_text(
                'def probe(full):\n    return "fixture full" if full else "fixture quick"\n'
            )
            config, report = runtime / "mcp.json", runtime / "report.json"
            config.write_text(json.dumps({"mcpServers": {}}))
            builtins = {"kimi-web", "model-proxy", "search", "local-tools"}
            run_probe = checks.run_probe

            def probe(kind, name, *args):
                if kind == "service" and name in builtins:
                    return {"status": "PASS", "detail": "fixture HTTP ready"}
                return run_probe(kind, name, *args)

            for full in (False, True):
                argv = ["check", "--config", str(config), "--report", str(report)]
                if full:
                    argv.append("--full")
                output = io.StringIO()
                with patch.object(checks, "__file__", str(runtime / "check_services.py")), \
                        patch.object(checks, "run_probe", side_effect=probe), \
                        patch.object(sys, "argv", argv), contextlib.redirect_stdout(output):
                    self.assertEqual(checks.main(), 0, output.getvalue())
                document = json.loads(report.read_text())
                self.assertEqual({item["name"] for item in document["checks"]},
                                 builtins | {"fixture"})
                finding = next(item for item in document["checks"] if item["name"] == "fixture")
                self.assertEqual(finding["detail"], "fixture full" if full else "fixture quick")

    def test_setup_survives_async_transport_exception_groups(self):
        error = ExceptionGroup("transport", [
            ExceptionGroup("session", [checks.NeedsSetup("private project name")])
        ])
        status, detail = checks.classify_error(error)
        self.assertEqual(status, "SETUP")
        self.assertNotIn("private project name", detail)

    def test_bearer_verdict_names_the_variable_and_never_a_value(self):
        status, detail = checks.classify_error(checks.UnmountedBearerVariable("CTX_KEY"))
        self.assertEqual(status, "SETUP")
        self.assertIn("CTX_KEY", detail)
        self.assertIn("bearerTokenEnvVar", detail)

    def test_declared_but_empty_bearer_variable_is_not_a_pass(self):
        # An anonymous probe connects happily to a server Kimi will never mount, so the empty
        # variable has to become the finding instead of a green check the operator trusts.
        for value in ("", "   "):
            with self.subTest(value=value):
                self.assertEqual(
                    checks.unmounted_bearer_variable({"bearerTokenEnvVar": "CTX_KEY"},
                                                     {"CTX_KEY": value}),
                    "CTX_KEY",
                )
        self.assertIsNone(
            checks.unmounted_bearer_variable({"bearerTokenEnvVar": "CTX_KEY"}, {"CTX_KEY": "k"})
        )

    def test_keyless_server_has_nothing_to_fail_closed_on(self):
        self.assertIsNone(
            checks.unmounted_bearer_variable({"url": "https://example.invalid"}, {})
        )

    def test_allowlist_and_blocklist_match_exposed_tools(self):
        tools = [SimpleNamespace(name=name) for name in ("read", "write", "list")]
        self.assertEqual(checks.selected_tools(
            {"enabledTools": ["read", "list"], "disabledTools": ["list"]}, tools
        ), {"read"})

    def test_missing_expected_tool_fails(self):
        with self.assertRaises(checks.MissingConfiguredTools):
            checks.selected_tools({"enabledTools": ["missing"]}, [])

    def test_catalog_drift_names_missing_tool_inside_transport_groups(self):
        tools = [SimpleNamespace(name=name) for name in (
            "read_wiki_structure", "read_wiki_contents", "ask_wiki_question"
        )]
        with self.assertRaises(checks.MissingConfiguredTools) as raised:
            checks.selected_tools({"enabledTools": ["ask_question"]}, tools)
        status, detail = checks.classify_error(ExceptionGroup("transport", [raised.exception]))
        self.assertEqual(status, "FAIL")
        self.assertIn("ask_question", detail)
        self.assertIn("catalog", detail)

    def test_catalog_diagnostic_bounds_and_sanitizes_untrusted_names(self):
        _, detail = checks.classify_error(
            checks.MissingConfiguredTools(["tool\nforged PASS", "x" * 10000])
        )
        self.assertNotIn("\n", detail)
        self.assertNotIn("forged PASS", detail)
        self.assertLess(len(detail), 300)

    def test_search_readiness_does_not_claim_a_successful_query(self):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = b'{"status":"ok"}'
        with patch("urllib.request.urlopen", return_value=response):
            detail = checks.service_probe("search", False)
        self.assertIn("adapter HTTP ready", detail)
        self.assertIn("full mode", detail)

    def test_empty_authenticated_search_has_an_actionable_failure(self):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = b'{"search_results":[]}'
        with patch.dict(os.environ, {"KIMI_WEB_SEARCH_BASE_URL": "http://search/search",
                                    "KIMI_WEB_SEARCH_API_KEY": "test-token"}), \
                patch("urllib.request.urlopen", return_value=response), \
                self.assertRaises(checks.SearchUnavailable) as raised:
            checks.service_probe("search", True)
        status, detail = checks.classify_error(raised.exception)
        self.assertEqual(status, "FAIL")
        self.assertIn("no results", detail)
        self.assertIn("CAPTCHAs", detail)

    def test_every_builtin_service_name_reaches_a_probe(self):
        # BUILTIN_SERVICES and the surfaces service_probe() can actually read are two separate
        # lists. Drift between them is the web-search failure in another guise: a KeyError that the
        # worker's blanket handler turns into a verdict quoting a bare key name. Network and
        # subprocess are stubbed because only the dispatch is under test, not the answer.
        for name in checks.BUILTIN_SERVICES:
            with (
                self.subTest(name=name),
                patch("urllib.request.urlopen") as opened,
                patch("subprocess.run") as runner,
            ):
                response = Mock()
                response.__enter__ = Mock(return_value=response)
                response.__exit__ = Mock(return_value=False)
                response.read.return_value = b'{"status":"ok"}'
                opened.return_value = response
                runner.return_value = Mock(returncode=0, stdout="", stderr="")
                outcome = None
                try:
                    checks.service_probe(name, False)
                except BaseException as error:  # noqa: BLE001 - the type IS the finding here
                    outcome = error
                # A refusal, a missing executable or an unreachable host are all answers this
                # probe is entitled to give; only an unresolvable name means the lists drifted.
                self.assertNotIsInstance(
                    outcome, KeyError, f"{name} has no probe path: {outcome!r}"
                )

    def test_unconfigured_web_search_is_a_setup_verdict_not_a_crash(self):
        # Both variables arrive from compose.search.yaml, so a stack that did not select web search
        # has neither. The probe subscripted them, so the check died with a KeyError; through the
        # worker's blanket handler that became a verdict quoting the bare key name, which is neither
        # an action nor a status an operator can use.
        for label, environment in (
            ("both unset", {}),
            ("token empty", {"KIMI_WEB_SEARCH_BASE_URL": "http://search/search",
                             "KIMI_WEB_SEARCH_API_KEY": "   "}),
        ):
            with (
                self.subTest(case=label),
                # patch.dict snapshots and restores the whole environment, so nothing this case
                # removes can leak into a later test in the same process.
                patch.dict(os.environ, environment, clear=False),
            ):
                for name in ("KIMI_WEB_SEARCH_BASE_URL", "KIMI_WEB_SEARCH_API_KEY"):
                    if name not in environment:
                        os.environ.pop(name, None)
                with self.assertRaises(checks.UnconfiguredService) as raised:
                    checks.service_probe("search", True)
                status, detail = checks.classify_error(raised.exception)
                self.assertEqual(status, "SETUP")
                self.assertIn("KIMI_WEB_SEARCH_API_KEY", detail)
                # The verdict is reportable, so it names variables and never their values.
                self.assertNotIn("http://search/search", detail)

    def test_empty_allowlist_does_not_enable_everything(self):
        self.assertEqual(checks.selected_tools(
            {"enabledTools": []}, [SimpleNamespace(name="write")]
        ), set())

    def test_language_server_readiness_is_what_serena_probe_reports(self):
        self.assertEqual(
            checks.serena_language_server("...\nLanguage server status: ready\n..."), "ready"
        )

    def test_unstarted_language_server_fails_rather_than_passing(self):
        # get_current_config succeeds while every symbol tool is dead, which is the state a service
        # check must never report as healthy.
        status, detail = checks.classify_error(
            checks.LanguageServerUnavailable("error (Failed to start 1 language server(s): python)")
        )
        self.assertEqual(status, "FAIL")
        self.assertIn("symbol tools", detail)

    def test_language_server_report_omits_serena_text(self):
        # The status string embeds Serena's own exception, including workspace paths and LSP
        # parameters; none of it belongs in a probe report.
        _, detail = checks.classify_error(
            checks.LanguageServerUnavailable("error (/home/agent/private-root)")
        )
        self.assertNotIn("private-root", detail)

    def test_absent_language_server_status_is_missing_setup(self):
        for text in ("Active modes (2): editing", "Language server status: not initialized"):
            with self.subTest(text=text), self.assertRaises(checks.NeedsSetup):
                checks.serena_language_server(text)

    def test_worker_does_not_print_exception_secrets(self):
        output = io.StringIO()
        with patch("sys.argv", ["check", "--worker", "service", "--name", "search"]), \
                patch.object(checks, "service_probe", side_effect=RuntimeError("secret-fixture")), \
                contextlib.redirect_stdout(output):
            self.assertEqual(checks.main(), 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "FAIL")
        self.assertNotIn("secret-fixture", output.getvalue())

    def test_timeout_kills_probe_process_group(self):
        process = Mock(pid=12345)
        process.communicate.side_effect = subprocess.TimeoutExpired("probe", 1)
        with patch.object(checks.subprocess, "Popen", return_value=process), \
                patch.object(checks.os, "killpg") as kill:
            result = checks.run_probe("mcp", "demo", False, Path("fixture"), 1)
        self.assertEqual(result["status"], "FAIL")
        # One retry, and every attempt reaps its own process group: a timed-out probe leaves
        # Chromium or a language server behind otherwise, and both would be counted twice.
        self.assertEqual(kill.call_count, checks.PROBE_ATTEMPTS)
        self.assertEqual(process.wait.call_count, checks.PROBE_ATTEMPTS)
        self.assertIn(f"{checks.PROBE_ATTEMPTS} attempts", result["detail"])
        self.assertEqual(result["compatibility"]["verdict"], "unverified")

    def test_a_probe_that_answers_after_a_timeout_passes(self):
        # This is the cold start the retry exists for: the first window is spent competing with a
        # stack that is still coming up, and the service itself was never the problem.
        process = Mock(pid=12345, returncode=0)
        process.communicate.side_effect = [
            subprocess.TimeoutExpired("probe", 1),
            (json.dumps({"status": "PASS", "detail": "MCP initialized; 3 tools discovered",
                         "compatibility": {"verdict": "matched"}}), ""),
        ]
        with patch.object(checks.subprocess, "Popen", return_value=process), \
                patch.object(checks.os, "killpg"):
            result = checks.run_probe("mcp", "demo", False, Path("fixture"), 1)
        self.assertEqual(result["status"], "PASS")
        self.assertIn("retried", result["detail"], "a borrowed second window must be visible")

    def test_nonzero_probe_is_not_a_pass(self):
        process = Mock(pid=12345, returncode=1)
        process.communicate.return_value = ("", "")
        spawn = Mock(return_value=process)
        with patch.object(checks.subprocess, "Popen", spawn), \
                patch.object(checks.os, "killpg"):
            result = checks.run_probe("mcp", "demo", False, Path("fixture"), 1)
        self.assertEqual(result["status"], "FAIL")
        # A probe that answered by failing is evidence, not a cold start: no second window.
        self.assertEqual(spawn.call_count, 1)

    def test_mcp_pass_without_a_verified_compatibility_result_is_rejected(self):
        for finding in (None, {"verdict": "unverified"}):
            payload = {"status": "PASS", "detail": "discovered", "compatibility": finding}
            process = Mock(pid=12345, returncode=0)
            process.communicate.return_value = (json.dumps(payload), "")
            with patch.object(checks.subprocess, "Popen", return_value=process), \
                    patch.object(checks.os, "killpg"):
                result = checks.run_probe("mcp", "demo", False, Path("fixture"), 1)
            self.assertEqual(result["status"], "FAIL")
            self.assertEqual(result["compatibility"]["verdict"], "unverified")

    def test_report_records_the_verdict_privately(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "service-check.json"
            checks.write_report(report, "full", [
                {"kind": "service", "name": "search", "status": "FAIL", "detail": "no results"},
                {"kind": "mcp", "name": "serena", "status": "PASS", "detail": "ready"},
            ], 1)
            self.assertEqual(os.stat(report).st_mode & 0o777, 0o600)
            document = json.loads(report.read_text())
            self.assertEqual(document["mode"], "full")
            self.assertEqual(document["exit_code"], 1)
            self.assertEqual(document["counts"], {"FAIL": 1, "PASS": 1})
            # Sorted so two passes of the same stack diff cleanly instead of shuffling.
            self.assertEqual([check["kind"] for check in document["checks"]], ["mcp", "service"])
            self.assertRegex(document["generated_at"], r"^\d{4}-\d\d-\d\dT")

    def test_report_flag_is_what_the_parent_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {}}))
            report = Path(directory) / "service-check.json"
            with patch.object(sys, "argv", ["check", "--config", str(config),
                                            "--report", str(report)]), \
                    patch.object(checks, "run_probe", return_value={
                        "status": "PASS", "detail": "ready"}), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(checks.main(), 0)
            self.assertEqual(json.loads(report.read_text())["mode"], "quick")

    def test_a_pass_without_the_flag_writes_no_report(self):
        # The report is opt-in so the worker protocol stays a single JSON line on stdout.
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {}}))
            with patch.object(sys, "argv", ["check", "--config", str(config)]), \
                    patch.object(checks, "run_probe", return_value={
                        "status": "PASS", "detail": "ready"}), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(checks.main(), 0)
            self.assertEqual(list(Path(directory).iterdir()), [config])

    def test_closing_lines_roll_up_compatibility_without_reading_as_a_finding(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps(
                {"mcpServers": {"deepwiki": {"url": "https://example.invalid"}}}))
            output = io.StringIO()
            with patch.object(sys, "argv", ["check", "--config", str(config)]), \
                    patch.object(checks, "run_probe", return_value={
                        "status": "FAIL", "detail": "contract review required",
                        "compatibility": {"verdict": "review"}}), \
                    contextlib.redirect_stdout(output):
                self.assertEqual(checks.main(), 1)
            text = output.getvalue()
            self.assertIn("Compatibility: review 1", text)
            self.assertIn("Scope note, not a result", text)

    def test_disabled_and_oauth_servers_are_explicitly_not_verified_without_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            config, report = (Path(directory) / name for name in ("mcp.json", "report.json"))
            config.write_text(json.dumps({"mcpServers": {
                "disabled": {"url": "https://example.invalid", "enabled": False},
                "oauth": {"url": "https://example.invalid", "auth": "oauth"},
            }}))
            with patch.object(sys, "argv", ["check", "--config", str(config),
                                            "--compatibility-only", "--report", str(report)]), \
                    patch.object(checks, "run_probe") as probe, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(checks.main(), 2)
            probe.assert_not_called()
            findings = json.loads(report.read_text())["checks"]
            self.assertEqual({item["compatibility"]["verdict"] for item in findings},
                             {"skipped", "manual"})


class QuickPassScopeTests(unittest.TestCase):
    """What the readiness-window pass opens, and what it leaves for the settled stack.

    Kimi starts its own stdio servers, so a probe that wants one has to start a second copy: a
    browser, and a language server indexing the workspace -- during the same seconds the container
    is doing both for the first time. Deferring them is only honest if the full pass really does
    cover them, and if a deferred row claims nothing, so both halves are asserted here.
    """

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.config = self.root / "mcp.json"
        self.config.write_text(json.dumps({"mcpServers": {
            "hosted": {"url": "https://mcp.invalid/mcp"},
            "local": {"command": "some-server", "args": ["stdio"]},
            "retired": {"command": "gone", "enabled": False},
        }}), encoding="utf-8")
        self.contracts = self.root / "mcp-contracts.json"
        self.contracts.write_text(json.dumps({"schema_version": 1, "servers": {}}),
                                  encoding="utf-8")
        self.drift = self.root / "mcp-drift.json"

    def run_pass(self, *extra):
        """One parent pass with every worker stubbed, returning what it asked the workers to do."""
        asked = []

        def worker(kind, name, *_args, **_kwargs):
            asked.append((kind, name))
            if kind == "mcp":
                return {"status": "PASS", "detail": "ok",
                        "compatibility": {"verdict": "matched"}}
            return {"status": "PASS", "detail": "ok"}

        report = self.root / "report.json"
        argv = ["check", "--config", str(self.config), "--contracts", str(self.contracts),
                "--drift", str(self.drift), "--report", str(report), *extra]
        with patch.object(sys, "argv", argv), \
                patch.object(checks, "run_probe", side_effect=worker), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = checks.main()
        document = json.loads(report.read_text(encoding="utf-8"))
        return (code, out.getvalue(),
                {item["name"]: item for item in document["checks"] if item["kind"] == "mcp"},
                asked)

    def test_the_quick_pass_asks_no_worker_to_start_a_local_server(self):
        _code, _out, rows, asked = self.run_pass()
        self.assertIn(("mcp", "hosted"), asked)
        self.assertNotIn(("mcp", "local"), asked,
                         "the readiness window must not spawn a second browser mid-cold-start")

    def test_the_full_pass_probes_every_enabled_server(self):
        _code, _out, _rows, asked = self.run_pass("--full")
        self.assertIn(("mcp", "hosted"), asked)
        self.assertIn(("mcp", "local"), asked, "deferring is not skipping: the full pass covers it")

    def test_a_deferred_server_is_reported_as_deferred_and_claims_nothing(self):
        code, out, rows, _asked = self.run_pass()
        row = rows["local"]
        self.assertEqual(0, code, "a deferred server must not fail the pass or trigger a restart")
        self.assertEqual("SKIP", row["status"])
        self.assertIn("full pass", row["detail"])
        self.assertIn("full pass", row["why"])
        self.assertNotIn("disabled", row["why"],
                         "a server this pass chose to skip is not a server nobody enabled")
        self.assertEqual({"verdict": "skipped"}, row["compatibility"])
        self.assertIn("SKIP  MCP local:", out)

    def test_a_disabled_server_still_reports_the_real_reason(self):
        _code, _out, rows, _asked = self.run_pass()
        self.assertEqual("server is disabled", rows["retired"]["detail"])
        self.assertIn("disabled", rows["retired"]["why"])

    def test_a_hand_run_compatibility_reading_still_asks_the_local_server(self):
        # The deferral exists to keep a second browser off the cold start. An operator asking what
        # every server publishes is not cold-starting anything, and skipping a server there would
        # quietly narrow the one reading they use to review a contract.
        _code, _out, rows, asked = self.run_pass("--compatibility-only")
        self.assertIn(("mcp", "local"), asked)
        self.assertEqual("PASS", rows["local"]["status"])
        self.assertEqual("server is disabled", rows["retired"]["detail"])

    def test_an_oauth_server_asks_the_operator_before_it_defers(self):
        # An OAuth connection is nothing either pass will test, so the instruction to check it in
        # Kimi belongs in the first thing the operator reads, not in a log 45 seconds later. The
        # branch order is what this pins: deferral is about process spawning, not about relevance.
        self.config.write_text(json.dumps({"mcpServers": {
            "linked": {"command": "some-server", "auth": "oauth"}}}), encoding="utf-8")
        code, out, rows, asked = self.run_pass()
        self.assertNotIn(("mcp", "linked"), asked)
        self.assertEqual("MANUAL", rows["linked"]["status"])
        self.assertIn("MANUAL MCP linked:", out)
        self.assertEqual(2, code, "a manual result still says so with its own exit status")

    def test_a_hosted_server_is_never_deferred(self):
        # The reviewed-interface comparison the launcher is trusted to make before the browser
        # opens is about servers reached over the network, and those cost a request, not a process.
        self.assertFalse(checks.deferred_in_quick_pass({"url": "https://mcp.invalid/mcp"}))
        self.assertTrue(checks.deferred_in_quick_pass({"command": "serena"}))


class DriftAbsorptionTests(unittest.TestCase):
    """The launcher absorbing interface drift instead of asking about it.

    The reviewed manifest grants nothing, so a fingerprint that moved under an unchanged catalog is
    a fact to record, not a fault to escalate. What changes *which* interfaces exist, or under which
    identity, has to stay a finding, so the refusals here matter more than the absorption.
    """

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.drift = self.root / "mcp-drift.json"
        reviewed = {"schema_version": 1, "servers": {"context7": {
            "reviewed_at": "2026-12-01", "auth_profile": "anonymous",
            "catalog_names": ["query-docs"],
            "tools": {"query-docs": {"input_schema_sha256": "a" * 64,
                                     "output_schema_sha256": None,
                                     "metadata_sha256": "a" * 64}}}}}
        self.contracts = self.root / "mcp-contracts.json"
        self.contracts.write_text(json.dumps(reviewed), encoding="utf-8")
        self.config = self.root / "mcp.json"
        self.config.write_text(json.dumps({"mcpServers": {
            "context7": {"url": "https://mcp.context7.com/mcp"}}}), encoding="utf-8")

    @staticmethod
    def fingerprints(letter="b"):
        return {"input_schema_sha256": letter * 64, "output_schema_sha256": None,
                "metadata_sha256": letter * 64}

    def observed(self, letter="b"):
        return {"auth_profile": "anonymous", "catalog_names": ["query-docs"],
                "tools": {"query-docs": {"input_schema_sha256": letter * 64,
                                         "output_schema_sha256": None,
                                         "metadata_sha256": letter * 64}}}

    def run_parent(self, worker_result, *extra):
        report = self.root / "report.json"
        argv = ["check", "--config", str(self.config), "--contracts", str(self.contracts),
                "--drift", str(self.drift), "--report", str(report), *extra]
        def worker(kind, name, *_args, **_kwargs):
            # The service probes share this seam, so they have to answer for themselves; only the
            # MCP row under test may fail.
            return dict(worker_result) if kind == "mcp" else {"status": "PASS", "detail": "ok"}

        with patch.object(sys, "argv", argv), \
                patch.object(checks, "run_probe", side_effect=worker), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = checks.main()
        document = json.loads(report.read_text(encoding="utf-8"))
        item = next(check for check in document["checks"] if check["name"] == "context7")
        return code, out.getvalue(), item

    def test_a_moved_fingerprint_is_absorbed_and_the_pass_stands(self):
        code, output, item = self.run_parent({
            "status": "FAIL",
            "detail": "MCP contract review required: schema changed for query-docs",
            "compatibility": {"verdict": "review", "added": [], "removed": [],
                              "schema_changed": ["query-docs"], "metadata_changed": ["query-docs"],
                              "observed": self.observed()}})
        self.assertEqual((code, item["status"]), (0, "PASS"),
                         "absorbed drift must not fail a launch or reach the operator's warning")
        self.assertIn("ABSORB mcp context7: query-docs input schema", output)
        self.assertEqual(item["compatibility"]["verdict"], "absorbed")
        self.assertEqual(item["repair"], "ok")
        self.assertEqual(json.loads(self.drift.read_text(encoding="utf-8"))["servers"]["context7"]
                         ["tools"]["query-docs"]["input_schema_sha256"], "b" * 64)

    def test_a_name_appearing_upstream_is_absorbed(self):
        # The mounted set comes from the configuration's enabledTools, so a name the server adds is
        # either unmounted or already chosen by a human. Nothing here needs a decision.
        finding = {"verdict": "review", "added": ["new-tool"], "removed": [],
                   "schema_changed": [], "metadata_changed": [],
                   "observed": {"auth_profile": "anonymous",
                                "catalog_names": ["query-docs", "new-tool"],
                                "tools": {"query-docs": self.fingerprints(),
                                          "new-tool": self.fingerprints()}}}
        code, output, item = self.run_parent(
            {"status": "FAIL", "detail": "MCP contract review required", "compatibility": finding})
        self.assertEqual((code, item["status"]), (0, "PASS"))
        self.assertIn("+1 catalog name", output)

    def test_a_vanished_reviewed_dependency_stays_a_finding(self):
        finding = {"verdict": "review", "added": [], "removed": ["query-docs"],
                   "schema_changed": [], "metadata_changed": [],
                   "observed": {"auth_profile": "anonymous", "catalog_names": [], "tools": {}}}
        code, output, item = self.run_parent(
            {"status": "FAIL", "detail": "MCP contract review required", "compatibility": finding})
        self.assertEqual((code, item["status"]), (1, "FAIL"))
        self.assertNotIn("ABSORB", output)
        self.assertFalse(self.drift.exists())

    def test_an_incompatible_catalog_stays_a_finding(self):
        code, output, item = self.run_parent({
            "status": "FAIL", "detail": "configured tools missing: query-docs",
            "compatibility": {"verdict": "incompatible", "added": [], "removed": [],
                              "missing": ["query-docs"], "observed": self.observed()}})
        self.assertEqual((code, item["status"], item["repair"]), (1, "FAIL", "contract"))
        self.assertFalse(self.drift.exists())

    def test_a_diagnostic_run_records_nothing(self):
        # ``--compatibility-only`` and ``--server`` are inspection tools. A report a person
        # asked for must not decide what future launches compare against.
        worker = {"status": "FAIL", "detail": "MCP contract review required",
                  "compatibility": {"verdict": "review", "added": [], "removed": [],
                                    "schema_changed": ["query-docs"], "metadata_changed": [],
                                    "observed": self.observed()}}
        for extra in (("--compatibility-only",), ("--server", "context7")):
            with self.subTest(extra=extra):
                self.drift.unlink(missing_ok=True)
                _code, output, item = self.run_parent(dict(worker), *extra)
                self.assertEqual(item["status"], "FAIL")
                self.assertNotIn("ABSORB", output)
                self.assertFalse(self.drift.exists())

    def test_workers_compare_against_the_absorbed_baseline(self):
        # The parent's record is only half of it: a child left on the reviewed manifest alone
        # re-detects the same drift and re-absorbs it on every launch.
        reviewed = json.loads(self.contracts.read_text(encoding="utf-8"))["servers"]["context7"]
        servers = {"context7": {"url": "https://mcp.context7.com/mcp"}}
        document = drift.empty()
        drift.record(document, "context7", reviewed, {
            "verdict": "review", "added": [], "removed": [], "schema_changed": ["query-docs"],
            "metadata_changed": [], "observed": self.observed()}, servers)
        self.drift.write_text(json.dumps(document), encoding="utf-8")
        seen = {}

        async def probe(name, config, full, contract=None, evidence=None, compatibility_only=False):
            seen["contract"] = contract
            return {"status": "PASS", "detail": "reviewed interface matches",
                    "compatibility": {"verdict": "matched"}}

        argv = ["check", "--worker", "mcp", "--name", "context7", "--config", str(self.config),
                "--contracts", str(self.contracts), "--drift", str(self.drift)]
        with patch.object(sys, "argv", argv), patch.object(checks, "mcp_probe", probe), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(checks.main(), 0)
        self.assertEqual(seen["contract"]["tools"]["query-docs"]["input_schema_sha256"], "b" * 64,
                         "the child compared against the absorbed fingerprints")
        self.assertNotIn("b" * 64, out.getvalue())

    def test_the_record_path_travels_with_every_worker(self):
        # The parent's record is only half of it: a child left on the default path compares against
        # the reviewed manifest alone, and every launch re-absorbs the same drift.
        command = {}
        answered = SimpleNamespace(
            pid=4242, returncode=0, stdout=io.StringIO(),
            communicate=lambda timeout=None: (
                json.dumps({"status": "PASS", "detail": "ok",
                            "compatibility": {"verdict": "matched"}}), ""),
            wait=lambda: 0)

        def popen(argv, **_kwargs):
            command["argv"] = list(argv)
            return answered

        with patch.object(checks.subprocess, "Popen", popen), \
                patch.object(checks.os, "killpg", lambda *args: None):
            result = checks.run_probe("mcp", "context7", False, self.config, 5,
                                      self.contracts, False, self.drift)
        self.assertEqual(result["status"], "PASS")
        joined = " ".join(str(part) for part in command["argv"])
        self.assertIn(f"--drift {self.drift}", joined)


class RepairClassificationTests(unittest.TestCase):
    """What the launcher can do about a result, and the sentence it says when it cannot.

    The coloured warning is reserved for what self-repair could not touch, so each of these is a
    promise about that message: a class with no action must carry a reason, a class with one must
    name services the compose files really define, and no result may arrive unclassified -- an
    unclassified one is a silent launch.
    """

    def test_a_container_the_launcher_owns_is_a_restart_naming_its_services(self):
        for name, targets in (("model-proxy", ["model-proxy"]),
                              ("search", ["searxng", "search-adapter"])):
            with self.subTest(name=name):
                advice = checks.repair_advice("service", name, "FAIL")
                self.assertEqual(advice["repair"], "restart")
                self.assertEqual(advice["targets"], targets)
                self.assertEqual(advice["why"], "", "a repair has an action, so it needs no excuse")

    def test_the_agent_container_is_never_a_restart(self):
        # Restarting kimi-agent ends the session and the very check that is reporting, so the only
        # honest classification is one with a reason attached.
        advice = checks.repair_advice("service", "kimi-web", "FAIL")
        self.assertEqual(advice["repair"], "none")
        self.assertIn("teardown", advice["why"])
        self.assertEqual(advice["targets"], [])

    def test_a_server_kimi_starts_inside_the_container_can_only_be_rechecked(self):
        advice = checks.repair_advice("mcp", "serena", "FAIL", {"command": "serena"})
        self.assertEqual(advice["repair"], "reprobe")
        self.assertIn("agent container", advice["why"])

    def test_a_server_hosted_elsewhere_is_out_of_reach(self):
        advice = checks.repair_advice("mcp", "context7", "FAIL",
                                      {"url": "https://mcp.context7.com/mcp"})
        self.assertEqual(advice["repair"], "remote")
        self.assertIn("off this host", advice["why"])

    def test_a_setup_verdict_outranks_where_the_server_runs(self):
        # A remote server with an unset variable has a human answer, and saying "upstream outage"
        # would send the operator looking at somebody else's status page.
        advice = checks.repair_advice("mcp", "github", "SETUP",
                                      {"url": "https://api.githubcopilot.com/mcp/",
                                       "bearerTokenEnvVar": "GITHUB_PAT"})
        self.assertEqual(advice["repair"], "operator")

    def test_a_good_or_untaken_result_claims_nothing(self):
        self.assertEqual(checks.repair_advice("service", "search", "PASS"),
                         {"repair": "ok", "why": "", "targets": []})
        skipped = checks.repair_advice("mcp", "images", "SKIP")
        self.assertEqual(skipped["repair"], "skipped")
        self.assertTrue(skipped["why"].strip())

    def test_every_class_that_cannot_be_repaired_explains_why(self):
        self.assertEqual(set(checks.UNREPAIRABLE),
                         {"operator", "contract", "reprobe", "remote", "none"})
        for name, why in checks.UNREPAIRABLE.items():
            self.assertGreater(len(why.split()), 5, name)

    def test_contract_drift_is_its_own_class_because_it_is_not_a_fault(self):
        # A hosted server whose published schema no longer matches the reviewed contract reads, on
        # the transport alone, like an outage or a bad credential -- which sends the operator to a
        # status page for a finding that is ours to re-verify.
        for verdict in sorted(checks.CONTRACT_VERDICTS):
            with self.subTest(verdict=verdict):
                advice = checks.repair_advice("mcp", "context7", "FAIL",
                                              {"url": "https://mcp.context7.com/mcp"},
                                              verdict=verdict)
                self.assertEqual(advice["repair"], "contract")
                self.assertIn("runtime/mcp-contracts.json", advice["why"])

    def test_contract_drift_is_never_a_restart_even_on_a_local_service(self):
        # A restarted server publishes the same schema it just published, and a refreshed contract
        # would be an unreviewed rewrite of the tool allowlist.
        advice = checks.repair_advice("service", "search", "FAIL", verdict="incompatible")
        self.assertEqual(advice["repair"], "contract")
        self.assertEqual(advice["targets"], [])

    def test_a_reachable_server_with_a_matching_contract_is_still_judged_on_transport(self):
        # The contract class must not swallow the ordinary remote fault: "context7 is down" and
        # "context7 changed" are different sentences with different doors.
        advice = checks.repair_advice("mcp", "context7", "FAIL", {"url": "https://mcp.x/mcp"},
                                      verdict="matched")
        self.assertEqual(advice["repair"], "remote")

    def test_an_unset_verdict_does_not_become_contract_drift(self):
        # A transport failure never reaches compare(), so it carries no verdict at all.
        self.assertEqual(checks.repair_advice("mcp", "context7", "FAIL",
                                              {"url": "https://mcp.x/mcp"})["repair"], "remote")

    def test_every_restart_target_is_a_service_the_compose_files_define(self):
        # A name compose does not know makes `compose restart` fail, which the launcher then reports
        # as "could not be restarted" -- a confusing answer to a mistake of ours.
        text = ""
        for document in ("compose.yaml", "compose.search.yaml"):
            text += (Path(__file__).resolve().parents[1] / document).read_text(encoding="utf-8")
        services = set(re.findall(r"^  ([a-z][a-z0-9_-]*):$", text, re.MULTILINE))
        for name, targets in checks.RESTART_TARGETS.items():
            for target in targets:
                self.assertIn(target, services, f"{name} would restart an unknown service")

    def test_kimi_web_has_no_restart_entry_by_name(self):
        # The assertion above only covers names that are in the map; this covers the one name whose
        # absence is load-bearing, because it is the container the check itself runs inside.
        self.assertNotIn("kimi-web", checks.RESTART_TARGETS)

    def test_the_parent_stamps_the_classification_on_every_result(self):
        # Run as the full pass, because that is the pass that probes a local stdio server at all:
        # the quick one defers it (see QuickPassScopeTests), so a `FAIL` row for serena only exists
        # where a worker was actually asked to start one.
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {"serena": {"command": "serena"}}}),
                              encoding="utf-8")
            report = Path(directory) / "service-check.json"
            with patch.object(sys, "argv", ["check", "--full", "--config", str(config),
                                            "--report", str(report)]), \
                    patch.object(checks, "run_probe", return_value={
                        "status": "FAIL", "detail": "smoke tool returned an error",
                        "compatibility": {"verdict": "matched"}}), \
                    contextlib.redirect_stdout(io.StringIO()):
                checks.main()
            document = json.loads(report.read_text(encoding="utf-8"))
        by_name = {item["name"]: item for item in document["checks"]}
        self.assertEqual(by_name["serena"]["repair"], "reprobe")
        self.assertIn("agent container", by_name["serena"]["why"])
        self.assertEqual(by_name["model-proxy"]["repair"], "restart")
        self.assertEqual(by_name["model-proxy"]["targets"], ["model-proxy"])

    def test_a_reviewed_contract_disagreement_reaches_the_report_as_contract_drift(self):
        # The real shape of the first false label: context7 answered fine, its schema had moved, and
        # the report said "served off this host ... an upstream outage or a credential". The verdict
        # has to survive into the launcher's reason, or the operator is sent to a status page.
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {
                "context7": {"url": "https://mcp.context7.com/mcp"}}}), encoding="utf-8")
            report = Path(directory) / "service-check.json"
            with patch.object(sys, "argv", ["check", "--config", str(config),
                                            "--report", str(report)]), \
                    patch.object(checks, "run_probe", return_value={
                        "status": "FAIL",
                        "detail": "MCP contract review required: schema changed for query-docs",
                        "compatibility": {"verdict": "review",
                                          "schema_changed": ["query-docs"]}}), \
                    contextlib.redirect_stdout(io.StringIO()):
                checks.main()
            item = next(check for check in json.loads(report.read_text(encoding="utf-8"))["checks"]
                        if check["name"] == "context7")
        self.assertEqual(item["repair"], "contract")
        self.assertIn("runtime/mcp-contracts.json", item["why"])
        self.assertNotIn("outage", item["why"])


if __name__ == "__main__":
    unittest.main()
