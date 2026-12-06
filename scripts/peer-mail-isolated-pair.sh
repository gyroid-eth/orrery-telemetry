#!/usr/bin/env bash
# Isolated 1-pair bidirectional HTTPS Peer-Mail v1 verification harness (Bash 3.2+).
# Never touches live ~/.agentstack, repo root, live ports (8765/8770/8791), or wildcard binds.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
MARKER_NAME=".peer-mail-isolated-pair-state"

resolve_python() {
    if [[ -n "${AGENTSTACK_PYTHON:-}" && -x "${AGENTSTACK_PYTHON}" ]]; then
        printf '%s' "${AGENTSTACK_PYTHON}"
        return 0
    fi
    if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
        printf '%s' "${REPO_ROOT}/.venv/bin/python"
        return 0
    fi
    local common_dir=""
    common_dir="$(git -C "${REPO_ROOT}" rev-parse --git-common-dir 2>/dev/null || true)"
    if [[ -n "${common_dir}" ]]; then
        if [[ "${common_dir}" != /* ]]; then
            common_dir="${REPO_ROOT}/${common_dir}"
        fi
        local common_parent=""
        common_parent="$(cd "${common_dir}/.." 2>/dev/null && pwd || true)"
        if [[ -n "${common_parent}" && -x "${common_parent}/.venv/bin/python" ]]; then
            printf '%s' "${common_parent}/.venv/bin/python"
            return 0
        fi
    fi
    command -v python3
}

PYTHON_BIN="$(resolve_python)"
PY_PATH="${REPO_ROOT}:${REPO_ROOT}/packages/agentstack_mail/src"
if [[ -n "${PYTHONPATH:-}" ]]; then
    PY_PATH="${PY_PATH}:${PYTHONPATH}"
fi

die() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

run_py() {
    env -i \
        PATH="${PATH:-/usr/bin:/bin}" \
        HOME="${HOME:-/tmp}" \
        PYTHONPATH="${PY_PATH}" \
        TMPDIR="${TMPDIR:-/tmp}" \
        "${PYTHON_BIN}" "$@"
}

canonical_path() {
    run_py -c 'import os, sys; print(os.path.realpath(os.path.expanduser(sys.argv[1])))' "$1"
}

guard_port() {
    local label="$1"
    local port="$2"
    case "${port}" in
        ''|*[!0-9]*) die "${label} must be a numeric TCP port (got: ${port})" ;;
    esac
    if [[ "${port}" -lt 1024 || "${port}" -gt 65535 ]]; then
        die "${label} must be in 1024..65535 (got: ${port})"
    fi
    case "${port}" in
        8765|8770|8791) die "refusing live service port ${port} for ${label}" ;;
    esac
}

guard_bind_ip() {
    local ip="$1"
    case "${ip}" in
        ''|'0.0.0.0'|'::'|'[::]'|'::0'|'*')
            die "wildcard or empty bind IP is forbidden: ${ip}"
            ;;
    esac
    run_py -c '
import ipaddress, sys
ip = ipaddress.ip_address(sys.argv[1].strip("[]"))
if ip.is_unspecified:
    raise SystemExit("wildcard bind IP is forbidden")
' "${ip}" || die "invalid bind IP: ${ip}"
}

guard_state_dir() {
    local raw_dir="$1"
    [[ -n "${raw_dir}" ]] || die "--state-dir is required"
    local abs_dir abs_repo abs_live
    abs_dir="$(canonical_path "${raw_dir}")"
    abs_repo="$(canonical_path "${REPO_ROOT}")"
    abs_live="$(canonical_path "${HOME}/.agentstack")"
    case "${abs_dir}" in
        /|/tmp|/private/tmp|/var|/home|/Users)
            die "refusing unsafe state dir: ${abs_dir}"
            ;;
    esac
    if [[ "${abs_dir}" == "${abs_live}" || "${abs_dir}" == "${abs_live}/"* || "${abs_live}" == "${abs_dir}/"* ]]; then
        die "refusing state dir overlapping live ~/.agentstack: ${abs_dir}"
    fi
    if [[ "${abs_dir}" == "${abs_repo}" || "${abs_dir}" == "${abs_repo}/"* || "${abs_repo}" == "${abs_dir}/"* ]]; then
        die "refusing state dir overlapping repository root: ${abs_dir}"
    fi
}

assert_harness_marker() {
    local state_dir="$1"
    local marker="${state_dir}/${MARKER_NAME}"
    if [[ -L "${state_dir}" || ! -d "${state_dir}" ]]; then
        die "state dir does not exist or is a symlink: ${state_dir}"
    fi
    if [[ -L "${marker}" || ! -f "${marker}" ]]; then
        die "missing harness ownership marker (${MARKER_NAME}) in ${state_dir}; refusing to proceed"
    fi
    local recorded expected
    recorded="$(cat "${marker}")"
    expected="$(canonical_path "${state_dir}")"
    if [[ "${recorded}" != "${expected}" ]]; then
        die "harness ownership marker mismatch in ${state_dir}; refusing to proceed"
    fi
}

mcp_call() {
    local state_dir="$1"
    local tool_name="$2"
    local args_json="$3"
    run_py - "${state_dir}/meta.json" "${tool_name}" "${args_json}" <<'PY'
import json, sys, urllib.request
meta = json.load(open(sys.argv[1], encoding="utf-8"))
tool_name = sys.argv[2]
args = json.loads(sys.argv[3])
url = f"http://127.0.0.1:{meta['mcp_port']}/mcp"
payload = json.dumps({
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": tool_name, "arguments": args},
}).encode("utf-8")
req = urllib.request.Request(
    url,
    data=payload,
    headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=20) as resp:
    data = json.loads(resp.read().decode("utf-8"))
if "error" in data:
    print(json.dumps(data["error"], ensure_ascii=False), file=sys.stderr)
    raise SystemExit(1)
result = data.get("result") or {}
structured = result.get("structuredContent")
if isinstance(structured, dict) and set(structured.keys()) == {"result"}:
    structured = structured["result"]
if structured is None:
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            try:
                structured = json.loads(item["text"])
            except Exception:
                structured = {"text": item["text"]}
            break
if result.get("isError"):
    print(json.dumps(structured if structured is not None else result, ensure_ascii=False), file=sys.stderr)
    raise SystemExit(1)
print(json.dumps(structured if structured is not None else result, indent=2, sort_keys=True, ensure_ascii=False))
PY
}

cmd_init() {
    local state_dir="" label="" bind_ip="" https_port="" mcp_port="" agent="" project_slug="isolated-pair"
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --state-dir) state_dir="$2"; shift 2 ;;
            --label) label="$2"; shift 2 ;;
            --bind-ip) bind_ip="$2"; shift 2 ;;
            --https-port) https_port="$2"; shift 2 ;;
            --mcp-port) mcp_port="$2"; shift 2 ;;
            --agent) agent="$2"; shift 2 ;;
            --project-slug) project_slug="$2"; shift 2 ;;
            *) die "unknown init flag: $1" ;;
        esac
    done
    guard_state_dir "${state_dir}"
    [[ -n "${label}" ]] || die "--label is required"
    [[ -n "${agent}" ]] || die "--agent is required"
    guard_bind_ip "${bind_ip}"
    guard_port "--https-port" "${https_port}"
    guard_port "--mcp-port" "${mcp_port}"
    [[ "${https_port}" != "${mcp_port}" ]] || die "--https-port and --mcp-port must differ"

    # Atomic directory creation: fail closed if state_dir already exists (prevents symlink/pre-existing dir overwrite).
    mkdir "${state_dir}" || die "failed to atomically create new --state-dir (already exists or parent missing): ${state_dir}"
    chmod 700 "${state_dir}"
    local abs_dir
    abs_dir="$(canonical_path "${state_dir}")"
    (umask 077 && printf '%s\n' "${abs_dir}" > "${abs_dir}/${MARKER_NAME}")
    mkdir -m 700 "${abs_dir}/tls" "${abs_dir}/signals" "${abs_dir}/logs" "${abs_dir}/home" "${abs_dir}/tmp"

    local db_path="${abs_dir}/mail.sqlite3"
    local cert_path="${abs_dir}/tls/server.pem"
    local key_path="${abs_dir}/tls/server.key"
    local cfg_path="${abs_dir}/peer-mail-config.json"

    run_py -m agentstack_mail.peer_mail_cli prepare-db --db "${db_path}" --init-fresh >/dev/null
    run_py -m agentstack_mail.peer_mail_cli init-tls --cert "${cert_path}" --key "${key_path}" --bind-ip "${bind_ip}" --common-name "peer-mail-${label}" >/dev/null

    run_py - "${db_path}" "${abs_dir}" "${label}" "${bind_ip}" "${https_port}" "${mcp_port}" "${agent}" "${project_slug}" "${cert_path}" "${key_path}" "${cfg_path}" <<'PY'
import json, os, secrets, sqlite3, sys
from pathlib import Path
from agentstack_mail.peer_mail_https import cert_sha256_fingerprint
from agentstack_mail.peer_mail_store import PeerMailStore

db_path, abs_dir, label, bind_ip, https_port, mcp_port, agent, project_slug, cert_path, key_path, cfg_path = sys.argv[1:]
token = secrets.token_hex(32)
conn = sqlite3.connect(db_path)
conn.execute(
    "INSERT OR IGNORE INTO projects (slug, human_key, created_at) VALUES (?, ?, datetime('now'))",
    (project_slug, f"/{project_slug}"),
)
proj_id = conn.execute("SELECT id FROM projects WHERE slug = ?", (project_slug,)).fetchone()[0]
conn.execute(
    """
    INSERT INTO agents (
        project_id, name, program, model, task_description,
        inception_ts, last_active_ts, attachments_policy, contact_policy,
        registration_token, credential_generation
    ) VALUES (?, ?, 'isolated-pair', 'test', 'peer-mail isolated pair agent', datetime('now'), datetime('now'), 'auto', 'open', ?, 1)
    """,
    (proj_id, agent, token),
)
agent_id = conn.execute("SELECT id FROM agents WHERE project_id = ? AND name = ?", (proj_id, agent)).fetchone()[0]
conn.commit()
conn.close()

store = PeerMailStore(db_path)
instance_id = store.local_instance_id()
cert_sha256 = cert_sha256_fingerprint(cert_path)
cfg = {
    "enabled": True,
    "label": label,
    "db_path": db_path,
    "bind_ip": bind_ip,
    "https_port": int(https_port),
    "tls_cert_path": cert_path,
    "tls_key_path": key_path,
    "local_principal": f"peer:{label}",
    "signals_dir": str(Path(abs_dir) / "signals"),
    "project_slug": project_slug,
    "endpoints": [],
}
Path(cfg_path).write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
meta = {
    "state_dir": abs_dir,
    "label": label,
    "bind_ip": bind_ip,
    "https_port": int(https_port),
    "mcp_port": int(mcp_port),
    "agent": agent,
    "agent_id": int(agent_id),
    "sender_token": token,
    "project_slug": project_slug,
    "project_key": f"/{project_slug}",
    "db_path": db_path,
    "instance_id": instance_id,
    "cert_path": cert_path,
    "cert_sha256": cert_sha256,
    "config_path": cfg_path,
    "signals_dir": str(Path(abs_dir) / "signals"),
}
meta_path = Path(abs_dir, "meta.json")
meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
os.chmod(meta_path, 0o600)
public_meta = {k: v for k, v in meta.items() if k != "sender_token"}
print(json.dumps({"ok": True, **public_meta}, indent=2, sort_keys=True))
PY
}

cmd_pair() {
    local state_dir="" peer_id="" out_dir="" in_dir="" remote_inst="" remote_label="" remote_url=""
    local remote_cert="" remote_principal="" remote_agent_id="" key_id_out="" key_hex_out=""
    local key_id_in="" key_hex_in="" expires_in="2592000" approve_wake="0"
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --state-dir) state_dir="$2"; shift 2 ;;
            --peer-id) peer_id="$2"; shift 2 ;;
            --outbound-direction) out_dir="$2"; shift 2 ;;
            --inbound-direction) in_dir="$2"; shift 2 ;;
            --remote-instance-id) remote_inst="$2"; shift 2 ;;
            --remote-label) remote_label="$2"; shift 2 ;;
            --remote-url) remote_url="$2"; shift 2 ;;
            --remote-cert) remote_cert="$2"; shift 2 ;;
            --remote-principal) remote_principal="$2"; shift 2 ;;
            --remote-agent-id) remote_agent_id="$2"; shift 2 ;;
            --key-id-out) key_id_out="$2"; shift 2 ;;
            --key-hex-out) key_hex_out="$2"; shift 2 ;;
            --key-id-in) key_id_in="$2"; shift 2 ;;
            --key-hex-in) key_hex_in="$2"; shift 2 ;;
            --expires-in) expires_in="$2"; shift 2 ;;
            --approve-wake) approve_wake="1"; shift ;;
            *) die "unknown pair flag: $1" ;;
        esac
    done
    guard_state_dir "${state_dir}"
    assert_harness_marker "${state_dir}"
    local db_path="${state_dir}/mail.sqlite3"
    local cfg_path="${state_dir}/peer-mail-config.json"
    local local_agent
    local_agent="$(run_py -c 'import json,sys; print(json.load(open(sys.argv[1]))["agent"])' "${state_dir}/meta.json")"

    run_py -m agentstack_mail.peer_mail_cli pair-register \
        --db "${db_path}" --peer-id "${peer_id}" --direction "${out_dir}" --role outbound \
        --remote-instance-id "${remote_inst}" --remote-label "${remote_label}" \
        --remote-principal "${remote_principal}" --key-id "${key_id_out}" \
        --key-hex "${key_hex_out}" --expires-in "${expires_in}" >/dev/null

    run_py -m agentstack_mail.peer_mail_cli pair-register \
        --db "${db_path}" --peer-id "${peer_id}" --direction "${in_dir}" --role inbound \
        --remote-instance-id "${remote_inst}" --remote-label "${remote_label}" \
        --remote-principal "${remote_principal}" --key-id "${key_id_in}" \
        --key-hex "${key_hex_in}" --expires-in "${expires_in}" >/dev/null

    run_py -m agentstack_mail.peer_mail_cli approve-receive \
        --db "${db_path}" --peer-id "${peer_id}" --direction "${in_dir}" \
        --agent "${local_agent}" --contact-policy open >/dev/null

    if [[ "${approve_wake}" == "1" ]]; then
        [[ -n "${remote_agent_id}" ]] || die "--approve-wake requires --remote-agent-id"
        run_py -m agentstack_mail.peer_mail_cli approve-wake \
            --db "${db_path}" --peer-id "${peer_id}" --direction "${in_dir}" \
            --source-instance-id "${remote_inst}" --source-agent-id "${remote_agent_id}" \
            --target-agent "${local_agent}" >/dev/null
    fi

    run_py - "${cfg_path}" "${peer_id}" "${remote_inst}" "${remote_url}" "${remote_cert}" "${remote_principal}" <<'PY'
import json, sys
from pathlib import Path
from agentstack_mail.peer_mail_https import cert_sha256_fingerprint

cfg_path, peer_id, remote_inst, remote_url, remote_cert, remote_principal = sys.argv[1:]
cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
fp = cert_sha256_fingerprint(remote_cert)
endpoints = [e for e in cfg.get("endpoints", []) if not (e.get("peer_id") == peer_id and e.get("remote_instance_id") == remote_inst)]
endpoints.append({
    "peer_id": peer_id,
    "remote_instance_id": remote_inst,
    "base_url": remote_url.rstrip("/"),
    "ca_cert_path": str(Path(remote_cert).resolve()),
    "cert_sha256": fp,
    "remote_principal": remote_principal,
})
cfg["endpoints"] = endpoints
cfg["remote_principal"] = remote_principal
Path(cfg_path).write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(json.dumps({"ok": True, "peer_id": peer_id, "remote_cert_sha256": fp}, indent=2, sort_keys=True))
PY
}

cmd_start() {
    local state_dir=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --state-dir) state_dir="$2"; shift 2 ;;
            *) die "unknown start flag: $1" ;;
        esac
    done
    guard_state_dir "${state_dir}"
    assert_harness_marker "${state_dir}"
    local abs_dir mcp_port db_path cfg_path pid_file log_file
    abs_dir="$(canonical_path "${state_dir}")"
    mcp_port="$(run_py -c 'import json,sys; print(json.load(open(sys.argv[1]))["mcp_port"])' "${abs_dir}/meta.json")"
    guard_port "mcp_port" "${mcp_port}"
    db_path="${abs_dir}/mail.sqlite3"
    cfg_path="${abs_dir}/peer-mail-config.json"
    pid_file="${abs_dir}/server.pid"
    log_file="${abs_dir}/logs/server.log"

    if [[ -f "${pid_file}" ]]; then
        local existing_pid
        existing_pid="$(cat "${pid_file}" 2>/dev/null || true)"
        if [[ -n "${existing_pid}" ]] && kill -0 "${existing_pid}" 2>/dev/null; then
            printf '{"ok":true,"status":"already_running","pid":%s}\n' "${existing_pid}"
            return 0
        fi
        rm -f "${pid_file}"
    fi

    mkdir -p -m 700 "${abs_dir}/home" "${abs_dir}/tmp"
    env -i \
        PATH="${PATH:-/usr/bin:/bin}" \
        HOME="${abs_dir}/home" \
        PYTHONPATH="${PY_PATH}" \
        TMPDIR="${abs_dir}/tmp" \
        AGENTSTACK_SIGNALS_DIR="${abs_dir}/signals" \
        AGENTSTACK_MAIL_ENV_FILE="${abs_dir}/missing.env" \
        AGENTSTACK_MAIL_DATABASE_URL="sqlite+aiosqlite:///${db_path}" \
        AGENTSTACK_MAIL_STORAGE_ROOT="${abs_dir}/archive" \
        AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="false" \
        AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE="passthrough" \
        AGENTSTACK_MAIL_MANAGED_LIVENESS="1" \
        "${PYTHON_BIN}" -m agentstack_mail.cli \
        --host 127.0.0.1 --port "${mcp_port}" --peer-mail-config "${cfg_path}" \
        >"${log_file}" 2>&1 &
    local pid=$!
    printf '%s\n' "${pid}" > "${pid_file}"

    local poll_rc=0
    run_py -c '
import subprocess, sys, time, urllib.request

port = sys.argv[1]
pid = sys.argv[2]
url = f"http://127.0.0.1:{port}/health/liveness"
deadline = time.monotonic() + 60.0

while time.monotonic() < deadline:
    ps = subprocess.run(
        ["ps", "-o", "stat=", "-p", pid],
        capture_output=True,
        text=True,
    )
    stat = ps.stdout.strip()
    if ps.returncode != 0 or not stat or stat.startswith("Z"):
        raise SystemExit(2)
    try:
        with urllib.request.urlopen(url, timeout=1.0) as r:
            if r.status in (200, 204):
                raise SystemExit(0)
    except Exception:
        pass
    time.sleep(0.25)

raise SystemExit(1)
' "${mcp_port}" "${pid}" 2>/dev/null || poll_rc=$?
    if [[ "${poll_rc}" -eq 0 ]]; then
        printf '{"ok":true,"status":"started","pid":%s,"mcp_port":%s}\n' "${pid}" "${mcp_port}"
        return 0
    fi
    cat "${log_file}" >&2 || true
    if [[ "${poll_rc}" -eq 2 ]]; then
        die "server exited prematurely (pid ${pid})"
    fi
    die "timed out waiting for server liveness on port ${mcp_port}"
}

cmd_stop() {
    local state_dir=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --state-dir) state_dir="$2"; shift 2 ;;
            *) die "unknown stop flag: $1" ;;
        esac
    done
    guard_state_dir "${state_dir}"
    assert_harness_marker "${state_dir}"
    local abs_dir pid_file pid cmdline
    abs_dir="$(canonical_path "${state_dir}")"
    pid_file="${abs_dir}/server.pid"
    if [[ ! -f "${pid_file}" ]]; then
        printf '{"ok":true,"status":"not_running"}\n'
        return 0
    fi
    pid="$(cat "${pid_file}" 2>/dev/null || true)"
    rm -f "${pid_file}"
    if [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null; then
        cmdline="$(ps -p "${pid}" -o command= 2>/dev/null || true)"
        if [[ "${cmdline}" != *"--peer-mail-config"* || "${cmdline}" != *"${abs_dir}"* ]]; then
            die "refusing to signal PID ${pid}: command line does not match harness state dir ${abs_dir}"
        fi
        kill -TERM "${pid}" 2>/dev/null || true
        local i=0
        while [[ "${i}" -lt 40 ]] && kill -0 "${pid}" 2>/dev/null; do
            sleep 0.1
            i=$((i + 1))
        done
        if kill -0 "${pid}" 2>/dev/null; then
            kill -KILL "${pid}" 2>/dev/null || true
        fi
    fi
    printf '{"ok":true,"status":"stopped"}\n'
}

cmd_whois() {
    local state_dir="" to_addr=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --state-dir) state_dir="$2"; shift 2 ;;
            --to) to_addr="$2"; shift 2 ;;
            *) die "unknown whois flag: $1" ;;
        esac
    done
    guard_state_dir "${state_dir}"
    assert_harness_marker "${state_dir}"
    [[ -n "${to_addr}" ]] || die "--to is required"
    local args_json
    args_json="$(run_py -c '
import json, sys
m = json.load(open(sys.argv[1]))
print(json.dumps({
    "project_key": m["project_key"],
    "agent_name": sys.argv[2],
    "mail_capability": "peer_mail_v1",
    "caller_agent_name": m["agent"],
    "sender_token": m["sender_token"],
}))
' "${state_dir}/meta.json" "${to_addr}")"
    mcp_call "${state_dir}" "whois" "${args_json}"
}

cmd_send() {
    local state_dir="" to_addr="" subject="" body="" req_uuid=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --state-dir) state_dir="$2"; shift 2 ;;
            --to) to_addr="$2"; shift 2 ;;
            --subject) subject="$2"; shift 2 ;;
            --body) body="$2"; shift 2 ;;
            --request-uuid) req_uuid="$2"; shift 2 ;;
            *) die "unknown send flag: $1" ;;
        esac
    done
    guard_state_dir "${state_dir}"
    assert_harness_marker "${state_dir}"
    [[ -n "${to_addr}" && -n "${subject}" ]] || die "--to and --subject are required"
    local args_json
    args_json="$(run_py -c '
import json, sys, uuid
m = json.load(open(sys.argv[1]))
print(json.dumps({
    "project_key": m["project_key"],
    "sender_name": m["agent"],
    "caller_agent_name": m["agent"],
    "sender_token": m["sender_token"],
    "to": [sys.argv[2]],
    "subject": sys.argv[3],
    "body_md": sys.argv[4],
    "mail_capability": "peer_mail_v1",
    "request_uuid": sys.argv[5] or str(uuid.uuid4()),
}))
' "${state_dir}/meta.json" "${to_addr}" "${subject}" "${body}" "${req_uuid}")"
    mcp_call "${state_dir}" "send_message" "${args_json}"
}

cmd_inbox() {
    local state_dir="" include_bodies="false"
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --state-dir) state_dir="$2"; shift 2 ;;
            --include-bodies) include_bodies="true"; shift ;;
            *) die "unknown inbox flag: $1" ;;
        esac
    done
    guard_state_dir "${state_dir}"
    assert_harness_marker "${state_dir}"
    local args_json
    args_json="$(run_py -c '
import json, sys
m = json.load(open(sys.argv[1]))
print(json.dumps({
    "project_key": m["project_key"],
    "agent_name": m["agent"],
    "caller_agent_name": m["agent"],
    "sender_token": m["sender_token"],
    "mail_capability": "peer_mail_v1",
    "include_bodies": sys.argv[2] == "true",
}))
' "${state_dir}/meta.json" "${include_bodies}")"
    mcp_call "${state_dir}" "fetch_inbox" "${args_json}"
}

cmd_reply() {
    local state_dir="" msg_ref="" body=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --state-dir) state_dir="$2"; shift 2 ;;
            --message-ref) msg_ref="$2"; shift 2 ;;
            --body) body="$2"; shift 2 ;;
            *) die "unknown reply flag: $1" ;;
        esac
    done
    guard_state_dir "${state_dir}"
    assert_harness_marker "${state_dir}"
    [[ -n "${msg_ref}" ]] || die "--message-ref is required"
    local args_json
    args_json="$(run_py -c '
import json, sys, uuid
m = json.load(open(sys.argv[1]))
print(json.dumps({
    "project_key": m["project_key"],
    "sender_name": m["agent"],
    "caller_agent_name": m["agent"],
    "sender_token": m["sender_token"],
    "peer_message_ref": json.loads(sys.argv[2]),
    "body_md": sys.argv[3],
    "mail_capability": "peer_mail_v1",
    "request_uuid": str(uuid.uuid4()),
}))
' "${state_dir}/meta.json" "${msg_ref}" "${body}")"
    mcp_call "${state_dir}" "reply_message" "${args_json}"
}

cmd_revoke() {
    local state_dir="" peer_id="" direction=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --state-dir) state_dir="$2"; shift 2 ;;
            --peer-id) peer_id="$2"; shift 2 ;;
            --direction) direction="$2"; shift 2 ;;
            *) die "unknown revoke flag: $1" ;;
        esac
    done
    guard_state_dir "${state_dir}"
    assert_harness_marker "${state_dir}"
    [[ -n "${peer_id}" ]] || die "--peer-id is required"
    local extra=()
    if [[ -n "${direction}" ]]; then
        extra=(--direction "${direction}")
    fi
    run_py -m agentstack_mail.peer_mail_cli revoke \
        --db "${state_dir}/mail.sqlite3" \
        --peer-id "${peer_id}" \
        --config "${state_dir}/peer-mail-config.json" \
        ${extra[@]+"${extra[@]}"}
}

cmd_cleanup() {
    local state_dir=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --state-dir) state_dir="$2"; shift 2 ;;
            *) die "unknown cleanup flag: $1" ;;
        esac
    done
    guard_state_dir "${state_dir}"
    assert_harness_marker "${state_dir}"
    cmd_stop --state-dir "${state_dir}" >/dev/null
    rm -rf "${state_dir}"
    printf '{"ok":true,"cleaned":"%s"}\n' "${state_dir}"
}

_LOOPBACK_TMP_ROOT=""
_LOOPBACK_DIR_A=""
_LOOPBACK_DIR_B=""

_loopback_cleanup() {
    if [[ -n "${_LOOPBACK_DIR_A}" && -d "${_LOOPBACK_DIR_A}" ]]; then
        cmd_cleanup --state-dir "${_LOOPBACK_DIR_A}" >/dev/null 2>&1 || true
    fi
    if [[ -n "${_LOOPBACK_DIR_B}" && -d "${_LOOPBACK_DIR_B}" ]]; then
        cmd_cleanup --state-dir "${_LOOPBACK_DIR_B}" >/dev/null 2>&1 || true
    fi
    if [[ -n "${_LOOPBACK_TMP_ROOT}" && -d "${_LOOPBACK_TMP_ROOT}" ]]; then
        rmdir "${_LOOPBACK_TMP_ROOT}" 2>/dev/null || rm -rf "${_LOOPBACK_TMP_ROOT}" 2>/dev/null || true
    fi
}

cmd_self_test_loopback() {
    _LOOPBACK_TMP_ROOT="$(mktemp -d /tmp/pm-loopback.XXXXXX)"
    _LOOPBACK_DIR_A="${_LOOPBACK_TMP_ROOT}/machine-a"
    _LOOPBACK_DIR_B="${_LOOPBACK_TMP_ROOT}/machine-b"
    trap _loopback_cleanup EXIT

    local ports port_a_https port_a_mcp port_b_https port_b_mcp
    ports="$(run_py -c '
import socket
socks, out = [], []
for _ in range(4):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    out.append(str(s.getsockname()[1]))
    socks.append(s)
for s in socks:
    s.close()
print(" ".join(out))
')"
    read -r port_a_https port_a_mcp port_b_https port_b_mcp <<< "${ports}"

    local key_ab key_ba
    key_ab="$(run_py -c 'import secrets; print(secrets.token_hex(32))')"
    key_ba="$(run_py -c 'import secrets; print(secrets.token_hex(32))')"

    cmd_init --state-dir "${_LOOPBACK_DIR_A}" --label machine-a --bind-ip 127.0.0.1 \
        --https-port "${port_a_https}" --mcp-port "${port_a_mcp}" --agent AgentAlpha >/dev/null
    cmd_init --state-dir "${_LOOPBACK_DIR_B}" --label machine-b --bind-ip 127.0.0.1 \
        --https-port "${port_b_https}" --mcp-port "${port_b_mcp}" --agent AgentBeta >/dev/null

    local inst_a id_a inst_b id_b
    inst_a="$(run_py -c 'import json,sys; print(json.load(open(sys.argv[1]))["instance_id"])' "${_LOOPBACK_DIR_A}/meta.json")"
    id_a="$(run_py -c 'import json,sys; print(json.load(open(sys.argv[1]))["agent_id"])' "${_LOOPBACK_DIR_A}/meta.json")"
    inst_b="$(run_py -c 'import json,sys; print(json.load(open(sys.argv[1]))["instance_id"])' "${_LOOPBACK_DIR_B}/meta.json")"
    id_b="$(run_py -c 'import json,sys; print(json.load(open(sys.argv[1]))["agent_id"])' "${_LOOPBACK_DIR_B}/meta.json")"

    cmd_pair --state-dir "${_LOOPBACK_DIR_A}" --peer-id pair-ab \
        --outbound-direction a_to_b --inbound-direction b_to_a \
        --remote-instance-id "${inst_b}" --remote-label machine-b \
        --remote-url "https://127.0.0.1:${port_b_https}" --remote-cert "${_LOOPBACK_DIR_B}/tls/server.pem" \
        --remote-principal peer:machine-b --remote-agent-id "${id_b}" \
        --key-id-out K-ab-1 --key-hex-out "${key_ab}" \
        --key-id-in K-ba-1 --key-hex-in "${key_ba}" --approve-wake >/dev/null

    cmd_pair --state-dir "${_LOOPBACK_DIR_B}" --peer-id pair-ab \
        --outbound-direction b_to_a --inbound-direction a_to_b \
        --remote-instance-id "${inst_a}" --remote-label machine-a \
        --remote-url "https://127.0.0.1:${port_a_https}" --remote-cert "${_LOOPBACK_DIR_A}/tls/server.pem" \
        --remote-principal peer:machine-a --remote-agent-id "${id_a}" \
        --key-id-out K-ba-1 --key-hex-out "${key_ba}" \
        --key-id-in K-ab-1 --key-hex-in "${key_ab}" --approve-wake >/dev/null

    cmd_start --state-dir "${_LOOPBACK_DIR_A}" >/dev/null
    cmd_start --state-dir "${_LOOPBACK_DIR_B}" >/dev/null

    # Baseline whois + Scenario 1: duplicate send with same request_uuid -> 1 message & 1 signal
    cmd_whois --state-dir "${_LOOPBACK_DIR_A}" --to "@AgentBeta@machine-b" >/dev/null
    local dup_uuid="11111111-1111-4111-8111-111111111111"
    cmd_send --state-dir "${_LOOPBACK_DIR_A}" --to "@AgentBeta@machine-b" \
        --subject "Loopback check" --body "Hello from machine-a" --request-uuid "${dup_uuid}" >/dev/null
    cmd_send --state-dir "${_LOOPBACK_DIR_A}" --to "@AgentBeta@machine-b" \
        --subject "Loopback check" --body "Hello from machine-a" --request-uuid "${dup_uuid}" >/dev/null

    local inbox_b msg_ref_b sig_count_b
    inbox_b="$(cmd_inbox --state-dir "${_LOOPBACK_DIR_B}" --include-bodies)"
    msg_ref_b="$(run_py -c '
import json, sys
data = json.loads(sys.argv[1])
items = data.get("items") or []
assert len(items) == 1, f"expected 1 inbox item after duplicate send, got {len(items)}"
print(json.dumps(items[0]["peer_message_ref"], separators=(",", ":")))
' "${inbox_b}")"
    sig_count_b="$(find "${_LOOPBACK_DIR_B}/signals" -name 'peer_*.signal' | wc -l | tr -d ' ')"
    [[ "${sig_count_b}" == "1" ]] || die "expected 1 wake signal on machine-b, got ${sig_count_b}"

    # Scenario 2: wrong/unapproved recipient -> rejected, 0 new messages
    if cmd_send --state-dir "${_LOOPBACK_DIR_A}" --to "@UnknownAgent@machine-b" \
        --subject "Should fail" --body "Rejected" >/dev/null 2>&1; then
        die "expected send to unapproved recipient to fail"
    fi
    inbox_b="$(cmd_inbox --state-dir "${_LOOPBACK_DIR_B}")"
    run_py -c 'import json,sys; assert len(json.loads(sys.argv[1]).get("items") or []) == 1' "${inbox_b}"

    # Scenario 3: receiver restart mid-flow -> send & reply succeed without loss or duplicate
    cmd_stop --state-dir "${_LOOPBACK_DIR_B}" >/dev/null
    cmd_start --state-dir "${_LOOPBACK_DIR_B}" >/dev/null
    cmd_send --state-dir "${_LOOPBACK_DIR_A}" --to "@AgentBeta@machine-b" \
        --subject "After restart" --body "Delivered after receiver restart" >/dev/null
    inbox_b="$(cmd_inbox --state-dir "${_LOOPBACK_DIR_B}" --include-bodies)"
    run_py -c 'import json,sys; assert len(json.loads(sys.argv[1]).get("items") or []) == 2' "${inbox_b}"
    cmd_reply --state-dir "${_LOOPBACK_DIR_B}" --message-ref "${msg_ref_b}" --body "Reply from machine-b" >/dev/null
    local inbox_a
    inbox_a="$(cmd_inbox --state-dir "${_LOOPBACK_DIR_A}" --include-bodies)"
    run_py -c 'import json,sys; assert len(json.loads(sys.argv[1]).get("items") or []) == 1' "${inbox_a}"

    # Scenario 4: revoke -> pending signals cleared & subsequent send rejected (0 new messages)
    cmd_revoke --state-dir "${_LOOPBACK_DIR_B}" --peer-id pair-ab >/dev/null
    sig_count_b="$(find "${_LOOPBACK_DIR_B}/signals" -name 'peer_*.signal' | wc -l | tr -d ' ')"
    [[ "${sig_count_b}" == "0" ]] || die "expected 0 wake signals after revoke, got ${sig_count_b}"
    if cmd_send --state-dir "${_LOOPBACK_DIR_A}" --to "@AgentBeta@machine-b" \
        --subject "After revoke" --body "Must fail" >/dev/null 2>&1; then
        die "expected send after revoke to fail"
    fi
    inbox_b="$(cmd_inbox --state-dir "${_LOOPBACK_DIR_B}")"
    run_py -c 'import json,sys; assert len(json.loads(sys.argv[1]).get("items") or []) == 2' "${inbox_b}"

    printf '{"ok":true,"self_test_loopback":"passed"}\n'
}

usage() {
    cat <<'EOF'
Usage: scripts/peer-mail-isolated-pair.sh <subcommand> [options]

Subcommands:
  init               Create a new isolated state dir, DB, and IP-SAN TLS cert
  pair               Register bidirectional links and approve receiving (optional --approve-wake)
  start              Start opt-in isolated ORRERY Mail + Peer-Mail HTTPS ingress
  stop               Stop isolated server safely (verifies PID command line)
  whois              Confirm a remote address (@Agent@machine)
  send               Send a remote Markdown message (optional --request-uuid)
  inbox              Fetch remote peer inbox (optional --include-bodies)
  reply              Reply to a received remote message (--message-ref)
  revoke             Revoke peer link and clear pending wake signals
  cleanup            Stop server and remove verified harness state dir
  self-test-loopback Run full loopback E2E covering duplicate, wrong recipient, restart, and revoke
EOF
}

main() {
    local subcmd="${1:-}"
    if [[ -z "${subcmd}" || "${subcmd}" == "-h" || "${subcmd}" == "--help" ]]; then
        usage
        return 0
    fi
    shift
    case "${subcmd}" in
        init) cmd_init "$@" ;;
        pair) cmd_pair "$@" ;;
        start) cmd_start "$@" ;;
        stop) cmd_stop "$@" ;;
        whois) cmd_whois "$@" ;;
        send) cmd_send "$@" ;;
        inbox) cmd_inbox "$@" ;;
        reply) cmd_reply "$@" ;;
        revoke) cmd_revoke "$@" ;;
        cleanup) cmd_cleanup "$@" ;;
        self-test-loopback) cmd_self_test_loopback "$@" ;;
        *) die "unknown subcommand: ${subcmd}" ;;
    esac
}

main "$@"
