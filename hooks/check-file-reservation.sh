#!/bin/bash

# Explicit isolated fresh caller only. Never discover a context from old name,
# project or token state, and never fall through after a fresh refusal.
if [[ "${AGENTSTACK_FRESH_CLIENT_CONTEXT+x}" == x || "${AGENTSTACK_RUNTIME_MODE:-legacy}" == fresh ]]; then
  if [[ -z "${AGENTSTACK_FRESH_CLIENT_CONTEXT:-}" || -n "${AGENTSTACK_CLIENT_CONFIG:-}" || -n "${AGENTSTACK_GLOBAL_SERVER_CONFIG:-}" ]]; then
    printf '%s\n' FRESH_CONTEXT_CONFLICT >&2
    exit 2
  fi
  case "${AGENTSTACK_RUNTIME_MODE:-legacy}" in
    legacy|fresh) ;;
    *) printf '%s\n' FRESH_CONTEXT_CONFLICT >&2; exit 2 ;;
  esac
  if "${AGENTSTACK_PYTHON:-python3}" -m agentstack_mail.fresh_guard --context "$AGENTSTACK_FRESH_CLIENT_CONTEXT"; then
    exit 0
  fi
  exit 2
fi

# Decide explicit global context before loading any legacy environment/state.
_ags_global_loader="$(cd "$(dirname "${BASH_SOURCE[0]}")/../bin/lib" && pwd)/global-client-loader.sh"
. "$_ags_global_loader" || exit 2
if declare -F ags_client_entry >/dev/null; then
  _ags_global_error="$(ags_client_entry pre-edit "$@" 2>&1)" && _ags_global_rc=0 || _ags_global_rc=$?
  if [[ "$_ags_global_rc" == 0 ]]; then exit 0; fi
  if [[ "$_ags_global_rc" != 125 ]]; then
    . "$(dirname "${BASH_SOURCE[0]}")/session-identity-policy.sh"
    if [[ "$_ags_global_error" == *INITIAL_TRANSPORT_UNREACHABLE* ]]; then
      agentstack_audit_unmanaged "pre-edit" "${AGENTSTACK_SESSION_ID:-global}" "transport=unreachable policy=$(agentstack_mail_outage_policy)"
      if [[ "$(agentstack_mail_outage_policy)" == warn-open ]]; then
        if agentstack_should_report_outage "${AGENTSTACK_SESSION_ID:-global}" "unreachable"; then
          agentstack_emit_visible_warning "$(agentstack_outage_warning_text)"
        fi
        exit 0
      fi
    fi
    printf '%s\n' "$_ags_global_error" >&2
    exit "$_ags_global_rc"
  fi

fi
# check-file-reservation.sh
# PreToolUse hook: require an existing reservation before editing protected files.
# Exit 2 = block, 0 = allow.

HOOKS_DIR="${AGENTSTACK_HOOKS_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
RUNTIME_DIR="${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}"
# shellcheck disable=SC1091
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/reservation-common.sh"

# Both the unidentified and the identified path end up here, so an operator who
# chooses `block` stops all editing during an outage rather than only the
# sessions that happen to have no name.
handle_reservation_outage() {
    local detail="$1"
    local policy_lib="$HOOKS_DIR/session-identity-policy.sh"
    # Without the policy library there is no policy to apply, and the
    # established behaviour for an unanswered first check is to allow. Falling
    # through instead would reach the "invalid count" branch and block.
    [ -f "$policy_lib" ] || exit 0
    # shellcheck disable=SC1090
    . "$policy_lib"
    agentstack_audit_unmanaged "check-file-reservation" "$SESSION_ID" "$detail transport=unreachable policy=$(agentstack_mail_outage_policy)"
    if [ "$(agentstack_mail_outage_policy)" = "warn-open" ]; then
        if agentstack_should_report_outage "$SESSION_ID" "unreachable"; then
            agentstack_emit_visible_warning "$(agentstack_outage_warning_text)"
        fi
        exit 0
    fi
    echo "AGENT MAIL UNREACHABLE: no reservation can be taken or checked while the service is down," >&2
    echo "and this installation is configured to refuse edits rather than continue uncoordinated." >&2
    echo "$(agentstack_recovery_hint)" >&2
    echo "Or set AGENTSTACK_MAIL_OUTAGE_POLICY=warn-open to work through the outage." >&2
    exit 2
}

RENEW_SECONDS="${FILE_RESERVATION_RENEW_SECONDS:-900}"
RETRY_DELAY_SECONDS="${FILE_RESERVATION_RETRY_DELAY_SECONDS:-0.5}"

