# Security model

This harness treats the workspace, project-supplied agent extensions, model
responses, upstream HTTP responses, downloaded media, and module application extensions
as untrusted input. Host credentials and generated service credentials remain
outside the workspace. Services receive only the credentials and networks they
need.

## Supported deployment boundary

The core supports macOS and Linux/WSL2 on arm64 or x86-64. Modules enforce their
own platform requirements. The
Compose services are a local single-user development environment; do not expose
their ports on a shared or untrusted network.

The launcher creates an instance identity from the canonical project root,
canonical workspace, and platform. It prevents concurrent ownership of that
instance, records bind-path identity before Compose starts, and verifies it
again immediately before launch. Generated secrets and rendered configuration
are stored with restrictive permissions below `.local/runtime/INSTANCE_ID` and
removed when the launcher exits.

The workspace is chosen on screen rather than read from a configuration file, and
is validated before the launch continues: it must be an absolute path below the
filesystem root, must be a directory, must be readable and writable by the
launching account, and symlinks are resolved to their target first. The launcher
also refuses any directory that *holds* the harness checkout or the account's
home — not merely the two themselves, since the parent of the checkout is the
easier mistype and mounts the same credentials. Both layers check it: the screen,
so the operator hears it while they can still change the answer, and the launcher,
because `WORKSPACE_PATH` in the environment is a hand-written thing. Recently used workspaces are remembered in
`.local/workspaces.json`, outside the instance tree because it selects the
instance; the paths in it are the same ones the agent can already read out of its
own mount table, so the file holds nothing the sandbox does not already see.

## Agent filesystem permissions

Kimi keeps its configuration, sessions, and OAuth state in its home directory
and writes its settings file with a temporary-file rename. That directory
therefore has to be writable, and a `:ro` bind over the settings file makes the
rename fail with `EBUSY`, which the UI reports only as an unrecognized I/O
error. The harness resolves this with staged volumes rather than a permissive
mount:

- the agent's home, Serena cache, and runtime-asset mirror are Docker named
  volumes, and the agent sees no host path behind them except the workspace;
- a root-only, network-isolated one-shot initializer runs before the agent. It
  owns the staging content, repairs ownership to the agent UID/GID, and is the
  only service with `LINUX_IMMUTABLE`, and the only one in the core stack taking
  `FOWNER`. The search overlay's own root one-shot, `searxng-init`, also takes
  `FOWNER` to chown and chmod its cache volume; it holds no `LINUX_IMMUTABLE` and
  touches no agent-owned path;
- staged content is root-owned, readable only through the agent's primary group,
  and never writable by the agent. The tree in the runtime-asset mirror volume
  and the empty placeholder volumes for user-scoped agents, skills, and plugins
  are protected by that ownership and mode, because their parent directories are
  root-owned;
- the three operator files that live inside the agent-owned Kimi home
  (`AGENTS.md`, `SYSTEM.md`, `mcp.json`) additionally carry the ext4 immutable
  flag, set by the initializer after it writes them. Ownership and mode cannot
  protect them: unlinking is governed by the ownership of the containing
  directory and not of the entry, so an agent that owns its home can delete a
  root-owned file inside it, as the module docstring of
  `container/initialize-agent-state.py` records. The flag survives the container and outlives the
  session, and the agent cannot clear it because it does not hold
  `LINUX_IMMUTABLE`. Staging fails closed if the volume filesystem does not
  honour the flag;
- Serena's global configuration is staged the same way but is intentionally *not*
  flagged: `runtime/serena-config.yml` becomes `serena_config.yml` in the Serena
  volume, agent-owned mode `0600`, because Serena re-saves that whole document
  when it registers a project and an immutable flag would turn its first use
  into a fatal error. What protects the content is that the initializer
  overwrites it at every launch, so the language server selection stays the
  launcher's: it names the `pyright-langserver` built into the image rather than
  one uv downloads into a `$HOME` that is read-only here. A session cannot
  redirect a language server through the workspace either, because project-level
  `ls_specific_settings` is honoured only for a trusted project path and the
  staged configuration pins `trusted_project_path_patterns` to an empty list
  even though Serena's own default would trust every path;
