"""The host snapshot collector, against a scripted Compose rather than a real one.

Nothing in this file needs Docker, and that is the point: the collector's whole job is to survive a
host that does not answer the way it expects, and the only way to test that is to script the
answers. What is asserted here is the shape of the payload and the shape of the failure -- not the
bytes a particular Compose version prints, which is why ``run`` is injected everywhere rather than
reached for.

Three properties the design rests on, each tested on both sides:

**A gather that half-fails still delivers.** Losing the stack facts must not cost the operator the
session facts they can still see, and the board has to be able to tell the two apart.

**Absence is carried as absence.** No `services` key, not an empty one -- the fold already
distinguishes "compose reported no containers" from "compose did not reply", and an eager collector
would collapse that distinction at the source, which is where it is cheapest to lose.

**The token lives in memory.** The session URL is the one value in this payload that authenticates a
session, and it is the reason the snapshot is written to the container's tmpfs rather than to a
directory that outlives the launch.
"""

import ast
import contextlib
import inspect
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402
import harness_snapshot as snap  # noqa: E402


def completed(stdout="", returncode=0):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


class FakeCompose:
    """A `run` stand-in that answers per subcommand and records every call made."""

    def __init__(self, **answers):
        self.answers = answers
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        joined = " ".join(argv)
        for needle, reply in self.answers.items():
            if needle in joined:
                return reply() if callable(reply) else reply
        return completed()


class ServicesComeFromComposePs(unittest.TestCase):
    def test_one_document_per_line_is_understood(self):
        fake = FakeCompose(**{"ps --format json": completed(
            '{"Service":"kimi-agent","State":"running","Health":"healthy"}\n'
            '{"Service":"model-proxy","State":"running","Health":"starting"}\n')})
        services, problems = snap.compose_services(lambda extra: fake(["compose", *extra]))
        self.assertEqual([s["name"] for s in services], ["kimi-agent", "model-proxy"])
        self.assertEqual(services[1]["health"], "starting")
        self.assertEqual(problems, ())

    def test_an_array_payload_is_understood_too(self):
        fake = FakeCompose(**{"ps --format json": completed(
            json.dumps([{"Service": "searxng", "State": "running"}]))})
        services, _ = snap.compose_services(lambda extra: fake(["compose", *extra]))
        self.assertEqual([s["name"] for s in services], ["searxng"])

    def test_a_failing_ps_reports_rather_than_returning_nothing(self):
        fake = FakeCompose(**{"ps --format json": completed("no such file", returncode=1)})
        services, problems = snap.compose_services(lambda extra: fake(["compose", *extra]))
        self.assertEqual(services, ())
        self.assertTrue(problems, "a compose that failed said nothing about failing")

    def test_a_container_with_no_name_is_not_a_row(self):
        fake = FakeCompose(**{"ps --format json": completed('{"State":"exited"}')})
        services, _ = snap.compose_services(lambda extra: fake(["compose", *extra]))
        self.assertEqual(tuple(services), ())

    def test_unreadable_output_is_a_problem_not_a_silent_empty_stack(self):
        fake = FakeCompose(**{"ps --format json": completed("version: \"3\"\n")})
        services, problems = snap.compose_services(lambda extra: fake(["compose", *extra]))
        self.assertEqual(services, ())
        self.assertTrue(any("unreadable" in p for p in problems), problems)


