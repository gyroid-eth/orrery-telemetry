#!/bin/bash

# Decide explicit global context before loading any legacy environment/state.
_ags_global_loader="$(cd "$(dirname "${BASH_SOURCE[0]}")/../bin/lib" && pwd)/global-client-loader.sh"
. "$_ags_global_loader"
_ags_legacy_consumer="$(dirname "$_ags_global_loader")/legacy-tmux-consumer.sh"
if [[ -f "$_ags_legacy_consumer" ]]; then . "$_ags_legacy_consumer"; fi || exit 2
if declare -F ags_client_entry >/dev/null; then
  if ags_client_entry end-session "$@"; then exit 0; else _ags_global_rc=$?; fi
  if [[ "$_ags_global_rc" != 125 ]]; then
    exit "$_ags_global_rc"
  fi

fi

# Conversation-only resume must not touch ORRERY Mail or owner material.
if [[ "${AGENTSTACK_MAIL_DISABLED:-0}" == "1" ]]; then
    exit 0
fi
set -euo pipefail

# A SessionEnd hook may run outside the child process and therefore inherit no
# identity. Capture the launcher's claim before the resolver can infer anything:
# cleanup may retire only an agent named explicitly by the caller or its entry
# environment, never one guessed from surrounding pane/session state.
AGENT_NAME_ENV_AT_ENTRY="${AGENT_NAME:-}"
if [[ -z "${1:-}" && -z "$AGENT_NAME_ENV_AT_ENTRY" ]]; then
    exit 0
fi

HOOKS_DIR="${AGENTSTACK_HOOKS_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
RUNTIME_DIR="${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}"
PROJECT_CONTEXT_LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/project-context.sh"
# shellcheck disable=SC1090
. "$PROJECT_CONTEXT_LIB"
STATE_DIR="$RUNTIME_DIR/child-agents"
MANAGED_FILE="${AGENTSTACK_MANAGED_AGENTS_FILE:-$RUNTIME_DIR/managed_agents.txt}"
PROJECT_KEY_DEFAULT="$(agentstack_resolve_project_key "$(pwd -P)")"
MCP_URL="${AGENTSTACK_MCP_URL:-${MCP_URL:-http://127.0.0.1:18765/mcp}}"
MAIL_ENV="${AGENTSTACK_MAIL_ENV:-$HOME/.agentstack/mail/.env}"
HTTP_BEARER_MODE="${AGENTSTACK_MAIL_HTTP_BEARER_MODE:-auto}"
CHILD_RESUME_RETENTION_DAYS="${AGENTSTACK_CHILD_RESUME_RETENTION_DAYS:-30}"

resolve_agent_name() {
    if [[ -f "$HOOKS_DIR/resolve-agent-name.sh" ]]; then
        # shellcheck disable=SC1091
        source "$HOOKS_DIR/resolve-agent-name.sh"
        printf '%s\n' "${RESOLVED_AGENT:-}"
        return 0
    fi
    if [[ -n "${AGENT_NAME:-}" ]]; then
        printf '%s\n' "$AGENT_NAME"
        return 0
    fi
}

get_agentstack_token() {
    if [[ -n "${MCP_AGENT_MAIL_TOKEN:-}" ]]; then
        printf '%s' "$MCP_AGENT_MAIL_TOKEN"
        return 0
    fi
    if [[ -x "$HOOKS_DIR/get-mcp-agent-mail-token.sh" ]]; then
        bash "$HOOKS_DIR/get-mcp-agent-mail-token.sh" 2>/dev/null && return 0
    fi
    if command -v security >/dev/null 2>&1; then
        local keychain_token
        keychain_token=$(security find-generic-password -s "mcp-agent-mail" -a "HTTP_BEARER_TOKEN" -w 2>/dev/null || true)
        if [[ -n "$keychain_token" ]]; then
            printf '%s' "$keychain_token"
            return 0
        fi
    fi
    if [[ -f "$MAIL_ENV" ]]; then
        sed -n 's/^HTTP_BEARER_TOKEN=//p' "$MAIL_ENV" | tr -d '[:space:]'
        return 0
    fi
    return 1
}

legacy_http_bearer_enabled() {
    case "$HTTP_BEARER_MODE" in
        enabled|auto) return 0 ;;
        disabled) return 1 ;;
        *) return 2 ;;
    esac
}

