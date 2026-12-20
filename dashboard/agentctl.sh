#!/bin/bash
# Agent Dashboard service control for launchd, systemd and background installs.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${AGENTSTACK_ENV_FILE:-$HERE/../env.sh}"
# Keep presence separate from value: sourcing an old env.sh must not turn an
# absent EXTRAS into an empty process override before an installer update.
EXTRA_PROTECTED_ROOTS_GIVEN="${AGENTSTACK_EXTRA_PROTECTED_ROOTS+x}"
EXTRA_PROTECTED_ROOTS_LIVE="${AGENTSTACK_EXTRA_PROTECTED_ROOTS-}"
_ags_mode_loader="$HERE/../bin/lib/global-client-loader.sh"
if [[ -f "$_ags_mode_loader" ]]; then
  . "$_ags_mode_loader"
  _ags_reader="$HERE/../hooks/project-context.sh"
  _ags_saved_mode=""
  if [[ -f "$_ags_reader" && -f "$ENV_FILE" ]]; then
    "${AGENTSTACK_PYTHON:-python3}" - "$ENV_FILE" "$_ags_reader" <<'PY_SAFE' || exit 2
import os,stat,sys
from pathlib import Path
for raw in sys.argv[1:]:
    p=Path(os.path.abspath(raw));info=p.lstat()
    if p.resolve()!=p or not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o022:
        raise SystemExit('FRESH_STARTUP_SETTINGS_UNAVAILABLE')
PY_SAFE
    . "$_ags_reader"
    _ags_saved_mode="$(agentstack_installed_env_value AGENTSTACK_RUNTIME_MODE "$ENV_FILE")"
  fi
  if [[ "${AGENTSTACK_RUNTIME_MODE:-$_ags_saved_mode}" == fresh ]]; then
    [[ -z "$_ags_saved_mode" || "$_ags_saved_mode" == fresh ]] || { printf '%s\n' FRESH_CONTEXT_CONFLICT >&2; exit 2; }
    [[ -f "$_ags_reader" && -f "$ENV_FILE" ]] || { printf '%s\n' FRESH_STARTUP_SETTINGS_UNAVAILABLE >&2; exit 2; }
    [[ -z "${AGENTSTACK_CLIENT_CONFIG:-}" && -z "${AGENTSTACK_GLOBAL_SERVER_CONFIG:-}" ]] || { printf '%s\n' FRESH_CONTEXT_CONFLICT >&2; exit 2; }
    for _ags_setting in $AGENTSTACK_INHERITED_SETTINGS; do
      if [[ -z "${!_ags_setting:-}" ]]; then
        _ags_assignment="$(agentstack_installed_env_value "$_ags_setting" "$ENV_FILE" --shell)" || exit 2
        [[ -z "$_ags_assignment" ]] || eval "$_ags_assignment"
      fi
    done
    for _ags_setting in AGENTSTACK_HOME AGENTSTACK_RUNTIME_MODE AGENTSTACK_FRESH_CLIENT_CONTEXT \
        AGENTSTACK_FRESH_DASHBOARD_SOCKET AGENTSTACK_FRESH_SERVER_CONFIG ORRERY_FRESH_MAIL_INSTANCE_ID; do
      _ags_assignment="$(agentstack_installed_env_value "$_ags_setting" "$ENV_FILE" --shell)" || exit 2
      [[ -z "$_ags_assignment" ]] || eval "$_ags_assignment"
    done
    "${AGENTSTACK_PYTHON:-python3}" - "${AGENTSTACK_FRESH_CLIENT_CONTEXT:-}" \
        "${ORRERY_FRESH_MAIL_INSTANCE_ID:-}" "${AGENTSTACK_FRESH_SERVER_CONFIG:-}" <<'PY_PLAN' || exit 2
import sys
from agentstack_mail.fresh_client import startup_projection
try:
    value=startup_projection(sys.argv[1])
    if (value['mail_instance_id'],value['server_config'])!=tuple(sys.argv[2:]):raise ValueError