class SessionFactsComeFromTheBanner(unittest.TestCase):
    """The banner is the only place the session URL exists, and the token stops at the boundary.

    `tools/open_kimi_browser.py` states the rule this class enforces on the collector's behalf: an
    authenticated URL must not be copied into a new log file or diagnostic. The snapshot is written
    into the *agent's* filesystem, so the fragment -- the credential -- does not cross, and the base
    URL, which is what the board's footer actually needs to say where the session is, does.
    """

    BANNER = ("  Local:    http://localhost:5494/#token=abc123DEF\n"
              "  Network:  unavailable\n")

    def session(self, logs=None):
        fake = FakeCompose(**{"logs": completed(self.BANNER if logs is None else logs)})
        return snap.banner_session(lambda extra: fake(["compose", *extra]), ROOT)

    def test_the_ready_line_becomes_a_url_without_its_fragment(self):
        session = self.session()
        self.assertEqual(session["url"], "http://localhost:5494/")
        self.assertIn("platform", session)

    def test_the_token_appears_nowhere_in_the_payload(self):
        # Asserted against the serialised payload rather than one key, because the whole point is
        # that the secret is not merely absent from the field named for it.
        session = self.session()
        blob = json.dumps(session)
        self.assertNotIn("abc123DEF", blob)
        self.assertNotIn("token", blob)

    def test_a_fragment_that_is_not_a_token_is_still_left_behind(self):
        # Deleting `#token=…` by name would ship any *other* fragment instead, and a fragment is
        # where a client-side credential goes precisely so it never reaches a server.
        session = self.session("  Local:    http://localhost:5494/#key=zz9\n")
        self.assertEqual(session["url"], "http://localhost:5494/")
        self.assertNotIn("zz9", json.dumps(session))

    def test_a_board_with_no_banner_gets_no_session_block(self):
        session = self.session("")
        # Empty values are dropped rather than sent as "", so `as_mapping` cannot mistake a missing
        # banner for a session with an empty URL.
        self.assertNotIn("url", session)
        self.assertNotIn("token", session)


class APartialCycleStillDelivers(unittest.TestCase):
    def test_a_losing_compose_still_yields_a_payload_with_the_complaint(self):
        def boom(argv, **kwargs):
            raise OSError("the docker socket is not answering")

        # `collect` lets the failure surface; `cycle` is what swallows it, and swallowing at the
        # wrong layer is how a collector dies mid-launch with nothing on screen to say why.
        with self.assertRaises(OSError):
            snap.collect(["docker", "compose"], Path("/nonexistent"), runner=boom)
        gathered = snap.Gathered(problems=("compose ps did not answer",))
        self.assertEqual(gathered.services, ())
        self.assertTrue(
            gathered.problems, "a cycle that failed silently is the failure to design out")
        payload = gathered.as_payload()
        self.assertIn("problems", payload)
        # And the shape the board's fold expects: no services key at all, not an empty list.
        self.assertNotIn("services", payload)

    def test_a_good_cycle_carries_services_and_no_problems(self):
        fake = FakeCompose(**{
            "ps --format json": completed('{"Service":"kimi-agent","State":"running"}\n'),
            "logs": completed("  Local:    http://localhost:5494/#token=zz\n"),
        })
        gathered = snap.collect(["docker", "compose"], Path("/nonexistent"), runner=fake)
        payload = gathered.as_payload()
        self.assertEqual([s["name"] for s in payload["services"]], ["kimi-agent"])
        self.assertEqual(payload["session"]["url"], "http://localhost:5494/")
        self.assertNotIn("problems", payload)
        # The payload is what gets written into the container, so this is the assertion that
        # matters: not "the token field is empty" but "the token is not in the thing that crosses".
        self.assertNotIn("zz", json.dumps(payload))