RESOLVED_AGENT="$(resolve_agent_name)"
AGENT_NAME="${1:-${RESOLVED_AGENT:-${AGENT_NAME:-}}}"
PROJECT_KEY="${PROJECT_KEY:-$PROJECT_KEY_DEFAULT}"
# Set only by a dashboard resume in instance scope. Empty means the exit was
# not given enough identity to verify an instance-scope target.
EXPECTED_INSTANCE_ID="${AGENTSTACK_CLEANUP_MAIL_INSTANCE_ID:-}"
EXPECTED_AGENT_ID="${AGENTSTACK_CLEANUP_AGENT_ID:-}"

if [[ -z "$AGENT_NAME" ]]; then
    exit 0
fi
if [[ ! "$AGENT_NAME" =~ ^[A-Za-z0-9_.-]+$ ]]; then
    # State/config paths below are keyed by the exact register_agent read-back.
    # Reject path separators instead of normalizing an API identity.
    exit 0
fi

confirm_cleanup_rpc() {
    "${AGENTSTACK_PYTHON:-python3}" -c '
import json,sys
method,name,project=sys.argv[1:4]
expected=sys.argv[4] if len(sys.argv)>4 else ""
def unwrap(value):
    if not isinstance(value,dict) or value.get("error") or value.get("isError"):
        raise ValueError("RPC failed")
    for key in ("result","structuredContent"):
        if key in value:return unwrap(value[key])
    if "content" in value:
        for block in value["content"]:
            if block.get("type")=="text":
                try:return unwrap(json.loads(block["text"]))
                except json.JSONDecodeError:pass
        raise ValueError("RPC result missing")
    return value
try:
    value=unwrap(json.load(sys.stdin))
    if method=="health_check":
        ok=(value.get("status")=="ok" and value.get("scope_mode")=="instance"
            and value.get("server_instance_id")==expected)
    elif method=="release":ok=type(value.get("released")) is int and value["released"]>=0
    elif method=="retire":
        # An omitted key means instance scope; Mail echoes it as null.
        echoed=value.get("project_key")
        ok=(value.get("status")=="retired" and value.get("agent_name")==name
            and (echoed is None if not project else echoed==project))
    elif method=="identity":
        ok=value.get("name")==name and (
            not expected or (type(value.get("id")) is int and str(value["id"])==expected))
    else:
        ok=(value.get("name")==name and bool(value.get("retired_at"))
            and (not expected
                 or (type(value.get("id")) is int and str(value["id"])==expected)))
    sys.exit(0 if ok else 1)
except (ValueError,TypeError,KeyError):sys.exit(1)
' "$1" "$AGENT_NAME" "$PROJECT_KEY" "${2:-}"
}
STATE_FILE="$STATE_DIR/${AGENT_NAME}.json"
TOKEN_KEY="$(printf '%s' "$AGENT_NAME" | LC_ALL=C tr -c 'A-Za-z0-9_.-' '_')"
TOKEN_FILE="$RUNTIME_DIR/agent_token_$TOKEN_KEY"
MCP_CONFIG_FILE="$STATE_DIR/${AGENT_NAME}.mcp.json"
CODEX_HOME_DIR="$STATE_DIR/${AGENT_NAME}.codex-home"
if [[ -f "$STATE_FILE" ]]; then
    if ! STATE_PROJECT_KEY=$(
        python3 - "$STATE_FILE" 2>/dev/null <<'PYEOF'
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
print(data.get("project_key", ""))
PYEOF
    ); then
        echo "[cleanup-child-agent] could not read child state for '$AGENT_NAME'; refusing partial cleanup" >&2
        exit 1
    fi
    if [[ -n "$STATE_PROJECT_KEY" ]]; then
        PROJECT_KEY="$STATE_PROJECT_KEY"
    else
        echo "[cleanup-child-agent] child state for '$AGENT_NAME' has no project key; using the configured project key if available" >&2
    fi
fi

