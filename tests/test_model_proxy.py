"""Provider-policy enforcement, tested against the plan the launcher would mount.

The proxy no longer knows any model number, so nothing here may introduce one either. Every
fixture is built by resolving the shipped ``./models`` and ``./providers`` the same way
``./start.sh`` does, rendering the Kimi configuration from that plan, and letting the proxy
read both. Assertions are then made about the plan's own arithmetic, so a definition change
moves the expectations instead of breaking them.
"""

import asyncio
import contextlib
import copy
import dataclasses
import io
import json
import logging
import os
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parent.parent
# The repository root as well as tools/: unittest only puts the start directory on the path, not
# its parent, so `tests.helpers` needs the root added explicitly to resolve under every way of
# running the suite - `discover -s tests`, `python -m unittest tests.test_x`, and a bare
# `python -m unittest test_x` from inside tests/.
for _directory in (ROOT, ROOT / "tools"):
    if str(_directory) not in sys.path:
        sys.path.insert(0, str(_directory))


from tests.helpers import load_script, shipped_plan  # noqa: E402

CONFIG_MERGE = load_script("kimi_config_merge", Path("tools/kimi_config_merge.py"))
RENDER = load_script("render_runtime", Path("tools/render_runtime.py"))

INTERNAL_TOKEN = "i" * 32
CACHE_SALT = "c" * 43
PROXY_TOKEN = "p" * 40
PROVIDER_KEY = "provider-fixture"

# The proxy reads its plan, its rendered configuration and its credentials at import time, so
# the fixture has to outlive every test in this module.
FIXTURES = tempfile.TemporaryDirectory()
FIXTURE_DIR = Path(FIXTURES.name)


PLAN = shipped_plan()


def write_file(name: str, text: str) -> str:
    """One file per call, in its own directory, so plan/config stamps never alias."""
    directory = Path(tempfile.mkdtemp(dir=FIXTURE_DIR))
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def write_plan(plan: dict) -> str:
    return write_file("model-policy.json", json.dumps(plan))


def render_config(plan: dict, mutate=None) -> str:
    """The Kimi configuration this plan produces, optionally broken the way an agent might."""
    text = RENDER.kimi_config(ROOT, plan, PROXY_TOKEN)
    if mutate is not None:
        document = tomllib.loads(text)
        mutate(document)
        text = CONFIG_MERGE.emit(document)
    return write_file("kimi-config.toml", text)


SECRETS_DIR = FIXTURE_DIR / "secrets"
SECRETS_DIR.mkdir()
for _provider in PLAN["providers"].values():
    for _credential in _provider["credentials"].values():
        (SECRETS_DIR / _credential["secret_name"]).write_text(f"{PROVIDER_KEY}\n")

POLICY_PATH = write_plan(PLAN)
KIMI_CONFIG_PATH = render_config(PLAN)

os.environ.update(
    {
        "MODEL_PROXY_POLICY": POLICY_PATH,
        "KIMI_CONFIG_PATH": KIMI_CONFIG_PATH,
        "MODEL_PROXY_SECRETS_DIR": str(SECRETS_DIR),
        "MODEL_PROXY_INTERNAL_TOKEN": INTERNAL_TOKEN,
        "MODEL_PROXY_CACHE_SALT": CACHE_SALT,
    }
)

try:
    PROXY = load_script("model_proxy", Path("proxy/model_proxy.py"))
except ImportError as exc:
    # Without this, unittest discovery replaces every test in this module with a single reported
    # *error*, so a host missing aiohttp looks like a host with one broken test while the whole
    # suite has silently not run. A skip names the missing prerequisite instead.
    raise unittest.SkipTest(
        f"the proxy cannot be imported without its dependencies ({exc}); install what "
        "proxy/requirements.in pins to run these tests"
    ) from None

POLICY = PROXY.BASELINE_POLICY
LANES = POLICY.lanes
PRIMARY, LONG, SUBAGENT = LANES["primary"], LANES["long"], LANES["subagent"]
PRIMARY_RESERVATION = PRIMARY.reservation
LONG_RESERVATION = LONG.reservation
SUBAGENT_RESERVATION = SUBAGENT.reservation


def priced_for(lane, estimate: int) -> int:
    return PROXY.priced_reservation(lane, estimate)

SECRET_NAMES = sorted({lane.secret_name for lane in LANES.values()})


def counters(family: str) -> list[dict]:
    return [item for item in POLICY.counters.values() if item.get("family") == family]


assert len(counters("context")) == 1 and len(counters("rate")) == 1, PLAN.keys()
CONTEXT_COUNTER = counters("context")[0]
RATE_COUNTER = counters("rate")[0]
CONTEXT_ID = CONTEXT_COUNTER["id"]
RATE_ID = RATE_COUNTER["id"]
BUDGET = CONTEXT_COUNTER["budget"]
CEILING = CONTEXT_COUNTER["ceiling"]
EXCLUSIVE_AT = CONTEXT_COUNTER["exclusive_at"]
MODEL_LIMIT = CONTEXT_COUNTER["max"]
FAN_OUT = POLICY.limits["subagent_concurrency"]
RATE_CAPACITY = RATE_COUNTER["capacity"]
RATE_UNIT = RATE_COUNTER["unit"]


def mutated() -> dict:
    """A copy of the shipped plan for a single test to break."""
    return copy.deepcopy(PLAN)


@contextlib.contextmanager
def live(plan: dict, mutate_config=None):
    """Mount a plan together with the Kimi configuration that plan would produce."""
    with (
        patch.object(PROXY, "POLICY_PATH", write_plan(plan)),
        patch.object(PROXY, "KIMI_CONFIG_PATH", render_config(plan, mutate=mutate_config)),
    ):
        yield


@contextlib.contextmanager
def live_plan(plan: dict):
    """Mount a plan beside the shipped configuration, for refusals the config cannot cause.

    A structurally broken plan often cannot be rendered at all, which is exactly the point:
    the plan is authoritative, and the proxy has to refuse it before the configuration is
    consulted.
    """
    with (
        patch.object(PROXY, "POLICY_PATH", write_plan(plan)),
        patch.object(PROXY, "KIMI_CONFIG_PATH", KIMI_CONFIG_PATH),
    ):
        yield


def loaded_policy(plan: dict, mutate_config=None) -> PROXY.RuntimePolicy:
    with live(plan, mutate_config):
        return PROXY.load_runtime_policy()


def reset_policy_state() -> None:
    PROXY._policy_cache = None
    PROXY._policy_error = None
    PROXY._policy_error_logged = False


def clean_counters() -> None:
    """Return the shared enforcement objects to a known-empty state."""
    PROXY.enforcement.sync(POLICY)
    PROXY.recovery = PROXY.RecoveryTracker()
    PROXY.inflight = PROXY.InFlightRegistry()
    for ledger in PROXY.enforcement.ledgers.values():
        ledger.bookings.clear()
        ledger.committed = 0
        ledger.server_remaining = None
        ledger.server_expires_at = 0.0
    gate = PROXY.enforcement.gates[CONTEXT_ID]
    gate.reserved = gate.active = gate.active_primary = gate.active_subagents = 0
    # A test that failed while a primary request was queued would otherwise leave this set,
    # and ``_admits`` makes every later subagent admission wait on it.
    gate.waiting_primary = 0


class Response:
    def __init__(self, headers):
        self.headers = headers


class Request:
    def __init__(self, method="POST", content_type="application/json", headers=None):
        self.method = method
        self.content_type = content_type
        self.headers = headers or {}


class SecretTests(unittest.TestCase):
    def test_a_short_provider_key_is_accepted_at_startup(self):
        # Provider keys are whatever the issuer hands out; only the harness's own internal
        # secrets have a minimum length.
        with patch.dict(os.environ, {"TEST_KEY_FILE": "", "TEST_KEY": "x"}):
            self.assertEqual(PROXY.secret("TEST_KEY_FILE", "TEST_KEY", min_length=1), "x")

    def test_file_secret_takes_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture-key"
            path.write_text(f"{PROVIDER_KEY}\n")
            with patch.dict(os.environ, {"TEST_KEY_FILE": str(path), "TEST_KEY": "fallback"}):
                self.assertEqual(
                    PROXY.secret("TEST_KEY_FILE", "TEST_KEY", min_length=1),
                    PROVIDER_KEY,
                )
                with self.assertRaisesRegex(RuntimeError, "at least 32"):
                    PROXY.secret("TEST_KEY_FILE", "TEST_KEY")
            path.write_text(" \n")
            with patch.dict(os.environ, {"TEST_KEY_FILE": str(path), "TEST_KEY": "fallback"}):
                with self.assertRaises(RuntimeError):
                    PROXY.secret("TEST_KEY_FILE", "TEST_KEY", min_length=1)

    def test_empty_provider_key_and_short_internal_secrets_are_rejected(self):
        for value in ("", " ", "\n"):
            with self.subTest(value=value), patch.dict(
                os.environ, {"TEST_KEY_FILE": "", "TEST_KEY": value}
            ), self.assertRaises(RuntimeError):
                PROXY.secret("TEST_KEY_FILE", "TEST_KEY", min_length=1)
        with patch.dict(os.environ, {"TEST_KEY_FILE": "", "TEST_KEY": "too-short"}):
            with self.assertRaisesRegex(RuntimeError, "at least 32") as error:
                PROXY.secret("TEST_KEY_FILE", "TEST_KEY")
            self.assertNotIn("too-short", str(error.exception))

    def test_the_startup_secrets_come_from_the_model_proxy_variables(self):
        # The fixture sets only MODEL_PROXY_* names, so this also fails if the proxy ever
        # reads a legacy NRP_* name again - which would mean the launcher and the container
        # disagree about who owns the internal bearer, leaving an unauthenticated agent.
        self.assertEqual(PROXY.INTERNAL_BEARER_TOKEN, INTERNAL_TOKEN)
        self.assertEqual(PROXY.CACHE_SALT, CACHE_SALT)


class CredentialTests(unittest.TestCase):
    """Provider keys arrive as per-credential files, never as environment values."""

    def test_credential_for_every_planned_lane_is_mounted(self):
        for name in SECRET_NAMES:
            with self.subTest(credential=name):
                self.assertEqual(PROXY.upstream_credential(name), PROVIDER_KEY)

    def test_two_credentials_on_one_provider_stay_separate(self):
        # Models may share a key or not; the credential id the lane names decides which
        # file its traffic is authenticated with, and the proxy never holds the value.
        plan = mutated()
        plan["providers"]["nrp"]["credentials"]["second"] = {
            "label": "second",
            "prompt": "second",
            "env": "HARNESS_SECOND_KEY",
            "key_url": "",
            "secret_name": "nrp__second",
        }
        plan["lanes"]["primary"]["credential"] = "second"
        path = SECRETS_DIR / "nrp__second"
        path.write_text("other-fixture\n")
        self.addCleanup(path.unlink)
        with live(plan):
            policy = PROXY.load_runtime_policy()
        self.assertEqual(policy.lanes["primary"].secret_name, "nrp__second")
        self.assertEqual(PROXY.upstream_credential("nrp__second"), "other-fixture")
        self.assertEqual(PROXY.upstream_credential(SUBAGENT.secret_name), PROVIDER_KEY)

    def test_credential_name_cannot_reach_outside_the_secrets_directory(self):
        for name in ("nrp/../default", "NRP__DEFAULT", "a" * 65, "nrp default"):
            with self.subTest(name=name), self.assertRaisesRegex(PROXY.PolicyDrift, "invalid"):
                PROXY.upstream_credential(name)

    def test_missing_credential_fails_closed(self):
        with self.assertRaisesRegex(PROXY.PolicyDrift, "not mounted"):
            PROXY.upstream_credential("nrp__absent")

    def test_empty_credential_fails_closed(self):
        path = SECRETS_DIR / "nrp__empty_fixture"
        path.write_text("\n")
        self.addCleanup(path.unlink)
        with self.assertRaisesRegex(PROXY.PolicyDrift, "is empty"):
            PROXY.upstream_credential("nrp__empty_fixture")

    def test_startup_reads_every_credential_the_plan_names(self):
        # A credential mounted after the proxy started is picked up per request, but one that
        # was never mounted has to stop the launch. Otherwise the operator's first sign of it is
        # a failure mid-conversation that looks like the upstream being unwell.
        PROXY.verify_credentials(POLICY)

        plan = mutated()
        credential = plan["lanes"]["primary"]["credential"]
        plan["providers"]["nrp"]["credentials"][credential]["secret_name"] = "nrp__never_mounted"
        missing = loaded_policy(plan)
        with self.assertRaisesRegex(PROXY.PolicyDrift, "nrp__never_mounted"):
            PROXY.verify_credentials(missing)

    def test_startup_reads_each_credential_once_however_many_lanes_share_it(self):
        # All three shipped lanes authenticate with the one NRP key, so a per-lane read would be
        # three opens of one file. The refusal above is the behaviour that matters; this is the
        # shape that keeps it cheap and keeps the sorted order stable in the message.
        seen: list[str] = []
        with patch.object(PROXY, "upstream_credential", side_effect=seen.append):
            PROXY.verify_credentials(POLICY)
        self.assertEqual(seen, SECRET_NAMES)


class RequestValidationTests(unittest.TestCase):
    def test_only_planned_lane_routes_are_registered(self):
        app = PROXY.create_app()
        routes = {(route.method, route.resource.canonical) for route in app.router.routes()}

        # aiohttp reports a dynamic resource by its canonical template; it does
        # not expand the lane regex into one canonical path per allowed value.
        # add_get also registers the corresponding HEAD route automatically.
        self.assertEqual(
            routes,
            {
                ("GET", "/healthz"),
                ("HEAD", "/healthz"),
                ("GET", "/inflight"),
                ("HEAD", "/inflight"),
                ("POST", "/{lane}/v1/chat/completions"),
                ("GET", "/{lane}/v1/models"),
                ("HEAD", "/{lane}/v1/models"),
            },
        )

        # The canonical form omits the variable's regex, so verify separately that both
        # dynamic resources restrict traffic to the lanes the plan actually published.
        alternation = "|".join(sorted(LANES))
        dynamic_patterns = {
            route.resource.get_info()["pattern"].pattern
            for route in app.router.routes()
            if route.resource.canonical.startswith("/{lane}/")
        }
        self.assertEqual(
            dynamic_patterns,
            {
                rf"/(?P<lane>{alternation})/v1/chat/completions",
                rf"/(?P<lane>{alternation})/v1/models",
            },
        )

    def test_a_lane_the_plan_does_not_publish_is_not_routable(self):
        plan = mutated()
        del plan["lanes"]["long"]
        # The shipped plan designates the lane this test withdraws, and the renderer rightly
        # refuses that; which routes get published is the question under test, so leave the
        # plan servable.
        plan["agent_lane"] = "primary"
        name = "model_proxy_without_the_long_lane"
        environment = {
            "MODEL_PROXY_POLICY": write_plan(plan),
            "KIMI_CONFIG_PATH": render_config(plan),
            "MODEL_PROXY_SECRETS_DIR": str(SECRETS_DIR),
            "MODEL_PROXY_INTERNAL_TOKEN": INTERNAL_TOKEN,
            "MODEL_PROXY_CACHE_SALT": CACHE_SALT,
        }
        with patch.dict(os.environ, environment):
            variant = load_script(name, Path("proxy/model_proxy.py"))
        self.addCleanup(sys.modules.pop, name, None)

        self.assertNotIn("long", variant.BASELINE_POLICY.lanes)
        patterns = {
            route.resource.get_info()["pattern"].pattern
            for route in variant.create_app().router.routes()
            if route.resource.canonical.startswith("/{lane}/")
        }
        # Built from the variant's own lanes rather than counted, so this says both things at
        # once: the deselected lane is out of the alternation, and the lanes that remain are
        # still routable. A count would pass on an empty app, and "long" would slip through as a
        # substring of some other lane's name.
        remaining = "|".join(sorted(variant.BASELINE_POLICY.lanes))
        self.assertEqual(
            patterns,
            {
                rf"/(?P<lane>{remaining})/v1/chat/completions",
                rf"/(?P<lane>{remaining})/v1/models",
            },
        )

    def test_model_is_rewritten_to_the_lane_model(self):
        body = PROXY.rewrite_model(
            json.dumps({"model": "a-different-alias", "messages": []}).encode(),
            Request(),
            SUBAGENT,
        )
        payload = json.loads(body)
        self.assertEqual(payload["model"], SUBAGENT.model)
        self.assertEqual(payload["cache_salt"], CACHE_SALT)

    def test_a_body_leaves_as_utf8_rather_than_as_escapes(self):
        """The wire body carries the text, not an ASCII picture of it.

        Escaping each non-ASCII character to a six-byte ``\\uXXXX`` roughly doubles what a
        conversation not written in English costs to upload - measured as 10,387 bytes of growth
        between one long-lane request arriving and it being dispatched - and buys nothing, since
        the payload is identical either way and UTF-8 is what RFC 8259 specifies for JSON text.
        """
        text = "解释一下这个报错 🙏" * 200
        inbound = json.dumps(
            {"model": "qwen3-subagent", "messages": [{"role": "user", "content": text}]}
        ).encode()

        body = PROXY.rewrite_model(inbound, Request(), SUBAGENT)

        payload = json.loads(body)
        self.assertEqual(payload["messages"][0]["content"], text, "the same string either way")
        self.assertNotIn(b"\\u", body, "no escape sequences on the wire")
        self.assertIn(text.encode("utf-8")[:12], body, "the characters themselves")
        self.assertLess(
            len(body),
            len(json.dumps(payload, separators=(",", ":")).encode()),
            "and strictly fewer bytes than the escaping would have cost",
        )

    def test_a_provider_that_does_not_want_the_cache_salt_gets_none(self):
        # The salt exists so a shared gateway cannot key its prompt cache on one operator's
        # content. A model server on that operator's own machine has no such cache, and an engine
        # is under no obligation to ignore a field it does not model - so it must not receive one.
        payload = json.loads(
            PROXY.rewrite_model(
                json.dumps({"model": "qwen3-subagent", "messages": []}).encode(),
                Request(),
                dataclasses.replace(SUBAGENT, sends_cache_salt=False),
            )
        )
        self.assertNotIn("cache_salt", payload)
        # Everything else the lane owns still rides along: the flag is about one field, not about
        # the rewrite.
        self.assertEqual(payload["model"], SUBAGENT.model)
        self.assertEqual(payload["max_completion_tokens"], SUBAGENT.output_clamp)

    def test_a_lane_routes_to_its_own_origin_and_otherwise_to_its_providers(self):
        # Two local models are two engine processes on two ports, and the plan carries that per
        # lane; a remote model declares nothing per lane and keeps the provider's documented host.
        entry = {
            "alias": "qwen27m-subagent",
            "provider_name": "local_mps-subagent",
            "provider": "local_mps",
            "model": "Qwen3.8-27B",
            "credential": "default",
            "context_tokens": 16384,
            "input_tokens": 8192,
            "output_clamp_tokens": 4096,
            "counters": [],
        }
        providers = {
            "local_mps": {
                "base_url": "http://host.docker.internal:8181",
                "credentials": {"default": {"secret_name": "local_mps__default"}},
            }
        }
        local = PROXY._lane_from_plan("subagent", entry, providers, 8192)
        self.assertEqual(local.base_url, "http://host.docker.internal:8181")
        self.assertTrue(local.sends_cache_salt)
        routed = PROXY._lane_from_plan(
            "subagent", {**entry, "base_url": "http://host.docker.internal:8182"}, providers, 8192
        )
        self.assertEqual(routed.base_url, "http://host.docker.internal:8182")

    def test_an_unusable_lane_origin_is_refused_at_load(self):
        entry = {
            "alias": "a",
            "provider_name": "p",
            "provider": "local_mps",
            "model": "m",
            "credential": "default",
            "context_tokens": 16384,
            "input_tokens": 8192,
            "output_clamp_tokens": 4096,
            "counters": [],
            "base_url": "ftp://nowhere",
        }
        providers = {
            "local_mps": {
                "base_url": "http://host.docker.internal:8181",
                "credentials": {"default": {"secret_name": "local_mps__default"}},
            }
        }
        with self.assertRaisesRegex(PROXY.PolicyDrift, "no usable endpoint"):
            PROXY._lane_from_plan("subagent", entry, providers, 8192)

    def test_a_body_cannot_ask_for_a_bigger_window_than_its_lane_reserved(self):
        oversized = PROXY.rewrite_model(
            json.dumps({"messages": [], "max_tokens": 10 * PRIMARY.output_clamp}).encode(),
            Request(),
            PRIMARY,
        )
        self.assertEqual(json.loads(oversized)["max_tokens"], PRIMARY.output_clamp)

    def test_malformed_json_is_rejected(self):
        with self.assertRaises(PROXY.web.HTTPBadRequest):
            PROXY.rewrite_model(b"{not-json", Request(), SUBAGENT)

    def test_non_finite_numbers_are_rejected(self):
        for body in (b'{"messages":[],"temperature":NaN}', b'{"messages":[],"top_p":Infinity}'):
            with self.subTest(body=body), self.assertRaises(PROXY.web.HTTPBadRequest):
                PROXY.rewrite_model(body, Request(), SUBAGENT)

    def test_duplicate_json_keys_are_rejected(self):
        with self.assertRaises(PROXY.web.HTTPBadRequest):
            PROXY.rewrite_model(b'{"messages":[],"messages":[]}', Request(), SUBAGENT)

    def test_a_missing_messages_array_is_rejected(self):
        with self.assertRaises(PROXY.web.HTTPBadRequest):
            PROXY.rewrite_model(json.dumps({"prompt": "hi"}).encode(), Request(), SUBAGENT)

    def test_a_non_string_model_is_rejected(self):
        with self.assertRaises(PROXY.web.HTTPBadRequest):
            PROXY.rewrite_model(
                json.dumps({"messages": [], "model": {"evil": True}}).encode(),
                Request(),
                SUBAGENT,
            )

    def test_incorrect_internal_bearer_is_rejected(self):
        with self.assertRaises(PROXY.web.HTTPUnauthorized):
            PROXY.authorize_client(Request(headers={"Authorization": "Bearer wrong"}))

    def test_valid_internal_bearer_is_accepted(self):
        PROXY.authorize_client(Request(headers={"Authorization": f"Bearer {INTERNAL_TOKEN}"}))

    def test_conflicting_output_limits_are_rejected(self):
        with self.assertRaises(PROXY.web.HTTPBadRequest):
            PROXY.rewrite_model(
                json.dumps({"messages": [], "max_tokens": 2, "max_completion_tokens": 3}).encode(),
                Request(),
                SUBAGENT,
            )

    def test_connection_nominated_header_is_removed(self):
        request = Request(headers={"Connection": "X-Remove", "X-Remove": "secret", "X-Keep": "yes"})
        headers = PROXY.filtered_request_headers(request, PROVIDER_KEY)
        self.assertNotIn("X-Remove", headers)
        self.assertEqual(headers["X-Keep"], "yes")

    def test_the_provider_key_replaces_the_internal_one(self):
        # The agent's bearer is the harness token; it must never reach the provider, and
        # the provider key must never be readable by the agent.
        request = Request(headers={"Authorization": f"Bearer {INTERNAL_TOKEN}"})
        headers = PROXY.filtered_request_headers(request, PROVIDER_KEY)
        self.assertEqual(headers["Authorization"], f"Bearer {PROVIDER_KEY}")

    def test_upstream_requests_ask_for_identity_encoding(self):
        # Usage is read out of the response stream, so it must not be compressed.
        headers = PROXY.filtered_request_headers(
            Request(headers={"Accept-Encoding": "gzip"}), PROVIDER_KEY
        )
        self.assertEqual(headers["Accept-Encoding"], "identity")

    def test_traffic_goes_to_the_endpoint_the_provider_publishes(self):
        with live(mutated()):
            policy = PROXY.load_runtime_policy()
        for name, lane in policy.lanes.items():
            with self.subTest(lane=name):
                provider = PLAN["providers"][PLAN["lanes"][name]["provider"]]
                self.assertEqual(lane.base_url, provider["base_url"].rstrip("/"))
                self.assertEqual(lane.model, PLAN["lanes"][name]["model"])


