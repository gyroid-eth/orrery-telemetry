"""Private Mail watcher wakeups. Only the numeric high-water mark is trusted."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import socket
import sqlite3
import stat
import sys
import tempfile
import threading
import time

from .dot_binding import _private_dir, load_binding

CONTRACT = "orrery-event-sink-v1"
MARKER = "ORRERY_DOT_RUNTIME_MANIFEST"
RETRIES = (1, 2, 4, 8)


def manifest_path(name):
    root = Path(os.environ["ORRERY_DOT_RUNTIME_DIR"])
    if not root.is_absolute():
        raise ValueError("absolute dot runtime directory required")
    return root / "persistent" / f"{name}.json"


def prepare(config):
    """Make the marker visible to OS process inspection before taking any locks."""
    profile = load_binding(os.environ.get("ORRERY_DOT_BINDING_PATH") or
                           config.state_dir / "dot-binding.json")
    path = manifest_path(profile["name"])
    if path.is_symlink():
        raise ValueError("unsafe sink manifest")
    marker = os.path.realpath(path)
    if os.environ.get(MARKER) != marker:
        if os.environ.get("ORRERY_DOT_REEXEC"):
            raise ValueError("sink marker mismatch")
        env = dict(os.environ, ORRERY_DOT_REEXEC="1", ORRERY_DOT_RUNTIME_MANIFEST=marker)
        os.execve(sys.executable, [sys.executable, *sys.argv], env)


class EventSink:
    def __init__(self, store):
        self.store = store
        self.name = store.profile["name"]
        self.path = manifest_path(self.name)
        self.address = self.path.with_suffix(".sock")
        self.condition = threading.Condition()
        self.stopped = False
        self.generation = 0
        self.listener = None
        self.threads = []

    def start(self):
        if len(os.fsencode(self.address)) >= 104:
            raise ValueError("dot wake socket path too long")
        directory = self.path.parent
        directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.mkdir(mode=0o700, exist_ok=True)
        _private_dir(directory, "unsafe_runtime")
        if self.path.is_symlink() or os.path.realpath(self.path) != os.environ.get(MARKER):
            raise ValueError("unsafe sink manifest")
        if self.path.exists():
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd) as old:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_size > 65536 or info.st_nlink != 1
                        or stat.S_IMODE(info.st_mode) != 0o600):
                    raise ValueError("unsafe sink manifest")
                previous = json.load(old)
                if (not isinstance(previous, dict) or previous.get("bridge_contract") != CONTRACT
                        or any(previous.get(k) != v for k, v in self.store._authority_pin().items()
                               if k != "scope_mode")):
                    raise ValueError("sink identity conflict")
        if self.address.exists() or self.address.is_symlink():
            info = self.address.lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                raise ValueError("unsafe wake socket")
            self.address.unlink()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.address))
        self.listener = listener
        self.address.chmod(0o600)
        listener.listen(32)
        manifest = dict(self.store._authority_pin(), kind="orrery-persistent-runtime-v1",
                        lifecycle="persistent", parentless=True, interaction="event-sink",
                        bridge_contract=CONTRACT, pid=os.getpid(), wake_socket=str(self.address),
                        profile_path=str(self.store.runtime.profile_path), state_dir=str(self.store.root))
        with tempfile.NamedTemporaryFile(dir=directory, mode="w", delete=False) as temp:
            try:
                os.fchmod(temp.fileno(), 0o600)
                json.dump(manifest, temp)
                temp.flush()
                os.fsync(temp.fileno())
                os.replace(temp.name, self.path)
            finally:
                Path(temp.name).unlink(missing_ok=True)
        for target in (self._listen, self._sync):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self.threads.append(thread)

    def close(self):
        with self.condition:
            self.stopped = True
            self.condition.notify_all()
        if self.listener:
            # Wake accept even on platforms where closing another thread's fd won't.
            with socket.socket(socket.AF_UNIX) as wake:
                try:
                    wake.settimeout(0.2)
                    wake.connect(str(self.address))
                except OSError:
                    pass
            self.listener.close()
            self.address.unlink(missing_ok=True)
        for thread in self.threads:
            thread.join()

    def _pending(self, mid=0):
        # sync_inbox holds store._lock across network calls. Use a separate FULL
        # transaction, preserving the same path and authority checks.
        self.store._check_state_paths()
        with closing(sqlite3.connect(self.store.path, timeout=1)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE" if mid else "BEGIN")
            self.store._verify_authority(db)
            pending = int(self.store._meta_get(db, "pending_signal_id", "0"))
            if mid > pending:
                self.store._meta_set(db, "pending_signal_id", str(mid))
            if mid:
                return
            # A manual read may have advanced the cursor without dispatch or ACK.
            cursor = int(self.store._meta_get(db, "last_persisted_message_id", "0"))
            sent = int(self.store._meta_get(db, "outbox_last_enqueued_message_id", "0"))
            return (pending > cursor or bool(self.store._load_pending_acks(db))
                    or db.execute("SELECT 1 FROM outbox_records WHERE message_id > ? LIMIT 1",
                                  (sent,)).fetchone() is not None)

    def _listen(self):
        while not self.stopped:
            try:
                client, _ = self.listener.accept()
                with client:
                    deadline = time.monotonic() + 2
                    line = bytearray()
                    while len(line) <= 1_048_576 and b"\n" not in line:
                        client.settimeout(max(0, deadline - time.monotonic()))
                        chunk = client.recv(65536)
                        if not chunk:
                            break
                        line.extend(chunk)
                    if len(line) > 1_048_576 or not line.endswith(b"\n") or line.count(b"\n") != 1:
                        continue
                    req = json.loads(line)
                    mid = req["message"]["id"]
                    if (type(mid) is not int or not 0 < mid < 2**63
                            or type(req["version"]) is not int or req["version"] != 1
                            or req["contract"] != CONTRACT or req["agent_name"] != self.name
                            or req["type"] != "mail-notification"):
                        continue
                    self._pending(mid)
                    try:
                        reply = dict(version=1, contract=CONTRACT, status="accepted", message_id=mid)
                        client.sendall((json.dumps(reply) + "\n").encode())
                    finally:
                        with self.condition:
                            self.generation += 1
                            self.condition.notify_all()
            except (OSError, ValueError, TypeError, KeyError, RecursionError, sqlite3.Error):
                continue

    def _sync(self):
        seen = -1
        startup = True
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.stopped or seen != self.generation)
                if self.stopped:
                    return
                seen = self.generation
            for delay in (0, *RETRIES):
                with self.condition:
                    if self.condition.wait_for(lambda: self.stopped or seen != self.generation, delay):
                        break
                try:
                    if startup or self._pending():
                        self.store.sync_inbox(ack=True, emit_events=True)
                        startup = False
                    if not self._pending():
                        break
                except Exception:
                    # Do not log Mail data. Retry only on this finite schedule.
                    continue