# Instance scope has one Mail project. Its startup registers without a project
# key, so the retire-only exit must omit the key too; passing the canonical
# key would select one retained project's cutover roster and refuse an agent
# that came from another project. The dashboard sets this only for that case.
if [[ "${AGENTSTACK_CLEANUP_INSTANCE_SCOPE:-0}" == "1" ]]; then
    PROJECT_KEY=""
    # An omitted key retires whatever row carries this name in that instance,
    # so both identities are mandatory. A caller that cannot supply them gets
    # no keyless retirement.
    if [[ -z "$EXPECTED_INSTANCE_ID" || -z "$EXPECTED_AGENT_ID" ]]; then
        echo "[cleanup-child-agent] instance scope needs the Mail instance and agent IDs; leaving '$AGENT_NAME' active" >&2
        exit 1
    fi
fi

if [[ ! -s "$TOKEN_FILE" && ! -s "$STATE_FILE" && -z "${CHILD_REGISTRATION_TOKEN:-}" ]]; then
    exit 0
fi

if [[ -z "$PROJECT_KEY" && "${AGENTSTACK_CLEANUP_INSTANCE_SCOPE:-0}" != "1" ]]; then
    echo "[cleanup-child-agent] project key is unavailable for '$AGENT_NAME'; leaving child state intact" >&2
    exit 1
fi

if legacy_http_bearer_enabled; then
    TOKEN=$(get_agentstack_token 2>/dev/null || true)
    bearer_status=0
else
    bearer_status=$?
    TOKEN=""
fi
if [[ "$bearer_status" == "2" ]]; then
    exit 1
fi
if [[ "$bearer_status" == "0" && -z "$TOKEN" ]]; then
    exit 1
fi

call_mcp() {
    local method="$1"
    local args_json="$2"
    printf '%s\0%s' "$args_json" "$TOKEN" | python3 -c '
import json
import sys
import http.client
from urllib.parse import urlparse

method = sys.argv[1]
url = sys.argv[2]
args_raw, token = sys.stdin.buffer.read().split(b"\0", 1)
args = json.loads(args_raw)
token = token.decode("utf-8")

parsed = urlparse(url)
payload = json.dumps({
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": method, "arguments": args},
}).encode()

conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=15)
headers = {
    "Content-Type": "application/json",
    "Accept": "application/json",
    "Connection": "close",
}
if token:
    headers["Authorization"] = f"Bearer {token}"
conn.request("POST", parsed.path, body=payload, headers=headers)
resp = conn.getresponse()
print(resp.read().decode())
conn.close()
' "$method" "$MCP_URL"
}

# Is this identity still live in another session? Only the retire-only exit of
# a resumed top-level Claude asks: exiting one copy must not release the
# reservations of, or retire, a copy still in use (#143 review). Evidence is a
# live tmux pane other than ours whose pane metadata names the agent, or a
# SessionStart lease whose provider PID is still running (ours has exited).
# When tmux cannot be read, the answer is unknown: keep the identity.
identity_live_elsewhere() {
    local name="$1" panes pane record lease pid
    if panes="$(tmux list-panes -a -F '#{pane_id}' 2>/dev/null)"; then
        while IFS= read -r pane; do
            [[ -n "$pane" && "$pane" != "${TMUX_PANE:-}" ]] || continue
            record="$("${AGENTSTACK_PYTHON:-python3}" "${PROJECT_CONTEXT_LIB%/*}/pane-name.py" \
                read "$RUNTIME_DIR" "$pane")" || return 0
            if [[ "${record#*|}" == "$name" ]]; then
                return 0
            fi
        done <<< "$panes"
    else
        return 0
    fi
    # A lease written before this machine booted names a PID that may now be
    # another process; child_resume.py ignores those (162nd seminar: after a
    # forced shutdown, stale leases made identities look alive).
    local helper="${AGENTSTACK_CHILD_RESUME_HELPER:-$HOOKS_DIR/child_resume.py}" rc=2
    if [[ -f "$helper" ]]; then
        "${AGENTSTACK_PYTHON:-$(agentstack_installed_env_value AGENTSTACK_PYTHON 2>/dev/null || true)}" "$helper" live-lease --runtime-dir "$RUNTIME_DIR" \
            --agent-name "$name" >/dev/null 2>&1 && rc=0 || rc=$?
        case "$rc" in
            0) return 0 ;;
            1) return 1 ;;
        esac
    fi
    for lease in "$RUNTIME_DIR/live-sessions/$name"/*; do
        [[ -f "$lease" ]] || continue
        pid="${lease##*/}"
        [[ "$pid" =~ ^[0-9]+$ ]] || continue
        if kill -0 "$pid" 2>/dev/null; then
            return 0
        fi
        rm -f "$lease"
    done
    return 1
}

