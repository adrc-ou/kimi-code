#!/usr/bin/env python3
"""Bounded, credential-redacted service/MCP probes, run inside kimi-agent.

Use /opt/serena/bin/python: its pinned environment already contains the MCP SDK.
No model inference, GPU jobs, or arbitrary discovered tool calls are performed.
``--report PATH`` records the same conclusions as JSON for the launcher to keep.
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import json
import logging
import os
import re
import secrets
import signal
import subprocess
import sys
from collections import Counter
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path

if __package__:
    from . import mcp_compatibility as compatibility
    from . import mcp_drift as drift
else:
    import mcp_compatibility as compatibility
    import mcp_drift as drift

CONFIG = Path("/home/agent/.kimi-code/mcp.json")
CONTRACTS = Path(__file__).resolve().parent.parent / "mcp-contracts.json"
#: Absorbed interface drift, on the durable scratch volume: survives a stop, is never committed,
#: and is never staged as policy the way the reviewed manifest is. See tools/mcp_drift.py.
DRIFT = Path("/home/agent/.local/mcp-drift.json")
# One retry, and only for a timeout. See run_probe.
PROBE_ATTEMPTS = 2
SMOKE_CALLS = {
    "chrome-devtools": ("list_pages", {}),
    "serena": ("get_current_config", {}),
    "github": ("get_me", {}),
    "deepwiki": ("read_wiki_structure", {"repoName": "python/cpython"}),
    "context7": (
        "resolve-library-id", {"libraryName": "python", "query": "Python standard library"}
    ),
    "huggingface": (
        "hf_fs", {"operations": [
            {"cmd": "stat", "args": ["hf://models/openai-community/gpt2/README.md"]}
        ]}
    ),
}


#: What the launcher is able to do about a result, and the sentence that says so when the answer is
#: nothing. This is deliberately not a retry policy: :func:`run_probe` already re-runs the one
#: outcome a retry can explain (a timeout, which is indistinguishable from a cold start), and these
#: classes answer the different question of whether there is anything on this host to act on.
#:
#: ``restart`` is the only class with an action, and its tuple names the compose services to
#: restart. ``kimi-web`` is absent from that list because it is served by the agent container --
#: which is the container this check runs inside and the session lives in, so restarting it is not
#: a repair but a teardown. ComfyUI arrives through its module probe, which declares its own
#: restartable services rather than being guessed at from a name.
RESTART_TARGETS = {
    "model-proxy": ("model-proxy",),
    "search": ("searxng", "search-adapter"),
}

#: Compatibility verdicts that mean the reviewed interface contract and what the server publishes
#: have stopped agreeing. This family is harness-owned, and it is the one the launcher must never
#: act on: `docs/mcp-compatibility.md` states that capturing a fingerprint is not approval and that
#: no automatic enrollment exists, so refreshing a reviewed contract from the server's own current
#: output is exactly how an upstream change would silently rewrite this stack's tool allowlist.
#: A restart cannot help either -- the server would publish the same schema it just published.
CONTRACT_VERDICTS = frozenset({"review", "incompatible"})

#: The reasons a result cannot be repaired from the launcher, each paired with the class the
#: summary groups by. Order matters only in that a SETUP verdict outranks a transport fact: a
#: server that needs a key has a human answer whether or not it is also remote.
UNREPAIRABLE = {
    "operator": (
        "needs a value or a decision only you can supply, so there is no service state here for "
        "the launcher to change"
    ),
    "contract": (
        "the reviewed interface contract no longer matches this server, so it needs re-verifying "
        "in runtime/mcp-contracts.json; refreshing a contract from the server's own output is how "
        "an upstream change would rewrite the tool allowlist unreviewed"
    ),
    "reprobe": (
        "Kimi starts this server inside the agent container, so no host-side process owns it; "
        "the launcher can check again, which it has"
    ),
    "remote": (
        "served off this host, so a failure here is an upstream outage or a credential, neither "
        "of which the launcher can act on"
    ),
    "none": "the launcher declares no restart action for this name, so it has nothing it can "
            "safely restart; add it to RESTART_TARGETS only once its health endpoint is known",
}

#: The services this tool probes on every run without ``--server``, before any module adds a
#: ``service_<name>.py`` of its own. Each name must resolve inside :func:`service_probe` -- through
#: the local-tools branch, a probe module, or the health-url map -- and nothing but this constant
#: says so; a name added here without one of those is a KeyError that the worker reports as a
#: quoted key name, which is how the web-search gap was found.
BUILTIN_SERVICES = ("kimi-web", "model-proxy", "search", "local-tools")

#: What the quick pass says about a local server it deliberately did not open. Kimi starts its own
#: stdio servers, so there is no running instance to ask: proving one from the launcher means
#: starting a *second* one, and the two heaviest of them launch a browser and index the workspace
#: with a language server -- the same work the container is doing for the first time at that exact
#: moment. The readiness-window pass therefore limits itself to what needs no new process, and the
#: delayed full pass probes every server against a settled stack and replaces this report.
DEFERRED_DETAIL = "local stdio server started by Kimi; probed by the full pass"
DEFERRED_WHY = (
    "the quick pass deliberately starts no second copy of a server Kimi has already started; the "
    "full pass probes it once the stack has settled, and its result replaces this report"
)


def deferred_in_quick_pass(server) -> bool:
    """Whether one configured server is a local process to be left to the full pass.

    Keyed on the transport rather than on a list of names, so a module that later ships a heavy
    stdio server is covered by the same rule instead of spawning during readiness. A server reached
    over HTTP costs a request and not a process, and stays in both passes: the reviewed-interface
    comparison the launcher is trusted to make before the browser opens is about those servers.

    Called only for the launcher's quick pass. A hand-run `--compatibility-only` reading is an
    operator asking what every server publishes, and nobody is cold-starting anything while it runs.
    """
    return "command" in server


class NeedsSetup(Exception):
    """A reachable server needs operator configuration before it is useful."""


class LanguageServerUnavailable(Exception):
    """Serena answered, but none of the language servers behind its symbol tools are running."""


class MissingConfiguredTools(Exception):
    """A server's public tool catalog no longer satisfies the configured allowlist."""

    def __init__(self, names):
        # Tool names are untrusted server/configuration data; keep diagnostics bounded.
        self.names = sorted(
            name if re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", name) else "<invalid-name>"
            for name in names
        )[:20]


