"""Install prepares the private operator capability a new machine needs.

Without it a child's Computer use query answers 503 and the screen says it
cannot check the permission. The install root and runtime commonly arrive at
0755 under umask 022, while the reader admits only owner-only directories.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

from dashboard.http_operator import read_capability


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts" / "install.sh"


def _installer_function(name):
    text = INSTALLER.read_text()
    start = text.index(name + "() {")
    following = re.search(r"^\w+\(\) \{", text[start + len(name) + 5:], re.M)
    block = text[start:] if following is None else text[start:start + len(name) + 5 + following.start()]
    return block[:block.rindex("\n}") + 2]


def _install(install, *, with_cli=True):
    (install / "bin").mkdir(parents=True)
    (install / "runtime").mkdir()
    (install / "dashboard").mkdir()
    if with_cli:
        cli = install / "bin" / "agentstack-http-operator"
        shutil.copy2(ROOT / "bin/agentstack-http-operator", cli)
        cli.chmod(0o755)
        shutil.copy2(ROOT / "dashboard/http_operator.py", install / "dashboard/http_operator.py")
    return install


def _run(install, home, *, dry_run=False):
    script = "\n".join([
        "set -euo pipefail",
        "INSTALL_DIR=" + shlex.quote(str(install)),
        "RUNTIME_DIR=" + shlex.quote(str(install / "runtime")),
        "BIN_DIR=" + shlex.quote(str(install / "bin")),
        "DRY_RUN=" + ("true" if dry_run else "false"),
        "PYTHON_BIN=" + shlex.quote(sys.executable),
        'plan() { printf "plan: %s\\n" "$*"; }',
        'warn() { printf "warning: %s\\n" "$*" >&2; }',
        _installer_function("prepare_operator_capability"),
        "prepare_operator_capability",
    ])
    path = os.pathsep.join([str(Path(sys.executable).parent), "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
    return subprocess.run(["/bin/bash", "-c", script], cwd=home, text=True, capture_output=True,
                          env={"HOME": str(home), "PATH": path}, timeout=15)


def test_installer_creates_the_capability_in_a_legacy_755_root(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    install = _install(tmp_path / "agentstack")
    install.chmod(0o755)
    (install / "runtime").chmod(0o755)

    result = _run(install, home)

    assert result.returncode == 0, result.stderr
    assert "warning:" not in result.stderr
    assert install.stat().st_mode & 0o777 == 0o700
    assert (install / "runtime").stat().st_mode & 0o777 == 0o700
    capability = install / "runtime" / "http-operator.json"
    assert capability.stat().st_mode & 0o777 == 0o600
    assert len(read_capability(install)) == 43
    assert not (home / ".agentstack").exists()


def test_installer_leaves_an_existing_capability_untouched(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    install = _install(tmp_path / "agentstack")
    install.chmod(0o700)
    runtime = install / "runtime"
    runtime.chmod(0o700)
    capability = runtime / "http-operator.json"
    capability.write_text(json.dumps({"kind": "orrery-http-operator-v1", "capability": "A" * 43}))
    capability.chmod(0o600)
    before = capability.read_bytes()

    for _ in range(2):
        result = _run(install, home)
        assert result.returncode == 0, result.stderr
        assert "warning:" not in result.stderr
        assert capability.read_bytes() == before
    assert not (home / ".agentstack").exists()


def test_dry_run_plans_the_capability_without_writing(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    install = _install(tmp_path / "agentstack")
    install.chmod(0o755)
    (install / "runtime").chmod(0o755)

    result = _run(install, home, dry_run=True)

    assert result.returncode == 0, result.stderr
    assert "prepare operator capability" in result.stdout
    assert "chmod 700" in result.stdout
    assert not (install / "runtime" / "http-operator.json").exists()
    assert install.stat().st_mode & 0o777 == 0o755
    assert (install / "runtime").stat().st_mode & 0o777 == 0o755


def test_failed_creation_warns_once_and_does_not_stop_the_install(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    install = _install(tmp_path / "agentstack", with_cli=False)
    cli = install / "bin" / "agentstack-http-operator"
    cli.write_text("#!/bin/sh\nprintf 'HTTP_OPERATOR_FIXTURE_FAILURE\\n' >&2\nexit 1\n")
    cli.chmod(0o755)

    result = _run(install, home)

    assert result.returncode == 0, result.stderr
    warnings = [line for line in result.stderr.splitlines() if line.startswith("warning:")]
    assert len(warnings) == 1
    assert "HTTP_OPERATOR_FIXTURE_FAILURE" in warnings[0]
    assert 'AGENTSTACK_HOME="' in warnings[0] and "configure" in warnings[0]
    assert not (install / "runtime" / "http-operator.json").exists()
