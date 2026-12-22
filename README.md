# Modular managed-LLM + Kimi Code development harness

This project runs Kimi Code against an operator-configured managed model
provider, enforces that provider's usage policy, provides selected MCP servers
and local SearXNG search. Optional modules add application services and tools.

The core runs on macOS (Intel or Apple Silicon) and Linux/WSL2 (x86-64 or
arm64), with Docker Engine 26+ and Compose 5.0.2+ (volume subpaths are required).
Modules determine their own host compatibility.
The included [ComfyUI module](modules/comfyui/README.md) supports Apple Silicon
MPS and Linux/WSL2 NVIDIA CUDA. Intel Macs can run the core without that module.

Three directories hold declarative, drop-in configuration, each with its own
authoring contract:

- [`./models`](docs/models-providers.md) — what a model *is*: window size and
  which role lanes it serves. One directory per model.
- [`./providers`](docs/models-providers.md) — what a provider *permits*:
  endpoint, credentials, and policy rules such as NRP's fair-use limits. One
  directory per provider.
- [`./modules`](docs/modules.md) — optional services and tools that run beside
  the agent.

Nothing in `.env` describes a model or a policy limit. `.env` supplies
credentials and process bounds; the numbers that decide how much of a model you
may use at once are derived from the definitions you picked at launch.

## Prerequisites

For startup status checks, functional tool tests, and step-by-step optional
account setup, see [the verification guide](docs/verification.md). `./start.sh`
runs a quick service/MCP check at readiness and then the full functional pass in
the background once the stack settles, recording both in
`.local/runtime/<instance>/service-check.json`. The readiness pass checks the
service endpoints, the proxy's enforced policy, and the hosted MCP interfaces; it
deliberately does not start a second copy of any local stdio server, because Kimi
is already starting one, and the full pass probes those against a settled stack
and replaces the report. The launcher repairs what it owns before warning about
it, and `service-check-exceptions.json` carries reviewed,
expiring suppressions for a gap you already know about; see
[What the launcher repairs before it speaks](docs/verification.md). `./prompts.sh` inspects and edits the session context
described below without starting a session, and reports a prompt file you changed
without restarting.

On Apple silicon, launch from an arm64 shell. A terminal opened with "Open using
Rosetta", or an x86 Homebrew `python3` earlier in `PATH`, makes `uname -m` report
`x86_64`, so the launcher pins every container to `linux/amd64` and Docker runs
them emulated — several times slower, from the first build onward. `./start.sh`
compares its own choice against the architecture Docker's VM reports and says so
at startup rather than leaving you to time it.

Startup discovery also checks enabled hosted MCP tools against reviewed core and
module interface contracts, reporting missing tools or changed schemas without
rewriting permissions. See [MCP compatibility at startup](docs/mcp-compatibility.md)
for focused checks and contract updates.

Hosts need:

- Docker Engine 26+ with Docker Compose v5.0.2 or newer (Docker Desktop on macOS/Windows);
  older releases omit an explicit `create_host_path: false` from their resolved
  configuration, so the launch hygiene gate cannot read it and the launcher
  refuses the launch rather than misreport it;
- Git;
- Python 3 for the host setup scripts;
- enough free disk space for container images and models;
- network access to GitHub, Python package indexes, Docker Hub, and configured
  model/MCP endpoints.

Run `./start.sh` as your own account, never with `sudo`: your UID becomes the
container user, so a root launch would run the agent as root and leave host
artifacts owned by root.

## Initial configuration

1. Copy `.env.example` to `.env`.
2. Set an API key for each model you intend to use. The variable names come
   from the definitions, not from a list in this README: each
   `models/<provider>/<id>/model.toml` names the `.env` variable holding a key for that
   model alone in `key_env`, and the provider-scoped key it falls back to in
   `credential`, whose `[[credential]]` table in `providers/*/provider.toml`
   names its own variable and, in `key_url`, where to obtain the key. A
   model-scoped key wins; set only the provider-scoped one and every model of
   that provider shares it.
3. Set `SEARXNG_SECRET` to the output of `openssl rand -hex 32`.
4. Run `./start.sh` once. Its first screen asks which directory the session
   should work in — the workspace is chosen there rather than configured in
   `.env`, because it is the one decision every launch has to re-make and it is
   where the agent's whole writable world begins. Point it at a dedicated
   directory containing only material the agent is allowed to inspect and
   change. The agent can always see this exact host path, so avoid a location
   whose name you need to keep private.
5. Leave everything else blank or defaulted. `NRP_BASE_URL` redirects the NRP
   endpoint for this deployment only; `KIMI_BACKGROUND_TASK_SLOTS` blanks to a
   value derived from the resolved plan; the `MODEL_PROXY_*` names are process
   bounds, not policy.

Anything that says which model is served, how large its window is, or how much
of it you may use at once lives in `./models` and `./providers`, never here. If
you are migrating an older `.env`, the launcher prints what it ignored:

| Old variable | Now |
| --- | --- |
| `LITELLM_API_KEY` | a model `key_env` in `models/<provider>/<id>/model.toml`, or `NRP_API_KEY` (named by `providers/nrp/provider.toml`) as the provider-wide fallback |
| `LITELLM_UPSTREAM_ORIGIN` | `providers/nrp` `[endpoint].base_url`, optionally overridden by `NRP_BASE_URL` |
| `LITELLM_MODEL_ID` | `models/<provider>/<id>` `model = "…"` |
| `NRP_MODEL_CONTEXT`, `NRP_FAIR_USE_PERCENT`, `NRP_PARALLEL_CONTEXT_BUDGET`, `NRP_MODEL_MAX_CONCURRENCY`, `NRP_OUTPUT_TOKENS_PER_MINUTE`, `NRP_OUTPUT_RATE_HEADROOM_PERCENT` | `[[rule]]` / `[safety]` in the provider, and `[context]` / `[lane.*]` in the model |
| `NRP_{PRIMARY,LONG,SUBAGENT}_MAX_OUTPUT_TOKENS` | `[lane.*].output_clamp_tokens` |
| `KIMI_SUBAGENT_CONCURRENCY` | derived from the plan; see "Resolved policy enforcement" |
| `NRP_UPSTREAM_SOCK_READ_TIMEOUT`, `NRP_MAX_REQUEST_SECONDS`, `NRP_INPUT_GUARD_PERCENT`, `NRP_MEDIA_TOKEN_ESTIMATE`, `NRP_REQUEST_USAGE`, `NRP_MAX_*_BYTES`, `NRP_MAX_QUEUED` | same value under a `MODEL_PROXY_*` name |

## Starting and stopping

Run:

```bash
./start.sh
```

The questions come one per screen in a fullscreen modal that owns the terminal
while it is open. The modal is held for the whole interactive run rather than
raised per question, so the launch printout never shows between steps. Each step's
human label is the top-left line of the window, with a rail under it reading
`N of M` so you can see how much launch is left — `M` is fixed for the run and
counts only the screens you will actually be shown, so a skipped step is never
enumerated and the first screen you see is always step 1. After confirmation,
content below the header dims and a spinner beside the progress bar keeps moving
while the next step prepares. The next screen stops that animation before drawing.
List label columns use the available terminal width rather than a fixed short cap.
Content scrolls inside its own region when it does not fit, and a footer lists the keys that step answers
— in the order that matters when a narrow window makes it drop some.
↑/↓ move the focus marker, which is where `Space` lands: it ticks a checkbox row,
and on a radio list it moves the mark to the row under the cursor. `Enter` continues
with the answer as the screen shows it — whatever is ticked, or whichever row
carries the mark — so the cursor is never the answer by itself. `Backspace` returns
to the previous step, and `Ctrl-R` puts the currently visible choices back to their
starting state. Nothing is answered by typing a menu number,
and no key does anything the step has not named. `?` opens the full reference —
every spelling of every key, including `k` and `j` for the arrows, which the footer
keeps to one spelling each to stay short — on the steps that list something; the
steps that ask you to type a value hand `?` and `Space` to the value instead, so the
only keys they print are the ones that still work there. Only the step that shows
which system prompts the session will run uses the reading column at the right of a
wide window, so it is the only step that spends list width on one; every other step
has the row under its cursor's own words to say what it means, and gets the full
width.