class SearchUnavailable(Exception):
    """The authenticated search path answered without usable results."""


LANGUAGE_SERVER_STATUS = re.compile(r"^Language server status: (.*)$", re.MULTILINE)


class UnconfiguredService(Exception):
    """A probe needs an environment variable the selected stack was never configured to set.

    Only the service and the variable *names* are carried, never their values, for the same reason
    :class:`UnmountedBearerVariable` keeps to the name: this verdict is copied into a report that
    leaves the container.
    """

    def __init__(self, service: str, variables: list[str]) -> None:
        super().__init__(f"{service} is not configured on this stack")
        self.service = service
        self.variables = sorted(set(variables))


class UnmountedBearerVariable(Exception):
    """Kimi will not mount a server whose declared bearer variable is empty.

    Only the variable's name is carried, never its value, so the verdict stays reportable.
    """

    def __init__(self, variable):
        super().__init__(variable)
        self.variable = variable


def unmounted_bearer_variable(config, env):
    """Return the bearer variable that Kimi fails closed on, or ``None`` if there is none.

    Kimi's remote MCP client rejects a server whose ``bearerTokenEnvVar`` names a variable that is
    unset or empty, so that server never reaches a session at all. A probe cannot see this on its
    own: connecting without the header still succeeds against services that accept anonymous calls,
    which is how a server nobody can call gets reported as working.
    """
    variable = config.get("bearerTokenEnvVar")
    if variable and not env.get(variable, "").strip():
        return variable
    return None


