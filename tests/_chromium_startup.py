"""Startup diagnostics for a Chromium process with its own disposable profile."""
import json
from pathlib import Path
import subprocess
import time
import urllib.request


def launch_chromium(command, profile, *, env=None):
    # A file cannot fill a pipe while the test drives the page. The caller
    # removes this private directory after stopping the browser.
    with Path(profile, "startup.stderr").open("xb") as log:
        return subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=log)


def wait_for_tabs(proc, port, profile):
    error = "empty tab list"
    for _ in range(80):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json") as response:
                tabs = json.load(response)
            if tabs:
                return tabs
            break
        except OSError as exc:
            error = type(getattr(exc, "reason", exc)).__name__
            time.sleep(0.1)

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
