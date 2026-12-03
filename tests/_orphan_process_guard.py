"""Scope orphan-process cleanup to one pytest worker."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import errno
import logging
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import time
from uuid import uuid4

from _env_isolation import _REAL_HOME


TOKEN_ENV = "AGENTSTACK_TEST_ORPHAN_GUARD_TOKEN"
SUPPORTED_PLATFORMS = {"linux", "darwin"}
_PROC = Path("/proc")
_CHECKOUT = Path(__file__).resolve().parents[1]
_INSTALL = _REAL_HOME / ".agentstack"
_INSTALL_ROOTS = {_INSTALL, Path(os.path.realpath(_INSTALL))}
_PATH_ENV = {b"AGENTSTACK_HOME", b"AGENTSTACK_RUNTIME_DIR", b"AGENTSTACK_MAIL_DB", b"HOME"}
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Process:
    pid: int
    parent: int
    uid: int
    state: str
    started: str
    name: str

    @property
    def identity(self):
        return self.pid, self.started


def _parse_linux_stat(pid: int, uid: int, line: str) -> _Process:
    # comm is parenthesized and may itself contain spaces and parentheses.
    head, tail = line.rsplit(")", 1)
    fields = tail.split()
    return _Process(pid, int(fields[1]), uid, fields[0], fields[19], head.split("(", 1)[1])


def _linux_process(pid: int) -> _Process | None:
    directory = _PROC / str(pid)
    try:
        return _parse_linux_stat(pid, directory.stat().st_uid, (directory / "stat").read_text(errors="replace"))
    except (OSError, ValueError, IndexError):
        return None


def _parse_macos_ps(output: str) -> list[_Process]:
    processes = []
    for line in output.splitlines():
        fields = line.split(maxsplit=9)
        if len(fields) != 10:
            continue
        try:
            pid, parent, uid = map(int, fields[:3])
        except ValueError:
            continue
        processes.append(_Process(pid, parent, uid, fields[3], " ".join(fields[4:9]), fields[9]))
    return processes


def _parse_macos_procargs(data: bytes) -> tuple[bytes, list[bytes], list[bytes]]:
    # KERN_PROCARGS2 is argc, the saved exec path, padding, argv and envp.
    if len(data) < 4:
        return b"", [], []
    argc, = struct.unpack_from("=i", data)
    executable, _, rest = data[4:].partition(b"\0")
    fields = rest.lstrip(b"\0").split(b"\0")
    if not 0 < argc < len(fields):
        return executable, [], []
    end = fields.index(b"", argc) if b"" in fields[argc:] else len(fields)
    return executable, fields[:argc], fields[argc:end]


def _macos_procargs(pid: int) -> tuple[bytes, list[bytes], list[bytes]]:
    import ctypes

    # Darwin sysctl CTL_KERN/KERN_PROCARGS2. Read the NUL-delimited data
    # so a command argument containing the marker cannot mimic an env entry.
    sysctl = ctypes.CDLL(None).sysctl
    keys = (ctypes.c_int * 3)(1, 49, pid)
    size = ctypes.c_size_t(os.sysconf("SC_ARG_MAX"))
    buffer = ctypes.create_string_buffer(size.value)
    if sysctl(keys, 3, buffer, ctypes.byref(size), None, 0) != 0:
        return b"", [], []
    return _parse_macos_procargs(buffer.raw[:size.value])


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b""


def _readlink(path: Path) -> str:
    try:
        return os.readlink(path)
    except OSError:
        return ""


def _linux_unix_sockets(directory: Path) -> list[str]:
    try:
        inodes = {target[8:-1] for fd in (directory / "fd").iterdir()
                  if (target := _readlink(fd)).startswith("socket:[")}
    except OSError:
        return []
    paths = []
    for row in _read_bytes(directory / "net/unix").splitlines():
        fields = row.split(maxsplit=7)
        if len(fields) == 8 and fields[3:6] == [b"00010000", b"0001", b"01"] and os.fsdecode(fields[6]) in inodes:
            paths.append(os.fsdecode(fields[7]))
    return paths


def _linux_socket_peer(endpoint: Path) -> tuple[int, int] | None:
    if not hasattr(socket, "SO_PEERCRED"):
        return None
    credentials = struct.Struct("=iII")  # Linux struct ucred: pid, uid, gid.
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(0.2)
            client.connect(os.fspath(endpoint))
            pid, uid, _ = credentials.unpack(
                client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, credentials.size)
            )
    except (OSError, struct.error):
        return None
    return pid, uid


def _macos_open_paths(output: str) -> tuple[str, list[str]]:
    cwd = ""
    sockets = []
    descriptor = kind = ""
    for field in output.split("\0"):
        field = field.lstrip("\n")
        if field.startswith("f"):
            descriptor = field[1:]
            kind = ""
        elif field.startswith("t"):
            kind = field[1:]
        elif field.startswith("n"):
            if descriptor == "cwd":
                cwd = field[1:]
            elif kind == "unix":
                sockets.append(field[1:])
    return cwd, sockets


def _absolute_paths(values):
    for value in values:
        raw = os.fsdecode(value)
        if raw.startswith("--"):
            raw = raw.partition("=")[2]
        if os.path.isabs(raw):
            try:
                path = Path(raw)
                yield path, path.resolve()
            except (OSError, RuntimeError, ValueError):
                continue


class OrphanProcessGuard:
    def __init__(self, basetemp: Path, *, platform=sys.platform, run=subprocess.run):
        self.basetemp = basetemp.resolve()
        self.platform = platform
        self.run = run
        self.pid = os.getpid()
        self.uid = os.getuid() if platform in SUPPORTED_PLATFORMS else None
        self.token = uuid4().hex
        initial = self._processes()
        self.initial = {proc.identity for proc in initial.values()} if self.pid in initial else None

    def _command(self, args: list[str]) -> str:
        try:
            result = self.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env={"LC_ALL": "C"}, text=True, errors="surrogateescape", timeout=2)
        except (OSError, subprocess.SubprocessError):
            return ""
        return result.stdout if result.returncode == 0 else ""

    def _processes(self, pid: int | None = None) -> dict[int, _Process]:
        if self.platform == "linux":
            try:
                pids = [int(entry.name) for entry in _PROC.iterdir() if entry.name.isdecimal()] if pid is None else [pid]
            except OSError:
                return {}
            return {p: proc for p in pids if (proc := _linux_process(p)) is not None}
        if self.platform == "darwin":
            selection = ["-ax"] if pid is None else ["-p", str(pid)]
            output = self._command(["/bin/ps", *selection, "-ww", "-o", "pid=,ppid=,uid=,stat=,lstart=,comm="])
            return {proc.pid: proc for proc in _parse_macos_ps(output)}
        return {}

    def _details(self, proc: _Process):
        if self.platform == "linux":
            directory = _PROC / str(proc.pid)
            executable = _readlink(directory / "exe")
            args = _read_bytes(directory / "cmdline").split(b"\0")
            env = _read_bytes(directory / "environ").split(b"\0")
            cwd = _readlink(directory / "cwd")
            tmux = _is_tmux(proc.name, executable)
            sockets = _linux_unix_sockets(directory) if tmux else []
        else:
            executable, args, env = _macos_procargs(proc.pid)
            tmux = _is_tmux(proc.name, executable)
            # A tmux server replaces its original command line. Use its
            # open Unix socket to establish ownership on either platform.
            options = [] if tmux else ["-d", "cwd"]
            cwd, sockets = _macos_open_paths(self._command(
                ["/usr/sbin/lsof", "-nP", "-a", "-p", str(proc.pid), *options, "-F0ftn"]
            ))
        return executable, args, env, cwd, tmux, sockets

    def _descends_from_worker(self, proc: _Process) -> bool:
        seen = {proc.pid}
        while proc.parent > 1 and proc.parent not in seen:
            if proc.parent == self.pid:
                return True
            seen.add(proc.parent)
            parent = self._processes(proc.parent).get(proc.parent)
            if parent is None:
                return False
            if self.platform == "linux" and int(parent.started) > int(proc.started):
                return False  # The observed parent PID was reused during the walk.
            proc = parent
        return False

    def _ownership(self, proc: _Process) -> tuple[bool, Path | None]:
        executable, args, env, cwd, tmux, sockets = self._details(proc)
        variables = dict(entry.split(b"=", 1) for entry in env if b"=" in entry)
        token = variables.get(TOKEN_ENV.encode())
        marked = token == self.token.encode()
        if token is not None and not marked:
            return False, None
        locations = list(_absolute_paths([executable, cwd, *(variables[key] for key in _PATH_ENV & variables.keys())]))
        # Arguments can identify the live installation even when the command
        # is an interpreter. A reference to a test file cannot prove ownership.
        if any(_inside_install(path) for pair in [*locations, *_absolute_paths(args)] for path in pair):
            return False, None

        endpoint = None
        if tmux:
            bound_paths = {path for _, path in _absolute_paths(sockets)}
            if len(bound_paths) != 1:
                return False, None
            endpoint = bound_paths.pop()
            if not endpoint.is_relative_to(self.basetemp):
                return False, None
        elif not marked and not any(path.is_relative_to(self.basetemp) for _, path in locations):
            return False, None
        return marked or self._descends_from_worker(proc), endpoint

    def _eligible(self, proc: _Process) -> bool:
        return proc.pid > 1 and proc.uid == self.uid and not proc.state.startswith(("Z", "X"))

    def _same_process(self, proc: _Process) -> _Process | None:
        current = self._processes(proc.pid).get(proc.pid)
        if current is not None and current.identity == proc.identity and self._eligible(current):
            return current
        return None

    def _open_pidfd(self, proc: _Process) -> int | None:
        if self.platform == "linux" and hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
            try:
                return os.pidfd_open(proc.pid)
            except OSError as exc:
                if exc.errno != errno.ENOSYS:
                    return None
        # A process can exit and its PID can be reused between any user-space
        # identity check and kill(2). This also applies to reaped direct children.
        _LOG.warning("Skipped orphan cleanup for PID %d because pidfd signalling is unavailable", proc.pid)
        return None

    def _signal(self, fd: int, proc: _Process, sig: int, endpoint: Path | None = None) -> bool:
        try:
            current = self._same_process(proc)
            if current is None or self._ownership(current) != (True, endpoint):
                return False
            if endpoint is not None and _linux_socket_peer(endpoint) != (current.pid, current.uid):
                _LOG.warning("Skipped tmux cleanup for PID %d because its socket peer could not be verified", current.pid)
                return False
            # Only the peer check uses the pathname. Rebinding it afterwards
            # cannot redirect a signal sent through this process descriptor.
            signal.pidfd_send_signal(fd, sig)
            return True
        except (ProcessLookupError, PermissionError):
            return False

    def cleanup(self) -> None:
        if os.getpid() != self.pid or self.initial is None:
            return
        processes = self._processes()
        if self.pid not in processes:
            return
        excluded = {self.pid}
        # Start with the actual ancestors even if the worker's parent changed
        # after the initial snapshot (for example, after an xdist abort).
        pid = self.pid
        while (proc := processes.get(pid)) is not None and proc.parent not in excluded:
            excluded.add(proc.parent)
            pid = proc.parent
        with ExitStack() as open_fds:
            terminated = []
            for proc in processes.values():
                if proc.pid in excluded or proc.identity in self.initial or not self._eligible(proc):
                    continue
                owned, endpoint = self._ownership(proc)
                if not owned:
                    continue
                # A tmux CLI command would reconnect by name, independently
                # of any credential check. Without pidfd, leave it alone too.
                fd = self._open_pidfd(proc)
                if fd is not None:
                    # Keep the same kernel reference through TERM and KILL.
                    open_fds.callback(os.close, fd)
                    if self._signal(fd, proc, signal.SIGTERM, endpoint):
                        terminated.append((fd, proc, endpoint))
            if terminated:
                time.sleep(0.25)
                for fd, proc, endpoint in terminated:
                    self._signal(fd, proc, signal.SIGKILL, endpoint)


def _is_tmux(name: str, executable: str | bytes) -> bool:
    return any(Path(value).name.split(":", 1)[0] == "tmux" for value in (name, os.fsdecode(executable)))


def _inside_install(path: Path) -> bool:
    for root in _INSTALL_ROOTS:
        # The source checkout can itself be a worktree under the real install.
        if path.is_relative_to(root) and not (
            _CHECKOUT.is_relative_to(root / "worktrees") and path.is_relative_to(_CHECKOUT)
        ):
            return True
    return False
