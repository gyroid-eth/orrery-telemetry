"""Tests for Chromium CDP startup wait helper."""
from __future__ import annotations

import io
import json
import time
import urllib.error
from pathlib import Path

import pytest

import _chromium_startup as startup


class _FakeProc:
    def __init__(self, args: list[str], exit_codes: list[int | None]):
        self.args = args
        self._exit_codes = list(exit_codes)
        self._last = self._exit_codes[-1]

    def poll(self) -> int | None:
        if self._exit_codes:
            self._last = self._exit_codes.pop(0)
        return self._last


def _write_stderr(profile: Path, text: str) -> None:
    (profile / "startup.stderr").write_text(text, encoding="utf-8")


def test_wait_for_tabs_fails_immediately_when_process_exits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_stderr(tmp_path, "FATAL: failed to launch\n")
    proc = _FakeProc(["/usr/bin/chromium"], [1])

    def _unexpected_urlopen(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("should not probe CDP after process exited")

    monkeypatch.setattr(startup.urllib.request, "urlopen", _unexpected_urlopen)

    started = time.monotonic()
    with pytest.raises(RuntimeError) as exc_info:
        startup.wait_for_tabs(proc, 12345, tmp_path, timeout=10.0)
    elapsed = time.monotonic() - started

    assert elapsed < 1.0
    message = str(exc_info.value)
    assert "exit=1" in message
    assert "fatal:" in message


def test_wait_for_tabs_stops_promptly_if_process_exits_during_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_stderr(tmp_path, "no usable sandbox\n")
    proc = _FakeProc(["/usr/bin/chromium"], [None, 2])

    def _refused(*_args: object, **_kwargs: object) -> object:
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr(startup.urllib.request, "urlopen", _refused)

    started = time.monotonic()
    with pytest.raises(RuntimeError) as exc_info:
        startup.wait_for_tabs(proc, 12345, tmp_path, timeout=10.0)
    elapsed = time.monotonic() - started

    assert elapsed < 1.0
    message = str(exc_info.value)
    assert "exit=2" in message
    assert "ConnectionRefusedError" in message
    assert "no usable sandbox" in message


def test_wait_for_tabs_retries_refused_and_empty_list_until_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_stderr(tmp_path, "")
    proc = _FakeProc(["/usr/bin/chromium"], [None])
    calls = 0

    def _delayed(*_args: object, **_kwargs: object) -> io.BytesIO:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise urllib.error.URLError(ConnectionRefusedError("refused"))
        if calls == 2:
            return io.BytesIO(b"[]")
        return io.BytesIO(json.dumps([{"type": "page", "webSocketDebuggerUrl": "ws://127.0.0.1/page"}]).encode())

    monkeypatch.setattr(startup.urllib.request, "urlopen", _delayed)
    tabs = startup.wait_for_tabs(proc, 12345, tmp_path, timeout=5.0)
    assert calls == 3
    assert tabs == [{"type": "page", "webSocketDebuggerUrl": "ws://127.0.0.1/page"}]


def test_wait_for_tabs_default_timeout_survives_past_eight_seconds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_stderr(tmp_path, "")
    proc = _FakeProc(["/usr/bin/chromium"], [None])
    now = [0.0]

    monkeypatch.setattr(startup.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(startup.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))

    def _ready_after_twelve_seconds(*_args: object, **_kwargs: object) -> io.BytesIO:
        if now[0] < 12.0:
            raise urllib.error.URLError(ConnectionRefusedError("refused"))
        return io.BytesIO(json.dumps([{"type": "page"}]).encode())

    monkeypatch.setattr(startup.urllib.request, "urlopen", _ready_after_twelve_seconds)
    tabs = startup.wait_for_tabs(proc, 12345, tmp_path)
    assert tabs == [{"type": "page"}]
    assert now[0] >= 12.0
    assert startup.DEFAULT_TIMEOUT > 12.0


def _pid_alive(pid: int) -> bool:
    import os
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    state_path = Path(f"/proc/{pid}/stat")
    if state_path.is_file():
        try:
            return state_path.read_text(encoding="utf-8").split()[2] != "Z"
        except (FileNotFoundError, ProcessLookupError):
            return False
    return True


def _all_gone(pids: list[int], timeout: float = 5.0) -> bool:
    # Stopping waits for the leader only; a busy machine reaps its children later.
    import time
    deadline = time.monotonic() + timeout
    while any(_pid_alive(pid) for pid in pids):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def _fake_cdp_script(path: Path) -> Path:
    path.write_text(
        "import json, os, socket, subprocess, sys, time\n"
        "from pathlib import Path\n"
        "mode, port_s, profile, pid_file = sys.argv[1:5]\n"
        "port = int(port_s)\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "Path(pid_file).write_text(f'{os.getpid()} {child.pid}\\n', encoding='utf-8')\n"
        "print(f'DevTools listening on ws://127.0.0.1:{port}/devtools/browser/fake', file=sys.stderr, flush=True)\n"
        "if mode == 'exit':\n"
        "    raise SystemExit(3)\n"
        "srv = socket.socket()\n"
        "srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        "srv.bind(('127.0.0.1', port))\n"
        "srv.listen(8)\n"
        "conns = []\n"
        "while True:\n"
        "    conn, _ = srv.accept()\n"
        "    conns.append(conn)\n"
        "    if mode in ('ok', 'slow'):\n"
        "        time.sleep(2 if mode == 'slow' else 0)\n"
        "        body = json.dumps([{'type': 'page', 'webSocketDebuggerUrl': f'ws://127.0.0.1:{port}/p'}]).encode()\n"
        "        conn.sendall(b'HTTP/1.1 200 OK\\r\\nContent-Type: application/json\\r\\nContent-Length: ' + str(len(body)).encode() + b'\\r\\nConnection: close\\r\\n\\r\\n' + body)\n"
        "        conn.close()\n"
        "    else:\n"
        "        time.sleep(60)\n",
        encoding="utf-8",
    )
    return path


def _free_port() -> int:
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_chromium_tabs_retries_once_on_hang_and_cleans_first_process_tree(tmp_path: Path) -> None:
    import sys
    script = _fake_cdp_script(tmp_path / "fake_cdp.py")
    modes = ["hang", "ok"]
    seen_profiles: list[str] = []
    seen_ports: list[int] = []
    pid_files: list[Path] = []

    def _make(port: int, profile: str) -> list[str]:
        idx = len(seen_profiles)
        seen_profiles.append(profile)
        seen_ports.append(port)
        pid_file = tmp_path / f"pids-{idx}.txt"
        pid_files.append(pid_file)
        return [sys.executable, str(script), modes[idx], str(port), profile, str(pid_file)]

    with startup.chromium_tabs(_make, _free_port, prefix="orrery-fake-cdp-", attempt_timeout=0.6, retry_timeout=1.0) as tabs:
        assert tabs[0]["type"] == "page"
        assert len(seen_profiles) == 2
        assert seen_ports[0] != seen_ports[1]
        assert not Path(seen_profiles[0]).exists()
        first_pids = [int(x) for x in pid_files[0].read_text(encoding="utf-8").split()]
        assert _all_gone(first_pids)
        second_pids = [int(x) for x in pid_files[1].read_text(encoding="utf-8").split()]
    assert not Path(seen_profiles[1]).exists()
    assert _all_gone(second_pids)


def test_chromium_tabs_waits_for_an_answer_that_takes_longer_than_a_second(tmp_path: Path) -> None:
    import sys
    script = _fake_cdp_script(tmp_path / "fake_cdp.py")

    def _make(port: int, profile: str) -> list[str]:
        return [sys.executable, str(script), "slow", str(port), profile, str(tmp_path / "pids.txt")]

    with startup.chromium_tabs(_make, _free_port, prefix="orrery-fake-cdp-", attempts=1) as tabs:
        assert tabs[0]["type"] == "page"


def test_chromium_tabs_fails_after_two_hangs_with_both_diagnostics_and_no_leaks(tmp_path: Path) -> None:
    import sys
    script = _fake_cdp_script(tmp_path / "fake_cdp.py")
    profiles: list[str] = []
    pid_files: list[Path] = []

    def _make(port: int, profile: str) -> list[str]:
        profiles.append(profile)
        pid_file = tmp_path / f"pids-{len(profiles)}.txt"
        pid_files.append(pid_file)
        return [sys.executable, str(script), "hang", str(port), profile, str(pid_file)]

    with pytest.raises(RuntimeError) as exc_info:
        with startup.chromium_tabs(_make, _free_port, prefix="orrery-fake-cdp-", attempt_timeout=0.5, retry_timeout=0.5):
            raise AssertionError("should never yield")

    msg = str(exc_info.value)
    assert len(profiles) == 2
    assert "attempt 1:" in msg and "attempt 2:" in msg
    assert "devtools listening" in msg
    for profile in profiles:
        assert profile not in msg
        assert not Path(profile).exists()
    assert "ws://127.0.0.1" not in msg
    for pid_file in pid_files:
        assert _all_gone([int(x) for x in pid_file.read_text(encoding="utf-8").split()])


def test_chromium_tabs_does_not_retry_after_first_answer_or_on_early_exit(tmp_path: Path) -> None:
    import sys
    script = _fake_cdp_script(tmp_path / "fake_cdp.py")
    calls = 0

    def _make_ok(port: int, profile: str) -> list[str]:
        nonlocal calls
        calls += 1
        return [sys.executable, str(script), "ok", str(port), profile, str(tmp_path / "p-ok.txt")]

    with pytest.raises(AssertionError, match="post-startup failure"):
        with startup.chromium_tabs(_make_ok, _free_port, prefix="orrery-fake-cdp-", attempt_timeout=1.0):
            raise AssertionError("post-startup failure")
    assert calls == 1

    calls = 0

    def _make_exit(port: int, profile: str) -> list[str]:
        nonlocal calls
        calls += 1
        return [sys.executable, str(script), "exit", str(port), profile, str(tmp_path / "p-exit.txt")]

    with pytest.raises(RuntimeError, match="exit=3"):
        with startup.chromium_tabs(_make_exit, _free_port, prefix="orrery-fake-cdp-", attempt_timeout=1.0):
            raise AssertionError("should never yield")
    assert calls == 1


def test_chromium_tabs_second_attempt_waits_longer_for_slow_start(tmp_path: Path) -> None:
    import sys
    script = tmp_path / "slow_cdp.py"
    script.write_text(
        "import json, socket, sys, time\n"
        "mode, port_s = sys.argv[1], int(sys.argv[2])\n"
        "srv = socket.socket()\n"
        "srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        "srv.bind(('127.0.0.1', port_s))\n"
        "srv.listen(8)\n"
        "if mode == 'slow':\n"
        "    time.sleep(0.7)\n"
        "conns = []\n"
        "while True:\n"
        "    conn, _ = srv.accept()\n"
        "    conns.append(conn)\n"
        "    if mode == 'slow':\n"
        "        body = json.dumps([{'type': 'page', 'webSocketDebuggerUrl': f'ws://127.0.0.1:{port_s}/p'}]).encode()\n"
        "        conn.sendall(b'HTTP/1.1 200 OK\\r\\nContent-Type: application/json\\r\\nContent-Length: ' + str(len(body)).encode() + b'\\r\\nConnection: close\\r\\n\\r\\n' + body)\n"
        "        conn.close()\n"
        "    else:\n"
        "        time.sleep(60)\n",
        encoding="utf-8",
    )
    modes = ["hang", "slow"]
    calls = 0

    def _make(port: int, _profile: str) -> list[str]:
        nonlocal calls
        mode = modes[calls]
        calls += 1
        return [sys.executable, str(script), mode, str(port)]

    with startup.chromium_tabs(
        _make, _free_port, prefix="orrery-fake-cdp-",
        attempt_timeout=0.3, retry_timeout=1.5,
    ) as tabs:
        assert tabs[0]["type"] == "page"
    assert calls == 2
    assert startup.ATTEMPT_TIMEOUT == 12.0
    assert startup.DEFAULT_TIMEOUT == 25.0
