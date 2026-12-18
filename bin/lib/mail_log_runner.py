"""Run managed Mail with a byte-bounded, owner-private stdout/stderr log."""

from __future__ import annotations

import argparse
import ctypes
import errno
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import os
from pathlib import Path
import select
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
_DARWIN_KINFO_P_FLAG_OFFSET = 32
_DARWIN_P_WEXIT = 0x2000
_DARWIN_KINFO_P_STAT_OFFSET = 36
_DARWIN_SZOMB = 5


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
    argv_error: bool = False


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


def _is_strict_candidate_comm(comm: str) -> bool:
    name = os.path.basename(comm).lower()
    return name in _SHELL_BASENAMES or name.startswith(("run-agentstack-", "agentstack-mail", "mail_log_runner"))


def _is_python_exe(executable: str) -> bool:
    base = os.path.basename(executable)
    return base.startswith("python") or base.endswith("python3") or _framework_version_root(executable, require_app=True) is not None


def _parse_linux_stat_status(pid: int) -> tuple[str, tuple[int, int, int, str, str] | None]:
    try:
        raw_stat = Path(f"/proc/{pid}/stat").read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        return "gone", None
    except OSError as exc:
        return ("gone" if exc.errno in {errno.ESRCH, errno.ENOENT} else "error"), None
    try:
        head, tail = raw_stat.rsplit(b") ", 1)
        fields = tail.split()
        if fields[0] == b"Z":
            return "gone", None
        comm = head.split(b"(", 1)[1].decode("utf-8", "surrogateescape")
        return "ok", (int(fields[1]), int(fields[2]), int(fields[3]), f"linux:{fields[19].decode('ascii', 'ignore')}", comm)
    except (ValueError, IndexError):
        return "error", None


def _parse_linux_stat(pid: int) -> tuple[int, int, int, str, str] | None:
    status, parsed = _parse_linux_stat_status(pid)
    return parsed if status == "ok" else None


def _read_linux_cmdline_status(pid: int) -> tuple[str, list[str] | None]:
    try:
        raw_cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        return "gone", None
    except OSError as exc:
        return ("gone" if exc.errno in {errno.ESRCH, errno.ENOENT} else "error"), None
    if not raw_cmd:
        stat_status, _ = _parse_linux_stat_status(pid)
        return ("gone" if stat_status == "gone" else "empty"), None
    if raw_cmd.endswith(b"\0"):
        raw_cmd = raw_cmd[:-1]
    parts = [part.decode("utf-8", "surrogateescape") for part in raw_cmd.split(b"\0")]
    return ("ok", parts) if parts else ("empty", None)


def _darwin_process_start(pid: int) -> tuple[str, str | None]:
    """Return ('ok', birth) | ('gone', None) | ('error', None) via KERN_PROC_PID."""
    try:
        libc = ctypes.CDLL("/usr/lib/libSystem.dylib", use_errno=True)
        mib = (ctypes.c_int * 4)(1, 14, 1, pid)  # CTL_KERN, KERN_PROC, KERN_PROC_PID
        buf_len = 1024
        size = ctypes.c_size_t(buf_len)
        buf = ctypes.create_string_buffer(buf_len)
        ctypes.set_errno(0)
        if libc.sysctl(mib, 4, buf, ctypes.byref(size), None, 0) != 0:
            err = ctypes.get_errno()
            return ("gone" if err in {errno.ESRCH, errno.ENOENT} else "error"), None
        if size.value == 0:
            return "gone", None
        if size.value <= _DARWIN_KINFO_P_STAT_OFFSET or size.value > buf_len:
            return "error", None
        p_flag = struct.unpack_from("=i", buf.raw[:size.value], _DARWIN_KINFO_P_FLAG_OFFSET)[0]
        if buf.raw[_DARWIN_KINFO_P_STAT_OFFSET] == _DARWIN_SZOMB or (p_flag & _DARWIN_P_WEXIT):
            return "gone", None
        tv_sec, tv_usec = struct.unpack_from("=qi", buf.raw[:size.value], 0)
        if tv_sec <= 0 and tv_usec <= 0:
            return "error", None
        return "ok", f"darwin:{tv_sec}.{tv_usec:06d}"
    except (OSError, struct.error, ValueError):
        return "error", None


def _darwin_error_or_gone(pid: int) -> str:
    start_status, _ = _darwin_process_start(pid)
    return "gone" if start_status == "gone" else "error"