class TheLaunchersArgvCrossesIntact(unittest.TestCase):
    """`--` rather than a quoted string, because the harness root is allowed to contain spaces.

    The launcher's own test fixture is named ``harness with spaces``, so a compose prefix that had
    to survive `printf %q` out of bash and `shlex.split` back into Python would be tested against
    exactly the case it breaks on. Words are passed as words here, which needs no quoting to be
    right.
    """

    def parse(self, *argv):
        """Run `main` far enough to capture what it derived, then stop it dead.

        The spy calls `report` on the way out, because that argument is the reason this test exists:
        `main` once passed a name nothing had defined, and the collector would have died on its
        first cycle -- into a log file nobody was reading -- rather than anywhere a test could see
        it.
        """
        captured = {}

        def stop(prefix, runtime_dir, **kwargs):
            captured["prefix"] = list(prefix)
            captured["runtime_dir"] = runtime_dir
            captured["report"] = kwargs.get("report")
            raise SystemExit(0)

        original = snap.cycle
        snap.cycle = stop
        try:
            with self.assertRaises(SystemExit):
                snap.main(list(argv))
        finally:
            snap.cycle = original
        return captured

    def test_the_complainer_main_hands_down_actually_exists(self):
        import io
        import contextlib

        report = self.parse("--runtime-dir", "/run/x", "--once")["report"]
        self.assertTrue(callable(report), "main passed an undefined name as the reporter")
        # And it goes to stderr, which is the stream the launcher redirects into the collector log.
        error, out = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(error), contextlib.redirect_stdout(out):
            report("delivery failed")
        self.assertEqual(error.getvalue().strip(), "delivery failed")
        self.assertEqual(out.getvalue(), "")

    def test_a_root_with_spaces_arrives_as_two_words_not_one(self):
        got = self.parse("--runtime-dir", "/run/x", "--",
                         "docker", "compose", "--env-file", "/harness with spaces/.env",
                         "-f", "/harness with spaces/compose.yaml")
        self.assertEqual(got["prefix"], ["docker", "compose", "--env-file",
                                         "/harness with spaces/.env",
                                         "-f", "/harness with spaces/compose.yaml"])

    def test_the_separator_itself_is_not_part_of_the_command(self):
        got = self.parse("--runtime-dir", "/run/x", "--", "docker", "compose")
        self.assertNotIn("--", got["prefix"])

    def test_nothing_after_the_separator_still_names_a_sane_default(self):
        # `--once` with no compose argv is how a person pokes at it by hand.
        got = self.parse("--runtime-dir", "/run/x", "--once")
        self.assertEqual(got["prefix"], ["docker", "compose"])


class TransportIsOneCallAndAtomic(unittest.TestCase):
    def test_delivery_is_a_single_exec_that_renames_into_place(self):
        fake = FakeCompose()
        snap.deliver(["docker", "compose"], "/tmp/x.json", {"a": 1}, runner=fake)
        self.assertEqual(len(fake.calls), 1, "delivery should cost one compose call")
        argv = fake.calls[0]
        self.assertEqual(argv[:3], ["docker", "compose", "exec"])
        self.assertEqual(argv[-4:-1], ["kimi-agent", "sh", "-c"])
        # `-i` attaches the container's stdin and `-T` stops a TTY being allocated in front of it.
        # Only `-T` -- which every *reading* exec in the launcher correctly uses -- would leave the
        # `cat` below reading a stdin nobody connected, writing an empty file, and exiting zero: a
        # delivery that reports success while delivering nothing.
        self.assertEqual(argv[3:5], ["-i", "-T"],
                         f"the exec must attach stdin without a tty; argv was {argv[:6]}")
        script = argv[-1]
        self.assertIn("mv -f", script,
                      "a snapshot written in place is a snapshot read half-written")
        self.assertIn("umask 077", script)

    def test_the_script_that_runs_is_the_script_that_was_built(self):
        """Guards a literal `sh -c "script"` in argv, which only a real shell would catch."""
        fake = FakeCompose()
        snap.deliver(["docker", "compose"], "/tmp/x.json", {"a": 1}, runner=fake)
        argv = fake.calls[0]
        self.assertNotIn("script", argv,
                         "the command string was passed as a word, not as the script")
        self.assertTrue(argv[-1].startswith("umask 077"), argv[-1][:40])

    def test_a_failed_delivery_is_reported(self):
        fake = FakeCompose(**{"exec": completed("nope", returncode=1)})
        self.assertFalse(snap.deliver(["dc"], "/tmp/x.json", {}, runner=fake))

    def test_a_request_file_that_is_not_there_drains_to_nothing(self):
        # The agent's scratch directory is shared with the board's channel, and it is deleted
        # routinely at the end of a launch. A first cycle with no file yet -- or after an `rm` --
        # has to be an empty drain, not a stack trace that ends the collector.
        fake = FakeCompose(**{"cat": completed("", returncode=1)})
        self.assertEqual(snap.drain_requests(["dc"], "/tmp/gone.jsonl", runner=fake), [])

    def test_draining_clears_the_file_in_the_same_call(self):
        fake = FakeCompose(**{"exec": completed(
            json.dumps({"action": "keepawake", "id": "1"}) + "\nnot json\n")})
        out = snap.drain_requests(["dc"], "/tmp/r.jsonl", runner=fake)
        self.assertEqual([entry["action"] for entry in out], ["keepawake"])
        self.assertIn(": >", fake.calls[0][-1],
                      "a drain that does not clear replays the action every cycle")


