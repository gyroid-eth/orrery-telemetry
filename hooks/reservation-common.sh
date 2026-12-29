#!/bin/bash

# Conversation-only resume must not touch ORRERY Mail or owner material.
if [[ "${AGENTSTACK_MAIL_DISABLED:-0}" == "1" ]]; then
    exit 0
fi
# Shared identity, path, project, endpoint, and authentication rules for the
# file-reservation hooks. Keep this file compatible with macOS /bin/bash 3.2.

case "${BASH_SOURCE[0]}" in
    */*) PROJECT_CONTEXT_LIB="${BASH_SOURCE[0]%/*}" ;;
    *) PROJECT_CONTEXT_LIB=. ;;
esac
PROJECT_CONTEXT_LIB="$(CDPATH= cd -- "${PROJECT_CONTEXT_LIB:-/}" && pwd)/project-context.sh"
HOOKS_DIR="${AGENTSTACK_HOOKS_DIR:-${HOOKS_DIR:-${PROJECT_CONTEXT_LIB%/*}}}"
RUNTIME_DIR="${AGENTSTACK_RUNTIME_DIR:-${RUNTIME_DIR:-$HOME/.agentstack/runtime}}"
# shellcheck disable=SC1090
. "$PROJECT_CONTEXT_LIB"
LIVE_PROJECT_KEY="${AGENTSTACK_PROJECT_KEY:-${PROJECT_KEY:-}}"
PROJECT_KEY="$(agentstack_resolve_project_key "$(pwd -P)")"
PROTECTED_ROOTS="$(agentstack_resolve_protected_roots "$PROJECT_KEY" "$LIVE_PROJECT_KEY")"

POLICY_LIB_EARLY="$HOOKS_DIR/session-identity-policy.sh"
if [ -f "$POLICY_LIB_EARLY" ]; then
    # shellcheck disable=SC1090
    . "$POLICY_LIB_EARLY"
    # Empty is an answer when the installed policy has no endpoint. Filling it
    # with a legacy default could make sibling hooks talk to different servers.
    MCP_URL="$(agentstack_mail_endpoint)"
else
    MCP_URL="${AGENTSTACK_MCP_URL:-${MCP_URL:-http://127.0.0.1:18765/api/}}"
fi

MAIL_ENV="${AGENTSTACK_MAIL_ENV:-}"
HTTP_BEARER_MODE="${AGENTSTACK_MAIL_HTTP_BEARER_MODE:-}"
if command -v agentstack_installed_env_value >/dev/null 2>&1; then
    if [[ -z "$MAIL_ENV" ]]; then
        MAIL_ENV="$(agentstack_installed_env_value AGENTSTACK_MAIL_ENV 2>/dev/null)"
    fi
    if [[ -z "$HTTP_BEARER_MODE" ]]; then
        HTTP_BEARER_MODE="$(agentstack_installed_env_value AGENTSTACK_MAIL_HTTP_BEARER_MODE 2>/dev/null)"
    fi
fi
MAIL_ENV="${MAIL_ENV:-$HOME/orrery/mail/.env}"
HTTP_BEARER_MODE="${HTTP_BEARER_MODE:-auto}"

# Returns "<source>|<name>". Keeping the source distinguishes unresolved from
# an identity conflict, which must remain fail-closed in the reservation guard.
resolve_agent_name() {
    if [[ -f "$HOOKS_DIR/resolve-agent-name.sh" ]]; then
        # shellcheck disable=SC1091
        source "$HOOKS_DIR/resolve-agent-name.sh"
        printf '%s|%s\n' "${RESOLVED_AGENT_SRC:-none}" "${RESOLVED_AGENT:-}"
        return 0
    fi
    if [[ -n "${AGENT_NAME:-}" ]]; then
        printf 'env|%s\n' "$AGENT_NAME"
        return 0
    fi
    printf 'none|\n'
    return 0
}

get_legacy_http_bearer() {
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

legacy_bearer_enabled() {
    case "$HTTP_BEARER_MODE" in
        enabled) return 0 ;;
        disabled) return 1 ;;
        auto)
            case "$MCP_URL" in
                http://127.0.0.1:18765/mcp|http://127.0.0.1:18765/mcp/|http://localhost:18765/mcp|http://localhost:18765/mcp/|http://127.0.0.1:18765/api|http://127.0.0.1:18765/api/|http://localhost:18765/api|http://localhost:18765/api/)
                    return 1
                    ;;
                *) return 0 ;;
            esac
            ;;
        *)
            echo "Invalid AGENTSTACK_MAIL_HTTP_BEARER_MODE: $HTTP_BEARER_MODE" >&2
            return 2
            ;;
    esac
}

# Populate SESSION_ID, FILE_PATH, MATCHED_ROOT, REL_PATH, and
# RESERVATION_PROJECT_KEY from an Edit/Write hook document. Return 1 for the
# intentional no-op cases (no file or a file outside all protected roots).
reservation_resolve_tool_context() {
    local tool_document="$1"
    local phase="${2:-pre}" context status install
    RESERVATION_RECEIPT=""
    RESERVATION_INSTANCE_ID=""
    RESERVATION_LEASE_IDS=""
    install="${AGENTSTACK_HOME:-$HOME/.agentstack}"
    INSTANCE_RESERVATION_HELPER="${PROJECT_CONTEXT_LIB%/*}/instance-reservation.py"
    if [ -e "$install/connections/local.json" ] || [ -L "$install/connections/local.json" ]; then
        context=$(printf '%s' "$tool_document" | "${AGENTSTACK_PYTHON:-python3}" \
            "$INSTANCE_RESERVATION_HELPER" "$phase" "$install" "$RUNTIME_DIR" "$LIVE_PROJECT_KEY") && status=0 || status=$?
        case "$status" in
            0)
                IFS=$'\t' read -r SESSION_ID FILE_PATH RESERVATION_IDENTITY_PROJECT_KEY RESERVATION_PROJECT_KEY \
                    RESERVATION_INSTANCE_ID RESERVATION_RECEIPT RESERVATION_SAVED_AGENT RESERVATION_LEASE_IDS <<< "$context"
                REL_PATH="$FILE_PATH"
                export AGENTSTACK_SESSION_ID="$SESSION_ID" AGENTSTACK_LOOKUP_PROJECT_KEY="$RESERVATION_IDENTITY_PROJECT_KEY"
                return 0 ;;
            1) return 1 ;;
            125) ;; # Project mode: use the original resolver below.
            *) return 2 ;;
        esac
    fi
    context=$(printf '%s' "$tool_document" | "${AGENTSTACK_PYTHON:-python3}" -c '
import json, os, sys
from pathlib import Path

def match_root(target, root):
    try:
        suffix = target.relative_to(root)
    except ValueError:
        # POSIX realpath preserves spelling on case-insensitive volumes. Match
        # the existing directory identity even when the target is a new file.
        try:
            root_stat = root.stat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        ancestors = target.parents if target.is_symlink() else (target, *target.parents)
        for ancestor in ancestors:
            try:
                if os.path.samestat(ancestor.stat(), root_stat):
                    suffix = target.relative_to(ancestor)
                    break
            except (FileNotFoundError, NotADirectoryError):
                continue
        else:
            return None
    # Match the instance resolver without following the final directory entry.
    sys.path.insert(0, sys.argv[2])
    from protected_roots import physical_spelling
    return physical_spelling(root, suffix.parts).relative_to(root)

try:
    data = json.load(sys.stdin)
    session = data.get("session_id", "")
    tool_input = data.get("tool_input", {})
    file_path = tool_input.get("file_path", tool_input.get("path", ""))
    if not isinstance(session, str) or not isinstance(file_path, str):
        raise ValueError("session_id and file_path must be strings")
    if any(c in session + file_path for c in ("\0", "\n", "\r")):
        raise ValueError("unsupported control character in path or session")
    if not file_path:
        print("__AGENTSTACK_NO_TARGET__")
        sys.exit(0)
    candidate = Path.home() / file_path[2:] if file_path.startswith("~/") else Path(file_path)
    if data.get("tool_name") in ("Delete", "MoveSource"):
        candidate = candidate.parent.resolve() / candidate.name
    else:
        candidate = candidate.resolve()
    # Split only at the protocol delimiter. Literal glob characters in roots
    # stay literal, and the first physical match still takes precedence.
    for raw in sys.argv[1].split(":"):
        # The original shell expanded each entry in a command substitution,
        # which removed trailing line feeds before resolving the root.
        raw = (sys.argv[3] + raw[1:] if raw.startswith("~/") else raw).rstrip("\n")
        if not raw:
            continue
        root = Path(raw).resolve()
        suffix = match_root(candidate, root)
        if suffix is not None:
            # Resolving an alias can introduce a delimiter absent from the input.
            if any(c in str(root) or c in str(suffix) for c in ("\n", "\r")):
                raise ValueError("unsupported line break in resolved reservation path")
            print(session)
            print(root)
            print(suffix)
            break
    else:
        print("__AGENTSTACK_NO_TARGET__")
except (ValueError, TypeError, AttributeError, OSError, RuntimeError) as exc:
    print("RESERVATION PATH INVALID: " + str(exc), file=sys.stderr)
    sys.exit(2)
' "$PROTECTED_ROOTS" "${PROJECT_CONTEXT_LIB%/*}/../bin/lib" "$HOME") || {
        echo "RESERVATION CONTEXT INVALID: cannot decode edit target or compare protected root" >&2
        return 2
    }
    [ "$context" = "__AGENTSTACK_NO_TARGET__" ] && return 1
    SESSION_ID="${context%%$'\n'*}"
    export AGENTSTACK_SESSION_ID="$SESSION_ID"
    local match="${context#*$'\n'}" suffix
    MATCHED_ROOT="${match%%$'\n'*}"
    suffix="${match#*$'\n'}"
    [ -n "$MATCHED_ROOT" ] || return 1

    if [[ "$suffix" == "." ]]; then
        FILE_PATH="$MATCHED_ROOT"
        REL_PATH="$(basename "$FILE_PATH")"
    else
        FILE_PATH="${MATCHED_ROOT%/}/$suffix"
        REL_PATH="$suffix"
    fi
    # Managed agents use the same absolute key across nested protected roots.
    if [[ "${AGENTSTACK_PROTECTION_CONTEXT:-}" == "workspace-v1" ]]; then
        REL_PATH="$FILE_PATH"
    fi
    RESERVATION_PROJECT_KEY="${PROJECT_KEY:-$MATCHED_ROOT}"
    RESERVATION_IDENTITY_PROJECT_KEY="$RESERVATION_PROJECT_KEY"
    export AGENTSTACK_LOOKUP_PROJECT_KEY="$RESERVATION_PROJECT_KEY"
    return 0
}

reservation_extract_session_id() {
    local tool_document="$1"
    SESSION_ID=$(printf '%s' "$tool_document" | python3 -c '
import json, sys
try:
    print(json.loads(sys.stdin.read()).get("session_id", ""))
except Exception:
    print("")
' 2>/dev/null || echo "")
    export AGENTSTACK_SESSION_ID="$SESSION_ID"
    RESERVATION_PROJECT_KEY="$PROJECT_KEY"
    export AGENTSTACK_LOOKUP_PROJECT_KEY="$RESERVATION_PROJECT_KEY"
}

reservation_failure_log() {
    local detail="$1"
    local log_file="$RUNTIME_DIR/release-failures.log"
    mkdir -p "$RUNTIME_DIR" 2>/dev/null || return 0
    printf '%s %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$detail" >> "$log_file" 2>/dev/null || true
}

# Send release_file_reservations. The third argument is a JSON list of paths;
# omit it to release every reservation owned by the agent. Errors are durable.
reservation_release_request() {
    local agent="$1"
    local project_key="$2"
    local paths_json="${3:-}"
    local lease_ids="${4:-}"
    local instance="${5:-}"
    local token=""
    if legacy_bearer_enabled; then
        token="$(get_legacy_http_bearer 2>/dev/null || true)"
    else
        local bearer_status=$?
        if [ "$bearer_status" -eq 2 ]; then
            reservation_failure_log "release agent=$agent project=$project_key error=invalid-bearer-mode"
            return 1
        fi
    fi
    QUERY_PROJECT_KEY="$project_key" QUERY_AGENT="$agent" \
        QUERY_PATHS_JSON="$paths_json" QUERY_TOKEN="$token" QUERY_URL="$MCP_URL" \
        QUERY_RELEASE_IDS="$lease_ids" QUERY_INSTANCE="$instance" \
        QUERY_INSTANCE_HELPER="${PROJECT_CONTEXT_LIB%/*}/instance-reservation.py" \
        QUERY_FAILURE_LOG="$RUNTIME_DIR/release-failures.log" "${AGENTSTACK_PYTHON:-python3}" - <<'PY'
import datetime
import json
import os
import runpy
import socket
import urllib.error
import urllib.request

agent = os.environ["QUERY_AGENT"]
project_key = os.environ["QUERY_PROJECT_KEY"]
url = os.environ.get("QUERY_URL", "http://127.0.0.1:18765/api/")
token = os.environ.get("QUERY_TOKEN", "")
paths_json = os.environ.get("QUERY_PATHS_JSON", "")
log_path = os.environ["QUERY_FAILURE_LOG"]

def fail(detail):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    safe = " ".join(str(detail).splitlines())
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(f"{stamp} release agent={agent} project={project_key} error={safe}\n")
    except OSError:
        pass
    print(safe)
    raise SystemExit(1)

arguments = {"project_key": project_key, "agent_name": agent}
instance = os.environ["QUERY_INSTANCE"]
if instance:
    try:
        helper = runpy.run_path(os.environ["QUERY_INSTANCE_HELPER"])
        arguments["file_reservation_ids"] = helper["_lease_ids"](json.loads(os.environ["QUERY_RELEASE_IDS"]))
    except (OSError, ValueError, KeyError, ImportError) as exc:
        fail(f"invalid checked reservation: {exc}")
elif paths_json:
    try:
        paths = json.loads(paths_json)
    except Exception as exc:
        fail(f"invalid paths JSON: {exc}")
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        fail("paths must be a JSON string list")
    arguments["paths"] = paths

payload = json.dumps({
    "jsonrpc": "2.0",
    "id": "reservation-release",
    "method": "tools/call",
    "params": {"name": "release_file_reservations", "arguments": arguments},
}).encode()
headers = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
if token:
    headers["Authorization"] = "Bearer " + token
request = urllib.request.Request(url, data=payload, headers=headers)
opener = None
if instance:
    class _KeepTheFirstAnswer(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args, **_kwargs):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _KeepTheFirstAnswer)
    try:
        helper["verify_mail_scope"](opener, url, headers, instance)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        fail(f"Mail scope check failed: {exc}")
try:
    with (opener.open if opener else urllib.request.urlopen)(request, timeout=5) as response:
        body = response.read().decode()
except urllib.error.HTTPError as exc:
    detail = exc.read().decode(errors="replace").strip()
    fail(f"HTTP {exc.code}: {detail or exc.reason}")
except (urllib.error.URLError, TimeoutError, ConnectionError, socket.timeout) as exc:
    fail(f"transport: {exc}")
except Exception as exc:
    fail(f"request failure: {exc}")

try:
    document = json.loads(body)
except Exception as exc:
    fail(f"invalid JSON response: {exc}")
if document.get("error") is not None:
    fail("MCP error: " + json.dumps(document["error"], sort_keys=True))
result = document.get("result")
if not isinstance(result, dict):
    fail("MCP result is not an object")
if result.get("isError") is True:
    fail("MCP tool result reports isError=true")
if instance:
    structured = result.get("structuredContent")
    released = structured.get("released") if isinstance(structured, dict) else None
    expected = len(set(arguments["file_reservation_ids"]))
    if type(released) is not int or released != expected:
        fail(f"checked reservation release count: expected {expected}, got {released!r}")
PY
}
