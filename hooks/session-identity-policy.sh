#!/bin/bash
# session-identity-policy.sh
# Shared policy for sessions that have no identity source at all.
#
# The guards in this repo assume a launcher (agent-start / spawn_child) put an
# identity in the environment before starting the agent. A client that starts
# Claude Code directly -- an IDE's agent panel, the desktop app, a bare `claude`
# -- never gets one.
#
# No identity means no automatic Mail registration/notification. This editing
# policy is separate: outside-coordination writes remain blocked by default.
# Start a coordinated session with the supported launcher; an unresolved
# existing binding requires recovery of that identity rather than a new name.
#
# Policy is explicit and overridable:
#   AGENTSTACK_UNMANAGED_SESSION_POLICY=block       (default) refuse, and say how to leave
#   AGENTSTACK_UNMANAGED_SESSION_POLICY=warn-open             allow, warn, audit
#
# warn-open trades coordination away: such a session edits without an identity
# and without a reservation, so its writes are invisible to the other agents
# sharing the project. That is a choice to make deliberately, not a default.

AGENTSTACK_POLICY_RUNTIME_DIR="${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}"
AGENTSTACK_PROJECT_CONTEXT_LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/project-context.sh"
if [ -f "$AGENTSTACK_PROJECT_CONTEXT_LIB" ]; then
    # shellcheck disable=SC1090
    . "$AGENTSTACK_PROJECT_CONTEXT_LIB"
else
    # A partial/old install has no safe installed-env reader. Treat installed
    # values as unavailable instead of sourcing env.sh or executing its text.
    agentstack_installed_env_value() { return 0; }
fi
# The default is a product decision, kept in one place so it can be read and
# changed without hunting through the guards.
AGENTSTACK_UNMANAGED_DEFAULT_POLICY="block"

agentstack_pane_name() {
    "${AGENTSTACK_PYTHON:-python3}" "${AGENTSTACK_PROJECT_CONTEXT_LIB%/*}/pane-name.py" "$@"
}

# One definition of "not an identity", shared by everything that asks. The
# resolver, the guards and this scan each had their own idea, so the same name
# was a claim in one place and nothing in another.
agentstack_is_placeholder_name() {
    case "$1" in
        ""|pending-*|warm-*|claimed-*|mail-watcher) return 0 ;;
        *) return 1 ;;
    esac
}

# Prints the identity source: env, tmux, or none.
agentstack_identity_source() {
    # The same predicate the conflict scan and the flag exemption use. Calling
    # any nonempty AGENT_NAME an identity here made one value mean two things:
    # not an identity when deciding conflicts, an identity when deciding
    # whether the unmanaged policy applies.
    if [ -n "${AGENT_NAME:-}" ] && ! agentstack_is_placeholder_name "$AGENT_NAME"; then
        printf 'env\n'
        return 0
    fi
    # tmux counts only when the targeted pane resolves to a real session name.
    # Being inside tmux is not an identity: a pane still called "pending-4820",
    # or a stale TMUX inherited by a client that is not in tmux at all, left the
    # session classed as managed and shut it out of the explicit opt-out.
    if [ -n "${TMUX_PANE:-}" ]; then
        local exact
        exact="$(tmux display-message -t "$TMUX_PANE" -p '#S' 2>/dev/null)"
        if [ -n "$exact" ] && ! agentstack_is_placeholder_name "$exact"; then
            printf 'tmux\n'
            return 0
        fi
    fi
    printf 'none\n'
}

agentstack_session_is_unmanaged() {
    [ "$(agentstack_identity_source)" = "none" ]
}

agentstack_unmanaged_policy() {
    # Unset and set-to-empty are different statements. Unset means "no opinion",
    # which takes the default; an empty value means somebody wrote the setting
    # and got it wrong, and a misconfigured guard must not resolve to the loose
    # side of the choice.
    if [ -z "${AGENTSTACK_UNMANAGED_SESSION_POLICY+set}" ]; then
        printf '%s\n' "$AGENTSTACK_UNMANAGED_DEFAULT_POLICY"
        return 0
    fi
    case "$AGENTSTACK_UNMANAGED_SESSION_POLICY" in
        block) printf 'block\n' ;;
        warn-open) printf 'warn-open\n' ;;
        *) printf 'block\n' ;;
    esac
}

