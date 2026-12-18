"""Run managed Mail with a byte-bounded, owner-private stdout/stderr log."""

from __future__ import annotations

import argparse
import ctypes
import errno
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import errno
import fcntl
import os
from pathlib import Path
import selectors
import signal
import stat
import struct
import subprocess
import sys
import time
from typing import BinaryIO

_SHELL_BASENAMES = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_MAIL_COMM_PREFIXES = ("python", "run-agentstack-", "agentstack-mail", "mail_log_runner")


def _limit(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return value if minimum <= value <= maximum else default


def _check_file(info: os.stat_result, name: str) -> None:
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o7133):
        raise OSError(f"unsafe Mail log file: {name}")


def _check_acl(fd: int, name: str) -> None:
    # macOS ACLs can grant access independently of POSIX mode bits. Reject
    # all allow entries, including inherited entries, rather than guessing
    # whether a group or UUID includes another user. Deny entries are safe.
    if sys.platform != "darwin":
        return
    libc = ctypes.CDLL(None, use_errno=True)
    libc.acl_get_fd_np.argtypes = [ctypes.c_int, ctypes.c_int]
    libc.acl_get_fd_np.restype = ctypes.c_void_p
    libc.acl_get_entry.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
    libc.acl_get_tag_type.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    libc.acl_free.argtypes = [ctypes.c_void_p]
    acl = libc.acl_get_fd_np(fd, 0x100)
    if not acl:
        error = ctypes.get_errno()
        if error == errno.ENOENT:
            return
        raise OSError(error, f"cannot inspect Mail log ACL: {name}")
    try:
        entry = ctypes.c_void_p()
        which = 0
        while True:
            result = libc.acl_get_entry(acl, which, ctypes.byref(entry))
            if result == -1 and ctypes.get_errno() == errno.EINVAL:
                break  # Darwin reports EINVAL after the last entry.
            if result != 0:
                raise OSError(ctypes.get_errno(), f"cannot inspect Mail log ACL: {name}")
            tag = ctypes.c_int()
            if libc.acl_get_tag_type(entry, ctypes.byref(tag)) != 0:
                raise OSError(ctypes.get_errno(), f"cannot inspect Mail log ACL: {name}")
            if tag.value != 2:  # ACL_EXTENDED_DENY
                raise OSError(f"unsafe Mail log ACL: {name}")
            which = -1
    finally:
        libc.acl_free(acl)


