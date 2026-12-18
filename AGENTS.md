# Harness maintenance instructions

This repository defines the Kimi Code sandbox and policy harness.

`runtime/AGENTS.md` is the authoritative runtime operating contract.

## Two roles, and only one of them is stale

The workspace the operator chooses on the launch screen may be another clone of
this same repository, and right now it is. One directory can therefore be the
harness source under review *and* the live workspace the running stack mounted,
so keep the roles apart, because the safe inference runs in one direction only:

- **Tracked files are source, not the running system.** The live stack rendered
  its configuration from its own clone before this session began, and it cannot
  see an edit made here.
- **Untracked content is live.** The operator's project files, whatever a
  concurrent agent is writing, and everything below `.local/` belong to the
  workspace this session is working in. Do not reason from "this checkout is not
  what is running" to "the state in it is therefore dead residue". For anything
  untracked that inference is backwards, and acting on it deletes real work.

## This checkout is not the running instance

The live stack was started from a *different* clone of this repository on the
host, and it rendered all of its own configuration from that clone at the moment
it was launched. This checkout is where work is done and reviewed; it is not what
is running, and the running instance cannot see an edit made here.

Consequences worth internalising before spending a turn on them:

- Nothing changed in this checkout affects the session changing it. Not a lane
  label, a limit, a route, a credential, a prompt block, or a proxy behaviour.
  Every one of them is read from configuration staged before this session existed.
- Never try to restart, reload, or re-point the stack from inside a session, and
  never answer a question about current behaviour by running this checkout's code
  and reporting the result as what is live. The two answers differ, and only one
  of them can be verified from in here.
- Generated launcher state is never written into the workspace. `harness_instance`
  in `tools/runtime.sh` puts the instance directory under `${HARNESS_ROOT}`, and
  its id digests that root, the canonical workspace, and the platform. So a
  `.local/runtime/<instance>/` found *here* belongs to some launch that used this
  path as its harness root, not to the stack serving this session, and the live
  one sits in the other clone where nothing in here can reach it. The
  trustworthy record of what the live instance was told is that clone's own
  staged documents and resolved plan: when those matter, say so and ask, rather
  than reconstructing them from a directory that merely looks like them.
- Not live is not the same as inert, and neither is it safe to delete. Such a
  directory can still hold a real provider key and the internal tokens, owned by
  the very account the agent runs as, and no later sweep will reach it, because a
  launcher sweeps only siblings under its own root. Never open those files to
  learn whether they still work: report the residue and let the operator decide.
- The harness keeps no working files inside the project. The agent has exactly two
  places to write outside it: `/tmp/agent-state`, which is container tmpfs and dies
  with the stop, and `/home/agent/.local`, a named volume for scratch that has to
  outlive one launch. Give it that second home deliberately — it is ext4 inside the
  VM, so it neither pays a round trip per stat nor reports the flapping ownership
  that makes the virtiofs workspace expensive to walk and breaks `git status` there.
  The launcher also deletes the `.agent-state/` directory an older revision left in
  the workspace, so a tree checked out here is the project's own and not harness
  state. What that leaves unsaid is the trap: nothing sweeps the top level of a
  workspace's `.local/`, and nothing ever should, because `.local` is the standard
  Unix user prefix and for any project but this one that tree belongs to somebody's
  `$HOME`. Scratch a session parks there therefore accumulates for good — one such
  tree grew past five gigabytes, three quarters of it a single re-downloadable
  database held twice — which is why the durable scratch volume exists rather than
  why a sweep would be unsafe to add. Never send an agent's outliving scratch into
  the project on the theory that the operator will commit it: that is how the tree
  filled.
- Report work as "shipped, takes effect on the operator's next launch". The
  update cycle is external and manual: commit and push from this clone, pull in
  the running clone, stop the stack, start it again. Do not claim a change is in
  force, and do not treat observed in-session behaviour as evidence that a change
  here did or did not work.

`./models` and `./providers` are the only place model facts and provider policy
are stated; `docs/models-providers.md` is their schema contract, in the same
relationship `docs/modules.md` has to `./modules`. Do not add a model name,
context window, concurrency ceiling, or policy percentage anywhere else, and in
particular not to `.env`. When NRP republishes its terms, one edit to
`providers/nrp/provider.toml` must be enough.

Model definitions live at `models/<provider>/<model>/model.toml`, and the model
identifier is that qualified pair, because one model name can be served by more
than one provider and the two servings differ in every way the resolver cares
about — window, credential, host floors, download. Do not collapse them into one
manifest with a provider switch: the directory is what makes dropping a provider
drop its models, which is also the entire mechanism behind host-capability
gating.

