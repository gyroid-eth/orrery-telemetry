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
import signal
import stat
import subprocess
import sys
import time
from typing import BinaryIO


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


def run(log: MailLog, command: list[str]) -> int:
    """Forward stop signals, drain both streams, and reap the runner."""
    process = None
    deadline = None

    def stop(signum: int, _frame: object) -> None:
        nonlocal deadline
        if deadline is None:
            # The Mail service gets up to 10 seconds for graceful shutdown.
            deadline = time.monotonic() + 12
            if process is not None:
                process.send_signal(signum)

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, stop)
    try:
        with log.open():
            if deadline is not None:
                return 0
            process = subprocess.Popen(command, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            if deadline is not None:
                process.terminate()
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
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=max(0, deadline - time.monotonic()) if deadline else 12)
                except subprocess.TimeoutExpired:
                    pass
            # The leader may have exited after a descendant closed its pipes.
            # The child group still belongs to this runner on every exit path.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("log", type=Path)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.check and not args.command:
        parser.error("missing command")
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