except Exception:raise SystemExit('FRESH_STARTUP_SETTINGS_UNAVAILABLE') from None
PY_PLAN
  else
    ags_client_bootstrap "$ENV_FILE" --system "$@" || exit $?
  fi
else
  printf '%s\n' GLOBAL_ENTRY_UNAVAILABLE >&2
  exit 2
fi

if [[ "$EXTRA_PROTECTED_ROOTS_GIVEN" == x ]]; then
  export AGENTSTACK_EXTRA_PROTECTED_ROOTS="$EXTRA_PROTECTED_ROOTS_LIVE"
fi

# Like the installed systemd unit, the controller uses the saved sandbox
# setting even when the invoking shell still exports a value from before a reset.
if declare -F agentstack_installed_env_value >/dev/null; then
  _ags_saved_sandbox="$(agentstack_installed_env_value AGENTSTACK_GEMINI_STANDALONE_SANDBOX "$ENV_FILE" --shell)" || exit 2
  [[ -z "$_ags_saved_sandbox" ]] || eval "$_ags_saved_sandbox"
fi

LABEL_PREFIX="${AGENTSTACK_LABEL_PREFIX:-org.agentstack}"
LABEL="$LABEL_PREFIX.agentdashboard"
PLIST_TEMPLATE="$HERE/agentdashboard.plist.template"
PLIST_DST="$HOME/Library/LaunchAgents/$LABEL.plist"
SYSTEMD_UNIT="$LABEL.service"
SYSTEMD_UNIT_PATH="$HOME/.config/systemd/user/$SYSTEMD_UNIT"
PORT="${AGENTSTACK_PORT:-8770}"
DASHBOARD_ALLOWED_ORIGINS_SETTING="${AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS:-}"
PYTHON="${AGENTSTACK_PYTHON:-/usr/bin/python3}"
TERMINAL="${AGENTSTACK_TERMINAL:-auto}"
AUTO_OPEN_CHILD_SETTING="${AGENTSTACK_AUTO_OPEN_CHILD:-1}"
MAIL_DB="${AGENTSTACK_MAIL_DB:-$HOME/.agentstack/mail/storage.sqlite3}"
MAIL_ENV="${AGENTSTACK_MAIL_ENV:-$HOME/.agentstack/mail/.env}"
MAIL_HOME="${AGENTSTACK_MAIL_HOME:-$HOME/.agentstack/mail}"
MAIL_HTTP_BEARER_MODE="${AGENTSTACK_MAIL_HTTP_BEARER_MODE:-auto}"
SIGNALS_DIR="${AGENTSTACK_SIGNALS_DIR:-$MAIL_HOME/signals}"
MCP_URL="${AGENTSTACK_MCP_URL:-http://127.0.0.1:18765/mcp}"
PROJECT_KEY="${AGENTSTACK_PROJECT_KEY:-}"
EXTRA_PROTECTED_ROOTS="${AGENTSTACK_EXTRA_PROTECTED_ROOTS-}"
DELIVERABLE_ROOTS="${AGENTSTACK_DELIVERABLE_ROOTS:-}"
LANG_SETTING="${AGENTSTACK_LANG:-}"
MURMUR_SETTING="${AGENTSTACK_MURMUR:-}"
SPAWN_DIRS_SETTING="${AGENTSTACK_SPAWN_DIRS:-}"
SPAWN_ROOTS_SETTING="${AGENTSTACK_SPAWN_ROOTS:-}"
WORKTREE_ROOT_SETTING="${AGENTSTACK_WORKTREE_ROOT:-$HERE/../worktrees}"
CHILD_SANDBOX_SETTING="${AGENTSTACK_CHILD_SANDBOX:-off}"
GEMINI_STANDALONE_SANDBOX_SETTING="${AGENTSTACK_GEMINI_STANDALONE_SANDBOX:-}"
CODEX_CHILD_APPROVAL_SETTING="${AGENTSTACK_CODEX_CHILD_APPROVAL:-}"
CODEX_CHILD_CONFIG_OVERLAY_SETTING="${AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY:-}"
CODEX_NETWORK_SETTING="${AGENTSTACK_CODEX_NETWORK:-}"
CHILD_DEFAULT_TOOLS_SETTING="${AGENTSTACK_CHILD_DEFAULT_TOOLS:-}"
CODEX_ADD_DIRS_SETTING="${AGENTSTACK_CODEX_ADD_DIRS:-}"
PORTRAITS_DIR_SETTING="${AGENTSTACK_PORTRAITS_DIR:-}"
CUSTOM_PORTRAITS_SETTING="${AGENTSTACK_CUSTOM_PORTRAITS:-}"
CLAUDE_MODELS_SETTING="${AGENTSTACK_CLAUDE_MODELS:-}"
CODEX_MODELS_SETTING="${AGENTSTACK_CODEX_MODELS:-}"
CODEX_DEFAULT_MODEL_SETTING="${AGENTSTACK_CODEX_DEFAULT_MODEL:-}"
CODEX_DEFAULT_EFFORT_SETTING="${AGENTSTACK_CODEX_DEFAULT_EFFORT:-}"
DSH_NODE_SETTING="${AGENTSTACK_DSH_NODE:-}"
MANAGED_SPAWN_CONFIG_SETTING="${AGENTSTACK_MANAGED_SPAWN_CONFIG:-}"
HOOKS_DIR="${AGENTSTACK_HOOKS_DIR:-$HOME/.agentstack/hooks}"
RUNTIME_DIR="${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}"
MANAGED_AGENTS_FILE="${AGENTSTACK_MANAGED_AGENTS_FILE:-$RUNTIME_DIR/managed_agents.txt}"
DASHBOARD_LOG="${AGENTSTACK_DASHBOARD_LOG:-$RUNTIME_DIR/dashboard.log}"
DASHBOARD_LOG_MAX_BYTES="${AGENTSTACK_DASHBOARD_LOG_MAX_BYTES:-5242880}"
DASHBOARD_LOG_BACKUPS="${AGENTSTACK_DASHBOARD_LOG_BACKUPS:-3}"
DASHBOARD_RESTART_DELAY="${AGENTSTACK_DASHBOARD_RESTART_DELAY:-5}"
VAULT="${AGENTSTACK_VAULT:-}"
PATH_VALUE="${AGENTSTACK_PATH:-/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin}"
PIDFILE="$RUNTIME_DIR/dashboard.pid"
URL="http://127.0.0.1:$PORT/"
GUI="gui/$(id -u)"

