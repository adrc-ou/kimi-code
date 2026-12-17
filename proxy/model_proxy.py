#!/usr/bin/env python3
"""Strict OpenAI-compatible provider-policy proxy.

The enforcement envelope is not configured here. It is resolved at launch from the model
definitions in ``./models`` and the provider rules in ``./providers``, written to
``model-policy.json``, and mounted into this container. This module reads that plan and
refuses traffic it cannot fit inside it, which is why no model window, context percentage,
or provider name appears below.

A plan carries three counter families, and each counter becomes one live object:

* ``context`` - worst-case in-flight tokens for one subject. Admission compares the sum of
  live reservations with the provider's aggregate budget, and a single request at or above
  the provider's exclusivity threshold runs alone. A fair-use rule such as "all concurrent
  requests combined stay inside 35% of the context window" lives here.
* ``count`` - a plain concurrency ceiling on a model, credential, or provider subject.
* ``rate`` - a rolling-window budget in one metered unit. ``RateLedger`` books each request's
  full expected charge in that unit before it starts and settles it against measured usage, so
  the proxy paces itself instead of waiting to be rejected with HTTP 429.

A request holds a slot in every counter its lane names. Counters are always taken in
sorted counter-id order, so no two requests can pick them up in opposite orders and
deadlock. Execution permits are released and rate bookings settled before a backoff sleep,
so waiting on a provider never holds an execution permit. Dispatched attempts whose
usage is unknown retain a conservative rate charge rather than being refunded.

Both the plan and the rendered Kimi configuration that plan was compiled into are re-read
on the request path: drift stops the affected traffic instead of being served under stale
assumptions.

The proxy also keeps an archive of the prompts it forwards. Every new user prompt becomes one
file under a host-visible directory, plus one stdout line pointing at it, and the directory is
emptied when the container stops. See ``log_prompt``.

Everything the proxy records goes to two places at once. A rotating file under ``LOG_DIR``
carries every event with its full detail - the upstream status, the error body, the quota
headers, and an id shared by every line of one client request - while stdout carries only the
terse line for the events named in ``LIVE_EVENTS``, which is what reaches the terminal the
stack was launched from. The file is the superset, so nothing is lost by the filtered view;
see ``event`` and ``setup_logging``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import shutil
import sys
import time
import tomllib
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Iterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parsedate_to_datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

#: The local-engine vocabulary lives beside this file rather than inside it, because the launcher
#: and the engine worker have to speak the same words and neither can import this module: this file
#: pulls aiohttp at module scope, and the host tools must not gain it. In the image this file is
#: ``/app/model_proxy.py``, so the sibling resolves through ``sys.path[0]``; loaded by path from a
#: test it does not, so the containing directory is named explicitly.
_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from aiohttp import (
    ClientConnectionError,
    ClientError,
    ClientPayloadError,
    ClientResponseError,
    ClientSession,
    ClientTimeout,
    web,
)

from local_engine_contract import (  # noqa: E402
    LOCAL_METADATA_BYTES,
    PLAN_SCHEMA_VERSION,
    PLAN_SCHEMA_VERSION_LOCAL,
    STALE_LOCAL_PLAN_SCHEMAS,
    SUPPORTED_PLAN_SCHEMAS,
    partition_for_status,
    FailureClass as EngineFailureClass,
    Outcome,
    is_usable_completion,
    partition_for_outcome,
)

RATE_WINDOW_SECONDS = 60.0

#: Units a rate ledger may meter, mirroring the plan's ``unit`` field.
LEDGER_UNITS = frozenset({"output_tokens", "input_tokens", "total_tokens", "requests"})


def secret(file_variable: str, value_variable: str, *, min_length: int = 32) -> str:
    path = os.environ.get(file_variable, "")
    value = (
        Path(path).read_text(encoding="utf-8")
        if path
        else os.environ.get(value_variable, "")
    ).strip()
    if len(value) < min_length:
        raise RuntimeError(
            f"{file_variable} must reference a secret of at least {min_length} characters"
        )
    return value


#: The plan schema versions this proxy accepts are imported from ``local_engine_contract`` rather
#: than restated here, because the launcher that writes the plan, the proxy that serves it and the
#: smoke tool that attests an engine all read the same numbers from the same file. What a plan
#: carrying managed local engines must additionally contain is checked at load in ``load_plan``.

#: The one session every lane shares. A bare string works — a misspelled read raises KeyError
#: just as it would on any dict — but aiohttp warns on every start about the untyped state, and
#: an AppKey carries the value type, so the session is named and typed in one place.
CLIENT: web.AppKey[ClientSession] = web.AppKey("client", ClientSession)

# Preparation never holds an execution permit. Both endpoints return small JSON objects;
# their independent deadline and byte bound keep a failed local engine from blocking a lane.
LOCAL_PREPARATION_TIMEOUT = 30.0
#: How long a local generation may hold an execution slot while producing nothing the model
#: actually made. Measured on generated content rather than bytes on the wire: an engine wedged
#: inside a Metal call keeps emitting SSE keepalives, and a timeout that resets on those converts a
#: permanently stuck worker into an indefinitely healthy one - the failure this addresses. Zero
#: disables the lease, which is the default until native measurement picks a real number.
LOCAL_PROGRESS_LEASE_SECONDS = float(
    os.environ.get("MODEL_PROXY_LOCAL_PROGRESS_LEASE_SECONDS", "0")
)

#: How many times one client request may reach a local engine before the answer is called terminal
#: rather than retried. This bounds the case the recovery tracker cannot: a worker that hangs
#: before producing any header looks exactly like a network blip. Zero leaves the loop unbounded.
LOCAL_DISPATCH_ATTEMPTS = int(os.environ.get("MODEL_PROXY_LOCAL_DISPATCH_ATTEMPTS", "0"))

#: How many lease expiries or header-less dispatches accumulate before an engine is latched. Above
#: one deliberately: a single idle window inside a native-context prefill is expected behaviour on
#: deliberately oversubscribed unified memory, and treating that as a dead device is the opposite
#: error to the one being fixed.
LOCAL_HANG_OBSERVATIONS = int(os.environ.get("MODEL_PROXY_LOCAL_HANG_OBSERVATIONS", "3"))

#: The resolved plan this proxy enforces, and the Kimi configuration that same plan was
#: rendered into. Both are read on the request path, so a mismatch fails closed.
POLICY_PATH = os.environ.get("MODEL_PROXY_POLICY", "/policy/model-policy.json")
KIMI_CONFIG_PATH = os.environ.get("KIMI_CONFIG_PATH", "/policy/kimi-config.toml")
#: Provider credentials are mounted one file per credential, named by the plan.
SECRETS_DIR = os.environ.get("MODEL_PROXY_SECRETS_DIR", "/run/secrets")
INTERNAL_BEARER_TOKEN = secret("MODEL_PROXY_INTERNAL_TOKEN_FILE", "MODEL_PROXY_INTERNAL_TOKEN")
CACHE_SALT = secret("MODEL_PROXY_CACHE_SALT_FILE", "MODEL_PROXY_CACHE_SALT")

MAX_REQUEST_BYTES = int(os.environ.get("MODEL_PROXY_MAX_REQUEST_BYTES", str(256 * 1024**2)))
MAX_RESPONSE_BYTES = int(os.environ.get("MODEL_PROXY_MAX_RESPONSE_BYTES", str(512 * 1024**2)))
MAX_ERROR_BYTES = int(os.environ.get("MODEL_PROXY_MAX_ERROR_BYTES", str(64 * 1024)))
MAX_QUEUED = int(os.environ.get("MODEL_PROXY_MAX_QUEUED", "32"))

# A stalled upstream read must release its permit rather than wedge the lane.
SOCK_READ_TIMEOUT = float(os.environ.get("MODEL_PROXY_SOCK_READ_TIMEOUT", "300"))
# Zero, the default, means no per-request wall clock at all: a request runs until it completes,
# until its stream stalls past SOCK_READ_TIMEOUT, or until the client cancels it, and the UI owns
# that last one. This is also what the provider advises for scripts. An operator may still name a
# positive number to reinstate a cap; nothing else in the file treats 0 as a valid limit.
MAX_REQUEST_SECONDS = float(os.environ.get("MODEL_PROXY_MAX_REQUEST_SECONDS", "0"))

# How long a permanent refusal holds before one attempt is let through to look again, and the
# ceiling that interval doubles towards. A latch is raised from a single answer, and the client
# that tripped it cannot change any of the four things the refusal is keyed to: the body it keeps
# resending, the lane, the credential, or the plan. Without a re-examination the state therefore
# outlives the condition, and the wrong answer is indistinguishable from the deliberate one. Zero
# restores the terminal latch, where only a changed request, key, plan, or proxy restart clears it.
PERMANENT_PROBE_SECONDS = float(os.environ.get("MODEL_PROXY_PERMANENT_PROBE_SECONDS", "120"))
PERMANENT_PROBE_MAX_SECONDS = float(
    os.environ.get("MODEL_PROXY_PERMANENT_PROBE_MAX_SECONDS", "900")
)

# Coarse per-lane input ceiling, as a percentage of the lane input cap. It exists
# to catch configuration drift and abuse, not to meter legitimate traffic.
INPUT_GUARD_PERCENT = int(os.environ.get("MODEL_PROXY_INPUT_GUARD_PERCENT", "150"))
MEDIA_TOKEN_ESTIMATE = int(os.environ.get("MODEL_PROXY_MEDIA_TOKEN_ESTIMATE", "1600"))

# Whether the gateway still accepts usage reporting in streamed responses.
REQUEST_USAGE = os.environ.get("MODEL_PROXY_REQUEST_USAGE", "1").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
USAGE_SUPPORTED = True

RETRYABLE = {408, 409, 429, 500, 502, 503, 504, 529}

#: Statuses that report a proxy's own clock expiring rather than an application's fault. Kept
#: apart from ``RETRYABLE`` because the retry decision is identical and the *diagnosis* is not:
#: a 504 arrives with no bytes of generation at all, on a timer fixed by the intermediary, which
#: makes it a statement about how long the first token took rather than about whether the endpoint
#: is healthy. Measured on this deployment: 196 of them, every one at or above a 60.109s floor,
#: against a retry of one such request that completed the same 703,540-token prompt in 38.4s.
TIMEOUT_STATUSES = {504}

SENSITIVE_HEADERS = {
    "authorization",
    "proxy-authorization",
    "x-api-key",
    "cookie",
    "set-cookie",
}

DATA_URL = re.compile(rb"data:[\w.+-]+/[\w.+-]+;base64,[A-Za-z0-9+/=]*")


def debug_headers(headers) -> dict[str, str]:
    return {
        name: "<REDACTED>" if name.lower() in SENSITIVE_HEADERS else value
        for name, value in headers.items()
    }


def debug_body(body: bytes, *, redact_cache_salt: bool = False) -> str:
    if not body:
        return "<empty>"

    try:
        payload = json.loads(body)

        if redact_cache_salt and isinstance(payload, dict) and "cache_salt" in payload:
            payload["cache_salt"] = "<REDACTED>"

        return json.dumps(payload, indent=2, ensure_ascii=False)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return body.decode("utf-8", errors="replace")


# ============================================================
# Two-tier logging: everything to a file, a chosen subset to the terminal
# ============================================================
#
# Every event is written to a rotating file under LOG_DIR carrying the detail that makes a
# stuck request explainable - the upstream status, its error body, the quota headers, how long
# the attempt ran, and an id shared by every line of one client request. Only the events named
# by LIVE_EVENTS are also written to stdout, and stdout is what ``./start.sh`` streams into the
# operator's terminal alongside every other container in the stack.
#
# The two renderings are deliberately different. The terminal line stays exactly as terse as it
# has always been, so adding diagnostic detail to the file cannot bury the live signal that the
# terse set was chosen to preserve. Nothing is lost by that split, because the file is the
# superset: whatever the terminal shows, a grep of the file finds, plus what the upstream
# actually said.
#
# ``MODEL_PROXY_LIVE_EVENTS`` re-draws the line without a code change: a comma-separated list of
# event names, or ``all`` to mirror the file verbatim. Promote a name while reproducing a fault
# and drop it again afterwards.

#: The archive directory inside this container, and the same directory's path on the host,
#: which is the one an operator can open without going through Docker. The container's root
#: filesystem is read-only, so the file exists only because compose binds this directory.
LOG_DIR = Path(os.environ.get("MODEL_PROXY_LOG_DIR", "/var/log/model-proxy"))
LOG_HOST_DIR = os.environ.get("MODEL_PROXY_LOG_HOST_DIR") or str(LOG_DIR)
LOG_FILE_NAME = "model-proxy.log"
LOG_MAX_BYTES = int(os.environ.get("MODEL_PROXY_LOG_MAX_BYTES", str(8 * 1024 * 1024)))
LOG_BACKUPS = int(os.environ.get("MODEL_PROXY_LOG_BACKUPS", "4"))

#: How many bytes of failure dumps to keep in total, oldest dropped first. Bounded by size
#: rather than by count because the sessions that produce several dumps are precisely the ones
#: whose bodies are megabytes: a count bound would still let them grow without limit.
LOG_DUMP_BUDGET_BYTES = int(
    os.environ.get("MODEL_PROXY_LOG_DUMP_BUDGET_BYTES", str(100 * 1024 * 1024))
)

#: An inline image is carried as base64 inside the request body, so its bytes ride along on
#: every later step of the session that produced them. Measured on a real archived request:
#: 3,721,208 of 4,025,030 body bytes were images, while all text plus every tool schema came
#: to ~304 KB. Kimi's own byte budget does not bound this, because `region` and
#: `full_resolution` reads are exempt from it and a pasted attachment is not a read at all.
#: The proxy is the last point that sees the body and the only one this harness owns, so
#: eviction happens here: once an assistant turn has followed an image, the bytes are replaced
#: in place by a handle the agent can re-read with. See ``evict_seen_images``.
#: Off unless the operator opted in. ``./start.sh`` asks on every interactive launch and writes
#: the answer here; a proxy started some other way must not begin rewriting model input on an
#: assumption nobody confirmed.
IMAGE_EVICTION_ENABLED = os.environ.get("MODEL_PROXY_IMAGE_EVICTION", "0").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}

#: Smaller images stay. Icons and thumbnails are cheap enough that rewriting them trades a
#: trivial number of bytes for a handle the model then has to reason about.
IMAGE_EVICTION_MIN_BYTES = int(os.environ.get("MODEL_PROXY_IMAGE_EVICTION_MIN_BYTES", "32768"))

#: The size backstop, and the reason it is not the main rule. An image is only rewritten once an
#: assistant turn has followed it, so a body that is large because of images the model has *not*
#: seen yet — a batch pasted at once, or one tool turn's worth of screenshots — is beyond that
#: rule entirely. When the body would still go out over this many bytes, the oldest of what
#: remains is rewritten until it fits, and the newest image is always kept: the model may lose
#: pixels it has already been shown, but never the thing it is being asked about right now.
#: Measured on the request that motivated it: 4.2 MB of body, of which 4.17 MB was base64.
#: Zero disables the backstop and leaves the assistant-turn rule as the only rewrite.
IMAGE_EVICTION_FALLBACK_BYTES = int(
    os.environ.get("MODEL_PROXY_IMAGE_EVICTION_FALLBACK_BYTES", str(4 * 1024 * 1024))
)

#: How much of the digest to show. Enough to be unique across a session's images at the
#: collision rate that matters here, short enough to be convenient to pass back.
IMAGE_HANDLE_PREFIX = 12

#: Both spellings are live in this stack, so both are read. See ``_image_urls_of``.
IMAGE_PART_FIELD_NAMES = ("image_url", "imageUrl")

#: A failure dump is a whole request, which for a multimodal body is megabytes, so this
#: ceiling is what keeps a few of them from outgrowing the host directory they land in. A
#: request over the cap is still described in the log; only its replay file is skipped.
LOG_DUMP_MAX_BYTES = int(os.environ.get("MODEL_PROXY_LOG_DUMP_MAX_BYTES", str(64 * 1024 * 1024)))

#: How much of an upstream error body one event may carry. A gateway's whole complaint fits;
#: the bound matters because that body arrives from the network rather than from this plan.
LOG_ERROR_EXCERPT_BYTES = 4096

#: Events whose terse line also reaches stdout. This is the set the proxy printed before the file
#: existed, plus the two that a session's stalled request actually needs: ``request_received`` is
#: how you tell a body the proxy never answered from one it never saw, and ``images_evicted`` is
#: how you tell eviction that is working from eviction that is never firing. Everything below is
#: also in the file whether or not it is listed here.
DEFAULT_LIVE_EVENTS = frozenset(
    {
        "input_guard",
        "lane_config",
        "log_file",
        "log_unavailable",
        "policy_drift",
        "policy_drift_clear",
        "prompt_log",
        "prompt_log_purge",
        "prompt_log_purged",
        "rate_wait",
        "request_complete",
        "request_deadline",
        "request_received",
        "response_limit",
        "startup_refused",
        "stream_stall",
        "images_evicted",
        "local_engine_unavailable",
        "local_context_rejected",
        "local_capacity",
        "upstream_retry",
        "request_failed",
        "recovery_started",
        "recovery_attempt",
        "recovery_probe",
        "roles_normalized",
        "recovery_complete",
        "recovery_action_required",
        "usage_reporting_unsupported",
    }
)


def _configured_live_events() -> tuple[bool, frozenset[str]]:
    """Return ``(mirror_everything, event names)`` from ``MODEL_PROXY_LIVE_EVENTS``."""
    configured = os.environ.get("MODEL_PROXY_LIVE_EVENTS", "").strip().lower()
    if not configured:
        return False, DEFAULT_LIVE_EVENTS
    if configured in {"all", "*"}:
        return True, DEFAULT_LIVE_EVENTS
    return False, frozenset(name.strip() for name in configured.split(",") if name.strip())


LIVE_ALL, LIVE_EVENTS = _configured_live_events()

#: Set once per client request and read by every event that request raises, so lines from the
#: concurrent sessions sharing this one proxy can be told apart after the fact.
REQUEST_ID: ContextVar[str] = ContextVar("request_id", default="")

#: Why the file sink is unavailable, or None when it is open. Surfaced on /healthz rather than
#: only at startup, because a bind that was dropped mid-life should not read as a quiet proxy.
LOG_UNAVAILABLE: str | None = None

_LOG = logging.getLogger("model_proxy")


def _one_line(value: object) -> str:
    """Render a field value as one space-free token.

    An event is one line by contract: the terminal is a scrollback an operator reads, and the
    file is grepped. Upstream bodies and quoted JSON both carry newlines, so they are escaped
    rather than allowed to split a record in two.
    """
    if isinstance(value, BaseException):
        text = f"{type(value).__name__}: {value}"
    else:
        text = str(value)
    text = text.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    return text if " " not in text else f"'{text}'"


def event(name: str, terse: Sequence[str] = (), /, **fields: object) -> None:
    """Record one event in the file, and in the terminal when its kind is live.

    ``terse`` names the fields the terminal line carries, in order; omitting it sends every
    field, which is right for the one-off notices that already read as short as they can. The
    file always carries everything, in the order written here.

    The request id goes to the file only. A live line keeps the exact shape it had before this
    seam existed, because the terminal is read by eye and the file is read by grep, and the id
    that ties one client request's lines together is worth nothing in the former. Setting
    ``MODEL_PROXY_LIVE_EVENTS=all`` mirrors the file verbatim instead, id included.
    """
    request_id = REQUEST_ID.get()
    detail = [name]
    if request_id:
        detail.append(f"rid={request_id}")
    detail += [f"{key}={_one_line(value)}" for key, value in fields.items()]
    full = " ".join(detail)
    _LOG.debug(full)

    if LIVE_ALL:
        print(full, flush=True)
        return
    if name not in LIVE_EVENTS:
        return
    if not fields:
        print(name, flush=True)
        return

    chosen = tuple(terse) or tuple(fields)
    print(
        " ".join([name] + [f"{key}={_one_line(fields[key])}" for key in chosen if key in fields]),
        flush=True,
    )


def setup_logging() -> str | None:
    """Open the file sink and return the reason it could not be opened, or None.

    Never fatal. A proxy that cannot write its log still enforces the plan and still answers
    the terminal; losing the diagnostic file deserves a warning, not a stack that will not
    start. RotatingFileHandler is not thread-safe and one dump is written from a worker
    thread, so the archive path keeps its own plain write and only these records use the
    handler.
    """
    global LOG_UNAVAILABLE

    _LOG.setLevel(logging.DEBUG)
    _LOG.propagate = False
    # A handler whose emit() raises writes a multi-line "Logging error" traceback to stderr,
    # which start.sh puts on the operator's terminal beside the launch output. Losing the file
    # is already reported by LOG_UNAVAILABLE and by /healthz; it must not also cost the
    # terminal its readability for the rest of the launch.
    logging.raiseExceptions = False
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        # Not delay=True. Deferring the open past this try block is what let a directory that
        # exists but cannot be opened — read-only remount, foreign owner, ENOSPC — look
        # healthy here and then fail on every single emit.
        handler = RotatingFileHandler(
            LOG_DIR / LOG_FILE_NAME,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUPS,
            encoding="utf-8",
        )
    except (OSError, ValueError) as exc:
        LOG_UNAVAILABLE = f"{type(exc).__name__}: {exc}"
        return LOG_UNAVAILABLE

    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03dZ %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"
    )
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    _LOG.addHandler(handler)
    event(
        "log_open",
        directory=LOG_DIR,
        host_directory=LOG_HOST_DIR,
        file=LOG_DIR / LOG_FILE_NAME,
        max_bytes=LOG_MAX_BYTES,
        backups=LOG_BACKUPS,
        live="all" if LIVE_ALL else ",".join(sorted(LIVE_EVENTS)),
    )
    return None


# ============================================================
# Outgoing prompt archive
# ============================================================
#
# Every new user prompt is archived as one file holding the request the proxy is about to
# send upstream, and one stdout line naming where it went. The archive is always on: what
# keeps it readable is that a request only qualifies when it *introduces* a prompt, so the
# many calls a single turn makes - each of which re-sends the whole conversation - cost one
# file between them instead of one file each.
#
# The directory is a host bind, so the operator can open the path stdout names without
# going through Docker. It holds conversation text, which is why its contents are purged on
# shutdown, and why it is mounted into this container alone.
#
# A dump is a request, not a secret store: the provider key, the internal bearer, and the
# cache salt are replaced by their redaction markers on the way to disk, exactly as they
# were on the way to stdout.

#: Where the archive lives inside this container, and the same directory's path on the host,
#: which is the one worth printing. Unset, the host path is the container path, which is
#: correct only when nothing was bind-mounted.
PROMPT_LOG_DIR = Path(os.environ.get("MODEL_PROXY_PROMPT_LOG_DIR", "/prompt-log"))
PROMPT_LOG_HOST_DIR = Path(os.environ.get("MODEL_PROXY_PROMPT_LOG_HOST_DIR") or str(PROMPT_LOG_DIR))

#: How much of the prompt the stdout line carries. Enough to recognise the turn, short
#: enough that the line stays one line.
PROMPT_SUMMARY_CHARS = 65

#: The harness injects its own notes as user-role messages, so a user message built like
#: that is not the operator speaking and does not open a file.
REMINDER_TAG = "<system-reminder>"

#: Keys of the prompts already archived, oldest first. The bound is generous rather than
#: tight: it exists so a long-lived proxy cannot accumulate one string per prompt forever,
#: and any window wider than the number of turns in a session keeps retries and multi-step
#: turns collapsed.
ARCHIVED_PROMPTS = 64

_archived: OrderedDict[str, None] = OrderedDict()


def message_text(message) -> str:
    """The plain text of one chat message, whether its content is a string or content parts."""
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part["text"]
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    return ""


def prompt_of(body: bytes) -> tuple[str, int] | None:
    """The user prompt this request introduces, with that message's position beside it.

    ``None`` means the request introduces nothing: the newest user message is a harness
    reminder, or there is no user message at all, or the body is not a chat request.
    Looking only at the *newest* user message is what makes this a new-prompt detector;
    scanning the whole array would qualify every call of every turn, because every call
    re-sends the prompts that turn already contains.
    """
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None

    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        return None

    messages = payload["messages"]
    for position, message in enumerate(reversed(messages), start=1):
        if not (isinstance(message, dict) and message.get("role") == "user"):
            continue
        text = message_text(message)
        if not text or REMINDER_TAG in text:
            return None
        return (text, len(messages) - position + 1)

    return None


def prompt_summary(text: str) -> str:
    """One greppable line carrying the opening of the prompt."""
    flat = " ".join(text.split())
    if len(flat) > PROMPT_SUMMARY_CHARS:
        return flat[:PROMPT_SUMMARY_CHARS] + "…"
    return flat


def request_dump(method: str, url: str, headers, body: bytes) -> str:
    """The outbound request as text: request line, headers, then the body pretty-printed."""
    lines = [f"{method} {url} HTTP/1.1"]
    lines += [f"{name}: {value}" for name, value in debug_headers(headers).items()]
    lines += ["", debug_body(body, redact_cache_salt=True), ""]
    return "\n".join(lines)


def new_prompt(key: str) -> bool:
    """Whether this prompt has not been archived yet, remembering it if it has not."""
    if key in _archived:
        _archived.move_to_end(key)
        return False
    _archived[key] = None
    while len(_archived) > ARCHIVED_PROMPTS:
        _archived.popitem(last=False)
    return True


def write_dump(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes,
    name: str,
    directory: Path | None = None,
) -> None:
    """Render and store one request; the caller decides what a failure is worth.

    ``directory`` defaults to the prompt archive. A failure dump goes to the log directory
    instead, which outlives the container, so a fault can still be examined after the stack
    that produced it has stopped.
    """
    destination = directory or PROMPT_LOG_DIR
    destination.mkdir(parents=True, exist_ok=True)
    (destination / name).write_text(request_dump(method, url, headers, body), encoding="utf-8")


async def log_prompt(
    request: web.Request, lane: LanePolicy, body: bytes
) -> tuple[str, int, int] | None:
    """Archive one qualifying outgoing prompt; never let the archive cost a request.

    Returns the one-way label of this request's prompt -- digest, depth in the history, and the
    prompt's length -- whether or not the body was new enough to archive, because the caller needs
    to group the request with the other requests of its turn either way. Computing it here rather
    than at the caller's request is deliberate: ``prompt_of`` parses the whole body, which for a
    multimodal request is far too much work to do twice.
    """
    found = prompt_of(body)
    if found is None:
        return None

    text, depth = found
    key = hashlib.sha256(f"{depth}\n{text}".encode()).hexdigest()
    label = (key, depth, len(text))
    if not new_prompt(key):
        return label

    # The request line and headers describe a call that carries no credential of ours, so
    # they are rebuilt from the inbound request the same way the attempt builds them, with
    # the provider key standing in as its own redaction marker.
    headers = filtered_request_headers(request, "<REDACTED>")
    now = datetime.now().astimezone()
    name = f"prompt-{now.strftime('%Y%m%dT%H%M%S')}-{now.microsecond:06d}-{key[:8]}.txt"

    try:
        # A multimodal body can be hundreds of megabytes, and pretty-printing it before
        # writing it out is far too much work to attempt on the loop that paces every lane.
        await asyncio.to_thread(
            write_dump,
            request.method,
            f"{lane.base_url}/v1/chat/completions",
            headers,
            body,
            name,
        )
    except (OSError, ValueError) as exc:
        # A ValueError here can only come from encoding text the provider accepted and the
        # local filesystem would not take; either way the prompt is worth a log line and
        # nothing more.
        event("prompt_log", lane=lane.name, error=exc)
        return label

    event(
        "prompt_log",
        ("lane", "time", "chars", "file", "prompt"),
        lane=lane.name,
        time=now.isoformat(timespec="microseconds"),
        chars=len(text),
        file=PROMPT_LOG_HOST_DIR / name,
        prompt=prompt_summary(text),
        depth=depth,
        key=key[:8],
    )
    return label


def purge_prompt_log() -> int:
    """Empty the archive directory, leaving the mount point itself in place."""
    try:
        entries = sorted(PROMPT_LOG_DIR.iterdir())
    except OSError:
        # No directory at all is the normal state of a stack that never archived anything.
        return 0

    removed = 0
    for entry in entries:
        try:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
            removed += 1
        except OSError as exc:
            event("prompt_log_purge", path=entry, error=exc)

    return removed


# ============================================================
# The resolved plan, and the Kimi configuration rendered from it
# ============================================================


class PolicyDrift(RuntimeError):
    """The mounted plan, or the Kimi configuration rendered from it, is not enforceable."""


@dataclass(frozen=True)
class LanePolicy:
    """One serving lane: what it costs, where its traffic goes, who admits it."""

    name: str
    alias: str
    provider_name: str
    model: str
    base_url: str
    secret_name: str
    context: int
    max_input: int
    output_clamp: int
    reserved: int
    counters: tuple[str, ...]
    #: Whether this lane's upstream wants the private cache salt the harness adds to every
    #: request. The salt exists so a shared gateway cannot key its prompt cache on one operator's
    #: content; an engine running on the operator's own machine has no such cache to protect, and
    #: a field it does not model is a field it is free to reject.
    sends_cache_salt: bool = True
    engine_id: str | None = None
    output_mode: str = "fixed"
    token_accounting: str = "estimate"  # noqa: S105 - an accounting strategy, not a credential

    @property
    def reservation(self) -> int:
        """Worst-case context this lane occupies while in flight."""
        if self.output_mode == "remaining_context":
            return self.context
        return self.max_input + self.output_clamp


@dataclass(frozen=True)
class RuntimePolicy:
    lanes: dict[str, LanePolicy]
    counters: dict[str, dict]
    limits: dict
    reserved: int
    providers: tuple[str, ...]
    #: The lane Kimi's ``default_model`` is expected to name. Chosen at launch, and the only
    #: lane whose alias the drift check accepts for it. The plan always carries one; this
    #: default only matches the harness's shipped default lane for a hand-made plan.
    agent_lane: str = "long"
    engines: dict[str, dict] = field(default_factory=dict)


def _positive(entry: dict, key: str, where: str) -> int:
    value = entry.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise PolicyDrift(f"{where}.{key} must be a positive integer")
    return value


def load_plan(path: str | None = None) -> dict:
    """Read the plan the launcher resolved from ``./models`` and ``./providers``."""
    location = path or POLICY_PATH
    try:
        with open(location, encoding="utf-8") as source:
            plan = json.load(source)
    except (OSError, ValueError) as exc:
        raise PolicyDrift(f"cannot read model policy {location}: {exc}") from exc
    if isinstance(plan, dict) and plan.get("schema_version") in STALE_LOCAL_PLAN_SCHEMAS:
        # Each retired local schema gets its own message naming its version. A stale plan is the
        # ordinary state after an upgrade - it is a file on disk from the previous launch - and the
        # operator's only actionable next step is a relaunch, which a bare version number does not
        # say.
        raise PolicyDrift(
            f"stale schema {plan['schema_version']} local policy; "
            "relaunch the harness for the current engine contract"
        )
    if (
        not isinstance(plan, dict)
        or type(plan.get("schema_version")) is not int
        or plan["schema_version"] not in SUPPORTED_PLAN_SCHEMAS
    ):
        supported = " or ".join(str(value) for value in sorted(SUPPORTED_PLAN_SCHEMAS))
        raise PolicyDrift(f"model policy must be schema {supported}")
    if plan["schema_version"] == PLAN_SCHEMA_VERSION_LOCAL and (
        not isinstance(plan.get("engines"), dict) or not plan["engines"] or plan.get("resources")
    ):
        raise PolicyDrift(
            f"schema {PLAN_SCHEMA_VERSION_LOCAL} local policy requires engines without physical "
            "resource budgets"
        )
    if plan["schema_version"] == PLAN_SCHEMA_VERSION and (
        plan.get("engines") or plan.get("resources")
    ):
        raise PolicyDrift(
            f"local engines require schema {PLAN_SCHEMA_VERSION_LOCAL} model policy"
        )
    if not isinstance(plan.get("lanes"), dict) or not plan["lanes"]:
        raise PolicyDrift("model policy declares no lanes")
    if not isinstance(plan.get("providers"), dict) or not plan["providers"]:
        raise PolicyDrift("model policy declares no providers")
    return plan


def upstream_credential(secret_name: str) -> str:
    """Provider key for one credential, read from the file the launcher mounted for it.

    Names come from the plan, which was generated from operator-owned definitions, and are
    constrained here so a definition can never reach outside the secrets directory.
    """
    if not re.fullmatch(r"[a-z0-9_]{1,64}", secret_name):
        raise PolicyDrift(f"invalid credential name {secret_name!r}")
    try:
        value = (Path(SECRETS_DIR) / secret_name).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise PolicyDrift(f"credential {secret_name} is not mounted: {exc}") from exc
    if not value:
        raise PolicyDrift(f"credential {secret_name} is empty")
    return value


def verify_credentials(policy: RuntimePolicy) -> None:
    """Read every credential the plan names once, before the proxy starts listening.

    Without this, a missing or empty mount first surfaces on the request that needs that
    lane, which makes a failed launch look like a transient upstream error mid-session.
    Values are read and discarded: nothing here may print one, and the request path keeps
    reading per request so a remount is picked up without a restart.
    """
    for secret_name in sorted({lane.secret_name for lane in policy.lanes.values()}):
        upstream_credential(secret_name)


def _lane_from_plan(name: str, entry: dict, providers: dict, reserved: int) -> LanePolicy:
    if entry.get("engine_id") is not None and entry.get("engine_id") != entry.get("model_id"):
        raise PolicyDrift(f"lane {name} engine does not match its qualified model")
    if entry.get("engine_id") is not None and (
        entry.get("reservation") != entry.get("context_tokens")
    ):
        raise PolicyDrift(f"lane {name} must reserve its complete local context")
    provider = providers.get(entry.get("provider"))
    if not isinstance(provider, dict):
        raise PolicyDrift(
            f"lane {name} names provider {entry.get('provider')!r}, which the plan omits"
        )
    credential = (provider.get("credentials") or {}).get(entry.get("credential"))
    if not isinstance(credential, dict):
        raise PolicyDrift(
            f"lane {name} names credential {entry.get('credential')!r}, which the plan omits"
        )
    # The provider's documented origin and the lane's own are checked separately and both have to
    # be usable. A lane carries a URL only because the resolver derived it from the provider at
    # launch, so a plan whose provider half is empty is inconsistent whatever the lane says, and
    # trusting the lane alone would let a mangled plan route traffic nobody reconciled.
    provider_url = str(provider.get("base_url", "")).rstrip("/")
    if not provider_url.startswith(("http://", "https://")):
        raise PolicyDrift(f"provider {entry['provider']} publishes no usable endpoint")
    base_url = str(entry.get("base_url") or provider_url).rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise PolicyDrift(f"lane {name} publishes no usable endpoint")
    return LanePolicy(
        name=name,
        alias=str(entry["alias"]),
        provider_name=str(entry["provider_name"]),
        model=str(entry["model"]),
        base_url=base_url,
        secret_name=str(credential["secret_name"]),
        context=_positive(entry, "context_tokens", f"lane {name}"),
        max_input=_positive(entry, "input_tokens", f"lane {name}"),
        output_clamp=_positive(entry, "output_clamp_tokens", f"lane {name}"),
        reserved=reserved,
        counters=tuple(sorted(entry.get("counters") or ())),
        sends_cache_salt=bool(provider.get("sends_cache_salt", True)),
        engine_id=entry.get("engine_id"),
        output_mode=str(entry.get("output_mode", "fixed")),
        token_accounting=str(entry.get("token_accounting", "estimate")),
    )


def enforce_kimi_configuration(policy: RuntimePolicy, config_path: str | None = None) -> None:
    """Prove the live Kimi configuration is still the one this plan produced.

    The plan is authoritative because it is what the operator's definitions resolved to. The
    rendered configuration is cross-checked rather than trusted: an alias Kimi does not offer,
    a lane sized differently than the plan priced it, or a lost subagent binding is drift, and
    drift stops traffic instead of sending requests the plan cannot account for.
    """
    try:
        with open(config_path or KIMI_CONFIG_PATH, "rb") as source:
            config = tomllib.load(source)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PolicyDrift(f"cannot read the rendered Kimi configuration: {exc}") from exc

    reserve = int((config.get("loop_control") or {}).get("reserved_context_size", 0))
    if reserve != policy.reserved:
        raise PolicyDrift(
            f"Kimi reserves {reserve} output tokens per step but the plan budgeted "
            f"{policy.reserved}"
        )

    models = config.get("models") or {}
    for name, lane in policy.lanes.items():
        model = models.get(lane.alias)
        if not isinstance(model, dict):
            raise PolicyDrift(f"Kimi does not offer {lane.alias!r}, the model for lane {name}")
        if model.get("provider") != lane.provider_name:
            raise PolicyDrift(
                f"Kimi binds {lane.alias!r} to provider {model.get('provider')!r}, "
                f"not the plan's {lane.provider_name!r}"
            )
        for key, want in (
            ("max_context_size", lane.context),
            ("max_input_size", lane.max_input),
        ):
            if model.get(key) != want:
                raise PolicyDrift(
                    f"Kimi sizes {lane.alias}.{key} at {model.get(key)!r}, the plan enforces {want}"
                )

    secondary = config.get("secondary_model") or {}
    subagent = policy.lanes.get("subagent")
    if subagent is not None and secondary.get("default_model") != subagent.alias:
        # A lone default_model is a pool of one, and that pool is what pins every child to the
        # subagent lane, so this is the whole of the binding check Kimi leaves for the proxy.
        raise PolicyDrift(
            f"pinned secondary model {secondary.get('default_model')!r} is not {subagent.alias!r}"
        )
    if "force" in secondary:
        # Retired upstream, where a table that still sets it loads with a warning and the key does
        # nothing, so this is one the launcher did not render: an old baseline, or a hand-edited
        # snapshot. The floor that keeps the older spelling from ever being needed is
        # KIMI_MIN_VERSION in scripts/select_versions.py.
        raise PolicyDrift(
            "Kimi secondary_model.force is a removed key that a lone default_model replaces"
        )
    agent = policy.lanes.get(policy.agent_lane)
    if agent is None:
        raise PolicyDrift(
            f"model policy designates agent lane {policy.agent_lane!r}, which it does not publish"
        )
    if config.get("default_model") != agent.alias:
        raise PolicyDrift(
            f"Kimi default model {config.get('default_model')!r} is not the designated "
            f"agent lane model {agent.alias!r}"
        )


def load_runtime_policy(config_path: str | None = None) -> RuntimePolicy:
    """Build enforcement state from the plan, then cross-check the live Kimi configuration."""
    plan = load_plan()
    reserved = _positive(plan, "reserved_context_size", "model policy")
    lanes = {
        name: _lane_from_plan(name, entry, plan["providers"], reserved)
        for name, entry in plan["lanes"].items()
    }
    for name in lanes:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", name):
            raise PolicyDrift(f"lane name {name!r} cannot be used in a route")
    policy = RuntimePolicy(
        lanes=lanes,
        counters={
            key: dict(value)
            for key, value in (plan.get("counters") or {}).items()
            if isinstance(value, dict)
        },
        limits=dict(plan.get("limits") or {}),
        reserved=reserved,
        providers=tuple(sorted({lane.provider_name for lane in lanes.values()})),
        agent_lane=str(plan.get("agent_lane") or "long"),
        engines=dict(plan.get("engines") or {}),
    )
    enforce_kimi_configuration(policy, config_path)
    return policy


def counter_limits(counter: dict) -> tuple[int | None, int | None, int | None, int | None]:
    """Return (context budget, ceiling, exclusivity threshold, request limit) a counter imposes.

    The budget is the ceiling reduced by the declared margin, so it is what the gate steers
    traffic towards; the ceiling is the provider's own published number, and it is the larger
    figure a lone request is still allowed to occupy. Only the second bounds whether a request
    too big to share the pool may run at all.
    """
    family = counter.get("family")
    if family == "context":
        return (
            counter.get("budget"),
            counter.get("ceiling"),
            counter.get("exclusive_at"),
            counter.get("max"),
        )
    if family == "count":
        return None, None, None, counter.get("max")
    return None, None, None, None


def validate_policy(policy: RuntimePolicy | None = None) -> None:
    """Fail startup unless every planned lane and every configured knob is usable.

    Nothing here decides a limit; the plan already carries the numbers the provider rules
    produced. This proves the plan is internally servable, so a definition that could only
    ever starve a lane stops the proxy at startup instead of at the first request.
    """
    policy = policy or BASELINE_POLICY
    numeric_values = {
        "MODEL_PROXY_MAX_REQUEST_BYTES": MAX_REQUEST_BYTES,
        "MODEL_PROXY_MAX_RESPONSE_BYTES": MAX_RESPONSE_BYTES,
        "MODEL_PROXY_MAX_ERROR_BYTES": MAX_ERROR_BYTES,
        "MODEL_PROXY_MAX_QUEUED": MAX_QUEUED,
        "MODEL_PROXY_SOCK_READ_TIMEOUT": SOCK_READ_TIMEOUT,
        "MODEL_PROXY_INPUT_GUARD_PERCENT": INPUT_GUARD_PERCENT,
        "MODEL_PROXY_MEDIA_TOKEN_ESTIMATE": MEDIA_TOKEN_ESTIMATE,
        "MODEL_PROXY_LOG_MAX_BYTES": LOG_MAX_BYTES,
        "MODEL_PROXY_LOG_DUMP_MAX_BYTES": LOG_DUMP_MAX_BYTES,
        "MODEL_PROXY_LOG_DUMP_BUDGET_BYTES": LOG_DUMP_BUDGET_BYTES,
        "MODEL_PROXY_IMAGE_EVICTION_MIN_BYTES": IMAGE_EVICTION_MIN_BYTES,
    }
    for name, value in numeric_values.items():
        if value <= 0:
            raise RuntimeError(f"{name} must be positive; got {value}")
    # The one knob for which "no limit" is a legitimate setting, so it is validated apart from
    # the map above rather than loosening the rule for everything in it. A negative is still a
    # typo, and a typo here would mean every request trips its deadline the instant it starts.
    if MAX_REQUEST_SECONDS < 0:
        raise RuntimeError(
            f"MODEL_PROXY_MAX_REQUEST_SECONDS must be 0 for unlimited or a positive number;"
            f" got {MAX_REQUEST_SECONDS}"
        )
    # Zero is a legitimate setting for the probe interval, meaning the latch stays terminal, so
    # these are bounded apart from the positive map above. A ceiling below the first interval
    # would silently shorten every wait after the probe that earned it.
    if PERMANENT_PROBE_SECONDS < 0:
        raise RuntimeError(
            f"MODEL_PROXY_PERMANENT_PROBE_SECONDS must be 0 to keep a latch terminal;"
            f" got {PERMANENT_PROBE_SECONDS}"
        )
    if PERMANENT_PROBE_MAX_SECONDS < max(PERMANENT_PROBE_SECONDS, 0.0):
        raise RuntimeError(
            f"MODEL_PROXY_PERMANENT_PROBE_MAX_SECONDS={PERMANENT_PROBE_MAX_SECONDS} is below "
            f"MODEL_PROXY_PERMANENT_PROBE_SECONDS={PERMANENT_PROBE_SECONDS}"
        )
    if INPUT_GUARD_PERCENT < 100:
        raise RuntimeError("MODEL_PROXY_INPUT_GUARD_PERCENT must be at least 100")
    # No rotation history is a legitimate setting - one file, truncated at the cap - so this
    # is bounded apart from the positive map above rather than folded into it.
    if LOG_BACKUPS < 0:
        raise RuntimeError(f"MODEL_PROXY_LOG_BACKUPS must not be negative; got {LOG_BACKUPS}")
    # The budget has to hold at least one whole dump, or the act of pruning would evict the
    # dump just written and leave nothing behind but the event that claims it was saved.
    if LOG_DUMP_BUDGET_BYTES < LOG_DUMP_MAX_BYTES:
        raise RuntimeError(
            f"MODEL_PROXY_LOG_DUMP_BUDGET_BYTES={LOG_DUMP_BUDGET_BYTES} cannot hold one dump of "
            f"MODEL_PROXY_LOG_DUMP_MAX_BYTES={LOG_DUMP_MAX_BYTES}"
        )

    for engine_id, engine in policy.engines.items():
        if not isinstance(engine, dict):
            raise RuntimeError(f"engine {engine_id} must be an object")
        context = _positive(engine, "context_tokens", f"engine {engine_id}")
        sequences = _positive(engine, "sequences", f"engine {engine_id}")
        total = _positive(engine, "total_context_tokens", f"engine {engine_id}")
        if total != context * sequences:
            raise RuntimeError(f"engine {engine_id} total context does not match its slots")
        for key in ("build_commit", "model_alias", "model_path"):
            if not isinstance(engine.get(key), str) or not engine[key]:
                raise RuntimeError(f"engine {engine_id}.{key} must be a nonempty string")
        if (
            engine.get("capacity_strategy") != "native_context"
            or engine.get("memory_management") != "os_managed"
            or _positive(engine, "native_context_tokens", f"engine {engine_id}") != context
            or engine.get("allocations")
            or engine.get("projection")
        ):
            raise RuntimeError(
                f"engine {engine_id} does not declare native context with OS-managed memory"
            )
        engine_lanes = [lane for lane in policy.lanes.values() if lane.engine_id == engine_id]
        if not engine_lanes:
            raise RuntimeError(f"engine {engine_id} is not referenced by any lane")
        expected_counter = f"count:engine:{engine_id}"
        counter = policy.counters.get(expected_counter) or {}
        _positive(counter, "max", f"engine counter {expected_counter}")
        if (
            counter.get("family") != "count"
            or counter.get("scope") != "engine"
            or counter.get("subject") != engine_id
            or counter.get("max") != sequences
            or counter.get("kind") != "max_concurrent_requests"
            or counter.get("source") != "engine_capacity"
            or set(counter.get("lanes") or ()) != {lane.name for lane in engine_lanes}
        ):
            raise RuntimeError(f"engine {engine_id} has no matching sequence counter")
        for lane in engine_lanes:
            if (
                lane.context != context
                or lane.model != engine["model_alias"]
                or expected_counter not in lane.counters
                or lane.output_mode != "remaining_context"
                or lane.token_accounting != "engine"  # noqa: S105 - strategy name
                or lane.output_clamp != context
                or lane.max_input != context - policy.reserved
            ):
                raise RuntimeError(f"lane {lane.name} does not match engine {engine_id}")
        if len({(lane.base_url, lane.secret_name) for lane in engine_lanes}) != 1:
            raise RuntimeError(f"engine {engine_id} lanes disagree on origin or credential")

    for counter_id, counter in policy.counters.items():
        if counter.get("scope") == "engine" and (
            counter.get("subject") not in policy.engines
            or counter_id != f"count:engine:{counter.get('subject')}"
        ):
            raise RuntimeError(f"counter {counter_id} references an unknown engine")

    for lane_name, lane in policy.lanes.items():
        if lane.engine_id is not None and lane.engine_id not in policy.engines:
            raise RuntimeError(f"lane {lane_name} references unknown engine {lane.engine_id}")
        if lane.engine_id is None and (
            lane.output_mode != "fixed" or lane.token_accounting != "estimate"  # noqa: S105
        ):
            raise RuntimeError(f"lane {lane_name} needs an engine for local token accounting")
        if lane.max_input + lane.reserved > lane.context:
            raise RuntimeError(
                f"{lane.alias} ({lane_name}): {lane.max_input} input + {lane.reserved} reserved "
                f"does not fit its {lane.context}-token window"
            )
        if lane.output_mode != "remaining_context" and (
            lane.max_input + lane.output_clamp > lane.context
        ):
            raise RuntimeError(
                f"{lane.alias} ({lane_name}): {lane.max_input} input + {lane.output_clamp} "
                f"output clamp does not fit its {lane.context}-token window"
            )
        for counter_id in lane.counters:
            counter = policy.counters.get(counter_id)
            if counter is None:
                raise RuntimeError(f"{lane.alias} names unknown counter {counter_id}")
            budget, ceiling, exclusive_at, _limit = counter_limits(counter)
            if budget is None:
                continue
            if ceiling is not None and budget > ceiling:
                raise RuntimeError(
                    f"counter {counter_id} budgets {budget} tokens above the "
                    f"{ceiling}-token aggregate ceiling its provider publishes"
                )
            # No price may fall between the two. A reservation over the budget is served alone
            # only while it fits the ceiling, and above it only once the threshold is reached,
            # so a threshold set above its own ceiling would leave the prices between them with
            # no admission rule at all. Providers publish one fraction for both, so agreeing is
            # the normal case; a provider that ever split them this way is a contradiction the
            # harness cannot serve and must refuse to start on.
            if ceiling is not None and exclusive_at is not None and exclusive_at > ceiling:
                raise RuntimeError(
                    f"counter {counter_id} sets exclusivity at {exclusive_at} tokens, above the "
                    f"{ceiling}-token aggregate ceiling its provider publishes"
                )
            # A reservation the budget cannot hold is not automatically unservable: the
            # provider's aggregate rule bounds the requests it has *in combination*, so a
            # reservation that fits the published ceiling on its own is served alone, and a
            # reservation at or above the exclusivity threshold is served alone by the
            # provider's own terms. What cannot be served at all is a reservation above the
            # ceiling that the threshold nonetheless does not licence to run alone; the two
            # numbers coincide for NRP, so only contradictory provider terms can produce it.
            if lane.reservation > budget and not (
                (ceiling is not None and lane.reservation <= ceiling)
                or (exclusive_at is not None and lane.reservation >= exclusive_at)
            ):
                raise RuntimeError(
                    f"{lane.alias} reserves {lane.reservation} tokens but counter {counter_id} "
                    f"budgets {budget} of a {ceiling}-token ceiling without a threshold that "
                    f"large; no request on this lane could ever be admitted"
                )

    subagent = policy.lanes.get("subagent")
    fan_out = policy.limits.get("subagent_concurrency")
    if subagent is not None and isinstance(fan_out, int) and fan_out > 0:
        for counter_id in subagent.counters:
            budget = policy.counters[counter_id].get("budget")
            if budget is not None and fan_out * subagent.reservation > budget:
                raise RuntimeError(
                    f"{fan_out} subagent reservations of {subagent.reservation} exceed the "
                    f"{budget}-token budget on counter {counter_id}"
                )


_policy_cache: tuple[object, object, RuntimePolicy] | None = None
_policy_error: str | None = None
_policy_error_logged = False


def _file_stamp(path: str) -> tuple[int, int]:
    stat = os.stat(path)
    return (int(stat.st_mtime_ns), stat.st_size)


def _refuse(detail: str, cause: BaseException) -> PolicyDrift:
    """Log one line per distinct policy failure and return the error the caller raises."""
    global _policy_error, _policy_error_logged
    if detail != _policy_error or not _policy_error_logged:
        event("policy_drift", error=detail)
        _policy_error_logged = True
    _policy_error = detail
    error = PolicyDrift(detail)
    error.__cause__ = cause
    return error


def current_policy() -> RuntimePolicy:
    """Return the enforced policy, re-reading either input whenever it has changed.

    Fails closed: a plan or a configuration the proxy cannot honour stops the affected
    traffic rather than being served under the last known-good policy.
    """
    global _policy_cache, _policy_error, _policy_error_logged

    try:
        stamp = (_file_stamp(POLICY_PATH), _file_stamp(KIMI_CONFIG_PATH))
    except OSError as exc:
        raise _refuse(f"policy inputs are unreadable: {exc}", exc) from exc

    if _policy_cache is not None and _policy_cache[0:2] == stamp:
        return _policy_cache[2]

    try:
        policy = load_runtime_policy()
        validate_policy(policy)
    except (KeyError, TypeError, ValueError, PolicyDrift, RuntimeError) as exc:
        raise _refuse(str(exc), exc) from exc

    if _policy_error is not None:
        event("policy_drift_clear")
    _policy_error = None
    _policy_error_logged = False
    _policy_cache = (stamp[0], stamp[1], policy)
    # Counter numbers move with the plan; the objects holding live reservations do not.
    enforcement.sync(policy)
    local_engines.sync(policy)
    return policy


BASELINE_POLICY = load_runtime_policy()
validate_policy(BASELINE_POLICY)


def estimate_input_tokens(body: bytes) -> tuple[int, int]:
    """Rough input-token count, charging media separately instead of by base64 length.

    Base64 payloads are ~4/3 characters per source byte but only a few hundred
    model tokens, so counting them as text would reject valid multimodal requests.
    """
    media = 0

    def _drop(match: re.Match[bytes]) -> bytes:
        nonlocal media
        media += 1
        return b""

    stripped = DATA_URL.sub(_drop, body)
    return len(stripped) // 4 + media * MEDIA_TOKEN_ESTIMATE, media


def priced_reservation(lane: LanePolicy, estimate: int) -> int:
    """What one request is charged for its fair-use permit, from what it is actually carrying.

    A lane's own reservation is the worst case its input cap and output clamp allow, which is the
    right number for proving at startup that the lane can be served at all and the wrong one for
    admitting a request that uses a tenth of its window. NRP's aggregate and exclusivity rules are
    both written about the context a request utilizes, so charging the worst case makes a short
    request on a wide lane look large enough to run alone and hold the whole allowance while it
    does not need it.

    The estimate is the same figure the input guard already measured, and the lane reservation
    stays the ceiling: a price may be fairer than the worst case, never bigger than it. That
    ordering is what keeps every startup check that was proved against the static reservation
    true of the charged one.
    """
    return min(lane.reservation, max(estimate, 1) + lane.output_clamp)


def authorize_client(request: web.Request) -> None:
    supplied = request.headers.get("Authorization", "")
    if not hmac.compare_digest(supplied, f"Bearer {INTERNAL_BEARER_TOKEN}"):
        raise web.HTTPUnauthorized()


def _object_no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _wire_bytes(payload: object) -> bytes:
    """Serialize one request body for the upstream, with the options every outbound body shares.

    ``ensure_ascii`` is off, and not for tidiness: the default escapes every non-ASCII character
    to a six-byte ``\\uXXXX``, so a conversation not written in English leaves at up to twice the
    bytes its own text occupies. Measured on a live long-lane request, the body grew 10,387 bytes
    between arriving here and being dispatched, for nothing but that escaping. JSON text is UTF-8
    by RFC 8259 and the payload parses back identically either way, so escaping buys nothing while
    this particular upload sits on the critical path to a gateway that stops waiting at sixty
    seconds.
    """
    return json.dumps(payload, separators=(",", ":"), allow_nan=False, ensure_ascii=False).encode()


#: Roles that a chat template may accept only ahead of any conversation turn. A gateway rejects
#: them anywhere else rather than guessing what the author meant by it.
LEADING_ONLY_ROLES = frozenset({"system", "developer"})


def normalize_leading_roles(payload: dict, lane: LanePolicy) -> list[int]:
    """Demote any system-role message that arrives after the conversation has begun.

    A client that asks the model to correct a rejected tool call has a reason to speak again
    late in the array, and the obvious way to write that is a `system` message, which is the
    role every provider reserves for the block before the first turn. The upstream then refuses
    the *whole request* with a 400 that no retry can answer, because the retry rebuilds the same
    array: one malformed message at the end costs the session every turn after it.

    Only the role label changes, so the text keeps its exact position in the history and the
    model reads the sentence in the same place it would have. `user` is the demotion target
    because it is the one role a template accepts anywhere, and an instruction to the model
    arriving as a user turn is not a privilege change: it carries no more authority than the
    tool output already sitting beside it. Nothing is reordered, merged, or dropped, and a
    request whose leading block is well formed is returned untouched.
    """
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return []
    demoted: list[int] = []
    began = False
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            began = True
            continue
        role = message.get("role")
        if role in LEADING_ONLY_ROLES:
            if began:
                message["role"] = "user"
                demoted.append(index)
            continue
        began = True
    if demoted:
        event(
            "roles_normalized",
            ("lane", "demoted", "indices"),
            lane=lane.name,
            demoted=len(demoted),
            indices=demoted[:8],
            messages=len(messages),
        )
    return demoted


def rewrite_model(body: bytes, request: web.Request, lane: LanePolicy) -> bytes:
    """Validate a chat request and rebind it to the model and clamp this lane was sold.

    The client's alias is deliberately discarded: the route a request arrived on is the
    only thing that decides which model it reaches, so a body cannot ask for a lane with a
    bigger window or a longer output than the reservation that was charged for it.
    """
    if request.method != "POST" or request.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType(text="chat requests require application/json")
    try:
        payload = json.loads(
            body,
            object_pairs_hook=_object_no_duplicates,
            parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)),
        )
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        raise web.HTTPBadRequest(text="invalid JSON request") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        raise web.HTTPBadRequest(text="request must contain a messages array")
    if "model" in payload and not isinstance(payload["model"], str):
        raise web.HTTPBadRequest(text="model must be a string")
    limits = [name for name in ("max_tokens", "max_completion_tokens") if name in payload]
    if len(limits) == 2 and payload[limits[0]] != payload[limits[1]]:
        raise web.HTTPBadRequest(text="conflicting output token limits")
    for name in limits:
        value = payload[name]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise web.HTTPBadRequest(text=f"{name} must be a positive integer")
        payload[name] = min(value, lane.output_clamp)
    if not limits:
        payload["max_completion_tokens"] = lane.output_clamp
    # Output tokens are what the provider meters itself, so measured usage beats estimation.
    if REQUEST_USAGE and USAGE_SUPPORTED and payload.get("stream") is True:
        payload.setdefault("stream_options", {"include_usage": True})
    payload["model"] = lane.model
    normalize_leading_roles(payload, lane)
    if lane.sends_cache_salt:
        payload["cache_salt"] = CACHE_SALT
    return _wire_bytes(payload)


class _Missing:
    """Sentinel distinguishing "the engine said nothing" from "the engine said ``None``"."""


_MISSING = _Missing()


@dataclass(frozen=True)
class EngineStatusReader:
    """How one engine protocol reports the facts the plan must be re-checked against.

    ``expected`` returns (key, wanted) pairs and ``locate`` says where this engine puts that key,
    because llama.cpp nests the context length under ``default_generation_settings`` while the
    harness worker reports it flat. Everything else - byte bounds, the type-identity comparison, the
    awake test - is shared, and that shared part is the reason this is a table and not two methods.
    """

    path: str
    expected: Any
    locate: Any = staticmethod(lambda props, key: props.get(key, _MISSING))
    is_sleeping: Any = staticmethod(lambda props: props.get("is_sleeping") is not False)
    is_stale_build: Any = staticmethod(
        lambda props, engine: str(engine.get("build_commit") or "")
        not in str(props.get("build_info", ""))
    )


def _llama_expected(props: dict, engine: dict) -> list[tuple[str, Any]]:
    settings = props.get("default_generation_settings")
    if not isinstance(settings, dict):
        raise LocalEngineUnavailable("engine properties omit generation settings")
    return [
        ("model_alias", engine["model_alias"]),
        ("model_path", engine["model_path"]),
        ("total_slots", engine["sequences"]),
        ("context_tokens", engine["context_tokens"]),
    ]


def _worker_expected(props: dict, engine: dict) -> list[tuple[str, Any]]:
    if not isinstance(props.get("settings"), dict):
        raise LocalEngineUnavailable("engine status omits its effective settings")
    pairs = [
        ("model", engine["model_alias"]),
        ("model_path", engine["model_path"]),
        ("sequences", engine["sequences"]),
        ("context_tokens", engine["context_tokens"]),
        ("fingerprint", engine["fingerprint"]),
        ("launch_identity", engine["snapshot_id"]),
    ]
    # Identity fields the plan may or may not carry, depending on manifest schema. Only compare a
    # field both sides have: an engine that predates tokenizer identity reporting is not made
    # wrong by the plan asking for a number it never published.
    for key in ("protocol_version", "artifact_format", "tokenizer_identity", "template_identity"):
        want = engine.get(key)
        if want is not None and key in props:
            pairs.append((key, want))
    return pairs


#: Engine kind -> how to read its status. A kind absent here cannot serve traffic.
ENGINE_STATUS_READERS: dict[str, EngineStatusReader] = {
    "llama_cpp": EngineStatusReader(
        path="/props",
        expected=_llama_expected,
        # llama.cpp keeps the enforced per-slot context in its generation-settings block.
        locate=staticmethod(
            lambda props, key: (
                (props.get("default_generation_settings") or {}).get("n_ctx", _MISSING)
                if key == "context_tokens"
                else props.get(key, _MISSING)
            )
        ),
    ),
    "mlx_lm": EngineStatusReader(
        path="/v1/harness/status",
        expected=_worker_expected,
        # A worker with no sleep mode reports ``ready``; absence of the key must not read as asleep.
        is_sleeping=staticmethod(lambda props: props.get("ready") is False),
        is_stale_build=staticmethod(
            lambda props, engine: (
                engine.get("runtime_identity") is not None
                and props.get("runtime_identity") != engine.get("runtime_identity")
            )
        ),
    ),
}


class LocalEngineUnavailable(RuntimeError):
    """An individual local engine could not prove its serving capacity."""


async def local_metadata(
    session: ClientSession, lane: LanePolicy, path: str, body: bytes | None = None
) -> dict:
    """Read authenticated engine metadata with independent time and response bounds."""
    headers = {
        "Authorization": f"Bearer {upstream_credential(lane.secret_name)}",
        "Accept-Encoding": "identity",
        "Content-Type": "application/json",
    }
    try:
        async with session.request(
            "GET" if body is None else "POST",
            f"{lane.base_url}{path}",
            data=body,
            headers=headers,
            allow_redirects=False,
            timeout=ClientTimeout(total=LOCAL_PREPARATION_TIMEOUT, connect=5),
        ) as response:
            if response.status != 200:
                raise LocalEngineUnavailable(f"engine {path} returned HTTP {response.status}")
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise LocalEngineUnavailable(f"engine {path} returned compressed metadata")
            if response.content_length is not None and (
                response.content_length > LOCAL_METADATA_BYTES
            ):
                raise LocalEngineUnavailable(f"engine {path} exceeded metadata byte limit")
            data = bytearray()
            async for chunk in response.content.iter_chunked(8192):
                data.extend(chunk)
                if len(data) > LOCAL_METADATA_BYTES:
                    raise LocalEngineUnavailable(f"engine {path} exceeded metadata byte limit")
            payload = json.loads(
                data,
                object_pairs_hook=_object_no_duplicates,
                parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)),
            )
            if not isinstance(payload, dict):
                raise ValueError("metadata must be an object")
            return payload
    except (ClientError, TimeoutError, ValueError) as exc:
        raise LocalEngineUnavailable(f"engine {path} metadata unavailable or malformed") from exc


class LocalEngines:
    """Serialize bounded preparation per engine, apart from inference permits.

    Also the owner of the fatal latch. A poisoned backend keeps answering ``/props`` after it can no
    longer compute, so a liveness-shaped observation must never be able to un-fail it: the latch is
    keyed on the engine's resolved fingerprint plus the launch's snapshot id, and the only thing
    that clears it is a *different* engine record - a genuine relaunch - rather than a healthy
    metadata read from this one.
    """

    def __init__(self) -> None:
        self.preparation: dict[str, asyncio.Semaphore] = {}
        self.status: dict[str, dict] = {}
        self.plans: dict[str, str] = {}
        #: engine_id -> the identity record this failure was latched against.
        self.fatal: dict[str, dict] = {}
        #: engine_id -> monotonically increasing counter of observations that said "unusable".
        #: Kept apart from :attr:`fatal` because a hang has to accumulate evidence before it earns
        #: a latch, and a latch is not reversible once set.
        self.suspect: dict[str, int] = {}
        #: engine_id -> when a generation on this engine last produced real content.
        self.progress_at: dict[str, float] = {}
        # NOTE: there is deliberately no `active` permit counter here. One was declared, documented
        # as the reason health exists, read by liveness(), and never written — so every engine
        # reported zero permits in use forever. A health figure that is always the reassuring one is
        # worse than no figure. Reporting it truthfully needs the release-acknowledgement work in
        # the cancellation plan step (the proxy currently frees capacity on a counter decrement,
        # not when the engine actually lets go); until then the field is absent rather than false.

    def sync(self, policy: RuntimePolicy) -> None:
        signatures = {
            key: json.dumps(engine, sort_keys=True) for key, engine in policy.engines.items()
        }
        self.status = {
            key: value
            for key, value in self.status.items()
            if signatures.get(key) == self.plans.get(key)
        }
        # A re-rendered plan for the *same* engine is a policy refresh, not a restart, so the latch
        # has to survive it; only an engine whose identity actually changed is a new process worth
        # trusting again. Comparing the identity fields rather than the whole signature is
        # deliberate - the plan dict also carries observations, which change on every poll.
        self.fatal = {
            key: value
            for key, value in self.fatal.items()
            if key in signatures and value == self.identity_of(policy, key)
        }
        self.suspect = {key: count for key, count in self.suspect.items() if key in signatures}
        self.plans = signatures

    @staticmethod
    def identity_of(policy: RuntimePolicy, engine_id: str) -> dict:
        """The fields that identify this engine *process*, as opposed to how it is configured."""
        engine = policy.engines.get(engine_id) or {}
        return {
            "fingerprint": engine.get("fingerprint"),
            "snapshot_id": engine.get("snapshot_id"),
        }

    def is_fatal(self, policy: RuntimePolicy, engine_id: str) -> dict | None:
        """The latch record for this engine, or ``None`` when it is not latched.

        Checked against the live plan every time rather than cached, so an engine that was replaced
        under a relaunch stops being fatal because its identity changed, not because anything
        re-decided the earlier failure was wrong.
        """
        record = self.fatal.get(engine_id)
        if record is None:
            return None
        return None if record != self.identity_of(policy, engine_id) else record

    def latch_fatal(self, policy: RuntimePolicy, engine_id: str, reason: str) -> None:
        """Declare this engine incapable of computation until it is genuinely replaced."""
        self.fatal[engine_id] = self.identity_of(policy, engine_id)
        self.status[engine_id] = {"status": "fatal", "reason": reason}
        event("local_engine_fatal", lane="*", engine=engine_id, reason=reason)

    async def note_suspected_hang(
        self, policy: RuntimePolicy, engine_id: str, reason: str, limit: int
    ) -> bool:
        """Count one pre-header hang, and latch once the evidence is past the bound.

        One timeout is a slow engine; the recorded incident was the same request refused over and
        over while metadata stayed polite, and only a count distinguishes them. Latching on the
        first would make a long prefill fatal, which is the opposite error.
        """
        count = self.suspect.get(engine_id, 0) + 1
        self.suspect[engine_id] = count
        if count < limit:
            event(
                "local_engine_suspect",
                engine=engine_id,
                reason=reason,
                count=count,
                limit=limit,
            )
            return False
        self.latch_fatal(policy, engine_id, f"{reason} (after {count} attempts)")
        return True

    def note_computed(self, engine_id: str) -> None:
        """A generation genuinely produced something, so the hang tally starts over.

        This resets suspicion and *only* suspicion. Clearing a latch here would reintroduce the
        exact defect: it is a liveness-shaped observation, and liveness is not what was in doubt.
        """
        self.progress_at[engine_id] = time.monotonic()
        if self.suspect.pop(engine_id, None) is not None:
            event("local_engine_suspect_cleared", engine=engine_id)

    def liveness(self, engine_id: str) -> dict:
        """What this engine is doing now, as far as the proxy can see.

        Deliberately reports ``None`` rather than a guess when nothing has been observed: a health
        endpoint that invents a timestamp turns "we have not asked this engine anything yet" into
        "this engine is fine", which is the class of false reassurance this whole change set is a
        rejection of.
        """
        last = self.progress_at.get(engine_id)
        return {
            "seconds_since_last_completion": (
                round(time.monotonic() - last, 1) if last is not None else None
            ),
            "hang_observations": self.suspect.get(engine_id, 0),
            "fatal": engine_id in self.fatal,
        }

    def semaphore(self, engine_id: str) -> asyncio.Semaphore:
        return self.preparation.setdefault(engine_id, asyncio.Semaphore(1))

    async def verify(self, session: ClientSession, lane: LanePolicy, engine: dict) -> None:
        """Attest the running engine against the plan, through the normalizer its protocol names.

        The status path and the field mapping are chosen by the engine kind recorded in the plan, so
        adding an engine means adding a reader here rather than a branch inside this comparison.
        llama.cpp answers ``/props`` and nothing is invented for it; the harness worker answers its
        own status document, which is why neither engine has to implement the other's surface.
        """
        kind = str(engine.get("engine_kind") or "llama_cpp")
        reader = ENGINE_STATUS_READERS.get(kind)
        if reader is None:
            # An engine kind this proxy has never heard of is not an engine that is healthy. A
            # silently-defaulted comparison would attest nothing at all.
            raise LocalEngineUnavailable(f"no status reader for engine kind {kind!r}")
        props = await local_metadata(session, lane, reader.path)
        pairs = reader.expected(props, engine)
        for key, value in pairs:
            actual = reader.locate(props, key)
            if actual is _MISSING:
                raise LocalEngineUnavailable(f"engine omits {key}")
            if actual != value or type(actual) is not type(value):
                raise LocalEngineUnavailable(f"engine {key} differs from the resolved plan")
        if reader.is_sleeping(props):
            raise LocalEngineUnavailable("engine is not awake")
        if reader.is_stale_build(props, engine):
            raise LocalEngineUnavailable("engine build differs from the resolved plan")

    def refusal(self, lane: LanePolicy, reason: str, *, retryable: bool) -> web.HTTPException:
        """Fail one local request, with or without an invitation to try again.

        ``retryable`` is the whole difference between this method and a plain 503. The recorded
        incident was an endless loop, and a ``Retry-After`` header is precisely what a client
        configured to retry forever needs in order to keep going, so a terminal verdict has to
        withhold it rather than merely word the text differently.
        """
        headers = {"Retry-After": "5"} if retryable else {}
        return web.HTTPServiceUnavailable(text=reason, headers=headers)

    def failed(
        self, lane: LanePolicy, exc: LocalEngineUnavailable, *, retryable: bool = True
    ) -> web.HTTPServiceUnavailable:
        # Report the degradation without ever overwriting a latch: "unavailable" is a state an
        # operator (and the retry loop) reads as temporary, and a latched engine is not that.
        if self.status.get(lane.engine_id, {}).get("status") != "fatal":
            self.status[lane.engine_id] = {"status": "unavailable", "reason": str(exc)}
        event("local_engine_unavailable", lane=lane.name, engine=lane.engine_id, reason=exc)
        return self.refusal(lane, f"local engine unavailable: {exc}", retryable=retryable)

    def refuse_if_fatal(self, request: web.Request, lane: LanePolicy) -> None:
        """Stop a latched engine from being re-dispatched, by any caller, at any point.

        Called before every engine contact rather than only once per request, because the plan's
        own lesson is that the cheap probe keeps succeeding: an engine that is latched will happily
        answer ``/props`` and hand back a token count for a request it cannot possibly serve.
        """
        policy = current_policy()
        record = self.is_fatal(policy, lane.engine_id) if lane.engine_id else None
        if record is None:
            return
        reason = str(self.status.get(lane.engine_id, {}).get("reason", "engine latched fatal"))
        raise self.refusal(lane, f"local engine failed permanently: {reason}", retryable=False)

    async def prepare(
        self, request: web.Request, lane: LanePolicy, engine: dict, body: bytes
    ) -> tuple[bytes, int, int]:
        queued = time.monotonic()
        async with self.semaphore(lane.engine_id):
            # Inside the semaphore and before anything else: a queued request that was admitted
            # while the engine was still healthy must not reach the wire after the latch closed.
            self.refuse_if_fatal(request, lane)
            event(
                "local_prepare",
                lane=lane.name,
                engine=lane.engine_id,
                queue_ms=round((time.monotonic() - queued) * 1000),
            )
            try:
                await self.verify(request.app[CLIENT], lane, engine)
                result = await local_metadata(
                    request.app[CLIENT], lane, "/v1/chat/completions/input_tokens", body
                )
                tokens = result.get("input_tokens")
                if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
                    raise LocalEngineUnavailable("engine returned an invalid input token count")
            except LocalEngineUnavailable as exc:
                raise self.failed(lane, exc) from exc
            if self.status.get(lane.engine_id, {}).get("status") != "fatal":
                self.status[lane.engine_id] = {
                    "status": "ready",
                    "context_tokens": lane.context,
                    "sequences": engine["sequences"],
                }

        if tokens >= lane.context:
            stats.guard_rejections += 1
            event(
                "local_context_rejected",
                lane=lane.name,
                engine=lane.engine_id,
                input_tokens=tokens,
                context_tokens=lane.context,
            )
            raise web.HTTPRequestEntityTooLarge(
                lane.context - 1,
                tokens,
                text="local context is full; compact the conversation or shorten the input",
            )
        payload = json.loads(body)
        remaining = lane.context - tokens
        limits = [key for key in ("max_tokens", "max_completion_tokens") if key in payload]
        output = min([remaining] + [payload[key] for key in limits])
        for key in limits:
            payload[key] = output
        event(
            "local_capacity",
            lane=lane.name,
            engine=lane.engine_id,
            input_tokens=tokens,
            output_tokens=output,
            context_tokens=lane.context,
        )
        return _wire_bytes(payload), tokens, output

    async def before_dispatch(self, request: web.Request, lane: LanePolicy) -> None:
        if lane.engine_id is None:
            return
        engine = current_policy().engines[lane.engine_id]
        async with self.semaphore(lane.engine_id):
            # This is the *preparation* check, ahead of the execution queue: it refuses a request
            # whose engine is already latched before the queue is entered at all, which is the
            # cheap win. It cannot see a latch closed during the queue wait, and does not try to —
            # :meth:`refuse_if_fatal` runs again immediately after admission for that. Splitting
            # the two keeps the status round trip below off the execution slot while still
            # refusing before the wire.
            self.refuse_if_fatal(request, lane)
            # The second attestation per request is deliberate and not folded into the first.
            # Preparation and dispatch are separated in time by a queue wait that can be long, and
            # the resource behind this check is a local process the operator can restart under us;
            # an engine that came back with a different slot count is a different engine. Caching
            # the first result would trade a real restart-detection guarantee for one round trip on
            # a path that is already serialized per engine and bounded by LOCAL_PREPARATION_TIMEOUT.
            try:
                await self.verify(request.app[CLIENT], lane, engine)
            except LocalEngineUnavailable as exc:
                raise self.failed(lane, exc) from exc


local_engines = LocalEngines()


@dataclass
class Eviction:
    """What one body's eviction did, for the record and for nothing else.

    ``seen`` and ``pending`` exist because ``images`` alone cannot answer the question a stalled
    multimodal session actually asks. A zero there means either that nothing in the body was old
    enough to rewrite, or that the rewrite never fired — and those want opposite fixes. Read them
    together: images seen but not rewritten is the normal shape of a request whose attachments the
    model has not been shown yet, and it is ``pending`` that says so.

    ``bytes_noticed`` is the text written in place of the bytes removed, which is what makes a
    body's projected size computable without serialising it twice.
    """

    images: int = 0
    bytes_freed: int = 0
    handles: tuple[str, ...] = ()
    #: Inline and remote image references found in a body this pass parsed.
    seen: int = 0
    #: Of those, the ones still ahead of the last assistant turn: large enough to be worth
    #: rewriting, and not yet old enough for the rule to touch them.
    pending: int = 0
    #: Of ``images``, the ones the size backstop rewrote rather than the assistant-turn rule.
    forced: int = 0
    bytes_noticed: int = 0

    def __bool__(self) -> bool:
        return self.images > 0

    @property
    def projected(self) -> int:
        """What a body of ``body_bytes`` will weigh once these rewrites are serialised.

        A projection, not a measurement: it counts the note text as written rather than as
        JSON-escaped, which is a couple of bytes per note against images of at least
        ``IMAGE_EVICTION_MIN_BYTES``. The backstop it feeds decides a megabyte question, so it
        does not need the last byte to be right, and re-serialising to find out would cost more
        than the answer.
        """
        return -self.bytes_freed + self.bytes_noticed


def _looks_like_mime(value: str) -> bool:
    """Whether a data URL prefix actually carries a media type.

    Deliberately strict: this value is interpolated into the note the model reads, and the
    alternative — trusting whatever precedes the comma — lets a malformed URL paste payload
    bytes back into the text written to save space.
    """
    return bool(re.fullmatch(r"image/[a-z0-9.+-]{1,32}", value.lower()))


def _part_text(part: object) -> str:
    if not isinstance(part, dict) or part.get("type") != "text":
        return ""
    text = part.get("text")
    return text if isinstance(text, str) else ""


def _last_assistant_index(messages: list) -> int:
    """The index of the final assistant turn, or -1 while the conversation has had none.

    This one number is the whole eviction rule. At or before it, every message is history the
    model has already been shown, so an image sitting there has been looked at and its bytes are
    now worth less than the handle that replaces them. After it lies the trailing run — the
    attachment the user has just pasted, and the tool results this very step exists to deliver —
    and pixels there are the only thing the model has to work from.

    The rule is monotone by construction: history only grows, so the boundary only moves forward,
    so an image once rewritten is never restored. Each image is therefore rewritten at most once,
    which keeps the request prefix stable afterwards instead of shifting a keep-newest-N window on
    every step and invalidating the provider's cache each time.

    What this deliberately stops requiring is prose. An earlier version counted an image answered
    only once some later assistant turn had said something in text about it, and that misjudged
    the workload this exists for: a vision agent's first move after an image is a crop read or a
    zoom, not a paragraph, so the largest attachment in the session rode every one of those steps.
    Measured on the request that motivated this, 4.17 MB of a 4.22 MB body was base64 that a
    tool-call turn had already made redundant. Reasoning the model shows nowhere and tool calls it
    acts on are both evidence it saw the image; only the pixels' absence can be corrected later,
    and only by the re-read handle this writes.
    """
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, dict) and message.get("role") == "assistant":
            return index
    return -1


def _image_urls_of(part: dict) -> list[str]:
    """Every inline url this image part carries, under either spelling.

    A part holding both field names with different images is malformed rather than rare, and
    replacing it after hashing only the first would destroy the second without a trace.
    """
    urls = []
    for name in IMAGE_PART_FIELD_NAMES:
        value = part.get(name)
        if isinstance(value, dict) and isinstance(value.get("url"), str):
            urls.append(value["url"])
    return urls


def _inline_payload(url: str) -> tuple[str, int, str] | None:
    """One image reference as (mime, base64 length, base64), or None if it is not worth writing.

    Kept apart from :func:`_eviction_note` because counting what a body carries must not pay for
    the digest: the pass that tallies ``seen`` and ``pending`` runs over every image in the
    request, including the ones the rule is about to leave alone.
    """
    if not url.startswith("data:"):
        # A remote reference is already small; the provider fetches it, we do not.
        return None
    head, comma, payload = url.partition(",")
    if not comma:
        return None
    size = len(payload)
    if size < IMAGE_EVICTION_MIN_BYTES:
        return None
    # Only trust a mime type that looks like one. `data:,<40000 chars>` has no separator, and
    # taking everything after `data:` as the type would paste the payload straight back into
    # the note we are writing to save space.
    declared = head[5:].split(";", 1)[0]
    mime = declared if _looks_like_mime(declared) else "unknown"
    return mime, size, payload


def _eviction_note(mime: str, size: int, payload: str) -> tuple[str, int, str]:
    """The replacement text for one inline image, the bytes it carried, and its handle."""
    # The digest is of the base64 exactly as it travelled, so the tool that resolves it can
    # re-encode a file on disk and compare, without needing to have seen this request.
    digest = hashlib.sha256(payload.encode()).hexdigest()[:IMAGE_HANDLE_PREFIX]
    handle = f"sha256:{digest}"
    # Named the way the client can actually find it. An MCP tool is surfaced as
    # `mcp__<server>__<tool>`, and an instruction to "call analyze_image" is a handle the model
    # has no way to act on if it never sees a tool by that bare name — which is exactly the
    # situation that produces the pointless re-read loop this note exists to prevent.
    # "may still be available", not "is": only images that live under the session's media
    # directories are guaranteed to resolve, and a crop the agent wrote to scratch space is
    # gone once that space is. Asserting availability the tool cannot promise is how an agent
    # ends up uselessly re-requesting bytes that no longer exist anywhere.
    note = (
        f"[image removed from context after analysis: {size} base64 chars, {mime}, "
        f'handle "{handle}". It may still be on this machine: call the analyze_image tool '
        f"(named mcp__images__analyze_image wherever tools are namespaced) with "
        f'handle="{handle}" and prompt=<what you want from it> to see it again, '
        "then continue the task you were working on.]"
    )
    return note, size, handle


def _image_parts(messages: list) -> Iterator[tuple[int, list, int, dict]]:
    """Every image part in a conversation, with the content list and slot that hold it.

    Both passes walk this, and both must walk it in the same order: that agreement is what makes
    the backstop's "oldest first" the same oldest the assistant-turn rule would have reached
    first, so a body whose images are old enough to trim is never trimmed out of order.
    """
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for position, part in enumerate(content):
            if isinstance(part, dict) and part.get("type") == "image_url":
                yield index, content, position, part


def _evict_part(
    content: list, position: int, part: dict, notes: list[tuple[str, int, str]], report: Eviction
) -> None:
    """Swap one image part for the text replacing it, and book what that changed."""
    text = "\n".join(entry[0] for entry in notes)
    existing = _part_text(part)
    # Built fresh rather than copied: a copied part would carry `detail` or
    # `cache_control` over from the image block onto a text block, where they are not
    # legal and a strict validator rejects them.
    replacement: dict[str, object] = {"type": "text"}
    replacement["text"] = f"{existing}\n{text}" if existing else text
    content[position] = replacement
    for note, size, handle in notes:
        report.images += 1
        report.bytes_freed += size
        report.bytes_noticed += len(note)
        report.handles += (handle,)


def evict_seen_images(payload: dict) -> Eviction:
    """Replace inline images an assistant turn has already followed with re-read handles.

    Mutates the parsed body in place. Content parts are swapped text-for-image; no message is
    added, removed, reordered, or re-roled, so message count, ordering, and every
    ``tool_call_id`` pairing survive untouched. Returning the count lets the caller decide
    whether the body actually needs re-serialising.
    """
    report = Eviction()
    messages = payload.get("messages")
    if not isinstance(messages, list) or not IMAGE_EVICTION_ENABLED:
        return report

    boundary = _last_assistant_index(messages)
    for index, content, position, part in _image_parts(messages):
        # Strictly before the boundary: the turn at the boundary has not itself been answered
        # yet, so anything it carries is still the model's present, not its past.
        behind = index < boundary
        notes = []
        for url in _image_urls_of(part):
            report.seen += 1
            inline = _inline_payload(url)
            if inline is None:
                continue
            if not behind:
                report.pending += 1
                continue
            notes.append(_eviction_note(*inline))
        if notes:
            _evict_part(content, position, part, notes, report)

    return report


def _force_oldest_images(payload: dict, report: Eviction, body_bytes: int) -> None:
    """Size backstop: rewrite the oldest images still in the body until it fits again.

    The assistant-turn rule cannot reach the trailing run, so a request that is large because of
    images the model has *not* been shown yet — a board of references pasted at once, or one tool
    turn's worth of screenshots — is beyond it altogether. This trims those oldest-first and
    always keeps the newest image part, because the one the model is being asked about now is the
    one whose absence changes its answer rather than merely costing it a re-read.

    A body whose newest image alone exceeds the limit is still sent whole. Shrinking it is not
    this proxy's job, and refusing the request would trade a slow turn for no turn.

    Mutates ``report``, which is why it takes one rather than returning one: the two passes are
    one rewrite of one body, and the caller must re-serialise on the combined result.
    """
    limit = IMAGE_EVICTION_FALLBACK_BYTES
    if limit <= 0 or body_bytes + report.projected <= limit:
        return

    candidates = []
    for _index, content, position, part in _image_parts(payload.get("messages") or []):
        inlines = [inline for inline in map(_inline_payload, _image_urls_of(part)) if inline]
        if inlines:
            candidates.append((content, position, part, inlines))

    # The last one stays: see the docstring.
    for content, position, part, inlines in candidates[:-1]:
        notes = [_eviction_note(*inline) for inline in inlines]
        report.forced += len(notes)
        _evict_part(content, position, part, notes, report)
        if body_bytes + report.projected <= limit:
            return


def evict_body_images(body: bytes) -> tuple[bytes, Eviction]:
    """Evict from a raw request body, returning the bytes to forward.

    The substring guard first: a body with no image part is not parsed a second time and is
    forwarded exactly as it arrived. A body that parses but evicts nothing also comes back
    untouched, because re-serialising it would perturb key order and byte count for no gain.
    Anything that fails to parse is passed through for ``rewrite_model`` to reject on the
    request path, where the error is the caller's business.

    Both passes run before that second decision, so a body the size backstop alone trimmed is
    still re-serialised exactly once, and a body neither pass touched still leaves byte for byte.
    """
    if not IMAGE_EVICTION_ENABLED:
        return body, Eviction()
    if not any(name.encode() in body for name in IMAGE_PART_FIELD_NAMES):
        return body, Eviction()
    try:
        # Same duplicate-key rule as rewrite_model: parsing leniently here would let a body
        # that rewrite_model must reject slip through once eviction had made it valid JSON
        # again, so the two paths would disagree about the same bytes.
        payload = json.loads(body, object_pairs_hook=_object_no_duplicates)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return body, Eviction()
    if not isinstance(payload, dict):
        return body, Eviction()

    report = evict_seen_images(payload)
    _force_oldest_images(payload, report, len(body))
    if not report:
        return body, report
    try:
        return _wire_bytes(payload), report
    except (TypeError, ValueError):
        return body, Eviction()


def body_rejects_stream_usage(status: int, body: bytes) -> bool:
    return status == 400 and b"stream_options" in body


# ============================================================
# Rate counters: booked usage in a rolling window
# ============================================================


@dataclass(frozen=True)
class Cost:
    """What one request may cost, in every unit a provider might meter it in.

    The plan says which unit each ledger reads; this object is the one place that knows how
    much a request charges in each of them, so adding a metered unit is a change here and in
    the definition taxonomy rather than a search through the admission path.
    """

    input: int
    output: int

    def charge(self, unit: str) -> int:
        if unit == "requests":
            return 1
        if unit == "input_tokens":
            return self.input
        if unit == "total_tokens":
            return self.input + self.output
        return self.output

    def credit(self, unit: str, outcome: Attempt) -> int | None:
        """Measured cost once the response finished.

        ``None`` means nothing was measured in that unit, and the pessimistic charge stands
        for a fresh rolling window - the safe direction to be wrong in.
        """
        if unit == "requests":
            return 1
        if unit == "input_tokens":
            return outcome.prompt_tokens
        if unit == "total_tokens":
            if outcome.prompt_tokens is None or outcome.output_tokens is None:
                return None
            return outcome.prompt_tokens + outcome.output_tokens
        return credited_output(outcome)


def credited_output(outcome: Attempt) -> int | None:
    """What one attempt produced, measured where the gateway said so and estimated otherwise.

    The single definition of that rule: ``Cost.credit`` answers for a rate ledger through this, and
    the in-flight tally that feeds the dashboard's throughput series answers for the same attempt
    through this, so the two cannot drift into different opinions about what a request generated.
    ``None`` means nothing was creditable, which is not the same claim as zero.
    """
    if outcome.output_tokens is not None:
        return outcome.output_tokens
    return None if outcome.failure or outcome.stalled else outcome.estimated_output


@dataclass(eq=False)
class Booking:
    """One entry in a rolling rate window, charged in that ledger's unit.

    Identity comparison is deliberate: two bookings for the same amount and expiry
    must not be interchangeable when one of them is settled.
    """

    expires_at: float
    amount: int
    settled: bool = False
    pruned: bool = False


class RateLedger:
    """Rolling-window cap on one metered unit - output tokens, input tokens, total, or requests.

    A request books the largest charge its lane could plausibly incur before it starts,
    because its eventual size is genuinely unknown, and is then settled to measured usage.
    The gateway's own remaining-quota header wins whenever it reports less headroom than we
    do, for the units the header actually describes.
    """

    def __init__(
        self,
        capacity: int,
        unit: str = "output_tokens",
        *,
        window: float = RATE_WINDOW_SECONDS,
        clock=time.monotonic,
    ) -> None:
        if unit not in LEDGER_UNITS:
            raise RuntimeError(f"unknown rate unit {unit!r}")
        self.capacity = capacity
        self.unit = unit
        self.window = window
        self.clock = clock
        self.bookings: deque[Booking] = deque()
        self.committed = 0
        self.server_remaining: int | None = None
        self.server_expires_at: float = 0.0

    def charge(self, cost: Cost) -> int:
        """What one request books against this ledger, before any usage is known."""
        return cost.charge(self.unit)

    def credit(self, cost: Cost, outcome: Attempt) -> int | None:
        """Measured cost once a response is done; ``None`` keeps the pessimistic charge."""
        return cost.credit(self.unit, outcome)

    def _insert(self, booking: Booking) -> None:
        self.bookings.append(booking)
        self.bookings = deque(sorted(self.bookings, key=lambda item: item.expires_at))
        self.committed += booking.amount

    def _prune(self, now: float) -> None:
        while self.bookings and self.bookings[0].expires_at <= now:
            booking = self.bookings.popleft()
            self.committed -= booking.amount
            booking.pruned = True
        if self.server_remaining is not None and self.server_expires_at <= now:
            self.server_remaining = None

    def projected(self) -> int:
        self._prune(self.clock())
        return self.committed

    def available(self) -> int:
        now = self.clock()
        self._prune(now)
        room = self.capacity - self.committed
        if self.server_remaining is not None:
            room = min(room, self.server_remaining)
        return max(0, room)

    def note_server(self, headers) -> None:
        """Let the endpoint's own headroom win, for the unit it actually reports.

        A gateway quota header describes one meter: request-count headers for a request
        ledger, token-count headers for an output-token ledger. A ledger whose unit no
        header describes - an input-token cap on a gateway that meters output - keeps its
        own pessimistic bookings rather than borrowing a number that means something else.
        """
        if self.unit == "requests":
            remaining_key, reset_key = (
                "x-ratelimit-requests-remaining",
                "x-ratelimit-requests-reset",
            )
        elif self.unit == "output_tokens":
            remaining_key, reset_key = "x-ratelimit-remaining", "x-ratelimit-reset"
        else:
            return
        remaining = headers.get(remaining_key)
        if remaining is None:
            return
        try:
            value = int(float(remaining))
        except ValueError:
            return
        reset = headers.get(reset_key)
        try:
            seconds = float(reset) if reset is not None else RATE_WINDOW_SECONDS
        except ValueError:
            seconds = RATE_WINDOW_SECONDS
        now = self.clock()
        self.server_remaining = max(0, value)
        self.server_expires_at = now + min(max(seconds, 1.0), RATE_WINDOW_SECONDS * 2)

    def reserve(self, amount: int) -> Booking | None:
        now = self.clock()
        self._prune(now)
        if self.available() < amount:
            return None
        booking = Booking(expires_at=now + self.window, amount=amount)
        self._insert(booking)
        return booking

    def settle(self, booking: Booking | None, actual: int | None) -> None:
        """Replace a reservation with measured output, or drop it if nothing ran."""
        if booking is None or booking.settled:
            return
        booking.settled = True
        if actual is None:
            # The attempt may have generated output after its initial booking expired.
            # Unknown usage needs the same fresh window as measured usage, not a refund.
            actual = booking.amount
        now = self.clock()
        self._prune(now)
        if not booking.pruned:
            # Still inside the window: withdraw the pessimistic amount first.
            with contextlib.suppress(ValueError):
                self.bookings.remove(booking)
            self.committed -= booking.amount
        if actual <= 0:
            return
        booking.amount = actual
        booking.expires_at = now + self.window
        self._insert(booking)

    def wait_seconds(self) -> float:
        now = self.clock()
        self._prune(now)
        pending = [item.expires_at - now for item in self.bookings if item.expires_at > now]
        if self.server_remaining is not None:
            pending.append(self.server_expires_at - now)
        if not pending:
            return 1.0
        return min(60.0, max(1.0, min(pending)))

    def snapshot(self) -> dict:
        return {
            "capacity": self.capacity,
            "unit": self.unit,
            "committed": self.projected(),
            "available": self.available(),
            "server_remaining": self.server_remaining,
        }


# ============================================================
# Concurrent context and request count
# ============================================================


class FairUseGate:
    """Admission for one provider counter.

    A counter carries whichever of four constraints the provider publishes for its scope: an
    aggregate in-flight token budget, the published ceiling that budget was taken from, a
    threshold at or above which a single request must run alone, and a hard request-count
    ceiling. ``None`` means the provider stated nothing of that kind, so the constraint is
    simply absent - a provider with only a concurrency limit gets a counting semaphore, and one
    with only a token budget gets a bin.

    Lanes are not special-cased. A reservation that runs alone - because the provider says a
    request that large may not overlap anything, or because it is larger than the entire budget
    and so could not overlap anything even in principle - waits for an idle counter; everything
    else is admitted while the sum of live reservations stays inside the budget. A reservation
    is what one request was priced at rather than the largest its lane could ever be, so it is
    the request that decides whether it runs alone, not the route it arrived on.
    Which lane yields to which is a fairness choice, not a policy rule: subagents give way to a
    primary that is already queued, so an idle operator cannot be starved by a fan-out of
    children.
    """

    def __init__(
        self,
        counter_id: str,
        *,
        budget: int | None = None,
        ceiling: int | None = None,
        exclusive_at: int | None = None,
        limit: int | None = None,
        subagent_limit: int | None = None,
    ) -> None:
        self.counter_id = counter_id
        self.condition = asyncio.Condition()
        self.budget = budget
        self.ceiling = ceiling
        self.exclusive_at = exclusive_at
        self.limit = limit
        self.subagent_limit = subagent_limit
        self.reserved = 0
        self.active = 0
        self.active_primary = 0
        self.active_subagents = 0
        self.waiting_primary = 0

    def is_exclusive(self, reservation: int) -> bool:
        return self.exclusive_at is not None and reservation >= self.exclusive_at

    def runs_alone(self, reservation: int) -> bool:
        """Whether a reservation this size can only ever be served with the counter empty.

        Two independent reasons reach the same answer. The provider may say a request at or
        above its own threshold runs alone, or the request may simply be larger than the whole
        aggregate budget, in which case sharing is arithmetic rather than policy: nothing that
        ever finishes can make room for it, so admitting it beside anything would wait forever.
        Both cases stay compliant, because a provider's aggregate limit bounds requests held in
        combination, and a lone request within the published ceiling breaks no such bound.

        The second case is the common one in practice. The budget is the provider's fraction
        reduced by the declared margin, so any lane wide enough to reach the threshold also
        carries a band of requests that overshoot the margin while fitting the provider's own
        number, and per-request pricing puts real traffic in that band. Treating it as ordinary
        shared traffic instead of solitude strands those requests permanently, which is why
        :func:`validate_policy` requires the threshold to sit at or below the ceiling: the two
        rules together leave no price that can neither share nor run alone.
        """
        if self.is_exclusive(reservation):
            return True
        if self.budget is None or reservation <= self.budget:
            return False
        return self.ceiling is None or reservation <= self.ceiling

    def _admits(self, lane: str, reservation: int) -> bool:
        if self.limit is not None and self.active >= self.limit:
            return False
        if self.subagent_limit is not None and self.active_subagents >= self.subagent_limit:
            return False
        if self.runs_alone(reservation):
            return self.active == 0
        # Only children yield, and only to somebody else's turn: a primary-like request that
        # counted its own queue entry as a reason to wait could never be admitted at all.
        if lane == "subagent" and self.waiting_primary:
            return False
        return self.budget is None or self.reserved + reservation <= self.budget

    @contextlib.asynccontextmanager
    async def slot(self, lane: str, reservation: int) -> AsyncIterator[None]:
        primary_like = lane != "subagent"
        async with self.condition:
            if primary_like:
                self.waiting_primary += 1
            try:
                await self.condition.wait_for(lambda: self._admits(lane, reservation))
            finally:
                if primary_like:
                    self.waiting_primary -= 1
                    self.condition.notify_all()
            self.reserved += reservation
            self.active += 1
            if lane == "subagent":
                self.active_subagents += 1
            else:
                self.active_primary += 1
        try:
            yield
        finally:
            async with self.condition:
                self.reserved -= reservation
                self.active -= 1
                if lane == "subagent":
                    self.active_subagents -= 1
                else:
                    self.active_primary -= 1
                self.condition.notify_all()

    def snapshot(self) -> dict:
        return {
            "active": self.active,
            "active_primary": self.active_primary,
            "active_subagents": self.active_subagents,
            "waiting_primary": self.waiting_primary,
            "reserved_context": self.reserved,
            "context_budget": self.budget,
            "context_ceiling": self.ceiling,
            "exclusive_at": self.exclusive_at,
            "request_limit": self.limit,
            "subagent_limit": self.subagent_limit,
        }


class IngressGate:
    def __init__(self, active: int, queued: int):
        self.semaphore = asyncio.Semaphore(active)
        self.limit = active + queued
        self.pending = 0
        self.lock = asyncio.Lock()

    @contextlib.asynccontextmanager
    async def slot(self):
        async with self.lock:
            if self.pending >= self.limit:
                raise web.HTTPServiceUnavailable(headers={"Retry-After": "1"})
            self.pending += 1
        try:
            async with self.semaphore:
                yield
        finally:
            async with self.lock:
                self.pending -= 1


@dataclass
class Stats:
    rate_waits: int = 0
    guard_rejections: int = 0
    usage_unknown: int = 0
    usage_unsupported: int = 0
    deadline_stops: int = 0
    stream_stalls: int = 0
    #: Remote attempts refused by an intermediary's own clock rather than by the application.
    #: Counted live because the condition is invisible in every other number here: the retry
    #: normally completes, so no health state, failure rate, or recovery entry reports that a
    #: minute of wall clock and a full prefill were meanwhile spent getting nothing delivered.
    gateway_timeouts: int = 0
    policy_errors: int = 0
    # Seen and pending are the denominators that make images_evicted readable: zero evictions is
    # normal for a body whose attachments the model has not been shown yet, and is the whole bug
    # for one whose attachments it has. See ``Eviction``.
    images_seen: int = 0
    images_pending: int = 0
    images_evicted: int = 0
    images_forced: int = 0
    image_bytes_freed: int = 0
    #: Local generations that held a slot past their progress lease. Read beside the counters
    #: above, a nonzero count is what separates "the engine is slow" from "the engine is gone" -
    #: a distinction that did not exist anywhere in the log before.
    local_lease_expired: int = 0
    #: Local completions that carried a status the transport was happy with and no answer in
    #: them. This is the class the recorded incident reported as success.
    local_unusable_completions: int = 0


class Enforcement:
    """The live counter objects for one plan, keyed by the counter ids the plan publishes.

    Objects are reused across a reload and only their numbers move, because a reload happens
    while requests are in flight: a gate that was rebuilt would forget reservations it still
    has to release. Refreshing in place means the next admission is judged by the new policy
    while the old one is still paid back correctly.
    """

    def __init__(self) -> None:
        self.gates: dict[str, FairUseGate] = {}
        self.ledgers: dict[str, RateLedger] = {}

    def sync(self, policy: RuntimePolicy) -> None:
        fan_out = policy.limits.get("subagent_concurrency")
        wanted: set[str] = set()
        for counter_id, counter in sorted(policy.counters.items()):
            family = counter.get("family")
            lanes = counter.get("lanes") or []
            if family in {"context", "count"}:
                budget, ceiling, exclusive_at, limit = counter_limits(counter)
                subagent_limit = fan_out if "subagent" in lanes else None
                gate = self.gates.get(counter_id)
                if gate is None:
                    self.gates[counter_id] = FairUseGate(
                        counter_id,
                        budget=budget,
                        ceiling=ceiling,
                        exclusive_at=exclusive_at,
                        limit=limit,
                        subagent_limit=subagent_limit,
                    )
                else:
                    gate.budget = budget
                    gate.ceiling = ceiling
                    gate.exclusive_at = exclusive_at
                    gate.limit = limit
                    gate.subagent_limit = subagent_limit
                wanted.add(counter_id)
            elif family == "rate":
                capacity = counter.get("capacity")
                if not isinstance(capacity, int) or capacity <= 0:
                    continue
                unit = str(counter.get("unit") or "output_tokens")
                ledger = self.ledgers.get(counter_id)
                if ledger is None:
                    self.ledgers[counter_id] = RateLedger(capacity, unit)
                else:
                    ledger.capacity = capacity
                    ledger.unit = unit
                wanted.add(counter_id)
        for counter_id in set(self.gates) - wanted:
            del self.gates[counter_id]
        for counter_id in set(self.ledgers) - wanted:
            del self.ledgers[counter_id]

    def gates_for(self, lane: LanePolicy) -> tuple[FairUseGate, ...]:
        """Counters this lane must hold, in the one order every request takes them.

        Sorted counter-id order is what keeps two lanes that share counters from deadlocking:
        no request can be waiting on a counter another request has not yet tried to take.
        """
        return tuple(self.gates[key] for key in lane.counters if key in self.gates)

    def ledgers_for(self, lane: LanePolicy) -> tuple[tuple[str, RateLedger], ...]:
        return tuple((key, self.ledgers[key]) for key in lane.counters if key in self.ledgers)

    def book(self, lane: LanePolicy, cost: Cost) -> dict[str, Booking] | None:
        """Reserve usage on every rate counter this lane shares, or on none of them.

        Each ledger charges itself in its own unit from the same request, so a provider that
        meters both output tokens and requests sees one request booked once in each.
        """
        bookings: dict[str, Booking] = {}
        for counter_id, ledger in self.ledgers_for(lane):
            booking = ledger.reserve(ledger.charge(cost))
            if booking is None:
                for key, item in bookings.items():
                    self.ledgers[key].settle(item, 0)
                return None
            bookings[counter_id] = booking
        return bookings

    def settle(
        self,
        lane: LanePolicy,
        bookings: dict[str, Booking] | None,
        cost: Cost,
        outcome: Attempt | None,
    ) -> None:
        """Settle every booking in the unit its own ledger meters.

        ``outcome`` is None when no upstream work was dispatched, which refunds the
        charge entirely. Where a response reported nothing measurable in a ledger's unit, the
        pessimistic charge starts a fresh rolling window - the safe direction to be wrong.
        """
        for counter_id, booking in (bookings or {}).items():
            ledger = self.ledgers[counter_id]
            if outcome is None:
                ledger.settle(booking, 0)
                continue
            actual = ledger.credit(cost, outcome)
            if actual is None:
                stats.usage_unknown += 1
            ledger.settle(booking, actual)

    def wait_seconds(self, lane: LanePolicy) -> float:
        waits = [ledger.wait_seconds() for _key, ledger in self.ledgers_for(lane)]
        return max(waits) if waits else 1.0

    def is_exclusive(self, lane: LanePolicy) -> bool:
        """True when any counter this lane holds would serve it alone."""
        return any(gate.is_exclusive(lane.reservation) for gate in self.gates_for(lane))

    def price_runs_alone(self, lane: LanePolicy, reservation: int) -> bool:
        """True when a request priced this high may only be served against an empty counter.

        Judged on the price, not the lane: this is the question whose answer explains why a
        request had to wait for an idle counter at all, and a wide lane still serves short
        requests concurrently.
        """
        return any(gate.runs_alone(reservation) for gate in self.gates_for(lane))

    def snapshot(self) -> dict:
        gates = {counter_id: gate.snapshot() for counter_id, gate in sorted(self.gates.items())}
        ledgers = {
            counter_id: ledger.snapshot() for counter_id, ledger in sorted(self.ledgers.items())
        }
        return {"counters": gates, "rates": ledgers}


@contextlib.asynccontextmanager
async def admission(
    lane: LanePolicy, enforcement: Enforcement, reservation: int | None = None
) -> AsyncIterator[None]:
    """Hold every counter the plan says this lane's traffic is charged to.

    ``reservation`` is what this one request costs; omitting it charges the lane's worst case.
    Each gate adds and later releases the same figure it was handed, so the value is captured
    once here rather than recomputed, and an unbalanced ledger is impossible by construction.
    """
    cost = lane.reservation if reservation is None else reservation
    async with contextlib.AsyncExitStack() as stack:
        for gate in enforcement.gates_for(lane):
            await stack.enter_async_context(gate.slot(lane.name, cost))
        yield


enforcement = Enforcement()
enforcement.sync(BASELINE_POLICY)
ingress = IngressGate(1 + int(BASELINE_POLICY.limits.get("subagent_concurrency") or 1), MAX_QUEUED)
stats = Stats()
HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


def connection_headers(headers) -> set[str]:
    return {
        item.strip().lower() for item in headers.get("Connection", "").split(",") if item.strip()
    }


def filtered_request_headers(request: web.Request, api_key: str) -> dict[str, str]:
    blocked = (
        HOP_BY_HOP_HEADERS
        | connection_headers(request.headers)
        | {"host", "authorization", "content-length", "content-encoding", "accept-encoding"}
    )
    result = {name: value for name, value in request.headers.items() if name.lower() not in blocked}
    # The client's bearer is the harness's internal token; the provider key belongs to the
    # lane's credential and never leaves this process.
    result["Authorization"] = f"Bearer {api_key}"
    result["Content-Type"] = "application/json"
    # Usage is read out of the response stream, so it must not arrive compressed.
    result["Accept-Encoding"] = "identity"
    return result


def filtered_response_headers(headers) -> dict[str, str]:
    blocked = HOP_BY_HOP_HEADERS | connection_headers(headers) | {"content-length"}
    return {name: value for name, value in headers.items() if name.lower() not in blocked}


def clamp_retry_delay(seconds: float) -> float:
    return max(1.0, seconds) if math.isfinite(seconds) else 300.0


def retry_delay(response, attempt: int) -> float:
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        try:
            return clamp_retry_delay(float(retry_after))
        except ValueError:
            try:
                return clamp_retry_delay(
                    parsedate_to_datetime(retry_after).timestamp() - time.time()
                )
            except (TypeError, ValueError, OverflowError):
                pass
    reset = response.headers.get("x-ratelimit-reset")
    if reset:
        try:
            value = float(reset)
            if value > 100_000_000_000:
                value /= 1000
            return clamp_retry_delay(value - time.time() if value > 10_000_000 else value)
        except ValueError:
            pass
    return min(60.0, 2 ** min(max(attempt - 1, 0), 6)) + secrets.SystemRandom().uniform(0.0, 1.0)


# ============================================================
# Measured usage out of the response stream
# ============================================================


class UpstreamProtocolError(Exception):
    """A bounded, categorical failure; never include prompt or response text here."""

    def __init__(
        self,
        category: str = "invalid_response",
        status: int | None = None,
        *,
        from_payload: bool = False,
    ):
        super().__init__(category)
        self.category = category
        self.status = status
        #: Whether `status` was read out of a response body rather than off a status line. Only
        #: a status line is the provider's HTTP verdict on this request; a number inside a
        #: payload is in whatever namespace the gateway chose, and can arrive on a stream the
        #: transport already accepted with 200.
        self.from_payload = from_payload


class UsageScanner:
    """Incrementally validate SSE frames and measure generated text, including tool arguments."""

    def __init__(self, *, cap: int = 262144) -> None:
        self.cap = cap
        self.buffer = bytearray()
        self.completion_tokens: int | None = None
        self.prompt_tokens: int | None = None
        self.text_chars = 0
        self.overflowed = False
        self.error: UpstreamProtocolError | None = None
        self.events = 0
        self.done = False
        self.choices: set[int] = set()
        self.finished: dict[int, str] = {}
        self.useful = False
        # Reporting only. The validator decides pass/fail from useful, done and finished;
        # these three exist so a local completion can be named in the shared vocabulary
        # (content vs. reasoning-only vs. tool-only) without a second parser being written
        # beside this one - the drift the shared module exists to prevent.
        self.content_chars = 0
        self.reasoning_chars = 0
        self.tool_argument_chars = 0

    def feed(self, chunk: bytes) -> list[bytes]:
        if self.overflowed:
            return []
        self.buffer += chunk
        frames = []
        while match := re.search(rb"\r?\n\r?\n", self.buffer):
            end = match.end()
            if end > self.cap:
                self.overflowed = True
                break
            frame = bytes(self.buffer[:end])
            del self.buffer[:end]
            frames.append(frame)
            self._event(frame)
        if len(self.buffer) > self.cap or self.overflowed:
            self.buffer.clear()
            self.overflowed = True
            self.error = UpstreamProtocolError("response_limit")
        return frames

    def finish(self) -> None:
        # An unterminated event is not evidence of reported usage or completion.
        if self.buffer.strip():
            self.error = self.error or UpstreamProtocolError()
        self.buffer.clear()

    def validate(self) -> None:
        self.finish()
        if self.error:
            raise self.error
        if not self.done or not self.choices or self.choices != self.finished.keys():
            raise UpstreamProtocolError()
        if not self.useful and not all(x == "content_filter" for x in self.finished.values()):
            raise UpstreamProtocolError("empty_response")

    @staticmethod
    def data(raw: bytes) -> bytes:
        return b"\n".join(
            line[5:].removeprefix(b" ") for line in raw.splitlines() if line.startswith(b"data:")
        )

    def _event(self, raw: bytes) -> None:
        data = self.data(raw)
        if not data:
            return
        if self.done:
            self.error = UpstreamProtocolError()
            return
        if data.strip() == b"[DONE]":
            self.done = True
            return
        try:
            payload = json.loads(data)
            self.observe(payload)
        except (ValueError, UnicodeDecodeError, TypeError):
            self.error = UpstreamProtocolError()

    def observe(self, payload: object, *, streaming: bool = True) -> None:
        if not isinstance(payload, dict):
            raise ValueError("response is not an object")
        if payload.get("error") is not None:
            error = payload["error"]
            status = (
                error.get("code", error.get("status_code")) if isinstance(error, dict) else None
            )
            try:
                status = int(status)
            except (TypeError, ValueError):
                status = None
            self.error = UpstreamProtocolError("upstream_error", status, from_payload=True)
            return
        choices = payload.get("choices")
        if not isinstance(choices, list):
            raise ValueError("missing choices")
        self.events += 1
        usage = payload.get("usage")
        if isinstance(usage, dict):
            for source, target in (
                ("completion_tokens", "completion_tokens"),
                ("prompt_tokens", "prompt_tokens"),
            ):
                value = usage.get(source)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    setattr(self, target, value)
        for choice in choices:
            if not isinstance(choice, dict):
                raise ValueError("invalid choice")
            index = choice.get("index", 0)
            if not isinstance(index, int) or isinstance(index, bool):
                raise ValueError("invalid choice index")
            self.choices.add(index)
            reason = choice.get("finish_reason")
            if reason is not None:
                if not isinstance(reason, str) or not reason:
                    raise ValueError("invalid finish reason")
                if reason not in {
                    "stop",
                    "length",
                    "tool_calls",
                    "function_call",
                    "content_filter",
                }:
                    raise ValueError("unknown finish reason")
                self.finished[index] = reason
            source = choice.get("delta" if streaming else "message")
            if source is None and reason is not None:
                continue
            if not isinstance(source, dict):
                raise ValueError("missing completion message")
            for key in ("content", "reasoning_content"):
                value = source.get(key)
                if isinstance(value, str):
                    self.text_chars += len(value)
                    if key == "content":
                        self.content_chars += len(value)
                    else:
                        self.reasoning_chars += len(value)
                    if key == "content" and value:
                        self.useful = True
            calls = source.get("tool_calls") or []
            if not isinstance(calls, list):
                raise ValueError("invalid tool calls")
            if any(not isinstance(call, dict) for call in calls):
                raise ValueError("invalid tool call fragment")
            legacy = source.get("function_call")
            # A valid streaming fragment may carry only the tool id/index; its name
            # and argument fragments can arrive in later events.
            functions = [call["function"] for call in calls if call.get("function") is not None]
            if legacy is not None:
                functions.append(legacy)
            for function in functions:
                if not isinstance(function, dict):
                    raise ValueError("invalid function")
                for key in ("name", "arguments"):
                    value = function.get(key)
                    if isinstance(value, str):
                        self.text_chars += len(value)
                        self.tool_argument_chars += len(value)
                        self.useful = self.useful or bool(value)

    def estimated_output(self) -> int | None:
        if self.completion_tokens is not None or self.overflowed:
            return None
        return (self.text_chars + 3) // 4


async def health(_request: web.Request) -> web.Response:
    """Report the policy actually in force, and fail if it is no longer verifiable.

    A 5xx here keeps ``kimi-agent`` from starting against an unverifiable policy;
    a running agent is unaffected, because Compose only reads health at startup.
    """
    try:
        policy = current_policy()
    except PolicyDrift as exc:
        return web.json_response(
            {"status": "policy-drift", "policy_error": str(exc), **enforcement.snapshot()},
            status=503,
        )

    return web.json_response(
        {
            "status": "ok",
            "policy_enforced": True,
            **enforcement.snapshot(),
            # Which lane the main agent was launched on: the alias Kimi's default_model must
            # carry, and therefore the lane a session's own traffic is metered against.
            "agent_lane": policy.agent_lane,
            "subagent_limit": policy.limits.get("subagent_concurrency"),
            "providers": sorted(policy.providers),
            "credentials": sorted(
                {lane.secret_name for lane in policy.lanes.values()},
            ),
            "lanes": {
                lane: {
                    "alias": item.alias,
                    "provider": item.provider_name,
                    "model": item.model,
                    "endpoint": item.base_url,
                    "credential": item.secret_name,
                    "context": item.context,
                    "max_input": item.max_input,
                    "output_clamp": item.output_clamp,
                    "reservation": item.reservation,
                    "exclusive": enforcement.is_exclusive(item),
                    "counters": list(item.counters),
                    **(
                        {
                            "engine_id": item.engine_id,
                            "output_mode": item.output_mode,
                            "token_accounting": item.token_accounting,
                        }
                        if item.engine_id is not None
                        else {}
                    ),
                }
                for lane, item in policy.lanes.items()
            },
            "log": {
                # The host path is deliberately absent: this endpoint is reachable from the
                # agent container, and the log directory can hold request bodies. The operator
                # learns the path from the `log_file` line at launch, which goes to stdout.
                "container_directory": str(LOG_DIR),
                "unavailable": LOG_UNAVAILABLE,
                "max_bytes": LOG_MAX_BYTES,
                "backups": LOG_BACKUPS,
                "live_events": "all" if LIVE_ALL else sorted(LIVE_EVENTS),
            },
            "input_guard_percent": INPUT_GUARD_PERCENT,
            "sock_read_timeout_seconds": SOCK_READ_TIMEOUT,
            # Null, not a sentinel number: an operator reading this should be able to tell that
            # no wall clock is configured rather than decode a made-up one.
            "max_request_seconds": MAX_REQUEST_SECONDS or None,
            "usage_reporting_supported": USAGE_SUPPORTED,
            "recovery": recovery.snapshot(),
            **(
                {
                    "engines": {
                        engine_id: {
                            "context_tokens": engine["context_tokens"],
                            "sequences": engine["sequences"],
                            "capacity_strategy": engine["capacity_strategy"],
                            "memory_management": engine["memory_management"],
                            "native_context_tokens": engine["native_context_tokens"],
                            "serving_profile_id": engine.get("serving_profile_id"),
                            "validation_status": engine.get("validation_status"),
                            **local_engines.status.get(engine_id, {"status": "unverified"}),
                            # Reported beside the status rather than inside it, because they answer
                            # different questions and conflating them was the defect: ``status`` is
                            # what the last preparation found, this is what the engine is doing now.
                            # An engine can be "ready" from an hour ago while holding every slot
                            # with nothing arriving, and the Compose healthcheck asks this endpoint
                            # on a timer.
                            **local_engines.liveness(engine_id),
                        }
                        for engine_id, engine in policy.engines.items()
                    }
                }
                if policy.engines
                else {}
            ),
            "stats": {
                "rate_waits": stats.rate_waits,
                "guard_rejections": stats.guard_rejections,
                "usage_unknown": stats.usage_unknown,
                "usage_unsupported": stats.usage_unsupported,
                "deadline_stops": stats.deadline_stops,
                "stream_stalls": stats.stream_stalls,
                "gateway_timeouts": stats.gateway_timeouts,
                "local_lease_expired": stats.local_lease_expired,
                "local_unusable_completions": stats.local_unusable_completions,
                "policy_errors": stats.policy_errors,
                "images_seen": stats.images_seen,
                "images_pending": stats.images_pending,
                "images_evicted": stats.images_evicted,
                "images_forced": stats.images_forced,
                "image_bytes_freed": stats.image_bytes_freed,
            },
            "image_eviction": {
                "enabled": IMAGE_EVICTION_ENABLED,
                "min_base64_bytes": IMAGE_EVICTION_MIN_BYTES,
                "fallback_body_bytes": IMAGE_EVICTION_FALLBACK_BYTES or None,
            },
        }
    )


async def inflight_report(_request: web.Request) -> web.Response:
    """The requests being served right now, for the operator's board.

    Deliberately a separate endpoint rather than another block in `/healthz`: that reply is fetched
    by Compose's healthcheck on a timer and by the service check, neither of which has any use for
    a per-request table, and letting a health reply's size vary with load is how a health endpoint
    stops being cheap to poll.

    Unauthenticated, matching `/healthz`, and reachable only from the agent network. The one piece
    of request content here is a truncated SHA-256 of the newest user prompt, used as a grouping
    label; it is the same eight characters the proxy already writes to its own log line, and
    reversing it would require already knowing the prompt. Prompt text, headers, and credentials
    are absent by construction -- this handler has no access to the body at all.
    """
    return web.json_response(inflight.snapshot())


async def models(request: web.Request) -> web.Response:
    authorize_client(request)
    lane = current_policy().lanes[request.match_info["lane"]]
    return web.json_response({"object": "list", "data": [{"id": lane.model, "object": "model"}]})


async def chat(request: web.Request) -> web.StreamResponse:
    started = time.monotonic()
    authorize_client(request)
    # One id for everything this request causes, so that lines from the sessions sharing this
    # proxy can be separated afterwards. Each aiohttp handler runs in its own task, and a
    # ContextVar set here is visible only within that task's copy of the context.
    REQUEST_ID.set(secrets.token_hex(4))

    if request.query_string:
        raise web.HTTPBadRequest(text="query strings are not supported")

    if request.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise web.HTTPUnsupportedMediaType(text="compressed request bodies are not supported")

    lane_name = request.match_info["lane"]

    try:
        policy = current_policy()
    except PolicyDrift as exc:
        stats.policy_errors += 1
        raise web.HTTPServiceUnavailable(
            text=f"model policy is not currently enforced: {exc}",
            headers={"Retry-After": "5"},
        ) from exc

    lane = policy.lanes[lane_name]

    async with ingress.slot():
        inbound_body = await request.read()
        # The record that the request arrived at all, which is the first question a stalled
        # session asks and was previously only answerable by watching the gate counters move.
        event("request_received", lane=lane_name, input_bytes=len(inbound_body))

        # Eviction precedes pricing on purpose: the guard and the permit must describe the
        # request actually sent upstream. A body trimmed from 5 MB to 1.4 MB that is still
        # priced as 5 MB would be charged for bytes the provider never sees, and could be
        # forced to run alone for a size it no longer has.
        outbound_body, eviction = evict_body_images(inbound_body)
        stats.images_seen += eviction.seen
        stats.images_pending += eviction.pending
        # Emitted for any body that carried images, not only for one that shed any. A session
        # wedged on a multimodal request asks "is eviction running at all?", and the only honest
        # answer needs the case where the count moved and nothing was rewritten to be on the
        # record too; `images=0 pending=3` is that answer, and it is silent under the old gate.
        if eviction or eviction.seen:
            stats.images_evicted += eviction.images
            stats.images_forced += eviction.forced
            stats.image_bytes_freed += eviction.bytes_freed
            event(
                "images_evicted",
                (
                    "lane",
                    "images",
                    "forced",
                    "seen",
                    "pending",
                    "bytes_freed",
                    "body_bytes_before",
                    "body_bytes_after",
                ),
                lane=lane_name,
                images=eviction.images,
                forced=eviction.forced,
                seen=eviction.seen,
                pending=eviction.pending,
                bytes_freed=eviction.bytes_freed,
                body_bytes_before=len(inbound_body),
                body_bytes_after=len(outbound_body),
                handles=list(eviction.handles),
            )

        guard = lane.max_input * INPUT_GUARD_PERCENT // 100
        estimate, media = estimate_input_tokens(outbound_body) if lane.engine_id is None else (0, 0)
        if lane.engine_id is None and estimate > guard:
            stats.guard_rejections += 1
            # input_bytes stays the live field and keeps meaning "what the client sent", as it
            # did before eviction existed; the post-eviction size is alongside it, because after
            # eviction those are different numbers and only one of them tripped the guard.
            event(
                "input_guard",
                ("lane", "estimate", "guard", "media_items", "input_bytes"),
                lane=lane_name,
                estimate=estimate,
                guard=guard,
                media_items=media,
                input_bytes=len(inbound_body),
                evicted_bytes=len(outbound_body),
            )
            # max_size and actual_size are token counts here, not bytes: the guard is
            # a context allowance, and text overrides the byte-worded default.
            raise web.HTTPRequestEntityTooLarge(
                guard,
                estimate,
                text="request input exceeds the enforced lane context allowance",
            )

        outbound_body = rewrite_model(outbound_body, request, lane)
        output_budget = lane.output_clamp
        if lane.engine_id is not None:
            outbound_body, estimate, output_budget = await local_engines.prepare(
                request, lane, policy.engines[lane.engine_id], outbound_body
            )

        prompt = await log_prompt(request, lane, outbound_body)

        return await forward_chat(
            request,
            lane,
            outbound_body,
            started,
            # Re-derived from the body actually sent, not the one received: rebuilding from the
            # inbound copy would reinstate every image this request just evicted.
            outbound_body,
            # The guard's estimate is the best input figure available before the request
            # runs; a ledger that meters input charges itself from it and settles to the
            # prompt tokens the response reports.
            Cost(input=estimate, output=output_budget),
            min(lane.reservation, estimate + output_budget)
            if lane.engine_id is not None
            else priced_reservation(lane, estimate),
            prompt,
        )


class _HeaderBag:
    """Minimal Retry-After source for failures that never produced a response."""

    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = headers


@dataclass
class Attempt:
    """Outcome of one permitted upstream attempt.

    ``response`` carries a complete buffered reply or an already-prepared stream.
    A failure on that stream has to end the attempt instead of appending a new
    generation. Before preparation, the proxy can still retry transparently.

    ``status`` and ``error_excerpt`` carry what the gateway actually said. They matter most on
    the paths that hand the client nothing - a retryable status, a usage rejection - where the
    response is otherwise closed and forgotten, and where the reason a request never completes
    is therefore otherwise unrecoverable.
    """

    response: web.StreamResponse | None = None
    retry_after: float | None = None
    rejected_usage: bool = False
    output_tokens: int | None = None
    prompt_tokens: int | None = None
    estimated_output: int | None = None
    stalled: bool = False
    status: int | None = None
    error_status: int | None = None
    error_excerpt: str | None = None
    dispatched: bool = False
    failure: str | None = None
    permanent: bool = False
    #: Milliseconds this request spent waiting for an admission permit, and milliseconds from its
    #: POST leaving this container until response headers came back. The second was already
    #: measured but reached only ``upstream_rejected``, which is not the record an operator
    #: watching a stuck turn reads; the first was measured for local engines alone, under another
    #: name. Together they say whether a request spent its wall clock in our own queue or
    #: upstream, and a gateway timeout cannot be attributed without that split.
    admission_ms: int | None = None
    header_ms: int | None = None
    #: Whether this attempt's price was high enough that the provider terms allow it beside
    #: nothing else. Reported per attempt because it is a property of the price, not of the lane,
    #: and the in-flight view has to be able to say why a request is alone in an empty pool.
    runs_alone: bool = False
    #: The headers naming whichever piece of software actually answered an error, taken from the
    #: response rather than inferred from its body.
    hop_headers: dict[str, str] | None = None
    #: What a *local* completion amounted to, in the shared vocabulary. ``None`` on every
    #: remote lane and on every local attempt that never reached a body, because there was no
    #: completion observed to classify - it is not a slot to put a guess in.
    outcome: Outcome | None = None

    @property
    def streamed(self) -> bool:
        return self.response is not None

    @property
    def failed(self) -> bool:
        """Whether this attempt is one the retry loop must not accept as an answer.

        Named once because two readers need the same judgement -- the loop deciding whether to
        retry, and the in-flight view deciding whether a request still holds its permit -- and a
        request that one of them calls failed while the other calls admitted is exactly the
        disagreement an operator would experience as a lying dashboard.
        """
        return bool(
            self.failure or self.stalled or (self.status is not None and self.status >= 400)
        )

    @property
    def unusable_local_completion(self) -> bool:
        """A local response that arrived intact but produced nothing the caller can act on.

        The half of the recorded failure a status code cannot express: the request completed,
        the transport was fine, and the answer was not there.
        """
        return self.outcome is not None and not is_usable_completion(self.outcome)


def _excerpt(body: bytes, limit: int = LOG_ERROR_EXCERPT_BYTES) -> str:
    """An upstream error body, bounded, as raw text for a log field.

    The bound is not about disk: it is that one record stays short enough to grep, and an
    upstream body is written by something this plan does not control.

    Escaping deliberately does not happen here. ``event`` renders every field through
    ``_one_line``, and a second pass over text that was escaped where it was built turns each
    control character into the escape of its own escape, so a carriage return reads back as
    ``\\r`` rather than ``\r``. Truncation stays here because it has to precede that expansion
    to honour the byte bound.
    """
    if not body:
        return "<empty>"
    return body[:limit].decode("utf-8", errors="replace")


def _quota_headers(headers) -> dict[str, str]:
    """The endpoint's own retry and headroom headers, when it sent any.

    Their absence is evidence in its own right. A provider that documents a quota header on
    every response and did not send one here did not produce this answer, which is how a
    gateway rejection gets told apart from an intermediary's.
    """
    wanted = ("retry-after", "x-ratelimit-remaining", "x-ratelimit-reset")
    return {name: headers[name] for name in wanted if name in headers}


#: The headers that name the responding hop. ``server`` carries most of it: an application behind
#: a load balancer is answered *as the balancer* when the balancer generated the reply itself,
#: and as the application when the application did, so an HTML error page written by the edge in
#: front of a gateway is distinguishable from one written by the gateway without reading its body.
#: ``x-amzn-errortype`` is included because AWS emits it on load-balancer-generated errors and
#: never on a forwarded target response, which makes it the cleanest such marker available.
HOP_HEADER_NAMES = ("server", "content-type", "via", "x-amzn-requestid", "x-amzn-errortype")


def _hop_headers(headers) -> dict[str, str]:
    """Which software answered, as far as its own headers admit.

    Case is folded here rather than trusted to the mapping, because aiohttp's headers are
    case-insensitive and a fixture's are not, and this must read the same either way.
    """
    folded = {str(name).lower(): str(value) for name, value in headers.items()}
    return {name: folded[name] for name in HOP_HEADER_NAMES if name in folded}


def _hop_token(hop: dict[str, str] | None) -> str | None:
    """The responder's identity as one unquoted field.

    A dict repr carries spaces, so ``_one_line`` would wrap it in quotes and nest another set
    inside them. Collapsing to ``name:value;`` pairs keeps the whole identity one token, which
    is what lets it stand in for an error body on the terminal line: ``hop=server:awselb/2.0``
    says who answered, and the file still holds what they said.
    """
    if not hop:
        return None
    return ";".join(f"{name}:{value}" for name, value in hop.items())


def local_outcome(scanner: UsageScanner) -> Outcome:
    """Name what a local completion amounted to, from the one scanner's state.

    Deliberately a mapping rather than a second parser. ``UsageScanner`` is the authority on
    whether a response is well formed and whether it produced anything; this only translates
    that verdict into the vocabulary the launcher and the worker also speak, so a statement
    about a completion means the same thing in all three processes.
    """
    error = scanner.error
    if error is not None:
        category = getattr(error, "category", "") or ""
        if category == "upstream_error":
            return Outcome.ERROR_OBJECT
        if category == "empty_response":
            return Outcome.REASONING_ONLY if scanner.reasoning_chars else Outcome.EMPTY
        # A torn frame, a response over the cap, or a stream that never terminated: the
        # bytes themselves stopped being interpretable.
        return Outcome.FRAMING_FAILURE
    reasons = set(scanner.finished.values())
    if "length" in reasons:
        return Outcome.TRUNCATED
    # Reached without a completion marker is not a completed generation, however much arrived:
    # a client that executed tools from this output could be acting on a truncated call.
    if not scanner.done or (scanner.choices and scanner.choices != scanner.finished.keys()):
        if scanner.content_chars or scanner.tool_argument_chars:
            return Outcome.TRUNCATED
        return Outcome.FRAMING_FAILURE
    if scanner.content_chars:
        return Outcome.CONTENT
    if scanner.tool_argument_chars:
        return Outcome.TOOL_ONLY
    if scanner.reasoning_chars:
        return Outcome.REASONING_ONLY
    return Outcome.EMPTY


@dataclass
class RecoveryEntry:
    lane: str
    recovery_id: str = field(default_factory=lambda: secrets.token_hex(8))
    failures: int = 0
    failure: str | None = None
    next_attempt: float = 0.0
    last_used: float = 0.0
    last_completed: float | None = None
    users: int = 0
    in_flight: int = 0
    permanent_status: int | None = None
    #: When the latch next lets a single attempt through, how long to wait after that if it
    #: refuses again, and how many times it has been probed. All zero while nothing is latched.
    permanent_probe_at: float = 0.0
    permanent_probe_delay: float = 0.0
    permanent_probes: int = 0
    dumped: bool = False


class RecoveryActionRequired(Exception):
    def __init__(self, status: int, recovery_id: str, retry_after: float = 0.0):
        self.status = status
        self.recovery_id = recovery_id
        self.retry_after = retry_after


class RecoveryTracker:
    """Bounded failure history shared across reconnects, never a response cache.

    A refusal that will not be answered twice is deliberately remembered, because the thing it
    saves is the scarcest one on the host: an unchanged body re-sent against a provider that
    already refused it spends a permit, a rate booking, and a full prefill to reach the same
    sentence. What it must not save is the refusal forever, and those two requirements are not in
    conflict, because `failures` bounds the redispatch while :meth:`take_probe` bounds the
    blindness.
    """

    def __init__(self, *, clock=time.monotonic, capacity=1024, idle_seconds=1800):
        self.clock = clock
        self.capacity = capacity
        self.idle_seconds = idle_seconds
        self.entries: OrderedDict[bytes, RecoveryEntry] = OrderedDict()

    def acquire(self, lane: LanePolicy, body: bytes) -> RecoveryEntry:
        payload = json.loads(body)
        if isinstance(payload, dict):
            # Usage negotiation changes the wire shape, not the generation being retried.
            payload.pop("stream_options", None)
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        credential = upstream_credential(lane.secret_name)
        revision = Path(POLICY_PATH).read_bytes()
        material = b"\0".join(
            (repr(lane).encode(), credential.encode(), revision, canonical.encode())
        )
        fingerprint = hmac.digest(CACHE_SALT.encode(), material, "sha256")
        now = self.clock()
        self.prune(now)
        entry = self.entries.get(fingerprint)
        if entry is None:
            if len(self.entries) >= self.capacity:
                victim = next((k for k, v in self.entries.items() if not v.users), None)
                if victim is None:
                    raise web.HTTPServiceUnavailable(
                        text="recovery tracker is busy", headers={"Retry-After": "1"}
                    )
                del self.entries[victim]
            entry = RecoveryEntry(lane=lane.name, last_used=now)
            self.entries[fingerprint] = entry
        self.entries.move_to_end(fingerprint)
        entry.users += 1
        entry.last_used = now
        return entry

    def release(self, entry: RecoveryEntry) -> None:
        entry.users -= 1
        entry.last_used = self.clock()

    def prune(self, now: float) -> None:
        for key, entry in list(self.entries.items()):
            if not entry.users and now - entry.last_used >= self.idle_seconds:
                del self.entries[key]

    def take_probe(self, entry: RecoveryEntry) -> bool:
        """Grant the one scheduled attempt through a latch, if this call is it.

        Called only where a permanent refusal stands. The interval doubles toward its ceiling so
        that re-examining a provider cannot become the redispatch storm the latch was raised to
        stop, and only one caller can hold it, because `in_flight` has to be clear to grant it and
        the granted probe sets it. Every branch that ends a dispatched attempt already calls
        :meth:`end_attempt`, so a probe cannot strand the entry the way a leaked count would.
        """
        if PERMANENT_PROBE_SECONDS <= 0 or entry.in_flight:
            return False
        now = self.clock()
        if now < entry.permanent_probe_at:
            return False
        entry.permanent_probes += 1
        entry.permanent_probe_delay = min(
            max(PERMANENT_PROBE_SECONDS, entry.permanent_probe_delay * 2),
            max(PERMANENT_PROBE_SECONDS, PERMANENT_PROBE_MAX_SECONDS),
        )
        entry.permanent_probe_at = now + entry.permanent_probe_delay
        event(
            "recovery_probe",
            lane=entry.lane,
            recovery=entry.recovery_id,
            probes=entry.permanent_probes,
            status=entry.permanent_status,
            next_probe_seconds=round(entry.permanent_probe_delay, 1),
        )
        return True

    async def admit(self, entry: RecoveryEntry) -> None:
        while True:
            if entry.permanent_status is not None and not self.take_probe(entry):
                raise RecoveryActionRequired(
                    entry.permanent_status,
                    entry.recovery_id,
                    max(0.0, entry.permanent_probe_at - self.clock()),
                )
            now = self.clock()
            delay = max(0.0, entry.next_attempt - now)
            if not delay and (entry.failures < 3 or not entry.in_flight):
                entry.in_flight += 1
                if entry.failures >= 3:
                    event(
                        "recovery_attempt",
                        lane=entry.lane,
                        recovery=entry.recovery_id,
                        failures=entry.failures,
                    )
                return
            await asyncio.sleep(min(delay, 1.0) if delay else 0.1)

    def end_attempt(self, entry: RecoveryEntry) -> None:
        entry.in_flight = max(0, entry.in_flight - 1)

    def fail(self, entry: RecoveryEntry, outcome: Attempt) -> None:
        entry.failures += 1
        entry.failure = outcome.failure or "upstream_error"
        entry.last_used = self.clock()
        if outcome.permanent:
            first = entry.permanent_status is None
            entry.permanent_status = outcome.error_status or outcome.status or 502
            if first:
                # The schedule starts here rather than at the refusal's expiry, so a latch raised
                # long ago and a latch raised now are re-examined on the same clock, and a probe
                # that fails leaves the doubling it earned rather than restarting from nothing.
                entry.permanent_probes = 0
                entry.permanent_probe_delay = PERMANENT_PROBE_SECONDS
                entry.permanent_probe_at = self.clock() + PERMANENT_PROBE_SECONDS
                event(
                    "recovery_action_required",
                    lane=entry.lane,
                    recovery=entry.recovery_id,
                    status=entry.permanent_status,
                    failure=entry.failure,
                    next_probe_seconds=round(entry.permanent_probe_delay, 1),
                )
        elif entry.failures >= 3:
            cooldown = min(300.0, 30.0 * 2 ** min(entry.failures - 3, 4))
            cooldown = min(300.0, cooldown * secrets.SystemRandom().uniform(1.0, 1.1))
            delay = max(cooldown, outcome.retry_after or 0.0)
            entry.next_attempt = max(entry.next_attempt, self.clock() + delay)
            if entry.failures == 3:
                event(
                    "recovery_started",
                    lane=entry.lane,
                    recovery=entry.recovery_id,
                    failures=entry.failures,
                    failure=entry.failure,
                    retry_seconds=round(delay, 1),
                )

    def succeed(self, entry: RecoveryEntry) -> None:
        if entry.failures:
            event(
                "recovery_complete",
                lane=entry.lane,
                recovery=entry.recovery_id,
                failures=entry.failures,
            )
        entry.failures = 0
        entry.failure = None
        entry.next_attempt = 0.0
        entry.permanent_status = None
        # A probe that answered is the observation that ends the latch, and it has to take the
        # schedule with it: the next refusal starts from the first interval, not from wherever a
        # long-dead entry's doubling had climbed to.
        entry.permanent_probe_at = 0.0
        entry.permanent_probe_delay = 0.0
        entry.permanent_probes = 0
        entry.dumped = False
        entry.last_completed = time.time()

    def snapshot(self) -> dict:
        self.prune(self.clock())
        return {
            "capacity": self.capacity,
            "idle_seconds": self.idle_seconds,
            "tracked": len(self.entries),
            "last_completed_at": max(
                (e.last_completed for e in self.entries.values() if e.last_completed is not None),
                default=None,
            ),
            "requests": [
                {
                    "id": e.recovery_id,
                    "lane": e.lane,
                    "state": "action_required"
                    if e.permanent_status
                    else "recovering"
                    if e.failures
                    else "ready",
                    "failures": e.failures,
                    "in_flight": e.in_flight,
                    "failure": e.failure,
                    "next_attempt_seconds": round(max(0.0, e.next_attempt - self.clock()), 1),
                    # Read this when a session looks wedged: a latched entry with seconds left is
                    # refusing on schedule and will look again, and one that never counts down is
                    # a probe that keeps being granted to a request that keeps failing.
                    "next_probe_seconds": round(max(0.0, e.permanent_probe_at - self.clock()), 1)
                    if e.permanent_status
                    else None,
                    "probes": e.permanent_probes,
                    "last_completed_at": e.last_completed,
                }
                for e in self.entries.values()
                if e.failures or e.users
            ],
        }


recovery = RecoveryTracker()
ACTIVE_ATTEMPT: ContextVar[Attempt | None] = ContextVar("attempt", default=None)


@dataclass
class LiveRequest:
    """One request the proxy has accepted and not yet answered.

    Nothing here is a second account of what a request is doing. The attempt pointer is the very
    object the running attempt mutates -- the same ``Attempt`` that produces the completion log
    line -- so the in-flight view and the log cannot disagree, and there is no parallel progress
    bookkeeping to drift out of step with the thing it claims to describe.

    Only elapsed durations leave this object, never absolute instants. ``time.monotonic`` is
    per-boot and the reader runs on the host, so a timestamp would be a number whose meaning
    depends on which clock measured it; a duration is the same in both processes.
    """

    request_id: str
    lane: str
    started: float
    reservation: int
    estimate: int
    bytes_in: int
    prompt: str = ""
    depth: int = 0
    prompt_chars: int = 0
    recovery_id: str = ""
    attempts: int = 0
    attempt: Attempt | None = None
    #: Permit and rate waits already paid by attempts that have ended, so a request on its third
    #: retry reports the queueing it has really suffered rather than only the last wait.
    permit_wait_ms: int = 0
    rate_wait_ms: int = 0
    #: The attempt whose queue time has already been banked into `permit_wait_ms`. Held as an
    #: identity rather than a flag so that banking is idempotent while the attempt object stays
    #: readable: a request sitting in backoff is precisely the one whose last failure an operator
    #: wants to see, so the finished attempt must not be cleared.
    banked: Attempt | None = None
    finished: bool = False

    @property
    def state(self) -> str:
        """Where this request stands, in the four words the operator is shown.

        A request between attempts reads as it did before the attempt rather than as ``admitted``.
        Its permit is gone and it is back in the queue, and that is the fact the operator is
        asking about when the question is why nothing is coming out.
        """
        attempt = self.attempt
        if attempt is None or not attempt.dispatched or attempt.failed:
            return "retrying" if self.attempts > 1 else "waiting"
        return "streaming" if attempt.streamed else "admitted"

    @property
    def total_permit_wait_ms(self) -> int:
        current = self.attempt.admission_ms if self.attempt is not self.banked else None
        return self.permit_wait_ms + (current or 0)

    @property
    def total_rate_wait_ms(self) -> int:
        return self.rate_wait_ms

    def report(self, now: float) -> dict:
        attempt = self.attempt
        return {
            "id": self.request_id,
            "lane": self.lane,
            "age_seconds": round(max(0.0, now - self.started), 3),
            "state": self.state,
            "bytes_in": self.bytes_in,
            "estimate": self.estimate,
            "reservation": self.reservation,
            "runs_alone": bool(attempt.runs_alone) if attempt is not None else False,
            "attempts": self.attempts,
            "prompt": self.prompt[:8],
            "depth": self.depth,
            "prompt_chars": self.prompt_chars,
            "recovery": self.recovery_id,
            "permit_wait_ms": self.total_permit_wait_ms,
            "rate_wait_ms": self.total_rate_wait_ms,
            "header_ms": attempt.header_ms if attempt is not None else None,
            "status": attempt.status if attempt is not None else None,
            "prompt_tokens": attempt.prompt_tokens if attempt is not None else None,
            "output_tokens": attempt.output_tokens if attempt is not None else None,
            "stalled": bool(attempt.stalled) if attempt is not None else False,
            "failure": attempt.failure if attempt is not None else None,
            "retry_after": attempt.retry_after if attempt is not None else None,
        }


class InFlightRegistry:
    """The requests being served right now, in arrival order.

    No lock: every mutation happens on the event loop that aiohttp runs the handlers on, and a
    snapshot is taken between awaits rather than across one. A lock would suggest that a reader
    could observe a half-applied attempt transition, which cannot happen here and would be a
    genuine bug if it ever did.

    The capacity bound is a backstop against a leaked registration, not an expected path: an entry
    that outlives its handler would drop a row from a dashboard, which is the right size of
    failure, where an unbounded dict is an out-of-memory proxy.
    """

    def __init__(self, *, clock=time.monotonic, capacity: int = 512) -> None:
        self.clock = clock
        self.capacity = capacity
        self.live: dict[str, LiveRequest] = {}
        self.admitted = 0
        #: Requests that needed more than one attempt. Refusals are not counted here: the guard and
        #: policy counters in `Stats` already record every way a request is turned away, and a
        #: second tally of the same fact is what would go stale.
        self.retried = 0
        self.completed = 0
        self.failed = 0
        #: Output tokens generated since this proxy started, summed over attempts. A cumulative
        #: counter rather than a rate on purpose: the board polls once a second and a rate
        #: sampled by the proxy between two polls is simply lost, while a total cannot be missed
        #: -- the reader differences whatever it happened to see.
        self.output_tokens = 0
        #: How many attempts contributed an estimate to that total because the gateway reported no
        #: usage for them. It is a count of requests, not of tokens, because that is the question an
        #: operator asks of a ballpark figure: how much of this did nobody actually measure.
        self.output_tokens_unmeasured = 0

    def open(
        self,
        *,
        request_id: str,
        lane: str,
        started: float,
        reservation: int,
        estimate: int,
        bytes_in: int,
        prompt: tuple[str, int, int] | None,
        recovery_id: str,
    ) -> LiveRequest:
        live = LiveRequest(
            request_id=request_id or secrets.token_hex(4),
            lane=lane,
            started=started,
            reservation=reservation,
            estimate=estimate,
            bytes_in=bytes_in,
            recovery_id=recovery_id,
        )
        if prompt is not None:
            key, depth, chars = prompt
            live.prompt = key
            live.depth = depth
            live.prompt_chars = chars
        self.live[live.request_id] = live
        self.admitted += 1
        while len(self.live) > self.capacity:
            # Oldest first: the entry that has been live longest is the one most likely to be
            # stranded, and the freshest rows are the ones an operator is reading.
            self.live.pop(next(iter(self.live)))
        return live

    def close(self, live: LiveRequest) -> None:
        if live.finished:
            return
        live.finished = True
        self.live.pop(live.request_id, None)
        attempt = live.attempt
        # A request that ends with nothing on it is a refusal; one that ends with an answer, even
        # an error the client was given, was served. This is the count the operator needs to tell
        # "the proxy is turning work away" from "the proxy is slow", which no rate does.
        if attempt is not None and attempt.dispatched:
            self.completed += 1
        else:
            self.failed += 1
        if live.attempts > 1:
            self.retried += 1

    def note_attempt(self, live: LiveRequest, attempt: Attempt, number: int) -> None:
        live.attempt = attempt
        live.attempts = number

    def note_rate_wait(self, live: LiveRequest, delay: float) -> None:
        live.rate_wait_ms += round(delay * 1000)

    def note_outcome(self, live: LiveRequest, attempt: Attempt) -> None:
        """Record what an attempt turned out to be, and bank the queue time it paid.

        The object the loop acts on is followed rather than the one installed before dispatch,
        because a transparent retry can produce a different ``Attempt`` than the row was pointing
        at. Reporting the value the proxy itself judged keeps the row describing the request as it
        was treated instead of as one mutable object happened to say, and it makes the tally on
        the way out -- served, or not -- the same fact the retry loop used.

        The `banked` guard is load-bearing twice: it is what stops a request re-noted with the same
        attempt from banking its queue time or its generated tokens a second time.
        """
        live.attempt = attempt
        if live.banked is attempt:
            return
        live.banked = attempt
        live.permit_wait_ms += attempt.admission_ms or 0
        produced = credited_output(attempt)
        if produced:
            self.output_tokens += produced
            if attempt.output_tokens is None:
                self.output_tokens_unmeasured += 1

    def snapshot(self) -> dict:
        now = self.clock()
        rows = [live.report(now) for live in self.live.values()]
        waiting = sum(1 for row in rows if row["state"] == "waiting")
        return {
            "count": len(rows),
            "waiting": waiting,
            "requests": rows,
            "totals": {
                "admitted": self.admitted,
                "retried": self.retried,
                "completed": self.completed,
                "failed": self.failed,
                "output_tokens": self.output_tokens,
                "output_tokens_unmeasured": self.output_tokens_unmeasured,
            },
        }


inflight = InFlightRegistry()
PERMANENT_STATUSES = frozenset({400, 401, 403, 404, 405, 410, 413, 415, 422})
TRANSPORT_ERRORS = (TimeoutError, ClientConnectionError, ClientPayloadError)


async def read_bounded(content, limit: int) -> bytes:
    body = bytearray()
    async for chunk in content.iter_any():
        body.extend(chunk)
        if len(body) > limit:
            raise UpstreamProtocolError("response_limit")
    return bytes(body)


async def watch_disconnect(request: web.Request, owner: asyncio.Task) -> None:
    while True:
        if request.transport is None or request.transport.is_closing():
            owner.cancel()
            return
        await asyncio.sleep(0.1)


async def stream_attempt(
    request: web.Request,
    session: ClientSession,
    lane: LanePolicy,
    body: bytes,
    attempt: int,
    reservation: int,
) -> Attempt:
    """Deliver one generation; failures before delivery are safe to retry here."""
    outcome = ACTIVE_ATTEMPT.get() or Attempt()
    response = None
    scanner = UsageScanner()
    downstream = None
    sent = time.monotonic()
    header_ms = 0
    output_bytes = 0

    def measure() -> None:
        outcome.output_tokens = scanner.completion_tokens
        outcome.prompt_tokens = scanner.prompt_tokens
        outcome.estimated_output = scanner.estimated_output()

    await local_engines.before_dispatch(request, lane)
    queued_at = time.monotonic()
    async with admission(lane, enforcement, reservation):
        outcome.admission_ms = round((time.monotonic() - queued_at) * 1000)
        outcome.runs_alone = enforcement.price_runs_alone(lane, reservation)
        if lane.engine_id is not None:
            # Re-checked *after* admission, not because before_dispatch forgot to look but because
            # it could not: it runs before this queue, and the wait here is exactly the window in
            # which a peer's failure closes the latch. Without this a request admitted against a
            # healthy engine spends a scarce execution slot and a full native-context prefill
            # discovering that the engine died while it was queued.
            local_engines.refuse_if_fatal(request, lane)
            event(
                "local_execution_admitted",
                lane=lane.name,
                engine=lane.engine_id,
                queue_ms=round((time.monotonic() - queued_at) * 1000),
            )
        headers = filtered_request_headers(request, upstream_credential(lane.secret_name))
        headers["Accept-Encoding"] = "identity"
        event(
            "upstream_dispatch",
            lane=lane.name,
            attempt=attempt,
            input_bytes=len(body),
            priced_reservation=reservation,
            lane_reservation=lane.reservation,
            runs_alone=outcome.runs_alone,
        )
        sent = time.monotonic()
        try:
            outcome.dispatched = True
            response = await session.post(
                f"{lane.base_url}/v1/chat/completions",
                data=body,
                headers=headers,
                allow_redirects=False,
            )
            header_ms = round((time.monotonic() - sent) * 1000)
            outcome.header_ms = header_ms
            outcome.status = response.status
            for _counter_id, ledger in enforcement.ledgers_for(lane):
                ledger.note_server(response.headers)
            if response.status >= 400:
                error_body = await read_bounded(response.content, MAX_ERROR_BYTES)
                outcome.error_excerpt = _excerpt(error_body)
                outcome.hop_headers = _hop_headers(response.headers)
                if body_rejects_stream_usage(response.status, error_body):
                    outcome.rejected_usage = True
                    outcome.retry_after = 0.0
                    event(
                        "usage_rejected",
                        lane=lane.name,
                        status=response.status,
                        body=outcome.error_excerpt,
                    )
                    return outcome
                if lane.engine_id is not None:
                    # A local engine that answers 4xx is refusing *this request*, which re-sending
                    # it cannot improve and which must never be read as a dead device. Before the
                    # frontend was fixed to answer a refusal before sending headers, an unsupported
                    # field arrived as an in-band error object on a 200, the classifier called it
                    # fatal, and one client typo latched a healthy engine for the session. The
                    # status line is now available, so the shared partition decides.
                    outcome.failure = (
                        "invalid_request"
                        if partition_for_status(response.status) is EngineFailureClass.INVALID
                        else "upstream_error"
                    )
                    if outcome.failure == "invalid_request":
                        # Retrying an inadmissible request spends the scarcest resource on the host
                        # — a full prefill — to reach the same refusal.
                        outcome.retry_after = 0.0
                        outcome.permanent = True
                        event(
                            "local_request_refused",
                            lane=lane.name,
                            engine=lane.engine_id,
                            status=response.status,
                            body=outcome.error_excerpt,
                        )
                        return outcome
                elif response.status in TIMEOUT_STATUSES:
                    # Named apart from a generic refusal because re-sending identical bytes meets
                    # an identical clock: what makes the retry win is not that the endpoint
                    # recovered, it is that the first attempt warmed the provider's prompt cache.
                    # So the timed-out attempt is better read as a paid warm-up than as a lost
                    # request, and counting it separately is the only way that shows up as cost.
                    outcome.failure = "gateway_timeout"
                    stats.gateway_timeouts += 1
                else:
                    outcome.failure = "upstream_error"
                outcome.retry_after = retry_delay(response, attempt)
                event(
                    "upstream_rejected" if response.status in RETRYABLE else "upstream_error",
                    lane=lane.name,
                    attempt=attempt,
                    status=response.status,
                    header_ms=header_ms,
                    admission_ms=outcome.admission_ms,
                    input_bytes=len(body),
                    priced_reservation=reservation,
                    hop=_hop_token(outcome.hop_headers),
                    headers=_quota_headers(response.headers),
                    body=outcome.error_excerpt,
                )
                if response.status in RETRYABLE:
                    return outcome
                outcome.permanent = response.status in PERMANENT_STATUSES
                downstream = web.Response(
                    status=response.status,
                    body=error_body,
                    headers=filtered_response_headers(response.headers),
                )
                outcome.response = downstream
                return outcome
            if response.status != 200:
                raise UpstreamProtocolError()
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise UpstreamProtocolError()
            if response.content_length is not None and response.content_length > MAX_RESPONSE_BYTES:
                raise UpstreamProtocolError("response_limit")
            if json.loads(body).get("stream") is not True:
                raw = await read_bounded(response.content, MAX_RESPONSE_BYTES)
                try:
                    scanner.observe(json.loads(raw), streaming=False)
                except (ValueError, UnicodeDecodeError, TypeError) as exc:
                    raise UpstreamProtocolError() from exc
                scanner.done = True
                measure()
                scanner.validate()
                if lane.engine_id is not None:
                    outcome.outcome = local_outcome(scanner)
                outcome.response = web.Response(
                    body=raw, headers=filtered_response_headers(response.headers)
                )
                return outcome

            prelude = bytearray()
            terminal = bytearray()
            lease_started = time.monotonic()
            lease_events = 0
            async for chunk in response.content.iter_any():
                output_bytes += len(chunk)
                if output_bytes > MAX_RESPONSE_BYTES:
                    raise UpstreamProtocolError("response_limit")
                frames = scanner.feed(chunk)
                measure()
                if LOCAL_PROGRESS_LEASE_SECONDS and lane.engine_id is not None:
                    # Measured on scanner events, i.e. on framing the engine completed and
                    # content the model produced. An SSE keepalive is a comment: it advances
                    # bytes on the wire and nothing else, which is precisely the case a
                    # byte-idle timeout cannot see and a poisoned backend relies on.
                    if scanner.events != lease_events:
                        lease_events = scanner.events
                        lease_started = time.monotonic()
                    elif time.monotonic() - lease_started > LOCAL_PROGRESS_LEASE_SECONDS:
                        stats.local_lease_expired += 1
                        event(
                            "local_progress_lease_expired",
                            ("lane", "engine", "attempt", "bytes", "idle_seconds"),
                            lane=lane.name,
                            engine=lane.engine_id,
                            attempt=attempt,
                            bytes=output_bytes,
                            idle_seconds=round(
                                time.monotonic() - lease_started, 1
                            ),
                        )
                        await local_engines.note_suspected_hang(
                            current_policy(),
                            lane.engine_id,
                            f"no generated content for "
                            f"{LOCAL_PROGRESS_LEASE_SECONDS:.0f}s",
                            max(2, LOCAL_HANG_OBSERVATIONS),
                        )
                        raise UpstreamProtocolError("local_progress_lease")
                if scanner.error:
                    raise scanner.error
                # Frame validation precedes delivery. Keep only a bounded comment prelude;
                # the complete generation continues streaming rather than being buffered.
                ready_frames = []
                for frame in frames:
                    # Keep the semantic commit marker until HTTP framing has also
                    # completed. A client must not execute tools on [DONE] and then
                    # discover that this same response had a truncated HTTP body.
                    if terminal or scanner.data(frame).strip() == b"[DONE]":
                        terminal.extend(frame)
                        if len(terminal) > scanner.cap:
                            raise UpstreamProtocolError("response_limit")
                    else:
                        ready_frames.append(frame)
                ready = b"".join(ready_frames)
                if downstream is None:
                    prelude.extend(ready)
                    if len(prelude) > scanner.cap:
                        raise UpstreamProtocolError("response_limit")
                    if not scanner.events:
                        continue
                    downstream = web.StreamResponse(
                        status=200, headers=filtered_response_headers(response.headers)
                    )
                    await downstream.prepare(request)
                    outcome.response = downstream
                    ready = bytes(prelude)
                    prelude.clear()
                if ready:
                    await downstream.write(ready)
            scanner.validate()
            measure()
            if downstream is None:
                raise UpstreamProtocolError()
            await downstream.write(bytes(terminal))
            await downstream.write_eof()
            # Named only for a local lane. A remote completion's classification is the
            # provider's own business, and the plan forbids disturbing NRP accounting.
            if lane.engine_id is not None:
                outcome.outcome = local_outcome(scanner)
            return outcome
        except ClientResponseError as exc:
            # aiohttp can reject malformed HTTP/chunk framing while reading headers,
            # before session.post returns a response. Its parser's 400 is not an
            # upstream refusal and must not permanently latch this request.
            outcome.failure = "invalid_response"
            outcome.error_excerpt = type(exc).__name__
        except TRANSPORT_ERRORS as exc:
            outcome.failure = "interrupted" if downstream is not None else "transport_error"
            outcome.error_excerpt = type(exc).__name__
            # A local engine that produced no headers at all is the case no status document
            # can reach: it answered /props moments ago and is dead in the generation path,
            # and every signal here is indistinguishable from a network blip. Gated on the
            # bound being armed, because one timeout is a slow engine, not a dead one.
            if (
                lane.engine_id is not None
                and downstream is None
                and LOCAL_DISPATCH_ATTEMPTS > 1
            ):
                await local_engines.note_suspected_hang(
                    current_policy(),
                    lane.engine_id,
                    f"engine raised no response headers ({type(exc).__name__})",
                    LOCAL_DISPATCH_ATTEMPTS,
                )
        except UpstreamProtocolError as exc:
            outcome.failure = exc.category
            if exc.status is not None:
                outcome.error_status = exc.status
                # A code that arrived inside a payload is not a verdict on the request. For a
                # remote lane it cannot be treated as one: the transport already said 200, the
                # number belongs to the gateway's own namespace, and a mistaken "permanent" is
                # invisible from the client side, because the retry re-sends identical bytes and
                # meets an identical refusal. A local engine's in-band error is evidence about
                # the device rather than about the wire, and the partition below still latches
                # it, so this remains exactly the device report it was written to be.
                outcome.permanent = exc.status in PERMANENT_STATUSES and (
                    lane.engine_id is not None or not exc.from_payload
                )
            outcome.error_excerpt = exc.category
            if lane.engine_id is not None:
                outcome.outcome = local_outcome(scanner)
                # An in-band error object or an unparseable frame is evidence about the
                # device, not the request: the engine was healthy enough to accept the body
                # and could not produce a completion. Marking it permanent makes the recovery
                # tracker stop retrying *this* request; the engine latch below is what stops
                # the *next one*, which carries a different fingerprint and would otherwise
                # pay for a full prefill against a dead backend.
                if partition_for_outcome(outcome.outcome) is EngineFailureClass.FATAL:
                    outcome.permanent = True
        except asyncio.CancelledError:
            outcome.failure = "client_cancelled"
            raise
        finally:
            measure()
            if response is not None:
                response.close()
            if outcome.failure and downstream is not None and downstream.prepared:
                if request.transport is not None:
                    request.transport.close()

        outcome.stalled = downstream is not None
        outcome.retry_after = retry_delay(response or _HeaderBag({}), attempt)
        if outcome.stalled:
            stats.stream_stalls += 1
            event(
                "stream_stall",
                ("lane", "attempt", "bytes", "failure"),
                lane=lane.name,
                attempt=attempt,
                bytes=output_bytes,
                failure=outcome.failure,
                status=outcome.status,
                header_ms=header_ms,
                elapsed_ms=round((time.monotonic() - sent) * 1000),
            )
        return outcome


def book_output(
    lane: LanePolicy, bookings: dict[str, Booking] | None, cost: Cost, outcome: Attempt | None
) -> None:
    """Settle this attempt's rate bookings against what it actually produced."""
    enforcement.settle(lane, bookings, cost, outcome)


