#!/usr/bin/env bash
# Shared ORRERY Mail registration helpers for agent launchers.
# SOURCE this file; callers are expected to run with set -euo pipefail.

if [ -n "${BASH_SOURCE:-}" ]; then _ags_register_src="${BASH_SOURCE[0]}"; else _ags_register_src="$0"; fi
AGS_REGISTER_LIB_DIR="$(cd "$(dirname "$_ags_register_src")" && pwd)"
# shellcheck source=agentstack-scientists.sh
. "$AGS_REGISTER_LIB_DIR/agentstack-scientists.sh"

# These are private per-call channels. Never let ambient environment select
# the diagnostic transport or an arbitrary diagnostic output path.
unset AGS_MCP_DIAG_FILE AGS_MCP_DIAG_STAGE

ags_mail_load_token() {
  local mail_env="${AGENTSTACK_MAIL_ENV:-${MAIL_ENV:-}}"
  if [[ -z "${MCP_AGENT_MAIL_TOKEN:-}" && -n "$mail_env" && -f "$mail_env" ]]; then
    local tok
    tok="$(grep HTTP_BEARER_TOKEN "$mail_env" 2>/dev/null | cut -d= -f2- || true)"
    [[ -n "$tok" ]] && export MCP_AGENT_MAIL_TOKEN="$tok"
  fi
  # The bearer token is optional (tokenless transports set
  # AGENTSTACK_MAIL_HTTP_BEARER_MODE=disabled). Without this the last evaluated
  # command is the `[[ -n "$tok" ]]` test, so "no token" returns 1 and the
  # `set -e` in every caller kills the launcher with no output at all.
  return 0
}

# Registration diagnostics deliberately carry only fixed labels and numeric
# transport/protocol facts. They never carry a response body, curl stderr,
# request arguments, names, endpoints, or credentials.
ags_registration_diag_reset() {
  AGS_REGISTRATION_DIAG_STAGE=""
  AGS_REGISTRATION_DIAG_REASON=""
  AGS_REGISTRATION_DIAG_CURL_EXIT=""
  AGS_REGISTRATION_DIAG_HTTP_STATUS=""
  AGS_REGISTRATION_DIAG_RPC_CODE=""
}

ags_registration_diag_set() {
  AGS_REGISTRATION_DIAG_STAGE="$1"
  AGS_REGISTRATION_DIAG_REASON="$2"
  AGS_REGISTRATION_DIAG_CURL_EXIT="${3:-}"
  AGS_REGISTRATION_DIAG_HTTP_STATUS="${4:-}"
  AGS_REGISTRATION_DIAG_RPC_CODE="${5:-}"
}

ags_registration_diag_write_file() {
  local diag_file="$1" stage="$2" reason="$3"
  local curl_exit="${4:-}" http_status="${5:-}" rpc_code="${6:-}"
  [[ -n "$diag_file" ]] || return 0
  case "$stage" in
    local-token|ensure_project|register_agent|response-parse|identity-check) ;;
    *) stage="register_agent" ;;
  esac
  case "$reason" in
    credential-unavailable|transport-failed|http-rejected|rpc-error|tool-error|invalid-response|identity-changed|input-missing|library-unavailable|unknown) ;;
    *) reason="unknown" ;;
  esac
  [[ "$curl_exit" =~ ^[0-9]+$ ]] || curl_exit=""
  [[ "$http_status" =~ ^[0-9]+$ ]] || http_status=""
  [[ "$rpc_code" =~ ^-?[0-9]+$ ]] || rpc_code=""
  (
    umask 077
    {
      printf 'stage=%s\n' "$stage"
      printf 'reason=%s\n' "$reason"
      [[ -n "$curl_exit" ]] && printf 'curl_exit=%s\n' "$curl_exit"
      [[ -n "$http_status" ]] && printf 'http_status=%s\n' "$http_status"
      [[ -n "$rpc_code" ]] && printf 'rpc_code=%s\n' "$rpc_code"
    } > "$diag_file"
  ) 2>/dev/null || true
}

ags_registration_diag_load_file() {
  local diag_file="$1" key value
  ags_registration_diag_reset
  [[ -f "$diag_file" ]] || return 0
  while IFS='=' read -r key value; do
    case "$key" in
      stage)
        case "$value" in
          local-token|ensure_project|register_agent|response-parse|identity-check) AGS_REGISTRATION_DIAG_STAGE="$value" ;;
        esac
        ;;
      reason)
        case "$value" in
          credential-unavailable|transport-failed|http-rejected|rpc-error|tool-error|invalid-response|identity-changed|input-missing|library-unavailable|unknown) AGS_REGISTRATION_DIAG_REASON="$value" ;;
        esac
        ;;
      curl_exit)
        [[ "$value" =~ ^[0-9]+$ ]] && AGS_REGISTRATION_DIAG_CURL_EXIT="$value"
        ;;
      http_status)
        [[ "$value" =~ ^[0-9]+$ ]] && AGS_REGISTRATION_DIAG_HTTP_STATUS="$value"
        ;;
      rpc_code)
        [[ "$value" =~ ^-?[0-9]+$ ]] && AGS_REGISTRATION_DIAG_RPC_CODE="$value"
        ;;
    esac
  done < "$diag_file"
}

ags_classify_mcp_response() {
  # Print one fixed classification. Free-form server strings are inspected
  # only to recognise the legacy "Error calling tool" envelope and are never
  # returned to the caller.
  "${AGENTSTACK_PYTHON:-python3}" -c '
import json
import sys

try:
    data = json.load(sys.stdin)
except Exception:
    print("invalid-response")
    raise SystemExit(0)

if not isinstance(data, dict):
    print("invalid-response")
    raise SystemExit(0)

error = data.get("error")
if error is not None:
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, int) and not isinstance(code, bool):
        print(f"rpc-error:{code}")
    else:
        print("rpc-error")
    raise SystemExit(0)

