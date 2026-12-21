"""Proxy to board, with no hand-written JSON in the middle.

The design question was whether the dashboard could source its information at all. Every other
test on that path substitutes a fixture, which means every one of them would still pass if the
proxy renamed a field, because the fixture and the parser were written from the same reading of
the same source. This module removes that coincidence: it starts the real application, holds a
real request in flight, runs the real probe against the real socket, and feeds the bytes the probe
wrote into the real parsers.

What is faked is one thing only -- ``stream_attempt``, the call that would otherwise reach a
provider. The fake stands where the network stands, and it marks its own attempt dispatched
because that is what an attempt that reached a wire reports.

So the assertion that matters is not "the parser reads a count" but "the reservation the proxy
actually granted is the number that arrives on the far side of four modules, none of which was
edited for this test".
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
for _directory in (ROOT, ROOT / "tools", ROOT / "tests"):
    if str(_directory) not in sys.path:
        sys.path.insert(0, str(_directory))

try:
    import aiohttp
    from aiohttp import web
    from aiohttp.test_utils import TestServer
except ImportError as exc:  # pragma: no cover - the host has no proxy dependencies installed
    raise unittest.SkipTest(
        f"the proxy cannot be exercised without its dependencies ({exc}); install what "
        "proxy/requirements.in pins to run these tests"
    ) from None

import helpers  # noqa: E402

helpers.add_tools_to_path()

# Importing the proxy's own suite configures the plan, the rendered Kimi configuration and the
# fixture credentials it reads at import time, which is the only supported way to obtain an
# importable proxy outside the container.
import test_model_proxy as T  # noqa: E402
from ui import units  # noqa: E402
from ui.replay import model_from_report  # noqa: E402

from board import cards as board  # noqa: E402

PROXY = T.PROXY
PROXY_STATS = helpers.load_script("proxy_stats", Path("tools/proxy_stats.py"))

PROMPT = "Hold this request open so the board has something to show"
SUBAGENT = T.SUBAGENT


class HeldUpstream:
    """A wire that answers when told to, and not one moment sooner."""

    def __init__(self) -> None:
        self.released = asyncio.Event()
        self.arrived = asyncio.Event()

    async def __call__(self, _request, _session, lane, _body, _number, reservation):
        attempt = PROXY.ACTIVE_ATTEMPT.get()
        async with PROXY.admission(lane, PROXY.enforcement, reservation):
            attempt.admission_ms = 3
            attempt.dispatched = True
            self.arrived.set()
            await self.released.wait()
            attempt.header_ms = 40
        attempt.response = web.Response(text="{}")
        attempt.prompt_tokens = 900
        attempt.output_tokens = 210
        return attempt


class ProxyToBoardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        T.reset_policy_state()
        T.clean_counters()
        self.addCleanup(T.clean_counters)
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.directory = Path(storage.name)
        for name, value in (
            ("PROMPT_LOG_DIR", self.directory / "prompt-log"),
            ("PROMPT_LOG_HOST_DIR", self.directory / "host"),
        ):
            patcher = patch.object(PROXY, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        PROXY._archived.clear()
        self.addCleanup(PROXY._archived.clear)
        self.server = None
        self.base = ""

    async def asyncTearDown(self):
        if self.server is not None:
            await self.server.close()

    async def start(self, attempt=None):
        held = attempt or HeldUpstream()
        # Release on the way out whether or not the test reached its own `released.set()`. A held
        # request that outlives its test keeps retrying against the module-global enforcement
        # objects, and the next test in the process then inherits a queue it never created.
        self.addCleanup(held.released.set)
        self.server = TestServer(PROXY.create_app())
        await self.server.start_server()
        self.base = str(self.server.make_url("")).rstrip("/")
        patcher = patch.object(PROXY, "stream_attempt", held)
        patcher.start()
        self.addCleanup(patcher.stop)
        return held

    async def probe(self, url=None) -> dict:
        """Run the probe exactly as the launcher would, and hand back what it wrote.

        In a worker thread, because the probe is a blocking ``urllib`` call and the server it is
        calling is served by this very event loop. On the loop it would deadlock, which is not a
        property of the probe -- the launcher runs it as a subprocess -- but a property of testing
        a blocking client against an in-process server.
        """
        report = self.directory / f"report-{len(list(self.directory.glob('report-*')))}.json"
        code = await asyncio.to_thread(
            PROXY_STATS.main, ["--report", str(report), "--url", f"{url or self.base}/healthz"]
        )
        self.assertEqual(code, 0)
        return json.loads(report.read_text(encoding="utf-8"))

    async def send(self):
        """One real POST through the real router, returned as a task so it can be held open."""
        body = json.dumps(
            {"model": "anything", "messages": [{"role": "user", "content": PROMPT}]}
        ).encode()
        client = aiohttp.ClientSession()
        self.addCleanup(client.close)

        async def post():
            async with client.post(
                f"{self.base}/subagent/v1/chat/completions",
                data=body,
                headers={
                    "Authorization": f"Bearer {T.INTERNAL_TOKEN}",
                    "Content-Type": "application/json",
                },
            ) as response:
                await response.read()
                return response.status

        return asyncio.create_task(post())

    async def test_a_live_request_reaches_the_board_through_the_real_path(self):
        held = await self.start()
        request = await self.send()
        await asyncio.wait_for(held.arrived.wait(), 5.0)

        report = await self.probe()
        self.assertTrue(report["ok"], report.get("error"))
        block = report["inflight"]
        self.assertEqual(block["count"], 1, "the probe did not carry the table")

        row = block["requests"][0]
        self.assertEqual(row["lane"], "subagent")
        self.assertEqual(row["state"], "admitted")
        self.assertEqual(row["attempts"], 1)
        self.assertEqual(row["permit_wait_ms"], 3)
        self.assertEqual(len(row["prompt"]), 8, "a label, never a full digest")
        # The figure every concurrency gauge on the board is computed from. It is what this request
        # was actually charged -- its own estimate plus its output clamp, capped by the lane's
        # worst case -- not the lane's worst case, and a hand-written fixture is exactly where that
        # distinction gets lost.
        self.assertGreater(row["estimate"], 0)
        self.assertEqual(row["reservation"], min(SUBAGENT.reservation,
                                                row["estimate"] + SUBAGENT.output_clamp))
        self.assertLess(row["reservation"], SUBAGENT.reservation,
                        "a short request on a wide lane must not be charged the whole window")

        model, missing = model_from_report(report)
        self.assertNotIn("inflight", missing)
        self.assertEqual(model.active_count, 1)
        self.assertFalse(model.idle)
        facts = model.requests[0]
        self.assertEqual(facts.lane, "subagent")
        self.assertEqual(facts.tokens_est, row["estimate"])
        self.assertEqual(facts.permit_wait, 0.003)
        self.assertEqual(facts.key.turn, 1, "the only user message is the first of its history")
        self.assertTrue(facts.key.session, "a row with no group could not be grouped")

        held.released.set()
        self.assertEqual(await asyncio.wait_for(request, 5.0), 200)

    async def test_the_table_empties_when_the_request_finishes(self):
        held = await self.start()
        request = await self.send()
        await asyncio.wait_for(held.arrived.wait(), 5.0)
        held.released.set()
        self.assertEqual(await asyncio.wait_for(request, 5.0), 200)

        report = await self.probe()
        self.assertEqual(report["inflight"]["count"], 0)
        self.assertEqual(report["inflight"]["totals"]["completed"], 1)
        model, _missing = model_from_report(report)
        self.assertTrue(model.idle)

    async def test_generated_tokens_reach_a_rate_on_a_painted_frame(self):
        """The whole throughput path, from a completion the proxy actually served.

        Two probes a real interval apart, folded through the same `apply` the terminal uses. The
        counter is what the proxy publishes, the rate is what the board computes, and the numeral is
        what the operator reads. A fixture can test each seam on its own; only this catches the case
        where every seam is individually right and the names do not line up -- which is exactly
        how the parsers once read a counter vocabulary the proxy had never emitted.
        """
        from ui.app import live
        from ui.glyph.tier import NF_G
        from ui.source.base import Reading

        held = await self.start()
        request = await self.send()
        await asyncio.wait_for(held.arrived.wait(), 5.0)
        before = await self.probe()
        held.released.set()
        self.assertEqual(await asyncio.wait_for(request, 5.0), 200)
        after = await self.probe()

        totals = after["inflight"]["totals"]
        self.assertEqual(totals["output_tokens"], 210, "the proxy did not bank what it served")
        self.assertEqual(totals["output_tokens_unmeasured"], 0,
                         "reported usage was counted as an estimate")
        self.assertEqual(before["inflight"]["totals"]["output_tokens"], 0,
                         "tokens appeared before the attempt finished")

        moments = {"t": 100.0}
        board_live = live.LiveBoard((), clock=lambda: moments["t"])
        board_live.apply(Reading(source="proxy", ok=True, value=before))
        moments["t"] += 2.5
        board_live.apply(Reading(source="proxy", ok=True, value=after))

        samples = board_live.model.samples
        self.assertEqual(len(samples), 2, "the second poll landed inside one plotted column")
        self.assertIsNone(samples[0].tokens_per_second, "no interval had elapsed yet")
        self.assertAlmostEqual(samples[1].tokens_per_second, 210 / 2.5)

        props = board.props_from_model(board_live.model, at=moments["t"])
        self.assertAlmostEqual(props.tok_rate, 84.0)
        out = board.draw_board(320, 96, NF_G, p=props).plain()
        self.assertIn("peak 84.0", out, "the rate never reached the card")
        self.assertNotIn("0 unmeasured", out, "a fully measured session was tagged unmeasured")

    async def test_a_row_survives_to_a_painted_frame_with_its_own_figures(self):
        held = await self.start()
        request = await self.send()
        await asyncio.wait_for(held.arrived.wait(), 5.0)
        report = await self.probe()
        held.released.set()
        await asyncio.wait_for(request, 5.0)

        model, _missing = model_from_report(report)
        rows = board.request_rows(model, at=0.0)
        self.assertEqual(len(rows), 1)
        lane, label, phase, elapsed, carried, fill, rate, _colour = rows[0]
        self.assertEqual(lane, "sub")
        self.assertEqual(phase, "admitted")
        # `ui.units.duration` is the one ladder every elapsed figure on the board uses, and it has
        # no fractional rungs: a request caught inside its own first second reads `<1s` rather than
        # `0s`, because `0s` in an elapsed column reads as a stalled request. Sub-second
        # *measurements* (time to first token) are a different quantity and do not route through it
        # at all.
        self.assertEqual(elapsed, "<1s")
        self.assertEqual(rate, units.BLANK, "nothing has streamed, so there is no rate to claim")
        self.assertEqual(carried, f"{units.compact(model.requests[0].tokens_est)}/55.8k")
        self.assertGreater(fill, 0.0)
        self.assertEqual(label, model.requests[0].key.label())

    async def test_a_failed_table_read_is_reported_and_the_last_rows_are_kept(self):
        """A half-working poll must not turn the board's IN FLIGHT card into a claim of idleness."""
        async def broken(_request):
            raise web.HTTPInternalServerError(text="no")

        app = web.Application()
        app.router.add_get("/healthz", lambda request: web.json_response({"status": "ok"}))
        app.router.add_get("/inflight", broken)
        server = TestServer(app)
        await server.start_server()
        self.addCleanup(server.close)

        report = await self.probe(url=str(server.make_url("")).rstrip("/"))
        self.assertTrue(report["ok"], "the policy half of the poll still succeeded")
        self.assertIn("error", report["inflight"])

        base, _ = model_from_report({"counters": {}, "lanes": {}})
        model, missing = model_from_report(report)
        self.assertIn("inflight", missing)
        self.assertEqual(model.requests, base.requests)


if __name__ == "__main__":
    unittest.main()
