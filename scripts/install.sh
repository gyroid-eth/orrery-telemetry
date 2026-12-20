#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=lib/launchd_helpers.sh
. "$SCRIPT_DIR/lib/launchd_helpers.sh"
MERGE_SETTINGS_SCRIPT="$SCRIPT_DIR/lib/merge_settings.py"
MERGE_CLAUDE_MCP_SCRIPT="$SCRIPT_DIR/lib/merge_claude_mcp.py"

DRY_RUN=false
RETIRE_LEGACY_MAIL=false
# What a re-run does to a running ORRERY Mail built from another commit:
#   keep   (default, --keep-mail) never switch; report the difference.
#   update (--update-mail) switch, or exit 1 saying why it did not happen.
#   auto   (AGENTSTACK_MAIL_UPDATE=auto, opt-in) switch when it can be done
#          safely -- managed deployment, verified offline, short expected
#          outage -- and otherwise keep the running build; never fails the run.
#          Not the default yet: an outage deadline covering a rollback, and a
#          check that the previous build still runs on the updated database,
#          come first (docs/agentstack-mail-update-design.md).
# An option wins over AGENTSTACK_MAIL_UPDATE. It is a per-run choice: env.sh
# never records it, so one choice does not stick to every later update.
MAIL_UPDATE_MODE="${AGENTSTACK_MAIL_UPDATE:-keep}"
MAIL_UPDATE_MODE_EXPLICIT="${AGENTSTACK_MAIL_UPDATE:+x}"
MAIL_UPDATE_MODE_FLAG=""
UPDATE_MAIL=false
PRINT_MAIL_PLAN=false
PRINT_MAIL_ADVICE=false
SCOPE_MIGRATION_PREFLIGHT=false
MAIL_UPDATE_PLANNED=false
MAIL_UPDATE_RESULT=""
MAIL_UPDATE_REASON=""
MAIL_UPDATE_BACKUP=""
# The machine-readable outcome (the final `mail-result:` line): what happened
# and a fixed reason code. setup.sh and update.sh read it instead of prose.
MAIL_RESULT=""
MAIL_RESULT_CODE=""
MAIL_UPDATE_START_SECONDS=""
MAIL_UPDATE_OUTAGE_SECONDS=""
LEGACY_MAIL_SCAN_COMPLETE=false
LEGACY_MAIL_DETECTED_LABELS=""
LEGACY_MAIL_RETIRE_PLANNED=false
ASSUME_YES="${AGENTSTACK_ASSUME_YES:-0}"
GEMINI_MCP_CONFIG="${AGENTSTACK_GEMINI_MCP_CONFIG:-$HOME/.gemini/config/mcp_config.json}"
GEMINI_HOOKS="$(dirname "$GEMINI_MCP_CONFIG")/hooks.json"
CLAUDE_MCP_ALREADY_CONFIGURED=false
CLAUDE_MCP_ASKED=false
CLAUDE_MCP_APPROVED=false
TIER="tier1"
TIER_OPTION=""
DSH_OPT_IN=""
HERMES_OPT_IN=""
DSH_NODE="${AGENTSTACK_DSH_NODE:-}"
MANAGED_SPAWN_CONFIG_SETTING="${AGENTSTACK_MANAGED_SPAWN_CONFIG:-}"
RUNTIME_MODE_SETTING="${AGENTSTACK_RUNTIME_MODE:-}"
FRESH_CONTEXT_SETTING="${AGENTSTACK_FRESH_CLIENT_CONTEXT:-}"
FRESH_SOCKET_SETTING="${AGENTSTACK_FRESH_DASHBOARD_SOCKET:-}"
DASHBOARD_ALLOWED_ORIGINS_SETTING="${AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS:-}"
HARNESS_CACHE="${AGENTSTACK_HARNESS_CACHE:-}"
INSTALL_DIR="${AGENTSTACK_HOME:-$HOME/.agentstack}"
MAIL_DB_EXPLICIT="${AGENTSTACK_MAIL_DB+x}"
MAIL_ENV_EXPLICIT="${AGENTSTACK_MAIL_ENV+x}"
MAIL_HTTP_BEARER_MODE="disabled"
# Explicit values only; the rest come from the previous env.sh or the defaults
# once the options are parsed (see "setting resolution" below). Options record
# the env.sh name they set in OPTION_GIVEN, so an empty option value counts too.
OPTION_GIVEN=""
RESET_SETTINGS="${AGENTSTACK_RESET_SETTINGS:-0}"
PORT="${AGENTSTACK_PORT:-}"
LABEL_PREFIX="${AGENTSTACK_LABEL_PREFIX:-}"
TERMINAL="${AGENTSTACK_TERMINAL:-}"
AUTO_OPEN_CHILD_SETTING="${AGENTSTACK_AUTO_OPEN_CHILD:-}"
PROJECT_KEY="${AGENTSTACK_PROJECT_KEY:-${PROJECT_KEY:-}}"
EXTRA_PROTECTED_ROOTS="${AGENTSTACK_EXTRA_PROTECTED_ROOTS-}"
DELIVERABLE_ROOTS="${AGENTSTACK_DELIVERABLE_ROOTS:-}"
LANG_SETTING="${AGENTSTACK_LANG:-}"
MURMUR_SETTING="${AGENTSTACK_MURMUR:-}"
# The Obsidian vault the dashboard falls back to and links Output items into.
VAULT_SETTING="${AGENTSTACK_VAULT:-}"
# NEW AGENT launch-directory presets. Resolved below: explicit > installed env.sh > empty.
SPAWN_DIRS_SETTING="${AGENTSTACK_SPAWN_DIRS:-}"
SPAWN_ROOTS_SETTING="${AGENTSTACK_SPAWN_ROOTS:-}"
# New worktrees live below the install root by default. An explicit environment
# override is persisted for shell launches and the dashboard service alike.
WORKTREE_ROOT_SETTING="${AGENTSTACK_WORKTREE_ROOT:-}"
# Codex child launch policy. Same lifecycle as the presets above: explicit >
# installed env.sh > product default (approval `never`, network on, no extra
# writable roots). Children run unattended, so the defaults avoid prompts
# nobody is there to answer.
CODEX_SANDBOX_SETTING="${AGENTSTACK_CODEX_SANDBOX:-}"
CHILD_SANDBOX_SETTING="${AGENTSTACK_CHILD_SANDBOX:-}"
# dsh ignores AGENTSTACK_CHILD_SANDBOX; empty keeps its product default.
DSH_APPROVAL_MODE_SETTING="${AGENTSTACK_DSH_APPROVAL_MODE:-}"
GEMINI_STANDALONE_SANDBOX_SETTING="${AGENTSTACK_GEMINI_STANDALONE_SANDBOX:-}"
CODEX_CHILD_APPROVAL_SETTING="${AGENTSTACK_CODEX_CHILD_APPROVAL:-}"
CODEX_CHILD_CONFIG_OVERLAY_SETTING="${AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY:-}"
CODEX_NETWORK_SETTING="${AGENTSTACK_CODEX_NETWORK:-}"
CHILD_DEFAULT_TOOLS_SETTING="${AGENTSTACK_CHILD_DEFAULT_TOOLS:-}"
CODEX_ADD_DIRS_SETTING="${AGENTSTACK_CODEX_ADD_DIRS:-}"
CHILD_RESUME_RETENTION_DAYS_SETTING="${AGENTSTACK_CHILD_RESUME_RETENTION_DAYS:-}"
# Where the Codex CLI lives. The dashboard runs under launchd / systemd with
# the minimal AGENTSTACK_PATH, which does not contain the per-user Node
# prefixes (nvm, nodebrew, ~/.npm-global) that `npm install -g` uses, so a
# NEW AGENT Codex spawn failed with "Codex CLI not found" while the same
# command worked from a shell (2026-09-08). Resolve it here, in the operator's
# shell, and persist it: explicit > installed env.sh > `command -v codex`.
CODEX_BIN_SETTING="${AGENTSTACK_CODEX_BIN:-}"
# WSL only: whether the dashboard keeps the distro running while agents work
# (dashboard/wsl_anchor.py). Same lifecycle: explicit > installed env.sh > 1.
WSL_ANCHOR_SETTING="${AGENTSTACK_WSL_ANCHOR:-}"
# Dashboard-only settings with the same lifecycle: read at install, persisted
# into env.sh and the service definition, inherited on re-install.
PORTRAITS_DIR_SETTING="${AGENTSTACK_PORTRAITS_DIR:-}"
CUSTOM_PORTRAITS_SETTING="${AGENTSTACK_CUSTOM_PORTRAITS:-}"
CLAUDE_MODELS_SETTING="${AGENTSTACK_CLAUDE_MODELS:-}"
CODEX_MODELS_SETTING="${AGENTSTACK_CODEX_MODELS:-}"
CODEX_DEFAULT_MODEL_SETTING="${AGENTSTACK_CODEX_DEFAULT_MODEL:-}"
CODEX_DEFAULT_EFFORT_SETTING="${AGENTSTACK_CODEX_DEFAULT_EFFORT:-}"
GEMINI_MODEL_SETTING="${AGENTSTACK_GEMINI_MODEL:-}"
GEMINI_EFFORT_SETTING="${AGENTSTACK_GEMINI_EFFORT:-}"
PYTHON_BIN="${AGENTSTACK_PYTHON:-}"
WITH_MOBILE_PUSH=false
PYTHON_CHOICE="${AGENTSTACK_PYTHON:-}"
PYTHON_REQUESTED=""
PYTHON_INHERITED=""
PATH_VALUE="${AGENTSTACK_PATH:-}"
MCP_URL="${AGENTSTACK_MCP_URL:-}"

# These match packages/agentstack_mail/pyproject.toml. A regression test keeps
# the shell gate and package metadata in lock-step.
PYTHON_MIN_MAJOR=3
PYTHON_MIN_MINOR=11

# CI may bypass one preflight category at a time when it deliberately supplies
# a fake platform boundary. Skipping a check never supplies the dependency the
# rest of the installer actually needs.
PREFLIGHT_SKIP_OS="${AGENTSTACK_PREFLIGHT_SKIP_OS:-0}"
PREFLIGHT_SKIP_PYTHON="${AGENTSTACK_PREFLIGHT_SKIP_PYTHON:-0}"
PREFLIGHT_SKIP_COMMANDS="${AGENTSTACK_PREFLIGHT_SKIP_COMMANDS:-0}"
PREFLIGHT_SKIP_PORT="${AGENTSTACK_PREFLIGHT_SKIP_PORT:-0}"
PREFLIGHT_SKIP_WRITABLE="${AGENTSTACK_PREFLIGHT_SKIP_WRITABLE:-0}"

usage() {
  cat <<'EOF'
Usage: install.sh [--dry-run] [--dashboard-only|--scoped] [options]

This creates ~/.agentstack, installs hooks, skills, dashboard and Gemini
integration files, creates env.sh and service files, and writes install-state.json.
Set up Antigravity CLI and its sign-in separately to use Gemini. Tier1 shows a
Claude Code user-settings and MCP dry-run diffs and only merges after explicit approval
(an interactive yes, or a user-selected --assume-yes).
It does not modify shell dotfiles. After Tier1 preview and explicit approval,
it registers the fixed orrery-mail entry in ~/.claude.json and may update
only the managed marker block in project/global CLAUDE.md.

Options:
  --dry-run              Print planned actions without writing files
  --scope-migration-preflight
                         Print JSON cutover admission and exit before installing
  -y, --assume-yes       Pre-approve MCP/settings/managed-block prompts only
  --dashboard-only       Tier0 footprint; install dashboard assets only
  --with-mobile-push     Prepare optional phone notification dependencies (no permission or delivery)
  --scoped               Tier2 placeholder; no user-settings merge
  --enable-dsh           DeepSeek 表示と固定 dsh runtime を導入（子の起動なし）
  --enable-hermes        固定 Hermes を専用 managed root に導入（鍵なし）
  --disable-hermes       Hermes opt-in を無効化（導入済みfileはuninstallまで保持）
  --dsh-node PATH        既存 Node >=24.2 の絶対path（Node自体は取得しない）
  --managed-spawn-config PATH  私有manifestの絶対pathを保存しdashboardへ渡す
  --harness-cache PATH   dsh offline cacheとHermes固定sourceの取得元（PMは別途取得）
  --disable-dsh          DeepSeek のロゴ配信と残高表示を無効化（既存fileは保持）
  --install-dir PATH     Default: ~/.agentstack
  --project-key PATH     Required on first install; existing env.sh is reused
  --port PORT            Default: existing env.sh, else 8770
  --label-prefix PREFIX  Default: existing env.sh, else org.agentstack
  --retire-legacy-mail   Retire a previous mail service found loaded (default:
                         report it and leave it running)
  --mail auto|update|keep
                         What to do with a running ORRERY Mail built from another
                         commit (default keep; AGENTSTACK_MAIL_UPDATE sets it too,
                         and this option wins). --update-mail and --keep-mail
                         are the same as --mail update and --mail keep
  --update-mail          Switch a running ORRERY Mail to this checkout's build,
                         or exit 1 saying why not: build and verify the
                         candidate on a scratch port, back up the database,
                         stop, start the new build, and restore the running
                         build if the new one is not healthy
  --keep-mail            Keep the running ORRERY Mail build even when this
                         checkout's build is newer (the default).
                         AGENTSTACK_MAIL_UPDATE=auto (opt-in) switches as
                         --update-mail does when the deployment is managed by
                         agentstack-mailctl, the candidate passes its check and
                         the expected outage is within
                         AGENTSTACK_MAIL_UPDATE_OUTAGE_BUDGET seconds (8), and
                         otherwise keeps the running build without failing
  --print-mail-update-advice
                         When the running ORRERY Mail is shown to be older
                         than this checkout's build (its commit is an ancestor
                         of this checkout's), print what that costs, the risk of
                         updating and the recovery (no update command). Reads
                         only; prints nothing otherwise; exit 0
  --print-mail-plan      Print one `mail-plan:` line saying what this run would
                         do to ORRERY Mail, then exit 0. Reads only; changes
                         nothing
  --terminal MODE        auto, ghostty, iterm, terminal, or none (default:
                         existing env.sh, else auto)
  --reset-settings       Do not inherit settings from the existing env.sh:
                         anything not given explicitly goes back to its
                         default. Kept even then: the project key, extra protected
                         roots, the ORRERY Mail state/service roots and
                         socket, the label prefix, the Mail launchd label and
                         the MCP URL. An empty explicit value (for example
                         AGENTSTACK_VAULT= or --codex-add-dirs "") resets
                         just that setting.
                         AGENTSTACK_RESET_SETTINGS=1 does the same.
  --spawn-dirs PATHS     ':'-separated NEW AGENT launch-directory presets
                         (absolute or ~; default: existing env.sh, else the project key then ~)
  --spawn-roots PATHS    ':'-separated roots the directory typeahead may
                         browse (default: existing env.sh, else $HOME)
  --codex-approval MODE  Codex child --ask-for-approval: never, on-request,
                         on-failure, untrusted (default: existing env.sh,
                         else never)
  --codex-child-overlay PATH
                         Absolute path to a TOML fragment merged over every
                         macOS/Linux Codex child's config.toml (default:
                         existing env.sh, else disabled)
  --child-default-tools SPEC  default child tools (same grammar as --tools; empty by default).
                         Append ;claude=SPEC, ;codex=SPEC, ;dsh=SPEC or ;hermes=SPEC to override.
  --child-sandbox MODE   on or off: use provider sandbox settings for delegated children
                         (default: existing env.sh, else off)
  --gemini-standalone-sandbox MODE
                         on, off, or inherit: terminal sandbox for standalone
                         Antigravity in the Dashboard (default: existing env.sh,
                         else inherit Antigravity settings)
  --codex-network MODE   on or off: sandbox network access for Codex children
                         (default: existing env.sh, else on)
  --codex-bin PATH       Codex CLI executable used by the dashboard and child
                         launchers (default: existing env.sh, else `codex` on
                         this shell's PATH; empty when not installed)
  --codex-add-dirs PATHS ':'-separated extra writable roots for Codex children
                         on top of project, spawn dirs/roots, install dir,
                         worktrees, ~/.claude and ~/.codex (default: none)
  --child-resume-retention-days DAYS
                         Keep normal-finished Claude/Codex child resume credentials
                         for this many days (default: existing env.sh, else 30;
                         0 restores full deletion)
  --no-wsl-anchor        WSL (legacy dashboard): turn off the automatic hold.
                         The default holds WSL while agents work and releases
                         the hold after 60 idle seconds. The choice is saved in
                         env.sh; --wsl-anchor restores the hold.
  -h, --help             Show this help

--assume-yes is not --force: validation and safety errors remain fatal. It must
be selected explicitly by the user; an agent or automation must not add it on
the user's behalf. AGENTSTACK_ASSUME_YES=1 provides the same explicit opt-in.
The bundled ORRERY Mail service uses port 18765 by default.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=true
      export PYTHONDONTWRITEBYTECODE=1
      shift
      ;;
    --retire-legacy-mail)
      # Explicit opt-in. Without it a previous mail service is reported and left
      # running: stopping a service someone is using is the operator's call.
      RETIRE_LEGACY_MAIL=true
      shift
      ;;
    --mail|--mail=*|--update-mail|--keep-mail)
      # --mail auto|update|keep; --update-mail and --keep-mail are aliases.
      case "$1" in
        --mail) [[ $# -ge 2 ]] || { echo "error: --mail needs auto, update or keep" >&2; exit 2; }
                wanted="$2"; shift ;;
        --mail=*) wanted="${1#--mail=}" ;;
        *) wanted="${1#--}"; wanted="${wanted%-mail}" ;;
      esac
      case "$wanted" in
        auto|update|keep) ;;
        *) echo "error: --mail must be auto, update or keep (got: $wanted)" >&2; exit 2 ;;
      esac
      if [[ -n "$MAIL_UPDATE_MODE_FLAG" && "$MAIL_UPDATE_MODE_FLAG" != "$wanted" ]]; then
        echo "error: conflicting ORRERY Mail options: --mail $MAIL_UPDATE_MODE_FLAG and --mail $wanted" >&2
        exit 2
      fi
      MAIL_UPDATE_MODE_FLAG="$wanted"
      shift
      ;;
    --scope-migration-preflight)
      SCOPE_MIGRATION_PREFLIGHT=true
      shift
      ;;
    --print-mail-plan)
      PRINT_MAIL_PLAN=true
      shift
      ;;
    --print-mail-update-advice)
      PRINT_MAIL_ADVICE=true
      shift
      ;;
    -y|--assume-yes)
      ASSUME_YES=1
      shift
      ;;
    --with-mobile-push)
      WITH_MOBILE_PUSH=true
      shift
      ;;
    --enable-hermes)
      HERMES_OPT_IN="enable"
      shift
      ;;
    --disable-hermes)
      HERMES_OPT_IN="disable"
      shift
      ;;
    --dsh-node|--harness-cache|--managed-spawn-config)
      [[ $# -ge 2 ]] || { echo "error: $1 needs a path" >&2; exit 2; }
      case "$1" in
        --dsh-node) DSH_NODE="$2"; OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_DSH_NODE" ;;
        --managed-spawn-config) MANAGED_SPAWN_CONFIG_SETTING="$2"; OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_MANAGED_SPAWN_CONFIG" ;;
        *) HARNESS_CACHE="$2" ;;
      esac
      shift 2
      ;;
    --enable-dsh)
      DSH_OPT_IN="enable"
      shift
      ;;
    --disable-dsh)
      DSH_OPT_IN="disable"
      shift
      ;;
    --dashboard-only)
      if [[ -n "$TIER_OPTION" && "$TIER_OPTION" != "dashboard-only" ]]; then
        echo "error: --dashboard-only and --scoped are mutually exclusive" >&2
        exit 2
      fi
      TIER="tier0"
      TIER_OPTION="dashboard-only"
      shift
      ;;
    --scoped)
      if [[ -n "$TIER_OPTION" && "$TIER_OPTION" != "scoped" ]]; then
        echo "error: --dashboard-only and --scoped are mutually exclusive" >&2
        exit 2
      fi
      TIER="tier2"
      TIER_OPTION="scoped"
      shift
      ;;
    --install-dir)
      INSTALL_DIR="$2"
      shift 2
      ;;
    --project-key)
      PROJECT_KEY="$2"
      shift 2
      ;;
    --port)
      PORT="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_PORT"
      shift 2
      ;;
    --label-prefix)
      LABEL_PREFIX="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_LABEL_PREFIX"
      shift 2
      ;;
    --terminal)
      TERMINAL="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_TERMINAL"
      shift 2
      ;;
    --reset-settings)
      RESET_SETTINGS=1
      shift
      ;;
    --spawn-dirs)
      SPAWN_DIRS_SETTING="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_SPAWN_DIRS"
      shift 2
      ;;
    --spawn-roots)
      SPAWN_ROOTS_SETTING="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_SPAWN_ROOTS"
      shift 2
      ;;
    --codex-approval)
      CODEX_CHILD_APPROVAL_SETTING="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_CODEX_CHILD_APPROVAL"
      shift 2
      ;;
    --codex-child-overlay)
      CODEX_CHILD_CONFIG_OVERLAY_SETTING="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY"
      shift 2
      ;;
    --child-default-tools)
      if [[ $# -lt 2 ]]; then
        echo "error: --child-default-tools requires a value (empty clears it)" >&2
        exit 2
      fi
      CHILD_DEFAULT_TOOLS_SETTING="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_CHILD_DEFAULT_TOOLS"
      shift 2
      ;;
    --child-sandbox)
      if [[ $# -lt 2 ]]; then
        echo "error: --child-sandbox requires on or off" >&2
        exit 2
      fi
      CHILD_SANDBOX_SETTING="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_CHILD_SANDBOX"
      shift 2
      ;;
    --gemini-standalone-sandbox)
      case "${2-}" in
        on|off) GEMINI_STANDALONE_SANDBOX_SETTING="$2" ;;
        inherit) GEMINI_STANDALONE_SANDBOX_SETTING="" ;;
        *) echo "error: --gemini-standalone-sandbox requires on, off, or inherit" >&2; exit 2 ;;
      esac
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_GEMINI_STANDALONE_SANDBOX"
      shift 2
      ;;
    --codex-network)
      CODEX_NETWORK_SETTING="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_CODEX_NETWORK"
      shift 2
      ;;
    --codex-add-dirs)
      CODEX_ADD_DIRS_SETTING="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_CODEX_ADD_DIRS"
      shift 2
      ;;
    --child-resume-retention-days)
      CHILD_RESUME_RETENTION_DAYS_SETTING="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_CHILD_RESUME_RETENTION_DAYS"
      shift 2
      ;;
    --codex-bin)
      CODEX_BIN_SETTING="$2"
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_CODEX_BIN"
      shift 2
      ;;
    --no-wsl-anchor)
      WSL_ANCHOR_SETTING=0
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_WSL_ANCHOR"
      shift
      ;;
    --wsl-anchor)
      WSL_ANCHOR_SETTING=1
      OPTION_GIVEN="$OPTION_GIVEN AGENTSTACK_WSL_ANCHOR"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

[[ -z "$MAIL_UPDATE_MODE_FLAG" ]] || { MAIL_UPDATE_MODE="$MAIL_UPDATE_MODE_FLAG"; MAIL_UPDATE_MODE_EXPLICIT=x; }
MAIL_KEEP_CODE=keep_default
[[ -z "$MAIL_UPDATE_MODE_EXPLICIT" ]] || MAIL_KEEP_CODE=keep_requested
case "$MAIL_UPDATE_MODE" in
  auto|keep) ;;
  update) UPDATE_MAIL=true ;;
  *) echo "error: AGENTSTACK_MAIL_UPDATE must be auto, update or keep (got: $MAIL_UPDATE_MODE)" >&2; exit 2 ;;
esac

# Updaters can check the scope boundary before any install or service action.
if [[ "$SCOPE_MIGRATION_PREFLIGHT" == true ]]; then
  scope_args=(plan --json --for-cutover --home "$INSTALL_DIR" --mail-mode "$MAIL_UPDATE_MODE")
  if [[ -n "$MAIL_UPDATE_MODE_EXPLICIT" && "$MAIL_UPDATE_MODE" == keep ]]; then
    scope_args+=(--keep-explicit)
  fi
  [[ -z "${AGENTSTACK_MAIL_DB:-}" ]] || scope_args+=(--mail-db "$AGENTSTACK_MAIL_DB")
  [[ -z "${AGENTSTACK_MCP_URL:-}" ]] || scope_args+=(--fresh-mcp-url "$AGENTSTACK_MCP_URL")
  exec "$REPO_ROOT/bin/agentstack-scope-migrate" "${scope_args[@]}"
fi

# --print-mail-plan: one line for setup.sh's plan, before anything else runs.
# It reads the pidfile, the render it names and git; it never probes Codex,
# never needs a project key and always exits 0. A plan, not a promise: the
# real run still verifies the candidate and may keep the running build.
#   mail-plan: <switch|keep|unchanged|refuse|install> mode=<m> running=<id> to=<id> reason=<code>
print_mail_plan() {
  local service_root="${AGENTSTACK_MAIL_SERVICE_ROOT:-}" mcp_url="${AGENTSTACK_MCP_URL:-}" new_id
  new_id="${AGENTSTACK_MAIL_CANDIDATE_ID:-$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)}"
  python3 - "$INSTALL_DIR" "$service_root" "$mcp_url" "$REPO_ROOT" "${new_id:-source}" \
    "$MAIL_UPDATE_MODE" "${AGENTSTACK_MAIL_PACKAGE_SOURCE:-$REPO_ROOT/packages/agentstack_mail}" "$MAIL_KEEP_CODE" <<'PY' 2>/dev/null \
    || echo "mail-plan: refuse mode=$MAIL_UPDATE_MODE running= to=${new_id:-source} reason=plan_unavailable"
import json, os, pathlib, re, shlex, socket, subprocess, sys
from urllib.parse import urlparse

install_dir, service_root, mcp_url, repo, new_id, mode, package, keep_code = sys.argv[1:9]


def saved(name):
    try:
        lines = pathlib.Path(install_dir, "env.sh").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return ""
    for line in lines:
        match = re.match(rf"^\s*export\s+{name}=(.*)$", line)
        if match:
            try:
                parts = shlex.split(match.group(1), comments=True, posix=True)
            except ValueError:
                return ""
            return parts[0] if len(parts) == 1 else ""
    return ""


def emit(action, running, reason):
    print(f"mail-plan: {action} mode={mode} running={running} to={new_id} reason={reason}")
    raise SystemExit(0)


root = pathlib.Path(service_root or saved("AGENTSTACK_MAIL_DIR") or pathlib.Path(install_dir, "mail-service"))
url = urlparse(mcp_url or saved("AGENTSTACK_MCP_URL") or "http://127.0.0.1:18765/mcp")
try:
    pid_text, runner = (pathlib.Path(root, "runtime", "agentstack-mail.pid").read_text().splitlines() + ["", ""])[:2]
    os.kill(int(pid_text.split()[0]), 0)
except (OSError, ValueError, IndexError):
    runner = ""
if not runner:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        listening = probe.connect_ex((url.hostname or "127.0.0.1", url.port or 80)) == 0
    if not listening:
        emit("install", "", "no_running_mail")
    emit("keep" if mode == "keep" else "refuse", "", "deployment_unidentified")
render = pathlib.Path(runner).parent
try:
    running = json.loads((render / "deployment.json").read_text(encoding="utf-8")).get("source_id") or ""
except (OSError, ValueError, AttributeError):
    running = ""
running = running or render.name.rsplit("-", 1)[0]
if running == new_id:
    emit("unchanged", running, "same_candidate")


def tree(commit):
    if pathlib.Path(package).resolve() != pathlib.Path(repo, "packages", "agentstack_mail").resolve():
        return None
    done = subprocess.run(["git", "-C", repo, "rev-parse", "-q", "--verify", f"{commit}^{{commit}}:packages/agentstack_mail"],
                          capture_output=True, text=True)
    return done.stdout.strip() or None if done.returncode == 0 else None


old_tree = tree(running)
if old_tree is not None and old_tree == tree(new_id):
    emit("unchanged", running, "same_package")
emit("keep" if mode == "keep" else "switch", running, keep_code if mode == "keep" else "newer_build")
PY
}
if [[ "$PRINT_MAIL_PLAN" == true ]]; then
  print_mail_plan
  exit 0
fi
# --print-mail-update-advice: the "Mail is out of date" notice (what does not
# work, the risk of updating, the /mcp recovery) without the update command,
# for setup.sh to show next to its own. Reads only; always exits 0; prints
# nothing unless the running Mail is shown to be older: its commit is an
# ancestor of this checkout's. (A missing feature alone does not show that
# this checkout's build has it; doctor reports that case.)
if [[ "$PRINT_MAIL_ADVICE" == true ]]; then
  mail_plan_line="$(MAIL_UPDATE_MODE=update print_mail_plan)"
  case "$mail_plan_line" in
    "mail-plan: switch "*)
      plan_running="$(sed -n 's/.* running=\([^ ]*\).*/\1/p' <<< "$mail_plan_line")"
      plan_to="$(sed -n 's/.* to=\([^ ]*\).*/\1/p' <<< "$mail_plan_line")"
      plan_url="${AGENTSTACK_MCP_URL:-$(sed -n 's/^export AGENTSTACK_MCP_URL=//p' "$INSTALL_DIR/env.sh" 2>/dev/null | tr -d "\"'")}"
      python3 "$SCRIPT_DIR/lib/mail_update_notice.py" stale --without-how --only-if-stale \
        --repo "$REPO_ROOT" --running "$plan_running" \
        --to "$plan_to" ${plan_url:+--mcp-url "$plan_url"} 2>/dev/null || true
      ;;
  esac
  exit 0
fi

PROJECT_CONTEXT_LIB="$REPO_ROOT/hooks/project-context.sh"
if [[ ! -f "$PROJECT_CONTEXT_LIB" ]]; then
  echo "error: missing project context resolver: $PROJECT_CONTEXT_LIB" >&2
  exit 2
fi
# shellcheck disable=SC1090
. "$PROJECT_CONTEXT_LIB"
AGENTSTACK_LEGACY_PROJECT_KEY="$(agentstack_installed_env_value AGENTSTACK_PROJECT_KEY "$INSTALL_DIR/env.sh")"
export AGENTSTACK_LEGACY_PROJECT_KEY
PROJECT_KEY="$(agentstack_resolve_project_key "" "$INSTALL_DIR/env.sh" 0)"
if [[ -z "$PROJECT_KEY" && "${AGENTSTACK_RUNTIME_MODE:-$(agentstack_installed_env_value AGENTSTACK_RUNTIME_MODE "$INSTALL_DIR/env.sh")}" != fresh ]]; then
  echo "error: project key is required on first install; pass --project-key /absolute/path/to/project or set AGENTSTACK_PROJECT_KEY" >&2
  exit 2
fi
# Protection migration is installed-file-only. Presence (including empty) is
# significant, and both installed fields are validated before any writes.
# Ambient ROOTS is a computed session value and is never migration input.
PROTECTION_ENV_READER="$REPO_ROOT/hooks/installed-env.py"
INSTALLED_EXTRA_STATE=absent
INSTALLED_EXTRA_PROTECTED_ROOTS=""
INSTALLED_LEGACY_STATE=absent
LEGACY_PROTECTED_ROOTS=""
# A fresh install has no protection data to read. Do not require Python on PATH
# before preflight can aggregate missing commands / an incompatible interpreter.
# Existing settings still fail closed: no unreadable/invalid file is absence.
if [[ -e "$INSTALL_DIR/env.sh" || -L "$INSTALL_DIR/env.sh" ]]; then
  if [[ ! -f "$INSTALL_DIR/env.sh" ]]; then
    echo "error: installed env.sh must be a readable regular file; installed settings were not changed" >&2
    exit 2
  fi
  PROTECTION_READER_PYTHON="${AGENTSTACK_PYTHON:-python3}"
  command -v "$PROTECTION_READER_PYTHON" >/dev/null 2>&1 || PROTECTION_READER_PYTHON=python3
  if ! command -v "$PROTECTION_READER_PYTHON" >/dev/null 2>&1; then
    echo "error: Python is required to validate installed protection settings; installed settings were not changed" >&2
    exit 2
  fi
  INSTALLED_EXTRA_STATE="$("$PROTECTION_READER_PYTHON" "$PROTECTION_ENV_READER" state AGENTSTACK_EXTRA_PROTECTED_ROOTS "$INSTALL_DIR/env.sh")"
  INSTALLED_EXTRA_PROTECTED_ROOTS="$("$PROTECTION_READER_PYTHON" "$PROTECTION_ENV_READER" value AGENTSTACK_EXTRA_PROTECTED_ROOTS "$INSTALL_DIR/env.sh")"
  INSTALLED_LEGACY_STATE="$("$PROTECTION_READER_PYTHON" "$PROTECTION_ENV_READER" state AGENTSTACK_PROTECTED_ROOTS "$INSTALL_DIR/env.sh")"
  LEGACY_PROTECTED_ROOTS="$("$PROTECTION_READER_PYTHON" "$PROTECTION_ENV_READER" value AGENTSTACK_PROTECTED_ROOTS "$INSTALL_DIR/env.sh")"
fi
PRESERVE_LEGACY_PROTECTED_ROOTS=false
[[ "$INSTALLED_LEGACY_STATE" == absent ]] || PRESERVE_LEGACY_PROTECTED_ROOTS=true
PROTECTION_MIGRATION=false
if [[ "${AGENTSTACK_EXTRA_PROTECTED_ROOTS+x}" == x ]]; then
  EXTRA_PROTECTED_ROOTS="$AGENTSTACK_EXTRA_PROTECTED_ROOTS"
  EXTRA_PROTECTED_ROOTS_SOURCE="process AGENTSTACK_EXTRA_PROTECTED_ROOTS"
elif [[ "$INSTALLED_EXTRA_STATE" != absent ]]; then
  EXTRA_PROTECTED_ROOTS="$INSTALLED_EXTRA_PROTECTED_ROOTS"
  EXTRA_PROTECTED_ROOTS_SOURCE="$INSTALL_DIR/env.sh:AGENTSTACK_EXTRA_PROTECTED_ROOTS"
elif [[ "$INSTALLED_LEGACY_STATE" != absent ]]; then
  EXTRA_PROTECTED_ROOTS="$LEGACY_PROTECTED_ROOTS"
  EXTRA_PROTECTED_ROOTS_SOURCE="$INSTALL_DIR/env.sh:AGENTSTACK_PROTECTED_ROOTS"
  PROTECTION_MIGRATION=true
else
  EXTRA_PROTECTED_ROOTS=""
  EXTRA_PROTECTED_ROOTS_SOURCE="default (empty)"
fi
case "$EXTRA_PROTECTED_ROOTS" in
  *$'\n'*|*$'\r'*) echo "error: AGENTSTACK_EXTRA_PROTECTED_ROOTS must be a single-line literal value; installed settings were not changed" >&2; exit 2 ;;
esac
if [[ -n "${AGENTSTACK_PROTECTED_ROOTS:-}" &&
      "$AGENTSTACK_PROTECTED_ROOTS" != "$LEGACY_PROTECTED_ROOTS" ]]; then
  printf 'warning: ambient AGENTSTACK_PROTECTED_ROOTS=%q differs from installed legacy value %q; ignoring ambient roots (never migrated)\n' \
    "$AGENTSTACK_PROTECTED_ROOTS" "$LEGACY_PROTECTED_ROOTS" >&2
fi

# --dashboard-only copies no hooks/ and never launches a Codex child
# (spawn_child.sh): nothing on that path needs hooks/codex-bin.sh, so it must
# not be required to exist there either. Everything that loads or calls it
# is skipped for that tier, below (#243).
if [[ "$TIER" != tier0 ]]; then
# --- codex helper load (tests extract from here to the end marker) ---
# The launcher, doctor and installer resolve and probe Codex through the same
# functions (hooks/codex-bin.sh, #242); the installer keeps no copy of its
# own. install.sh is never run from an install destination (it copies
# $REPO_ROOT/hooks there, never the reverse), so the checkout's own copy is
# the only one that can ever be current; a missing or incompatible helper is
# a packaging error, not a reason to skip Codex detection silently.
CODEX_HELPER="$REPO_ROOT/hooks/codex-bin.sh"
if [[ ! -f "$CODEX_HELPER" ]]; then
  echo "error: missing Codex launcher helper: $CODEX_HELPER" >&2
  exit 2
fi
# shellcheck disable=SC1090
. "$CODEX_HELPER"
for CODEX_HELPER_FN in codex_bin_problem find_usable_codex_bin_in codex_launch_search_path codex_probe_budget_start codex_launch_context; do
  if ! declare -F "$CODEX_HELPER_FN" >/dev/null; then
    echo "error: Codex launcher helper is missing required function $CODEX_HELPER_FN: $CODEX_HELPER" >&2
    exit 2
  fi
done
unset CODEX_HELPER_FN
# --- end codex helper load ---
fi
case "$RESET_SETTINGS" in
  0|"") RESET_SETTINGS=0 ;;
  1) ;;
  *) echo "error: AGENTSTACK_RESET_SETTINGS must be 0 or 1 (got: $RESET_SETTINGS)" >&2; exit 2 ;;
esac
# --- setting resolution (tests extract from here to the end marker) ---
# Every setting a person chooses: explicit (an option or the environment) > the
# previous env.sh > the product default, in the order hooks/project-context.sh
# defines. The dashboard runs under launchd/systemd, so a shell `export` never
# reaches it and a re-install that forgot a setting silently undid it (#137).
#
# - Explicit includes an empty value: `AGENTSTACK_VAULT=` or `--codex-add-dirs ""`
#   puts that one setting back to its default.
# - Keep saved nondefault values even when the choice record is absent or
#   incomplete (#354). Record them for subsequent installs. A recorded choice
#   equal to today's default remains a choice; removing a value or explicitly
#   clearing it still returns that setting to its default.
# - A value in the environment equal to what env.sh recorded is an echo of
#   env.sh (the updater and some shell profiles source it), not a new
#   choice: normal inheritance or reset applies. An option is always a request. Only
#   an env.sh with the record can be echoed; before it, the value is explicit.
# - --reset-settings drops the previous choices. What names the data and the
#   services running on it (project key, extra protected roots, the Mail state and
#   service roots and socket, the label prefix, the Mail launchd label, the MCP
#   URL) is kept: resetting those left the old Mail job running on the same
#   database next to a new one (review of #146).
SETTINGS_ENV_FILE="$INSTALL_DIR/env.sh"
CHOSEN_SETTINGS=""
SETTING_SOURCE=""
PREVIOUS_CHOSEN=""
PREVIOUS_CHOSEN_RECORDED=false
if [[ -f "$SETTINGS_ENV_FILE" ]] && grep -q '^export AGENTSTACK_CHOSEN_SETTINGS=' "$SETTINGS_ENV_FILE"; then
  PREVIOUS_CHOSEN_RECORDED=true
  PREVIOUS_CHOSEN="$(agentstack_installed_env_value AGENTSTACK_CHOSEN_SETTINGS "$SETTINGS_ENV_FILE")"
fi

setting_listed() {
  case " $2 " in *" $1 "*) return 0 ;; esac
  return 1
}

setting_previously_chosen() {
  local name="$1" saved="$2" default="$3"
  if [[ "$PREVIOUS_CHOSEN_RECORDED" == true ]]; then
    setting_listed "$name" "$PREVIOUS_CHOSEN"
    return
  fi
  case "$name" in
    AGENTSTACK_PATH|AGENTSTACK_PYTHON) return 1 ;;
  esac
  [[ "$saved" != "$default" ]]
}

# resolve_setting VAR NAME DEFAULT [MODE [ENV_NAME]]
#   VAR holds the explicit value on entry (from ENV_NAME, default NAME, or an
#   option) and the value in effect on return; SETTING_SOURCE says which of
#   explicit / saved / default it is. MODE `kept` inherits the saved value even
#   under --reset-settings and whether or not it was chosen; `found` inherits
#   it, chosen or not, unless reset (a location the installer found itself).
resolve_setting() {
  local var="$1" name="$2" default="${3:-}" mode="${4:-chosen}" env_name="${5:-$2}"
  local value="${!1:-}" saved given=""
  saved="$(agentstack_installed_env_value "$name" "$SETTINGS_ENV_FILE")"
  if setting_listed "$env_name" "$OPTION_GIVEN"; then
    given=option
  elif [[ -n "${!env_name+x}" ]]; then
    given=environment
    # Only against a record of choices: before it, a value someone passes on
    # every install looks the same as an echo, and taking it for one sent it
    # back to the default and flipped it on the next install (#146, N-1).
    if [[ "$PREVIOUS_CHOSEN_RECORDED" == true && -n "$saved" && "$value" == "$saved" ]]; then
      given=""
    fi
  fi
  if [[ -n "$given" ]]; then
    if [[ -n "$value" ]]; then
      SETTING_SOURCE=explicit
      CHOSEN_SETTINGS="${CHOSEN_SETTINGS:+$CHOSEN_SETTINGS }$name"
    else
      value="$default"
      SETTING_SOURCE=default
    fi
  elif [[ -n "$saved" ]] && {
    [[ "$mode" == kept ]] ||
      { [[ "$RESET_SETTINGS" != 1 ]] &&
        { [[ "$mode" == found ]] || [[ "$saved" != "$default" ]] ||
          setting_previously_chosen "$name" "$saved" "$default"; }; }
  }; then
    value="$saved"
    SETTING_SOURCE=saved
    # Kept or found without being chosen stays unchosen in the record.
    if [[ "$mode" == chosen ]] || setting_previously_chosen "$name" "$saved" "$default"; then
      CHOSEN_SETTINGS="${CHOSEN_SETTINGS:+$CHOSEN_SETTINGS }$name"
    fi
  else
    value="$default"
    SETTING_SOURCE=default
  fi
  printf -v "$var" '%s' "$value"
}
# --- end setting resolution ---

resolve_setting PORT AGENTSTACK_PORT 8770
resolve_setting DSH_NODE AGENTSTACK_DSH_NODE "" kept
resolve_setting MANAGED_SPAWN_CONFIG_SETTING AGENTSTACK_MANAGED_SPAWN_CONFIG ""
resolve_setting RUNTIME_MODE_SETTING AGENTSTACK_RUNTIME_MODE legacy kept
resolve_setting FRESH_CONTEXT_SETTING AGENTSTACK_FRESH_CLIENT_CONTEXT "" kept
resolve_setting FRESH_SOCKET_SETTING AGENTSTACK_FRESH_DASHBOARD_SOCKET "" kept
resolve_setting DASHBOARD_ALLOWED_ORIGINS_SETTING AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS ""
resolve_setting LABEL_PREFIX AGENTSTACK_LABEL_PREFIX org.agentstack kept
LABEL_PREFIX_SOURCE="$SETTING_SOURCE"
resolve_setting TERMINAL AGENTSTACK_TERMINAL auto
resolve_setting MCP_URL AGENTSTACK_MCP_URL http://127.0.0.1:18765/mcp kept
resolve_setting PATH_VALUE AGENTSTACK_PATH /opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
# An explicit AGENTSTACK_PYTHON must work or the install stops; one recorded
# before is only tried first, and select_python searches again without it.
resolve_setting PYTHON_CHOICE AGENTSTACK_PYTHON ""
case "$SETTING_SOURCE" in
  explicit) PYTHON_REQUESTED="$PYTHON_CHOICE" ;;
  saved) PYTHON_INHERITED="$PYTHON_CHOICE" ;;
esac
resolve_setting DELIVERABLE_ROOTS AGENTSTACK_DELIVERABLE_ROOTS
resolve_setting LANG_SETTING AGENTSTACK_LANG
resolve_setting MURMUR_SETTING AGENTSTACK_MURMUR
resolve_setting VAULT_SETTING AGENTSTACK_VAULT
resolve_setting AUTO_OPEN_CHILD_SETTING AGENTSTACK_AUTO_OPEN_CHILD 1
resolve_setting SPAWN_DIRS_SETTING AGENTSTACK_SPAWN_DIRS
resolve_setting SPAWN_ROOTS_SETTING AGENTSTACK_SPAWN_ROOTS
resolve_setting WORKTREE_ROOT_SETTING AGENTSTACK_WORKTREE_ROOT "$INSTALL_DIR/worktrees"
resolve_setting CODEX_SANDBOX_SETTING AGENTSTACK_CODEX_SANDBOX workspace-write
resolve_setting CHILD_SANDBOX_SETTING AGENTSTACK_CHILD_SANDBOX off
resolve_setting DSH_APPROVAL_MODE_SETTING AGENTSTACK_DSH_APPROVAL_MODE ""
resolve_setting GEMINI_STANDALONE_SANDBOX_SETTING AGENTSTACK_GEMINI_STANDALONE_SANDBOX ""
resolve_setting CODEX_CHILD_APPROVAL_SETTING AGENTSTACK_CODEX_CHILD_APPROVAL never
resolve_setting CODEX_CHILD_CONFIG_OVERLAY_SETTING AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY
resolve_setting CODEX_NETWORK_SETTING AGENTSTACK_CODEX_NETWORK on
resolve_setting CHILD_DEFAULT_TOOLS_SETTING AGENTSTACK_CHILD_DEFAULT_TOOLS
resolve_setting CODEX_ADD_DIRS_SETTING AGENTSTACK_CODEX_ADD_DIRS
resolve_setting CHILD_RESUME_RETENTION_DAYS_SETTING AGENTSTACK_CHILD_RESUME_RETENTION_DAYS 30
resolve_setting WSL_ANCHOR_SETTING AGENTSTACK_WSL_ANCHOR 1
case "$WSL_ANCHOR_SETTING" in
  0|1) ;;
  *)
    echo "error: AGENTSTACK_WSL_ANCHOR must be 0 or 1 (got: $WSL_ANCHOR_SETTING)" >&2
    exit 2
    ;;
esac
# --- codex launcher resolution (tests extract from here to the end marker) ---
# Candidate search and probing (WSL Windows-shim rejection, the `--version`
# timeout, the probe-kill cleanup) live in hooks/codex-bin.sh, loaded above,
# so the installer judges a codex the same way the launcher and doctor do.
# Only the per-user search locations differ by caller; codex_launch_search_path
# already matches hooks/spawn_child.sh's own list (including nvm), so the
# installer no longer keeps a separate, narrower one.
find_usable_codex_bin() {
  find_usable_codex_bin_in "$(codex_launch_search_path)"
}
# --- end codex launcher resolution ---

resolve_codex_install_setting() {
resolve_setting CODEX_BIN_SETTING AGENTSTACK_CODEX_BIN "" found
if [[ "$TIER" == tier0 ]]; then
  # --dashboard-only: see the note above where the helper would otherwise load.
  CODEX_CONTEXT_NOTE="not checked: --dashboard-only does not use Codex"
else
# A candidate must be probed the way a spawned child will actually run it —
# its own login shell, with codex_launch_path's PATH (the resolved target's
# own bin, so an npm shim finds the node it was installed with) — not under
# this installer's own PATH. Judging it any other way can save a value here
# that the launcher then rejects, or reject one (an nvm-style codex whose
# node is not on this shell's PATH) that the launcher would have accepted
# (#239, #243). codex_launch_context sets this up; doctor and the launcher
# (spawn_child.sh) call the same function. There is no second, direct-PATH
# way to probe a candidate here: a PATH with neither zsh nor bash means no
# entry point can judge a candidate the way the child will actually run it,
# so none of them do, rather than installer alone falling back to a
# different (and looser) judgment that the launcher would then reject.
#
# codex_launch_context's own failure is not one of preflight's checks
# (run_preflight, further down, only requires git and tmux) and is not fatal
# here either: a person not using Codex must not have their install stopped
# over it. Deferred to here, not right after loading the helper above: that
# used to run before preflight at all, turning preflight's aggregated "N
# problem(s)" report into a single unrelated-looking error for anyone
# missing git or tmux too (#243).
CODEX_CONTEXT_AVAILABLE=1
if ! codex_launch_context; then
  CODEX_CONTEXT_AVAILABLE=0
fi
if [[ "$SETTING_SOURCE" == explicit ]]; then
  # An explicit --codex-bin / AGENTSTACK_CODEX_BIN is a direct request: it is
  # rejected, not silently left unchecked, when it cannot be judged at all.
  if [[ "$CODEX_CONTEXT_AVAILABLE" != 1 ]]; then
    echo "error: --codex-bin / AGENTSTACK_CODEX_BIN cannot be used: no login shell (zsh or bash) found on PATH to probe it under; set AGENTSTACK_CHILD_SHELL" >&2
    exit 2
  fi
  codex_probe_budget_start
  if codex_explicit_reason="$(codex_bin_problem "$CODEX_BIN_SETTING")" && [[ -n "$codex_explicit_reason" ]]; then
    echo "error: --codex-bin / AGENTSTACK_CODEX_BIN cannot be used: $CODEX_BIN_SETTING ($codex_explicit_reason)" >&2
    exit 2
  fi
elif [[ "$CODEX_CONTEXT_AVAILABLE" != 1 ]]; then
  # No candidate can be judged: do not search, do not save a new value, and
  # do not touch a saved one either (it is not "stale" — it was never
  # checked this run). codex bin: in the summary says so explicitly.
  CODEX_CONTEXT_NOTE="not checked: no login shell (zsh or bash) found on PATH for the probe context; set AGENTSTACK_CHILD_SHELL"
  echo "note: Codex launcher checks skipped: $CODEX_CONTEXT_NOTE" >&2
else
  # codex_probe_budget_start must run in this shell, not inside a $(...)
  # subshell: a subshell's CODEX_PROBE_DEADLINE cannot be read back here,
  # which would silently drop the budget check below. One budget, started
  # once, covers the installed/stale check and the PATH scan together, so a
  # path that appears in both is judged (and timed) only once (#243).
  codex_probe_budget_start
  if [[ -n "$CODEX_BIN_SETTING" ]]; then
    # A stale path from an earlier install (Node upgraded, prefix moved, or a
    # Windows shim picked up under WSL) must not pin the dashboard to a binary
    # that cannot run. An explicit --codex-bin that cannot run is rejected
    # above instead.
    CODEX_JUDGED="$CODEX_JUDGED$CODEX_BIN_SETTING:"
    codex_stale_reason="$(codex_bin_problem "$CODEX_BIN_SETTING")"
    if [[ -n "$codex_stale_reason" ]]; then
      echo "note: installed AGENTSTACK_CODEX_BIN=$CODEX_BIN_SETTING is stale ($codex_stale_reason); resolving codex again" >&2
      CODEX_BIN_SETTING=""
    fi
  fi
  if [[ -z "$CODEX_BIN_SETTING" ]]; then
    CODEX_BIN_SETTING="$(find_usable_codex_bin)"
    # A candidate that is never reached, or is reached only after the shared
    # probe budget ran out, must not read the same as "nothing is installed":
    # the next install may have found it if it had more time (a slow PATH, a
    # loaded machine), where "nothing is installed" would not change.
    if [[ -z "$CODEX_BIN_SETTING" && -n "$CODEX_PROBE_DEADLINE" ]] && (( SECONDS >= CODEX_PROBE_DEADLINE )); then
      # Distinct from plain "not found" in the summary too (not just stderr):
      # the next install may find it with more time, where "not found" would
      # not change (#243).
      CODEX_CONTEXT_NOTE="not checked: the ${CODEX_PROBE_BUDGET_SECONDS}s candidate-probe budget ran out before every candidate on PATH could be tried"
      echo "note: Codex detection stopped after the ${CODEX_PROBE_BUDGET_SECONDS}s candidate-probe budget was spent, before every candidate on PATH could be tried; AGENTSTACK_CODEX_BIN is left unset. Pass --codex-bin /path/to/codex, or remove/fix the slow candidate on PATH and re-run install." >&2
    fi
  fi
fi
fi
# A Node-installed `codex` is a wrapper that loads its platform package through
# whichever `node` is first on PATH; under the service's own PATH that is a
# different Node than the one it was installed under, and the wrapper dies with
# "Missing optional dependency". Putting the binary's own directory first keeps
# it with its runtime — the service otherwise cannot read Codex usage at all.
if [[ -n "$CODEX_BIN_SETTING" ]]; then
  codex_bin_dir="$(cd "$(dirname "$CODEX_BIN_SETTING")" 2>/dev/null && pwd -P || true)"
  if [[ -n "$codex_bin_dir" && ":$PATH_VALUE:" != *":$codex_bin_dir:"* ]]; then
    PATH_VALUE="$codex_bin_dir:$PATH_VALUE"
  fi
fi
}
# Product defaults are written out explicitly so env.sh, the service definition
# and install-state.json all say what a child actually gets.
AUTO_OPEN_CHILD_SETTING="${AUTO_OPEN_CHILD_SETTING:-1}"
CODEX_CHILD_APPROVAL_SETTING="${CODEX_CHILD_APPROVAL_SETTING:-never}"
CODEX_NETWORK_SETTING="${CODEX_NETWORK_SETTING:-on}"
CHILD_SANDBOX_SETTING="${CHILD_SANDBOX_SETTING:-off}"
CHILD_RESUME_RETENTION_DAYS_SETTING="${CHILD_RESUME_RETENTION_DAYS_SETTING:-30}"
resolve_setting PORTRAITS_DIR_SETTING AGENTSTACK_PORTRAITS_DIR
resolve_setting CUSTOM_PORTRAITS_SETTING AGENTSTACK_CUSTOM_PORTRAITS
# An empty AGENTSTACK_CLAUDE_MODELS is itself a choice: the built-in list.
resolve_setting CLAUDE_MODELS_SETTING AGENTSTACK_CLAUDE_MODELS
resolve_setting CODEX_MODELS_SETTING AGENTSTACK_CODEX_MODELS
resolve_setting CODEX_DEFAULT_MODEL_SETTING AGENTSTACK_CODEX_DEFAULT_MODEL
resolve_setting CODEX_DEFAULT_EFFORT_SETTING AGENTSTACK_CODEX_DEFAULT_EFFORT
resolve_setting GEMINI_MODEL_SETTING AGENTSTACK_GEMINI_MODEL
resolve_setting GEMINI_EFFORT_SETTING AGENTSTACK_GEMINI_EFFORT

# Pass the new settings as data, never interpolate them into Python source.
export AGENTSTACK_CLAUDE_MODELS="$CLAUDE_MODELS_SETTING"

HOOKS_DIR="$INSTALL_DIR/hooks"
SKILLS_DIR="$INSTALL_DIR/skills"
DASHBOARD_DIR="$INSTALL_DIR/dashboard"
BIN_DIR="$INSTALL_DIR/bin"
RUNTIME_DIR="$INSTALL_DIR/runtime"
CONNECTIONS_DIR="$INSTALL_DIR/connections"
PERSISTENT_PROFILES_DIR="$INSTALL_DIR/profiles"
BACKUPS_DIR="$INSTALL_DIR/backups"
ENV_FILE="$INSTALL_DIR/env.sh"
MANIFEST="$INSTALL_DIR/install-state.json"
CLAUDE_SETTINGS="${AGENTSTACK_CLAUDE_SETTINGS:-$HOME/.claude/settings.json}"
# Not inherited: a sandbox override for tests and trials, not a setting. A later
# plain install writes the real ~/.claude.json (review of #146).
CLAUDE_JSON="${AGENTSTACK_CLAUDE_JSON:-$HOME/.claude.json}"
CLAUDE_SKILLS_DIR="$HOME/.claude/skills"
CODEX_SKILLS_DIR="${CODEX_HOME:-$HOME/.codex}/skills"
GEMINI_SKILLS_DIR="${AGENTSTACK_GEMINI_SKILLS_DIR:-$HOME/.gemini/config/skills}"
SAFE_MERGE_RESULT_FILE="$RUNTIME_DIR/settings-merge-result.json"
MCP_MERGE_RESULT_FILE="$RUNTIME_DIR/claude-mcp-merge-result.json"
MAIL_DB="${AGENTSTACK_MAIL_DB:-}"
MANAGED_AGENTS_FILE="${AGENTSTACK_MANAGED_AGENTS_FILE:-}"
resolve_setting MANAGED_AGENTS_FILE AGENTSTACK_MANAGED_AGENTS_FILE "$RUNTIME_DIR/managed_agents.txt"
DASHBOARD_LOG="${AGENTSTACK_DASHBOARD_LOG:-}"
resolve_setting DASHBOARD_LOG AGENTSTACK_DASHBOARD_LOG "$RUNTIME_DIR/dashboard.log"
DASHBOARD_LOG_MAX_BYTES="${AGENTSTACK_DASHBOARD_LOG_MAX_BYTES:-}"
resolve_setting DASHBOARD_LOG_MAX_BYTES AGENTSTACK_DASHBOARD_LOG_MAX_BYTES 5242880
DASHBOARD_LOG_BACKUPS="${AGENTSTACK_DASHBOARD_LOG_BACKUPS:-}"
resolve_setting DASHBOARD_LOG_BACKUPS AGENTSTACK_DASHBOARD_LOG_BACKUPS 3
DASHBOARD_RESTART_DELAY="${AGENTSTACK_DASHBOARD_RESTART_DELAY:-}"
resolve_setting DASHBOARD_RESTART_DELAY AGENTSTACK_DASHBOARD_RESTART_DELAY 5
# Keep only explicit Mail overrides in env.sh. The immutable Mail service
# env supplies its own defaults, including for the offline candidate check.
MAIL_ENV_OVERRIDE_KEYS="AGENTSTACK_MAIL_LOG_RICH_ENABLED AGENTSTACK_MAIL_TOOLS_LOG_ENABLED AGENTSTACK_MAIL_LOG_MAX_BYTES AGENTSTACK_MAIL_LOG_BACKUPS
AGENTSTACK_MAIL_HEALTH_WATCHDOG AGENTSTACK_MAIL_HEALTH_WATCHDOG_START_GRACE AGENTSTACK_MAIL_HEALTH_WATCHDOG_INTERVAL
AGENTSTACK_MAIL_HEALTH_WATCHDOG_TIMEOUT AGENTSTACK_MAIL_HEALTH_WATCHDOG_FAILURES AGENTSTACK_MAIL_HEALTH_WATCHDOG_COOLDOWN
AGENTSTACK_MAIL_HEALTH_WATCHDOG_MAX_RESTARTS"
for mail_setting in $MAIL_ENV_OVERRIDE_KEYS; do
  resolve_setting "$mail_setting" "$mail_setting" ""
  if [[ -n "${!mail_setting}" ]]; then
    export "$mail_setting"
  else
    unset "$mail_setting"
  fi
done
LABEL="$LABEL_PREFIX.agentdashboard"
URL="http://127.0.0.1:$PORT/"
ACTIVE_SERVICE_KIND=""
SERVICE_PATH=""
SERVICE_HEALTHY=false
SERVICE_FALLBACK_USED=false
EXISTING_AGENT_MAIL_SERVER=false
AGENT_MAIL_RUNNER=""
AGENT_MAIL_PIDFILE=""
AGENT_MAIL_LOG=""
AGENT_MAIL_SERVICE_KIND=""
AGENT_MAIL_SERVICE_PATH=""
# Login-time autostart for ORRERY Mail. `agentstack-mailctl start` daemonizes
# with nohup, which does not survive a reboot: the dashboard has had a launchd /
# systemd unit since day one, mail never did. A machine that reboots therefore
# came back with a dashboard and no mail server.
MAIL_AUTOSTART_LABEL="$LABEL_PREFIX.mail"
# Only a deliberately scoped install pins its own service label; leaving it
# empty keeps the historical default for everybody else, whose running job was
# registered under that name long before this setting existed.
# The label the previous install registered is kept (even under reset: it
# names the running job), unless the prefix it came from was given explicitly.
# An operator who named the label keeps it. Deriving one from the prefix would
# point this install at a job nobody registered under that name.
MAIL_LAUNCHD_LABEL_SETTING="${AGENTSTACK_MAIL_LAUNCHD_LABEL:-}"
resolve_setting MAIL_LAUNCHD_LABEL_SETTING AGENTSTACK_MAIL_LAUNCHD_LABEL "" kept
if [[ "$SETTING_SOURCE" == saved && "$LABEL_PREFIX_SOURCE" == explicit ]]; then
  MAIL_LAUNCHD_LABEL_SETTING=""
fi
if [[ -n "$MAIL_LAUNCHD_LABEL_SETTING" ]]; then
  :
elif [[ "$LABEL_PREFIX" == "org.agentstack" ]]; then
  MAIL_LAUNCHD_LABEL_SETTING=""
else
  MAIL_LAUNCHD_LABEL_SETTING="$LABEL_PREFIX.mail-service"
fi
AGENT_MAIL_AUTOSTART_KIND=""
AGENT_MAIL_AUTOSTART_PATH=""
# systemd needs a second file (service + timer); launchd does it in one plist.
AGENT_MAIL_AUTOSTART_SERVICE_PATH=""
# The Mail watcher turns signal files into tmux prompt injections. Until
# 2026-09-07 only `agent-start` and the Codex bootstrap started it (a detached
# tmux session), so a host whose agents were all spawned from the dashboard had
# signals piling up and nothing delivering them (WSL2 after `wsl --shutdown`:
# watcher_running=false, six signals stuck, agents never notified).
MAIL_WATCHER_LABEL="$LABEL_PREFIX.mail-watcher"
AGENT_MAIL_WATCHER_KIND=""
AGENT_MAIL_WATCHER_PATH=""
NATIVE_MAIL_EXISTING=false
PROVISION_NATIVE_MAIL=false
NATIVE_MAIL_DEPLOYMENT_IDENTIFIED=true
NATIVE_MAIL_ENROLL_AVAILABLE=true
NATIVE_MAIL_AUTOSTART_MANAGED_BY_INSTALL=true
# Where ORRERY Mail keeps its database. Falling back to the default here would
# quietly start an empty one, so the previous install's roots are inherited even
# under --reset-settings. env.sh records the service root as AGENTSTACK_MAIL_DIR.
NATIVE_MAIL_STATE_ROOT="${AGENTSTACK_MAIL_STATE_ROOT:-}"
resolve_setting NATIVE_MAIL_STATE_ROOT AGENTSTACK_MAIL_STATE_ROOT "$HOME/.agentstack/mail" kept
MAIL_STATE_ROOT_SOURCE="$SETTING_SOURCE"
NATIVE_MAIL_SERVICE_ROOT="${AGENTSTACK_MAIL_SERVICE_ROOT:-}"
resolve_setting NATIVE_MAIL_SERVICE_ROOT AGENTSTACK_MAIL_DIR "$INSTALL_DIR/mail-service" kept \
  AGENTSTACK_MAIL_SERVICE_ROOT
NATIVE_MAIL_PACKAGE_SOURCE="${AGENTSTACK_MAIL_PACKAGE_SOURCE:-$REPO_ROOT/packages/agentstack_mail}"
NATIVE_MAIL_SOURCE_ID="${AGENTSTACK_MAIL_CANDIDATE_ID:-}"
if [[ -z "$NATIVE_MAIL_SOURCE_ID" ]]; then
  NATIVE_MAIL_SOURCE_ID="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)"
  NATIVE_MAIL_SOURCE_ID="${NATIVE_MAIL_SOURCE_ID:-source}"
fi
NATIVE_MAIL_VENV_EXPLICIT="${AGENTSTACK_MAIL_SERVICE_VENV+x}"
NATIVE_MAIL_VENV="${AGENTSTACK_MAIL_SERVICE_VENV:-$NATIVE_MAIL_SERVICE_ROOT/candidates/$NATIVE_MAIL_SOURCE_ID/venv}"
NATIVE_MAIL_ENROLL_BIN="$NATIVE_MAIL_VENV/bin/agentstack-enroll"
NATIVE_MAIL_ENV_EXPLICIT="${AGENTSTACK_MAIL_SERVICE_ENV+x}"
NATIVE_MAIL_ENV="${AGENTSTACK_MAIL_SERVICE_ENV:-$NATIVE_MAIL_SERVICE_ROOT/renders/pending/service.env}"
NATIVE_MAIL_RUNNER="$(dirname "$NATIVE_MAIL_ENV")/run-agentstack-mail.sh"
NATIVE_MAIL_DEPLOYMENT="$(dirname "$NATIVE_MAIL_ENV")/deployment.json"
NATIVE_MAIL_PIDFILE="$NATIVE_MAIL_SERVICE_ROOT/runtime/agentstack-mail.pid"
NATIVE_MAIL_LOG="$NATIVE_MAIL_SERVICE_ROOT/runtime/agentstack-mail.log"
# Empty means "derive it from the state root" (below). A socket the previous
# install recorded belongs with that install's state root, so it is inherited
# like the roots (even under --reset-settings), unless the state root itself was
# given explicitly: a socket derived for another root would be shared by two.
NATIVE_MAIL_MANAGEMENT_SOCKET="${AGENTSTACK_MAIL_MANAGEMENT_SOCKET:-}"
resolve_setting NATIVE_MAIL_MANAGEMENT_SOCKET AGENTSTACK_MAIL_MANAGEMENT_SOCKET "" kept
MAIL_SOCKET_SOURCE="$SETTING_SOURCE"
if [[ "$SETTING_SOURCE" == saved && "$MAIL_STATE_ROOT_SOURCE" == explicit ]]; then
  NATIVE_MAIL_MANAGEMENT_SOCKET=""
  MAIL_SOCKET_SOURCE=default
fi
AGENT_MAIL_NAME_CAPABILITY_JSON='{"status":"unknown","evidence":"not-inspected","enforcement_mode":"unknown","mail_dir":"","detail":"installer has not inspected ORRERY Mail naming source","warning":"requested-name handling is unknown"}'
PREFLIGHT_OS=""
PREFLIGHT_ERRORS=()
PYTHON_SELECTION_ERROR=""

MAIL_DIR="$NATIVE_MAIL_SERVICE_ROOT"
MAIL_HOME="$NATIVE_MAIL_STATE_ROOT"
MAIL_DB="$NATIVE_MAIL_STATE_ROOT/storage.sqlite3"
MAIL_ENV="$NATIVE_MAIL_ENV"
SIGNALS_DIR="$NATIVE_MAIL_STATE_ROOT/signals"
AGENT_MAIL_RUNNER="$NATIVE_MAIL_RUNNER"
AGENT_MAIL_PIDFILE="$NATIVE_MAIL_PIDFILE"
AGENT_MAIL_LOG="$NATIVE_MAIL_LOG"

say() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# ssh の非 login shell では uv が PATH に無いことがある。preflight と
# provisioning の両方がこの 1 つの解決結果を使う。
UV_BIN=""
find_uv() {
  [[ -n "$UV_BIN" ]] && return 0
  local found
  found="$(command -v uv 2>/dev/null || true)"
  if [[ -z "$found" ]]; then
    local candidate
    for candidate in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; do
      if [[ -x "$candidate" ]]; then
        found="$candidate"
        say "uv: $found (not on PATH)"
        break
      fi
    done
  fi
  [[ -n "$found" ]] || return 1
  UV_BIN="$found"
}

# Show actual changes only for these documented, non-secret settings. Never
# dump arbitrary saved settings: other values may contain credentials.
report_setting_changes() {
  [[ -f "$SETTINGS_ENV_FILE" ]] || return 0
  local name before after
  for name in AGENTSTACK_AUTO_OPEN_CHILD AGENTSTACK_PORTRAITS_DIR; do
    before="$(agentstack_installed_env_value "$name" "$SETTINGS_ENV_FILE")"
    case "$name" in
      AGENTSTACK_AUTO_OPEN_CHILD)
        before="${before:-1}"
        after="$AUTO_OPEN_CHILD_SETTING"
        ;;
      AGENTSTACK_PORTRAITS_DIR) after="$PORTRAITS_DIR_SETTING" ;;
    esac
    if [[ "$before" != "$after" ]]; then
      say "setting change: $name: ${before:-(empty)} -> ${after:-(empty)}"
    fi
  done
}

# Each `:`-separated entry must be absolute or start with `~` (the dashboard
# expands `~` itself). A missing directory is only a warning: presets often
# name checkouts that are cloned after the install.
validate_spawn_paths() {
  local name="$1" raw="$2" entry expanded
  local parts=()
  [[ -n "$raw" ]] || return 0
  IFS=':' read -r -a parts <<< "$raw"
  for entry in "${parts[@]}"; do
    [[ -n "$entry" ]] || continue
    case "$entry" in
      /*|"~"|"~/"*) ;;
      *)
        echo "error: $name entries must be absolute paths or start with ~ (got: $entry)" >&2
        exit 2
        ;;
    esac
    expanded="$entry"
    if [[ "$entry" == "~" ]]; then
      expanded="$HOME"
    elif [[ "$entry" == "~/"* ]]; then
      expanded="$HOME/${entry#\~/}"
    fi
    [[ -d "$expanded" ]] || warn "$name: directory does not exist yet: $entry"
  done
}
validate_spawn_paths AGENTSTACK_SPAWN_DIRS "$SPAWN_DIRS_SETTING"
validate_spawn_paths AGENTSTACK_SPAWN_ROOTS "$SPAWN_ROOTS_SETTING"
validate_spawn_paths AGENTSTACK_WORKTREE_ROOT "$WORKTREE_ROOT_SETTING"
validate_spawn_paths AGENTSTACK_PORTRAITS_DIR "$PORTRAITS_DIR_SETTING"
validate_spawn_paths AGENTSTACK_CUSTOM_PORTRAITS "$CUSTOM_PORTRAITS_SETTING"
validate_spawn_paths AGENTSTACK_CODEX_ADD_DIRS "$CODEX_ADD_DIRS_SETTING"
case "$AUTO_OPEN_CHILD_SETTING" in
  0|1) ;;
  *)
    echo "error: AGENTSTACK_AUTO_OPEN_CHILD must be 0 or 1" >&2
    exit 2
    ;;
esac
case "$CODEX_SANDBOX_SETTING" in
  read-only|workspace-write|danger-full-access) ;;
  *) die "AGENTSTACK_CODEX_SANDBOX must be read-only, workspace-write or danger-full-access" ;;
esac
case "$CHILD_SANDBOX_SETTING" in
  on|off) ;;
  *) die "AGENTSTACK_CHILD_SANDBOX must be on or off" ;;
esac
case "$DSH_APPROVAL_MODE_SETTING" in
  ""|workspace-write|auto-review|danger-full-access) ;;
  *) die "AGENTSTACK_DSH_APPROVAL_MODE must be workspace-write, auto-review, or danger-full-access" ;;
esac
case "$GEMINI_STANDALONE_SANDBOX_SETTING" in
  on|off|"") ;;
  *) die "AGENTSTACK_GEMINI_STANDALONE_SANDBOX must be on, off, or empty" ;;
esac
case "$CODEX_CHILD_APPROVAL_SETTING" in
  never|on-request|on-failure|untrusted) ;;
  *)
    echo "error: --codex-approval must be never, on-request, on-failure or untrusted (got: $CODEX_CHILD_APPROVAL_SETTING)" >&2
    exit 2
    ;;
esac
if [[ -n "$CODEX_CHILD_CONFIG_OVERLAY_SETTING" ]]; then
  if [[ "$CODEX_CHILD_CONFIG_OVERLAY_SETTING" != /* ]]; then
    echo "error: --codex-child-overlay must be an absolute path (got: $CODEX_CHILD_CONFIG_OVERLAY_SETTING)" >&2
    exit 2
  fi
  if [[ ! -f "$CODEX_CHILD_CONFIG_OVERLAY_SETTING" ]]; then
    echo "error: --codex-child-overlay file does not exist: $CODEX_CHILD_CONFIG_OVERLAY_SETTING" >&2
    exit 2
  fi
fi
case "$CODEX_NETWORK_SETTING" in
  on|off) ;;
  *)
    echo "error: --codex-network must be on or off (got: $CODEX_NETWORK_SETTING)" >&2
    exit 2
    ;;
esac
case "$CHILD_RESUME_RETENTION_DAYS_SETTING" in
  ''|*[!0-9]*)
    echo "error: --child-resume-retention-days must be a non-negative integer (got: $CHILD_RESUME_RETENTION_DAYS_SETTING)" >&2
    exit 2
    ;;
esac
if [[ -n "$CODEX_BIN_SETTING" && ! -x "$CODEX_BIN_SETTING" ]]; then
  echo "error: --codex-bin must point at an executable (got: $CODEX_BIN_SETTING)" >&2
  exit 2
fi

# The two mail jobs are different things: one runs the service, the other runs
# `agentstack-mailctl start` on a timer. Sharing a label makes the controller
# inspect the wrapper, decide the job under its label is not the mail service,
# and refuse to start -- an install that looks healthy until the first sweep.
if [[ -n "$MAIL_LAUNCHD_LABEL_SETTING" ]]; then
  if [[ "$MAIL_LAUNCHD_LABEL_SETTING" == "$MAIL_AUTOSTART_LABEL" ]]; then
    die "AGENTSTACK_MAIL_LAUNCHD_LABEL ($MAIL_LAUNCHD_LABEL_SETTING) collides with the mail autostart job; choose another label"
  fi
  if [[ "$MAIL_LAUNCHD_LABEL_SETTING" == "$LABEL_PREFIX.agentdashboard" ]]; then
    die "AGENTSTACK_MAIL_LAUNCHD_LABEL ($MAIL_LAUNCHD_LABEL_SETTING) collides with the dashboard job; choose another label"
  fi
fi


preflight_error() {
  PREFLIGHT_ERRORS[${#PREFLIGHT_ERRORS[@]}]="$1"
}

validate_preflight_switches() {
  local name value
  for name in \
    AGENTSTACK_PREFLIGHT_SKIP_OS \
    AGENTSTACK_PREFLIGHT_SKIP_PYTHON \
    AGENTSTACK_PREFLIGHT_SKIP_COMMANDS \
    AGENTSTACK_PREFLIGHT_SKIP_PORT \
    AGENTSTACK_PREFLIGHT_SKIP_WRITABLE
  do
    value="${!name:-0}"
    if [[ "$value" != "0" && "$value" != "1" ]]; then
      preflight_error "$name must be 0 or 1; set it to 1 only when a test deliberately replaces that boundary."
    fi
  done
}

preflight_required_commands() {
  if [[ "$PREFLIGHT_SKIP_COMMANDS" == "1" ]]; then
    say "preflight: required-command check skipped by AGENTSTACK_PREFLIGHT_SKIP_COMMANDS=1"
    return
  fi

  local command_name missing="" packages="" python_package=python3
  for command_name in curl git tmux; do
    if ! command -v "$command_name" >/dev/null 2>&1; then
      missing="$missing $command_name"
      packages="$packages $command_name"
    fi
  done
  if [[ "$PREFLIGHT_OS" == Linux ]]; then
    if command -v lsof >/dev/null 2>&1 || [[ -x /usr/sbin/lsof ]]; then
      say "preflight: lsof is available for dashboard port ownership"
    else
      say "preflight: using Linux /proc for dashboard port ownership (lsof is optional)"
    fi
    if [[ "$HERMES_OPT_IN" == enable ]] || {
      [[ "$HERMES_OPT_IN" != disable && -f "$INSTALL_DIR/dashboard/hermes-provider.json" ]] &&
        [[ -z "$PYTHON_SELECTION_ERROR" ]] &&
        "$PYTHON_BIN" -c 'import json, sys; sys.exit(json.load(open(sys.argv[1])).get("enabled") is not True)' \
          "$INSTALL_DIR/dashboard/hermes-provider.json" 2>/dev/null
    }; then
      if ! command -v xz >/dev/null 2>&1; then
        missing="$missing xz (Hermes)"
        packages="$packages xz-utils"
      fi
      if [[ -z "$PYTHON_SELECTION_ERROR" ]] &&
         ! "$PYTHON_BIN" -c 'import ctypes; ctypes.CDLL("libatomic.so.1")' 2>/dev/null; then
        missing="$missing libatomic.so.1 (Hermes)"
        packages="$packages libatomic1"
      fi
    elif ! command -v xz >/dev/null 2>&1; then
      say "preflight: xz is absent; install xz-utils if you add Hermes"
    fi
  elif [[ "$PREFLIGHT_OS" == Darwin ]]; then
    python_package=python@3.12
    if ! command -v lsof >/dev/null 2>&1 && [[ ! -x /usr/sbin/lsof ]]; then
      preflight_error "lsof is required to verify dashboard port ownership on macOS. Restore /usr/sbin/lsof and rerun."
    fi
  fi
  if [[ "$PREFLIGHT_SKIP_PYTHON" != 1 && -n "$PYTHON_SELECTION_ERROR" ]]; then
    packages="$packages $python_package"
  fi
  if [[ -n "$missing" || -n "$packages" ]]; then
    [[ -z "$missing" ]] || preflight_error "Missing required tools:$missing"
    if [[ "$PREFLIGHT_OS" == Linux ]]; then
      say "Fix (Debian/Ubuntu): sudo apt update && sudo apt install -y${packages}" >&2
    elif [[ "$PREFLIGHT_OS" == Darwin ]]; then
      say "Fix (Homebrew): brew install${packages}" >&2
    fi
  fi
}

preflight_platform() {
  PREFLIGHT_OS="$(uname -s 2>/dev/null || true)"
  if [[ "$PREFLIGHT_SKIP_OS" == "1" ]]; then
    say "preflight: OS check skipped by AGENTSTACK_PREFLIGHT_SKIP_OS=1"
    return
  fi

  case "$PREFLIGHT_OS" in
    Darwin)
      if ! command -v launchctl >/dev/null 2>&1; then
        preflight_error "macOS was detected but launchctl is unavailable. Restore the macOS launchd tools, then re-run install.sh."
      else
        say "preflight: supported OS macOS (launchd)"
      fi
      ;;
    Linux)
      if command -v systemctl >/dev/null 2>&1 && \
         systemctl --user show-environment >/dev/null 2>&1
      then
        say "preflight: supported OS Linux (systemd --user available)"
      else
        say "preflight: supported OS Linux (systemd --user unavailable; supervised background mode will be used)"
      fi
      ;;
    *)
      preflight_error "operating system '${PREFLIGHT_OS:-unknown}' is unsupported. Use macOS or Linux; native Windows and other kernels are not supported."
      ;;
  esac
}

preflight_target_writable() {
  if [[ "$PREFLIGHT_SKIP_WRITABLE" == "1" ]]; then
    say "preflight: install-directory write check skipped by AGENTSTACK_PREFLIGHT_SKIP_WRITABLE=1"
    return
  fi

  local target="$INSTALL_DIR"
  local ancestor="$target"
  if [[ -e "$target" && ! -d "$target" ]]; then
    preflight_error "install target '$target' exists but is not a directory. Move it aside or choose --install-dir PATH."
    return
  fi
  while [[ ! -e "$ancestor" && "$ancestor" != "/" ]]; do
    ancestor="$(dirname "$ancestor")"
  done
  if [[ ! -d "$ancestor" || ! -w "$ancestor" || ! -x "$ancestor" ]]; then
    preflight_error "install target '$target' is not writable. Fix permissions on '$ancestor' or choose --install-dir PATH."
    return
  fi
  if [[ -d "$target" && ( ! -w "$target" || ! -x "$target" ) ]]; then
    preflight_error "existing install directory '$target' is not writable. Fix its ownership/permissions or choose --install-dir PATH."
  fi
}

preflight_finish() {
  local count="${#PREFLIGHT_ERRORS[@]}"
  local item
  if [[ "$count" -eq 0 ]]; then
    say "preflight: passed"
    return 0
  fi
  printf 'error: preflight failed with %s problem(s):\n' "$count" >&2
  for item in "${PREFLIGHT_ERRORS[@]}"; do
    printf '  - %s\n' "$item" >&2
  done
  return 1
}

validate_assume_yes() {
  [[ "$ASSUME_YES" == "0" || "$ASSUME_YES" == "1" ]] || \
    die "AGENTSTACK_ASSUME_YES must be 0 or 1"
  [[ "$NATIVE_MAIL_SOURCE_ID" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || \
    die "AGENTSTACK_MAIL_CANDIDATE_ID contains unsafe characters"
  if [[ -n "${AGENTSTACK_MAIL_MIGRATION_SOURCE_DB:-}" || \
        -n "${AGENTSTACK_MAIL_MIGRATION_SOURCE_ARCHIVE:-}" || \
        -n "${AGENTSTACK_MAIL_MIGRATION_SOURCE_SIGNALS:-}" ]]; then
    die "automatic mail migration is not part of install.sh; run agentstack-mail-migrate copy and verify manually before installing"
  fi
}

plan() {
  if [[ "$DRY_RUN" == true ]]; then
    say "DRY-RUN would $*"
  else
    say "$*"
  fi
}

run() {
  if [[ "$DRY_RUN" == true ]]; then
    say "DRY-RUN would run: $*"
  else
    "$@"
  fi
}

resolve_python_candidate() {
  local candidate="$1"
  local normalized
  if [[ "$candidate" != */* ]]; then
    candidate="$(command -v "$candidate" 2>/dev/null)" || return 0
  fi
  # Resolve directory symlinks before processing .., but keep the venv executable.
  if [[ -x "$candidate" ]] && normalized="$("$candidate" -c '
import os, sys

parent, name = os.path.split(sys.argv[1])
print(os.path.join(os.path.realpath(parent), name))
' "$candidate" 2>/dev/null)" && [[ "$normalized" == /* ]]; then
    printf '%s\n' "$normalized"
  elif [[ "$candidate" == /* ]]; then
    printf '%s\n' "$candidate"
  fi
}

python_version() {
  "$1" -c 'import sys; print(".".join(str(part) for part in sys.version_info[:3]))' \
    2>/dev/null || printf '%s\n' unknown
}

python_is_compatible() {
  [[ -n "$1" && -x "$1" ]] || return 1
  "$1" -c "import sys; raise SystemExit(0 if sys.version_info >= ($PYTHON_MIN_MAJOR, $PYTHON_MIN_MINOR) else 1)" \
    >/dev/null 2>&1
}

select_python() {
  local requested="$PYTHON_REQUESTED"
  local candidate version
  PYTHON_SELECTION_ERROR=""
  if [[ -n "$requested" ]]; then
    candidate="$(resolve_python_candidate "$requested")"
    if [[ -z "$candidate" || ! -x "$candidate" ]]; then
      PYTHON_SELECTION_ERROR="AGENTSTACK_PYTHON is not an executable Python interpreter: $requested. Install Python $PYTHON_MIN_MAJOR.$PYTHON_MIN_MINOR or newer and point AGENTSTACK_PYTHON at it."
      return 1
    fi
    version="$(python_version "$candidate")"
    if [[ "$PREFLIGHT_SKIP_PYTHON" != "1" ]] && ! python_is_compatible "$candidate"; then
      PYTHON_SELECTION_ERROR="AGENTSTACK_PYTHON must be Python $PYTHON_MIN_MAJOR.$PYTHON_MIN_MINOR or newer; found $version at $candidate. Install a current Python or choose another AGENTSTACK_PYTHON."
      return 1
    fi
    PYTHON_BIN="$candidate"
    say "python: $PYTHON_BIN ($version)"
    return
  fi
  if [[ -n "$PYTHON_INHERITED" ]]; then
    candidate="$(resolve_python_candidate "$PYTHON_INHERITED")"
    if [[ -n "$candidate" ]] && { [[ "$PREFLIGHT_SKIP_PYTHON" == "1" && -x "$candidate" ]] || python_is_compatible "$candidate"; }; then
      PYTHON_BIN="$candidate"
      say "python: $PYTHON_BIN ($(python_version "$candidate"); from the existing env.sh)"
      return
    fi
    say "note: the Python recorded in the existing env.sh ($PYTHON_INHERITED) is missing or too old; searching again"
  fi

  local checked=""
  local seen=""
  local raw
  for raw in \
    python3 python3.14 python3.13 python3.12 python3.11 \
    /opt/homebrew/bin/python3 /usr/local/bin/python3 /opt/local/bin/python3 \
    /opt/homebrew/bin/python3.14 /opt/homebrew/bin/python3.13 \
    /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 \
    /usr/local/bin/python3.14 /usr/local/bin/python3.13 \
    /usr/local/bin/python3.12 /usr/local/bin/python3.11
  do
    candidate="$(resolve_python_candidate "$raw")"
    [[ -n "$candidate" ]] || continue
    case " $seen " in
      *" $candidate "*) continue ;;
    esac
    seen="$seen $candidate"
    version="$(python_version "$candidate")"
    if [[ -n "$checked" ]]; then
      checked="$checked, "
    fi
    checked="$checked$candidate ($version)"
    if [[ "$PREFLIGHT_SKIP_PYTHON" == "1" ]] || python_is_compatible "$candidate"; then
      PYTHON_BIN="$candidate"
      say "python: $PYTHON_BIN ($version)"
      return
    fi
  done

  [[ -n "$checked" ]] || checked="no python3 candidates found"
  PYTHON_SELECTION_ERROR="Python $PYTHON_MIN_MAJOR.$PYTHON_MIN_MINOR or newer is required; checked: $checked. Install a current Python or set AGENTSTACK_PYTHON."
  return 1
}

preflight_python() {
  if [[ "$PREFLIGHT_SKIP_PYTHON" == "1" ]]; then
    say "preflight: Python version check skipped by AGENTSTACK_PREFLIGHT_SKIP_PYTHON=1"
  fi
  if ! select_python; then
    preflight_error "$PYTHON_SELECTION_ERROR"
    return
  fi
  if [[ -n "$CHILD_DEFAULT_TOOLS_SETTING" ]] && ! "$PYTHON_BIN" \
      "$REPO_ROOT/hooks/child_tools.py" validate-defaults -- "$CHILD_DEFAULT_TOOLS_SETTING"; then
    preflight_error "--child-default-tools must use the --tools grammar, with optional ;provider=SPEC overrides"
  fi
}

preflight_codex_defaults() {
  local model="${CODEX_DEFAULT_MODEL_SETTING:-}" effort="${CODEX_DEFAULT_EFFORT_SETTING:-}"
  local family
  family="$(printf '%s_' "$model" | tr '[:upper:]' '[:lower:]')"
  family="${family%_}"
  case "$family" in
    ""|sol|terra|luna|astra) ;;
    *) [[ ${#model} -le 128 && "$model" =~ ^gpt-[a-z0-9]+([._-][a-z0-9]+)*$ ]] || preflight_error "invalid AGENTSTACK_CODEX_DEFAULT_MODEL" ;;
  esac
  effort="$(printf '%s_' "$effort" | tr '[:upper:]' '[:lower:]')"
  effort="${effort%_}"
  case "$effort" in
    ""|none|minimal|low|medium|high|xhigh|max|ultra) ;;
    *) preflight_error "invalid AGENTSTACK_CODEX_DEFAULT_EFFORT" ;;
  esac
}

preflight_gemini_defaults() {
  local model="${GEMINI_MODEL_SETTING:-}" effort="${GEMINI_EFFORT_SETTING:-}"
  if [[ -n "$model" ]]; then
    [[ ${#model} -le 128 && "$model" =~ ^gemini-[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]] || preflight_error "invalid AGENTSTACK_GEMINI_MODEL"
  fi
  # This shared default also reaches agent-start-gemini. The preregistered
  # adapter can still receive xhigh explicitly for a compatible model.
  case "$effort" in
    ""|low|medium|high) ;;
    *) preflight_error "invalid AGENTSTACK_GEMINI_EFFORT for the shared Gemini CLI default (expected low, medium, high, or empty). Set AGENTSTACK_GEMINI_EFFORT= when rerunning the installer to clear only this setting, or use --reset-settings to clear saved defaults." ;;
  esac
}

normalize_path() {
  "$PYTHON_BIN" - "$1" <<'PY'
import pathlib
import sys

print(pathlib.Path(sys.argv[1]).expanduser().resolve(strict=False))
PY
}

# The literal `export AGENTSTACK_MAIL_ENV=` assignment in the installed env.sh,
# or nothing. The file is read, never sourced: sourcing runs whatever else is in
# it, and a file that fails halfway would still leave a value behind that we
# would then treat as evidence. Anything unreadable, unparsable or absent yields
# no candidate, so the caller keeps the mismatch error.
installed_env_mail_env() {
  local env_file="$INSTALL_DIR/env.sh" value
  [[ -f "$env_file" ]] || return 0
  value="$("$PYTHON_BIN" - "$env_file" <<'PY' 2>/dev/null || true
import pathlib
import re
import shlex
import sys

try:
    raw = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
except (OSError, UnicodeError):
    raise SystemExit(0)

pattern = re.compile(r"^\s*export\s+AGENTSTACK_MAIL_ENV=(.*)$")
for line in raw.splitlines():
    match = pattern.match(line)
    if match is None:
        continue
    # Only a plain literal is evidence: a value that names a path only when
    # the shell expands it (a variable, a command substitution in either form)
    # is not one, whatever shlex leaves behind (#187 review). The installer
    # never writes either. chr(96) is the backquote, kept out of this heredoc.
    if "$" in match.group(1) or chr(96) in match.group(1):
        raise SystemExit(0)
    try:
        parts = shlex.split(match.group(1), comments=True, posix=True)
    except ValueError:
        raise SystemExit(0)
    if len(parts) == 1:
        print(parts[0], end="")
    raise SystemExit(0)
PY
)"
  [[ -n "$value" ]] || return 0
  normalize_path "$value"
}

# True when the path sits where this installation keeps its managed renders:
# <native service root>/renders/<one directory>/service.env. The render id is
# configurable, so its shape is deliberately not constrained.
is_managed_render_env_path() {
  local candidate="$1" root="$2" renders middle
  [[ -n "$candidate" && -n "$root" ]] || return 1
  renders="$root/renders"
  case "$candidate" in
    "$renders"/*/service.env) ;;
    *) return 1 ;;
  esac
  middle="${candidate#"$renders"/}"
  middle="${middle%/service.env}"
  case "$middle" in
    ""|*/*|.|..) return 1 ;;
  esac
  # A render this installer writes is named "<source id>-<hash>": the same
  # characters a source id may have. Anything else -- "$(...)", spaces, quotes
  # left over from an env.sh that only yields a path when run -- is not one
  # (#187 review).
  [[ "$middle" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]
}

native_mail_render_id() {
  "$PYTHON_BIN" - "$1" "$2" "$3" "$4" <<'PY'
import hashlib
import sys

payload = "\0".join(sys.argv[1:]).encode()
print(hashlib.sha256(payload).hexdigest()[:20])
PY
}

# Resolve the immutable candidate associated with one service render. New
# renders carry an owner-private deployment.json. Renders created before that
# metadata existed remain recoverable because their directory name is a hash of
# the source id, candidate venv, endpoint and state root. We deliberately do
# not inspect or split the running process command: argv is not deployment
# metadata and can point through wrappers, interpreters or mutable symlinks.
resolve_native_mail_candidate_for_render() {
  "$PYTHON_BIN" - "$1" "$NATIVE_MAIL_SERVICE_ROOT" \
    "$NATIVE_MAIL_STATE_ROOT" "$MCP_URL" <<'PY'
import hashlib
import json
import os
import pathlib
import stat
import sys

raw_env, raw_service_root, raw_state_root, mcp_url = sys.argv[1:]
service_env = pathlib.Path(raw_env).expanduser().resolve(strict=False)
service_root = pathlib.Path(raw_service_root).expanduser().resolve(strict=False)
state_root = pathlib.Path(raw_state_root).expanduser().resolve(strict=False)
deployment = service_env.parent / "deployment.json"


def fail(reason: str) -> None:
    print(f"deployment metadata rejected: {reason}", file=sys.stderr)
    raise SystemExit(1)


def render_path(source_id: str, venv: pathlib.Path) -> pathlib.Path:
    payload = "\0".join(
        (source_id, str(venv), mcp_url, str(state_root))
    ).encode()
    render_id = hashlib.sha256(payload).hexdigest()[:20]
    return service_root / "renders" / f"{source_id}-{render_id}" / "service.env"


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            fail("deployment-duplicate-key")
        value[key] = item
    return value


if deployment.exists() or deployment.is_symlink():
    try:
        info = deployment.lstat()
    except OSError:
        fail("deployment-unreadable")
    if not stat.S_ISREG(info.st_mode) or deployment.is_symlink():
        fail("deployment-not-regular")
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        fail("deployment-permissions")
    try:
        value = json.loads(
            deployment.read_text(encoding="utf-8"),
            object_pairs_hook=unique_object,
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        fail("deployment-unreadable")
    if not isinstance(value, dict) or value.get("kind") != "orrery-mail-deployment-v1":
        fail("deployment-kind")
    expected = {
        "service_env": str(service_env),
        "state_root": str(state_root),
        "mcp_url": mcp_url,
    }
    if any(value.get(key) != item for key, item in expected.items()):
        fail("deployment-mismatch")
    raw_venv = value.get("candidate_venv")
    source_id = value.get("source_id")
    if not isinstance(raw_venv, str) or not pathlib.Path(raw_venv).is_absolute():
        fail("candidate-venv")
    if not isinstance(source_id, str) or not source_id:
        fail("source-id")
    candidate = pathlib.Path(raw_venv).resolve(strict=False)
    raw_enroll = value.get("enroll_bin")
    if raw_enroll != str(candidate / "bin" / "agentstack-enroll"):
        fail("enroll-bin")
    print(candidate)
    raise SystemExit(0)

# Backward-compatible association for immutable managed renders written before
# deployment.json was introduced. Exact recomputation is the evidence: a mere
# candidate directory name, manifest from a later install, or running argv is
# not enough.
matches: list[pathlib.Path] = []
candidates = service_root / "candidates"
if candidates.is_dir():
    for candidate in candidates.iterdir():
        venv = (candidate / "venv").resolve(strict=False)
        if render_path(candidate.name, venv).resolve(strict=False) == service_env:
            matches.append(venv)
if len(matches) != 1:
    fail("legacy-render-association")
print(matches[0])
PY
} # end resolve_native_mail_candidate_for_render

mcp_endpoint_parts() {
  "$PYTHON_BIN" - "$MCP_URL" <<'PY'
import sys
import urllib.parse

parsed = urllib.parse.urlparse(sys.argv[1])
if parsed.scheme not in {"http", "https"} or not parsed.hostname:
    raise SystemExit(1)
port = parsed.port or (443 if parsed.scheme == "https" else 80)
print(f"{parsed.hostname}|{port}")
PY
}

mcp_local_server_parts() {
  "$PYTHON_BIN" - "$MCP_URL" <<'PY'
import sys
import urllib.parse

parsed = urllib.parse.urlparse(sys.argv[1])
if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
    raise SystemExit(1)
host = "127.0.0.1" if parsed.hostname == "localhost" else parsed.hostname
port = parsed.port or 80
path = parsed.path or "/mcp"
print(f"{host}|{port}|{path}")
PY
}

# Three-state probe. "Nothing is listening" and "the probe could not run" are
# different answers, and only ECONNREFUSED proves the first one. Collapsing
# every OSError into "free" made the installer announce an available port while
# a service held it: over SSH on macOS 26 every loopback connect returns
# EADDRNOTAVAIL, including one to a socket the probing process just opened.
# Callers that only ask "can I reach it" keep working, because undetermined is
# still non-zero.
#   0 = listening   1 = refused (nothing there)   2 = undetermined
mcp_endpoint_probe() {
  local parts host port
  parts="$(mcp_endpoint_parts)" || return 2
  IFS='|' read -r host port <<< "$parts"
  "$PYTHON_BIN" - "$host" "$port" <<'PY'
import errno
import socket
import sys

try:
    with socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=0.5):
        pass
except ConnectionRefusedError:
    raise SystemExit(1)
except OSError as exc:
    if exc.errno == errno.ECONNREFUSED:
        raise SystemExit(1)
    sys.stderr.write(
        f"port probe inconclusive for {sys.argv[1]}:{sys.argv[2]}: "
        f"[errno {exc.errno}] {exc.strerror}\n"
    )
    raise SystemExit(2)
PY
}

mcp_endpoint_listening() {
  mcp_endpoint_probe >/dev/null 2>&1
}

preflight_agent_mail_port() {
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" == fresh ]]; then
    # Resolve the endpoint from the prepared context before probing it. The
    # legacy default port is not evidence about a fresh installation.
    return
  fi
  if [[ "$PREFLIGHT_SKIP_PORT" == "1" ]]; then
    say "preflight: ORRERY Mail port check skipped by AGENTSTACK_PREFLIGHT_SKIP_PORT=1"
    return
  fi
  # Port probing needs the selected interpreter. Its own actionable Python
  # error is already in the aggregate when selection failed.
  [[ -n "$PYTHON_BIN" ]] || return

  local parts host port
  parts="$(mcp_endpoint_parts 2>/dev/null)" || {
    preflight_error "AGENTSTACK_MCP_URL '$MCP_URL' is invalid. Set it to an http(s) endpoint (default: ORRERY Mail on http://127.0.0.1:18765/mcp)."
    return
  }
  IFS='|' read -r host port <<< "$parts"
  case "$host" in
    127.0.0.1|localhost|::1) ;;
    *)
      say "preflight: remote ORRERY Mail endpoint $host:$port (local port check not applicable)"
      return
      ;;
  esac

  local probe_err probe_state
  probe_err="$(mcp_endpoint_probe 2>&1 >/dev/null)"
  probe_state=$?
  if [[ "$probe_state" == "1" ]]; then
    say "preflight: ORRERY Mail port $port is available"
    return
  fi
  if [[ "$probe_state" != "0" ]]; then
    # Undetermined is not free. Everything downstream — reuse an existing
    # service or start our own — branches on this answer, so guessing "free"
    # here is how an installer ends up fighting a service it never saw.
    preflight_error "could not determine whether ORRERY Mail port $port is in use${probe_err:+ (${probe_err##*: })}. Loopback connections from this shell are failing, which commonly happens over SSH on macOS; run the installer from a local terminal on the target machine, or set AGENTSTACK_PREFLIGHT_SKIP_PORT=1 if you have verified the port yourself."
    return
  fi
  if [[ -f "$MANIFEST" ]]; then
    say "preflight: existing ORRERY Telemetry install detected; occupied ORRERY Mail port $port will be verified for reuse"
  else
    # A user may intentionally share an already-running ORRERY Mail across
    # projects. Do not guess ownership from a listening socket: the existing
    # resolver verifies its health response/database before the first write.
    say "preflight: ORRERY Mail port $port is occupied; installer will verify that it is a reusable ORRERY Mail service"
  fi
}

run_preflight() {
  PREFLIGHT_ERRORS=()
  validate_preflight_switches
  preflight_platform
  preflight_python
  preflight_required_commands
  preflight_codex_defaults
  preflight_gemini_defaults
  preflight_target_writable
  preflight_agent_mail_port
  preflight_finish
}

validate_codex_child_overlay() {
  [[ -n "$CODEX_CHILD_CONFIG_OVERLAY_SETTING" ]] || return 0
  local error
  if ! error="$("$PYTHON_BIN" - "$CODEX_CHILD_CONFIG_OVERLAY_SETTING" 2>&1 <<'PY'
import pathlib
import sys
import tomllib

path = pathlib.Path(sys.argv[1])
try:
    with path.open("rb") as handle:
        tomllib.load(handle)
except Exception as exc:
    print(exc)
    raise SystemExit(1)
PY
)"; then
    echo "error: --codex-child-overlay is not valid TOML ($CODEX_CHILD_CONFIG_OVERLAY_SETTING): $error" >&2
    exit 2
  fi
}

probe_agent_mail_database_url() {
  "$PYTHON_BIN" - "$MCP_URL" "$MAIL_ENV" <<'PY'
import json
import pathlib
import sys
import urllib.error
import urllib.request


def health_payload(result):
    # An explicit structuredContent is authoritative even when empty or not a
    # dict: never smuggle health fields in through content[0].text after it.
    if "structuredContent" in result and result["structuredContent"] is not None:
        value = result["structuredContent"]
        return value if isinstance(value, dict) else None
    if "status" in result:
        return result
    blocks = result.get("content")
    if isinstance(blocks, list) and blocks:
        block = blocks[0]
        if isinstance(block, dict) and block.get("type") == "text":
            try:
                value = json.loads(block.get("text") or "{}")
            except (TypeError, ValueError):
                return None
            return value if isinstance(value, dict) else None
    return None


url = sys.argv[1]
tokens = [None]
for raw_path in sys.argv[2:]:
    if not raw_path:
        continue
    try:
        lines = pathlib.Path(raw_path).expanduser().read_text(encoding="utf-8").splitlines()
    except OSError:
        continue
    for line in lines:
        if line.startswith("HTTP_BEARER_TOKEN="):
            token = line.split("=", 1)[1].strip().strip("'\"")
            if token and token not in tokens:
                tokens.append(token)
            break

payload = json.dumps({
    "jsonrpc": "2.0",
    "id": "agentstack-installer-probe",
    "method": "tools/call",
    "params": {"name": "health_check", "arguments": {}},
}).encode()
for token in tokens:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except (OSError, urllib.error.URLError):
        continue
    for line in raw.splitlines():
        if line.startswith("data:"):
            raw = line[5:].strip()
            break
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or "error" in data:
            continue
        result = data.get("result")
        if not isinstance(result, dict) or result.get("isError") is True:
            continue
        health = health_payload(result)
        if not isinstance(health, dict) or health.get("status") != "ok":
            continue
        database_url = health.get("database_url")
    except (TypeError, ValueError, AttributeError):
        continue
    if isinstance(database_url, str) and database_url:
        print(database_url)
        raise SystemExit(0)
raise SystemExit(1)
PY
}

database_url_to_path() {
  "$PYTHON_BIN" - "$1" "$2" <<'PY'
import pathlib
import sys
import urllib.parse

database_url, cwd = sys.argv[1:3]
prefixes = ("sqlite+aiosqlite:///", "sqlite:///")
for prefix in prefixes:
    if database_url.startswith(prefix):
        raw = urllib.parse.unquote(database_url[len(prefix):].split("?", 1)[0])
        path = pathlib.Path(raw).expanduser()
        if not path.is_absolute():
            if not cwd:
                raise SystemExit(1)
            path = pathlib.Path(cwd) / path
        print(path.resolve(strict=False))
        raise SystemExit(0)
raise SystemExit(1)
PY
}

fresh_environment_json() {
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" != fresh ]]; then printf '%s\n' '{}'; return; fi
  "$PYTHON_BIN" - "$INSTALL_DIR" "$FRESH_CONTEXT_SETTING" "$FRESH_SOCKET_SETTING" \
    "${AGENTSTACK_FRESH_SERVER_CONFIG:-}" "${ORRERY_FRESH_MAIL_INSTANCE_ID:-}" <<'PY'
import json,sys
home,context,socket,config,instance=sys.argv[1:]
print(json.dumps(dict(AGENTSTACK_HOME=home,AGENTSTACK_RUNTIME_MODE='fresh',
    AGENTSTACK_FRESH_CLIENT_CONTEXT=context,AGENTSTACK_FRESH_DASHBOARD_SOCKET=socket,
    AGENTSTACK_FRESH_SERVER_CONFIG=config,ORRERY_FRESH_MAIL_INSTANCE_ID=instance)))
PY
}

prepare_fresh_install() {
  [[ -n "$FRESH_CONTEXT_SETTING" && -n "$FRESH_SOCKET_SETTING" ]] || die FRESH_HOST_PREPARATION_REQUIRED
  [[ -z "${AGENTSTACK_CLIENT_CONFIG:-}" && -z "${AGENTSTACK_GLOBAL_SERVER_CONFIG:-}" ]] || die FRESH_CONTEXT_CONFLICT
  # The same configured Python runs the installed dashboard, watcher and
  # host wrapper. A source-only projection cannot prove that runtime exists.
  "$PYTHON_BIN" -c 'from agentstack_mail.fresh_client import startup_projection; from agentstack_mail.fresh_targets import Targets' \
    >/dev/null 2>&1 || die FRESH_RUNTIME_PYTHON_UNAVAILABLE
  local projected
  projected="$(PYTHONPATH="$REPO_ROOT/packages/agentstack_mail/src" "$PYTHON_BIN" - \
    "$FRESH_CONTEXT_SETTING" "$FRESH_SOCKET_SETTING" "$REPO_ROOT/bin/lib/runtime_tmux.py" \
    "${AGENTSTACK_MCP_URL:-}" <<'PY'
import runpy,shlex,sys
from pathlib import Path
from agentstack_mail.fresh_client import startup_projection
try:
    p=startup_projection(sys.argv[1])
    if sys.argv[4] and sys.argv[4]!=p['endpoint']:raise ValueError
    runpy.run_path(sys.argv[3])['validate_socket'](Path(sys.argv[2]))
except Exception:
    raise SystemExit('FRESH_INSTALL_PREPARATION_INVALID') from None
for k,v in dict(AGENTSTACK_FRESH_SERVER_CONFIG=p['server_config'],
    ORRERY_FRESH_MAIL_INSTANCE_ID=p['mail_instance_id'],MCP_URL=p['endpoint'],
    NATIVE_MAIL_STATE_ROOT=str(Path(p['server_config']).parent)).items():
    print('export '+k+'='+shlex.quote(v))
PY
)" || die FRESH_INSTALL_PREPARATION_INVALID
  eval "$projected"
  export AGENTSTACK_RUNTIME_MODE=fresh AGENTSTACK_FRESH_CLIENT_CONTEXT="$FRESH_CONTEXT_SETTING"
  export AGENTSTACK_FRESH_DASHBOARD_SOCKET="$FRESH_SOCKET_SETTING"
  export AGENTSTACK_INSTALL_FRESH_ENV="$(fresh_environment_json)"
}

resolve_fresh_mail_connection() {
  local render_id saved_env saved_mode saved_deployment
  NATIVE_MAIL_ENROLL_AVAILABLE=false
  MAIL_DB="$NATIVE_MAIL_STATE_ROOT/storage.sqlite3"
  render_id="$(native_mail_render_id "$NATIVE_MAIL_SOURCE_ID" "$NATIVE_MAIL_VENV" "$MCP_URL" "$NATIVE_MAIL_STATE_ROOT")"
  NATIVE_MAIL_ENV="$NATIVE_MAIL_SERVICE_ROOT/renders/fresh-$NATIVE_MAIL_SOURCE_ID-$render_id/service.env"
  NATIVE_MAIL_RUNNER="$(dirname "$NATIVE_MAIL_ENV")/run-agentstack-mail.sh"
  NATIVE_MAIL_DEPLOYMENT="$(dirname "$NATIVE_MAIL_ENV")/deployment.json"
  NATIVE_MAIL_EXISTING=false
  PROVISION_NATIVE_MAIL=true
  if mcp_endpoint_listening; then
    saved_mode="$(agentstack_installed_env_value AGENTSTACK_RUNTIME_MODE "$ENV_FILE")"
    saved_env="$(agentstack_installed_env_value AGENTSTACK_MAIL_ENV "$ENV_FILE")"
    [[ "$saved_mode" == fresh && -n "$saved_env" ]] || die FRESH_SERVICE_FOREIGN_ENDPOINT
    [[ "$(agentstack_installed_env_value AGENTSTACK_FRESH_SERVER_CONFIG "$ENV_FILE")" == "$AGENTSTACK_FRESH_SERVER_CONFIG" ]] || die FRESH_SERVICE_CONFIG_MISMATCH
    [[ "$MAIL_UPDATE_MODE" == keep ]] || die FRESH_MAIL_UPDATE_REQUIRES_OPERATOR_STOP
    NATIVE_MAIL_ENV="$saved_env";NATIVE_MAIL_RUNNER="$(dirname "$saved_env")/run-agentstack-mail.sh"
    NATIVE_MAIL_DEPLOYMENT="$(dirname "$saved_env")/deployment.json"
    native_mailctl "$NATIVE_MAIL_ENV" "$NATIVE_MAIL_RUNNER" status >/dev/null || die FRESH_SERVICE_FOREIGN_ENDPOINT
    saved_deployment="$("$PYTHON_BIN" - "$NATIVE_MAIL_DEPLOYMENT" "$NATIVE_MAIL_ENV" \
      "$NATIVE_MAIL_STATE_ROOT" "$MCP_URL" "$AGENTSTACK_FRESH_SERVER_CONFIG" "$ORRERY_FRESH_MAIL_INSTANCE_ID" <<'PY'
import shlex,sys
from pathlib import Path
from agentstack_mail.fresh_runtime import _read_private
try:
    value=_read_private(Path(sys.argv[1]))
    if (value['kind'],value['runtime_mode'],value['service_env'],value['state_root'],value['mcp_url'],
            value['fresh_config'],value['mail_instance_id'])!=('orrery-mail-deployment-v1','fresh',*sys.argv[2:]):raise ValueError
    candidate=Path(value['candidate_venv'])
    if not candidate.is_absolute() or not (candidate/'bin/python').is_file():raise ValueError
    fields=dict(NATIVE_MAIL_VENV=str(candidate),NATIVE_MAIL_SOURCE_ID=value['source_id'])
except Exception:raise SystemExit('FRESH_SERVICE_DEPLOYMENT_INVALID') from None
for key,item in fields.items():print('export '+key+'='+shlex.quote(item))
PY
)" || die FRESH_SERVICE_DEPLOYMENT_INVALID
    eval "$saved_deployment"
    NATIVE_MAIL_ENROLL_BIN=""
    NATIVE_MAIL_EXISTING=true
    PROVISION_NATIVE_MAIL=false
  fi
  MAIL_ENV="$NATIVE_MAIL_ENV"
  AGENT_MAIL_ENV_RESULT="$MAIL_ENV"
}

resolve_native_mail_connection() {
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" == fresh ]]; then
    resolve_fresh_mail_connection
    return
  fi
  local expected_db resolved_db database_url explicit_db render_id explicit_mail_env
  expected_db="$(normalize_path "$NATIVE_MAIL_STATE_ROOT/storage.sqlite3")"
  NATIVE_MAIL_STATE_ROOT="$(normalize_path "$NATIVE_MAIL_STATE_ROOT")"
  NATIVE_MAIL_SERVICE_ROOT="$(normalize_path "$NATIVE_MAIL_SERVICE_ROOT")"
  NATIVE_MAIL_PACKAGE_SOURCE="$(normalize_path "$NATIVE_MAIL_PACKAGE_SOURCE")"
  NATIVE_MAIL_VENV="$(normalize_path "$NATIVE_MAIL_VENV")"
  NATIVE_MAIL_ENROLL_BIN="$NATIVE_MAIL_VENV/bin/agentstack-enroll"
  if [[ -n "$NATIVE_MAIL_MANAGEMENT_SOCKET" ]]; then
    # Only a value given on this run is normalized. One inherited from env.sh
    # is what the previous install rendered into its immutable service env;
    # rewriting it (on macOS /tmp becomes /private/tmp) makes the same inputs
    # render differently, and re-rendering an existing render -- the same
    # commit reinstalled, or --update-mail going back -- is refused.
    if [[ "${MAIL_SOCKET_SOURCE:-explicit}" == explicit ]]; then
      NATIVE_MAIL_MANAGEMENT_SOCKET="$(normalize_path "$NATIVE_MAIL_MANAGEMENT_SOCKET")"
    fi
  else
    NATIVE_MAIL_MANAGEMENT_SOCKET="$("$PYTHON_BIN" - "$NATIVE_MAIL_STATE_ROOT" <<'PY'
import hashlib
import os
import sys

suffix = hashlib.sha256(sys.argv[1].encode()).hexdigest()[:20]
print(f"/tmp/orrery-mail-{os.getuid()}/{suffix}.sock")
PY
)"
  fi
  if [[ -n "$NATIVE_MAIL_ENV_EXPLICIT" ]]; then
    NATIVE_MAIL_ENV="$(normalize_path "$NATIVE_MAIL_ENV")"
  else
    render_id="$(native_mail_render_id \
      "$NATIVE_MAIL_SOURCE_ID" "$NATIVE_MAIL_VENV" "$MCP_URL" \
      "$NATIVE_MAIL_STATE_ROOT")"
    NATIVE_MAIL_ENV="$NATIVE_MAIL_SERVICE_ROOT/renders/$NATIVE_MAIL_SOURCE_ID-$render_id/service.env"
  fi
  NATIVE_MAIL_RUNNER="$(dirname "$NATIVE_MAIL_ENV")/run-agentstack-mail.sh"
  NATIVE_MAIL_DEPLOYMENT="$(dirname "$NATIVE_MAIL_ENV")/deployment.json"
  NATIVE_MAIL_PIDFILE="$NATIVE_MAIL_SERVICE_ROOT/runtime/agentstack-mail.pid"
  NATIVE_MAIL_LOG="$NATIVE_MAIL_SERVICE_ROOT/runtime/agentstack-mail.log"
  MAIL_DIR="$NATIVE_MAIL_SERVICE_ROOT"
  MAIL_HOME="$NATIVE_MAIL_STATE_ROOT"
  MAIL_DB="$expected_db"
  MAIL_ENV="$NATIVE_MAIL_ENV"
  SIGNALS_DIR="$NATIVE_MAIL_STATE_ROOT/signals"
  AGENT_MAIL_RUNNER="$NATIVE_MAIL_RUNNER"
  AGENT_MAIL_PIDFILE="$NATIVE_MAIL_PIDFILE"
  AGENT_MAIL_LOG="$NATIVE_MAIL_LOG"

  if [[ -n "$MAIL_DB_EXPLICIT" ]]; then
    [[ -n "${AGENTSTACK_MAIL_DB:-}" ]] || die "AGENTSTACK_MAIL_DB was set but empty"
    explicit_db="$(normalize_path "$AGENTSTACK_MAIL_DB")"
    [[ "$explicit_db" == "$expected_db" ]] || \
      die "AGENTSTACK_MAIL_DB must equal the native state database '$expected_db'"
  fi
  if [[ -n "$MAIL_ENV_EXPLICIT" ]]; then
    [[ -n "${AGENTSTACK_MAIL_ENV:-}" ]] || die "AGENTSTACK_MAIL_ENV was set but empty"
    explicit_mail_env="$(normalize_path "$AGENTSTACK_MAIL_ENV")"
    if [[ "$explicit_mail_env" != "$NATIVE_MAIL_ENV" ]]; then
      # A render path is derived from the source id and a hash of venv, endpoint
      # and state, so the path written into env.sh by one install does not match
      # the next one. Shell startup exports that file, so the documented
      # `git pull && ./scripts/install.sh` failed on this installer's own
      # output. Forgive that shape and nothing else:
      #
      #   - the installed env.sh has to name a managed render as a plain literal
      #     (read, never run; a value that needs expanding is no evidence), and
      #   - the inherited value has to be a managed render of this installation
      #     too. It need not equal env.sh's: a shell opened before the last Mail
      #     switch (--mail update) still exports the render that was current
      #     then (2026-10-03, an update from such a terminal stopped here).
      #
      # Neither proves who set the variable, so an operator who wants a native
      # path that outlives an upgrade pins AGENTSTACK_MAIL_SERVICE_ENV; that
      # takes precedence and is never forgiven here. Any other path keeps the
      # mismatch error.
      local installed_mail_env
      installed_mail_env="$(installed_env_mail_env)"
      if [[ -z "$NATIVE_MAIL_ENV_EXPLICIT" ]] \
        && [[ -n "$installed_mail_env" ]] \
        && is_managed_render_env_path "$installed_mail_env" "$NATIVE_MAIL_SERVICE_ROOT" \
        && is_managed_render_env_path "$explicit_mail_env" "$NATIVE_MAIL_SERVICE_ROOT"; then
        say "ignoring a managed AGENTSTACK_MAIL_ENV inherited from $INSTALL_DIR/env.sh (now or before an earlier Mail switch); resolving the current render"
        MAIL_ENV_EXPLICIT=""
        unset AGENTSTACK_MAIL_ENV
      else
        die "AGENTSTACK_MAIL_ENV must equal the native service env '$NATIVE_MAIL_ENV'"
      fi
    fi
  fi

  if mcp_endpoint_listening; then
    if [[ -n "${LEGACY_MAIL_DETECTED_LABELS:-}" ]]; then
      if [[ "$DRY_RUN" == true && "${LEGACY_MAIL_RETIRE_PLANNED:-false}" == true ]]; then
        say "legacy mail listener at $MCP_URL is planned for retirement; skipping reuse probe"
      elif [[ "$RETIRE_LEGACY_MAIL" == true ]]; then
        die "legacy mail service '$LEGACY_MAIL_DETECTED_LABELS' was retired, but $MCP_URL is still occupied; stop the remaining listener and re-run"
      else
        die "legacy mail service '$LEGACY_MAIL_DETECTED_LABELS' is holding $MCP_URL; re-run with --retire-legacy-mail to retire it before the ORRERY Mail reuse check"
      fi
    else
      say "existing ORRERY Mail listener detected at $MCP_URL"
      database_url="$(probe_agent_mail_database_url || true)"
      [[ -n "$database_url" ]] || \
        die "$MCP_URL is listening but did not answer an ORRERY Mail health check"
      resolved_db="$(database_url_to_path "$database_url" "" || true)"
      [[ -n "$resolved_db" ]] || \
        die "ORRERY Mail health returned an unsupported database URL: $database_url"
      resolved_db="$(normalize_path "$resolved_db")"
      [[ "$resolved_db" == "$expected_db" ]] || \
        die "ORRERY Mail at $MCP_URL uses '$resolved_db', expected isolated database '$expected_db'"
      [[ -f "$resolved_db" ]] || die "ORRERY Mail database does not exist: $resolved_db"
      NATIVE_MAIL_EXISTING=true
      EXISTING_AGENT_MAIL_SERVER=true
      # What this checkout would deploy; --update-mail switches to it once the
      # running deployment has been identified.
      mail_update_save NEW
      adopt_running_native_mail_render
      [[ "$NATIVE_MAIL_DEPLOYMENT_IDENTIFIED" != true ]] || mail_update_decide
      say "existing ORRERY Mail database: $resolved_db"
      return
    fi
  fi

  PROVISION_NATIVE_MAIL=true
  if [[ -f "$expected_db" && -d "$NATIVE_MAIL_STATE_ROOT/archive" ]]; then
    # Report the action this run will actually take. The decision is read-only
    # and falls back to the conservative wording when it cannot be inspected.
    local -a scope_args=(
      --home "$INSTALL_DIR"
      --mail-db "$expected_db"
      --project-key "$PROJECT_KEY"
      --inspect-only
    )
    [[ "$UPDATE_MAIL" != true ]] || scope_args+=(--update-mail)
    local scope_action
    scope_action="$("$PYTHON_BIN" "$SCRIPT_DIR/lib/fresh_instance_scope.py" \
      "${scope_args[@]}" 2>/dev/null || true)"
    case "$scope_action" in
      initialize)
        say "no native listener found; installer will initialize empty ORRERY Mail state in instance scope at $NATIVE_MAIL_STATE_ROOT"
        ;;
      resume-incomplete)
        say "no native listener found; installer will resume incomplete instance-scope ORRERY Mail state at $NATIVE_MAIL_STATE_ROOT"
        ;;
      *)
        say "no native listener found; installer will start existing ORRERY Mail state at $NATIVE_MAIL_STATE_ROOT"
        ;;
    esac
  else
    say "no native listener or state found; installer will provision ORRERY Mail at $MCP_URL"
  fi
}

# When a healthy native listener is already running, this run returns before it
# renders anything — but the paths computed from the current checkout are still
# what write_env_file records. On an update (different repo HEAD, MCP URL or
# state root) those paths name a render that never existed, so env.sh points at a
# missing service.env and every later `agentstack-mailctl start` dies with
# "service env is missing" — including the login trigger, which would then fail
# at every boot. Adopt the render the live service is actually using.
# (Found by review on 2026-08-16 with an isolated full install against a running
# listener; the same defect already made the documented manual start command fail
# for updating users, before any autostart existed.)
adopt_running_native_mail_render() {
  local pid runner dir candidate="" requested_env requested_venv resolved_venv deployment_metadata
  requested_env="$NATIVE_MAIL_ENV"
  requested_venv="$NATIVE_MAIL_VENV"
  # The pidfile agentstack-mailctl writes is TWO lines: the pid, then the runner
  # it started (bin/agentstack-mailctl write_pid). Read it exactly the way the
  # controller reads it — a plain `cat` yields "PID\nRUNNER", which fails the
  # numeric test and silently skips this whole function. (That bug shipped in the
  # first version of this helper and was caught by review, because the test
  # fixture had invented a one-line pidfile.)
  pid="$(sed -n '1{s/[[:space:]].*$//;p;}' "$NATIVE_MAIL_PIDFILE" 2>/dev/null || true)"
  runner="$(sed -n '2p' "$NATIVE_MAIL_PIDFILE" 2>/dev/null || true)"
  if [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
    if [[ -z "$runner" ]]; then
      # Pidfile from an older controller: recover the runner from the process.
      runner="$(ps -ww -o command= -p "$pid" 2>/dev/null |
        awk '{for (i = 1; i <= NF; i++) if ($i ~ /run-agentstack-mail\.sh$/) { print $i; exit }}')"
    fi
    if [[ -n "$runner" ]]; then
      dir="$(dirname "$runner")"
      [[ -f "$dir/service.env" ]] && candidate="$dir/service.env"
      # The manifest this run writes replaces the one that recorded the runner.
      # Only start_native_mail set the service record, so a reinstall over a
      # running listener wrote a manifest with no ORRERY Mail entry, and the
      # uninstaller -- which stops services from the manifest -- left the
      # runner alive. Every installer test that installs twice leaked one.
      AGENT_MAIL_SERVICE_KIND="nohup"
      AGENT_MAIL_SERVICE_PATH="$NATIVE_MAIL_PIDFILE"
    fi
  fi
  if [[ -z "$candidate" && -f "$INSTALL_DIR/env.sh" ]]; then
    # Parse only the literal generated assignment. Sourcing a prior env file
    # executes arbitrary shell and can leave partial values behind on failure.
    candidate="$(installed_env_mail_env)"
    [[ -n "$candidate" && -f "$candidate" ]] || candidate=""
  fi
  if [[ -z "$candidate" ]]; then
    if [[ "${UPDATE_MAIL:-false}" == true ]]; then
      die "--update-mail cannot replace the running ORRERY Mail because its deployment is not identifiable; nothing was stopped"
    fi
    if [[ -n "$NATIVE_MAIL_VENV_EXPLICIT" ]]; then
      die "cannot verify explicit AGENTSTACK_MAIL_SERVICE_VENV against the running ORRERY Mail deployment because its service env is not identifiable; stop Mail before switching candidates"
    fi
    if [[ -n "$NATIVE_MAIL_ENV_EXPLICIT" ]]; then
      die "cannot verify explicit AGENTSTACK_MAIL_SERVICE_ENV against the running ORRERY Mail deployment because its service env is not identifiable; stop Mail before switching renders"
    fi
    NATIVE_MAIL_DEPLOYMENT_IDENTIFIED=false
    NATIVE_MAIL_ENROLL_AVAILABLE=false
    NATIVE_MAIL_AUTOSTART_MANAGED_BY_INSTALL=false
    NATIVE_MAIL_ENV=""
    NATIVE_MAIL_RUNNER=""
    NATIVE_MAIL_DEPLOYMENT=""
    NATIVE_MAIL_VENV=""
    NATIVE_MAIL_ENROLL_BIN=""
    NATIVE_MAIL_MANAGEMENT_SOCKET=""
    MAIL_ENV=""
    AGENT_MAIL_RUNNER=""
    AGENT_MAIL_SERVICE_KIND=""
    AGENT_MAIL_SERVICE_PATH=""
    if [[ "$MAIL_UPDATE_MODE" == keep ]]; then
      MAIL_RESULT=kept
    else
      MAIL_RESULT=refused
    fi
    MAIL_RESULT_CODE=deployment_unidentified
    warn "reusing the healthy ORRERY Mail listener without changing it, but its deployment is not identifiable"
    warn "enrollment is unavailable until Mail is stopped and install.sh provisions a managed deployment"
    warn "this install did not update or register ORRERY Mail autostart; any existing trigger was left untouched and restart after login is not guaranteed"
    return 0
  fi
  candidate="$(normalize_path "$candidate")"
  if [[ -n "$NATIVE_MAIL_ENV_EXPLICIT" ]]; then
    requested_env="$(normalize_path "$requested_env")"
    if [[ "$requested_env" != "$candidate" ]]; then
      die "AGENTSTACK_MAIL_SERVICE_ENV '$requested_env' does not match the running ORRERY Mail deployment '$candidate'; stop Mail before switching renders"
    fi
  fi
  deployment_metadata="$(dirname "$candidate")/deployment.json"
  resolved_venv="$(resolve_native_mail_candidate_for_render "$candidate")" || \
    die "the running ORRERY Mail service env has no trusted candidate association: $candidate"
  resolved_venv="$(normalize_path "$resolved_venv")"
  if [[ -n "$NATIVE_MAIL_VENV_EXPLICIT" && "$requested_venv" != "$resolved_venv" && "${UPDATE_MAIL:-false}" != true ]]; then
    die "AGENTSTACK_MAIL_SERVICE_VENV '$requested_venv' does not match the running ORRERY Mail deployment '$resolved_venv'; stop Mail before switching candidates"
  fi
  native_mail_service_binaries_ready "$resolved_venv" || \
    die "the running ORRERY Mail deployment candidate is incomplete: $resolved_venv; stop Mail and re-run the installer to provision a current candidate"
  NATIVE_MAIL_ENV="$candidate"
  NATIVE_MAIL_RUNNER="$(dirname "$candidate")/run-agentstack-mail.sh"
  NATIVE_MAIL_DEPLOYMENT="$(dirname "$candidate")/deployment.json"
  [[ -f "$NATIVE_MAIL_DEPLOYMENT" ]] || NATIVE_MAIL_DEPLOYMENT=""
  NATIVE_MAIL_VENV="$resolved_venv"
  MAIL_ENV="$NATIVE_MAIL_ENV"
  if [[ -x "$resolved_venv/bin/agentstack-enroll" ]]; then
    NATIVE_MAIL_ENROLL_BIN="$resolved_venv/bin/agentstack-enroll"
  elif [[ -e "$deployment_metadata" || -L "$deployment_metadata" ]]; then
    die "the running ORRERY Mail deployment has no enrollment CLI: $resolved_venv/bin/agentstack-enroll; stop Mail and re-run the installer to provision a current candidate"
  else
    NATIVE_MAIL_ENROLL_AVAILABLE=false
    NATIVE_MAIL_ENROLL_BIN=""
    NATIVE_MAIL_MANAGEMENT_SOCKET=""
    warn "the trusted legacy ORRERY Mail deployment has no enrollment CLI; existing Mail and autostart remain usable, but persistent-agent enrollment is unavailable until Mail is reprovisioned"
  fi
  say "adopted the running ORRERY Mail deployment: $NATIVE_MAIL_ENV ($NATIVE_MAIL_VENV)"
} # end adopt_running_native_mail_render

# --- replacing a running ORRERY Mail (--update-mail) --------------------------
#
# The variables that name one deployment. The adopt step overwrites them with
# the running deployment; an update needs both sets, so it keeps them under the
# NEW_ and OLD_ prefixes and switches between them. Whatever set is current when
# write_env_file and write_manifest run is what env.sh, the autostart unit and
# install-state.json record -- so a rolled-back update records the old one.
MAIL_UPDATE_VARS="NATIVE_MAIL_SOURCE_ID NATIVE_MAIL_VENV NATIVE_MAIL_ENV NATIVE_MAIL_RUNNER NATIVE_MAIL_DEPLOYMENT NATIVE_MAIL_ENROLL_BIN NATIVE_MAIL_ENROLL_AVAILABLE NATIVE_MAIL_MANAGEMENT_SOCKET MAIL_ENV"

mail_update_save() {
  local prefix="$1" name
  for name in $MAIL_UPDATE_VARS; do
    printf -v "${prefix}_${name}" '%s' "${!name}"
  done
}

mail_update_use() {
  local prefix="$1" name source
  for name in $MAIL_UPDATE_VARS; do
    source="${prefix}_${name}"
    printf -v "$name" '%s' "${!source}"
  done
}

# The source id a render was built from: deployment.json records it; a render
# older than that metadata is named <source id>-<hash>.
mail_render_source_id() {
  "$PYTHON_BIN" - "$1" <<'PY'
import json
import pathlib
import sys

render = pathlib.Path(sys.argv[1]).parent
try:
    value = json.loads((render / "deployment.json").read_text(encoding="utf-8"))
    source = value.get("source_id") if isinstance(value, dict) else None
except (OSError, ValueError):
    source = None
if not isinstance(source, str) or not source:
    source = render.name.rsplit("-", 1)[0]
print(source)
PY
}

# True when both source ids are commits of this checkout and the bundled
# package tree is identical in them: a new candidate would be the same build.
mail_package_unchanged() {
  local old="$1" new="$2" old_tree new_tree
  [[ "$NATIVE_MAIL_PACKAGE_SOURCE" == "$REPO_ROOT/packages/agentstack_mail" ]] || return 1
  old_tree="$(git -C "$REPO_ROOT" rev-parse -q --verify "$old^{commit}:packages/agentstack_mail" 2>/dev/null)" || return 1
  new_tree="$(git -C "$REPO_ROOT" rev-parse -q --verify "$new^{commit}:packages/agentstack_mail" 2>/dev/null)" || return 1
  [[ -n "$old_tree" && "$old_tree" == "$new_tree" ]]
}

mail_update_decide() {
  local old_source
  NATIVE_MAIL_SOURCE_ID="$(mail_render_source_id "$NATIVE_MAIL_ENV")"
  mail_update_save OLD
  if [[ "$NATIVE_MAIL_VENV" == "$NEW_NATIVE_MAIL_VENV" ]]; then
    [[ "$UPDATE_MAIL" != true ]] || \
      say "--update-mail: the running ORRERY Mail already uses candidate $NATIVE_MAIL_VENV; nothing to switch"
    MAIL_RESULT=unchanged MAIL_RESULT_CODE=same_candidate
    return 0
  fi
  old_source="$OLD_NATIVE_MAIL_SOURCE_ID"
  if [[ -z "$NATIVE_MAIL_VENV_EXPLICIT" ]] && mail_package_unchanged "$old_source" "$NEW_NATIVE_MAIL_SOURCE_ID"; then
    [[ "$UPDATE_MAIL" != true ]] || \
      say "--update-mail: packages/agentstack_mail is identical in $old_source and $NEW_NATIVE_MAIL_SOURCE_ID; keeping the running build"
    MAIL_RESULT=unchanged MAIL_RESULT_CODE=same_package
    return 0
  fi
  if [[ "$MAIL_UPDATE_MODE" == keep ]]; then
    say "notice: the running ORRERY Mail is built from $old_source; this checkout would build $NEW_NATIVE_MAIL_SOURCE_ID"
    say "notice: the running build was kept. Re-run with --update-mail to switch (https://github.com/gyroid-eth/orrery/blob/master/docs/agentstack-mail-update.md)"
    MAIL_RESULT=kept MAIL_RESULT_CODE="$MAIL_KEEP_CODE"
    return 0
  fi
  if [[ "$AGENT_MAIL_SERVICE_KIND" != nohup ]]; then
    [[ "$UPDATE_MAIL" != true ]] || \
      die "--update-mail can only replace an ORRERY Mail started by agentstack-mailctl, and $NATIVE_MAIL_PIDFILE does not name a live runner; nothing was stopped"
    warn "the running ORRERY Mail is built from $old_source; this checkout would build $NEW_NATIVE_MAIL_SOURCE_ID"
    warn "it was not started by agentstack-mailctl ($NATIVE_MAIL_PIDFILE names no live runner), so it was kept; see https://github.com/gyroid-eth/orrery/blob/master/docs/agentstack-mail-update.md"
    MAIL_RESULT=refused MAIL_RESULT_CODE=not_mailctl_managed
    return 0
  fi
  MAIL_UPDATE_PLANNED=true
  say "ORRERY Mail ($MAIL_UPDATE_MODE): will switch from $old_source ($OLD_NATIVE_MAIL_VENV) to $NEW_NATIVE_MAIL_SOURCE_ID ($NEW_NATIVE_MAIL_VENV)"
  [[ "$MAIL_UPDATE_MODE" != auto ]] || \
    say "ORRERY Mail (auto): only after the candidate passes its check and the expected outage is short; pass --keep-mail to keep the running build"
}

check_dependencies() {
  local mail_event_tool=fswatch
  if [[ "$PREFLIGHT_OS" == "Linux" ]]; then mail_event_tool=inotifywait; fi
  if ! command -v "$mail_event_tool" >/dev/null 2>&1; then
    warn "optional dependency '$mail_event_tool' not found; mail watcher will use polling"
  fi
  if [[ "$PREFLIGHT_OS" == "Darwin" ]] && [[ "$TERMINAL" != "none" ]]; then
    if [[ ! -d /Applications/Ghostty.app && ! -d "$HOME/Applications/Ghostty.app" ]] && ! command -v ghostty >/dev/null 2>&1; then
      warn "Ghostty not found; AGENTSTACK_TERMINAL=auto will fall back when possible"
    fi
  fi
}

check_agent_mail_provisioning_dependencies() {
  if [[ "$PREFLIGHT_SKIP_COMMANDS" == "1" ]]; then
    return 0
  fi
  if [[ "$PROVISION_NATIVE_MAIL" != true && "$MAIL_UPDATE_PLANNED" != true ]] || \
     [[ -n "$NATIVE_MAIL_VENV_EXPLICIT" ]]; then
    return 0
  fi
  if ! find_uv; then
    PREFLIGHT_ERRORS=()
    preflight_error "uv is required to provision ORRERY Mail. Install it from https://docs.astral.sh/uv/getting-started/installation/ and re-run install.sh."
    preflight_finish
    return 1
  fi
}

validate_repo_assets() {
  local source
  for source in "$RUNTIME_SCHEMA_SOURCE" "$RUNTIME_FIXTURE_SOURCE" "${RUNTIME_CLIENT_CONTRACT_SOURCES[@]}" "${RUNTIME_PUBLIC_ENTRY_SOURCES[@]}"; do
    [[ -f "$source" ]] || die "missing runtime client contract: ${source#"$REPO_ROOT"/}; use a complete source checkout or archive"
  done
  [[ -f "$REPO_ROOT/bin/agentstack-protected-roots" ]] || die "missing bin/agentstack-protected-roots"
  [[ -f "$REPO_ROOT/dashboard/server.py" ]] || die "missing dashboard/server.py"
  [[ -f "$REPO_ROOT/dashboard/index.html" ]] || die "missing dashboard/index.html"
  [[ -d "$REPO_ROOT/dashboard/assets" ]] || die "missing dashboard/assets"
  [[ -d "$REPO_ROOT/dashboard/portraits_64" ]] || die "missing dashboard/portraits_64"
  [[ -f "$REPO_ROOT/dashboard/scientist_portraits.json" ]] || die "missing dashboard/scientist_portraits.json"
  if [[ "$TIER" != "tier0" ]]; then
    [[ -f "$REPO_ROOT/hooks/check-file-reservation.sh" ]] || die "missing hooks/check-file-reservation.sh"
    [[ -f "$REPO_ROOT/hooks/settings.template.json" ]] || die "missing hooks/settings.template.json"
    [[ -f "$SCRIPT_DIR/install-gemini-provider.sh" ]] || die "missing scripts/install-gemini-provider.sh"
    [[ -d "$REPO_ROOT/skills" ]] || die "missing skills directory"
    [[ -f "$REPO_ROOT/claude/CLAUDE.md" ]] || die "missing claude/CLAUDE.md"
    [[ -f "$SCRIPT_DIR/install-codex-app-integration.sh" && -f "$SCRIPT_DIR/lib/codex-app-integration.sh" ]] \
      || die "missing Codex plugin installer library"
    for source in templates/fresh/claude/CLAUDE.md templates/fresh/codex/AGENTS.md \
        integrations/codex_app/schemas/migrations/001_delivery_state.sql; do
      [[ -f "$REPO_ROOT/$source" ]] || die "missing fresh preparation payload: $source"
    done
  fi
  [[ -f "$MERGE_SETTINGS_SCRIPT" ]] || die "missing scripts/lib/merge_settings.py"
  [[ -f "$MERGE_CLAUDE_MCP_SCRIPT" ]] || die "missing scripts/lib/merge_claude_mcp.py"
  [[ -f "$SCRIPT_DIR/lib/mcp_endpoint.py" ]] || die "missing scripts/lib/mcp_endpoint.py"
  [[ -f "$SCRIPT_DIR/lib/wslconfig.py" ]] || die "missing scripts/lib/wslconfig.py"
  [[ -f "$REPO_ROOT/dashboard/wsl_anchor.py" ]] || die "missing dashboard/wsl_anchor.py"
  [[ -f "$REPO_ROOT/dashboard/systemd_dashboard.py" ]] || die "missing dashboard/systemd_dashboard.py"
  [[ -f "$SCRIPT_DIR/lib/mail_required_features.json" ]] || die "missing scripts/lib/mail_required_features.json"
  [[ -f "$SCRIPT_DIR/lib/mail_update_notice.py" ]] || die "missing scripts/lib/mail_update_notice.py"
  [[ -f "$SCRIPT_DIR/lib/fresh_instance_scope.py" ]] || \
    die "missing scripts/lib/fresh_instance_scope.py"
  [[ -f "$SCRIPT_DIR/lib/agentstack-persistent-launcher.sh" ]] || \
    die "missing scripts/lib/agentstack-persistent-launcher.sh"
  [[ -f "$SCRIPT_DIR/selftest.py" ]] || die "missing scripts/selftest.py"
  [[ -f "$NATIVE_MAIL_PACKAGE_SOURCE/pyproject.toml" ]] || \
    die "missing ORRERY Mail package: $NATIVE_MAIL_PACKAGE_SOURCE"
  [[ -f "$REPO_ROOT/bin/agentstack-mailctl" ]] || \
    die "missing ORRERY Mail lifecycle controller: $REPO_ROOT/bin/agentstack-mailctl"
}

port_in_use() {
  "$PYTHON_BIN" - "$PORT" <<'PY'
import socket
import sys
port = int(sys.argv[1])
s = socket.socket()
s.settimeout(0.3)
try:
    sys.exit(0 if s.connect_ex(("127.0.0.1", port)) == 0 else 1)
finally:
    s.close()
PY
}

listener_pids() {
  local lsof_bin
  lsof_bin="$(command -v lsof 2>/dev/null || true)"
  if [[ -z "$lsof_bin" && -x /usr/sbin/lsof ]]; then
    lsof_bin=/usr/sbin/lsof
  fi
  if [[ -n "$lsof_bin" ]]; then
    "$lsof_bin" -nP -iTCP:"$PORT" -sTCP:LISTEN -t 2>/dev/null |
      sed -n '/^[0-9][0-9]*$/p' | sort -u
    return
  fi
  [[ "$PREFLIGHT_OS" == Linux ]] || return 1
  "$PYTHON_BIN" - "$PORT" <<'PY'
from pathlib import Path
import sys

proc = Path("/proc")
port = int(sys.argv[1])

def listener_inodes():
    result = set()
    for name in ("tcp", "tcp6"):
        try:
            entries = (proc / "net" / name).read_text().splitlines()[1:]
        except FileNotFoundError:
            if name == "tcp6":  # IPv6 can be disabled in this kernel.
                continue
            raise
        for entry in entries:
            fields = entry.split()
            if fields[3] == "0A" and int(fields[1].rsplit(":", 1)[1], 16) == port:
                result.add(f"socket:[{fields[9]}]")
    return result

inodes = listener_inodes()
if not inodes:
    raise SystemExit(1)
owners = {}
for process in proc.iterdir():
    if not process.name.isdecimal():
        continue
    try:
        for fd in (process / "fd").iterdir():
            try:
                destination = str(fd.readlink())
            except OSError:
                continue
            if destination in inodes:
                owners.setdefault(destination, set()).add(int(process.name))
    except OSError:
        continue  # Process exited, or its file descriptors are inaccessible.
if inodes != owners.keys() or inodes != listener_inodes():
    raise SystemExit(1)  # A listener we cannot attribute must block replacement.
for pid in sorted(set().union(*owners.values())):
    print(pid)
PY
}

process_parent_pid() {
  local pid="$1" lsof_bin
  if [[ -r "/proc/$pid/stat" ]]; then
    "$PYTHON_BIN" - "$pid" <<'PY'
import pathlib
import sys

try:
    fields = pathlib.Path(f"/proc/{sys.argv[1]}/stat").read_text().rsplit(")", 1)[1].split()
    parent = int(fields[1])
except (IndexError, OSError, ValueError):
    raise SystemExit(1)
print(parent)
PY
    return
  fi

  lsof_bin="$(command -v lsof 2>/dev/null || true)"
  if [[ -z "$lsof_bin" && -x /usr/sbin/lsof ]]; then
    lsof_bin=/usr/sbin/lsof
  fi
  if [[ -n "$lsof_bin" ]]; then
    "$lsof_bin" -a -p "$pid" -FpR 2>/dev/null |
      sed -n 's/^R//p' | sed -n '1p'
    return
  fi

  ps -o ppid= -p "$pid" 2>/dev/null | tr -d '[:space:]'
}

pid_is_same_or_descendant() {
  local candidate="$1" root="$2" parent attempts=0
  [[ "$candidate" =~ ^[0-9]+$ && "$root" =~ ^[0-9]+$ ]] || return 1
  while [[ "$candidate" -gt 1 && "$attempts" -lt 64 ]]; do
    [[ "$candidate" == "$root" ]] && return 0
    parent="$(process_parent_pid "$candidate" || true)"
    [[ "$parent" =~ ^[0-9]+$ && "$parent" != "$candidate" ]] || return 1
    candidate="$parent"
    attempts=$((attempts + 1))
  done
  return 1
}

launchd_dashboard_pid() {
  [[ "$(uname -s)" == "Darwin" ]] || return 1
  command -v launchctl >/dev/null 2>&1 || return 1
  launchctl print "gui/$(id -u)/$LABEL" 2>/dev/null |
    sed -n 's/^[[:space:]]*pid = \([0-9][0-9]*\).*$/\1/p' | sed -n '1p'
}

systemd_dashboard_pid() {
  [[ "$PREFLIGHT_OS" == "Linux" ]] || return 1
  local pid
  pid="$(systemd_dashboard_probe)" || return 1
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
  printf '%s\n' "$pid"
}

systemd_dashboard_probe() {
  "$PYTHON_BIN" "$REPO_ROOT/dashboard/systemd_dashboard.py" inspect \
    "$HOME/.config/systemd/user/$LABEL.service" "$DASHBOARD_DIR/service_runner.py" \
    "$PYTHON_BIN" "${SYSTEMD_DASHBOARD_PREVIOUS_PYTHON:-}"
}

require_systemd_dashboard_slot() {
  [[ "$DRY_RUN" != true ]] || return 0
  local rc=0
  systemd_dashboard_probe >/dev/null || rc=$?
  [[ "$rc" == 0 || "$rc" == 3 ]] || die "refusing to replace the unverified systemd dashboard $LABEL.service"
}

remove_systemd_dashboard() {
  systemd_dashboard_probe >/dev/null || die "refusing to stop the unverified systemd dashboard $LABEL.service"
  systemctl --user disable --now -- "$LABEL.service" || die "could not disable $LABEL.service"
  rm -f "$HOME/.config/systemd/user/$LABEL.service"
  systemctl --user daemon-reload || die "could not reload systemd after removing $LABEL.service"
}

supervised_dashboard_pid() {
  local pidfile="$RUNTIME_DIR/dashboard.pid" pid
  pid="$(sed -n '1p' "$pidfile" 2>/dev/null || true)"
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  supervised_pid_runs_dashboard "$pid" || return 1
  printf '%s\n' "$pid"
}

MANAGED_SUPERVISED_PID=""

listener_is_managed_dashboard() {
  local listener_pid="$1" manager_pid
  manager_pid="$(launchd_dashboard_pid || true)"
  if [[ -z "$manager_pid" ]]; then
    manager_pid="$(systemd_dashboard_pid 2>/dev/null || true)"
  fi
  if [[ -n "$manager_pid" ]] && pid_is_same_or_descendant "$listener_pid" "$manager_pid"; then
    return 0
  fi

  manager_pid="$(supervised_dashboard_pid || true)"
  if [[ -n "$manager_pid" ]] && pid_is_same_or_descendant "$listener_pid" "$manager_pid"; then
    MANAGED_SUPERVISED_PID="$manager_pid"
    return 0
  fi
  return 1
}

check_port() {
  if port_in_use; then
    local listeners listener all_managed=true
    listeners="$(listener_pids || true)"
    if [[ -z "$listeners" ]]; then
      all_managed=false
    else
      while IFS= read -r listener; do
        if ! listener_is_managed_dashboard "$listener"; then
          all_managed=false
          break
        fi
      done <<< "$listeners"
    fi
    if [[ "$all_managed" == true ]]; then
      say "managed dashboard owns port $PORT; replacing it during this install"
      return
    fi
    if [[ "$DRY_RUN" == true ]]; then
      warn "port $PORT is already in use; live install would stop before service registration"
    else
      die "port $PORT is already in use and could not be verified as this install's dashboard; investigate the listener or set AGENTSTACK_PORT or --port"
    fi
  fi
}

dashboard_under_wsl() {
  [[ -r /proc/version ]] && grep -qi microsoft /proc/version 2>/dev/null
}

detect_service_kind() {
  if [[ "$PREFLIGHT_OS" == "Darwin" ]]; then
    echo "launchd"
    return
  fi
  if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    if dashboard_under_wsl; then
      local linger
      if ! linger="$(loginctl show-user "$(id -u)" --property=Linger --value 2>/dev/null)" || [[ "$linger" != yes ]]; then
        warn 'WSL: using supervised background; to enable dashboard startup at boot, run loginctl enable-linger "$USER" and reinstall'
        echo "nohup"
        return
      fi
    fi
    echo "systemd-user"
    return
  fi
  echo "nohup"
}

# The installer records the hold setting. Other Windows clients may keep
# WSL running after the dashboard releases its own hold.
report_wsl_anchor() {
  [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" == legacy ]] || return 0
  dashboard_under_wsl || return 0
  if [[ "$WSL_ANCHOR_SETTING" == "1" ]]; then
    say "WSL: the dashboard holds WSL while agents work and releases its hold after 60 idle seconds (--no-wsl-anchor to turn off)"
  else
    say "WSL: the dashboard hold is off (AGENTSTACK_WSL_ANCHOR=0); keep an Ubuntu window open while agents work"
  fi
}


create_layout() {
  plan "create install layout under $INSTALL_DIR"
  run mkdir -p "$HOOKS_DIR" "$SKILLS_DIR" "$DASHBOARD_DIR" "$BIN_DIR" "$RUNTIME_DIR" "$BACKUPS_DIR" "$CONNECTIONS_DIR" "$PERSISTENT_PROFILES_DIR"
  if [[ "$DRY_RUN" != true ]]; then
    chmod 700 "$PERSISTENT_PROFILES_DIR"
  fi
}

migrate_legacy_annotations() {
  local legacy_path="$DASHBOARD_DIR/annotations.json"
  local runtime_path="$RUNTIME_DIR/annotations.json"
  if [[ ! -f "$legacy_path" || -e "$runtime_path" ]]; then
    return
  fi
  plan "migrate dashboard annotations $legacy_path -> $runtime_path"
  if [[ "$DRY_RUN" == true ]]; then
    return
  fi
  "$PYTHON_BIN" - "$legacy_path" "$runtime_path" <<'PY'
import os
import pathlib
import shutil
import sys

source = pathlib.Path(sys.argv[1])
target = pathlib.Path(sys.argv[2])
target.parent.mkdir(parents=True, exist_ok=True)
temporary = target.with_name(target.name + ".tmp")
shutil.copy2(source, temporary)
os.replace(temporary, target)
try:
    source.unlink()
except OSError as exc:
    print(f"warning: migrated annotations but could not remove legacy copy {source}: {exc}", file=sys.stderr)
PY
}

migrate_legacy_dashboard_log() {
  local legacy_path="$DASHBOARD_DIR/dashboard.log"
  local target_path="$DASHBOARD_LOG"
  local suffix=1
  if [[ ! -f "$legacy_path" ]]; then
    return
  fi
  if [[ -e "$target_path" ]]; then
    target_path="$RUNTIME_DIR/dashboard.legacy.log"
  fi
  while [[ -e "$target_path" ]]; do
    target_path="$RUNTIME_DIR/dashboard.legacy.$suffix.log"
    suffix=$((suffix + 1))
  done
  plan "migrate dashboard log $legacy_path -> $target_path"
  if [[ "$DRY_RUN" == true ]]; then
    return
  fi
  "$PYTHON_BIN" - "$legacy_path" "$target_path" <<'PY'
import os
import pathlib
import shutil
import sys

source = pathlib.Path(sys.argv[1])
target = pathlib.Path(sys.argv[2])
target.parent.mkdir(parents=True, exist_ok=True)
try:
    os.replace(source, target)
except OSError:
    temporary = target.with_name(target.name + ".tmp")
    shutil.copy2(source, temporary)
    os.replace(temporary, target)
    source.unlink()
PY
}

copy_tree() {
  local src="$1"
  local dst="$2"
  plan "copy $src -> $dst"
  if [[ "$DRY_RUN" != true ]]; then
    mkdir -p "$dst"
    cp -R "$src/." "$dst/"
  fi
}

RUNTIME_SCHEMA_SOURCE="$REPO_ROOT/packages/agentstack_mail/src/agentstack_mail/schema_contract.py"
RUNTIME_FIXTURE_SOURCE="$REPO_ROOT/packages/agentstack_mail/fixtures/global-server-s2a.json"
RUNTIME_CLIENT_CONTRACT_SOURCES=(
  "$REPO_ROOT/bin/lib/bundled_skill_links.py"
  "$REPO_ROOT/bin/lib/instruction_blocks.py"
  "$REPO_ROOT/bin/lib/harness_instructions.md"
  "$REPO_ROOT/bin/lib/instruction_contract.json"
  "$REPO_ROOT/bin/lib/instruction_templates.json"
  "$REPO_ROOT/scripts/codex_plugin_trust.py"
  "$REPO_ROOT/scripts/codex-reservation-status.py"
  "$REPO_ROOT/scripts/build-codex-app-marketplace.py"
  "$REPO_ROOT/bin/lib/runtime_delivery.py"
  "$REPO_ROOT/packages/agentstack_mail/src/agentstack_mail/show_files.py"
  "$REPO_ROOT/bin/lib/protected_roots.py"
  "$REPO_ROOT/bin/lib/instance_scope.py"
  "$REPO_ROOT/packages/agentstack_mail/src/agentstack_mail/reservation_paths.py"
  "$REPO_ROOT/bin/lib/runtime_operator.py"
  "$REPO_ROOT/bin/lib/runtime_observation.py"
  "$REPO_ROOT/bin/lib/runtime_tmux.py"
  "$REPO_ROOT/bin/lib/pane_submission.py"
  "$REPO_ROOT/bin/lib/mail_read_state.py"
  "$REPO_ROOT/bin/lib/runtime_target.py"
  "$REPO_ROOT/bin/lib/runtime_tmux_consumer.py"
  "$REPO_ROOT/bin/lib/legacy_consumer.py"
  "$REPO_ROOT/bin/lib/process_observation.py"
  "$REPO_ROOT/bin/lib/legacy-tmux-consumer.sh"
  "$REPO_ROOT/bin/lib/runtime_tmux_target_contract.json"
  "$REPO_ROOT/dashboard/terminal_state.py"
  "$REPO_ROOT/dashboard/question_screen.py"
  "$REPO_ROOT/bin/lib/runtime_tmux_contract.json"
  "$REPO_ROOT/packages/agentstack_mail/fixtures/global-runtime-observation.json"
  "$REPO_ROOT/packages/agentstack_mail/fixtures/global-client-4c.json"
  "$REPO_ROOT/bin/lib/global-client-loader.sh"
  "$REPO_ROOT/packages/agentstack_mail/src/agentstack_mail/global_s2b_contract.py"
  "$REPO_ROOT/packages/agentstack_mail/src/agentstack_mail/global_s2c_contract.py"
  "$REPO_ROOT/packages/agentstack_mail/src/agentstack_mail/global_ui_contract.py"
  "$REPO_ROOT/packages/agentstack_mail/fixtures/global-ui.json"
  "$REPO_ROOT/packages/agentstack_mail/fixtures/global-server-s2b.json"
  "$REPO_ROOT/packages/agentstack_mail/fixtures/global-server-s2c.json"
  "$REPO_ROOT/packages/agentstack_mail/fixtures/global-client-4b.json"
)
RUNTIME_PUBLIC_ENTRY_SOURCES=(
  "$REPO_ROOT/bin/agentstack-http-operator"
  "$REPO_ROOT/bin/agentstack-ui-client"
)
# The Gemini installer stages its runtime and launch hooks together before
# publishing provider_server.py, which makes service_runner.py load them.
# The generic tree copy must leave those files to that transaction.
GEMINI_RUNTIME_FILES=(
  "dashboard/provider_server.py"
  "dashboard/gemini_provider_runtime.py"
  "hooks/spawn_gemini_child.sh"
  "hooks/spawn_gemini_preregistered.sh"
  "hooks/gemini_interactive.py"
)

is_gemini_runtime_file() {
  local relative="$1"
  local owned
  for owned in "${GEMINI_RUNTIME_FILES[@]}"; do
    [[ "$relative" == "$owned" ]] && return 0
  done
  return 1
}

# copy_tree for directories that also hold the Gemini runtime.
# $3 is the directory's install-relative name (dashboard, hooks).
copy_core_tree() {
  local src="$1"
  local dst="$2"
  local relative_root="$3"
  local entry
  local name
  plan "copy $src -> $dst (Gemini runtime handled by its own transaction)"
  if [[ "$DRY_RUN" == true ]]; then
    return 0
  fi
  mkdir -p "$dst"
  for entry in "$src"/* "$src"/.[!.]* "$src"/..?*; do
    [[ -e "$entry" || -L "$entry" ]] || continue
    name="${entry##*/}"
    if is_gemini_runtime_file "$relative_root/$name"; then
      continue
    fi
    cp -R "$entry" "$dst/"
  done
}

# The child MCP proxy that spawn_child.sh points each child at. It lives under
# integrations/codex_app because the Codex App bridge introduced it, but a
# spawned child's authenticated ORRERY Mail connection is a CORE feature: without
# this, hooks/spawn_child.sh silently falls back to the shared endpoint and the
# child must read its own token instead of the proxy injecting it.
#
# The runtime subset and schemas also support explicit fresh hook preparation.
# The core install also registers the plugin below when Codex is present; the
# optional Bridge daemon, launchd service and its env/runtime still come only
# from scripts/install-codex-app-integration.sh into this same directory.
install_child_mcp_proxy() {
  local source_dir="$REPO_ROOT/integrations/codex_app"
  local dest_dir="$INSTALL_DIR/integrations/codex_app"
  if [[ ! -f "$source_dir/plugin/scripts/run-mcp.sh" ]]; then
    warn "child MCP proxy not found in the repo; spawned children will fall back to the shared ORRERY Mail endpoint"
    return 0
  fi
  plan "install child MCP proxy -> $dest_dir"
  if [[ "$DRY_RUN" == true ]]; then
    return 0
  fi
  "${PYTHON_BIN:-python3}" - "$source_dir" "$dest_dir" <<'PY'
import pathlib
import shutil
import sys

source, dest = (pathlib.Path(p) for p in sys.argv[1:3])
ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo")
for name in ("plugin", "src", "schemas"):
    src = source / name
    if not src.is_dir():
        continue
    dst = dest / name
    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, ignore=ignore)
PY
  chmod +x "$dest_dir/plugin/scripts/run-mcp.sh" 2>/dev/null || true
}

# Register the already-copied plugin with Codex. This is deliberately not the
# Bridge installer: no env.sh, launchd unit, runtime directory or daemon. A
# missing/uninitialized Codex skips plugin registration; a plugin disabled by
# the person, or registered from another root, is not overwritten.
install_codex_plugin() {
  [[ "$TIER" != "tier0" ]] || return 0
  [[ "${CODEX_CONTEXT_AVAILABLE:-0}" == 1 ]] || return 0
  [[ -n "${CODEX_BIN_SETTING:-}" && -x "$CODEX_BIN_SETTING" ]] || return 0
  local codex_home="${CODEX_HOME:-$HOME/.codex}"
  [[ -d "$codex_home" ]] || return 0
  if [[ -f "$codex_home/.orrery-source-home" ]] || \
     [[ "$(basename "$codex_home")" == *.codex-home && "$(basename "$(dirname "$codex_home")")" == "child-agents" ]]; then
    warn "Codex plugin registration skipped: CODEX_HOME is a temporary child home; re-run the installer with the shared CODEX_HOME (default ~/.codex) to register the plugin."
    return 0
  fi
  local integration="$INSTALL_DIR/integrations/codex_app"
  local marketplace_name="agentstack-local"
  local bridge_manifest="$integration/install-state.json"
  if [[ -f "$bridge_manifest" ]]; then
    local manifest_info="" manifest_status=0
    manifest_info="$("$PYTHON_BIN" - "$bridge_manifest" <<'PY'
import json
import pathlib
import sys


def fail():
    print("error\t")
    raise SystemExit(0)


try:
    data = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
except (OSError, ValueError):
    fail()
if not isinstance(data, dict):
    fail()
tool = data.get("tool")
if tool is not None and tool != "agentstack-codex-app":
    fail()
plugin = data.get("plugin")
if plugin is not None and not isinstance(plugin, dict):
    fail()
plugin = plugin or {}
value = plugin.get("marketplace_name")
if value is not None and (not isinstance(value, str) or not value):
    fail()
if plugin.get("enabled") is False:
    state = "disabled"
elif plugin.get("enabled") in (None, True):
    state = "enabled"
else:
    fail()
print(f"{state}\t{value or 'agentstack-local'}")
PY
)" || manifest_status=$?
    if [[ "$manifest_status" -ne 0 || "$manifest_info" == error$'\t'* ]]; then
      warn "Codex plugin registration skipped: existing integration manifest could not be read."
      return 0
    fi
    local manifest_state="${manifest_info%%$'\t'*}"
    marketplace_name="${manifest_info#*$'\t'}"
    if [[ "$manifest_state" == "disabled" ]]; then
      say "Codex plugin: disabled; left unchanged (agentstack-codex-app@$marketplace_name). Enable it in Codex and review /hooks."
      return 0
    fi
  fi
  local args=(--plugin-only --install-dir "$integration" --marketplace-name "$marketplace_name"
              --shared-codex-home "$codex_home" --codex-bin "$CODEX_BIN_SETTING" --python-bin "$PYTHON_BIN")
  [[ "$DRY_RUN" != true ]] || args+=(--dry-run)
  local output="" status=0
  output="$("$SCRIPT_DIR/install-codex-app-integration.sh" "${args[@]}")" || status=$?
  [[ -z "$output" ]] || printf '%s\n' "$output"
  if [[ "$status" -ne 0 ]]; then
    warn "Codex plugin was not installed; Codex children can start, but Reader history stays hidden until the ORRERY installer succeeds."
    return 0
  fi
  case "$output" in
    *"Codex plugin: installed "*|*"Codex plugin: refreshed "*) CODEX_PLUGIN_INSTALLED=true ;;
  esac
}

install_dsh_presentation() {
  # 通常の更新で意図せず有効化しない。未指定なら既存の選択を保持する。
  [[ -n "${DSH_OPT_IN:-}" ]] || return 0
  plan "DeepSeek opt-in: ${DSH_OPT_IN}（runtime・Node・鍵の取得なし）"
  [[ "$DRY_RUN" != true ]] || return 0
  local enabled=false
  local temporary
  mkdir -p "$DASHBOARD_DIR"
  if [[ "$DSH_OPT_IN" == enable ]]; then
    mkdir -p "$DASHBOARD_DIR/assets"
    cp "$REPO_ROOT/integrations/dsh/assets/deepseek.svg" "$DASHBOARD_DIR/assets/deepseek.svg"
    enabled=true
  fi
  # copy途中の通常の失敗では有効にならないよう、選択は最後に置換する。
  temporary="$(mktemp "$DASHBOARD_DIR/.dsh-provider.XXXXXX")"
  printf '{"enabled":%s}\n' "$enabled" > "$temporary"
  chmod 600 "$temporary"
  mv -f "$temporary" "$DASHBOARD_DIR/dsh-provider.json"
}

install_managed_harnesses() {
  local harness choice
  # Ordinary updates may predate the saved env setting. Recover the existing
  # non-secret runtime reference; an explicit empty choice still wins.
  if [[ -z "$DSH_NODE" && -z "${AGENTSTACK_DSH_NODE+x}" ]] &&
     [[ " ${OPTION_GIVEN:-} " != *" AGENTSTACK_DSH_NODE "* ]] &&
     [[ -f "$INSTALL_DIR/harnesses/dsh/current.json" ]]; then
    DSH_NODE="$("$PYTHON_BIN" - "$INSTALL_DIR/harnesses/dsh/current.json" <<'PYNODE'
import json,sys
print(json.load(open(sys.argv[1])).get('node', ''))
PYNODE
)"
  fi
  local args=(--repo "$REPO_ROOT" --install "$INSTALL_DIR" --node "$DSH_NODE" --python "$PYTHON_BIN")
  [[ "$DRY_RUN" != true ]] || args+=(--dry-run)
  [[ -z "$HARNESS_CACHE" ]] || args+=(--cache "$HARNESS_CACHE")
  [[ -z "${MANAGED_SPAWN_CONFIG_SETTING:-}" ]] || args+=(--managed-spawn-config "$MANAGED_SPAWN_CONFIG_SETTING")
  for harness in dsh hermes; do
    if [[ "$harness" == dsh ]]; then choice="${DSH_OPT_IN:-keep}"; else choice="${HERMES_OPT_IN:-keep}"; fi
    "$PYTHON_BIN" "$SCRIPT_DIR/lib/managed_harness_install.py" \
      --harness "$harness" --choice "$choice" "${args[@]}"
  done
}

install_payload() {
  if [[ "$TIER" != "tier0" ]]; then
    copy_core_tree "$REPO_ROOT/hooks" "$HOOKS_DIR" "hooks"
    copy_tree "$REPO_ROOT/skills" "$SKILLS_DIR"
    copy_tree "$REPO_ROOT/codex" "$INSTALL_DIR/codex"
    copy_tree "$REPO_ROOT/claude" "$INSTALL_DIR/claude"
    copy_tree "$REPO_ROOT/templates/fresh" "$INSTALL_DIR/templates/fresh"
    plan "install explicit fresh hook preparation helpers -> $INSTALL_DIR/scripts"
    if [[ "$DRY_RUN" != true ]]; then
      mkdir -p "$INSTALL_DIR/scripts"
      cp "$SCRIPT_DIR/codex_plugin_trust.py" "$SCRIPT_DIR/build-codex-app-marketplace.py" "$INSTALL_DIR/scripts/"
    fi
    install_child_mcp_proxy
  else
    plan "skip hooks copy for --dashboard-only"
    plan "skip skills copy for --dashboard-only"
    # Dashboard catalog imports both native generators when configured.
    plan "copy internal credential reader -> $HOOKS_DIR/llm_secret_reader.py"
    plan "copy native catalog helpers -> $HOOKS_DIR"
    plan "copy cutover settings reader -> $HOOKS_DIR/installed-env.py"
    if [[ "$DRY_RUN" != true ]]; then
      mkdir -p "$HOOKS_DIR"
      cp "$REPO_ROOT/hooks/llm_secret_reader.py" "$HOOKS_DIR/llm_secret_reader.py"
      cp "$REPO_ROOT/hooks/native_connections.py" "$HOOKS_DIR/native_connections.py"
      cp "$REPO_ROOT/hooks/native_server_models.py" "$HOOKS_DIR/native_server_models.py"
      cp "$REPO_ROOT/hooks/installed-env.py" "$HOOKS_DIR/installed-env.py"
    fi
  fi
  copy_core_tree "$REPO_ROOT/dashboard" "$DASHBOARD_DIR" "dashboard"
  # agentctl validates protection settings even in dashboard-only installs,
  # which intentionally do not install the hooks tree.
  plan "copy literal protection reader -> $DASHBOARD_DIR/installed-env.py"
  if [[ "$DRY_RUN" != true ]]; then
    mkdir -p "$DASHBOARD_DIR"
    cp "$REPO_ROOT/hooks/installed-env.py" "$DASHBOARD_DIR/installed-env.py"
    cp "$REPO_ROOT/packages/agentstack_mail/src/agentstack_mail/voice_relay.py" "$DASHBOARD_DIR/voice_relay.py"
  fi
  plan "copy VERSION -> $INSTALL_DIR/VERSION"
  if [[ "$DRY_RUN" != true ]]; then
    cp "$REPO_ROOT/VERSION" "$INSTALL_DIR/VERSION"
  fi
  plan "install helper scripts into $BIN_DIR"
  if [[ "$DRY_RUN" != true ]]; then
    cp "$SCRIPT_DIR/uninstall.sh" "$BIN_DIR/agentstack-uninstall"
    cp "$SCRIPT_DIR/doctor.sh" "$BIN_DIR/agentstack-doctor"
    cp "$SCRIPT_DIR/selftest.py" "$BIN_DIR/agentstack-selftest"
    cp "$MERGE_SETTINGS_SCRIPT" "$BIN_DIR/agentstack-merge-settings"
    cp "$MERGE_CLAUDE_MCP_SCRIPT" "$BIN_DIR/agentstack-merge-claude-mcp"
    mkdir -p "$BIN_DIR/lib"
    cp "$SCRIPT_DIR/lib/mcp_endpoint.py" "$BIN_DIR/lib/mcp_endpoint.py"
    cp "$SCRIPT_DIR/lib/wslconfig.py" "$BIN_DIR/lib/wslconfig.py"
    cp "$SCRIPT_DIR/lib/mail_required_features.json" "$BIN_DIR/lib/mail_required_features.json"
    cp "$SCRIPT_DIR/lib/mail_update_notice.py" "$BIN_DIR/lib/mail_update_notice.py"
    cp "$REPO_ROOT/bin/lib/mail_log_runner.py" "$BIN_DIR/lib/mail_log_runner.py"
    cp "$SCRIPT_DIR/lib/install_examples.py" "$BIN_DIR/lib/install_examples.py"
    cp "$REPO_ROOT/bin/lib/agentstack-launch.sh" "$BIN_DIR/lib/agentstack-launch.sh"
    cp "$REPO_ROOT/bin/lib/agentstack-register.sh" "$BIN_DIR/lib/agentstack-register.sh"
    cp "$REPO_ROOT/bin/lib/runtime_client.py" "$BIN_DIR/lib/runtime_client.py"
    cp "$RUNTIME_SCHEMA_SOURCE" "$BIN_DIR/lib/schema_contract.py"
    cp "$RUNTIME_FIXTURE_SOURCE" "$BIN_DIR/lib/global-server-s2a.json"
    local runtime_source
    for runtime_source in "${RUNTIME_CLIENT_CONTRACT_SOURCES[@]}"; do
      cp "$runtime_source" "$BIN_DIR/lib/$(basename "$runtime_source")"
    done
    for runtime_source in "${RUNTIME_PUBLIC_ENTRY_SOURCES[@]}"; do
      cp "$runtime_source" "$BIN_DIR/$(basename "$runtime_source")"
      chmod +x "$BIN_DIR/$(basename "$runtime_source")"
    done
    cp "$REPO_ROOT/bin/agentstack-runtime-client" "$BIN_DIR/agentstack-runtime-client"
    cp "$REPO_ROOT/bin/agentstack-protected-roots" "$BIN_DIR/agentstack-protected-roots"
    cp "$REPO_ROOT/bin/agentstack-scope-migrate" "$BIN_DIR/agentstack-scope-migrate"
    cp "$REPO_ROOT/bin/lib/scope_migrate.py" "$BIN_DIR/lib/scope_migrate.py"
    cp "$REPO_ROOT/bin/lib/sqlite_snapshot.py" "$BIN_DIR/lib/sqlite_snapshot.py"
    if [[ -f "$REPO_ROOT/bin/lib/scope_migrate_checks.py" ]]; then
      cp "$REPO_ROOT/bin/lib/scope_migrate_checks.py" "$BIN_DIR/lib/scope_migrate_checks.py"
    fi
    # apply/rollback publish the converted pair from the installed payload, so
    # the matching checkout-only modules ship beside the CLI. The recorded Mail
    # virtualenv supplies agentstack_mail and its dependencies.
    cp "$REPO_ROOT/bin/lib/scope_migrate_data.py" "$BIN_DIR/lib/scope_migrate_data.py"
    cp "$REPO_ROOT/bin/lib/scope_migrate_signals.py" "$BIN_DIR/lib/scope_migrate_signals.py"
    mkdir -p "$INSTALL_DIR/scripts/lib"
    cp "$REPO_ROOT/scripts/lib/scope_migrate_apply.py" "$INSTALL_DIR/scripts/lib/scope_migrate_apply.py"
    cp "$REPO_ROOT/bin/agentstack-cutover" "$BIN_DIR/agentstack-cutover"
    cp "$REPO_ROOT/bin/lib/cutover_wrapper.py" "$BIN_DIR/lib/cutover_wrapper.py"
    cp "$REPO_ROOT/scripts/lib/launchd_helpers.sh" "$BIN_DIR/lib/launchd_helpers.sh"
    mkdir -p "$BIN_DIR/lib/scope_namespace"
    cp "$REPO_ROOT/bin/lib/scope_namespace/__init__.py" "$BIN_DIR/lib/scope_namespace/__init__.py"
    cp "$REPO_ROOT/packages/agentstack_mail/src/agentstack_mail/namespace_plan.py" "$BIN_DIR/lib/scope_namespace/namespace_plan.py"
    cp "$REPO_ROOT/packages/agentstack_mail/src/agentstack_mail/utils.py" "$BIN_DIR/lib/scope_namespace/utils.py"
    chmod +x "$BIN_DIR/agentstack-scope-migrate" "$BIN_DIR/agentstack-cutover"
    cp "$REPO_ROOT/bin/lib/agentstack-scientists.sh" "$BIN_DIR/lib/agentstack-scientists.sh"
    rm -f "$BIN_DIR/lib/agentstack-managed-block.sh"
    cp "$REPO_ROOT/bin/agent-start" "$BIN_DIR/agent-start"
    cp "$REPO_ROOT/bin/agent-start-codex" "$BIN_DIR/agent-start-codex"
    cp "$REPO_ROOT/bin/agentstack-reregister" "$BIN_DIR/agentstack-reregister"
    cp "$REPO_ROOT/bin/agentstack-enroll" "$BIN_DIR/agentstack-enroll"
    # Keep the Python implementation beside the public launcher so its
    # __file__-relative defaults (agentstack-enroll, install root and hooks)
    # retain the same layout. The bash entry point loads env.sh and execs the
    # interpreter selected and version-checked by this installer; ambient PATH
    # never selects an older python3.
    cp "$REPO_ROOT/bin/agentstack-persistent" "$BIN_DIR/agentstack-persistent.py"
    cp "$SCRIPT_DIR/lib/agentstack-persistent-launcher.sh" "$BIN_DIR/agentstack-persistent"
    cp "$REPO_ROOT/bin/agentstack-persistent-deliver" "$BIN_DIR/agentstack-persistent-deliver"
    cp "$REPO_ROOT/bin/agentstack-preregister-child" "$BIN_DIR/agentstack-preregister-child"
    if [[ "$TIER" != "tier0" ]]; then
      cp "$REPO_ROOT/bin/agentstack-delegate-skill" "$BIN_DIR/agentstack-delegate-skill"
      chmod +x "$BIN_DIR/agentstack-delegate-skill"
    fi
    cp "$REPO_ROOT/bin/agentstack-await-reply" "$BIN_DIR/agentstack-await-reply"
    # Stickers for raw/direct agents, which may not read their own token file.
    cp "$REPO_ROOT/bin/agentstack-sticker" "$BIN_DIR/agentstack-sticker"
    # Phone access helper; it creates no launchd job until the person turns
    # Phone access on (in Settings or with `agentstack-mobile apply`).
    cp "$REPO_ROOT/bin/agentstack-mobile" "$BIN_DIR/agentstack-mobile"
    cp "$REPO_ROOT/bin/agentstack-codex-bootstrap" "$BIN_DIR/agentstack-codex-bootstrap"
    cp "$REPO_ROOT/bin/agentstack-resume" "$BIN_DIR/agentstack-resume"
    cp "$REPO_ROOT/bin/agentstack-purge-child-resume" "$BIN_DIR/agentstack-purge-child-resume"
    cp "$REPO_ROOT/bin/agentstack-codex-setup" "$BIN_DIR/agentstack-codex-setup"
    cp "$REPO_ROOT/bin/agentstack-claude-setup" "$BIN_DIR/agentstack-claude-setup"
    cp "$REPO_ROOT/bin/agentstack-mailctl" "$BIN_DIR/agentstack-mailctl"
    # Connects this computer's Mail to another computer (pair / join / status);
    # it runs the implementation inside the Mail environment.
    cp "$REPO_ROOT/bin/agentstack-peer-mail" "$BIN_DIR/agentstack-peer-mail"
    chmod +x "$BIN_DIR/agentstack-uninstall" "$BIN_DIR/agentstack-doctor" \
      "$BIN_DIR/agentstack-selftest" "$BIN_DIR/agentstack-merge-settings" \
      "$BIN_DIR/agentstack-merge-claude-mcp" \
      "$BIN_DIR/agent-start" "$BIN_DIR/agent-start-codex" "$BIN_DIR/agentstack-reregister" "$BIN_DIR/agentstack-enroll" \
      "$BIN_DIR/agentstack-persistent" "$BIN_DIR/agentstack-persistent-deliver" \
      "$BIN_DIR/agentstack-preregister-child" "$BIN_DIR/agentstack-await-reply" "$BIN_DIR/agentstack-sticker" "$BIN_DIR/agentstack-mobile" \
      "$BIN_DIR/agentstack-codex-bootstrap" "$BIN_DIR/agentstack-resume" "$BIN_DIR/agentstack-purge-child-resume" "$BIN_DIR/agentstack-codex-setup" "$BIN_DIR/agentstack-claude-setup" \
      "$BIN_DIR/agentstack-mailctl" "$BIN_DIR/agentstack-peer-mail" "$BIN_DIR/agentstack-protected-roots"
  fi
}

# A new machine cannot query Computer use until this private capability exists.
# create_layout leaves the install root at the ambient umask (often 0755), and
# the reader admits only owner-only directories. Prepare both, create the file
# once with the installed CLI, and never rewrite one the person already has.
prepare_operator_capability() {
  local capability="$RUNTIME_DIR/http-operator.json"
  local operator_cli="$BIN_DIR/agentstack-http-operator"
  local path detail
  plan "prepare operator capability $capability"
  if [[ "$DRY_RUN" == true ]]; then
    plan "chmod 700 the owned install root and runtime, and create the capability once when absent"
    return 0
  fi
  for path in "$INSTALL_DIR" "$RUNTIME_DIR"; do
    if [[ -d "$path" && ! -L "$path" && -O "$path" ]]; then
      chmod 700 "$path" 2>/dev/null || true
    fi
  done
  if [[ -e "$capability" || -L "$capability" ]]; then
    return 0
  fi
  if [[ ! -x "$operator_cli" ]]; then
    warn "operator capability not created: $operator_cli is not executable; create it later with: AGENTSTACK_HOME=\"$INSTALL_DIR\" \"$operator_cli\" configure"
    return 0
  fi
  if ! detail="$(AGENTSTACK_HOME="$INSTALL_DIR" "$operator_cli" configure 2>&1 >/dev/null)"; then
    detail="${detail%%$'\n'*}"
    warn "operator capability not created${detail:+: $detail}; create it later with: AGENTSTACK_HOME=\"$INSTALL_DIR\" \"$operator_cli\" configure"
  fi
}

symlink_points_to() {
  "$PYTHON_BIN" - "$1" "$2" <<'PY'
import os
import pathlib
import sys

link = pathlib.Path(sys.argv[1])
expected = pathlib.Path(sys.argv[2])
try:
    target = pathlib.Path(os.readlink(link))
    if not target.is_absolute():
        target = link.parent / target
    matches = target.resolve(strict=False) == expected.resolve(strict=False)
except (OSError, RuntimeError):
    raise SystemExit(1)
raise SystemExit(0 if matches else 1)
PY
}

install_skill_links_for() {
  local host="$1"
  local skills_dir="$2"
  if [[ "$TIER" == "tier0" ]]; then
    plan "skip $host skill links for --dashboard-only"
    return
  fi

  if [[ -e "$skills_dir" && ! -d "$skills_dir" ]]; then
    warn "$host skills path exists but is not a directory; leaving it untouched: $skills_dir"
    return
  fi
  plan "create $host standard skills directory $skills_dir"
  run mkdir -p "$skills_dir"

  local discovery_root="$SKILLS_DIR"
  if [[ "$DRY_RUN" == true ]]; then
    discovery_root="$REPO_ROOT/skills"
  fi
  local skill_file skill_name source_path link_path
  while IFS= read -r -d '' skill_file; do
    skill_name="$(basename "$(dirname "$skill_file")")"
    source_path="$SKILLS_DIR/$skill_name"
    link_path="$skills_dir/$skill_name"
    # Antigravity may deny read_file after resolving a link into the install root.
    if [[ "$host" == Antigravity ]]; then
      plan "copy $host skill $skill_name/SKILL.md into $link_path if absent or managed"
      run "$PYTHON_BIN" "$REPO_ROOT/bin/lib/bundled_skill_links.py" --copy "$INSTALL_DIR" "$link_path" "$source_path"
      continue
    fi

    if [[ -e "$link_path" || -L "$link_path" ]]; then
      if [[ -L "$link_path" ]] && symlink_points_to "$link_path" "$source_path"; then
        plan "reuse $host skill link $link_path -> $source_path"
      else
        warn "$host skill '$skill_name' already exists; leaving it untouched: $link_path"
      fi
      continue
    fi

    plan "link $host skill $link_path -> $source_path"
    run "$PYTHON_BIN" "$REPO_ROOT/bin/lib/bundled_skill_links.py" "$INSTALL_DIR" "$link_path" "$source_path"
  done < <(find "$discovery_root" -mindepth 2 -maxdepth 2 -name SKILL.md -type f -print0)
}

install_claude_skill_links() {
  install_skill_links_for "Claude" "$CLAUDE_SKILLS_DIR"
}

install_codex_skill_links() {
  install_skill_links_for "Codex" "$CODEX_SKILLS_DIR"
}

install_gemini_skill_links() {
  install_skill_links_for "Antigravity" "$GEMINI_SKILLS_DIR"
}

render_installed_templates() {
  if [[ "$TIER" != "tier0" ]]; then
    plan "render hook settings template token -> $HOOKS_DIR"
    if [[ "$DRY_RUN" != true ]]; then
      "$PYTHON_BIN" - "$HOOKS_DIR/settings.template.json" "$HOOKS_DIR" <<'PY'
import pathlib
import sys
path = pathlib.Path(sys.argv[1])
hooks_dir = sys.argv[2]
text = path.read_text(encoding="utf-8").replace("__AGENTSTACK_HOOKS_DIR__", hooks_dir)
tmp = path.with_suffix(path.suffix + ".tmp")
tmp.write_text(text, encoding="utf-8")
tmp.replace(path)
PY
    fi
  fi
}

confirm_safe_merge() {
  if [[ "$ASSUME_YES" == "1" ]]; then
    return 0
  fi
  if [[ ! -t 0 ]]; then
    warn "non-interactive shell; skipping Tier1 user-settings merge"
    return 1
  fi
  printf 'Apply this ORRERY Telemetry settings merge to %s? Type yes to continue: ' "$CLAUDE_SETTINGS" >&2
  local reply
  read -r reply
  [[ "$reply" == "yes" ]]
}

safe_merge_settings() {
  if [[ "$TIER" != "tier1" ]]; then
    return
  fi

  local template="$HOOKS_DIR/settings.template.json"
  if [[ "$DRY_RUN" == true ]]; then
    template="$REPO_ROOT/hooks/settings.template.json"
  fi
  local merge_args=(
    "$MERGE_SETTINGS_SCRIPT"
    --settings "$CLAUDE_SETTINGS"
    --template "$template"
    --hooks-dir "$HOOKS_DIR"
    --dashboard-dir "$DASHBOARD_DIR"
    --python-bin "$PYTHON_BIN"
    --bin-dir "$BIN_DIR"
    --skills-dir "$SKILLS_DIR"
    --claude-skills-dir "$CLAUDE_SKILLS_DIR"
    --backup-dir "$BACKUPS_DIR"
    --manifest "$MANIFEST"
    --existing-result "$SAFE_MERGE_RESULT_FILE"
    --installed-entries "$RUNTIME_DIR/settings-installed-entries.json"
  )

  say "Tier1 settings safe-merge dry-run: $CLAUDE_SETTINGS"
  if [[ "$DRY_RUN" == true ]]; then
    "$PYTHON_BIN" "${merge_args[@]}" --dry-run
    return
  fi

  "$PYTHON_BIN" "${merge_args[@]}" --dry-run
  if confirm_safe_merge; then
    "$PYTHON_BIN" "${merge_args[@]}" --result-json "$SAFE_MERGE_RESULT_FILE"
    if [[ "$ASSUME_YES" == "1" ]]; then
      say "assume-yes: applied Tier1 settings merge to $CLAUDE_SETTINGS"
    fi
  else
    say "Skipped Tier1 user-settings merge."
  fi
}

print_claude_mcp_registration_instructions() {
  local helper="$BIN_DIR/agentstack-merge-claude-mcp"
  warn "Claude Code cannot use /delegate until the fixed 'orrery-mail' MCP entry is registered."
  printf 'Preview and apply it manually:\n' >&2
  printf '  %q %q --dry-run --config %q --mcp-url %q --mail-env %q --backup-dir %q\n' \
    "$PYTHON_BIN" "$helper" "$CLAUDE_JSON" "$MCP_URL" "$MAIL_ENV" "$BACKUPS_DIR" >&2
  printf '  %q %q --config %q --mcp-url %q --mail-env %q --backup-dir %q --existing-result %q\n' \
    "$PYTHON_BIN" "$helper" "$CLAUDE_JSON" "$MCP_URL" "$MAIL_ENV" "$BACKUPS_DIR" \
    "$MCP_MERGE_RESULT_FILE" >&2
  if [[ -x "$BIN_DIR/agentstack-gemini-setup" ]]; then
    printf '  %q --mcp\n' "$BIN_DIR/agentstack-gemini-setup" >&2
  fi
}

print_gemini_mcp_registration_instructions() {
  local helper="$BIN_DIR/agentstack-gemini-setup"
  warn "Antigravity cannot use Mail until the fixed 'orrery-mail' MCP entry is registered."
  if [[ -x "$helper" ]]; then
    printf '  %q --mcp\n' "$helper" >&2
  else
    printf '  re-run scripts/install.sh, then: %q --mcp\n' "$helper" >&2
  fi
}

print_gemini_mcp_preview() {
  local setup="$BIN_DIR/agentstack-gemini-setup"
  [[ -x "$setup" ]] || setup="$REPO_ROOT/bin/agentstack-gemini-setup"
  if [[ -x "$setup" ]]; then
    AGENTSTACK_HOME="$INSTALL_DIR" AGENTSTACK_PYTHON="${PYTHON_BIN:-}" \
      "$setup" --print-entry >&2 || true
  fi
  if [[ -f "$GEMINI_HOOKS" ]]; then
    "$PYTHON_BIN" - "$GEMINI_HOOKS" >&2 <<'PY' || true
import json, pathlib, sys
try:
    data = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
except (OSError, ValueError):
    print("Gemini hooks groups: unreadable")
else:
    print("Gemini hooks groups: " + (", ".join(sorted(data)) if isinstance(data, dict) else "invalid"))
PY
  fi
}

confirm_mcp_merge() {
  local label="$1" target="$2" printer="$3" preview="${4:-}"
  if [[ "$ASSUME_YES" == "1" ]]; then
    return 0
  fi
  if [[ ! -t 0 ]]; then
    warn "non-interactive shell; skipping $label MCP user-config merge"
    "$printer"
    return 1
  fi
  [[ -z "$preview" ]] || "$preview" || true
  printf "Register the fixed 'orrery-mail' entry for %s? Type yes to continue: " \
    "$target" >&2
  local reply
  read -r reply
  [[ "$reply" == "yes" ]]
}

safe_merge_claude_mcp() {
  if [[ "$TIER" != "tier1" ]]; then
    return
  fi
  local merge_tool="$BIN_DIR/agentstack-merge-claude-mcp"
  if [[ "$DRY_RUN" == true ]]; then
    merge_tool="$MERGE_CLAUDE_MCP_SCRIPT"
  fi
  local merge_args=(
    "$merge_tool"
    --config "$CLAUDE_JSON"
    --mcp-url "$MCP_URL"
    --mail-env "$MAIL_ENV"
    --backup-dir "$BACKUPS_DIR"
    --existing-result "$MCP_MERGE_RESULT_FILE"
  )

  local merge_status
  merge_status="$("$PYTHON_BIN" "${merge_args[@]}" --check)"
  if [[ "$merge_status" == "configured" ]]; then
    say "Claude MCP already registered as orrery-mail in $CLAUDE_JSON"
    CLAUDE_MCP_ALREADY_CONFIGURED=true
    CLAUDE_MCP_APPROVED=true
    return
  fi
  say "Claude MCP user-config safe-merge dry-run: $CLAUDE_JSON"
  "$PYTHON_BIN" "${merge_args[@]}" --dry-run
  if [[ "$DRY_RUN" == true ]]; then
    CLAUDE_MCP_APPROVED=true
    return
  fi

  CLAUDE_MCP_ASKED=true
  local mcp_label="Claude" mcp_target="$CLAUDE_JSON" gemini_preview=""
  if [[ ! -x "$BIN_DIR/agentstack-gemini-setup" ]] || \
     ! AGENTSTACK_HOME="$INSTALL_DIR" AGENTSTACK_PYTHON="${PYTHON_BIN:-}" \
       "$BIN_DIR/agentstack-gemini-setup" --check-mcp >/dev/null 2>&1; then
    mcp_label="Claude and Gemini"
    mcp_target="$CLAUDE_JSON and $GEMINI_MCP_CONFIG"
    gemini_preview=print_gemini_mcp_preview
  fi
  if confirm_mcp_merge "$mcp_label" "$mcp_target" print_claude_mcp_registration_instructions "$gemini_preview"; then
    CLAUDE_MCP_APPROVED=true
    "$PYTHON_BIN" "${merge_args[@]}" --result-json "$MCP_MERGE_RESULT_FILE"
    if [[ "$ASSUME_YES" == "1" ]]; then
      say "assume-yes: registered orrery-mail in $CLAUDE_JSON"
    fi
  else
    say "Skipped Claude MCP user-config merge."
  fi
}

safe_merge_gemini_mcp() {
  if [[ "$TIER" != "tier1" ]]; then
    return
  fi
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" == "fresh" ]]; then
    return
  fi
  local configured=false approved=false
  if [[ -x "$BIN_DIR/agentstack-gemini-setup" ]] && \
     AGENTSTACK_HOME="$INSTALL_DIR" AGENTSTACK_PYTHON="${PYTHON_BIN:-}" \
       "$BIN_DIR/agentstack-gemini-setup" --check-mcp >/dev/null 2>&1; then
    configured=true
  fi
  if [[ "$DRY_RUN" == true ]]; then
    if [[ "$configured" == true ]]; then
      say "Gemini MCP already registered as orrery-mail in $GEMINI_MCP_CONFIG; would update it"
    else
      say "Gemini MCP: would ask with the Claude registration approval, or reuse that answer"
    fi
    return
  fi
  if [[ "$configured" == true ]]; then
    say "Gemini MCP already registered as orrery-mail in $GEMINI_MCP_CONFIG"
    AGENTSTACK_HOME="$INSTALL_DIR" AGENTSTACK_PYTHON="${PYTHON_BIN:-}" \
      "$BIN_DIR/agentstack-gemini-setup" --mcp || return
    return
  fi
  if [[ "$ASSUME_YES" == "1" ]]; then
    approved=true
  elif [[ "$CLAUDE_MCP_ALREADY_CONFIGURED" != true && "$CLAUDE_MCP_ASKED" == true ]]; then
    approved="$CLAUDE_MCP_APPROVED"
  elif confirm_mcp_merge "Gemini" "$GEMINI_MCP_CONFIG" print_gemini_mcp_registration_instructions print_gemini_mcp_preview; then
    approved=true
  fi
  if [[ "$approved" == true ]]; then
    AGENTSTACK_HOME="$INSTALL_DIR" AGENTSTACK_PYTHON="${PYTHON_BIN:-}" \
      "$BIN_DIR/agentstack-gemini-setup" --mcp || return
    if [[ "$ASSUME_YES" == "1" ]]; then
      say "assume-yes: registered orrery-mail in $GEMINI_MCP_CONFIG"
    fi
  else
    if [[ ! -t 0 ]]; then
      print_gemini_mcp_registration_instructions
    fi
    say "Skipped Gemini MCP user-config merge."
  fi
}

run_managed_setup() {
  local label="$1" script_name="$2" preview_flag="${3:---print}" apply_flag="${4:-}"
  local script_path setup_home
  local -a apply_args=()
  [[ -z "$apply_flag" ]] || apply_args+=("$apply_flag")
  if [[ "$DRY_RUN" == true ]]; then
    script_path="$REPO_ROOT/bin/$script_name"
    setup_home="$INSTALL_DIR"
  else
    script_path="$BIN_DIR/$script_name"
    setup_home="$INSTALL_DIR"
  fi

  if [[ "$DRY_RUN" == true || "$ASSUME_YES" == "1" || -t 0 ]]; then
    say "$label managed setup dry-run:"
    AGENTSTACK_HOME="$setup_home" AGENTSTACK_PYTHON="${PYTHON_BIN:-}" AGENTSTACK_TEMPLATE_HOME="$REPO_ROOT" AGENTSTACK_PROJECT_KEY="$PROJECT_KEY" "$script_path" "$preview_flag"
  fi
  if [[ "$DRY_RUN" == true ]]; then
    return
  fi

  # The engine owns the single consent prompt (including old shared sources); a
  # non-engine setup script prompts for its own block instead.
  if [[ "$ASSUME_YES" == "1" ]]; then
    AGENTSTACK_HOME="$INSTALL_DIR" AGENTSTACK_PYTHON="${PYTHON_BIN:-}" AGENTSTACK_PROJECT_KEY="$PROJECT_KEY" "$script_path" ${apply_args[@]+"${apply_args[@]}"} --assume-yes || [[ "$?" == 1 ]] || return
    say "assume-yes: applied $label managed setup"
  elif [[ -t 0 ]]; then
    AGENTSTACK_HOME="$INSTALL_DIR" AGENTSTACK_PYTHON="${PYTHON_BIN:-}" AGENTSTACK_PROJECT_KEY="$PROJECT_KEY" "$script_path" ${apply_args[@]+"${apply_args[@]}"} || [[ "$?" == 1 ]] || return
  else
    warn "non-interactive shell; skipping $label managed setup"
    say "Skipped $label managed setup."
  fi
}

safe_managed_doc_setups() {
  if [[ "$TIER" != "tier1" ]]; then
    return
  fi
  # User instructions also belong in the user HOME when working on this checkout.
  run_managed_setup "Codex AGENTS.md" "agentstack-codex-setup"
  run_managed_setup "Claude CLAUDE.md" "agentstack-claude-setup"
}

# The runtime is updated at this point, but the managed blocks in the user's
# AGENTS.md / CLAUDE.md change only when the managed setup was applied. Say
# which of them still differ from the installed templates, with the command
# that updates each, instead of a generic recommendation that reads as done.
# Same comparison as agentstack-doctor (the setup scripts' --check).
gemini_in_use() {
  command -v agy >/dev/null 2>&1 && return 0
  [[ -x "$BIN_DIR/agentstack-gemini-setup" ]] || return 1
  AGENTSTACK_HOME="$INSTALL_DIR" AGENTSTACK_PYTHON="${PYTHON_BIN:-}" \
    "$BIN_DIR/agentstack-gemini-setup" --check-mcp >/dev/null 2>&1
}

report_managed_instructions() {
  local label spec script check_flag out status all_current=true
  local -a lines=() pending_labels=() next_cmds=()
  local -a specs=(agentstack-codex-setup:--check agentstack-claude-setup:--check)
  if gemini_in_use; then
    specs+=(agentstack-gemini-setup:--check-instructions)
  fi
  for spec in "${specs[@]}"; do
    script="${spec%%:*}"
    check_flag="${spec#*:}"
    status=0
    out="$(AGENTSTACK_HOME="$INSTALL_DIR" AGENTSTACK_PROJECT_KEY="$PROJECT_KEY" \
      "$BIN_DIR/$script" "$check_flag" 2>&1)" || status=$?
    if [[ "$status" -ne 0 ]]; then
      all_current=false
      local cmd="" setup_label="" extra_arg=""
      printf -v cmd 'AGENTSTACK_HOME=%q' "$INSTALL_DIR"
      if [[ -n "${PROJECT_KEY:-}" ]]; then
        printf -v cmd '%s AGENTSTACK_PROJECT_KEY=%q' "$cmd" "$PROJECT_KEY"
      fi
      case "$script" in
        agentstack-codex-setup) setup_label="Codex" ;;
        agentstack-claude-setup) setup_label="Claude" ;;
        agentstack-gemini-setup) setup_label="Gemini"; extra_arg=" --instructions-only" ;;
        *) setup_label="$script" ;;
      esac
      printf -v cmd 'env %s %q%s' "$cmd" "$BIN_DIR/$script" "$extra_arg"
      pending_labels+=("$setup_label")
      next_cmds+=("$cmd")
    fi
    while IFS= read -r label; do
      [[ -n "$label" ]] && lines+=("$label")
    done <<MANAGED_CHECK
$out
MANAGED_CHECK
  done
  if [[ "$all_current" == true ]]; then
    local current="Codex AGENTS.md and Claude CLAUDE.md"
    if gemini_in_use; then current+=" and Gemini AGENTS.md"; fi
    say "Managed instructions: current ($current match the installed templates)"
    return 0
  fi
  local pending_joined="" item cmd
  for item in "${pending_labels[@]}"; do
    pending_joined+="${pending_joined:+, }$item"
  done
  say "Runtime updated; managed instructions differ. Agents started now still read the old block:"
  for label in ${lines[@]+"${lines[@]}"}; do
    say "  $label"
  done
  say "Pending instruction updates ($pending_joined; dsh and Hermes update automatically at launch). Next 1-line command per harness (or inspect with --plan --json then --apply --plan-id <id>):"
  for cmd in "${next_cmds[@]}"; do
    say "  $cmd"
  done
  say "Without a terminal (an agent or a script), run each harness's setup as: <setup> --plan --json, then <setup> --apply --assume-yes --plan-id <plan_id>. The setup is in $BIN_DIR; --assume-yes approves only that managed block."
}

write_env_file() {
  plan "write $ENV_FILE (mode 600, token-free)"
  if [[ "$DRY_RUN" == true ]]; then
    return
  fi
  local fresh_env='{}'
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" == fresh ]]; then fresh_env="$(fresh_environment_json)"; fi
  umask 077
  AGENTSTACK_INSTALL_EXTRA_PROTECTED_ROOTS="${EXTRA_PROTECTED_ROOTS-}" \
  AGENTSTACK_INSTALL_LEGACY_PROTECTED_ROOTS="${LEGACY_PROTECTED_ROOTS-}" \
  AGENTSTACK_INSTALL_PRESERVE_LEGACY_PROTECTED_ROOTS="${PRESERVE_LEGACY_PROTECTED_ROOTS:-false}" \
  AGENTSTACK_INSTALL_FRESH_ENV="$fresh_env" \
  AGENTSTACK_INSTALL_CODEX_DEFAULT_MODEL="${CODEX_DEFAULT_MODEL_SETTING:-}" \
  AGENTSTACK_INSTALL_CODEX_DEFAULT_EFFORT="${CODEX_DEFAULT_EFFORT_SETTING:-}" \
  AGENTSTACK_INSTALL_GEMINI_MODEL="${GEMINI_MODEL_SETTING:-}" \
  AGENTSTACK_INSTALL_GEMINI_EFFORT="${GEMINI_EFFORT_SETTING:-}" \
  AGENTSTACK_INSTALL_DASHBOARD_ORIGINS="${DASHBOARD_ALLOWED_ORIGINS_SETTING:-}" \
  "$PYTHON_BIN" - "$ENV_FILE" "$PYTHON_BIN" <<PY
import os
import pathlib
import shlex
import sys
import tempfile

path = pathlib.Path(sys.argv[1])
values = {
    "AGENTSTACK_PORT": "$PORT",
    "AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS": os.environ.get("AGENTSTACK_INSTALL_DASHBOARD_ORIGINS", ""),
    "AGENTSTACK_LABEL_PREFIX": "$LABEL_PREFIX",
    # An install that chose its own label prefix gets its own mail service
    # label too. Otherwise agentstack-mailctl falls back to the built-in
    # default, and a scoped install acts on whatever job already owns that name.
    "AGENTSTACK_MAIL_LAUNCHD_LABEL": "$MAIL_LAUNCHD_LABEL_SETTING",
    "AGENTSTACK_MAIL_DB": "$MAIL_DB",
    "AGENTSTACK_MAIL_ENV": "$MAIL_ENV",
    "AGENTSTACK_MAIL_HOME": "$MAIL_HOME",
    "AGENTSTACK_SIGNALS_DIR": "$SIGNALS_DIR",
    "AGENTSTACK_MCP_URL": "$MCP_URL",
    "AGENTSTACK_CLAUDE_JSON": "$CLAUDE_JSON",
    "AGENTSTACK_TERMINAL": "$TERMINAL",
    "AGENTSTACK_AUTO_OPEN_CHILD": "$AUTO_OPEN_CHILD_SETTING",
    "AGENTSTACK_PROJECT_KEY": "$PROJECT_KEY",
    "AGENTSTACK_EXTRA_PROTECTED_ROOTS": os.environ["AGENTSTACK_INSTALL_EXTRA_PROTECTED_ROOTS"],
    "AGENTSTACK_DELIVERABLE_ROOTS": "$DELIVERABLE_ROOTS",
    "AGENTSTACK_LANG": "$LANG_SETTING",
    "AGENTSTACK_MURMUR": "$MURMUR_SETTING",
    "AGENTSTACK_SPAWN_DIRS": "$SPAWN_DIRS_SETTING",
    "AGENTSTACK_SPAWN_ROOTS": "$SPAWN_ROOTS_SETTING",
    "AGENTSTACK_WORKTREE_ROOT": "$WORKTREE_ROOT_SETTING",
    "AGENTSTACK_CODEX_SANDBOX": "$CODEX_SANDBOX_SETTING",
    "AGENTSTACK_CHILD_SANDBOX": "$CHILD_SANDBOX_SETTING",
    "AGENTSTACK_DSH_APPROVAL_MODE": "$DSH_APPROVAL_MODE_SETTING",
    "AGENTSTACK_GEMINI_STANDALONE_SANDBOX": "${GEMINI_STANDALONE_SANDBOX_SETTING:-}",
    "AGENTSTACK_CODEX_CHILD_APPROVAL": "$CODEX_CHILD_APPROVAL_SETTING",
    "AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY": "$CODEX_CHILD_CONFIG_OVERLAY_SETTING",
    "AGENTSTACK_CODEX_NETWORK": "$CODEX_NETWORK_SETTING",
    "AGENTSTACK_CHILD_DEFAULT_TOOLS": "$CHILD_DEFAULT_TOOLS_SETTING",
    "AGENTSTACK_CODEX_ADD_DIRS": "$CODEX_ADD_DIRS_SETTING",
    "AGENTSTACK_CHILD_RESUME_RETENTION_DAYS": "$CHILD_RESUME_RETENTION_DAYS_SETTING",
    "AGENTSTACK_CODEX_BIN": "$CODEX_BIN_SETTING",
    "AGENTSTACK_WSL_ANCHOR": "$WSL_ANCHOR_SETTING",
    "AGENTSTACK_PORTRAITS_DIR": "$PORTRAITS_DIR_SETTING",
    "AGENTSTACK_CUSTOM_PORTRAITS": "$CUSTOM_PORTRAITS_SETTING",
    "AGENTSTACK_CLAUDE_MODELS": os.environ.get("AGENTSTACK_CLAUDE_MODELS", ""),
    "AGENTSTACK_CODEX_MODELS": "$CODEX_MODELS_SETTING",
    "AGENTSTACK_CODEX_DEFAULT_MODEL": os.environ["AGENTSTACK_INSTALL_CODEX_DEFAULT_MODEL"],
    "AGENTSTACK_CODEX_DEFAULT_EFFORT": os.environ["AGENTSTACK_INSTALL_CODEX_DEFAULT_EFFORT"],
    "AGENTSTACK_GEMINI_MODEL": os.environ["AGENTSTACK_INSTALL_GEMINI_MODEL"],
    "AGENTSTACK_GEMINI_EFFORT": os.environ["AGENTSTACK_INSTALL_GEMINI_EFFORT"],
    "AGENTSTACK_DSH_NODE": "$DSH_NODE",
    "AGENTSTACK_MANAGED_SPAWN_CONFIG": "$MANAGED_SPAWN_CONFIG_SETTING",
    "AGENTSTACK_HOOKS_DIR": "$HOOKS_DIR",
    "AGENTSTACK_SKILLS_DIR": "$SKILLS_DIR",
    "AGENTSTACK_RUNTIME_DIR": "$RUNTIME_DIR",
    "AGENTSTACK_MAIL_ENROLL_BIN": "$NATIVE_MAIL_ENROLL_BIN",
    "AGENTSTACK_MAIL_MANAGEMENT_SOCKET": "$NATIVE_MAIL_MANAGEMENT_SOCKET",
    "AGENTSTACK_PERSISTENT_PROFILES_DIR": "$PERSISTENT_PROFILES_DIR",
    "AGENTSTACK_MANAGED_AGENTS_FILE": "$MANAGED_AGENTS_FILE",
    "AGENTSTACK_DASHBOARD_LOG": "$DASHBOARD_LOG",
    "AGENTSTACK_DASHBOARD_LOG_MAX_BYTES": "$DASHBOARD_LOG_MAX_BYTES",
    "AGENTSTACK_DASHBOARD_LOG_BACKUPS": "$DASHBOARD_LOG_BACKUPS",
    "AGENTSTACK_DASHBOARD_RESTART_DELAY": "$DASHBOARD_RESTART_DELAY",
    "AGENTSTACK_VAULT": "$VAULT_SETTING",
    "AGENTSTACK_PYTHON": sys.argv[2],
    "AGENTSTACK_RUNTIME_MODE": "${AGENTSTACK_RUNTIME_MODE:-legacy}",
    "AGENTSTACK_GLOBAL_SERVER_CONFIG": "${AGENTSTACK_GLOBAL_SERVER_CONFIG:-}",
    "AGENTSTACK_PATH": "$PATH_VALUE",
    # Record chosen values; the next install also preserves saved nondefaults
    # even when their names are absent from this list.
    "AGENTSTACK_CHOSEN_SETTINGS": "$CHOSEN_SETTINGS",
}
# dsh has no installer default: keep the key out of env.sh unless this machine
# chose a mode, so an unset value stays unset for the product default.
if not values["AGENTSTACK_DSH_APPROVAL_MODE"]:
    values.pop("AGENTSTACK_DSH_APPROVAL_MODE")
values.update({
    "AGENTSTACK_MAIL_DIR": "$NATIVE_MAIL_SERVICE_ROOT",
    "AGENTSTACK_MAIL_STATE_ROOT": "$NATIVE_MAIL_STATE_ROOT",
    "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "$MAIL_HTTP_BEARER_MODE",
})
for key in """$MAIL_ENV_OVERRIDE_KEYS""".split():
    if os.environ.get(key):
        values[key] = os.environ[key]
if os.environ["AGENTSTACK_INSTALL_PRESERVE_LEGACY_PROTECTED_ROOTS"] == "true":
    values.update({"AGENTSTACK_PROTECTED_ROOTS": os.environ["AGENTSTACK_INSTALL_LEGACY_PROTECTED_ROOTS"]})
if values['AGENTSTACK_RUNTIME_MODE']=='fresh':
    values.update(__import__('json').loads(os.environ['AGENTSTACK_INSTALL_FRESH_ENV']))
    values['AGENTSTACK_MAIL_RUNNER'] = "$NATIVE_MAIL_RUNNER"
lines = ["# Generated by ORRERY Telemetry install.sh", "# Do not put secrets in this file.", ""]
for key, value in values.items():
    lines.append(f"export {key}={shlex.quote(value)}")
fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write("\\n".join(lines) + "\\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
PY
}

stop_new_agent_mail() {
  if [[ -n "${NATIVE_MAIL_ENV:-}" && -n "${NATIVE_MAIL_RUNNER:-}" && -x "${BIN_DIR:-}/agentstack-mailctl" ]]; then
    native_mailctl "$NATIVE_MAIL_ENV" "$NATIVE_MAIL_RUNNER" stop || return $?
    return 0
  fi
  if [[ -n "${NATIVE_MAIL_SERVICE_ROOT:-}" && -f "${BIN_DIR:-}/lib/mail_log_runner.py" ]]; then
    local cleanup_args=(--cleanup --service-root "$NATIVE_MAIL_SERVICE_ROOT")
    [[ -z "${NATIVE_MAIL_RUNNER:-}" ]] || cleanup_args+=(--runner "$NATIVE_MAIL_RUNNER")
    [[ "$(uname -s)" == "Darwin" ]] && command -v launchctl >/dev/null 2>&1 || cleanup_args+=(--include-service)
    "$PYTHON_BIN" "$BIN_DIR/lib/mail_log_runner.py" "${cleanup_args[@]}" || return $?
  fi
  rm -f "$AGENT_MAIL_PIDFILE"
}

native_mail_service_binaries_ready() {
  local venv="${1:-$NATIVE_MAIL_VENV}"
  [[ -x "$venv/bin/agentstack-mail" && \
     -x "$venv/bin/agentstack-mail-service" && \
     -x "$venv/bin/agentstack-mail-migrate" ]]
}

native_mail_binaries_ready() {
  native_mail_service_binaries_ready "$NATIVE_MAIL_VENV" && \
    [[ -x "$NATIVE_MAIL_VENV/bin/agentstack-enroll" ]]
}

ensure_native_mail_candidate() {
  if native_mail_binaries_ready; then
    plan "reuse immutable ORRERY Mail candidate venv $NATIVE_MAIL_VENV"
    return
  fi
  if [[ -e "$NATIVE_MAIL_VENV" ]]; then
    die "ORRERY Mail candidate venv exists but is incomplete: $NATIVE_MAIL_VENV"
  fi
  if [[ -n "$NATIVE_MAIL_VENV_EXPLICIT" ]]; then
    die "AGENTSTACK_MAIL_SERVICE_VENV does not contain the required ORRERY Mail executables: $NATIVE_MAIL_VENV"
  fi
  plan "create immutable ORRERY Mail candidate venv $NATIVE_MAIL_VENV"
  plan "install bundled ORRERY Mail package from $NATIVE_MAIL_PACKAGE_SOURCE"
  if [[ "$DRY_RUN" == true ]]; then
    return
  fi
  if [[ "$NATIVE_MAIL_PACKAGE_SOURCE" == "$REPO_ROOT/packages/agentstack_mail" ]] && \
     git -C "$REPO_ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    local dirty_package
    dirty_package="$(git -C "$REPO_ROOT" status --porcelain --untracked-files=all -- packages/agentstack_mail)"
    [[ -z "$dirty_package" ]] || \
      die "bundled ORRERY Mail package is dirty; build a candidate from an exact clean commit"
  fi
  local uv_bin
  find_uv || die "uv is required to install ORRERY Mail"
  uv_bin="$UV_BIN"
  mkdir -p "$(dirname "$NATIVE_MAIL_VENV")"
  if ! "$uv_bin" venv --python "$PYTHON_BIN" "$NATIVE_MAIL_VENV"; then
    die "failed to create ORRERY Mail candidate venv: $NATIVE_MAIL_VENV"
  fi
  if ! "$uv_bin" pip install --python "$NATIVE_MAIL_VENV/bin/python" \
    "$NATIVE_MAIL_PACKAGE_SOURCE"; then
    die "failed to install bundled ORRERY Mail into $NATIVE_MAIL_VENV"
  fi
  native_mail_binaries_ready || \
    die "ORRERY Mail installation completed without the required executables"
  if [[ "$NATIVE_MAIL_PACKAGE_SOURCE" == "$REPO_ROOT/packages/agentstack_mail" ]]; then
    # Record how this venv was built, at build time.  A later render may reuse
    # the venv with different arguments; the venv's own provenance, not the
    # current CLI flags, decides whether it is a managed checkout build.
    "$PYTHON_BIN" - "$NATIVE_MAIL_VENV/.orrery-venv-origin.json" \
      "$NATIVE_MAIL_SOURCE_ID" "$NATIVE_MAIL_PACKAGE_SOURCE" <<'PY'
import json
import pathlib
import sys

target = pathlib.Path(sys.argv[1])
payload = {
    "kind": "orrery-mail-venv-origin-v1",
    "managed_checkout_build": True,
    "source_id": sys.argv[2],
    "package_source": sys.argv[3],
}
temporary = target.with_name(target.name + ".tmp")
temporary.write_text(
    json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n",
    encoding="utf-8",
)
temporary.chmod(0o600)
temporary.replace(target)
PY
  fi
}

write_native_mail_env() {
  local parts host port path mail_env_dir
  parts="$(mcp_local_server_parts)" || \
    die "ORRERY Mail requires a local HTTP endpoint: $MCP_URL"
  IFS='|' read -r host port path <<< "$parts"
  plan "render namespaced ORRERY Mail service env $NATIVE_MAIL_ENV"
  if [[ "$DRY_RUN" == true ]]; then
    return
  fi
  umask 077
  mkdir -p "$(dirname "$NATIVE_MAIL_ENV")" "$NATIVE_MAIL_SERVICE_ROOT/runtime"
  mail_env_dir="$(dirname "$NATIVE_MAIL_ENV")"
  if [[ ! -d "$mail_env_dir" || -L "$mail_env_dir" || ! -O "$mail_env_dir" ]]; then
    die "refusing to use an unsafe Mail service directory: $mail_env_dir"
  fi
  chmod 700 "$mail_env_dir"
  if [[ -n "${MAIL_DB:-}" && -n "${NATIVE_MAIL_STATE_ROOT:-}" && \
        -f "$MAIL_DB" && -d "$NATIVE_MAIL_STATE_ROOT/archive" && \
        -n "${SIGNALS_DIR:-}" && ! -d "$SIGNALS_DIR" ]]; then
    # Existing state root: create the signal tree privately before the service
    # restarts. A first install has no state root yet, and creating `signals`
    # early would make initialize_native_mail_state reject it as partial.
    (umask 077 && mkdir -p "$SIGNALS_DIR")
    if [[ ! -d "$SIGNALS_DIR" || -L "$SIGNALS_DIR" || ! -O "$SIGNALS_DIR" ]]; then
      die "refusing to use an unsafe signals directory: $SIGNALS_DIR"
    fi
    chmod 700 "$SIGNALS_DIR"
  fi
  emit_native_mail_env "$NATIVE_MAIL_ENV" "$host" "$port" "$path" \
    "$NATIVE_MAIL_STATE_ROOT" "$NATIVE_MAIL_MANAGEMENT_SOCKET"
}

# One service env. The production render and the scratch env --update-mail
# verifies a candidate with come from this single definition, so a setting
# added here cannot be missed by the scratch copy and leave it pointing at a
# live location.
emit_native_mail_env() {
  "$PYTHON_BIN" - "$@" <<'PY'
import pathlib
import sys

target = pathlib.Path(sys.argv[1])
host, port, path, raw_root, management_socket = sys.argv[2:]
root = pathlib.Path(raw_root)
values = {
    "AGENTSTACK_MAIL_HTTP_HOST": host,
    "AGENTSTACK_MAIL_HTTP_PORT": port,
    "AGENTSTACK_MAIL_HTTP_PATH": path,
    "AGENTSTACK_MAIL_HTTP_PATH_ALIASES": "/mcp,/api",
    "AGENTSTACK_MAIL_DATABASE_URL": f"sqlite+aiosqlite:///{root / 'storage.sqlite3'}",
    "AGENTSTACK_MAIL_STORAGE_ROOT": str(root / "archive"),
    "AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED": "true",
    "AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR": str(root / "signals"),
    "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE": "passthrough",
    "AGENTSTACK_MAIL_MANAGEMENT_SOCKET": management_socket,
    "AGENTSTACK_MAIL_LOG_RICH_ENABLED": "false",
    "AGENTSTACK_MAIL_TOOLS_LOG_ENABLED": "false",
}
payload = "\n".join(f"{key}={value}" for key, value in values.items()) + "\n"
if target.exists() and target.read_text(encoding="utf-8") != payload:
    raise SystemExit(f"refusing to rewrite immutable service env: {target}")
target.write_text(payload, encoding="utf-8")
target.chmod(0o600)
PY
}

write_enrollment_connection_profile() {
  local profile="$CONNECTIONS_DIR/local.json"
  if [[ "$NATIVE_MAIL_ENROLL_AVAILABLE" != true ]]; then
    plan "leave local operator enrollment connection profile unchanged (enrollment unavailable)"
    return
  fi
  if [[ "$DRY_RUN" != true && "${AGENTSTACK_RUNTIME_MODE:-legacy}" != fresh ]]; then
    verify_native_mail_scope_consistency
  fi
  plan "write local operator enrollment connection profile $profile"
  if [[ "$DRY_RUN" == true ]]; then
    return
  fi
  umask 077
  "$PYTHON_BIN" - "$profile" "$NATIVE_MAIL_MANAGEMENT_SOCKET" "$RUNTIME_DIR" \
    "$MCP_URL" "$MAIL_ENV" "$MAIL_HTTP_BEARER_MODE" <<'PY'
import json
import os
import pathlib
import sys
import uuid

target = pathlib.Path(sys.argv[1])
profile = {
    "kind": "orrery-mail-connection-v1",
    "management_socket": sys.argv[2],
    "runtime_dir": sys.argv[3],
    "mcp_url": sys.argv[4],
    "mail_env": sys.argv[5],
    "http_bearer_mode": sys.argv[6],
}
if target.exists():
    existing = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(existing, dict) or existing.get("kind") != profile["kind"]:
        raise SystemExit(f"refusing to replace invalid enrollment connection profile: {target}")
    pinned = existing.get("expected_server_instance_id")
    if pinned is not None:
        if not isinstance(pinned, str) or not pinned:
            raise SystemExit(f"refusing to replace invalid enrollment authority pin: {target}")
        profile["expected_server_instance_id"] = pinned
    mode = existing.get("scope_mode", "project")
    if mode == "instance":
        for name in ("scope_mode", "canonical_project_key", "legacy_project_keys", "legacy_deliverable_roots"):
            if name in existing:
                profile[name] = existing[name]
    elif mode != "project":
        raise SystemExit(f"refusing to replace an unknown Mail scope: {target}")
payload = (
    json.dumps(
        profile,
        sort_keys=True,
        separators=(",", ":"),
    )
    + "\n"
).encode()
target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
target.parent.chmod(0o700)
temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.pending")
descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(descriptor, "wb") as handle:
    handle.write(payload)
    handle.flush()
    os.fsync(handle.fileno())
os.replace(temporary, target)
target.chmod(0o600)
PY
}

initialize_native_mail_state() {
  if [[ -f "$MAIL_DB" && -d "$NATIVE_MAIL_STATE_ROOT/archive" ]]; then
    if [[ "$DRY_RUN" != true && -n "${SIGNALS_DIR:-}" && ! -d "$SIGNALS_DIR" ]]; then
      (umask 077 && mkdir -p "$SIGNALS_DIR")
      if [[ ! -d "$SIGNALS_DIR" || -L "$SIGNALS_DIR" || ! -O "$SIGNALS_DIR" ]]; then
        die "refusing to use an unsafe signals directory: $SIGNALS_DIR"
      fi
      chmod 700 "$SIGNALS_DIR"
    fi
    return
  fi
  [[ ! -e "$NATIVE_MAIL_STATE_ROOT" ]] || \
    die "ORRERY Mail state root is partial; refusing initialization: $NATIVE_MAIL_STATE_ROOT"
  plan "initialize empty ORRERY Mail state at $NATIVE_MAIL_STATE_ROOT"
  if [[ "$DRY_RUN" == true ]]; then
    return
  fi
  local bootstrap_pid attempts=0
  AGENTSTACK_MAIL_ENV_FILE="$NATIVE_MAIL_ENV" \
    "$PYTHON_BIN" "$BIN_DIR/lib/mail_log_runner.py" "$NATIVE_MAIL_LOG" \
    "$NATIVE_MAIL_VENV/bin/agentstack-mail" &
  bootstrap_pid=$!
  while ! mcp_endpoint_listening && [[ "$attempts" -lt 150 ]]; do
    kill -0 "$bootstrap_pid" 2>/dev/null || mcp_endpoint_listening || break
    sleep 0.2
    attempts=$((attempts + 1))
  done
  if ! mcp_endpoint_listening; then
    kill "$bootstrap_pid" 2>/dev/null || true
    wait "$bootstrap_pid" 2>/dev/null || true
    die "ORRERY Mail bootstrap did not become reachable; inspect $NATIVE_MAIL_LOG"
  fi
  probe_agent_mail_database_url >/dev/null || {
    kill "$bootstrap_pid" 2>/dev/null || true
    wait "$bootstrap_pid" 2>/dev/null || true
    die "ORRERY Mail bootstrap did not return health"
  }
  kill "$bootstrap_pid" 2>/dev/null || true
  wait "$bootstrap_pid" 2>/dev/null || true
  [[ -f "$MAIL_DB" && -d "$NATIVE_MAIL_STATE_ROOT/archive" ]] || \
    die "ORRERY Mail bootstrap did not create its canonical database/archive"
  if [[ -n "${SIGNALS_DIR:-}" && ! -d "$SIGNALS_DIR" ]]; then
    (umask 077 && mkdir -p "$SIGNALS_DIR")
    if [[ ! -d "$SIGNALS_DIR" || -L "$SIGNALS_DIR" || ! -O "$SIGNALS_DIR" ]]; then
      die "refusing to use an unsafe signals directory: $SIGNALS_DIR"
    fi
    chmod 700 "$SIGNALS_DIR"
  fi
}

# A database this run just bootstrapped starts in instance scope. The helper
# leaves project-scope installations alone: an existing install record, an
# update run, or a project connection profile keeps everything unchanged. It
# runs while Mail is stopped, after the empty schema exists and before the
# service starts, so an interrupted initialization resumes on the next run.
initialize_fresh_instance_scope() {
  local args=(
    --home "$INSTALL_DIR"
    --mail-db "$MAIL_DB"
    --project-key "$PROJECT_KEY"
    --extra-protected-roots "${EXTRA_PROTECTED_ROOTS-}"
    --mcp-url "$MCP_URL"
    --mail-env "$MAIL_ENV"
    --management-socket "$NATIVE_MAIL_MANAGEMENT_SOCKET"
    --runtime-dir "$RUNTIME_DIR"
    --http-bearer-mode "$MAIL_HTTP_BEARER_MODE"
  )
  [[ "$UPDATE_MAIL" != true ]] || args+=(--update-mail)
  [[ "$DRY_RUN" != true ]] || args+=(--dry-run)
  "$PYTHON_BIN" "$SCRIPT_DIR/lib/fresh_instance_scope.py" "${args[@]}" || \
    die "refusing to start ORRERY Mail: the fresh instance scope could not be initialized"
}

# Every profile write must first prove that an existing instance database and
# its local state still agree. The helper inspects a copy, so this check cannot
# change the database or its sidecars. It exits zero for project scope, where
# the installer preserves the current connection profile.
verify_native_mail_scope_consistency() {
  "$PYTHON_BIN" "$SCRIPT_DIR/lib/fresh_instance_scope.py" \
    --home "$INSTALL_DIR" --mail-db "$MAIL_DB" --verify-only || \
    die "refusing to rewrite the Mail connection profile: the instance database and local profile disagree"
}

# An existing instance profile is authoritative for the project-key spelling.
# Reinstalling through a symlink (or its target) must not leave env.sh and the
# database disagreeing about the same physical directory.
align_project_key_with_instance_descriptor() {
  local aligned
  if ! aligned="$("$PYTHON_BIN" "$SCRIPT_DIR/lib/fresh_instance_scope.py" \
      --home "$INSTALL_DIR" --mail-db "$MAIL_DB" \
      --project-key "$PROJECT_KEY" --align-project-key)"; then
    die "refusing to use a project key outside the active Mail instance: $PROJECT_KEY"
  fi
  if [[ "$aligned" != "$PROJECT_KEY" ]]; then
    say "aligned project key with the existing instance descriptor: $aligned"
    PROJECT_KEY="$aligned"
  fi
}

write_fresh_mail_runner() {
  local mail_env_dir
  plan "render prepared fresh Mail runner $NATIVE_MAIL_RUNNER"
  [[ "$DRY_RUN" != true ]] || return
  umask 077
  mkdir -p "$(dirname "$NATIVE_MAIL_ENV")" "$NATIVE_MAIL_SERVICE_ROOT/runtime"
  mail_env_dir="$(dirname "$NATIVE_MAIL_ENV")"
  if [[ ! -d "$mail_env_dir" || -L "$mail_env_dir" || ! -O "$mail_env_dir" ]]; then
    die "refusing to use an unsafe Mail service directory: $mail_env_dir"
  fi
  chmod 700 "$mail_env_dir"
  if [[ -n "${MAIL_DB:-}" && -n "${NATIVE_MAIL_STATE_ROOT:-}" && \
        -f "$MAIL_DB" && -d "$NATIVE_MAIL_STATE_ROOT/archive" && \
        -n "${SIGNALS_DIR:-}" && ! -d "$SIGNALS_DIR" ]]; then
    # Existing state root: create the signal tree privately before the service
    # restarts. A first install has no state root yet, and creating `signals`
    # early would make initialize_native_mail_state reject it as partial.
    (umask 077 && mkdir -p "$SIGNALS_DIR")
    if [[ ! -d "$SIGNALS_DIR" || -L "$SIGNALS_DIR" || ! -O "$SIGNALS_DIR" ]]; then
      die "refusing to use an unsafe signals directory: $SIGNALS_DIR"
    fi
    chmod 700 "$SIGNALS_DIR"
  fi
  "$PYTHON_BIN" - "$NATIVE_MAIL_ENV" "$AGENTSTACK_FRESH_SERVER_CONFIG" "$ORRERY_FRESH_MAIL_INSTANCE_ID" <<'PY'
from pathlib import Path
import sys
path=Path(sys.argv[1])
payload='AGENTSTACK_RUNTIME_MODE=fresh\nAGENTSTACK_FRESH_SERVER_CONFIG='+sys.argv[2]+'\nORRERY_FRESH_MAIL_INSTANCE_ID='+sys.argv[3]+'\n'
payload+='AGENTSTACK_MAIL_LOG_RICH_ENABLED=false\nAGENTSTACK_MAIL_TOOLS_LOG_ENABLED=false\n'
if '\n' in sys.argv[2] or '\r' in sys.argv[2]:raise SystemExit('FRESH_SERVICE_CONFIG_INVALID')
if path.exists() and path.read_text()!=payload:raise SystemExit('FRESH_SERVICE_RENDER_CONFLICT')
path.write_text(payload);path.chmod(0o600)
PY
  render_native_mail_runner
}

render_native_mail_runner() {
  local managed_checkout_build=false
  if [[ -z "${NATIVE_MAIL_VENV_EXPLICIT:-}" &&
        -n "${NATIVE_MAIL_SERVICE_ROOT:-}" &&
        "${NATIVE_MAIL_VENV:-}" == "$NATIVE_MAIL_SERVICE_ROOT"/candidates/* &&
        "${NATIVE_MAIL_PACKAGE_SOURCE:-}" == "${REPO_ROOT:-}/packages/agentstack_mail" &&
        -f "$NATIVE_MAIL_VENV/.orrery-venv-origin.json" ]] &&
     grep -Fq '"managed_checkout_build":true' "$NATIVE_MAIL_VENV/.orrery-venv-origin.json"; then
    managed_checkout_build=true
  fi
  "$PYTHON_BIN" - "$NATIVE_MAIL_RUNNER" \
    "$NATIVE_MAIL_VENV/bin/agentstack-mail-service" \
    "$NATIVE_MAIL_VENV/bin/agentstack-mail" "$NATIVE_MAIL_ENV" \
    "$NATIVE_MAIL_STATE_ROOT" "$NATIVE_MAIL_SOURCE_ID" "$NATIVE_MAIL_VENV" \
    "$MCP_URL" "$NATIVE_MAIL_ENROLL_BIN" "$NATIVE_MAIL_DEPLOYMENT" "$BIN_DIR/lib/runtime_client.py" "$PYTHON_BIN" "${AGENTSTACK_RUNTIME_MODE:-legacy}" \
    "${AGENTSTACK_FRESH_SERVER_CONFIG:-}" "${ORRERY_FRESH_MAIL_INSTANCE_ID:-}" \
    "$managed_checkout_build" <<'PY'
import json
import pathlib
import shlex
import sys

(
    runner,
    service,
    server,
    env_file,
    state_root,
    source_id,
    candidate_venv,
    mcp_url,
    enroll_bin,
    deployment_file,
    runtime_client,
    python_bin,
    runtime_mode,
    fresh_config,
    fresh_instance,
) = sys.argv[1:16]
# The origin argument is optional so the historical 15-argument fixtures keep
# rendering; a real installer call always passes the 16th argument.
has_origin_arg = len(sys.argv) > 16
managed_checkout_build = sys.argv[16] if has_origin_arg else "false"
command = [
    service, "foreground",
    "--server-executable", server,
    "--env-file", env_file,
    "--state-root", state_root,
]
if runtime_mode == "global":
    command = [python_bin, runtime_client, "service-exec", *command]
elif runtime_mode == 'fresh':
    from urllib.parse import urlsplit
    port=urlsplit(mcp_url).port
    command=[service,'foreground','--server-executable',str(pathlib.Path(candidate_venv)/'bin/python'),
        '--env-file',env_file,'--state-root',state_root,'--fresh-config',fresh_config,'--fresh-port',str(port)]
payload = "\n".join([
    "#!/usr/bin/env bash",
    "set -u",
    # The Mail server creates its signal tree from this process. Pin the umask
    # before the first spawn so a group-writable login umask cannot leak into
    # `signals`; the fd-relative writer enforces 0700/0600 as well.
    "umask 077",
    "child_pid=''",
    "stopping=0",
    "stop_runner() {",
    "  stopping=1",
    "  trap '' TERM INT",
    "  if [[ \"$child_pid\" =~ ^[0-9]+$ ]] && kill -0 \"$child_pid\" 2>/dev/null; then",
    "    kill \"$child_pid\" 2>/dev/null || true",
    "    wait \"$child_pid\" 2>/dev/null || true",
    "  fi",
    "  exit 0",
    "}",
    "trap stop_runner TERM INT",
    "while [[ \"$stopping\" == 0 ]]; do",
    f"  {shlex.join(command)} &",
    "  child_pid=$!",
    "  [[ \"$stopping\" == 0 ]] || stop_runner",
    "  wait \"$child_pid\" || true",
    "  child_pid=''",
    "  [[ \"$stopping\" == 0 ]] || exit 0",
    "  sleep 5 &",
    "  child_pid=$!",
    "  [[ \"$stopping\" == 0 ]] || stop_runner",
    "  wait \"$child_pid\" || true",
    "  child_pid=''",
    "  [[ \"$stopping\" == 0 ]] || exit 0",
    "done",
    "",
])
target = pathlib.Path(runner)
if target.exists() and target.read_text(encoding="utf-8") != payload:
    raise SystemExit(f"refusing to rewrite immutable service runner: {target}")
target.write_text(payload, encoding="utf-8")
target.chmod(0o700)

deployment = {
    "kind": "orrery-mail-deployment-v1",
    "source_id": source_id,
    "candidate_venv": candidate_venv,
    "enroll_bin": enroll_bin,
    "service_env": env_file,
    "state_root": state_root,
    "mcp_url": mcp_url,
}
if runtime_mode == 'fresh':
    deployment.update(runtime_mode='fresh',fresh_config=fresh_config,mail_instance_id=fresh_instance)
# The previous installer wrote this exact JSON without a capability map. Keep
# it as an accepted immutable record so a re-run can reuse the render; it must
# not be rewritten to add a capability the old build never proved.
base_deployment_payload = json.dumps(
    deployment, sort_keys=True, separators=(",", ":")
) + "\n"
if has_origin_arg:
    # Only a real installer render proves the capability. A legacy 15-argument
    # render must not make the deployment claim a generation it never saw.
    deployment["installed_capabilities"] = {
        "instance_origin_key_v1": managed_checkout_build == "true",
    }
deployment_payload = json.dumps(
    deployment, sort_keys=True, separators=(",", ":")
) + "\n"
deployment_target = pathlib.Path(deployment_file)
if deployment_target.exists():
    existing_payload = deployment_target.read_text(encoding="utf-8")
    if existing_payload == deployment_payload:
        pass
    elif has_origin_arg and existing_payload == base_deployment_payload:
        # Same deployment written by an older installer: preserve the immutable
        # record byte for byte instead of backfilling installed_capabilities.
        pass
    else:
        raise SystemExit(
            f"refusing to rewrite immutable deployment metadata: {deployment_target}"
        )
else:
    deployment_target.write_text(deployment_payload, encoding="utf-8")
    deployment_target.chmod(0o600)

# Immutable provenance for capability decisions.  An older render has no
# file, so capability checks treat it as "not proven managed".
origin_target = deployment_target.with_name("mail-origin.json")
if not origin_target.exists():
    origin_payload = json.dumps({
        "kind": "orrery-mail-origin-v1",
        "source_id": source_id,
        "candidate_venv": candidate_venv,
        "managed_checkout_build": managed_checkout_build == "true",
    }, sort_keys=True, separators=(",", ":")) + "\n"
    origin_tmp = origin_target.with_name(origin_target.name + ".tmp")
    origin_tmp.write_text(origin_payload, encoding="utf-8")
    origin_tmp.chmod(0o600)
    origin_tmp.replace(origin_target)
PY
}

start_native_mail() {
  local database_url resolved_db
  plan "start ORRERY Mail with agentstack-mailctl at $MCP_URL"
  if [[ "$DRY_RUN" == true ]]; then
    return
  fi
  render_native_mail_runner
  AGENTSTACK_MAILCTL_SKIP_ENV=1 \
  AGENTSTACK_HOME="$INSTALL_DIR" \
  AGENTSTACK_MAIL_DIR="$NATIVE_MAIL_SERVICE_ROOT" \
  AGENTSTACK_MAIL_ENV="$NATIVE_MAIL_ENV" \
  AGENTSTACK_MAIL_RUNNER="$NATIVE_MAIL_RUNNER" \
  AGENTSTACK_MAIL_PIDFILE="$NATIVE_MAIL_PIDFILE" \
  AGENTSTACK_MAIL_LOG="$NATIVE_MAIL_LOG" \
  AGENTSTACK_MAIL_DB="$MAIL_DB" \
  AGENTSTACK_MCP_URL="$MCP_URL" \
  AGENTSTACK_MAIL_LAUNCHD_LABEL="$MAIL_LAUNCHD_LABEL_SETTING" \
  AGENTSTACK_PYTHON="$PYTHON_BIN" \
    "$BIN_DIR/agentstack-mailctl" start
  AGENT_MAIL_SERVICE_KIND="nohup"
  AGENT_MAIL_SERVICE_PATH="$NATIVE_MAIL_PIDFILE"
  database_url="$(probe_agent_mail_database_url || true)"
  resolved_db="$(database_url_to_path "$database_url" "" || true)"
  [[ -n "$resolved_db" ]] || {
    stop_new_agent_mail
    die "ORRERY Mail health did not report a local SQLite database"
  }
  resolved_db="$(normalize_path "$resolved_db")"
  if [[ "$resolved_db" != "$MAIL_DB" ]]; then
    stop_new_agent_mail
    die "ORRERY Mail started on '$resolved_db', expected isolated database '$MAIL_DB'"
  fi
  EXISTING_AGENT_MAIL_SERVER=true
  say "ORRERY Mail ready at $MCP_URL (database: $MAIL_DB)"
}

# agentstack-mailctl for one explicit deployment. The installed env.sh names
# the running deployment until write_env_file replaces it, so an update drives
# the controller with each render's own values instead of letting it read env.sh.
native_mailctl() {  # native_mailctl <service env> <runner> <action>
  AGENTSTACK_MAILCTL_SKIP_ENV=1 \
  AGENTSTACK_HOME="$INSTALL_DIR" \
  AGENTSTACK_MAIL_DIR="$NATIVE_MAIL_SERVICE_ROOT" \
  AGENTSTACK_MAIL_ENV="$1" \
  AGENTSTACK_MAIL_RUNNER="$2" \
  AGENTSTACK_MAIL_PIDFILE="$NATIVE_MAIL_PIDFILE" \
  AGENTSTACK_MAIL_LOG="$NATIVE_MAIL_LOG" \
  AGENTSTACK_MAIL_DB="$MAIL_DB" \
  AGENTSTACK_MCP_URL="$MCP_URL" \
  AGENTSTACK_MAIL_LAUNCHD_LABEL="$MAIL_LAUNCHD_LABEL_SETTING" \
  AGENTSTACK_PYTHON="$PYTHON_BIN" \
    "$BIN_DIR/agentstack-mailctl" "$3"
}

# Health on the configured endpoint names the shared database, and the
# controller's pidfile names this render's runner: the build answering the
# port is the one we meant to start, not something that came up in the window.
native_mail_serving_render() {  # native_mail_serving_render <runner>
  local database_url resolved_db runner
  database_url="$(probe_agent_mail_database_url || true)"
  resolved_db="$(database_url_to_path "$database_url" "" || true)"
  [[ -n "$resolved_db" ]] || { MAIL_UPDATE_REASON="health did not report a local SQLite database"; return 1; }
  resolved_db="$(normalize_path "$resolved_db")"
  [[ "$resolved_db" == "$MAIL_DB" ]] || { MAIL_UPDATE_REASON="the endpoint serves '$resolved_db', not '$MAIL_DB'"; return 1; }
  runner="$(sed -n '2p' "$NATIVE_MAIL_PIDFILE" 2>/dev/null || true)"
  [[ "$runner" == "$1" ]] || { MAIL_UPDATE_REASON="the pidfile names runner '$runner', not '$1'"; return 1; }
}

mail_update_helper() {
  "$PYTHON_BIN" - "$@" <<'PY'
import json
import os
import pathlib
import socket
import sqlite3
import sys
import time
import urllib.request


def schema(path):
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )]
        columns = {
            table: sorted(row[1] for row in connection.execute(f'PRAGMA table_info("{table}")'))
            for table in tables
        }
        # Indexes (a UNIQUE one constrains what the previous build may write)
        # and triggers, by their defining SQL. Automatic indexes have no SQL;
        # they come with their table and are compared through it.
        objects = {
            f"{kind} {name}": sql
            for kind, name, sql in connection.execute(
                "SELECT type, name, sql FROM sqlite_master "
                "WHERE type IN ('index', 'trigger') AND sql IS NOT NULL"
            )
        }
        return {"columns": columns, "objects": objects}
    finally:
        connection.close()


def backup(source, target):
    # The backup API, not a file copy: the live database is in WAL mode and its
    # main file alone can miss committed pages.
    target = pathlib.Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def health_database(url):
    body = json.dumps({
        "jsonrpc": "2.0", "id": "agentstack-mail-update", "method": "tools/call",
        "params": {"name": "health_check", "arguments": {}},
    }).encode()
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    })
    with urllib.request.urlopen(request, timeout=5) as response:
        raw = response.read().decode("utf-8", errors="replace")
    for line in raw.splitlines():
        if line.startswith("data:"):
            raw = line[5:].strip()
            break
    result = json.loads(raw)["result"]
    health = result.get("structuredContent") or {}
    if not health:
        for block in result.get("content") or []:
            if block.get("type") == "text":
                health = json.loads(block.get("text") or "{}")
                break
    return str(health.get("database_url") or "")


command, *args = sys.argv[1:]
if command == "free-port":
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        print(probe.getsockname()[1])
elif command == "port-free":
    # 0 only when a connect is refused: something answering, or a probe that
    # cannot tell, is never treated as free.
    try:
        with socket.create_connection(("127.0.0.1", int(args[0])), timeout=0.5):
            pass
    except ConnectionRefusedError:
        raise SystemExit(0)
    except OSError as exc:
        print(f"could not probe port {args[0]}: {exc}", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(1)
elif command == "snapshot":
    live, target, schema_file = args
    backup(live, target)
    pathlib.Path(schema_file).write_text(json.dumps(schema(target)), encoding="utf-8")
elif command == "wait-health":
    # wait-health <server pid> <timeout> <expected db> <url>...
    pid, timeout, expected, *urls = args
    expected_path = pathlib.Path(expected).resolve()
    deadline = time.monotonic() + float(timeout)
    pending = list(urls)
    last = "not started"
    started = time.monotonic()
    next_report = started + 10
    while pending and time.monotonic() < deadline:
        if time.monotonic() >= next_report:
            # A silent two-minute wait invites Ctrl-C; say that it is waiting.
            print(f"still waiting for the candidate to answer health "
                  f"({int(time.monotonic() - started)}s of {timeout}s)", flush=True)
            next_report += 10
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            print("the candidate server exited before it answered health", file=sys.stderr)
            raise SystemExit(1)
        try:
            database_url = health_database(pending[0])
        except Exception as exc:  # readiness retry boundary
            last = str(exc)
            time.sleep(0.2)
            continue
        served = database_url.split(":///", 1)[-1].split("?", 1)[0]
        if not served or pathlib.Path(served).resolve() != expected_path:
            print(f"{pending[0]} reports database {database_url!r}, not the scratch snapshot", file=sys.stderr)
            raise SystemExit(1)
        pending.pop(0)
    if pending:
        print(f"{pending[0]} did not answer health within {timeout}s ({last})", file=sys.stderr)
        raise SystemExit(1)
    if os.environ.get("MAIL_UPDATE_READY_FILE"):
        # How long the candidate took to answer on a copy of the real database:
        # the start part of the outage a switch would cause.
        pathlib.Path(os.environ["MAIL_UPDATE_READY_FILE"]).write_text(f"{time.monotonic() - started:.1f}\n")
elif command == "schema-kept":
    # The candidate ran its startup DDL on the snapshot. Additive changes are
    # what the running build tolerates on rollback; a table or column that
    # disappeared is not, and that needs its own migration plan.
    schema_file, database = args
    before_all = json.loads(pathlib.Path(schema_file).read_text(encoding="utf-8"))
    after_all = schema(database)
    before, after = before_all["columns"], after_all["columns"]
    missing = [
        f"{table}.{column}" if column else table
        for table, columns in sorted(before.items())
        for column in ([None] if table not in after else [c for c in columns if c not in after[table]])
    ]
    missing += sorted(
        name for name in before_all["objects"] if name not in after_all["objects"]
    )
    changed = sorted(
        name for name, sql in before_all["objects"].items()
        if name in after_all["objects"] and after_all["objects"][name] != sql
    )
    if missing:
        print("the candidate removed schema the running build uses: " + ", ".join(missing), file=sys.stderr)
        raise SystemExit(1)
    if changed:
        print("the candidate redefined schema the running build uses: " + ", ".join(changed), file=sys.stderr)
        raise SystemExit(1)
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        check = connection.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        connection.close()
    if check != "ok":
        print(f"the snapshot failed quick_check after the candidate ran: {check}", file=sys.stderr)
        raise SystemExit(1)
    added = sorted(set(after) - set(before))
    added += sorted(
        f"{table}.{column}" for table in before if table in after
        for column in set(after[table]) - set(before[table])
    )
    added += sorted(set(after_all["objects"]) - set(before_all["objects"]))
    print("schema additions: " + (", ".join(added) if added else "none"))
elif command == "backup":
    live, directory, stem, keep = args
    directory = pathlib.Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)
    target = directory / f"storage-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-before-{stem}.sqlite3"
    backup(live, target)
    kept = sorted(directory.glob("storage-*-before-*.sqlite3"))
    for old in kept[:-int(keep)]:
        old.unlink()
    print(target)
else:
    raise SystemExit(f"unknown helper command {command}")
PY
}

# Scratch state of the offline check, global so the signal handler can reach it.
MAIL_VERIFY_SCRATCH=""
MAIL_VERIFY_SERVER_PID=""
MAIL_VERIFY_HELPER_PID=""

stop_mail_verify_pid() {  # stop_mail_verify_pid <pid>: TERM, wait up to 10 s, then KILL
  local pid="$1" waited=0
  [[ -n "$pid" ]] || return 0
  kill "$pid" 2>/dev/null || return 0
  while kill -0 "$pid" 2>/dev/null && (( waited < 100 )); do
    sleep 0.1
    waited=$((waited + 1))
  done
  kill -KILL "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
}

# The snapshot holds every message and every agent's registration token, and
# the scratch server serves it on loopback without authentication. Neither may
# outlive the check -- not on success, not on failure, not on Ctrl-C.
cleanup_mail_verify() {
  stop_mail_verify_pid "$MAIL_VERIFY_HELPER_PID"
  stop_mail_verify_pid "$MAIL_VERIFY_SERVER_PID"
  MAIL_VERIFY_HELPER_PID=""
  MAIL_VERIFY_SERVER_PID=""
  if [[ -n "$MAIL_VERIFY_SCRATCH" ]]; then
    rm -rf "$MAIL_VERIFY_SCRATCH"
    MAIL_VERIFY_SCRATCH=""
  fi
}

mail_verify_interrupted() {
  trap - EXIT INT TERM HUP
  cleanup_mail_verify
  warn "interrupted while verifying the ORRERY Mail candidate; the scratch server and snapshot were removed and the running Mail was not stopped"
  exit 130
}

# Start the candidate on a free loopback port against a snapshot of the shared
# database, in an empty process environment (python-decouple prefers the
# process environment over the env file, so an inherited AGENTSTACK_MAIL_*
# would point the scratch server at live state). Nothing here touches the
# running service, its database file, its archive, signals or management socket.
verify_native_mail_candidate_offline() {
  local scratch port parts path live_port rc=1 timeout log_copy
  timeout="${AGENTSTACK_MAIL_UPDATE_VERIFY_TIMEOUT:-120}"
  parts="$(mcp_local_server_parts)" || { MAIL_UPDATE_REASON="ORRERY Mail requires a local HTTP endpoint"; return 1; }
  IFS='|' read -r _ live_port path <<< "$parts"
  log_copy="$NATIVE_MAIL_SERVICE_ROOT/runtime/mail-update-verify.log"
  # Armed before the scratch directory exists, so no window leaves it behind.
  trap mail_verify_interrupted INT TERM HUP
  trap cleanup_mail_verify EXIT
  # Short on purpose: the management socket lives inside it, and a Unix socket
  # path is limited to about 100 bytes.
  if ! scratch="$(mktemp -d /tmp/orrery-mail-verify.XXXXXX)"; then
    trap - EXIT INT TERM HUP
    MAIL_UPDATE_REASON="could not create a scratch directory"
    return 1
  fi
  MAIL_VERIFY_SCRATCH="$scratch"
  chmod 700 "$scratch"
  mkdir -p "$scratch/state/archive" "$scratch/state/signals" "$scratch/home"
  port="${AGENTSTACK_MAIL_UPDATE_VERIFY_PORT:-}"
  if [[ -n "$port" && ! "$port" =~ ^[1-9][0-9]{0,4}$ ]]; then
    MAIL_UPDATE_REASON="AGENTSTACK_MAIL_UPDATE_VERIFY_PORT is not a port number: $port"
  elif [[ -n "$port" && "$port" == "$live_port" ]]; then
    MAIL_UPDATE_REASON="the scratch port $port is the live ORRERY Mail port; choose another AGENTSTACK_MAIL_UPDATE_VERIFY_PORT"
  elif [[ -z "$port" ]] && ! port="$(mail_update_helper free-port)"; then
    MAIL_UPDATE_REASON="could not pick a scratch port"
  elif ! mail_update_helper port-free "$port" 2>/dev/null; then
    # Never start next to, or probe as ours, whatever holds the port: its
    # health answer would be read as the candidate's.
    MAIL_UPDATE_REASON="the scratch port $port is in use; nothing was started on it"
  elif ! mail_update_helper snapshot "$MAIL_DB" "$scratch/state/storage.sqlite3" "$scratch/schema.json" 2> "$scratch/snapshot.err"; then
    MAIL_UPDATE_REASON="could not snapshot $MAIL_DB: $(tail -n 1 "$scratch/snapshot.err")"
  elif ! emit_native_mail_env "$scratch/service.env" 127.0.0.1 "$port" "$path" "$scratch/state" "$scratch/mgmt.sock"; then
    MAIL_UPDATE_REASON="could not render the scratch service env"
  else
    say "verifying candidate $NATIVE_MAIL_VENV on scratch port $port in $scratch (waits up to ${timeout}s)"
    env -i HOME="$scratch/home" PATH=/usr/bin:/bin AGENTSTACK_MAIL_ENV_FILE="$scratch/service.env" \
      "$NATIVE_MAIL_VENV/bin/agentstack-mail" > "$scratch/server.log" 2>&1 &
    MAIL_VERIFY_SERVER_PID=$!
    # In the background and collected with `wait`: bash runs a trap only after
    # a foreground command returns, so a SIGTERM would otherwise wait out the
    # whole health timeout before anything was cleaned up.
    MAIL_UPDATE_READY_FILE="$scratch/ready.seconds" \
      mail_update_helper wait-health "$MAIL_VERIFY_SERVER_PID" "$timeout" "$scratch/state/storage.sqlite3" \
      "http://127.0.0.1:$port$path" "http://127.0.0.1:$port/api" 2> "$scratch/probe.err" &
    MAIL_VERIFY_HELPER_PID=$!
    if wait "$MAIL_VERIFY_HELPER_PID"; then
      rc=0
      MAIL_UPDATE_START_SECONDS="$(cat "$scratch/ready.seconds" 2>/dev/null || true)"
    else
      MAIL_UPDATE_REASON="candidate failed offline verification: $(tail -n 1 "$scratch/probe.err")"
    fi
    MAIL_VERIFY_HELPER_PID=""
    stop_mail_verify_pid "$MAIL_VERIFY_SERVER_PID"
    MAIL_VERIFY_SERVER_PID=""
    if [[ "$rc" -eq 0 ]]; then
      if mail_update_helper schema-kept "$scratch/schema.json" "$scratch/state/storage.sqlite3" > "$scratch/schema.out" 2> "$scratch/schema.err"; then
        say "candidate verified offline ($(cat "$scratch/schema.out"); answered in ${MAIL_UPDATE_START_SECONDS:-?}s)"
      else
        rc=1
        MAIL_UPDATE_REASON="$(tail -n 1 "$scratch/schema.err")"
      fi
    fi
    mkdir -p "$(dirname "$log_copy")"
    cp "$scratch/server.log" "$log_copy" 2>/dev/null || true
  fi
  cleanup_mail_verify
  trap - EXIT INT TERM HUP
  return "$rc"
}

# From the stop until env.sh names the build that is serving, an interrupt
# would leave a stopped Mail held down by the stop marker, or a new runner
# that env.sh does not name (the autostart sweep and `status` then refuse it).
# Finish the job either way before exiting: if env.sh already names the new
# render, that is consistent and is left alone; otherwise the previous build
# is put back, as after a failed switch.
MAIL_UPDATE_SWITCH_ARMED=false
MAIL_UPDATE_STOPPED_AT=""

mail_update_switch_interrupted() {
  trap - INT TERM HUP
  MAIL_UPDATE_SWITCH_ARMED=false
  if [[ "$(installed_env_mail_env)" == "$NATIVE_MAIL_ENV" ]] && \
     native_mail_serving_render "$NATIVE_MAIL_RUNNER"; then
    warn "installer interrupted after ORRERY Mail was switched; $NATIVE_MAIL_ENV is serving and env.sh names it. Re-run install.sh to finish the rest of the install"
    mail_update_interrupted_hint
    exit 130
  fi
  MAIL_UPDATE_REASON="the installer was interrupted during the switch"
  rollback_native_mail
  mail_update_use OLD
  write_enrollment_connection_profile
  warn "installer interrupted; ORRERY Mail was restored to $NATIVE_MAIL_ENV, which env.sh still names. Re-run install.sh --update-mail to try again"
  mail_update_interrupted_hint
  exit 130
}

mail_update_disarm_switch() {
  if [[ "$MAIL_UPDATE_SWITCH_ARMED" == true ]]; then
    trap - INT TERM HUP
    MAIL_UPDATE_SWITCH_ARMED=false
  fi
}

switch_native_mail() {
  say "stopping ORRERY Mail $OLD_NATIVE_MAIL_ENV"
  if ! native_mailctl "$OLD_NATIVE_MAIL_ENV" "$OLD_NATIVE_MAIL_RUNNER" stop; then
    MAIL_UPDATE_REASON="agentstack-mailctl could not stop the running build"
    return 1
  fi
  # AGENTSTACK_MAIL_UPDATE_START_GRACE bounds only the new build's start; the
  # rollback below starts the previous build with the controller's own grace.
  local grace="${AGENTSTACK_MAIL_UPDATE_START_GRACE:-${AGENTSTACK_MAIL_START_GRACE:-180}}"
  say "starting ORRERY Mail $NATIVE_MAIL_ENV (waits up to ${grace}s for it to answer)"
  if ! AGENTSTACK_MAIL_START_GRACE="$grace" \
      native_mailctl "$NATIVE_MAIL_ENV" "$NATIVE_MAIL_RUNNER" start; then
    MAIL_UPDATE_REASON="the new build did not start (see $NATIVE_MAIL_LOG)"
    return 1
  fi
  native_mail_serving_render "$NATIVE_MAIL_RUNNER"
}

# Monotonic, so a clock adjustment during the switch cannot bend the outage.
# CLOCK_MONOTONIC is one clock for the whole system, so two processes compare.
mail_update_clock() {
  "$PYTHON_BIN" -c 'import time; print(time.monotonic())'
}

mail_update_elapsed() {  # mail_update_elapsed <start from mail_update_clock>
  "$PYTHON_BIN" -c 'import sys, time; print(f"{time.monotonic() - float(sys.argv[1]):.1f}")' "$1"
}

# The text is scripts/lib/mail_update_notice.py, shared with doctor and the
# setup script so that the advice is worded once.
# After any stop, whatever its length: this installer's health check and a
# selftest prove that Mail answers, not that a session already running got its
# connection back. Proxy-connected children and Codex reconnect on their next
# call; Claude Code's own HTTP connection (the orrery-mail entry in
# ~/.claude.json) came back after outages up to 15 s in testing and stayed
# disconnected after 18 s, so each running session is the one to check.
mail_update_reconnect_hint() {
  "$PYTHON_BIN" "$SCRIPT_DIR/lib/mail_update_notice.py" after-stop --outage "${MAIL_UPDATE_OUTAGE_SECONDS:-?}" || \
    say "ORRERY Mail was unavailable for ${MAIL_UPDATE_OUTAGE_SECONDS:-?}s; check each running Claude Code session with /mcp"
}

# An interrupted switch stopped Mail too: running sessions need the same
# check. The outage is measured when the stop time is known.
mail_update_interrupted_hint() {
  MAIL_UPDATE_OUTAGE_SECONDS="?"
  [[ -z "$MAIL_UPDATE_STOPPED_AT" ]] || \
    MAIL_UPDATE_OUTAGE_SECONDS="$(mail_update_elapsed "$MAIL_UPDATE_STOPPED_AT" 2>/dev/null || echo "?")"
  mail_update_reconnect_hint
}

# Put the build that was running back. Its render, runner and candidate were
# never modified (all three are immutable), so this is the start that was
# already working before the update. A failure here is reported with the exact
# state and ends the run: there is no further fallback to try.
rollback_native_mail() {
  local runner
  warn "ORRERY Mail update failed: $MAIL_UPDATE_REASON"
  warn "restoring the previous ORRERY Mail build $OLD_NATIVE_MAIL_ENV"
  runner="$(sed -n '2p' "$NATIVE_MAIL_PIDFILE" 2>/dev/null || true)"
  if [[ "$runner" == "$NATIVE_MAIL_RUNNER" ]]; then
    native_mailctl "$NATIVE_MAIL_ENV" "$NATIVE_MAIL_RUNNER" stop || \
      die "rollback failed: could not stop the new ORRERY Mail runner recorded in $NATIVE_MAIL_PIDFILE; env.sh still names $OLD_NATIVE_MAIL_ENV. Stop that runner, then run $BIN_DIR/agentstack-mailctl start"
  fi
  if ! native_mailctl "$OLD_NATIVE_MAIL_ENV" "$OLD_NATIVE_MAIL_RUNNER" start; then
    # A start that ran out of grace leaves its runner alive and still coming
    # up (a loaded machine is enough). That runner is the previous build: wait
    # for it rather than declare the rollback failed while it is starting.
    local waited=0 limit="${AGENTSTACK_MAIL_START_GRACE:-180}"
    while ! native_mail_serving_render "$OLD_NATIVE_MAIL_RUNNER" 2>/dev/null; do
      [[ "$(sed -n '2p' "$NATIVE_MAIL_PIDFILE" 2>/dev/null || true)" == "$OLD_NATIVE_MAIL_RUNNER" ]] && \
        (( waited < limit )) || \
        die "rollback failed: the previous ORRERY Mail build did not start; env.sh still names $OLD_NATIVE_MAIL_ENV. Inspect $NATIVE_MAIL_LOG, then run $BIN_DIR/agentstack-mailctl start"
      sleep 1
      waited=$((waited + 1))
    done
  fi
  native_mail_serving_render "$OLD_NATIVE_MAIL_RUNNER" || \
    die "rollback failed: $MAIL_UPDATE_REASON; env.sh still names $OLD_NATIVE_MAIL_ENV"
  say "restored ORRERY Mail $OLD_NATIVE_MAIL_ENV"
}

# --update-mail. Everything that can fail slowly or be refused happens while
# the running build keeps serving: building the candidate, verifying it on a
# scratch port against a snapshot, backing up the database. Only then is the
# running build stopped, and the new one must answer on the real endpoint with
# the shared database or the old one is started again. env.sh, the autostart
# unit and install-state.json are written afterwards from whichever deployment
# ended up serving.
update_native_mail() {
  local backup
  mail_update_use NEW
  ensure_native_mail_candidate
  write_native_mail_env
  plan "verify candidate $NATIVE_MAIL_VENV on a scratch port against a snapshot of $MAIL_DB"
  plan "back up $MAIL_DB under $NATIVE_MAIL_SERVICE_ROOT/backups"
  plan "stop ORRERY Mail $OLD_NATIVE_MAIL_ENV, start $NATIVE_MAIL_ENV, and restore the previous build if the new one is not serving"
  if [[ "$DRY_RUN" == true ]]; then
    return
  fi
  if ! verify_native_mail_candidate_offline; then
    MAIL_UPDATE_RESULT="not-switched"
    MAIL_RESULT_CODE=verify_failed
    warn "ORRERY Mail was not switched: $MAIL_UPDATE_REASON"
    warn "the running build $OLD_NATIVE_MAIL_ENV was not stopped (server log: $NATIVE_MAIL_SERVICE_ROOT/runtime/mail-update-verify.log)"
    mail_update_use OLD
    return
  fi
  # The outage is the stop (well under a second) plus the time the candidate
  # took to answer on a copy of this database, plus the health poll interval.
  # Claude Code's direct HTTP connection gave up on outages of 18 s or more in
  # testing (2026-10-02), so auto keeps well under that.
  local budget estimate
  budget="${AGENTSTACK_MAIL_UPDATE_OUTAGE_BUDGET:-8}"
  estimate="$("$PYTHON_BIN" -c 'import math, sys; print(math.ceil(float(sys.argv[1]) + 1.5))' "${MAIL_UPDATE_START_SECONDS:-}" 2>/dev/null || true)"
  # Without a measured start the outage is unknown, which no budget allows.
  if [[ "$MAIL_UPDATE_MODE" == auto && ! "$estimate" =~ ^[0-9]{1,4}$ ]]; then
    MAIL_UPDATE_RESULT="not-switched"
    MAIL_RESULT_CODE=outage_unknown
    MAIL_UPDATE_REASON="the candidate's start time was not measured, so the outage cannot be estimated"
    warn "ORRERY Mail was not switched: $MAIL_UPDATE_REASON; the running build was not stopped"
    mail_update_use OLD
    return
  fi
  # Decimal on purpose: bash arithmetic reads 08 as a bad octal number, and an
  # arithmetic error in a test is false -- which would switch over budget.
  if [[ "$MAIL_UPDATE_MODE" == auto && ! "$budget" =~ ^[0-9]{1,4}$ ]]; then
    MAIL_UPDATE_RESULT="not-switched"
    MAIL_RESULT_CODE=outage_over_budget
    MAIL_UPDATE_REASON="AGENTSTACK_MAIL_UPDATE_OUTAGE_BUDGET is not a number of seconds: $budget"
    warn "ORRERY Mail was not switched: $MAIL_UPDATE_REASON"
    mail_update_use OLD
    return
  fi
  if [[ "$MAIL_UPDATE_MODE" == auto ]] && ! (( 10#$estimate <= 10#$budget )); then
    MAIL_UPDATE_RESULT="not-switched"
    MAIL_RESULT_CODE=outage_over_budget
    MAIL_UPDATE_REASON="the switch would stop ORRERY Mail for about ${estimate}s, over the ${budget}s budget"
    warn "ORRERY Mail was not switched: $MAIL_UPDATE_REASON; the running build was not stopped"
    warn "to switch anyway at a time you choose: install.sh --update-mail (or raise AGENTSTACK_MAIL_UPDATE_OUTAGE_BUDGET)"
    mail_update_use OLD
    return
  fi
  if ! backup="$(mail_update_helper backup "$MAIL_DB" "$NATIVE_MAIL_SERVICE_ROOT/backups" "$NATIVE_MAIL_SOURCE_ID" "${AGENTSTACK_MAIL_UPDATE_BACKUPS:-3}")"; then
    MAIL_UPDATE_RESULT="not-switched"
    MAIL_RESULT_CODE=backup_failed
    MAIL_UPDATE_REASON="could not back up $MAIL_DB"
    warn "ORRERY Mail was not switched: $MAIL_UPDATE_REASON"
    mail_update_use OLD
    return
  fi
  MAIL_UPDATE_BACKUP="$backup"
  say "backed up ORRERY Mail database to $backup"
  say "switching ORRERY Mail from $OLD_NATIVE_MAIL_SOURCE_ID to $NATIVE_MAIL_SOURCE_ID: Mail is unavailable for about ${estimate:-?}s"
  say "  agents' Mail calls fail meanwhile and work again afterwards; the database, tokens and registrations are unchanged"
  render_native_mail_runner
  # Disarmed in main once env.sh names the serving build.
  MAIL_UPDATE_SWITCH_ARMED=true
  trap mail_update_switch_interrupted INT TERM HUP
  MAIL_UPDATE_STOPPED_AT="$(mail_update_clock)"
  if switch_native_mail; then
    MAIL_UPDATE_RESULT="switched"
    MAIL_UPDATE_OUTAGE_SECONDS="$(mail_update_elapsed "$MAIL_UPDATE_STOPPED_AT")"
    say "ORRERY Mail switched from $OLD_NATIVE_MAIL_SOURCE_ID to $NATIVE_MAIL_SOURCE_ID (unavailable for ${MAIL_UPDATE_OUTAGE_SECONDS}s)"
    mail_update_reconnect_hint
    return
  fi
  mail_update_disarm_switch
  rollback_native_mail
  MAIL_UPDATE_OUTAGE_SECONDS="$(mail_update_elapsed "$MAIL_UPDATE_STOPPED_AT")"
  MAIL_UPDATE_RESULT="rolled-back"
  MAIL_RESULT_CODE=start_failed_rolled_back
  mail_update_use OLD
  mail_update_reconnect_hint
}

ensure_native_agentstack_mail() {
  AGENT_MAIL_NAME_CAPABILITY_JSON='{"status":"honored","evidence":"agentstack-cutover-profile","enforcement_mode":"passthrough","mail_dir":"","detail":"ORRERY Mail service env requires passthrough","warning":""}'
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" == fresh ]]; then
    if [[ "$NATIVE_MAIL_EXISTING" != true ]]; then
      ensure_native_mail_candidate
      write_fresh_mail_runner
      if [[ "$DRY_RUN" != true ]]; then native_mailctl "$NATIVE_MAIL_ENV" "$NATIVE_MAIL_RUNNER" start; fi
    fi
    return
  fi
  if [[ "$NATIVE_MAIL_EXISTING" == true ]]; then
    # The scope check is read-only, so a dry run must report a database and
    # profile that disagree instead of exiting zero.
    verify_native_mail_scope_consistency
    if [[ "$MAIL_UPDATE_PLANNED" == true ]]; then
      update_native_mail
      return
    fi
    plan "reuse existing ORRERY Mail service at $MCP_URL"
    return
  fi
  ensure_native_mail_candidate
  write_native_mail_env
  initialize_native_mail_state
  initialize_fresh_instance_scope
  if [[ "$DRY_RUN" != true ]]; then
    verify_native_mail_scope_consistency
  fi
  start_native_mail
}

# Deliberately minimal. `agentstack-mailctl` sources $AGENTSTACK_HOME/env.sh
# unless AGENTSTACK_MAILCTL_SKIP_ENV=1, so the unit runs the *same* command a
# user runs by hand and reads the same configuration. Baking the mail paths into
# the unit instead would drift the moment a re-install renders a new service env,
# and the drift would only show up after the next reboot.
mail_autostart_environment() {
  cat <<ENVLIST
HOME=$HOME
AGENTSTACK_HOME=$INSTALL_DIR
PATH=$PATH_VALUE
AGENTSTACK_MAILCTL_SWEEP=1
ENVLIST
} # end mail_autostart_environment

# One-shot on purpose: `agentstack-mailctl start` spawns the runner with nohup and
# exits, so a KeepAlive/Restart=always unit would respawn the controller in a loop
# instead of supervising the server. `start` is idempotent — it reports "already
# running" and exits 0 when the pidfile process is alive and healthy — so running
# it at every login is safe.
render_mail_autostart_unit() {
  local kind="$1"
  # Its own log: the trigger re-checks every few minutes and would otherwise
  # write "already running" into the mail server's own log forever. Derived here
  # because NATIVE_MAIL_SERVICE_ROOT is still being resolved at parse time.
  local autostart_log="$NATIVE_MAIL_SERVICE_ROOT/runtime/agentstack-mail-autostart.log"
  if [[ "$kind" == "launchd" ]]; then
    AGENT_MAIL_AUTOSTART_PATH="$HOME/Library/LaunchAgents/$MAIL_AUTOSTART_LABEL.plist"
    local destination="${AGENT_MAIL_AUTOSTART_STAGING_PATH:-$AGENT_MAIL_AUTOSTART_PATH}"
    plan "render launchd plist $AGENT_MAIL_AUTOSTART_PATH (ORRERY Mail autostart)"
    [[ "$DRY_RUN" == true ]] && return 0
    mkdir -p "$HOME/Library/LaunchAgents"
    # The env goes through argv, not a pipe: the `<<'PY'` heredoc already owns
    # this command's stdin, so a pipe would be silently discarded and the plist
    # would ship with an empty EnvironmentVariables block.
    "$PYTHON_BIN" - \
      "$destination" "$MAIL_AUTOSTART_LABEL" \
      "$BIN_DIR/agentstack-mailctl" "$autostart_log" \
      "$(mail_autostart_environment)" <<'PY'
import pathlib
import plistlib
import sys

dst, label, mailctl, logfile, env_blob = sys.argv[1:6]
env = {}
for line in env_blob.splitlines():
    if "=" in line:
        key, value = line.split("=", 1)
        env[key] = value

plist = {
    "Label": label,
    "ProgramArguments": [mailctl, "start"],
    "RunAtLoad": True,
    # Not KeepAlive: mailctl exits after handing the server to nohup, so launchd
    # would respawn the *controller* in a loop instead of supervising the server.
    "KeepAlive": False,
    # The server outlives the trigger, so launchd must not clean it up. When a
    # job exits, the processes still in its process group are subject to
    # launchd's cleanup, and `nohup` does not change the group: without this
    # key the runner and the server this trigger itself spawned were gone
    # right after the job exited -- by the next 2 s observation -- although
    # "ORRERY Mail started" had been logged (a rebooted Mac, 2026-09-17). A
    # server already running in another group is not affected. The systemd
    # unit's KillMode=process serves the same purpose.
    "AbandonProcessGroup": True,
    # 0077 as a decimal integer: the server and the signal tree it creates must
    # not inherit a group-writable login umask.
    "Umask": 63,
    # Re-check periodically instead. `start` is idempotent — it reports "already
    # running" and exits 0 — so this is a cheap liveness sweep that also covers
    # the cases RunAtLoad alone cannot: the runner being killed mid-session, and
    # a port that was briefly contended at login.
    "StartInterval": 300,
    "StandardOutPath": logfile,
    "StandardErrorPath": logfile,
    "EnvironmentVariables": env,
}
path = pathlib.Path(dst)
tmp = path.with_suffix(path.suffix + ".tmp")
tmp.write_bytes(plistlib.dumps(plist))
tmp.replace(path)
PY
    return 0
  fi

  AGENT_MAIL_AUTOSTART_PATH="$HOME/.config/systemd/user/$MAIL_AUTOSTART_LABEL.timer"
  AGENT_MAIL_AUTOSTART_SERVICE_PATH="$HOME/.config/systemd/user/$MAIL_AUTOSTART_LABEL.service"
  plan "render systemd user units $AGENT_MAIL_AUTOSTART_SERVICE_PATH and $AGENT_MAIL_AUTOSTART_PATH (ORRERY Mail autostart)"
  [[ "$DRY_RUN" == true ]] && return 0
  mkdir -p "$HOME/.config/systemd/user"
  {
    # NOT After=default.target: a unit installed into default.target.wants/ is
    # already ordered by systemd's own Wants completion, and ordering against
    # default.target as well is a cycle, which systemd resolves by dropping a
    # job. The dashboard unit uses network.target for the same reason.
    printf '[Unit]\nDescription=ORRERY Mail autostart\nAfter=network.target\n\n'
    # No RemainAfterExit: the timer re-runs this unit, and a unit left "active"
    # after exiting would never be started again.
    # KillMode=process: mailctl hands the server to nohup and exits, and the
    # default control-group KillMode then kills the server the moment the
    # oneshot finishes (seen on WSL2 Ubuntu 26.04: health ok, then "Shutting
    # down" in the same second). Only the controller is the unit's process.
    printf '[Service]\nType=oneshot\nKillMode=process\n'
    # The runner is started by mailctl, so this unit's umask is the one the
    # server inherits. Keep the signal tree private at its source.
    printf 'UMask=0077\n'
    # systemd splits unquoted values on whitespace, so a HOME or install dir
    # containing a space would silently truncate every Environment= value and
    # the ExecStart path. Quote them the way systemd expects.
    "$PYTHON_BIN" - "$BIN_DIR/agentstack-mailctl" "$(mail_autostart_environment)" <<'PY_UNIT'
import sys

mailctl, env_blob = sys.argv[1:3]


def quote(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


for line in env_blob.splitlines():
    if "=" in line:
        key, value = line.split("=", 1)
        print(f"Environment={key}={quote(value)}")
print(f"ExecStart={quote(mailctl)} start")
print()
PY_UNIT
    # systemd has no equivalent of launchd's StandardOutPath in the plist, so
    # say it here or the "output goes to a dedicated log" promise is false on
    # Linux (it was).
    printf 'StandardOutput=append:%s\nStandardError=append:%s\n' \
      "$autostart_log" "$autostart_log"
  } > "$AGENT_MAIL_AUTOSTART_SERVICE_PATH.tmp"
  mv "$AGENT_MAIL_AUTOSTART_SERVICE_PATH.tmp" "$AGENT_MAIL_AUTOSTART_SERVICE_PATH"
  # The timer is what gets enabled: it covers boot *and* keeps checking, which a
  # login-only trigger cannot (a runner killed mid-session stays dead until the
  # next login). launchd gets the same behaviour from StartInterval.
  {
    printf '[Unit]\nDescription=ORRERY Mail autostart timer\n\n'
    # No Persistent=: it only affects OnCalendar timers, and implying that a
    # missed monotonic firing is caught up after resume is simply wrong.
    printf '[Timer]\nOnBootSec=1min\nOnUnitActiveSec=5min\nAccuracySec=30s\n'
    printf 'Unit=%s.service\n\n' "$MAIL_AUTOSTART_LABEL"
    printf '[Install]\nWantedBy=timers.target\n'
  } > "$AGENT_MAIL_AUTOSTART_PATH.tmp"
  mv "$AGENT_MAIL_AUTOSTART_PATH.tmp" "$AGENT_MAIL_AUTOSTART_PATH"
} # end render_mail_autostart_unit

# Compatibility wrapper around the shared three-value observation contract.
# Callers pass the full `gui/<uid>/<label>` target they always used; the
# helper needs the domain and the bare label separately.
wait_for_launchd_unload() {
  local target="$1"
  local timeout="${2:-30}"
  local domain label
  domain="${target%/*}"
  label="${target##*/}"
  agentstack_wait_launchd_unloaded "$domain" "$label" "$timeout"
} # end wait_for_launchd_unload

retire_legacy_mail_services() {
  # After a cutover the predecessor keeps running unless something retires it,
  # and nothing did: the only code that boots out a previous job is the
  # same-port handoff, which never fires because the new server binds a
  # different port, and the legacy label it looks for is a single guessed
  # string (com.<user>.mcp-agent-mail) that does not match what older
  # installers actually registered (org.agentstack.mcp-agent-mail). Reported by
  # a tester on 2026-08-17 with both jobs loaded and both listening. Two mail
  # servers own two databases, so agent identities and file reservations split
  # across two stores depending on which endpoint a client reaches.
  #
  # Retiring is opt-in. Stopping a service someone is running is not a decision
  # an installer gets to make silently, so the default is to report the
  # collision and let the operator choose.
  if [[ "${LEGACY_MAIL_SCAN_COMPLETE:-false}" == true ]]; then
    return 0
  fi
  LEGACY_MAIL_SCAN_COMPLETE=true

  if [[ "$(uname -s)" != "Darwin" ]] || ! command -v launchctl >/dev/null 2>&1; then
    return 0
  fi

  local labels=()
  if [[ -n "${AGENTSTACK_MAIL_LEGACY_LAUNCHD_LABELS:-}" ]]; then
    IFS=',' read -r -a labels <<< "$AGENTSTACK_MAIL_LEGACY_LAUNCHD_LABELS"
  else
    labels=("com.$(id -un).mcp-agent-mail" "org.agentstack.mcp-agent-mail")
  fi

  # Labels this install owns are never candidates, whatever the environment
  # says. Without this, one stray variable retires the server being installed.
  # Every label this install registers, by value. Denying the whole
  # "$LABEL_PREFIX." prefix would be simpler and wrong: the legacy job we exist
  # to retire is "org.agentstack.mcp-agent-mail", which lives under that very
  # prefix.
  local protected=(
    "${MAIL_LAUNCHD_LABEL_SETTING:-org.orrery.mail}"
    "${LABEL:-}"
    "${MAIL_AUTOSTART_LABEL:-}"
  )

  local label protected_label
  for label in "${labels[@]}"; do
    label="${label// /}"
    [[ -n "$label" ]] || continue
    for protected_label in "${protected[@]}"; do
      if [[ -n "$protected_label" && "$label" == "$protected_label" ]]; then
        warn "refusing to treat '$label' as a legacy mail service: this install owns it"
        continue 2
      fi
    done
    launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1 || continue

    local plist="$HOME/Library/LaunchAgents/$label.plist"
    # Only retire a job that is demonstrably a predecessor of this service.
    # "A label is loaded" is not evidence: the label may have been supplied by
    # the environment and belong to something else entirely.
    if ! legacy_mail_plist_looks_like_mail "$plist"; then
      warn "leaving '$label' alone: its launchd definition does not look like a mail service"
      continue
    fi

    case ",${LEGACY_MAIL_DETECTED_LABELS:-}," in
      *",$label,"*) ;;
      *)
        if [[ -n "${LEGACY_MAIL_DETECTED_LABELS:-}" ]]; then
          LEGACY_MAIL_DETECTED_LABELS="$LEGACY_MAIL_DETECTED_LABELS,$label"
        else
          LEGACY_MAIL_DETECTED_LABELS="$label"
        fi
        ;;
    esac

    if [[ "$RETIRE_LEGACY_MAIL" != true ]]; then
      warn "a previous mail service is still loaded: $label. Two mail servers means two databases, and agents will split across them depending on which endpoint they reach. Re-run with --retire-legacy-mail to retire it, or stop it yourself: launchctl bootout gui/$(id -u)/$label"
      continue
    fi
    if [[ "$DRY_RUN" == true ]]; then
      LEGACY_MAIL_RETIRE_PLANNED=true
      say "DRY-RUN would retire legacy mail service: $label"
      continue
    fi

    # Boot out first and confirm it is gone. Moving the plist before the job is
    # actually unloaded would leave the machine with a running server and no
    # definition to restore -- worse than the collision being retired.
    if ! launchctl bootout "gui/$(id -u)/$label" >/dev/null 2>&1; then
      # bootout reports "not loaded" as failure too; only a still-loaded job is
      # a problem.
      if launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1; then
        die "could not retire legacy mail service '$label'; retire it by hand (launchctl bootout gui/$(id -u)/$label) and re-run"
      fi
    fi
    local retire_unload_rc=0
    wait_for_launchd_unload "gui/$(id -u)/$label" || retire_unload_rc=$?
    case "$retire_unload_rc" in
      0) ;;
      1) die "legacy mail service '$label' is still loaded after bootout; retire it by hand and re-run" ;;
      *) die "could not observe launchd domain gui/$(id -u) while retiring '$label'; refusing to assume it unloaded" ;;
    esac

    # Park the plist rather than delete it. Retiring someone's running service
    # is not the kind of thing an installer should make unrecoverable.
    if [[ -f "$plist" ]]; then
      mkdir -p "$INSTALL_DIR/parked-launchd"
      local parked="$INSTALL_DIR/parked-launchd/$label.plist"
      if [[ -e "$parked" ]]; then
        # An earlier retirement parked a copy here. Overwriting it would
        # destroy the only remaining definition of that service.
        local suffix=1
        while [[ -e "$parked.$suffix" ]]; do suffix=$((suffix + 1)); done
        parked="$parked.$suffix"
      fi
      mv "$plist" "$parked"
      say "retired legacy mail service $label (plist parked at $parked)"
    else
      say "retired legacy mail service $label"
    fi
  done
}

# Is this path part of a mail install?
#
# Canonicalise first, then judge only the canonical path. Judging the path as
# written let ".../mcp_agent_mail/editor -> /bin/echo" and
# ".../mcp_agent_mail/../editor" pass on the strength of a directory name that
# says nothing about what runs. Directory names are the durable signal once the
# path is real: the predecessor lived in ~/mcp_agent_mail whichever script
# inside it launchd ran. Basenames are matched exactly -- a wildcard accepted
# "not-mcp-agent-mail-backup".
path_belongs_to_a_mail_install() {
  local candidate="$1" mode="${2:-executable}" resolved=""
  [[ -n "$candidate" ]] || return 1
  [[ -e "$candidate" ]] || return 1
  resolved="$(/usr/bin/python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$candidate" 2>/dev/null)" || return 1
  [[ -n "$resolved" && -f "$resolved" ]] || return 1
  # A definition that names something the system cannot run is not evidence of
  # a running service.
  if [[ "$mode" == "executable" ]]; then
    [[ -x "$resolved" ]] || return 1
  else
    [[ -r "$resolved" ]] || return 1
  fi
  case "/${resolved%/*}/" in
    */mcp_agent_mail/*|*/mcp-agent-mail/*|*/agentstack_mail/*|*/agentstack-mail/*|*/mail-service/*) return 0 ;;
  esac
  case "${resolved##*/}" in
    mcp-agent-mail|mcp_agent_mail|agentstack-mail|agentstack_mail|\
    agentstack-mail-service|run-agentstack-mail.sh|run_server_with_token.sh) return 0 ;;
  esac
  return 1
}

legacy_mail_plist_looks_like_mail() {
  # Read what the job runs. Four narrower mistakes preceded this: searching the
  # whole plist was circular (the labels are written in the document), searching
  # every argument was forgeable (an editor with --note=...mcp-agent-mail... was
  # retired), looking only at argv[0] missed the predecessor itself, whose sealed
  # definition is ["/bin/bash", ".../mcp_agent_mail/scripts/run_server_with_token.sh"],
  # and trusting any interpreter *name* let a shell script called /tmp/python3
  # vouch for whatever came after it.
  #
  # So: the executable, and -- only when the executable is one of the system
  # shells, by absolute path -- the script it is handed. Anything unreadable,
  # unparseable or symlinked at the plist level fails closed.
  local plist="$1" executable="" script=""
  [[ -f "$plist" ]] || return 1
  [[ -L "$plist" ]] && return 1
  command -v /usr/bin/plutil >/dev/null 2>&1 || return 1
  executable="$(/usr/bin/plutil -extract Program raw -o - "$plist" 2>/dev/null)" ||
    executable="$(/usr/bin/plutil -extract ProgramArguments.0 raw -o - "$plist" 2>/dev/null)" || return 1
  [[ -n "$executable" ]] || return 1
  path_belongs_to_a_mail_install "$executable" executable && return 0
  case "$executable" in
    /bin/bash|/bin/sh|/bin/zsh)
      script="$(/usr/bin/plutil -extract ProgramArguments.1 raw -o - "$plist" 2>/dev/null)" || return 1
      path_belongs_to_a_mail_install "$script" script && return 0
      ;;
  esac
  return 1
}

restore_launchd_plist() {
  local previous="$1" destination="$2" staging="$3"
  if ! cp "$previous" "$staging" || ! mv -f "$staging" "$destination"; then
    rm -f "$staging"
    die "could not restore $destination; previous definition retained at $previous"
  fi
}

validate_launchd_plist_backup() {
  local backup="$1" label="$2"
  if [[ ! -f "$backup" || -L "$backup" ]] ||
     { [[ -x /usr/bin/plutil ]] && ! /usr/bin/plutil -lint -s -- "$backup"; } ||
     ! "$PYTHON_BIN" - "$backup" "$label" <<'PY'
import plistlib
import sys
from xml.parsers.expat import ExpatError

try:
    with open(sys.argv[1], "rb") as stream:
        plist = plistlib.load(stream)
except (OSError, ValueError, plistlib.InvalidFileException, ExpatError):
    raise SystemExit(1)
if not isinstance(plist, dict) or plist.get("Label") != sys.argv[2]:
    raise SystemExit(1)
PY
  then
    die "cannot reuse launchd backup $backup: expected a valid plist for $label"
  fi
}

enable_mail_autostart() {
  local kind=""
  if [[ "${NATIVE_MAIL_AUTOSTART_MANAGED_BY_INSTALL:-true}" != true ]]; then
    warn "ORRERY Mail autostart was not updated because the running deployment is not identifiable; existing trigger files and registrations were left untouched"
    return 0
  fi
  case "$(uname -s)" in
    Darwin) command -v launchctl >/dev/null 2>&1 && kind="launchd" ;;
    Linux)  command -v systemctl >/dev/null 2>&1 && kind="systemd-user" ;;
  esac
  # Never register a trigger that is already known to fail: mailctl reads env.sh
  # and dies if the service env is missing, and a unit that fails only at boot is
  # worse than no unit at all — nothing reports it until mail is silently absent.
  if [[ "$DRY_RUN" != true && ! -f "$MAIL_ENV" ]]; then
    warn "ORRERY Mail service env is missing ($MAIL_ENV); skipping the login trigger because it would fail at boot. Stop the mail server and re-run install.sh to render one, then mail will restart automatically."
    return 0
  fi

  if [[ -z "$kind" ]]; then
    # Say it out loud. A missing autostart is invisible until the machine
    # reboots, which is exactly how this gap survived on the maintainer's Mac.
    warn "no supported service manager found; ORRERY Mail will NOT restart after a reboot. Start it manually with: $BIN_DIR/agentstack-mailctl start"
    return 0
  fi

  # Compute the path first so the existing unit can be preserved. A launchd
  # definition is rendered to a staging path and only replaces the live file
  # after unload is proven; a failed re-registration must not cost the user the
  # trigger they already had — visible only at the next boot.
  local previous=""
  if [[ "$kind" == "launchd" ]]; then
    AGENT_MAIL_AUTOSTART_PATH="$HOME/Library/LaunchAgents/$MAIL_AUTOSTART_LABEL.plist"
  else
    AGENT_MAIL_AUTOSTART_PATH="$HOME/.config/systemd/user/$MAIL_AUTOSTART_LABEL.timer"
  fi
  local previous_service=""
  if [[ "$DRY_RUN" != true ]]; then
    # A failed launchd rollback may leave the candidate at the live path.
    # Keep the original definition until registration or restoration succeeds.
    if [[ "$kind" == "launchd" && ( -e "$AGENT_MAIL_AUTOSTART_PATH.prev" || -L "$AGENT_MAIL_AUTOSTART_PATH.prev" ) ]]; then
      previous="$AGENT_MAIL_AUTOSTART_PATH.prev"
      validate_launchd_plist_backup "$previous" "$MAIL_AUTOSTART_LABEL"
    elif [[ "$kind" != "launchd" && -f "$AGENT_MAIL_AUTOSTART_PATH" ]]; then
      previous="$AGENT_MAIL_AUTOSTART_PATH.prev"
      rm -f "$previous"
      cp "$AGENT_MAIL_AUTOSTART_PATH" "$previous"
    fi
  fi
  # The systemd timer is useless without the service it triggers: restoring only
  # the timer reports success while leaving nothing to activate.
  if [[ "$DRY_RUN" != true && "$kind" == "systemd-user" ]]; then
    local existing_service="$HOME/.config/systemd/user/$MAIL_AUTOSTART_LABEL.service"
    if [[ -f "$existing_service" ]]; then
      previous_service="$existing_service.prev"
      rm -f "$previous_service"
      cp "$existing_service" "$previous_service"
    fi
  fi

  # A launchd definition is rendered beside the live plist, not over it.  The
  # live path is only replaced after the domain proves the old job left, so a
  # TIMEOUT/UNOBSERVABLE retry cannot promote a new definition over the old one.
  local autostart_staging=""
  local AGENT_MAIL_AUTOSTART_STAGING_PATH=""
  if [[ "$DRY_RUN" != true && "$kind" == "launchd" ]]; then
    autostart_staging="$AGENT_MAIL_AUTOSTART_PATH.staging.$$"
    AGENT_MAIL_AUTOSTART_STAGING_PATH="$autostart_staging"
  fi

  render_mail_autostart_unit "$kind"

  if [[ "$DRY_RUN" == true ]]; then
    if [[ "$kind" == "launchd" ]]; then
      say "DRY-RUN would run: launchctl enable gui/$(id -u)/$MAIL_AUTOSTART_LABEL"
      say "DRY-RUN would run: launchctl bootout gui/$(id -u)/$MAIL_AUTOSTART_LABEL"
      say "DRY-RUN would wait for launchctl unload: gui/$(id -u)/$MAIL_AUTOSTART_LABEL"
      say "DRY-RUN would run: launchctl bootstrap gui/$(id -u) $AGENT_MAIL_AUTOSTART_PATH"
    else
      say "DRY-RUN would run: systemctl --user enable --now $MAIL_AUTOSTART_LABEL.timer"
    fi
    AGENT_MAIL_AUTOSTART_KIND="$kind"
    return 0
  fi

  if [[ "$kind" == "launchd" ]]; then
    local launchd_target="gui/$(id -u)/$MAIL_AUTOSTART_LABEL"
    local autostart_unload_rc=0
    if launchctl enable "$launchd_target"; then
      if [[ -z "$previous" && -f "$AGENT_MAIL_AUTOSTART_PATH" ]]; then
        previous="$AGENT_MAIL_AUTOSTART_PATH.prev"
        restore_launchd_plist "$AGENT_MAIL_AUTOSTART_PATH" "$previous" "$previous.staging.$$"
      fi
      launchctl bootout "$launchd_target" 2>/dev/null || true
      # Publish nothing until the same domain confirms the previous job left.
      wait_for_launchd_unload "$launchd_target" || autostart_unload_rc=$?
      if [[ "$autostart_unload_rc" -ne 0 ]]; then
        rm -f "$autostart_staging"
        if [[ "$autostart_unload_rc" -eq 1 ]]; then
          die "ORRERY Mail login trigger $MAIL_AUTOSTART_LABEL is still loaded after bootout; refusing to publish, bootstrap, or restore a second job"
        fi
        die "could not observe launchd domain gui/$(id -u) while unloading $MAIL_AUTOSTART_LABEL; refusing to assume it unloaded"
      fi
      # The old job is gone, so the live path can now be replaced atomically.
      if ! mv -f "$autostart_staging" "$AGENT_MAIL_AUTOSTART_PATH"; then
        rm -f "$autostart_staging"
        die "could not publish the new ORRERY Mail login trigger at $AGENT_MAIL_AUTOSTART_PATH"
      fi
      if launchctl bootstrap "gui/$(id -u)" "$AGENT_MAIL_AUTOSTART_PATH"; then
        AGENT_MAIL_AUTOSTART_KIND="launchd"
        [[ -n "$previous" ]] && rm -f "$previous"
        say "ORRERY Mail will restart at login ($MAIL_AUTOSTART_LABEL)"
        return 0
      fi
    else
      rm -f "$autostart_staging"
      AGENT_MAIL_AUTOSTART_PATH=""
      warn "could not enable the ORRERY Mail login trigger in launchd; the running Mail service continues without updating its login trigger"
      return 0
    fi

    # Registration failed.  Keep the old definition on disk and only put the
    # old job back after the domain proves it is unloaded.
    launchctl bootout "$launchd_target" 2>/dev/null || true
    local autostart_restore_rc=0
    wait_for_launchd_unload "$launchd_target" || autostart_restore_rc=$?
    if [[ "$autostart_restore_rc" -ne 0 ]]; then
      if [[ -n "$previous" && -f "$previous" ]]; then
        restore_launchd_plist "$previous" "$AGENT_MAIL_AUTOSTART_PATH" "$autostart_staging"
      fi
      rm -f "$autostart_staging"
      die "could not confirm $MAIL_AUTOSTART_LABEL unloaded (status $autostart_restore_rc); preserved the previous definition without rebooting it"
    fi
    rm -f "$autostart_staging"
    if [[ -n "$previous" ]]; then
      restore_launchd_plist "$previous" "$AGENT_MAIL_AUTOSTART_PATH" "$autostart_staging"
      if launchctl enable "$launchd_target" 2>/dev/null && \
         launchctl bootstrap "gui/$(id -u)" "$AGENT_MAIL_AUTOSTART_PATH" 2>/dev/null; then
        warn "kept the previous ORRERY Mail login trigger; the new one could not be registered"
        rm -f "$previous"
        AGENT_MAIL_AUTOSTART_KIND="launchd"
        return 0
      fi
    else
      rm -f "$AGENT_MAIL_AUTOSTART_PATH"
    fi
  else
    # `enable` (not `enable --now`): the server is already running from
    # start_native_mail, and a oneshot start here would only re-probe it.
    # An older install enabled the *service* directly; leave that symlink in
    # place and it keeps firing alongside the timer.
    systemctl --user disable "$MAIL_AUTOSTART_LABEL.service" 2>/dev/null || true
    # `enable` alone only writes the symlink — the timer does not start until the
    # next login, so a re-install would not supervise anything until then.
    if systemctl --user daemon-reload && \
       systemctl --user enable --now "$MAIL_AUTOSTART_LABEL.timer"
    then
      AGENT_MAIL_AUTOSTART_KIND="systemd-user"
      [[ -n "$previous" ]] && rm -f "$previous"
      [[ -n "$previous_service" ]] && rm -f "$previous_service"
      say "ORRERY Mail will restart at login ($MAIL_AUTOSTART_LABEL.timer)"
      return 0
    fi
    systemctl --user disable "$MAIL_AUTOSTART_LABEL.timer" 2>/dev/null || true
    rm -f "$AGENT_MAIL_AUTOSTART_PATH" "$AGENT_MAIL_AUTOSTART_SERVICE_PATH"
    if [[ -n "$previous" ]]; then
      mv "$previous" "$AGENT_MAIL_AUTOSTART_PATH"
      [[ -n "$previous_service" ]] && \
        mv "$previous_service" "$HOME/.config/systemd/user/$MAIL_AUTOSTART_LABEL.service"
      if [[ -f "$HOME/.config/systemd/user/$MAIL_AUTOSTART_LABEL.service" ]] && \
         systemctl --user daemon-reload 2>/dev/null && \
         systemctl --user enable --now "$MAIL_AUTOSTART_LABEL.timer" 2>/dev/null; then
        warn "kept the previous ORRERY Mail login trigger; the new one could not be registered"
        AGENT_MAIL_AUTOSTART_KIND="systemd-user"
        return 0
      fi
    fi
    # systemd caches unit files; without this the removed unit lingers in the
    # manager's view until something else reloads it.
    systemctl --user daemon-reload 2>/dev/null || true
  fi

  rm -f "${previous:-/nonexistent}" "${previous_service:-/nonexistent}" 2>/dev/null || true
  AGENT_MAIL_AUTOSTART_PATH=""
  warn "could not register the ORRERY Mail autostart unit; mail will NOT restart after a reboot. Start it manually with: $BIN_DIR/agentstack-mailctl start"
}

# --- ORRERY Mail watcher service ---------------------------------------------
# Unlike the mail autostart (a controller that exits), the watcher is the
# long-running process itself, so its unit is KeepAlive / Restart=always. It
# holds a single-instance lock (hooks/watch_agent_mail_signals.sh acquire_lock):
# a second copy exits 0 as a duplicate, which is why agent-start now checks the
# lock before starting its tmux fallback.
mail_watcher_environment() {
  cat <<ENVLIST
PATH=$PATH_VALUE
AGENTSTACK_MAIL_HOME=$MAIL_HOME
AGENTSTACK_SIGNALS_DIR=$SIGNALS_DIR
AGENTSTACK_RUNTIME_DIR=$RUNTIME_DIR
AGENTSTACK_RUNTIME_MODE=${AGENTSTACK_RUNTIME_MODE:-legacy}
AGENTSTACK_GLOBAL_SERVER_CONFIG=${AGENTSTACK_GLOBAL_SERVER_CONFIG:-}
ENVLIST
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" == fresh ]]; then
    printf 'AGENTSTACK_FRESH_SERVER_CONFIG=%s\n' "$AGENTSTACK_FRESH_SERVER_CONFIG"
    printf 'AGENTSTACK_PYTHON=%s\n' "$PYTHON_BIN"
  fi
} # end mail_watcher_environment

render_mail_watcher_unit() {
  local kind="$1"
  local watcher_script="$HOOKS_DIR/watch_agent_mail_signals.sh"
  local watcher_log="$RUNTIME_DIR/mail-watcher.log"
  if [[ "$kind" == "launchd" ]]; then
    AGENT_MAIL_WATCHER_PATH="$HOME/Library/LaunchAgents/$MAIL_WATCHER_LABEL.plist"
    local destination="${AGENT_MAIL_WATCHER_STAGING_PATH:-$AGENT_MAIL_WATCHER_PATH}"
    plan "render launchd plist $AGENT_MAIL_WATCHER_PATH (ORRERY Mail watcher)"
    [[ "$DRY_RUN" == true ]] && return 0
    mkdir -p "$HOME/Library/LaunchAgents"
    "$PYTHON_BIN" - \
      "$destination" "$MAIL_WATCHER_LABEL" \
      "$watcher_script" "$watcher_log" \
      "$(mail_watcher_environment)" <<'PY'
import pathlib
import plistlib
import sys

dst, label, script, logfile, env_blob = sys.argv[1:6]
env = {}
for line in env_blob.splitlines():
    if "=" in line:
        key, value = line.split("=", 1)
        env[key] = value

plist = {
    "Label": label,
    "ProgramArguments": ["/bin/bash", script],
    "RunAtLoad": True,
    # The watcher is the service: keep it alive and let ThrottleInterval pace
    # a crash loop instead of hammering tmux.
    "KeepAlive": True,
    "ThrottleInterval": 5,
    "StandardOutPath": logfile,
    "StandardErrorPath": logfile,
    "EnvironmentVariables": env,
}
if env.get('AGENTSTACK_RUNTIME_MODE')=='fresh':
    plist['ProgramArguments'] = ['/usr/bin/env','-u','AGENTSTACK_FRESH_CLIENT_CONTEXT',
        *plist['ProgramArguments'],'--fresh-config',env['AGENTSTACK_FRESH_SERVER_CONFIG']]
path = pathlib.Path(dst)
tmp = path.with_suffix(path.suffix + ".tmp")
tmp.write_bytes(plistlib.dumps(plist))
tmp.replace(path)
PY
    return 0
  fi

  AGENT_MAIL_WATCHER_PATH="$HOME/.config/systemd/user/$MAIL_WATCHER_LABEL.service"
  plan "render systemd user unit $AGENT_MAIL_WATCHER_PATH (ORRERY Mail watcher)"
  [[ "$DRY_RUN" == true ]] && return 0
  mkdir -p "$HOME/.config/systemd/user"
  {
    printf '[Unit]\nDescription=ORRERY Mail watcher\nAfter=network.target\n\n'
    printf '[Service]\nType=simple\n'
    "$PYTHON_BIN" - "$watcher_script" "$(mail_watcher_environment)" <<'PY_UNIT'
import sys

script, env_blob = sys.argv[1:3]


def quote(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


for line in env_blob.splitlines():
    if "=" in line:
        key, value = line.split("=", 1)
        print(f"Environment={key}={quote(value)}")
arguments='/bin/bash '+quote(script)
values=dict(line.split('=',1) for line in env_blob.splitlines() if '=' in line)
if values.get('AGENTSTACK_RUNTIME_MODE')=='fresh':
    arguments = '/usr/bin/env -u AGENTSTACK_FRESH_CLIENT_CONTEXT '+arguments+' --fresh-config '+quote(values['AGENTSTACK_FRESH_SERVER_CONFIG'])
print('ExecStart='+arguments)
PY_UNIT
    printf 'Restart=always\nRestartSec=5\n'
    printf 'StandardOutput=append:%s\nStandardError=append:%s\n\n' \
      "$watcher_log" "$watcher_log"
    printf '[Install]\nWantedBy=default.target\n'
  } > "$AGENT_MAIL_WATCHER_PATH.tmp"
  mv "$AGENT_MAIL_WATCHER_PATH.tmp" "$AGENT_MAIL_WATCHER_PATH"
} # end render_mail_watcher_unit

# Before 2026-10-05 the watcher lock defaulted to /tmp (shared by every
# account on the Mac). Updating leaves the new per-user default empty while a
# dir nobody will ever look at again lingers at the old /tmp path. Clear it
# only if it is this user's own: a still-running old watcher is terminated by
# the service restart below and cleans up its own lock via its EXIT trap, and
# a dir owned by someone else (a second account on the same Mac) is never
# touched here.
migrate_legacy_mail_watcher_lock() {
  # Overridable only so tests can point this at an isolated tmp path instead
  # of the real, machine-wide /tmp default; there is no reason to set this in
  # a real install.
  local legacy_dir="${AGENTSTACK_TEST_LEGACY_MAIL_WATCHER_LOCK_DIR:-/tmp/orrery-mail-watcher.lock}"
  [[ -e "$legacy_dir" ]] || return 0
  local owner_uid my_uid
  # -c (GNU/BusyBox) before -f (BSD): GNU's -f means "filesystem status", and
  # even when the %u directive itself is invalid it still prints the
  # filesystem's default report to stdout before failing, which then runs
  # into -c's output under `||` and corrupts the UID comparison (confirmed on
  # WSL, GNU coreutils 9.4, ext4). -c fails on BSD with nothing on stdout
  # (the error goes to stderr only), so it falls through to -f safely there.
  owner_uid="$(stat -c '%u' "$legacy_dir" 2>/dev/null || stat -f '%u' "$legacy_dir" 2>/dev/null || true)"
  my_uid="$(id -u)"
  [[ -n "$owner_uid" && "$owner_uid" == "$my_uid" ]] || return 0
  local pid=""
  [[ -f "$legacy_dir/watcher.pid" ]] && pid="$(head -n1 "$legacy_dir/watcher.pid" 2>/dev/null | tr -d '[:space:]')"
  if [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
    return 0
  fi
  plan "remove the leftover pre-2026-10-05 watcher lock $legacy_dir (owned by this user, no live process)"
  [[ "$DRY_RUN" == true ]] && return 0
  rm -rf "$legacy_dir"
  say "removed the leftover pre-2026-10-05 watcher lock $legacy_dir"
} # end migrate_legacy_mail_watcher_lock

# A watcher left behind by agent-start (tmux session `mail-watcher`) holds the
# single-instance lock; the managed unit would then exit as a duplicate on
# every restart until that session dies. Retire it before registering.
stop_tmux_mail_watcher() {
  local watcher_session="${AGENTSTACK_MAIL_WATCHER_SESSION:-mail-watcher}"
  command -v tmux >/dev/null 2>&1 || return 0
  if tmux has-session -t "=$watcher_session" 2>/dev/null; then
    tmux kill-session -t "=$watcher_session" 2>/dev/null || true
    say "stopped the tmux mail-watcher session; the service unit takes over"
  fi
} # end stop_tmux_mail_watcher

enable_mail_watcher() {
  local kind=""
  case "$(uname -s)" in
    Darwin) command -v launchctl >/dev/null 2>&1 && kind="launchd" ;;
    Linux)  command -v systemctl >/dev/null 2>&1 && kind="systemd-user" ;;
  esac
  if [[ -z "$kind" ]]; then
    warn "no supported service manager found; the ORRERY Mail watcher will only run while an agent started with $BIN_DIR/agent-start keeps its tmux session alive"
    return 0
  fi

  if [[ "$kind" == "launchd" ]]; then
    AGENT_MAIL_WATCHER_PATH="$HOME/Library/LaunchAgents/$MAIL_WATCHER_LABEL.plist"
  else
    AGENT_MAIL_WATCHER_PATH="$HOME/.config/systemd/user/$MAIL_WATCHER_LABEL.service"
  fi
  local previous=""
  if [[ "$DRY_RUN" != true ]]; then
    if [[ "$kind" == "launchd" && ( -e "$AGENT_MAIL_WATCHER_PATH.prev" || -L "$AGENT_MAIL_WATCHER_PATH.prev" ) ]]; then
      previous="$AGENT_MAIL_WATCHER_PATH.prev"
      validate_launchd_plist_backup "$previous" "$MAIL_WATCHER_LABEL"
    elif [[ "$kind" != "launchd" && -f "$AGENT_MAIL_WATCHER_PATH" ]]; then
      previous="$AGENT_MAIL_WATCHER_PATH.prev"
      rm -f "$previous"
      cp "$AGENT_MAIL_WATCHER_PATH" "$previous"
    fi
  fi
  local watcher_staging=""
  local AGENT_MAIL_WATCHER_STAGING_PATH=""
  if [[ "$DRY_RUN" != true && "$kind" == "launchd" ]]; then
    watcher_staging="$AGENT_MAIL_WATCHER_PATH.staging.$$"
    AGENT_MAIL_WATCHER_STAGING_PATH="$watcher_staging"
  fi

  render_mail_watcher_unit "$kind"
  migrate_legacy_mail_watcher_lock

  if [[ "$DRY_RUN" == true ]]; then
    if [[ "$kind" == "launchd" ]]; then
      say "DRY-RUN would run: launchctl bootstrap gui/$(id -u) $AGENT_MAIL_WATCHER_PATH"
    else
      say "DRY-RUN would run: systemctl --user enable --now $MAIL_WATCHER_LABEL.service"
    fi
    AGENT_MAIL_WATCHER_KIND="$kind"
    return 0
  fi

  if [[ "$kind" == "launchd" ]]; then
    local launchd_target="gui/$(id -u)/$MAIL_WATCHER_LABEL"
    local watcher_unload_rc=0
    if launchctl enable "$launchd_target"; then
      if [[ -z "$previous" && -f "$AGENT_MAIL_WATCHER_PATH" ]]; then
        previous="$AGENT_MAIL_WATCHER_PATH.prev"
        restore_launchd_plist "$AGENT_MAIL_WATCHER_PATH" "$previous" "$previous.staging.$$"
      fi
      stop_tmux_mail_watcher
      launchctl bootout "$launchd_target" 2>/dev/null || true
      # Publish the new watcher definition only after the old job is proven gone.
      wait_for_launchd_unload "$launchd_target" || watcher_unload_rc=$?
      if [[ "$watcher_unload_rc" -ne 0 ]]; then
        rm -f "$watcher_staging"
        if [[ "$watcher_unload_rc" -eq 1 ]]; then
          die "ORRERY Mail watcher $MAIL_WATCHER_LABEL is still loaded after bootout; refusing to publish, bootstrap, or restore a second job"
        fi
        die "could not observe launchd domain gui/$(id -u) while unloading $MAIL_WATCHER_LABEL; refusing to assume it unloaded"
      fi
      if ! mv -f "$watcher_staging" "$AGENT_MAIL_WATCHER_PATH"; then
        rm -f "$watcher_staging"
        die "could not publish the new ORRERY Mail watcher at $AGENT_MAIL_WATCHER_PATH"
      fi
      if launchctl bootstrap "gui/$(id -u)" "$AGENT_MAIL_WATCHER_PATH"; then
        # RunAtLoad does not fire when the bootstrap comes from a non-GUI
        # context (an ssh session on the Air: loaded, runs = 0, never started).
        # kickstart is idempotent for a job that is already running.
        launchctl kickstart "$launchd_target" 2>/dev/null || true
        AGENT_MAIL_WATCHER_KIND="launchd"
        [[ -n "$previous" ]] && rm -f "$previous"
        say "ORRERY Mail watcher runs under launchd ($MAIL_WATCHER_LABEL)"
        return 0
      fi
    else
      rm -f "$watcher_staging"
      AGENT_MAIL_WATCHER_PATH=""
      warn "could not enable the ORRERY Mail watcher in launchd; Mail notifications can continue through the tmux watcher started by $BIN_DIR/agent-start"
      return 0
    fi

    launchctl bootout "$launchd_target" 2>/dev/null || true
    local watcher_restore_rc=0
    wait_for_launchd_unload "$launchd_target" || watcher_restore_rc=$?
    if [[ "$watcher_restore_rc" -ne 0 ]]; then
      if [[ -n "$previous" && -f "$previous" ]]; then
        restore_launchd_plist "$previous" "$AGENT_MAIL_WATCHER_PATH" "$watcher_staging"
      fi
      rm -f "$watcher_staging"
      die "could not confirm $MAIL_WATCHER_LABEL unloaded (status $watcher_restore_rc); preserved the previous definition without rebooting it"
    fi
    rm -f "$watcher_staging"
    if [[ -n "$previous" ]]; then
      restore_launchd_plist "$previous" "$AGENT_MAIL_WATCHER_PATH" "$watcher_staging"
      if launchctl enable "$launchd_target" 2>/dev/null && \
         launchctl bootstrap "gui/$(id -u)" "$AGENT_MAIL_WATCHER_PATH" 2>/dev/null; then
        warn "kept the previous ORRERY Mail watcher unit; the new one could not be registered"
        rm -f "$previous"
        AGENT_MAIL_WATCHER_KIND="launchd"
        return 0
      fi
    else
      rm -f "$AGENT_MAIL_WATCHER_PATH"
    fi
  else
    stop_tmux_mail_watcher
    # `enable --now` leaves an already-running service on the old unit file;
    # restart so the rendered one is what actually runs.
    if systemctl --user daemon-reload && \
       systemctl --user enable --now "$MAIL_WATCHER_LABEL.service" && \
       systemctl --user restart "$MAIL_WATCHER_LABEL.service"
    then
      AGENT_MAIL_WATCHER_KIND="systemd-user"
      [[ -n "$previous" ]] && rm -f "$previous"
      say "ORRERY Mail watcher runs under systemd ($MAIL_WATCHER_LABEL.service)"
      return 0
    fi
    systemctl --user disable --now "$MAIL_WATCHER_LABEL.service" 2>/dev/null || true
    rm -f "$AGENT_MAIL_WATCHER_PATH"
    if [[ -n "$previous" ]]; then
      mv "$previous" "$AGENT_MAIL_WATCHER_PATH"
      if systemctl --user daemon-reload 2>/dev/null && \
         systemctl --user enable --now "$MAIL_WATCHER_LABEL.service" 2>/dev/null; then
        warn "kept the previous ORRERY Mail watcher unit; the new one could not be registered"
        AGENT_MAIL_WATCHER_KIND="systemd-user"
        return 0
      fi
    fi
    systemctl --user daemon-reload 2>/dev/null || true
  fi

  rm -f "${previous:-/nonexistent}" 2>/dev/null || true
  AGENT_MAIL_WATCHER_PATH=""
  warn "could not register the ORRERY Mail watcher unit; agents spawned from the dashboard will not receive Mail notifications until an agent started with $BIN_DIR/agent-start brings the watcher up"
} # end enable_mail_watcher

render_launchd_plist() {
  local plist="$HOME/Library/LaunchAgents/$LABEL.plist"
  local destination="${AGENTSTACK_DASHBOARD_STAGING_PATH:-$plist}"
  plan "render launchd plist $plist"
  if [[ "$DRY_RUN" != true ]]; then
    mkdir -p "$HOME/Library/LaunchAgents"
    # Values travel as arguments and are XML-escaped there: a path with `&`, `<`
    # or `"` (an Obsidian vault named "Research & Notes") broke the plist, and
    # launchd will not load a broken one (review of #146).
    local pairs=(
      __LABEL_PREFIX__ "$LABEL_PREFIX"
      __INSTALL_DIR__ "$DASHBOARD_DIR"
      __PYTHON__ "$PYTHON_BIN"
      __RUNTIME_MODE__ "${AGENTSTACK_RUNTIME_MODE:-legacy}"
      __GLOBAL_SERVER_CONFIG__ "${AGENTSTACK_GLOBAL_SERVER_CONFIG:-}"
      __PORT__ "$PORT"
      __DASHBOARD_ALLOWED_ORIGINS__ "${DASHBOARD_ALLOWED_ORIGINS_SETTING:-}"
      __MAIL_DB__ "$MAIL_DB"
      __MAIL_ENV__ "$MAIL_ENV"
      __MAIL_HOME__ "$MAIL_HOME"
      __MAIL_HTTP_BEARER_MODE__ "$MAIL_HTTP_BEARER_MODE"
      __SIGNALS_DIR__ "$SIGNALS_DIR"
      __MCP_URL__ "$MCP_URL"
      __TERMINAL__ "$TERMINAL"
      __AUTO_OPEN_CHILD__ "$AUTO_OPEN_CHILD_SETTING"
      __PROJECT_KEY__ "$PROJECT_KEY"
      __EXTRA_PROTECTED_ROOTS__ "$EXTRA_PROTECTED_ROOTS"
      __DELIVERABLE_ROOTS__ "$DELIVERABLE_ROOTS"
      __LANG__ "$LANG_SETTING"
      __MURMUR__ "$MURMUR_SETTING"
      __SPAWN_DIRS__ "$SPAWN_DIRS_SETTING"
      __SPAWN_ROOTS__ "$SPAWN_ROOTS_SETTING"
      __WORKTREE_ROOT__ "$WORKTREE_ROOT_SETTING"
      __CHILD_SANDBOX__ "$CHILD_SANDBOX_SETTING"
      __GEMINI_STANDALONE_SANDBOX__ "${GEMINI_STANDALONE_SANDBOX_SETTING:-}"
      __CODEX_CHILD_APPROVAL__ "$CODEX_CHILD_APPROVAL_SETTING"
      __CODEX_NETWORK__ "$CODEX_NETWORK_SETTING"
      __CHILD_DEFAULT_TOOLS__ "$CHILD_DEFAULT_TOOLS_SETTING"
      __CODEX_ADD_DIRS__ "$CODEX_ADD_DIRS_SETTING"
      __CHILD_RESUME_RETENTION_DAYS__ "$CHILD_RESUME_RETENTION_DAYS_SETTING"
      __CODEX_BIN__ "$CODEX_BIN_SETTING"
      __PORTRAITS_DIR__ "$PORTRAITS_DIR_SETTING"
      __CUSTOM_PORTRAITS__ "$CUSTOM_PORTRAITS_SETTING"
      __CODEX_MODELS__ "$CODEX_MODELS_SETTING"
      __CODEX_DEFAULT_MODEL__ "$CODEX_DEFAULT_MODEL_SETTING"
      __CODEX_DEFAULT_EFFORT__ "$CODEX_DEFAULT_EFFORT_SETTING"
      __HOOKS_DIR__ "$HOOKS_DIR"
      __RUNTIME_DIR__ "$RUNTIME_DIR"
      __PERSISTENT_PROFILES_DIR__ "$PERSISTENT_PROFILES_DIR"
      __DASHBOARD_LOG__ "$DASHBOARD_LOG"
      __DASHBOARD_LOG_MAX_BYTES__ "$DASHBOARD_LOG_MAX_BYTES"
      __DASHBOARD_LOG_BACKUPS__ "$DASHBOARD_LOG_BACKUPS"
      __DASHBOARD_RESTART_DELAY__ "$DASHBOARD_RESTART_DELAY"
      __MANAGED_AGENTS_FILE__ "$MANAGED_AGENTS_FILE"
      __DSH_NODE__ "$DSH_NODE"
      __MANAGED_SPAWN_CONFIG__ "$MANAGED_SPAWN_CONFIG_SETTING"
      __VAULT__ "$VAULT_SETTING"
      __PATH__ "$PATH_VALUE"
    )
    "$PYTHON_BIN" - "$REPO_ROOT/dashboard/agentdashboard.plist.template" "$destination" \
      "$CODEX_CHILD_CONFIG_OVERLAY_SETTING" "${pairs[@]}" <<'PY'
import os
import pathlib
import sys
import xml.sax.saxutils

src = pathlib.Path(sys.argv[1])
dst = pathlib.Path(sys.argv[2])
overlay = sys.argv[3]
pairs = sys.argv[4:]
repl = dict(zip(pairs[0::2], pairs[1::2]))
repl["__CLAUDE_MODELS__"] = os.environ.get("AGENTSTACK_CLAUDE_MODELS", "")
text = src.read_text(encoding="utf-8")
for key, value in repl.items():
    text = text.replace(key, xml.sax.saxutils.escape(value))
overlay_marker = "    <key>AGENTSTACK_CODEX_CHILD_APPROVAL</key>"
overlay_entry = (
    "    <key>AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY</key>\n"
    "    <string>"
    + xml.sax.saxutils.escape(overlay)
    + "</string>\n"
)
text = text.replace(overlay_marker, overlay_entry + overlay_marker)
if repl.get('__RUNTIME_MODE__')=='fresh':
    import json,plistlib
    data=plistlib.loads(text.encode())
    data['EnvironmentVariables'].update(json.loads(os.environ['AGENTSTACK_INSTALL_FRESH_ENV']))
    text=plistlib.dumps(data).decode()
tmp = dst.with_suffix(dst.suffix + ".tmp")
tmp.write_text(text, encoding="utf-8")
tmp.replace(dst)
PY
  fi
  SERVICE_PATH="$plist"
}

render_systemd_unit() {
  local dir="$HOME/.config/systemd/user"
  local unit="$dir/$LABEL.service"
  plan "render systemd user unit $unit"
  if [[ "$DRY_RUN" != true ]]; then
    mkdir -p "$dir"
    AGENTSTACK_INSTALL_EXTRA_PROTECTED_ROOTS="${EXTRA_PROTECTED_ROOTS-}" \
    AGENTSTACK_INSTALL_CODEX_DEFAULT_MODEL="${CODEX_DEFAULT_MODEL_SETTING:-}" \
    AGENTSTACK_INSTALL_CODEX_DEFAULT_EFFORT="${CODEX_DEFAULT_EFFORT_SETTING:-}" \
    AGENTSTACK_INSTALL_DASHBOARD_ORIGINS="${DASHBOARD_ALLOWED_ORIGINS_SETTING:-}" \
    AGENTSTACK_INSTALL_WSL_WT="$(command -v wt.exe || true)" \
    "$PYTHON_BIN" - "$unit" "$PYTHON_BIN" "$DASHBOARD_DIR" <<PY
import os
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
python_bin, dashboard_dir = sys.argv[2:]
env = {
    "AGENTSTACK_PYTHON": python_bin,
    "AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS": os.environ.get("AGENTSTACK_INSTALL_DASHBOARD_ORIGINS", ""),
    "AGENTSTACK_RUNTIME_MODE": "${AGENTSTACK_RUNTIME_MODE:-legacy}",
    "AGENTSTACK_GLOBAL_SERVER_CONFIG": "${AGENTSTACK_GLOBAL_SERVER_CONFIG:-}",
    "AGENTSTACK_PORT": "$PORT",
    "AGENTSTACK_LABEL_PREFIX": "$LABEL_PREFIX",
    "AGENTSTACK_MAIL_DB": "$MAIL_DB",
    "AGENTSTACK_MAIL_ENV": "$MAIL_ENV",
    "AGENTSTACK_MAIL_HOME": "$MAIL_HOME",
    "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "$MAIL_HTTP_BEARER_MODE",
    "AGENTSTACK_SIGNALS_DIR": "$SIGNALS_DIR",
    "AGENTSTACK_MCP_URL": "$MCP_URL",
    "AGENTSTACK_TERMINAL": "$TERMINAL",
    "AGENTSTACK_AUTO_OPEN_CHILD": "$AUTO_OPEN_CHILD_SETTING",
    "AGENTSTACK_WSL_ANCHOR": "${WSL_ANCHOR_SETTING:-1}",
    "AGENTSTACK_PROJECT_KEY": "$PROJECT_KEY",
    "AGENTSTACK_EXTRA_PROTECTED_ROOTS": os.environ["AGENTSTACK_INSTALL_EXTRA_PROTECTED_ROOTS"],
    "AGENTSTACK_DELIVERABLE_ROOTS": "$DELIVERABLE_ROOTS",
    "AGENTSTACK_LANG": "$LANG_SETTING",
    "AGENTSTACK_MURMUR": "$MURMUR_SETTING",
    "AGENTSTACK_SPAWN_DIRS": "$SPAWN_DIRS_SETTING",
    "AGENTSTACK_SPAWN_ROOTS": "$SPAWN_ROOTS_SETTING",
    "AGENTSTACK_WORKTREE_ROOT": "$WORKTREE_ROOT_SETTING",
    "AGENTSTACK_CHILD_SANDBOX": "$CHILD_SANDBOX_SETTING",
    "AGENTSTACK_GEMINI_STANDALONE_SANDBOX": "${GEMINI_STANDALONE_SANDBOX_SETTING:-}",
    "AGENTSTACK_CODEX_CHILD_APPROVAL": "$CODEX_CHILD_APPROVAL_SETTING",
    "AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY": "$CODEX_CHILD_CONFIG_OVERLAY_SETTING",
    "AGENTSTACK_CODEX_NETWORK": "$CODEX_NETWORK_SETTING",
    "AGENTSTACK_CHILD_DEFAULT_TOOLS": "$CHILD_DEFAULT_TOOLS_SETTING",
    "AGENTSTACK_CODEX_ADD_DIRS": "$CODEX_ADD_DIRS_SETTING",
    "AGENTSTACK_CHILD_RESUME_RETENTION_DAYS": "$CHILD_RESUME_RETENTION_DAYS_SETTING",
    "AGENTSTACK_CODEX_BIN": "$CODEX_BIN_SETTING",
    "AGENTSTACK_PORTRAITS_DIR": "$PORTRAITS_DIR_SETTING",
    "AGENTSTACK_CUSTOM_PORTRAITS": "$CUSTOM_PORTRAITS_SETTING",
    "AGENTSTACK_CLAUDE_MODELS": os.environ.get("AGENTSTACK_CLAUDE_MODELS", ""),
    "AGENTSTACK_CODEX_MODELS": "$CODEX_MODELS_SETTING",
    "AGENTSTACK_CODEX_DEFAULT_MODEL": os.environ["AGENTSTACK_INSTALL_CODEX_DEFAULT_MODEL"],
    "AGENTSTACK_CODEX_DEFAULT_EFFORT": os.environ["AGENTSTACK_INSTALL_CODEX_DEFAULT_EFFORT"],
    "AGENTSTACK_HOOKS_DIR": "$HOOKS_DIR",
    "AGENTSTACK_SKILLS_DIR": "$SKILLS_DIR",
    "AGENTSTACK_RUNTIME_DIR": "$RUNTIME_DIR",
    "AGENTSTACK_PERSISTENT_PROFILES_DIR": "$PERSISTENT_PROFILES_DIR",
    "AGENTSTACK_MANAGED_AGENTS_FILE": "$MANAGED_AGENTS_FILE",
    "AGENTSTACK_DSH_NODE": "$DSH_NODE",
    "AGENTSTACK_MANAGED_SPAWN_CONFIG": "$MANAGED_SPAWN_CONFIG_SETTING",
    "AGENTSTACK_DASHBOARD_LOG": "$DASHBOARD_LOG",
    "AGENTSTACK_DASHBOARD_LOG_MAX_BYTES": "$DASHBOARD_LOG_MAX_BYTES",
    "AGENTSTACK_DASHBOARD_LOG_BACKUPS": "$DASHBOARD_LOG_BACKUPS",
    "AGENTSTACK_DASHBOARD_RESTART_DELAY": "$DASHBOARD_RESTART_DELAY",
    "AGENTSTACK_VAULT": "$VAULT_SETTING",
    "PATH": "$PATH_VALUE",
}
# The user manager starts without the WSL login shell. Preserve the distro
# name and, when present, the directory containing the Windows Terminal shim.
if distro := os.environ.get("WSL_DISTRO_NAME"):
    env["WSL_DISTRO_NAME"] = distro
    wt_dir = os.path.dirname(os.environ["AGENTSTACK_INSTALL_WSL_WT"])
    if wt_dir and wt_dir not in env["PATH"].split(os.pathsep):
        env["PATH"] += os.pathsep + wt_dir
if env['AGENTSTACK_RUNTIME_MODE']=='fresh':
    env.update(__import__('json').loads(os.environ['AGENTSTACK_INSTALL_FRESH_ENV']))
def esc(v):
    # Numeric characters avoid double interpretation by this shell heredoc.
    # Environment= performs systemd percent specifier expansion, not $ expansion.
    return (str(v).replace("%", "%%").replace(chr(92), chr(92) * 2)
            .replace(chr(34), chr(92) + chr(34))
            .replace(chr(10), chr(92) + "n").replace(chr(13), chr(92) + "r")
            .replace(chr(9), chr(92) + "t"))
lines = [
    "[Unit]",
    "Description=ORRERY Telemetry dashboard",
    "After=network.target",
    "",
    "[Service]",
    "Type=simple",
    f"WorkingDirectory={esc(dashboard_dir)}",
]
for key, value in env.items():
    lines.append(f'Environment="{key}={esc(value)}"')
lines.extend([
    f'ExecStart=":{esc(python_bin)}" "{esc(os.path.join(dashboard_dir, "service_runner.py"))}"',
    # The runner shuts down the server. A tmux server launched by the dashboard
    # may share its cgroup and must survive a dashboard restart.
    "KillMode=process",
    "Restart=always",
    "RestartSec=5",
    "",
    "[Install]",
    "WantedBy=default.target",
    "",
])
tmp = path.with_suffix(path.suffix + ".tmp")
tmp.write_text("\\n".join(lines), encoding="utf-8")
tmp.replace(path)
PY
  fi
  SERVICE_PATH="$unit"
}

restart_mobile_relay() {
  [[ -e "$INSTALL_DIR/mobile.json" || -L "$INSTALL_DIR/mobile.json" ]] || return 0
  local args=(--install-dir "$INSTALL_DIR")
  [[ "$DRY_RUN" != true ]] || args+=(--dry-run)
  if ! "$PYTHON_BIN" -B "$SCRIPT_DIR/lib/mobile_relay_restart.py" "${args[@]}"; then
    warn "the updated mobile relay could not be restarted"
  fi
}

restart_codex_app_bridge() {
  local bridge="$INSTALL_DIR/integrations/codex_app"
  [[ "$TIER" != tier0 && -f "$bridge/install-state.json" &&
     -f "$REPO_ROOT/integrations/codex_app/plugin/scripts/run-mcp.sh" ]] || return 0
  local args=(--install-dir "$bridge")
  [[ "$DRY_RUN" != true ]] || args+=(--dry-run)
  if ! "$PYTHON_BIN" -B "$SCRIPT_DIR/lib/codex_app_bridge_restart.py" "${args[@]}"; then
    warn "the updated Codex App Bridge could not be restarted"
  fi
}

report_codex_hook_review() {
  local codex_home="${CODEX_HOME:-$HOME/.codex}"
  [[ "${CODEX_CONTEXT_AVAILABLE:-0}" == 1 && -x "$CODEX_BIN_SETTING" && -d "$codex_home" ]] || return 0
  if [[ -f "$codex_home/.orrery-source-home" ]] || \
     [[ "$(basename "$codex_home")" == *.codex-home && "$(basename "$(dirname "$codex_home")")" == "child-agents" ]]; then
    return 0
  fi
  local output="" status=0
  output="$(env CLAUDECODE=1 AGENTSTACK_RESERVED_IDENTITY=1 AGENTSTACK_CODEX_BIN="$CODEX_BIN_SETTING" \
    "$CHILD_SHELL" -lc "$CODEX_CHILD_PATH_SETUP"'; exec "$0" "$@"' \
    "$PYTHON_BIN" -B "$SCRIPT_DIR/codex-reservation-status.py" \
    --codex-binary "$CODEX_BIN_SETTING" --codex-home "$codex_home" --cwd "$PWD" --lifecycle-only)" || status=$?
  [[ -z "$output" ]] || printf '%s\n' "$output"
  if [[ "$status" -ne 0 ]] || \
     [[ -n "$output" && "$output" != *"All "*"trusted"* ]] || \
     [[ -z "$output" && "${CODEX_PLUGIN_INSTALLED:-false}" == true ]]; then
    local launch_command
    launch_command="$(printf '%q' "$CODEX_BIN_SETTING")"
    [[ -z "${PROJECT_KEY:-}" ]] || launch_command+=" -C $(printf '%q' "$PROJECT_KEY")"
    printf 'Next: %s\n' "$launch_command"
    printf '%s\n' 'Open /hooks, review/approve the ORRERY hooks once, then start a new Codex process.'
  fi
}

start_service() {
  local kind="$1"
  local launchd_target=""
  case "$kind" in
    launchd)
      local dashboard_staging=""
      local AGENTSTACK_DASHBOARD_STAGING_PATH=""
      if [[ "$DRY_RUN" != true ]]; then
        dashboard_staging="$HOME/Library/LaunchAgents/$LABEL.plist.staging.$$"
        AGENTSTACK_DASHBOARD_STAGING_PATH="$dashboard_staging"
      fi
      render_launchd_plist
      launchd_target="gui/$(id -u)/$LABEL"
      if [[ "$DRY_RUN" == true ]]; then
        say "DRY-RUN would run: launchctl enable $launchd_target"
        say "DRY-RUN would run: launchctl bootout $launchd_target"
        say "DRY-RUN would wait for launchctl unload: $launchd_target"
        say "DRY-RUN would run: launchctl bootstrap gui/$(id -u) $SERVICE_PATH"
        say "DRY-RUN would run: launchctl kickstart $launchd_target"
        say "DRY-RUN note: supervised background mode requires confirmation that"
        say "  $LABEL is unloaded from gui/$(id -u). An unreachable domain stops the install."
        ACTIVE_SERVICE_KIND="launchd"
        return
      fi
      # A GUI domain can disappear while the user is logged in (for example
      # while the display is asleep), so the bootstrap operation itself is the
      # capability probe. Never infer availability from login metadata.
      if launchctl enable "$launchd_target"; then
        launchctl bootout "$launchd_target" 2>/dev/null || true
        local dashboard_unload_rc=0
        wait_for_launchd_unload "$launchd_target" || dashboard_unload_rc=$?
        if [[ "$dashboard_unload_rc" -ne 0 ]]; then
          rm -f "$dashboard_staging"
          if [[ "$dashboard_unload_rc" -eq 1 ]]; then
            die "dashboard job $LABEL is still loaded after bootout; refusing to publish, bootstrap, or start a second supervisor"
          fi
          die "could not observe launchd domain gui/$(id -u) while unloading $LABEL; refusing to publish its plist or start supervised background beside an unknown job"
        fi
        if ! mv -f "$dashboard_staging" "$SERVICE_PATH"; then
          rm -f "$dashboard_staging"
          die "could not publish the dashboard plist at $SERVICE_PATH"
        fi
        if launchctl bootstrap "gui/$(id -u)" "$SERVICE_PATH" && \
           launchctl kickstart "$launchd_target"
        then
          ACTIVE_SERVICE_KIND="launchd"
          return
        fi
      else
        rm -f "$dashboard_staging"
      fi
      launchctl bootout "$launchd_target" 2>/dev/null || true
      local dashboard_fallback_rc=0
      wait_for_launchd_unload "$launchd_target" || dashboard_fallback_rc=$?
      if [[ "$dashboard_fallback_rc" -ne 0 ]]; then
        die "could not confirm dashboard job $LABEL unloaded (status $dashboard_fallback_rc); refusing to remove its plist or start supervised background beside it"
      fi
      # The domain just proved the job gone; remove the live plist before
      # starting supervised background, or the next login starts launchd's copy
      # beside the background process.
      rm -f "$SERVICE_PATH"
      warn "launchd could not bootstrap $LABEL in gui/$(id -u); falling back to supervised background mode"
      SERVICE_FALLBACK_USED=true
      start_supervised_background || die "dashboard could not be started in supervised background mode"
      ;;
    systemd-user)
      require_systemd_dashboard_slot
      if [[ "$DRY_RUN" != true ]]; then
        stop_supervised_background || die "could not hand over the dashboard to systemd"
      fi
      render_systemd_unit
      if [[ "$DRY_RUN" == true ]]; then
        plan "stop any previous supervised background dashboard before switching to systemd"
        run systemctl --user daemon-reload
        run systemctl --user enable -- "$LABEL.service"
        run systemctl --user restart -- "$LABEL.service"
        ACTIVE_SERVICE_KIND="systemd-user"
        return
      fi
      if systemctl --user daemon-reload && \
         systemd_dashboard_probe >/dev/null && \
         systemctl --user enable -- "$LABEL.service" && \
         systemctl --user restart -- "$LABEL.service" && \
         verify_dashboard_service && systemctl --user is-active --quiet -- "$LABEL.service"
      then
        ACTIVE_SERVICE_KIND="systemd-user"
        return
      fi
      warn "systemd user service setup failed; falling back to supervised background mode"
      remove_systemd_dashboard
      SERVICE_HEALTHY=false
      SERVICE_FALLBACK_USED=true
      start_supervised_background || die "dashboard could not be started in supervised background mode"
      ;;
    nohup)
      if [[ "${PREFLIGHT_OS:-}" == "Linux" && -f "$HOME/.config/systemd/user/$LABEL.service" ]] && dashboard_under_wsl; then
        if [[ "$DRY_RUN" == true ]]; then
          plan "disable previous dashboard systemd unit after verifying ownership"
        else
          remove_systemd_dashboard
        fi
      fi
      start_supervised_background || true
      ;;
    *)
      warn "unknown service kind '$kind'; dashboard was not started"
      ACTIVE_SERVICE_KIND="manual"
      SERVICE_PATH=""
      ;;
  esac
}

start_supervised_background() {
  SERVICE_PATH="$RUNTIME_DIR/dashboard.pid"
  ACTIVE_SERVICE_KIND="nohup"
  plan "start dashboard in supervised background mode, pidfile $SERVICE_PATH"
  if [[ "$DRY_RUN" == true ]]; then
    return 0
  fi
  mkdir -p "$RUNTIME_DIR"
  stop_supervised_background || return 1
  (
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    # Legacy ROOTS is retained for direct hooks, never service configuration.
    unset AGENTSTACK_PROTECTED_ROOTS
    AGENTSTACK_DASHBOARD_SELF_RESTART=1 \
      nohup "$PYTHON_BIN" "$DASHBOARD_DIR/service_runner.py" >> "$DASHBOARD_LOG" 2>&1 &
    echo $! > "$SERVICE_PATH"
  )
  local supervisor_pid
  supervisor_pid="$(sed -n '1p' "$SERVICE_PATH" 2>/dev/null || true)"
  if [[ ! "$supervisor_pid" =~ ^[0-9]+$ ]] || ! kill -0 "$supervisor_pid" 2>/dev/null; then
    warn "could not start the supervised background dashboard"
    rm -f "$SERVICE_PATH"
    ACTIVE_SERVICE_KIND="manual"
    SERVICE_PATH=""
    return 1
  fi
}

supervised_pid_matches_state() {
  local pid="$1" state_file="$RUNTIME_DIR/dashboard-service.json"
  [[ -f "$state_file" ]] || return 1
  "$PYTHON_BIN" - "$state_file" "$pid" <<'PY'
import json
import pathlib
import sys

try:
    state = json.loads(pathlib.Path(sys.argv[1]).read_text())
    recorded = int(state.get("supervisor_pid", 0))
    expected = int(sys.argv[2])
except (AttributeError, json.JSONDecodeError, OSError, TypeError, ValueError):
    raise SystemExit(1)
raise SystemExit(0 if recorded == expected else 1)
PY
}

supervised_pid_runs_dashboard() {
  local command_line
  command_line="$(ps -ww -o command= -p "$1" 2>/dev/null)" || return 1
  [[ "$command_line" == *" $DASHBOARD_DIR/service_runner.py" ]]
}

stop_supervised_background() {
  local pid attempts=0
  pid="$(sed -n '1p' "$RUNTIME_DIR/dashboard.pid" 2>/dev/null || true)"
  if [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
    if ! supervised_pid_runs_dashboard "$pid" || \
       { [[ "$pid" != "$MANAGED_SUPERVISED_PID" ]] && ! supervised_pid_matches_state "$pid"; }; then
      warn "refusing to stop unverified process $pid from $RUNTIME_DIR/dashboard.pid"
      ACTIVE_SERVICE_KIND="manual"
      SERVICE_PATH=""
      return 1
    fi
    say "stopping supervised background dashboard with pid $pid before replacement"
    kill "$pid" 2>/dev/null || true
    while kill -0 "$pid" 2>/dev/null && [[ "$attempts" -lt 50 ]]; do
      sleep 0.1
      attempts=$((attempts + 1))
    done
    if kill -0 "$pid" 2>/dev/null; then
      kill -KILL "$pid" 2>/dev/null || true
    fi
    attempts=0
    while port_in_use && [[ "$attempts" -lt 50 ]]; do
      sleep 0.1
      attempts=$((attempts + 1))
    done
    if port_in_use; then
      warn "supervised background dashboard did not release port $PORT"
      ACTIVE_SERVICE_KIND="manual"
      SERVICE_PATH=""
      return 1
    fi
  fi
  rm -f "$RUNTIME_DIR/dashboard.pid"
}

verify_dashboard_service() {
  plan "verify dashboard API responds at http://127.0.0.1:$PORT/api/version"
  if [[ "$DRY_RUN" == true ]]; then
    return
  fi
  if "$PYTHON_BIN" "$REPO_ROOT/dashboard/systemd_dashboard.py" ready "$PORT"; then
    SERVICE_HEALTHY=true
    say "dashboard healthy: http://127.0.0.1:$PORT/api/version"
  else
    SERVICE_HEALTHY=false
    warn "dashboard service did not become healthy; install files and managed blocks were still completed"
    warn "inspect $DASHBOARD_LOG and start the dashboard manually"
    return 1
  fi
}

configure_gemini_after_provider() {
  safe_merge_gemini_mcp || \
    warn "Gemini Mail MCP setup failed; install continues. Run $BIN_DIR/agentstack-gemini-setup --mcp after fixing the reported error."
  run_managed_setup "Gemini AGENTS.md" "agentstack-gemini-setup" --print-instructions --instructions-only || \
    warn "Gemini AGENTS.md setup failed; install continues. Run $BIN_DIR/agentstack-gemini-setup --instructions-only after fixing the reported error."
}

install_gemini_provider() {
  if [[ "$TIER" == tier0 ]]; then
    return 0
  fi
  plan "install Gemini integration files and record ownership"
  if [[ "$DRY_RUN" == true ]]; then
    if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" != fresh ]]; then
      plan "Gemini Mail uses its own consent, or reuses the Claude answer when both are new; AGENTS.md uses the normal managed-setup preview and prompt"
    fi
    return 0
  fi
  # Gemini records ownership before activating its entry point. On a fresh
  # install, first record the core and the Mail services that already exist.
  # The normal manifest write after dashboard startup adds its actual service.
  if [[ ! -e "$MANIFEST" && ! -L "$MANIFEST" ]]; then
    write_manifest manual "" "${AGENT_MAIL_SERVICE_KIND:-}" "${AGENT_MAIL_SERVICE_PATH:-}"
  fi
  AGENTSTACK_PYTHON="$PYTHON_BIN" /bin/bash "$SCRIPT_DIR/install-gemini-provider.sh" \
    --install-dir "$INSTALL_DIR"
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" != fresh ]]; then
    configure_gemini_after_provider
  fi
}

write_manifest() {
  plan "write manifest $MANIFEST"
  plan "distribute inactive native harness examples; keep existing files"
  if [[ "$DRY_RUN" == true ]]; then
    return
  fi
  local service_kind="$1"
  local service_path="$2"
  local mail_service_kind="${3:-}"
  local mail_service_path="${4:-}"
  local tmp="$MANIFEST.tmp" mail_update=""
  # `instance_origin_key_v1` describes the Mail build that is running (or is
  # about to run), not the checkout.  A kept/reused/rolled-back old build is
  # compared against this checkout's Mail package tree; anything we cannot
  # prove is recorded as absent rather than assumed.
  local mail_origin_capable=false repo_head="" mail_origin_metadata=""
  mail_origin_metadata="$(dirname "${NATIVE_MAIL_DEPLOYMENT:-/nonexistent}")/mail-origin.json"
  repo_head="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)"
  # The source id defaults to HEAD even when the running deployment could not
  # be identified, and an explicit venv or an external package tree is not this
  # checkout just because its id happens to match HEAD.  Require all three
  # proofs before claiming the origin rule.
  if [[ "${NATIVE_MAIL_DEPLOYMENT_IDENTIFIED:-false}" == true &&
        -z "${NATIVE_MAIL_VENV_EXPLICIT:-}" &&
        "${NATIVE_MAIL_PACKAGE_SOURCE:-}" == "$REPO_ROOT/packages/agentstack_mail" &&
        -n "${NATIVE_MAIL_SERVICE_ROOT:-}" &&
        "${NATIVE_MAIL_VENV:-}" == "$NATIVE_MAIL_SERVICE_ROOT"/candidates/* &&
        -f "${NATIVE_MAIL_DEPLOYMENT:-}" &&
        -n "${NATIVE_MAIL_VENV:-}" &&
        -f "$NATIVE_MAIL_VENV/.orrery-venv-origin.json" &&
        -n "$repo_head" ]] &&
     grep -Fq '"managed_checkout_build":true' "$mail_origin_metadata" &&
     grep -Fq '"managed_checkout_build":true' "$NATIVE_MAIL_VENV/.orrery-venv-origin.json"; then
    if [[ "${NATIVE_MAIL_SOURCE_ID:-}" == "$repo_head" ]]; then
      mail_origin_capable=true
    elif declare -F mail_package_unchanged >/dev/null 2>&1 && \
         mail_package_unchanged "${NATIVE_MAIL_SOURCE_ID:-}" "$repo_head"; then
      mail_origin_capable=true
    fi
  fi
  if [[ -n "$MAIL_UPDATE_RESULT" ]]; then
    # Through the environment as JSON: the reason is free text and must not
    # be spliced into the Python source below.
    mail_update="$("$PYTHON_BIN" -c 'import json, sys; keys = sys.argv[1::2]; print(json.dumps(dict(zip(keys, sys.argv[2::2]))))' \
      result "$MAIL_UPDATE_RESULT" reason "$MAIL_UPDATE_REASON" \
      mode "$MAIL_UPDATE_MODE" reason_code "$MAIL_RESULT_CODE" outage_seconds "$MAIL_UPDATE_OUTAGE_SECONDS" \
      previous_service_env "${OLD_NATIVE_MAIL_ENV:-}" previous_candidate_venv "${OLD_NATIVE_MAIL_VENV:-}" \
      requested_service_env "${NEW_NATIVE_MAIL_ENV:-}" requested_candidate_venv "${NEW_NATIVE_MAIL_VENV:-}" \
      database_backup "$MAIL_UPDATE_BACKUP")"
  fi
  AGENTSTACK_INSTALL_EXTRA_PROTECTED_ROOTS="${EXTRA_PROTECTED_ROOTS-}" \
  AGENTSTACK_INSTALL_MAIL_ORIGIN_CAPABLE="$mail_origin_capable" \
  AGENTSTACK_INSTALL_MAIL_UPDATE="$mail_update" \
  AGENTSTACK_INSTALL_FRESH_ENV="${AGENTSTACK_INSTALL_FRESH_ENV:-}" \
  AGENTSTACK_INSTALL_DASHBOARD_PYTHON="$PYTHON_BIN" \
  AGENTSTACK_INSTALL_CODEX_DEFAULT_MODEL="${CODEX_DEFAULT_MODEL_SETTING:-}" \
  AGENTSTACK_INSTALL_CODEX_DEFAULT_EFFORT="${CODEX_DEFAULT_EFFORT_SETTING:-}" \
  AGENTSTACK_INSTALL_GEMINI_MODEL="${GEMINI_MODEL_SETTING:-}" \
  AGENTSTACK_INSTALL_GEMINI_EFFORT="${GEMINI_EFFORT_SETTING:-}" \
  AGENTSTACK_INSTALL_DASHBOARD_ORIGINS="${DASHBOARD_ALLOWED_ORIGINS_SETTING:-}" \
  "$PYTHON_BIN" - "$tmp" "$service_kind" "$service_path" \
    "$mail_service_kind" "$mail_service_path" "$AGENT_MAIL_NAME_CAPABILITY_JSON" \
    "${AGENT_MAIL_AUTOSTART_KIND:-}" "${AGENT_MAIL_AUTOSTART_PATH:-}" \
    "$MAIL_AUTOSTART_LABEL" "${AGENT_MAIL_AUTOSTART_SERVICE_PATH:-}" \
    "${AGENT_MAIL_WATCHER_KIND:-}" "${AGENT_MAIL_WATCHER_PATH:-}" \
    "$MAIL_WATCHER_LABEL" "$NATIVE_MAIL_DEPLOYMENT_IDENTIFIED" \
    "$NATIVE_MAIL_ENROLL_AVAILABLE" "$NATIVE_MAIL_AUTOSTART_MANAGED_BY_INSTALL" \
    "$CLAUDE_SKILLS_DIR" "$CODEX_SKILLS_DIR" "$GEMINI_SKILLS_DIR" \
    "$SCRIPT_DIR/lib/install_examples.py" "$REPO_ROOT" "$MANIFEST" <<PY
import importlib.util
import json
import os
import pathlib
import runpy
import shutil
import time
import sys

out = pathlib.Path(sys.argv[1])
manifest_path = pathlib.Path(sys.argv[22])
import fcntl
# Use a stable inode across atomic manifest replacements.
manifest_lock = os.open(manifest_path.parent, os.O_RDONLY | os.O_DIRECTORY)
fcntl.flock(manifest_lock, fcntl.LOCK_EX)
service_kind = sys.argv[2]
service_path = sys.argv[3]
mail_service_kind = sys.argv[4]
mail_service_path = sys.argv[5]
requested_name_honoring = json.loads(sys.argv[6])
mail_autostart_kind = sys.argv[7]
mail_autostart_path = sys.argv[8]
mail_autostart_label = sys.argv[9]
mail_autostart_service_path = sys.argv[10]
mail_watcher_kind = sys.argv[11]
mail_watcher_path = sys.argv[12]
mail_watcher_label = sys.argv[13]
mail_deployment_identified = sys.argv[14] == "true"
mail_enrollment_available = sys.argv[15] == "true"
mail_autostart_managed = sys.argv[16] == "true"
install_dir = pathlib.Path("$INSTALL_DIR")
# Skill discovery paths are data, not Python source. In particular CODEX_HOME
# may contain quotes or literal backslashes that Python would otherwise parse.
skill_dirs = tuple(pathlib.Path(raw) for raw in sys.argv[17:20])
owned_files = []
for rel in ("hooks", "skills", "dashboard", "bin", "codex", "claude", "integrations"):
    base = install_dir / rel
    if base.exists():
        for path in base.rglob("*"):
            if path == install_dir / "dashboard" / "annotations.json":
                # Pre-runtime releases wrote user state into the payload tree.
                # It is migrated before payload installation and is never an
                # installer-owned file if a best-effort cleanup leaves it here.
                continue
            if path.is_file() or path.is_symlink():
                owned_files.append(str(path))
# Only these fresh preparation files are core-owned; other templates/scripts
# under the install root may belong to the operator or optional installers.
for rel in ("templates/fresh/claude/CLAUDE.md", "templates/fresh/codex/AGENTS.md",
            "scripts/codex_plugin_trust.py", "scripts/build-codex-app-marketplace.py",
            "scripts/lib/scope_migrate_apply.py"):
    path = install_dir / rel
    if path.is_file() or path.is_symlink():
        owned_files.append(str(path))
version_path = install_dir / "VERSION"
if version_path.is_file() or version_path.is_symlink():
    owned_files.append(str(version_path))
owned_files.extend([str(pathlib.Path("$ENV_FILE")), str(pathlib.Path("$MANIFEST"))])
if service_path:
    owned_files.append(service_path)
if mail_autostart_path:
    owned_files.append(mail_autostart_path)
if mail_autostart_service_path:
    owned_files.append(mail_autostart_service_path)
if mail_watcher_path:
    owned_files.append(mail_watcher_path)
for raw in ("$NATIVE_MAIL_ENV", "$NATIVE_MAIL_RUNNER", "$NATIVE_MAIL_DEPLOYMENT"):
    path = pathlib.Path(raw)
    if path.is_file() or path.is_symlink():
        owned_files.append(str(path))
previous = (json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest_path.is_file() and not manifest_path.is_symlink() else {})
merge_result_path = pathlib.Path("$SAFE_MERGE_RESULT_FILE")
settings_merge = previous.get("settings_merge")
if merge_result_path.exists():
    # The merge result includes ownership for earlier settings targets.
    settings_merge = json.loads(merge_result_path.read_text(encoding="utf-8"))
    owned_files.append(str(merge_result_path))
mcp_merge_result_path = pathlib.Path("$MCP_MERGE_RESULT_FILE")
claude_mcp_merge = None
if mcp_merge_result_path.exists():
    claude_mcp_merge = json.loads(
        mcp_merge_result_path.read_text(encoding="utf-8")
    )
    owned_files.append(str(mcp_merge_result_path))
skills = runpy.run_path(str(pathlib.Path(sys.argv[21]) / "bin/lib/bundled_skill_links.py"))
previous_skill_records = previous.get("skill_links", []) + previous.get("skill_copies", [])
skill_records = list(skills["records"](install_dir, previous_skill_records))
skill_paths = set(previous.get("protected_skill_paths", []))
# Existing discovery entries without receipts include user skills and links
# replaced while being published. Keep them outside generic payload ownership.
skill_names = [file.parent.name for file in (install_dir / "skills").glob("*/SKILL.md") if file.is_file()]
for directory in skill_dirs:
    for name in skill_names:
        path = directory / name
        if path.is_symlink() or path.exists():
            skill_paths.add(str(path))
skill_paths = {alias for path in skill_paths for alias in skills["path_aliases"](path)}
for record in [*previous_skill_records, *skill_records]:
    skill_paths.update(skills["record_paths"](record))
owned_files = [raw for raw in owned_files if not skills["protected_path"](raw, skill_paths)]
managed_skills = [record for record in skill_records if skills["check"](install_dir, record) == "owned"]
discovery_order = {directory.absolute(): index for index, directory in enumerate(skill_dirs)}
managed_skills.sort(key=lambda row: (discovery_order.get(pathlib.Path(row["path"]).parent, len(skill_dirs)),
                                     row["path"]))
# Old uninstallers only understand links. Keep copies protected from generic unlink.
skill_links = [row for row in managed_skills if "link_id" in row]
verified = {alias for record in skill_links for alias in skills["path_aliases"](record["path"])}
protected_skill_paths = sorted(str(path) for path in skill_paths - verified)
owned_files.extend(record["path"] for record in skill_links if not record.get("native"))
owned_files = sorted(dict.fromkeys(owned_files))
owned_dir_paths = {
    install_dir / rel
    for rel in ("hooks", "skills", "dashboard", "bin", "runtime", "backups")
}
owned_dir_paths.add(install_dir)
for raw in owned_files:
    path = pathlib.Path(raw)
    try:
        path.relative_to(install_dir)
    except ValueError:
        # Service definitions live outside the install tree; their parent
        # directories belong to the user/system and are never installer-owned.
        continue
    parent = path.parent
    while True:
        owned_dir_paths.add(parent)
        if parent == install_dir:
            break
        parent = parent.parent
owned_dirs = sorted(str(path) for path in owned_dir_paths)
services = []
if service_kind == "launchd":
    services.append({"kind": "launchd", "label": "$LABEL", "path": service_path})
elif service_kind == "systemd-user":
    services.append({"kind": "systemd-user", "unit": "$LABEL.service", "path": service_path,
                     "interpreter": os.environ["AGENTSTACK_INSTALL_DASHBOARD_PYTHON"]})
elif service_kind == "nohup":
    services.append({"kind": "nohup", "pidfile": service_path})
if mail_service_kind == "nohup" and mail_service_path:
    services.append({"kind": "nohup", "pidfile": mail_service_path, "role": "ORRERY Mail"})
# Recorded so uninstall.sh tears the autostart unit down through the same
# services loop it already uses for the dashboard.
if mail_autostart_kind == "launchd" and mail_autostart_path:
    services.append({"kind": "launchd", "label": mail_autostart_label,
                     "path": mail_autostart_path, "role": "agent-mail-autostart"})
elif mail_autostart_kind == "systemd-user" and mail_autostart_path:
    # The timer is the enabled unit; the service it triggers is a plain file.
    services.append({"kind": "systemd-user", "unit": f"{mail_autostart_label}.timer",
                     "path": mail_autostart_path, "role": "agent-mail-autostart"})
if mail_watcher_kind == "launchd" and mail_watcher_path:
    services.append({"kind": "launchd", "label": mail_watcher_label,
                     "path": mail_watcher_path, "role": "mail-watcher"})
elif mail_watcher_kind == "systemd-user" and mail_watcher_path:
    services.append({"kind": "systemd-user", "unit": f"{mail_watcher_label}.service",
                     "path": mail_watcher_path, "role": "mail-watcher"})
manifest = {
    "schema_version": 1,
    "tool": "claude-agent-stack",
    "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "install_dir": "$INSTALL_DIR",
    "repo_root": "$REPO_ROOT",
    "tier": "$TIER",
    "safe_merge_performed": bool(
        settings_merge
        and settings_merge.get("operation") == "merge"
        and settings_merge.get("changed")
    ),
    "settings_merge": settings_merge,
    "claude_mcp_merge": claude_mcp_merge,
    "agent_mail": {
        "requested_name_honoring": requested_name_honoring,
    },
    "env": {
        "AGENTSTACK_PORT": "$PORT",
        "AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS": os.environ.get("AGENTSTACK_INSTALL_DASHBOARD_ORIGINS", ""),
        "AGENTSTACK_LABEL_PREFIX": "$LABEL_PREFIX",
        "AGENTSTACK_PROJECT_KEY": "$PROJECT_KEY",
        "AGENTSTACK_EXTRA_PROTECTED_ROOTS": os.environ["AGENTSTACK_INSTALL_EXTRA_PROTECTED_ROOTS"],
        "AGENTSTACK_DELIVERABLE_ROOTS": "$DELIVERABLE_ROOTS",
        "AGENTSTACK_LANG": "$LANG_SETTING",
        "AGENTSTACK_MURMUR": "$MURMUR_SETTING",
        "AGENTSTACK_SPAWN_DIRS": "$SPAWN_DIRS_SETTING",
        "AGENTSTACK_SPAWN_ROOTS": "$SPAWN_ROOTS_SETTING",
        "AGENTSTACK_WORKTREE_ROOT": "$WORKTREE_ROOT_SETTING",
        "AGENTSTACK_CODEX_SANDBOX": "$CODEX_SANDBOX_SETTING",
        "AGENTSTACK_CHILD_SANDBOX": "$CHILD_SANDBOX_SETTING",
        "AGENTSTACK_GEMINI_STANDALONE_SANDBOX": "${GEMINI_STANDALONE_SANDBOX_SETTING:-}",
        "AGENTSTACK_CODEX_CHILD_APPROVAL": "$CODEX_CHILD_APPROVAL_SETTING",
        "AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY": "$CODEX_CHILD_CONFIG_OVERLAY_SETTING",
        "AGENTSTACK_CODEX_NETWORK": "$CODEX_NETWORK_SETTING",
        "AGENTSTACK_CHILD_DEFAULT_TOOLS": "$CHILD_DEFAULT_TOOLS_SETTING",
        "AGENTSTACK_CODEX_ADD_DIRS": "$CODEX_ADD_DIRS_SETTING",
        "AGENTSTACK_CHILD_RESUME_RETENTION_DAYS": "$CHILD_RESUME_RETENTION_DAYS_SETTING",
        "AGENTSTACK_CODEX_BIN": "$CODEX_BIN_SETTING",
        "AGENTSTACK_PORTRAITS_DIR": "$PORTRAITS_DIR_SETTING",
        "AGENTSTACK_CUSTOM_PORTRAITS": "$CUSTOM_PORTRAITS_SETTING",
        "AGENTSTACK_CLAUDE_MODELS": os.environ.get("AGENTSTACK_CLAUDE_MODELS", ""),
        "AGENTSTACK_CODEX_MODELS": "$CODEX_MODELS_SETTING",
    "AGENTSTACK_CODEX_DEFAULT_MODEL": os.environ["AGENTSTACK_INSTALL_CODEX_DEFAULT_MODEL"],
    "AGENTSTACK_CODEX_DEFAULT_EFFORT": os.environ["AGENTSTACK_INSTALL_CODEX_DEFAULT_EFFORT"],
    "AGENTSTACK_GEMINI_MODEL": os.environ["AGENTSTACK_INSTALL_GEMINI_MODEL"],
    "AGENTSTACK_GEMINI_EFFORT": os.environ["AGENTSTACK_INSTALL_GEMINI_EFFORT"],
        "AGENTSTACK_DSH_NODE": "$DSH_NODE",
        "AGENTSTACK_MANAGED_SPAWN_CONFIG": "$MANAGED_SPAWN_CONFIG_SETTING",
        "AGENTSTACK_MAIL_LAUNCHD_LABEL": "$MAIL_LAUNCHD_LABEL_SETTING",
        "AGENTSTACK_HOOKS_DIR": "$HOOKS_DIR",
        "AGENTSTACK_SKILLS_DIR": "$SKILLS_DIR",
        "AGENTSTACK_RUNTIME_DIR": "$RUNTIME_DIR",
        "AGENTSTACK_PERSISTENT_PROFILES_DIR": "$PERSISTENT_PROFILES_DIR",
        "AGENTSTACK_DASHBOARD_LOG": "$DASHBOARD_LOG",
        "AGENTSTACK_DASHBOARD_LOG_MAX_BYTES": "$DASHBOARD_LOG_MAX_BYTES",
        "AGENTSTACK_DASHBOARD_LOG_BACKUPS": "$DASHBOARD_LOG_BACKUPS",
        "AGENTSTACK_DASHBOARD_RESTART_DELAY": "$DASHBOARD_RESTART_DELAY",
        "AGENTSTACK_MAIL_DB": "$MAIL_DB",
        "AGENTSTACK_MAIL_ENV": "$MAIL_ENV",
        "AGENTSTACK_MAIL_HOME": "$MAIL_HOME",
        "AGENTSTACK_SIGNALS_DIR": "$SIGNALS_DIR",
        "AGENTSTACK_MCP_URL": "$MCP_URL",
        "AGENTSTACK_CLAUDE_JSON": "$CLAUDE_JSON",
        "AGENTSTACK_TERMINAL": "$TERMINAL",
        "AGENTSTACK_AUTO_OPEN_CHILD": "$AUTO_OPEN_CHILD_SETTING",
    },
    "owned_files": owned_files,
    "owned_dirs": owned_dirs,
    "managed_harness_roots": [str(p.parent) for h in ("dsh", "hermes")
                              for p in (install_dir / "harnesses" / h).glob("*/.orrery-managed-install.json")
                              if json.loads(p.read_text()).get("complete") is True],
    "gemini_skills_dir": str(skill_dirs[2].absolute()),
    "skill_links": skill_links,
    "skill_copies": [row for row in managed_skills if "file_id" in row],
    "protected_skill_paths": protected_skill_paths,
    "services": services,
    "backups": [
        merge.get("backup")
        for merge in (settings_merge, claude_mcp_merge)
        if merge and merge.get("backup")
    ],
    "settings_backups": [settings_merge.get("backup")] if settings_merge and settings_merge.get("backup") else [],
    "retained_paths": [
        path for path in (
            "$MAIL_DIR",
            "$MAIL_HOME",
            "$MAIL_DB",
            "$MAIL_ENV",
            "$RUNTIME_DIR",
            "$PERSISTENT_PROFILES_DIR",
            "$CONNECTIONS_DIR",
        ) if path
    ],
    "purge_paths": [
        "$MAIL_DIR",
        "$MAIL_HOME",
        "$RUNTIME_DIR",
        "$PERSISTENT_PROFILES_DIR",
        "$CONNECTIONS_DIR",
    ],
    "notes": [
        "Tier1 user-settings merge is JSON-parser based, explicit-confirm only, and manifest recorded.",
        "Claude and Codex use symlinks. Antigravity receives local SKILL.md copies. Existing conflicts are preserved.",
        "Dashboard service logs persist under runtime with bounded rotation and crash restart diagnostics.",
        "Claude MCP user config uses an explicit-confirm, fixed-name structural merge.",
    ],
}
manifest["agent_mail"]["provider"] = "agentstack"
manifest["agent_mail"]["state_root"] = "$NATIVE_MAIL_STATE_ROOT"
manifest["agent_mail"]["candidate_venv"] = "$NATIVE_MAIL_VENV"
old_mail = previous.get("agent_mail") or {}
rollback = old_mail.get("candidate_venv")
if rollback == manifest["agent_mail"]["candidate_venv"]:
    rollback = old_mail.get("previous_candidate_venv") or (old_mail.get("update") or {}).get("previous_candidate_venv")
manifest["agent_mail"]["previous_candidate_venv"] = rollback
manifest["agent_mail"]["service_env"] = "$NATIVE_MAIL_ENV"
manifest["agent_mail"]["deployment_metadata"] = "$NATIVE_MAIL_DEPLOYMENT"
manifest["agent_mail"]["enroll_bin"] = "$NATIVE_MAIL_ENROLL_BIN"
manifest["agent_mail"]["deployment_identified"] = mail_deployment_identified
manifest["agent_mail"]["enrollment_available"] = mail_enrollment_available
instruction_root = pathlib.Path("$INSTALL_DIR") / "backups" / "instruction-migration"
manifest["instruction_receipts"] = [str(p) for p in instruction_root.glob("*/*/receipt.json") if p.is_file() and not p.is_symlink()]
manifest["agent_mail"]["autostart_managed_by_this_install"] = mail_autostart_managed
mail_update = json.loads(os.environ.get("AGENTSTACK_INSTALL_MAIL_UPDATE") or "null")
if mail_update:
    # The last --update-mail outcome. "rolled-back" and "not-switched" mean the
    # deployment above is the one that was already running.
    manifest["agent_mail"]["update"] = mail_update
# Capabilities this deployment actually provides.  The Dashboard code is
# installed from this checkout, but the Mail origin rule belongs to the build
# that is running or will start next; an unproven old build must not claim it.
origin_capable = os.environ.get("AGENTSTACK_INSTALL_MAIL_ORIGIN_CAPABLE") == "true"
manifest["installed_capabilities"] = {
    "instance_origin_key_v1": origin_capable,
    "dashboard_instance_resume_v1": True,
}
# The Dashboard is installed from this checkout, so its next start carries the
# resume generation. Record it on the component so the reader does not have to
# trust a Mail-owned map for a Dashboard-owned capability.
manifest.setdefault("components", {})["dashboard"] = {
    "installed_capabilities": {
        "dashboard_instance_resume_v1": True,
    },
}


def _resolved_tool(name):
    import shutil, stat

    found = shutil.which(name)
    if not found:
        return None
    try:
        candidate = pathlib.Path(os.path.abspath(found))
        candidate_info = candidate.lstat()
        real = candidate.resolve(strict=True)
        info = real.stat()
    except OSError:
        return None
    if stat.S_ISLNK(candidate_info.st_mode):
        if candidate_info.st_uid not in (0, os.getuid()):
            return None
        try:
            parent_info = candidate.parent.stat()
        except OSError:
            return None
        if parent_info.st_mode & 0o002:
            return None
    if not real.is_file() or not os.access(real, os.X_OK):
        return None
    if info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
        return None
    # A world-writable ancestor lets another account replace the whole
    # directory, so a safe 0755 file under a 0777 parent is still not a
    # trusted tool. Standard Homebrew directories (0775, owned by the user or
    # root) and sticky system directories such as /tmp are allowed.
    for start in (candidate.parent, real.parent):
        ancestor = start
        while True:
            try:
                parent_info = ancestor.stat()
            except OSError:
                return None
            if ancestor != ancestor.parent and parent_info.st_uid not in (0, os.getuid()):
                return None
            if parent_info.st_mode & 0o002 and not parent_info.st_mode & 0o1000:
                return None
            if ancestor == ancestor.parent:
                break
            ancestor = ancestor.parent
    # Record the stable path found on PATH (for example
    # /opt/homebrew/bin/tmux), not the versioned Cellar target a brew
    # upgrade removes. Checks re-verify the link and its target each time.
    return str(candidate)


manifest["resolved_tools"] = {
    # Only tools that this platform actually uses. An inapplicable manager
    # (launchctl on Linux, systemd on macOS) must not look like a broken path.
    name: _resolved_tool(name)
    for name in (("tmux", "lsof", "launchctl") if sys.platform == "darwin"
                 else ("tmux", "lsof", "systemd-run", "systemctl"))
    if shutil.which(name)
}
codex_app_dir = install_dir / "integrations" / "codex_app"
if codex_app_dir.is_dir() and not codex_app_dir.is_symlink():
    bridge_manifest = codex_app_dir / "install-state.json"
    manifest.setdefault("integrations", {})["codex_app"] = {
        "install_dir": str(codex_app_dir),
        "mode": "bridge" if bridge_manifest.is_file() else "child-mcp-proxy",
        "bridge_manifest": str(bridge_manifest) if bridge_manifest.is_file() else "",
    }
manifest["env"].update({
    "AGENTSTACK_MAIL_DIR": "$NATIVE_MAIL_SERVICE_ROOT",
    "AGENTSTACK_MAIL_STATE_ROOT": "$NATIVE_MAIL_STATE_ROOT",
    "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "$MAIL_HTTP_BEARER_MODE",
    "AGENTSTACK_MAIL_ENROLL_BIN": "$NATIVE_MAIL_ENROLL_BIN",
})
# Publish inactive examples only now, after service/settings processing. The
# helper commits ownership with this manifest or cleans up this run's new,
# unchanged examples on a normal failure; existing examples are retained.
example_spec = importlib.util.spec_from_file_location("install_examples", sys.argv[20])
example_module = importlib.util.module_from_spec(example_spec)
example_spec.loader.exec_module(example_module)
if os.environ.get('AGENTSTACK_INSTALL_FRESH_ENV'):
    manifest['env'].update(json.loads(os.environ['AGENTSTACK_INSTALL_FRESH_ENV']))
example_module.write_manifest(manifest, manifest_path, repo=sys.argv[21], python=sys.executable)
PY
}

report_protection_settings() {
  printf 'extra protected roots: source=%s value=%q destination=%s:AGENTSTACK_EXTRA_PROTECTED_ROOTS\n' \
    "$EXTRA_PROTECTED_ROOTS_SOURCE" "$EXTRA_PROTECTED_ROOTS" "$ENV_FILE"
  if [[ "$PROTECTION_MIGRATION" == true ]]; then
    if [[ "$DRY_RUN" == true ]]; then
      say "would migrate installed AGENTSTACK_PROTECTED_ROOTS to AGENTSTACK_EXTRA_PROTECTED_ROOTS once; no files written"
    else
      say "migrating installed AGENTSTACK_PROTECTED_ROOTS to AGENTSTACK_EXTRA_PROTECTED_ROOTS once"
    fi
  fi
}

protection_restart_guidance() {
  if [[ "$PRESERVE_LEGACY_PROTECTED_ROOTS" != true &&
        ( "$INSTALLED_EXTRA_STATE" == absent || "$EXTRA_PROTECTED_ROOTS" == "$INSTALLED_EXTRA_PROTECTED_ROOTS" ) ]]; then
    return 0
  fi
  warn "Protection cutover: finish work or release active reservations before changing roots; restart affected coordinated sessions together because relative reservation names can change."
}

ensure_peer_mail_created_at_file() {
  local cfg_path="$1"
  [[ -n "$cfg_path" && -f "$cfg_path" && ! -L "$cfg_path" ]] || return 0
  local mode="apply"
  if [[ "${DRY_RUN:-false}" == true ]]; then
    mode="dry-run"
  fi
  local rc=0
  "$PYTHON_BIN" - "$cfg_path" "$mode" <<'PY' || rc=$?
import json
import os
import pathlib
import sys
import tempfile
import time

cfg_path = pathlib.Path(sys.argv[1])
mode = sys.argv[2]
try:
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
except Exception:
    sys.exit(0)
if not isinstance(data, dict):
    sys.exit(0)
existing = data.get("created_at")
if type(existing) is int and existing >= 0:
    sys.exit(0)
if mode == "dry-run":
    sys.exit(10)
data["created_at"] = int(time.time())
try:
    file_mode = cfg_path.stat().st_mode & 0o777
except OSError:
    file_mode = 0o600
payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
fd, tmp_name = tempfile.mkstemp(dir=str(cfg_path.parent), prefix=f".{cfg_path.name}.", suffix=".tmp")
try:
    try:
        os.fchmod(fd, file_mode)
    except AttributeError:
        os.chmod(tmp_name, file_mode)
    with os.fdopen(fd, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_name, cfg_path)
except Exception:
    try:
        os.unlink(tmp_name)
    except OSError:
        pass
    raise
PY
  if [[ "$rc" -eq 10 ]]; then
    plan "record created_at timestamp in $cfg_path"
    return 0
  fi
  return "$rc"
}

ensure_peer_mail_created_at() {
  local explicit_cfg="${AGENTSTACK_MAIL_PEER_CONFIG:-}"
  local default_cfg=""
  if [[ -n "$explicit_cfg" ]]; then
    ensure_peer_mail_created_at_file "$explicit_cfg"
  fi
  if [[ -n "${MAIL_DB:-}" ]]; then
    default_cfg="$(dirname "$MAIL_DB")/peer-mail.json"
    if [[ "$default_cfg" != "$explicit_cfg" ]]; then
      ensure_peer_mail_created_at_file "$default_cfg"
    fi
  fi
}

main() {
  validate_repo_assets
  # Select once before installer probes or lifecycle actions. Live/global
  # cutover is still a later operator procedure, never a legacy install.
  if [[ "$RUNTIME_MODE_SETTING" == fresh ]]; then
    export AGENTSTACK_RUNTIME_MODE=fresh
  else
    . "$REPO_ROOT/bin/lib/global-client-loader.sh"
    ags_client_bootstrap "$ENV_FILE" --literal --system "$@" || return $?
    ags_client_select && _ags_install_rc=0 || _ags_install_rc=$?
    if [[ "$_ags_install_rc" == 0 ]]; then
      printf '%s\n' GLOBAL_INSTALL_REQUIRES_PR7 >&2
      return 2
    fi
    [[ "$_ags_install_rc" == 125 ]] || return "$_ags_install_rc"
  fi
  resolve_codex_install_setting
  say "ORRERY Telemetry core installer"
  say "tier: $TIER"
  say "install dir: $INSTALL_DIR"
  say "project key: $PROJECT_KEY"
  report_protection_settings
  protection_restart_guidance
  if [[ "$RESET_SETTINGS" == 1 ]]; then
    say "settings: reset (not inherited from the existing env.sh)"
  fi
  say "dashboard port: $PORT"
  say "label prefix: $LABEL_PREFIX"
  say "terminal: $TERMINAL"
  say "ORRERY Mail MCP URL: $MCP_URL"
  say "spawn dirs: ${SPAWN_DIRS_SETTING:-(default: the project key, then ~)}"
  say "spawn roots: ${SPAWN_ROOTS_SETTING:-(default: \$HOME)}"
  say "worktree root: $WORKTREE_ROOT_SETTING"
  say "automatically open child terminals: $AUTO_OPEN_CHILD_SETTING (set AGENTSTACK_AUTO_OPEN_CHILD=0 on reinstall to disable auto-open while keeping Deck Open tmux)"
  report_setting_changes
  say "child sandbox: $CHILD_SANDBOX_SETTING"
  say "Gemini standalone sandbox: ${GEMINI_STANDALONE_SANDBOX_SETTING:-inherit}"
  say "codex child approval: $CODEX_CHILD_APPROVAL_SETTING"
  say "codex child config overlay: ${CODEX_CHILD_CONFIG_OVERLAY_SETTING:-(disabled)}"
  say "codex network: $CODEX_NETWORK_SETTING"
  say "child default tools: ${CHILD_DEFAULT_TOOLS_SETTING:-none}"
  if [[ -n "${CODEX_CONTEXT_NOTE:-}" ]]; then
    say "codex bin: ($CODEX_CONTEXT_NOTE)"
  else
    say "codex bin: ${CODEX_BIN_SETTING:-(not found on PATH; Codex spawns will fail until --codex-bin is set)}"
  fi
  say "codex add dirs: ${CODEX_ADD_DIRS_SETTING:-(none beyond project, spawn dirs/roots, install dir, worktrees, ~/.claude, ~/.codex)}"
  say "Claude/Codex child resume retention: $CHILD_RESUME_RETENTION_DAYS_SETTING day(s)"
  validate_assume_yes
  if ! run_preflight; then
    exit 1
  fi
  # Validate before copying assets, writing settings or changing services.
  # Pass the new setting as data, never interpolate it into Python source.
  "$PYTHON_BIN" - "$REPO_ROOT/dashboard/legacy_http_admission.py" "$DASHBOARD_ALLOWED_ORIGINS_SETTING" <<'PY'
import runpy, sys
runpy.run_path(sys.argv[1])["configured_origins"](sys.argv[2])
PY
  say "additional dashboard origins: ${DASHBOARD_ALLOWED_ORIGINS_SETTING:-(none; loopback only)}"
  validate_codex_child_overlay
  if [[ "$TIER" == "tier1" ]]; then
    say "Tier1 will show MCP and user-settings dry-run diffs before any merge."
  elif [[ "$TIER" == "tier2" ]]; then
    say "Phase 3a note: Tier2 project enable is a placeholder; no project settings are modified."
  fi
  check_dependencies
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" == fresh ]]; then prepare_fresh_install; fi
  if [[ "$PREFLIGHT_OS" == "Linux" ]]; then
    SYSTEMD_DASHBOARD_PREVIOUS_PYTHON="$(agentstack_installed_env_value AGENTSTACK_PYTHON "$ENV_FILE")"
  fi
  local service_kind
  service_kind="$(detect_service_kind)"
  if [[ "$service_kind" == "systemd-user" ]]; then
    require_systemd_dashboard_slot
  fi
  check_port
  # A legacy listener can answer health_check but report its database relative
  # to its own working directory. Honor the explicit retirement choice before
  # treating that listener as a reusable ORRERY Mail service.
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" != fresh ]]; then retire_legacy_mail_services; fi
  resolve_native_mail_connection
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" != fresh ]]; then
    align_project_key_with_instance_descriptor
  fi
  if ! check_agent_mail_provisioning_dependencies; then
    exit 1
  fi
  report_scope_migration_plan
  # detect_service_kind knows which manager to try, not whether it will work:
  # the bootstrap below is the capability probe. Say "planned" so a dry-run,
  # which never reaches that probe, cannot be read as a promise.
  say "planned service mode: $service_kind (falls back to supervised background if it cannot start)"
  create_layout
  migrate_legacy_annotations
  migrate_legacy_dashboard_log
  install_payload
  install_codex_plugin
  prepare_operator_capability
  if [[ "$WITH_MOBILE_PUSH" == true ]]; then
    local mobile_push_args=(--install "$INSTALL_DIR" --python "$PYTHON_BIN"
      --requirements "$SCRIPT_DIR/mobile-push-requirements.txt")
    [[ "$DRY_RUN" != true ]] || mobile_push_args+=(--dry-run)
    "$PYTHON_BIN" "$SCRIPT_DIR/lib/mobile_push_install.py" "${mobile_push_args[@]}"
  fi
  install_dsh_presentation
  install_managed_harnesses
  install_claude_skill_links
  install_codex_skill_links
  install_gemini_skill_links
  render_installed_templates
  ensure_native_agentstack_mail
  ensure_peer_mail_created_at
  say "ORRERY Mail requested-name handling: honored (passthrough)"
  write_enrollment_connection_profile
  write_env_file
  mail_update_disarm_switch
  # After write_env_file: the unit runs `agentstack-mailctl start`, which reads
  # env.sh. Registering it earlier would fire RunAtLoad against a config that
  # does not exist yet. This is outside ensure_native_agentstack_mail on purpose
  # — that function returns early when a healthy server is already running, which
  # is precisely the case for every existing user re-running install.sh to
  # update, and they need the autostart most.
  enable_mail_autostart
  enable_mail_watcher
  report_wsl_anchor
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" != fresh ]]; then
    safe_merge_claude_mcp
    safe_merge_settings
    safe_managed_doc_setups
  fi
  install_gemini_provider
  start_service "$service_kind"
  write_manifest "${ACTIVE_SERVICE_KIND:-manual}" "${SERVICE_PATH:-}" \
    "${AGENT_MAIL_SERVICE_KIND:-}" "${AGENT_MAIL_SERVICE_PATH:-}"
  if [[ "$SERVICE_HEALTHY" != true ]] && ! verify_dashboard_service && [[ "$service_kind" == "systemd-user" ]]; then
    die "dashboard failed to become ready after systemd migration"
  fi
  restart_mobile_relay
  restart_codex_app_bridge
  if [[ "$DRY_RUN" == true ]]; then
    say "Dry-run complete: no files were written."
  else
    say "Install complete: $URL"
    say "Manifest: $MANIFEST"
    say "Dashboard log: $DASHBOARD_LOG"
    report_codex_hook_review
    say "Run doctor: $BIN_DIR/agentstack-doctor"
    say "Verify operation: $BIN_DIR/agentstack-selftest"
    if [[ "$SERVICE_FALLBACK_USED" == true ]]; then
      say "Service mode: supervised background (launchd/systemd unavailable)"
    fi
    if [[ "$SERVICE_HEALTHY" != true ]]; then
      say "Dashboard was not started. Manual supervised start:"
      say "  . $ENV_FILE"
      say "  AGENTSTACK_DASHBOARD_SELF_RESTART=1 nohup $PYTHON_BIN $DASHBOARD_DIR/service_runner.py >> $DASHBOARD_LOG 2>&1 &"
      say "  echo \$! > $RUNTIME_DIR/dashboard.pid"
    fi
    if [[ "$TIER" != "tier0" ]]; then
      report_managed_instructions
    fi
  fi
  protection_restart_guidance
  case "$MAIL_UPDATE_RESULT" in
    not-switched|rolled-back)
      if [[ "$MAIL_UPDATE_MODE" == auto ]]; then
        print_mail_stale_notice
        # auto chose not to, or could not, switch: the install itself is done
        # and Mail is serving its previous build.
        warn "ORRERY Mail was not updated ($MAIL_UPDATE_RESULT): $MAIL_UPDATE_REASON"
        warn "ORRERY Mail still runs $NATIVE_MAIL_ENV; to retry at a time you choose: install.sh --update-mail"
        print_mail_result
        return 0
      fi
      # The rest of the install finished against the build that is serving, but
      # what was asked for did not happen: exit non-zero so nobody reads this
      # run as an update.
      printf 'error: ORRERY Mail update %s: %s\n' "$MAIL_UPDATE_RESULT" "$MAIL_UPDATE_REASON" >&2
      printf 'error: ORRERY Mail still runs %s\n' "$NATIVE_MAIL_ENV" >&2
      exit 1
      ;;
  esac
  print_mail_stale_notice
  print_mail_result
}

# A Mail older than this checkout that this run did not replace: say what that
# costs, how to update, the risk of updating and the recovery, before the
# result line (which stays the last line of stdout).
print_mail_stale_notice() {
  local from="${OLD_NATIVE_MAIL_SOURCE_ID:-}" to="${NEW_NATIVE_MAIL_SOURCE_ID:-}"
  [[ "$DRY_RUN" != true && -n "$from" && -n "$to" && "$from" != "$to" ]] || return 0
  case "${MAIL_UPDATE_RESULT:-$MAIL_RESULT}" in
    kept|refused|not-switched|rolled-back) ;;
    *) return 0 ;;
  esac
  echo
  "$PYTHON_BIN" "$SCRIPT_DIR/lib/mail_update_notice.py" stale --running "$from" --to "$to" \
    --repo "$REPO_ROOT" --mcp-url "$MCP_URL" || true
  echo
}

# An ordinary dry run previews the scope plan and preserves its install exit
# policy. Updaters use --scope-migration-preflight for the strict exit code.
report_scope_migration_plan() {
  [[ "$DRY_RUN" == true ]] || return 0
  [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" != fresh ]] || return 0
  [[ "$TIER" != tier0 ]] || return 0
  local args=(plan --home "$INSTALL_DIR" --mail-mode "$MAIL_UPDATE_MODE")
  if [[ -n "$MAIL_UPDATE_MODE_EXPLICIT" && "$MAIL_UPDATE_MODE" == keep ]]; then
    args+=(--keep-explicit)
  fi
  [[ -z "${MAIL_DB:-}" ]] || args+=(--mail-db "$MAIL_DB")
  [[ -z "${MCP_URL:-}" ]] || args+=(--fresh-mcp-url "$MCP_URL")
  say ""
  say "Scope migration preflight (read-only):"
  local rc=0
  "$PYTHON_BIN" "$REPO_ROOT/bin/lib/scope_migrate.py" "${args[@]}" || rc=$?
  if [[ "$rc" -ne 0 ]]; then
    say "scope-migration: plan is not ready (exit $rc); this dry run still changed nothing."
  fi
  return 0
}

# The last line about ORRERY Mail, for setup.sh/update.sh to read instead of
# prose: key=value pairs, no value contains a space, reason is a fixed code.
#   mail-result: <installed|switched|kept|unchanged|refused|rolled-back> mode=<m> from=<id> to=<id> running=<id> outage_s=<n> reason=<code>
# from: the build serving before this run (empty when none, or unidentified).
# to: the build this checkout would deploy. running: the build serving now --
# to after a switch, from after kept/refused/rolled-back. A run that dies
# (rollback failed, --update-mail refused) or is interrupted prints no line
# and exits non-zero; a reader must treat a missing line as a failure.
# A dry run prints the same fields as `mail-plan:` (nothing happened).
print_mail_result() {
  local result="$MAIL_RESULT" code="$MAIL_RESULT_CODE" from="${OLD_NATIVE_MAIL_SOURCE_ID:-}" to="${NEW_NATIVE_MAIL_SOURCE_ID:-}" running
  case "$MAIL_UPDATE_RESULT" in
    switched) result=switched code=newer_build ;;
    not-switched) result=refused ;;
    rolled-back) result=rolled-back ;;
    *)
      if [[ "$MAIL_UPDATE_PLANNED" == true ]]; then
        result=switch code=newer_build
      elif [[ "$PROVISION_NATIVE_MAIL" == true ]]; then
        result=installed code=no_running_mail from="" to="$NATIVE_MAIL_SOURCE_ID"
      fi
      ;;
  esac
  [[ -n "$result" ]] || { result=unchanged; code="${code:-adopted}"; }
  if [[ "$DRY_RUN" == true ]]; then
    case "$result" in installed) result=install ;; refused) result=refuse ;; kept) result=keep ;; esac
    printf 'mail-plan: %s mode=%s running=%s to=%s reason=%s\n' "$result" "$MAIL_UPDATE_MODE" "$from" "$to" "${code:-unknown}"
    return
  fi
  case "$result" in
    switched|installed) running="$to" ;;
    *) running="$from" ;;
  esac
  printf 'mail-result: %s mode=%s from=%s to=%s running=%s outage_s=%s reason=%s\n' \
    "$result" "$MAIL_UPDATE_MODE" "$from" "$to" "$running" "${MAIL_UPDATE_OUTAGE_SECONDS:-0}" "${code:-unknown}"
}

main "$@"
