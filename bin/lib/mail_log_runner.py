"""Run managed Mail with a byte-bounded, owner-private stdout/stderr log."""

from __future__ import annotations

import argparse
import ctypes
import errno
from collections.abc import Iterator
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import selectors
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
from typing import BinaryIO

_SHELL_BASENAMES = frozenset({"sh", "bash", "zsh", "dash", "ksh"})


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


def _collect_descendants(root_pid: int) -> list[int]:
    """Return descendant PIDs of root_pid from /proc when available."""
    proc = Path("/proc")
    if not proc.is_dir():
        return []
    children_by_ppid: dict[int, list[int]] = {}
    uid = os.getuid()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            if entry.stat().st_uid != uid:
                continue
            raw_stat = (entry / "stat").read_bytes()
            fields = raw_stat.rsplit(b") ", 1)[1].split()
            if fields[0] == b"Z":
                continue
            ppid = int(fields[1])
        except (OSError, ValueError, IndexError):
            continue
        children_by_ppid.setdefault(ppid, []).append(pid)
    descendants: list[int] = []
    queue = list(children_by_ppid.get(root_pid, ()))
    seen = {root_pid}
    while queue:
        pid = queue.pop(0)
        if pid in seen:
            continue
        seen.add(pid)
        descendants.append(pid)
        queue.extend(children_by_ppid.get(pid, ()))
    return descendants


def _signal_group(pid: int, signum: int) -> None:
    try:
        os.killpg(pid, signum)
    except ProcessLookupError:
        pass
    except PermissionError:
        try:
            os.kill(pid, signum)
        except ProcessLookupError:
            pass