def _darwin_arguments_status(pid: int) -> tuple[str, list[str] | None]:
    """Return ('ok', argv) | ('gone', None) | ('error', None) via KERN_PROCARGS2."""
    limit = 1024 * 1024
    try:
        libc = ctypes.CDLL("/usr/lib/libSystem.dylib", use_errno=True)
        sysctl = libc.sysctl
        mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
        size = ctypes.c_size_t()
        ctypes.set_errno(0)
        if sysctl(mib, len(mib), None, ctypes.byref(size), None, 0) != 0:
            err = ctypes.get_errno()
            if err in {errno.ESRCH, errno.ENOENT}:
                return "gone", None
            return _darwin_error_or_gone(pid), None
        if not 4 < size.value <= limit:
            return _darwin_error_or_gone(pid), None
        buf_len = size.value
        buffer = ctypes.create_string_buffer(buf_len)
        ctypes.set_errno(0)
        if sysctl(mib, len(mib), buffer, ctypes.byref(size), None, 0) != 0:
            err = ctypes.get_errno()
            if err in {errno.ESRCH, errno.ENOENT}:
                return "gone", None
            return _darwin_error_or_gone(pid), None
        if not 4 < size.value <= buf_len:
            return _darwin_error_or_gone(pid), None
        data = buffer.raw[:size.value]
        argc = struct.unpack_from("=i", data)[0]
        if argc <= 0 or argc > 4096:
            return _darwin_error_or_gone(pid), None
        _, separator, rest = data[4:].partition(b"\0")
        if not separator:
            return _darwin_error_or_gone(pid), None
        stripped = rest.lstrip(b"\0")
        parts = stripped.split(b"\0", argc)
        if len(parts) < argc + 1:
            return _darwin_error_or_gone(pid), None
        return "ok", [part.decode("utf-8", "surrogateescape") for part in parts[:argc]]
    except (OSError, ValueError, OverflowError):
        return _darwin_error_or_gone(pid), None


def _darwin_arguments(pid: int) -> list[str] | None:
    status, argv = _darwin_arguments_status(pid)
    return argv if status == "ok" else None


def _read_birth(pid: int) -> str | None:
    if sys.platform == "linux" or Path("/proc").is_dir():
        parsed = _parse_linux_stat(pid)
        return parsed[3] if parsed is not None else None
    if sys.platform == "darwin":
        status, birth = _darwin_process_start(pid)
        return birth if status == "ok" else None
    return None


_DEFAULT_READ_BIRTH = _read_birth


def _read_birth_status(pid: int) -> tuple[str, str | None]:
    if _read_birth is not _DEFAULT_READ_BIRTH:
        birth = _read_birth(pid)
        return ("ok", birth) if birth else ("gone", None)
    if sys.platform == "linux" or Path("/proc").is_dir():
        status, parsed = _parse_linux_stat_status(pid)
        return status, (parsed[3] if status == "ok" and parsed is not None else None)
    if sys.platform == "darwin":
        return _darwin_process_start(pid)
    return "error", None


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


def _read_identity(pid: int, *, include_argv: bool = True) -> tuple[str, tuple[int, str, list[str] | None] | None]:
    """Return ('ok', (uid, birth, argv)) | ('gone', None) | ('error', None)."""
    if sys.platform == "linux" or Path("/proc").is_dir():
        entry = Path(f"/proc/{pid}")
        try:
            uid = entry.stat().st_uid
            raw_stat = (entry / "stat").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            return "gone", None
        except OSError as exc:
            return ("gone" if exc.errno in {errno.ESRCH, errno.ENOENT} else "error"), None
        try:
            fields = raw_stat.rsplit(b") ", 1)[1].split()
            if fields[0] == b"Z":
                return "gone", None
            birth = f"linux:{fields[19].decode('ascii', 'ignore')}"
        except (ValueError, IndexError):
            return "error", None
        if not include_argv:
            return "ok", (uid, birth, None)
        arg_status, argv = _read_linux_cmdline_status(pid)
        if arg_status == "error":
            stat_status, _ = _parse_linux_stat_status(pid)
            return ("gone" if stat_status == "gone" else "error"), None
        return ("gone" if arg_status == "gone" else "ok"), (
            uid, birth, argv if arg_status == "ok" else None
        )
    if sys.platform == "darwin":
        status, birth = _darwin_process_start(pid)
        if status != "ok" or birth is None:
            return status, None
        try:
            done = subprocess.run(
                ["/bin/ps", "-p", str(pid), "-o", "uid=,state="],
                capture_output=True, text=True, timeout=3,
                env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
            )
        except (OSError, subprocess.SubprocessError):
            return _darwin_error_or_gone(pid), None
        if done.returncode != 0:
            return ("gone" if not done.stdout.strip() else _darwin_error_or_gone(pid)), None
        parts = done.stdout.split()
        if not parts:
            return "gone", None
        if len(parts) < 2 or not parts[0].isdigit():
            return _darwin_error_or_gone(pid), None
        if parts[1].startswith("Z"):
            return "gone", None
        if not include_argv:
            return "ok", (int(parts[0]), birth, None)
        arg_status, argv = _darwin_arguments_status(pid)
        if arg_status in {"gone", "error"}:
            return arg_status, None
        return "ok", (int(parts[0]), birth, argv if arg_status == "ok" else None)
    return "error", None


_DEFAULT_READ_IDENTITY = _read_identity


