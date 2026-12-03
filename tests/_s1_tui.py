"""Real tmux transport and a deterministic terminal editor for S1."""

from contextlib import contextmanager, suppress
import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import uuid

if os.name == "posix":
    import fcntl


def poll(observe, *, timeout=5, description):
    deadline = time.monotonic() + timeout
    while True:
        value = observe()
        if value:
            return value
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"Timed out waiting for {description}")
        time.sleep(min(0.03, remaining))


def group_exited(pgid):
    # Bubblewrap can leave more than one adopted child in the pane's group.
    with suppress(ChildProcessError):
        while os.waitpid(-pgid, os.WNOHANG)[0]:
            pass
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        # On macOS a group with an unreaped child can still return EPERM.
        return False
    return False


@contextmanager
def child_subreaper():
    if sys.platform != "linux":
        # On other POSIX systems the system reaper collects orphaned panes.
        yield
        return
    # A pane owns its own process group. If tmux dies before collecting its
    # child, Linux reparents it here so we can wait for it even under WSL.
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    previous = ctypes.c_int()

    def set_subreaper(value):
        if prctl(36, value, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
            raise OSError(ctypes.get_errno(), "setting child subreaper")

    if prctl(37, ctypes.byref(previous), 0, 0, 0) != 0:  # PR_GET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "reading child subreaper")
    set_subreaper(1)
    try:
        yield
    finally:
        set_subreaper(previous.value)


def launch_pane(pid_file, lifetime_file, *argv):
    pid = os.getpid()
    if os.getpgrp() != pid:
        raise RuntimeError("the tmux pane must lead its own process group")
    Path(pid_file).write_text(f"{pid}\n", encoding="ascii")

    # Keep a member in the group even if the editor exits first. Once the
    # fixture releases the lock, that member can signal its own group without
    # a race between checking a saved PID and sending SIGKILL.
    hangup = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    if os.fork() == 0:
        try:
            for fd in (0, 1, 2):
                os.close(fd)
            with open(lifetime_file, "rb") as lifetime:
                fcntl.flock(lifetime, fcntl.LOCK_EX)
                os.killpg(os.getpgrp(), signal.SIGKILL)
        finally:
            os._exit(1)

    signal.signal(signal.SIGHUP, hangup)
    # The Python launcher should pass on the same defaults as a shell exec.
    for name in ("SIGPIPE", "SIGXFZ", "SIGXFSZ"):
        if sig := getattr(signal, name, None):
            signal.signal(sig, signal.SIG_DFL)
    os.execvp(argv[0], argv)


class Terminal:
    def __init__(self, binary, root):
        self.root = root
        self.home = root / "home"
        self.tmp = root / "tmp"
        self.events_file = root / "events.jsonl"
        self.pane_pid_file = root / "pane.pid"
        self.pane_lifetime_file = root / "pane.lock"
        self.pane_lifetime = None
        self.home.mkdir(mode=0o700)
        self.tmp.mkdir(mode=0o700)
        self.env = {
            "HOME": str(self.home), "TMPDIR": str(self.tmp),
            "TMUX_TMPDIR": str(self.tmp), "SHELL": "/bin/sh",
            "PATH": os.defpath, "LANG": "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8",
            "TERM": "xterm-256color",
        }
        socket_name = uuid.uuid4().hex[:12]
        self.socket = self.tmp / f"tmux-{os.getuid()}" / socket_name
        self.prefix = [binary, "-L", socket_name, "-f", os.devnull]
        self.pane = None
        self.pane_pids = set()
        self.server = None
        self.barriers = 0

    def command(self, *args, input=None):
        return subprocess.run([*self.prefix, *args], cwd=self.home, env=self.env,
                              input=input, text=True, capture_output=True, timeout=3)

    def start(self, argv):
        self.pane_lifetime = self.pane_lifetime_file.open("xb")
        fcntl.flock(self.pane_lifetime, fcntl.LOCK_EX)
        # -D keeps the server as our direct child. The named endpoint is the
        # only tmux server every call in this fixture can address.
        self.server = subprocess.Popen([*self.prefix, "-D"], cwd=self.home, env=self.env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
        poll(lambda: self.socket.is_socket(), description="the private tmux socket")
        launch = [sys.executable, str(Path(__file__).resolve()), "--launch-pane",
                  str(self.pane_pid_file), str(self.pane_lifetime_file), *argv]
        result = self.command("new-session", "-d", "-x", "100", "-y", "32", "-s", "s1",
                              "-P", "-F", "#{pane_id} #{pane_pid}", "--", *launch)
        result.check_returncode()
        self.pane, pid = result.stdout.strip().split()
        self.pane_pids.add(int(pid))

    def send(self, *keys, literal=False):
        args = ("-l",) if literal else ()
        self.command("send-keys", "-t", self.pane, *args, "--", *keys).check_returncode()

    def screen(self):
        return self.command("capture-pane", "-p", "-t", self.pane).stdout

    def events(self):
        self.send("C-]")
        self.barriers += 1

        def after_barrier():
            # The last byte can be mid-write while the editor appends an event.
            rows = self.events_file.read_text(encoding="utf-8").split("\n")[:-1]
            records = [json.loads(row) for row in rows]
            if records.count(["barrier"]) == self.barriers:
                return records
            return None

        rows = poll(after_barrier, description="the PTY input barrier")
        return [row for row in rows if row != ["barrier"]]

    def close(self):
        if self.pane_lifetime is None:
            return
        # Release the lock even if startup failed before the server was spawned.
        if self.server is None:
            self.pane_lifetime.close()
            return
        try:
            if not self.pane_pids:
                # Cover a pane whose launcher has not written its PID yet.
                panes = self.command("list-panes", "-a", "-F", "#{pane_pid}")
                self.pane_pids.update(int(pid) for pid in panes.stdout.splitlines() if pid.isdecimal())
        finally:
            try:
                self.command("kill-server")
            finally:
                self.pane_lifetime.close()
                with suppress(FileNotFoundError):
                    pid = self.pane_pid_file.read_text(encoding="ascii").strip()
                    if pid.isdecimal():
                        self.pane_pids.add(int(pid))
                # The server is our direct child, and has its own session.
                try:
                    self.server.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    self.server.kill()
                    self.server.wait(timeout=5)
                for pid in self.pane_pids:
                    poll(lambda: group_exited(pid), description=f"pane process group {pid} to exit")
                # Some tmux versions leave an unserved socket on disk.
                assert self.command("list-sessions").returncode != 0


@contextmanager
def isolated_terminal(binary):
    with tempfile.TemporaryDirectory(prefix="s1-") as directory, child_subreaper():
        terminal = Terminal(binary, Path(directory).resolve())
        try:
            yield terminal
        finally:
            terminal.close()


def native_sandbox(binary, root):
    # Mount only system tools and the test's disposable directories. A fresh
    # network and PID namespace also isolate loopback and contain descendants.
    return [binary, "--unshare-user", "--unshare-net", "--unshare-pid", "--unshare-ipc",
            "--unshare-uts", "--hostname", "fixture", "--die-with-parent", "--clearenv",
            "--ro-bind", "/usr", "/usr",
            "--ro-bind-try", "/bin", "/bin", "--ro-bind-try", "/lib", "/lib",
            "--ro-bind-try", "/lib64", "/lib64", "--dev", "/dev", "--proc", "/proc",
            "--bind", str(root / "home"), "/home/fixture", "--tmpfs", "/tmp",
            "--dir", "/workspace", "--chdir", "/workspace",
            "--setenv", "HOME", "/home/fixture", "--setenv", "TMPDIR", "/tmp",
            "--setenv", "XDG_CONFIG_HOME", "/home/fixture/.config",
            "--setenv", "XDG_CACHE_HOME", "/home/fixture/.cache",
            "--setenv", "XDG_DATA_HOME", "/home/fixture/.local/share",
            "--setenv", "PATH", os.defpath, "--setenv", "SHELL", "/bin/sh",
            "--setenv", "LANG", "C.UTF-8", "--setenv", "TERM", "tmux-256color"]


def native_program(sandbox, source, program, arguments):
    # Expose only this executable, including when PATH points to a user's install.
    if source.is_relative_to("/usr"):
        return [*sandbox, "--", str(source), *arguments]
    target = f"/cli/{program}"
    return [*sandbox, "--ro-bind", str(source), target, "--", target, *arguments]


def draw(profile, draft, modal, selected, dsh_menu_suffix):
    rule = "─" * 72
    prefix, top, bottom = {
        "claude": ("❯ ", [rule], [rule]),
        "codex": ("› ", [""], ["? for shortcuts"]),
        "dsh": ("⌸ ❯ ", ["╭" + rule + "╮"], ["╰" + rule + "╯"]),
        "hermes": ("❯ ", ["☤ fixture-model", rule], [rule]),
        "agy": ("> ", [rule], [rule, "auto"]),
    }[profile]
    if draft.startswith("/"):
        if profile == "claude":
            top.insert(0, f"  ❯ {selected}")
        elif profile == "codex":
            top.insert(0, f"\x1b[7m› {selected}\x1b[0m")
        elif profile == "dsh":
            top[:0] = ["╭" + "─ commands · 1 items ".ljust(72, "─") + "╮" + dsh_menu_suffix,
                      "│ ❯ " + selected[1:].ljust(68) + "│", "╰" + rule + "╯"]
        elif profile == "hermes":
            bottom.append(f"\x1b[48;5;234m  {selected}\x1b[0m")
        else:
            bottom[1:1] = [f"> {selected}", "↑/↓ Navigate · enter Select · tab Complete"]
    if modal:
        # Keep the underlying composer visible while the approval owns input.
        bottom.extend([""] * 18 + ["Press enter to confirm or esc to cancel"])
    draft_rows = (prefix + draft).split("\n")
    rows = [*top, *draft_rows, *bottom]
    caret = f"\x1b[{len(top) + len(draft_rows)};{len(draft_rows[-1]) + 1}H"
    os.write(1, ("\x1b[H\x1b[2J" + "\r\n".join(rows) + caret).encode())


def run_editor(profile, events_file, dsh_menu_suffix=""):
    """A keyboard-driven raw terminal app with independent input evidence."""
    import tty

    tty.setraw(0)
    # Exercise forced group cleanup even when the application ignores hangup.
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    os.write(1, b"\x1b[?2004h")
    draft, held, modal, selected = "", False, False, "/exit"
    reader = sys.stdin.buffer
    with open(events_file, "w", encoding="utf-8", buffering=1) as events:
        def record(*fields):
            events.write(json.dumps(fields) + "\n")

        draw(profile, draft, modal, selected, dsh_menu_suffix)
        while key := reader.read(1):
            if key == b"\x1b":
                assert reader.read(5) == b"[200~"
                data = bytearray()
                while not data.endswith(b"\x1b[201~"):
                    byte = reader.read(1)
                    if not byte:
                        raise EOFError("incomplete bracketed paste")
                    data.extend(byte)
                paste = data[:-6].decode().replace("\r", "\n")
                record("paste", paste)
                draft += paste
            elif key == b"\r":
                record("enter", draft)
                if not held and not modal and draft:
                    record("submit", draft)
                    draft = ""
            elif key == b"\x01":  # C-a
                held = not held
            elif key == b"\x07":  # C-g
                modal = not modal
            elif key == b"\x10":  # C-p
                selected = "/help" if selected == "/exit" else "/exit"
            elif key == b"\x15":  # C-u
                draft = ""
            elif key == b"\x1d":  # C-]
                record("barrier")
            elif key in (b"\x08", b"\x7f"):
                draft = draft[:-1]
            else:
                draft += key.decode("ascii")
            draw(profile, draft, modal, selected, dsh_menu_suffix)


if __name__ == "__main__":
    if sys.argv[1] == "--launch-pane":
        launch_pane(*sys.argv[2:])
    else:
        run_editor(*sys.argv[1:])
