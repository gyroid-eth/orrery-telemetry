"""Exercise the real delivery helper with isolated Mail, webhook and tmux endpoints."""
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

import pytest

from dashboard.agent_process import environment_matches
from _tmux_prompt_editor import editor_command, wait_for_prompt

ROOT = Path(__file__).resolve().parents[1]
MCP = ROOT / "integrations/chatgpt_mcp"
sys.path[:0] = [str(MCP / "src"), str(MCP / "tests")]
from dot_test_support import (PROJECT, RecordingBroker, StubRuntime, connection_profile,
                              make_message, private_dir, private_json)
from test_dot_events import StubCallback, StubTransport, subscribe_params
from orrery_chatgpt_mcp.dot_binding import load_binding, write_binding_profile
from orrery_chatgpt_mcp.dot_events import DotEventBroker
from orrery_chatgpt_mcp.dot_mail import DotMailStore
from orrery_chatgpt_mcp.dot_sink import EventSink, MARKER
from orrery_chatgpt_mcp.server import Config, pair


@pytest.fixture
def root(monkeypatch):
    with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as directory:
        path = Path(directory)
        monkeypatch.setenv("ORRERY_DOT_RUNTIME_DIR", directory)
        monkeypatch.setenv(MARKER, str(path / "persistent/ProbeDot.json"))
        connection_profile(path)
        write_binding_profile(path / "dot-binding.json", name="ProbeDot", agent_id=7,
                              project_key=PROJECT, connection=str(path / "connection.json"),
                              lock_path=str(path / "binding.lock"))
        yield path


def sink_for(root, broker=None):
    profile = root / "dot-binding.json"
    runtime = StubRuntime(load_binding(profile), json.loads((root / "connection.json").read_text()))
    runtime.profile_path = profile
    return EventSink(DotMailStore(root, runtime.profile, runtime, event_broker=broker))


def write_signal(root, mid, name="ProbeDot"):
    path = private_dir(root / "signals/agents" / name) / f"{mid}.signal"
    return private_json(path, {"message": make_message(mid, subject="fixture wake")})


def deliver(root, mid=1, *, oversized=False):
    path = write_signal(root, mid)
    if oversized:
        path.write_bytes(b" " * 1_048_577)
    return subprocess.run([sys.executable, ROOT / "bin/agentstack-persistent-deliver",
                           "--runtime-dir", root, "--agent-name", "ProbeDot",
                           "--signal-file", path], timeout=3).returncode


def eventually(predicate, seconds=8):
    end = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < end
        time.sleep(.025)


def test_accept_during_fetch_failure_and_blocked_webhook(root):
    callback = StubCallback()
    broker = DotEventBroker(root, webhook_client=StubTransport(callback).client)
    sink = sink_for(root, broker)
    runtime = sink.store.runtime
    fetch = runtime.fetch_inbox
    started, release, webhook = threading.Event(), threading.Event(), threading.Event()

    def slow_fetch(**kwargs):
        if not started.is_set():
            started.set()
            release.wait(10)
            raise OSError("temporary")
        return fetch(**kwargs)

    def slow_hook(request):
        webhook.wait(10)
        return StubCallback._default_responder(request)

    runtime.fetch_inbox = slow_fetch
    try:
        broker.subscribe(subscribe_params())
        callback.responder = slow_hook
        broker.start()
        sink.start()
        assert started.wait(3)
        runtime.inbox = [make_message(1, body="SECRET_BODY_DO_NOT_LEAK_12345",
                                      thread_id="thread-1", importance="high"), make_message(2)]
        for mid in (2, 1, 2):
            assert deliver(root, mid) == 0
        assert sink._pending()
        release.set()
        assert callback.wait_for_event_requests(1)
        runtime.inbox.append(make_message(3))
        assert deliver(root, 3) == 0
        eventually(lambda: runtime.ack_calls == [1, 2, 3])
        assert len(runtime.fetch_calls) == 2
        webhook.set()
        assert callback.wait_for_event_requests(3)
        raw = [request["body"] for request in callback.event_requests()]
        assert all(b"SECRET_BODY_DO_NOT_LEAK_12345" not in body for body in raw)
        events = [json.loads(body)["data"] for body in raw]
        message = sink.store.read_inbox(message_id=1)["messages"][0]
        assert message["body_md"] == "SECRET_BODY_DO_NOT_LEAK_12345"
        assert next(item for item in events if item["message_id"] == 1) == {
            "message_id": 1, "from": "AmberLake", "machine": "local", "subject": "subject",
            "thread_id": "thread-1", "importance": "high", "received_at": message["received_at"],
            "preview": "", "truncated": True,
        }
    finally:
        release.set()
        webhook.set()
        sink.close()
        broker.close()
        callback.close()