def _read_target_identity(pid: int, *, include_argv: bool) -> tuple[str, tuple[int, str, list[str] | None] | None]:
    if include_argv or _read_identity is not _DEFAULT_READ_IDENTITY:
        return _read_identity(pid)
    return _read_identity(pid, include_argv=False)


def _process_snapshot(
    *,
    with_candidate_argv: bool = False,
    errors: dict[int, str] | None = None,
    known_pids: set[int] | frozenset[int] = frozenset(),
) -> dict[int, _ProcRecord] | None:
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
                st = entry.stat()
            except (FileNotFoundError, ProcessLookupError):
                continue
            except OSError as exc:
                if exc.errno not in {errno.ESRCH, errno.ENOENT} and errors is not None:
                    errors[pid] = "stat"
                continue
            if st.st_uid != uid:
                continue
            stat_status, parsed = _parse_linux_stat_status(pid)
            if stat_status == "gone":
                continue
            if stat_status != "ok" or parsed is None:
                if errors is not None:
                    errors[pid] = "stat"
                continue
            ppid, pgid, sid, birth, comm = parsed
            argv_error = False
            argv: list[str] | None = None
            if with_candidate_argv and _is_candidate_comm(comm):
                arg_status, argv = _read_linux_cmdline_status(pid)
                if arg_status == "gone":
                    continue
                argv_error = (arg_status == "error")
            records[pid] = _ProcRecord(
                pid=pid, ppid=ppid, pgid=pgid, sid=sid,
                birth=birth, comm=comm, argv=argv, argv_error=argv_error,
            )
        return records

    if sys.platform != "darwin":
        return None
    try:
        done = subprocess.run(
            ["/bin/ps", "-ww", "-axo", "pid=,ppid=,pgid=,uid=,state=,comm="],
            capture_output=True, text=True, timeout=5,
            env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    records = {}
    for line in done.stdout.splitlines():
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        if not all(p.isdigit() for p in parts[:4]):
            continue
        if int(parts[3]) != uid or parts[4].startswith("Z"):
            continue
        pid = int(parts[0])
        comm = parts[5].strip()
        try:
            sid = os.getsid(pid)
        except (ProcessLookupError, OSError) as exc:
            if isinstance(exc, ProcessLookupError) or exc.errno == errno.ESRCH or _darwin_error_or_gone(pid) == "gone":
                continue
            if errors is not None and (pid in known_pids or _is_strict_candidate_comm(comm)):
                errors[pid] = f"comm:{comm}"
            continue
        status, birth = _darwin_process_start(pid)
        if status == "gone":
            continue
        if status != "ok" or birth is None:
            if errors is not None and (pid in known_pids or _is_strict_candidate_comm(comm)):
                errors[pid] = f"comm:{comm}"
            continue
        argv_error = False
        argv = None
        if with_candidate_argv and _is_candidate_comm(comm):
            arg_status, argv = _darwin_arguments_status(pid)
            if arg_status == "gone":
                continue
            argv_error = (arg_status == "error")
        records[pid] = _ProcRecord(
            pid=pid, ppid=int(parts[1]), pgid=int(parts[2]), sid=sid,
            birth=birth, comm=comm, argv=argv, argv_error=argv_error,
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


def _framework_version_root(executable: str, *, require_app: bool = False) -> Path | None:
    """Return '.../Python.framework/Versions/<ver>' only for recognized Framework Python executables."""
    if not executable or not os.path.isabs(executable):
        return None
    try:
        resolved = Path(os.path.realpath(executable))
    except OSError:
        return None
    parts = resolved.parts
    for idx in range(len(parts) - 3):
        if parts[idx] == "Python.framework" and parts[idx + 1] == "Versions" and parts[idx + 2]:
            tail = parts[idx + 3 :]
            is_app = tail == ("Resources", "Python.app", "Contents", "MacOS", "Python")
            is_bin = len(tail) == 2 and tail[0] == "bin" and (tail[1].startswith("python") or tail[1].endswith("python3"))
            if is_app or (not require_app and is_bin):
                return Path(*parts[: idx + 3])
    return None


def _shebang_interpreter(entry: Path) -> str:
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(entry, flags)
    except OSError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return ""
        head = os.read(fd, 256)
    except OSError:
        return ""
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    first_line = head.splitlines()[0] if head else b""
    if not first_line.startswith(b"#!"):
        return ""
    tokens = first_line[2:].decode("utf-8", "surrogateescape").strip().split()
    return tokens[0] if tokens else ""


def _entry_matches_interpreter(py_exec: str, entry: str) -> bool:
    if not (_is_python_exe(py_exec) and os.path.isabs(entry)):
        return False
    try:
        py_dir = Path(os.path.abspath(py_exec)).parent
        entry_path = Path(os.path.abspath(entry))
        entry_dir = entry_path.parent
        entry_real_dir = Path(os.path.realpath(entry)).parent
    except OSError:
        return False
    if py_dir in {entry_dir, entry_real_dir}:
        return True
    fw_root = _framework_version_root(py_exec, require_app=True)
    if fw_root is None:
        return False
    shebang = _shebang_interpreter(entry_path)
    if not (shebang and os.path.isabs(shebang) and _is_python_exe(shebang)):
        return False
    try:
        shebang_dir = Path(os.path.abspath(shebang)).parent
    except OSError:
        return False
    if shebang_dir not in {entry_dir, entry_real_dir}:
        return False
    return _framework_version_root(shebang) == fw_root


def _parse_foreground_options(
    arguments: list[str] | None,
    *,
    verify_interpreter: bool = True,
) -> tuple[str, str, str, str] | None:
    """Return (env_file, server_executable, fresh_config, fresh_port) for foreground invocations."""
    if not arguments or len(arguments) < 4:
        return None
    needs_shebang_check = False
    if _is_python_exe(arguments[0]) and os.path.isabs(arguments[1]) and os.path.basename(arguments[1]) == "agentstack-mail-service":
        needs_shebang_check = True
        rest = arguments[2:]
    elif os.path.isabs(arguments[0]) and os.path.basename(arguments[0]) == "agentstack-mail-service":
        rest = arguments[1:]
    else:
        return None
    if not rest or rest[0] != "foreground":
        return None
    opts: dict[str, str] = {}
    idx = 1
    while idx < len(rest):
        arg = rest[idx]
        for key in ("--env-file", "--server-executable", "--fresh-config", "--fresh-port"):
            if arg == key and idx + 1 < len(rest):
                opts[key] = rest[idx + 1]
                idx += 1
                break
            if arg.startswith(f"{key}="):
                opts[key] = arg.split("=", 1)[1]
                break
        idx += 1
    env_file = opts.get("--env-file", "")
    if not env_file:
        return None
    if verify_interpreter and needs_shebang_check and not _entry_matches_interpreter(arguments[0], arguments[1]):
        return None
    return (
        env_file,
        opts.get("--server-executable", ""),
        opts.get("--fresh-config", ""),
        opts.get("--fresh-port", ""),
    )


def _matches_same_venv_python(child_exec: str, server_exec: str) -> bool:
    if not child_exec or not server_exec or not os.path.isabs(child_exec) or not os.path.isabs(server_exec):
        return False
    if not (_is_python_exe(child_exec) and _is_python_exe(server_exec)):
        return False
    # Resolve only the parent directory so venv/bin/python symlinks do not collapse
    # onto the base system interpreter shared by unrelated processes.
    try:
        child_dir = Path(os.path.realpath(os.path.dirname(child_exec)))
        server_dir = Path(os.path.realpath(os.path.dirname(server_exec)))
    except OSError:
        return False
    if child_dir == server_dir and os.path.basename(child_exec) == os.path.basename(server_exec):
        return True
    fw_root = _framework_version_root(child_exec, require_app=True)
    return fw_root is not None and _framework_version_root(server_exec) == fw_root


def _matches_fresh_server(
    child_argv: list[str] | None,
    server_exec: str,
    fresh_config: str,
    fresh_port: str,
) -> bool:
    if not child_argv or not fresh_config or not fresh_port or not os.path.isabs(fresh_config):
        return False
    if len(child_argv) < 8:
        return False
    if not _matches_same_venv_python(child_argv[0], server_exec):
        return False
    if child_argv[1:4] != ["-m", "agentstack_mail.fresh_cli", "serve"]:
        return False
    cfg_arg = ""
    port_arg = ""
    idx = 4
    while idx < len(child_argv):
        arg = child_argv[idx]
        if arg == "--config" and idx + 1 < len(child_argv):
            cfg_arg = child_argv[idx + 1]
            idx += 2
        elif arg.startswith("--config="):
            cfg_arg = arg.split("=", 1)[1]
            idx += 1
        elif arg == "--port" and idx + 1 < len(child_argv):
            port_arg = child_argv[idx + 1]
            idx += 2
        elif arg.startswith("--port="):
            port_arg = arg.split("=", 1)[1]
            idx += 1
        else:
            return False
    if not cfg_arg or port_arg != fresh_port or not os.path.isabs(cfg_arg):
        return False
    try:
        return os.path.realpath(cfg_arg) == os.path.realpath(fresh_config)
    except OSError:
        return False


def _matches_server_executable(child_argv: list[str] | None, server_exec: str) -> bool:
    if not child_argv or not server_exec or not os.path.isabs(server_exec):
        return False
    if _is_python_exe(server_exec):
        return False
    try:
        expected_real = Path(os.path.realpath(server_exec))
    except OSError:
        return False
    if os.path.isabs(child_argv[0]):
        try:
            if Path(os.path.realpath(child_argv[0])) == expected_real:
                return True
        except OSError:
            pass
    if _is_python_exe(child_argv[0]) and len(child_argv) >= 2 and os.path.isabs(child_argv[1]):
        try:
            if Path(os.path.realpath(child_argv[1])) == expected_real and _entry_matches_interpreter(child_argv[0], child_argv[1]):
                return True
        except OSError:
            pass
    return False


def _is_managed_cross_session_child(
    parent: _ProcRecord,
    child: _ProcRecord,
    *,
    service_root: Path | None,
    trusted_renders: Path | None,
    exact_runner: Path | None,
    exact_env: Path | None,
    require_owned_env: bool,
) -> bool:
    """Only cross sessions for run-agentstack-mail.sh or verified Mail server executables."""
    if not child.argv:
        return False
    if _is_log_runner_argv(parent.argv):
        loop_path = _loop_script(child.argv)
        if not loop_path:
            return False
        if service_root is not None:
            return _owns_render_artifact(loop_path, "run-agentstack-mail.sh", service_root, trusted_renders, exact_runner)
        return os.path.basename(loop_path) == "run-agentstack-mail.sh"
    opts = _parse_foreground_options(parent.argv, verify_interpreter=False)
    if not opts:
        return False
    svc_env, server_exec, fresh_config, fresh_port = opts
    if require_owned_env:
        if service_root is None or not _owns_render_artifact(svc_env, "service.env", service_root, trusted_renders, exact_env):
            return False
    if parent.argv and _is_python_exe(parent.argv[0]) and not _entry_matches_interpreter(parent.argv[0], parent.argv[1]):
        return False
    if fresh_config or fresh_port:
        return _matches_fresh_server(child.argv, server_exec, fresh_config, fresh_port)
    return _matches_server_executable(child.argv, server_exec)


def _walk_descendants(
    records: dict[int, _ProcRecord],
    roots: list[int],
    *,
    excluded: set[int] = frozenset(),  # type: ignore[assignment]
    restrict_cross_session: bool = False,
    service_root: Path | None = None,
    trusted_renders: Path | None = None,
    exact_runner: Path | None = None,
    exact_env: Path | None = None,
    require_owned_env: bool = False,
    unverified: list[int] | None = None,
) -> list[_ProcRecord]:
    children_by_ppid: dict[int, list[_ProcRecord]] = {}
    for rec in records.values():
        children_by_ppid.setdefault(rec.ppid, []).append(rec)
    result: list[_ProcRecord] = []
    seen: set[int] = set()
    queue: list[tuple[_ProcRecord, int]] = [
        (records[pid], records[pid].sid) for pid in roots if pid in records and pid not in excluded
    ]
    while queue:
        cur, session_sid = queue.pop(0)
        if cur.pid in seen or cur.pid in excluded:
            continue
        seen.add(cur.pid)
        result.append(cur)
        for child in children_by_ppid.get(cur.pid, ()):
            if child.pid in excluded or not _birth_not_before(child.birth, cur.birth):
                continue
            next_sid = session_sid
            if restrict_cross_session and child.sid != session_sid:
                if child.argv_error:
                    if unverified is not None and (
                        _is_log_runner_argv(cur.argv) or _parse_foreground_options(cur.argv, verify_interpreter=False) is not None
                    ):
                        unverified.append(child.pid)
                    continue
                if not _is_managed_cross_session_child(
                    cur, child,
                    service_root=service_root,
                    trusted_renders=trusted_renders,
                    exact_runner=exact_runner,
                    exact_env=exact_env,
                    require_owned_env=require_owned_env,
                ):
                    continue
                next_sid = child.sid
            elif child.argv_error and unverified is not None:
                unverified.append(child.pid)
            queue.append((child, next_sid))
    return result


def _open_pidfd(pid: int) -> tuple[str, int | None]:
    if sys.platform == "linux" and hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        try:
            return "ok", os.pidfd_open(pid)
        except ProcessLookupError:
            return "gone", None
        except OSError as exc:
            return ("gone" if exc.errno in {errno.ESRCH, errno.ENOENT} else "error"), None
    return "error", None


def _acquire_handle(
    pid: int,
    expected_birth: str,
    expected_argv: list[str] | None = None,
) -> tuple[str, _TargetHandle | None]:
    """Bind a fail-closed handle: ('ok', handle) | ('gone', None) | ('changed', None) | ('error', None)."""
    if not expected_birth:
        return "error", None
    linux_mode = sys.platform == "linux" or Path("/proc").is_dir()
    fd: int | None = None
    if linux_mode:
        fd_status, fd = _open_pidfd(pid)
        if fd_status != "ok" or fd is None:
            return fd_status, None
    id_status, ident = _read_target_identity(pid, include_argv=expected_argv is not None)
    if id_status != "ok" or ident is None:
        if fd is not None:
            os.close(fd)
        return id_status, None
    uid, actual_birth, actual_argv = ident
    if uid != os.getuid() or actual_birth != expected_birth:
        if fd is not None:
            os.close(fd)
        return "changed", None
    if expected_argv is not None and actual_argv != expected_argv:
        if fd is not None:
            os.close(fd)
        return "changed", None
    return "ok", _TargetHandle(pid=pid, birth=expected_birth, argv=expected_argv, pidfd=fd)


def _handle_status(handle: _TargetHandle) -> str:
    """Return 'alive' | 'gone' | 'unknown' without reading argv."""
    if handle.pidfd is not None and (sys.platform == "linux" or Path("/proc").is_dir()):
        try:
            readable, _, _ = select.select([handle.pidfd], [], [], 0)
            return "gone" if readable else "alive"
        except (OSError, ValueError):
            pass
    if sys.platform == "linux" or Path("/proc").is_dir():
        try:
            raw_stat = Path(f"/proc/{handle.pid}/stat").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            return "gone"
        except OSError as exc:
            return "gone" if exc.errno in {errno.ESRCH, errno.ENOENT} else "unknown"
        try:
            fields = raw_stat.rsplit(b") ", 1)[1].split()
            if fields[0] == b"Z":
                return "gone"
            actual = f"linux:{fields[19].decode('ascii', 'ignore')}"
            return "alive" if actual == handle.birth else "gone"
        except (ValueError, IndexError):
            return "unknown"
    if sys.platform == "darwin":
        status, actual = _darwin_process_start(handle.pid)
        if status == "gone":
            return "gone"
        if status == "error" or actual is None:
            return "unknown"
        return "alive" if actual == handle.birth else "gone"
    return "unknown"


def _safe_signal(handle: _TargetHandle, signum: int) -> str:
    """Verify birth/identity right before signaling; returns 'ok' | 'gone' | 'changed' | 'error'."""
    id_status, ident = _read_target_identity(handle.pid, include_argv=handle.argv is not None)
    if id_status != "ok" or ident is None:
        return id_status
    uid, actual_birth, actual_argv = ident
    if uid != os.getuid() or actual_birth != handle.birth:
        return "changed"
    if handle.argv is not None and actual_argv != handle.argv:
        return "changed"
    if handle.pidfd is not None:
        try:
            signal.pidfd_send_signal(handle.pidfd, signum)
            return "ok"
        except ProcessLookupError:
            return "gone"
        except OSError:
            return "error"
    if sys.platform == "darwin":
        try:
            os.kill(handle.pid, signum)
            return "ok"
        except ProcessLookupError:
            return "gone"
        except OSError:
            return "error"
    return "error"


def _collect_run_targets(
    leader_pid: int,
    leader_birth: str,
    cutoff_birth: str | None,
    existing: dict[int, _TargetHandle] | None = None,
    errors: list[int] | None = None,
) -> dict[int, _TargetHandle]:
    """Collect verified child/session targets, preserving existing handles and excluding reused leader PIDs."""
    handles: dict[int, _TargetHandle] = dict(existing or {})
    enum_errors: dict[int, str] = {}
    records = _process_snapshot(
        with_candidate_argv=True,
        errors=enum_errors,
        known_pids={leader_pid, *handles.keys()},
    )
    if records is None:
        if errors is not None:
            errors.append(leader_pid)
        return handles
    def record_unverified_if_live(pid: int, existing_handle: _TargetHandle | None = None) -> None:
        if errors is None or pid == os.getpid():
            return
        if existing_handle is not None and _handle_status(existing_handle) == "gone":
            return
        if _read_target_identity(pid, include_argv=False)[0] == "gone":
            return
        errors.append(pid)

    leader_rec = records.get(leader_pid)
    if leader_rec is not None and leader_rec.birth != leader_birth:
        return handles
    if leader_rec is None and leader_pid in enum_errors:
        record_unverified_if_live(leader_pid, handles.get(leader_pid))
    for known_pid in list(handles):
        if known_pid in enum_errors:
            record_unverified_if_live(known_pid, handles.get(known_pid))

    candidates: dict[int, _ProcRecord] = {}
    if leader_rec is not None:
        walk_errors: list[int] = []
        for rec in _walk_descendants(
            records,
            [leader_pid],
            restrict_cross_session=True,
            unverified=walk_errors,
        ):
            if rec.argv_error:
                record_unverified_if_live(rec.pid, handles.get(rec.pid))
            candidates[rec.pid] = rec
        for err_pid in walk_errors:
            record_unverified_if_live(err_pid, handles.get(err_pid))
    for rec in records.values():
        if rec.pid == os.getpid():
            continue
        if rec.sid == leader_pid and _birth_not_before(rec.birth, leader_birth):
            if cutoff_birth is None or _birth_not_before(cutoff_birth, rec.birth):
                if rec.argv_error:
                    record_unverified_if_live(rec.pid, handles.get(rec.pid))
                candidates[rec.pid] = rec
    for err_pid, kind in enum_errors.items():
        if err_pid not in candidates and err_pid != os.getpid() and err_pid != leader_pid and err_pid not in handles:
            if kind == "stat" or kind.startswith("comm:"):
                record_unverified_if_live(err_pid)
    for rec in candidates.values():
        if rec.pid in handles:
            continue
        status, handle = _acquire_handle(rec.pid, rec.birth, rec.argv)
        if status == "ok" and handle is not None:
            handles[rec.pid] = handle
        elif status == "error" and errors is not None:
            errors.append(rec.pid)
    return handles


def _wait_handles_gone(
    handles: Iterable[_TargetHandle],
    timeout_s: float,
    poll_interval: float = 0.05,
) -> bool:
    handle_list = list(handles)
    if not handle_list:
        return True
    deadline = time.monotonic() + timeout_s
    while True:
        if all(_handle_status(h) == "gone" for h in handle_list):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(poll_interval, remaining))


def run(log: MailLog, command: list[str]) -> int:
    """Forward stop signals, drain both streams, and reap the runner."""
    process: subprocess.Popen[bytes] | None = None
    leader_handle: _TargetHandle | None = None
    leader_birth = ""
    leader_exit_birth: str | None = None
    stop_signum: int | None = None
    deadline: float | None = None
    cleanup_error = False
    exit_code = 0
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
            try:
                os.write(wake_w, b"x")
            except OSError:
                pass

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, stop)
    handles: dict[int, _TargetHandle] = {}

    def collect_into_handles(cutoff: str | None) -> None:
        nonlocal handles, cleanup_error
        if process is None or not leader_birth:
            return
        collect_errors: list[int] = []
        handles = _collect_run_targets(
            process.pid,
            leader_birth,
            cutoff,
            handles,
            errors=collect_errors,
        )
        if collect_errors:
            cleanup_error = True

    try:
        with log.open():
            if deadline is not None:
                return 0
            process = subprocess.Popen(command, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            birth_status, raw_birth = _read_birth_status(process.pid)
            leader_birth = raw_birth or ""
            if leader_birth:
                acq_status, leader_handle = _acquire_handle(process.pid, leader_birth)
                if acq_status == "ok" and leader_handle is not None:
                    handles[process.pid] = leader_handle
                elif acq_status == "error" and process.poll() is None:
                    recheck_status, _ = _read_birth_status(process.pid)
                    if recheck_status != "gone":
                        cleanup_error = True
            elif birth_status != "gone" and process.poll() is None:
                cleanup_error = True
            drain_deadline = None
            stop_sent = False
            output = process.stdout
            assert output is not None
            with output, selectors.DefaultSelector() as selector:
                selector.register(output, selectors.EVENT_READ)
                selector.register(wake_r, selectors.EVENT_READ)
                while True:
                    if stop_signum is not None and not stop_sent:
                        stop_sent = True
                        collect_into_handles(None)
                        for h in list(handles.values()):
                            if _safe_signal(h, stop_signum) == "error":
                                cleanup_error = True
                    now = time.monotonic()
                    if deadline is not None and now >= deadline:
                        exit_code = 1
                        break
                    returncode = process.poll()
                    if returncode is not None:
                        if leader_exit_birth is None:
                            leader_exit_birth = _current_birth_cutoff()
                        if drain_deadline is None:
                            drain_deadline = now + 1
                        if output.fileno() not in [key.fd for key in selector.get_map().values()]:
                            exit_code = returncode
                            break
                        if now >= drain_deadline:
                            # A descendant still has the output pipe open.
                            exit_code = returncode
                            break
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
            if process is not None:
                if leader_birth:
                    collect_into_handles(leader_exit_birth)
                if process.poll() is None:
                    if deadline is None:
                        for h in list(handles.values()):
                            if _safe_signal(h, signal.SIGTERM) == "error":
                                if not (h.pid == process.pid and process.poll() is not None) and _handle_status(h) != "gone":
                                    cleanup_error = True
                        wait_budget = 15.0
                    else:
                        wait_budget = max(0.0, deadline - time.monotonic())
                    try:
                        process.wait(timeout=wait_budget)
                    except subprocess.TimeoutExpired:
                        pass
                if leader_exit_birth is None and process.poll() is not None:
                    leader_exit_birth = _current_birth_cutoff()
                if leader_birth:
                    collect_into_handles(leader_exit_birth)
                for h in reversed(list(handles.values())):
                    if _safe_signal(h, signal.SIGKILL) == "error":
                        if not (h.pid == process.pid and process.poll() is not None) and _handle_status(h) != "gone":
                            cleanup_error = True
                if process.poll() is None:
                    try:
                        process.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        cleanup_error = True
                if process.poll() is None:
                    cleanup_error = True
                if not _wait_handles_gone(handles.values(), 0.5, 0.02):
                    cleanup_error = True
        finally:
            for h in handles.values():
                h.close()
            if leader_handle is not None:
                leader_handle.close()
            for fd in (wake_r, wake_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
    return 1 if cleanup_error else exit_code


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
    enum_errors: dict[int, str] = {}
    records = _process_snapshot(with_candidate_argv=True, errors=enum_errors)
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

    unverified_enum: list[int] = [pid for pid in enum_errors if pid not in excluded]
    root_pids: list[int] = []
    for pid, rec in records.items():
        if pid in excluded:
            continue
        if rec.argv_error:
            if _is_strict_candidate_comm(rec.comm):
                unverified_enum.append(pid)
            continue
        if not rec.argv:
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
            opts = _parse_foreground_options(rec.argv, verify_interpreter=False)
            if opts and _owns_render_artifact(opts[0], "service.env", trusted_root, trusted_renders, exact_env):
                if not _is_python_exe(rec.argv[0]) or _entry_matches_interpreter(rec.argv[0], rec.argv[1]):
                    root_pids.append(pid)

    if not root_pids:
        if unverified_enum:
            print(f"Mail cleanup failed: could not inspect candidate processes: {unverified_enum}", file=sys.stderr)
            return 1
        return 0

    def walk_owned(
        snapshot: dict[int, _ProcRecord],
        roots: list[int],
        walk_errors: list[int] | None = None,
    ) -> list[_ProcRecord]:
        return _walk_descendants(
            snapshot,
            roots,
            excluded=excluded,
            restrict_cross_session=True,
            service_root=trusted_root,
            trusted_renders=trusted_renders,
            exact_runner=exact_runner,
            exact_env=exact_env,
            require_owned_env=True,
            unverified=walk_errors,
        )

    handles: dict[int, _TargetHandle] = {}
    root_handles: list[_TargetHandle] = []
    sleep_handles: list[_TargetHandle] = []
    has_service_child = False
    acquire_errors: list[int] = list(unverified_enum)
    signal_errors: list[int] = []
    tree_records = walk_owned(records, root_pids, acquire_errors)

    try:
        for rec in tree_records:
            if rec.pid in excluded:
                continue
            if rec.argv_error:
                acquire_errors.append(rec.pid)
                continue
            acq_status, handle = _acquire_handle(rec.pid, rec.birth, rec.argv)
            if acq_status == "gone":
                continue
            if acq_status != "ok" or handle is None:
                acquire_errors.append(rec.pid)
                continue
            handles[rec.pid] = handle
            if rec.pid in root_pids:
                root_handles.append(handle)
            elif os.path.basename(rec.comm) == "sleep":
                sleep_handles.append(handle)
            if rec.comm.startswith("agentstack-mail") or (rec.argv and any("agentstack_mail" in a or "agentstack-mail" in a for a in rec.argv)):
                has_service_child = True

        if acquire_errors and not handles:
            print(f"Mail cleanup failed: could not verify target process identities: {acquire_errors}", file=sys.stderr)
            return 1

        for handle in root_handles:
            if _safe_signal(handle, signal.SIGTERM) in {"changed", "error"}:
                signal_errors.append(handle.pid)
        for handle in sleep_handles:
            if _safe_signal(handle, signal.SIGTERM) in {"changed", "error"}:
                signal_errors.append(handle.pid)

        grace = 12.0 if has_service_child else 3.0
        if _wait_handles_gone(handles.values(), grace):
            if acquire_errors or signal_errors:
                print(f"Mail cleanup failed: unverified targets {acquire_errors + signal_errors}", file=sys.stderr)
                return 1
            return 0

        # Re-enumerate once before escalating to catch any child spawned while a root exited.
        fresh_errors: dict[int, str] = {}
        fresh = _process_snapshot(with_candidate_argv=True, errors=fresh_errors, known_pids=set(handles))
        if fresh is None:
            print("Mail cleanup failed: cannot re-enumerate processes before SIGKILL", file=sys.stderr)
            return 1
        for err_pid in fresh_errors:
            if err_pid not in excluded:
                acquire_errors.append(err_pid)
        live_roots = [h.pid for h in root_handles if _handle_status(h) == "alive"]
        for rec in walk_owned(fresh, live_roots, acquire_errors):
            if rec.pid not in handles:
                if rec.argv_error:
                    acquire_errors.append(rec.pid)
                    continue
                acq_status, extra = _acquire_handle(rec.pid, rec.birth, rec.argv)
                if acq_status == "ok" and extra is not None:
                    handles[rec.pid] = extra
                elif acq_status in {"changed", "error"}:
                    acquire_errors.append(rec.pid)

        for handle in root_handles:
            if _safe_signal(handle, signal.SIGKILL) in {"changed", "error"}:
                signal_errors.append(handle.pid)
        root_set = {h.pid for h in root_handles}
        for pid, handle in list(handles.items()):
            if pid not in root_set:
                if _safe_signal(handle, signal.SIGKILL) in {"changed", "error"}:
                    signal_errors.append(handle.pid)

        _wait_handles_gone(handles.values(), 3.0)
        unverified = [h.pid for h in handles.values() if _handle_status(h) != "gone"]
        if unverified or acquire_errors or signal_errors:
            print(f"Mail cleanup failed: unresolved targets {unverified + acquire_errors + signal_errors}", file=sys.stderr)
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
