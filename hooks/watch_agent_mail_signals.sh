#!/usr/bin/env bash
# watch_agent_mail_signals.sh - Watch ORRERY Mail signal files and inject
# prompts into the target agent's tmux session.
#
# Uses macOS fswatch or Linux inotifywait when available.
# When a signal file is created/updated, reads the JSON metadata and
# sends a notification prompt to the agent's Claude Code tmux session.
#
# Usage:
#   bash ~/.agentstack/hooks/watch_agent_mail_signals.sh &
#   # Or run in a dedicated tmux session:
#   tmux new-session -d -s mail-watcher 'bash ~/.agentstack/hooks/watch_agent_mail_signals.sh'

set -euo pipefail

_ags_bin_lib="$(cd "$(dirname "${BASH_SOURCE[0]}")/../bin/lib" && pwd)"
_ags_legacy_consumer="$_ags_bin_lib/legacy-tmux-consumer.sh"
if [[ -f "$_ags_legacy_consumer" ]]; then . "$_ags_legacy_consumer"; fi

MAIL_HOME="${AGENTSTACK_MAIL_HOME:-$HOME/.agentstack/mail}"
SIGNALS_DIR="${AGENTSTACK_SIGNALS_DIR:-$MAIL_HOME/signals}"
POLL_INTERVAL=2  # seconds (fallback when no event backend is available)
# 既定は利用者ごと（$HOME 配下）。1 台の Mac に複数利用者がいても lock dir が
# 衝突しない。AGENTSTACK_MAIL_WATCHER_LOCK_DIR / _PIDFILE / _HEARTBEAT で明示した
# path が他人の物（以前の /tmp 既定を踏襲した設定など）を指すときは、奪いにも
# 別の場所へ切り替えにも行かず、何も書かずに止まって直し方を出す（2026-10-05 の
# fresh install で 2 人目の利用者の watcher が共通 /tmp lock を取れず無限リトライ
# し続けた件）。
DEFAULT_WATCHER_LOCK_DIR="${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}/mail-watcher.lock"
WATCHER_LOCK_DIR="${AGENTSTACK_MAIL_WATCHER_LOCK_DIR:-$DEFAULT_WATCHER_LOCK_DIR}"
WATCHER_PIDFILE="${AGENTSTACK_MAIL_WATCHER_PIDFILE:-${WATCHER_LOCK_DIR}/watcher.pid}"
WATCHER_HEARTBEAT="${AGENTSTACK_MAIL_WATCHER_HEARTBEAT:-${WATCHER_LOCK_DIR}/heartbeat}"
WATCHER_HEARTBEAT_DIR="$(dirname "$WATCHER_HEARTBEAT")"
WATCH_FIFO=""
WATCH_BACKEND_PID=""
LOCK_ACQUIRED=0

# 通知として割り込ませる下限。low|normal|high|urgent。既定 low = 従来どおり全通。
NOTIFY_MIN_IMPORTANCE="${AGENTSTACK_MAIL_NOTIFY_MIN_IMPORTANCE:-low}"

# importance を順序に写す。未知の値は normal 扱い: ORRERY Mail は importance を
# 自由文字列として受けるので、知らない語を落とすと配送が黙って止まる。
importance_rank() {
    case "$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')" in
        low) printf '0' ;;
        high) printf '2' ;;
        urgent) printf '3' ;;
        *) printf '1' ;;
    esac
}

importance_at_least() {
    [ "$(importance_rank "$1")" -ge "$(importance_rank "$2")" ]
}

# 2026-05-20 SilverEuler 設計の non-destructive 通知パイプライン:
#   - legacy signal は server-owned dirty bit、per-message は配送ごとの通知
#   - notify-state.json で「(agent, msg_id) → 配送結果」を永続キャッシュ
#   - notify-locks/ で短命 lease lock (重複 inject 防止、watcher/daemon dual で必須)
#   - 一時的な失敗は再試行し、確認済みの宛先不在は通知だけを取り下げる
STATE_DIR="${AGENTSTACK_RUNTIME_DIR:-$HOME/.agentstack/runtime}"
STATE_FILE="${STATE_DIR}/notify-state.json"
# (agent, message) ごとの配送結果は重複通知を防ぐために残すが、signal が消えた
# 行まで永久に持つ必要はない。配達済み・宛先不在などで signal が無い行を一定
# 期間後に落とし、件数にも上限を置く（下の state_mark_result が書き込み時に行う）。
# 値を短くしすぎると、同じ message key が再び signal として現れたときに再通知
# し得る。既定は 7 日。上限を超えた分は、signal が無い行だけを古い順に落とす。
NOTIFY_STATE_RETENTION="${AGENTSTACK_NOTIFY_STATE_RETENTION_SECONDS:-604800}"
NOTIFY_STATE_MAX_ENTRIES="${AGENTSTACK_NOTIFY_STATE_MAX_ENTRIES:-20000}"
LEASE_DIR="${STATE_DIR}/notify-locks"
# Linux の inotifywait は新規フォルダに再帰 watch が付く前の作成・rename
# を見落とす。受信者フォルダを残して以降の配送はイベントで拾い、最初の配送の
# 取りこぼしは 2 秒 scan で救済する。macOS（FSEvents）は 30 秒。
# 上書きは AGENTSTACK_MAIL_WATCHER_SCAN_INTERVAL（1 以上の整数秒）。
WATCH_PLATFORM="$(uname -s 2>/dev/null || true)"
case "$WATCH_PLATFORM" in
    Linux) SCAN_INTERVAL_DEFAULT=2 ;;
    *) SCAN_INTERVAL_DEFAULT=30 ;;
esac
SCAN_INTERVAL="${AGENTSTACK_MAIL_WATCHER_SCAN_INTERVAL:-$SCAN_INTERVAL_DEFAULT}"
case "$SCAN_INTERVAL" in
    ''|*[!0-9]*) SCAN_INTERVAL="$SCAN_INTERVAL_DEFAULT" ;;
esac
SCAN_INTERVAL=$((10#$SCAN_INTERVAL))  # "08" は8進数として読まない
if (( SCAN_INTERVAL < 1 )); then
    SCAN_INTERVAL="$SCAN_INTERVAL_DEFAULT"
fi
RETRY_COOLDOWN=30     # 同一 (agent, msg) の再試行間隔（scan 間隔とは別。短い scan でも変えない）
# 2026-05-22 JollyTesla hang 根治: tmux 呼び出しは server stall 時に同期ブロック
# し、単一スレッドの本体ループ全体を凍結させる (本日 game2 で2回 hang)。全 tmux
# 呼び出しを run_to で時間制限し、配送本体は background worker に切り離す。
TMUX_TIMEOUT="${TMUX_TIMEOUT:-5}"   # tmux 1 コールの上限秒
MAX_WORKERS="${MAX_WORKERS:-12}"    # 同時 delivery worker 上限 (server stall 時の暴走防止)
HEADLESS_REPLY_TIMEOUT="${AGENTSTACK_HEADLESS_REPLY_TIMEOUT:-300}"
case "$HEADLESS_REPLY_TIMEOUT" in
    ''|*[!0-9]*) HEADLESS_REPLY_TIMEOUT=300 ;;
esac
if (( HEADLESS_REPLY_TIMEOUT < 1 || HEADLESS_REPLY_TIMEOUT > 300 )); then
    HEADLESS_REPLY_TIMEOUT=300
fi
# A worker retains its lease throughout the bridge wait. The lease must never
# expire first or the periodic scan can start a duplicate bot delivery.
LEASE_TTL=$((HEADLESS_REPLY_TIMEOUT + 30))
PERSISTENT_DELIVER="${AGENTSTACK_PERSISTENT_DELIVER:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/bin/agentstack-persistent-deliver}"
CODEX_APP_RUNTIME_DIR="${AGENTSTACK_CODEX_APP_RUNTIME_DIR:-$STATE_DIR/codex-app}"
GEMINI_INTERACTIVE_HELPER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/gemini_interactive.py"
# 配送と整理で「同じ通知」の判定を共有する。watcher と同じ hooks に置き、
# 部分的なコピーで動かす試験では cwd の hooks/ からも探す。
NOTIFICATION_KEY_HELPER="${AGENTSTACK_NOTIFICATION_KEY_HELPER:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/notification_key.py}"
mkdir -p "$STATE_DIR" "$LEASE_DIR"

log() { echo "[mail-watcher $(date '+%H:%M:%S')] $*"; }

bound_watcher_log() {
    # Keep the full descriptor and ownership checks for actual rotations.
    local logfile="$STATE_DIR/mail-watcher.log" limit=$((5 * 1024 * 1024)) bytes
    [[ -f "$logfile" && ! -L "$logfile" && -O "$logfile" && -s "$logfile" ]] || return 0
    bytes=$(wc -c 2>/dev/null < "$logfile") || return 0
    (( bytes > limit )) || return 0
    python3 - "$logfile" "$limit" <<'PY'
import os
from pathlib import Path
import stat
import sys
path = Path(sys.argv[1])
limit = int(sys.argv[2])
try:
    info = path.lstat()
    output = os.fstat(1)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or (info.st_dev, info.st_ino) != (output.st_dev, output.st_ino)
            or info.st_size <= limit):
        raise SystemExit(0)
    # Keep the open service descriptors on the same inode (copy/truncate).
    with path.open('rb') as source:
        source.seek(-limit, os.SEEK_END)
        recent = source.read(limit)
    backup = path.with_name(path.name + '.1')
    with backup.open('wb') as target:
        os.chmod(backup, 0o600)
        target.write(recent)
    os.ftruncate(1, 0)
    for fd in (1, 2):
        current = os.fstat(fd)
        if (current.st_dev, current.st_ino) == (info.st_dev, info.st_ino):
            os.lseek(fd, 0, os.SEEK_END)
except OSError:
    pass
PY
}