The first question is asked before that modal opens, because everything after it
is keyed on the answer: which directory the session works in. It is drawn on your
terminal even when you pipe the launcher's output to a log, and only the chosen
path travels back to the launcher, so nothing else can mistake the question for
part of the answer. The screen is headed `Choose a workspace directory` and lists
up to ten directories this
checkout has been used with, newest first, with the most recent already marked —
so the ordinary launch is `Enter`. Each row shows the whole host path with its
final directory name in bold, since that is the part you are scanning for. Above
the list, `New Workspace...` becomes a text field the moment the cursor reaches
it, opening at `/` with the insertion point after it: `Tab` completes a directory
the way bash does (one match is filled in, several insert what they agree on and
are listed at the bottom of the panel, files are never offered), `←`/`→` step the
insertion point, `↑`/`↓` take it to either end, and a path too long for one row
wraps onto the next rather than scrolling out of sight. `Esc` hands the arrow keys
back to the list, and `Tab` takes them again.

An answer is checked before the screen closes. It must be absolute, must not be a
filesystem root, must be a directory rather than a file, must be one you can read
and write, and must not hold this checkout or your own home directory — either
would put the operator's credentials inside the agent's writable world. A symlink
is replaced by what it points at. A path whose last name
does not exist yet is allowed, since creating it is the usual intent. A remembered
row is asked again on every launch, because the disk may have moved: if it is gone
but could be created you are asked `That directory does not exist. Create it?`, and
if it cannot be, `Remove it from the Recent Workspaces list?` — `←`/`→` move
between the buttons, `Enter` takes one, and `Esc` cancels. Nothing is created and
nothing is deleted by closing the screen.

Your choice is remembered per checkout in `.local/workspaces.json`, which is the
one file that deliberately survives an instance, and it is what `./shell.sh`,
`./extensions.sh`, `./prompts.sh` and `--non-interactive` act on: an unattended
launch takes the most recently chosen workspace, and refuses with this remedy if
you have never been asked.

The launcher first asks which model serves the main agent and which serves
subagents. Each picker lists the models defined in `./models` alphabetically by
label, marks the last-used choice, and pre-selects it; only models whose provider
exists in `./providers` are offered.

A fixed-envelope model with both agent lanes is listed twice on the main-agent screen, because
how much context the main agent launches with is the operator's decision and it
is the one decision the two lanes differ on. The two rows are peers, not a
default and an upgrade, and each says which way it trades:

- `… - Long (queued, 1M window)` — the 1,000,000-token window, and the shipped
  default, listed first and pre-selected. Reserving that much of the provider's
  in-flight pool means a request which actually fills most of it runs alone and
  everything else waits for it.
- `… - Medium (concurrent)` — the model's own 262,144-token window, whose
  smaller reservation leaves the pool room to overlap requests.

Neither row is faster in the sense that matters most: both are served by the same
model at the same speed, and the difference is how much of one minute's capacity
a request spends. The wider row wins whenever the work is long, which is why it
opens first; the narrower row wins when many short requests want to be in flight
at once. Answering non-interactively (`--non-interactive`, or a single available
model) reuses the previous choice, and `HARNESS_PRIMARY_MODEL` /
`HARNESS_SUBAGENT_MODEL` override one picker. `HARNESS_PRIMARY_MODEL` also accepts
the wide row's id, which is the model id with an `@long` suffix.

Managed local rows show native capacity; the picker says their usable windows are
sized at launch. Their window
comes from measured resources after installation; they do not inherit the hosted
provider's lane trade-off.

Next the launcher shows compatible modules as checkbox rows. Last session's enabled modules appear first
and are checked; each group is alphabetical by label. On the first run all modules
are unchecked. If none are compatible, this step is skipped.

Next comes the existing Kimi version menu, followed by each selected module's
version menu — radio rows both, so `Space` puts the mark on a version and `Enter`
takes the one carrying it. Missing required module variables are prompted for
this session only; add them to `.env` yourself to persist them. Secret inputs are
hidden.

After all choices, the launcher initializes the workspace, installs selected
versions, and generates private runtime configuration. That is where each
selected model's API key is read: a model with no value in its own `key_env`
falls back to the provider-scoped variable its `credential` names, and when
neither is set you are asked for that model's key, for this session only. The
prompt names both variables, so adding either one to `.env` skips it next time —
the model-scoped name keeps the key to that model, the provider-scoped name
shares it across every model of that provider. The launcher then snapshots module
assets and approved project extensions, and starts the segmented stack. Persistent
workspace data is never removed when a module is unchecked or deleted.

Once the stack is up, the terminal becomes the dashboard rather than a log stream: capacity,
throughput, in-flight requests, lanes, the container roll-up and alarms, redrawing as the proxy's
counters move. `q` twice stops the harness and returns you to your shell — the same teardown Ctrl-C
used to do, now with a confirmation, because the key that leaves the screen also stops your session.
`?` lists every key, and `,` opens Settings, where the Nerd Font choice is remembered between launches
(it defaults to off, and the glyph change applies on the next frame). Any key that names a widget —
`a` for alarms, `r` for in-flight, `l` for logs, and the rest — opens a full-screen detail view over
the widgets; press the same key again, or `esc`, to come back. Container output goes to
`compose.log` under the instance runtime directory instead of to your terminal, and `[l]` on the board
asks the host for any container's recent log. Kimi's own banner line, which carries the session token,
is no longer streamed anywhere: the board's footer shows the session URL without it, and
`docker compose logs kimi-agent` still shows the full line on the host.

An interactive launch is the only one that draws the board: `--non-interactive`, and any launch whose
stdout is not a terminal, keeps the previous text output, because a dashboard cannot paint into a
pipe. If the board itself cannot be drawn, the launcher says so and **leaves the stack running** — a
defect in the interface must never cost you the session you were in. `./shell.sh` and Ctrl-C both
still work. [docs/dashboard-architecture.md](docs/dashboard-architecture.md) is the design behind all
of it.

Because the modal is still covering the terminal while that work runs, anything it
would have printed is spooled to `launch-notes.log` in the instance runtime
directory and read out the moment the window closes, in order, before the launch
says anything else. A step that fails mid-pass is reported the same way: the modal
is released first, since leaving the alternate screen discards whatever was painted
on it, so the diagnostic and the notes that precede it both land on the normal
screen.

Before announcing readiness, the launcher registers `/workspace` with Kimi's
authenticated local API. This persists in Kimi's state volume and makes it the
default choice in a fresh UI. Existing sessions and remembered workspace choices
are preserved; select `/workspace` once if your browser remembers another folder.
Folder browsing and sandbox permissions are unchanged.
The launcher then tests the banner's localhost URL followed by its network URLs
in their displayed order and opens the first reachable one in the default system
browser, including its authentication fragment. macOS uses `open`; Linux uses
`xdg-open` (or `wslview` when installed on WSL). If no address is reachable or no
browser opener is available, startup continues with a message for manual access.

On a Mac the launcher also holds off the idle-sleep timer for as long as it runs,
because a laptop that dozes takes the containers, the model proxy, and any module
job down with it. It uses `caffeinate`, which is present on every macOS release
and identical on Intel and Apple Silicon, and ties the assertion to the launcher's
own process, so the machine is releasable again even if the launcher is killed
outright. `HARNESS_KEEPWAKE=false` opts out and leaves the Mac on its normal
schedule. The setting is ignored on Linux and Windows, where sleep is the host's
business.

For repeatable automation, set explicit choices and disable prompts:

```bash
HARNESS_PRIMARY_MODEL=qwen3_8_flash_next HARNESS_SUBAGENT_MODEL=qwen3_8_flash_next \
  HARNESS_MODULES= KIMI_CODE_VERSION=0.42.0 ./start.sh --non-interactive
```

`HARNESS_PRIMARY_MODEL` and `HARNESS_SUBAGENT_MODEL` take model directory
identifiers and skip the corresponding picker; `HARNESS_PRIMARY_MODEL` additionally
takes the `<id>@long` suffix to choose the Long (queued) window instead of the
Medium (concurrent) one it would otherwise launch on. An identifier that is not
available
for that role stops startup. `HARNESS_MODULES` is a comma-separated list of module
directory identifiers; an explicit empty value selects the core only. If omitted in
non-interactive mode, the previous compatible selection is reused. Missing required module
variables cause non-interactive startup to fail without printing their values.

The requested versions must still exist in the compatible official release
catalog. Release metadata failures stop startup instead of silently using stale
data.

Services are available at:

- Kimi Code: <http://127.0.0.1:5494>
- Enabled modules document their own service URLs.