#: Attempts after which the outbound body is archived, so a request the endpoint keeps
#: refusing can be replayed byte for byte rather than reconstructed from a transcript.
FAILURE_DUMP_ATTEMPT = 4


def prune_failure_dumps() -> int:
    """Drop whole-request dumps, oldest first, until they fit the budget.

    The dump just written is always newest, so it is the last one this evicts — a request
    large enough to exceed the budget on its own sheds everything older rather than itself.
    """
    try:
        paths = list(LOG_DIR.glob("failed-*.txt"))
    except OSError:
        return 0
    dumps: list[tuple[Path, int, int]] = []
    for path in paths:
        try:
            info = path.stat()
        except OSError:
            continue
        dumps.append((path, info.st_size, info.st_mtime_ns))
    dumps.sort(key=lambda item: item[2])
    total = sum(size for _path, size, _mtime in dumps)
    freed = 0
    for path, size, _mtime in dumps:
        if total <= LOG_DUMP_BUDGET_BYTES:
            break
        try:
            path.unlink()
        except OSError:
            continue
        total -= size
        freed += size
    return freed


def purge_failure_dumps() -> int:
    """Remove every whole-request dump. The event log outlives them.

    A dump is prompt text, and prompt text is what this stack promises not to keep past the
    launch that produced it. The events themselves are a different kind of record — numbers
    and short status lines, not conversation — and those are what survive for a post-mortem.
    """
    try:
        paths = list(LOG_DIR.glob("failed-*.txt"))
    except OSError:
        return 0
    removed = 0
    for path in paths:
        with contextlib.suppress(OSError):
            path.unlink()
            removed += 1
    return removed