# run_to <secs> <cmd...> : cmd を最大 secs 秒で実行。超過したら TERM→KILL で
# 強制終了し非ゼロを返す。macOS には timeout(1)/gtimeout が無く、watcher は
# bash 3.2 で動くため、background + watchdog で自前実装する。これにより
# tmux のブロックが本体ループへ波及しなくなる。
run_to() {
    local secs="$1"; shift
    "$@" &
    local cmd_pid=$!
    # watchdog: fd を /dev/null へ向ける ($(run_to ...) が watchdog の stdout 保持で
    # ハングしないように)。cmd 側は呼び出し元の stdout を保持し続ける。
    ( sleep "$secs"; kill -TERM "$cmd_pid" 2>/dev/null; sleep 0.3; kill -KILL "$cmd_pid" 2>/dev/null ) >/dev/null 2>&1 &
    local wd_pid=$!
    local rc=0
    wait "$cmd_pid" 2>/dev/null || rc=$?
    kill "$wd_pid" 2>/dev/null || true
    wait "$wd_pid" 2>/dev/null || true
    return "$rc"
}

# 1行目は ok / invalid。Mail server は signal を直接 write_text するので、書きかけ
# （空や途中で切れた JSON）を読むことがある。それを空の metadata として配送すると
# 件名なしの通知を1回送って success にし、signal を消してしまう。invalid なら
# 呼び出し側は何も記録せず signal を残し、次の scan で読み直す。
read_signal_meta() {
    # The key line at the end is computed by notification_key.py, the same
    # module state_mark_result uses to decide whether a state row is spent.
    python3 - "$1" "${NOTIFICATION_KEY_HELPER:-}" <<'PY'
import sys
from pathlib import Path
path, helper = sys.argv[1], sys.argv[2]
for directory in ((Path(helper).parent if helper else None),
                  Path.cwd() / "hooks", Path.cwd() / "bin/lib"):
    if directory is not None and (directory / "notification_key.py").is_file():
        sys.path.insert(0, str(directory))
        break
try:
    from notification_key import notification_key, read_signal
    message, st = read_signal(path)
except Exception:
    # Still print every line the caller reads: a short read would fail under
    # the watcher's set -e and end the whole watcher.
    print("invalid" + "\n" * 9, end="")
    raise SystemExit(0)
print("ok")
print(message.get("id") or "")
print(message.get("from") or "unknown")
# A tab is echoed as four spaces by Claude and one by Codex. Render it
# before pasting so a later scan can compare the exact notification again.
# A line break would shift every field after it.
print(" ".join((message.get("subject") or "(no subject)")[:80].replace("\t", " ").splitlines()))
print(message.get("importance") or "normal")
print(int(st.st_mtime))
# Use the same source-character limit as the server and proxy. Flatten after
# measuring so the visible line-break markers cannot clip a complete body.
body = message.get("body_snippet")
body = body if isinstance(body, str) else ""
body_limit = 2000
# Mail's own note opens the body. The subject stays as sent: Reader and phone
# compare it before they open the full Mail.
note = message.get("peer_note")
print(note + " " if body and isinstance(note, str) and note else "", end="")
print(body[:body_limit].replace("\t", " ").replace("\r", " ").replace("\n", " ⏎ "))
print("1" if message.get("body_truncated") or len(body) > body_limit else "0")
print(f"{st.st_dev}:{st.st_ino}:{st.st_mtime_ns}:{st.st_size}")
print(notification_key(message, st))
PY
}

# The dashboard closes this agent after its present turn: leave new Mail unread.
exit_pending() {
    local mark
    mark=$(run_to "$TMUX_TIMEOUT" tmux show-options -qv -t "=$1:" @orrery-exit 2>/dev/null) || return 1
    [[ "$mark" =~ \|([0-9]+)$ ]] && (( BASH_REMATCH[1] > $(date +%s) ))
}

discard_absent_signal() {
    python3 - "$1" "$2" <<'PY'
import os
import stat
import sys
from pathlib import Path
path = Path(sys.argv[1])
try:
    info = path.lstat()
    identity = f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_size}"
    # A legacy dirty bit may have been refreshed while the worker ran.
    if stat.S_ISREG(info.st_mode) and identity == sys.argv[2]:
        path.unlink()
except FileNotFoundError:
    pass
PY
}

# Return running, stopped or absent for a signal without a tmux session.
# A Codex App binding owns the signal even while its Bridge is down.
codex_app_signal_owner() {
    python3 - "$CODEX_APP_RUNTIME_DIR" "$2" <<'PY'
import json
import os
import socket
import stat
import sys
from pathlib import Path

runtime = Path(sys.argv[1]).expanduser()
agent_name = sys.argv[2]

bindings = runtime / "identity" / "bindings"
matched = False
try:
    for path in bindings.glob("*.json"):
        try:
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if (isinstance(record, dict)
                and record.get("schema_version") == 1
                and record.get("surface") == "codex-app"
                and record.get("program") == "codex-app"
                and record.get("agent_name") == agent_name):
            matched = True
            break
except OSError:
    matched = False

if not matched:
    print("absent")
    raise SystemExit(0)

sock_path = runtime / "bridge.sock"
try:
    info = sock_path.lstat()
    if not stat.S_ISSOCK(info.st_mode):
        print("stopped")
        raise SystemExit(0)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        sock.connect(os.fspath(sock_path))
    print("running")
except OSError:
    print("stopped")
PY
}

state_should_attempt() {
    # One argument starts a recovery scan (first path, then find -print0 on fd 4).
    # A worker can also request an Antigravity FIFO check after identifying the pane.
    AGY_SCAN="${AGY_SCAN:-}" AGY_MIN="${NOTIFY_MIN_IMPORTANCE:-low}" \
    python3 - "$STATE_FILE" "$RETRY_COOLDOWN" "${NOTIFICATION_KEY_HELPER:-}" "$@" <<'PY'
import json, os, re, stat, sys, time
from pathlib import Path

path, seconds, helper, *args = sys.argv[1:]
cooldown = int(seconds)
try:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
except Exception:
    data = {}
message_id = re.compile(r"[1-9][0-9]{0,18}")


def agy_waiting(entry):
    # A later busy observation must not turn an uncertain Enter into a FIFO head.
    return (not entry.get("terminal") and not entry.get("editor_submit_attempted")
            and entry.get("last_result") in ("gemini_not_ready", "gemini_queued"))


def should_attempt(agent, msg_key, signal_file=""):
    entry = data.get(f"{agent}:{msg_key}") or {}
    if entry.get("last_result") == "success" or entry.get("terminal") is True:
        return False
    now = int(time.time())
    delay = 2 if agy_waiting(entry) else cooldown
    if now - int(entry.get("last_attempt_epoch", 0) or 0) < delay:
        return False

    # The oldest notice with a queued Codex paste or a verified draft probes
    # on the normal schedule. Later notices wait while the evidence is current.
    signal = Path(signal_file)
    if not (signal.name == f"{msg_key}.signal" and message_id.fullmatch(msg_key)
            and signal.parent.name == agent and signal.parent.parent.name == "agents"):
        return True
    for previous in data.values():
        if (not isinstance(previous, dict) or previous.get("agent") != agent
                or previous.get("terminal") or previous.get("last_result") == "success"
                or not previous.get("editor_handoff_epoch")):
            continue
        previous_key = previous.get("msg_key")
        if (not isinstance(previous_key, str) or not message_id.fullmatch(previous_key)
                or int(previous_key) >= int(msg_key)):
            continue
        try:
            info = signal.with_name(f"{previous_key}.signal").lstat()
        except OSError:
            continue
        identity = f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_size}"
        if not stat.S_ISREG(info.st_mode):
            continue
        for episode, observed in (
            (previous.get("owned_draft"), previous.get("last_attempt_epoch")),
            (previous.get("codex_paste"), None),
        ):
            if not isinstance(episode, dict) or episode.get("signal") != identity:
                continue
            observed = episode.get("observed", observed)
            ttl = episode.get("observation_ttl", 120)
            if type(observed) is int and type(ttl) is int and 0 <= now - observed <= ttl:
                return False
    return True