class TheDefaultRunnerIsTheOneProductionUses(unittest.TestCase):
    """Every other test injects a runner of its own, and every one of them takes `**kwargs`.

    A stand-in that forgives any keyword cannot fail on a keyword the real `run()` does not accept,
    which is exactly how `deliver()` came to pass `input=` to a `run(argv, timeout)` for a whole
    shipped revision: the defect sat in the seam between two functions of this module, and each half
    was tested against something more tolerant than the other. These call the module's own default
    runner with only `subprocess.run` stubbed, so the seam is the thing under test.
    """

    def test_the_default_runner_accepts_what_this_module_passes_to_a_runner(self):
        """Structural, because enumerating the keywords here would just restate the bug.

        Reads this file's own `runner(...)` calls and asks the real signature about every keyword it
        finds, so the next keyword added at a call site is checked against `run` by the next run of
        this test rather than by the next launch.
        """
        tree = ast.parse(Path(snap.__file__).read_text(encoding="utf-8"))
        passed = {kw.arg for node in ast.walk(tree) if isinstance(node, ast.Call)
                  if isinstance(node.func, ast.Name) and node.func.id == "runner"
                  for kw in node.keywords if kw.arg}
        self.assertTrue(passed, "no runner() call found; this test would be vacuous")
        accepted = set(inspect.signature(snap.run).parameters)
        self.assertEqual(passed - accepted, set(),
                         f"the module passes {sorted(passed - accepted)} to a runner that "
                         f"`run()` does not accept -- every fake in this file would forgive it")

    def test_delivery_hands_the_snapshot_to_stdin_of_the_real_command(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("subprocess.run") as seen:
            seen.return_value = completed()
            target = Path(tmp) / "harness-snapshot.json"
            ok = snap.deliver(["docker", "compose"], str(target), {"services": []})
            argv = seen.call_args.args[0]
            kwargs = seen.call_args.kwargs
            # Asserted inside the block: after it, the directory is gone and "nothing was written"
            # would be true of a test whose subject had written the file before deletion.
            self.assertFalse(target.exists(), "the write ran on this host, not through compose")
        self.assertTrue(ok, "a successful write was reported as a failure")
        self.assertEqual(json.loads(kwargs["input"]), {"services": []},
                         "the payload never reached the command's stdin")
        self.assertIs(kwargs["text"], True, "a str payload to a byte-mode pipe is a TypeError")
        self.assertIn(str(target), argv[-1], "the write targeted somewhere other than the path")

    def test_a_read_call_writes_nothing_to_stdin(self):
        """`drain_requests` asks for output; feeding it stdin would be a second, odd contract.

        Asserted as `None` rather than absent, because `run()` forwards one parameter to
        `subprocess.run` unconditionally and `input=None` is exactly how the standard library spells
        "no data" -- the distinction that matters is that no bytes are written, not which of the two
        spellings the call site happens to use.
        """
        with tempfile.TemporaryDirectory() as tmp, mock.patch("subprocess.run") as seen:
            seen.return_value = completed("{}\n")
            snap.drain_requests(["docker", "compose"], str(Path(tmp) / "requests.jsonl"))
        kwargs = seen.call_args.kwargs
        self.assertIsNone(kwargs.get("input"), "the drain wrote to the command it was reading from")

    def test_a_cycle_with_the_default_runner_delivers(self):
        """The whole path, because the bug was only visible when nothing was injected."""
        with mock.patch("subprocess.run") as seen:
            seen.return_value = completed(
                '{"Service":"kimi-agent","State":"running","Health":"healthy"}\n')
            with tempfile.TemporaryDirectory() as tmp:
                report = snap.cycle(["docker", "compose"], Path(tmp))
        self.assertIs(report["delivered"], True, "a cycle on the real runner delivered nothing")
        writes = [c for c in seen.call_args_list if "sh" in " ".join(c.args[0])]
        self.assertTrue(any("mv -f" in c.args[0][-1] for c in writes),
                        "no delivery call among the writes")


class ActionsAreRefusedNotInvented(unittest.TestCase):
    def test_an_unknown_action_is_refused(self):
        result = snap.execute({"action": "rm_rf", "id": "x"}, ["dc"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "unknown action")

    def test_a_known_action_reports_that_it_was_not_done(self):
        """No fake success.

        The collector has no handle on the launcher's module supervisors yet, so the honest answer
        is that the action was received and not performed -- and the board shows that sentence in
        the panel that asked, plus an alarm so it survives closing the panel. An `ok: true` here
        would be a completed restart that never happened, which is the one thing worth breaking a
        feature over.
        """
        result = snap.execute({"action": "module_restart", "id": "x"}, ["dc"])
        self.assertFalse(result["ok"])
        self.assertIn("not wired", result["error"])

    def test_the_refusal_is_carried_under_the_id_that_asked(self):
        """Without the id the board cannot tell this answer from the one it showed a minute ago."""
        result = snap.execute({"action": "keepawake", "id": "0009"}, ["dc"])
        self.assertEqual(result["id"], "0009")


class LogsAreFetchedForAServiceTheHostSaw(unittest.TestCase):
    """`logs` is the one allowed action this process can genuinely carry out, so it is checked hard.

    The service name is the only argument the container controls on this path, and the collector
    runs with the operator's privileges on their host: naming a service that is not in the stack has
    to cost a refusal, not a read of something the board never showed.
    """

    def fake(self, stdout="pulling image\nready\n", returncode=0):
        return FakeCompose(**{"logs --no-log-prefix": completed(stdout, returncode)})

    def run_logs(self, service, fake=None, known=("kimi-agent",)):
        fake = fake or self.fake()
        out = snap.execute({"action": "logs", "id": "0001", "service": service}, ["dc"],
                           services=known, runner=fake)
        return out, fake

    def test_a_service_in_the_stack_comes_back_with_its_tail(self):
        out, fake = self.run_logs("kimi-agent")
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["lines"], ["pulling image", "ready"])
        self.assertEqual(out["service"], "kimi-agent")
        argv = [call for call in fake.calls if "logs --no-log-prefix" in " ".join(call)][-1]
        self.assertEqual(argv[-1], "kimi-agent", "the tail was fetched for some other container")

    def test_a_service_the_host_never_reported_is_refused(self):
        fake = self.fake()
        out, _ = self.run_logs("/etc/shadow", fake=fake)
        self.assertFalse(out["ok"])
        self.assertIn("not a service in this stack", out["error"])
        self.assertFalse(any("logs --no-log-prefix" in " ".join(call) for call in fake.calls),
                         "the refusal still read the container it was asked about")

    def test_a_request_that_named_nothing_is_refused_rather_than_defaulted(self):
        # Guessing `kimi-agent` would answer a question nobody asked, and the panel would attribute
        # the agent's log to a service the operator picked.
        out, fake = self.run_logs("")
        self.assertFalse(out["ok"])
        self.assertEqual(out["error"], "no service named")
        self.assertEqual(fake.calls, [])

    def test_a_log_command_that_failed_says_so_instead_of_showing_an_empty_log(self):
        out, _ = self.run_logs("kimi-agent", fake=self.fake("boom", returncode=1))
        self.assertFalse(out["ok"])
        self.assertIn("exited 1", out["error"])

    def test_the_tail_is_bounded_by_the_window_the_collector_declares(self):
        out, _ = self.run_logs("kimi-agent", fake=self.fake("\n".join(str(n) for n in range(400))))
        self.assertEqual(len(out["lines"]), snap.LOG_TAIL)
        self.assertEqual(out["lines"][-1], "399",
                         "the window kept the oldest lines, not the newest")

    def test_execute_refuses_a_log_request_when_the_host_listed_no_services(self):
        out = snap.execute({"action": "logs", "id": "1", "service": "kimi-agent"}, ["dc"],
                           runner=self.fake())
        self.assertFalse(out["ok"])


class TheLauncherWarmUpAnswersOneQuestion(unittest.TestCase):
    """`--once` says whether the container *received* the snapshot, not whether a cycle ran.

    `start.sh` runs one synchronous cycle before it hands the terminal to the board, so the first
    frame has container facts in it instead of opening with an alarm about the board's own sight.
    That only works if the launcher can tell success from failure, and every cycle "succeeds" by
    this module's own rule -- a complaint is recorded and the loop continues, because a collector
    that dies on a hiccup leaves a frozen STACK card with no reason on screen. So the exit status
    carries the one thing the launcher needs and nothing else.
    """

    #: The launcher's real shape: this program's options, then `--`, then the compose argv verbatim.
    #: The tail is not decoration. An earlier version of these tests passed `--once` with no tail at
    #: all, so the compose prefix fell back to its default and the whole separator question went
    #: untested -- which is precisely how start.sh came to append `--once` on docker's side of the
    #: line and ship a warm-up that could only ever fail. A root with spaces is in here for the same
    #: reason it is in the launcher's own fixture: nothing may re-split these words.
    COMPOSE_TAIL = ["--", "docker", "compose", "--env-file", "/harness with spaces/.env",
                    "-f", "/harness with spaces/compose.yaml"]

    def working(self, argv, **kwargs):
        joined = " ".join(argv)
        if "ps --format json" in joined:
            return completed('{"Service":"kimi-agent","State":"running","Health":"healthy"}\n')
        return completed("  Local:    http://127.0.0.1:5494/\n")

    def refusing(self, argv, **kwargs):
        return completed("no such service", returncode=17)

    def exit_status(self, runner, where, tail=None):
        import io
        argv = ["--runtime-dir", str(where), "--once", *(tail if tail is not None
                                                       else self.COMPOSE_TAIL)]
        with contextlib.redirect_stderr(io.StringIO()):
            return snap.main(argv, runner=runner)

    def test_a_delivered_warm_up_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.exit_status(self.working, tmp), 0)

    def test_the_compose_argv_crosses_the_separator_intact(self):
        """The prefix docker is called with is the launcher's words, in order, minus the `--`.

        `--once` sitting on the wrong side of the separator produced `unknown flag: --once` from
        docker, exit 1, every launch -- and this assertion is what makes that ordering a tested
        property instead of something only a real host discovers.
        """
        seen = []

        def spy(argv, **kwargs):
            seen.append(list(argv))
            return self.working(argv, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.exit_status(spy, tmp), 0, "the warm-up did not report success")
        write = [c for c in seen if any("mv -f" in word for word in c)]
        self.assertTrue(write, "no delivery call was made at all")
        prefix = write[0][:write[0].index("exec")]
        self.assertEqual(prefix, ["docker", "compose", "--env-file", "/harness with spaces/.env",
                                 "-f", "/harness with spaces/compose.yaml"])
        self.assertNotIn("--once", prefix, "this program's flag was handed to docker")
        self.assertNotIn("--", prefix, "the separator leaked into the compose argv")

    def test_a_flag_on_dockers_side_of_the_separator_is_refused_by_name(self):
        """Better to stop at startup than to let docker answer once per cycle forever.

        Asserted as a `SystemExit` of 2 because that is what argparse does and what the launcher
        sees: start.sh only ever runs this as a process, and its message -- naming the flag and the
        separator -- is the whole value of the check.
        """
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            snap.main(["--runtime-dir", "/run/x", "--", "docker", "compose", "--once"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("--once", err.getvalue())
        self.assertIn("separator", err.getvalue())

    def test_the_guard_covers_every_option_the_parser_declares(self):
        """A new option must join `OWNED_FLAGS`, or this check silently guards a subset."""
        declared = {opt for action in snap.build_parser()._actions  # noqa: SLF001
                    for opt in action.option_strings if opt.startswith("--")}
        declared.discard("--help")
        self.assertEqual(declared, set(snap.OWNED_FLAGS))

    def test_a_warm_up_the_container_never_received_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.exit_status(self.refusing, tmp), 1,
                             "the launcher could not tell that nothing arrived")

    def test_the_payload_carries_the_delivery_either_way(self):
        # The board never reads this key and the fold ignores unknown ones; it exists so the process
        # return value has something true to be derived from.
        with tempfile.TemporaryDirectory() as tmp:
            delivered = snap.cycle(["dc"], Path(tmp), runner=self.working)
            self.assertIs(delivered["delivered"], True)
            lost = snap.cycle(["dc"], Path(tmp), runner=self.refusing)
            self.assertIs(lost["delivered"], False)

    def test_a_cycle_that_raises_still_exits_as_a_failed_warm_up(self):
        def boom(argv, **kwargs):
            raise OSError("docker socket gone")
        # `cycle` returns {} on any exception, and a missing key must not read as "delivered".
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.exit_status(boom, tmp), 1)


