#!/usr/bin/env bash
# Isolated 2-node mTLS Peer Mail verification harness (Bash 3.2+).
# Never touches live ~/.agentstack, repo root, live ports (8765/8770/8791/18765/18766/18767/8781/9443), or wildcard binds.
# Each isolated server reads its own (normally absent) dashboard, never the live one on 8770.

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
        8765|8770|8791|18765|18766|18767|8781|9443) die "refusing live service port ${port} for ${label}" ;;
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

create_node_dir() {
    local raw_dir="$1"
    guard_state_dir "${raw_dir}"
    mkdir "${raw_dir}" || die "failed to atomically create new state dir: ${raw_dir}"
    chmod 700 "${raw_dir}"
    local abs_dir
    abs_dir="$(canonical_path "${raw_dir}")"
    (umask 077 && printf '%s\n' "${abs_dir}" > "${abs_dir}/${MARKER_NAME}")
    mkdir -m 700 "${abs_dir}/tls" "${abs_dir}/signals" "${abs_dir}/logs" "${abs_dir}/home" "${abs_dir}/tmp"
}

mcp_call() {
    local mcp_port="$1"
    local tool_name="$2"
    local args_json="$3"
    run_py - "${mcp_port}" "${tool_name}" "${args_json}" <<'PY'
import json, sys, urllib.request
mcp_port, tool_name, args_raw = sys.argv[1], sys.argv[2], sys.argv[3]
url = f"http://127.0.0.1:{mcp_port}/mcp"
payload = json.dumps({
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": tool_name, "arguments": json.loads(args_raw)},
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

free_ports() {
    run_py - "$1" <<'PY_PORTS'
import socket, sys
socks, out = [], []
for _ in range(int(sys.argv[1])):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    out.append(str(s.getsockname()[1]))
    socks.append(s)
for s in socks:
    s.close()
print(" ".join(out))
PY_PORTS
}

# meta.json tells `start` which MCP port to serve and which dashboard the
# server may read. The dashboard port is the node's own and normally closed,
# so a roster or relay request never reaches the live dashboard (8770).
write_node_meta() {
    local abs_dir="$1" label="$2" bind_ip="$3" https_port="$4" mcp_port="$5" dashboard_port="$6"
    run_py - "${abs_dir}" "${label}" "${bind_ip}" "${https_port}" "${mcp_port}" "${dashboard_port}" <<'PY_META'
import json, sys
from pathlib import Path
my_dir, label, bind_ip, https_port, mcp_port, dashboard_port = sys.argv[1:]
meta = {
    "state_dir": my_dir,
    "self_label": label,
    "bind_ip": bind_ip,
    "https_port": int(https_port),
    "mcp_port": int(mcp_port),
    "dashboard_url": f"http://127.0.0.1:{int(dashboard_port)}",
    "db_path": f"{my_dir}/storage.sqlite3",
    "config_path": f"{my_dir}/peer-mail.json",
    "signals_dir": f"{my_dir}/signals",
}
Path(my_dir, "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY_META
}

cmd_init_pair() {
    local dir_a="" dir_b="" label_a="machine-a" label_b="machine-b" bind_ip="127.0.0.1"
    local https_a="" mcp_a="" https_b="" mcp_b="" dash_a="" dash_b=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --dir-a) dir_a="$2"; shift 2 ;;
            --dir-b) dir_b="$2"; shift 2 ;;
            --label-a) label_a="$2"; shift 2 ;;
            --label-b) label_b="$2"; shift 2 ;;
            --bind-ip) bind_ip="$2"; shift 2 ;;
            --https-port-a) https_a="$2"; shift 2 ;;
            --mcp-port-a) mcp_a="$2"; shift 2 ;;
            --https-port-b) https_b="$2"; shift 2 ;;
            --mcp-port-b) mcp_b="$2"; shift 2 ;;
            --dashboard-port-a) dash_a="$2"; shift 2 ;;
            --dashboard-port-b) dash_b="$2"; shift 2 ;;
            *) die "unknown init-pair flag: $1" ;;
        esac
    done
    guard_bind_ip "${bind_ip}"
    guard_port "--https-port-a" "${https_a}"
    guard_port "--mcp-port-a" "${mcp_a}"
    guard_port "--https-port-b" "${https_b}"
    guard_port "--mcp-port-b" "${mcp_b}"
    if [[ -z "${dash_a}" || -z "${dash_b}" ]]; then
        local spare
        spare="$(free_ports 2)"
        [[ -n "${dash_a}" ]] || dash_a="${spare%% *}"
        [[ -n "${dash_b}" ]] || dash_b="${spare##* }"
    fi
    guard_port "--dashboard-port-a" "${dash_a}"
    guard_port "--dashboard-port-b" "${dash_b}"

    create_node_dir "${dir_a}"
    create_node_dir "${dir_b}"
    local abs_a abs_b
    abs_a="$(canonical_path "${dir_a}")"
    abs_b="$(canonical_path "${dir_b}")"

    run_py -m agentstack_mail.peer_mail_cli init-tls \
        --cert "${abs_a}/tls/peer.pem" --key "${abs_a}/tls/peer.key" \
        --bind-ip "${bind_ip}" --common-name "peer-mail-${label_a}" >/dev/null
    run_py -m agentstack_mail.peer_mail_cli init-tls \
        --cert "${abs_b}/tls/peer.pem" --key "${abs_b}/tls/peer.key" \
        --bind-ip "${bind_ip}" --common-name "peer-mail-${label_b}" >/dev/null

    run_py - "${abs_a}" "${abs_b}" "${label_a}" "${label_b}" "${bind_ip}" \
        "${https_a}" "${mcp_a}" "${https_b}" "${mcp_b}" <<'PY'
