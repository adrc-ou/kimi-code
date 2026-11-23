#!/usr/bin/env python3
"""In-network probe: read the proxy's two operator endpoints and write one report the host can read.

Run inside the compose network, the same way the service check already runs (``compose exec -T
kimi-agent python3 ... --report /tmp/x.json`` and then ``cp`` out), because the proxy is not
published to the host and ``tools/compose_hygiene.py`` keeps it that way. This file is staged into
``/opt/kimi-runtime/tools`` alongside ``check_services.py``.

Two endpoints, one report: ``/healthz`` for what is in force and ``/inflight`` for what is being
served under it. They stay separate on the wire -- a healthcheck has no use for a per-request table
-- and are folded together here so the board has one file to watch rather than two to reconcile.

It deliberately reports rather than interprets: the proxy's ``/healthz`` is the authority on what is
in force, including the enforcement counters and the eviction statistics the board shows, so the
payload is copied through with its names intact. Translating it here would put a second copy of the
policy vocabulary in the harness, and a translation layer is where a stale field hides.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = os.environ.get("HARNESS_PROXY_STATS_URL", "http://model-proxy:8080/healthz")
TIMEOUT_SECONDS = 2.0

#: What the board needs from /healthz, by name. A missing key is a finding, not a default: a widget
#: that quietly shows zero because the proxy renamed a counter is the kind of wrong number nobody
#: notices until it matters (M26).
WANTED = (
    "status", "policy_enforced", "agent_lane", "subagent_limit", "providers", "lanes",
    "stats", "image_eviction", "recovery", "engines", "counters", "usage_reporting_supported",
)


def fetch(url: str = DEFAULT_URL, token: str = "") -> dict:
    """GET the endpoint. The token is optional: /healthz is unauthenticated by design."""
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        body = response.read()
    parsed = json.loads(body)
    if not isinstance(parsed, dict):
        raise ValueError(f"{url} returned {type(parsed).__name__}, expected an object")
    return parsed


def inflight_url(stats_url: str) -> str:
    """The in-flight endpoint beside the one holding policy.

    Derived rather than configured: the two live on the same origin, and a second URL to set
    correctly is a second way for a poll to start reading a different proxy than the board's
    counters came from.
    """
    return urllib.parse.urljoin(stats_url, "/inflight")


def attach_inflight(report: dict, url: str, token: str) -> dict:
    """Fold the per-request table into the report, without letting it cost the rest of the poll.

    A failed in-flight read is recorded and the policy counters survive: the board can still say
    how full the pool is when it cannot say which requests are in it, and blanking the whole
    report to be consistent about it would hide a working stack behind a partial failure.
    """
    try:
        report["inflight"] = fetch(url, token)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        report["inflight"] = {"error": f"{type(exc).__name__}: {exc}"}
    return report


def project(payload: dict) -> dict:
    """Keep the fields the board reads, and record which ones were not there."""
    report: dict = {}
    missing: list[str] = []
    for key in WANTED:
        if key in payload:
            report[key] = payload[key]
        else:
            missing.append(key)
    # 503 is how the proxy reports policy drift, and drift is exactly what the operator needs to see
    # on the board rather than have swallowed as a failed poll.
    report["policy_error"] = payload.get("policy_error", "")
    report["missing"] = missing
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="proxy_stats.py")
    ap.add_argument("--report", required=True, help="path to write, inside the container")
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--token-env", default="", help="name of an env var holding the session token")
    args = ap.parse_args(argv)
    token = os.environ.get(args.token_env, "") if args.token_env else ""

    try:
        payload = fetch(args.url, token)
        report = project(payload)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        # Written as a report rather than as a nonzero exit with nothing behind it: the board needs
        # to distinguish "the proxy refused" from "the probe never ran", and an empty file cannot.
        report = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "missing": list(WANTED)}
    else:
        report["ok"] = True
        attach_inflight(report, inflight_url(args.url), token)

    target = args.report
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(report, handle)
    os.chmod(target, 0o600)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