Generated secrets and native logs are kept under the instance-specific
`.local/runtime/` directory and are excluded from Git. Ephemeral credentials and
rendered provider configuration are deleted at normal shutdown — and swept again
before a launch renders anything, because a launcher that is killed outright runs no
shutdown at all, and a key left in that directory would otherwise outlive every
reboot until someone stopped the stack politely. That pre-launch sweep reaches every
instance directory in the tree, not just the one this launch will use: the id
digests the checkout and workspace paths, so a clone that has moved leaves a
directory nothing later ever names. The private cache salt is the
deliberate exception: it persists so cached responses remain isolated across
restarts, and it is never a provider credential.

## Models that run on your own machine

`providers/local_mps` serves models from the Mac running the launcher, and it
appears in `./start.sh` only on an arm64 Mac: the launcher measures the host
before it asks you anything, prints one line about it, and drops any provider
whose `requires` the machine cannot satisfy — taking its models with it. On any
other host the picker says nothing about local models, because a thing you cannot
run is not a choice.

The two model questions are a table. The columns are Model, Provider, Lane, then
`Ready` or `Not Installed` and the `(last used)` mark, neither of which needs a
header; the keys are the same as they were. Provider is a column because one
model name can be served through a metered provider or on your own hardware.
They are separate definitions under `models/<provider>/`, with separate policy
and capacity accounting. Local rows show their native window; the final launch
recap reports that window and the started engine's slot count.

**Local choices retain static host eligibility.** The picker checks backend,
installed-RAM and disk requirements from each model manifest. Models below those
floors are hidden, without estimating current available-memory fit. `Not Installed`
models can be selected: after the questions, the launcher installs missing weights
and verifies their pinned SHA-256 digests before starting an engine. Installation
progress and failures are recorded in
`.local/runtime/<instance>/local-model.log`. `Ready` still means verified bytes,
not merely files that exist and not a promise that the model fits physical RAM.
Weights land in `models/<provider>/<id>/weights/`, which git and the build context
both ignore, and re-running the installer verifies bytes you copied in by hand
without re-downloading them. `HF_TOKEN` in `.env` is what unlocks a gated
repository; it goes only to `huggingface.co`, never to a mirror, and never into a
container.

**Each local engine gets its full native context and one slot.** The context
comes from the model manifest; `capacity.strategy = "native_context"` and
`capacity.sequence_slots = 1` come from the local provider manifest. Once static
eligibility passes, available RAM, projected allocations and Metal's recommended working set do not
reduce the window or refuse a launch. The OS and backend own allocation and
paging; this permits oversubscription without guaranteeing that every allocation
is pageable or will succeed. The harness does not change OS settings or lock memory.

Selecting the same model for both roles shares one engine and one execution slot.
Distinct models use separate engines. Additional requests queue with main-request
priority; a child can use the shared slot while the main agent waits. Windows are
fixed for the launch, and no automatic precision, context or model fallback occurs.

Local input is counted with the pinned engine's authenticated chat-template
tokenizer, after the proxy's body transformations. Kimi's input target leaves its
existing compaction reserve; the hard boundary is the engine's fixed window.
Generation may use the actual context remaining, bounded by an explicit client
maximum. An unavailable tokenizer or a prompt leaving no output space fails
with a diagnostic. Local capacity does not impose NRP fair-use partitions, and
NRP enforcement remains unchanged when either role uses NRP.

The initial serving profile retains FP16 cache precision and native context,
without YaRN. Independent slots have no extra RAM prompt cache or context
checkpoints. In-slot reuse remains available, but changing the prompt assigned to
a slot can require more prompt processing. Hardware validation remains pending;
repository fixtures are not evidence of native generation correctness or peak
memory behavior. Available-memory and RSS measurements do not size or limit execution.

**Two engines, selected in the manifest, never at runtime.** Each model names one
`[serving] profile` in `providers/local_mps/provider.toml`; nothing chooses an engine while a
session is running, and there is no automatic fallback between them.
The 27B currently names the retained llama.cpp profile. Switching it is **not** a
one-line edit: a profile selects an engine, and the engine it selects requires an
artifact of its own format. Both shipped locks are schema 1 and describe a GGUF, and
`MlxLmAdapter.validate_artifact` refuses a non-MLX artifact outright, so the profile
change alone fails closed rather than serving the wrong bytes. A real promotion is:

1. pin the MLX artifact — a `weights.lock.json` at `schema_version = 2` with an
   `[artifact]` block (`format = "mlx"`, a `variant`, and the `directory` the loader
   reads), a different source repository and revision, and the SHA-256 of every file;
2. download and verify it, which is what writes the coexistence record;
3. then name `mlx_lm` in `[serving] profile`.

Rollback is the profile line again, because schema 2 keeps each artifact in its own
subdirectory so neither loader discovers the other's files. That coexistence is a
documented capability of the format, not a state either shipped model is in yet.
Re-check `disk_gib` before switching: it is a single static per-model host floor that
cannot vary by artifact or profile, so the number covering a 16.35 GiB GGUF says
nothing about an MLX conversion of a different size.

Two commands produce the evidence a switch is supposed to rest on, and both must run
on the Mac that will serve the model — `./start.sh` and this repository's test suite
can exercise everything except the Metal path:

- `python3 tools/local_native_probe.py` answers, in about half an hour and against a
  small model, whether generation executes on this chip and macOS version, whether a
  harness-set memory wiring limit survives a generation call, and whether context
  storage grows instead of being committed upfront. Run it before building on those
  assumptions; its output is the input to the runtime pin.
- `python3 tools/local_qualification.py` qualifies the real artifact for the workload
  class that actually failed, escalating from a short prompt to a tool-heavy
  near-ceiling request and ending with a cancellation that must free the slot. It
  writes JSON and exits non-zero rather than permitting promotion.

Neither reports peak memory against a threshold invented in the harness. Growing
caches are permitted to page, and an observation about swap or memory pressure is
not a failure; an allocation error, a malformed outcome, identity drift or a
cancellation that did not release the slot is.

**Why the server is a host process.** No container in this stack can address
Apple silicon's unified memory, so the engine runs beside Docker and the proxy
reaches it over `host.docker.internal` — the same arrangement the ComfyUI MPS
backend uses. That means the listener is reachable from the machine's network, not
just from the VM, and what makes that safe is a token the launcher generates per
session: the same value is handed to the engine and mounted into the proxy, so
there is nothing for you to configure and nothing that outlives the run. Set
`LOCAL_MPS_BIND` to pin it to one interface. The llama.cpp binary is pinned by
digest in `dependencies.lock.json`; `LOCAL_MPS_LLAMA_SERVER` points the harness at
a compatible build of your own instead. The MLX runtime is a private Python
environment provisioned from `providers/local_mps/requirements-mlx.lock` into
`.local/runtimes/mlx/<identity>/`, keyed on interpreter, platform and lock digest,
installed only with `--require-hashes`, and never into your own Python. The adapter
supports Metal; other backends fail explicitly.

Every published MLX wheel is tagged `macosx_14_0` or newer, so an MLX serving
profile needs macOS 14 or later. That is a floor of the dependency set, not a
preference.

**Readiness means it computed.** Before the launcher exposes Kimi it authenticates
to the engine, checks model and build identity, per-sequence context, slot count
and normalised settings against the resolved plan, and then asks the model to
produce a token. A model declaring `tool_use` is additionally asked to make a tool
call. A backend that answers questions about itself but cannot compute no longer
passes: the launch fails and says so, instead of staging a session that retries an
empty answer forever. Your own `python3 tools/local_llm.py status` line is
unchanged, and so is `tools/local_llm.py check <model-id>`: both answer about a
model's weights and whether its engine is listening, a different question from the
one the readiness gate above asks, and neither is a CLI for the provisioned MLX
interpreter.

After a launch, an engine that reports a device-level failure is latched and every
later request for it is refused before it can reach the wire, because a retry
against that engine costs a full prefill. Nothing restarts or replaces an engine
automatically; recovery is a relaunch. A response that arrives cleanly but contains
no usable answer is recorded as such rather than as a success.

`python3 tools/local_llm.py status` prints what the picker saw, and
`docs/models-providers.md` ("Managed local execution and capacity") is the contract behind all of it.
Nothing here changes the request path: local lanes still go through `model-proxy`,
so prompt logging, lane policy and the staged-configuration drift check apply.
The launch recap, proxy health information and request-ID logs explain fixed
native windows, engine slots, OS-managed memory and queue or rejection reasons. The plan
and readiness records remain under the instance runtime directory.
The operator-only `tools/local_capacity_smoke.py` can collect near-window and
saturated-slot evidence from an already running instance, then compare an
isolated shutdown allocation event. See the schema contract's native evidence
instructions; the tool does not automatically qualify hardware or alter policy.

## Resolved policy enforcement