TOOL_INPUT=$(cat)
if reservation_resolve_tool_context "$TOOL_INPUT"; then
    :
else
    context_status=$?
    [ "$context_status" -eq 1 ] && exit 0
    exit 2
fi
# Asked before anything decides which identity wins: the precedence resolver
# returns on AGENT_NAME alone, so asking it about conflicts left named sessions
# unchecked.
if [ -f "$POLICY_LIB_EARLY" ] \
    && [ "$(agentstack_session_binding_conflict "$SESSION_ID" "$RESERVATION_IDENTITY_PROJECT_KEY" "${AGENT_NAME:-}")" = "conflict" ]; then
    agentstack_conflict_message "check-file-reservation"
    exit 2
fi

AGENT_RESULT="$(resolve_agent_name)"
AGENT_SRC="${AGENT_RESULT%%|*}"
AGENT="${AGENT_RESULT#*|}"

if [ "$AGENT_SRC" = "identity-conflict" ]; then
    if command -v agentstack_conflict_message >/dev/null 2>&1; then
        agentstack_conflict_message "check-file-reservation"
    else
        # Deployed without the shared policy library: the refusal still has to
        # be legible, and the string it is recognised by has to survive.
        echo "AGENT IDENTITY CONFLICT: more than one identity claims this session." >&2
        echo "Editing under either would misattribute the write; resolve the identity first." >&2
    fi
    exit 2
fi

# The service comes next, for every session and not only the nameless ones:
# while it is not answering, no reservation can be taken or checked by anybody,
# and the registration this guard would otherwise demand cannot succeed either.
if [ -f "$POLICY_LIB_EARLY" ]; then
    TRANSPORT_STATE="$(agentstack_mail_transport_state)"
    if [ "$TRANSPORT_STATE" = "invalid" ]; then
        agentstack_invalid_endpoint_message "check-file-reservation"
        exit 2
    fi
    if [ "$TRANSPORT_STATE" = "unreachable" ]; then
        handle_reservation_outage "agent=${AGENT:-<unbound>} path=$REL_PATH"
    fi
fi

if [ -z "$AGENT" ]; then
    # The two guards must agree here. They ask the same pair of questions in the
    # same order -- is the service answering, and does this session have an
    # identity -- because a session let past one and stopped by the other is
    # still stuck, and the reason it is stuck becomes impossible to read.
    # Registered but unidentifiable is not the same as never registered: the
    # flag proves this session reached the mail MCP, so it can take a
    # reservation like anyone else. This is asked after the service question,
    # because during an outage "call register_agent again" is the impossible
    # instruction this whole change exists to remove.
    if [ -n "$SESSION_ID" ] && [ -f "/tmp/.claude-agent-registered-${SESSION_ID}" ]; then
        echo "AGENT IDENTITY UNRESOLVED: this session is registered, but no identity binding for it was found." >&2
        agentstack_instruction_message identity-binding-unresolved >&2
        exit 2
    fi

    POLICY_LIB="$HOOKS_DIR/session-identity-policy.sh"
    if [ -f "$POLICY_LIB" ]; then
        # shellcheck disable=SC1090
        . "$POLICY_LIB"

        if agentstack_session_is_unmanaged; then
            agentstack_audit_unmanaged "check-file-reservation" "$SESSION_ID" "path=$REL_PATH identity=none policy=$(agentstack_unmanaged_policy)"
            if [ "$(agentstack_unmanaged_policy)" = "warn-open" ]; then
                if agentstack_first_warning_for_session "$SESSION_ID"; then
                    agentstack_emit_visible_warning "This session runs outside coordination by configuration, so it is editing without a file reservation. Another agent may be editing the same files, and neither side will see the conflict."
                fi
                exit 0
            fi
            agentstack_unmanaged_block_message "check-file-reservation"
            exit 2
        fi
    fi
    echo "AGENT IDENTITY REQUIRED: cannot verify a reservation for $FILE_PATH" >&2
    echo "Set AGENT_NAME or restore exact TMUX_PANE identity metadata before editing." >&2
    exit 2
fi

case "$AGENT" in
    pending-*)
        echo "SESSION SETUP INCOMPLETE: agent '$AGENT' has not completed startup." >&2
        echo "Complete registration and acquire a reservation before editing." >&2
        exit 2
        ;;
esac

if legacy_bearer_enabled; then
    TOKEN="$(get_legacy_http_bearer 2>/dev/null || true)"