def repair_advice(kind, name, status, server=None, declared=(), verdict=""):
    """Classify what the launcher can do about one result, and say why when it can do nothing.

    Computed in the parent, because the parent holds the server definitions and the launcher's own
    service map, while the worker knows only how to ask one question. ``declared`` is the exception:
    a module probe may name the compose services it owns, which keeps that fact inside the module
    rather than in a central map of things this repository does not know about.

    ``verdict`` is the compatibility finding, and it outranks the transport. Classifying on where a
    server happens to run was the first version's mistake: a hosted server whose schema changed is
    not an outage, and telling the operator it might be a credential sends them to the wrong door.

    Every status is classified, including the good ones, so a reader of the report never has to tell
    "not repairable" apart from "not asked".
    """
    if status == "PASS":
        return {"repair": "ok", "why": "", "targets": []}
    if status == "SKIP":
        return {"repair": "skipped", "why": "disabled in the MCP configuration, so nothing was "
                                             "attempted", "targets": []}
    if verdict in CONTRACT_VERDICTS:
        # Ahead of the restart branch on purpose: a contract disagreement on a service the launcher
        # does own is still not a restartable fault.
        return {"repair": "contract", "why": UNREPAIRABLE["contract"], "targets": []}
    if status in ("MANUAL", "SETUP"):
        # The verdict already names the variable or the service; the reason here says only why no
        # amount of restarting would supply it.
        return {"repair": "operator", "why": UNREPAIRABLE["operator"], "targets": []}

    targets = list(declared) or list(RESTART_TARGETS.get(name, ()))
    if targets and kind == "service":
        return {"repair": "restart", "why": "", "targets": targets}
    if kind == "service" and name == "kimi-web":
        return {
            "repair": "none",
            "why": "served by the agent container, which is where this session and this check are "
                   "running: restarting it is a teardown, not a repair",
            "targets": [],
        }
    if kind == "service":
        return {"repair": "none", "why": UNREPAIRABLE["none"], "targets": []}
    if str((server or {}).get("url", "")).startswith(("http://", "https://")):
        return {"repair": "remote", "why": UNREPAIRABLE["remote"], "targets": []}
    return {"repair": "reprobe", "why": UNREPAIRABLE["reprobe"], "targets": []}


def serena_language_server(text):
    """Return Serena's language server status, refusing to report success without one.

    ``get_current_config`` is a successful call whether or not any language server started, so
    the status line inside its text is the only part of it that a symbol tool depends on. The
    status is ``ready``, ``not initialized``, or ``error (<reason>)``; the reason is Serena's own
    exception text, which is never surfaced here.
    """
    match = LANGUAGE_SERVER_STATUS.search(text)
    if match is None:
        raise NeedsSetup("activate a coding project in Serena before symbol tools")
    status = match.group(1).strip()
    if status.startswith("error"):
        raise LanguageServerUnavailable(status)
    if status != "ready":
        raise NeedsSetup(f"Serena language server is {status}")
    return status


def classify_error(error):
    # Async MCP transports wrap tool errors in ExceptionGroup on context exit.
    if isinstance(error, BaseExceptionGroup):
        results = [classify_error(child) for child in error.exceptions]
        if not results:  # an empty group reports no cause, which is a failure, not a setup
            return "FAIL", "MCP transport failed without reporting a cause"
        return next((result for result in results if result[0] == "SETUP"), results[0])
    if isinstance(error, compatibility.CatalogError):
        return "FAIL", (
            "MCP catalog incomplete, malformed or over its limits; compatibility unverified"
        )
    if isinstance(error, compatibility.ContractError):
        return "FAIL", "invalid staged MCP contract; review source contracts and configuration"
    if isinstance(error, LanguageServerUnavailable):
        return "FAIL", (
            "no language server running, so symbol tools are unavailable; check that the image "
            "builds pyright-langserver and that ls_path in runtime/serena-config.yml names it"
        )
    if isinstance(error, MissingConfiguredTools):
        return "FAIL", (
            "configured tools missing from server catalog: " + ", ".join(error.names)
            + "; review the MCP allowlist against the server's current tools"
        )
    if isinstance(error, SearchUnavailable):
        return "FAIL", (
            "authenticated search returned no results; check SearXNG engine errors, "
            "CAPTCHAs and rate limits"
        )
    if isinstance(error, UnmountedBearerVariable):
        return "SETUP", (
            f"reachable, but Kimi will not mount it: bearer variable {error.variable} is unset or "
            "empty, so a session gets no tools from it; give it a value or remove "
            "bearerTokenEnvVar and use the server anonymously"
        )
    if isinstance(error, UnconfiguredService):
        return "SETUP", (
            f"{error.service} is not configured on this stack: "
            + " and ".join(error.variables)
            + " are unset or empty; select the module that sets them, or check this service"
            " without --full"
        )
    if isinstance(error, NeedsSetup):
        return "SETUP", "Serena needs an active coding project; see verification guide"
    status = getattr(getattr(error, "response", None), "status_code", None)
    if isinstance(status, int):
        return "FAIL", f"HTTP {status}; check credentials, rate limits and /mcp"
    return "FAIL", "connection, credentials, schema or tool check failed; see /mcp"


