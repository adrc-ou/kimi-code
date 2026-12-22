# Verify the Kimi workspace and connect optional services

Run commands in the **harness checkout** (the directory containing `start.sh`)
unless a step explicitly says to run them inside Kimi or its container.
This guide matches the configured Kimi Code 0.43-era harness, not the older
Python `kimi-cli` command set. No Homebrew installation is needed.

This page covers a running stack. Static and unit validation is the
[Validation section of the README](../README.md#validation), which also states its
`aiohttp` prerequisite — without it the policy-enforcement suite skips rather than
runs, and a green result means nothing about fair-use enforcement.

## 1. Start with the automatic checks

1. Start the stack with `./start.sh`.
2. After Kimi web becomes reachable, the launcher prints a quick service check
   and then runs the full check unattended in the background once the stack has
   settled. Both probe from inside the agent container, so DNS, networking, TLS
   and file permissions match the agent's environment. They differ in one thing:
   the quick pass opens no local MCP server, because Kimi has already started one
   of each and a second copy means a second browser and a second language-server
   index while the container is still coming up. The full pass probes those too,
   and its report replaces the quick one, so every server is checked on every
   launch — the split is about when, not whether.
3. Read every result:

   | Result | Meaning |
   | --- | --- |
   | `PASS` | The named check succeeded. Read the description for its scope. |
   | `SKIP` | Nothing was attempted, so nothing was tested: the MCP server is disabled, or it is a local stdio server and this was the quick pass, which leaves those to the full pass. |
   | `SETUP` | The server runs but needs configuration, such as Serena project activation, or it declares a bearer variable the environment leaves empty and Kimi will not mount it. |
   | `MANUAL` | Authentication must be checked in Kimi, such as an OAuth connection. |
   | `FAIL` | The service failed, timed out, rejected credentials, or returned an unexpected tool/schema response. |

4. The background pass writes its own verdict when it lands:

   ```bash
   cat .local/runtime/<instance>/service-check.log
   python3 -m json.tool .local/runtime/<instance>/service-check.json
   ```

   The JSON report stamps itself with `generated_at`, `mode`, the launch's
   `run_id` and `state` (`pending` or `complete`). It holds one
   `{kind, name, status, detail, repair}` entry per check - plus `why` when nothing
   can be repaired and `targets` when a container can be restarted - together with
   MCP `compatibility` findings, a `counts` summary and the exit verdict. A pending
   report has no verdict and
   must not be read as a pass. Only a completed report from the current launch
   and pass replaces it. It survives the launch
   that produced it; the log, which also carries raw container output, does not.

   Nothing has to be rerun to check a configuration change. The agent's MCP file
   is an immutable staged copy, so an edit only takes effect after a restart, and
   a restart checks the stack again by itself. To probe the running stack again
   by hand, `./shell.sh` opens a container shell and
   `/opt/serena/bin/python /opt/kimi-runtime/tools/check_services.py --full`
   repeats the pass there.

### What the launcher repairs before it speaks

The check stays advisory: no verdict fails or blocks a launch. What is not advisory
is the launcher's own effort. A result whose `repair` is `restart` names compose
services the launcher owns, and it acts on them before saying anything: one
`docker compose restart`, then `docker compose up --detach --wait` so Compose's
own declared healthcheck decides when the service is back rather than a
launcher-side guess, then one more pass. Only what survives that is reported, and
the report is classified rather than counted:

| `repair` | Meaning | Launcher action |
| --- | --- | --- |
| `restart` | A compose service this stack owns | restart once, wait for health, re-check |
| `contract` | What the server publishes no longer matches the reviewed contract in a way a baseline edit cannot fix | none, deliberately: see below |
| `reprobe` | An MCP server Kimi starts inside the agent container | none: no host process owns it |
| `remote` | An MCP server hosted elsewhere | none: an outage or a credential, not local state |
| `operator` | A `SETUP` or `MANUAL` verdict | none: only you can supply the value |
| `none` | No restart action is declared, which includes the agent container itself | none: restarting it ends the session |

Most MCP interface drift never reaches this table, because the launcher absorbs it:
a fingerprint that moved, a tool name the server added, or the first sight of a hosted
server with no reviewed entry is recorded in
`/home/agent/.local/mcp-drift.json`, printed once as an `ABSORB` line, and never
raised again. See [interface drift absorption](mcp-compatibility.md). Absorption
is safe because hosted servers state explicit `enabledTools`, so an added name cannot
reach a session; what the manifest gates is nothing but memory.

What survives into the `contract` class is what no baseline edit can fix: a tool the
configuration names that the server stopped publishing, or an authentication profile
that no longer matches the configuration. It stays a finding because the remedy is
[Reviewing an update](mcp-compatibility.md#reviewing-an-update): read the
changed names, review the interface, update the contract with its review date, run
`python3 scripts/check_mcp_contracts.py`, commit, restart. Restarting the server
would have it publish the same interface again, and refreshing a reviewed contract
from the server's own output is how an upstream change rewrites the tool allowlist
unreviewed. Until then `service-check-exceptions.json` is the way to keep saying
"context7 changed and I know" out of the warning.

A warning is therefore printed only for what self-repair could not finish, in bold
red on a terminal that advertises colour, and every line carries the reason from
the table - which is the point of the message. `!!` prefixes each line so the same
sentence survives `NO_COLOR`, `TERM=dumb`, and a redirected terminal, where the
colour is dropped and the marker is not. Repairs the launcher did make are said in
dim type, never in red: a service that came back is not a demand on your
attention, and a warning that also reports successes stops being believed.

`service-check-exceptions.json` at the repository root is the one way to make a
known gap quiet without muting the check. Each entry names a `service`, an `owner`,
a `reason`, and an `expires` date, in the same shape as
`vulnerability-exceptions.json`. An entry that is expired or missing any field is
not honoured and says so on the terminal, so a suppression cannot outlive its
reason or silence a service by typo. It quiets the message only: the report still
carries the failing verdict, and the launcher still attempts whatever repair it
owns for that name. Editing it takes one restart for both readers, not two: the
agent container holds no bind of the harness root, so what
`tools/check_notice.py` honours is the copy staged into the read-only runtime
assets beside `mcp.json` and `mcp-contracts.json` during assembly.

### What the session is told

A launcher line is scrollback, and a degraded stack in front of an agent that was
never told about it costs a turn of the agent diagnosing somebody else's outage. So
`runtime/config.toml` stages one hook, `UserPromptSubmit`, running
`/opt/kimi-runtime/tools/check_notice.py` inside the agent container against
the container's own `/tmp/service-check.json`. It injects the verdict as context once
per session per verdict -- the signature covers the pass mode and the run id, so the
background pass landing a worse result is said again, and the same result is not said
twice. It names every left problem, including the ones labelled `restart` (the
launcher owns a restart for those) and `accepted` (signed off, with the expiry).
Acceptance is what makes that difference: it quiets the operator's red block, not the
agent's briefing, because an agent that is never told a service is degraded
discovers it by failing.

Two constraints come from Kimi rather than from here, and both are asserted in the
tests. `[[hooks]]` accepts exactly `event`, `matcher`, `command` and `timeout`: any
other field fails the whole configuration file, and the launch would run on defaults
instead of on this stack's models. And hooks are fail-open upstream -- an error or a
timeout in this script is logged and the prompt proceeds -- which is why it is allowed
to sit in front of every message. `hooks` is not a user-owned key, so a hook an
operator adds to `~/.kimi-code/config.toml` is replaced at the next launch; widen
`runtime/config-policy.json` deliberately if owning hooks from inside a session is
wanted instead.

Quick mode checks Kimi web, proxy health, search-adapter health, the local
toolchain (every launcher requirement present on `PATH`, and the Playwright CLI able to start),
authenticated enabled module service probes, and every enabled harness MCP server's
initialization and tool catalog (including configured tool allowlists). It also calls Chrome's
`list_pages` to actually launch Chromium and Serena's `get_current_config` to
detect missing project setup. The Serena check only passes when that response
also reports `Language server status: ready`; a server that initialises but whose
language servers failed to start, or were never initialised, is a `FAIL` rather
than a `PASS`, because every symbol tool is dead in that state. Probes run
concurrently, each bounded to 25 seconds. A probe that never answers within its
budget is retried once, because a container that is still busy starting produces a
timeout no checker can attribute to a service; a probe that answers with a failure
is reported immediately, and a result reached on the retry says so in its detail.

The same discovery response is compared with reviewed hosted MCP contracts:
missing configured tools or changed selected schemas are `FAIL`; changed selected
tool descriptions/behavior metadata or missing baselines require review (`SETUP`).
New tools outside an explicit allowlist are reported without enabling them.
These checks add no discovery round trips. The full pass compares again before
calling approved smoke recipes; a contract needing review suppresses those calls.

Full mode allows 60 seconds per probe and adds a real public web search through
the authenticated search adapter and SearXNG, enabled module functional probes,
and representative read-only MCP calls: Hugging Face file metadata, DeepWiki
repository structure, GitHub identity and Context7 library lookup when enabled.
It does not enable disabled servers. No GPU jobs, model inference, private
repository queries, or arbitrary discovered tools are executed. MCP processes
may create their ordinary local caches/logs; the browser probe uses an isolated
profile, and probe process groups are terminated on completion or timeout.

Each pass exits `0` for successful checks (disabled servers may be skipped), `1`
for a failure, and `2` for setup/manual work without other failures. Startup
records that verdict in the report and keeps the stack running so you can diagnose
it; neither pass can fail a launch. Raw server responses, credentials and stderr
are not printed by the checker, and the report holds only the redacted status
lines. Use Kimi's `/mcp` and the service logs to investigate a failed connection.

**A green check is not proof that every tool and every credential scope works.**
Discovery proves that tools can be loaded; one read-only call proves that path
works. Editing, private data access, symbol queries against a specific project,
model-driven tool selection, OAuth sessions, and approved project/plugin
extensions need the functional checks below. The checker uses the harness MCP
file; it does not merge project overrides or reuse Kimi's OAuth token store.

For contract format, limits, focused discovery and the reviewed update workflow,
see [MCP compatibility at startup](mcp-compatibility.md). Compatibility is a
diagnostic at discovery time, not a permission gate or a promise that a hosted
service cannot change later.

## 2. Understand what runs where

| Component | Where it runs | External service / account | Default |
| --- | --- | --- | --- |
| Kimi web, file/shell tools | Agent container | Inference uses the selected provider via the proxy | On |
| Model policy proxy | Separate local container | The selected provider's credential | On |
| Chrome DevTools MCP | Agent container; launches sandboxed Chromium | No account; browsed sites may require login | On |
| Playwright CLI and skill | Agent container; browser automation | No account; website access is external | Installed; not a separate MCP server |
| Serena MCP | Agent container; code navigation/refactoring and language servers | No hosted account; needs a coding project; its Python language server is built into the image and pinned by `runtime/serena-config.yml`, so nothing is downloaded at activation | On |
| Hugging Face MCP | Hugging Face's servers | Public Hub access; optional HF account/token for authenticated access | When ComfyUI selected; only `hf_fs` exposed |
| DeepWiki MCP | Hosted by Cognition | Public indexed repositories; no account required | On |
| GitHub MCP | Executable in agent container, calling GitHub's API | GitHub account and PAT | On, read-only toolsets configured; anonymous until a token is set |
| Context7 MCP | Hosted by Upstash | No key needed; anonymous calls work at a reduced rate limit. A key raises limits and is the only route to private repositories | On |
| NVIDIA CUDA docs MCP | NVIDIA's servers | NVIDIA Developer sign-in / OAuth | ComfyUI module; off until configured |
| SearXNG | Separate local container | Queries outside search engines; no SearXNG account | On |
| Search adapter | Separate local container | Uses only your SearXNG instance | On |
| ComfyUI, `comfyctl.py`, and its frontend | Native MPS service on Mac; container on CUDA; helper in agent | No account for local execution; individual model downloads may require one | When module selected; REST/WebSocket plus a browsable UI origin |
| Harness skills | Read-only instruction files inside the agent | No account of their own; may direct use of the tools above | Installed |

Remote MCP requests send tool arguments to their provider. Local execution does
not imply offline operation: GitHub MCP calls GitHub, browsers visit websites,
and SearXNG sends queries to search engines.

SearXNG is a **metasearch engine**: it asks multiple search engines for results and
combines them; it does not maintain a complete web index itself. In this harness:

```text
Kimi web-search tool → local authenticated search adapter → local SearXNG
                                                        → external search engines
```

The adapter converts SearXNG's JSON into the format Kimi expects. Its generated
bearer token is separate from `SEARXNG_SECRET`.

`SEARXNG_SECRET` is the local application's cryptographic secret key, used for
signing/protecting application data. **Do not register it anywhere.** Keep the
value you already generated; it is not a search-provider API key. SearXNG's
[`server.secret_key` documentation](https://docs.searxng.org/admin/settings/settings_server.html)
describes how `SEARXNG_SECRET` supplies that setting. The service is not published
on a host port in this harness. Upstream engines can still throttle requests or
return CAPTCHAs; a healthy container cannot rule that out.

The quick search check tests adapter readiness; the full check requires results
from an authenticated query, and that query is a fixed fixture, never text from a
session. A failing individual engine does not imply an outage when other engines
still supply results. Tor-only Ahmia and Torch are excluded because the harness
has no Tor proxy, and the keyless `brave`, `brave.images`, `brave.videos` and
`brave.news` engines are excluded because they scrape the `search.brave.com` web
page instead of calling an API, which Brave refuses; that refusal is otherwise one
`HTTP Request failed` warning every launch. The key-based `braveapi` engine needs
a Brave Search API key and disables itself while that key is empty. The adapter
supplies the socket client's IP to SearXNG, and `searxng/limiter.toml` trusts
private Docker proxy addresses and loopback for that header; inbound caller
forwarding headers are never reused.

## 3. Configure credentials

Stop the stack before changing `.env` or core or module `runtime/mcp.json`, then restart it.
Do not paste credentials into chat, tracked JSON, shell command arguments, or a
project MCP file. The credential variables below are forwarded to the agent by
Compose; declaring a variable in `.env` alone does not otherwise make it available
inside a container. Core `compose.yaml` forwards two of them,
`GITHUB_PERSONAL_ACCESS_TOKEN` and `CONTEXT7_API_KEY`. `HF_TOKEN` is a third and is
different: it is forwarded only by the ComfyUI module overlays, because the Hugging
Face MCP entry lives in that module, so it reaches the container only while the
module is selected.

### GitHub MCP: repository, issue and PR tools

1. Sign into GitHub. Open **Settings → Developer settings → Personal access
   tokens → Fine-grained tokens → Generate new token**.
2. Name it for this harness and choose an expiration date.
3. Choose the resource owner and **Only select repositories** for private
   repositories you need. For public-only access, use public repository access.
4. For selected repositories, grant **Contents: Read-only**, **Issues: Read-only**,
   and **Pull requests: Read-only**. Metadata is included automatically. Do not
   grant write or administration permissions for this read-only configuration.
5. If the organization requires approval, wait until the token is approved.
6. Copy the token once into `GITHUB_PERSONAL_ACCESS_TOKEN` in your local `.env`.
7. `github.enabled` already ships `true`, so there is nothing to switch on; set it to `false` to
   take the server out of the launch. Keep `--read-only` and the limited toolsets.
8. Restart, which runs the full check by itself; its `get_me` call is what
   verifies authentication. Then ask
   Kimi to read a known file, list issues, and list PRs in each selected repository.
   Identity success alone does not validate repository permissions.

See [GitHub's PAT instructions](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens).
Organizations may restrict token access; a 403 or an unexpected 404 can mean
missing scope, pending approval, or an inaccessible repository.

### GitHub releases: downloading Kimi metadata

`GITHUB_RELEASES_TOKEN` is a **different, host-side credential** used by the
version selector for public release metadata/checksum downloads. It does not
enable GitHub MCP and is not forwarded to the agent.

Leave it empty if version selection works. If GitHub's anonymous API rate limit
blocks setup, create a second fine-grained token using the same settings page,
with public repository access and no additional private-repository permissions.
Put it in `GITHUB_RELEASES_TOKEN`, then rerun `./start.sh` and confirm the release
menus load. The checker inside the agent cannot validate this host-only token.
GitHub documents [public release access and token permissions](https://docs.github.com/en/rest/releases/releases#list-releases).

### Hugging Face

Public metadata checks work without an account in the tested configuration.
For authenticated access:

1. Create/sign into a [Hugging Face account](https://huggingface.co/join).
2. Open [MCP settings](https://huggingface.co/settings/mcp) and review enabled tools.
3. Create a read-only or suitably restricted token under
   [Access Tokens](https://huggingface.co/settings/tokens).
4. Set `HF_TOKEN` in `.env`. The harness MCP entry uses
   `bearerTokenEnvVar: "HF_TOKEN"`; keep `enabledTools: ["hf_fs"]`.
5. Restart, which runs the full check by itself. Then test any specific private/gated
   repository you need in Kimi. Gated models also require accepting the model's
   access terms; a token alone does not grant access.

Do not enable paid Jobs or community Space execution just to run this test.
See [Hugging Face's MCP guide](https://huggingface.co/docs/hub/agents-mcp).

The same variable serves a second consumer when a local model is installed:
`tools/local_llm.py` sends it to `huggingface.co` to fetch a pinned weight set.
That path needs no MCP approval and no extra scope - a read-only token is enough,
and it is never sent anywhere else, including to a mirror configured through a
lock file's `base`.

### DeepWiki

No registration or token is required for the configured public endpoint.
It is already enabled. The full check reads the structure of `python/cpython`.
The allowlist uses the live catalog's `read_wiki_structure`, `read_wiki_contents`
and `ask_wiki_question` names. A missing configured tool fails discovery with
its name in the check result; do not remove the allowlist to bypass that failure.
For your own target, ask Kimi to read its wiki structure; a repository that has
not been indexed may need indexing on [DeepWiki](https://deepwiki.com/).
Private Devin access is a different service and is not configured here.
[DeepWiki MCP documentation](https://docs.devin.ai/work-with-devin/deepwiki-mcp).

### Context7

No credential is required. Upstash documents anonymous basic usage on the same remote
endpoint this harness uses, and the core `context7` entry carries no `bearerTokenEnvVar`,
so a fresh launch gets both Context7 tools with nothing to configure. Anonymous calls
land in a reduced shared rate limit that Context7 does not size in its own documentation,
and that is the only thing a key changes: a free key raises the allowance to 1,000 calls
per month, and private repositories need a paid plan.

To authenticate anyway:

1. Sign in at the [Context7 dashboard](https://context7.com/dashboard) and create an API key.
2. Set `CONTEXT7_API_KEY` in `.env`.
3. Add `"bearerTokenEnvVar": "CONTEXT7_API_KEY"` to the `context7` entry in core or module
   `runtime/mcp.json`, then restart. Naming the variable is what sends it as a bearer token,
   and it is also what makes Kimi require a non-empty value. With the variable declared and
   empty, the server fails closed and contributes no tools at all, which is why the keyless
   default omits the line instead of leaving it blank.
4. Ask Kimi to resolve a library and query its documentation. The automatic test covers
   resolution; test `query-docs` separately with the returned library ID.

The quick check reports `SETUP`, not `PASS`, for any hosted server that declares a
bearer variable the environment leaves empty. (A local server is `SKIP`ped by the
quick pass entirely, and the full pass is the one that reports its `SETUP`.) So the
keyless default cannot regress into an unmounted server
without saying so.

No local `npx` installation is needed. See [Context7's official setup](https://github.com/upstash/context7#installation).

### NVIDIA CUDA documentation

1. Create/sign into an [NVIDIA Developer account](https://developer.nvidia.com/).
2. Set `nvidia-cuda-docs.enabled` to `true` in `modules/comfyui/runtime/mcp.json`, then restart.
3. In Kimi's MCP controls, authenticate this server. In the interactive Kimi TUI,
   use `/mcp-config login nvidia-cuda-docs` and follow the browser authorization
   flow. Use `./shell.sh`, then `kimi`, to open the TUI if needed.
4. Check `/mcp` in a fresh session and ask for CUDA documentation with a source link.

Once the server is enabled, the service check reports it as `MANUAL`: its independent MCP
client does not read or copy Kimi's OAuth token store. If browser callback handling
fails across Docker, use the web UI's MCP authentication controls and inspect the
reported flow error; do not put OAuth tokens in tracked JSON or open arbitrary ports
as a workaround.
There is no `NVIDIA_API_KEY` variable wired into this project.
[NVIDIA's connection instructions](https://developer.nvidia.com/nsight-ai) require
Developer sign-in; [Kimi's MCP guide](https://moonshotai.github.io/kimi-code/en/customization/mcp)
documents OAuth login and configuration.

### Model provider access

Each model definition may name a `key_env` variable holding a key for that model alone;
the `[[credential]]` it points at in the provider definition supplies the provider-scoped
fallback variable (`QWEN3_API_KEY` then `NRP_API_KEY` for the shipped model) and a
`key_url` where the administrator issues it. To list the names a checkout defines, run
`grep -rn '^key_env = ' models` and `grep -rn '^env = ' providers`. The value stays in the
model-proxy container; confirm the approved endpoint and model entitlement with that
administrator, because this harness cannot create an institutional account for you.

The proxy enforces whatever rules the selected providers publish, resolved at
launch into one plan — see
[the definition contract](models-providers.md). NRP publishes four terms and the
proxy enforces all four with three mechanisms: a per-minute output-token
allowance per API token *and* model (the only term the gateway meters itself,
with HTTP 429 — input tokens do not count, and NRP counts fixed calendar minutes
while this ledger books a rolling minute in advance, which is stricter); one
concurrent request once a request uses at least the policy's fraction of the
model context; and otherwise a bounded number of concurrent requests — NRP's own
table, which the gateway does not enforce at all — whose combined context stays
inside that fraction, on the same counter as the rule above it. Nothing about
those numbers is baked into the proxy: each lane's reservation is its input cap
plus its output clamp from the resolved plan, revalidated against the rendered
Kimi configuration the launcher staged for this run on every refresh.

The operator's view of that is the launch report, which condenses the whole plan
to one line — at the shipped definitions:

```
policy enforced (3 lanes; 5 subagent permits; context budget 332500; rate 1 counter(s))
```

A bare `HTTP ready`, or a FAIL on that line, means the proxy has stopped verifying
policy rather than merely being slow. Nothing else about the enforcement is
visible from the web UI, and that is deliberate: a request that has to wait for a
permit waits, and the only thing the user sees is that the turn took longer. The
per-lane numbers behind that line are for whoever maintains the harness, not for
the operator, and they are read from the proxy's own health endpoint — an
internal diagnostic, reachable only from inside the container network:

```bash
./shell.sh
curl -s http://model-proxy:8080/healthz | python3 -m json.tool
```

Expect `policy_enforced: true`; `agent_lane`, the lane the main agent was launched
on and the one whose alias Kimi's `default_model` must carry; `subagent_limit`;
`providers` and `credentials` for the selection; then per lane its alias, model,
endpoint, credential, context window, input cap, output clamp, computed
worst-case reservation, whether a reservation that large would run alone, and
the counter ids it holds. `counters` reports each context gate's `context_budget`
against its provider threshold, and `rates` each rolling ledger's `capacity` and
`unit`. A `/long` request that came in small is admitted beside other traffic
even though `exclusive` says true for that lane, because that field is the lane
worst case and the gate prices the live request.

For a turn that never returns, inspect `/healthz`'s `recovery` section as well as the gate
counters. It lists random recovery IDs, failures, next eligible attempts and last completion
times; upstream degradation does not make policy enforcement unhealthy. The full history is in
`.local/runtime/<instance>/proxy-log/model-proxy.log`, one record per
event, each carrying the `rid=` that groups one client request's lines together and keeps them
separate from every other session sharing the same proxy:

```bash
grep 'rid=9f2c1a77' .local/runtime/<instance>/proxy-log/model-proxy.log
```

`status=` on an `upstream_rejected` record says what the endpoint answered, and the `headers=`
field beside it says whether the endpoint's own quota headers came with that answer — their
absence is how a rejection that did not come from the provider's limiter is told apart from
one that did. `hop=` answers the same question positively rather than by absence: it carries the
responding software's own `server` and `content-type`, and an origin behind a load balancer is
answered *as the balancer* when the balancer generated the reply, which is what identifies an
HTML error page as the provider's edge rather than the provider's application. A refusal that
came from an intermediary's clock rather than from the application is named
`failure=gateway_timeout` rather than `upstream_error`, and `/healthz` tallies it as
`stats.gateway_timeouts`, because those attempts all completed on a retry and so go unreported by
every other number here. `request_failed` repeats `hop=` with the split of the wall clock —
`admission_ms` is how long our own gate held the request, `header_ms` how long the endpoint took
to answer — and holds the upstream's body back to the file, since an edge's error page is the
same text every attempt. Read `header_ms` across records before believing any single one: values
piled on one floor are a fixed timer being met, and only a scattered set is congestion. A `request_received` with no `upstream_dispatch` after it means the request is
parked at an admission or recovery gate; a `upstream_dispatch` with nothing after it means the endpoint has not
answered yet. An image-heavy session is checked differently, because its failure is invisible in
tokens. `images_evicted` is on the live event list, so the launch terminal prints a line for every
request that carried an image at all, whether or not it shed one, and the pair `pending`/`seen`
says which of the two silences you are looking at: `seen=3 pending=3 images=0` is a body whose
attachments are all newer than the last assistant turn, which is normal, while
`seen=3 pending=0 images=0` is a rule that is not firing, which is not. `forced` counts the
rewrites that came from the size backstop rather than from that rule. The same figures are
cumulative on `/healthz` (`images_seen`, `images_pending`, `images_evicted`, `images_forced`,
`image_bytes_freed`) beside the `image_eviction` block that says what is configured. If
`images_evicted` stays at zero while a session carries attachments, either eviction is off or
every image is still unseen by a later turn, and `image_eviction.enabled` on `/healthz` is what
tells those apart. When it reads false, the launch
answer is why, not `.env`: the screen's remembered answer outranks a `MODEL_PROXY_IMAGE_EVICTION`
declaration, and only a launch nobody was asked about takes the declaration — the screen names the
source it opened on, and `${HARNESS_RUNTIME_DIR}/image-eviction.json` keeps the answer it settled
on. If it climbs but requests still fail, the body was never the
problem and the `status=` on the refusals is where to look next.

`client_cancelled` says the turn gave up while the proxy was still retrying,
which is what a retry horizon longer than the client's timeout looks like. Once a loop has
failed the same generation several times, `failed-<recovery-id>.txt` beside the log holds the
request whole. The recovery ID persists across reconnects while its bounded tracking entry
exists; use `recovery=<id>` to follow it across different `rid=` values. Permanent rejections
enter `action_required` and stop redispatching the unchanged request — for an interval, not for
good. The first attempt after `MODEL_PROXY_PERMANENT_PROBE_SECONDS` goes through and asks the
provider again, the interval doubles toward `MODEL_PROXY_PERMANENT_PROBE_MAX_SECONDS`, and a probe
that answers clears the entry while one that is refused again widens the wait; setting the first
knob to 0 restores a latch that only a changed request, credential, plan, or restart can break.
`next_probe_seconds` on `/healthz` counts that interval down and `recovery_probe` names every look,
which is how to tell a latch holding a retry storm against a real refusal from a session that has
lost the endpoint. The refusal also answers with `Retry-After` for a client that reads it. Permanent
rejections do not stop Kimi's own infinite retry loop, so the terminal and health record name the
required intervention.

`roles_normalized` means a client placed a `system` message after the conversation had already
started, which the upstream refuses outright for the entire request, and the proxy demoted it to
a `user` turn in place so the turn could proceed. Text and position are preserved and only the
role label moves. Read the line as a client defect report rather than a provider one: the
malformed array comes from whatever built that request, and every later request that rebuilds it
from the same state would have died identically. A session wedged on one step while repeating an
identical 400 refusal, with every other session on the endpoint healthy, is the shape this catches.

The same plan is composed into the two prompt documents, so what Kimi was told is
readable without a container shell: the staged copies are
`.local/runtime/<instance>/SYSTEM.md` and `.../AGENTS.md` on the host, and
`/home/agent/.kimi-code/SYSTEM.md` and `.../AGENTS.md` inside the sandbox. Check
that the numbers there match the health report above; both come from the one plan, so a
mismatch means a stale launch. The launch panel can switch any add-on off and can put either
document on `on` or `off`, so a missing section is a setting rather than a fault —
the proxy still enforces the plan, and `./prompts.sh --show` prints both halves of
what the next unattended launch will compose: the two documents with their state,
and the nine add-ons with theirs.

With the shipped definitions the model advertises 1,000,000 tokens, which is what
the two fraction rules are measured against, and the harness slices that one model
into three lanes of its own choosing — 262,144, 1,000,000 and 66,500 — because the
window a request may grow to is a policy decision about how much of the allowance it
may hold, not a fact the provider imposes on a single request. Each lane also has
a *worst-case* reservation — primary 262,144, long 965,536, subagent 66,500 — which is
what a permit costs when nothing has been measured. Actual permits are priced from the
request's own estimated input plus that lane's output clamp, capped at the lane worst
case, so exclusivity and budget admission follow the size of the request in front of the
proxy rather than the size of the route it arrived on. A `/long` request that stays small
overlaps with other traffic; one priced at or above the 350,000-token exclusivity
threshold runs alone and holds every other lane in queue for its duration. No lane is
alone by construction. A primary request plus one subagent reservation does fit the
aggregate 332,500-token budget, which is what the 95% safety margin buys; a primary
request plus the full five-subagent fan-out does not, so the proxy queues the overflow
rather than refusing it. Startup feasibility, by contrast, is still proved against the
static worst case — a lane that could never be admitted at full size is a policy error,
not a runtime surprise. That is the intended shape, not a fault.

Drift fails closed. If the mounted configuration stops describing lanes the
proxy can admit — a `[secondary_model]` pin naming a lane other than the
subagent lane, the retired `force` key reappearing in that table, an input
allowance that cannot fit its own window plus the output clamp, or a reservation
that could never be admitted — `/healthz` returns 503 and chat requests get 503
with `Retry-After` instead of unmeasured traffic. This is the harness refusing to
serve, not a state an operator is expected to detect: what a user sees is an
error on the next message. The check below is for whoever changed a definition
and wants the refusal proven once from the host, with the stack still running:

```bash
rendered=$(sed -n "s/^KIMI_RENDERED_CONFIG=//p" .local/runtime/*/runtime.env | tr -d "'")
sed -i '/^\[secondary_model\]/a force = true' "$rendered"
docker compose exec -T kimi-agent curl -s -o /dev/null -w '%{http_code}\n' \
  http://model-proxy:8080/healthz    # must print 503
```

The same refusal follows from repointing that table's `default_model` at another
lane's alias, and the table is regenerated on the next launch either way, so a
run that trips this check costs a restart and nothing else.

Then stop the stack, run `./start.sh` to re-render, and confirm the code is 200
again. Never edit the rendered file as a way to change policy: it is
regenerated from `./models` and `./providers`, and the initializer re-stamps the
agent's copy at every launch.

A proxy health check validates its local policy/configuration, not upstream
credential validity. Send one short prompt in Kimi and confirm a response.
Do not test by bypassing the proxy or launching extra concurrent model sessions.

## 4. Verify tools through Kimi, not just the transport

Open a **fresh Kimi session** after configuration changes. Run `/mcp` and compare
its enabled servers/tools with core or module `runtime/mcp.json`. Project MCP entries override
same-named user entries, so the launcher's check may differ from that
session. `/mcp-config` edits to the harness MCP declaration do not persist: the
agent's copy is an immutable staged file, so configure servers on the host and
restart. Section 5 shows how to confirm settings persistence.

Use these tasks one at a time and inspect the actual tool-call cards and results.
An assistant's unsupported statement that a tool works is not evidence.

| Test request to Kimi | What confirms success |
| --- | --- |
| “Create a temporary verification directory, write a small Python function, read it back, grep its name, and run it with Bash.” | Actual write/read/search/shell calls and expected output. Keep the fixture until Serena testing is complete. |
| “Use Chrome DevTools to open `about:blank`, evaluate `1 + 1`, take a screenshot, and close the test page.” | Browser calls return 2 and a viewable screenshot. No logged-in site is necessary. |
| “Use the Playwright CLI skill to open `about:blank`, take a snapshot and screenshot, then close its test browser.” | CLI works independently of Chrome MCP and produces the requested artifacts. |
| “Activate my coding project with Serena, list its files, show the symbols in the verification file, and find references to the test function.” | Correct project path and actual symbol/reference results, not just text search. |
| “Use Hugging Face `hf_fs` to stat and read `hf://models/openai-community/gpt2/README.md`.” | Metadata and model-card text from the public repo. No model weights need downloading. |
| “Use DeepWiki to list `python/cpython` wiki structure, read a relevant page, and answer a small question using `ask_wiki_question`.” | All three allowed tools return useful content. |
| “Use GitHub MCP to identify my account, read a known repository file, and list issues and PRs.” | Identity plus each required repository permission succeeds. |
| “Use Context7 to resolve a library and query its docs.” | Both tools succeed with a valid returned library ID. |
| “Use NVIDIA CUDA docs to find the documentation for `cudaMalloc`.” | A real documentation tool call succeeds after OAuth. |
| “Use web search to find Python's official documentation, then fetch the result.” | Search produces links and the fetch tool retrieves page content. |

Serena's current `--project-from-cwd` setting discovers `.git` or
`.serena/project.yml`. A fresh workspace with only state/data folders is not
automatically a code project. Activate the actual repository you intend to edit
(for example a custom-node repository), rather than initializing Git over model
storage merely to silence the check. Activation/onboarding may create project
metadata; it will not download a language server for Python, because the image
already builds the pinned `pyright-langserver` and `runtime/serena-config.yml`
names it through `ls_specific_settings`. That file is where Serena's global
settings are changed: the initializer re-stages it at every launch, and a
project's `.serena/project.yml` cannot redirect a language server because the
workspace is deliberately untrusted. Confirm the language backend works using
real symbol queries. A separately activated project in a session is not
necessarily the next check's default project.

For write/refactoring tools, use only a disposable source fixture: rename its
function, verify references still run, then undo the edit. For Serena memory
tools, create/read/delete a test-only memory. Do not mass-invoke every advertised
tool: tools that delete files, open external sessions, or execute code need
individual test inputs and expected results.

## 5. Verify settings persistence and mount hygiene

Kimi's settings live in a writable named volume that a root-only initializer
prepares before the agent starts. Check both halves after any change to
`compose.yaml`, `container/initialize-agent-state.py`,
`tools/kimi_config_merge.py`, or `runtime/config*.toml`.

1. In the Kimi web UI, change a user-owned setting (thinking, telemetry,
   background tasks, or experimental). The save must succeed. Open a
   second terminal and confirm it landed in the volume:

   ```bash
   ./shell.sh
   cat /home/agent/.kimi-code/config.toml
   ```

2. Stop and restart the stack, then confirm the value survived and that policy
   keys were re-pinned from the rendered baseline. Provider base URLs, API keys,
   internal proxy tokens, model context ceilings, the default model, and the
   forced subagent model must still match the plan even if you edited them
   in-session — Kimi's own `/model` and `/secondary-model` commands can change
   the live file, and there is no documented way to remove that surface, which is
   why the launch-time choice is re-stamped rather than merely written once.
   `[subagent]` and `[swarm]` are policy keys too: both must come back with
   `timeout_ms = 0`, which is what keeps subagent wall-clock unlimited even
   though the UI can rewrite the file.
3. Confirm the staged operator files are protected and the settings file is
   not. Still in `./shell.sh`:

   ```bash
   lsattr /home/agent/.kimi-code/AGENTS.md /home/agent/.kimi-code/SYSTEM.md \
     /home/agent/.kimi-code/mcp.json
   stat -c '%a %U:%G %n' /opt/kimi-runtime /opt/kimi-runtime/skills \
     /home/agent/.kimi-code/agents
   ```

   The three files must show the `i` flag and be mode `440`; the staged volume
   directories must be mode `550`. Both must be owned by `root` with the agent's
   primary group as the reader, which is what keeps them readable while the agent
   cannot write them. Then check both directions of the boundary:

   ```bash
   echo probe >> /home/agent/.kimi-code/AGENTS.md && echo UNPROTECTED
   rm -f /home/agent/.kimi-code/mcp.json && echo UNPROTECTED
   touch /opt/kimi-runtime/skills/probe && echo UNPROTECTED
   chattr -i /home/agent/.kimi-code/AGENTS.md && echo UNPROTECTED
   python3 -c 'import os,pathlib;p=pathlib.Path("/home/agent/.kimi-code/config.toml");t=p.with_suffix(".toml.probe");t.write_bytes(p.read_bytes());os.replace(t,p)'
   ```

   Every `UNPROTECTED` line must be absent, the rename above (the exact mechanism
   the settings UI uses) must succeed, and ordinary file tools in `/workspace`
   must keep working. `container/Dockerfile` never installs `chattr` (the initializer
   talks to the kernel through `fcntl.ioctl` instead), so the binary is only here through the
   base image and could disappear on a rebase; it cannot work at all without
   `LINUX_IMMUTABLE`.
4. Check what the agent can see of the host. Still inside `./shell.sh`:

   ```bash
   awk '$4 != "/" && $4 !~ /^\/(bus|fs|irq|null|zero|sys|proc|sysrq-trigger|dev)/ {
     print $4 " -> " $5 }' /proc/self/mountinfo | sort -u
   ```

   Expected entries are the `/workspace` bind, the `/docker/volumes/...` named
   volumes, Docker's own `/etc/host*`, `/etc/resolv.conf` and `docker-init`
   files, and the read-only subpaths of the `approved-extensions` named volume.
   No host `extension-snapshot` path, individual
   harness file, generated configuration, or `.local/runtime` secret filename
   may appear. The workspace path itself cannot be hidden; use one whose name is
   not sensitive.
5. A settings save that fails with `storage write failed: unrecognized I/O
   error` means the Kimi home is not a writable volume, or the initializer
   declined to start because the volume filesystem does not honour ext4
   immutable flags. Read the `agent-state-init` service log; it fails closed
   with the path and ioctl that were rejected rather than starting an
   unprotected agent.
6. Confirm the selected prompt documents and the enabled add-on blocks reached the
   model rather than only the volume. The staged files are the input; what Kimi
   actually sent is recorded in the session's `profile.bind` record. Inside
   `./shell.sh`, after at least one turn of a new session:

   ```bash
   python3 - <<'PY'
   import json, pathlib
   root = pathlib.Path("/workspace")
   own = (root / "SYSTEM.md").read_text() if (root / "SYSTEM.md").is_file() else None
   staged = pathlib.Path("/home/agent/.kimi-code/SYSTEM.md")
   contract = pathlib.Path("/home/agent/.kimi-code/AGENTS.md")
   prompt = staged.read_text() if staged.is_file() else ""
   body = contract.read_text() if contract.is_file() else ""
   logs = sorted(pathlib.Path("/home/agent/.kimi-code/sessions").glob(
       "*/*/agents/main/wire.jsonl"), key=lambda p: p.stat().st_mtime)
   for line in logs[-1].open():
       record = json.loads(line)
       if record.get("type") == "profile.bind":
           sent = record["systemPrompt"]
           lines = (own or "").strip().splitlines()
           last = lines[-1].lstrip("# ").strip() if lines else ""
           print("operator SYSTEM.md present:", own is not None)
           print("staged prompt starts with the prompt file:",
                 not (own or "").strip() or prompt.startswith(own.strip("\n")))
           print("amending:", "${base_prompt}" in prompt)
           print("built-in prompt kept:", sent.startswith("You are "))
           print("placeholder consumed:", "${base_prompt}" not in sent)
           print("prompt file kept:", not last or last in sent)
           print("lane table in prompt:", "Model runtime envelope" in sent)
           print("parallel work in prompt:", "## Parallel work" in sent)
           print("usage limits in contract:", "Model usage limits" in body)
           break
   PY
   ```

   The last four lines are the panel's main-audience blocks for the prompt and the
   contract's lane-audience block, so they track the selection rather than a fixed
   expectation: an operator who switches a block off on the launch panel should see
   that line read `False` and nothing else change. With `SYSTEM.md` absent and
   everything left enabled, expect `operator SYSTEM.md present` `False`, then
   `amending`, `built-in prompt kept`, `placeholder consumed`, `lane table in
   prompt`, `parallel work in prompt`, and `usage limits in contract` all `True`. A
   `False` on `built-in prompt kept` while `amending` is `True` is a bug: Kimi
   substitutes every occurrence of the placeholder, so a second one in prose brings
   the built-in prompt in twice.

   A `SYSTEM.md` with no `${base_prompt}` is a supported replacement, not a
   misconfiguration, and `amending` reads `False` for it. Then `built-in prompt
   kept` is expected to read `False` as well, and that is the point — nothing
   supplies the working directory, the applicable `AGENTS.md` files, the skills
   listing, or the plugin sections unless the prompt names those variables
   itself. The generated blocks are the exception: they are composed after your
   text either way, and only switching them off on the panel removes them. Check
   for the rest by reading the recorded `sent` prompt before you accept a
   replacement prompt as working.

   An empty `SYSTEM.md` is a decision, not a missing file: the prompt file
   contributes nothing, and the staged prompt is then exactly the enabled blocks.
   With every block off there is nothing left to say, and since Kimi Code discards
   a prompt that is blank once trimmed, the staged file is a lone period and the
   recorded prompt is that period — `built-in prompt kept` reads `False`, which is
   what a tabula rasa looks like from here. Only an absent `SYSTEM.md` stages
   nothing at all, and that is the case where Kimi supplies its own prompt. Note
   that `usage limits in contract` can still read `True` beside it: the all-lane
   contract is a separate document with its own tier-one file, `CONTEXT.md`, and an
   emptied `SYSTEM.md` says nothing about that one.

   The context step is the operator-visible surface for both documents, and it is
   one screen of the fullscreen modal the whole launch shares: ↑/↓ focus a row,
   `Space` cycles the row under focus, `Enter` accepts the step, `Backspace` returns
   to the previous step, `Ctrl-R` resets the visible choices, and `?` opens the full
   key reference. The footer prints only the keys this step answers, so there is
   nothing to guess. Every row — a document, an add-on, a file on disk — spells its
   answer in the same mark column: `[x]` and `[ ]` are switches you hold, and `-x-`
   and `- -` are the same facts about a row no key here moves. The two documents open
   on a third answer as well, `auto`, which is why the status line under the map
   spells the focused row's state out in words rather than leaving it to the glyph.
   A block whose file is present but empty opens off, which is
   that emptiness being honoured, and moving it on is what makes the check above
   behave as though the file were absent. Neither move edits `SYSTEM.md` or
   `CONTEXT.md`, and the answer is written to `prompt-context.json` only when the
   step is accepted, so a launch you cancel with `Ctrl-C` leaves nothing behind to
   undo.

   Two properties of that modal are worth checking after any change to the flow, and
   both are visible without instrumenting anything. The window never closes between
   steps: `less` the raw transcript of a launch run on a pty and you should find
   exactly one enter and one leave for the whole interactive run, no matter how many
   screens it answered. And the rail total is forecast once, so every screen reads
   `1 of M` through `M of M` and a skipped step is never enumerated. The one honest
   exception is a total that drops by one *after* you make it drop: untick every
   module and the per-module version menu really does vanish. A total that moves for
   any other reason means the forecaster stopped reusing a real predicate and guessed
   instead.
   Everything the launch would have printed while the window held the terminal waits
   in `launch-notes.log` under the instance runtime directory, and the check that it
   arrived is simply that those lines appear after the `leave`, in order, on the
   normal screen.

## 6. Optional module verification

For an enabled ComfyUI module, run the hardware-appropriate acceptance script:

```bash
bash modules/comfyui/tests/acceptance.sh mps    # Apple Silicon
# or: bash modules/comfyui/tests/acceptance.sh cuda
```

This uploads a tiny fixture, executes an `EmptyImage → SaveImage` workflow,
waits for completion, downloads the result into
`comfyui/output/acceptance-download`, and checks network/credential isolation
and read-only extension mounts. It requires no downloaded model weights.
It does write test input/output files, unlike the routine service probes.
Inspect the resulting 64×64 image. This validates workflow execution and file
transfer, but not a particular model's numerical correctness or performance.
Run one small known workflow for each model/custom-node combination you depend on.

Host-approved project agents, skills and MCP declarations need
`./extensions.sh list` and `./extensions.sh approve` after content changes.
Restart afterward. Skills are instructions, not independently listening servers;
verify a representative task using each skill you depend on. Extra project/plugin
MCP servers need their own equivalent connection, read and disposable-write tests.

## 7. Verify a model served locally

Nothing in section 1 proves this path, because it runs on the host: the engine is
outside every container, and the capability that gates it is absent on any machine
that is not an arm64 Mac. Do these on the Mac itself, once per model.

1. **Confirm the host was measured, not assumed.** `./start.sh` prints one line
   before the questions:
   `Host: Darwin/arm64 memory=251GiB free_disk=…GiB accelerators=metal`. If it
   says `accelerators=none`, the local provider will not appear, and that is the
   correct answer rather than a fault to work around. `python3 tools/host_caps.py
   probe` prints the same measurement as JSON.
2. **Check what the picker is allowed to offer.**
   `python3 tools/local_llm.py status` prints `Ready` or `Not Installed` per
   local model, and that string is exactly what the `Ready?` column will show.
   On a 32 GB Mac the 27B should be listed and Flash-Next should not appear at
   all - `models/local_mps/qwen3_8_flash_next/model.toml` gates it at 160 GiB.
3. **Prove the pin, before trusting a download.** The lock is the claim; the hub
   is the witness:
   `curl -s "https://huggingface.co/api/models/<repo>/paths-info/<revision>" -H 'content-type: application/json' -d '{"paths":["<file>"]}'`
   The `lfs.oid` returned must equal the lock's `sha256` and the `size` must match
   too. Do this whenever a lock is edited; `scripts/check_locks.py` checks the
   shape, and only this check catches a mistyped digest that would otherwise waste
   a hundred gigabytes.
4. **Install on purpose, not by accident.** `python3 tools/local_llm.py install
   <provider>/<model>` fetches, digests, and writes `weights/install.json`.
   Interrupting it is a test in itself: re-running must resume from the `.part`
   rather than restart, and deleting a shard's last megabyte must produce a
   refetch rather than a `Ready`. Then run it again and confirm it asks for
   nothing.
5. **Start the engine and check what it answers.** With a plan resolved
   (`models.py resolve`), `python3 tools/local_llm.py serve <provider>/<model>`
   holds the foreground and prints the port, context and slot count it derived
   from the plan. From another shell, `python3 tools/local_llm.py check
   <provider>/<model>` should report `Ready, engine listening`, and
   `curl -s -H "Authorization: Bearer $(cat .local/runtime/<instance>/credentials/local_mps__default)" http://127.0.0.1:<port>/v1/models`
   must list the wire name from `model.toml` - that name is what the proxy rewrites
   every request to, so a mismatch means the alias flag did not take.
6. **Confirm the policy actually narrowed.** Launch and read
   `.local/runtime/<instance>/model-policy.json`: the local lane's `base_url`
   should carry the model's own port, `limits.subagent_concurrency` should be the
   provider's concurrency rule rather than the 5 a cloud pool supports, and
   `GET http://127.0.0.1:8080/healthz` from the launcher should show the local
   lane's endpoint with no shared context budget beside it.
7. **Exercise the two ways one model can be served at once.** Choose
   `Qwen3.8-Flash-Next` from NRP as the main model and the same label from
   `Local (MPS)` as the subagent. Kimi's `/model` list must then show the provider
   in each display name - without it the two rows are indistinguishable - and the
   proxy's health output must show the two lanes on different origins.
8. **Prove the background install does not block.** Select a `Not Installed`
   model and let the launch continue; the questions must end on schedule, the
   launch must print where the download is being logged, and the lane must go
   live within that session rather than after a restart. Ask the agent something
   before it finishes: a refused request with the installer's log named is the
   correct behaviour, a silent reroute to another provider is not.

The weight tree is invisible to git by construction, and worth confirming on a
machine that has one: `git status --porcelain` must say nothing about
`models/*/*/weights/`, and `git check-ignore -q models/<provider>/<id>/weights/x.gguf`
must exit 0 while the same command on `weights.lock.json` exits 1.

## Completion checklist

- Every expected enabled server appears in a fresh Kimi `/mcp` view.
- A UI settings change saved without an error and survived a restart, and the
  agent's mount table contains no harness host paths; its sole host bind is the workspace,
  and approved extensions appear as read-only named-volume subpaths.
- The quick and full service checks the launcher ran have no unexplained
  failures; every `SETUP` or
  `MANUAL` result has been resolved or explicitly recorded as unused.
- Each relevant tool family has an observed successful call with checked output.
- GitHub/private repository access and OAuth are tested separately from discovery.
- A real model response, search/fetch, browser task, Serena symbol query, and
  enabled module acceptance tests succeed.
- Record Kimi and selected module versions and which optional integrations were enabled.

This is a reproducible acceptance record, not a promise that external services,
token scopes, every future project language, or every model will remain healthy.
