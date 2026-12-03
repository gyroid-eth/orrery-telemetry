from __future__ import annotations

from contextlib import ExitStack, contextmanager
import errno
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import shutil
import signal
import struct
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import _orphan_process_guard as orphan


POSIX_GUARD = pytest.mark.skipif(sys.platform not in orphan.SUPPORTED_PLATFORMS,
                                reason="process cleanup is enabled on Linux and macOS")


def _await(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        if time.monotonic() >= deadline:
            pytest.fail("timed out waiting for the isolated subprocess")
        time.sleep(0.02)


def _env_without_marker():
    env = os.environ.copy()
    env.pop(orphan.TOKEN_ENV, None)
    return env


def _require_linux_pidfd():
    if sys.platform != "linux" or not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        pytest.skip("requires Linux pidfd signalling")
    try:
        os.close(os.pidfd_open(os.getpid()))
    except OSError as exc:
        if exc.errno == errno.ENOSYS:
            pytest.skip("pidfd is unavailable on this kernel")
        raise


@contextmanager
def _detached(cwd, ready, *, token=None, ignore_term=False):
    env = _env_without_marker()
    if token is not None:
        env[orphan.TOKEN_ENV] = token
    # The readiness file is relative to cwd and does not reveal the test's
    # directory in argv. The child handles TERM before declaring readiness.
    code = ("import pathlib, signal, time\n"
            f"signal.signal(signal.SIGTERM, signal.{('SIG_IGN' if ignore_term else 'SIG_DFL')})\n"
            f"pathlib.Path({ready!r}).touch()\n"
            "time.sleep(60)\n")
    proc = subprocess.Popen([sys.executable, "-c", code], cwd=cwd, env=env, start_new_session=True)
    try:
        _await(lambda: (cwd / ready).is_file())
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)


@POSIX_GUARD
def test_session_stamps_worker_token_and_uses_pytest_basetemp(pytestconfig, tmp_path_factory):
    guard = pytestconfig._orrery_orphan_guard
    assert guard.basetemp == tmp_path_factory.getbasetemp().resolve()
    assert os.environ[orphan.TOKEN_ENV] == guard.token
    assert orphan.OrphanProcessGuard(guard.basetemp).token != guard.token
    finish_hooks = pytestconfig.hook.pytest_sessionfinish.get_hookimpls()
    assert any(h.function.__name__ == "pytest_finish_orphan_process_guard" for h in finish_hooks)


@POSIX_GUARD
def test_xdist_controller_does_not_claim_the_shared_temp_directory(monkeypatch):
    spec = spec_from_file_location("_orphan_guard_suite_conftest", Path(__file__).with_name("conftest.py"))
    assert spec is not None and spec.loader is not None
    conftest = module_from_spec(spec)
    spec.loader.exec_module(conftest)

    def basetemp():
        pytest.fail("xdist controller requested basetemp for orphan cleanup")

    def watcher():
        yield

    monkeypatch.setattr(conftest, "_the_suite_leaves_real_services_alone", watcher)
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    config = SimpleNamespace(
        pluginmanager=SimpleNamespace(hasplugin=lambda name: name == "dsession"),
        _tmp_path_factory=SimpleNamespace(getbasetemp=basetemp),
    )
    saved_token = os.environ.get(orphan.TOKEN_ENV)
    conftest.pytest_sessionstart(SimpleNamespace(config=config))
    assert not hasattr(config, "_orrery_orphan_guard")
    assert os.environ.get(orphan.TOKEN_ENV) == saved_token


@POSIX_GUARD
def test_cleanup_reaps_detached_children_and_spares_sibling_workers(tmp_path):
    _require_linux_pidfd()
    mine, sibling_prefix, sibling, outside = [tmp_path / name for name in ("gw0", "gw01", "gw1", "outside")]
    for directory in (mine, sibling_prefix, sibling, outside):
        directory.mkdir()
    with ExitStack() as stack:
        preexisting = stack.enter_context(_detached(mine, "preexisting"))
        guard = orphan.OrphanProcessGuard(mine)
        assert preexisting.pid in {pid for pid, _ in guard.initial}
        other_guard = orphan.OrphanProcessGuard(sibling)
        normal = stack.enter_context(_detached(mine, "normal"))
        stubborn = stack.enter_context(_detached(mine, "stubborn", ignore_term=True))
        marked = stack.enter_context(_detached(outside, "marked", token=guard.token))
        prefix_neighbor = stack.enter_context(_detached(sibling_prefix, "prefix"))
        sibling_worker = stack.enter_context(_detached(sibling, "sibling", token=other_guard.token))
        foreign_marked = stack.enter_context(_detached(mine, "foreign", token=other_guard.token))
        unrelated = stack.enter_context(_detached(outside, "unrelated"))

        guard.cleanup()

        assert normal.wait(timeout=5) == -signal.SIGTERM
        assert stubborn.wait(timeout=5) == -signal.SIGKILL
        assert marked.wait(timeout=5) == -signal.SIGTERM
        for proc in (preexisting, prefix_neighbor, sibling_worker, foreign_marked, unrelated):
            assert proc.poll() is None