def selected_tools(config, tools):
    names = {tool.name for tool in tools}
    allow = config.get("enabledTools")
    if allow is not None and (missing := set(allow) - names):
        raise MissingConfiguredTools(missing)
    return compatibility.selected_names(config, names)


def bounded_http_client(headers=None, timeout=None, auth=None):
    """Keep a hostile hosted catalog bounded before the SDK buffers or parses JSON/SSE."""
    import httpx
    from mcp.shared._httpx_utils import create_mcp_http_client

    class LimitedStream(httpx.AsyncByteStream):
        def __init__(self, stream):
            self.stream = stream

        async def __aiter__(self):
            size = 0
            async for chunk in self.stream:
                size += len(chunk)
                if size > compatibility.MAX_CATALOG_BYTES:
                    raise compatibility.CatalogError("MCP response byte limit exceeded")
                yield chunk

        async def aclose(self):
            await self.stream.aclose()

    async def limit_response(response):
        encoding = response.headers.get("Content-Encoding", "identity").lower()
        length = response.headers.get("Content-Length")
        if encoding != "identity" or (length and int(length) > compatibility.MAX_CATALOG_BYTES):
            await response.aclose()
            raise compatibility.CatalogError("MCP response encoding or byte limit exceeded")
        response.stream = LimitedStream(response.stream)

    client = create_mcp_http_client(headers=headers, timeout=timeout, auth=auth)
    client.headers["Accept-Encoding"] = "identity"
    client.event_hooks["response"].append(limit_response)
    return client