# Real MCP replies use a JSON-RPC result. A few supported legacy/fake
# transports return the result object directly, so preserve that normal form.
if "result" in data or "jsonrpc" in data:
    result = data.get("result")
    if not isinstance(result, dict):
        print("invalid-response")
        raise SystemExit(0)
else:
    result = data

is_error = result.get("isError")
if is_error is True:
    print("tool-error")
    raise SystemExit(0)
if "isError" in result and not isinstance(is_error, bool):
    print("invalid-response")
    raise SystemExit(0)

if "structuredContent" in result and not isinstance(result.get("structuredContent"), dict):
    print("invalid-response")
    raise SystemExit(0)

content = result.get("content")
if content is not None:
    if not isinstance(content, list):
        print("invalid-response")
        raise SystemExit(0)
    for part in content:
        if not isinstance(part, dict):
            print("invalid-response")
            raise SystemExit(0)
        text = part.get("text")
        if isinstance(text, str) and text.startswith("Error calling tool"):
            print("tool-error")
            raise SystemExit(0)

print("ok")
'
}

ags_mcp_response_has_project() {
  # ensure_project returns a project descriptor. Accept the response shapes
  # used by supported MCP transports, but require the descriptor itself to
  # carry a numeric project id; an empty success envelope is not enough.
  "${AGENTSTACK_PYTHON:-python3}" -c '
import json
import sys

try:
    data = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)

if not isinstance(data, dict):
    raise SystemExit(1)

if "result" in data or "jsonrpc" in data:
    root = data.get("result")
else:
    root = data

def has_project(obj, depth=0):
    if depth > 4 or not isinstance(obj, dict):
        return False
    project_id = obj.get("id")
    if isinstance(project_id, int) and not isinstance(project_id, bool):
        return True
    for key in ("result", "structuredContent"):
        if has_project(obj.get(key), depth + 1):
            return True
    content = obj.get("content")
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict) or not isinstance(part.get("text"), str):
                continue
            try:
                decoded = json.loads(part["text"])
            except Exception:
                continue
            if has_project(decoded, depth + 1):
                return True
    return False

raise SystemExit(0 if has_project(root) else 1)
'
}

ags_mcp_call() {
  [[ "${AGENTSTACK_MAIL_DISABLED:-0}" != "1" ]] || return 1
  local tool="$1"; shift
  local runtime_client
  runtime_client="$AGS_REGISTER_LIB_DIR/runtime_client.py"
  if ags_global_context_selected; then
    local runtime_mode
    runtime_mode="$("${AGENTSTACK_PYTHON:-python3}" "$runtime_client" mode)" || return 1
    if [[ "$runtime_mode" == "global" ]]; then
      "${AGENTSTACK_PYTHON:-python3}" "$runtime_client" call "$tool" "$@"
      return $?
    fi
  fi
  local mcp_url="${AGENTSTACK_MCP_URL:-${MCP_URL:-http://127.0.0.1:18765/mcp}}"
  local args_json payload
  args_json="$("${AGENTSTACK_PYTHON:-python3}" - "$tool" "$@" <<'PY'
import json
import sys

tool = sys.argv[1]
args = {}
for item in sys.argv[2:]:
    key, value = item.split("=", 1)
    # whois normally reads archive history. A provider check only needs the profile.
    if tool == "whois" and key == "include_recent_commits" and value in ("true", "false"):
        args[key] = value == "true"
    else:
        args[key] = value
print(json.dumps(args, separators=(",", ":")))
PY
)"
  payload="$("${AGENTSTACK_PYTHON:-python3}" - "$tool" "$args_json" <<'PY'
import json
import sys

print(json.dumps({
    "jsonrpc": "2.0",
    "id": "1",
    "method": "tools/call",
    "params": {"name": sys.argv[1], "arguments": json.loads(sys.argv[2])},
}, separators=(",", ":")))
PY
)"
  local auth=()
  [[ -n "${MCP_AGENT_MAIL_TOKEN:-}" ]] && auth=(-H "Authorization: Bearer $MCP_AGENT_MAIL_TOKEN")
  if [[ -n "${AGS_MCP_DIAG_FILE:-}" ]]; then
    local response_file http_status curl_exit diag_stage
    diag_stage="${AGS_MCP_DIAG_STAGE:-register_agent}"
    response_file="$(umask 077; mktemp "${TMPDIR:-/tmp}/agentstack-mcp-response.XXXXXX")" || {
      ags_registration_diag_write_file "$AGS_MCP_DIAG_FILE" "$diag_stage" "unknown"
      return 1
    }
    if http_status="$(printf '%s' "$payload" | curl -sS --max-time 30 -X POST "$mcp_url" \
      -H "Content-Type: application/json" -H "Accept: application/json" -H "Connection: close" \
      ${auth[@]+"${auth[@]}"} \
      --output "$response_file" --write-out '%{http_code}' \
      --data-binary @- 2>/dev/null)"; then
      curl_exit=0
    else
      curl_exit=$?
      ags_registration_diag_write_file "$AGS_MCP_DIAG_FILE" "$diag_stage" "transport-failed" "$curl_exit"
      rm -f "$response_file"
      return 1
    fi
    if [[ ! "$http_status" =~ ^[0-9]+$ || "$http_status" -lt 200 || "$http_status" -ge 300 ]]; then
      ags_registration_diag_write_file "$AGS_MCP_DIAG_FILE" "$diag_stage" "http-rejected" "" "$http_status"
      rm -f "$response_file"
      return 1
    fi
    if ! cat "$response_file"; then
      ags_registration_diag_write_file "$AGS_MCP_DIAG_FILE" "$diag_stage" "invalid-response"
      rm -f "$response_file"
      return 1
    fi
    rm -f "$response_file"
    return 0
  fi
  # `${auth[@]+"${auth[@]}"}` — macOS bash 3.2 treats a plain `"${auth[@]}"` on
  # an empty array as an unbound variable under `set -u`, so a tokenless call
  # would abort here instead of sending no Authorization header.
  printf '%s' "$payload" | curl -sf --max-time 30 -X POST "$mcp_url" \
    -H "Content-Type: application/json" -H "Accept: application/json" -H "Connection: close" \
    ${auth[@]+"${auth[@]}"} \
    --data-binary @- 2>/dev/null
}