async def dump_failure_body(
    request: web.Request, lane: LanePolicy, body: bytes, attempt: int, *, dump_id: str | None = None
) -> None:
    """Archive the request a retry loop is stuck on, once per client request.

    The prompt archive keeps only requests that introduce a new user prompt, which is what
    makes it readable, and is exactly why it holds nothing for a turn that dies 143 steps in.
    Credentials go through the same redaction as every other dump, and the render runs off the
    loop for the same reason the prompt archive's does: a multimodal body is megabytes.
    """
    request_id = dump_id or REQUEST_ID.get()
    if not request_id:
        return
    if len(body) > LOG_DUMP_MAX_BYTES:
        event(
            "failure_dump_skipped",
            lane=lane.name,
            attempt=attempt,
            input_bytes=len(body),
            limit=LOG_DUMP_MAX_BYTES,
        )
        return
    # Named by the request, not the attempt: every attempt of a stuck request carries the same
    # body, and a file each would turn one fault into a hundred megabytes.
    path = LOG_DIR / f"failed-{request_id}.txt"
    if path.exists():
        return
    try:
        await asyncio.to_thread(
            write_dump,
            request.method,
            f"{lane.base_url}/v1/chat/completions",
            {},
            body,
            path.name,
            LOG_DIR,
        )
    except (OSError, ValueError) as exc:
        event("failure_dump_failed", lane=lane.name, error=exc)
        return
    freed = prune_failure_dumps()
    event(
        "failure_dumped",
        file=path.name,
        host_file=f"{LOG_HOST_DIR}/{path.name}",
        attempt=attempt,
        bytes=path.stat().st_size if path.exists() else 0,
        budget_bytes=LOG_DUMP_BUDGET_BYTES,
        freed_bytes=freed,
    )