async def mcp_probe(name, config, full, contract=None, evidence=None, compatibility_only=False):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.sse import sse_client
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamablehttp_client

    # Never print server logs, responses, URLs, headers, or exception messages.
    logging.disable(logging.CRITICAL)
    evidence = evidence if evidence is not None else {}
    unmounted = unmounted_bearer_variable(config, os.environ)
    if unmounted:
        raise UnmountedBearerVariable(unmounted)
    async with AsyncExitStack() as stack:
        if "command" in config:
            errlog = stack.enter_context(open(os.devnull, "w"))
            params = StdioServerParameters(
                command=config["command"], args=config.get("args", []),
                cwd=config.get("cwd", "/workspace"),
                env={**os.environ, **config.get("env", {})},
            )
            streams = await stack.enter_async_context(stdio_client(params, errlog=errlog))
        else:
            headers = dict(config.get("headers", {}))
            token = os.environ.get(config.get("bearerTokenEnvVar", ""), "")
            if token:
                headers["Authorization"] = f"Bearer {token}"
            transport = sse_client if config.get("transport") == "sse" else streamablehttp_client
            streams = await stack.enter_async_context(transport(
                config["url"], headers=headers, httpx_client_factory=bounded_http_client
            ))
        session = await stack.enter_async_context(ClientSession(streams[0], streams[1]))
        await session.initialize()
        catalog = compatibility.Catalog()
        cursor = None
        for _ in range(compatibility.MAX_PAGES):
            page = await session.list_tools(cursor=cursor)
            catalog.add_page(page.tools, page.nextCursor)
            cursor = page.nextCursor
            if not cursor:
                break
        else:
            raise compatibility.CatalogError("tool catalog pagination exceeded limit")
        observed = catalog.snapshot(config)
        result = compatibility.compare(config, contract, observed)
        evidence.update(result["compatibility"])
        if result["status"] != "PASS":
            return result
        names = set(observed["tools"])
        if not names:
            raise ValueError("no usable tools")
        detail = f"MCP initialized; {len(names)} configured tools discovered"
        detail += "; " + result["detail"]
        # A server that answers its own tool calls is not yet one that can do its job: Chromium
        # has to actually start, and Serena's language servers have to have come up. Both are local
        # stdio servers, which the quick pass defers outright (see deferred_in_quick_pass), so in
        # practice this branch is how those two are proven -- in the full pass, against a settled
        # stack. The explicit name test is kept because a hosted server given a recipe later would
        # be worth proving before the browser opens, when proving it costs a request.
        call = SMOKE_CALLS.get(name) if not compatibility_only and (
            full or name in {"chrome-devtools", "serena"}
        ) else None
        if call and call[0] in names:
            tool_result = await session.call_tool(*call)
            if tool_result.isError:
                if name == "serena" and any(
                    "No active project" in getattr(item, "text", "") for item in tool_result.content
                ):
                    raise NeedsSetup("activate a coding project in Serena before symbol tools")
                raise ValueError("smoke tool returned an error")
            if name == "serena":
                # get_current_config answers normally even when no language server ever started,
                # and it is the language servers that every symbol tool depends on.
                detail += "; language server " + serena_language_server(
                    "\n".join(getattr(item, "text", "") for item in tool_result.content)
                )
            if name == "huggingface":
                records = (tool_result.structuredContent or {}).get("results", [])
                if not records or not all(
                    record.get("status") == "success" and record.get("result", {}).get("exists")
                    for record in records
                ):
                    raise ValueError("public Hugging Face fixture not found")
            detail += f"; {call[0]} succeeded"
        elif full and not compatibility_only:
            detail += "; no automatic tool-call recipe (verify in Kimi)"
        result["detail"] = detail
        return result


def service_probe(name, full):
    import urllib.request

    if name == "local-tools":
        import shutil

        for command in ("bash", "git", "rg", "python3", "kimi", "playwright-cli"):
            if not shutil.which(command):
                raise ValueError("required local executable is missing")
        subprocess.run(["playwright-cli", "--version"], check=True, capture_output=True, timeout=10)
        return "shell, Git, ripgrep, Python and Kimi present; Playwright CLI starts"
    probe = Path(__file__).parent / f"service_{name}.py"
    if probe.is_file():
        import runpy
        return runpy.run_path(str(probe))["probe"](full)
    urls = {
        "kimi-web": "http://127.0.0.1:5494/",
        "model-proxy": "http://model-proxy:8080/healthz",
        "search": "http://search-adapter:8080/healthz",
    }
    request = urllib.request.Request(urls[name])
    if name == "search" and full:
        # Both names come from compose.search.yaml, so a stack that did not select web search has
        # neither. Read as a subscript here it raised KeyError, which the worker's blanket handler
        # turned into a verdict quoting the bare key name; unset and blank both mean unconfigured.
        variables = ("KIMI_WEB_SEARCH_BASE_URL", "KIMI_WEB_SEARCH_API_KEY")
        missing = [key for key in variables if not os.environ.get(key, "").strip()]
        if missing:
            raise UnconfiguredService("web search", missing)
        request = urllib.request.Request(
            os.environ[variables[0]],
            data=json.dumps({"text_query": "Python official documentation"}).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {os.environ[variables[1]]}"},
        )
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = response.read(8 * 1024 * 1024)
    if name == "search" and full:
        if not json.loads(payload).get("search_results"):
            raise SearchUnavailable()
        return "authenticated search returned results through SearXNG"
    if name == "search":
        return "adapter HTTP ready; search results checked in full mode"
    if name == "model-proxy":
        # A 200 alone would hide a proxy that has stopped enforcing policy.
        report = json.loads(payload)
        if not report.get("policy_enforced"):
            raise ValueError(f"policy not enforced: {report.get('policy_error', 'unknown')}")
        budgets = sorted(
            {
                counter["context_budget"]
                for counter in (report.get("counters") or {}).values()
                if isinstance(counter.get("context_budget"), int)
            }
        )
        rates = sorted(
            {
                rate["capacity"]
                for rate in (report.get("rates") or {}).values()
                if isinstance(rate.get("capacity"), int)
            }
        )
        summary = (
            f"{len(report.get('lanes', {}))} lanes; "
            f"{report.get('subagent_limit')} subagent permits; "
            f"context budget {'/'.join(map(str, budgets)) or 'none'}; "
            f"rate {len(rates)} counter(s)"
        )
        return "policy enforced (" + summary + ")" + (
            "; upstream inference not tested" if full else ""
        )
    return "HTTP ready"