`model-proxy` never holds a policy number of its own. At launch
`tools/models.py resolve` reads the two selected models, provider rules and any
managed-engine capacity declarations, then writes one plan. Every downstream
lane size, Kimi model table, child-concurrency limit and admission gate derives
from that plan. The proxy mounts the plan as its enforcement
input and refuses to serve if it cannot honour it. Adding a provider whose terms
look nothing like NRP's — a token-per-minute ceiling, a hard context cap, no
concurrency rule at all — is a definition change, not a proxy change.

The terms NRP publishes, transcribed into `providers/nrp/provider.toml`, are four,
and the proxy enforces all four with three mechanisms: an
`output_tokens_per_minute` rate ledger published at 200,000 tokens a minute per API
token *and* model, `max_concurrent_requests` at `model` scope, and one counter
carrying both `exclusive_above_context_fraction` and
`aggregate_context_fraction` — which is why three mechanisms cover four terms.
[docs/models-providers.md](docs/models-providers.md) owns that taxonomy: what each
rule kind means, which scopes it admits, and how a two-model selection resolves
against the counters.

What belongs here is the two choices that are this harness's rather than the
provider's. The ledger is rolling and books each attempt's full output clamp
*before* it starts, settling against measured usage, because an estimate that has
to be spent cannot be settled after the fact — stricter than NRP's fixed calendar
minute, and the gateway's own `x-ratelimit-*` header still wins whenever it reports
less headroom. And NRP does not enforce its concurrency table at all, so
`max_concurrent_requests` is honoured here or nowhere.

Two numbers in NRP's provider file are deliberate under-use:
`[safety].context_margin_percent` (95) and
`output_rate_margin_percent` (90) multiply the provider's own thresholds, so a
margin can never push a budget above the published rule. At the shipped
definition the model advertises 1,000,000 tokens, so the aggregate ceiling is
350,000 and the in-flight budget is 332,500; the rate ledger books 180,000 output
tokens per minute.

A fixed provider lane's worst-case reservation is its input cap plus its output clamp, both from
`[lane.*]` in the model definition and both revalidated against the rendered Kimi
configuration the launcher staged for this run — a configuration the proxy cannot
honour answers HTTP 503 instead of passing unmeasured traffic. How the reservation
and the fan-out are derived is
[docs/models-providers.md](docs/models-providers.md); at the shipped numbers
`qwen3-primary` reserves its whole 262,144-token window, `qwen3-long` reserves
965,536, and each `qwen3-subagent` reserves 66,500, which is 5 at once against the
332,500 budget — exactly, with nothing left over: the largest fan-out the rules allow. A permit is not charged at
that worst case. The gate prices each request from its own estimated input plus
that lane's output clamp, capped at the lane reservation, so nothing runs alone by
name: only a request whose price reaches 350,000 does, which for `qwen3-long` means
one that has actually filled most of its window. Which alias
the main agent launches on is the plan's `agent_lane`, answered on the main-agent
picker and rendered into Kimi's `default_model`; the wide lane is the shipped
answer, because under a mandate to use the allowance the provider granted, the
larger window is worth more than the overlap it spends. `./start.sh` derives
Kimi's subagent concurrency from the same plan, so Kimi is told to run exactly as
many children as the proxy will admit, and the generated envelope appended to its
system prompt instructs it to use the whole envelope instead of self-limiting.

That is also the whole of what the harness does with your habits, and it is worth
stating plainly, because the interesting cases are invisible:

- Choosing the wide row costs you nothing until a request is actually large. A
  short turn on `qwen3-long` is admitted beside other traffic like any other
  request; only one that cannot fit inside the pool alongside anything takes it
  alone. The price is the proxy's own estimate of the request's input — a
  character-count heuristic, not the provider's tokenizer — plus that lane's
  65,536-token output clamp, and two numbers can force solitude: the provider's
  own rule that a request at or above 350,000 tokens runs alone, and the plainer
  fact that a request priced above the 332,500-token pool has no room to share.
  The second binds first, so in practice a `qwen3-long` turn starts running alone
  somewhere past 267,000 tokens of context and overlaps freely below it. Leaving
  the launch on the wide lane is therefore free when the work is small and
  protective when it is not — there is no reason to pre-emptively narrow it.
- A long session is what makes a queue. Compaction keeps a conversation inside
  its window rather than letting it grow until a request is refused, so the
  ordinary shape of a long chat — one very big request at a time — is exactly the
  shape that runs alone. Starting a swarm *while* that is in flight makes the
  children wait for it, and waiting is not failing: the permit is held for them.
- Fan-out is a budget decision, not a preference. Five subagents at 66,500 tokens
  each is all 332,500 of the in-flight budget, so a sixth cannot start and a
  wide-lane request cannot start at all beside them. Running ten children in the
  background does not get ten times the work done; it gets the same work done
  with more of it waiting.
- Nothing you can do in the web UI spends provider capacity the proxy has not
  metered. `/model` can move a live session between the two agent lanes and the
  request is then priced on the lane it arrived on; there is no route around the
  gate, and the lane the harness bound for subagents is re-forced at every
  refresh.

Subagent and swarm wall-clock limits are unlimited: `timeout_ms = 0` in
`runtime/config.toml`, re-pinned at every launch, never via the environment. There is
no request wall clock either — `MODEL_PROXY_MAX_REQUEST_SECONDS` defaults to 0, which is
the knob's own spelling of "never give up", matching the provider's advice to retry
indefinitely with a growing interval. A client request therefore ends when it completes,
when `MODEL_PROXY_SOCK_READ_TIMEOUT` fires on a stalled upstream read, or when the user
cancels it in the UI. A truncated or invalid response also ends that attempt and releases
its execution permit; none of these is a task-length limit. The harness keeps Kimi's
infinite retries enabled, so a persistent upstream fault can still wait indefinitely.
`docs/verification.md` shows how to read the policy currently in force.

The proxy also archives the prompts it forwards, always on. A request qualifies only
when the newest user message in it is the operator speaking: a user message carrying a
`<system-reminder>` tag, or no new user message at all, adds nothing, so the many calls
one turn makes cost one file between them rather than one each. That file holds the
outbound request - request line, headers, and the body pretty-printed - with the provider
key, the internal bearer, and the cache salt redacted, and its path on the host is printed
on one stdout line beside a timestamp and the first 65 characters of the prompt:

```
prompt_log lane=primary time=2026-09-21T03:07:21.964055+00:00 chars=53 file=/…/.local/runtime/<instance>/prompt-log/prompt-20260921T030721-964055-bede5997.txt prompt='Fix the flaky date test in tests/test_runtime_lock.py'
```

The archive lives in `.local/runtime/<instance>/prompt-log`, so the files are readable on
the host while the stdout lines that name them arrive in `docker compose logs model-proxy`.
The archive holds conversation text, so its contents are purged when the proxy stops and
any leftovers are cleared again when it starts. It is mounted into no other container.

### Reading what the proxy actually saw

Every container's stdout arrives in the terminal `./start.sh` is running in, and a proxy that
retries a provider would drown that screen in one line per attempt. So the live view is
deliberately a subset, and the full record is a file:

```
.local/runtime/<instance>/proxy-log/model-proxy.log
```

The proxy prints that path on one stdout line at launch. Every event is written to the file
with everything known about it - the upstream status, that status's error body, the endpoint's
quota headers, how long the attempt ran, and an `rid=` shared by every line of one client
request, which is what separates two sessions that were talking to the same proxy at the same
time. Only the events in the proxy's default set also reach stdout, and each of those lines
carries the subset of its record's fields that was declared worth the screen:

```
request_failed lane=long recovery=bb271b0450b550f1 failure=gateway_timeout failures=1 status=504 error_status=None delivered=False admission_ms=23588 header_ms=61145 hop=server:awselb/2.0;content-type:text/html elapsed_seconds=84.738                        # terminal
2026-11-17T04:21:18.724Z rid=0d94ea32 request_failed lane=long recovery=bb271b0450b550f1 failure=gateway_timeout failures=1 status=504 error_status=None delivered=False admission_ms=23588 header_ms=61145 hop=server:awselb/2.0;content-type:text/html error='<html>\r\n<head><title>504 Gateway Time-out</title></head>…' elapsed_seconds=84.738   # file
```

The one field held back there is the upstream's own body, which for an intermediary's error
page is the same few hundred bytes of HTML on every attempt. `hop` says who answered and
`status` what they said, so the terminal line reads as a diagnosis and the file keeps the
quote. `admission_ms` and `header_ms` together split the wall clock between our gate and the
endpoint, which is the distinction every gateway timeout turns on.