# Record the degrade. The audit log is the durable half: a warning that only
# reaches stderr on an allowed call is not shown to anyone.
# Bounded on purpose. This machine already produced a 677 MB service log by
# appending forever, and an audit trail that fills a disk stops being one.
AGENTSTACK_AUDIT_MAX_BYTES="${AGENTSTACK_AUDIT_MAX_BYTES:-2097152}"

agentstack_audit_unmanaged() {
    local guard="$1" session_id="$2" detail="$3"
    local log_file="$AGENTSTACK_POLICY_RUNTIME_DIR/logs/unmanaged_sessions.jsonl"
    mkdir -p "$(dirname "$log_file")" 2>/dev/null || true
    # Size check, rotation and append happen inside one lock. As three separate
    # steps they were not a transaction: matching hooks run in parallel, and two
    # writers could both decide to rotate, with the second moving the first's
    # fresh log over the generation it was supposed to keep.
    AGENTSTACK_AUDIT_GUARD="$guard" \
    AGENTSTACK_AUDIT_SESSION="$session_id" \
    AGENTSTACK_AUDIT_DETAIL="$detail" \
    AGENTSTACK_AUDIT_LOG="$log_file" \
    AGENTSTACK_AUDIT_MAX_BYTES="${AGENTSTACK_AUDIT_MAX_BYTES:-2097152}" \
    "${AGENTSTACK_PYTHON:-python3}" - <<'AUDITPY' 2>/dev/null || true
import fcntl
import json
import os
import pathlib
import time

log = pathlib.Path(os.environ["AGENTSTACK_AUDIT_LOG"])
raw_limit = os.environ.get("AGENTSTACK_AUDIT_MAX_BYTES", "")
try:
    limit = int(raw_limit)
except ValueError:
    limit = 2 * 1024 * 1024
# A nonsense limit must not silently mean "never rotate" or "rotate every call".
if limit <= 0:
    limit = 2 * 1024 * 1024

record = {
    "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "event": "unmanaged_session",
    "guard": os.environ.get("AGENTSTACK_AUDIT_GUARD", ""),
    "session_id": os.environ.get("AGENTSTACK_AUDIT_SESSION", "") or "unknown",
    "cwd": os.getcwd(),
    "detail": os.environ.get("AGENTSTACK_AUDIT_DETAIL", ""),
}

lock_path = log.with_suffix(log.suffix + ".lock")
with open(lock_path, "a+") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        try:
            oversized = log.stat().st_size > limit
        except OSError:
            oversized = False
        if oversized:
            os.replace(log, log.with_suffix(log.suffix + ".1"))
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
AUDITPY
}


# True the first time this session is seen, so one session does not emit a
# warning on every single tool call.
agentstack_first_warning_for_session() {
    local session_id="$1"
    [ -z "$session_id" ] && return 0
    # Matching hooks run in parallel, so test-then-create would let two of them
    # both decide they were first. mkdir either creates or fails, in one step.
    local marker_dir="$AGENTSTACK_POLICY_RUNTIME_DIR/unmanaged-warned"
    mkdir -p "$marker_dir" 2>/dev/null || return 0
    local safe_id
    safe_id=$(printf '%s' "$session_id" | tr -c 'a-zA-Z0-9_-' '_')
    mkdir "$marker_dir/$safe_id" 2>/dev/null || return 1
    return 0
}

# A warning on stderr is not shown for a call that was allowed, so the operator
# would never see the one thing they need to know. Structured output is what
# actually surfaces.
agentstack_emit_visible_warning() {
    local message="$1"
    AGENTSTACK_WARNING_TEXT="$message" "${AGENTSTACK_PYTHON:-python3}" - <<'WARNPY' 2>/dev/null || true
import json
import os

print(json.dumps({"systemMessage": os.environ.get("AGENTSTACK_WARNING_TEXT", "")}))
WARNPY
}