ags_mcp_call_diagnosed() {
  local stage="$1" tool="$2" diag_file response classification call_status rpc_code
  shift 2
  ags_registration_diag_reset
  AGS_MCP_RESPONSE=""
  diag_file="$(umask 077; mktemp "${TMPDIR:-/tmp}/agentstack-mcp-diag.XXXXXX")" || {
    ags_registration_diag_set "$stage" "unknown"
    return 1
  }
  if response="$(AGS_MCP_DIAG_FILE="$diag_file" AGS_MCP_DIAG_STAGE="$stage" ags_mcp_call "$tool" "$@")"; then
    call_status=0
  else
    call_status=$?
  fi
  if [[ "$call_status" != "0" ]]; then
    ags_registration_diag_load_file "$diag_file"
    if [[ -z "$AGS_REGISTRATION_DIAG_STAGE" || -z "$AGS_REGISTRATION_DIAG_REASON" ]]; then
      ags_registration_diag_set "$stage" "unknown"
    fi
    rm -f "$diag_file"
    return 1
  fi
  rm -f "$diag_file"

  classification="$(printf '%s' "$response" | ags_classify_mcp_response)"
  case "$classification" in
    ok)
      AGS_MCP_RESPONSE="$response"
      return 0
      ;;
    rpc-error:*)
      rpc_code="${classification#rpc-error:}"
      ags_registration_diag_set "$stage" "rpc-error" "" "" "$rpc_code"
      ;;
    rpc-error)
      ags_registration_diag_set "$stage" "rpc-error"
      ;;
    tool-error)
      ags_registration_diag_set "$stage" "tool-error"
      ;;
    *)
      ags_registration_diag_set "$stage" "invalid-response"
      ;;
  esac
  return 1
}

ags_mcp_has_error() {
  # Exit 0 (== "has error") when the MCP response signals failure at EITHER the
  # JSON-RPC layer (top-level "error") OR the tool layer. A tool failure comes
  # back as a normal JSON-RPC result with result.isError == true and a
  # content[].text like "Error calling tool '...': ...", which a top-level
  # "error" check alone silently passes through.
  "${AGENTSTACK_PYTHON:-python3}" -c '
import json, sys
try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)
if data.get("error"):
    sys.exit(0)
result = data.get("result") if isinstance(data, dict) else None
if isinstance(result, dict):
    if result.get("isError") is True:
        sys.exit(0)
    content = result.get("content")
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str) and text.startswith("Error calling tool"):
                    sys.exit(0)
sys.exit(1)
'
}

# The ORRERY Mail row id from a register_agent reply (plain, structuredContent,
# or a JSON text block). Empty when the reply carries none. The id is the key
# of the session index, which is why a shell-side registration needs it.
ags_extract_agent_id() {
  "${AGENTSTACK_PYTHON:-python3}" -c '
import json, sys

def candidate_id(obj):
    if isinstance(obj, dict) and isinstance(obj.get("id"), int):
        return obj["id"]
    return None

try:
    data = json.load(sys.stdin)
except Exception:
    print("")
    sys.exit(0)

result = data.get("result") if isinstance(data, dict) else None
# JSON-RPC envelope ids correlate requests and responses; they are not ORRERY
# agent row ids. Only plain (non-envelope) payloads may use a top-level id.
is_jsonrpc_envelope = isinstance(data, dict) and "jsonrpc" in data
found = None if is_jsonrpc_envelope else candidate_id(data)
if found is None:
    found = candidate_id(result)
if found is None and isinstance(result, dict):
    found = candidate_id(result.get("structuredContent"))
    if found is None and isinstance(result.get("content"), list):
        for part in result["content"]:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                try:
                    found = candidate_id(json.loads(part["text"]))
                except Exception:
                    found = None
                if found is not None:
                    break
print("" if found is None else found)
'
}

# The registration's `retired_at` (empty when the row is active).
ags_extract_retired_at() {
  "${AGENTSTACK_PYTHON:-python3}" -c '
import json, sys
try:
    result = json.load(sys.stdin).get("result") or {}
except Exception:
    result = {}
data = result.get("structuredContent") if isinstance(result, dict) else None
if not isinstance(data, dict):
    data = {}
    for part in (result.get("content") or []) if isinstance(result, dict) else []:
        try:
            data = json.loads(part.get("text", ""))
            break
        except Exception:
            continue
value = data.get("retired_at") if isinstance(data, dict) else None
print(value if isinstance(value, str) else "")
'
}

ags_extract_agent_name() {
  "${AGENTSTACK_PYTHON:-python3}" -c '
import json, sys

def candidate_names(obj):
    if isinstance(obj, dict):
        for key in ("name", "agent_name"):
            value = obj.get(key)
            if isinstance(value, str) and value:
                yield value

try:
    data = json.load(sys.stdin)
except Exception:
    print("")
    sys.exit(0)

for name in candidate_names(data):
    print(name)
    sys.exit(0)

result = data.get("result") if isinstance(data, dict) else None
for name in candidate_names(result):
    print(name)
    sys.exit(0)
if isinstance(result, dict):
    structured = result.get("structuredContent")
    for name in candidate_names(structured):
        print(name)
        sys.exit(0)
    content = result.get("content")
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            text = part.get("text")
            if not isinstance(text, str):
                continue
            try:
                obj = json.loads(text)
            except Exception:
                continue
            for name in candidate_names(obj):
                print(name)
                sys.exit(0)
print("")
'
}