def terminal_local_failure(lane: LanePolicy, failures: int) -> web.HTTPServiceUnavailable:
    """A local refusal the client must not retry, and that says why.

    Withholding ``Retry-After`` is the operative part. The plan is explicit that a generic 503
    plus a retry hint was never proven to end this loop, so the terminal shape is asserted by
    omitting the hint rather than by re-wording the body, and the reason and failure count
    travel with it so the operator reads a diagnosis and not a timeout.

    U1 is the honest limit on this: what Kimi does with a 503 that carries no ``Retry-After``
    is an actual-client measurement, not something asserted here. Latching the engine is what
    guarantees the loop stops even if the client retries, because every later attempt is
    refused before it can reach the wire and cost another prefill.
    """
    reason = (
        f"local engine {lane.engine_id} failed {failures} time(s) without producing a "
        "completion; not retrying this request"
    )
    if lane.engine_id:
        local_engines.latch_fatal(current_policy(), lane.engine_id, reason)
    return web.HTTPServiceUnavailable(text=reason)


async def forward_chat(
    request: web.Request,
    lane: LanePolicy,
    body: bytes,
    started: float,
    inbound_body: bytes,
    cost: Cost,
    reservation: int | None = None,
    prompt: tuple[str, int, int] | None = None,
) -> web.StreamResponse:
    """Keep retries cancellable and correlated without holding execution capacity in backoff."""
    if request.transport is None or request.transport.is_closing():
        event("client_cancelled", lane=lane.name, attempts=0)
        raise asyncio.CancelledError
    entry = recovery.acquire(lane, body)
    # Registered after the recovery entry exists so the row can name it, and closed in the same
    # finally that releases that entry: a request leaves the in-flight view exactly when it stops
    # holding capacity, so the board can never show a request that is no longer billed.
    live = inflight.open(
        request_id=REQUEST_ID.get(),
        lane=lane.name,
        started=started,
        reservation=lane.reservation if reservation is None else reservation,
        estimate=cost.input,
        bytes_in=len(inbound_body),
        prompt=prompt,
        recovery_id=entry.recovery_id,
    )
    watcher = asyncio.create_task(watch_disconnect(request, asyncio.current_task()))
    try:
        return await _forward_chat(
            request, lane, body, started, inbound_body, cost, reservation, entry, live
        )
    except RecoveryActionRequired as exc:
        # The refusal is served from the tracker, so the honest answer to "when can I ask again"
        # is the moment the next look at the provider is scheduled. Without it a client that
        # retries on error loops against a state that cannot move, which is what made a single
        # transient 4xx look like the endpoint had gone away.
        probe_seconds = max(1, int(round(exc.retry_after)))
        return web.json_response(
            {
                "error": {
                    "message": "Unchanged upstream request requires operator action; "
                    f"see recovery {exc.recovery_id} in harness diagnostics"
                    + (
                        f"; re-examined in {probe_seconds}s."
                        if PERMANENT_PROBE_SECONDS > 0
                        else "."
                    ),
                    "type": "upstream_action_required",
                    "code": exc.status,
                }
            },
            status=exc.status,
            headers={"Retry-After": str(probe_seconds)},
        )
    except asyncio.CancelledError:
        event(
            "client_cancelled",
            lane=lane.name,
            recovery=entry.recovery_id,
            elapsed_seconds=round(time.monotonic() - started, 3),
        )
        raise
    finally:
        inflight.close(live)
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher
        recovery.release(entry)