A provider that runs models on the operator's own machine (`local_mps`, and the
planned `local_cuda`) states that in `requires`, and every model under it needs an
`[install]` block plus a `weights.lock.json` pinning one Hugging Face commit and
the SHA-256 of every file. Weights are never versioned and never fetched with a
package: they land in `models/<provider>/<id>/weights/`, ignored by git and by
`.dockerignore`, verified at download time by `tools/local_llm.py`, and reported
`Ready` only once those digests have been matched and recorded beside them. Never
weaken that reporting to "the files are there": a correctly sized wrong file is
the exact failure a digest exists for. A local model server runs **on the host**,
outside every container limit, because a Docker VM has no access to the GPU or to
unified memory — the same reason the ComfyUI MPS backend does — so its origin is
`host.docker.internal`, its listener must be reachable from the VM rather than
loopback-bound, and the session credential the proxy mounts is the same token the
engine is started with. Managed `native_context` models retain quant-specific
installed-RAM and disk eligibility floors plus backend requirements. These static
requirements determine which models are offered. Eligible models use full native
windows and explicit provider-owned slots; available RAM, RSS and projected memory
must not resize or limit them. Allocation and paging belong to the OS/backend.

**Engine selection is a manifest fact, never a runtime decision.** A version-3
managed provider declares one or more named `[execution.profiles.<id>]` tables,
each naming its own `engine`, and a version-3 model selects exactly one with
`[serving] profile`. A provider offering several profiles declares no default, and a
model that omits `[serving]` fails to parse rather than receiving whichever profile
sorted first. Never add automatic backend, weight or precision selection. Dispatch
is by declared engine kind through `tools/local_engines/`; an adapter owns seven
operations (provision, identity, artifact validation, launch, status normalisation,
status verification, compute canary) and owns no policy — the resolver decides
windows, slots and residency, and the adapter reports whether the engine agrees.
Do not make an engine implement a harness endpoint to satisfy the contract:
llama.cpp answers `/props` and is normalised through its adapter. `build_commit` is
optional in the plan because a library-resolved engine has no build number; use the
structured `identity` record instead.

**Readiness is a computation, not an endpoint reply.** Publish an engine's
readiness receipt only after an authenticated generation has produced content, and
after a model declaring `tool_use` has returned a tool call for a forced one.
Assert no specific answer string. A token count must come from the same
chat-preparation path that generation uses. `proxy/local_engine_contract.py` is the
single standard-library vocabulary for completion outcomes because the launcher,
the proxy and the worker all read it and only the proxy may have aiohttp — do not
fork that vocabulary into a second definition. Authority is split: the proxy decides
whether the client received a usable completion, the engine decides whether it is
fatally broken, and a healthy metadata observation must never clear a latched
failure. Latch only on real damage (in-band error objects, framing failures), never
on an empty or truncated answer, and refuse a latched engine before it reaches the
wire. Never introduce a wall-clock cap on a local generation to fix a hang: a
slow-but-healthy native-context prefill is the exact thing such a cap would kill.
Progress-based leases and attempt bounds are the shape, and both stay disabled
until native measurement selects a value.

**MLX specifics.** Its wired-limit, cache-limit and memory counters are
process-global with no device or scope argument, so one engine per process is what
makes a bounded-wiring split meaningful, and the frontend must be a separate
process from the executor so status and counting stay answerable during a
generation. Process isolation guarantees listener liveness, not GPU reference
release — the worker still owns synchronisation before declaring a slot free. MLX
wheels require macOS 14+, which is a floor of the dependency set. Provision into
`.local/runtimes/mlx/<identity>/` atomically, install only with `--require-hashes`,
never into the operator's Python, and never treat a directory lacking its completion
marker as installed.

When changing model, provider, concurrency, context, or proxy behavior:
- preserve compliance with every rule the selected providers publish, and keep
  the resolver's derived limits the largest those rules allow rather than
  hand-picking smaller ones;
- keep the three lanes on separate routes, providers and model aliases, and let the
  reservation gate decide which of them may overlap: a request runs alone only when
  the price it is admitted at reaches its provider's exclusive threshold, and that
  price is the live request's own estimate capped by the lane reservation, never a
  property of the lane name;
- keep `agent_lane` a launch-time designation of which lane the main agent opens on,
  rendered into `default_model` and validated against the plan at every policy
  refresh; the selection never removes a route, and nothing may attempt to rewrite
  Kimi's live configuration to move a session between lanes;
- keep `[secondary_model]` a lone `default_model` naming the subagent lane: that one-entry
  pool is what pins every Agent, AgentSwarm and tower child, and the retired `force` key
  must not return, because Kimi has ignored it since 2.5.0 and warns on a configuration
  that still sets it. `scripts/select_versions.py` keeps that release as its floor so no
  older binary is ever handed this table as a suggestion;
- verify proxy policy against the Kimi configuration the launcher staged, which is
  the only one the proxy can see;