class RetryDelayTests(unittest.TestCase):
    def test_numeric_retry_after_is_not_shortened(self):
        self.assertEqual(PROXY.retry_delay(Response({"Retry-After": "900"}), 1), 900)

    def test_http_date_retry_after(self):
        with patch.object(PROXY.time, "time", return_value=1_000.0):
            delay = PROXY.retry_delay(Response({"Retry-After": "Thu, 01 Jan 1970 00:18:20 GMT"}), 1)
        self.assertEqual(delay, 100)

    def test_epoch_millisecond_reset(self):
        now = time.time()
        with patch.object(PROXY.time, "time", return_value=now):
            delay = PROXY.retry_delay(Response({"x-ratelimit-reset": str((now + 45) * 1000)}), 1)
        self.assertAlmostEqual(delay, 45, places=3)


class PlanLoadingTests(unittest.TestCase):
    """A plan the proxy cannot serve is refused before it can cost anybody anything."""

    def load(self, plan):
        with live_plan(plan):
            return PROXY.load_runtime_policy()

    def test_a_plan_of_another_schema_version_is_refused(self):
        plan = mutated()
        plan["schema_version"] = plan["schema_version"] + 1
        with self.assertRaisesRegex(PROXY.PolicyDrift, "schema"):
            self.load(plan)

    def test_an_unreadable_plan_is_refused(self):
        with patch.object(PROXY, "POLICY_PATH", str(FIXTURE_DIR / "nope.json")):
            with self.assertRaisesRegex(PROXY.PolicyDrift, "cannot read model policy"):
                PROXY.load_runtime_policy()

    def test_a_plan_with_no_lanes_or_no_providers_is_refused(self):
        for key in ("lanes", "providers"):
            plan = mutated()
            plan[key] = {}
            with self.subTest(key=key), self.assertRaisesRegex(PROXY.PolicyDrift, key):
                self.load(plan)

    def test_a_lane_naming_a_provider_the_plan_omits_is_refused(self):
        plan = mutated()
        plan["lanes"]["primary"]["provider"] = "who"
        with self.assertRaisesRegex(PROXY.PolicyDrift, "which the plan omits"):
            self.load(plan)

    def test_a_lane_naming_a_credential_the_provider_omits_is_refused(self):
        plan = mutated()
        plan["lanes"]["primary"]["credential"] = "nope"
        with self.assertRaisesRegex(PROXY.PolicyDrift, "credential"):
            self.load(plan)

    def test_a_provider_without_a_usable_endpoint_is_refused(self):
        plan = mutated()
        for provider in plan["providers"].values():
            provider["base_url"] = "not-a-url"
        with self.assertRaisesRegex(PROXY.PolicyDrift, "no usable endpoint"):
            self.load(plan)

    def test_a_lane_number_must_be_a_positive_integer(self):
        for key, value in (
            ("context_tokens", 0),
            ("input_tokens", "not-an-integer"),
            ("output_clamp_tokens", -1),
        ):
            plan = mutated()
            plan["lanes"]["subagent"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(PROXY.PolicyDrift, "positive"):
                self.load(plan)

    def test_a_lane_name_that_cannot_be_a_route_is_refused(self):
        plan = mutated()
        plan["lanes"]["Pri"] = plan["lanes"].pop("primary")
        with self.assertRaisesRegex(PROXY.PolicyDrift, "cannot be used in a route"):
            self.load(plan)


class ConfigurationDriftTests(unittest.TestCase):
    """The rendered Kimi configuration is cross-checked, never trusted."""

    def drift(self, mutate):
        with self.assertRaises(PROXY.PolicyDrift) as caught:
            loaded_policy(mutated(), mutate)
        return str(caught.exception)

    def test_the_secondary_binding_must_name_the_subagent_lane_model(self):
        def mutate(document):
            document["secondary_model"]["default_model"] = PRIMARY.alias

        self.assertIn(SUBAGENT.alias, self.drift(mutate))

    def test_a_lost_secondary_table_is_drift(self):
        # Kimi would then let every child inherit the caller's model, which is the one shape of
        # drift the fan-out makes most expensive.
        def mutate(document):
            del document["secondary_model"]

        self.assertIn(SUBAGENT.alias, self.drift(mutate))

    def test_the_retired_force_key_is_drift(self):
        # Ignored upstream, and the rendered snapshot is written by this launcher alone, so a table
        # carrying it is an old baseline or a hand-edited file. Either way Kimi answers it with a
        # configuration warning the operator would read at every launch.
        def mutate(document):
            document["secondary_model"]["force"] = True

        self.assertIn("removed key", self.drift(mutate))

    def test_the_default_model_must_be_the_designated_agent_lane_model(self):
        def mutate(document):
            document["default_model"] = SUBAGENT.alias

        self.assertIn(LONG.alias, self.drift(mutate))

    def test_the_agent_lane_is_what_the_default_model_is_checked_against(self):
        # The whole point of the launch-time window choice: the check follows the designation
        # rather than the lane named primary. The shipped designation is the queued long lane,
        # so the test re-opens the session on the concurrent one: that plan's own rendered
        # config must pass, and anything priced to the withdrawn lane would not.
        plan = mutated()
        plan["agent_lane"] = "primary"
        with live(plan):
            PROXY.enforce_kimi_configuration(PROXY.load_runtime_policy())

        def mutate(document):
            document["default_model"] = LONG.alias

        with self.assertRaises(PROXY.PolicyDrift) as caught:
            loaded_policy(plan, mutate)
        self.assertIn(PRIMARY.alias, str(caught.exception))

    def test_an_agent_lane_the_plan_does_not_publish_is_refused(self):
        plan = mutated()
        plan["agent_lane"] = "long"
        del plan["lanes"]["long"]
        with live_plan(plan):
            with self.assertRaises(PROXY.PolicyDrift) as caught:
                PROXY.load_runtime_policy()
        self.assertIn("agent lane", str(caught.exception))

    def test_kimi_must_still_offer_every_planned_lane(self):
        def mutate(document):
            del document["models"][LONG.alias]

        self.assertIn("does not offer", self.drift(mutate))

    def test_a_lane_model_must_keep_its_provider_binding(self):
        def mutate(document):
            document["models"][SUBAGENT.alias]["provider"] = PRIMARY.provider_name

        self.assertIn("binds", self.drift(mutate))

    def test_a_lane_must_keep_the_size_the_plan_priced(self):
        for key in ("max_context_size", "max_input_size"):

            def mutate(document, key=key):
                document["models"][PRIMARY.alias][key] += 1

            self.assertIn("sizes", self.drift(mutate))

    def test_the_output_reserve_must_match_the_plan(self):
        def mutate(document):
            document["loop_control"]["reserved_context_size"] += 1

        self.assertIn("budgeted", self.drift(mutate))

    def test_a_config_that_cannot_be_parsed_is_refused(self):
        with live(mutated()):
            with patch.object(PROXY, "KIMI_CONFIG_PATH", str(FIXTURE_DIR / "gone.toml")):
                with self.assertRaisesRegex(PROXY.PolicyDrift, "cannot read the rendered"):
                    PROXY.load_runtime_policy()


class ValidationTests(unittest.TestCase):
    """Startup proves the plan is servable; it never decides a limit itself.

    The servability of the shipped plan itself is not repeated here as a test: importing the
    module above already runs ``validate_policy(BASELINE_POLICY)``, which is why a plan that
    could not be served fails every test in this file rather than one of them.
    """

    def test_a_lane_that_could_never_be_admitted_stops_startup(self):
        plan = mutated()
        lane = plan["lanes"]["primary"]
        # A reservation above the budget is served alone, so it is only truly unservable when
        # the provider offers no threshold large enough to licence that solitude - nothing that
        # ever finishes can then make room for it, and it would wait forever on an idle counter.
        reservation = CEILING + 1
        lane["output_clamp_tokens"] = reservation // 2
        lane["input_tokens"] = reservation - lane["output_clamp_tokens"]
        lane["context_tokens"] = reservation + plan["reserved_context_size"]
        plan["counters"][CONTEXT_ID]["exclusive_at"] = None
        policy = loaded_policy(plan)
        with self.assertRaisesRegex(RuntimeError, "could ever be admitted"):
            PROXY.validate_policy(policy)

    def test_a_budget_with_no_published_ceiling_stops_startup_by_name(self):
        # The larger figure a lone request may occupy is what bounds a reservation the budget
        # cannot hold, and a provider is free to publish the budget without it. `ceiling` is then
        # absent, so deciding this lane's fate compared `int <= None` and died as a TypeError
        # traceback out of startup rather than the sentence that names the lane and the counter -
        # the same refusal the test above pins, reached from the other missing number.
        plan = mutated()
        plan["counters"][CONTEXT_ID]["ceiling"] = None
        plan["counters"][CONTEXT_ID]["exclusive_at"] = None
        lane = plan["lanes"]["primary"]
        reservation = BUDGET + 1
        lane["output_clamp_tokens"] = reservation // 2
        lane["input_tokens"] = reservation - lane["output_clamp_tokens"]
        lane["context_tokens"] = reservation + plan["reserved_context_size"]
        policy = loaded_policy(plan)
        with self.assertRaisesRegex(RuntimeError, "could ever be admitted"):
            PROXY.validate_policy(policy)

    def test_a_reservation_between_the_budget_and_the_ceiling_starts(self):
        # The band the check above used to refuse outright: too large to share the margin-
        # reduced budget, well within the provider's own ceiling, and so served alone rather
        # than stranded. Refusing it would turn an ordinary long session into a failed launch.
        plan = mutated()
        lane = plan["lanes"]["primary"]
        reservation = BUDGET + (CEILING - BUDGET) // 2
        lane["output_clamp_tokens"] = reservation // 2
        lane["input_tokens"] = reservation - lane["output_clamp_tokens"]
        lane["context_tokens"] = reservation + plan["reserved_context_size"]
        policy = loaded_policy(plan)
        PROXY.validate_policy(policy)
        gate = PROXY.FairUseGate(CONTEXT_ID, budget=BUDGET, ceiling=CEILING, exclusive_at=None)
        self.assertTrue(gate.runs_alone(reservation))

    def test_an_exclusivity_threshold_above_its_own_ceiling_stops_startup(self):
        # Split the two numbers the wrong way and prices between them belong to no rule: too
        # large for the budget, too small for solitude, and above the published aggregate.
        plan = mutated()
        plan["counters"][CONTEXT_ID]["exclusive_at"] = CEILING + 1
        policy = loaded_policy(plan)
        with self.assertRaisesRegex(RuntimeError, "above the"):
            PROXY.validate_policy(policy)

    def test_a_subagent_batch_over_the_budget_stops_startup(self):
        plan = mutated()
        plan["limits"]["subagent_concurrency"] = FAN_OUT + 1
        policy = loaded_policy(plan)
        with self.assertRaisesRegex(RuntimeError, "exceed the"):
            PROXY.validate_policy(policy)

    def test_a_budget_above_the_aggregate_ceiling_stops_startup(self):
        plan = mutated()
        plan["counters"][CONTEXT_ID]["budget"] = CEILING + 1
        policy = loaded_policy(plan)
        with self.assertRaisesRegex(RuntimeError, "aggregate ceiling"):
            PROXY.validate_policy(policy)

    def test_a_lane_naming_an_unknown_counter_stops_startup(self):
        plan = mutated()
        plan["lanes"]["subagent"]["counters"] = ["context:nope"]
        policy = loaded_policy(plan)
        with self.assertRaisesRegex(RuntimeError, "unknown counter"):
            PROXY.validate_policy(policy)

    def test_a_zero_ingress_bound_stops_startup(self):
        with patch.object(PROXY, "MAX_QUEUED", 0):
            with self.assertRaisesRegex(RuntimeError, "MODEL_PROXY_MAX_QUEUED must be positive"):
                PROXY.validate_policy(POLICY)

    def test_a_request_deadline_that_is_neither_zero_nor_positive_stops_startup(self):
        with patch.object(PROXY, "MAX_REQUEST_SECONDS", -1):
            with self.assertRaisesRegex(
                RuntimeError, "MAX_REQUEST_SECONDS must be 0 for unlimited or a positive number"
            ):
                PROXY.validate_policy(POLICY)

    def test_a_negative_backup_count_stops_startup(self):
        with patch.object(PROXY, "LOG_BACKUPS", -1):
            with self.assertRaisesRegex(RuntimeError, "LOG_BACKUPS must not be negative"):
                PROXY.validate_policy(POLICY)

    def test_a_lane_cannot_claim_engine_accounting_without_an_engine(self):
        # Token accounting and output mode have to agree, or a lane would be measured by a rule the
        # plan never gave it: remaining_context is only meaningful against an engine's own window.
        plan = mutated()
        plan["lanes"]["subagent"]["output_mode"] = "remaining_context"
        with self.assertRaisesRegex(RuntimeError, "needs an engine for local token accounting"):
            PROXY.validate_policy(loaded_policy(plan))

    def test_a_window_smaller_than_input_plus_reservation_stops_startup(self):
        plan = mutated()
        lane = plan["lanes"]["primary"]
        lane["context_tokens"] = lane["input_tokens"] - 1
        with self.assertRaisesRegex(RuntimeError, "reserved does not fit its"):
            PROXY.validate_policy(loaded_policy(plan))

    def test_a_clamp_that_cannot_fit_beside_its_input_stops_startup(self):
        # Exactly at input + reserved the previous check passes, so this is the only bound left that
        # can notice a clamp with nowhere to go -- a fixed lane would otherwise promise more output
        # tokens than its own window can ever hold.
        plan = mutated()
        lane = plan["lanes"]["primary"]
        lane["context_tokens"] = lane["input_tokens"] + plan["reserved_context_size"]
        with self.assertRaisesRegex(RuntimeError, "output clamp does not fit its"):
            PROXY.validate_policy(loaded_policy(plan))

    def test_an_input_guard_below_the_window_stops_startup(self):
        with patch.object(PROXY, "INPUT_GUARD_PERCENT", 99):
            with self.assertRaisesRegex(RuntimeError, "at least 100"):
                PROXY.validate_policy(POLICY)


class EnforcementSyncTests(unittest.TestCase):
    """The live counter objects are whatever the plan publishes, no more and no less."""

    def setUp(self):
        clean_counters()
        self.addCleanup(clean_counters)

    def test_the_shipped_plan_yields_one_context_gate_and_one_rate_ledger(self):
        self.assertEqual(sorted(PROXY.enforcement.gates), [CONTEXT_ID])
        self.assertEqual(sorted(PROXY.enforcement.ledgers), [RATE_ID])

    def test_context_gate_carries_the_plan_numbers(self):
        gate = PROXY.enforcement.gates[CONTEXT_ID]
        self.assertEqual(gate.budget, BUDGET)
        self.assertEqual(gate.exclusive_at, EXCLUSIVE_AT)
        self.assertEqual(gate.limit, MODEL_LIMIT)
        self.assertEqual(gate.subagent_limit, FAN_OUT)

    def test_rate_ledger_meters_the_unit_the_rule_names(self):
        ledger = PROXY.enforcement.ledgers[RATE_ID]
        self.assertEqual(ledger.capacity, RATE_CAPACITY)
        self.assertEqual(ledger.unit, RATE_UNIT)

    def test_syncing_a_smaller_plan_forgets_the_counters_it_no_longer_publishes(self):
        policy = PROXY.RuntimePolicy(
            lanes={"subagent": SUBAGENT},
            counters={RATE_ID: RATE_COUNTER},
            limits={},
            reserved=POLICY.reserved,
            providers=("nrp",),
        )
        PROXY.enforcement.sync(policy)
        self.assertEqual(PROXY.enforcement.gates, {})
        self.assertEqual(sorted(PROXY.enforcement.ledgers), [RATE_ID])

    def test_sync_moves_the_numbers_but_keeps_the_objects(self):
        before = PROXY.enforcement.gates[CONTEXT_ID]
        plan = mutated()
        plan["counters"][CONTEXT_ID]["budget"] = BUDGET - 1000
        loaded_policy(plan)
        PROXY.enforcement.sync(
            PROXY.RuntimePolicy(
                lanes=dict(POLICY.lanes),
                counters={
                    CONTEXT_ID: plan["counters"][CONTEXT_ID],
                    RATE_ID: RATE_COUNTER,
                },
                limits=POLICY.limits,
                reserved=POLICY.reserved,
                providers=POLICY.providers,
            )
        )
        self.assertIs(PROXY.enforcement.gates[CONTEXT_ID], before)
        self.assertEqual(before.budget, BUDGET - 1000)

    def test_a_lane_only_holds_its_own_counters_in_sorted_order(self):
        for name, lane in POLICY.lanes.items():
            with self.subTest(lane=name):
                self.assertEqual(sorted(lane.counters), list(lane.counters))
                gates = PROXY.enforcement.gates_for(lane)
                self.assertEqual(
                    [gate.counter_id for gate in gates],
                    [key for key in lane.counters if key in PROXY.enforcement.gates],
                )
                ledgers = PROXY.enforcement.ledgers_for(lane)
                self.assertEqual(
                    [key for key, _ledger in ledgers],
                    [key for key in lane.counters if key in PROXY.enforcement.ledgers],
                )


class FairUseGateTests(unittest.IsolatedAsyncioTestCase):
    def gate(self, **kwargs):
        arguments = {
            "budget": BUDGET,
            "exclusive_at": EXCLUSIVE_AT,
            "limit": MODEL_LIMIT,
            "subagent_limit": FAN_OUT,
        }
        arguments.update(kwargs)
        return PROXY.FairUseGate("fixture", **arguments)

    async def test_waiting_primary_blocks_a_new_subagent(self):
        gate = self.gate(budget=PRIMARY_RESERVATION + SUBAGENT_RESERVATION - 1)
        events = []
        release_first = asyncio.Event()

        async def first_subagent():
            async with gate.slot("subagent", SUBAGENT_RESERVATION):
                events.append("subagent-one-enter")
                await release_first.wait()
                events.append("subagent-one-exit")

        async def primary():
            async with gate.slot("primary", PRIMARY_RESERVATION):
                events.append("primary")

        async def second_subagent():
            async with gate.slot("subagent", SUBAGENT_RESERVATION):
                events.append("subagent-two")

        first = asyncio.create_task(first_subagent())
        while gate.active_subagents != 1:
            await asyncio.sleep(0)
        primary_task = asyncio.create_task(primary())
        while gate.waiting_primary != 1:
            await asyncio.sleep(0)
        second = asyncio.create_task(second_subagent())
        await asyncio.sleep(0)
        release_first.set()
        await asyncio.gather(first, primary_task, second)
        self.assertLess(events.index("primary"), events.index("subagent-two"))

    async def test_cancelled_primary_releases_waiter_count(self):
        gate = self.gate(budget=PRIMARY_RESERVATION + SUBAGENT_RESERVATION - 1)
        async with gate.slot("subagent", SUBAGENT_RESERVATION):
            task = asyncio.create_task(self._take_slot(gate, "primary", PRIMARY_RESERVATION))
            while gate.waiting_primary != 1:
                await asyncio.sleep(0)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            self.assertEqual(gate.waiting_primary, 0)

    async def test_subagent_concurrency_is_capped(self):
        gate = self.gate(budget=10**9, subagent_limit=2)
        active = 0
        maximum = 0
        entered = asyncio.Event()
        release = asyncio.Event()

        async def subagent():
            nonlocal active, maximum
            async with gate.slot("subagent", SUBAGENT_RESERVATION):
                active += 1
                maximum = max(maximum, active)
                if active == 2:
                    entered.set()
                await release.wait()
                active -= 1

        tasks = [asyncio.create_task(subagent()) for _ in range(3)]
        await entered.wait()
        await asyncio.sleep(0)
        self.assertEqual(gate.active_subagents, 2)
        release.set()
        await asyncio.gather(*tasks)
        self.assertEqual(maximum, 2)

    async def test_the_resolved_fan_out_is_the_most_the_budget_allows(self):
        # Greedy by design: the plan sizes the swarm at the largest batch that fits, and
        # the gate admits exactly that many at once, with no artificial headroom left over.
        self.assertEqual(FAN_OUT, BUDGET // SUBAGENT_RESERVATION)
        self.assertEqual(await self._peak(["subagent"] * (FAN_OUT + 3)), FAN_OUT)
        self.assertEqual(
            await self._peak(["subagent"] * (FAN_OUT + 3), subagent_limit=None), FAN_OUT
        )

    async def test_the_primary_lane_shares_the_budget_with_one_subagent(self):
        # 262,144 + 64,000 stays inside the resolved budget, so the operator's own turn and
        # one child run together; a second child has to wait for a slot to open.
        self.assertLessEqual(PRIMARY_RESERVATION + SUBAGENT_RESERVATION, BUDGET)
        self.assertGreater(PRIMARY_RESERVATION + 2 * SUBAGENT_RESERVATION, BUDGET)
        self.assertEqual(
            await self._peak(["primary", *(["subagent"] * FAN_OUT)]),
            2,
        )

    async def test_an_exclusive_reservation_runs_alone(self):
        self.assertEqual(
            await self._peak(["long", "subagent", "subagent", "primary"]),
            1,
        )

    async def test_exclusivity_follows_the_threshold_not_the_lane_name(self):
        gate = self.gate(exclusive_at=None)
        self.assertFalse(gate.is_exclusive(EXCLUSIVE_AT))
        gate = self.gate(exclusive_at=EXCLUSIVE_AT)
        self.assertTrue(gate.is_exclusive(EXCLUSIVE_AT))
        self.assertFalse(gate.is_exclusive(EXCLUSIVE_AT - 1))

    async def test_a_small_long_request_overlaps_other_traffic(self):
        # The long lane's worst case is exclusive, but the gate prices the request in front
        # of it. Two modest /long calls stay under both the threshold and the aggregate
        # budget, so they run together — which is the point: a wider window becomes
        # reachable without buying solitude along with it. A non-exclusive long request
        # must also not yield to itself; only children give way to a queued primary.
        modest = priced_for(LONG, 100_000)
        self.assertLess(modest, EXCLUSIVE_AT)
        self.assertLessEqual(2 * modest, BUDGET)
        self.assertEqual(await self._peak_priced([("long", modest), ("long", modest)]), 2)

    async def test_a_price_between_the_budget_and_the_threshold_is_still_served(self):
        # Per-request pricing means a big-but-not-huge turn on the wide lane can cost more than
        # the aggregate budget without reaching the exclusivity threshold. Nothing that ever
        # finishes can free room for such a price, so waiting on the budget would strand it:
        # it is served alone instead. The estimate below is one the lane actually produces, so
        # this is the shape of a real long session, not only an arithmetic curiosity.
        estimate = BUDGET + 1 - LONG.output_clamp
        stranded = priced_for(LONG, estimate)
        self.assertEqual(stranded, BUDGET + 1)
        self.assertLess(stranded, EXCLUSIVE_AT)
        gate = self.gate()
        await asyncio.wait_for(self._take_slot(gate, "long", stranded), timeout=5)
        self.assertEqual((gate.active, gate.reserved), (0, 0))

    async def test_a_price_over_the_budget_does_not_share_the_pool(self):
        # Served alone is the whole of it: the stranded price still excludes everything else,
        # because admitting another request beside it is what the budget forbids.
        stranded = BUDGET + 1
        self.assertLess(stranded, EXCLUSIVE_AT)
        self.assertEqual(
            await self._peak_priced([("long", stranded), ("subagent", SUBAGENT_RESERVATION)]),
            1,
        )

    async def test_a_request_priced_over_the_threshold_serialises_the_pool(self):
        # The same route at full size does hold the pool. Exclusivity is a property of the
        # price, so a big /long request waits for an idle child and blocks a new one.
        self.assertGreaterEqual(LONG_RESERVATION, EXCLUSIVE_AT)
        self.assertEqual(
            await self._peak_priced(
                [("subagent", SUBAGENT_RESERVATION), ("long", LONG_RESERVATION)]
            ),
            1,
        )

    async def test_a_priced_reservation_never_exceeds_the_lane_worst_case(self):
        self.assertEqual(priced_for(LONG, 10**9), LONG_RESERVATION)
        self.assertEqual(priced_for(SUBAGENT, 0), 1 + SUBAGENT.output_clamp)
        self.assertEqual(priced_for(PRIMARY, 1000), 1000 + PRIMARY.output_clamp)
        self.assertLess(priced_for(LONG, 0), EXCLUSIVE_AT)
        self.assertGreaterEqual(priced_for(LONG, LONG.max_input), EXCLUSIVE_AT)

    async def _peak_priced(self, priced):
        """Run one task per (lane, reservation) pair and report peak concurrency."""
        gate = self.gate()
        live = 0
        peak = 0
        release = asyncio.Event()

        async def one(lane, reservation):
            nonlocal live, peak
            async with gate.slot(lane, reservation):
                live += 1
                peak = max(peak, live)
                await release.wait()
                live -= 1

        tasks = [asyncio.create_task(one(lane, cost)) for lane, cost in priced]
        while gate.active == 0:
            await asyncio.sleep(0)
        await asyncio.sleep(0.01)
        release.set()
        await asyncio.gather(*tasks)
        return peak

    async def test_model_concurrency_caps_total_requests(self):
        self.assertEqual(
            await self._peak(["subagent"] * 4, limit=2, subagent_limit=4, budget=10**9),
            2,
        )

    async def test_a_finished_subagent_returns_its_reservation(self):
        gate = self.gate()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def primary():
            async with gate.slot("primary", PRIMARY_RESERVATION):
                entered.set()
                await release.wait()

        running = asyncio.create_task(primary())
        await entered.wait()
        # The resolved budget leaves room for one child beside the operator's own turn.
        await self._take_slot(gate, "subagent", SUBAGENT_RESERVATION)
        self.assertEqual((gate.active, gate.reserved), (1, PRIMARY_RESERVATION))
        release.set()
        await running
        self.assertEqual((gate.active, gate.reserved), (0, 0))

    async def _peak(self, lanes, **kwargs):
        reservations = {name: lane.reservation for name, lane in LANES.items()}
        gate = self.gate(**kwargs)
        live = 0
        peak = 0
        release = asyncio.Event()

        async def one(lane):
            nonlocal live, peak
            async with gate.slot(lane, reservations[lane]):
                live += 1
                peak = max(peak, live)
                await release.wait()
                live -= 1

        tasks = [asyncio.create_task(one(lane)) for lane in lanes]
        while gate.active == 0:
            await asyncio.sleep(0)
        await asyncio.sleep(0.01)
        release.set()
        await asyncio.gather(*tasks)
        return peak

    @staticmethod
    async def _take_slot(gate, lane, reservation):
        async with gate.slot(lane, reservation):
            return


class IngressTests(unittest.IsolatedAsyncioTestCase):
    async def test_ingress_rejects_beyond_active_and_queue_bound(self):
        ingress = PROXY.IngressGate(active=1, queued=1)
        release = asyncio.Event()

        async def occupy():
            async with ingress.slot():
                await release.wait()

        active = asyncio.create_task(occupy())
        while ingress.pending != 1:
            await asyncio.sleep(0)
        queued = asyncio.create_task(occupy())
        while ingress.pending != 2:
            await asyncio.sleep(0)
        with self.assertRaises(PROXY.web.HTTPServiceUnavailable):
            async with ingress.slot():
                pass
        release.set()
        await asyncio.gather(active, queued)

    def test_ingress_bounds_the_primary_plus_the_whole_swarm(self):
        # Kimi's own background-slot setting is what bounds this, so a request that is
        # still waiting for a fair-use permit holds an ingress place rather than a slot.
        self.assertEqual(
            PROXY.ingress.limit, 1 + FAN_OUT + PROXY.MAX_QUEUED
        )


class RateLedgerTests(unittest.TestCase):
    """A rolling window books the worst case up front and settles to what was measured."""

    def setUp(self):
        self.now = 1000.0
        self.ledger = PROXY.RateLedger(RATE_CAPACITY, RATE_UNIT, clock=lambda: self.now)

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def test_reservation_books_the_full_lane_allowance(self):
        booking = self.ledger.reserve(SUBAGENT.output_clamp)
        self.assertIsNotNone(booking)
        self.assertEqual(self.ledger.committed, SUBAGENT.output_clamp)
        self.assertEqual(self.ledger.available(), RATE_CAPACITY - SUBAGENT.output_clamp)

    def test_admission_stops_at_capacity(self):
        self.assertIsNotNone(self.ledger.reserve(120000))
        # A booking that would push the window past capacity is refused, but an
        # exact fill is allowed.
        self.assertIsNone(self.ledger.reserve(RATE_CAPACITY - 120000 + 1))
        self.assertIsNotNone(self.ledger.reserve(RATE_CAPACITY - 120000))
        self.assertEqual(self.ledger.committed, RATE_CAPACITY)
        self.assertIsNone(self.ledger.reserve(1))
        self.assertGreater(self.ledger.wait_seconds(), 0)

    def test_settling_to_measured_usage_reopens_capacity_immediately(self):
        booking = self.ledger.reserve(SUBAGENT.output_clamp)
        self.ledger.settle(booking, 1200)
        self.assertEqual(self.ledger.committed, 1200)

    def test_a_failed_attempt_gives_the_whole_booking_back(self):
        booking = self.ledger.reserve(SUBAGENT.output_clamp)
        self.ledger.settle(booking, 0)
        self.assertEqual(self.ledger.committed, 0)

    def test_unknown_usage_keeps_the_pessimistic_booking(self):
        booking = self.ledger.reserve(SUBAGENT.output_clamp)
        self.ledger.settle(booking, None)
        self.assertEqual(self.ledger.committed, SUBAGENT.output_clamp)

    def test_booking_is_settled_once(self):
        booking = self.ledger.reserve(SUBAGENT.output_clamp)
        self.ledger.settle(booking, 100)
        self.ledger.settle(booking, 99999)
        self.assertEqual(self.ledger.committed, 100)

    def test_settling_an_expired_booking_does_not_double_count(self):
        booking = self.ledger.reserve(SUBAGENT.output_clamp)
        self.advance(61)
        self.assertEqual(self.ledger.projected(), 0)
        self.ledger.settle(booking, 5000)
        self.assertEqual(self.ledger.projected(), 5000)

    def test_window_rolls_after_sixty_seconds(self):
        self.assertIsNotNone(self.ledger.reserve(RATE_CAPACITY))
        self.assertIsNone(self.ledger.reserve(1))
        self.advance(60.5)
        self.assertIsNotNone(self.ledger.reserve(RATE_CAPACITY))

    def test_gateway_remaining_quota_wins(self):
        self.ledger.note_server({"x-ratelimit-remaining": "2000", "x-ratelimit-reset": "12"})
        self.assertEqual(self.ledger.available(), 2000)
        self.assertIsNone(self.ledger.reserve(2001))
        self.assertIsNotNone(self.ledger.reserve(2000))

    def test_gateway_quota_is_forgotten_once_its_window_passes(self):
        self.ledger.note_server({"x-ratelimit-remaining": "10", "x-ratelimit-reset": "5"})
        self.advance(6)
        self.assertEqual(self.ledger.available(), RATE_CAPACITY)

    def test_unparsable_quota_headers_are_ignored(self):
        self.ledger.note_server({"x-ratelimit-remaining": "soon"})
        self.assertIsNone(self.ledger.server_remaining)
        self.assertEqual(self.ledger.available(), RATE_CAPACITY)

    def test_two_equal_bookings_are_independent(self):
        first = self.ledger.reserve(SUBAGENT.output_clamp)
        second = self.ledger.reserve(SUBAGENT.output_clamp)
        self.ledger.settle(first, 0)
        self.assertEqual(self.ledger.committed, SUBAGENT.output_clamp)
        self.ledger.settle(second, 0)
        self.assertEqual(self.ledger.committed, 0)

    def test_an_unknown_metered_unit_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "unknown rate unit"):
            PROXY.RateLedger(100, "characters")


class MeteredUnitTests(unittest.TestCase):
    """Any unit a provider might meter is charged from the same request."""

    def cost(self):
        return PROXY.Cost(input=1000, output=500)

    def test_each_unit_charges_what_the_name_says(self):
        cases = {
            "requests": 1,
            "input_tokens": 1000,
            "total_tokens": 1500,
            "output_tokens": 500,
        }
        for unit, amount in cases.items():
            with self.subTest(unit=unit):
                self.assertEqual(self.cost().charge(unit), amount)
                ledger = PROXY.RateLedger(10_000, unit)
                self.assertEqual(ledger.charge(self.cost()), amount)

    def test_a_request_ledger_counts_requests(self):
        ledger = PROXY.RateLedger(2, "requests")
        self.assertIsNotNone(ledger.reserve(ledger.charge(self.cost())))
        self.assertIsNotNone(ledger.reserve(ledger.charge(self.cost())))
        self.assertIsNone(ledger.reserve(ledger.charge(self.cost())))

    def test_credit_prefers_measured_usage(self):
        outcome = PROXY.Attempt(output_tokens=11, prompt_tokens=22)
        self.assertEqual(self.cost().credit("output_tokens", outcome), 11)
        self.assertEqual(self.cost().credit("input_tokens", outcome), 22)
        self.assertEqual(self.cost().credit("total_tokens", outcome), 33)
        self.assertEqual(self.cost().credit("requests", outcome), 1)

    def test_an_unmeasurable_unit_keeps_the_pessimistic_charge(self):
        outcome = PROXY.Attempt(output_tokens=None, prompt_tokens=None, estimated_output=None)
        for unit in ("output_tokens", "input_tokens", "total_tokens"):
            with self.subTest(unit=unit):
                self.assertIsNone(self.cost().credit(unit, outcome))

    def test_output_falls_back_to_the_character_estimate(self):
        outcome = PROXY.Attempt(output_tokens=None, estimated_output=4)
        self.assertEqual(self.cost().credit("output_tokens", outcome), 4)

    def test_a_gateway_header_only_moves_the_ledger_it_describes(self):
        headers = {
            "x-ratelimit-remaining": "5",
            "x-ratelimit-reset": "10",
            "x-ratelimit-requests-remaining": "7",
            "x-ratelimit-requests-reset": "10",
        }
        for unit, want in (("output_tokens", 5), ("requests", 7)):
            with self.subTest(unit=unit):
                ledger = PROXY.RateLedger(1000, unit)
                ledger.note_server(headers)
                self.assertEqual(ledger.server_remaining, want)
        for unit in ("input_tokens", "total_tokens"):
            with self.subTest(unit=unit):
                ledger = PROXY.RateLedger(1000, unit)
                ledger.note_server(headers)
                self.assertIsNone(ledger.server_remaining)


class EnforcementBookingTests(unittest.TestCase):
    """Every counter a lane is charged to is booked together, or not at all."""

    def lane(self, *counter_ids):
        import dataclasses

        return dataclasses.replace(SUBAGENT, counters=list(counter_ids))

    def test_one_request_books_once_per_ledger(self):
        enforcement = PROXY.Enforcement()
        enforcement.ledgers = {
            "a": PROXY.RateLedger(1000, "output_tokens"),
            "b": PROXY.RateLedger(10, "requests"),
        }
        lane = self.lane("a", "b")
        cost = PROXY.Cost(input=10, output=600)
        bookings = enforcement.book(lane, cost)
        self.assertEqual(sorted(bookings), ["a", "b"])
        self.assertEqual(enforcement.ledgers["a"].committed, 600)
        self.assertEqual(enforcement.ledgers["b"].committed, 1)

    def test_a_lane_that_cannot_fill_both_counters_fills_neither(self):
        enforcement = PROXY.Enforcement()
        enforcement.ledgers = {
            "a": PROXY.RateLedger(1000, "output_tokens"),
            "b": PROXY.RateLedger(1, "requests"),
        }
        lane = self.lane("a", "b")
        cost = PROXY.Cost(input=10, output=600)
        self.assertIsNotNone(enforcement.book(lane, cost))
        self.assertIsNone(enforcement.book(lane, cost))
        # The refused attempt left no trace on the ledger it did reach first.
        self.assertEqual(enforcement.ledgers["a"].committed, 600)

    def test_settling_refunds_every_ledger_when_nothing_reached_the_client(self):
        enforcement = PROXY.Enforcement()
        enforcement.ledgers = {"a": PROXY.RateLedger(1000, "output_tokens")}
        lane = self.lane("a")
        cost = PROXY.Cost(input=10, output=600)
        bookings = enforcement.book(lane, cost)
        enforcement.settle(lane, bookings, cost, None)
        self.assertEqual(enforcement.ledgers["a"].committed, 0)


class PolicyReloadTests(unittest.TestCase):
    """Drift in either mounted file stops traffic instead of being ignored."""

    def setUp(self):
        reset_policy_state()
        self.plan_path = write_plan(mutated())
        self.config_path = render_config(mutated())
        patcher = patch.multiple(
            PROXY, POLICY_PATH=self.plan_path, KIMI_CONFIG_PATH=self.config_path
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(reset_policy_state)

    def touch(self, path: str, text: str) -> None:
        target = Path(path)
        target.write_text(text, encoding="utf-8")
        # Guarantee a different mtime+size stamp so the cache cannot return stale data.
        future = int(target.stat().st_mtime_ns) + 1_000_000_000
        os.utime(target, ns=(future, future))

    def test_valid_policy_is_served_and_cached(self):
        first = PROXY.current_policy()
        self.assertIs(PROXY.current_policy(), first)

    def test_becoming_invalid_fails_closed_then_recovers(self):
        self.assertEqual(PROXY.current_policy().lanes["subagent"].alias, SUBAGENT.alias)

        def break_it(document):
            document["secondary_model"]["force"] = True
            return document

        self.touch(self.config_path, CONFIG_MERGE.emit(break_it(tomllib.loads(
            Path(self.config_path).read_text()
        ))))
        with self.assertRaises(PROXY.PolicyDrift):
            PROXY.current_policy()

        def fix_it(document):
            document["secondary_model"].pop("force", None)
            return document

        self.touch(self.config_path, CONFIG_MERGE.emit(fix_it(tomllib.loads(
            Path(self.config_path).read_text()
        ))))
        self.assertEqual(PROXY.current_policy().lanes["subagent"].alias, SUBAGENT.alias)

    def test_reservations_follow_the_live_plan(self):
        plan = mutated()
        plan["lanes"]["subagent"]["input_tokens"] -= 1000
        self.touch(self.plan_path, json.dumps(plan))
        self.touch(self.config_path, Path(render_config(plan)).read_text())
        policy = PROXY.current_policy()
        self.assertEqual(policy.lanes["subagent"].reservation, SUBAGENT.reservation - 1000)

    def test_a_missing_input_file_fails_closed(self):
        PROXY.current_policy()
        os.unlink(self.plan_path)
        with self.assertRaisesRegex(PROXY.PolicyDrift, "unreadable"):
            PROXY.current_policy()


class ChatRouteTests(unittest.IsolatedAsyncioTestCase):
    """The whole chat handler, so status constructions are exercised for real."""

    def setUp(self):
        reset_policy_state()
        clean_counters()
        self.addCleanup(clean_counters)
        self.sent = []

        async def capture(_request, lane, body, _started, _inbound, _cost, _reservation, _prompt):
            self.sent.append((lane, json.loads(body)))
            return PROXY.web.Response(text="ok")

        patcher = patch.object(PROXY, "forward_chat", capture)
        patcher.start()
        self.addCleanup(patcher.stop)

    def mount(self, plan=None, mutate_config=None):
        context = live(plan or mutated(), mutate_config)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        reset_policy_state()

    def request(self, body: bytes, lane="subagent", headers=None):
        merged = {"Authorization": f"Bearer {INTERNAL_TOKEN}"}
        merged.update(headers or {})
        return SimpleNamespace(
            method="POST",
            content_type="application/json",
            headers=merged,
            match_info={"lane": lane},
            query_string="",
            rel_url=f"/{lane}/v1/chat/completions",
            transport=SimpleNamespace(is_closing=lambda: False),
            app={},
            read=lambda: asyncio.sleep(0, result=body),
        )

    async def test_legal_request_is_forwarded_with_the_lane_model(self):
        self.mount()
        body = json.dumps({"model": "anything", "messages": [{"content": "hi"}]}).encode()
        response = await PROXY.chat(self.request(body))
        self.assertEqual(response.status, 200)
        lane, sent = self.sent[0]
        self.assertEqual(lane.name, "subagent")
        self.assertEqual(sent["model"], lane.model)
        self.assertEqual(sent["max_completion_tokens"], lane.output_clamp)

    async def test_gross_oversize_input_is_rejected_before_the_upstream(self):
        self.mount()
        lane = PROXY.BASELINE_POLICY.lanes["subagent"]
        guard = lane.max_input * PROXY.INPUT_GUARD_PERCENT // 100
        body = json.dumps({"messages": [{"content": "x" * (guard * 8)}]}).encode()
        with self.assertRaises(PROXY.web.HTTPRequestEntityTooLarge):
            await PROXY.chat(self.request(body))
        self.assertEqual(self.sent, [])

    async def test_unverifiable_policy_stops_traffic(self):
        def break_it(document):
            document["secondary_model"]["default_model"] = PRIMARY.alias

        self.mount(mutate_config=break_it)
        body = json.dumps({"messages": [{"content": "hi"}]}).encode()
        with self.assertRaises(PROXY.web.HTTPServiceUnavailable) as refused:
            await PROXY.chat(self.request(body))
        self.assertEqual(refused.exception.headers.get("Retry-After"), "5")
        self.assertEqual(self.sent, [])

    async def test_unauthenticated_and_compressed_requests_are_refused(self):
        self.mount()
        body = json.dumps({"messages": []}).encode()
        without_token = self.request(body, headers={"Authorization": "Bearer nope"})
        with self.assertRaises(PROXY.web.HTTPUnauthorized):
            await PROXY.chat(without_token)
        compressed = self.request(body, headers={"Content-Encoding": "gzip"})
        with self.assertRaises(PROXY.web.HTTPUnsupportedMediaType):
            await PROXY.chat(compressed)
        query = self.request(body)
        query.query_string = "user=someone-else"
        with self.assertRaises(PROXY.web.HTTPBadRequest):
            await PROXY.chat(query)
        self.assertEqual(self.sent, [])

    async def test_a_model_only_lane_cannot_be_reached_on_another_lane(self):
        # Routing is the only authority over which model a request reaches; the body's
        # alias is discarded, so a subagent cannot borrow the long lane's window.
        self.mount()
        body = json.dumps({"model": LONG.alias, "messages": []}).encode()
        await PROXY.chat(self.request(body, lane="subagent"))
        _lane, sent = self.sent[0]
        self.assertEqual(sent["model"], SUBAGENT.model)


class ForwardChatTests(unittest.IsolatedAsyncioTestCase):
    """Backoff must never occupy a fair-use permit or a rate booking."""

    def setUp(self):
        reset_policy_state()
        clean_counters()
        self.addCleanup(clean_counters)
        self.policy = PROXY.current_policy()
        self.lane = self.policy.lanes["subagent"]
        self.gate = PROXY.enforcement.gates[CONTEXT_ID]
        self.ledger = PROXY.enforcement.ledgers[RATE_ID]
        patcher = patch.object(PROXY, "USAGE_SUPPORTED", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def request(self, closing=False):
        transport = SimpleNamespace(is_closing=lambda: closing)
        return SimpleNamespace(
            method="POST",
            content_type="application/json",
            transport=transport,
            app={PROXY.CLIENT: SimpleNamespace()},
            headers={},
        )

    def cost(self):
        return PROXY.Cost(input=100, output=self.lane.output_clamp)

    async def test_retry_sleeps_with_no_permit_and_no_booking(self):
        observations = []
        calls = {"count": 0}
        first_response = SimpleNamespace()

        async def fake_attempt(_request, _session, lane, _body, _attempt, reservation):
            async with PROXY.admission(lane, PROXY.enforcement, reservation):
                calls["count"] += 1
                observations.append(("attempt", self.gate.active, self.ledger.committed))
                if calls["count"] >= 2:
                    return PROXY.Attempt(
                        response=first_response, output_tokens=7, prompt_tokens=11
                    )
                return PROXY.Attempt(retry_after=0.0)

        real_sleep = asyncio.sleep

        async def watchful_sleep(delay, *_args, **_kwargs):
            if delay != 0.1:  # The disconnect watcher also sleeps while a request is active.
                observations.append(("sleep", self.gate.active, self.ledger.committed))
            return await real_sleep(0)

        with (
            patch.object(PROXY, "stream_attempt", fake_attempt),
            patch.object(PROXY.asyncio, "sleep", watchful_sleep),
        ):
            result = await PROXY.forward_chat(
                self.request(),
                self.lane,
                b"{}",
                time.monotonic(),
                b"{}",
                self.cost(),
            )

        self.assertIs(result, first_response)
        attempts = [item for item in observations if item[0] == "attempt"]
        waits = [item for item in observations if item[0] == "sleep"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(len(waits), 1)

        # Each attempt ran while holding exactly one permit and one full booking.
        for _tag, active, committed in attempts:
            self.assertEqual(active, 1)
            self.assertEqual(committed, self.lane.output_clamp)

        # The backoff sleep itself held neither.
        for _tag, active, committed in waits:
            self.assertEqual(active, 0)
            self.assertEqual(committed, 0)

        self.assertEqual(self.ledger.committed, 7)

    async def test_request_deadline_stops_retrying(self):
        async def never_finish(*_args, **_kwargs):
            return PROXY.Attempt(retry_after=1.0)

        before = PROXY.stats.deadline_stops
        with (
            patch.object(PROXY, "MAX_REQUEST_SECONDS", 60.0),
            patch.object(PROXY, "stream_attempt", never_finish),
        ):
            started = time.monotonic() - 61
            with self.assertRaises(PROXY.web.HTTPBadGateway):
                await PROXY.forward_chat(
                    self.request(), self.lane, b"{}", started, b"{}", self.cost()
                )
        self.assertEqual(self.ledger.committed, 0)
        self.assertEqual(PROXY.stats.deadline_stops, before + 1)

    async def test_the_default_request_limit_is_unlimited(self):
        """The wall clock is off: only a stall timeout or a gone client ends a request.

        NRP's own advice is to retry indefinitely with an increasing interval, so the proxy
        must not preempt a patient client. Cancelling in the UI is the user's prerogative and
        arrives here as a closing transport.
        """
        self.assertEqual(PROXY.MAX_REQUEST_SECONDS, 0.0)

        attempts = {"count": 0}
        request = self.request()

        async def keep_retrying(*_args, **_kwargs):
            attempts["count"] += 1
            if attempts["count"] >= 4:
                request.transport.is_closing = lambda: True
            return PROXY.Attempt(retry_after=0.0)

        before = PROXY.stats.deadline_stops
        with (
            patch.object(PROXY, "stream_attempt", keep_retrying),
            patch.object(PROXY.recovery, "admit", AsyncMock()),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await PROXY.forward_chat(
                    request, self.lane, b"{}", time.monotonic(), b"{}", self.cost()
                )

        self.assertGreaterEqual(attempts["count"], 4)
        self.assertEqual(PROXY.stats.deadline_stops, before)
        self.assertEqual((self.gate.active, self.ledger.committed), (0, 0))

    async def test_a_gone_client_stops_without_an_attempt(self):
        async def never_called(*_args, **_kwargs):  # pragma: no cover - must not run
            raise AssertionError("a disconnected client must not reach the provider")

        with patch.object(PROXY, "stream_attempt", never_called):
            with self.assertRaises(asyncio.CancelledError):
                await PROXY.forward_chat(
                    self.request(closing=True),
                    self.lane,
                    b"{}",
                    time.monotonic(),
                    b"{}",
                    self.cost(),
                )
        self.assertEqual((self.gate.active, self.ledger.committed), (0, 0))

    async def test_measured_output_settles_the_booking(self):
        response = SimpleNamespace()

        async def completed(*_args, **_kwargs):
            return PROXY.Attempt(response=response, output_tokens=1500, prompt_tokens=9000)

        with patch.object(PROXY, "stream_attempt", completed):
            result = await PROXY.forward_chat(
                self.request(),
                self.lane,
                b"{}",
                time.monotonic(),
                b"{}",
                self.cost(),
            )
        self.assertIs(result, response)
        self.assertEqual(self.ledger.committed, 1500)
        self.assertEqual(self.gate.active, 0)

    async def test_unmeasurable_usage_keeps_the_pessimistic_booking(self):
        response = SimpleNamespace()
        before = PROXY.stats.usage_unknown

        async def unreported(*_args, **_kwargs):
            return PROXY.Attempt(response=response)

        with patch.object(PROXY, "stream_attempt", unreported):
            await PROXY.forward_chat(
                self.request(),
                self.lane,
                b"{}",
                time.monotonic(),
                b"{}",
                self.cost(),
            )
        self.assertEqual(self.ledger.committed, self.lane.output_clamp)
        self.assertEqual(PROXY.stats.usage_unknown, before + 1)

    async def test_gateway_rejection_of_usage_is_retried_without_injection(self):
        calls = []

        async def reject_then_succeed(_request, _session, lane, body, attempt, _reservation):
            calls.append(body)
            if len(calls) == 1:
                return PROXY.Attempt(retry_after=0.0, rejected_usage=True)
            return PROXY.Attempt(response=SimpleNamespace(), output_tokens=10, prompt_tokens=20)

        inbound = b'{"messages":[],"stream":true}'
        with (
            patch.object(PROXY, "REQUEST_USAGE", True),
            patch.object(PROXY, "stream_attempt", reject_then_succeed),
        ):
            result = await PROXY.forward_chat(
                self.request(),
                self.lane,
                PROXY.rewrite_model(inbound, Request(), self.lane),
                time.monotonic(),
                inbound,
                self.cost(),
            )
            # The self-heal has to persist for the life of the process, not just
            # this request; the patch restores the original value on exit.
            self.assertFalse(PROXY.USAGE_SUPPORTED)

        self.assertIsNotNone(result)
        self.assertEqual(len(calls), 2)
        self.assertIn("stream_options", json.loads(calls[0]))
        self.assertNotIn("stream_options", json.loads(calls[1]))


class InputGuardTests(unittest.TestCase):
    def test_base64_media_is_charged_as_media_not_as_text(self):
        payload = {"messages": [{"content": "data:image/png;base64," + "A" * 4_000_000}]}
        estimate, media = PROXY.estimate_input_tokens(json.dumps(payload).encode())
        self.assertEqual(media, 1)
        self.assertLess(estimate, 10000)

    def test_guard_rejects_only_gross_oversize_requests(self):
        guard = SUBAGENT.max_input * PROXY.INPUT_GUARD_PERCENT // 100
        oversized = json.dumps({"messages": [{"content": "x" * (guard * 4 + 4000)}]}).encode()
        estimate, _ = PROXY.estimate_input_tokens(oversized)
        self.assertGreater(estimate, guard)

    def test_a_full_but_legal_subagent_request_passes(self):
        guard = SUBAGENT.max_input * PROXY.INPUT_GUARD_PERCENT // 100
        legal = json.dumps({"messages": [{"content": "x" * (SUBAGENT.max_input * 4)}]}).encode()
        estimate, _ = PROXY.estimate_input_tokens(legal)
        self.assertLessEqual(estimate, guard)


class StreamOptionTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(PROXY, "USAGE_SUPPORTED", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def rewrite(self, payload: dict, lane=SUBAGENT):
        return json.loads(PROXY.rewrite_model(json.dumps(payload).encode(), Request(), lane))

    def test_usage_is_requested_only_for_streams(self):
        self.assertEqual(
            self.rewrite({"messages": [], "stream": True})["stream_options"],
            {"include_usage": True},
        )
        self.assertNotIn("stream_options", self.rewrite({"messages": []}))
        self.assertNotIn("stream_options", self.rewrite({"messages": [], "stream": False}))

    def test_client_stream_options_are_not_overwritten(self):
        body = self.rewrite(
            {"messages": [], "stream": True, "stream_options": {"include_usage": False}}
        )
        self.assertEqual(body["stream_options"], {"include_usage": False})

    def test_injection_stops_after_the_gateway_rejects_it(self):
        with patch.object(PROXY, "USAGE_SUPPORTED", False):
            self.assertNotIn("stream_options", self.rewrite({"messages": [], "stream": True}))

    def test_injection_stops_when_the_operator_turns_it_off(self):
        with patch.object(PROXY, "REQUEST_USAGE", False):
            self.assertNotIn("stream_options", self.rewrite({"messages": [], "stream": True}))

    def test_only_a_bad_request_can_disable_usage(self):
        self.assertTrue(
            PROXY.body_rejects_stream_usage(400, b'{"error":"Unsupported stream_options"}')
        )
        self.assertFalse(PROXY.body_rejects_stream_usage(429, b"Unsupported stream_options"))
        self.assertFalse(PROXY.body_rejects_stream_usage(400, b'{"error":"bad model"}'))


class UsageScannerTests(unittest.TestCase):
    @staticmethod
    def chunk(text: str) -> bytes:
        return text.encode()

    def test_usage_survives_a_split_mid_event(self):
        scanner = PROXY.UsageScanner()
        payload = (
            'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":" world"}}],'
            '"usage":{"prompt_tokens":1234,"completion_tokens":57}}\n\n'
            "data: [DONE]\n\n"
        )
        blob = self.chunk(payload)
        for index in range(0, len(blob), 7):
            scanner.feed(blob[index : index + 7])
        scanner.finish()
        self.assertEqual(scanner.completion_tokens, 57)
        self.assertEqual(scanner.prompt_tokens, 1234)
        self.assertEqual(scanner.text_chars, len("hello world"))
        self.assertIsNone(scanner.estimated_output())

    def test_reasoning_only_stream_is_still_measured(self):
        scanner = PROXY.UsageScanner()
        scanner.feed(
            self.chunk(
                'data: {"choices":[{"delta":{"reasoning_content":"thinking hard"}}]}\n\n'
            )
        )
        scanner.finish()
        self.assertEqual(scanner.estimated_output(), 4)  # 13 characters, no usage reported

    def test_events_without_usage_are_not_parsed_as_json(self):
        scanner = PROXY.UsageScanner()
        scanner.feed(self.chunk("data: not-json-at-all\n\n"))
        scanner.finish()
        self.assertIsNone(scanner.completion_tokens)

    def test_buffer_cap_degrades_instead_of_growing(self):
        scanner = PROXY.UsageScanner(cap=64)
        scanner.feed(self.chunk("x" * 5000))
        self.assertTrue(scanner.overflowed)
        scanner.feed(self.chunk('data: {"usage":{"completion_tokens":9}}\n\n'))
        self.assertIsNone(scanner.completion_tokens)
        self.assertIsNone(scanner.estimated_output())

    def test_json_completion_response_is_scanned(self):
        scanner = PROXY.UsageScanner()
        scanner.feed(
            self.chunk('data: {"choices":[{"message":{"content":"answer"}}],'
                       '"usage":{"completion_tokens":2}}\n\n')
        )
        scanner.finish()
        self.assertEqual(scanner.completion_tokens, 2)


class HealthTests(unittest.IsolatedAsyncioTestCase):
    """What the operator sees is the plan the proxy is actually enforcing."""

    def setUp(self):
        reset_policy_state()
        clean_counters()
        self.addCleanup(clean_counters)

    async def report(self, plan=None, mutate_config=None):
        with live(plan or mutated(), mutate_config):
            reset_policy_state()
            response = await PROXY.health(None)
        return response.status, json.loads(response.body)

    async def test_health_describes_the_resolved_envelope(self):
        status, body = await self.report()
        self.assertEqual(status, 200)
        self.assertTrue(body["policy_enforced"])
        # The shipped plan's designation: the wide queued lane is the launch default.
        self.assertEqual(body["agent_lane"], "long")
        self.assertEqual(body["credentials"], SECRET_NAMES)
        self.assertEqual(body["subagent_limit"], FAN_OUT)
        self.assertEqual(sorted(body["lanes"]), sorted(LANES))
        self.assertEqual(
            body["providers"], sorted({item["provider_name"] for item in PLAN["lanes"].values()})
        )
        self.assertEqual(body["counters"][CONTEXT_ID]["context_budget"], BUDGET)
        self.assertEqual(body["counters"][CONTEXT_ID]["exclusive_at"], EXCLUSIVE_AT)
        self.assertEqual(body["rates"][RATE_ID]["capacity"], RATE_CAPACITY)
        self.assertEqual(body["rates"][RATE_ID]["unit"], RATE_UNIT)
        self.assertFalse(body["lanes"]["primary"]["exclusive"])
        self.assertTrue(body["lanes"]["long"]["exclusive"])
        self.assertFalse(body["lanes"]["subagent"]["exclusive"])

    async def test_health_names_the_lane_the_main_agent_opened_on(self):
        # An operator who chose the concurrent window needs one place to confirm the session
        # really is on it. This is that place, and it is the same designation the drift check
        # compares Kimi's default model against.
        plan = mutated()
        plan["agent_lane"] = "primary"
        status, body = await self.report(plan)
        self.assertEqual(status, 200)
        self.assertEqual(body["agent_lane"], "primary")
        self.assertEqual(body["lanes"]["primary"]["alias"], PRIMARY.alias)

    async def test_health_reports_no_credential_value(self):
        # The operator sees where each lane is served from, which is the plan's own
        # endpoint, and never the provider key that the proxy holds on the agent's behalf.
        _status, body = await self.report()
        for name, lane in body["lanes"].items():
            provider = PLAN["providers"][PLAN["lanes"][name]["provider"]]
            self.assertEqual(lane["endpoint"], provider["base_url"])
        self.assertNotIn(PROVIDER_KEY, json.dumps(body))

    async def test_drift_is_reported_as_an_error(self):
        def break_it(document):
            del document["secondary_model"]

        status, body = await self.report(mutate_config=break_it)
        self.assertEqual(status, 503)
        self.assertEqual(body["status"], "policy-drift")
        self.assertIn(SUBAGENT.alias, body["policy_error"])

    async def test_models_endpoint_lists_only_the_lane_model(self):
        with live(mutated()):
            reset_policy_state()
            request = Request(headers={"Authorization": f"Bearer {INTERNAL_TOKEN}"})
            request.match_info = {"lane": "subagent"}
            response = await PROXY.models(request)
        self.assertEqual(
            json.loads(response.body)["data"], [{"id": SUBAGENT.model, "object": "model"}]
        )


class PlanIsTheSourceOfTruthTests(unittest.TestCase):
    """The proxy holds no model facts of its own, so the definitions decide everything."""

    def test_every_advertised_number_comes_from_the_plan(self):
        with live(mutated()):
            policy = PROXY.load_runtime_policy()
        for name, lane in policy.lanes.items():
            entry = PLAN["lanes"][name]
            with self.subTest(lane=name):
                self.assertEqual(lane.alias, entry["alias"])
                self.assertEqual(lane.model, entry["model"])
                self.assertEqual(lane.context, entry["context_tokens"])
                self.assertEqual(lane.max_input, entry["input_tokens"])
                self.assertEqual(lane.output_clamp, entry["output_clamp_tokens"])
                self.assertEqual(lane.reservation, entry["reservation"])

    def test_a_renamed_model_moves_the_envelope_without_touching_the_proxy(self):
        plan = mutated()
        for entry in plan["lanes"].values():
            entry["model"] = "Some Other Model"
            entry["alias"] = f"{entry['alias']}-x"
        plan["counters"][CONTEXT_ID]["subject"] = "Some Other Model"
        policy = loaded_policy(plan)
        self.assertEqual({lane.model for lane in policy.lanes.values()}, {"Some Other Model"})
        self.assertEqual(policy.lanes["subagent"].alias, f"{SUBAGENT.alias}-x")

    def test_a_provider_that_publishes_no_rate_rule_produces_no_ledger(self):
        plan = mutated()
        del plan["counters"][RATE_ID]
        for entry in plan["lanes"].values():
            entry["counters"] = [CONTEXT_ID]
        policy = loaded_policy(plan)
        enforcement = PROXY.Enforcement()
        enforcement.sync(policy)
        self.assertEqual(sorted(enforcement.ledgers), [])
        self.assertEqual(sorted(enforcement.gates), [CONTEXT_ID])

    def test_a_provider_that_publishes_only_a_concurrency_limit_becomes_a_gate(self):
        plan = mutated()
        count_id = "count:nrp/model"
        plan["counters"] = {
            count_id: {
                "id": count_id,
                "family": "count",
                "scope": "model",
                "subject": "fixture",
                "provider": "nrp",
                "lanes": sorted(LANES),
                "max": 3,
            }
        }
        for entry in plan["lanes"].values():
            entry["counters"] = [count_id]
        policy = loaded_policy(plan)
        enforcement = PROXY.Enforcement()
        enforcement.sync(policy)
        gate = enforcement.gates[count_id]
        self.assertEqual(gate.limit, 3)
        self.assertIsNone(gate.budget)
        self.assertIsNone(gate.exclusive_at)
        self.assertFalse(gate.is_exclusive(10**9))
        PROXY.validate_policy(policy)

    def test_a_different_fan_out_produces_a_different_swarm(self):
        # The gate has no idea what a subagent is worth; it only enforces the numbers the
        # plan carries, so a provider that allows a bigger swarm gets a bigger swarm here.
        plan = mutated()
        bigger = FAN_OUT + 3
        plan["counters"][CONTEXT_ID]["budget"] = bigger * SUBAGENT_RESERVATION
        plan["counters"][CONTEXT_ID]["ceiling"] = bigger * SUBAGENT_RESERVATION
        plan["limits"]["subagent_concurrency"] = bigger
        policy = loaded_policy(plan)
        PROXY.validate_policy(policy)

        enforcement = PROXY.Enforcement()
        enforcement.sync(policy)
        self.assertEqual(enforcement.gates[CONTEXT_ID].subagent_limit, bigger)
        self.assertGreater(bigger, FAN_OUT)


class PromptArchiveTests(unittest.IsolatedAsyncioTestCase):
    """One file and one stdout line per new user prompt, through the real chat handler."""

    HOST_DIR = "/host/prompt-log"

    def setUp(self):
        reset_policy_state()
        clean_counters()
        self.addCleanup(clean_counters)

        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.directory = Path(storage.name) / "prompt-log"

        for name, value in (
            ("PROMPT_LOG_DIR", self.directory),
            ("PROMPT_LOG_HOST_DIR", Path(self.HOST_DIR)),
        ):
            patcher = patch.object(PROXY, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        # The archive remembers what it has already written, and that memory is the
        # module's, not the test's.
        PROXY._archived.clear()
        self.addCleanup(PROXY._archived.clear)

        self.captured = io.StringIO()
        patcher = patch.object(sys, "stdout", self.captured)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.passed = []

        async def deliver(_request, _lane, _body, _started, _inbound, _cost, _reservation, prompt):
            self.passed.append(prompt)
            return PROXY.web.Response(text="ok")

        patcher = patch.object(PROXY, "forward_chat", deliver)
        patcher.start()
        self.addCleanup(patcher.stop)

    def request(self, messages) -> SimpleNamespace:
        body = json.dumps({"model": "anything", "messages": messages}).encode()
        return SimpleNamespace(
            method="POST",
            content_type="application/json",
            headers={"Authorization": f"Bearer {INTERNAL_TOKEN}"},
            match_info={"lane": "subagent"},
            query_string="",
            rel_url="/subagent/v1/chat/completions",
            transport=SimpleNamespace(is_closing=lambda: False),
            app={},
            read=lambda: asyncio.sleep(0, result=body),
        )

    async def send(self, messages) -> list[Path]:
        """Serve one chat request and report what the archive holds afterwards."""
        await PROXY.chat(self.request(messages))
        return sorted(self.directory.iterdir()) if self.directory.exists() else []

    @property
    def output(self) -> str:
        return self.captured.getvalue()

    async def test_a_new_user_prompt_becomes_one_file_and_one_line(self):
        prompt = "Add a caching layer to the session lookup"
        files = await self.send(
            [
                {"role": "system", "content": "You are an agent."},
                {"role": "user", "content": prompt},
            ]
        )

        self.assertEqual(len(files), 1)
        dump = files[0].read_text()
        self.assertTrue(dump.startswith("POST "))
        self.assertIn("/v1/chat/completions", dump)
        self.assertIn(prompt, dump)
        self.assertIn('\n  "messages": [', dump, "the body is pretty-printed, not compact")

        line = self.output.strip()
        self.assertIn("prompt_log lane=subagent", line)
        self.assertRegex(line, r"time=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
        self.assertIn(f"file={self.HOST_DIR}/{files[0].name}", line, "the host path is printed")
        self.assertIn(prompt, line)

    async def test_every_request_of_a_turn_gets_the_same_label(self):
        """The board groups a turn's requests by this label, so it must outlive the archive.

        Only the first request of a turn writes a file, because the rest re-send a prompt the
        archive already holds. A label returned only on the way to writing would therefore group
        one request out of every turn -- exactly the opposite of what a grouping key is for.
        """
        turn = [
            {"role": "system", "content": "You are an agent."},
            {"role": "user", "content": "Explain the retry loop"},
        ]
        await self.send(turn)
        files = sorted(self.directory.iterdir())

        await self.send(turn + [{"role": "assistant", "content": "It re-attempts unpermitted."}])
        self.assertEqual(
            sorted(self.directory.iterdir()), files, "the rest of a turn files nothing"
        )

        first, follow_on = self.passed
        self.assertIsNotNone(first)
        self.assertEqual(first, follow_on, "one turn is one group")

        next_turn = turn + [
            {"role": "assistant", "content": "It re-attempts unpermitted."},
            {"role": "user", "content": "Now the eviction rule"},
        ]
        await self.send(next_turn)
        self.assertEqual(len(self.passed), 3)
        self.assertNotEqual(self.passed[2], first, "a new prompt is a new group")
        self.assertEqual(self.passed[2][1], first[1] + 2, "and it sits deeper in the history")

    async def test_a_prompt_that_is_not_archived_still_arrives_labelled(self):
        """A reminder-only request has no group to join, and says so by being absent."""
        await self.send(
            [{"role": "user", "content": f"{PROXY.REMINDER_TAG} nothing new here"}]
        )
        self.assertEqual(self.passed, [None])

    async def test_the_stdout_summary_is_truncated_and_stays_on_one_line(self):
        prompt = "the first line\n" + "x" * 200
        await self.send([{"role": "user", "content": prompt}])

        summary = self.output.strip().split("prompt='", 1)[1].removesuffix("'")
        self.assertEqual(
            len(summary),
            PROXY.PROMPT_SUMMARY_CHARS + 1,
            "65 characters of prompt, then an ellipsis",
        )
        self.assertTrue(summary.endswith("…"))
        self.assertNotIn("\n", summary, "a prompt with newlines cannot break the line")

    async def test_a_harness_reminder_is_not_a_prompt(self):
        files = await self.send(
            [
                {"role": "user", "content": "Fix the flaky test"},
                {"role": "assistant", "content": "Reading the failure now."},
                {
                    "role": "user",
                    "content": "<system-reminder>Today's date is 2026-09-21.</system-reminder>",
                },
            ]
        )

        self.assertEqual(files, [])
        # `request_received` is on the live list now, so stdout is not silent for any request.
        # What must stay absent is the prompt announcement: a harness injection is not a new
        # prompt, and the arrival record is there precisely so the two can be told apart.
        self.assertNotIn("prompt=", self.output)
        self.assertIn("request_received", self.output)

    async def test_the_rest_of_a_turn_adds_nothing_and_the_next_prompt_does(self):
        prompt = "Refactor the auth module"
        opening = [{"role": "user", "content": prompt}]
        self.assertEqual(len(await self.send(opening)), 1)

        # Later steps of the same turn re-send the whole conversation, tool traffic included.
        grown = opening + [
            {"role": "assistant", "content": "Reading."},
            {"role": "tool", "tool_call_id": "1", "content": "the file's contents"},
        ]
        self.assertEqual(len(await self.send(grown)), 1, "a step is not a new prompt")

        next_prompt = grown + [{"role": "user", "content": "Now add tests"}]
        self.assertEqual(len(await self.send(next_prompt)), 2)

    async def test_a_content_parts_prompt_is_archived_by_its_text(self):
        files = await self.send(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                        {"type": "text", "text": "What is in this screenshot?"},
                    ],
                }
            ]
        )

        self.assertEqual(len(files), 1)
        self.assertIn("What is in this screenshot?", self.output)
        self.assertIn("data:image/png;base64,AAAA", files[0].read_text(), "the file holds the body")

    async def test_the_archive_holds_neither_credential_nor_cache_salt(self):
        files = await self.send([{"role": "user", "content": "Any prompt at all"}])

        dump = files[0].read_text()
        self.assertNotIn(CACHE_SALT, dump)
        self.assertNotIn(INTERNAL_TOKEN, dump)
        self.assertNotIn(PROVIDER_KEY, dump)
        self.assertIn("Authorization: <REDACTED>", dump)
        self.assertIn('"cache_salt": "<REDACTED>"', dump)

    async def test_the_archive_is_empty_at_both_ends_of_a_run(self):
        await self.send([{"role": "user", "content": "First prompt"}])
        self.assertEqual(len(list(self.directory.iterdir())), 1)

        await PROXY.close_prompt_archive(None)
        self.assertTrue(self.directory.is_dir(), "the mount point outlives its contents")
        self.assertEqual(list(self.directory.iterdir()), [])

        # A container that was killed never got to purge, so the next one does.
        (self.directory / "prompt-stale.txt").write_text("stale")
        await PROXY.open_prompt_archive(None)
        self.assertEqual(list(self.directory.iterdir()), [])

    async def test_a_failing_archive_still_serves_the_request(self):
        obstruction = self.directory.parent / "not-a-directory"
        obstruction.write_text("a file where a parent directory should be")

        with patch.object(PROXY, "PROMPT_LOG_DIR", obstruction / "prompt-log"):
            response = await PROXY.chat(self.request([{"role": "user", "content": "Serve me"}]))

        self.assertEqual(response.status, 200)
        self.assertIn("prompt_log lane=subagent error=", self.output)


class ImageEvictionDefaultTests(unittest.TestCase):
    """The shipped default must be the untouched path, whatever a test turned on earlier."""

    def test_eviction_is_off_until_the_operator_opts_in(self):
        self.assertFalse(PROXY.IMAGE_EVICTION_ENABLED, "defaults to No, like the launch question")

class ProxyLogTests(unittest.IsolatedAsyncioTestCase):
    """The file is the whole record; the terminal keeps exactly the lines it always had."""

    def setUp(self):
        disabled = logging.root.manager.disable
        logging.disable(logging.NOTSET)
        self.addCleanup(logging.disable, disabled)
        reset_policy_state()
        clean_counters()
        self.addCleanup(clean_counters)
        self.policy = PROXY.current_policy()
        self.lane = self.policy.lanes["subagent"]
        admission = patch.object(PROXY.recovery, "admit", AsyncMock())
        admission.start()
        self.addCleanup(admission.stop)

        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.directory = Path(storage.name) / "proxy-log"

        for name, value in (
            ("LOG_DIR", self.directory),
            ("LOG_HOST_DIR", str(self.directory)),
            ("LOG_UNAVAILABLE", None),
            # The lifecycle hooks clear the prompt archive too, and that must not reach a real
            # directory or this class would race the archive tests for it.
            ("PROMPT_LOG_DIR", Path(storage.name) / "prompt-log-absent"),
        ):
            patcher = patch.object(PROXY, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        # The handler is module state, and a test that left one attached would keep appending
        # to a directory its successor has already deleted.
        self.addCleanup(self.detach)
        self.detach()

        self.captured = io.StringIO()
        patcher = patch.object(sys, "stdout", self.captured)
        patcher.start()
        self.addCleanup(patcher.stop)

        # Events stamp the ambient request id onto the file, and the async test runner reuses
        # tasks, so an id left by one case would otherwise appear inside the next.
        self.addCleanup(PROXY.REQUEST_ID.set, "")
        PROXY.REQUEST_ID.set("")

    @staticmethod
    def detach() -> None:
        for handler in list(PROXY._LOG.handlers):
            PROXY._LOG.removeHandler(handler)
            handler.close()

    @property
    def logged(self) -> str:
        path = self.directory / PROXY.LOG_FILE_NAME
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def open(self) -> None:
        self.assertIsNone(PROXY.setup_logging(), "the fixture's log directory is writable")

    class Content:
        def __init__(self, body: bytes) -> None:
            self.body = body

        async def read(self, _limit: int) -> bytes:
            return self.body

        async def iter_any(self):
            yield self.body

    def request(self) -> SimpleNamespace:
        return SimpleNamespace(
            method="POST",
            content_type="application/json",
            headers={},
            transport=SimpleNamespace(is_closing=lambda: False),
            app={PROXY.CLIENT: SimpleNamespace()},
        )

    async def attempt(self, status: int, body: bytes, headers=None):
        """One real attempt against a gateway that answered with ``status``."""
        response = SimpleNamespace(
            status=status,
            headers=headers or {},
            content=self.Content(body),
            content_length=None,
            close=lambda: None,
            release=lambda: None,
        )
        session = SimpleNamespace(post=lambda *_a, **_k: asyncio.sleep(0, result=response))
        with patch.object(PROXY, "upstream_credential", lambda _name: "k" * 40):
            return await PROXY.stream_attempt(
                self.request(), session, self.lane, b'{"x":1}', 6, 1000
            )

    async def test_a_retryable_refusal_reaches_the_file_with_its_reason(self):
        """The whole point: the status and body a retry used to read and discard are kept."""
        self.open()
        PROXY.REQUEST_ID.set("abcd1234")

        outcome = await self.attempt(503, b'{"error":{"message":"no backend capacity"}}')

        self.assertEqual(outcome.status, 503)
        self.assertIn("no backend capacity", outcome.error_excerpt)

        terminal = self.captured.getvalue()
        self.assertNotIn("upstream_rejected", terminal)
        self.assertNotIn("upstream_dispatch", terminal)
        self.assertNotIn("rid=", terminal, "a live line keeps the shape it always had")

        text = self.logged
        self.assertIn("upstream_rejected", text)
        self.assertIn("rid=abcd1234", text, "one id ties a request's lines together")
        self.assertIn("status=503", text)
        self.assertIn("no backend capacity", text)
        self.assertIn("header_ms=", text)
        self.assertIn("priced_reservation=1000", text)
        self.assertIn("upstream_dispatch", text, "the file also records that it was sent")

    async def test_a_refusal_forwarded_to_the_client_records_its_status(self):
        """A 4xx the client is given is a refusal, not the success the word implies."""
        self.open()

        async def completed(*_args, **_kwargs):
            return PROXY.Attempt(
                response=SimpleNamespace(), output_tokens=3, prompt_tokens=4, status=400
            )

        body = b'{"messages":[]}'
        with patch.object(PROXY, "stream_attempt", completed):
            await PROXY.forward_chat(
                self.request(),
                self.lane,
                body,
                time.monotonic(),
                body,
                PROXY.Cost(input=10, output=8192),
                1000,
            )

        self.assertIn("request_failed", self.logged)
        self.assertIn("status=400", self.logged)
        terminal = self.captured.getvalue()
        self.assertIn("request_failed lane=subagent", terminal)
        self.assertIn("status=400", terminal)

    async def test_a_client_that_gives_up_leaves_a_record(self):
        """An abandoned request and one that never arrived were previously indistinguishable."""
        self.open()
        request = self.request()
        request.transport = SimpleNamespace(is_closing=lambda: True)

        with self.assertRaises(asyncio.CancelledError):
            await PROXY.forward_chat(
                request,
                self.lane,
                b"{}",
                time.monotonic(),
                b"{}",
                PROXY.Cost(input=10, output=8192),
                1000,
            )

        self.assertIn("client_cancelled", self.logged)
        self.assertIn("attempts=0", self.logged)

    async def test_a_loop_stuck_on_one_request_archives_the_body_once(self):
        self.open()
        PROXY.REQUEST_ID.set("dump0001")
        real_sleep = asyncio.sleep

        async def reject(_request, _session, _lane, _body, attempt, _reservation):
            if attempt < PROXY.FAILURE_DUMP_ATTEMPT + 2:
                return PROXY.Attempt(retry_after=0.0, status=503, error_excerpt="busy")
            return PROXY.Attempt(
                response=SimpleNamespace(), output_tokens=1, prompt_tokens=1, status=200
            )

        async def immediate(*_args, **_kwargs):
            return await real_sleep(0)

        body = b'{"messages":[{"role":"user","content":"replay me"}]}'
        with (
            patch.object(PROXY, "stream_attempt", reject),
            patch.object(PROXY.asyncio, "sleep", immediate),
        ):
            await PROXY.forward_chat(
                self.request(),
                self.lane,
                body,
                time.monotonic(),
                body,
                PROXY.Cost(input=10, output=8192),
                1000,
            )

        dumps = sorted(self.directory.glob("failed-*.txt"))
        self.assertEqual(len(dumps), 1, "one client request gets one replay file")
        self.assertIn("replay me", dumps[0].read_text(encoding="utf-8"))
        self.assertIn("failure_dumped", self.logged)

    async def test_a_dump_larger_than_the_cap_is_described_not_written(self):
        self.open()
        PROXY.REQUEST_ID.set("big00001")
        real_sleep = asyncio.sleep

        async def reject(_request, _session, _lane, _body, attempt, _reservation):
            if attempt <= PROXY.FAILURE_DUMP_ATTEMPT:
                return PROXY.Attempt(retry_after=0.0, status=503, error_excerpt="busy")
            return PROXY.Attempt(
                response=SimpleNamespace(), output_tokens=1, prompt_tokens=1, status=200
            )

        async def immediate(*_args, **_kwargs):
            return await real_sleep(0)

        body = b'{"messages":[{"content":"' + b"x" * 4096 + b'"}]}'
        with (
            patch.object(PROXY, "stream_attempt", reject),
            patch.object(PROXY, "LOG_DUMP_MAX_BYTES", 64),
            patch.object(PROXY.asyncio, "sleep", immediate),
        ):
            await PROXY.forward_chat(
                self.request(),
                self.lane,
                body,
                time.monotonic(),
                body,
                PROXY.Cost(input=10, output=8192),
                1000,
            )

        self.assertEqual(list(self.directory.glob("failed-*.txt")), [])
        self.assertIn("failure_dump_skipped", self.logged)
        self.assertIn("limit=64", self.logged)

    def test_dumps_roll_by_total_size_and_always_keep_the_newest(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        for index in range(6):
            path = self.directory / f"failed-req{index:04d}.txt"
            path.write_bytes(b"x" * 4096)
            stamp = 1_700_000_000 + index
            os.utime(path, (stamp, stamp))

        with patch.object(PROXY, "LOG_DUMP_BUDGET_BYTES", 12 * 1024):
            freed = PROXY.prune_failure_dumps()

        kept = sorted(path.name for path in self.directory.glob("failed-*.txt"))
        self.assertEqual(
            kept,
            ["failed-req0003.txt", "failed-req0004.txt", "failed-req0005.txt"],
            "oldest go first",
        )
        self.assertTrue((self.directory / "failed-req0005.txt").exists())
        self.assertEqual(
            sum((self.directory / name).stat().st_size for name in kept), 12 * 1024
        )
        self.assertEqual(freed, 12 * 1024)

    async def test_dumps_are_cleared_at_both_ends_of_a_run_but_the_log_is_not(self):
        self.open()
        self.directory.mkdir(parents=True, exist_ok=True)
        log = self.directory / PROXY.LOG_FILE_NAME
        log.write_text("keep me")
        dump = self.directory / "failed-purge001.txt"

        dump.write_text("prompt text")
        await PROXY.open_prompt_archive(None)
        self.assertFalse(dump.exists(), "a launch that was killed still starts clean")

        dump.write_text("prompt text")
        await PROXY.close_prompt_archive(None)
        self.assertFalse(dump.exists(), "prompt text does not outlive the stack")
        self.assertIn("keep me", log.read_text(encoding="utf-8"), "the event log does")

    def test_a_dump_budget_too_small_for_one_dump_stops_startup(self):
        # Otherwise pruning would evict the dump just written and leave only the event
        # claiming it was saved.
        with (
            patch.object(PROXY, "LOG_DUMP_BUDGET_BYTES", 1024),
            patch.object(PROXY, "LOG_DUMP_MAX_BYTES", 4096),
        ):
            with self.assertRaises(RuntimeError):
                PROXY.validate_policy()

    def test_an_unwritable_log_directory_costs_only_the_file(self):
        obstruction = self.directory.parent / "not-a-directory"
        obstruction.write_text("a file where a parent directory should be")

        with patch.object(PROXY, "LOG_DIR", obstruction / "proxy-log"):
            reason = PROXY.setup_logging()

        self.assertIsNotNone(reason)
        PROXY.event("rate_wait", ("lane", "attempt", "delay"), lane="long", attempt=1, delay="1.0s")
        self.assertIn("rate_wait lane=long attempt=1 delay=1.0s", self.captured.getvalue())

    def test_the_live_set_can_be_widened_without_touching_the_code(self):
        with patch.dict(os.environ, {"MODEL_PROXY_LIVE_EVENTS": ""}):
            mirror, names = PROXY._configured_live_events()
        self.assertFalse(mirror)
        self.assertEqual(names, PROXY.DEFAULT_LIVE_EVENTS)

        with patch.dict(os.environ, {"MODEL_PROXY_LIVE_EVENTS": "all"}):
            self.assertTrue(PROXY._configured_live_events()[0])

        with patch.dict(os.environ, {"MODEL_PROXY_LIVE_EVENTS": "upstream_rejected, lane"}):
            mirror, names = PROXY._configured_live_events()
        self.assertFalse(mirror)
        self.assertEqual(names, frozenset({"upstream_rejected", "lane"}))

    async def test_an_upstream_error_body_cannot_split_a_record(self):
        """A gateway's body is a log field like any other: bounded, escaped, and once only.

        The excerpt used to be escaped where it was built and again where the record was
        rendered, which turned each control character into the escape of its own escape - a
        real CRLF read back as ``\\r\\n``. Only the render escapes.
        """
        self.open()

        gateway_page = b"<html>\r\n<head><title>504 Gateway Time-out</title></head>\r\n</html>\r\n"
        outcome = await self.attempt(504, gateway_page)

        self.assertIn("\r\n", outcome.error_excerpt, "the excerpt itself stays raw text")

        refusals = [line for line in self.logged.splitlines() if "upstream_rejected" in line]
        self.assertEqual(len(refusals), 1, "one attempt is one line, whatever it carried")
        self.assertIn("<html>", refusals[0])
        self.assertIn("</html>", refusals[0], "the whole body stays inside that one line")
        self.assertIn("\\r\\n", refusals[0], "the newline is escaped, not emitted")
        self.assertNotIn("\\\\r\\\\n", refusals[0], "escaping runs once, not twice")

    async def test_a_refusal_names_the_hop_that_answered_it(self):
        """A balancer's error and the application behind it are two different faults.

        The body cannot say which produced it, and the response's own headers can: an origin
        behind a load balancer is answered *as the balancer* whenever the balancer generated the
        reply, so ``server`` settles what took a probe against the endpoint to establish.
        """
        self.open()

        outcome = await self.attempt(
            504,
            b"<html>\r\n<head><title>504 Gateway Time-out</title></head>\r\n</html>\r\n",
            headers={
                "Server": "awselb/2.0",
                "Content-Type": "text/html",
                "Authorization": "Bearer should-never-be-copied",
            },
        )

        self.assertEqual(
            outcome.hop_headers,
            {"server": "awselb/2.0", "content-type": "text/html"},
            "the identity headers only, and folded to one case",
        )
        self.assertIsInstance(outcome.header_ms, int)

        refusals = [line for line in self.logged.splitlines() if "upstream_rejected" in line]
        self.assertIn("awselb/2.0", refusals[0])
        self.assertIn("admission_ms=", refusals[0])
        self.assertNotIn("should-never-be-copied", self.logged, "a named list, not a copy of all")

    async def test_a_failed_line_says_where_the_wall_clock_went(self):
        """``elapsed_seconds`` cannot tell our own queue from the endpoint's silence.

        The split is the whole diagnosis of a gateway timeout, so the fields that carry it have
        to reach the line an operator is reading, not only the file they would have to grep.
        """
        self.open()
        real_sleep = asyncio.sleep

        async def times_out_once(_request, _session, _lane, _body, attempt, _reservation):
            if attempt == 1:
                return PROXY.Attempt(
                    status=504,
                    failure="gateway_timeout",
                    retry_after=0.0,
                    error_excerpt="the balancer waited for the target and gave up",
                    hop_headers={"server": "awselb/2.0"},
                    admission_ms=24_000,
                    header_ms=60_004,
                )
            return PROXY.Attempt(
                response=SimpleNamespace(), output_tokens=1, prompt_tokens=1, status=200
            )

        async def immediate(*_args, **_kwargs):
            return await real_sleep(0)

        body = b'{"messages":[]}'
        with (
            patch.object(PROXY, "stream_attempt", times_out_once),
            patch.object(PROXY.asyncio, "sleep", immediate),
        ):
            await PROXY.forward_chat(
                self.request(),
                self.lane,
                body,
                time.monotonic(),
                body,
                PROXY.Cost(input=10, output=8192),
                1000,
            )

        terminal = self.captured.getvalue()
        self.assertIn("request_failed", terminal)
        self.assertIn("failure=gateway_timeout", terminal, "an intermediary's clock, by name")
        self.assertIn("header_ms=60004", terminal, "this is the endpoint's own ceiling")
        self.assertIn("admission_ms=24000", terminal, "and this was our gate holding it")
        self.assertIn("hop=server:awselb/2.0", terminal, "and who said so, in one token")
        self.assertNotIn("balancer waited", terminal, "the page itself stays off the terminal")
        self.assertIn("balancer waited", self.logged, "while the file keeps what was answered")

    async def test_a_gateways_timeout_is_counted_apart_from_a_refusal(self):
        """One hundred and ninety-six of these all read as `upstream_error`, which is why they
        looked like one unexplained fault instead of the fixed ceiling they are. The name makes
        the shape visible in a log, and the counter makes it visible in ``/healthz``, which is
        the only thing an agent-side operator can actually read.
        """
        self.open()

        with patch.object(PROXY, "stats", PROXY.Stats()) as live:
            timeout = await self.attempt(504, b"<html>504</html>", headers={"server": "awselb/2.0"})
            refusal = await self.attempt(503, b'{"error":"no backend capacity"}')

        self.assertEqual(timeout.failure, "gateway_timeout")
        self.assertEqual(refusal.failure, "upstream_error", "a refusal is still a refusal")
        self.assertEqual(live.gateway_timeouts, 1, "and only the timeout is tallied")


class ImageEvictionPipelineTests(unittest.IsolatedAsyncioTestCase):
    """Through the real handler: what is guarded, priced and sent must all be the same body."""

    def setUp(self):
        # Off unless the operator opted in, so the pipeline under test has to be switched on.
        patcher = patch.object(PROXY, "IMAGE_EVICTION_ENABLED", True)
        patcher.start()
        self.addCleanup(patcher.stop)
        reset_policy_state()
        clean_counters()
        self.addCleanup(clean_counters)
        self.forwarded = []

        async def capture(_request, lane, body, _started, inbound, cost, reservation, _prompt):
            self.forwarded.append((body, inbound, cost, reservation))
            return PROXY.web.Response(text="ok")

        patcher = patch.object(PROXY, "forward_chat", capture)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.context = live(mutated())
        self.context.__enter__()
        self.addCleanup(self.context.__exit__, None, None, None)
        reset_policy_state()

    def request(self, body: bytes):
        return SimpleNamespace(
            method="POST",
            content_type="application/json",
            headers={"Authorization": f"Bearer {INTERNAL_TOKEN}"},
            match_info={"lane": "subagent"},
            query_string="",
            rel_url="/subagent/v1/chat/completions",
            transport=SimpleNamespace(is_closing=lambda: False),
            app={},
            read=lambda: asyncio.sleep(0, result=body),
        )

    async def send(self, messages) -> bytes:
        """Run the real handler and report the bytes the client sent."""
        body = json.dumps({"model": "anything", "messages": messages}).encode()
        response = await PROXY.chat(self.request(body))
        self.assertEqual(response.status, 200)
        self.assertEqual(len(self.forwarded), 1)
        return body

    async def test_the_forwarded_body_has_no_image_bytes(self):
        url = "data:image/png;base64," + "A" * 40_000
        sent = await self.send([
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]},
            {"role": "assistant", "content": "answered"},
            {"role": "user", "content": "next"},
        ])

        body = self.forwarded[0][0]
        self.assertLess(len(body), len(sent) // 10, "the image must not reach the provider")
        self.assertNotIn(url.encode(), body)
        self.assertIn(b"analyze_image", body)

    async def test_the_permit_is_priced_from_the_body_actually_sent(self):
        """Otherwise a request trimmed to a fraction of its size still pays for the whole."""
        url = "data:image/png;base64," + "A" * 40_000
        sent = await self.send([
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]},
            {"role": "assistant", "content": "answered"},
        ])

        body, _inbound, cost, reservation = self.forwarded[0]
        lane = PROXY.current_policy().lanes["subagent"]
        # The reference is the evicted body before rewrite_model adds cache_salt and clamps
        # output; pricing is deliberately computed there, not after.
        evicted, _report = PROXY.evict_body_images(sent)
        evicted_estimate, evicted_media = PROXY.estimate_input_tokens(evicted)
        raw_estimate, raw_media = PROXY.estimate_input_tokens(sent)

        self.assertLess(evicted_media, raw_media, "the image no longer counts as media")
        self.assertEqual(cost.input, evicted_estimate)
        self.assertEqual(reservation, PROXY.priced_reservation(lane, evicted_estimate))
        self.assertLess(reservation, PROXY.priced_reservation(lane, raw_estimate))

    async def test_a_body_with_no_images_is_not_rewritten_by_eviction(self):
        """Compare against eviction plus rewrite, so this measures eviction alone."""
        messages = [{"role": "user", "content": "just text"}]
        sent = await self.send(messages)

        lane = PROXY.current_policy().lanes["subagent"]
        untouched = PROXY.rewrite_model(sent, self.request(sent), lane)
        self.assertEqual(self.forwarded[0][0], untouched)


class ImageEvictionTests(unittest.TestCase):
    """Eviction is judged on the body that reaches the provider, not the one received."""

    BIG = "data:image/png;base64," + "A" * 40_000

    def setUp(self):
        patcher = patch.object(PROXY, "IMAGE_EVICTION_ENABLED", True)
        patcher.start()
        self.addCleanup(patcher.stop)
    SMALL = "data:image/png;base64," + "A" * 500

    def images_in(self, message):
        """The parts of a message that are still images, wherever they sit."""
        return [p for p in message["content"] if p.get("type") == "image_url"]

    def texts_in(self, message):
        return " ".join(
            p.get("text", "") for p in message["content"] if p.get("type") == "text"
        )

    def image(self, url, field="image_url", text=None):
        parts = [] if text is None else [{"type": "text", "text": text}]
        parts.append({"type": "image_url", field: {"url": url}})
        return parts

    def answered(self, url, field="image_url"):
        return {
            "messages": [
                {"role": "system", "content": "You are an agent."},
                {"role": "user", "content": self.image(url, field, "read this")},
                {"role": "assistant", "content": "It shows a book spread."},
            ]
        }

    def test_an_answered_image_becomes_a_handle(self):
        report = PROXY.evict_seen_images(payload := self.answered(self.BIG))

        self.assertEqual(report.images, 1)
        self.assertEqual(report.bytes_freed, len(self.BIG.split(",", 1)[1]))
        text = self.texts_in(payload["messages"][1])
        self.assertIn("read this", text, "the original text is kept")
        self.assertIn("analyze_image", text)
        self.assertIn(f'with handle="{report.handles[0]}"', text)

    def test_the_notice_never_promises_the_bytes_are_still_there(self):
        """Only images under the session's media dirs are guaranteed to resolve.

        A crop the agent wrote to scratch space is gone once that space is, and a notice that
        asserts availability invites a re-read loop against bytes that no longer exist — the
        failure Claude Code shipped as "stripped images prompting the model to repeatedly
        re-read media that was no longer present".
        """
        payload = self.answered(self.BIG)
        PROXY.evict_seen_images(payload)
        text = self.texts_in(payload["messages"][1])

        self.assertNotIn("It is still on this machine", text)
        self.assertIn("may still be", text)
        self.assertNotIn("always", text.lower(), "no guarantee belongs in this notice")
        # Quoted, so a model copying the handle does not have to guess where it ends.
        self.assertIn('handle "sha256:', text)
        self.assertEqual(self.images_in(payload["messages"][1]), [])

    def test_both_field_spellings_are_evicted(self):
        for field in ("image_url", "imageUrl"):
            with self.subTest(field=field):
                report = PROXY.evict_seen_images(self.answered(self.BIG, field))
                self.assertEqual(report.images, 1)

    def test_an_image_the_model_has_not_been_shown_is_left_alone(self):
        """The trailing run is the model's present, so its pixels stay.

        This is the case the boundary exists for: an attachment the user has just pasted, and a
        tool result the current step exists to deliver. Nothing has followed either of them, so
        there is no evidence the model saw them and nothing a handle could stand in for.
        """
        for messages in (
            [{"role": "user", "content": self.image(self.BIG)}],
            [
                {"role": "user", "content": "earlier"},
                {"role": "assistant", "content": "an answer"},
                {"role": "user", "content": self.image(self.BIG, text="and this")},
            ],
        ):
            with self.subTest(messages=len(messages)):
                payload = {"messages": messages}
                report = PROXY.evict_seen_images(payload)

                self.assertEqual(report.images, 0)
                self.assertEqual(len(self.images_in(payload["messages"][-1])), 1)

    def test_an_assistant_tool_call_without_text_has_still_seen_it(self):
        """A turn that says nothing but calls a tool is evidence the model looked.

        Requiring prose here is what wedged a real transcription session: its first move after a
        2.8 MB attachment was two crop reads, so the attachment rode every later step and the
        body that had to be sent grew to 4.2 MB. Reasoning shown nowhere and tool calls acted on
        both mean the pixels have done their work.
        """
        for content in ("", None, [{"type": "thinking", "thinking": "let me crop this"}]):
            with self.subTest(content=content):
                payload = {
                    "messages": [
                        {"role": "user", "content": self.image(self.BIG)},
                        {"role": "assistant", "content": content, "tool_calls": [{"id": "c"}]},
                        {"role": "tool", "tool_call_id": "c", "content": "done"},
                    ]
                }

                self.assertEqual(PROXY.evict_seen_images(payload).images, 1)
                self.assertEqual(self.images_in(payload["messages"][0]), [])

    def test_the_image_a_tool_result_carries_survives_the_step_that_delivers_it(self):
        """Exactly the request that a prose-only rule could not shrink, in its real shape."""
        payload = {
            "messages": [
                {"role": "user", "content": self.image(self.BIG, text="transcribe this")},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}, {"id": "b"}]},
                {"role": "tool", "tool_call_id": "a", "content": self.image(self.BIG + "A")},
                {"role": "tool", "tool_call_id": "b", "content": self.image(self.BIG + "B")},
            ]
        }

        report = PROXY.evict_seen_images(payload)

        self.assertEqual(report.images, 1, "the attachment the model has now seen")
        self.assertEqual(report.seen, 3, "every image in the body is counted")
        self.assertEqual(report.pending, 2, "the two crops are not old enough yet")
        self.assertEqual(len(self.images_in(payload["messages"][0])), 0)
        for slot in (2, 3):
            self.assertEqual(len(self.images_in(payload["messages"][slot])), 1)

    def test_an_image_carried_by_the_last_assistant_turn_stays(self):
        """The boundary is strict: the turn at it has itself not been answered yet."""
        payload = {
            "messages": [
                {"role": "user", "content": "look"},
                {"role": "assistant", "content": self.image(self.BIG)},
            ]
        }

        self.assertEqual(PROXY.evict_seen_images(payload).images, 0)

    def test_the_counts_tell_a_stalled_rule_from_a_quiet_one(self):
        """The pair that was missing when eviction ran for a session and never fired once.

        ``images`` alone reads the same for "nothing was old enough" and "the rule never
        matched"; ``pending`` is what separates them, and it is free to carry.
        """
        old = {"messages": [
            {"role": "user", "content": self.image(self.BIG)},
            {"role": "assistant", "content": "seen it"},
        ]}
        fresh = {"messages": [{"role": "user", "content": self.image(self.BIG)}]}

        self.assertEqual(
            (PROXY.evict_seen_images(old).images, old["messages"][0]["content"][0]["type"]),
            (1, "text"),
        )
        report = PROXY.evict_seen_images(fresh)
        self.assertEqual((report.images, report.seen, report.pending), (0, 1, 1))

    def test_small_images_and_remote_urls_are_not_evicted(self):
        remote = {"messages": [
            {"role": "user", "content": self.image("https://example.com/a.png")},
            {"role": "assistant", "content": "seen"},
        ]}
        self.assertEqual(PROXY.evict_seen_images(remote).images, 0)
        self.assertEqual(PROXY.evict_seen_images(self.answered(self.SMALL)).images, 0)

    def test_eviction_is_monotone_across_a_growing_session(self):
        """Once rewritten an image never changes again, so the prefix stays cacheable.

        A keep-newest-N window would move its boundary every step and invalidate the cached
        prefix each time; this rule fires at most once per image.
        """
        messages = [{"role": "system", "content": "s"}]
        settled: list[str] = []
        for turn in range(4):
            url = f"data:image/png;base64,{'A' * 40000}{turn}"
            messages.append({"role": "user", "content": self.image(url)})
            messages.append({"role": "assistant", "content": f"answer {turn}"})
            PROXY.evict_seen_images({"messages": messages})

            # Every turn the previous step already finalised must be byte-identical now.
            for index, previous in enumerate(settled):
                self.assertEqual(
                    json.dumps(messages[index], sort_keys=True),
                    previous,
                    f"turn {index} changed after it had already been evicted",
                )
            settled = [json.dumps(m, sort_keys=True) for m in messages[:-1]]

    def test_message_count_roles_and_pairing_survive(self):
        payload = self.answered(self.BIG)
        payload["messages"].append(
            {"role": "assistant", "content": "ok", "tool_calls": [{"id": "call_1"}]}
        )
        payload["messages"].append({"role": "tool", "tool_call_id": "call_1", "content": "done"})
        def skeleton(document):
            return [
                (m.get("role"), m.get("tool_calls"), m.get("tool_call_id"))
                for m in document["messages"]
            ]

        before = skeleton(payload)
        PROXY.evict_seen_images(payload)
        self.assertEqual(skeleton(payload), before)

    def test_a_body_with_no_images_is_returned_untouched(self):
        body = json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}]}).encode()

        returned, report = PROXY.evict_body_images(body)

        self.assertIs(returned, body, "no re-serialisation, so no key-order churn")
        self.assertFalse(report)

    def test_a_body_that_evicts_nothing_is_returned_untouched(self):
        body = json.dumps(self.answered(self.SMALL)).encode()

        returned, report = PROXY.evict_body_images(body)

        self.assertIs(returned, body)
        self.assertFalse(report)

    def test_a_second_pass_changes_nothing(self):
        body = json.dumps(self.answered(self.BIG)).encode()
        once, first = PROXY.evict_body_images(body)
        twice, second = PROXY.evict_body_images(once)

        self.assertEqual(first.images, 1)
        self.assertIs(twice, once, "retrying a forwarded body must not rewrite it again")
        self.assertEqual(second.images, 0)

    def test_an_unparseable_body_is_passed_through_for_rewrite_model_to_reject(self):
        body = b'{"messages": ["image_url", broken'

        returned, report = PROXY.evict_body_images(body)

        self.assertIs(returned, body)
        self.assertFalse(report)

    def test_disabling_eviction_restores_the_inbound_body_exactly(self):
        body = json.dumps(self.answered(self.BIG)).encode()

        with patch.object(PROXY, "IMAGE_EVICTION_ENABLED", False):
            returned, report = PROXY.evict_body_images(body)

        self.assertIs(returned, body)
        self.assertEqual(report.images, 0)


    def test_the_replacement_part_carries_only_text_fields(self):
        """A copied image block would put image-only keys on a text part."""
        payload = self.answered(self.BIG)
        payload["messages"][1]["content"][1]["detail"] = "high"
        payload["messages"][1]["content"][1]["cache_control"] = {"type": "ephemeral"}

        PROXY.evict_seen_images(payload)

        part = payload["messages"][1]["content"][1]
        self.assertEqual(sorted(part), ["text", "type"])

    def test_a_malformed_data_prefix_does_not_repaste_the_payload_as_a_mime_type(self):
        """`data:,<huge>` has no media type; trusting the prefix would undo the saving."""
        url = "data:," + "A" * 60_000
        payload = {
            "messages": [
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]},
                {"role": "assistant", "content": "answered"},
            ]
        }

        report = PROXY.evict_seen_images(payload)

        text = payload["messages"][0]["content"][0]["text"]
        self.assertEqual(report.images, 1)
        self.assertIn("unknown", text)
        self.assertLess(len(text), 1200, "the note stayed a note, not a copy of the payload")
        self.assertNotIn("A" * 100, text)

    def test_a_part_carrying_two_images_evicts_both_and_names_both(self):
        other = "data:image/png;base64," + "B" * 40_000
        payload = self.answered(self.BIG)
        payload["messages"][1]["content"][1]["imageUrl"] = {"url": other}

        report = PROXY.evict_seen_images(payload)

        self.assertEqual(report.images, 2, "neither image may vanish unmentioned")
        self.assertEqual(len(set(report.handles)), 2)
        text = payload["messages"][1]["content"][1]["text"]
        for handle in report.handles:
            self.assertIn(handle, text)

    def test_a_body_with_duplicate_keys_is_passed_through_untouched(self):
        """Eviction must not launder a body rewrite_model exists to refuse.

        Parsing with the same duplicate-key rule means such a body never reaches the
        re-serialise step at all, so it goes on to be rejected exactly as it would have been.
        """
        body = (
            b'{"model":"a","model":"b","messages":'
            + json.dumps(self.answered(self.BIG)["messages"]).encode()
            + b"}"
        )

        returned, report = PROXY.evict_body_images(body)

        self.assertIs(returned, body)
        self.assertEqual(report.images, 0)

    def test_string_content_is_never_touched(self):
        payload = {"messages": [
            {"role": "user", "content": "plain text"},
            {"role": "assistant", "content": "reply"},
        ]}

        self.assertEqual(PROXY.evict_seen_images(payload).images, 0)
        self.assertEqual(payload["messages"][0]["content"], "plain text")