sed_escape() {
  printf '%s' "$1" | sed 's/[&|]/\\&/g'
}

xml_sed_escape() {
  printf '%s' "$1" | "$PYTHON" -c '
import sys
from xml.sax.saxutils import escape
text = escape(sys.stdin.read()).replace("\r", "&#13;").replace("\n", "&#10;")
sys.stdout.write(text.replace("\\", "\\\\").replace("&", r"\&").replace("|", r"\|"))
'
}

render_plist() {
  local destination="${1:-$PLIST_DST}"
  [[ -d "${destination%/*}" ]] || mkdir -p "${destination%/*}" || return 1
  sed \
    -e "s|__LABEL_PREFIX__|$(sed_escape "$LABEL_PREFIX")|g" \
    -e "s|__INSTALL_DIR__|$(sed_escape "$HERE")|g" \
    -e "s|__PYTHON__|$(sed_escape "$PYTHON")|g" \
    -e "s|__RUNTIME_MODE__|$(xml_sed_escape "${AGENTSTACK_RUNTIME_MODE:-legacy}")|g" \
    -e "s|__GLOBAL_SERVER_CONFIG__|$(xml_sed_escape "${AGENTSTACK_GLOBAL_SERVER_CONFIG:-}")|g" \
    -e "s|__PORT__|$(sed_escape "$PORT")|g" \
    -e "s|__DASHBOARD_ALLOWED_ORIGINS__|$(xml_sed_escape "${DASHBOARD_ALLOWED_ORIGINS_SETTING:-}")|g" \
    -e "s|__MAIL_DB__|$(sed_escape "$MAIL_DB")|g" \
    -e "s|__MAIL_ENV__|$(sed_escape "$MAIL_ENV")|g" \
    -e "s|__MAIL_HOME__|$(sed_escape "$MAIL_HOME")|g" \
    -e "s|__MAIL_HTTP_BEARER_MODE__|$(sed_escape "$MAIL_HTTP_BEARER_MODE")|g" \
    -e "s|__SIGNALS_DIR__|$(sed_escape "$SIGNALS_DIR")|g" \
    -e "s|__MCP_URL__|$(sed_escape "$MCP_URL")|g" \
    -e "s|__TERMINAL__|$(sed_escape "$TERMINAL")|g" \
    -e "s|__AUTO_OPEN_CHILD__|$(sed_escape "$AUTO_OPEN_CHILD_SETTING")|g" \
    -e "s|__PROJECT_KEY__|$(sed_escape "$PROJECT_KEY")|g" \
    -e "s|__EXTRA_PROTECTED_ROOTS__|$(xml_sed_escape "$EXTRA_PROTECTED_ROOTS")|g" \
    -e "s|__DELIVERABLE_ROOTS__|$(sed_escape "$DELIVERABLE_ROOTS")|g" \
    -e "s|__LANG__|$(sed_escape "$LANG_SETTING")|g" \
    -e "s|__MURMUR__|$(sed_escape "$MURMUR_SETTING")|g" \
    -e "s|__SPAWN_DIRS__|$(xml_sed_escape "$SPAWN_DIRS_SETTING")|g" \
    -e "s|__SPAWN_ROOTS__|$(xml_sed_escape "$SPAWN_ROOTS_SETTING")|g" \
    -e "s|__CHILD_SANDBOX__|$(xml_sed_escape "$CHILD_SANDBOX_SETTING")|g" \
    -e "s|__GEMINI_STANDALONE_SANDBOX__|$(xml_sed_escape "${GEMINI_STANDALONE_SANDBOX_SETTING:-}")|g" \
    -e "s|__CODEX_CHILD_APPROVAL__|$(xml_sed_escape "$CODEX_CHILD_APPROVAL_SETTING")|g" \
    -e "s|__CODEX_CHILD_CONFIG_OVERLAY__|$(xml_sed_escape "$CODEX_CHILD_CONFIG_OVERLAY_SETTING")|g" \
    -e "s|__CODEX_NETWORK__|$(xml_sed_escape "$CODEX_NETWORK_SETTING")|g" \
    -e "s|__CODEX_ADD_DIRS__|$(xml_sed_escape "$CODEX_ADD_DIRS_SETTING")|g" \
    -e "s|__CHILD_RESUME_RETENTION_DAYS__|$(xml_sed_escape "${AGENTSTACK_CHILD_RESUME_RETENTION_DAYS:-30}")|g" \
    -e "s|__CODEX_BIN__|$(xml_sed_escape "${AGENTSTACK_CODEX_BIN:-}")|g" \
    -e "s|__PORTRAITS_DIR__|$(xml_sed_escape "$PORTRAITS_DIR_SETTING")|g" \
    -e "s|__CUSTOM_PORTRAITS__|$(xml_sed_escape "$CUSTOM_PORTRAITS_SETTING")|g" \
    -e "s|__CODEX_MODELS__|$(xml_sed_escape "$CODEX_MODELS_SETTING")|g" \
    -e "s|__CODEX_DEFAULT_MODEL__|$(xml_sed_escape "$CODEX_DEFAULT_MODEL_SETTING")|g" \
    -e "s|__CODEX_DEFAULT_EFFORT__|$(xml_sed_escape "$CODEX_DEFAULT_EFFORT_SETTING")|g" \
    -e "s|__CLAUDE_MODELS__|$(xml_sed_escape "$CLAUDE_MODELS_SETTING")|g" \
    -e "s|__CHILD_DEFAULT_TOOLS__|$(xml_sed_escape "$CHILD_DEFAULT_TOOLS_SETTING")|g" \
    -e "s|__WORKTREE_ROOT__|$(sed_escape "$WORKTREE_ROOT_SETTING")|g" \
    -e "s|__HOOKS_DIR__|$(sed_escape "$HOOKS_DIR")|g" \
    -e "s|__RUNTIME_DIR__|$(sed_escape "$RUNTIME_DIR")|g" \
    -e "s|__PERSISTENT_PROFILES_DIR__|$(xml_sed_escape "${AGENTSTACK_PERSISTENT_PROFILES_DIR:-$HOME/.agentstack/profiles}")|g" \
    -e "s|__DASHBOARD_LOG__|$(sed_escape "$DASHBOARD_LOG")|g" \
    -e "s|__DASHBOARD_LOG_MAX_BYTES__|$(sed_escape "$DASHBOARD_LOG_MAX_BYTES")|g" \
    -e "s|__DASHBOARD_LOG_BACKUPS__|$(sed_escape "$DASHBOARD_LOG_BACKUPS")|g" \
    -e "s|__DASHBOARD_RESTART_DELAY__|$(sed_escape "$DASHBOARD_RESTART_DELAY")|g" \
    -e "s|__MANAGED_AGENTS_FILE__|$(sed_escape "$MANAGED_AGENTS_FILE")|g" \
    -e "s|__DSH_NODE__|$(xml_sed_escape "$DSH_NODE_SETTING")|g" \
    -e "s|__MANAGED_SPAWN_CONFIG__|$(xml_sed_escape "$MANAGED_SPAWN_CONFIG_SETTING")|g" \
    -e "s|__VAULT__|$(sed_escape "$VAULT")|g" \
    -e "s|__PATH__|$(sed_escape "$PATH_VALUE")|g" \
    "$PLIST_TEMPLATE" > "$destination" || return 1
  if [[ "${AGENTSTACK_RUNTIME_MODE:-legacy}" == fresh ]]; then
    "$PYTHON" - "$destination" <<'PY_FRESH'
import os,plistlib,sys
from pathlib import Path
p=Path(sys.argv[1]);value=plistlib.loads(p.read_bytes())
for key in ('AGENTSTACK_HOME','AGENTSTACK_RUNTIME_MODE','AGENTSTACK_FRESH_CLIENT_CONTEXT',
            'AGENTSTACK_FRESH_DASHBOARD_SOCKET','AGENTSTACK_FRESH_SERVER_CONFIG','ORRERY_FRESH_MAIL_INSTANCE_ID'):
    value['EnvironmentVariables'][key]=os.environ[key]
p.write_bytes(plistlib.dumps(value))
PY_FRESH
  fi
}