else
    bearer_status=$?
    if [ "$bearer_status" -eq 2 ]; then
        exit 2
    fi
    TOKEN=""
fi
ABS_PATH="$FILE_PATH"

renew_reservation() {
    QUERY_PROJECT_KEY="$RESERVATION_PROJECT_KEY" QUERY_AGENT="$AGENT" \
        QUERY_REL_PATH="$REL_PATH" QUERY_ABS_PATH="$ABS_PATH" \
        QUERY_TOKEN="$TOKEN" QUERY_URL="$MCP_URL" \
        QUERY_CONFLICT_VALIDATOR="$(dirname "${BASH_SOURCE[0]}")/check-reservation-conflicts.py" \
        QUERY_EXTEND_SECONDS="$RENEW_SECONDS" \
        QUERY_INSTANCE="${RESERVATION_INSTANCE_ID:-}" QUERY_RECEIPT="$RESERVATION_RECEIPT" \
        QUERY_INSTANCE_HELPER="$INSTANCE_RESERVATION_HELPER" \
        QUERY_IDENTITY_PROJECT="$RESERVATION_IDENTITY_PROJECT_KEY" \
        "${AGENTSTACK_PYTHON:-python3}" - <<'PY'
import json
import os
import socket
import runpy
import unicodedata
import urllib.error
import urllib.request

project_key = os.environ["QUERY_PROJECT_KEY"]
agent = os.environ["QUERY_AGENT"]
instance = os.environ["QUERY_INSTANCE"]
rel_path = os.environ["QUERY_REL_PATH"]
abs_path = os.environ["QUERY_ABS_PATH"]
if not instance:
    rel_path, abs_path = (unicodedata.normalize("NFC", path) for path in (rel_path, abs_path))
token = os.environ.get("QUERY_TOKEN", "")
url = os.environ.get("QUERY_URL", "http://127.0.0.1:18765/api/")
extend_seconds = int(os.environ.get("QUERY_EXTEND_SECONDS", "900"))
paths = [rel_path]
if abs_path != rel_path:
    paths.append(abs_path)

# The pinned live schema and ORRERY Mail both omit registration_token from
# reservation tools. A legacy HTTP bearer, when selected above, remains a
# transport credential and must never be copied into tool arguments.
arguments = {
    "project_key": project_key,
    "agent_name": agent,
    "paths": paths,
    "extend_seconds": extend_seconds,
}
payload = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": "reservation-guard",
        "method": "tools/call",
        "params": {"name": "renew_file_reservations", "arguments": arguments},
    }
).encode()
headers = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
if token:
    headers["Authorization"] = "Bearer " + token
request = urllib.request.Request(url, data=payload, headers=headers)


class _KeepTheFirstAnswer(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


# A redirect is already an HTTP answer, not an outage at its destination.
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _KeepTheFirstAnswer)
if instance:
    try:
        helper = runpy.run_path(os.environ["QUERY_INSTANCE_HELPER"])
        helper["verify_mail_scope"](opener, url, headers, instance)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError) as exc:
        print(f"HOOK_REJECTED: Mail scope check failed: {exc}")
        raise SystemExit(0)
try:
    response = opener.open(request, timeout=3)
except urllib.error.HTTPError as exc:
    try:
        with exc:
            detail = exc.read().decode(errors="replace").strip()
    except Exception:
        detail = "response body unavailable"
    print(f"HOOK_REJECTED: HTTP {exc.code}: {detail or exc.reason}")
    raise SystemExit(0)
except (urllib.error.URLError, TimeoutError, ConnectionError, socket.timeout) as exc:
    print(f"HOOK_TRANSPORT_UNREACHABLE: {exc}")
    raise SystemExit(0)
except Exception as exc:
    print(f"HOOK_REJECTED: request failure: {exc}")
    raise SystemExit(0)

# Headers have arrived. A missing or partial proof must never become warn-open.
try:
    with response:
        body = response.read().decode()
except Exception as exc:
    print(f"HOOK_REJECTED: response read failure: {exc}")
    raise SystemExit(0)

try:
    document = json.loads(body)
except Exception as exc:
    print(f"HOOK_REJECTED: invalid JSON response: {exc}")
    raise SystemExit(0)
if document.get("error") is not None:
    print("HOOK_REJECTED: MCP error: " + json.dumps(document["error"], sort_keys=True))
    raise SystemExit(0)