ags_extract_registration_token() {
  "${AGENTSTACK_PYTHON:-python3}" -c '
import json, sys

def candidate_tokens(obj):
    if isinstance(obj, dict):
        value = obj.get("registration_token")
        if isinstance(value, str) and value:
            yield value

try:
    data = json.load(sys.stdin)
except Exception:
    print("")
    sys.exit(0)

for token in candidate_tokens(data):
    print(token)
    sys.exit(0)

result = data.get("result") if isinstance(data, dict) else None
for token in candidate_tokens(result):
    print(token)
    sys.exit(0)
if isinstance(result, dict):
    structured = result.get("structuredContent")
    for token in candidate_tokens(structured):
        print(token)
        sys.exit(0)
    content = result.get("content")
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            text = part.get("text")
            if not isinstance(text, str):
                continue
            try:
                obj = json.loads(text)
            except Exception:
                continue
            for token in candidate_tokens(obj):
                print(token)
                sys.exit(0)
print("")
'
}

ags_generate_registration_token() {
  "${AGENTSTACK_PYTHON:-python3}" -c 'import secrets; print(secrets.token_urlsafe(32))'
}

ags_registration_runtime_dir() {
  printf '%s\n' "${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}"
}

ags_agent_token_key() {
  printf '%s' "$1" | LC_ALL=C tr -c 'A-Za-z0-9_.-' '_'
}

ags_registration_token_file() {
  local agent_name="$1" runtime_dir key
  [[ -n "$agent_name" ]] || return 1
  runtime_dir="$(ags_registration_runtime_dir)"
  key="$(ags_agent_token_key "$agent_name")"
  [[ -n "$key" ]] || return 1
  printf '%s/agent_token_%s\n' "$runtime_dir" "$key"
}

ags_load_registration_token() {
  local agent_name="$1" token_file token
  token_file="$(ags_registration_token_file "$agent_name")" || return 1
  [[ -f "$token_file" ]] || return 1
  IFS= read -r token < "$token_file" || true
  [[ -n "$token" ]] || return 1
  printf '%s\n' "$token"
}

ags_store_registration_token() {
  local agent_name="$1" registration_token="$2" runtime_dir token_file
  [[ -n "$agent_name" && -n "$registration_token" ]] || return 0
  runtime_dir="$(ags_registration_runtime_dir)"
  token_file="$(ags_registration_token_file "$agent_name")" || return 1
  mkdir -p "$runtime_dir" || return 1
  ( umask 077 && printf '%s' "$registration_token" > "$token_file" ) || return 1
  chmod 600 "$token_file" 2>/dev/null || true
}

# Record that ORRERY Mail granted a different identity than the one requested.
# The dashboard reads this file and says so on the agent, because the only
# other trace is a missing portrait — which reads as a style, not a fault.
# Best effort: a spawn that otherwise worked must not fail over bookkeeping.
ags_record_name_substitution() {
  local registered="$1" requested="$2" runtime_dir store
  [[ -n "$registered" && -n "$requested" && "$registered" != "$requested" ]] || return 0
  runtime_dir="$(ags_registration_runtime_dir)"
  store="$runtime_dir/name-substitutions.json"
  mkdir -p "$runtime_dir" || return 1
  "${AGENTSTACK_PYTHON:-python3}" - "$store" "$registered" "$requested" <<'PY' || return 1
import json
import os
import pathlib
import sys
from datetime import datetime, timezone

store, registered, requested = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
try:
    data = json.loads(store.read_text(encoding="utf-8"))
except (OSError, ValueError):
    data = {}
if not isinstance(data, dict):
    data = {}
data[registered] = {
    "requested": requested,
    "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
}
tmp = store.with_name(store.name + f".{os.getpid()}.tmp")
tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
tmp.replace(store)
PY
}

ags_apply_contact_policy() {
  if ags_global_context_selected; then
    local context_mode
    context_mode="$("${AGENTSTACK_PYTHON:-python3}" "$AGS_REGISTER_LIB_DIR/runtime_client.py" mode)" || return 1
    if [[ "$context_mode" == "global" ]]; then
      "${AGENTSTACK_PYTHON:-python3}" "$AGS_REGISTER_LIB_DIR/runtime_client.py" policy >/dev/null
      return $?
    fi
  fi
  local project_key="$1" agent_name="$2" registration_token="${3:-}" policy
  [[ -n "$project_key" && -n "$agent_name" && -n "$registration_token" ]] || return 0
  if [[ ${AGENTSTACK_CONTACT_POLICY+x} ]]; then
    policy="$AGENTSTACK_CONTACT_POLICY"
  else
    policy="open"
  fi
  [[ -n "$policy" ]] || return 0
  policy="$(printf '%s' "$policy" | LC_ALL=C tr '[:upper:]' '[:lower:]')"
  case "$policy" in
    closed)
      policy="contacts_only"
      ;;
    skip|none|off|disabled)
      return 0
      ;;
  esac
  # Try WITHOUT the owner token first: the bundled ORRERY Mail's
  # set_contact_policy has no registration_token parameter and rejects it, so a
  # token-first call failed on every registration before the real one (#51).
  # Legacy deployments gated the call on the agent's registration_token; only
  # when the token-less call errors is it retried with the token, so the policy
  # is not silently left at the server default there. Both paths are
  # best-effort. Callers run under `set -e` (agentstack-preregister-child calls
  # this directly as its last step), so a failed call must not end them.
  local resp
  resp="$(ags_mcp_call "set_contact_policy" \
    "project_key=$project_key" \
    "agent_name=$agent_name" \
    "policy=$policy" 2>/dev/null)" || resp=""
  if [[ -z "$resp" ]] || printf '%s' "$resp" | ags_mcp_has_error; then
    ags_mcp_call "set_contact_policy" \
      "project_key=$project_key" \
      "agent_name=$agent_name" \
      "policy=$policy" \
      "registration_token=$registration_token" >/dev/null 2>&1 || true
  fi
}