async def _forward_chat(
    request, lane, body, started, inbound_body, cost, reservation, entry, live
):
    global USAGE_SUPPORTED
    cost_of_permit = live.reservation
    attempt_number = 0
    session = request.app[CLIENT]
    while True:
        if request.transport is None or request.transport.is_closing():
            raise asyncio.CancelledError
        elapsed = time.monotonic() - started
        if MAX_REQUEST_SECONDS and elapsed > MAX_REQUEST_SECONDS:
            stats.deadline_stops += 1
            event(
                "request_deadline",
                lane=lane.name,
                attempts=attempt_number,
                elapsed_seconds=round(elapsed, 1),
            )
            raise web.HTTPBadGateway(
                text="upstream did not complete within the policy request limit"
            )
        await recovery.admit(entry)
        bookings = enforcement.book(lane, cost)
        if bookings is None:
            recovery.end_attempt(entry)
            stats.rate_waits += 1
            delay = enforcement.wait_seconds(lane)
            inflight.note_rate_wait(live, delay)
            event(
                "rate_wait",
                ("lane", "attempt", "delay"),
                lane=lane.name,
                attempt=attempt_number + 1,
                delay=f"{delay:.1f}s",
            )
            await asyncio.sleep(delay)
            continue
        attempt_number += 1
        progress = Attempt()
        inflight.note_attempt(live, progress, attempt_number)
        token = ACTIVE_ATTEMPT.set(progress)
        try:
            outcome = await stream_attempt(
                request, session, lane, body, attempt_number, cost_of_permit
            )
        except TRANSPORT_ERRORS as exc:
            # Also cover a failure before stream_attempt obtained a response object.
            progress.failure = "transport_error"
            progress.error_excerpt = type(exc).__name__
            progress.retry_after = retry_delay(_HeaderBag({}), attempt_number)
            outcome = progress
        except BaseException:
            progress.failure = progress.failure or "interrupted"
            enforcement.settle(lane, bookings, cost, progress if progress.dispatched else None)
            recovery.end_attempt(entry)
            inflight.note_outcome(live, progress)
            raise
        finally:
            ACTIVE_ATTEMPT.reset(token)

        book_output(
            lane, bookings, cost, outcome if outcome.dispatched or outcome.streamed else None
        )
        recovery.end_attempt(entry)
        inflight.note_outcome(live, outcome)
        if outcome.rejected_usage and USAGE_SUPPORTED:
            USAGE_SUPPORTED = False
            stats.usage_unsupported += 1
            body = rewrite_model(inbound_body, request, lane)
            event("usage_reporting_unsupported", note="retrying without stream_options")
            continue
        failed = outcome.failed
        if not failed and outcome.streamed:
            recovery.succeed(entry)
            if lane.engine_id is not None:
                if is_usable_completion(outcome.outcome):
                    # Real content: the hang tally resets. A usable completion is the only
                    # observation that earns a reset, and it never clears a latch.
                    local_engines.note_computed(lane.engine_id)
                elif outcome.unusable_local_completion:
                    stats.local_unusable_completions += 1
                    # Recorded apart from request_complete so a response that merely happened
                    # to return 200 is not counted as an answer anywhere downstream. Headers
                    # are already out, so this cannot change the client's status; it can
                    # refuse to certify it.
                    event(
                        "local_completion_unusable",
                        ("lane", "engine", "attempt", "outcome", "status", "recovery"),
                        lane=lane.name,
                        engine=lane.engine_id,
                        attempt=attempt_number,
                        outcome=str(outcome.outcome),
                        status=outcome.status,
                        recovery=entry.recovery_id,
                    )
            event(
                "request_complete",
                (
                    "lane",
                    "input_bytes",
                    "attempts",
                    "prompt_tokens",
                    "output_tokens",
                    "estimated_output",
                    "priced_reservation",
                    "lane_reservation",
                    "estimated_input",
                    "stalled",
                    "elapsed_seconds",
                ),
                lane=lane.name,
                input_bytes=len(body),
                attempts=attempt_number,
                status=outcome.status,
                prompt_tokens=outcome.prompt_tokens,
                output_tokens=outcome.output_tokens,
                estimated_output=outcome.estimated_output,
                priced_reservation=cost_of_permit,
                lane_reservation=lane.reservation,
                estimated_input=cost.input,
                stalled=False,
                elapsed_seconds=f"{time.monotonic() - started:.3f}",
                recovery=entry.recovery_id,
            )
            return outcome.response

        if outcome.failure is None:
            outcome.failure = "upstream_error"
        recovery.fail(entry, outcome)
        if lane.engine_id is not None and partition_for_outcome(outcome.outcome) is (
            EngineFailureClass.FATAL
        ):
            # The recovery tracker keys on a request fingerprint, so it can only stop *this*
            # request. A dead engine serves the next one a different fingerprint and would
            # pay for another full prefill; the latch is per-engine and refuses before the
            # wire, which is what actually protects the operator's GPU.
            local_engines.latch_fatal(
                current_policy(),
                lane.engine_id,
                f"engine reported {outcome.outcome} on a local completion",
            )
        # The body stays out of the terminal on purpose. An intermediary's error page is the same
        # three hundred bytes of HTML every time, and this line fires once per attempt, so pasting
        # it here is what made the condition look mysterious rather than routine. `hop` carries
        # who answered and `status` what they said; the file keeps what they wrote.
        event(
            "request_failed",
            (
                "lane",
                "recovery",
                "failure",
                "failures",
                "status",
                "error_status",
                "delivered",
                "admission_ms",
                "header_ms",
                "hop",
                "elapsed_seconds",
            ),
            lane=lane.name,
            recovery=entry.recovery_id,
            failure=outcome.failure,
            failures=entry.failures,
            status=outcome.status,
            error_status=outcome.error_status,
            delivered=outcome.streamed,
            admission_ms=outcome.admission_ms,
            header_ms=outcome.header_ms,
            hop=_hop_token(outcome.hop_headers),
            error=outcome.error_excerpt,
            elapsed_seconds=round(time.monotonic() - started, 3),
        )
        if entry.failures >= FAILURE_DUMP_ATTEMPT and not entry.dumped:
            await dump_failure_body(request, lane, body, entry.failures, dump_id=entry.recovery_id)
            entry.dumped = True
        if outcome.streamed:
            return outcome.response
        if (
            lane.engine_id is not None
            and LOCAL_DISPATCH_ATTEMPTS > 1
            and entry.failures >= LOCAL_DISPATCH_ATTEMPTS
        ):
            # Bounded for local lanes because the scarce thing is the operator's own GPU
            # slot rather than a remote allowance, and because a local failure has no
            # upstream operator to fix it between attempts - retrying it forever is waiting
            # for nothing. Remote lanes are untouched: their indefinite retry is a deliberate
            # response to a provider that comes back.
            stats.deadline_stops += 1
            event(
                "local_attempt_budget_exhausted",
                ("lane", "engine", "failures", "elapsed_seconds", "recovery"),
                lane=lane.name,
                engine=lane.engine_id,
                failures=entry.failures,
                elapsed_seconds=round(elapsed, 1),
                recovery=entry.recovery_id,
            )
            raise terminal_local_failure(lane, entry.failures)
        delay = outcome.retry_after if outcome.retry_after is not None else 1.0
        event(
            "upstream_retry",
            ("lane", "attempt", "delay"),
            lane=lane.name,
            attempt=attempt_number,
            delay=f"{delay:.1f}s",
            status=outcome.status,
            recovery=entry.recovery_id,
            failure=outcome.failure,
            elapsed_seconds=round(time.monotonic() - started, 3),
            input_bytes=len(body),
            priced_reservation=cost_of_permit,
            body=outcome.error_excerpt,
        )
        await asyncio.sleep(delay)


