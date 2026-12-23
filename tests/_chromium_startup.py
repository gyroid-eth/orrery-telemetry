"""Startup diagnostics for a Chromium process with its own disposable profile."""
import contextlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.request


def launch_chromium(command, profile, *, env=None):
    # A file cannot fill a pipe while the test drives the page. The caller
    # removes this private directory after stopping the browser.
    with Path(profile, "startup.stderr").open("xb") as log:
        return subprocess.Popen(
            command, env=env, stdout=subprocess.DEVNULL, stderr=log,
            start_new_session=(os.name == "posix"),
        )


def stop_chromium(proc, *, timeout=3.0):
    if proc.poll() is not None:
        return
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGTERM)
    else:
        proc.terminate()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=timeout)
        return
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
    else:
        proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=timeout)


DEFAULT_TIMEOUT = 25.0
ATTEMPT_TIMEOUT = 12.0


@contextlib.contextmanager
def chromium_tabs(
    make_command, free_port, *, prefix="orrery-cdp-", env=None,
    attempt_timeout=ATTEMPT_TIMEOUT, retry_timeout=DEFAULT_TIMEOUT, attempts=2,
):
    """Launch Chromium and yield its first CDP tab list, retrying once if startup hangs."""
    errors = []
    for attempt in range(attempts):
        port = free_port()
        profile = tempfile.mkdtemp(prefix=prefix)
        proc = None
        tabs = None
        wait_limit = attempt_timeout if attempt == 0 else retry_timeout
        try:
            proc = launch_chromium(make_command(port, profile), profile, env=env)
            tabs = wait_for_tabs(proc, port, profile, timeout=wait_limit)
        except RuntimeError as exc:
            exited = proc is None or proc.poll() is not None
            if proc is not None:
                stop_chromium(proc)
            shutil.rmtree(profile, ignore_errors=True)
            errors.append(f"attempt {attempt + 1}: {exc}")
            if exited or attempt + 1 >= attempts:
                detail = errors[0] if len(errors) == 1 else "; ".join(errors)
                raise RuntimeError(detail) from None
            continue
        except BaseException:
            if proc is not None:
                stop_chromium(proc)
            shutil.rmtree(profile, ignore_errors=True)
            raise
        try:
            # Never retry after Chromium answered; post-startup failures belong to the test.
            yield tabs
            return
        finally:
            stop_chromium(proc)
            shutil.rmtree(profile, ignore_errors=True)


def wait_for_tabs(proc, port, profile, *, timeout=DEFAULT_TIMEOUT):
    error = "empty tab list"
    deadline = time.monotonic() + timeout
    while True:
        if proc.poll() is not None:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/json",
                timeout=min(1.0, remaining),
            ) as response:
                tabs = json.load(response)
            if tabs:
                return tabs
            error = "empty tab list"
        except OSError as exc:
            error = type(getattr(exc, "reason", exc)).__name__
        if proc.poll() is not None:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.1, remaining))

    # Never include raw browser output, URLs, command lines or profile paths
    # in a CI failure. Only name known startup messages.
    with Path(profile, "startup.stderr").open("rb") as log:
        output = log.read(65536).lower()
    markers = [
        phrase for phrase in (
            "no usable sandbox", "running as root", "failed to move to new namespace",
            "error while loading shared libraries", "permission denied", "no space left",
            "resource temporarily unavailable", "address already in use", "cannot bind",
            "processsingleton", "crashpad", "fatal:", "devtools listening",
        ) if phrase.encode() in output
    ]
    binary = Path(proc.args[0]).name
    if binary not in ("chromium", "chromium-browser", "chrome", "google-chrome", "chrome-headless-shell"):
        binary = "other"
    raise RuntimeError(
        f"Chromium CDP endpoint did not start ({binary}, exit={proc.poll()}, "
        f"probe={error}, stderr markers={markers})"
    )