# Message shown when the policy is block. It must name an escape that works
# from outside the session, because everything inside it is what got blocked.
agentstack_unmanaged_block_message() {
    local guard="$1"
    echo "UNMANAGED SESSION BLOCKED ($guard): this session has no agent identity." >&2
    agentstack_instruction_message identity-unavailable >&2
}

# --- mail transport ------------------------------------------------------
#
# Two different situations used to be judged by one switch, and they are not
# the same question:
#
#   identity   this client does not participate in coordination even though the
#              service is running. An operator's choice, opted into explicitly.
#   transport  the coordination service is not answering right now. A failure,
#              not a choice, and one that no session can resolve from inside
#              itself: while the service is down, nobody can register and nobody
#              can take or check a reservation.

AGENTSTACK_MAIL_OUTAGE_DEFAULT_POLICY="warn-open"

agentstack_mail_outage_policy() {
    if [ -z "${AGENTSTACK_MAIL_OUTAGE_POLICY+set}" ]; then
        printf '%s\n' "$AGENTSTACK_MAIL_OUTAGE_DEFAULT_POLICY"
        return 0
    fi
    case "$AGENTSTACK_MAIL_OUTAGE_POLICY" in
        block) printf 'block\n' ;;
        warn-open) printf 'warn-open\n' ;;
        *) printf 'block\n' ;;
    esac
}

# The endpoint the guards ask about. A client started without the launcher has
# none of the installer's environment, so falling back to a hard-coded port
# would ask about a service the install may not even use.
agentstack_mail_endpoint() {
    if [ -n "${AGENTSTACK_MCP_URL:-}" ]; then
        printf '%s\n' "$AGENTSTACK_MCP_URL"
        return 0
    fi
    if [ -n "${MCP_URL:-}" ]; then
        printf '%s\n' "$MCP_URL"
        return 0
    fi
    local from_install
    from_install="$(agentstack_installed_env_value AGENTSTACK_MCP_URL)"
    if [ -z "$from_install" ]; then
        from_install="$(agentstack_installed_env_value MCP_URL)"
    fi
    printf '%s\n' "$from_install"
}

# Prints "reachable", "unreachable", or "invalid".
agentstack_mail_transport_state() {
    AGENTSTACK_PROBE_URL="$(agentstack_mail_endpoint)" "${AGENTSTACK_PYTHON:-python3}" - <<'PROBEPY' 2>/dev/null || printf 'invalid\n'
import os
import urllib.error
import urllib.request
from urllib.parse import urlparse

url = (os.environ.get("AGENTSTACK_PROBE_URL") or "").strip()
parsed = urlparse(url)
if parsed.scheme not in ("http", "https") or not parsed.hostname:
    print("invalid")
    raise SystemExit(0)
try:
    port = parsed.port
except ValueError:
    print("invalid")
    raise SystemExit(0)
if port is not None and not (0 < port < 65536):
    print("invalid")
    raise SystemExit(0)


class _KeepTheFirstAnswer(urllib.request.HTTPRedirectHandler):
    """Do not follow the redirect: a 302 is an answer, and where it points is
    a different question. Following it made a live endpoint in front of a dead
    upstream read as an outage."""

    def redirect_request(self, *_args, **_kwargs):
        return None


opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _KeepTheFirstAnswer)
request = urllib.request.Request(url, method="HEAD")
try:
    opener.open(request, timeout=2.0).close()
except urllib.error.HTTPError:
    print("reachable")
except (urllib.error.URLError, OSError, TimeoutError):
    print("unreachable")
except Exception:
    print("invalid")
else:
    print("reachable")
PROBEPY
}