async def create_client(app: web.Application) -> None:
    app[CLIENT] = ClientSession(
        timeout=ClientTimeout(
            total=None,
            connect=60,
            sock_connect=60,
            sock_read=SOCK_READ_TIMEOUT,
        ),
        auto_decompress=False,
    )


async def close_client(app: web.Application) -> None:
    await app[CLIENT].close()


async def open_prompt_archive(app: web.Application) -> None:
    """Start from an empty archive: a container that was killed never got the chance.

    Whole-request dumps are conversation text too, so they are cleared on the same terms.
    """
    stale = purge_prompt_log()
    event(
        "prompt_log",
        ("directory", "summary_chars", "stale_entries"),
        directory=PROMPT_LOG_HOST_DIR,
        summary_chars=PROMPT_SUMMARY_CHARS,
        stale_entries=stale,
        stale_dumps=purge_failure_dumps(),
    )


async def close_prompt_archive(app: web.Application) -> None:
    """Prompt text does not outlive the stack that produced it.

    That covers both kinds of prompt text: the archive, and the whole-request dumps a stalled
    retry loop writes beside the log. The event log itself deliberately survives, because
    numbers and short status lines are not conversation, and a fault that only surfaces after
    the stack is down has nowhere else to be read.
    """
    event(
        "prompt_log_purged",
        ("entries",),
        entries=purge_prompt_log(),
        dumps=purge_failure_dumps(),
    )


