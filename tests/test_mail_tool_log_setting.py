"""Mail tool logging follows the installer's persisted setting lifecycle."""
from __future__ import annotations

import os
import shlex
import stat
import subprocess
import sys

import pytest

from test_setting_precedence import BASH, INSTALLER, _dry_run, _fake_bin, _previous_install, _scrubbed_env


KEY = "AGENTSTACK_MAIL_TOOLS_LOG_ENABLED"


def recorded(home):
    lines = (home / ".agentstack/env.sh").read_text().splitlines()
    return [line.partition("=")[2] for line in lines if line.startswith(f"export {KEY}=")]


def reinstall(home, *args, **env):
    """The installer's own settings step, then its own env.sh writer."""
    text = INSTALLER.read_text(encoding="utf-8")
    locate = 'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"'
    assert text.count(locate) == 1
    settings = text[:text.index('PREFLIGHT_OS=""')].replace(
        locate, f"SCRIPT_DIR={shlex.quote(str(INSTALLER.parent))}")
    writer = text[text.index("write_env_file() {"):]
    writer = writer[:writer.index("\nPY\n}\n") + 6]
    script = "\n".join((settings, "set +u", "plan() { :; }", writer,
                        f"PYTHON_BIN={shlex.quote(sys.executable)}", "write_env_file"))
    result = subprocess.run([BASH, "-c", script, "install.sh", "--dashboard-only", *args],
                            env=_scrubbed_env(home, **env), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return recorded(home)


def test_chosen_value_survives_reinstall_until_it_is_changed_or_reset(tmp_path):
    home, _ = _previous_install(tmp_path)
    assert recorded(home) == []
    assert reinstall(home, **{KEY: "false"}) == ["false"]
    assert stat.S_IMODE((home / ".agentstack/env.sh").stat().st_mode) == 0o600
    assert reinstall(home) == ["false"]
    assert reinstall(home, **{KEY: "true"}) == ["true"]
    assert reinstall(home) == ["true"]
    # Without a choice the immutable service env decides, and it says false.
    assert reinstall(home, "--reset-settings") == []


def test_value_an_older_install_wrote_without_a_choice_stays(tmp_path):
    home, _ = _previous_install(tmp_path)
    with (home / ".agentstack/env.sh").open("a") as stream:
        stream.write(f"export {KEY}=true\n")
    for _ in range(2):
        assert reinstall(home) == ["true"]


@pytest.mark.parametrize("value", ["0", "1", "False", "TRUE", "f", "T", "no", "yes", "N", "y", "  No  "])
def test_logging_values_recognized_by_mail_survive_reinstall(tmp_path, value):
    home, _ = _previous_install(tmp_path)
    assert reinstall(home, **{KEY: value}) == [shlex.quote(value)]
    result = _dry_run(home)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("value", ["flase", "off", "false\ntrue", 'false";__import__("sys").exit(0);#'])
def test_invalid_logging_value_stops_before_installed_files_change(tmp_path, dry_run, value):
    home, _ = _previous_install(tmp_path)
    env_file = home / ".agentstack/env.sh"
    before = env_file.read_bytes()
    env = _scrubbed_env(home, **{KEY: value})
    env["PATH"] = str(_fake_bin(tmp_path / "probe")) + os.pathsep + env["PATH"]
    result = subprocess.run(
        [BASH, str(INSTALLER), "--dashboard-only", *(["--dry-run"] if dry_run else [])],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0
    assert KEY + " must be a boolean" in result.stderr
    assert env_file.read_bytes() == before
    assert "[plan] write " not in result.stdout
    assert not (home / ".agentstack/install-state.json").exists()


def test_invalid_saved_logging_value_is_not_silently_reset(tmp_path):
    home, _ = _previous_install(tmp_path)
    env_file = home / ".agentstack/env.sh"
    with env_file.open("a") as stream:
        stream.write(f"export {KEY}=invalid\n")
    before = env_file.read_bytes()
    result = _dry_run(home)
    assert result.returncode != 0
    assert KEY + " must be a boolean" in result.stderr
    assert env_file.read_bytes() == before