def test_serve_exec_marker_crash_and_replay(root):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    pair(Config("legacy", "http://127.0.0.1:1", port, root, PROJECT))
    # Only the upstreams are stubbed. Execute the CLI, execve, listener and store.
    (root / "sitecustomize.py").write_text("""
import socket
import threading
from pathlib import Path
from dot_test_support import StubRuntime
from orrery_chatgpt_mcp import model, dot_binding
def _no_reverse_dns(*_args, **_kwargs):
    raise AssertionError("dot_server startup must not call socket.getfqdn")
socket.getfqdn = _no_reverse_dns
model.snapshot = lambda *a, **kw: None
def opened(path):
    profile = dot_binding.load_binding(path)
    runtime = StubRuntime(profile, dot_binding.load_connection(profile["connection"]))
    runtime.profile_path = path
    runtime.fetch_inbox = lambda **kw: threading.Event().wait(60)
    return runtime
dot_binding.DotRuntime.open = staticmethod(opened)
""")
    env = dict(HOME=str(root), PATH=os.environ["PATH"], ORRERY_MCP_MODE="legacy",
               ORRERY_MCP_PORT=str(port), ORRERY_MCP_DASHBOARD_URL="http://127.0.0.1:1",
               ORRERY_MCP_PROJECT_KEY=PROJECT, ORRERY_MCP_STATE_DIR=str(root),
               ORRERY_DOT_RUNTIME_DIR=str(root),
               PYTHONPATH=os.pathsep.join(map(str, (root, MCP / "src", MCP / "tests"))))
    # Both CLI launches import the server twice across execve on busy CI runners.
    startup_timeout = 30
    process = subprocess.Popen([sys.executable, "-m", "orrery_chatgpt_mcp.dot_server", "serve"],
                               env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    manifest = Path(os.environ[MARKER])
    try:
        eventually(lambda: manifest.exists() or process.poll() is not None, seconds=startup_timeout)
        assert process.poll() is None, process.communicate()
        assert environment_matches(process.pid, {MARKER: str(manifest)}) is True
        # Separate binding lock, state and HTTP port, same watcher namespace.
        address = manifest.with_suffix(".sock")
        before = (manifest.stat().st_ino, manifest.read_bytes(), address.stat().st_ino)
        other = private_dir(root / "second")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            second_port = sock.getsockname()[1]
        pair(Config("legacy", "http://127.0.0.1:1", second_port, other, PROJECT))
        write_binding_profile(other / "dot-binding.json", name="ProbeDot", agent_id=7,
                              project_key=PROJECT, connection=str(root / "connection.json"),
                              lock_path=str(other / "binding.lock"))
        second = subprocess.run(process.args, capture_output=True, timeout=startup_timeout,
                                env=dict(env, ORRERY_MCP_PORT=str(second_port),
                                         ORRERY_MCP_STATE_DIR=str(other)))
        assert second.returncode == 2 and b"event sink already running" in second.stderr
        assert before == (manifest.stat().st_ino, manifest.read_bytes(), address.stat().st_ino)
        assert deliver(root, 17) == 0
    finally:
        process.kill()
        process.wait(timeout=5)
    assert deliver(root, 17) == 20
    broker = RecordingBroker()
    for expected_pending in (True, False):
        sink = sink_for(root, broker)
        sink.store.runtime.inbox = [make_message(17)]
        assert sink._pending() is expected_pending
        try:
            sink.start()
            eventually(lambda: sink.store.runtime.fetch_calls and not sink._pending())
        finally:
            sink.close()
    assert [key for key, _ in broker.events] == ["evt_mail_01234567_17"]


def test_manifest_fail_closed(root):
    sink = sink_for(root)
    sink.start()
    try:
        path = sink.path
        manifest = json.loads(path.read_text())
        assert path.stat().st_mode & 0o777 == sink.address.stat().st_mode & 0o777 == 0o600
        assert deliver(root, oversized=True) == 20
        alias = root / "alias"
        os.link(path, alias)
        assert deliver(root) == 20
        alias.unlink()
        path.parent.chmod(0o755)
        assert deliver(root) == 20
        path.parent.chmod(0o700)
        moved = path.parent.rename(root / "moved")
        path.parent.symlink_to(moved)
        assert deliver(root) == 20
        path.parent.unlink()
        moved.rename(path.parent)
        path.chmod(0o644)
        assert deliver(root) == 20
        path.chmod(0o600)
        other = path.rename(root / "other")
        path.symlink_to(other)
        assert deliver(root) == 20
        path.unlink()
        for change in (dict(name="Other"), dict(bridge_contract="other"), dict(pid=0),
                       dict(wake_socket="relative"), dict(agent_id=True)):
            private_json(path, manifest | change)
            assert deliver(root) == 20
    finally:
        sink.close()


@pytest.mark.parametrize("stopped", [False, True])
def test_real_watcher_isolates_tmux(root, stopped):
    tmux = shutil.which("tmux", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
    if not tmux:
        pytest.skip("tmux required")
    label = f"dot-sink-test-{os.getpid()}"
    command = [tmux, "-L", label, "-f", "/dev/null"]
    env = dict(HOME=str(root), TMUX_TMPDIR=str(root), TMPDIR=str(root), LC_ALL="en_US.UTF-8",
               PATH=f"{Path(sys.executable).parent}:{Path(tmux).parent}:/usr/bin:/bin",
               AGENTSTACK_HOME=str(root / "home"), AGENTSTACK_RUNTIME_MODE="legacy",
               AGENTSTACK_RUNTIME_DIR=str(root), AGENTSTACK_SIGNALS_DIR=str(root / "signals"),
               AGENTSTACK_MAIL_WATCHER_LOCK_DIR=str(root / "watcher-lock"))
    sink = sink_for(root)
    gate = threading.Event()
    sink.store.runtime.fetch_inbox = lambda **kw: gate.wait(30) and []
    watcher = None
    try:
        sink.start()
        if stopped:
            gate.set()
            sink.close()
            assert sink.path.exists() and not sink.address.exists()
            assert deliver(root) == 20
        for name in ("ProbeDot", "ProbePeer"):
            subprocess.run([*command, "new-session", "-d", "-s", name, editor_command(root / name)],
                           env=env, check=True)
            wait_for_prompt(command, name, env=env)
        env["TMUX"] = subprocess.check_output(
            [*command, "display-message", "-p", "#{socket_path},#{pid},0"], env=env, text=True).strip()
        dot = write_signal(root, 1)
        peer = write_signal(root, 2, "ProbePeer")
        watcher = subprocess.Popen(["/bin/bash", ROOT / "hooks/watch_agent_mail_signals.sh"],
                                   env=env, start_new_session=True)
        eventually(lambda: not peer.exists(), 15)
        assert "fixture wake" in (root / "ProbePeer").read_text()
        eventually(lambda: json.loads((root / "notify-state.json").read_text())
                   .get("ProbeDot:1", {}).get("last_result") ==
                   ("headless_reply_failed" if stopped else "success"))
        assert dot.exists() == stopped
        assert not (root / "ProbeDot").exists()
        screen = subprocess.check_output([*command, "capture-pane", "-p", "-t", "ProbeDot"],
                                         env=env, text=True)
        assert screen.strip() == "❯"
    finally:
        gate.set()
        if watcher and watcher.poll() is None:
            os.killpg(watcher.pid, signal.SIGTERM)
            watcher.wait(timeout=8)
        subprocess.run([*command, "kill-server"], env=env)
        if not stopped:
            sink.close()


def test_manual_read_does_not_suppress_event(root):
    broker = RecordingBroker()
    sink = sink_for(root, broker)
    try:
        sink.start()
        eventually(lambda: sink.store.runtime.fetch_calls)
        sink.store.runtime.inbox = [make_message(42)]
        sink.store.read_inbox()
        assert not broker.events
        assert deliver(root, 42) == 0
        eventually(lambda: sink.store.runtime.ack_calls == [42])
        assert [key for key, _ in broker.events] == ["evt_mail_01234567_42"]
    finally:
        sink.close()


def test_finite_retry_and_next_signal(root, monkeypatch):
    from orrery_chatgpt_mcp import dot_sink
    assert dot_sink.RETRIES == (1, 2, 4, 8)
    monkeypatch.setattr(dot_sink, "RETRIES", (.01,) * 4)
    sink = sink_for(root, RecordingBroker())
    attempts = []

    def unavailable(**kwargs):
        attempts.append(kwargs)
        raise OSError

    fetch = sink.store.runtime.fetch_inbox
    sink.store.runtime.fetch_inbox = unavailable
    try:
        sink.start()
        eventually(lambda: len(attempts) == 5)
        time.sleep(.1)
        assert len(attempts) == 5
        sink.store.runtime.fetch_inbox = fetch
        sink.store.runtime.inbox = [make_message(1)]
        assert deliver(root) == 0
        eventually(lambda: sink.store.runtime.ack_calls == [1])
    finally:
        sink.close()


@pytest.mark.parametrize("response", [b'{"status":"accepted"}\n', None])
def test_unconfirmed_or_stalled_acceptance_is_retained(root, response):
    sink = sink_for(root)
    sink.start()
    sink.close()
    release = threading.Event()
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(sink.address))
        sink.address.chmod(0o600)
        server.listen()
        server.settimeout(4)

        def bridge():
            with server.accept()[0] as client:
                client.recv(4096)
                if response:
                    client.sendall(response)
                else:
                    release.wait(5)

        thread = threading.Thread(target=bridge)
        thread.start()
        try:
            assert deliver(root) == 20  # helper default 30s, subprocess timeout 3s
        finally:
            release.set()
            thread.join()


def test_socket_length_rejected_before_publish(root, monkeypatch):
    monkeypatch.setenv("ORRERY_DOT_RUNTIME_DIR", str(root / ("x" * 104)))
    sink = sink_for(root)
    with pytest.raises(ValueError, match="too long"):
        sink.start()
    assert not sink.path.exists()


def test_sync_revalidates_after_start_and_on_retry(root, monkeypatch):
    from orrery_chatgpt_mcp import dot_sink
    from orrery_chatgpt_mcp.dot_binding import DotBindingError
    monkeypatch.setattr(dot_sink, "RETRIES", (.02,))
    sink = sink_for(root, RecordingBroker())
    runtime = sink.store.runtime
    try:
        sink.start()
        eventually(lambda: runtime.fetch_calls)
        with sink.store._lock:
            runtime.fetch_calls.clear()
            runtime.inbox = [make_message(31)]
            runtime.verify_error = DotBindingError("binding_mismatch", "private detail")
        assert deliver(root, 31) == 0
        eventually(lambda: len(runtime.verify_calls) >= 3)
        assert runtime.verify_calls == [None] * 3
        assert runtime.verify_health_flags == [True] * 3
        assert sink.last_sync_error == "verification_failed"
        assert runtime.fetch_calls == runtime.ack_calls == []
        with sink.store.read_transaction() as db:
            assert sink.store._meta_get(db, "pending_signal_id") == "31"
        runtime.verify_error = None
        assert deliver(root, 31) == 0
        eventually(lambda: runtime.ack_calls == [31] and sink.last_sync_error is None)
    finally:
        sink.close()


def test_close_leaves_replacement_socket_intact(root):
    sink = sink_for(root)
    sink.start()
    with socket.socket(socket.AF_UNIX) as replacement:
        try:
            sink.address.unlink()
            replacement.bind(str(sink.address))
            identity = sink.address.lstat()
        finally:
            sink.close()
        assert os.path.samestat(identity, sink.address.lstat())


def test_events_disabled_sink_does_not_retry_outbox(root, monkeypatch):
    from orrery_chatgpt_mcp import dot_sink
    monkeypatch.setattr(dot_sink, "RETRIES", (.01,) * 4)
    sink = sink_for(root, broker=None)
    runtime = sink.store.runtime
    try:
        sink.start()
        eventually(lambda: len(runtime.fetch_calls) == 1)
        runtime.inbox = [make_message(5)]
        assert deliver(root, 5) == 0
        eventually(lambda: runtime.ack_calls == [5] and not sink._pending())
        time.sleep(.1)
        assert len(runtime.fetch_calls) == 2
        with sqlite3.connect(sink.store.path) as db:
            assert db.execute("SELECT count(*) FROM outbox_records").fetchone()[0] == 1
            assert sink.store._meta_get(db, "outbox_last_enqueued_message_id", "0") == "0"
    finally:
        sink.close()