ags_sanitize_agent_name() {
  # Keep this byte-for-byte compatible with Mail's [^A-Za-z0-9]+ removal and
  # 128-character limit. The C locale makes the shell character class ASCII.
  printf '%s' "$1" | LC_ALL=C tr -cd '[:alnum:]' | LC_ALL=C cut -c 1-128
}

ags_registered_profile() {
  local response
  response="$(ags_mcp_call whois "project_key=$1" "agent_name=$2" include_recent_commits=false)" || return 1
  [[ "$(printf '%s' "$response" | ags_classify_mcp_response)" == "ok" ]] || return 1
  printf '%s' "$response" | "${AGENTSTACK_PYTHON:-python3}" -c '
import json, re, sys

reply = json.load(sys.stdin)
result = reply.get("result", reply)
profile = result.get("structuredContent", result)
if "program" not in profile:
    for part in result.get("content") or []:
        try:
            data = json.loads(part.get("text", ""))
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict) and "program" in data:
            profile = data
            break
program = profile.get("program")
name = profile.get("name")
if not isinstance(program, str) or not program.strip() or any(c in program for c in "\t\r\n"):
    raise SystemExit(1)
if not isinstance(name, str) or name.casefold() != sys.argv[1].casefold():
    raise SystemExit(1)
model = profile.get("model")
if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,255}", model):
    model = ""
print(program + "\t" + model)
' "$2"
}

# Group one whois reply read from stdin into available | occupied | unknown.
#
# Current Mail reports a free name as a typed tool error, and a name owned by
# a pre-cutover project as AGENT_ORIGIN_MISMATCH. Older Mail has no typed
# errors at all, so a reply without one falls back to the wording rules this
# launcher used before the codes existed:
#   - "requires registration_token" / "already authenticated" -> occupied
#   - "not found" / "does not exist" / "no such agent" / "unknown agent" -> available
# A typed error wins over the text. Anything else - including older Mail's
# "does not match the original Mail project", whose text is identical to the
# current origin-mismatch message - is unknown, never a free name.
ags_classify_agent_name_response() {
  local response
  response="$(cat)"
  case "$(printf '%s' "$response" | ags_classify_mcp_response)" in
    ok)
      if [[ -n "$(printf '%s' "$response" | ags_extract_agent_name)" ]]; then
        printf 'occupied\n'
      else
        printf 'unknown\n'
      fi
      ;;
    tool-error)
      printf '%s' "$response" | "${AGENTSTACK_PYTHON:-python3}" -c '
import json, re, sys

try:
    reply = json.load(sys.stdin)
except Exception:
    print("unknown")
    raise SystemExit(0)

result = reply.get("result", reply) if isinstance(reply, dict) else None
if not isinstance(result, dict):
    print("unknown")
    raise SystemExit(0)

structured = result.get("structuredContent")
error = structured.get("error") if isinstance(structured, dict) else None
code = error.get("type") if result.get("isError") is True and isinstance(error, dict) else None
if isinstance(code, str):
    print({"NOT_FOUND": "available", "AGENT_ORIGIN_MISMATCH": "occupied"}.get(code, "unknown"))
    raise SystemExit(0)

text = "\n".join(
    part.get("text", "")
    for part in (result.get("content") or [])
    if isinstance(part, dict) and isinstance(part.get("text"), str)
)
if re.search(r"requires[ _]registration_token|already authenticated", text, re.I):
    print("occupied")
elif re.search(r"not found|does not exist|no such agent|unknown agent", text, re.I):
    print("available")
else:
    print("unknown")
'
      ;;
    *)
      printf 'unknown\n'
      ;;
  esac
}

ags_agent_name_status_once() {
  if ags_global_context_selected; then
    local context_mode
    context_mode="$("${AGENTSTACK_PYTHON:-python3}" "$AGS_REGISTER_LIB_DIR/runtime_client.py" mode)" || { printf 'unknown\n'; return 0; }
    if [[ "$context_mode" == "global" ]]; then printf 'unknown\n'; return 0; fi
  fi
  local project_key="$1" lookup_name="$2" response
  if ! response="$(ags_mcp_call "whois" "project_key=$project_key" "agent_name=$lookup_name" \
    include_recent_commits=false format=json 2>/dev/null)" || [[ -z "$response" ]]; then
    printf 'unknown\n'
    return 0
  fi
  printf '%s\n' "$response" | ags_classify_agent_name_response
}

ags_agent_name_status() {
  local project_key="$1" agent_name="$2" lookup_name name_status

  # Preserve old Mail identities that stored punctuation verbatim. Only when
  # that exact spelling is positively absent do we probe the registration form
  # used by current Mail versions.
  name_status="$(ags_agent_name_status_once "$project_key" "$agent_name")"
  if [[ "$name_status" != "available" ]]; then
    printf '%s\n' "$name_status"
    return 0
  fi

  lookup_name="$(ags_sanitize_agent_name "$agent_name")"
  if [[ -z "$lookup_name" ]]; then
    printf 'unknown\n'
    return 0
  fi
  if [[ "$lookup_name" == "$agent_name" ]]; then
    printf 'available\n'
    return 0
  fi
  ags_agent_name_status_once "$project_key" "$lookup_name"
}