background_pid() {
  sed -n '1p' "$PIDFILE" 2>/dev/null || true
}

background_running() {
  local pid
  pid="$(background_pid)"
  [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null
}

launchd_loaded() {
  command -v launchctl >/dev/null 2>&1 && \
    launchctl print "$GUI/$LABEL" >/dev/null 2>&1
}

require_launchd_unloaded() {
  local status=0
  agentstack_wait_launchd_unloaded "$GUI" "$LABEL" || status=$?
  case "$status" in
    0) return 0 ;;
    1) echo "dashboard job $LABEL is still loaded after bootout" >&2 ;;
    *) echo "could not confirm dashboard job $LABEL unloaded from $GUI" >&2 ;;
  esac
  return 1
}

export_background_env() {
  export AGENTSTACK_PORT="$PORT"
  export AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS="$DASHBOARD_ALLOWED_ORIGINS_SETTING"
  export AGENTSTACK_LABEL_PREFIX="$LABEL_PREFIX"
  export AGENTSTACK_MAIL_DB="$MAIL_DB"
  export AGENTSTACK_MAIL_ENV="$MAIL_ENV"
  export AGENTSTACK_MAIL_HOME="$MAIL_HOME"
  export AGENTSTACK_MAIL_HTTP_BEARER_MODE="$MAIL_HTTP_BEARER_MODE"
  export AGENTSTACK_SIGNALS_DIR="$SIGNALS_DIR"
  export AGENTSTACK_MCP_URL="$MCP_URL"
  export AGENTSTACK_TERMINAL="$TERMINAL"
  export AGENTSTACK_AUTO_OPEN_CHILD="$AUTO_OPEN_CHILD_SETTING"
  export AGENTSTACK_PROJECT_KEY="$PROJECT_KEY"
  # Managed children compute their own roots. Only explicit extras are service
  # configuration; do not export a cached session ROOTS value from env.sh.
  unset AGENTSTACK_PROTECTED_ROOTS
  export AGENTSTACK_EXTRA_PROTECTED_ROOTS="$EXTRA_PROTECTED_ROOTS"
  export AGENTSTACK_DELIVERABLE_ROOTS="$DELIVERABLE_ROOTS"
  export AGENTSTACK_LANG="$LANG_SETTING"
  export AGENTSTACK_MURMUR="$MURMUR_SETTING"
  export AGENTSTACK_SPAWN_DIRS="$SPAWN_DIRS_SETTING"
  export AGENTSTACK_SPAWN_ROOTS="$SPAWN_ROOTS_SETTING"
  export AGENTSTACK_WORKTREE_ROOT="$WORKTREE_ROOT_SETTING"
  export AGENTSTACK_CHILD_SANDBOX="$CHILD_SANDBOX_SETTING"
  export AGENTSTACK_GEMINI_STANDALONE_SANDBOX="${GEMINI_STANDALONE_SANDBOX_SETTING:-}"
  export AGENTSTACK_CODEX_CHILD_APPROVAL="$CODEX_CHILD_APPROVAL_SETTING"
  export AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY="$CODEX_CHILD_CONFIG_OVERLAY_SETTING"
  export AGENTSTACK_CODEX_NETWORK="$CODEX_NETWORK_SETTING"
  export AGENTSTACK_CHILD_DEFAULT_TOOLS="$CHILD_DEFAULT_TOOLS_SETTING"
  export AGENTSTACK_CODEX_ADD_DIRS="$CODEX_ADD_DIRS_SETTING"
  export AGENTSTACK_PORTRAITS_DIR="$PORTRAITS_DIR_SETTING"
  export AGENTSTACK_CUSTOM_PORTRAITS="$CUSTOM_PORTRAITS_SETTING"
  export AGENTSTACK_CLAUDE_MODELS="$CLAUDE_MODELS_SETTING"
  export AGENTSTACK_CODEX_MODELS="$CODEX_MODELS_SETTING"
  export AGENTSTACK_CODEX_DEFAULT_MODEL="$CODEX_DEFAULT_MODEL_SETTING"
  export AGENTSTACK_CODEX_DEFAULT_EFFORT="$CODEX_DEFAULT_EFFORT_SETTING"
  export AGENTSTACK_DSH_NODE="$DSH_NODE_SETTING"
  export AGENTSTACK_MANAGED_SPAWN_CONFIG="$MANAGED_SPAWN_CONFIG_SETTING"
  export AGENTSTACK_HOOKS_DIR="$HOOKS_DIR"
  export AGENTSTACK_RUNTIME_DIR="$RUNTIME_DIR"
  export AGENTSTACK_MANAGED_AGENTS_FILE="$MANAGED_AGENTS_FILE"
  export AGENTSTACK_DASHBOARD_LOG="$DASHBOARD_LOG"
  export AGENTSTACK_DASHBOARD_LOG_MAX_BYTES="$DASHBOARD_LOG_MAX_BYTES"
  export AGENTSTACK_DASHBOARD_LOG_BACKUPS="$DASHBOARD_LOG_BACKUPS"
  export AGENTSTACK_DASHBOARD_RESTART_DELAY="$DASHBOARD_RESTART_DELAY"
  export AGENTSTACK_VAULT="$VAULT"
}