# True when this session should be told about the outage now. A single warning
# per session hides a failure that lasts for days, so the claim is per session
# and state, and is given again once 600 s have passed since the last report.
#
# Matching hooks run in parallel. The claim used to be a mkdir named after a
# 10-minute bucket of `date +%s`, and parallel hooks whose clocks fell either
# side of a bucket boundary claimed two buckets and both warned (#55). One
# record per session and state, read and written under flock, is one claim.
# Exit 3 means "already reported"; anything else that fails reports, as an
# unwritable runtime directory always has.
agentstack_should_report_outage() {
    local session_id="$1" state="$2"
    local marker_dir="$AGENTSTACK_POLICY_RUNTIME_DIR/outage-warned"
    mkdir -p "$marker_dir" 2>/dev/null || return 0
    local safe_id status
    safe_id=$(printf '%s' "${session_id:-unknown}" | tr -c 'a-zA-Z0-9_-' '_')
    AGENTSTACK_OUTAGE_RECORD="$marker_dir/${safe_id}-${state}" "${AGENTSTACK_PYTHON:-python3}" - <<'OUTAGEPY' 2>/dev/null
import fcntl
import os
import time

record = os.environ["AGENTSTACK_OUTAGE_RECORD"]
lock = os.open(record + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
fcntl.flock(lock, fcntl.LOCK_EX)
now = time.time()
try:
    with open(record, encoding="utf-8") as handle:
        last = float(handle.read().strip())
except (OSError, ValueError):
    last = None
if last is not None and 0 <= now - last < 600:
    raise SystemExit(3)
staging = record + ".tmp"
with open(staging, "w", encoding="utf-8") as handle:
    handle.write(f"{now}\n")
os.replace(staging, record)
OUTAGEPY
    status=$?
    [ "$status" -eq 3 ] && return 1
    return 0
}

# The endpoint goes into a message the user sees, so strip anything that is not
# an address: credentials and query strings have no business in a warning.
agentstack_safe_endpoint() {
    AGENTSTACK_PROBE_URL="$(agentstack_mail_endpoint)" "${AGENTSTACK_PYTHON:-python3}" - <<'SAFEPY' 2>/dev/null || printf 'the configured endpoint'
import os
from urllib.parse import urlparse

parsed = urlparse((os.environ.get("AGENTSTACK_PROBE_URL") or "").strip())
if parsed.scheme and parsed.hostname:
    port = ""
    try:
        port = f":{parsed.port}" if parsed.port else ""
    except ValueError:
        port = ""
    print(f"{parsed.scheme}://{parsed.hostname}{port}{parsed.path}")
else:
    print("the configured endpoint")
SAFEPY
}

# Recovery has to name something that exists. The first version told operators
# to run agentstack-mailctl, which is not installed on every install -- the same
# shape as the defect this whole change is about: a refusal that points at a
# recovery the reader cannot perform.
agentstack_recovery_hint() {
    local home="${AGENTSTACK_HOME:-$HOME/.agentstack}"
    local mailctl="$home/bin/agentstack-mailctl"
    local doctor="$home/bin/agentstack-doctor"
    local printed=1
    if [ -x "$mailctl" ]; then
        printf 'Run: %s start\n' "$mailctl"
        printed=0
    fi
    if [ -x "$doctor" ]; then
        printf 'Run: %s --report\n' "$doctor"
        printed=0
    fi
    if [ "$printed" -ne 0 ]; then
        printf 'No agentstack tools were found under %s/bin; start the ORRERY Mail service the way this machine installs it.\n' "$home"
    fi
}

agentstack_outage_warning_text() {
    printf '%s' "The ORRERY Mail service at $(agentstack_safe_endpoint) is not answering, so this session cannot register and no file reservation can be taken or checked. Editing continues, uncoordinated: another agent may be changing the same files and neither side will see it. $(agentstack_recovery_hint) Once the service answers, registration is required again."
}

agentstack_invalid_endpoint_message() {
    local guard="$1"
    echo "AGENT MAIL ENDPOINT UNUSABLE ($guard): no usable ORRERY Mail endpoint is configured for this session." >&2
    echo "Checked AGENTSTACK_MCP_URL, MCP_URL, and ${AGENTSTACK_HOME:-$HOME/.agentstack}/env.sh." >&2
    echo "Without an endpoint the guards cannot tell a stopped service from a mistyped address, so they" >&2
    echo "refuse rather than assume. Set AGENTSTACK_MCP_URL to the endpoint this install uses." >&2
}


# --- identity conflicts --------------------------------------------------
#
# Asked independently of which source would win the identity. The resolver
# returns as soon as AGENT_NAME is set, so routing the conflict question
# through it meant a named session was never checked -- the check ran, looked
# at nothing, and reported no conflict.
#
# Prints "ok", "conflict", or "none".
agentstack_session_binding_conflict() {
    local runtime_client runtime_mode
    runtime_client="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/bin/lib/runtime_client.py"
    . "$(dirname "$runtime_client")/global-client-loader.sh" || { printf 'conflict\n'; return 0; }
    local selected_status
    ags_client_select && selected_status=0 || selected_status=$?
    [[ "$selected_status" == 0 || "$selected_status" == 125 ]] || { printf 'conflict\n'; return 0; }
    if [[ "$selected_status" == 0 ]]; then
        runtime_mode="$("${AGENTSTACK_PYTHON:-python3}" "$runtime_client" mode 2>/dev/null)" || { printf 'conflict\n'; return 0; }
        if [[ "$runtime_mode" == "global" ]]; then
            if "${AGENTSTACK_PYTHON:-python3}" "$runtime_client" observe >/dev/null 2>&1; then printf 'ok\n'; else printf 'conflict\n'; fi
            return 0
        fi
    fi
    local session_id="$1" project="$2" env_name="$3"
    case "$session_id" in
        ""|*[!a-zA-Z0-9_-]*) printf 'none\n'; return 0 ;;
    esac
    agentstack_is_placeholder_name "$env_name" && env_name=""

    # The tmux claim is collected here too, independently of which source would
    # win. The precedence resolver returns on AGENT_NAME, so a session whose
    # launcher name disagrees with the tmux session it is actually in was never
    # compared -- and an outage then let it write under either name.
    local tmux_name="" pane_meta="" pane_scope=""
    if [ -n "${TMUX_PANE:-}" ]; then
        tmux_name="$(tmux display-message -t "$TMUX_PANE" -p '#S' 2>/dev/null)"
        agentstack_is_placeholder_name "$tmux_name" && tmux_name=""
        # Pane metadata corroborates the tmux session; it is never a claim on
        # its own. A metadata file outlives the pane it describes, so promoting
        # a stale one to an independent claim blocks a session whose identity
        # is not in doubt -- and the refusal names bindings and environments,
        # neither of which the operator would find anything wrong with.
        if [ -n "$tmux_name" ]; then
            local pane_record
            if ! pane_record="$(agentstack_pane_name read "$AGENTSTACK_POLICY_RUNTIME_DIR" "$TMUX_PANE")"; then
                printf 'conflict\n'
                return 0
            fi
            pane_scope="${pane_record%%|*}"
            pane_meta="${pane_record#*|}"
            agentstack_is_placeholder_name "$pane_meta" && pane_meta=""
        fi
    fi

    AGENTSTACK_CONFLICT_TMUX_NAME="$tmux_name" \
    AGENTSTACK_CONFLICT_PANE_META="$pane_meta" \
    AGENTSTACK_CONFLICT_PANE_SCOPE="$pane_scope" \
    AGENTSTACK_CONFLICT_SESSION="$session_id" \
    AGENTSTACK_CONFLICT_PROJECT="$project" \
    AGENTSTACK_CONFLICT_ENV_NAME="$env_name" \
    AGENTSTACK_CONFLICT_DIR="$AGENTSTACK_POLICY_RUNTIME_DIR/session_index" \
    "${AGENTSTACK_PYTHON:-python3}" - <<'CONFLICTPY' 2>/dev/null || printf 'none\n'
import json
import os
import pathlib

wanted = os.environ.get("AGENTSTACK_CONFLICT_SESSION", "")
project = os.environ.get("AGENTSTACK_CONFLICT_PROJECT", "")
env_name = os.environ.get("AGENTSTACK_CONFLICT_ENV_NAME", "")
directory = pathlib.Path(os.environ.get("AGENTSTACK_CONFLICT_DIR", ""))
names = set()
if directory.is_dir():
    for entry in directory.glob("*.json"):
        if entry.is_symlink() or not entry.is_file():
            continue
        try:
            record = json.loads(entry.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(record, dict) or record.get("session_id") != wanted:
            continue
        if record.get("schema_version") != 2 or record.get("binding_kind") != "self":
            continue
        caller = record.get("registered_by")
        if not isinstance(caller, str) or (caller and caller != record.get("agent_name")):
            continue
        if project:
            recorded = record.get("project_key")
            if not isinstance(recorded, str) or recorded != project:
                continue
        name = record.get("agent_name")
        if isinstance(name, str) and name:
            names.add(name)
tmux_name = os.environ.get("AGENTSTACK_CONFLICT_TMUX_NAME", "")
pane_meta = os.environ.get("AGENTSTACK_CONFLICT_PANE_META", "")
# Pane IDs are reused after tmux restarts. An unscoped name file cannot
# override three agreeing current sources: launcher, targeted live session,
# and this session's project-scoped self registration. Without all three,
# retain the refusal; never rewrite/delete metadata while observing it.
if (os.environ.get("AGENTSTACK_CONFLICT_PANE_SCOPE") == "legacy"
        and project and env_name and env_name == tmux_name and names == {env_name}):
    pane_meta = ""
# Two distinct authoritative names still means one would write as the other.
for claim in (
    env_name,
    tmux_name,
    pane_meta,
):
    if claim:
        names.add(claim)
print("conflict" if len(names) > 1 else ("ok" if names else "none"))
CONFLICTPY
}

agentstack_conflict_message() {
    local guard="$1"
    echo "AGENT IDENTITY CONFLICT ($guard): more than one identity claims this session." >&2
    echo "Acting under either of them would misattribute the work. Remove the binding for the" >&2
    echo "identity this session is not, under ${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}/session_index," >&2
    echo "unset AGENT_NAME if it disagrees with the identity this session registered as, or clear the" >&2
    echo "pane metadata (agent_name_*) under ${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}/pane-names or its legacy runtime location after confirming which session owns it." >&2
}

# Catalog owns the text; missing engine remains a refusal, never an allow.
agentstack_instruction_message() {
    local engine
    engine="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/bin/lib/instruction_blocks.py"
    "${AGENTSTACK_PYTHON:-python3}" "$engine" --message "$1" || {
        echo "INSTRUCTION_ENTRY_UNAVAILABLE: ask the operator to repair the installed instruction helper." >&2
        return 1
    }
}

ags_require_launch_identity() {
  if agentstack_is_placeholder_name "${AGENT_NAME:-}"; then
    echo "LAUNCH_IDENTITY_UNAVAILABLE" >&2
    agentstack_instruction_message identity-unavailable >&2
    return 1
  fi
}

# Mail/instruction admission consumes the existing resolver result only.
# Editing policy remains independent; this function performs no registration.
agentstack_instruction_admission() {
    if [ "${RESOLVED_AGENT_SRC:-none}" = "identity-conflict" ]; then
        printf 'unresolved\n'
    elif ! agentstack_is_placeholder_name "${RESOLVED_AGENT:-}"; then
        printf 'participant\n'
    elif [ -n "${AGENTSTACK_SESSION_ID:-}" ] && [ -f "/tmp/.claude-agent-registered-${AGENTSTACK_SESSION_ID}" ]; then
        printf 'unresolved\n'
    else
        printf 'unrelated\n'
    fi
}