# Back-compat wrapper: true only for a positively confirmed existing agent.
# Callers deciding whether a name is FREE must use ags_agent_name_available
# instead, so that 'unknown' is never mistaken for 'available'.
ags_agent_exists() {
  local name_status
  name_status="$(ags_agent_name_status "$1" "$2")"
  [[ "$name_status" == "occupied" ]]
}

# Fail-closed availability check: only an explicit 'available' passes.
ags_agent_name_available() {
  local name_status
  name_status="$(ags_agent_name_status "$1" "$2")"
  [[ "$name_status" == "available" ]]
}

ags_pick_scientist_name() {
  local _prefix="${1:-}"
  ags_pick_adjective_scientist_name
}

# Consecutive 'unknown' answers mean the availability check itself is broken
# (server down mid-run, auth wall, timeouts). Handing out a name we could not
# verify is exactly the failure mode this guard exists to prevent, so stop.
AGS_NAME_UNKNOWN_LIMIT="${AGENTSTACK_NAME_UNKNOWN_LIMIT:-3}"

ags_pick_available_agent_name() {
  if ags_global_context_selected; then
    local context_mode
    context_mode="$("${AGENTSTACK_PYTHON:-python3}" "$AGS_REGISTER_LIB_DIR/runtime_client.py" mode)" || return 1
    if [[ "$context_mode" == "global" ]]; then
      echo 'agentstack: GLOBAL_NAME_REQUIRES_ATOMIC_REGISTER' >&2
      return 1
    fi
  fi
  local project_key="$1" _prefix="$2" preferred_name="${3:-}"
  local attempts="${AGENTSTACK_AGENT_NAME_ATTEMPTS:-75}"
  local adjective scientist candidate i name_status
  local unknowns=0

  if [[ -n "$preferred_name" ]]; then
    name_status="$(ags_agent_name_status "$project_key" "$preferred_name")"
    if [[ "$name_status" == "available" ]]; then
      ags_note_scientist_used "$preferred_name" || true
      printf '%s\n' "$preferred_name"
      return 0
    fi
    if [[ "$name_status" == "unknown" ]]; then
      echo "agentstack: cannot verify whether '$preferred_name' is free (ORRERY Mail unreachable or refusing whois); refusing to claim it." >&2
      return 1
    fi
  fi

  for ((i = 0; i < attempts; i++)); do
    candidate="$(ags_pick_adjective_scientist_name)" || return 1
    name_status="$(ags_agent_name_status "$project_key" "$candidate")"
    case "$name_status" in
      available)
        # Record only on the claim: the loop discards candidates, and recording
        # those would burn through the roster with surnames nobody is using.
        ags_note_scientist_used "$candidate" || true
        printf '%s\n' "$candidate"; return 0 ;;
      occupied)  unknowns=0 ;;
      *)
        unknowns=$((unknowns + 1))
        if (( unknowns >= AGS_NAME_UNKNOWN_LIMIT )); then
          echo "agentstack: name availability checks failed $unknowns times in a row; refusing to pick a name that may already be in use." >&2
          return 1
        fi
        ;;
    esac
  done

  for ((i = 2; i < attempts + 200; i++)); do
    adjective="$(ags_pick_adjective)" || return 1
    scientist="$(ags_pick_scientist)" || return 1
    candidate="${adjective}-${i}-${scientist}"
    name_status="$(ags_agent_name_status "$project_key" "$candidate")"
    case "$name_status" in
      available)
        # Record only on the claim: the loop discards candidates, and recording
        # those would burn through the roster with surnames nobody is using.
        ags_note_scientist_used "$candidate" || true
        printf '%s\n' "$candidate"; return 0 ;;
      occupied)  unknowns=0 ;;
      *)
        unknowns=$((unknowns + 1))
        if (( unknowns >= AGS_NAME_UNKNOWN_LIMIT )); then
          echo "agentstack: name availability checks failed $unknowns times in a row; refusing to pick a name that may already be in use." >&2
          return 1
        fi
        ;;
    esac
  done

  return 1
}