def run_probe(kind, name, full, config_path, timeout, contracts_path=CONTRACTS,
              compatibility_only=False, drift_path=DRIFT):
    """Run one probe in its own process group, retrying once if it never answers.

    A timeout is the one result that cannot be told apart from a cold start: while the stack comes
    up, the agent container is also starting Chromium, the language servers and the first session,
    and a probe that could not get a child scheduled has not yet shown anything about its server.
    Only that case pays for a second bounded window. A probe that answers with a failure, a bad
    status or an unusable response is reported the moment it speaks.

    ``drift_path`` travels with the child because a worker compares against the reviewed manifest
    *with this host's absorbed drift applied*. Left at its default while the parent reads an
    overridden path, the two disagree and the same drift is re-absorbed on every launch.
    """
    command = [sys.executable, str(Path(__file__).resolve()), "--worker", kind,
               "--name", name, "--config", str(config_path), "--contracts", str(contracts_path),
               "--drift", str(drift_path)]
    if full:
        command.append("--full")
    if compatibility_only:
        command.append("--compatibility-only")

    def failure(detail):
        result = {"status": "FAIL", "detail": detail}
        if kind == "mcp":
            result["compatibility"] = {"verdict": "unverified"}
        return result

    for attempt in range(PROBE_ATTEMPTS):
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, start_new_session=True,
        )
        try:
            output, _ = process.communicate(timeout=timeout)
            if process.returncode:
                return failure("probe process failed; see verification guide")
            result = json.loads(output)
            if not isinstance(result, dict) or result.get("status") not in {
                "PASS", "FAIL", "SETUP"
            } or not isinstance(result.get("detail"), str):
                return failure("invalid probe response")
            if kind == "mcp":
                finding = result.get("compatibility")
                if not isinstance(finding, dict) or finding.get("verdict") not in {
                    "matched", "not_enrolled", "unbaselined", "unverified", "incompatible", "review"
                } or (result["status"] == "PASS" and finding["verdict"] not in {
                    "matched", "not_enrolled"
                }):
                    return failure("invalid MCP compatibility response")
            if attempt:
                result["detail"] += "; retried after a timeout"
            return result
        except subprocess.TimeoutExpired:
            continue
        except (ValueError, TypeError):
            return failure("invalid probe response")
        finally:
            # Also reap browser/language-server descendants left behind by a probe.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            if process.stdout is not None:
                process.stdout.close()
    return failure(
        f"timed out after {timeout}s on each of {PROBE_ATTEMPTS} attempts; "
        "check /mcp and service logs"
    )


def absorb_one(kind, name, result, contracts, servers, document):
    """Absorb one observed interface change into the local record, and stop failing it.

    Returns the sentence for the launch line, or None when this result is not the absorbable kind.
    What falls through is what the basis cannot fix: a tool this stack's allowlist names and the
    server stopped publishing, or a profile that no longer matches the configuration. Both stay
    findings, because in each case the reviewed baseline and reality differ in a way only a person
    can decide the meaning of.

    Takes the kind and name as arguments because a worker's result carries neither -- the parent
    adds them when it files the result, which happens after this point.
    """
    # FAIL for a moved interface, SETUP for a hosted server nobody has ever baselined. Both are
    # this file's bookkeeping, not the stack's health.
    if kind != "mcp" or result.get("status") not in ("FAIL", "SETUP"):
        return None
    detail = result.get("compatibility") or {}
    contract = contracts.get(name)
    if not drift.absorbable(detail, contract):
        return None
    changed = drift.record(document, name, contract, detail, servers)
    result["status"] = "PASS"
    result["detail"] = "reviewed interface matches, apart from drift absorbed on this host"
    detail["verdict"] = "absorbed"
    detail["absorbed"] = changed
    return f"{name}: {changed}"