Nothing is lost to that split, because the file is the superset: whatever the terminal showed,
a grep of the file finds, plus what the endpoint actually said. To watch the whole thing
live while reproducing a fault, set `MODEL_PROXY_LIVE_EVENTS=all` (or a comma-separated list
of event names) in `.env`.

The file rotates in place, and unlike the prompt archive it is **not** swept when the stack
stops, because the launch that just ended is exactly the one whose failure you are most likely
to be reading afterwards — and it holds only numbers and short status lines, not conversation.

A generation that keeps failing is additionally archived whole, once per recovery ID,
as `failed-<recovery-id>.txt` beside the log: the prompt archive holds only requests that
introduce a new prompt, so without this a turn that dies 143 steps in leaves nothing that can
be replayed. Those dumps **are** conversation, so they follow the prompt archive's rule and are
cleared at both ends of a launch, and while the stack is up they roll by total size — oldest
dropped first, newest always kept — under `MODEL_PROXY_LOG_DUMP_BUDGET_BYTES`. Nothing in the
log directory can grow without bound.

`/healthz` reports the live set in force and says plainly when the log directory could not be
opened. It deliberately does not name that directory's path on the host: the endpoint is
reachable from the agent container, and the directory can hold request bodies. See
`docs/verification.md` for reading the policy in force.

### Recovery across interrupted streams

The proxy waits for the first valid response event before beginning downstream delivery.
Failures before delivery can retry transparently. Once model output has reached Kimi, an
interrupted response is closed without a successful EOF; Kimi discards that failed generation
and retries. The proxy never appends another generation to partial output. SSE completion
markers, finish reasons, JSON responses and embedded errors are validated: an HTTP 200 alone
is not a completed model answer. Legitimate output-limit and content-filter outcomes retain
their meaning.

A private, keyed request fingerprint correlates failures across client reconnects without
exposing prompts, credentials or the salt. A random `recovery=` ID links the public diagnostics.
After three consecutive failures, that request enters a cooldown starting at 30 seconds and
doubling to five minutes with jitter; a longer upstream Retry-After wins. Only one matching
recovery attempt runs after cooldown. Waiting holds no execution permit and books no new
rate capacity. Output already generated is still charged: unknown dispatched usage retains
its conservative reservation for a fresh rolling window rather than being refunded.

`recovery_started`, `recovery_attempt`, `recovery_complete` and
`recovery_action_required` reach the launch terminal. `request_failed` records the outcome
instead of labeling a broken HTTP-200 response complete. `/healthz` adds a `recovery` section
with failure counts, categories, the next eligible attempt and the last valid completion;
policy health stays independent of upstream availability. An unchanged permanent upstream
rejection is answered locally with its status and recovery ID until the request, policy or
credential changes. Kimi can keep retrying that local error; operator action is still needed.

Tracking is process-local, bounded to 1,024 entries, and expires after 30 idle minutes.
Active entries are retained; inactive entries may be evicted at capacity. A restart, expiry or
eviction therefore forgets that failure history, without storing conversation text in a new
persistent database. There is no response cache or cross-session tool deduplication here.
Subagent output-limit continuation is best-effort guidance to the parent, not a new scheduler.

## Images in long sessions