- never place real model credentials in the kimi-agent container, and mount a
  credential only into `model-proxy`, through the generated secrets fragment for
  the credentials this selection actually uses;
- preserve strict `/primary`, `/long`, and `/subagent` route separation, with
  only the lanes in the resolved plan routed at all;
- keep retries outside scarce permits during backoff;
- keep rate admission outside permit holds too, so waiting on a rolling ledger
  books neither kind of capacity;
- derive fixed-envelope reservations from the rendered Kimi input target plus
  output clamp; native local lanes reserve one engine slot and allow generation
  within remaining actual context. Revalidate the staged configuration per request
  and fail closed on drift;
- never reintroduce a hard-coded subagent or swarm wall-clock timeout in
  `compose.yaml`. Unlimited is expressed only as `timeout_ms = 0` in
  `runtime/config.toml`, where the launcher re-pins it, because those tables are
  not user-owned; the equivalent environment variables outrank the file and
  reject zero.
- keep the persistent private cache salt out of logs and tracked files.

Generated runtime files belong only under
`${HARNESS_ROOT}/.local/runtime/<instance>/`: the harness root, not the workspace.
The one exception is `${HARNESS_ROOT}/.local/runtimes/`, which is the second
deliberately-persistent name in that tree — beside `.local/workspaces.json` — and
holds the fetched host binaries (the pinned `llama.cpp` build) that take minutes
to download and nothing a session owns. It carries no key, is never swept by
`harness_sweep_secrets`, and must never hold generated *configuration*, a plan, a
credential, or anything instance-scoped: if it is instance state it belongs under
`.local/runtime/<instance>/` and dies with the launch.
The launcher refuses to mount a workspace that holds its own root, so the two can
never be the same directory — but a workspace that is a second clone of this
repository has a `.local/` of its own, and it is not that directory. Do not write
credentials, rendered provider configuration, the resolved policy plan, approval
manifests, bridge private keys, or launcher locks into the workspace.

The workspace itself is chosen on screen by `./start.sh`, never in `.env`. The
instance identity digests the canonical workspace path, so the answer has to
exist before the instance directory does and cannot be stored inside it: the
recently-used list is the one file that deliberately outlives an instance, at
`.local/workspaces.json`, written by `tools/workspace_registry.py`. Keep it
there and keep it out of every sweep — an unattended launch and the read-only
entry points (`./shell.sh`, `./extensions.sh`, `./prompts.sh`) resolve the
workspace from it, so deleting it does not clean state, it removes the only
record of what to mount. `tools/workspace_choice.py` is the one thing that asks,
and it prints exactly the chosen path on standard output: keep every diagnostic
of its own off that stream, or the launcher captures it as a path. The question
is drawn on the terminal standard input belongs to, not on that stream, because
the launcher reads the answer through a command substitution and standard output
is therefore a pipe for every interactive launch — nothing may decide whether to
ask by testing it.

Anything under that directory that can carry a key is swept at the start of a
launch as well as at the end, because a launcher that is killed outright runs no
shutdown; `harness_sweep_secrets` in `tools/runtime.sh` holds that list and is the
only place to extend it. The start-of-launch pass covers **every** instance
directory under `.local/runtime/`, not only the one this launch will use: the id
digests the checkout path and the workspace path, so a clone that has moved or been
re-pointed orphans its whole previous directory and nothing later ever names it.
`harness_sweep_stale_instances` decides which siblings are safe to touch by testing
whether the launcher lock is actually held, via `tools/instance_lock.py`, and never
by the `pid=` line inside it — that number belongs to a stranger after a reboot.
Never add a file to the sweep that is meant to persist — the cache salt is the
standing example of why, since rotating it silently invalidates every cached
response.

Project agents, skills, and MCP configuration must pass `extensions.sh`
approval and remain mounted read-only during a running session. Ordinary
project `AGENTS.md` guidance remains part of the writable workspace.

Do not reintroduce legacy `.agent/`, `.agent-container/`, `SAFE_CONTEXT`,
or `KIMI_MODEL_*` configuration.

## Agent state and settings

Kimi's home is a writable named volume because the UI saves `config.toml` with a
temporary-file rename. Never bind-mount a host file into `/home/agent/.kimi-code`
again, and never make that whole path read-only.

The root-only `agent-state-init` one-shot owns that volume's protected content:
it stages runtime files, merges the user-owned keys from
`runtime/config-policy.json` over the rendered baseline, and sets ext4 immutable
flags. Keep every file that carries provider policy re-pinned at launch rather
than trusting in-session edits, keep the policy merge default-deny, and keep the
initializer failing closed if the flags are not honoured.