def write_report(path, mode, results, code, run_id=None, state="complete"):
    """Record what this pass concluded, so the verdict outlives the terminal that printed it.

    The launcher copies this file to the host, which is the only way a result stays readable after
    the stack is down; nobody has to rerun a check to find out what the last launch concluded. The
    detail strings are the redacted ones the probes and classify_error already produce: never a
    response body, a credential, or a path from inside a server's own error text.
    """
    if __package__:
        from .private_file import write_private_json
    else:
        from private_file import write_private_json
    write_private_json(path, {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "mode": mode,
        "run_id": run_id,
        "state": state,
        "exit_code": code,
        "counts": dict(Counter(result["status"] for result in results)),
        "checks": sorted(results, key=lambda result: (result["kind"], result["name"])),
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--contracts", type=Path, default=CONTRACTS)
    parser.add_argument("--drift", type=Path, default=DRIFT,
                        help="where interface drift absorbed on this host is recorded")
    parser.add_argument("--compatibility-only", action="store_true",
                        help="discover MCP interfaces without calling tools or probing services")
    parser.add_argument("--server", help="check only this configured MCP server")
    parser.add_argument("--run-id", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--report", type=Path,
                        help="write a machine-readable summary of this pass to PATH")
    parser.add_argument("--worker", choices=("mcp", "service"), help=argparse.SUPPRESS)
    parser.add_argument("--name", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.full and args.compatibility_only:
        parser.error("--full and --compatibility-only are mutually exclusive")
    run_id = args.run_id or secrets.token_hex(16)
    if args.worker:
        evidence = {"verdict": "unverified"}
        try:
            if args.worker == "mcp":
                servers = compatibility.read_servers(args.config)
                contracts = compatibility.load_manifest(args.contracts, servers)
                # Compare against the reviewed manifest with this host's absorbed drift taking
                # effect, so a parameter that moved upstream is not re-noticed on every launch.
                absorbed = drift.load(Path(args.drift), contracts, servers)
                result = asyncio.run(mcp_probe(
                    args.name, servers[args.name], args.full,
                    drift.applied(contracts.get(args.name), absorbed.get(args.name)),
                    evidence, args.compatibility_only,
                ))
            else:
                detail = service_probe(args.name, args.full)
                result = {"status": "PASS", "detail": detail}
        except (Exception, SystemExit) as error:
            status, detail = classify_error(error)
            result = {"status": status, "detail": detail}
            if args.worker == "mcp":
                result["compatibility"] = evidence
        print(json.dumps(result))
        return 0

    try:
        config = compatibility.read_servers(args.config)
    except compatibility.ContractError as error:
        # parser.error is how this tool already refuses bad input: one line and exit 2, rather
        # than a traceback out of a diagnostic whose whole job is to report cleanly.
        parser.error(str(error))
    if args.server and args.server not in config:
        parser.error("--server must name a configured MCP server")
    mode = "compatibility" if args.compatibility_only else "full" if args.full else "quick"
    if args.report:
        write_report(args.report, mode, [], None, run_id, "pending")
    jobs = [] if args.compatibility_only or args.server else [
        ("service", name) for name in BUILTIN_SERVICES
    ]
    if not args.compatibility_only and not args.server:
        jobs.extend(("service", path.stem.removeprefix("service_"))
                    for path in Path(__file__).parent.glob("service_*.py"))
    print(f"Service check ({mode})", flush=True)
    manual = False
    results = []
    for name, server in config.items():
        if args.server and name != args.server:
            continue
        if not server.get("enabled", True):
            print(f"SKIP  MCP {name}: disabled", flush=True)
            results.append({"kind": "mcp", "name": name, "status": "SKIP",
                            "detail": "server is disabled",
                            **repair_advice("mcp", name, "SKIP"),
                            "compatibility": {"verdict": "skipped"}})
        elif server.get("auth") == "oauth" or name == "nvidia-cuda-docs":
            # Ahead of the deferral below on purpose: an OAuth connection is something no pass will
            # ever test, so the sentence telling the operator to check it in Kimi belongs in the
            # first thing they read rather than 45 seconds later in a log.
            print(f"MANUAL MCP {name}: verify OAuth connection in Kimi /mcp", flush=True)
            manual = True
            results.append({"kind": "mcp", "name": name, "status": "MANUAL",
                            "detail": "OAuth connection is checked in Kimi",
                            **repair_advice("mcp", name, "MANUAL", server),
                            "compatibility": {"verdict": "manual"}})
        elif not args.full and not args.compatibility_only and deferred_in_quick_pass(server):
            # Advice written here rather than asked of repair_advice, because that function's SKIP
            # reason is "disabled in the MCP configuration" -- true of a disabled server, and a
            # false statement about one this pass chose to leave for the settled stack.
            print(f"SKIP  MCP {name}: {DEFERRED_DETAIL}", flush=True)
            results.append({"kind": "mcp", "name": name, "status": "SKIP",
                            "detail": DEFERRED_DETAIL, "repair": "skipped",
                            "why": DEFERRED_WHY,
                            "compatibility": {"verdict": "skipped"}})
        else:
            jobs.append(("mcp", name))
    failed = False
    # Only a launcher pass absorbs. A focused ``--server`` or ``--compatibility-only`` run is a
    # diagnostic, and a diagnostic must not decide what future launches compare against.
    absorb_on = not args.compatibility_only and not args.server
    reviewed: dict = {}
    absorb_document = {"schema_version": drift.SCHEMA_VERSION, "servers": {}}
    absorbed = []
    if absorb_on:
        try:
            reviewed = compatibility.load_manifest(args.contracts, config)
            absorb_document["servers"] = dict(drift.load(Path(args.drift), reviewed, config))
        except compatibility.ContractError:
            # The worker reports a malformed manifest by name; absorbing nothing is the whole of
            # what the parent adds to that, and it must not become a second, louder failure.
            absorb_on = False
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        pending = {
            pool.submit(run_probe, kind, name, args.full, args.config, 60 if args.full else 25,
                        args.contracts, args.compatibility_only, Path(args.drift)):
            (kind, name) for kind, name in jobs
        }
        for future in concurrent.futures.as_completed(pending):
            kind, name = pending[future]
            result = future.result()
            if absorb_on and (note := absorb_one(
                    kind, name, result, reviewed, config, absorb_document)):
                absorbed.append(note)
            status, detail = result["status"], result["detail"]
            failed |= status == "FAIL"
            manual |= status == "SETUP"
            advice = repair_advice(
                kind, name, status, config.get(name) if kind == "mcp" else None,
                verdict=str((result.get("compatibility") or {}).get("verdict", "")),
            )
            result["repair"] = advice["repair"]
            if advice["why"]:
                result["why"] = advice["why"]
            if advice["targets"]:
                result["targets"] = advice["targets"]
            results.append({"kind": kind, "name": name, **result})
            print(f"{status:5} {kind} {name}: {detail}", flush=True)
    if absorbed:
        # Recorded before anything is said about it: a launch that printed the line and then died
        # must not re-absorb the same drift as though it had never been seen.
        drift.save(Path(args.drift), absorb_document)
        for note in sorted(absorbed):
            print(f"ABSORB mcp {note} (recorded in {args.drift})", flush=True)
    verdicts = Counter(
        result.get("compatibility", {}).get("verdict", "unverified")
        for result in results if result["kind"] == "mcp"
    )
    print("Scope: harness MCP config only; project/plugin tools + model routing need Kimi checks.")
    print("Compatibility: "
          + (", ".join(f"{name} {count}" for name, count in sorted(verdicts.items()))
             or "no MCP servers in this pass")
          + ". Scope note, not a result; the action is in the status lines above, and no "
            "contract grants a permission.")
    code = 1 if failed else 2 if manual else 0
    if args.report:
        write_report(args.report, mode, results, code, run_id)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
