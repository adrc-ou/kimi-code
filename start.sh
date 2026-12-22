#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")" && pwd -P)
cd "${root}"

non_interactive=false
if [[ $# -eq 1 && "$1" == "--non-interactive" ]]; then
  non_interactive=true
elif [[ $# -ne 0 ]]; then
  echo "usage: ./start.sh [--non-interactive]" >&2
  exit 2
fi

# LOCAL_UID becomes the container user, so a root launch would build the agent image with
# USER 0:0 and leave every host artifact owned by root. The in-container initializer refuses
# root too, but it runs inside Compose and cannot cover the build or the version probe.
if [[ "$(id -u)" == 0 ]]; then
  echo "./start.sh must not run as root; run it as the account that owns the workspace." >&2
  exit 1
fi

# shellcheck disable=SC1091
source "${root}/tools/runtime.sh"
# Before the lock and the runtime directory exist, so a host missing docker fails with this
# sentence rather than with a compose error after a bind source has already been created.
harness_require_commands || exit 1
harness_traps
# `harness_init` derives everything below from the workspace, and cannot run before it is known.
HARNESS_ROOT=${root}
export HARNESS_ROOT
# The first question of the launch, and the one the rest of it is keyed on: the instance identity, the
# image tags, the Compose project and the state volumes all digest this path, so it is asked ahead of
# the modal flow rather than being a step inside it. Going back to it would mean throwing every answer
# after it away, which is why no later step offers Backspace into it either. An unattended launch is
# never asked, and `harness_init` takes the workspace the last launch that was asked chose.
if [[ "${non_interactive}" != true ]]; then
  harness_choose_workspace || exit
fi
echo "Preparing Kimi workspace..."
harness_init
echo "Workspace: ${WORKSPACE_PATH}"
harness_warn_env_migration
docker info >/dev/null || { echo "Docker is not ready. Start Docker Desktop and retry." >&2; exit 1; }
# Cheap, and the only place it is cheap to be: an emulated stack is slower from the first build, and
# the slowness reads as a harness problem rather than as a shell reporting the wrong CPU.
harness_warn_arch_mismatch

MODULE_PIDS=()
MODULE_SESSION_FILES=()
# Supervisors for the model engines running on this host. Deliberately separate from MODULE_PIDS:
# the watch loop treats an exited module pid as a failed launch, and a weight set still downloading
# - or a download that failed - must not tear down a working session. `cleanup` kills them either
# way, which is what keeps a hundred gigabytes from outliving the run.
LOCAL_LLM_PIDS=()
COMPOSE_PID=""
PROMPT_MEASURE_PID=""
# The Kimi bundle scan runs on its own after readiness, so that `cleanup` can still reach it: the
# measurement job waits on the operator's first prompt and is unrelated to it.
PROMPT_BUNDLE_PID=""
DEEP_CHECK_PID=""
TUI_BUSY_PID=""
# Two processes exist only while the board is on screen: the collector that carries host facts into
# the container, and the watchdog that replaces the per-second check the launcher used to do in the
# foreground while it was waiting on Compose. Both are empty when the launch is not interactive, and
# `cleanup` treats an empty pid as nothing to kill.
SNAPSHOT_PID=""
MODULE_WATCH_PID=""
# Deliberately not in MODULE_PIDS: the watch loop treats an exited module pid as a failed launch,
# and a Mac whose caffeinate went away has lost a convenience, not a service.
KEEPWAKE_PID=""
stack_started=false
extensions_staged=false
# Declared up here rather than beside the flow that sets it, because cleanup is trapped for the
# whole script and `set -u` would turn an early failure into a second one: a trap that errors
# leaves the user holding a borrowed alternate screen with nothing left to hand it back.
screen_held=false
# Sentences the launch has to say but not while the modal owns the window. Printing into a borrowed
# alternate screen scrolls the questions away, and the frame that follows paints over only part of
# what was left behind, so the text waits here and harness_flow_notes reads it out once the window
# is ordinary scrollback again. tools/tui/screen.py's NOTES is this same path from the Python side.
flow_notes=${HARNESS_RUNTIME_DIR}/launch-notes.log

# The agent container keeps a read-only root filesystem, so the checker writes its machine-readable
# report to the container's tmpfs and the launcher carries it out afterwards. The report holds only
# the redacted status lines the checker already printed - never a response body, a credential, or
# a server's own error text.
SERVICE_REPORT_CONTAINER=/tmp/service-check.json
SERVICE_REPORT_NAME=service-check.json
SERVICE_CHECK_RUN_ID=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
# Long enough for Chromium, the language servers and a first session to finish starting: the whole
# point of the background pass is to judge a settled stack rather than a busy one.
SERVICE_SETTLE_SECONDS=45
# The self-repair budget, chosen to match the settle window above rather than to add a second wait
# of its own: one restart cycle, waited on for at most this long, then the verdict as it stands.
SERVICE_REPAIR_SECONDS=45

cleanup() {
  status=$?
  trap - EXIT INT TERM ERR
  set +e
  # First, and before this function prints anything of its own: a launch that dies mid-question
  # must hand the terminal back so the diagnosis is readable in normal scrollback rather than
  # painted into an alternate screen the user has to guess their way out of. `leave` is silent
  # unless the borrow is still recorded, so the happy path's leave above costs nothing here.
  if [[ "${screen_held:-false}" == true ]]; then
    python3 tools/tui/screen.py --runtime-dir "${HARNESS_RUNTIME_DIR}" leave || true
    screen_held=false
  fi
  # The lines the modal was sitting on, in the case where nothing reached harness_flow_unhold --
  # a signal, or a failure in a step that reports its own trouble and exits through this trap.
  if [[ -s "${flow_notes:-/nonexistent}" ]]; then
    cat "${flow_notes}"
  fi
  # The watchdog has the same problem in the other direction: it runs while the dashboard owns the
  # screen, so the one thing it has to say -- that a module supervisor died -- cannot be printed over
  # the board. It goes to a file, and this is where the operator reads it, on the way back to a shell.
  if [[ -s "${watchdog_log:-/nonexistent}" ]]; then
    cat "${watchdog_log}"
  fi
  for pid in ${MODULE_PIDS[@]+"${MODULE_PIDS[@]}"} ${LOCAL_LLM_PIDS[@]+"${LOCAL_LLM_PIDS[@]}"} "${COMPOSE_PID}" "${PROMPT_MEASURE_PID}" "${PROMPT_BUNDLE_PID}" "${DEEP_CHECK_PID}" "${KEEPWAKE_PID}" "${TUI_BUSY_PID}" "${SNAPSHOT_PID}" "${MODULE_WATCH_PID}"; do
    if [[ -n "${pid}" ]]; then
      kill "${pid}" 2>/dev/null || true
    fi
  done
  for pid in ${MODULE_PIDS[@]+"${MODULE_PIDS[@]}"} ${LOCAL_LLM_PIDS[@]+"${LOCAL_LLM_PIDS[@]}"} "${COMPOSE_PID}" "${PROMPT_MEASURE_PID}" "${PROMPT_BUNDLE_PID}" "${DEEP_CHECK_PID}" "${KEEPWAKE_PID}" "${TUI_BUSY_PID}" "${SNAPSHOT_PID}" "${MODULE_WATCH_PID}"; do
    if [[ -n "${pid}" ]]; then
      wait "${pid}" 2>/dev/null || true
    fi
  done
  if [[ "${stack_started}" == true ]]; then
    harness_compose down --remove-orphans >/dev/null 2>&1 || true
  fi
  if [[ "${extensions_staged}" == true ]]; then
    harness_compose run -T --rm --no-deps extension-state-init \
      --gid "${LOCAL_GID:-1000}" --clear </dev/null >/dev/null 2>&1 ||
      echo "Could not clear the approved extension volume; the next launch will replace it." >&2
  fi
  # Session material is deleted on exit, and `harness_sweep_secrets` deletes those same names again
  # at the start of the next launch in case this pass never ran. That function owns the static
  # ledger — `HARNESS_SESSION_RESIDUE` and `HARNESS_SECRET_RESIDUE` in `tools/runtime.sh`, together
  # with why the panel's remembered choices, its measurement history, `service-check.json` and
  # `modules.json` stay out of it. Add a name there rather than here, or it gets deleted on a polite
  # exit and survives a killed one.
  #
  # The module files are the part that cannot live in that ledger: an overlay declares its own
  # session names, so the set only exists once a launch has chosen its modules.
  for file in ${MODULE_SESSION_FILES[@]+"${MODULE_SESSION_FILES[@]}"}; do
    [[ -f "${HARNESS_RUNTIME_DIR}/${file}" ]] && find "${HARNESS_RUNTIME_DIR}/${file}" -delete
  done
  # The measurement job streams the session wire logs out of the container to read them. Being
  # killed between that stream and its own cleanup must not leave conversation text on the host,
  # and a job that exits early takes its pid down with it, so this directory is cleared
  # unconditionally.
  [[ -d "${HARNESS_RUNTIME_DIR}/prompt-sessions" ]] && rm -rf -- "${HARNESS_RUNTIME_DIR}/prompt-sessions"
  # Provider keys are session material too, and this is the second of the two calls: the same
  # function runs before anything is rendered, so a launch that never reached here still gets its
  # residue removed. Both ends name that function, which is what keeps them from drifting.
  harness_sweep_secrets "${HARNESS_RUNTIME_DIR}"
  # The agent's scratch directory left the workspace, so it needs nothing here: the container's
  # own tmpfs holds it and `down` above takes the container with it.
  harness_retire_workspace_state "${workspace:-}"
  harness_unlock
  exit "${status}"
}
trap cleanup EXIT

# Invalidate a previous verdict before this launch can fail during configuration or build.
python3 tools/check_report.py pending --report "${HARNESS_RUNTIME_DIR}/${SERVICE_REPORT_NAME}" \
  --run-id "${SERVICE_CHECK_RUN_ID}" --mode quick

# macOS runs its idle timer on its own schedule, and a Mac that dozes takes the containers, the
# model proxy and any ComfyUI job down with it for the length of the sleep. `caffeinate -i` refuses
# that idle timer while it lives and `-s` refuses system sleep on AC power; both flags predate
# Apple silicon and behave identically on Intel, so this is one assertion for either host. `-w $$`
# ties the assertion to this shell's own pid, which is what stops a hard-killed launcher from
# leaving a Mac permanently awake. Anywhere that is not macOS - Linux, WSL2, a Git Bash on Windows -
# this returns without doing anything, and a host with no caffeinate warns instead of failing.
harness_keepawake() {
  [[ "$(uname -s)" == Darwin ]] || return 0
  local setting value
  setting=$(python3 scripts/read_env.py "${HARNESS_RESOLVED_BOOTSTRAP}" HARNESS_KEEPWAKE 2>/dev/null || true)
  value=${setting:-${HARNESS_KEEPWAKE:-true}}
  if [[ "${value}" == false || "${value}" == 0 ]]; then
    echo "Keepawake is off; this Mac may idle to sleep while the harness runs."
    return 0
  fi
  if ! command -v caffeinate >/dev/null 2>&1; then
    echo "Keepawake: this Mac has no caffeinate, so it may idle to sleep while the harness runs." >&2
    return 0
  fi
  caffeinate -is -w $$ >/dev/null 2>&1 &
  KEEPWAKE_PID=$!
  echo "Keepawake: this Mac will stay awake until the harness stops (HARNESS_KEEPWAKE=false to allow idle sleep)."
}
harness_keepawake

platform_label=${HARNESS_PLATFORM_LABEL}
kimi_asset=${HARNESS_KIMI_ASSET}
workspace=${HARNESS_WORKSPACE}

export WORKSPACE_PATH=${workspace}
if [[ "$(uname -s)" == Darwin ]]; then
  export LOCAL_UID=1000 LOCAL_GID=1000
else
  export LOCAL_UID=${LOCAL_UID:-$(id -u)}
  export LOCAL_GID=${LOCAL_GID:-$(id -g)}
fi

export MODULE_NON_INTERACTIVE=${non_interactive}
module_args=()
[[ "${non_interactive}" == true ]] && module_args+=(--non-interactive)

# --- the interactive sequence -------------------------------------------------
#
# Eight steps, one fullscreen modal screen each, and the only part of a launch that a Backspace can
# return through. Everything from the commit point down builds or starts something, so the loop ends
# above it and each of those phases runs exactly once.
#
# Model selection precedes the Kimi Code version choice: every downstream number - lane sizes, the
# subagent fan-out, the proxy's enforcement plan - is derived from the two models selected there
# rather than from .env.
flow=(python3 tools/tui/flow.py --runtime-dir "${HARNESS_RUNTIME_DIR}")
# The steps in the order they are asked, and the status a step leaves with when the user asked for
# the one before it. tools/tui/flow.py owns both. A back-request is navigation rather than failure,
# which is why it is the one status the pass does not report as one.
flow_steps=model,subagent,modules,kimi-version,module-version,module-values,context,image-eviction,credentials
flow_back=3

state_file=${HARNESS_STATE_FILE}
session_file=${HARNESS_SESSION_FILE}
state_value() {
  if [[ -f "${state_file}" ]]; then
    python3 scripts/read_env.py "${state_file}" "$1" 2>/dev/null || true
  fi
}

# Everything the launch held back while the modal had the window, said now that it does not.
harness_flow_notes() {
  if [[ -s "${flow_notes}" ]]; then
    cat "${flow_notes}"
    : >"${flow_notes}"
  fi
}

# Hand the window back, then read out whatever waited for it.
#
# The order is the whole point, and it is the reason a failure report cannot simply be printed from
# wherever it was noticed: leaving the alternate screen discards everything painted on it, so a
# sentence written while the modal was still up would be gone by the time anyone could read it.
# Idempotent, because the pass calls this on the way out of a failure and `cleanup` calls it again.
harness_flow_unhold() {
  [[ "${screen_held:-false}" == true ]] || return 0
  unset HARNESS_TUI_SCREEN
  "${screen[@]}" leave || true
  screen_held=false
  if [[ -n "${TUI_BUSY_PID:-}" ]]; then
    kill "${TUI_BUSY_PID}" 2>/dev/null || true
    wait "${TUI_BUSY_PID}" 2>/dev/null || true
    TUI_BUSY_PID=""
  fi
  harness_flow_notes
}

# One command of a pass, plus the launcher's own diagnostic.
#
# A command whose status is tested never reaches the ERR trap, and testing the status is exactly how
# a back-request is told apart from a failure, so this says the sentence the trap would have said. It
# names the line rather than the command for the same reason the trap does: these commands can carry
# a credential in their arguments.
harness_flow_step() {
  local rc=0 caller=${BASH_SOURCE[1]:-start.sh} line=${BASH_LINENO[0]}
  "$@" || rc=$?
  harness_flow_report "${rc}" "${caller}" "${line}"
  return "${rc}"
}

# The diagnostic itself, shared by both flavours of step so that neither can forget the half of it
# that is not a printf.
harness_flow_report() {
  local rc=$1 caller=$2 line=$3
  if (( rc != 0 && rc != flow_back )); then
    harness_flow_unhold
    printf 'Harness failed at %s:%s (exit %s).\n' "${caller}" "${line}" "${rc}" >&2
  fi
}

# One command of a pass that asks nothing of the user, and so has no screen of its own.
#
# A pass is not only questions. The resolver, the module configure hook, the workspace initializer
# and the capacity check all run between the screens and all of them print, and while the modal holds
# the window ordinary text scrolls the questions away -- the operator then answers a screen with the
# previous step's summary painted through it. So this output waits in the launch notes and is read
# out when the window comes back, which is where a line like it already appeared.
#
# Never route a command that can put a screen up through here. Its interface is stdout, and spooling
# that hides the one question the operator is supposed to be able to see.
harness_flow_work() {
  local rc=0 caller=${BASH_SOURCE[1]:-start.sh} line=${BASH_LINENO[0]}
  if [[ "${screen_held:-false}" == true ]]; then
    "$@" >>"${flow_notes}" 2>&1 || rc=$?
  else
    "$@" || rc=$?
  fi
  harness_flow_report "${rc}" "${caller}" "${line}"
  return "${rc}"
}

# A generated environment file, exported and sourced: what `set -a` around a source does at the top
# level of the script. A file that will not source is a failed step, because every producer here
# writes its output before it returns.
harness_flow_source() {
  local rc=0
  set -a
  # shellcheck disable=SC1090
  source "$1" || rc=$?
  set +a
  return "${rc}"
}

# One pass over every step. The `|| return` on each line is load-bearing rather than decorative:
# inside a function whose own status is tested errexit is switched off, so without it a step that
# failed would be followed by every step after it.
harness_flow_pass() {
  # Both model lanes are answered in one process, so Backspace between them never has to leave it.
  harness_flow_step python3 tools/models.py select ${module_args[@]+"${module_args[@]}"} || return

  harness_flow_step python3 tools/modules.py select ${module_args[@]+"${module_args[@]}"} || return
  harness_flow_work harness_modules configure || return

  # Probed on every pass rather than remembered: which version is installed is a fact about the disk
  # now, and the row the menu marks installed is only honest if it was read now.
  installed_kimi=""
  state_kimi=$(state_value KIMI_CODE_VERSION)
  if [[ -n "${state_kimi}" ]]; then
    image_kimi=$(docker image inspect "adrc-kimi-agent:${HARNESS_IMAGE_SUFFIX}" --format '{{ index .Config.Labels "org.opencontainers.image.version" }}' 2>/dev/null || true)
    [[ "${image_kimi}" == "${state_kimi}" ]] && installed_kimi=${state_kimi}
  fi
  GITHUB_RELEASES_TOKEN=$(python3 scripts/read_env.py "${HARNESS_RESOLVED_BOOTSTRAP}" GITHUB_RELEASES_TOKEN 2>/dev/null || true)
  export GITHUB_RELEASES_TOKEN
  selector=(python3 scripts/select_versions.py --platform-label "${platform_label}" --kimi-asset "${kimi_asset}" --state "${state_file}" --output "${session_file}" --installed-kimi "${installed_kimi}")
  [[ "${non_interactive}" == true ]] && selector+=(--non-interactive)
  harness_flow_step "${selector[@]}" || return

  harness_flow_step harness_modules select_version || return
  harness_flow_step python3 tools/modules.py environment ${module_args[@]+"${module_args[@]}"} || return
  harness_flow_source "${HARNESS_RUNTIME_DIR}/module.env" || return
  # Generated by scripts/select_versions.py from validated values.
  harness_flow_source "${session_file}" || return

  harness_flow_work python3 tools/safe_workspace_init.py "${workspace}" || return
  harness_flow_work python3 tools/resource_check.py "${workspace}" || return
  harness_flow_work python3 tools/modules.py assemble || return

  # Size all selected engines together after module selection. The prompt panel
  # and immutable Kimi configuration must consume the final, fixed envelope.
  harness_flow_work python3 tools/models.py install || return
  harness_flow_work python3 tools/models.py resolve || return
  harness_flow_source "${HARNESS_RUNTIME_DIR}/model.env" || return

  # Both halves of the context decision happen here, after the modules are known and before anything
  # is rendered: the panel is the only place the resolved prompt graph is ever visible, and the file
  # it writes is what render_runtime.py composes against. An unattended launch prints the same screen
  # with --plain, so the log records the choices it applied instead of silently applying them.
  panel=(python3 tools/prompt_panel.py --root "${root}" --runtime-dir "${HARNESS_RUNTIME_DIR}")
  [[ "${non_interactive}" == true ]] && panel+=(--plain)
  harness_flow_step "${panel[@]}" || return

  # Whether multimodal attachments are shrunk out of later requests is the last thing that can
  # change what the proxy sends. It is asked after the context panel because that panel decides
  # how large a prompt this launch will assemble. The answer is written as
  # MODEL_PROXY_IMAGE_EVICTION, which is the variable compose.yaml already reads, so nothing has
  # to translate it on the way.
  eviction=(python3 tools/image_eviction.py --root "${root}")
  [[ "${non_interactive}" == true ]] && eviction+=(--non-interactive)
  harness_flow_step "${eviction[@]}" || return
  harness_flow_source "${HARNESS_RUNTIME_DIR}/image-eviction.env" || return

  # Asking for the keys the chosen lanes use is the last question of the launch, and it lives here
  # rather than beside the model picker because it needs the resolved plan: which credentials are
  # actually used is a fact about both lanes together.
  harness_flow_step python3 tools/render_runtime.py --root "${root}" --runtime-dir "${HARNESS_RUNTIME_DIR}" --resolved-env "${HARNESS_RESOLVED_BOOTSTRAP}" || return
  harness_flow_source "${HARNESS_RUNTIME_DIR}/runtime.env" || return
}

# A flow is the interactive launch's state machine and nothing else. An unattended launch asks
# nothing, so it has nothing to return to, and starting no flow leaves every step's own numbering,
# its short-circuits, and its side effects exactly as they were.
# What this machine can serve, measured once and written where the picker, the resolver and the
# launch notes all read the same answer. Printed rather than spooled - the modal has not borrowed
# the screen yet - and never fatal: a host the probe cannot classify is simply a host with no
# local models, which is the one direction that cannot offer the operator something they cannot
# run. `harness_flow_work` is not used here because a step it reports on stops the launch.
python3 tools/host_caps.py summary --runtime-dir "${HARNESS_RUNTIME_DIR}" || true

# Models that run on this machine, if any were selected. The engine is a host process because the
# GPU is on the host - no container in this stack can address Apple silicon unified memory, which
# is the same reason the ComfyUI MPS backend runs outside Docker. One supervisor per model, because
# one engine process serves one model; the supervisor forwards the signal `cleanup` sends, so the
# weights leave memory when the session ends.
harness_local_models() {
  local mode="$1" id state pid log=${HARNESS_RUNTIME_DIR}/local-model.log
  local line selected
  selected=$(python3 tools/local_llm.py selected) || return 1
  while read -r line; do
    id=${line%%$'\t'*}
    state=${line##*$'\t'}
    [[ -n "${id}" ]] || continue
    if [[ "${mode}" == start && "${state}" == "Ready" ]]; then
      python3 tools/local_llm.py serve "${id}" >>"${log}" 2>&1 &
      pid=$!
      LOCAL_LLM_PIDS+=("${pid}")
      if ! python3 tools/local_llm.py await-ready "${id}" --supervisor-pid "${pid}"; then
        echo "Local model validation failed for ${id}; inspect ${log}" >&2
        return 1
      fi
    elif [[ "${mode}" == start ]]; then
      echo "Selected local model ${id} is not verified; restart installation before launch." >&2
      return 1
    fi
  done <<<"${selected}"
}

flow_live=false
if [[ "${non_interactive}" != true ]]; then
  "${flow[@]}" --steps "${flow_steps}" begin
  flow_live=true
  # The rail counts screens and only a step knows how many of them it has, which is after the
  # first one is already drawn. So the launcher asks every step that question up front, read-only,
  # in one process: tools/flow_survey.py answers with the same short-circuits the steps use, and a
  # launch with two questions on it says "1 of 2" on the first screen instead of numbering a step
  # nobody will ever see. A step it cannot answer is left off the line and keeps the default of
  # one screen, and a survey that fails outright is simply a rail with no forecast - hence the
  # suppressed output and the `|| true`, since nothing that only draws a progress bar may be able
  # to stop a launch.
  flow_counts=$(python3 tools/flow_survey.py --root "${root}" --runtime-dir "${HARNESS_RUNTIME_DIR}" \
    --steps "${flow_steps}" 2>/dev/null || true)
  if [[ -n "${flow_counts}" ]]; then
    "${flow[@]}" survey --counts "${flow_counts}" || true
  fi
fi

# The alternate screen is borrowed once for the whole interactive sequence rather than once per
# step, so the questions read as one modal rather than as a flicker around the launcher's own
# printout. `enter` declines - status 1, nothing written - when stdout is not a terminal, which
# leaves the steps to borrow and return the screen individually exactly as they always did.
# HARNESS_TUI_SCREEN is what tells a step's terminal that the window is already borrowed; see
# tools/tui/screen.py. The leave is owed on every way out of here, so cleanup() runs the same
# command and `screen.py` records the borrow to keep the second one silent.
screen=(python3 tools/tui/screen.py --runtime-dir "${HARNESS_RUNTIME_DIR}")
if [[ "${flow_live}" == true ]] && "${screen[@]}" enter; then
  export HARNESS_TUI_SCREEN=held
  screen_held=true
  "${screen[@]}" animate --owner-pid "$$" &
  TUI_BUSY_PID=$!
  # Whatever a killed launch left unsaid is not this launch's news, so the notes start empty.
  : >"${flow_notes}"
fi

pass_status=0
while :; do
  pass_status=0
  harness_flow_pass || pass_status=$?
  [[ "${pass_status}" == 0 ]] && break
  # A back-request cannot come from a launch with no flow to answer it, so any other status is a real
  # failure, and harness_flow_step has already said which.
  [[ "${flow_live}" == true && "${pass_status}" == "${flow_back}" ]] || exit "${pass_status}"
done

# The questions are over, so the terminal is handed back before anything is printed: the modules
# prepare, the image build and the version smoke test all speak in ordinary scrollback lines, and
# the recap belongs beside them rather than inside a screen that no longer has a key to leave it.
harness_flow_unhold

approval_manifest="${HARNESS_RUNTIME_DIR}/extension-approval.json"
python3 tools/approve_extensions.py prepare --workspace "${workspace}" --manifest "${approval_manifest}" --state-dir "${HARNESS_RUNTIME_DIR}" --output "${HARNESS_COMPOSE_DIR}/approved-extensions.yaml"

harness_modules prepare
harness_compose_files
harness_validate_compose
# First of two verifications by design: this one fails before the image build, the second runs
# immediately before Compose starts, because a bind source can be replaced during the build.
harness_modules verify

harness_modules install

harness_compose build
PROMPT_IMAGE_ID=$(harness_prompt_image_id)
# This checks the image alone: no workspace, extensions, state volumes or session environment.
# In particular it must not try mounting nested extensions before the real session starts.
actual_kimi=$(docker run --rm --platform "${HARNESS_DOCKER_PLATFORM}" --network none \
  --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 64 \
  -e NODE_OPTIONS= "adrc-kimi-agent:${HARNESS_IMAGE_SUFFIX}" kimi --version)
[[ "${actual_kimi}" == *"${KIMI_CODE_VERSION}"* ]] || { echo "Built Kimi version mismatch: ${actual_kimi}" >&2; exit 1; }
harness_modules check_build

# Stream the approved archive through the Docker API. No host snapshot path is mounted into
# either the staging container or the agent, so Docker Desktop need not resolve those paths.
extensions_staged=true
harness_compose run -T --rm --no-deps extension-state-init \
  <"${HARNESS_RUNTIME_DIR}/extension-snapshot.tar"

# The questions are over: this is the commit point, and the first line of it says so to the
# interactive sequence. Ending the flow here rather than only in cleanup() means a launch that goes
# on to fail during the build leaves no live state machine behind, and every answer below this line
# is durable state owned by state.env and last-*.json instead.
"${flow[@]}" end
cp -- "${session_file}" "${state_file}"
chmod 600 "${state_file}"
cp "${HARNESS_RUNTIME_DIR}/modules.json" "${HARNESS_RUNTIME_DIR}/last-modules.json"
cp "${HARNESS_RUNTIME_DIR}/model-selection.json" "${HARNESS_RUNTIME_DIR}/last-model-selection.json"
cp "${HARNESS_RUNTIME_DIR}/image-eviction.json" "${HARNESS_RUNTIME_DIR}/last-image-eviction.json"
find "${session_file}" -delete

wait_for_url() {
  local url=$1 token=${2:-} cafile=${3:-} attempts=${4:-120}
  local attempt
  for ((attempt=1; attempt<=attempts; attempt++)); do
    if [[ -n "${COMPOSE_PID:-}" ]] && ! kill -0 "${COMPOSE_PID}" 2>/dev/null; then
      return 1
    fi
    if URL_TO_CHECK="${url}" TOKEN_TO_CHECK="${token}" CA_TO_CHECK="${cafile}" python3 - <<'PY' >/dev/null 2>&1
import os, ssl, urllib.request
headers = {}
if os.environ.get("TOKEN_TO_CHECK"): headers["Authorization"] = f"Bearer {os.environ['TOKEN_TO_CHECK']}"
context = ssl.create_default_context(cafile=os.environ.get("CA_TO_CHECK") or None)
urllib.request.urlopen(urllib.request.Request(os.environ["URL_TO_CHECK"], headers=headers), timeout=3, context=context).read(1)
PY
    then return 0; fi
    sleep 1
  done
  return 1
}

# Kimi's own prompt literals live in the 182 MB bundle, which exists at a known path only inside
# the agent image. An operator's SYSTEM.md is allowed to quote one (${kimi.coder_role} and friends)
# so that a custom prompt inherits upstream edits, and that promise has to be kept without the
# operator doing anything: the stack that already has the bundle extracts it. Same transport as
# ./prompts.sh --extract, so a hand-run refresh and an automatic one produce the same file.
#
# Bounded and silent on failure. A cold cache only matters to a prompt that quotes a literal, and
# render_runtime reports that case by name rather than substituting anything wrong. The scan costs
# about seven CPU-seconds in the container, so it is started after readiness rather than during the
# cold start, and its retries are a safety net for that exec, not a poll for the bundle.
cache_kimi_literals() {
  local log="${HARNESS_RUNTIME_DIR}/prompt-measure.log"
  local cache="${HARNESS_RUNTIME_DIR}/kimi-prompts"
  local attempt tmp
  # A "--" is only portable in option position: BSD chmod reads one after the mode as a filename.
  mkdir -p -- "${cache}" && chmod 700 "${cache}"
  tmp=$(mktemp) || return 0
  for ((attempt = 1; attempt <= 20; attempt++)); do
    sleep 3
    if harness_compose exec -T kimi-agent python3 /opt/kimi-runtime/tools/kimi_prompts.py \
        --print --image "${PROMPT_IMAGE_ID:-unknown}" >"${tmp}" 2>>"${log}"; then
      if cp -- "${tmp}" "${cache}/literals.json" && chmod 600 "${cache}/literals.json"; then
        rm -f -- "${tmp}"
        return 0
      fi
    fi
  done
  rm -f -- "${tmp}"
  echo "no Kimi prompt literals this session: the container never returned them" >>"${log}"
  return 0
}

# Token accounting has to wait for the stack: a profile.bind record only exists once the operator
# has sent a first prompt, and that record carries the finished system prompt, which is the only
# honest measurement of what this session costs. Probing the rendered text ourselves would mean
# reimplementing Kimi's placeholder renderer a second time.
#
# Best-effort by construction. Every failure is written to the log and dropped, because a number
# that never landed must never cost a working stack; a launch with no history simply shows ~.
#
# The Kimi home is a named volume that nothing prunes, so every session this machine has ever run
# is still inside it, and exporting that directory whole costs more at each launch rather than a
# fixed amount. The wire logs are all that is ever read from it, so the job names the ones this
# launch wrote with `tools/session_logs.py` and copies those alone with `harness_copy_logs`, which
# is also what `./prompts.sh --live` now does -- one selector and one transport, so the two readers
# cannot drift into disagreeing about which files hold the answer. `KIMI_AGENT_HOME` itself comes
# from `tools/runtime.sh`, shared with `./prompts.sh`.
#
# The boundary between this launch and everything before it, stated as a file rather than a time.
# The marker and the logs it dates are both inside the container, so host and VM clock skew cannot
# move it, and the container's tmpfs is empty at the start of every launch, so no session inherits
# a stale one. Comparing on it is what makes the wait honest: every older session on the volume
# already holds a profile.bind record, so a poll over all of them answers before anyone has typed
# anything, and the number it brings back describes a previous launch.
MEASURE_BASELINE=/tmp/kimi-prompt-measure-baseline
# A ceiling on the copy rather than an expected count: one launch can write a log per agent, and a
# swarm at full fan-out is the widest honest case. Past it the newest logs win, which is the right
# way to lose a measurement and the only way to guarantee the copy stays small whatever Kimi's
# layout does next.
MEASURE_MAX_LOGS=32

measure_prompts_after_first_request() {
  # This body disarms the launcher's traps, and it is only safe to do that because its one call
  # site backgrounds it: `foo &` runs in a subshell, so what follows affects the job and not the
  # launch. The reason it has to be done at all is that `harness_traps` turns on `set -E`, so this
  # job inherits both the ERR trap that prints "Harness failed" and the EXIT trap that is `cleanup`
  # - and `cleanup` stops the stack. A shell that does not carry "its status is being tested" into
  # a command substitution or a pipeline component, which is every bash before 4.4 and therefore
  # the /usr/bin/bash that macOS still ships, treats a poll that fails because the container has
  # not started yet as a fatal error in the substitution's own subshell. That subshell then runs
  # the inherited EXIT trap, and a launch three seconds old is torn down by its own token
  # accounting, once per retry, with no way for the operator to see what took it away. Tests cover
  # both halves: the failing poll staying quiet, and this function keeping its `&`.
  set +e
  trap - ERR EXIT INT TERM
  local log="${HARNESS_RUNTIME_DIR}/prompt-measure.log"
  local staging="${HARNESS_RUNTIME_DIR}/prompt-sessions"
  local prefs="${HARNESS_RUNTIME_DIR}/prompt-context.json"
  local attempt baselined="" line options written
  local -a paths=()
  # The first prompt is the only moment a profile.bind record exists, and nobody knows when the
  # operator will send it, so this waits on a deadline rather than assuming. Three seconds times
  # sixty attempts, and a number that never lands costs a log line and nothing else.
  local poll_seconds=3 poll_attempts=60
  : >"${log}" && chmod 600 "${log}"
  for ((attempt = 1; attempt <= poll_attempts; attempt++)); do
    sleep "${poll_seconds}"
    # The baseline is set on the first iteration whose exec answers, because the container need not
    # accept one the instant this job starts. Whichever iteration that is, no session of this
    # launch can predate an exec that succeeded, and the marker and the logs dated against it are
    # both inside the container, so the comparison never depends on the host's clock.
    if [[ -z "${baselined}" ]] && harness_compose exec -T kimi-agent /bin/sh -c \
        "[ -f ${MEASURE_BASELINE} ] || touch ${MEASURE_BASELINE}" >>"${log}" 2>&1; then
      baselined=yes
    fi
    [[ -n "${baselined}" ]] || continue
    # Poll with exec rather than by copying: a copy carries conversation content and is only worth
    # making once a record actually exists. The selection -- newest first, this launch only, then
    # read the survivors for the record type -- is tools/session_logs.py's, because `./prompts.sh
    # --live` needs the same answer from the same tree and it prints paths relative to the home so
    # whatever `harness_copy_logs` unpacks lands where prompt_measure's glob reads it.
    #
    # `|| true` belongs inside the substitution rather than around the assignment: the whole point
    # is that the failing command is never the last thing its subshell runs, whichever version of
    # bash is reading it. Nothing is lost by not telling "the container refused" apart from "no
    # record yet", because an empty answer means ask again either way, and both are already logged.
    written=$(harness_compose exec -T kimi-agent python3 /opt/kimi-runtime/tools/session_logs.py \
      --home "${KIMI_AGENT_HOME}" --newer-than "${MEASURE_BASELINE}" \
      --require '"profile.bind"' --limit "${MEASURE_MAX_LOGS}" 2>>"${log}" || true)
    [[ -n "${written}" ]] || continue
    paths=()
    while IFS= read -r line; do
      [[ -n "${line}" ]] && paths+=("${line}")
    done <<<"${written}"
    options=$(shasum -a 256 "${prefs}" 2>/dev/null | cut -c1-12 || true)
    rm -rf -- "${staging}"
    if mkdir -p -- "${staging}" && chmod 700 "${staging}" \
        && harness_copy_logs "${KIMI_AGENT_HOME}" "${staging}" "${paths[@]}"; then
      python3 tools/prompt_measure.py \
        --sessions-dir "${staging}" \
        --plan "${HARNESS_RUNTIME_DIR}/model-policy.json" \
        --out "${HARNESS_RUNTIME_DIR}/prompt-measurements.jsonl" \
        --image "${PROMPT_IMAGE_ID:-unknown}" --prefs "${options:-default}" >>"${log}" 2>&1
    else
      # A named log that would not stream is a session directory Kimi removed between the poll and
      # the copy, or a truncated archive. Both are worth a line: without one, a missing measurement
      # is indistinguishable from a launch where nobody sent a prompt.
      echo "prompt measurement skipped: ${#paths[@]} log(s) named, none streamed" >>"${log}"
    fi
    # The tree holds conversation text, so it leaves the host filesystem the same way it arrived.
    rm -rf -- "${staging}"
    return 0
  done
  echo "no prompt measurement this session: no first request within $((poll_seconds * poll_attempts))s" >>"${log}"
  return 0
}

# The staged prompt documents are installed read-only and immutable, so an edit to CONTEXT.md or
# SYSTEM.md cannot reach a session that is already running. Saying so at readiness is what keeps an
# operator from spending a session wondering why their change had no effect. Non-fatal by design:
# a notice about a prompt is never a reason to stop a working stack.
warn_stale_prompts() {
  PYTHONPATH="${root}/tools" python3 - "${root}" "${HARNESS_RUNTIME_DIR}" <<'PY' || true
import pathlib
import sys

import prompt_context

for notice in prompt_context.stale_sources(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])):
    print(notice)
PY
}

# Carry the checker's report out of the container's tmpfs. Silent when there is nothing to carry:
# the human-readable results have already been printed or logged by then, and a report is a copy of
# them rather than the only record.
collect_service_report() {
  local mode=$1
  local host="${HARNESS_RUNTIME_DIR}/${SERVICE_REPORT_NAME}"
  local temporary
  temporary=$(mktemp) || return 0
  if harness_compose cp kimi-agent:"${SERVICE_REPORT_CONTAINER}" "${temporary}" >/dev/null 2>&1; then
    python3 tools/check_report.py collect --source "${temporary}" --report "${host}" \
      --run-id "${SERVICE_CHECK_RUN_ID}" --mode "${mode}" || true
  fi
  rm -f -- "${temporary}"
  return 0
}

# Run one checker pass, sending the deep pass' own output to the log because it lands while the
# operator is already working. The launcher's own messages stay on the terminal in both cases.
service_run() {
  local log=${1:-}
  shift
  if [[ -n "${log}" ]]; then
    "$@" >>"${log}" 2>&1
  else
    "$@"
  fi
}

# One service pass, and the one self-repair cycle it may need. Returns non-zero when problems
# remain, which is only ever read by the deep pass to date its own log.
#
# The pass is advisory and stays that way: nothing here stops or fails a launch. What changed is who
# has to act. A failed result naming a compose service the launcher owns is restarted and re-checked
# before anything is said, so the operator is not asked to fix a container the harness could have
# restarted itself. The coloured block is then reserved for what survived that, and it carries the
# reason self-repair did not apply -- because a warning with no reason attached tells the operator
# nothing they can use. Everything the launcher did on its own is said in dim type, so the colour
# keeps meaning "your attention is wanted now" rather than "the script has output".
service_pass() {
  local mode=${1} flag=${2:-} log=${3:-}
  local host="${HARNESS_RUNTIME_DIR}/${SERVICE_REPORT_NAME}"
  local -a command=(harness_compose exec -T kimi-agent /opt/serena/bin/python
                    /opt/kimi-runtime/tools/check_services.py
                    --report "${SERVICE_REPORT_CONTAINER}" --run-id "${SERVICE_CHECK_RUN_ID}")
  [[ -n "${flag}" ]] && command+=("${flag}")
  local repaired="" status=0
  if service_run "${log}" "${command[@]}"; then
    collect_service_report "${mode}"
    return 0
  fi
  collect_service_report "${mode}"
  repaired=$(harness_service_repair "${host}" "${SERVICE_REPAIR_SECONDS}")
  if [[ -n "${repaired}" ]]; then
    status=0
    service_run "${log}" "${command[@]}" || status=$?
    collect_service_report "${mode}"
    if (( status == 0 )); then
      printf '%s!! Self-repair cleared: %s.%s\n' \
        "$(harness_sgr dim)" "${repaired}" "$(harness_sgr reset)" >&2
      return 0
    fi
    harness_service_notice "${host}" "${repaired}"
    return 1
  fi
  harness_service_notice "${host}" ""
  return 1
}

# The quick pass proves that ports answer and enabled servers initialise; the full pass is the one
# that calls a representative tool on each of them. Both run unattended on every launch now, and the
# deep one waits for a settled stack so it is not judging the container while it is still busy
# starting. Its verdict lands in the log and replaces the report; a launch is never failed by it.
deep_service_check() {
  local log="${HARNESS_RUNTIME_DIR}/service-check.log"
  : >"${log}" && chmod 600 "${log}"
  echo "Full service check starts in ${SERVICE_SETTLE_SECONDS}s." >>"${log}"
  sleep "${SERVICE_SETTLE_SECONDS}"
  python3 tools/check_report.py pending --report "${HARNESS_RUNTIME_DIR}/${SERVICE_REPORT_NAME}" \
    --run-id "${SERVICE_CHECK_RUN_ID}" --mode full
  if service_pass full --full "${log}"; then
    echo "Full service check finished without problems." >>"${log}"
  else
    echo "Full service check reported problems; see the results above." >>"${log}"
  fi
  return 0
}

# The per-second check the launcher used to do in the foreground while it waited on Compose. It has
# its own process now because the dashboard holds the terminal for that whole interval, and a
# supervisor that died quietly would leave the board reporting a module nobody is running. It ends the
# launch with a signal rather than an `exit`, because a background subshell that exits only ends
# itself; SIGTERM reaches the EXIT trap, which is the one place the stack is taken down.
module_watchdog() {
  while kill -0 "${COMPOSE_PID}" 2>/dev/null; do
    for pid in ${MODULE_PIDS[@]+"${MODULE_PIDS[@]}"}; do
      if ! kill -0 "${pid}" 2>/dev/null; then
        echo "A module process exited; inspect ${HARNESS_RUNTIME_DIR} logs" >&2
        kill -TERM $$
        return 0
      fi
    done
    sleep 1
  done
}

harness_modules start
# Before Compose, so a model whose weights are already on disk is answering before the agent's
# first request rather than during it.
harness_local_models start
echo "Instance:  ${HARNESS_INSTANCE_ID}"
echo

harness_modules verify
# Container output goes to a file rather than to this terminal, because from here on the terminal
# belongs to the dashboard. The two halves of `compose up`'s output are split on purpose. Compose
# writes the containers' own log stream to stdout and its orchestration -- the pull, the build, the
# reason a container refused to start -- to stderr, so stdout is discarded and stderr is kept: what an
# operator needs after a failed launch is the second kind, and the first kind is where Kimi's ready
# banner lands, whose URL `tools/open_kimi_browser.py` records as something that must not be copied
# into a new log file. Nothing is lost either way: `[l]` on the board asks the collector for a
# container's tail, and `docker compose logs` still answers on the host. The file is 600 and lives in
# the instance directory, which is swept at both ends of a launch.
compose_log="${HARNESS_RUNTIME_DIR}/compose.log"
: >>"${compose_log}" && chmod 600 "${compose_log}"
# The watchdog's one sentence, for the reason two lines above: it fires while the board owns the
# terminal, so printing there would corrupt the frame the operator is reading. `cleanup` reads this
# back on the way out.
watchdog_log="${HARNESS_RUNTIME_DIR}/watchdog.log"
# searxng-init is expected to exit successfully during startup.
harness_compose up --remove-orphans --abort-on-container-failure \
  >/dev/null 2>>"${compose_log}" &
COMPOSE_PID=$!
stack_started=true
measure_prompts_after_first_request &
PROMPT_MEASURE_PID=$!
# The dashboard is this launch's terminal from here on, when there is a terminal for it to be drawn
# on. A pipe, a redirected log, and `--non-interactive` all keep today's text output: a board cannot
# paint into any of them, and the engine's own screen layer refuses to write escapes when stdout is
# not a terminal, so trying would produce a blank window and no diagnosis.
board_wanted=false
[[ -t 1 && "${non_interactive}" != true ]] && board_wanted=true

if wait_for_url http://127.0.0.1:5494/api/v1/healthz "" "" 90; then
  harness_compose exec -T kimi-agent python3 /opt/kimi-runtime/tools/register_workspace.py
  [[ "${board_wanted}" == true ]] || echo "Kimi Code: http://127.0.0.1:5494 (workspace ready)"
  warn_stale_prompts
  # Checked before the browser opens, on purpose: a readiness probe that competes with a first
  # session booting beside it can time out for reasons that say nothing about the service. The pass
  # prints its own header, but it prints it from inside the container, so this says what the wait
  # is for before the boundary is crossed: since `compose up`'s output moved to a log the operator
  # has watched this window blank, with the Docker virtual machine the only thing showing that
  # anything was happening at all.
  echo "Checking services from inside the agent container..."
  service_pass quick || true
  echo "Full service check runs in ${SERVICE_SETTLE_SECONDS}s; verdict: ${HARNESS_RUNTIME_DIR}/service-check.log"
  # Detached from the terminal on purpose: the job runs while the operator is already working, and
  # its value is the log and the report, not a block of text that lands in the middle of a reply.
  # Redirecting at the launch site is also what keeps a backgrounded sleep from holding the
  # launcher's own stdout open after the launch has finished. Standard error needs the same care --
  # an inherited pipe stays open for the life of the job, which is long after the launch is over --
  # and so it goes to the terminal when there is one, because that is where a warning belongs, and
  # to the log when there is not, because then the only reader is whoever goes looking.
  service_notice_target="${HARNESS_RUNTIME_DIR}/service-check.log"
  if [[ -t 2 ]] && : >/dev/tty 2>/dev/null; then
    service_notice_target=/dev/tty
  fi
  deep_service_check >/dev/null 2>>"${service_notice_target}" &
  DEEP_CHECK_PID=$!
  # Selected local models were installed, sized, and validated before Compose.
  python3 tools/open_kimi_browser.py docker compose --env-file "${root}/.env" "${HARNESS_COMPOSE_FILES[@]}" || true
  # The bundle scan is seven seconds of CPU inside the container, and its output is read by the
  # *next* launch's renderer and by `./prompts.sh --live`, never by the window it used to sit in.
  # It belongs after readiness for the same reason the checks were pulled off the cold start: while
  # Kimi, Serena's language server and a browser are all coming up, the queue is the scarce thing.
  # Tracked, because a job the launcher forgets is a job that outlives the stack it was exec'ing
  # into; it is deliberately absent from MODULE_PIDS, which the watchdog treats as failures.
  cache_kimi_literals >>"${HARNESS_RUNTIME_DIR}/prompt-measure.log" 2>&1 &
  PROMPT_BUNDLE_PID=$!
else
  echo "Kimi web did not become ready for workspace registration; inspect ${compose_log}." >&2
  exit 1
fi

if [[ "${board_wanted}" == true ]]; then
  # The collector crosses the boundary the container cannot: it is on the host, so it can ask Docker
  # what the containers are doing and read Kimi's ready banner off the launcher's own log, then push
  # the answer in through `compose exec`. It is a plain background process because everything it does
  # is additive -- a board with no collector still polls the proxy in-network and says the stack facts
  # are stale, which is the correct degraded state rather than a frozen one.
  # Two arrays, because the `--` separator has to stay last. This program's own options go before it
  # and the compose argv goes after it verbatim; a flag appended to the *whole* command lands on the
  # docker side of the line, and docker answered the warm-up with `unknown flag: --once` -- exit 1,
  # once per launch for the warm-up and once per cycle for anything else that got appended there.
  collector_opts=(python3 tools/harness_snapshot.py --runtime-dir "${HARNESS_RUNTIME_DIR}")
  collector_compose=(docker compose --env-file "${HARNESS_ROOT}/.env" "${HARNESS_COMPOSE_FILES[@]}")
  # One cycle synchronously, before the board is given the terminal. The collector runs on a
  # ten-second cycle and the board polls its file at five, so launching it in the background alone
  # meant the first frame of every session went out with no container facts at all -- which the board
  # reported as an alarm on the operator's own screen, seconds after a launch that had done nothing
  # wrong. Warm-up first and the first frame is already complete; if the warm-up fails, the reason is
  # printed here, where a person is reading, rather than only in a log file three directories deep.
  warmup_status=0
  "${collector_opts[@]}" --once -- "${collector_compose[@]}" || warmup_status=$?
  if [[ "${warmup_status}" != 0 ]]; then
    echo "No container status for the dashboard yet (collector exited ${warmup_status});" \
      "it will keep retrying. Reason: ${HARNESS_RUNTIME_DIR}/snapshot-collector.log" >&2
  fi
  "${collector_opts[@]}" -- "${collector_compose[@]}" \
    >>"${HARNESS_RUNTIME_DIR}/snapshot-collector.log" 2>&1 &
  SNAPSHOT_PID=$!
  : >"${watchdog_log}" && chmod 600 "${watchdog_log}"
  module_watchdog >>"${watchdog_log}" 2>&1 &
  MODULE_WATCH_PID=$!
  # `|| board_status=$?` rather than a bare call then `$?`: `set -e` is on, so a board that exits
  # non-zero would end this script on the spot and take the EXIT trap -- and the stack -- down with
  # it, which is the precise opposite of the policy two lines below. Pre-setting the variable is what
  # makes the success path readable.
  board_status=0
  harness_compose exec -t kimi-agent env PYTHONPATH=/opt/kimi-runtime/tools \
    python3 -m board --live || board_status=$?
  if [[ "${board_status}" != 0 ]]; then
    # `q` returns 0, and that is the only way the dashboard stops the harness. Anything else means the
    # interface could not be drawn -- no TTY through `exec`, a broken asset mount, a defect in a frame
    # -- and a broken terminal is not a reason to take a working session away from the operator. The
    # stack stays up, the launcher says so, and the wait below goes back to what it was.
    echo "The dashboard could not be drawn (status ${board_status}); the harness is still running." >&2
    echo "  container output: ${compose_log}" >&2
    echo "  collector output: ${HARNESS_RUNTIME_DIR}/snapshot-collector.log" >&2
    echo "  stop the harness with Ctrl-C, or open a terminal with ./shell.sh" >&2
    # The collector's only consumer was the board, so it stops with it. The watchdog stays: a module
    # supervisor dying is still a broken launch, whether or not anything is drawing it.
    kill "${SNAPSHOT_PID}" 2>/dev/null || true
    wait "${SNAPSHOT_PID}" 2>/dev/null || true
    SNAPSHOT_PID=""
    while kill -0 "${COMPOSE_PID}" 2>/dev/null; do
      sleep 1
    done
    wait "${COMPOSE_PID}"
  fi
  # Stopped by request: the EXIT trap tears the stack down, which is what `q` promised on screen.
  exit 0
fi

while kill -0 "${COMPOSE_PID}" 2>/dev/null; do
  for pid in ${MODULE_PIDS[@]+"${MODULE_PIDS[@]}"}; do
    kill -0 "${pid}" 2>/dev/null || { echo "A module process exited; inspect ${compose_log}" >&2; exit 1; }
  done
  sleep 1
done
wait "${COMPOSE_PID}"
