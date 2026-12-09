"""Shared lightweight process evidence; no global client/config initialization."""
import errno
import shutil
import subprocess
import sys
import time
import signal
import os


def request_provider_exit(*, send, interrupt, delegated_antigravity=False,
                          shell_exit=False, pause=time.sleep):
    """The existing dashboard exit policy, with proven effects injected.

    Callers own admission and liveness. Submission never proves termination.
    A delegated stream runner must survive to publish its provider's outcome.
    """
    if delegated_antigravity:
        interrupt(signal.SIGINT)
        return 'interrupt-sent'
    if shell_exit:
        send('exit', 'Enter')
        return 'shell-exit-sent'
    send('-l', '/exit')
    pause(0.3)
    send('C-m')
    return 'exit-sent'


class ClientError(RuntimeError):
    pass



def integer(value, minimum=0):
    return type(value) is int and value >= minimum



def remaining(deadline, limit=5):
    if deadline is None:
        return limit
    budget = deadline - time.monotonic()
    if budget <= 0:
        raise ClientError('OBSERVATION_INCOMPLETE')
    return min(limit, budget)



def process_start(pid, *, deadline=None):
    if not integer(pid,1):
        return None
    try:
        result = subprocess.run(['ps','-p',str(pid),'-o','lstart='], capture_output=True, text=True,
                                env=dict(os.environ, LC_ALL='C'), timeout=remaining(deadline, 3))
        if result.returncode == 1 and not result.stderr:
            return 'absent'
        return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def run_display_read(args, *, run=None, **options):
    """Permit CPython's macOS posix_spawn path for a display observation."""
    run = subprocess.run if run is None else run
    if sys.platform == 'darwin' and getattr(subprocess, '_USE_POSIX_SPAWN', False):
        executable = args[0]
        if not os.path.isabs(executable):
            executable = shutil.which(executable, path=os.pathsep.join(os.get_exec_path(options.get('env'))))
        if executable and os.path.isabs(executable) and _display_descriptors_close_on_exec():
            try:
                return run(args, executable=executable, close_fds=False, **options)
            except OSError as exc:
                # PATH can change during an update. Let the ordinary exec
                # search handle an executable that disappeared or is invalid.
                if os.path.isabs(args[0]) or exc.errno not in (errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.ENOEXEC):
                    raise
    return run(args, **options)


def _display_descriptors_close_on_exec():
    # Python-created descriptors are non-inheritable. A launcher or extension
    # can supply others. Keep close_fds in that case, or if inspection fails.
    # Inspection and spawn are separate. Dashboard jobs use non-inheritable
    # descriptors, and these read-only ps and tmux clients exit promptly.
    try:
        for entry in os.listdir('/dev/fd'):
            fd = int(entry)
            if fd <= 2:
                continue
            try:
                if os.get_inheritable(fd):
                    return False
            except OSError as exc:
                # Includes the descriptor used by listdir itself.
                if exc.errno != errno.EBADF:
                    return False
    except (OSError, ValueError):
        return False
    return True


def process_snapshot(*, deadline=None, include_groups=False, display=False):
    """One ephemeral PID/parent/UID/birth observation; never cache it."""
    try:
        fields = 'pid=,ppid=,uid=,pgid=,lstart=' if include_groups else 'pid=,ppid=,uid=,lstart='
        run = run_display_read if display else subprocess.run
        result = run(['ps', '-axo', fields],
                                capture_output=True, text=True, env=dict(os.environ, LC_ALL='C'),
                                timeout=remaining(deadline))
        if result.returncode:
            return None
        rows = {}
        for line in result.stdout.splitlines():
            count = 4 if include_groups else 3
            parts = line.split(maxsplit=count)
            if len(parts) != count + 1 or not all(value.isdigit() for value in parts[:count]) or not parts[count].strip():
                return None
            pid, parent, owner = map(int, parts[:3])
            if pid in rows:
                return None
            rows[pid] = (parent, owner, parts[count].strip())
            if include_groups:rows[pid] += (int(parts[3]),)
        return rows or None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def snapshot_belongs_to(rows, child, parent, uid):
    if not isinstance(rows, dict):
        return False
    seen = set()
    while child != parent:
        if child in seen or child not in rows or rows[child][1] != uid:
            return False
        seen.add(child)
        child = rows[child][0]
    return parent in rows and rows[parent][1] == uid


def belongs_to(provider, runner, uid, *, deadline=None):
    """An ephemeral same-UID parent chain, never a persisted second PID table."""
    try:
        result=subprocess.run(['ps','-axo','pid=,ppid=,uid='],capture_output=True,text=True,timeout=remaining(deadline))
        if result.returncode:return False
        rows={}
        for line in result.stdout.splitlines():
            parts=line.split()
            if len(parts)>=3 and all(x.isdigit() for x in parts[:3]):
                pid,parent,owner=map(int,parts[:3]);rows[pid]=(parent,owner)
        seen=set();current=provider
        while current!=runner:
            if current in seen or current not in rows or rows[current][1]!=uid:return False
            seen.add(current);current=rows[current][0]
        return runner in rows and rows[runner][1]==uid
    except (OSError,ValueError,subprocess.SubprocessError):return False