start_background() {
  if background_running; then
    echo "already running in supervised-background mode (pid $(background_pid))"
    return 0
  fi
  rm -f "$PIDFILE"
  mkdir -p "$RUNTIME_DIR"
  export_background_env
  AGENTSTACK_DASHBOARD_SELF_RESTART=1 \
    nohup "$PYTHON" "$HERE/service_runner.py" >> "$DASHBOARD_LOG" 2>&1 &
  local pid=$!
  echo "$pid" > "$PIDFILE"
  if ! kill -0 "$pid" 2>/dev/null; then
    rm -f "$PIDFILE"
    echo "failed to start supervised-background dashboard; inspect $DASHBOARD_LOG" >&2
    return 1
  fi
  echo "started in supervised-background mode (pid $pid) -> $URL"
}

stop_background() {
  local pid
  pid="$(background_pid)"
  if [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
    kill "$pid" 2>/dev/null || true
    local attempts=0
    while kill -0 "$pid" 2>/dev/null && [[ "$attempts" -lt 50 ]]; do
      sleep 0.1
      attempts=$((attempts + 1))
    done
    if kill -0 "$pid" 2>/dev/null; then
      kill -KILL "$pid" 2>/dev/null || true
      attempts=0
      while kill -0 "$pid" 2>/dev/null && [[ "$attempts" -lt 50 ]]; do
        sleep 0.1
        attempts=$((attempts + 1))
      done
    fi
    if kill -0 "$pid" 2>/dev/null; then
      echo "failed to stop supervised-background dashboard pid $pid" >&2
      return 1
    fi
  fi
  rm -f "$PIDFILE"
}

start_any() {
  if systemd_unit_installed; then
    systemd_start start
    echo "started in systemd-user mode -> $URL"
    return
  fi
  if background_running; then
    echo "already running in supervised-background mode (pid $(background_pid))"
    return 0
  fi
  if [[ "$(uname -s)" == "Darwin" ]]; then
    if ! command -v launchctl >/dev/null 2>&1; then
      echo "launchctl is unavailable; cannot verify dashboard unload" >&2
      return 1
    fi
    local helper staging
    for helper in "$HERE/../bin/lib/launchd_helpers.sh" "$HERE/../scripts/lib/launchd_helpers.sh"; do
      if [[ -f "$helper" ]]; then
        . "$helper"
        break
      fi
    done
    if ! declare -F agentstack_wait_launchd_unloaded >/dev/null; then
      echo "shared launchd helper is unavailable; cannot verify dashboard unload" >&2
      return 1
    fi
    # A disabled label makes bootstrap fail with EIO, and bootout completes
    # asynchronously. Clear both states before using bootstrap as the GUI-domain
    # capability probe.
    if launchctl enable "$GUI/$LABEL"; then
      mkdir -p "$HOME/Library/LaunchAgents"
      staging="$(mktemp "$PLIST_DST.staging.XXXXXX")" || return 1
      if ! render_plist "$staging"; then
        rm -f "$staging"
        return 1
      fi
      launchctl bootout "$GUI/$LABEL" 2>/dev/null || true
      if ! require_launchd_unloaded || ! mv -f "$staging" "$PLIST_DST"; then
        rm -f "$staging"
        return 1
      fi
      if launchctl bootstrap "$GUI" "$PLIST_DST" && \
         launchctl kickstart "$GUI/$LABEL"
      then
        echo "started in launchd mode -> $URL"
        return 0
      fi
    fi
    launchctl bootout "$GUI/$LABEL" 2>/dev/null || true
    require_launchd_unloaded || return 1
    rm -f "$PLIST_DST"
    echo "warning: launchd registration failed; using supervised-background mode" >&2
  fi
  start_background
}

systemd_unit_installed() {
  [[ "$(uname -s)" == Linux ]] || return 1
  if [[ ! -e "$SYSTEMD_UNIT_PATH" && ! -L "$SYSTEMD_UNIT_PATH" ]] && \
     ! systemctl --user show-environment >/dev/null 2>&1; then
    return 1
  fi
  local rc=0
  "$PYTHON" "$HERE/systemd_dashboard.py" inspect "$SYSTEMD_UNIT_PATH" "$HERE/service_runner.py" "$PYTHON" >/dev/null || rc=$?
  case "$rc" in
    0) return 0 ;;
    3) return 1 ;;
    *) echo "refusing to operate on the unverified systemd dashboard $SYSTEMD_UNIT" >&2; exit 1 ;;
  esac
}