ags_register_session() {
  local project_key="$1" program="$2" model="$3" prefix="$4" work_dir="$5" requested_name="${6:-}" requested_mode="${7:-reserved}"
  AGS_REGISTERED_AGENT_NAME=""
  AGS_REGISTERED_AGENT_ID=""
  AGS_REGISTERED_RETIRED_AT=""
  AGS_REGISTERED_REGISTRATION_TOKEN=""
  AGS_REQUESTED_AGENT_NAME=""
  AGS_SERVER_RETURNED_AGENT_NAME=""
  AGS_AGENT_NAME_SUBSTITUTED=0
  ags_registration_diag_reset

  if ags_global_context_selected; then
    local context_mode context_row
    context_mode="$("${AGENTSTACK_PYTHON:-python3}" "$AGS_REGISTER_LIB_DIR/runtime_client.py" mode)" || return 1
    if [[ "$context_mode" == "global" ]]; then
      context_row="$("${AGENTSTACK_PYTHON:-python3}" "$AGS_REGISTER_LIB_DIR/runtime_client.py" session "$program" "$model" "$requested_name")" || return 1
      AGS_REGISTERED_AGENT_NAME="$(printf '%s' "$context_row" | "${AGENTSTACK_PYTHON:-python3}" -c 'import json,sys; print(json.load(sys.stdin)["name"])')"
      AGS_REGISTERED_AGENT_ID="$(printf '%s' "$context_row" | "${AGENTSTACK_PYTHON:-python3}" -c 'import json,sys; print(json.load(sys.stdin)["agent_id"])')"
      return 0
    fi
  fi
  local task_description="Agent session in $work_dir"
  case "$program" in
    claude-code) task_description="Claude session in $work_dir" ;;
    codex|codex-cli) task_description="Codex session in $work_dir" ;;
  esac

  local agent_name="$requested_name"
  if [[ -z "$agent_name" ]]; then
    agent_name="$(ags_pick_available_agent_name "$project_key" "$prefix")" || return 1
  elif [[ "$requested_mode" == "candidate" ]]; then
    agent_name="$(ags_pick_available_agent_name "$project_key" "$prefix" "$agent_name")" || return 1
  fi
  AGS_REQUESTED_AGENT_NAME="$agent_name"

  if ! ags_mcp_call_diagnosed "ensure_project" "ensure_project" "human_key=$project_key"; then
    return 1
  fi
  if ! printf '%s' "$AGS_MCP_RESPONSE" | ags_mcp_response_has_project; then
    ags_registration_diag_set "ensure_project" "invalid-response"
    return 1
  fi

  # Ambient owner credentials are valid only for an explicitly verified
  # reserved identity. Candidate/top-level registration must not adopt a token
  # inherited from another tmux session.
  local registration_token=""
  if [[ "$requested_mode" == "reserved" && -n "$requested_name" ]]; then
    registration_token="${CHILD_REGISTRATION_TOKEN:-}"
    if [[ -z "$registration_token" ]]; then
      registration_token="$(ags_load_registration_token "$agent_name" 2>/dev/null || true)"
    fi
  fi
  # Mint a fresh owner token only for a name the server positively reports as
  # free. An 'unknown' answer must not mint one: that is how an unverified name
  # used to get claimed on top of a live agent.
  if [[ -z "$registration_token" ]] && ags_agent_name_available "$project_key" "$agent_name"; then
    registration_token="$(ags_generate_registration_token)" || return 1
  fi

  local register_args=(
    "project_key=$project_key"
    "program=$program"
    "model=$model"
    "name=$agent_name"
    "task_description=$task_description"
  )
  [[ -n "$registration_token" ]] && register_args+=("registration_token=$registration_token")

  local result registered registered_token
  if ! ags_mcp_call_diagnosed "register_agent" "register_agent" "${register_args[@]}"; then
    return 1
  fi
  result="$AGS_MCP_RESPONSE"
  registered="$(printf '%s' "$result" | ags_extract_agent_name)"
  if [[ -z "$registered" ]]; then
    ags_registration_diag_set "response-parse" "invalid-response"
    return 1
  fi
  AGS_SERVER_RETURNED_AGENT_NAME="$registered"
  if [[ "$registered" != "$agent_name" ]]; then
    AGS_AGENT_NAME_SUBSTITUTED=1
    # A reserved identity already has a parent task, owner token, tmux metadata,
    # and inbox addressed to the requested name. Adopting a replacement here
    # would strand all of those under the old name. Candidate/top-level launch
    # paths may reconcile their not-yet-started tmux session to the read-back,
    # but an existing identity must fail closed.
    if [[ "$requested_mode" == "reserved" ]]; then
      ags_registration_diag_set "identity-check" "identity-changed"
      return 2
    fi
  fi
  registered_token="$(printf '%s' "$result" | ags_extract_registration_token)"
  [[ -n "$registered_token" ]] || registered_token="$registration_token"
  if [[ -n "$registered_token" ]]; then
    CHILD_REGISTRATION_TOKEN="$registered_token"
    AGS_REGISTERED_REGISTRATION_TOKEN="$registered_token"
    export CHILD_REGISTRATION_TOKEN
    ags_store_registration_token "$registered" "$registered_token" || true
    ags_apply_contact_policy "$project_key" "$registered" "$registered_token"
  fi
  AGS_REGISTERED_AGENT_NAME="$registered"
  AGS_REGISTERED_AGENT_ID="$(printf '%s' "$result" | ags_extract_agent_id)"
  AGS_REGISTERED_RETIRED_AT="$(printf '%s' "$result" | ags_extract_retired_at)"
  printf '%s\n' "$registered"
}

# Unretire a row whose owner the caller has already authenticated and judged
# eligible. Only the Mail call and its read-back live here: the caller decides
# when (and whether) a retired identity may come back.
ags_unretire_owned_identity() {
  if ags_global_context_selected; then
    local context_mode
    context_mode="$("${AGENTSTACK_PYTHON:-python3}" "$AGS_REGISTER_LIB_DIR/runtime_client.py" mode)" || return 1
    if [[ "$context_mode" == "global" ]]; then
      "${AGENTSTACK_PYTHON:-python3}" "$AGS_REGISTER_LIB_DIR/runtime_client.py" call unretire_agent >/dev/null
      return $?
    fi
  fi
  local project_key="$1" agent_name="$2"
  [[ -n "$project_key" && -n "$agent_name" ]] || return 1
  ags_mcp_call_diagnosed "unretire_agent" "unretire_agent" \
    "project_key=$project_key" "agent_name=$agent_name" || return 1
  printf '%s' "$AGS_MCP_RESPONSE" | "${AGENTSTACK_PYTHON:-python3}" -c '
import json, sys
project_key, agent_name = sys.argv[1:3]
try:
    result = json.load(sys.stdin).get("result") or {}
except Exception:
    raise SystemExit(1)
data = result.get("structuredContent") if isinstance(result, dict) else None
if not isinstance(data, dict):
    data = {}
    for part in (result.get("content") or []) if isinstance(result, dict) else []:
        try:
            data = json.loads(part.get("text", ""))
            break
        except Exception:
            continue
ok = (isinstance(data, dict) and data.get("status") == "active"
      and data.get("agent_name") == agent_name and data.get("project_key") == project_key)
raise SystemExit(0 if ok else 1)
' "$project_key" "$agent_name"
}