class AWholeCycle(unittest.TestCase):
    """`cycle` is the unit the launcher loops on, tested with no Docker and no sleep."""

    def test_a_good_cycle_gathers_delivers_and_returns_the_payload(self):
        fake = FakeCompose(**{
            "ps --format json": completed('{"Service":"kimi-agent","State":"running"}\n'),
            "logs": completed("  Local:    http://localhost:5494/#token=zz\n"),
        })
        sent = []

        def spy(argv, **kwargs):
            # Only the write call: the drain is an `exec` too, and counting it would make this
            # assert that the cycle does one compose call per *kind* of work rather than one
            # delivery.
            if kwargs.get("input"):
                sent.append(kwargs["input"])
            return fake(argv, **kwargs)

        payload = snap.cycle(["dc"], Path("/nonexistent"), runner=spy)
        self.assertEqual([s["name"] for s in payload["services"]], ["kimi-agent"])
        self.assertEqual(len(sent), 1, "the snapshot should be handed over exactly once per cycle")
        self.assertIn("kimi-agent", sent[0])


    def test_an_answered_request_reaches_the_payload_the_board_reads(self):
        """The outbound half, end to end: a drained request is answered and its answer is delivered.

        The three compose calls that matter -- the drain, the log fetch, the snapshot write -- all
        arrive as `exec`, so the fake tells them apart the way the real host does: by what they ask
        for. What the payload ends up carrying is the only contract the board codes against.
        """
        asked = json.dumps({"action": "logs", "id": "0002", "service": "kimi-agent"})

        def answer(argv, **kwargs):
            joined = " ".join(argv)
            if "--tail 200" in joined:                      # the ready banner, unchanged
                return completed("  Local:    http://localhost:5494/#token=zz\n")
            if "--tail" in joined and "--200" not in joined and "logs" in joined:
                return completed("container is up\n")
            if "cat" in joined:                             # the drain
                return completed(asked + "\n")
            if "ps --format json" in joined:
                return completed('{"Service":"kimi-agent","State":"running"}\n')
            return completed()

        payload = snap.cycle(["dc"], Path("/nonexistent"), runner=answer)
        actions = payload.get("actions")
        self.assertIsNotNone(actions, "an answered request vanished before the board could see it")
        self.assertEqual([(a["id"], a["action"], a["ok"]) for a in actions],
                         [("0002", "logs", True)])
        self.assertEqual(actions[0]["lines"], ["container is up"])

    def test_a_cycle_with_nothing_asked_carries_no_answers(self):
        """An absent key, not an empty list: the board keeps the answer a panel is showing."""
        fake = FakeCompose(**{"ps --format json": completed(
            '{"Service":"kimi-agent","State":"running"}\n')})
        payload = snap.cycle(["dc"], Path("/nonexistent"), runner=fake)
        self.assertNotIn("actions", payload)

    def test_a_cycle_reports_why_the_delivery_failed_and_not_just_that_it_did(self):
        """Three different failures need three different fixes, so the reason is the payload.

        A bare `delivery failed` was the whole complaint while `run()` already held the command's
        stderr, which meant a host that has Docker -- the only place this can fail at all -- could
        not be diagnosed from its own log.
        """
        fake = FakeCompose(**{"exec": completed(
            'service "kimi-agent" is not running', returncode=1)})
        complaints = []
        payload = snap.cycle(["dc"], Path("/nonexistent"), runner=fake, report=complaints.append)
        self.assertIs(payload["delivered"], False)
        joined = " | ".join(complaints)
        self.assertIn("exit 1", joined, "the status the command exited with was thrown away")
        self.assertIn("is not running", joined, "the command's own words were thrown away")
        self.assertIn("stale stack facts", joined, "the consequence was never stated")