if len(args) in (2, 3):
    sys.exit(0 if should_attempt(*args) else 1)

for directory in ((Path(helper).parent if helper else None),
                  Path.cwd() / "hooks", Path.cwd() / "bin/lib"):
    if directory is not None and (directory / "notification_key.py").is_file():
        sys.path.insert(0, str(directory))
        break
from notification_key import notification_key, read_signal


oldest = {}


def older_pending(signal, agent):
    # Compare numeric filenames, including metadata-free Mail. A malformed,
    # filtered, terminal or already consumed notice must not wedge the queue.
    if not message_id.fullmatch(signal.stem) or signal.parent.parent.name != "agents":
        return False
    if signal.parent in oldest:
        return oldest[signal.parent] < int(signal.stem)
    first = float("inf")
    rank = {"low": 0, "high": 2, "urgent": 3}
    minimum = rank.get(os.environ["AGY_MIN"].lower(), 1)
    for other in signal.parent.glob("*.signal"):
        if not message_id.fullmatch(other.stem) or int(other.stem) >= first:
            continue
        try:
            if not stat.S_ISREG(other.lstat().st_mode):
                continue
            message, info = read_signal(other)
        except (OSError, ValueError):
            continue
        if rank.get(str(message.get("importance", "normal")).lower(), 1) < minimum:
            continue
        prior = data.get(f"{agent}:{notification_key(message, info)}") or {}
        if not prior or agy_waiting(prior):
            first = int(other.stem)
    oldest[signal.parent] = first
    return first < int(signal.stem)


if len(args) == 4:
    sys.exit(1 if older_pending(Path(args[2]), args[0]) else 0)


def paths(first):
    yield os.fsencode(first)
    pending = b""
    with os.fdopen(4, "rb") as stream:
        for chunk in iter(lambda: stream.read1(65536), b""):
            *complete, pending = (pending + chunk).split(b"\0")
            yield from complete


# Extra sweeps are only for recipients with an unsent Antigravity notice.
fast = os.environ["AGY_SCAN"] == "1"
recipients = {row.get("agent") for row in data.values() if isinstance(row, dict)
              and agy_waiting(row)} if fast else set()
retry = False
for raw in paths(args[0]):
    signal = Path(os.fsdecode(raw))
    agent = signal.name[:-7] if signal.parent.name == "agents" else signal.parent.name
    try:
        due = False
        if agent and (not fast or agent in recipients) and signal.is_file():
            message, info = read_signal(signal)
            key = notification_key(message, info)
            entry = data.get(f"{agent}:{key}") or {}
            agy = agy_waiting(entry)
            retry |= agy
            if not fast or agy or not entry:
                due = should_attempt(agent, key, signal) and not ((agy or fast) and older_pending(signal, agent))
                # Cached activity can save a worker but never authorizes input.
                if fast and due and agy:
                    status = Path(path).parent / "child-agents" / f"{agent}.agy-status.json"
                    if status.is_file() and not status.is_symlink():
                        try:
                            if json.loads(status.read_bytes()).get("activity") in ("work", "ask"):
                                due = False
                        except (OSError, ValueError, AttributeError):
                            pass
    except Exception:
        # Missing or half-written signals are reconsidered on the next scan.
        due = False
    # Keep the heartbeat even for a skipped file. Never queue its metadata:
    # a worker can replace the signal or update state while the scan is running.
    sys.stdout.buffer.write((raw if due else b"") + b"\0")
    sys.stdout.buffer.flush()

# Coalesce workers without changing the cooldown or scan rate of other harnesses.
if retry:
    Path(path + ".agy-retry").mkdir(mode=0o700, exist_ok=True)
PY
}

state_mark_result() {
    local waiting
    waiting=$(python3 - "$STATE_FILE" "$1" "$2" "$3" "$4" "${5:-}" "${6:-}" "${7:-}" \
        "${SCAN_INTERVAL:-30}" "${RETRY_COOLDOWN:-30}" "${SIGNALS_DIR:-}" \
        "${NOTIFY_STATE_RETENTION:-604800}" "${NOTIFY_STATE_MAX_ENTRIES:-20000}" \
        "${NOTIFICATION_KEY_HELPER:-}" <<'PY'
import fcntl, json, os, sys, time
from pathlib import Path
(path, agent, msg_key, result, source, reason, pane_owner, signal_identity,
 scan, cooldown, signals_dir, retention, maximum, key_helper) = sys.argv[1:]


def positive_int(raw, default):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


retention = positive_int(retention, 7 * 24 * 60 * 60)
maximum = positive_int(maximum, 20000)


def load_key_module(helper):
    candidates = []
    if helper:
        candidates.append(Path(helper).parent)
    candidates.extend((Path.cwd() / "hooks", Path.cwd() / "bin/lib"))
    for directory in candidates:
        try:
            if (directory / "notification_key.py").is_file():
                sys.path.insert(0, str(directory))
                break
        except OSError:
            continue
    import notification_key
    return notification_key


def signal_inventory(root, helper):
    """Return (keys, legacy agents, complete) for the signals on disk.

    A key is the one the watcher would record for that file, computed by the
    shared notification_key module. The bare filename is added too: older
    watchers used it, and keeping a row is always safer than dropping one.
    Any unreadable or unknown file makes ``complete`` false so the caller
    skips pruning instead of guessing that a live notification is gone.
    """
    keys, legacy, complete = set(), set(), True
    try:
        if not root.is_dir():
            return keys, legacy, False
        module = load_key_module(helper)
    except (OSError, ImportError):
        return keys, legacy, False

    def failed(_error):
        nonlocal complete
        complete = False

    try:
        for directory, dirnames, filenames in os.walk(root, onerror=failed, followlinks=False):
            parent = Path(directory)
            # A symlinked directory could hide the signal that this row needs.
            try:
                if any((parent / name).is_symlink() for name in dirnames):
                    complete = False
            except OSError:
                complete = False
            for name in filenames:
                if not name.endswith(".signal"):
                    continue
                if parent.name == "agents":
                    legacy.add(name[:-7])
                elif parent.parent.name == "agents":
                    try:
                        message, info = module.read_signal(parent / name)
                    except FileNotFoundError:
                        # A worker removed it; there is nothing left to protect.
                        continue
                    except Exception:
                        complete = False
                        continue
                    keys.add((parent.name, module.notification_key(message, info)))
                    keys.add((parent.name, name[:-7]))
                else:
                    complete = False
    except OSError:
        complete = False
    return keys, legacy, complete


def prune_state(data, inventory, now):
    """Drop rows whose signal is gone and whose last attempt is old enough.

    ``inventory`` is a snapshot taken before the state lock. Without a signal
    file the watcher cannot deliver that message again, so the row only
    matters for retry cooldown and the dashboard's recent view. Rows whose
    signal still exists are kept even when old: dropping those would let the
    next scan inject the same notification a second time.
    """
    keys, legacy, complete = inventory
    if not complete:
        return data

    def pending(entry):
        name, key = entry.get("agent"), entry.get("msg_key")
        if not isinstance(name, str) or not isinstance(key, str):
            return True
        return name in legacy or (name, key) in keys

    kept = {}
    for key, entry in data.items():
        if not isinstance(entry, dict):
            kept[key] = entry
            continue
        if pending(entry):
            kept[key] = entry
            continue
        attempt = entry.get("last_attempt_epoch")
        if isinstance(attempt, (int, float)) and not isinstance(attempt, bool) and attempt > 0:
            if now - attempt < retention:
                kept[key] = entry
                continue
        # No signal can deliver this row again and the attempt is old (or
        # undated): the row is spent.
    if len(kept) <= maximum:
        return kept

    # The cap is a safety net, not a licence to forget a live signal. Evict
    # the oldest spent rows only; if every row still has a signal, keep them
    # all and let mail health report the oversize instead of dropping state.
    removable = []
    for key, entry in kept.items():
        if key == compound or not isinstance(entry, dict) or pending(entry):
            continue
        removable.append((entry.get("last_attempt_epoch") or 0, key))
    removable.sort()
    for _, key in removable[:len(kept) - maximum]:
        kept.pop(key, None)
    return kept

compound = f"{agent}:{msg_key}"
p = Path(path)
p.parent.mkdir(parents=True, exist_ok=True)
# Read the signal tree before taking the state lock: a slow or failing scan
# must never delay or prevent storing this delivery result. The snapshot is
# only used to protect live rows; a notification created concurrently has a
# different id and cannot match an old row.
inventory = None
if signals_dir:
    try:
        inventory = signal_inventory(Path(signals_dir), key_helper)
    except Exception:
        inventory = None
# 配送 worker を background 化したため複数プロセスが同時に state を read-modify-
# write する。flock で直列化しないと key の lost-update が起きる (success が消え
# て二重 inject)。lock は同一 fd close / プロセス死で自動解放されるので hang し
# ない。
lock = open(str(p) + ".lock", "w")
fcntl.flock(lock, fcntl.LOCK_EX)
try:
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    now = int(time.time())
    entry = data.get(compound, {})
    entry.update({
        "agent": agent,
        "msg_key": msg_key,
        "last_result": result,
        "last_attempt_epoch": now,
        "last_attempt_ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "source": source,
    })
    if result == "success":
        entry["last_success_epoch"] = now
        entry["last_success_ts"] = entry["last_attempt_ts"]
    if result in {"session_not_found", "codex_app_bridge"}:
        entry["terminal"] = True
        # Enter was pressed before the session ended, so the notice may have appeared.
        if result == "session_not_found" and entry.get("editor_submit_attempted"):
            entry["source"] = "watcher-terminal"
    if result == "success" or entry.get("terminal") or not reason:
        entry.pop("editor_blocked_since_epoch", None)
    elif reason in {"submit_failed", "editor_not_empty", "editor_waiting", "input_not_found", "draft_not_confirmed", "enter_not_confirmed", "enter_failed", "prior_delivery_unconfirmed", "notice_will_not_fit"}:
        entry.setdefault("editor_blocked_since_epoch", now)
    if result == "success" or entry.get("terminal"):
        entry.pop("editor_handoff_epoch", None)
        entry.pop("editor_submit_attempted", None)
        entry.pop("codex_paste", None)
    if pane_owner and signal_identity and entry.get("editor_handoff_epoch"):
        episode = entry.get("owned_draft") or {}
        if (episode.get("pane_owner"), episode.get("signal")) != (pane_owner, signal_identity):
            episode = {"pane_owner": pane_owner, "signal": signal_identity, "since": now}
        episode["observation_ttl"] = max(120, 2 * (int(scan) + int(cooldown)))
        entry["owned_draft"] = episode
    else:
        entry.pop("owned_draft", None)
    waiting = None
    if reason:
        count = entry.get("wait_count", 0) + 1
        if count == 3 or (count > 3 and reason != entry.get("wait_reason")):
            waiting = f"attempts={count} reason={reason}"
        entry.update(wait_count=count, wait_reason=reason)
    else:
        entry.pop("wait_count", None)
        entry.pop("wait_reason", None)
    data[compound] = entry
    if inventory is not None:
        try:
            data = prune_state(data, inventory, now)
        except Exception:
            # Pruning is housekeeping; the delivery result above still lands.
            pass
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)  # atomic swap so a reader never sees a half-written file
    if waiting:
        print(waiting)
finally:
    fcntl.flock(lock, fcntl.LOCK_UN)
    lock.close()
PY
    ) || return $?
    if [[ -n "$waiting" ]]; then log "  Waiting: agent=$1 message=$2 $waiting"; fi
}