def create_app() -> web.Application:
    app = web.Application(client_max_size=MAX_REQUEST_BYTES)
    app.on_startup.append(create_client)
    app.on_startup.append(open_prompt_archive)
    app.on_cleanup.append(close_client)
    app.on_cleanup.append(close_prompt_archive)

    # Only lanes the operator's definitions produced are routable; a lane the plan does
    # not publish answers 404 rather than being admitted and failing policy validation.
    lanes = "{lane:" + "|".join(sorted(BASELINE_POLICY.lanes)) + "}"
    app.router.add_get("/healthz", health)
    app.router.add_get("/inflight", inflight_report)
    app.router.add_post(f"/{lanes}/v1/chat/completions", chat)
    app.router.add_get(f"/{lanes}/v1/models", models)
    return app


def main() -> None:
    unavailable = setup_logging()
    validate_policy()
    try:
        verify_credentials(BASELINE_POLICY)
    except PolicyDrift as exc:
        # One clean line rather than a traceback: start.sh surfaces the container's stderr,
        # and the fact names something the operator can mount, not a crash to debug.
        event("startup_refused", error=exc)
        raise SystemExit(f"model-proxy will not start: {exc}") from None
    for name, lane in sorted(BASELINE_POLICY.lanes.items()):
        event(
            "lane_config",
            lane=name,
            alias=lane.alias,
            provider=lane.provider_name,
            context=lane.context,
            input=lane.max_input,
            output=lane.output_clamp,
            reservation=lane.reservation,
            counters=",".join(lane.counters),
        )
    # Where to read the whole record, named once on the terminal so the filtered live view is
    # never a dead end. A bind the operator has not mounted says so here rather than silently
    # logging to a path that does not exist.
    if unavailable:
        event("log_unavailable", directory=LOG_DIR, error=unavailable)
    else:
        event(
            "log_file",
            file=f"{LOG_HOST_DIR}/{LOG_FILE_NAME}",
            live="all" if LIVE_ALL else "default",
        )
    web.run_app(
        create_app(),
        host="0.0.0.0",  # noqa: S104
        port=8080,
        access_log=None,
        handler_cancellation=True,
    )


if __name__ == "__main__":
    main()