class AFailedDeliverySaysWhy(unittest.TestCase):
    """`run()` captures the command's output, so the caller has no right to discard it.

    Each case here is a distinct answer the operator can act on, and all four used to print one
    identical sentence once per cycle forever.
    """

    def complaints(self, runner) -> str:
        out: list[str] = []
        snap.deliver(["dc"], "/x/y.json", {"a": 1}, runner=runner, report=out.append)
        return " | ".join(out)

    def test_a_nonzero_exit_carries_its_status_and_the_last_line(self):
        reason = self.complaints(lambda argv, **kw: completed(
            "no such service: kimi-agent", returncode=17))
        self.assertIn("exit 17", reason)
        self.assertIn("no such service", reason)

    def test_a_missing_docker_is_named_as_such(self):
        def missing(argv, **kwargs):
            raise FileNotFoundError(2, "No such file or directory", argv[0])

        joined = self.complaints(missing)
        self.assertIn("not on this PATH", joined)
        self.assertIn("dc", joined, "the report did not say which command was absent")

    def test_a_timeout_is_not_reported_as_a_refusal(self):
        """`exec` never returning means the daemon is wedged, not that the container objected."""
        def hang(argv, **kwargs):
            raise subprocess.TimeoutExpired(cmd=["dc"], timeout=8.0)

        self.assertIn("timed out", self.complaints(hang))

    def test_a_successful_delivery_says_nothing(self):
        """The other half: a report that also fires on success is a log nobody reads."""
        self.assertEqual(self.complaints(lambda argv, **kw: completed()), "")

    def test_trailing_progress_noise_does_not_swallow_the_message(self):
        """Compose's output ends in blank progress lines, so the last line is not the message."""
        self.assertIn("service refused", self.complaints(
            lambda argv, **kw: completed("service refused\n\n   \n", returncode=1)))

    def test_output_that_says_nothing_says_that(self):
        self.assertIn("wrote nothing", self.complaints(
            lambda argv, **kw: completed("", returncode=1)))

    def test_the_report_is_bounded(self):
        reason = self.complaints(lambda argv, **kw: completed("x" * 5000, returncode=1))
        self.assertLess(len(reason), 400, f"the report was {len(reason)} characters")

    def test_a_cycle_that_throws_is_a_complaint_not_a_dead_collector(self):
        def explode(argv, **kwargs):
            raise RuntimeError("the daemon hung")

        complaints = []
        payload = snap.cycle(["dc"], Path("/nonexistent"), runner=explode, report=complaints.append)
        self.assertEqual(payload, {})
        self.assertTrue(any("RuntimeError" in line for line in complaints), complaints)

    def test_requests_are_answered_in_the_same_cycle_that_reads_them(self):
        fake = FakeCompose(**{
            "ps --format json": completed('{"Service":"kimi-agent","State":"running"}\n'),
            "cat \"/tmp": completed(json.dumps({"action": "keepawake", "id": "7"}) + "\n"),
        })
        payload = snap.cycle(["dc"], Path("/nonexistent"), runner=fake)
        self.assertEqual(len(payload.get("actions", [])), 1)
        self.assertFalse(payload["actions"][0]["ok"],
                         "an action nobody performed must not be reported as performed")


if __name__ == "__main__":
    unittest.main()