import json, sys
from pathlib import Path
from agentstack_mail.peer_mail_https import cert_sha256_fingerprint

abs_a, abs_b, label_a, label_b, bind_ip, https_a, mcp_a, https_b, mcp_b = sys.argv[1:]
fp_a = cert_sha256_fingerprint(Path(abs_a) / "tls" / "peer.pem")
fp_b = cert_sha256_fingerprint(Path(abs_b) / "tls" / "peer.pem")
host = f"[{bind_ip}]" if ":" in bind_ip else bind_ip

for my_dir, my_label, my_https, my_mcp, peer_dir, peer_label, peer_https, peer_fp in (
    (abs_a, label_a, int(https_a), int(mcp_a), abs_b, label_b, int(https_b), fp_b),
    (abs_b, label_b, int(https_b), int(mcp_b), abs_a, label_a, int(https_a), fp_a),
):
    cfg = {
        "enabled": True,
        "self_label": my_label,
        "bind_ip": bind_ip,
        "https_port": my_https,
        "tls_cert_path": f"{my_dir}/tls/peer.pem",
        "tls_key_path": f"{my_dir}/tls/peer.key",
        "peers": {
            peer_label: {
                "base_url": f"https://{host}:{peer_https}",
                "ca_cert_path": f"{peer_dir}/tls/peer.pem",
                "cert_sha256": peer_fp,
            }
        },
    }
    Path(my_dir, "peer-mail.json").write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")

print(json.dumps({"ok": True, "dir_a": abs_a, "dir_b": abs_b, "fp_a": fp_a, "fp_b": fp_b}, indent=2, sort_keys=True))
PY
    write_node_meta "${abs_a}" "${label_a}" "${bind_ip}" "${https_a}" "${mcp_a}" "${dash_a}"
    write_node_meta "${abs_b}" "${label_b}" "${bind_ip}" "${https_b}" "${mcp_b}" "${dash_b}"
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
    local abs_dir mcp_port dashboard_url db_path cfg_path pid_file log_file
    abs_dir="$(canonical_path "${state_dir}")"
    mcp_port="$(run_py -c 'import json,sys; print(json.load(open(sys.argv[1]))["mcp_port"])' "${abs_dir}/meta.json")"
    guard_port "mcp_port" "${mcp_port}"
    dashboard_url="$(run_py -c '