def _check_directories(directory: int, name: str) -> None:
    current = os.dup(directory)
    try:
        first = True
        while True:
            info = os.fstat(current)
            if first and (info.st_uid != os.getuid() or info.st_mode & 0o022):
                raise OSError(f"unsafe Mail log directory: {name}")
            if info.st_uid not in (0, os.getuid()):
                raise OSError(f"unsafe Mail log directory ancestor: {name}")
            if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
                raise OSError(f"unsafe Mail log directory ancestor: {name}")
            _check_acl(current, name)
            parent = os.open("..", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            parent_info = os.fstat(parent)
            if (info.st_dev, info.st_ino) == (parent_info.st_dev, parent_info.st_ino):
                os.close(parent)
                break
            os.close(current)
            current = parent
            first = False
    finally:
        os.close(current)


class MailLog:
    def __init__(self, directory: int, name: str) -> None:
        self.directory = directory
        self.name = name
        self.max_bytes = _limit("AGENTSTACK_MAIL_LOG_MAX_BYTES", 5242880, 1024, 64 * 1024**2)
        self.backups = _limit("AGENTSTACK_MAIL_LOG_BACKUPS", 3, 1, 10)
        self.stream: BinaryIO
        self.size = 0

    def _open(self, name: str) -> BinaryIO:
        flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        descriptor = os.open(name, flags, 0o600, dir_fd=self.directory)
        try:
            _check_file(os.fstat(descriptor), name)
            _check_acl(descriptor, name)
            # Older installs may have created the active log with mode 0644.
            os.fchmod(descriptor, 0o600)
            return os.fdopen(descriptor, "r+b", buffering=0)
        except BaseException:
            os.close(descriptor)
            raise

    def _generations(self) -> dict[int, str]:
        generations = {}
        prefix = self.name + "."
        for name in os.listdir(self.directory):
            suffix = name.removeprefix(prefix)
            if suffix == name or not suffix.isascii() or not suffix.isdecimal() or suffix.startswith("0"):
                continue
            generations[int(suffix)] = name
        return generations

    def _check(self, name: str) -> None:
        try:
            info = os.stat(name, dir_fd=self.directory, follow_symlinks=False)
        except FileNotFoundError:
            return
        _check_file(info, name)
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.directory)
        try:
            _check_file(os.fstat(descriptor), name)
            _check_acl(descriptor, name)
        finally:
            os.close(descriptor)

    def check(self) -> None:
        for name in (self.name, "." + self.name + ".lock", *self._generations().values()):
            self._check(name)

    def _keep_tail(self, stream: BinaryIO) -> int:
        size = os.fstat(stream.fileno()).st_size
        if size <= self.max_bytes:
            return size
        # Bound the work and preserve the latest output from a legacy log.
        stream.seek(-self.max_bytes, os.SEEK_END)
        tail = stream.read(self.max_bytes)
        stream.truncate(0)
        return stream.write(tail)

    @contextmanager
    def open(self) -> Iterator[None]:
        self.check()
        with self._open("." + self.name + ".lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for index, name in self._generations().items():
                if index > self.backups:
                    os.unlink(name, dir_fd=self.directory)
                else:
                    with self._open(name) as backup:
                        self._keep_tail(backup)
            self.stream = self._open(self.name)
            try:
                self.size = self._keep_tail(self.stream)
                yield
            finally:
                self.stream.close()

    def _rotate(self) -> None:
        self.stream.close()
        for index in range(self.backups, 0, -1):
            source = self.name if index == 1 else f"{self.name}.{index - 1}"
            destination = f"{self.name}.{index}"
            self._check(source)
            self._check(destination)
            try:
                os.replace(source, destination, src_dir_fd=self.directory, dst_dir_fd=self.directory)
            except FileNotFoundError:
                if index == 1:
                    raise
        self.stream = self._open(self.name)
        self.size = 0

    def write(self, data: bytes) -> None:
        pending = memoryview(data)
        while pending:
            if self.size == self.max_bytes:
                self._rotate()
            written = self.stream.write(pending[:self.max_bytes - self.size])
            if not written:
                raise OSError("Mail log write made no progress")
            self.size += written
            pending = pending[written:]


@dataclass(frozen=True)
class _ProcRecord:
    pid: int
    ppid: int
    pgid: int
    sid: int
    birth: str
    comm: str
    argv: list[str] | None = None


@dataclass
class _TargetHandle:
    pid: int
    birth: str
    argv: list[str] | None
    pidfd: int | None = None

    def close(self) -> None:
        if self.pidfd is not None:
            try:
                os.close(self.pidfd)
            except OSError:
                pass
            self.pidfd = None


def _is_candidate_comm(comm: str) -> bool:
    name = os.path.basename(comm).lower()
    return name in _SHELL_BASENAMES or name.startswith(_MAIL_COMM_PREFIXES)


def _is_python_exe(executable: str) -> bool:
    base = os.path.basename(executable)
    return base.startswith("python") or base.endswith("python3") or "/Python.framework/" in executable


def _parse_linux_stat(pid: int) -> tuple[int, int, int, str, str] | None:
    try:
        raw_stat = Path(f"/proc/{pid}/stat").read_bytes()
        head, tail = raw_stat.rsplit(b") ", 1)
        fields = tail.split()
        if fields[0] == b"Z":
            return None
        comm = head.split(b"(", 1)[1].decode("utf-8", "surrogateescape")
        return int(fields[1]), int(fields[2]), int(fields[3]), f"linux:{fields[19].decode('ascii', 'ignore')}", comm
    except (OSError, ValueError, IndexError):
        return None


def _read_linux_cmdline(pid: int) -> list[str] | None:
    try:
        raw_cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    if not raw_cmd:
        return None
    if raw_cmd.endswith(b"\0"):
        raw_cmd = raw_cmd[:-1]
    return [part.decode("utf-8", "surrogateescape") for part in raw_cmd.split(b"\0")] or None


def _darwin_process_start(pid: int) -> str | None:
    """Return microsecond-precision kp_proc.p_starttime via sysctl KERN_PROC_PID."""
    try:
        libc = ctypes.CDLL("/usr/lib/libSystem.dylib", use_errno=True)
        mib = (ctypes.c_int * 4)(1, 14, 1, pid)  # CTL_KERN, KERN_PROC, KERN_PROC_PID
        size = ctypes.c_size_t(1024)
        buf = ctypes.create_string_buffer(size.value)
        if libc.sysctl(mib, 4, buf, ctypes.byref(size), None, 0) != 0 or size.value < 16:
            return None
        tv_sec, tv_usec = struct.unpack_from("=qi", buf.raw[:size.value], 0)
        if tv_sec <= 0 and tv_usec <= 0:
            return None
        return f"darwin:{tv_sec}.{tv_usec:06d}"
    except (OSError, struct.error, ValueError):
        return None


def _darwin_arguments(pid: int) -> list[str] | None:
    limit = 1024 * 1024
    try:
        libc = ctypes.CDLL("/usr/lib/libSystem.dylib", use_errno=True)
        sysctl = libc.sysctl
        mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
        size = ctypes.c_size_t()
        if sysctl(mib, len(mib), None, ctypes.byref(size), None, 0) != 0:
            return None
        if not 4 < size.value <= limit:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if sysctl(mib, len(mib), buffer, ctypes.byref(size), None, 0) != 0:
            return None
        data = buffer.raw[:size.value]
        argc = struct.unpack_from("=i", data)[0]
        if argc <= 0 or argc > 4096:
            return None
        _, separator, rest = data[4:].partition(b"\0")
        if not separator:
            return None
        parts = rest.lstrip(b"\0").split(b"\0", argc)
        if len(parts) < argc:
            return None
        return [part.decode("utf-8", "surrogateescape") for part in parts[:argc]]
    except (OSError, ValueError, OverflowError):
        return None


def _read_birth(pid: int) -> str | None:
    if sys.platform == "linux" or Path("/proc").is_dir():
        parsed = _parse_linux_stat(pid)
        return parsed[3] if parsed is not None else None
    if sys.platform == "darwin":
        return _darwin_process_start(pid)
    return None


def _current_birth_cutoff() -> str | None:
    if sys.platform == "linux" or Path("/proc").is_dir():
        try:
            uptime_s = float(Path("/proc/uptime").read_text(encoding="ascii").split()[0])
            hz = os.sysconf("SC_CLK_TCK")
            return f"linux:{int(uptime_s * hz) + hz}"
        except (OSError, ValueError, IndexError):
            return None
    if sys.platform == "darwin":
        return f"darwin:{int(time.time()) + 1}.000000"
    return None


def _read_identity(pid: int) -> tuple[int, str, list[str] | None] | None:
    """Return (uid, birth, argv) for live pid, or None if unavailable/zombie."""
    if sys.platform == "linux" or Path("/proc").is_dir():
        entry = Path(f"/proc/{pid}")
        try:
            uid = entry.stat().st_uid
        except OSError:
            return None
        parsed = _parse_linux_stat(pid)
        if parsed is None:
            return None
        return uid, parsed[3], _read_linux_cmdline(pid)
    if sys.platform == "darwin":
        birth = _darwin_process_start(pid)
        if birth is None:
            return None
        try:
            done = subprocess.run(
                ["/bin/ps", "-p", str(pid), "-o", "uid=,state="],
                capture_output=True, text=True, timeout=3,
                env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if done.returncode != 0:
            return None
        parts = done.stdout.split()
        if len(parts) < 2 or not parts[0].isdigit() or parts[1].startswith("Z"):
            return None
        return int(parts[0]), birth, _darwin_arguments(pid)
    return None


def _process_snapshot(*, with_candidate_argv: bool = False) -> dict[int, _ProcRecord] | None:
    """Snapshot UID processes without fetching argv for non-candidate comms."""
    uid = os.getuid()
    proc = Path("/proc")
    if proc.is_dir():
        records: dict[int, _ProcRecord] = {}
        try:
            entries = list(proc.iterdir())
        except OSError:
            return None
        for entry in entries:
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                if entry.stat().st_uid != uid:
                    continue
            except OSError:
                continue
            parsed = _parse_linux_stat(pid)
            if parsed is None:
                continue
            ppid, pgid, sid, birth, comm = parsed
            argv = _read_linux_cmdline(pid) if (with_candidate_argv and _is_candidate_comm(comm)) else None
            records[pid] = _ProcRecord(pid=pid, ppid=ppid, pgid=pgid, sid=sid, birth=birth, comm=comm, argv=argv)
        return records

    if sys.platform != "darwin":
        return None
    try:
        done = subprocess.run(
            ["/bin/ps", "-ww", "-axo", "pid=,ppid=,pgid=,sess=,uid=,state=,comm="],
            capture_output=True, text=True, timeout=5,
            env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    records = {}
    for line in done.stdout.splitlines():
        parts = line.split(None, 6)
        if len(parts) < 7:
            continue
        if not all(p.isdigit() for p in parts[:5]):
            continue
        if int(parts[4]) != uid or parts[5].startswith("Z"):
            continue
        pid = int(parts[0])
        birth = _darwin_process_start(pid)
        if birth is None:
            continue
        comm = parts[6].strip()
        argv = _darwin_arguments(pid) if (with_candidate_argv and _is_candidate_comm(comm)) else None
        records[pid] = _ProcRecord(
            pid=pid, ppid=int(parts[1]), pgid=int(parts[2]), sid=int(parts[3]),
            birth=birth, comm=comm, argv=argv,
        )
    return records


def _birth_not_before(child_birth: str, parent_birth: str) -> bool:
    if not child_birth or not parent_birth:
        return False
    if child_birth.startswith("linux:") and parent_birth.startswith("linux:"):
        try:
            return int(child_birth.split(":", 1)[1]) >= int(parent_birth.split(":", 1)[1])
        except ValueError:
            return False
    if child_birth.startswith("darwin:") and parent_birth.startswith("darwin:"):
        try:
            c_sec, c_usec = child_birth.split(":", 1)[1].split(".", 1)
            p_sec, p_usec = parent_birth.split(":", 1)[1].split(".", 1)
            return (int(c_sec), int(c_usec)) >= (int(p_sec), int(p_usec))
        except ValueError:
            return False
    return False


def _walk_descendants(
    records: dict[int, _ProcRecord],
    roots: list[int],
    *,
    excluded: set[int] = frozenset(),  # type: ignore[assignment]
) -> list[_ProcRecord]:
    children_by_ppid: dict[int, list[_ProcRecord]] = {}
    for rec in records.values():
        children_by_ppid.setdefault(rec.ppid, []).append(rec)
    result: list[_ProcRecord] = []
    seen: set[int] = set()
    queue = [records[pid] for pid in roots if pid in records and pid not in excluded]
    while queue:
        cur = queue.pop(0)
        if cur.pid in seen or cur.pid in excluded:
            continue
        seen.add(cur.pid)
        result.append(cur)
        for child in children_by_ppid.get(cur.pid, ()):
            if _birth_not_before(child.birth, cur.birth):
                queue.append(child)
    return result


def _open_pidfd(pid: int) -> int | None:
    if sys.platform == "linux" and hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        try:
            return os.pidfd_open(pid)
        except OSError:
            return None
    return None


def _acquire_handle(
    pid: int,
    expected_birth: str,
    expected_argv: list[str] | None = None,
) -> _TargetHandle | None:
    """Bind a fail-closed process handle after verifying identity and birth."""
    if not expected_birth:
        return None
    linux_mode = sys.platform == "linux" or Path("/proc").is_dir()
    fd: int | None = None
    if linux_mode:
        fd = _open_pidfd(pid)
        if fd is None:
            return None
    ident = _read_identity(pid)
    if ident is None:
        if fd is not None:
            os.close(fd)
        return None
    uid, actual_birth, actual_argv = ident
    if uid != os.getuid() or actual_birth != expected_birth:
        if fd is not None:
            os.close(fd)
        return None
    if expected_argv is not None and actual_argv != expected_argv:
        if fd is not None:
            os.close(fd)
        return None
    return _TargetHandle(pid=pid, birth=expected_birth, argv=expected_argv, pidfd=fd)


def _handle_alive(handle: _TargetHandle) -> bool:
    ident = _read_identity(handle.pid)
    if ident is None:
        return False
    uid, actual_birth, _ = ident
    return uid == os.getuid() and actual_birth == handle.birth


def _safe_signal(handle: _TargetHandle, signum: int) -> bool:
    """Signal only after re-verifying birth/identity; never raw kill by PID alone."""
    ident = _read_identity(handle.pid)
    if ident is None:
        return False
    uid, actual_birth, actual_argv = ident
    if uid != os.getuid() or actual_birth != handle.birth:
        return False
    if handle.argv is not None and actual_argv != handle.argv:
        return False
    if handle.pidfd is not None:
        try:
            signal.pidfd_send_signal(handle.pidfd, signum)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return False
    if sys.platform == "darwin":
        try:
            os.kill(handle.pid, signum)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return False
    return False


def _collect_run_targets(
    leader_pid: int,
    leader_birth: str,
    cutoff_birth: str | None,
) -> list[_TargetHandle]:
    """Collect verified child/session targets belonging to this run() invocation."""
    records = _process_snapshot(with_candidate_argv=True)
    if records is None:
        return []
    candidates: dict[int, _ProcRecord] = {}
    for rec in _walk_descendants(records, [leader_pid]):
        # Never cross into an unrelated session unless it is a direct Mail service/sleep descendant.
        if rec.pid == leader_pid or rec.sid == leader_pid or _is_candidate_comm(rec.comm) or os.path.basename(rec.comm) == "sleep":
            candidates[rec.pid] = rec
    for rec in records.values():
        if rec.pid == os.getpid():
            continue
        if rec.sid == leader_pid and _birth_not_before(rec.birth, leader_birth):
            if cutoff_birth is None or _birth_not_before(cutoff_birth, rec.birth):
                candidates[rec.pid] = rec
    handles: list[_TargetHandle] = []
    for rec in candidates.values():
        handle = _acquire_handle(rec.pid, rec.birth, rec.argv)
        if handle is not None:
            handles.append(handle)
    return handles


def run(log: MailLog, command: list[str]) -> int:
    """Forward stop signals, drain both streams, and reap the runner."""
    process: subprocess.Popen[bytes] | None = None
    leader_handle: _TargetHandle | None = None
    leader_birth = ""
    leader_exit_birth: str | None = None
    stop_signum: int | None = None
    deadline: float | None = None
    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)

    def stop(signum: int, _frame: object) -> None:
        nonlocal deadline, stop_signum
        if deadline is None:
            # The Mail service gets up to 10 seconds for graceful shutdown;
            # allow margin for the wrapper shell to exit cleanly too.
            deadline = time.monotonic() + 15
            stop_signum = signum
            if leader_handle is not None and process is not None and process.returncode is None:
                if leader_handle.pidfd is not None:
                    try:
                        signal.pidfd_send_signal(leader_handle.pidfd, signum)
                    except OSError:
                        pass
            try:
                os.write(wake_w, b"x")
            except OSError:
                pass

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, stop)
    handles: list[_TargetHandle] = []
    try:
        with log.open():
            if deadline is not None:
                return 0
            process = subprocess.Popen(command, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            leader_birth = _read_birth(process.pid) or ""
            if leader_birth:
                leader_handle = _acquire_handle(process.pid, leader_birth)
            if deadline is not None and leader_handle is not None:
                _safe_signal(leader_handle, stop_signum or signal.SIGTERM)
            drain_deadline = None
            signalled_children = False
            output = process.stdout
            assert output is not None
            with output, selectors.DefaultSelector() as selector:
                selector.register(output, selectors.EVENT_READ)
                selector.register(wake_r, selectors.EVENT_READ)
                while True:
                    if stop_signum is not None and not signalled_children:
                        signalled_children = True
                        if leader_birth:
                            for h in _collect_run_targets(process.pid, leader_birth, None):
                                _safe_signal(h, stop_signum)
                                h.close()
                    now = time.monotonic()
                    if deadline is not None and now >= deadline:
                        return 1
                    returncode = process.poll()
                    if returncode is not None:
                        if leader_exit_birth is None:
                            leader_exit_birth = _current_birth_cutoff()
                        if drain_deadline is None:
                            drain_deadline = now + 1
                        if output.fileno() not in [key.fd for key in selector.get_map().values()]:
                            return returncode
                        if now >= drain_deadline:
                            # A descendant still has the output pipe open.
                            return returncode
                    for key, _ in selector.select(0.2):
                        if key.fd == wake_r:
                            try:
                                os.read(wake_r, 64)
                            except OSError:
                                pass
                            continue
                        data = os.read(output.fileno(), 65536)
                        if data:
                            log.write(data)
                        else:
                            selector.unregister(output)
    finally:
        try:
            if process is not None and leader_birth:
                handles = _collect_run_targets(process.pid, leader_birth, leader_exit_birth)
                if process.poll() is None:
                    if deadline is None:
                        if leader_handle is not None:
                            _safe_signal(leader_handle, signal.SIGTERM)
                        for h in handles:
                            if h.pid != process.pid:
                                _safe_signal(h, signal.SIGTERM)
                        wait_budget = 15.0
                    else:
                        wait_budget = max(0.0, deadline - time.monotonic())
                    try:
                        process.wait(timeout=wait_budget)
                    except subprocess.TimeoutExpired:
                        pass
                # Re-collect after wait only up to leader exit; never blind-killpg reaped PIDs.
                if leader_exit_birth is None and process.poll() is not None:
                    leader_exit_birth = _current_birth_cutoff()
                for h in handles:
                    h.close()
                handles = _collect_run_targets(process.pid, leader_birth, leader_exit_birth)
                for h in reversed(handles):
                    _safe_signal(h, signal.SIGKILL)
                if process.poll() is None:
                    process.wait()
        finally:
            for h in handles:
                h.close()
            if leader_handle is not None:
                leader_handle.close()
            for fd in (wake_r, wake_w):
                try:
                    os.close(fd)
                except OSError:
                    pass


def _loop_script(arguments: list[str] | None) -> str:
    if not arguments:
        return ""
    if os.path.isabs(arguments[0]) and os.path.basename(arguments[0]) == "run-agentstack-mail.sh":
        return arguments[0]
    if os.path.basename(arguments[0]) not in _SHELL_BASENAMES:
        return ""
    for arg in arguments[1:]:
        if arg.startswith("-"):
            if "c" in arg[1:]:
                return ""
            continue
        if os.path.isabs(arg) and os.path.basename(arg) == "run-agentstack-mail.sh":
            return arg
        return ""
    return ""


def _parse_foreground_env(arguments: list[str] | None, service_root: Path) -> str:
    """Detect direct or Linux-shebang agentstack-mail-service foreground invocations."""
    if not arguments or len(arguments) < 4:
        return ""
    if _is_python_exe(arguments[0]) and os.path.isabs(arguments[1]) and os.path.basename(arguments[1]) == "agentstack-mail-service":
        entry = arguments[1]
        py_dir = Path(os.path.abspath(arguments[0])).parent
        entry_dir = Path(os.path.abspath(entry)).parent
        entry_real_dir = Path(os.path.realpath(entry)).parent
        if py_dir not in {entry_dir, entry_real_dir}:
            return ""
        rest = arguments[2:]
    elif os.path.isabs(arguments[0]) and os.path.basename(arguments[0]) == "agentstack-mail-service":
        rest = arguments[1:]
    else:
        return ""
    if not rest or rest[0] != "foreground":
        return ""
    for idx, arg in enumerate(rest[1:], start=1):
        if arg == "--env-file" and idx + 1 < len(rest):
            return rest[idx + 1]
        if arg.startswith("--env-file="):
            return arg.split("=", 1)[1]
    return ""


def _is_log_runner_argv(arguments: list[str] | None) -> str:
    if not arguments or len(arguments) < 5:
        return ""
    if not _is_python_exe(arguments[0]):
        return ""
    if not os.path.isabs(arguments[1]) or os.path.basename(arguments[1]) != "mail_log_runner.py":
        return ""
    if os.path.basename(arguments[3]) not in _SHELL_BASENAMES:
        return ""
    if not os.path.isabs(arguments[4]) or os.path.basename(arguments[4]) != "run-agentstack-mail.sh":
        return ""
    return arguments[4]


def _owns_render_artifact(
    raw_path: str,
    expected_name: str,
    trusted_service_root: Path,
    trusted_renders_root: Path | None,
    exact_target: Path | None,
) -> bool:
    """Strictly verify physical realpath containment under trusted service_root."""
    if not raw_path or not os.path.isabs(raw_path) or os.path.basename(raw_path) != expected_name:
        return False
    try:
        candidate = Path(raw_path)
        if candidate.is_symlink():
            return False
        resolved = Path(os.path.realpath(raw_path))
    except OSError:
        return False
    if resolved.name != expected_name:
        return False
    if exact_target is not None and resolved == exact_target:
        return True
    if trusted_renders_root is None:
        return False
    if not resolved.is_relative_to(trusted_service_root):
        return False
    return resolved.parent.parent == trusted_renders_root


def cleanup_managed_processes(
    *,
    service_root: Path,
    runner: str | None = None,
    keep_pid: int | None = None,
    include_service: bool = False,
) -> int:
    """Stop stale or orphaned Mail runners belonging strictly to this install."""
    records = _process_snapshot(with_candidate_argv=True)
    if records is None:
        print("Mail cleanup failed: cannot enumerate processes", file=sys.stderr)
        return 1

    try:
        trusted_root = Path(os.path.realpath(service_root))
        raw_renders = Path(service_root) / "renders"
        renders_candidate = Path(os.path.realpath(raw_renders))
        trusted_renders: Path | None = (
            renders_candidate
            if not raw_renders.is_symlink() and renders_candidate == trusted_root / "renders"
            else None
        )
        exact_runner: Path | None = None
        exact_env: Path | None = None
        if runner:
            runner_path = Path(runner)
            runner_real = Path(os.path.realpath(runner_path))
            runner_under_root = Path(os.path.abspath(runner_path)).is_relative_to(Path(os.path.abspath(service_root)))
            # Block symlink escapes when runner is inside service_root or under any renders/ tree.
            in_renders = len(runner_real.parts) >= 3 and runner_real.parts[-3] == "renders"
            if not runner_path.is_symlink() and not runner_path.parent.is_symlink():
                if runner_real.is_relative_to(trusted_root) or (not runner_under_root and not in_renders):
                    exact_runner = runner_real
                    env_path = runner_path.parent / "service.env"
                    if not env_path.is_symlink():
                        exact_env = Path(os.path.realpath(env_path))
    except OSError as exc:
        print(f"Mail cleanup failed: {exc}", file=sys.stderr)
        return 1

    excluded: set[int] = set()
    cursor = os.getpid()
    while cursor > 1 and cursor not in excluded:
        excluded.add(cursor)
        rec = records.get(cursor)
        cursor = rec.ppid if rec is not None else 0
    if keep_pid is not None and keep_pid > 1 and keep_pid in records:
        for rec in _walk_descendants(records, [keep_pid]):
            excluded.add(rec.pid)

    root_pids: list[int] = []
    for pid, rec in records.items():
        if pid in excluded or not rec.argv:
            continue
        runner_arg = _is_log_runner_argv(rec.argv)
        if runner_arg and _owns_render_artifact(runner_arg, "run-agentstack-mail.sh", trusted_root, trusted_renders, exact_runner):
            root_pids.append(pid)
            continue
        loop_path = _loop_script(rec.argv)
        if loop_path and _owns_render_artifact(loop_path, "run-agentstack-mail.sh", trusted_root, trusted_renders, exact_runner):
            root_pids.append(pid)
            continue
        if include_service:
            svc_env = _parse_foreground_env(rec.argv, trusted_root)
            if svc_env and _owns_render_artifact(svc_env, "service.env", trusted_root, trusted_renders, exact_env):
                root_pids.append(pid)

    if not root_pids:
        return 0

    tree_records = _walk_descendants(records, root_pids, excluded=excluded)
    handles: dict[int, _TargetHandle] = {}
    root_handles: list[_TargetHandle] = []
    sleep_handles: list[_TargetHandle] = []
    has_service_child = False
    try:
        for rec in tree_records:
            if rec.pid in excluded:
                continue
            handle = _acquire_handle(rec.pid, rec.birth, rec.argv)
            if handle is None:
                continue
            handles[rec.pid] = handle
            if rec.pid in root_pids:
                root_handles.append(handle)
            elif os.path.basename(rec.comm) == "sleep":
                sleep_handles.append(handle)
            if rec.comm.startswith("agentstack-mail") or (rec.argv and any("agentstack_mail" in a or "agentstack-mail" in a for a in rec.argv)):
                has_service_child = True

        if not root_handles and not handles:
            print("Mail cleanup failed: could not verify target process identities", file=sys.stderr)
            return 1

        for handle in root_handles:
            _safe_signal(handle, signal.SIGTERM)
        for handle in sleep_handles:
            _safe_signal(handle, signal.SIGTERM)

        grace = 12.0 if has_service_child else 3.0
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            if not any(_handle_alive(h) for h in handles.values()):
                return 0
            time.sleep(0.05)

        # Re-enumerate once before escalating to catch any child spawned while a root exited.
        fresh = _process_snapshot(with_candidate_argv=True)
        if fresh is None:
            print("Mail cleanup failed: cannot re-enumerate processes before SIGKILL", file=sys.stderr)
            return 1
        live_roots = [h.pid for h in root_handles if _handle_alive(h)]
        for rec in _walk_descendants(fresh, live_roots, excluded=excluded):
            if rec.pid not in handles:
                extra = _acquire_handle(rec.pid, rec.birth, rec.argv)
                if extra is not None:
                    handles[rec.pid] = extra

        for handle in root_handles:
            _safe_signal(handle, signal.SIGKILL)
        root_set = {h.pid for h in root_handles}
        for pid, handle in list(handles.items()):
            if pid not in root_set:
                _safe_signal(handle, signal.SIGKILL)

        kill_deadline = time.monotonic() + 3.0
        while time.monotonic() < kill_deadline:
            if not any(_handle_alive(h) for h in handles.values()):
                return 0
            time.sleep(0.05)

        survivors = [h.pid for h in handles.values() if _handle_alive(h)]
        if survivors:
            print(f"Mail cleanup failed: managed processes survived SIGKILL: {survivors}", file=sys.stderr)
            return 1
        return 0
    finally:
        for handle in handles.values():
            handle.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--cleanup", action="store_true")
    parser.add_argument("--service-root", type=Path)
    parser.add_argument("--runner")
    parser.add_argument("--keep-pid", type=int)
    parser.add_argument("--include-service", action="store_true")
    parser.add_argument("log", type=Path, nargs="?")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.cleanup:
        if args.service_root is None and not args.runner:
            parser.error("--cleanup requires --service-root or --runner")
        root = args.service_root or Path(args.runner).resolve().parent
        return cleanup_managed_processes(
            service_root=root,
            runner=args.runner,
            keep_pid=args.keep_pid,
            include_service=args.include_service,
        )
    if args.log is None:
        parser.error("missing log")
    if not args.check and not args.command:
        parser.error("missing command")
    if not args.check:
        try:
            os.setsid()
        except OSError as exc:
            if os.getsid(0) != os.getpid():
                print(f"Mail log runner ({args.log}): cannot detach session: {exc}", file=sys.stderr)
                return 1
    try:
        directory = os.open(args.log.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _check_directories(directory, str(args.log.parent))
            log = MailLog(directory, args.log.name)
            if args.check:
                log.check()
                return 0
            return run(log, args.command)
        finally:
            os.close(directory)
    except OSError as exc:
        print(f"Mail log runner ({args.log}): {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