Two harness-owned documents carry instructions that are not the user's prompt:
the project-root `SYSTEM.md`, staged as Kimi's system prompt, and the
project-root `CONTEXT.md`, staged as the runtime `AGENTS.md` every lane reads.
Each resolves in two tiers and no more: the operator's file if it exists,
otherwise this harness's own text (`runtime/AGENTS.md` for `CONTEXT.md`, and for
`SYSTEM.md` a `${base_prompt}` wrapper that lets Kimi supply its own built-in
prompt). `.example` files are documentation of these conventions and must never
appear in a fallback chain — an operator who deletes or ignores an `.example`
file is entitled to believe it inert. Existence decides authority and emptiness
decides payload: a non-empty file is amended by the enabled add-ons, an empty one
leaves the add-ons as the whole prompt, and an empty one with no add-ons stages
the `EMPTY_PROMPT_SENTINEL`, because Kimi Code discards a prompt that is blank
once trimmed and would silently reinstate its own. Only an absent `SYSTEM.md` may
reach the built-in prompt. Amendment and replacement are both supported: a file
bearing `${base_prompt}` wraps Kimi's prompt, one without it replaces that prompt
completely. Do not copy the built-in prompt into either file — use the
placeholder, the `${kimi.*}` names that extract the individual built-in blocks
from the running image, or the template variables Kimi would have expanded.
`<!-- ... -->` comments are stripped before staging so the tracked defaults can
explain themselves without costing tokens in every request.

Whatever is chosen is staged through the same protection, so never make it
writable from inside the session. The add-ons — the generated usage limits, lane
table, parallelism guidance, and module guidance — are selected on the launch
panel, which is the only control: no `.env` variable governs session context, and
`tools/prompt_context.py` reads `prompt-context.json` from the instance runtime
directory rather than the environment. Never reintroduce an opt-out variable.
Appending is what keeps the workspace sacrosanct. Nothing in the harness writes
the workspace's `AGENTS.md`: that file belongs to whatever project the agent is
working on, so never reintroduce a managed section, a marker pair, or any other
generated block there.

`runtime/AGENTS.md` is the most token-bound of the two: it is composed into the contract
every lane reads on every request, and `tests/test_prompt_guidance.py::SizeFenceTests`
bounds it with a ceiling of 2,500 and only a narrow band beneath, so it runs with almost
no headroom. Neither file is addressed to whoever maintains them, so maintenance prose
belongs here rather than there: a sentence added to the runtime contract is paid for on
every request in every lane, including the sentence explaining why it was added. When a
tracked default genuinely has to explain itself to a reader who is also an agent, use a
`<!-- ... -->` comment, which is stripped before staging and so costs nothing.

`kimi-agent` must receive no host binds other than the workspace. Approved project
extensions are streamed into a root-owned named volume and mounted as read-only subpaths.
Bind sources are visible in the agent's mount table,
so never mount a path that names credentials, instance identities, or operator
directories. `tools/compose_hygiene.py` enforces this against the fully resolved
launch configuration, and `tests/compose-config.sh` runs it again over the core
files, the generated approved-extension fragment, and every module overlay. It
also requires every published port to be bound to `127.0.0.1` and every container
to keep a read-only root filesystem. Stage module-owned files into a named volume
with a root-only one-shot instead of adding a bind.

## Persistent workspace contract

Module application code belongs in replaceable images or private native runtimes.
Persistent paths declared by modules must survive upgrades, deselection, and
module deletion. Never remove user data during workspace initialization.
Module-specific operating instructions belong inside the module.

Durable *host* state other than the workspace has exactly two homes, and which one a
file belongs to is decided by who has to read it. Generated configuration, plans and
credentials stay under `${HARNESS_ROOT}/.local/runtime/<instance>/` and die with the
launch, because a stale one silently governs. Observation that a running container
must keep across launches stays on the `harness-state` volume
(`/home/agent/.local/...`) - the reviewed MCP manifest's absorbed interface drift
(`mcp-drift.json`) is the standing example, because the checker inside the container
is both the only writer and the only reader. Never move such state into the workspace,
and never make it a second copy of a reviewed input: absorption records what one host
has already seen and grants nothing, so the tracked manifest remains the only place a
human approval is expressed.

## Dependency and release policy

Fetch third-party applications and dependencies from official upstream sources;
do not vendor their packages or source distributions in this repository.

Resolve selectable releases to immutable commits or verify their published
SHA-256 digest. Keep GPU-framework and custom-node dependencies pinned and
update them deliberately. Do not install unreviewed custom-node dependencies at
service startup.

Update `dependencies.lock.json`, the applicable hash-checked requirements lock,
`container/package-lock.json`, and module dependency/compatibility metadata with the
dependency they describe. Every compatibility entry must have current backend,
requirements, and custom-requirements digests plus backend-specific smoke-test
evidence.