result = document.get("result")
if not isinstance(result, dict):
    print("HOOK_REJECTED: MCP tool result reports an error")
    raise SystemExit(0)
is_error = result.get("isError", False)
if not isinstance(is_error, bool) or is_error:
    print("HOOK_REJECTED: MCP tool result has an invalid or true isError field")
    raise SystemExit(0)
structured = result.get("structuredContent")
renewed = structured.get("renewed") if isinstance(structured, dict) else None
if isinstance(renewed, bool) or not isinstance(renewed, int) or renewed < 0:
    print("HOOK_REJECTED: response lacks a valid structuredContent.renewed count")
    raise SystemExit(0)
try:
    validate = runpy.run_path(os.environ['QUERY_CONFLICT_VALIDATOR'])['validate_conflict_check']
    owners = validate(structured.get('conflict_check'), project_key, paths)
except (OSError, ValueError, KeyError, TypeError) as exc:
    print(f"HOOK_REJECTED: Reservation conflict check rejected: {exc}")
    raise SystemExit(0)
if owners:
    print('HOOK_REJECTED: Other exclusive reservation holder(s): ' + ', '.join(owners))
    raise SystemExit(0)
if instance and renewed:
    try:
        records = structured["file_reservations"]
        path_key = helper["instance_path_key"]
        leases = [record["id"] for record in records if isinstance(record["path_pattern"], str)
                  and path_key(record["path_pattern"]) == rel_path]
        helper["write_receipt"](os.environ["QUERY_RECEIPT"], agent=agent, key=rel_path,
                                project=os.environ["QUERY_IDENTITY_PROJECT"], instance=instance, leases=leases)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"HOOK_REJECTED: Could not record an exact reservation: {exc}")
        raise SystemExit(0)
print(f"HOOK_RENEWED: {renewed}")
PY
}

classify_renew_response() {
    case "$1" in
        "HOOK_RENEWED: "*) printf '%s\n' "${1#HOOK_RENEWED: }" ;;
        "HOOK_TRANSPORT_UNREACHABLE: "*) printf '%s\n' "transport" ;;
        *) printf '%s\n' "rejected" ;;
    esac
}

block_reservation_write() {
    local reason="$1"
    local log_file="$RUNTIME_DIR/logs/file_reservation_failures.log"
    mkdir -p "$(dirname "$log_file")" 2>/dev/null || true
    echo "$(date -u '+%Y-%m-%dT%H:%M:%S') BLOCK agent=$AGENT path=$REL_PATH reason=$reason" >> "$log_file" 2>/dev/null
    echo "FILE RESERVATION REQUIRED: $FILE_PATH" >&2
    echo "$reason" >&2
    echo "Acquire one through the reservation tool provided by your connection schema before editing." >&2
    if [ -n "$RESERVATION_RECEIPT" ] || [ "${AGENTSTACK_PROTECTION_CONTEXT:-}" = "workspace-v1" ]; then
        echo "Managed workspace-v1: reserve the physical absolute path: $FILE_PATH" >&2
        echo "Use the same path for renew/release; relative paths are not converted automatically." >&2
    fi
    exit 2
}

RESPONSE="$(renew_reservation 2>/dev/null || true)"
RENEWED="$(classify_renew_response "$RESPONSE")"
if [ "$RENEWED" = "transport" ]; then
    handle_reservation_outage "agent=$AGENT path=$REL_PATH"
fi
if [ "$RENEWED" = "rejected" ]; then
    block_reservation_write "Reservation service rejected the check: $RESPONSE"
fi
if [[ "$RENEWED" =~ ^[1-9][0-9]*$ ]]; then
    exit 0
fi
if [ "$RENEWED" != "0" ]; then
    block_reservation_write "Reservation service returned an invalid renewed count: $RENEWED"
fi

# Retry a definitive zero once to tolerate an asynchronous reservation commit.
sleep "$RETRY_DELAY_SECONDS"
RESPONSE2="$(renew_reservation 2>/dev/null || true)"
RENEWED2="$(classify_renew_response "$RESPONSE2")"
if [[ "$RENEWED2" =~ ^[1-9][0-9]*$ ]]; then
    exit 0
fi
if [ "$RENEWED2" = "transport" ]; then
    block_reservation_write "Reservation service became unreachable after reporting no reservation."
fi
if [ "$RENEWED2" = "rejected" ]; then
    block_reservation_write "Reservation service rejected the retry: $RESPONSE2"
fi
block_reservation_write "Agent '$AGENT' has no reservation for this protected file."