if [[ "${AGENTSTACK_CLEANUP_RETIRE_ONLY:-0}" == "1" ]]; then
    if identity_live_elsewhere "$AGENT_NAME"; then
        echo "[cleanup-child-agent] '$AGENT_NAME' is still live in another session; leaving its Mail row and reservations as they are" >&2
        exit 0
    fi
fi

# Mail trusts the local boundary when it retires a row, so an omitted key is
# only safe while the URL still serves the instance that issued the resume.
# The same URL can later serve another instance with a same-named agent.
whois_args=$(python3 -c '
import json, sys
args = {"agent_name": sys.argv[2], "include_recent_commits": False}
if sys.argv[1]:
    args["project_key"] = sys.argv[1]
print(json.dumps(args))
' "$PROJECT_KEY" "$AGENT_NAME")

# These checks are reads. A single timeout must not leave the row active
# after a resume that worked, so retry briefly before giving up.
confirm_read_rpc() {
    local tool="$1" method="$2" expected="$3" arguments="$4" attempt=1 result
    while :; do
        if result=$(call_mcp "$tool" "$arguments") && \
            printf '%s' "$result" | confirm_cleanup_rpc "$method" "$expected"; then
            return 0
        fi
        if [[ "$attempt" -ge 3 ]]; then
            return 1
        fi
        attempt=$((attempt + 1))
        sleep 1
    done
}

if [[ -n "$EXPECTED_INSTANCE_ID" ]]; then
    if ! confirm_read_rpc health_check health_check "$EXPECTED_INSTANCE_ID" "{}"; then
        echo "[cleanup-child-agent] Mail instance identity unconfirmed; leaving '$AGENT_NAME' active" >&2
        exit 1
    fi
fi
if [[ -n "$EXPECTED_AGENT_ID" ]]; then
    if ! confirm_read_rpc whois identity "$EXPECTED_AGENT_ID" "$whois_args"; then
        echo "[cleanup-child-agent] Mail row for '$AGENT_NAME' does not match; leaving it active" >&2
        exit 1
    fi
fi

# Reservations of a retire-only exit belong to its SessionEnd hook.
if [[ "${AGENTSTACK_CLEANUP_RETIRE_ONLY:-0}" != "1" ]]; then
release_args=$(python3 -c "
import json, sys
args = {'agent_name': sys.argv[2]}
if sys.argv[1]:
    args['project_key'] = sys.argv[1]
print(json.dumps(args))
" "$PROJECT_KEY" "$AGENT_NAME")
if ! release_result=$(call_mcp "release_file_reservations" "$release_args") || \
    ! printf '%s' "$release_result" | confirm_cleanup_rpc release; then
    echo "[cleanup-child-agent] reservation release unconfirmed; keeping private state" >&2
    exit 1
fi
fi

retire_args=$(python3 -c '
import json
import os
import pathlib
import sys

project_key, agent_name, token_file, state_file = sys.argv[1:5]
token = ""
if pathlib.Path(token_file).is_file():
    token = pathlib.Path(token_file).read_text(encoding="utf-8").strip()
elif pathlib.Path(state_file).is_file():
    token = json.loads(
        pathlib.Path(state_file).read_text(encoding="utf-8")
    ).get("registration_token", "")
else:
    token = os.environ.get("CHILD_REGISTRATION_TOKEN", "")
if not token:
    raise SystemExit(1)
arguments = {"agent_name": agent_name, "registration_token": token}
if project_key:
    arguments["project_key"] = project_key
print(json.dumps(arguments))
' "$PROJECT_KEY" "$AGENT_NAME" "$TOKEN_FILE" "$STATE_FILE") || retire_args=""
if [[ -n "$retire_args" ]]; then
    if ! retire_result=$(call_mcp "retire_agent" "$retire_args") || \
        ! printf '%s' "$retire_result" | confirm_cleanup_rpc retire; then
        echo "[cleanup-child-agent] retirement unconfirmed; keeping private state" >&2
        exit 1
    fi
else
    echo "[cleanup-child-agent] owner credential unavailable; keeping private state" >&2
    exit 1
fi

if ! confirm_read_rpc whois whois "$EXPECTED_AGENT_ID" "$whois_args"; then
    echo "[cleanup-child-agent] retired identity not confirmed; keeping private state" >&2
    exit 1
fi

# A resumed top-level Claude (owner token, no child state) only gives back the
# retirement its resume undid. Its token is not child material to retain or
# delete, and it was never in the managed list.
if [[ "${AGENTSTACK_CLEANUP_RETIRE_ONLY:-0}" == "1" ]]; then
    exit 0
fi

python3 - "$MANAGED_FILE" "$AGENT_NAME" <<'PYEOF' 2>/dev/null || true
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
name = sys.argv[2]
try:
    lines = path.read_text(encoding="utf-8").splitlines()
except OSError:
    raise SystemExit(0)
path.write_text("\n".join(line for line in lines if line != name) + "\n", encoding="utf-8")
PYEOF

# The generated home contains only rebuildable config/proxy runtime and is
# never reused.  A valid Claude/Codex child keeps its private owner credential and
# schema-tagged state for the configured resume window. Known legacy material
# stays unchanged until explicit authenticated migration; unsupported children
# and a retention setting of 0 keep the historical full-delete behavior.
rm -f "$MCP_CONFIG_FILE"
if [[ -d "$CODEX_HOME_DIR/sessions" && ! -L "$CODEX_HOME_DIR/sessions" ]]; then
    echo "[cleanup-child-agent] WARNING: deleting unshared Codex sessions at $CODEX_HOME_DIR/sessions; conversation history may be lost (expected a symlink to the user's Codex home)." >&2
fi
if [[ "${AGENTSTACK_PRESERVE_AGY_CONFIG:-0}" != "1" && -d "$STATE_DIR/$AGENT_NAME.agy-config" && ! -L "$STATE_DIR/$AGENT_NAME.agy-config" && -O "$STATE_DIR/$AGENT_NAME.agy-config" ]]; then
    rm -rf "$STATE_DIR/$AGENT_NAME.agy-config"
fi
case "$CHILD_RESUME_RETENTION_DAYS" in
    ''|*[!0-9]*)
        echo "[cleanup-child-agent] invalid AGENTSTACK_CHILD_RESUME_RETENTION_DAYS; using 30" >&2
        CHILD_RESUME_RETENTION_DAYS=30
        ;;
esac
RESUME_HELPER="${AGENTSTACK_CHILD_RESUME_HELPER:-$HOOKS_DIR/child_resume.py}"
RETENTION_ACTION="delete"
if [[ -f "$RESUME_HELPER" ]]; then
    codex_runner="${AGENTSTACK_MCP_PROXY:-${AGENTSTACK_HOME:-$(dirname "$HOOKS_DIR")}/integrations/codex_app/plugin/scripts/run-mcp.sh}"
    if RETENTION_ACTION=$(
        "${AGENTSTACK_PYTHON:-python3}" "$RESUME_HELPER" mark-retired \
            --runtime-dir "$RUNTIME_DIR" \
            --agent-name "$AGENT_NAME" \
            --retention-days "$CHILD_RESUME_RETENTION_DAYS" \
            --codex-work-dir "$(pwd -P)" --codex-runner "$codex_runner"
    ); then
        :
    else
        echo "[cleanup-child-agent] could not finalize retained resume state for '$AGENT_NAME'; leaving private state intact for explicit recovery or purge" >&2
        exit 1
    fi
fi
# A human approval given in the child belongs to the user's Codex config, but
# this home is about to disappear. This is best-effort: cleanup must still
# remove its own state when the user's config cannot be updated.
if [[ -f "$RESUME_HELPER" ]]; then
    if ! "${AGENTSTACK_PYTHON:-python3}" "$RESUME_HELPER" carry-hook-approvals \
        --runtime-dir "$RUNTIME_DIR" --agent-name "$AGENT_NAME" >/dev/null; then
        echo "[cleanup-child-agent] warning: could not carry Codex hook approvals to the user's config" >&2
    fi
fi
rm -rf "$CODEX_HOME_DIR"
if [[ "$RETENTION_ACTION" != "retained" ]]; then
    rm -f "$STATE_FILE" "$TOKEN_FILE"
fi

exit 0