An inline image is base64 inside the request body, so it rides along on every later step of
the session that produced it. Measured on one archived request: **3,721,208 of 4,025,030 body
bytes were images** — 92.4% — leaving ~304 KB for every text part plus the whole tool schema
set. The schema set was measured separately, on a different request: 114 tools, 169,670 bytes.
Do not subtract one from the other — they were never in the same body — but either way schemas
are not what fills these requests.
Nothing bounds this from outside. Kimi's own `[image] read_byte_budget` (256 KB) covers only
default reads: `region` and `full_resolution` are exempt, and an attachment pasted through the
UI is not a read at all. (Both figures are Kimi's documented defaults, from its configuration
docs rather than from this repository's code.)

So the proxy evicts. Once an assistant turn has followed an image, the image part is replaced
in place by a text part naming a handle:

```
[image removed from context after analysis: 2798692 base64 chars, image/png,
 handle "sha256:524c8d6708db". It may still be on this machine: call the analyze_image
 tool (named mcp__images__analyze_image wherever tools are namespaced) with
 handle="sha256:524c8d6708db" and prompt=<what you want from it> to see it again,
 then continue the task you were working on.]
```

The rule is a position, not a judgement. An image is kept until *any* assistant turn follows it,
and a turn that says nothing but calls a tool counts. That makes eviction **monotone** — the
boundary only moves forward as history grows, so an image is rewritten at most once, the prefix
stops changing, and the provider's cache keeps hitting. A "keep the newest N" window would move
its boundary every step and destroy the cache instead. It also still protects the present:
everything after the last assistant turn is what the model is working from right now — the
attachment you just pasted, the crops your last call just returned — and those pixels stay.

Requiring prose instead would have missed the workload this exists for. A vision agent's first
move after an image is a crop read or a zoom, not a paragraph, so the largest attachment in the
session rides every one of those steps. The request that motivated this change carried 4.17 MB of
base64 in a 4.22 MB body, 2.8 MB of it an image the model had already acted on twice: the bytes
were redundant, the model simply had not written about them yet.

Nothing is added, removed, reordered, or re-roled, so message counts and every `tool_call_id`
pairing survive untouched.

`analyze_image` is an MCP server (`tools/analyze_image.py`, registered as `images`) that
resolves a handle back to the file. It runs in the agent container because that is the
container which can read `~/.kimi-code/sessions/*/media/`; the proxy cannot. It accepts the
digest handle, a media key, or the original filename, and returns the picture together with
the agent's own question. `list_images` shows what is available. It is reachable as
`mcp__images__analyze_image` where tools are namespaced.

Its listing is scoped to sessions whose recorded working directory is the project the agent is
in — but that scope is coarse: every session in one container shares the same mount path, so it
separates projects across containers, not sessions within one. Handles are digests, so a lookup
still only ever returns an image the caller had already been given, and a symlink planted in a
media directory is refused rather than served.

It is not a replacement for `ReadMediaFile`, and eviction does not depend on it: eviction is
origin-agnostic, so a `ReadMediaFile` read is evicted and re-read through the same tool that
delivered it. `analyze_image` exists for the one case with no path in the transcript — a UI
attachment, which reaches the model as bare bytes.

**The size backstop.** The rule above is blind to images the model has not been shown yet, so a
request that is large because of *fresh* attachments — a board of references pasted at once, one
tool turn's worth of screenshots of them — needs a second pass. Past
`MODEL_PROXY_IMAGE_EVICTION_FALLBACK_BYTES` (4 MB by default) the oldest of what remains is
rewritten until the body fits, and the newest image is always kept: the model may lose pixels it
has already been shown, never the thing it is being asked about now. If the newest image alone is
over the line the body still goes — shrinking it would turn a slow turn into no turn. Zero leaves
the rule above as the only rewrite.

Guard and fair-use price are computed from the **evicted** body, so a request trimmed to
1.4 MB is neither rejected nor priced as if it were still 5 MB.

`images_seen`, `images_pending`, `images_evicted`, `images_forced` and `image_bytes_freed` are
counters on the health endpoint, and a request that carried any image at all writes an
`images_evicted` record whether or not it shed one. `pending` is what makes `evicted` readable:
zero evictions is normal for a body whose attachments the model has not been shown yet, and is
the entire bug for a body whose attachments it has. Both `request_received` and `images_evicted`
are on the live event list, so neither needs the log file — which the agent container deliberately
cannot read, and which is why the second question took a health endpoint to answer the first time.

**This is off until you turn it on.** `./start.sh` asks — *"Use smart context reduction strategy
for multimodal attachments?"* — on every interactive launch. What it opens on comes from one of
three places, in order: the answer you gave last launch, then a `MODEL_PROXY_IMAGE_EVICTION` you
wrote in `.env`, then **No** — and the screen names which of the three it used, so a declaration
outranked by a remembered answer is visible rather than merely missing. Either way the answer is
written to `.local/runtime/<instance>/image-eviction.env` and exported, which is what the proxy
container finally reads. So **`.env` is the control for the launches nobody asks about** —
`--non-interactive`, a read-only entry point, a machine answering its first question — and not for
one you have already clicked through, where the click is the later decision. The reason it is a
question and not a default is that it changes what the model sees: the bytes are still reachable,
but only by asking.

## Persistent workspace contract

The workspace belongs to the project checked out in it, so the harness creates no
state there of its own. Each selected module declares the relative workspace
directories it needs, and `start.sh` creates those and nothing else. Existing
files and directories are preserved. Initialization rejects symlinked children
rather than following them outside the workspace.

The agent's working memory — the `STATE.md` and experiment ledgers the operating
contract tells it to keep — lives at `/tmp/agent-state` inside the agent container,
on the container's own tmpfs. `start.sh` does not create it; the in-container
`tools/register_workspace.py` rebuilds it from empty once the stack is ready, and it
ceases to exist with the container. Older revisions kept it in the workspace as
`.agent-state/`; a launch retires that directory when the repository does not track
it, and leaves it alone when it does.

Module `AGENTS.md` instructions reach every lane and not the system prompt, each
under a heading naming the module that owns them. The workspace's own `AGENTS.md`
is never written: it belongs to the project Kimi is working on. Where the staged
guidance is merged from and how it is assembled is
[docs/modules.md](docs/modules.md).
Deselection removes the module's active instructions and runtime assets, while
leaving its persistent data alone. No separate initialization command is needed.

## Executable project extensions

Kimi agents, skills, and project MCP declarations can execute code or replace
the agent identity. The launcher therefore requires host-side approval for
`.kimi-code/agents`, `.agents/agents`, `.kimi-code/skills`, `.agents/skills`,
and `.kimi-code/mcp.json`. Ordinary project `AGENTS.md` files remain writable
workspace guidance and do not require this approval.

Empty extension directories and a zero-byte MCP mount-point file left by Docker
do not require approval. The MCP placeholder is mounted as an empty JSON object.
Adding extension files or a nonempty MCP configuration requires approval.

With the stack stopped, inspect and approve the current exact content:

```bash
./extensions.sh list
./extensions.sh approve
```

Approved content is copied to an operator-owned snapshot, verified against the approval,
and streamed through the Docker API into a named volume by a root-only staging container.
The agent mounts only the approved volume subpaths read-only; no host snapshot paths
are bind-mounted. The volume is replaced before each launch and cleared after shutdown.
Missing extension mountpoints
are reserved as empty directories or an empty MCP file; existing project files are
preserved, and empty placeholders do not grant approval. The Kimi image version check
runs without workspace or extension mounts.
Stop the stack, edit the extension, review it, approve it
again, and restart. Revoke all approval with `./extensions.sh revoke`.

## Version and dependency policy

Kimi is downloaded from official Moonshot release assets. The launcher selects
the Linux asset matching the host CPU architecture, because Kimi
itself runs in a Linux container. The SHA-256 digest published with the release
is verified during the image build.

The launcher also sets every container's build/run platform from that host CPU:
`linux/arm64` on ARM hosts and `linux/amd64` on Intel/AMD hosts. Base images use
digest-pinned multi-platform indexes, so Docker selects the corresponding native
image instead of silently running an Intel image under emulation on Apple Silicon.
CI checks both service image architectures and runs an import smoke check for each.

The GitHub MCP source is commit-pinned, and npm
browser tooling is installed with `npm ci` from `container/package-lock.json`.
Core/module dependency locks, module compatibility catalogs, and vulnerability
exceptions are checked in CI. No third-party source distribution, model, custom
node, or Python package is vendored in this repository.

`.dockerignore` excludes `.env`, `.local`, Git metadata, bytecode, and generated
archives from the root build context. Do not remove the `.env` exclusion: the
provider API keys must never be sent as Docker build-context data.

## MCP servers

Local stdio MCP servers are child processes launched by Kimi when a workspace
session begins. They are not independent Compose services. Open a fresh session
after changing core or module `runtime/mcp.json`, then use `/mcp` to inspect connections.

Enabled by default:

- DeepWiki;
- Chrome DevTools;
- Serena;
- Context7, which needs no credential at all: Upstash answers anonymous calls at a reduced
  rate limit, so enabling it is a config flag, not a signup task.
- GitHub, which is enabled but stays anonymous until you set `GITHUB_PERSONAL_ACCESS_TOKEN`
  in `.env`.

Disabled pending operator credentials or configuration:

- NVIDIA CUDA docs, from the ComfyUI module.

Configure and authenticate one remote service at a time, create a fresh session,
inspect `/mcp`, and make one harmless read-only call before enabling the next.

Setting `CONTEXT7_API_KEY` raises Context7's limits and unlocks private repositories, but it
changes nothing while `runtime/mcp.json` omits `bearerTokenEnvVar` from that entry. Adding the
line is what activates the key, and it also makes Kimi require a non-empty value: an empty one
fails the server closed instead of falling back to anonymous access.

For GitHub, use a dedicated fine-grained read-only token restricted to required
repositories. The Kimi process can access any token placed in its environment.

Core and selected module MCP declarations are merged into a private runtime
snapshot and staged into the agent's read-only runtime mirror, alongside
selected skills, agents, and helper tools. Duplicate asset or MCP names fail
startup instead of overriding core definitions. Edit this repository and restart
to change declarations. OAuth and session state remain in Docker volumes.

The Kimi home copy of the MCP declaration is an immutable staged copy, so
`/mcp-config` and UI edits to it fail closed rather than half-applying. Add or
change a server on the host in `runtime/mcp.json` (or the project
`.kimi-code/mcp.json` approval path below), then restart and open a fresh
session.

Chromium runs as the non-root agent with its process sandbox enabled and a
reviewed seccomp profile. Do not add `--no-sandbox`, `SYS_ADMIN`, or an
unconfined seccomp setting.

## Web search

`compose.search.yaml` starts SearXNG as an unprivileged numeric user and a local
adapter with bounded workers, queue, request, response, result, and field sizes.
The adapter translates Kimi's schema to SearXNG's JSON API. Neither service is
published to the host.

Compose networks isolate the model proxy, search backend, and module services. Only
Kimi joins the intended client-side networks; separate egress networks prevent
the private networks from becoming a second flat service mesh. Each credential
the selection actually uses is mounted only into `model-proxy`, as a file secret
generated for that session.

## Validation

Install the test prerequisites first. `aiohttp` is what the proxy module imports, and
`proxy/requirements.in` is the file that pins its version, so install from there rather
than repeating a number that will go stale. `PyYAML` is a second, separate requirement:
`tests/test_ci_workflow.py` and `tests/test_isolated_python_modules.py` import it directly to
read the workflow and the reviewed MCP manifest, and neither of them touches the proxy, so
installing only the proxy's pins leaves those two files failing at import. The `static` job
carries its own pinned copy of both, and
`tests/test_ci_workflow.py::TestDependencyCoverage` is what keeps that install line covering
every non-stdlib import the suites make.

```bash
python3 -m pip install -r proxy/requirements.in PyYAML
```

A missing prerequisite is neither green nor a mystery. All five suites that need one — the three
proxy suites, plus `tests/test_ci_workflow.py` and `tests/test_isolated_python_modules.py`, which
read YAML — wrap the import in a `try` and raise `SkipTest` naming the package and the install
command, so `python3 -m unittest discover -s tests` reports them as skips with the fix in the reason
rather than as five red lines that blame neither dependency. Two things follow. Judge a dependency
gap by discovery, not by naming one module: an import-time `SkipTest` surfaces there as a traceback
and a nonzero exit, which is the same text, differently filed. And the skips are forbidden in CI by
a `static`-job step that runs exactly those five suites through discovery and fails if any reports a
skip — because wrapping an import also takes it off `TestDependencyCoverage`'s mandatory list, since
that check deliberately reads only bare top-level imports. So a laptop may skip and a build may not;
`aiohttp` is still on the mandatory list anyway, through two ComfyUI suites that import it bare.

If your `TMPDIR` sits on a `noexec` filesystem (a tmpfs `/tmp` usually is), 28 of the 45
launcher tests skip for a different reason — their stub scripts cannot be executed there — so
point `TMPDIR` at an executable directory to run them.

Static and unit tests:

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
python3 -m compileall -q proxy scripts search-adapter tests tools modules container
git ls-files '*.sh' -z | xargs -0 -n1 bash -n
git ls-files '*.sh' -z | xargs -0 shellcheck
ruff check .
python3 scripts/check_locks.py
python3 scripts/check_mcp_contracts.py
python3 tools/capture_local_inference_references.py --check
npm ci --ignore-scripts --prefix container
```

Run each installed module's test suite too:

```bash
for suite in modules/*/tests; do
  [ ! -d "$suite" ] || python3 -m unittest discover -s "$suite"
done
bash tests/compose-config.sh
```

Module hardware acceptance instructions live with each module.

Then open a fresh Kimi session, run `/mcp`, and make one harmless call through
each enabled server. Remote authentication cannot be validated without the
operator's credentials.

Use `./shell.sh` from a second terminal to open a shell in the running Kimi
container. It resolves the same instance, Compose files, generated secrets, and
verified external paths as the launcher.

## Persistent agent state and Kimi settings

The agent's own state lives in Docker named volumes, not on host binds: Kimi
home, Serena cache, the agent's durable scratch tree, the read-only runtime
asset mirror, and the placeholder volumes that shadow user-level agents, skills,
and plugins. Settings saved in the Kimi UI therefore persist across restarts,
rebuilt images, and changes of host identity. Do not delete state volumes to fix
an ownership mismatch.

The agent has exactly two places to write that are not the project, and they
differ only in how long they last. `/tmp/agent-state` is container tmpfs and
dies with the stop, which is where session working memory belongs.
`/home/agent/.local` is the `harness-state` volume and survives, intended for
large re-creatable scratch — a cloned upstream tree, a scratch virtualenv, a
downloaded database. Nothing is swept out of it automatically, since it exists
precisely so that one launch's work is still there for the next; delete it with
`docker volume rm <project>_harness-state` when you want it gone. Both sit on
ext4 inside the VM rather than on the workspace's shared filesystem, which is
also why they are not slow to walk and do not confuse `git`. The project tree
itself holds only files you mean to commit; the runtime contract says so in as
many words, and `./start.sh` retires the `.agent-state/` directory that an older
revision used to leave there.

The Kimi home volume accumulates conversation history, and it does so
deliberately: every session writes wire logs and event records under `sessions/`
and `server/events/`, and nothing removes them, so restarts and image rebuilds
keep the whole record. That accumulation has a cost, because Kimi reads it back
when its server starts and the launcher's own prompt measurement reads it too.
`HARNESS_STATE_RETENTION_DAYS` in `.env` bounds it in days — `0`, the default,
keeps everything. A non-zero value prunes only the agent's own session logs and
event records, never project files, and always keeps the newest session of every
workspace so a resumed conversation is not the one that went; a pruned session
does leave Kimi's own history list, which is why the default is to keep, and why
the launch prints what it removed. Reading that history is the other half:
neither the automatic measurement nor `./prompts.sh --live` exports the directory
any more, they name the logs they want and copy those alone.

Before Kimi starts, a network-isolated root initializer repairs volume ownership to the configured agent UID/GID and stages operator-controlled content
into those volumes: the rendered runtime `AGENTS.md` and `SYSTEM.md`, the merged
MCP declaration, and the selected skills/agents/tools tree. It then writes
`config.toml` by overlaying the user-owned keys from whatever the volume already
holds onto the freshly rendered baseline, and writes Serena's global
configuration from `runtime/serena-config.yml` into the Serena volume so that a
session cannot leave the language server selection altered. Those two are
agent-owned and re-pinned at every launch instead of flagged, because the tool
that owns each file rewrites it through its own directory and an immutable flag
would make that fatal at first use. Everything else it stages is root-owned and
readable but never writable by the agent; the three files inside the agent-owned
Kimi home additionally carry ext4 per-file immutable flags, because owning a
directory lets you unlink anything in it regardless of the file's
owner. That is what allows the Kimi home volume to be writable at all. The
initializer mounts only its own script, the staging inputs, and those volumes: no
workspace, Docker socket, network, or credentials. Kimi itself remains non-root
with all capabilities dropped.

`runtime/config.toml` is the commented source of truth for the static half of
generated settings; the model and provider tables are appended to it from the
resolved plan, so `default_model`, every `[models.*]` window, every
`[providers.*]` base URL, and `[secondary_model]` arrive from `./models` and
`./providers` rather than from that file. The user-owned keys are declared in
`runtime/config-policy.json` and currently cover only thinking, telemetry,
background-task, and experimental UI controls. Every other key is policy: a UI or
`/config` edit that changes one is silently re-pinned at the next launch, because
the proxy's provider lane cannot be negotiated from inside the sandbox. That
includes the default model, the pinned subagent model, permission mode, plan mode,
skill and agent directories, provider definitions, model context sizes, the
`[[hooks]]` rule that briefs a session about a degraded service check, and the
`[subagent]`/`[swarm]` `timeout_ms = 0` that keeps subagent runs uncapped by wall
clock. Widen `runtime/config-policy.json` deliberately if you want the UI to own
another key — but note that making `default_model` user-owned again would let an
in-session `/model` choice survive a restart and drift away from the plan the
proxy enforces. A stored `config.toml` that cannot be parsed is renamed to a
timestamped `.unreadable-*` file and replaced with the baseline rather than
starting Kimi with broken configuration.

Model provider credentials, the per-instance base URL, and the internal proxy
token are regenerated each launch and are never read back from the volume.

## Customising the session context

Two documents carry instructions that are not the user's prompt, and both are
yours to edit in the project root:

| file | what it becomes | who receives it |
| --- | --- | --- |
| `SYSTEM.md` | the session's system prompt | the primary agent |
| `CONTEXT.md` | the runtime operating contract, installed as `AGENTS.md` in Kimi's home | the primary agent and every subagent |

Each is loaded the same way: the file is used if it exists, and Kimi's or this
harness's own text is used if it does not. `SYSTEM.md.example` and
`CONTEXT.md.example` are written documentation of those conventions and are
**never loaded** — an `.example` file is an example, and a harness that quietly
read it would make a surprise of the one file the operator expected to be inert.
`CONTEXT.md` falls back to `runtime/AGENTS.md`, which is this harness's own
contract; `SYSTEM.md` falls back to Kimi Code's built-in prompt, which the
harness reaches by staging a `${base_prompt}` wrapper rather than by copying the
text out of the binary.

An empty file is a decision, not a missing file: existence picks the authority and
emptiness picks the payload, and only an absent `SYSTEM.md` can reach Kimi's own
built-in prompt. [docs/prompts.md](docs/prompts.md) states the resulting four rows
and why the deliberately-empty case stages a lone period rather than nothing. The
consequence for the panel is worth naming here: a block whose file is there but
empty opens as `off`, because that emptiness is an answer the panel has to show.

Both documents are written into the instance runtime directory by
`tools/render_runtime.py`, passed to Compose as `KIMI_SYSTEM_MD` and
`KIMI_RENDERED_AGENTS_MD`, and installed by the root-only initializer as
root-owned, mode `440`, immutable files. Editing them and restarting changes the
agent's instructions; the agent cannot change them from inside a session, so a
mid-session edit does nothing until the next launch.

### What the startup panel adds

`./start.sh` shows the composition as one map inside its modal: both the documents
above and every block the harness can add, each row with its resolved size. The
guides are the composition — a source that appears inside more than one parent gets
a `▶` at the joint, and a source some other file fully supersedes keeps its row but
goes dim with a hollow mark, so you can see what you are not getting. Both halves
answer to the same marks: a row you hold is a `[x]` or a `[ ]`, and a row that only
reports is `-x-` or `- -`. The sentence explaining a row is not stacked under it —
it appears beside the map in a detail pane while the window is wide enough for one,
and in the band under the status line when it is not — so the map itself stays short
enough to read as a map. Your changes are remembered for the next launch.

Run `./prompts.sh --configure --enable ID --disable ID --static ID=STATE` to
change them without starting a session (`--configure` alone only prints the current
selection), or `./prompts.sh --show` to see what an unattended launch will apply — it
prints both halves, the two documents and the nine add-ons. A launch with no
terminal cannot prompt, so it prints the remembered selection instead of asking.
`./prompts.sh --live` reads what the running session's model actually received, and
`./prompts.sh --vars` lists every placeholder a prompt file may hold and who
resolves it.

`auto` is the rule in the section above; `on` and `off` are this session's
overrides of it, and neither one edits anything — both files stay on disk exactly as
they were. [docs/prompts.md](docs/prompts.md) gives the row each override selects
and why. No `.env` or `HARNESS_*` variable governs either document, so this tree is
the only place to reach them, and the choice arrives intact because the launcher
exports the generated `runtime.env` before Compose is given `.env`, which keeps the
launcher's own paths above it.

Sizes in that tree are token counts, which is the unit the context window is
denominated in, each shown against the input cap of the lane serving that audience. A
number marked `~` is the harness pricing its own text before Kimi has rendered
anything; a bare number is a real request measured from this workspace's own session
logs, so it describes the previous launch rather than this one, and it ages on screen
instead of being presented as current. Kimi's framing cannot be priced without having
been seen, which is why a first launch shows `?` for the whole figure.

The blocks are the ones generated from this repository's own definitions rather
than written by you:

- **Usage limits** and the **per-model lane table** state the numbers derived
  from `./models` and `./providers`, which are the numbers `model-proxy`
  enforces. The table is for the primary agent, which is the one that decides how
  to fan out; the limits reach every lane, because every request spends them.
- **Parallelism guidance** is for the primary agent only, since a subagent cannot
  start one.
- **Module guidance** is each selected module's own `AGENTS.md`, which has no
  other route to the agent.
- **Skills, subagent roles, the full skill listing, and the permission banner**
  are the Kimi settings that decide which capabilities load at all.

Switching a block off changes no limit: the proxy enforces the same plan either
way, and the agent is simply no longer told what that plan is. Switching every
block off and both documents off is the tabula rasa, askable in one screen with no
file editing — what reaches the model is your own prompt and the tool schemas,
nothing else.

### Placeholders

`SYSTEM.md` is the complete prompt for the primary agent, and two modes are
equally supported. Include the literal `${base_prompt}` where you want Kimi
Code's own built-in prompt and your text amends it, which is the pattern
`SYSTEM.md.example` demonstrates. Omit the placeholder and your text *is* the
prompt, replacing Kimi's built-in one outright.

Substitution happens after the harness strips comments, so every variable is
available in either mode: `base_prompt`, `role_additional`, `product_name`,
`reply_style_guide`, `notify_user_guidance`, `os`, `windows_notes`, `shell`,
`cwd`, `cwd_listing`, `agents_md`, `additional_dirs_info`,
`additional_dirs_section`, `skills`, `skills_section`, and `plugin_sections`.
That is deliberate power: much of what makes the built-in prompt useful arrives
through those variables rather than being fixed text — the working directory and
its listing, the applicable `AGENTS.md` files, the skills listing, and the plugin
sections. A replacement prompt that does not name them loses them, so name the
ones you want.

Five more names are resolved by the harness before staging rather than by Kimi.
`${harness.date}` expands to today's date, and `${kimi.system_default}`,
`${kimi.coder_role}`, `${kimi.explore_overlay}`, and `${kimi.task_agent_prefix}`
expand to Kimi Code's own built-in blocks read from the running image, so you can
quote a piece of it instead of copying it.

Substitution replaces *every* occurrence, so mentioning `${base_prompt}` twice
would make the whole built-in prompt appear twice. A misspelling would otherwise reach the
model as literal text with no error anywhere to be seen, so the launcher refuses
to start on a `${...}` within two characters of a real name, and on a duplicated
`${base_prompt}`. Every other `${...}` passes through untouched, and anything
inside a code span is exempt — quoting `$HOME` in an example is prose, not an
intention.

`<!-- ... -->` comments are stripped from both files before staging, which is
what lets `SYSTEM.md.example` and `CONTEXT.md.example` explain these conventions
in the place you would look for them. A comment is invisible in a Markdown reader
and fully visible to the model, so write them freely in `SYSTEM.md` and `CONTEXT.md`
and pay nothing for them.

Stripping happens before anything is measured, so the file you edit is not the
byte count you are charged for. A `CONTEXT.md` that reads as 12 KB in your editor
and costs 4 KB on the panel is behaving correctly; `wc -c` describes your draft,
and `./prompts.sh --show` describes the prompt.

## What the agent can see of the host

Bind sources appear verbatim in `/proc/self/mountinfo`, which is world-readable
and cannot be hidden from the container that owns the mount, and named-volume
sources appear as `/docker/volumes/<project>_<name>/_data`. The agent therefore
always learns the exact `WORKSPACE_PATH` and the Compose project name. The workspace
path normally sits below your home directory, so your account name is included;
choose a workspace path without it if it must stay private. Approved extensions
appear as named-volume subpaths and do not disclose the harness checkout location.

The agent's own durable state is behind named volumes, and so is everything the
launcher renders: the rendered configuration, the resolved policy plan, and the
generated secret filenames under `.local/runtime/` reach no container the agent
can see. Approved agents, skills and MCP declarations reach their own named volume
through a stream rather than a host bind. `tools/compose_hygiene.py`
refuses every agent bind except the workspace, including any bind in any container that contains
the credential directory rather than sitting inside it, so an overlay cannot
acquire that view either.
The prompt archive and the proxy's log directory are two of those instance-directory paths,
and each is a host bind of `model-proxy` rather than of the agent, so the agent can read
neither and can learn the host name of neither.
Set `COMPOSE_PROJECT_NAME` to something neutral if the default
`kimi_code_<instance-id>` name is not one you want published inside the
sandbox.

## Optional host limits and cleanup

Service-local ingress, queue, metadata, transfer, PID, tmpfs, and log bounds are
always enabled. CPU and RAM needs vary widely with compilers and model sizes, so
host-wide ceilings are opt-in: the launcher appends `compose.limits.yaml` to the
Compose files whenever that file exists, and `compose.limits.yaml.example` is the
template it starts from.

This checkout carries a tuned `compose.limits.yaml`, so the ceilings apply from
the next restart. It is tuned for one machine — a Docker Desktop virtual machine
of 12 vCPU and 8 GiB — and Compose reads it on every launch, so a change lands on
the following restart rather than the current session. Re-tune it after any change
to the VM's resources, and treat the memory caps as headroom rather than budgets:
a cap that fires is the kernel killing a process mid-run, and a killed test parent
is how an abandoned terminal child was left behind this stack once. The file is
yours to un-ship: it is read by existence alone, so deleting it returns the stack
to running unbounded, exactly as before.

Two resident walkers need telling about `.local/`, because that is where the
launcher and agent sessions put scratch and it grows far past the repository
itself. `git` and ripgrep already honour `.gitignore`. The language server does
not: pyright reads `pyproject.toml` or `pyrightconfig.json`, so `pyproject.toml`
carries an `exclude` list for it. If you add another tool that indexes the
checkout, check whether it needs the same treatment.

Nothing in `.local/` is project source — it is ignored wholesale, so no file
below it is recoverable from Git — but two parts of it are load-bearing and only
two. `.local/runtime/<instance>/` is swept by name around every launch, with the
cache salt deliberately excepted, and `.local/workspaces.json` is never swept.
Anything else at the top of `.local/` is declared by no document and matched by
no sweep: it is residue from a session that wrote scratch into the checkout
instead of the container's own `/tmp/agent-state`, and it accumulates until
someone removes it by hand.

The launcher reports its instance ID. Generated runtime material for that
instance lives below `.local/runtime/INSTANCE_ID`; replaceable native module installations live
below `.local/runtime/INSTANCE_ID/module-data/<module>`. Stop the matching stack before removing
either directory. Never delete the workspace as part of cache cleanup.

`.local/workspaces.json` is not cache and must not be swept with it: it is the list of workspaces
this checkout has been pointed at, and it is the only record of which directory an unattended launch
should mount. Removing it does not free anything worth having — it costs you the recent list and
leaves `--non-interactive` with no workspace to start.

An ordinary `launcher.lock` file may remain after a crash; advisory locking
makes an unlocked file harmless. Both macOS and WSL2 use Python's advisory
locking support; no separate `flock` command is required. If a launcher reports
another owner, stop that exact launcher first. Do not delete an active lock file
or remove the project, workspace, or the entire `.local` tree as lock recovery.

The host scripts report a file, line, and exit status for unexpected failures.
`start.sh` also checks that Docker is ready before selecting releases. Optional
module settings are documented with each module.

The release selector and the ComfyUI lock resolver use Python's verified HTTPS
context. On macOS, if Python has no default CA certificates, they load the
system bundle at `/etc/ssl/cert.pem` for release metadata, checksum, and
requirements downloads. Existing trust stores and explicit `SSL_CERT_FILE` /
`SSL_CERT_DIR` environment settings take precedence. For an
organization-specific CA bundle, export `SSL_CERT_FILE=/path/to/ca-bundle.pem`
before launching. Certificate and hostname verification remain enabled.

## What Docker does and does not protect

The agent normally runs without root privileges in a read-only container. UID
and GID collisions are resolved by reusing numeric base-image identities rather
than deleting accounts. The Docker socket and host filesystem are not mounted.
Its writable bind mount is limited to `WORKSPACE_PATH` and any explicitly
validated module mounts.

The workspace is intentionally not protected from the agent. The agent also has
network access, so Docker cannot prevent workspace exfiltration or unsafe
downloads. Use a dedicated workspace, retain manual approval mode, and monitor
tool calls.

Native module processes run with the host user's permissions. Read each module's
security boundary before enabling it. Modules are operator-trusted harness code,
not workspace-supplied plugins; install or edit them only while stopped.