acquire_delivery_lease() {
    local agent="$1"
    local msg_key="$2"
    local lease_path="${LEASE_DIR}/${agent}-${msg_key}.lock"
    python3 - "$lease_path" "$LEASE_TTL" <<'PY'
import fcntl
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import sys
import time

lease = Path(sys.argv[1])
ttl = int(sys.argv[2])
now = int(time.time())
owner = f"{os.getpid()}-{secrets.token_hex(16)}"
# Fixed buckets keep guard inodes stable while bounding their count.
guard_path = lease.parent / ("bucket-" + hashlib.sha256(lease.name.encode()).hexdigest()[:2] + ".guard")
guard = open(guard_path, "a+", encoding="utf-8")
os.chmod(guard_path, 0o600)
fcntl.flock(guard, fcntl.LOCK_EX)
try:
    if lease.exists():
        try:
            timestamp = int((lease / "ts").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            timestamp = 0
        if now - timestamp <= ttl:
            raise SystemExit(1)
        shutil.rmtree(lease)
    lease.mkdir(mode=0o700)
    (lease / "ts").write_text(f"{now}\n", encoding="utf-8")
    (lease / "owner").write_text(f"{owner}\n", encoding="utf-8")
    os.chmod(lease / "ts", 0o600)
    os.chmod(lease / "owner", 0o600)
finally:
    fcntl.flock(guard, fcntl.LOCK_UN)
    guard.close()
print(owner)
PY
}

release_delivery_lease() {
    local lease_path="${LEASE_DIR}/$1-$2.lock"
    local owner="$3"
    python3 - "$lease_path" "$owner" <<'PY'
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import sys

lease = Path(sys.argv[1])
owner = sys.argv[2]
guard_path = lease.parent / ("bucket-" + hashlib.sha256(lease.name.encode()).hexdigest()[:2] + ".guard")
guard = open(guard_path, "a+", encoding="utf-8")
os.chmod(guard_path, 0o600)
fcntl.flock(guard, fcntl.LOCK_EX)
try:
    try:
        current = (lease / "owner").read_text(encoding="utf-8").strip()
    except OSError:
        current = ""
    if current == owner and lease.is_dir():
        shutil.rmtree(lease)
finally:
    fcntl.flock(guard, fcntl.LOCK_UN)
    guard.close()
PY
}

is_pid_running() {
    local pid="${1:-}"
    [[ -n "$pid" && "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null
}

# stat(1) の所有者 UID の取り方は GNU (Linux/WSL, BusyBox も含む) の `-c` と
# BSD (macOS) の `-f` で違う。GNU の `-f` は「ファイルシステム情報」を意味し、
# 未知の directive (%u) でも先にファイルシステム情報を stdout へ出してから
# 失敗する。`-f` を先に試すと、2>/dev/null で消えるのは stderr だけなので、
# その出力が後続の `-c` の結果に混ざり、UID の比較が常に不一致になる
# （2026-10-05 WSL・GNU coreutils 9.4 実機で確認、ext4）。`-c` を先に試す:
# GNU/BusyBox ではそのまま正しい UID を返し、BSD では「unknown option」を
# stderr にだけ出して stdout は空のまま失敗するので、`-f` へ安全に落ちる。
lock_owner_uid() {
    # $2 = L: symlink を辿った先の所有者（既定は path 自体。symlink なら link の持ち主）
    if [[ "${2:-}" == L ]]; then
        stat -L -c '%u' "$1" 2>/dev/null || stat -L -f '%u' "$1" 2>/dev/null || true
    else
        stat -c '%u' "$1" 2>/dev/null || stat -f '%u' "$1" 2>/dev/null || true
    fi
}

write_heartbeat() {
    if [[ ! -d "$WATCHER_HEARTBEAT_DIR" ]]; then
        mkdir -p "$WATCHER_HEARTBEAT_DIR"
    fi
    : > "$WATCHER_HEARTBEAT"
}

# True only for a path that exists and, itself or (for a symlink) through its
# target, belongs to a different UID. A path that does not exist yet is not
# foreign: we are about to create it.
path_is_foreign() {
    local target="$1" owner me
    [[ -e "$target" || -L "$target" ]] || return 1
    me="$(id -u)"
    owner="$(lock_owner_uid "$target")"
    [[ -n "$owner" && "$owner" != "$me" ]] && return 0
    owner="$(lock_owner_uid "$target" L)"
    [[ -n "$owner" && "$owner" != "$me" ]]
}

# A pid counts as "an old watcher of mine" only if it is alive, is this user's
# own process, and its command line is this script. A pidfile left behind by a
# dead watcher can name a pid since reused by something unrelated; treating
# that as a live watcher would refuse to start and tell the user to kill it.
is_own_watcher_process() {
    local pid="${1:-}" cmd uid
    is_pid_running "$pid" || return 1
    cmd="$(ps -p "$pid" -o command= 2>/dev/null || true)"
    [[ "$cmd" == *watch_agent_mail_signals.sh* ]] || return 1
    uid="$(ps -p "$pid" -o uid= 2>/dev/null | tr -d '[:space:]' || true)"
    [[ -n "$uid" && "$uid" == "$(id -u)" ]]
}

# The legacy, pre-2026-10-05 default: shared by every account on the Mac. Only
# ever consulted to avoid starting a second watcher while one from before the
# per-user default still runs there (see the LEGACY block in acquire_lock).
LEGACY_WATCHER_LOCK_DIR="/tmp/orrery-mail-watcher.lock"

acquire_lock() {
    local existing_pid=""

    # The default lock is per-user (under $HOME), so the only way any of
    # these three paths can belong to someone else is an explicit override
    # (AGENTSTACK_MAIL_WATCHER_LOCK_DIR / _PIDFILE / _HEARTBEAT) that still
    # points at another account's path (e.g. the pre-2026-10-05 shared /tmp
    # default, carried over by hand). Taking such a path over either fails
    # forever with "Permission denied" (the 2026-10-05 bug: "Stale watcher
    # lock detected" retried every 5s and never started) or, worse, could
    # succeed and corrupt or kill someone else's watcher. There is no safe
    # fallback here either: a dashboard or agent-start started with the same
    # override would keep reading the overridden path, not whatever this
    # process quietly switched to, and would report the watcher as down while
    # it was actually running elsewhere. So: touch nothing, say which path and
    # whose it is, and stop.
    local culprit owner_uid
    for culprit in "$WATCHER_LOCK_DIR" "$(dirname "$WATCHER_PIDFILE")" "$WATCHER_HEARTBEAT_DIR" \
        "$WATCHER_PIDFILE" "$WATCHER_HEARTBEAT"; do
        if path_is_foreign "$culprit"; then
            owner_uid="$(lock_owner_uid "$culprit")"
            [[ -n "$owner_uid" && "$owner_uid" != "$(id -u)" ]] || owner_uid="$(lock_owner_uid "$culprit" L)"
            log "${culprit} belongs to another user (uid ${owner_uid}); not writing there. Remove the override (AGENTSTACK_MAIL_WATCHER_LOCK_DIR / _PIDFILE / _HEARTBEAT) or point it at a path only this user can write, then run this again."
            exit 1
        fi
    done

    # A watcher started before 2026-10-05 (or by hand per this file's own
    # Usage comment, which install.sh's service restart cannot stop) may still
    # be running on the old shared default. Since it is a different directory
    # now, acquiring our own lock would not catch it, and both would deliver
    # the same mail. Defer to it rather than risk a second instance.
    if [[ "$WATCHER_LOCK_DIR" == "$DEFAULT_WATCHER_LOCK_DIR" && "$LEGACY_WATCHER_LOCK_DIR" != "$WATCHER_LOCK_DIR" ]] \
        && [[ -f "${LEGACY_WATCHER_LOCK_DIR}/watcher.pid" ]] \
        && ! path_is_foreign "$LEGACY_WATCHER_LOCK_DIR"; then
        local legacy_pid
        legacy_pid="$(<"${LEGACY_WATCHER_LOCK_DIR}/watcher.pid")"
        if is_own_watcher_process "$legacy_pid"; then
            log "A watcher from before 2026-10-05 is still running on the old shared lock (${LEGACY_WATCHER_LOCK_DIR}, PID ${legacy_pid}); not starting a second one. Stop it (kill ${legacy_pid}, or its tmux/background job) and run this again."
            exit 1
        fi
    fi

    if mkdir "$WATCHER_LOCK_DIR" 2>/dev/null; then
        mkdir -p "$(dirname "$WATCHER_PIDFILE")"
        printf '%s\n' "$$" > "$WATCHER_PIDFILE"
        LOCK_ACQUIRED=1
        write_heartbeat
        return 0
    fi

    # The dir already exists and (checked above) is ours.
    if [[ -f "$WATCHER_PIDFILE" ]]; then
        existing_pid=$(<"$WATCHER_PIDFILE")
    fi

    if is_pid_running "$existing_pid"; then
        log "Watcher already running (PID ${existing_pid}); exiting duplicate instance"
        exit 0
    fi

    log "Stale watcher lock detected; taking ownership"
    # A watcher that died without running its EXIT trap leaves the heartbeat
    # (and possibly the pidfile) inside the lock dir. `rmdir` refuses a
    # non-empty dir, the following `mkdir` then fails, and under `set -e` the
    # process exits 1 - which the service manager restarts every few seconds,
    # forever. Clear the whole dir so takeover cannot wedge on leftovers.
    rm -f "$WATCHER_PIDFILE" "$WATCHER_HEARTBEAT"
    rm -rf "$WATCHER_LOCK_DIR"
    mkdir "$WATCHER_LOCK_DIR"
    mkdir -p "$(dirname "$WATCHER_PIDFILE")"
    printf '%s\n' "$$" > "$WATCHER_PIDFILE"
    LOCK_ACQUIRED=1
    write_heartbeat
}

cleanup() {
    if is_pid_running "$WATCH_BACKEND_PID"; then
        kill "$WATCH_BACKEND_PID" 2>/dev/null || true
        kill -KILL "$WATCH_BACKEND_PID" 2>/dev/null || true
    fi
    if [[ -n "$WATCH_FIFO" && -p "$WATCH_FIFO" ]]; then
        rm -f "$WATCH_FIFO"
    fi
    if [[ "$LOCK_ACQUIRED" -eq 1 ]]; then
        rm -f "$WATCHER_PIDFILE" "$WATCHER_HEARTBEAT"
        rmdir "$WATCHER_LOCK_DIR" 2>/dev/null || true
    fi
}
trap cleanup EXIT
trap 'exit 0' INT TERM

# Ensure signals directory exists.  The watcher may be the first writer after a
# login whose inherited umask is group-writable, so create only what is missing
# under a private umask; never chmod a directory someone else already made.
if [[ ! -d "$SIGNALS_DIR" ]]; then
  (umask 077 && mkdir -p "$SIGNALS_DIR")
fi
acquire_lock

handle_signal_file() {
    local signal_file="$1"
    local agent_name parent_dir per_msg_file=0

    if [[ -z "$signal_file" || ! -f "$signal_file" ]]; then
        return
    fi

    # Per-message layout: agents/{agent_name}/{msg_id}.signal
    # Legacy layout:      agents/{agent_name}.signal
    parent_dir="${signal_file%/*}"
    parent_dir="${parent_dir##*/}"
    if [[ "$parent_dir" == "agents" ]]; then
        agent_name="${signal_file##*/}"
        agent_name="${agent_name%.signal}"
    else
        agent_name="$parent_dir"
        per_msg_file=1
    fi

    if [[ -z "$agent_name" ]]; then
        return
    fi

    # Retry state and leases distinguish delivery from a transient failure.
    # 重複処理防止は state_should_attempt + acquire_delivery_lease で行う。
    # bash 3.2 (macOS system) 互換: mapfile を使わず逐次 read する。
    local meta_status msg_id from subject importance body_snippet body_truncated msg_key signal_identity derived_key
    {
        IFS= read -r meta_status
        IFS= read -r msg_id
        IFS= read -r from
        IFS= read -r subject
        IFS= read -r importance
        IFS= read -r _
        IFS= read -r body_snippet
        IFS= read -r body_truncated
        IFS= read -r signal_identity || signal_identity=""
        IFS= read -r derived_key || derived_key=""
    } < <(read_signal_meta "$signal_file")
    if [[ "${meta_status:-}" != "ok" ]]; then
        # 書きかけか壊れた signal。記録も削除もせず、次の scan に回す。
        return 0
    fi
    msg_id="${msg_id:-}"
    from="${from:-unknown}"
    subject="${subject:-(no subject)}"
    importance="${importance:-normal}"
    body_snippet="${body_snippet:-}"
    body_truncated="${body_truncated:-0}"
    # The reader computes this with the same module the pruning pass uses.
    # Falling back to the id keeps fixtures that stub nine lines working.
    msg_key="${derived_key:-$msg_id}"

    # `set -e` 下で `|| return` だと return が直前の exit code を継承して
    # 関数が non-zero で抜け、呼び出し元の while ループが止まる。
    # 早期スキップは `return 0` を明示してスクリプト継続を保証する。
    state_should_attempt "$agent_name" "$msg_key" "$signal_file" || return 0

    # 割り込みの閾値。既定は low = 従来どおり全部通す。
    #
    # 通知は相手の入力欄に直接タイプされるので、人間が親と会話している最中に子の
    # 進捗報告が挟まる。「子を何体も抱えている親」ほど会話が細切れになる、という
    # 報告がテスターから届いた。ここで落としても**メールは消えない**: signal を
    # 消費しないまま state に記録するだけなので、次に fetch_inbox を呼べば普通に
    # 読める。奪うのは割り込む権利であって、届く権利ではない。
    if ! importance_at_least "$importance" "$NOTIFY_MIN_IMPORTANCE"; then
        state_mark_result "$agent_name" "$msg_key" "below_min_importance" "watcher"
        return 0
    fi

    # 配送 (tmux 操作) は background worker に切り離す。tmux が server stall で
    # ブロックしても本体ループは即座に次の signal へ進めるため、健全な pane への
    # 配送が止まらない (= hang しない)。worker は run_to で各 tmux 呼び出しを時間
    # 制限し、state 記録 + lease 解放 + signal 削除まで自己完結する。
    # server stall 時の worker 暴走を防ぐため同時数を MAX_WORKERS で制限する。
    # headless worker は返信 deadline まで生きるため、この待ちは
    # HEADLESS_REPLY_TIMEOUT 近くになり得る。待ち時間で lease の有効期間を消費
    # しないよう、空き枠を得てから lease を取得する。
    local waited_for_worker=0
    while [ "$(jobs -p 2>/dev/null | wc -l | tr -d ' ')" -ge "$MAX_WORKERS" ]; do
        waited_for_worker=1
        sleep 0.1
    done
    if (( waited_for_worker )); then
        state_should_attempt "$agent_name" "$msg_key" "$signal_file" || return 0
    fi
    local lease_owner
    lease_owner=$(acquire_delivery_lease "$agent_name" "$msg_key") || return 0
    # 直前の確認から lease 取得までの間に、前の worker が success を書いて lease を
    # 手放していることがある。その lease を取ると同じ msg の worker がもう1つ走るので、
    # 取った後にもう一度確かめ、不要なら自分の lease を返して終える。
    if ! state_should_attempt "$agent_name" "$msg_key" "$signal_file"; then
        release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
        return 0
    fi

    log "Signal: ${agent_name} ← ${from} [${importance}]: ${subject}"

    deliver_worker "$signal_file" "$agent_name" "$msg_key" "$from" "$subject" "$importance" "$per_msg_file" "$body_snippet" "$body_truncated" "$lease_owner" "$signal_identity" &
}

# deliver_worker: 1 signal の配送を完結させる background ジョブ。すべての tmux
# 呼び出しを run_to で時間制限するため、ここがブロックしても本体ループには波及
# しない。
#
# tmux session 名 = エージェント名の規約に従い exact match のみ。過去にあった
# 「ペイン text に agent_name が含まれていれば fallback resolve」は、別エージェン
# トのペインに偶然名前が現れた場合に誤配する構造的バグの元 (2026-05-20
# BoldLeeuwenhoek の古い signal が SwiftFaraday へ誤配)。session 不在は誤配より
# 安全な skip として扱う。
deliver_worker() {
    local signal_file="$1" agent_name="$2" msg_key="$3"
    local from="$4" subject="$5" importance="$6" per_msg_file="$7"
    local body_snippet="${8:-}" body_truncated="${9:-0}"
    local lease_owner="${10:-}"
    local signal_identity="${11:-}"
    local session_name="$agent_name"

    # A persistent headless profile has no REPL pane to inject. Its wrapper
    # publishes a mode-0600 runtime manifest and execs a bridge that owns the
    # referenced Unix socket. The delivery helper returns success only after
    # that bridge confirms notification -> bot handoff -> Mail reply. Once a
    # headless manifest claims this identity, failure is retained for retry;
    # falling through to tmux could wake an unrelated same-name pane.
    local headless_rc=10
    if [[ -x "$PERSISTENT_DELIVER" ]]; then
        if "$PERSISTENT_DELIVER" \
            --runtime-dir "$STATE_DIR" \
            --agent-name "$agent_name" \
            --signal-file "$signal_file" \
            --timeout "$HEADLESS_REPLY_TIMEOUT"; then
            state_mark_result "$agent_name" "$msg_key" "success" "persistent-headless-replied"
            release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
            log "  Delivered without a terminal for '$agent_name'"
            if (( per_msg_file == 1 )); then
                rm -f "$signal_file" 2>/dev/null || true
            fi
            return 0
        else
            headless_rc=$?
        fi
    elif [[ -e "$STATE_DIR/persistent/${agent_name}.json" || -L "$STATE_DIR/persistent/${agent_name}.json" ]]; then
        # A manifest without its helper cannot be classified safely.
        headless_rc=20
    fi

    # Exit 10 allows the ordinary tmux checks, including for interactive persistent agents.
    if [[ "$headless_rc" -ne 10 ]]; then
        state_mark_result "$agent_name" "$msg_key" "headless_reply_failed" "persistent-headless" "headless_reply_failed"
        release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
        return 0
    fi

    # The submission protocol uses the exact session and process even if the
    # pane later moves.
    local pane_identity="" server_pid session_id observed_session session_created pane_id
    local mail_disabled="" gemini_interactive="" gemini_identity="" last_lines="" rc=0
    local preflight="" gemini_flag="" batched=false
    if declare -F ags_legacy_tmux_available >/dev/null && ags_legacy_tmux_available; then
        batched=true
        # One adapter process admits these read-only observations together.
        # submit-input rechecks the session flag and admits each input effect.
        preflight=$(run_to "$TMUX_TIMEOUT" tmux mail-preflight "$session_name" 2>/dev/null) || preflight=""
        if [[ "$preflight" == disabled ]]; then
            release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
            return 0
        fi
        if [[ -n "$preflight" ]]; then
            IFS='|' read -r rc gemini_flag pane_identity <<< "${preflight%%$'\n'*}"
            if [[ "$preflight" == *$'\n'* ]]; then last_lines="${preflight#*$'\n'}"; fi
            if [[ "$gemini_flag" == 1 ]]; then gemini_interactive="AGENTSTACK_GEMINI_INTERACTIVE=1"; fi
        fi
    else
        # Partial installations still use the existing tmux adapter fallback.
        mail_disabled=$(run_to "$TMUX_TIMEOUT" tmux show-environment -t "=$session_name" AGENTSTACK_MAIL_DISABLED 2>/dev/null) || mail_disabled=""
        if [[ "$mail_disabled" == "AGENTSTACK_MAIL_DISABLED=1" ]]; then
            release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
            return 0
        fi
        pane_identity=$(run_to "$TMUX_TIMEOUT" tmux display-message -p -t "=$session_name:" \
            '#{pid}|#{session_id}|#{session_name}|#{session_created}|#{pane_id}|#{pane_pid}' 2>/dev/null) || pane_identity=""
    fi
    IFS='|' read -r server_pid session_id observed_session session_created pane_id _ <<< "$pane_identity"
    if [[ "$observed_session" != "$session_name" || ! "$pane_id" =~ ^%[0-9]+$ ]]; then
        # An exact pane lookup proves presence. Only inventory when that
        # lookup could not distinguish absence from a temporary failure.
        local sessions
        if ! sessions=$(run_to "$TMUX_TIMEOUT" tmux list-sessions -F '#{session_name}' 2>/dev/null); then
            state_mark_result "$agent_name" "$msg_key" "session_lookup_failed" "watcher" "session_lookup_failed"
        elif ! grep -Fxq -- "$session_name" <<< "$sessions"; then
            local codex_app_state="absent"
            codex_app_state=$(codex_app_signal_owner "$signal_file" "$agent_name") || codex_app_state="absent"
            if [[ "$codex_app_state" == "running" ]]; then
                state_mark_result "$agent_name" "$msg_key" "codex_app_bridge" "watcher"
                log "  Left signal for Codex App Bridge: '$agent_name'"
            elif [[ "$codex_app_state" == "stopped" ]]; then
                state_mark_result "$agent_name" "$msg_key" "codex_app_bridge_stopped" "watcher" "codex_app_bridge_stopped"
                log "  Codex App Bridge is not running for '$agent_name'; keeping signal"
            else
                discard_absent_signal "$signal_file" "$signal_identity"
                state_mark_result "$agent_name" "$msg_key" "session_not_found" "watcher"
            fi
        else
            state_mark_result "$agent_name" "$msg_key" "inject_failed" "watcher" "pane_not_found"
        fi
        release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
        return 0
    fi

    if [[ "$batched" == false ]]; then
        gemini_interactive=$(run_to "$TMUX_TIMEOUT" tmux show-environment -t "=$session_name" AGENTSTACK_GEMINI_INTERACTIVE 2>/dev/null) || gemini_interactive=""
    fi
    if [[ "$gemini_interactive" == "AGENTSTACK_GEMINI_INTERACTIVE=1" ]]; then
        gemini_identity="$observed_session|$session_id|$session_created|$server_pid"
        if ! state_should_attempt "$agent_name" "$msg_key" "$signal_file" agy; then
            state_mark_result "$agent_name" "$msg_key" "gemini_queued" "watcher"
            mkdir "$STATE_FILE.agy-retry" 2>/dev/null || :
            release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
            return 0
        fi
        if ! AGENTSTACK_RUNTIME_DIR="$STATE_DIR" run_to "$TMUX_TIMEOUT" \
            "${AGENTSTACK_PYTHON:-python3}" "$GEMINI_INTERACTIVE_HELPER" wake-ready "$agent_name" "$gemini_identity"; then
            state_mark_result "$agent_name" "$msg_key" "gemini_not_ready" "watcher"
            mkdir "$STATE_FILE.agy-retry" 2>/dev/null || :
            release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
            return 0
        fi
    fi

    # Leave editor readiness and busy handling to the submission protocol.
    if [[ "$batched" == false ]]; then
        last_lines=$(run_to "$TMUX_TIMEOUT" tmux capture-pane -t "$pane_id" -p -S -5 2>/dev/null) || rc=$?
    fi
    if [ "$rc" -ne 0 ]; then
        # capture が時間内に返らない = server stall。inject せず後で再試行。
        state_mark_result "$agent_name" "$msg_key" "capture_timeout" "watcher" "capture_timeout"
        release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
        return 0
    fi
    local shell_prompt='[$%][[:blank:]]*$'
    if grep -qE "$shell_prompt" <<< "$last_lines"; then
        # Transcript lines can end in $ or %. An exact foreground executable
        # identifies a known editor. Wrappers can report node, Python or even
        # a shell, so check the editor markers and the actual cursor row.
        local pane_metadata foreground_command cursor_row cursor_lines cursor_line cursor_tail
        pane_metadata=$(run_to "$TMUX_TIMEOUT" tmux display-message -p -t "$pane_id" \
            '#{pane_current_command}|#{cursor_y}' 2>/dev/null) || pane_metadata=""
        IFS='|' read -r foreground_command cursor_row <<< "$pane_metadata"
        case "${foreground_command##*/}" in
            agy|gemini|dsh|hermes|claude|codex) ;;
            *)
                local bare_shell=true
                if [[ "$cursor_row" =~ ^[0-9]+$ ]] &&
                   cursor_lines=$(run_to "$TMUX_TIMEOUT" tmux capture-pane -t "$pane_id" \
                       -p -S "$cursor_row" 2>/dev/null); then
                    cursor_line="${cursor_lines%%$'\n'*}"
                    cursor_tail="${cursor_lines#*$'\n'}"
                    # The active shell prompt overrides stale scrollback.
                    # A mode footer without a model only counts below a
                    # framed Antigravity prompt, never by itself.
                    local agy_footer='^[[:blank:]]*((\? for shortcuts|esc to cancel)[[:blank:]]{2,})?(auto|plan|accept[- ]edits)([[:blank:]]+·[[:blank:]]+.+)?[[:blank:]]*$'
                    local agy_prompt='^[[:blank:]]*>([[:blank:]]|$)'
                    if [[ ! "$cursor_line" =~ $shell_prompt ]] &&
                       { grep -qE '(❯|Claude|claude|ctx:|Sonnet|Opus|Haiku|›|»|Gemini|Antigravity|⌘|☤)' <<< "$last_lines" ||
                         { [[ "$cursor_line" =~ $agy_prompt ]] &&
                           grep -qE '^[[:blank:]]*[╭╰]?[─━]{8,}[╮╯]?[[:blank:]]*$' <<< "${cursor_tail%%$'\n'*}" &&
                           grep -iqE "$agy_footer" <<< "$cursor_tail"; }; }; then
                        bare_shell=false
                    fi
                fi
                if [[ "$bare_shell" == true ]]; then
                    state_mark_result "$agent_name" "$msg_key" "bare_shell" "watcher" "bare_shell"
                    release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
                    return 0
                fi
                ;;
        esac
    fi

    local prompt notice_id=""
    # The message id lets the Reader fetch the full Mail body. It sits before
    # "from" so every body shape (complete, preview, fetch) keeps it.
    if [[ "$msg_key" =~ ^[1-9][0-9]*$ ]]; then
        notice_id=" #${msg_key}"
    fi
    if [[ -n "$body_snippet" && "$body_truncated" == "0" ]]; then
        prompt="ORRERY Mail notification: message${notice_id} from ${from} [${importance}]: ${subject}. Body (complete; no inbox fetch needed): ${body_snippet}"
        # Text at the caret, such as @name, can open a completion that takes
        # Enter and rewrites the Mail. A space ends it. A last backslash makes
        # Enter a line break, even when the CLI drops the spaces after it.
        if [[ "${body_snippet%"${body_snippet##*[![:space:]]}"}" == *\\ ]]; then prompt+=" ⏎"; else prompt+=" "; fi
    elif [[ -n "$body_snippet" ]]; then
        prompt="ORRERY Mail notification: message${notice_id} from ${from} [${importance}]: ${subject}. Body preview: ${body_snippet} ... Call the ORRERY Mail fetch_inbox tool to read the rest."
    else
        prompt="ORRERY Mail notification: message${notice_id} from ${from} [${importance}]: ${subject}. Please call the ORRERY Mail fetch_inbox tool to read it."
    fi
    if [[ "$(run_to "$TMUX_TIMEOUT" tmux show-options -qv -t "=$session_name:" @orrery-resumed 2>/dev/null)" == 1 ]]; then
        prompt+=" [ORRERY: you were closed and resumed. Your file reservations have ended; reserve files again before you edit.]"
    fi

    # 本文は bracketed paste で渡す。send-keys -l は 1 文字ずつの打鍵として届くため、
    # 受け側の読み取りが遅れる（機械の飽和など）と本文と C-m が同じ読み取りに入り、
    # C-m が貼り付けの一部として扱われて submit されない。本文が入力欄に残り、
    # 人が Enter を押すまで止まる。2026-09-27 に Codex と Claude Code の両方で、
    # REPL を SIGSTOP した間に送って再現し、paste-buffer -p なら submit されることを確認。
    # run_to は背景実行で stdin が /dev/null になるので、本文はファイル経由で渡す。
    # The session may have been replaced during capture. On the partial
    # install path, recheck the flag here before invoking the existing helper.
    if [[ "$batched" == false ]]; then
        mail_disabled=$(run_to "$TMUX_TIMEOUT" tmux show-environment -t "=$session_name" AGENTSTACK_MAIL_DISABLED 2>/dev/null) || mail_disabled=""
        if [[ "$mail_disabled" == "AGENTSTACK_MAIL_DISABLED=1" ]] || exit_pending "$session_name"; then
            release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
            return 0
        fi
    fi
    if [[ -n "$gemini_identity" && "$gemini_identity" != "$(run_to "$TMUX_TIMEOUT" tmux display-message -t "=$session_name:" -p \
        '#{session_name}|#{session_id}|#{session_created}|#{pid}' 2>/dev/null)" ]]; then
        release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
        return 0
    fi
    local paste_file submit_rc=0 diagnostic_file submit_reason="" pane_owner=""
    local diagnostic attempt paste_stage=not_reached submit_stage=not_reached confirm_stage=not_reached
    paste_file=$(mktemp "${TMPDIR:-/tmp}/agentstack-notify.XXXXXX") || paste_file=""
    if [[ -z "$paste_file" ]] || ! printf '%s' "$prompt" > "$paste_file"; then
        [[ -n "$paste_file" ]] && rm -f "$paste_file"
        state_mark_result "$agent_name" "$msg_key" "inject_failed" "watcher" "input_file_unavailable"
        release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
        return 0
    fi
    # The helper shares the pane lock with Cockpit and checks the visible
    # input before Enter. A refused or unknown send leaves the signal pending.
    # A terminated wrapper can leave a child holding stderr open. A file
    # captures its diagnostic without making the watcher wait for pipe EOF.
    local retry waiting_for_echo=false timeout=$((TMUX_TIMEOUT + 2))
    local -a submit_args
    submit_args=(submit-input "$pane_id" "$paste_file" --mail-target "$pane_identity")
    if [[ -n "$signal_identity" ]]; then
        submit_args+=(--notice "$signal_file" "$signal_identity" "$agent_name:$msg_key")
        timeout=$((TMUX_TIMEOUT + 9))
    fi
    # Keep the same delivery lease during the short retries. They may resume
    # a matching draft but must never paste again, even if the editor is empty.
    for (( retry=0; retry<=3; retry++ )); do
        # Capture or a delayed draft can outlive the earlier idle observation.
        if [[ -n "$gemini_identity" ]] && ! AGENTSTACK_RUNTIME_DIR="$STATE_DIR" run_to "$TMUX_TIMEOUT" \
            "${AGENTSTACK_PYTHON:-python3}" "$GEMINI_INTERACTIVE_HELPER" wake-ready "$agent_name" "$gemini_identity"; then
            # Preserve the submission evidence if a paste was already attempted.
            if (( retry > 0 )); then break; fi
            rm -f "$paste_file"
            state_mark_result "$agent_name" "$msg_key" "gemini_not_ready" "watcher"
            mkdir "$STATE_FILE.agy-retry" 2>/dev/null || :
            release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
            return 0
        fi
        submit_rc=0 submit_reason="" pane_owner=""
        paste_stage=not_reached submit_stage=not_reached confirm_stage=not_reached
        diagnostic_file=$(mktemp "${TMPDIR:-/tmp}/agentstack-notify-reason.XXXXXX") || diagnostic_file=""
        AGENTSTACK_RUNTIME_DIR="$STATE_DIR" run_to "$timeout" tmux "${submit_args[@]}" \
            2>"${diagnostic_file:-/dev/null}" || submit_rc=$?
        attempt="${diagnostic_file##*.}"
        if [[ -n "$diagnostic_file" ]]; then
            while IFS= read -r diagnostic; do
                case "$diagnostic" in
                    owned_draft:*) pane_owner="$diagnostic" ;;
                    submission:paste:attempted|submission:paste:written|submission:paste:failed|submission:paste:already_present)
                        paste_stage="${diagnostic#submission:paste:}" ;;
                    submission:submit:C-m:attempted|submission:submit:C-m:sent|submission:submit:C-m:failed|submission:submit:Tab:attempted|submission:submit:Tab:sent|submission:submit:Tab:failed)
                        submit_stage="${diagnostic#submission:submit:}" ;;
                    submission:confirm:checking|submission:confirm:empty_stable|submission:confirm:empty_unconfirmed|submission:confirm:occupied|submission:confirm:unavailable|submission:confirm:accepted|submission:confirm:read)
                        confirm_stage="${diagnostic#submission:confirm:}" ;;
                    *) [[ -n "$submit_reason" ]] || submit_reason="$diagnostic" ;;
                esac
            done < "$diagnostic_file"
            rm -f "$diagnostic_file"
        else
            paste_stage=unavailable submit_stage=unavailable confirm_stage=unavailable
        fi
        if (( submit_rc == 3 )) && [[ "$submit_reason" == "mail_disabled" ]]; then
            rm -f "$paste_file"
            release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
            return 0
        fi
        local result="success"
        if (( submit_rc != 0 )); then
            result="submit_failed"
            if (( submit_rc == 3 )); then result="submit_deferred"; fi
            case "$submit_reason" in
                input_not_found|pane_locked|pane_changed|editor_not_empty|editor_waiting|editor_changed|editor_compacting|paste_unavailable|load_buffer_failed|paste_failed|draft_not_confirmed|enter_failed|enter_not_confirmed|prior_delivery_unconfirmed|terminal_unavailable|submission_deadline|completion_mismatch|completion_unverified|notice_will_not_fit|notice_layout_changed) ;;
                *) submit_reason="$result" ;;
            esac
        else
            submit_reason="success"
        fi
        local submission="Submission: agent=$agent_name message=$msg_key attempt=${attempt:-unavailable}"
        log "  $submission stage=paste result=$paste_stage" || true
        log "  $submission stage=submit result=$submit_stage" || true
        log "  $submission stage=confirm result=$confirm_stage reason=$submit_reason" || true
        if (( submit_rc == 0 || retry == 3 )) || [[ -z "$signal_identity" ]]; then break; fi
        if [[ "$paste_stage" == written && "$submit_stage" == not_reached && "$submit_reason" == draft_not_confirmed ]]; then
            waiting_for_echo=true
        elif [[ "$submit_stage" != not_reached ]]; then
            waiting_for_echo=false
        fi
        case "$submit_reason" in
            draft_not_confirmed|editor_compacting)
                [[ "$waiting_for_echo" == true || "$pane_owner" =~ ^owned_draft:[1-9][0-9]*:[1-9][0-9]*$ ]] || break
                ;;
            enter_not_confirmed|enter_failed)
                [[ "$submit_stage" != not_reached ]] || break
                ;;
            prior_delivery_unconfirmed)
                [[ "$waiting_for_echo" == true ]] || break
                ;;
            editor_not_empty|editor_waiting|input_not_found|pane_locked)
                (( retry > 0 )) || break
                ;;
            *) break ;;
        esac
        if (( retry == 0 )); then
            submit_args+=(--retry-pending)
            timeout="$TMUX_TIMEOUT"
        fi
        sleep 0.5
    done
    rm -f "$paste_file"
    if (( submit_rc != 0 )); then
        if [[ ! "$pane_owner" =~ ^owned_draft:[1-9][0-9]*:[1-9][0-9]*$ ]]; then pane_owner=""; fi
        state_mark_result "$agent_name" "$msg_key" "$result" "watcher" "$submit_reason" "${pane_owner#owned_draft:}" "$signal_identity"
        release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
        return 0
    fi

    # Mail that was already read also ends in success, with nothing typed.
    # Only a confirmed submission counts as shown in the terminal.
    local shown_by="watcher"
    case "$confirm_stage" in empty_stable|accepted) shown_by="watcher-terminal" ;; esac
    state_mark_result "$agent_name" "$msg_key" "success" "$shown_by"
    release_delivery_lease "$agent_name" "$msg_key" "$lease_owner"
    run_to "$TMUX_TIMEOUT" tmux set-option -qu -t "=$session_name:" @orrery-resumed 2>/dev/null || true
    log "  Injected notification into '$agent_name' (session: $session_name)"
    # Per-message files are watcher-owned (each represents one delivery); unlink
    # them on success, keeping the recipient directory's inotify watch. Legacy
    # single-file signals are cleared by fetch_inbox.
    if (( per_msg_file == 1 )); then
        rm -f "$signal_file" 2>/dev/null || true
    fi
    return 0
}