import json, sys
from urllib.parse import urlparse
url = json.load(open(sys.argv[1])).get("dashboard_url") or ""
parsed = urlparse(url)
if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port:
    raise SystemExit(1)
print(f"{url}|{parsed.port}")
' "${abs_dir}/meta.json")" || die "meta.json in ${abs_dir} names no isolated dashboard_url (made by an older harness); run init-pair again"
    guard_port "dashboard port" "${dashboard_url##*|}"
    dashboard_url="${dashboard_url%|*}"
    db_path="${abs_dir}/storage.sqlite3"
    cfg_path="${abs_dir}/peer-mail.json"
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

    mkdir -p -m 700 "${abs_dir}/home" "${abs_dir}/tmp" "${abs_dir}/signals"
    env -i \
        PATH="${PATH:-/usr/bin:/bin}" \
        HOME="${abs_dir}/home" \
        PYTHONPATH="${PY_PATH}" \
        TMPDIR="${abs_dir}/tmp" \
        AGENTSTACK_MAIL_ENV_FILE="${abs_dir}/missing.env" \
        AGENTSTACK_MAIL_DATABASE_URL="sqlite+aiosqlite:///${db_path}" \
        AGENTSTACK_MAIL_STORAGE_ROOT="${abs_dir}/archive" \
        AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true" \
        AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR="${abs_dir}/signals" \
        AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE="passthrough" \
        AGENTSTACK_MAIL_MANAGED_LIVENESS="1" \
        AGENTSTACK_DASHBOARD_URL="${dashboard_url}" \
        "${PYTHON_BIN}" -m agentstack_mail.cli \
        --host 127.0.0.1 --port "${mcp_port}" --peer-mail-config "${cfg_path}" \
        >"${log_file}" 2>&1 &
    local pid=$!
    printf '%s\n' "${pid}" > "${pid_file}"

    local poll_rc=0
    run_py -c '