class ImageEvictionFallbackTests(unittest.TestCase):
    """The size backstop, which is the only pass that can reach a fresh batch of images.

    The limit is patched down rather than met with real megabytes: what is under test is the
    ordering, the floor, and the byte arithmetic, none of which care how high the line sits.
    Every expectation below is derived from those three, not from a counted constant.
    """

    #: ~40 KB of base64, comfortably over the 32 KB minimum that makes an image worth a handle.
    UNIT = "data:image/png;base64," + "A" * 40_000
    LIMIT = 100_000
    SMALL = "data:image/png;base64," + "A" * 500

    def setUp(self):
        for name, value in (
            ("IMAGE_EVICTION_ENABLED", True),
            ("IMAGE_EVICTION_FALLBACK_BYTES", self.LIMIT),
        ):
            patcher = patch.object(PROXY, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def parts(self, urls):
        return [{"type": "image_url", "image_url": {"url": url}} for url in urls]

    def batch(self, count: int, unit: str | None = None) -> dict:
        """One user message carrying `count` images, with no assistant turn anywhere near them.

        The shape the assistant-turn rule cannot reach at all, which is why this pass exists.
        """
        unit = unit or self.UNIT
        return {
            "messages": [
                {
                    "role": "user",
                    "content": self.parts(
                        f"{unit[:-2]}{index:02d}" for index in range(count)
                    ),
                }
            ]
        }

    def urls_left(self, payload: dict) -> list[str]:
        return [
            part["image_url"]["url"]
            for message in payload["messages"]
            for part in message.get("content") or []
            if isinstance(part, dict) and part.get("type") == "image_url"
        ]

    def test_a_body_under_the_line_is_left_entirely_alone(self):
        body = json.dumps(self.batch(2)).encode()

        returned, report = PROXY.evict_body_images(body)

        self.assertLess(len(body), self.LIMIT, "the fixture is below the line it is testing")
        self.assertEqual((report.images, report.forced, report.pending), (0, 0, 2))
        self.assertIs(returned, body)

    def test_it_trims_oldest_first_and_stops_once_the_body_fits(self):
        body = json.dumps(self.batch(6)).encode()

        returned, report = PROXY.evict_body_images(body)
        kept = self.urls_left(json.loads(returned))

        self.assertEqual(report.forced, report.images, "nothing here was old enough for the rule")
        self.assertGreater(report.forced, 0)
        self.assertEqual(len(kept), 6 - report.forced)
        self.assertTrue(kept[-1].endswith("05"), "the newest image is the last one standing")
        self.assertLessEqual(len(returned), self.LIMIT, "and it stopped as soon as the body fit")

    def test_the_newest_image_is_never_touched_however_far_over_the_body_is(self):
        """One oversized attachment is the provider's problem, not a blank request.

        Refusing here would turn a slow turn into no turn, and a model asked about an image and
        handed a handle for it answers about nothing at all.
        """
        giant = "data:image/png;base64," + "A" * (self.LIMIT * 3)
        body = json.dumps(self.batch(1, giant)).encode()

        returned, report = PROXY.evict_body_images(body)

        self.assertFalse(report)
        self.assertEqual((report.seen, report.pending), (1, 1))
        self.assertIs(returned, body, "over the line and sent anyway")

    def test_a_forced_image_is_still_readable_by_handle(self):
        """The backstop trades pixels for a handle, so the handle has to be in the body."""
        body = json.dumps(self.batch(6)).encode()

        returned, report = PROXY.evict_body_images(body)

        self.assertEqual(len(set(report.handles)), report.images)
        for handle in report.handles:
            self.assertIn(handle.encode(), returned)

    def test_zero_disables_it_and_leaves_the_rule_alone(self):
        body = json.dumps(self.batch(6)).encode()

        with patch.object(PROXY, "IMAGE_EVICTION_FALLBACK_BYTES", 0):
            returned, report = PROXY.evict_body_images(body)

        self.assertFalse(report)
        self.assertEqual(len(self.urls_left(json.loads(returned))), 6)

    def test_a_forced_image_stays_forced_on_the_next_step(self):
        """The backstop must not move its own window, or the cached prefix breaks every step.

        Monotonicity is what the assistant-turn rule gets from a boundary that only moves
        forward; the size pass needs it from a body that only shrinks, which is what a rewrite
        to a few hundred bytes of note buys.
        """
        once, first = PROXY.evict_body_images(json.dumps(self.batch(6)).encode())
        twice, second = PROXY.evict_body_images(once)

        self.assertGreater(first.forced, 0)
        self.assertEqual(second.images, 0, "nothing left that it would rewrite again")
        self.assertIs(twice, once, "a retry of a forwarded body must not move it")

    def test_the_rule_and_the_backstop_share_one_reserialisation(self):
        """Both passes are one rewrite of one body, decided on their combined result."""
        payload = {"messages": [
            {"role": "user", "content": self.parts([f"{self.UNIT[:-2]}00"])},
            {"role": "assistant", "content": "seen"},
            {"role": "user", "content": self.parts([f"{self.UNIT[:-2]}01"])},
            {"role": "user", "content": self.parts([f"{self.UNIT[:-2]}02"])},
            {"role": "user", "content": self.parts([f"{self.UNIT[:-2]}03"])},
        ]}
        body = json.dumps(payload).encode()

        returned, report = PROXY.evict_body_images(body)

        self.assertEqual(report.images - report.forced, 1, "exactly one went by the rule")
        self.assertGreater(report.forced, 0, "and the rest had to go by size")
        self.assertLess(len(returned), self.LIMIT)
        self.assertTrue(self.urls_left(json.loads(returned))[-1].endswith("03"))

    def test_a_body_of_small_images_is_never_forced(self):
        """Nothing here is worth a handle, so the backstop leaves it as Kimi assembled it."""
        payload = {"messages": [{"role": "user", "content": self.parts([self.SMALL] * 40)}]}
        body = json.dumps(payload).encode()

        with patch.object(PROXY, "IMAGE_EVICTION_FALLBACK_BYTES", 500):
            returned, report = PROXY.evict_body_images(body)

        self.assertFalse(report)
        self.assertEqual(report.seen, 40, "counted, and correctly left alone")
        self.assertIs(returned, body)

    def test_a_disabled_eviction_never_reaches_the_backstop(self):
        """The operator's answer gates both passes, not just the first."""
        body = json.dumps(self.batch(6)).encode()

        with patch.object(PROXY, "IMAGE_EVICTION_ENABLED", False):
            returned, report = PROXY.evict_body_images(body)

        self.assertIs(returned, body)
        self.assertEqual((report.images, report.seen), (0, 0))


class EvictionObservabilityTests(unittest.TestCase):
    """The two events that let a stalled multimodal session be diagnosed from the launch screen.

    Both were written to the file only, so proving eviction had never fired took a read of the
    health endpoint from inside the container — which is not where an operator is when a session
    has stopped moving.
    """

    def test_arrival_and_eviction_both_reach_stdout(self):
        self.assertIn("request_received", PROXY.DEFAULT_LIVE_EVENTS)
        self.assertIn("images_evicted", PROXY.DEFAULT_LIVE_EVENTS)

    def test_the_live_line_omits_the_handles_and_keeps_the_numbers(self):
        """A batch of ten digests on a terminal line is noise; the file has them.

        The terse tuple is the whole difference between the two sinks, so it is pinned here
        rather than left to whatever the default turns out to be.
        """
        with patch.object(PROXY, "LIVE_EVENTS", frozenset({"images_evicted"})), patch.object(
            PROXY, "LIVE_ALL", False
        ), patch("sys.stdout", new_callable=io.StringIO) as out:
            PROXY.event(
                "images_evicted",
                ("lane", "images", "forced", "seen", "pending"),
                lane="long",
                images=1,
                forced=0,
                seen=3,
                pending=2,
                handles=["sha256:aaaaaaaaaaaa"],
                body_bytes_before=4_221_429,
            )

        line = out.getvalue().strip()
        self.assertEqual(line, "images_evicted lane=long images=1 forced=0 seen=3 pending=2")


class LiveRequestStateTests(unittest.TestCase):
    """The four words the board shows for a request, and the figures beside them.

    These are built from ``Attempt`` objects directly rather than driven through the proxy,
    because the transitions are a function of what an attempt says, and a fake that re-enacted
    the retry loop here would be testing the fake.
    """

    def live(self, **fields):
        arguments = {
            "request_id": "abcd1234",
            "lane": "long",
            "started": 100.0,
            "reservation": 965_536,
            "estimate": 900_000,
            "bytes_in": 2048,
        }
        arguments.update(fields)
        return PROXY.LiveRequest(**arguments)

    def test_a_request_that_has_not_reached_the_wire_is_waiting(self):
        self.assertEqual(self.live().state, "waiting")
        self.assertEqual(self.live(attempt=PROXY.Attempt(), attempts=1).state, "waiting")

    def test_a_request_holding_a_permit_is_admitted(self):
        attempt = PROXY.Attempt(dispatched=True, admission_ms=12)
        self.assertEqual(self.live(attempt=attempt, attempts=1).state, "admitted")

    def test_a_request_with_headers_out_is_streaming(self):
        attempt = PROXY.Attempt(response=SimpleNamespace(), dispatched=True)
        self.assertEqual(self.live(attempt=attempt, attempts=1).state, "streaming")

    def test_a_request_between_attempts_is_not_shown_holding_a_permit_it_has_returned(self):
        failed = PROXY.Attempt(dispatched=True, failure="transport_error", admission_ms=30)
        self.assertEqual(self.live(attempt=failed, attempts=1).state, "waiting")
        self.assertEqual(self.live(attempt=failed, attempts=2).state, "retrying")

    def test_a_status_the_client_would_read_as_an_error_is_not_admitted(self):
        for status in (429, 500):
            with self.subTest(status=status):
                attempt = PROXY.Attempt(dispatched=True, status=status)
                self.assertEqual(self.live(attempt=attempt, attempts=1).state, "waiting")

    def test_a_stalled_stream_is_not_shown_as_streaming(self):
        attempt = PROXY.Attempt(response=SimpleNamespace(), dispatched=True, stalled=True)
        self.assertEqual(self.live(attempt=attempt, attempts=1).state, "waiting")

    def test_the_report_carries_durations_because_instants_do_not_cross_a_boot(self):
        # The board runs on the host and this runs in a container: two monotonic clocks with no
        # shared origin. An elapsed duration is the same number in both processes.
        row = self.live(started=100.0).report(now=103.5)
        self.assertEqual(row["age_seconds"], 3.5)
        self.assertNotIn("started", row)

    def test_a_prompt_arrives_as_a_label_and_never_as_text(self):
        digest = "e3b0c44298fc1c149afbf4c8996fb924" + "27ae41e4649b934ca495991b7852b855"
        row = self.live(prompt=digest, depth=7, prompt_chars=5000).report(now=100.0)
        self.assertEqual(row["prompt"], digest[:8])
        self.assertEqual(row["depth"], 7)
        self.assertEqual(row["prompt_chars"], 5000)
        self.assertNotIn(digest, json.dumps(row))


class InFlightAccountingTests(unittest.TestCase):
    """Queue time is counted once, however many attempts a request needed."""

    def registry(self):
        return PROXY.InFlightRegistry(clock=lambda: 0.0)

    def open(self, registry):
        return registry.open(
            request_id="r1",
            lane="long",
            started=0.0,
            reservation=1000,
            estimate=900,
            bytes_in=1024,
            prompt=None,
            recovery_id="rec",
        )

    def test_an_attempt_in_flight_counts_its_wait_once(self):
        registry = self.registry()
        live = self.open(registry)
        attempt = PROXY.Attempt(admission_ms=400)
        registry.note_attempt(live, attempt, 1)
        self.assertEqual(live.report(0.0)["permit_wait_ms"], 400)

    def test_banking_an_attempt_twice_does_not_double_it(self):
        registry = self.registry()
        live = self.open(registry)
        attempt = PROXY.Attempt(admission_ms=400, dispatched=True)
        registry.note_attempt(live, attempt, 1)
        registry.note_outcome(live, attempt)
        registry.note_outcome(live, attempt)
        self.assertEqual(live.report(0.0)["permit_wait_ms"], 400)

    def test_every_attempt_of_a_retry_adds_its_own_wait(self):
        registry = self.registry()
        live = self.open(registry)
        first = PROXY.Attempt(admission_ms=400, dispatched=True, failure="transport_error")
        registry.note_attempt(live, first, 1)
        registry.note_outcome(live, first)
        second = PROXY.Attempt(admission_ms=120, dispatched=True)
        registry.note_attempt(live, second, 2)
        self.assertEqual(live.report(0.0)["permit_wait_ms"], 520)

    def test_rate_backoff_adds_up_separately_from_the_permit_queue(self):
        # Two different waits with two different causes: a full context pool and an exhausted
        # per-minute allowance. Added together they would say "queueing" and hide which to fix.
        registry = self.registry()
        live = self.open(registry)
        registry.note_rate_wait(live, 1.5)
        registry.note_rate_wait(live, 0.25)
        registry.note_attempt(live, PROXY.Attempt(admission_ms=400), 1)
        row = live.report(0.0)
        self.assertEqual(row["rate_wait_ms"], 1750)
        self.assertEqual(row["permit_wait_ms"], 400)

    def test_the_registry_stays_bounded_without_losing_the_newest_rows(self):
        registry = PROXY.InFlightRegistry(clock=lambda: 0.0, capacity=2)
        for index in range(4):
            registry.open(
                request_id=f"r{index}",
                lane="long",
                started=0.0,
                reservation=1,
                estimate=1,
                bytes_in=1,
                prompt=None,
                recovery_id="",
            )
        self.assertEqual([row["id"] for row in registry.snapshot()["requests"]], ["r2", "r3"])

    def test_a_request_that_never_dispatched_is_counted_as_unserved(self):
        registry = self.registry()
        live = self.open(registry)
        registry.note_attempt(live, PROXY.Attempt(admission_ms=5), 1)
        registry.close(live)
        totals = registry.snapshot()["totals"]
        self.assertEqual((totals["admitted"], totals["completed"], totals["failed"]), (1, 0, 1))

    def test_closing_twice_counts_a_request_once(self):
        registry = self.registry()
        live = self.open(registry)
        registry.note_attempt(live, PROXY.Attempt(dispatched=True), 1)
        registry.close(live)
        registry.close(live)
        totals = registry.snapshot()["totals"]
        self.assertEqual((totals["completed"], totals["failed"]), (1, 0))

    def test_only_a_request_that_needed_a_second_attempt_counts_as_retried(self):
        registry = self.registry()
        for index, attempts in ((0, 1), (1, 2)):
            live = registry.open(
                request_id=f"r{index}",
                lane="long",
                started=0.0,
                reservation=1,
                estimate=1,
                bytes_in=1,
                prompt=None,
                recovery_id="",
            )
            live.attempts = attempts
            registry.note_outcome(live, PROXY.Attempt(dispatched=True))
            registry.close(live)
        self.assertEqual(registry.snapshot()["totals"]["retried"], 1)


class InFlightTokenTallyTests(unittest.TestCase):
    """The cumulative token counter the dashboard's throughput plot is differentiated from.

    A rate is not published because the board polls on its own clock and any rate the proxy sampled
    between two polls is simply gone; a total cannot be missed. What the tally must therefore never
    do is count one attempt twice, or invent tokens for an attempt that produced nothing.
    """

    def registry(self):
        return PROXY.InFlightRegistry(clock=lambda: 0.0)

    def open(self, registry):
        return registry.open(request_id="r1", lane="long", started=0.0, reservation=1,
                             estimate=1, bytes_in=1, prompt=None, recovery_id="")

    def totals(self, registry):
        return registry.snapshot()["totals"]

    def test_measured_usage_is_credited_exactly(self):
        registry = self.registry()
        live = self.open(registry)
        registry.note_outcome(live, PROXY.Attempt(output_tokens=1_284))
        self.assertEqual(self.totals(registry)["output_tokens"], 1_284)
        self.assertEqual(self.totals(registry)["output_tokens_unmeasured"], 0)

    def test_an_estimate_is_credited_and_named_as_one(self):
        """The figure is on the chart, and the board can say it was not measured.

        A ballpark number nobody can identify is worse than no number: the card prints how many of
        its requests carried an estimate precisely so the curve can be discounted by the reader.
        """
        registry = self.registry()
        live = self.open(registry)
        registry.note_outcome(live, PROXY.Attempt(output_tokens=None, estimated_output=77))
        self.assertEqual(self.totals(registry)["output_tokens"], 77)
        self.assertEqual(self.totals(registry)["output_tokens_unmeasured"], 1)

    def test_an_attempt_that_credit_nothing_adds_nothing(self):
        registry = self.registry()
        live = self.open(registry)
        registry.note_outcome(live, PROXY.Attempt(output_tokens=None, estimated_output=40,
                                                  failure="transport_error"))
        self.assertEqual(self.totals(registry)["output_tokens"], 0)
        self.assertEqual(self.totals(registry)["output_tokens_unmeasured"], 0)

    def test_one_attempt_noted_twice_credits_once(self):
        registry = self.registry()
        live = self.open(registry)
        attempt = PROXY.Attempt(output_tokens=500)
        registry.note_outcome(live, attempt)
        registry.note_outcome(live, attempt)
        self.assertEqual(self.totals(registry)["output_tokens"], 500)

    def test_two_attempts_of_one_request_both_count(self):
        """Each attempt that reached the gateway really generated its tokens.

        Summing per attempt is what the rate ledger does for the same reason: the provider metered
        both, and a tally that only counted the last one would understate the session.
        """
        registry = self.registry()
        live = self.open(registry)
        registry.note_outcome(live, PROXY.Attempt(output_tokens=100, failure="timeout"))
        registry.note_outcome(live, PROXY.Attempt(output_tokens=300))
        self.assertEqual(self.totals(registry)["output_tokens"], 400)

    def test_the_tally_and_the_rate_ledger_agree_on_what_an_attempt_produced(self):
        """One rule, two readers: `Cost.credit` and the dashboard tally cannot drift apart."""
        for attempt in (PROXY.Attempt(output_tokens=11, prompt_tokens=22),
                        PROXY.Attempt(output_tokens=None, estimated_output=4),
                        PROXY.Attempt(output_tokens=None, estimated_output=4, stalled=True),
                        PROXY.Attempt(output_tokens=None, prompt_tokens=None)):
            with self.subTest(attempt=attempt):
                cost = PROXY.Cost(input=10, output=20)
                expected = cost.credit("output_tokens", attempt) or 0
                registry = self.registry()
                live = self.open(registry)
                registry.note_outcome(live, attempt)
                self.assertEqual(self.totals(registry)["output_tokens"], expected)


class InFlightReportTests(unittest.IsolatedAsyncioTestCase):
    """A row exists while the proxy is serving, and vanishes when it stops holding capacity."""

    def setUp(self):
        reset_policy_state()
        clean_counters()
        self.addCleanup(clean_counters)
        self.policy = PROXY.current_policy()
        self.lane = self.policy.lanes["subagent"]

    def request(self, closing=False):
        transport = SimpleNamespace(is_closing=lambda: closing)
        return SimpleNamespace(
            method="POST",
            content_type="application/json",
            transport=transport,
            app={PROXY.CLIENT: SimpleNamespace()},
            headers={},
        )

    def cost(self):
        return PROXY.Cost(input=100, output=self.lane.output_clamp)

    async def report(self):
        return json.loads((await PROXY.inflight_report(None)).body)

    async def serve(self, attempts, snapshots, started=None):
        """Drive one request through ``forward_chat`` with a stand-in for the wire.

        The stand-in mutates and returns the ambient ``Attempt``, which is the real
        ``stream_attempt``'s contract, so the row is built from the same object the completion log
        line is. Only the ``attempts``-th call reaches a permit: the ones before it fail the way a
        pre-dispatch retry does, which is what makes the retry loop run.
        """
        calls = {"count": 0}

        async def fake_attempt(_request, _session, lane, _body, _number, reservation):
            calls["count"] += 1
            attempt = PROXY.ACTIVE_ATTEMPT.get()
            if calls["count"] < attempts:
                return PROXY.Attempt(retry_after=0.0, failure="transport_error")
            async with PROXY.admission(lane, PROXY.enforcement, reservation):
                attempt.admission_ms = 5 * calls["count"]
                attempt.dispatched = True
                snapshots.append((await self.report())["requests"])
            attempt.response = SimpleNamespace()
            snapshots.append((await self.report())["requests"])
            return attempt

        with patch.object(PROXY, "stream_attempt", fake_attempt):
            return await PROXY.forward_chat(
                self.request(),
                self.lane,
                b"{}",
                time.monotonic() if started is None else started,
                b"{}",
                self.cost(),
            )

    async def test_a_request_is_listed_while_served_and_absent_afterwards(self):
        snapshots = []
        self.assertIsNotNone(await self.serve(1, snapshots))

        rows = snapshots[0]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["lane"], "subagent")
        self.assertEqual(row["state"], "admitted")
        self.assertEqual(row["reservation"], self.lane.reservation)
        self.assertEqual(row["estimate"], 100)
        self.assertEqual(row["attempts"], 1)
        self.assertGreaterEqual(row["age_seconds"], 0.0)

        # The same request after its headers came back reads differently, and nothing else moved.
        self.assertEqual(snapshots[1][0]["state"], "streaming")

        after = await self.report()
        self.assertEqual(after["requests"], [])
        self.assertEqual(after["count"], 0)
        self.assertEqual(after["totals"]["completed"], 1)

    async def test_a_request_cancelled_before_service_is_never_listed(self):
        with self.assertRaises(asyncio.CancelledError):
            await PROXY.forward_chat(
                self.request(closing=True),
                self.lane,
                b"{}",
                time.monotonic(),
                b"{}",
                self.cost(),
            )
        report = await self.report()
        self.assertEqual(report["count"], 0)
        self.assertEqual(report["totals"]["admitted"], 0)

    async def test_a_retry_reports_the_attempt_number_and_every_wait_so_far(self):
        snapshots = []
        await self.serve(2, snapshots)

        row = snapshots[0][0]
        self.assertEqual(row["attempts"], 2)
        self.assertEqual(row["state"], "admitted")
        # The first attempt failed before admission, so the only permit wait to report is the
        # second one's -- which is 5ms multiplied by the attempt number, and the test pins that
        # figure rather than the helper's arithmetic.
        self.assertEqual(row["permit_wait_ms"], 10)
        self.assertEqual(snapshots[1][0]["state"], "streaming")
        self.assertEqual((await self.report())["totals"]["retried"], 1)

    async def test_the_reply_names_no_request_body_and_no_credential(self):
        snapshots = []
        await self.serve(1, snapshots)
        raw = json.dumps(snapshots[0])
        for never in (INTERNAL_TOKEN, "authorization", "Authorization", "b64_json"):
            self.assertNotIn(never, raw)
        self.assertNotIn("prompt_text", snapshots[0][0])
        self.assertEqual(
            sorted(snapshots[0][0]),
            sorted(
                [
                    "age_seconds",
                    "attempts",
                    "bytes_in",
                    "depth",
                    "estimate",
                    "failure",
                    "header_ms",
                    "id",
                    "lane",
                    "output_tokens",
                    "permit_wait_ms",
                    "prompt",
                    "prompt_chars",
                    "prompt_tokens",
                    "rate_wait_ms",
                    "recovery",
                    "reservation",
                    "retry_after",
                    "runs_alone",
                    "stalled",
                    "state",
                    "status",
                ]
            ),
        )
if __name__ == "__main__":
    unittest.main()