process_existing_signals() {
    bound_watcher_log
    # Preserve find order and NUL framing. Empty scans need no interpreter.
    while IFS= read -r -d '' signal_file; do
        write_heartbeat
        if [[ -n "$signal_file" ]]; then handle_signal_file "$signal_file"; fi
    done < <(
        find "$SIGNALS_DIR" -name "*.signal" -type f -print0 2>/dev/null |
        if IFS= read -r -d '' first; then state_should_attempt "$first" 4<&0; fi
    )
}

watch_backend=""
if [[ "$WATCH_PLATFORM" == Linux ]]; then
    if command -v inotifywait &>/dev/null; then watch_backend=inotifywait; fi
elif command -v fswatch &>/dev/null; then
    watch_backend=fswatch
fi
if [[ -n "$watch_backend" ]]; then
    log "Starting $watch_backend on $SIGNALS_DIR (recovery scan every ${SCAN_INTERVAL}s)"
    process_existing_signals
    WATCH_FIFO="$(mktemp -u "/tmp/orrery-mail-${watch_backend}.XXXXXX")"
    mkfifo "$WATCH_FIFO"
    read_args=(-r)
    if [[ "$watch_backend" == inotifywait ]]; then
        # close_write covers direct writes, and moved_to covers atomic publish.
        inotifywait -q -m -r -e close_write -e moved_to --format '%w%f%0' --no-newline -- "$SIGNALS_DIR" > "$WATCH_FIFO" &
        read_args+=(-d '')
    else
        fswatch_args=(-r --event Created --event Updated --event Renamed --event MovedTo)
        if [[ "$WATCH_PLATFORM" == Darwin ]]; then fswatch_args+=(--latency 0.1); fi  # FSEvents callback batching
        fswatch "${fswatch_args[@]}" "$SIGNALS_DIR" > "$WATCH_FIFO" &
    fi
    WATCH_BACKEND_PID=$!
    # Periodic scans recover missed events and retry signals after cooldown.
    exec 3<>"$WATCH_FIFO"
    last_scan=$(date +%s)
    last_agy_scan=$last_scan
    while true; do
        write_heartbeat
        if read "${read_args[@]}" -t 1 filepath <&3; then
            if [[ "$filepath" == *.signal ]]; then
                handle_signal_file "$filepath"
            fi
        fi
        now=$(date +%s)
        if (( now - last_scan >= SCAN_INTERVAL )); then
            process_existing_signals
            last_scan=$now
            last_agy_scan=$now
        elif (( now - last_agy_scan >= 2 )) && [[ -d "$STATE_FILE.agy-retry" ]] &&
             rmdir "$STATE_FILE.agy-retry" 2>/dev/null; then
            AGY_SCAN=1 process_existing_signals
            last_agy_scan=$now
        fi
    done
else
    log "No event backend available, using polling (${POLL_INTERVAL}s interval)"
    while true; do
        write_heartbeat
        process_existing_signals
        sleep "$POLL_INTERVAL"
    done
fi