def run(log: MailLog, command: list[str]) -> int:
    """Forward stop signals, drain both streams, and reap the runner."""
    process = None
    deadline = None

    def stop(signum: int, _frame: object) -> None:
        nonlocal deadline
        if deadline is None:
            # The Mail service gets up to 10 seconds for graceful shutdown;
            # allow margin for the wrapper shell to exit cleanly too.
            deadline = time.monotonic() + 15
            if process is not None:
                _signal_group(process.pid, signum)

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, stop)
    try:
        with log.open():
            if deadline is not None:
                return 0
            process = subprocess.Popen(command, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            if deadline is not None:
                _signal_group(process.pid, signal.SIGTERM)
            drain_deadline = None
            output = process.stdout
            assert output is not None
            with output, selectors.DefaultSelector() as selector:
                selector.register(output, selectors.EVENT_READ)
                while True:
                    now = time.monotonic()
                    if deadline is not None and now >= deadline:
                        return 1
                    returncode = process.poll()
                    if returncode is not None:
                        if drain_deadline is None:
                            drain_deadline = now + 1
                        if not selector.get_map():
                            return returncode
                        if now >= drain_deadline:
                            # A descendant still has the output pipe open.
                            return returncode
                    if selector.select(0.2):
                        data = os.read(output.fileno(), 65536)
                        if data:
                            log.write(data)
                        else:
                            selector.unregister(output)
    finally:
        if process is not None:
            descendants = _collect_descendants(process.pid)
            if process.poll() is None:
                if deadline is None:
                    _signal_group(process.pid, signal.SIGTERM)
                    wait_budget = 15.0
                else:
                    wait_budget = max(0.0, deadline - time.monotonic())
                try:
                    process.wait(timeout=wait_budget)
                except subprocess.TimeoutExpired:
                    pass
            # The leader may have exited after a descendant closed its pipes.
            # The child group still belongs to this runner on every exit path.
            _signal_group(process.pid, signal.SIGKILL)
            process.wait()
            for child_pid in reversed(descendants):
                if child_pid == process.pid:
                    continue
                try:
                    os.kill(child_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def _canonical_path(raw: str) -> str:
    try:
        return os.path.realpath(raw)
    except OSError:
        return os.path.normpath(os.path.abspath(raw))


def _norm_path(raw: str) -> str:
    return os.path.normpath(os.path.abspath(raw))


def _darwin_arguments(pid: int) -> list[str] | None:
    import struct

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


def _process_table() -> list[tuple[int, int, int, str, list[str]]] | None:
    """Return (pid, ppid, pgid, birth_token, argv) rows for this UID."""
    uid = os.getuid()
    proc = Path("/proc")
    if proc.is_dir():
        rows: list[tuple[int, int, int, str, list[str]]] = []
        for entry in proc.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                if entry.stat().st_uid != uid:
                    continue
                raw_stat = (entry / "stat").read_bytes()
                fields = raw_stat.rsplit(b") ", 1)[1].split()
                if fields[0] == b"Z":
                    continue
                ppid = int(fields[1])
                pgid = int(fields[2])
                birth = f"linux:{fields[19].decode('ascii', 'ignore')}"
                raw_cmd = (entry / "cmdline").read_bytes()
            except (OSError, ValueError, IndexError):
                continue
            if not raw_cmd:
                continue
            if raw_cmd.endswith(b"\0"):
                raw_cmd = raw_cmd[:-1]
            argv = [part.decode("utf-8", "surrogateescape") for part in raw_cmd.split(b"\0")]
            if argv:
                rows.append((pid, ppid, pgid, birth, argv))
        return rows

    ps_bin = "/bin/ps" if sys.platform == "darwin" else shutil.which("ps")
    if not ps_bin:
        return None
    try:
        done = subprocess.run(
            [ps_bin, "-ww", "-axo", "pid=,ppid=,pgid=,uid=,state=,command="],
            capture_output=True, text=True, timeout=5,
            env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    rows = []
    for line in done.stdout.splitlines():
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        if not (parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit() and parts[3].isdigit()):
            continue
        if int(parts[3]) != uid or parts[4].startswith("Z"):
            continue
        pid = int(parts[0])
        argv = _darwin_arguments(pid) if sys.platform == "darwin" else None
        if not argv:
            try:
                argv = shlex.split(parts[5])
            except ValueError:
                continue
        if argv:
            rows.append((pid, int(parts[1]), int(parts[2]), "", argv))
    return rows


def _loop_script(arguments: list[str]) -> str:
    if not arguments:
        return ""
    argv = list(arguments)
    if len(argv) == 1 and " " in argv[0]:
        try:
            argv = shlex.split(argv[0])
        except ValueError:
            return ""
    if not argv:
        return ""
    if os.path.isabs(argv[0]) and os.path.basename(argv[0]) == "run-agentstack-mail.sh":
        return argv[0]
    if os.path.basename(argv[0]) not in _SHELL_BASENAMES:
        return ""
    for arg in argv[1:]:
        if arg.startswith("-"):
            if "c" in arg[1:]:
                return ""
            continue
        if os.path.isabs(arg) and os.path.basename(arg) == "run-agentstack-mail.sh":
            return arg
        return ""
    return ""


def _service_env_arg(arguments: list[str]) -> str:
    if len(arguments) < 4:
        return ""
    if os.path.basename(arguments[0]) != "agentstack-mail-service" or arguments[1] != "foreground":
        return ""
    for idx, arg in enumerate(arguments[2:], start=2):
        if arg == "--env-file" and idx + 1 < len(arguments):
            return arguments[idx + 1]
        if arg.startswith("--env-file="):
            return arg.split("=", 1)[1]
    return ""


def _is_log_runner_argv(arguments: list[str]) -> str:
    if len(arguments) < 5:
        return ""
    exe = os.path.basename(arguments[0])
    if not (exe.startswith("python") or exe.endswith("python3")
            or "/Python.framework/" in arguments[0]):
        return ""
    if not os.path.isabs(arguments[1]) or os.path.basename(arguments[1]) != "mail_log_runner.py":
        return ""
    if os.path.basename(arguments[3]) not in _SHELL_BASENAMES:
        return ""
    if not os.path.isabs(arguments[4]) or os.path.basename(arguments[4]) != "run-agentstack-mail.sh":
        return ""
    return arguments[4]


def cleanup_managed_processes(
    *,
    service_root: Path,
    runner: str | None = None,
    keep_pid: int | None = None,
    include_service: bool = False,
) -> int:
    """Stop stale or orphaned Mail runners belonging strictly to this install."""
    rows = _process_table()
    if rows is None:
        return 0

    renders_roots = {
        _norm_path(os.path.join(service_root, "renders")),
        _canonical_path(os.path.join(service_root, "renders")),
    }
    runner_targets: set[str] = set()
    env_targets: set[str] = set()
    if runner:
        runner_targets.update((_norm_path(runner), _canonical_path(runner)))
        env_path = os.path.join(os.path.dirname(runner), "service.env")
        env_targets.update((_norm_path(env_path), _canonical_path(env_path)))

    def owns_runner(script_path: str) -> bool:
        if not script_path or not os.path.isabs(script_path):
            return False
        if os.path.basename(script_path) != "run-agentstack-mail.sh":
            return False
        norm = _norm_path(script_path)
        real = _canonical_path(script_path)
        if norm in runner_targets or real in runner_targets:
            return True
        return (os.path.dirname(os.path.dirname(norm)) in renders_roots
                or os.path.dirname(os.path.dirname(real)) in renders_roots)

    def owns_service_env(env_path: str) -> bool:
        if not env_path or not os.path.isabs(env_path):
            return False
        if os.path.basename(env_path) != "service.env":
            return False
        norm = _norm_path(env_path)
        real = _canonical_path(env_path)
        if norm in env_targets or real in env_targets:
            return True
        return (os.path.dirname(os.path.dirname(norm)) in renders_roots
                or os.path.dirname(os.path.dirname(real)) in renders_roots)

    by_pid = {pid: (ppid, pgid, birth, argv) for pid, ppid, pgid, birth, argv in rows}
    children_map: dict[int, list[int]] = {}
    for pid, ppid, _pgid, _birth, _argv in rows:
        children_map.setdefault(ppid, []).append(pid)

    excluded: set[int] = set()
    cursor = os.getpid()
    while cursor > 1 and cursor not in excluded:
        excluded.add(cursor)
        cursor = by_pid.get(cursor, (0, 0, "", []))[0]
    if keep_pid is not None and keep_pid > 1 and keep_pid in by_pid:
        queue = [keep_pid]
        while queue:
            cur = queue.pop(0)
            if cur in excluded:
                continue
            excluded.add(cur)
            queue.extend(children_map.get(cur, ()))

    roots: list[int] = []
    for pid, _ppid, _pgid, _birth, argv in rows:
        if pid in excluded:
            continue
        runner_arg = _is_log_runner_argv(argv)
        if runner_arg and owns_runner(runner_arg):
            roots.append(pid)
            continue
        loop_path = _loop_script(argv)
        if loop_path and owns_runner(loop_path):
            roots.append(pid)
            continue
        if include_service:
            svc_env = _service_env_arg(argv)
            if svc_env and owns_service_env(svc_env):
                roots.append(pid)

    if not roots:
        return 0

    tree_births: dict[int, str] = {}
    sleep_children: list[int] = []
    has_service_child = False
    queue = list(roots)
    while queue:
        cur = queue.pop(0)
        if cur in excluded or cur in tree_births or cur not in by_pid:
            continue
        _ppid, _pgid, birth, argv = by_pid[cur]
        tree_births[cur] = birth
        exe = os.path.basename(argv[0]) if argv else ""
        if exe == "sleep":
            sleep_children.append(cur)
        elif exe in {"agentstack-mail-service", "agentstack-mail"} or "agentstack_mail" in " ".join(argv):
            has_service_child = True
        queue.extend(children_map.get(cur, ()))

    for pid in roots:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    for pid in sleep_children:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    def _same_alive(pid: int, expected_birth: str) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        if expected_birth and Path("/proc").is_dir():
            try:
                raw_stat = Path(f"/proc/{pid}/stat").read_bytes()
                fields = raw_stat.rsplit(b") ", 1)[1].split()
                if fields[0] == b"Z":
                    return False
                actual = f"linux:{fields[19].decode('ascii', 'ignore')}"
                return actual == expected_birth
            except (OSError, ValueError, IndexError):
                return False
        return True

    grace = 12.0 if has_service_child else 3.0
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        # Pick up any child spawned by a dying root before it exited.
        live_rows = _process_table()
        if live_rows is not None:
            live_births = {lpid: lbirth for lpid, _lppid, _lpgid, lbirth, _largv in live_rows}
            live_children: dict[int, list[tuple[int, str]]] = {}
            for lpid, lppid, _lpgid, lbirth, _largv in live_rows:
                live_children.setdefault(lppid, []).append((lpid, lbirth))
            expand = [
                pid for pid, expected in tree_births.items()
                if pid in live_births and (not expected or live_births[pid] == expected)
            ]
            while expand:
                cur = expand.pop(0)
                for cpid, cbirth in live_children.get(cur, ()):
                    if cpid not in excluded and cpid not in tree_births:
                        tree_births[cpid] = cbirth
                        expand.append(cpid)
            if not any(
                pid in live_births and (not birth or live_births[pid] == birth)
                for pid, birth in tree_births.items()
            ):
                return 0
        elif not any(_same_alive(pid, birth) for pid, birth in tree_births.items()):
            return 0
        time.sleep(0.05)

    # Escalate: kill root wrappers first so loops cannot respawn, then children.
    root_set = set(roots)
    for pid in roots:
        if _same_alive(pid, tree_births.get(pid, "")):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    for pid, birth in list(tree_births.items()):
        if pid not in root_set and _same_alive(pid, birth):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    kill_deadline = time.monotonic() + 3.0
    while time.monotonic() < kill_deadline:
        if not any(_same_alive(pid, birth) for pid, birth in tree_births.items()):
            break
        time.sleep(0.05)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--cleanup", action="store_true")
    parser.add_argument("--service-root", type=Path)
    parser.add_argument("--runner")
    parser.add_argument("--logfile")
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
        except OSError:
            pass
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