@POSIX_GUARD
def test_argv_reference_from_another_worker_does_not_claim_a_reader(tmp_path):
    tail = shutil.which("tail")
    if tail is None:
        pytest.skip("tail is unavailable")
    root = tmp_path / "worker"
    root.mkdir()
    log = root / "fixture.log"
    log.write_text("fixture\n", encoding="utf-8")
    ready = root / "ready"
    script = (
        "from pathlib import Path\n"
        "import sys\n"
        "from _orphan_process_guard import OrphanProcessGuard\n"
        "root = Path(sys.argv[1])\n"
        "guard = OrphanProcessGuard(root)\n"
        "(root / 'ready').touch()\n"
        "sys.stdin.readline()\n"
        "guard.cleanup()\n"
    )
    env = _env_without_marker()
    env["PYTHONPATH"] = str(Path(orphan.__file__).resolve().parent)
    with subprocess.Popen([sys.executable, "-c", script, str(root)], env=env, stdin=subprocess.PIPE) as worker:
        try:
            _await(ready.is_file)
            # The reader and the worker are siblings. The reader starts after
            # the worker's snapshot with no marker and cwd outside its basetemp.
            with subprocess.Popen([tail, "-f", str(log)], cwd=tmp_path, env=env,
                                  stdout=subprocess.DEVNULL) as reader:
                try:
                    assert reader.poll() is None
                    worker.communicate(b"cleanup\n", timeout=5)
                    assert worker.returncode == 0
                    assert reader.poll() is None
                finally:
                    if reader.poll() is None:
                        reader.kill()
        finally:
            if worker.poll() is None:
                worker.kill()


@contextmanager
def _isolated_tmux(endpoint, *, token=None):
    tmux = shutil.which("tmux")
    if tmux is None:
        pytest.skip("tmux is unavailable")
    if len(os.fsencode(endpoint)) >= 104:
        pytest.skip("pytest basetemp is too long for a portable Unix socket path")
    env = _env_without_marker()
    env.pop("TMUX", None)
    if token is not None:
        env[orphan.TOKEN_ENV] = token
    proc = subprocess.Popen([tmux, "-D", "-S", str(endpoint), "-f", os.devnull],
                            env=env, start_new_session=True)
    try:
        _await(endpoint.is_socket)
        assert proc.poll() is None
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)


def _no_external_commands(*args, **kwargs):
    pytest.fail("tmux cleanup attempted to launch an external command")


def test_cleanup_stops_verified_tmux_with_pidfd(tmp_path_factory):
    _require_linux_pidfd()
    root = tmp_path_factory.mktemp("tm")
    endpoint = root / "s"
    guard = orphan.OrphanProcessGuard(root, run=_no_external_commands)
    # The server starts outside root without a marker or surviving tmux argv.
    with _isolated_tmux(endpoint) as proc:
        assert orphan._linux_socket_peer(endpoint) == (proc.pid, guard.uid)
        guard.cleanup()
        assert proc.wait(timeout=5) in (0, -signal.SIGTERM)