systemd_start() {
  systemctl --user "$1" -- "$SYSTEMD_UNIT"
  "$PYTHON" "$HERE/systemd_dashboard.py" ready "$PORT"
  systemctl --user is-active --quiet -- "$SYSTEMD_UNIT"
}

stop_all() {
  if systemd_unit_installed; then
    systemctl --user stop -- "$SYSTEMD_UNIT"
    stop_background
    return
  fi
  stop_background
  # Only unload a label whose plist we wrote under this HOME. launchd labels
  # live in the user domain and ignore HOME, so a run pointed at a scratch
  # HOME -- a test, a trial install, a second checkout -- would otherwise boot
  # out the dashboard the real install owns and leave the machine without one.
  # A missing plist here means this HOME never registered the job.
  if command -v launchctl >/dev/null 2>&1 && [[ -f "$PLIST_DST" ]]; then
    launchctl bootout "$GUI/$LABEL" 2>/dev/null || true
  fi
}

status_service() {
  local http_code
  http_code="$(curl -s -o /dev/null -w '%{http_code}' "$URL" 2>/dev/null || true)"
  if launchd_loaded; then
    echo "service mode: launchd"
    launchctl print "$GUI/$LABEL" 2>/dev/null | grep -E "state =|pid =" || true
  elif systemd_unit_installed; then
    echo "service mode: systemd-user"
    systemctl --user show -p ActiveState -p MainPID -- "$SYSTEMD_UNIT"
  elif background_running; then
    echo "service mode: supervised-background"
    echo "pid = $(background_pid)"
  elif [[ "$http_code" =~ ^2[0-9][0-9]$ ]]; then
    echo "service mode: unmanaged-background (HTTP reachable; no manager record)"
  else
    echo "service mode: none"
  fi
  if [[ -n "$http_code" && "$http_code" != "000" ]]; then
    echo "http $http_code"
  else
    echo "http: down"
  fi
}