import subprocess, sys, time, urllib.request
port, pid = sys.argv[1], sys.argv[2]
url = f"http://127.0.0.1:{port}/health/liveness"
deadline = time.monotonic() + 60.0
while time.monotonic() < deadline:
    ps = subprocess.run(["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True)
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

# Register Alpha on A and Beta on B, send Alpha -> Beta@label_b, check Beta's
# inbox and .signal, reply, and check Alpha's inbox and .signal.
assert_mail_roundtrip() {
    local dir_a="$1" dir_b="$2" port_a_mcp="$3" port_b_mcp="$4" label_a="$5" label_b="$6"

    mcp_call "${port_a_mcp}" "ensure_project" '{"human_key":"/isolated-pair-a"}' >/dev/null
    mcp_call "${port_a_mcp}" "register_agent" '{"project_key":"/isolated-pair-a","name":"Alpha","program":"claude-code","model":"test"}' >/dev/null
    mcp_call "${port_b_mcp}" "ensure_project" '{"human_key":"/isolated-pair-b"}' >/dev/null
    mcp_call "${port_b_mcp}" "register_agent" '{"project_key":"/isolated-pair-b","name":"Beta","program":"claude-code","model":"test"}' >/dev/null

    mcp_call "${port_a_mcp}" "send_message" "{\"project_key\":\"/isolated-pair-a\",\"sender_name\":\"Alpha\",\"to\":[\"Beta@${label_b}\"],\"subject\":\"Loopback hello\",\"body_md\":\"Hello from ${label_a}\"}" >/dev/null

    local inbox_b msg_id_b sig_b
    inbox_b="$(mcp_call "${port_b_mcp}" "fetch_inbox" '{"project_key":"/isolated-pair-b","agent_name":"Beta","include_bodies":true}')"
    msg_id_b="$(run_py -c '
import json, sys
items = json.loads(sys.argv[1])
assert isinstance(items, list) and len(items) == 1, f"expected 1 message, got {items!r}"
assert items[0]["from"] == "Alpha@" + sys.argv[2], items[0]
assert items[0]["body_md"] == "Hello from " + sys.argv[2], items[0]
print(items[0]["id"])
' "${inbox_b}" "${label_a}")"
    sig_b="$(find "${dir_b}/signals" -name '*.signal' | wc -l | tr -d ' ')"
    [[ "${sig_b}" -ge 1 ]] || die "expected normal .signal on ${label_b}, got ${sig_b}"

    mcp_call "${port_b_mcp}" "reply_message" "{\"project_key\":\"/isolated-pair-b\",\"sender_name\":\"Beta\",\"message_id\":${msg_id_b},\"body_md\":\"Reply from ${label_b}\"}" >/dev/null

    local inbox_a sig_a
    inbox_a="$(mcp_call "${port_a_mcp}" "fetch_inbox" '{"project_key":"/isolated-pair-a","agent_name":"Alpha","include_bodies":true}')"
    run_py -c '
import json, sys
items = json.loads(sys.argv[1])
assert isinstance(items, list) and len(items) == 1, f"expected 1 reply, got {items!r}"
assert items[0]["from"] == "Beta@" + sys.argv[2], items[0]
assert items[0]["body_md"] == "Reply from " + sys.argv[2], items[0]
' "${inbox_a}" "${label_b}"
    sig_a="$(find "${dir_a}/signals" -name '*.signal' | wc -l | tr -d ' ')"
    [[ "${sig_a}" -ge 1 ]] || die "expected normal .signal on ${label_a}, got ${sig_a}"
}

cmd_self_test_loopback() {
    _LOOPBACK_TMP_ROOT="$(mktemp -d /tmp/pm-loopback.XXXXXX)"
    _LOOPBACK_DIR_A="${_LOOPBACK_TMP_ROOT}/machine-a"
    _LOOPBACK_DIR_B="${_LOOPBACK_TMP_ROOT}/machine-b"
    trap _loopback_cleanup EXIT

    local port_a_https port_a_mcp port_b_https port_b_mcp dash_a dash_b
    read -r port_a_https port_a_mcp port_b_https port_b_mcp dash_a dash_b <<< "$(free_ports 6)"

    cmd_init_pair \
        --dir-a "${_LOOPBACK_DIR_A}" --dir-b "${_LOOPBACK_DIR_B}" \
        --label-a machine-a --label-b machine-b --bind-ip 127.0.0.1 \
        --https-port-a "${port_a_https}" --mcp-port-a "${port_a_mcp}" \
        --https-port-b "${port_b_https}" --mcp-port-b "${port_b_mcp}" \
        --dashboard-port-a "${dash_a}" --dashboard-port-b "${dash_b}" >/dev/null

    cmd_start --state-dir "${_LOOPBACK_DIR_A}" >/dev/null
    cmd_start --state-dir "${_LOOPBACK_DIR_B}" >/dev/null

    assert_mail_roundtrip "${_LOOPBACK_DIR_A}" "${_LOOPBACK_DIR_B}" "${port_a_mcp}" "${port_b_mcp}" machine-a machine-b

    printf '{"ok":true,"self_test_loopback":"passed"}\n'
}

# A node's own agentstack-mailctl: `restart` stops and starts only this
# isolated server, so `agentstack-peer-mail join` restarts it the way it
# restarts the installed Mail.
install_node_mailctl() {
    local abs_dir="$1"
    local ctl="${abs_dir}/agentstack/bin/agentstack-mailctl"
    mkdir -p -m 700 "${abs_dir}/agentstack/bin"
    {
        printf '#!/bin/bash\n'
        printf '# Isolated harness stand-in for agentstack-mailctl (restart only).\n'
        printf 'set -eu\n'
        printf '[[ "${1:-}" == restart ]] || { echo "harness mailctl: only restart is supported" >&2; exit 2; }\n'
        printf 'HOME=%q AGENTSTACK_PYTHON=%q bash %q stop --state-dir %q >/dev/null\n' \
            "${HOME}" "${PYTHON_BIN}" "${SCRIPT_DIR}/peer-mail-isolated-pair.sh" "${abs_dir}"
        printf 'HOME=%q AGENTSTACK_PYTHON=%q exec bash %q start --state-dir %q\n' \
            "${HOME}" "${PYTHON_BIN}" "${SCRIPT_DIR}/peer-mail-isolated-pair.sh" "${abs_dir}"
    } > "${ctl}"
    chmod 700 "${ctl}"
}

# Run `agentstack-peer-mail` as a user on that node would: its own HOME,
# AGENTSTACK_HOME (with the stand-in mailctl) and Mail database folder.
run_peer_cli() {
    local abs_dir="$1"
    shift
    env -i \
        PATH="${PATH:-/usr/bin:/bin}" \
        HOME="${abs_dir}/home" \
        PYTHONPATH="${PY_PATH}" \
        TMPDIR="${abs_dir}/tmp" \
        AGENTSTACK_HOME="${abs_dir}/agentstack" \
        AGENTSTACK_MAIL_DB="${abs_dir}/storage.sqlite3" \
        AGENTSTACK_TAILSCALE="" \
        "${PYTHON_BIN}" -m agentstack_mail.peer_mail_cli "$@"
}

json_field() {
    run_py -c '
import json, sys
value = json.loads(sys.argv[1])
for key in sys.argv[2].split("."):
    value = value[key]
print(value if not isinstance(value, bool) else str(value).lower())
' "$1" "$2"
}

cmd_self_test_pair_join() {
    _LOOPBACK_TMP_ROOT="$(mktemp -d /tmp/pm-pairjoin.XXXXXX)"
    _LOOPBACK_DIR_A="${_LOOPBACK_TMP_ROOT}/machine-a"
    _LOOPBACK_DIR_B="${_LOOPBACK_TMP_ROOT}/machine-b"
    trap _loopback_cleanup EXIT

    local https_a mcp_a https_b mcp_b dash_a dash_b
    read -r https_a mcp_a https_b mcp_b dash_a dash_b <<< "$(free_ports 6)"
    local p
    for p in "${https_a}" "${mcp_a}" "${https_b}" "${mcp_b}" "${dash_a}" "${dash_b}"; do
        guard_port "allocated port" "${p}"
    done

    create_node_dir "${_LOOPBACK_DIR_A}"
    create_node_dir "${_LOOPBACK_DIR_B}"
    local dir_a dir_b
    dir_a="$(canonical_path "${_LOOPBACK_DIR_A}")"
    dir_b="$(canonical_path "${_LOOPBACK_DIR_B}")"
    write_node_meta "${dir_a}" machine-a 127.0.0.1 "${https_a}" "${mcp_a}" "${dash_a}"
    write_node_meta "${dir_b}" machine-b 127.0.0.1 "${https_b}" "${mcp_b}" "${dash_b}"
    install_node_mailctl "${dir_a}"
    install_node_mailctl "${dir_b}"

    # 1. pair on each computer.
    local out_a out_b code_a code_b
    out_a="$(run_peer_cli "${dir_a}" pair --label machine-a --ip 127.0.0.1 --port "${https_a}" --json)" \
        || die "pair on machine-a failed"
    out_b="$(run_peer_cli "${dir_b}" pair --label machine-b --ip 127.0.0.1 --port "${https_b}" --json)" \
        || die "pair on machine-b failed"
    code_a="$(json_field "${out_a}" code)"
    code_b="$(json_field "${out_b}" code)"

    # Mail is already running on both computers before anyone joins.
    cmd_start --state-dir "${dir_a}" >/dev/null
    cmd_start --state-dir "${dir_b}" >/dev/null

    # 2. join each other's code. machine-a goes first and waits for machine-b.
    local join_a_pid join_a join_b
    run_peer_cli "${dir_a}" join "${code_b}" --yes --wait 90 --json \
        >"${dir_a}/logs/join.json" 2>"${dir_a}/logs/join.err" &
    join_a_pid=$!
    join_b="$(run_peer_cli "${dir_b}" join "${code_a}" --yes --wait 90 --json 2>"${dir_b}/logs/join.err")" || {
        cat "${dir_b}/logs/join.err" >&2
        die "join on machine-b did not connect: ${join_b}"
    }
    wait "${join_a_pid}" || {
        cat "${dir_a}/logs/join.err" >&2
        die "join on machine-a did not connect: $(cat "${dir_a}/logs/join.json")"
    }
    join_a="$(cat "${dir_a}/logs/join.json")"
    [[ "$(json_field "${join_a}" reachable.ok)" == true ]] || die "machine-a does not reach machine-b: ${join_a}"
    [[ "$(json_field "${join_b}" reachable.ok)" == true ]] || die "machine-b does not reach machine-a: ${join_b}"
    [[ "$(json_field "${join_a}" restarted)" == true ]] || die "join on machine-a did not restart Mail: ${join_a}"

    # 3. Mail between the two computers, both directions.
    assert_mail_roundtrip "${dir_a}" "${dir_b}" "${mcp_a}" "${mcp_b}" machine-a machine-b
    run_peer_cli "${dir_a}" status >/dev/null || die "status on machine-a is not OK"
    run_peer_cli "${dir_b}" status >/dev/null || die "status on machine-b is not OK"

    # 4. Renew machine-a's certificate with the same command. machine-b sees
    #    the change, joins the new code, and both directions work again.
    local renew_a code_a2 status_b rc=0
    renew_a="$(run_peer_cli "${dir_a}" pair --renew --json)" || die "pair --renew on machine-a failed"
    [[ "$(json_field "${renew_a}" restarted)" == true ]] || die "pair --renew did not restart machine-a: ${renew_a}"
    code_a2="$(json_field "${renew_a}" code)"
    [[ "${code_a2}" != "${code_a}" ]] || die "pair --renew printed the old code"
    status_b="$(run_peer_cli "${dir_b}" status --json)" || rc=$?
    [[ "${rc}" -eq 3 ]] || die "machine-b status should report the changed certificate (rc=${rc}): ${status_b}"
    run_py -c '
import json, sys
peers = json.loads(sys.argv[1])["peers"]
assert peers[0]["reachable"]["kind"] == "cert_changed", peers
' "${status_b}"
    run_peer_cli "${dir_b}" join "${code_a2}" --yes --wait 30 --json >/dev/null || die "machine-b could not join the renewed code"
    run_peer_cli "${dir_a}" status >/dev/null || die "machine-a does not reach machine-b after renewal"
    mcp_call "${mcp_a}" "send_message" '{"project_key":"/isolated-pair-a","sender_name":"Alpha","to":["Beta@machine-b"],"subject":"After renewal","body_md":"Still here"}' >/dev/null \
        || die "send after renewal failed"

    printf '{"ok":true,"self_test_pair_join":"passed"}\n'
}

usage() {
    cat <<'EOF'
Usage: scripts/peer-mail-isolated-pair.sh <subcommand> [options]

Subcommands:
  init-pair          Create two isolated state dirs, mTLS certs, and peer-mail.json configs
  start              Start an isolated ORRERY Mail server with Peer Mail mTLS enabled
  stop               Stop an isolated server safely (verifies PID command line)
  cleanup            Stop server and remove verified harness state dir
  self-test-loopback Run full 2-node mTLS loopback E2E (send, inbox, .signal, reply)
  self-test-pair-join Connect 2 isolated nodes with agentstack-peer-mail pair/join, send and reply, then renew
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
        init-pair) cmd_init_pair "$@" ;;
        start) cmd_start "$@" ;;
        stop) cmd_stop "$@" ;;
        cleanup) cmd_cleanup "$@" ;;
        self-test-loopback) cmd_self_test_loopback "$@" ;;
        self-test-pair-join) cmd_self_test_pair_join "$@" ;;
        *) die "unknown subcommand: ${subcmd}" ;;
    esac
}

main "$@"