@pytest.mark.parametrize("replace_before_check", [True, False], ids=["before-peer-check", "after-peer-check"])
def test_cleanup_spares_tmux_that_reuses_owned_socket_name(tmp_path_factory, monkeypatch, caplog, replace_before_check):
    _require_linux_pidfd()
    root = tmp_path_factory.mktemp("tm")
    endpoint = root / "s"
    guard = orphan.OrphanProcessGuard(root, run=_no_external_commands)
    peer = orphan._linux_socket_peer
    with ExitStack() as stack:
        original = stack.enter_context(_isolated_tmux(endpoint))
        original_process = guard._processes(original.pid)[original.pid]
        assert guard._ownership(original_process) == (True, endpoint.resolve())
        assert peer(endpoint) == (original.pid, guard.uid)
        replacement = None

        def replace_socket():
            nonlocal replacement
            endpoint.unlink()
            replacement = stack.enter_context(_isolated_tmux(endpoint, token="different-worker-token"))
            assert peer(endpoint) == (replacement.pid, guard.uid)
            replacement_process = guard._processes(replacement.pid)[replacement.pid]
            assert guard._ownership(replacement_process) == (False, None)

        def replace_after_check(path):
            credentials = peer(path)
            if replacement is None:
                assert credentials == (original.pid, guard.uid)
                replace_socket()
            return credentials

        if replace_before_check:
            replace_socket()
            # The old listening FD still claims the original path in /proc.
            assert guard._ownership(original_process) == (True, endpoint.resolve())
        else:
            monkeypatch.setattr(orphan, "_linux_socket_peer", replace_after_check)

        guard.cleanup()

        assert replacement is not None and replacement.poll() is None
        assert peer(endpoint) == (replacement.pid, guard.uid)
        if replace_before_check:
            assert original.poll() is None
            assert f"Skipped tmux cleanup for PID {original.pid}" in caplog.text
        else:
            assert original.wait(timeout=5) in (0, -signal.SIGTERM)


def test_linux_stat_parser_handles_spaces_and_parentheses_in_comm():
    fields = ["S", "27"] + ["0"] * 17 + ["424242"] + ["0"] * 3
    result = orphan._parse_linux_stat(42, 501, "42 (a process (with parens)) " + " ".join(fields))
    assert result == orphan._Process(42, 27, 501, "S", "424242", "a process (with parens)")


def test_macos_ps_parser_keeps_start_time_state_and_command():
    output = ("bad\n"
              "  42    1    501 S+   Thu Dec  3 15:27:01 2026 /usr/bin/python3\n"
              "  98   42    501 Z    Thu Dec  3 15:27:10 2026 tmux: server\n")
    assert orphan._parse_macos_ps(output) == [
        orphan._Process(42, 1, 501, "S+", "Thu Dec 3 15:27:01 2026", "/usr/bin/python3"),
        orphan._Process(98, 42, 501, "Z", "Thu Dec 3 15:27:10 2026", "tmux: server"),
    ]


def test_macos_parsers_preserve_argument_environment_and_socket_boundaries():
    data = struct.pack("=i", 2) + b"/bin/sh\0\0sh\0name=arg with spaces\0name=env\0\0"
    assert orphan._parse_macos_procargs(data) == (b"/bin/sh", [b"sh", b"name=arg with spaces"], [b"name=env"])
    assert orphan._parse_macos_procargs(b"short"[:3]) == (b"", [], [])
    output = "p17\0\nfcwd\0tDIR\0n/tmp/dir with spaces\0\nf4\0tunix\0n/tmp/socket with spaces\0\n"
    assert orphan._macos_open_paths(output) == ("/tmp/dir with spaces", ["/tmp/socket with spaces"])


@POSIX_GUARD
def test_path_evidence_resolves_symlinks_and_protects_live_install(tmp_path, monkeypatch):
    mine, outside = tmp_path / "mine", tmp_path / "outside"
    mine.mkdir()
    outside.mkdir()
    (mine / "escape").symlink_to(outside, target_is_directory=True)
    install = outside / ".agentstack"
    install.mkdir()
    monkeypatch.setattr(orphan, "_INSTALL_ROOTS", {install})
    guard = orphan.OrphanProcessGuard(mine)
    proc = orphan._Process(123, guard.pid, guard.uid, "S", "start", "some binary")
    token = f"{orphan.TOKEN_ENV}={guard.token}".encode()

    def check(*, cwd="", args=(), env=(), tmux=False, sockets=()):
        monkeypatch.setattr(guard, "_details", lambda _: (b"", args, env, cwd, tmux, sockets))
        return guard._ownership(proc)[0]

    assert check(cwd=mine)
    assert not check(args=[f"--config={mine / 'config.ini'}"])
    assert not check(args=[f"/other/mentions/{mine}/config.ini"])
    assert not check(cwd=mine / "escape")
    assert not check(env=[token], args=[str(install / "dashboard/server.py")])
    assert not check(env=[token], tmux=True, sockets=[outside / "socket"])
    assert not check(tmux=True, sockets=[mine / "escape" / "socket"])
    assert check(tmux=True, sockets=[mine / "socket"])