case "${1:-status}" in
  install|start)
    start_any
    ;;
  stop)
    stop_all
    echo "stopped"
    ;;
  uninstall)
    if systemd_unit_installed; then
      systemctl --user disable --now -- "$SYSTEMD_UNIT"
      rm -f "$SYSTEMD_UNIT_PATH"
      systemctl --user daemon-reload
    else
      stop_all
      rm -f "$PLIST_DST"
    fi
    echo "uninstalled"
    ;;
  restart)
    if systemd_unit_installed; then
      systemd_start restart
      echo "restarted in systemd-user mode -> $URL"
    elif background_running; then
      stop_background
      start_background
    elif [[ ! -f "$PLIST_DST" ]] && launchd_loaded; then
      # Match stop_all's HOME ownership guard before rendering or unloading.
      echo "refusing to restart launchd job without a plist owned by this HOME: $PLIST_DST" >&2
      exit 1
    else
      # Reinstall launchd jobs through the start path so selected mode/config
      # reaches the loaded job, even when its label is already present.
      start_any
    fi
    ;;
  status)
    status_service
    ;;
  open)
    open "$URL"
    ;;
  fg)
    export_background_env
    SERVER="$HERE/provider_server.py"
    [[ -f "$SERVER" ]] || SERVER="$HERE/server.py"
    exec "$PYTHON" "$SERVER"
    ;;
  *)
    echo "usage: agentctl.sh {install|start|stop|uninstall|restart|status|open|fg}"
    exit 1
    ;;
esac