ags_start_mail_watcher() {
  local tmux_bin="$1" hooks_dir="$2"
  local watcher_session="${AGENTSTACK_MAIL_WATCHER_SESSION:-mail-watcher}"
  [[ -n "$tmux_bin" && -n "$hooks_dir" && -f "$hooks_dir/watch_agent_mail_signals.sh" ]] || return 0
  # The installer now runs the watcher as a launchd / systemd service. When that
  # (or any other) watcher holds the single-instance lock, a tmux copy would
  # only start, print "duplicate", and exit — so this is a fallback, not the
  # primary path.
  local pidfile="${AGENTSTACK_MAIL_WATCHER_PIDFILE:-${AGENTSTACK_MAIL_WATCHER_LOCK_DIR:-${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}/mail-watcher.lock}/watcher.pid}"
  if [[ -f "$pidfile" ]]; then
    local watcher_pid
    watcher_pid="$(head -n 1 "$pidfile" 2>/dev/null | tr -d '[:space:]')"
    if [[ "$watcher_pid" =~ ^[0-9]+$ ]] && kill -0 "$watcher_pid" 2>/dev/null; then
      return 0
    fi
  fi
  if ! "$tmux_bin" has-session -t "=$watcher_session" 2>/dev/null; then
    "$tmux_bin" new-session -d -s "$watcher_session" \
      "bash '$hooks_dir/watch_agent_mail_signals.sh'" >/dev/null 2>&1 \
      && echo "info: started mail-watcher" >&2 || true
  fi
}

ags_record_managed_agent() {
  local managed_file="$1" agent_name="$2"
  [[ -n "$managed_file" && -n "$agent_name" ]] || return 0
  mkdir -p "$(dirname "$managed_file")" 2>/dev/null || true
  grep -qxF "$agent_name" "$managed_file" 2>/dev/null || echo "$agent_name" >> "$managed_file"
}

# --- macOS TCC (privacy-protected folder) access guard ------------------------
# When an agent's working directory sits inside a macOS privacy-protected folder
# (~/Desktop, ~/Downloads, ~/Documents by default) AND the agent cannot read
# files there, macOS is denying access based on the *terminal identity* this
# process inherited — not on file permissions. On a delegate chain that identity
# propagates from the ancestor that launched the ROOT agent: if that ancestor ran
# in a terminal WITHOUT Full Disk Access (e.g. Terminal.app), every descendant
# inherits it (via the env carried into `tmux new-session`) and hits a bare
# `EPERM` ("Operation not permitted") that is almost impossible to diagnose,
# because the tmux server may be owned by an FDA terminal (e.g. Ghostty) while an
# individual pane still carries the non-FDA identity.
#
# This is a DETECT-AND-WARN guard only: it never blocks a spawn and it fires only
# on an actual read failure inside a protected folder (a functional probe → zero
# false positives when access works). Override the protected-dir list with
# AGENTSTACK_TCC_DIRS (colon-separated; legacy whitespace lists also work) or
# disable with AGENTSTACK_TCC_GUARD=0.
ags_tcc_dir_is_protected() {
  local dir="$1" p
  local dirs="${AGENTSTACK_TCC_DIRS:-$HOME/Desktop:$HOME/Downloads:$HOME/Documents}"
  if [[ "$dirs" == *:* ]]; then
    local IFS=:
    for p in $dirs; do
      [[ -n "$p" ]] || continue
      [[ "$dir" == "$p" || "$dir" == "$p"/* ]] && return 0
    done
    return 1
  fi
  # Compatibility with pre-0.9 examples that used a whitespace list.
  for p in $dirs; do
    [[ -n "$p" ]] || continue
    [[ "$dir" == "$p" || "$dir" == "$p"/* ]] && return 0
  done
  return 1
}

ags_warn_tcc_access() {
  local dir="$1" probe
  [[ "${AGENTSTACK_TCC_GUARD:-1}" != "0" ]] || return 0
  [[ "$(uname -s 2>/dev/null)" == "Darwin" ]] || return 0
  [[ -n "$dir" && -d "$dir" ]] || return 0
  ags_tcc_dir_is_protected "$dir" || return 0
  # Functional probe: read one byte from the first regular file in the dir.
  probe="$(find "$dir" -maxdepth 1 -type f 2>/dev/null | head -1)"
  [[ -n "$probe" ]] || return 0
  head -c 1 "$probe" >/dev/null 2>&1 && return 0   # readable → no TCC problem
  {
    printf '\n⚠️  agentstack: cannot read files under a macOS privacy-protected folder:\n'
    printf '      %s\n' "$dir"
    printf '    This agent inherited a terminal identity WITHOUT access to that folder\n'
    printf '    (typically a non-Full-Disk-Access terminal such as Terminal.app somewhere up\n'
    printf '    the launch chain). Files here will fail with "Operation not permitted" (EPERM).\n'
    printf '    Fix (either one):\n'
    printf '      • Relaunch the ROOT agent from a Full-Disk-Access terminal (e.g. Ghostty), or\n'
    printf '      • Move the project outside ~/Desktop, ~/Downloads, ~/Documents.\n'
    printf "    A running agent's access context cannot be changed in place — recreate the session.\n\n"
  } >&2
  return 0
}

ags_global_call_json() {
  "${AGENTSTACK_PYTHON:-python3}" "$AGS_REGISTER_LIB_DIR/runtime_client.py" call-json "$1"
}

# Explicit global child operations; 125 means the default legacy path continues.
ags_global_context_selected() {
  . "$AGS_REGISTER_LIB_DIR/global-client-loader.sh"
  ags_client_select "$@" && return 0
  [[ "$?" != 125 ]]
}

ags_global_entry() {
  "${AGENTSTACK_PYTHON:-python3}" "$AGS_REGISTER_LIB_DIR/runtime_client.py" entry "$@"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  if [[ "${1:-}" == call-json ]]; then
    shift
    ags_global_call_json "$@"
  else
    ags_global_entry "$@"
  fi
fi