@POSIX_GUARD
def test_markerless_process_inside_basetemp_needs_worker_ancestry(tmp_path, monkeypatch):
    guard = orphan.OrphanProcessGuard(tmp_path, platform="linux")
    monkeypatch.setattr(guard, "_details", lambda _: (b"", (), (), tmp_path, False, ()))
    detached = orphan._Process(124, 1, guard.uid, "S", "101", "detached")
    child = orphan._Process(124, 125, guard.uid, "S", "101", "child")
    parent = orphan._Process(125, guard.pid, guard.uid, "S", "100", "parent")
    replacement = orphan._Process(125, guard.pid, guard.uid, "S", "102", "replacement")

    assert guard._ownership(detached) == (False, None)
    monkeypatch.setattr(guard, "_processes", lambda pid: {pid: replacement})
    assert guard._ownership(child) == (False, None)
    monkeypatch.setattr(guard, "_processes", lambda pid: {pid: parent})
    assert guard._ownership(child) == (True, None)


@POSIX_GUARD
@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize("tmux", [False, True], ids=["detached", "tmux"])
def test_cleanup_skips_detached_pid_if_pidfd_is_unavailable(tmp_path, monkeypatch, caplog, platform, tmux):
    guard = orphan.OrphanProcessGuard(tmp_path, platform=platform,
                                     run=lambda *a, **kw: subprocess.CompletedProcess(a, 1))
    worker = orphan._Process(guard.pid, 1, guard.uid, "S", "99", "worker")
    detached = orphan._Process(124, 1, guard.uid, "S", "101", "detached")
    guard.initial = {worker.identity}
    monkeypatch.setattr(guard, "_processes", lambda: {worker.pid: worker, detached.pid: detached})
    token = f"{orphan.TOKEN_ENV}={guard.token}".encode()
    sockets = [tmp_path / "tmux.sock"] if tmux else []
    monkeypatch.setattr(guard, "_details", lambda _: (b"", (), [token], "", tmux, sockets))
    monkeypatch.setattr(guard, "run", _no_external_commands)

    def unavailable(pid):
        assert platform == "linux" and pid == detached.pid
        raise OSError(errno.ENOSYS, "pidfd unavailable")

    monkeypatch.setattr(os, "pidfd_open", unavailable, raising=False)
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda *a: pytest.fail("invalid pidfd"), raising=False)
    monkeypatch.setattr(os, "kill", lambda *a: pytest.fail("cleanup signalled a numeric PID"))
    guard.cleanup()
    assert f"Skipped orphan cleanup for PID {detached.pid} because pidfd signalling is unavailable" in caplog.text


@POSIX_GUARD
@pytest.mark.parametrize("failure", [ProcessLookupError, PermissionError])
def test_signal_tolerates_process_exit_and_permission_failure(tmp_path, monkeypatch, failure):
    guard = orphan.OrphanProcessGuard(tmp_path)
    proc = orphan._Process(123, 1, guard.uid, "S", "start", "command")
    monkeypatch.setattr(guard, "_same_process", lambda _: proc)
    monkeypatch.setattr(guard, "_ownership", lambda _: (True, None))

    def send(fd, sig):
        assert (fd, sig) == (789, signal.SIGTERM)
        raise failure

    monkeypatch.setattr(signal, "pidfd_send_signal", send, raising=False)
    assert not guard._signal(789, proc, signal.SIGTERM)


@POSIX_GUARD
def test_signal_refuses_a_reused_pid(tmp_path, monkeypatch):
    guard = orphan.OrphanProcessGuard(tmp_path)
    proc = orphan._Process(123, 1, guard.uid, "S", "old start", "command")
    replacement = orphan._Process(123, 1, guard.uid, "S", "new start", "command")
    monkeypatch.setattr(guard, "_processes", lambda pid: {pid: replacement})
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda *a: pytest.fail("a reused PID was signalled"), raising=False)
    assert not guard._signal(789, proc, signal.SIGKILL)


def test_windows_cleanup_is_a_noop(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "kill", lambda *a: pytest.fail("Windows cleanup attempted a signal"))
    guard = orphan.OrphanProcessGuard(tmp_path, platform="win32",
                                     run=lambda *a, **kw: pytest.fail("Windows cleanup launched a command"))
    guard.cleanup()
