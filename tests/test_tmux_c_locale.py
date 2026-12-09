"""A caller in the C locale still reads tmux's TAB-separated answers.

tmux 3.8 returns TAB as "_" to a client whose locale is not UTF-8. The legacy
consumer then could not read `list-sessions`, so `has-session` failed for a
live session and the launcher removed the child it had just started.
"""

import os
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import tempfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
API = runpy.run_path(str(ROOT / "bin/lib/runtime_tmux.py"))


def _utf8(env):
    locale = env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG") or ""
    return "utf-8" in locale.lower()


@pytest.fixture
def consumer(tmp_path, monkeypatch):
    """A fake tmux that sanitises like 3.8, called from a C-locale shell."""
    monkeypatch.setenv("LC_ALL", "C")
    base = tempfile.TemporaryDirectory(prefix="clc-", dir="/private/tmp" if Path("/private/tmp").is_dir() else None)
    path = Path(base.name).resolve() / "fixture.sock"
    with base, socket.socket(socket.AF_UNIX) as stream:
        stream.bind(str(path))
        path.chmod(0o600)
        environments = {}

        def run(argv, **kwargs):
            command = argv[3]
            environments[command] = kwargs["env"]
            output = {"list-sessions": "$1\tAlpha\n", "list-panes": "$1\tAlpha\t%1\t100\n"}.get(command, "")
            if not _utf8(kwargs["env"]):
                output = output.replace("\t", "_")
            return subprocess.CompletedProcess(argv, 0, output, "")

        transport = API["Transport"](path, binary="fixture-tmux", run=run)
        transport.server_pid = 123
        yield API["LegacyConsumer"](tmp_path, transport=transport,
                                    api={"process_start": lambda *a, **kw: "start"},
                                    proof_reader=lambda *a, **kw: []), environments


@pytest.mark.parametrize(("name", "status"), [("Alpha", 0), ("Missing", 1)])
def test_has_session_from_a_c_locale_caller(consumer, name, status):
    legacy, _ = consumer
    assert legacy.command(["has-session", "-t", "=" + name]).returncode == status


def test_creation_keeps_the_callers_locale(consumer):
    legacy, environments = consumer
    legacy.command(["new-session", "-d", "-s", "Fresh"])
    assert environments["new-session"]["LC_ALL"] == "C"


def test_real_tmux_from_a_c_locale_caller(tmp_path, monkeypatch):
    binary = shutil.which("tmux")
    if not binary:
        pytest.skip("tmux is not installed")
    monkeypatch.setenv("LC_ALL", "C")
    for key in ("TMUX", "TMUX_PANE"):
        monkeypatch.delenv(key, raising=False)
    with tempfile.TemporaryDirectory(prefix="clc-", dir="/private/tmp" if Path("/private/tmp").is_dir() else None) as base:
        path = Path(base).resolve() / "real.sock"
        tmux = [binary, "-S", str(path), "-f", "/dev/null"]
        subprocess.run([*tmux, "new-session", "-d", "-s", "Alpha", "printf '\\342\\235\\257 ready\\n'; sleep 60"],
                       check=True, capture_output=True, timeout=10)
        try:
            path.chmod(0o600)
            legacy = API["LegacyConsumer"](tmp_path, transport=API["Transport"](path, binary=binary),
                                           proof_reader=lambda *a, **kw: [])
            assert legacy.command(["has-session", "-t", "=Alpha"]).returncode == 0
            assert legacy.command(["has-session", "-t", "=Missing"]).returncode == 1
            # The launcher reads dialogs from this: the cursor glyph survives.
            for _ in range(100):
                screen = legacy.command(["capture-pane", "-p", "-t", "Alpha"]).stdout
                if "ready" in screen:
                    break
            assert "❯ ready" in screen
        finally:
            subprocess.run([*tmux, "kill-server"], capture_output=True, timeout=10)