- the prompt records the harness keeps beside the rest of its per-instance state —
  the panel's choices (`prompt-context.json`), the digests of what was staged
  (`prompt-sources.json`), measured prompt sizes
  (`prompt-measurements.jsonl`), and Kimi's built-in blocks read from the image
  (`kimi-prompts/literals.json`) — are mode `0600`, never mounted into the agent,
  and hold no credential: the history file records byte and token counts, never prompt
  text. Reading it requires the same copy `./prompts.sh --live` makes — the agent's Kimi
  home, out of the container, because `profile.bind` records live only inside the
  session — and that copy does contain conversation text, so it is staged under
  `.local/runtime/<instance>/` and deleted before and after, including by the launcher's
  exit trap;
- policy that the agent is allowed to change is confined to the user-owned keys
  listed in `runtime/config-policy.json`. Everything else in `config.toml` is
  re-rendered from `runtime/config.toml` at each launch, so an in-session edit
  of model, context, concurrency, or provider settings is reverted on restart
  instead of being trusted.

`no-new-privileges` and dropped capabilities stay in force, and the agent
remains non-root on a read-only container filesystem. The state volumes are
mounted read-write, and Compose offers no mount-option syntax for adding
`noexec` to a named volume, so the boundary here is content, ownership, and
file flags rather than mount options. Do not replace the immutable staging with
a `:ro` bind over a file the agent must write, and do not grant the agent
container `LINUX_IMMUTABLE`, `FOWNER`, or write access to the initializer's
staging inputs.

## Host information disclosure

Bind sources are listed verbatim in the world-readable
`/proc/self/mountinfo` inside the container, and Docker gives no mechanism to
hide a mount that the container needs. The same applies to named-volume
sources, which appear as `/docker/volumes/<project>_<name>/_data`. The agent can
therefore always learn the exact host path of its workspace and the Compose
project name, and it can learn the harness checkout path whenever the workspace
has approved project-extension snapshots.

The workspace path normally sits below the operator's home directory, so the
account name is part of what the agent can see. Keep account names and other
sensitive path components out of the workspace location, out of the harness
checkout location, and out of `COMPOSE_PROJECT_NAME`. Everything else in the
harness root, including the instance directory, rendered configuration, and
generated secret filenames, is no longer visible in the agent's mount table.

Treat anything the agent can read in `/workspace` as disclosure-capable: it has
network egress, and no mount flag prevents exfiltration of content it can read.

## Extension and custom-node trust

Review executable project extensions with `./extensions.sh list`, then approve
their exact content with `./extensions.sh approve`. Approved snapshots are
mounted read-only. A content change requires review, approval, and restart.
Ordinary `AGENTS.md` guidance remains writable and does not enter this approval
boundary. Links are refused at every level of a privileged path, not only at its
leaf: an ancestor link would otherwise let workspace-authored content redirect the
scan, the approval digest, and the snapshot copy into a host directory the agent
cannot otherwise read.

Modules under `modules/` are operator-trusted host code, like the launcher itself.
Never load modules from the writable workspace. Stop the stack before installing,
editing or removing modules. Selected runtime contributions are copied into
private snapshots and mounted read-only; conflicting assets fail closed.
Modules cannot replace core model policy through the manifest interface.
Module hooks and Compose overlays must receive the same review as core changes.
Native module applications run with the host user's permissions; see each
module's documentation for its application-specific trust boundary.

## Module service frontends

A module that serves a browser UI has to satisfy it without weakening the
credential that guards the same service's API. ComfyUI on macOS is that case: the
host application listens on loopback only, and the bridge which makes it reachable
from the sandbox demands a credential on every path it forwards: the bearer token
for an API client, or the session cookie that token bought for a browser. Its own
two login paths carry no credential and proxy nothing.

The token is never given to a browser. A client already holding it exchanges it
for one single-use grant; the grant reaches the page in a URL fragment, which a
browser transmits to no one, logs nowhere, and repeats in no `Referer`; and that
page redeems the grant for an HttpOnly, SameSite=Strict session cookie before
rewriting its own address. Grants are valid once, and for `COMFYUI_BRIDGE_GRANT_TTL`
seconds (60 by default); sessions are bounded in number
(`COMFYUI_BRIDGE_MAX_SESSIONS`, 8 by default), bound to the host that minted them, and
live `COMFYUI_BRIDGE_SESSION_TTL` seconds -- 12 hours unless the launcher passes
another value. Every forwarded path still
authenticates; only the form of proof a browser can carry has changed.

Reachability is not widened either. The sandbox origin is a plaintext listener on
a private network it shares with no container but the agent, and it forwards every
byte to the bridge over TLS verified against the bridge's own certificate, so no
credential crosses a network in the clear and nothing off that network can connect
at all. It publishes no host port, so its cookie omits `Secure` by construction
rather than by choice. The alternative — teaching the sandbox browser to accept the
bridge's per-launch self-signed certificate — would mean relaxing core browser
policy for the sake of one module, which is the trade this boundary refuses.

On the host side the launcher opens ComfyUI's own loopback address in the default
browser, the way it opens Kimi's UI, and refuses to open any URL that is not
loopback. That is the operator's browser on the operator's machine, holding no
credential of any kind: it reaches the service directly, not through the bridge.

## Dependency and vulnerability maintenance

All container bases use immutable digests. Application source uses immutable
commits or verified release checksums. Python and npm dependencies use checked-in
locks, and CI verifies the lock metadata. Run `scripts/generate_sbom.sh` for each
image you ship and review the Grype result; the `security` CI job currently does this for the
two Python service images, which are the only images that job builds. `build-agent` does build
the agent image for both platforms and does tag it `adrc-kimi-agent:ci`, but it loads only the
runner's own architecture into the local Docker daemon and no scan step names it, so scanning the
agent image remains a manual step.

Before pushing a change to a base digest, a dependency pin, or the exception file, run
`python3 scripts/check_vulnerabilities.py`. It reproduces that gate's decision without Docker:
it reads which images the `security` job builds straight out of the workflow, scans each
Dockerfile's **final-stage base by digest** with the same Grype version, flags and database the
job uses, credits the `apk add --upgrade` lines the Dockerfile actually performs, checks every
pin in the locks those images install against OSV, and subtracts
`vulnerability-exceptions.json`. It also prints which pins have fallen behind their tag;
the weekly Dependency review job runs that part alone.

The reason it takes its targets from the files rather than from a person is documented by its
own history: a scan of the floating `python:3.14-alpine` tag reported CPython 3.14.10, while the
Dockerfiles pinned a digest holding 3.14.8 with CVE-2026-115557 at Critical and CVE-2026-107891
at High. Scanning the tag looked authoritative and was not. If Grype is not on `PATH` the script
says so and fails rather than reporting a clean run it did not perform.

`scripts/check_locks.py` enforces that every entry in
`vulnerability-exceptions.json` carries all five of `package`, `vulnerability`,
`owner`, `reason`, and `expires`, and fails when `expires` is earlier than today.
The boundary is inclusive: an exception dated today is still valid today and fails
tomorrow, so renew or remove it before the expiry date, not on it. The same script
also requires each digest in `dependencies.lock.json`'s `images` block to be the
digest a Dockerfile, compose file, or script in this repository actually pulls that
image at, in both directions, so a base raised in a Dockerfile cannot leave the lock
recording the index it replaced. The same file is
what `scripts/generate_sbom.sh` feeds to Grype as its ignore list, so an entry is
the only way a finding stops failing the `security` job - and because the gate
reads it, an accepted risk expires on schedule rather than lasting until someone
remembers to delete it. Grype's exit 2 is the verdict (`--fail-on high` met) and
exit 1 is a broken scan; the script reports which one happened instead of leaving
both as a bare number.

## Reporting

Do not include API keys, generated tokens, private keys, workspace content, or
full upstream response bodies in a report. Report security issues privately to
the repository maintainers with the affected commit, reproduction steps, and a
description of impact.
