"""Installer preflight failures stay early, actionable, and aggregated."""

from __future__ import annotations

import http.server
import os
import pathlib
import re
import shlex
import socket
import subprocess
import sys
import threading

import tomllib

import pytest


ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "scripts" / "install.sh"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _write_command(directory: pathlib.Path, name: str, body: str) -> pathlib.Path:
    command = directory / name
    command.write_text(body, encoding="utf-8")
    command.chmod(0o755)
    return command


def _minimal_path(tmp_path: pathlib.Path, *, os_name: str) -> pathlib.Path:
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    _write_command(
        fake_bin,
        "dirname",
        "#!/bin/sh\nexec /usr/bin/dirname \"$@\"\n",
    )
    _write_command(fake_bin, "uname", f"#!/bin/sh\nprintf '%s\\n' {os_name}\n")
    return fake_bin


def _base_env(tmp_path: pathlib.Path, fake_bin: pathlib.Path) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "PATH": str(fake_bin),
            "AGENTSTACK_PYTHON": sys.executable,
            "AGENTSTACK_HOME": str(home / ".agentstack"),
            "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.preflight",
            "AGENTSTACK_PROJECT_KEY": str(project),
            "AGENTSTACK_MCP_URL": f"http://127.0.0.1:{_free_port()}/mcp",
            "AGENTSTACK_PORT": str(_free_port()),
            "AGENTSTACK_TERMINAL": "none",
        }
    )
    return env


def _run(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/bash", str(INSTALLER), *args],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
    )


def test_preflight_aggregates_commands_os_and_install_target(tmp_path):
    fake_bin = _minimal_path(tmp_path, os_name="FreeBSD")
    env = _base_env(tmp_path, fake_bin)
    install_target = pathlib.Path(env["AGENTSTACK_HOME"])
    install_target.write_text("not a directory\n", encoding="utf-8")

    result = _run(env, "--dry-run")

    assert result.returncode != 0
    assert "preflight failed with 3 problem(s)" in result.stderr
    assert "Missing required tools: curl git tmux" in result.stderr
    assert "operating system 'FreeBSD' is unsupported" in result.stderr
    assert "exists but is not a directory" in result.stderr
    assert "Tier1 will show" not in result.stdout


def test_preflight_reports_incompatible_python_with_install_hint(tmp_path):
    fake_bin = _minimal_path(tmp_path, os_name="Linux")
    _write_command(fake_bin, "git", "#!/bin/sh\nexit 0\n")
    _write_command(fake_bin, "tmux", "#!/bin/sh\nexit 0\n")
    _write_command(fake_bin, "curl", "#!/bin/sh\nexit 0\n")
    _write_command(fake_bin, "xz", "#!/bin/sh\nexit 0\n")
    old_python = _write_command(
        fake_bin,
        "python-old",
        """#!/bin/sh
case "$*" in
  *'sys.version_info[:3]'*) printf '%s\n' 3.9.18; exit 0 ;;
  *) exit 1 ;;
esac
""",
    )
    env = _base_env(tmp_path, fake_bin)
    env["AGENTSTACK_PYTHON"] = str(old_python)
    env["AGENTSTACK_PREFLIGHT_SKIP_PORT"] = "1"

    result = _run(env, "--dry-run")

    assert result.returncode != 0
    assert "preflight failed with 1 problem(s)" in result.stderr
    assert "AGENTSTACK_PYTHON must be Python 3.11 or newer" in result.stderr
    assert "found 3.9.18" in result.stderr
    assert "Install a current Python" in result.stderr
    assert "sudo apt install -y python3" in result.stderr


def test_preflight_os_escape_hatch_is_individual(tmp_path):
    fake_bin = _minimal_path(tmp_path, os_name="FreeBSD")
    env = _base_env(tmp_path, fake_bin)
    env["AGENTSTACK_PREFLIGHT_SKIP_OS"] = "1"

    result = _run(env, "--dry-run")

    assert result.returncode != 0
    assert "OS check skipped by AGENTSTACK_PREFLIGHT_SKIP_OS=1" in result.stdout
    assert "unsupported" not in result.stderr
    assert "Missing required tools: curl git tmux" in result.stderr


class _OccupiedPort(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        self.send_response(405)
        self.send_header("Content-Length", "0")
        self.end_headers()


def test_preflight_marks_occupied_port_as_existing_install_update(tmp_path):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OccupiedPort)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        fake_bin = _minimal_path(tmp_path, os_name="Linux")
        _write_command(fake_bin, "git", "#!/bin/sh\nexit 0\n")
        _write_command(fake_bin, "tmux", "#!/bin/sh\nexit 0\n")
        env = _base_env(tmp_path, fake_bin)
        env["PATH"] = f"{fake_bin}:/usr/bin:/bin:/usr/sbin:/sbin"
        install_dir = pathlib.Path(env["AGENTSTACK_HOME"])
        install_dir.mkdir()
        (install_dir / "install-state.json").write_text("{}\n", encoding="utf-8")
        env["AGENTSTACK_MCP_URL"] = (
            f"http://127.0.0.1:{server.server_port}/mcp"
        )

        result = _run(env, "--dashboard-only", "--dry-run")
    finally:
        server.shutdown()

    assert result.returncode != 0
    assert (
        "existing ORRERY Telemetry install detected; occupied ORRERY Mail port "
        f"{server.server_port} will be verified for reuse"
    ) in result.stdout
    assert "did not answer an ORRERY Mail health check" in result.stderr


def test_shell_python_floor_matches_package_metadata():
    metadata = tomllib.loads(
        (ROOT / "packages" / "agentstack_mail" / "pyproject.toml").read_text(
            encoding="utf-8"
        )
    )
    requires_python = metadata["project"]["requires-python"]
    match = re.fullmatch(r">=(\d+)\.(\d+)", requires_python)
    assert match, requires_python

    installer = INSTALLER.read_text(encoding="utf-8")
    major = re.search(r"^PYTHON_MIN_MAJOR=(\d+)$", installer, re.MULTILINE)
    minor = re.search(r"^PYTHON_MIN_MINOR=(\d+)$", installer, re.MULTILINE)
    assert major and minor
    assert (major.group(1), minor.group(1)) == match.groups()


def _python_with_broken_loopback(
    tmp_path: pathlib.Path, errno_value: int, message: str
) -> pathlib.Path:
    """A real interpreter whose outbound connects fail like a gated loopback.

    Faking the interpreter itself would skip the probe under test, so only
    ``socket.create_connection`` is replaced. macOS 26 returns EADDRNOTAVAIL for
    every loopback connect made from an SSH session -- including one aimed at a
    socket the same process just opened -- which is what made a held port look
    free.
    """
    shim = tmp_path / "socketshim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(
        "import socket\n"
        "def _refuse(*_args, **_kwargs):\n"
        f"    raise OSError({errno_value}, {message!r})\n"
        "socket.create_connection = _refuse\n",
        encoding="utf-8",
    )
    launcher = tmp_path / "python-broken-loopback"
    launcher.write_text(
        "#!/bin/sh\n"
        f'PYTHONPATH="{shim}${{PYTHONPATH:+:$PYTHONPATH}}" '
        f'exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    return launcher


def _env_with_working_deps(tmp_path: pathlib.Path) -> dict[str, str]:
    fake_bin = _minimal_path(tmp_path, os_name="Linux")
    for name in ("curl", "git", "tmux"):
        _write_command(fake_bin, name, "#!/bin/sh\nexit 0\n")
    return _base_env(tmp_path, fake_bin)


def test_preflight_reports_free_port_as_available(tmp_path):
    env = _env_with_working_deps(tmp_path)

    result = _run(env, "--dry-run")

    port = env["AGENTSTACK_MCP_URL"].rsplit(":", 1)[1].split("/", 1)[0]
    assert f"preflight: ORRERY Mail port {port} is available" in result.stdout


def test_preflight_finds_uv_in_the_users_local_bin_when_it_is_not_on_path(tmp_path):
    env = _env_with_working_deps(tmp_path)
    env.pop("AGENTSTACK_MAIL_ENV", None)
    env["PATH"] = os.pathsep.join([env["PATH"], "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
    home = pathlib.Path(env["HOME"])
    (home / ".local/bin").mkdir(parents=True)
    uv = _write_command(home / ".local/bin", "uv", "#!/bin/sh\nexit 0\n")

    result = _run(env, "--dry-run")

    assert result.returncode == 0, result.stderr
    assert f"uv: {uv} (not on PATH)" in result.stdout
    assert "uv is required" not in result.stderr


def test_preflight_refuses_to_call_an_unprobeable_port_available(tmp_path):
    env = _env_with_working_deps(tmp_path)
    env["AGENTSTACK_PYTHON"] = str(
        _python_with_broken_loopback(
            tmp_path, 49, "Can't assign requested address"
        )
    )

    result = _run(env, "--dry-run")

    port = env["AGENTSTACK_MCP_URL"].rsplit(":", 1)[1].split("/", 1)[0]
    assert result.returncode != 0
    assert f"ORRERY Mail port {port} is available" not in result.stdout
    assert "could not determine whether ORRERY Mail port" in result.stderr
    assert "Can't assign requested address" in result.stderr
    assert "run the installer from a local terminal" in result.stderr


def test_preflight_port_skip_switch_accepts_an_unprobeable_port(tmp_path):
    env = _env_with_working_deps(tmp_path)
    env["AGENTSTACK_PYTHON"] = str(
        _python_with_broken_loopback(
            tmp_path, 49, "Can't assign requested address"
        )
    )
    env["AGENTSTACK_PREFLIGHT_SKIP_PORT"] = "1"

    result = _run(env, "--dry-run")

    assert "could not determine whether ORRERY Mail port" not in result.stderr
    assert "preflight: passed" in result.stdout


def _managed_render_env(env: dict[str, str], render_id: str) -> str:
    """The path a previous install would have rendered for this installation."""
    return str(
        pathlib.Path(env["AGENTSTACK_HOME"])
        / "mail-service"
        / "renders"
        / render_id
        / "service.env"
    )


def _installed_env_sh(env: dict[str, str], body: str) -> None:
    """Write the env.sh a previous install left behind."""
    install_dir = pathlib.Path(env["AGENTSTACK_HOME"])
    install_dir.mkdir(parents=True, exist_ok=True)
    (install_dir / "env.sh").write_text(body, encoding="utf-8")


def _env_for_a_complete_dry_run(tmp_path: pathlib.Path) -> dict[str, str]:
    """Dependencies a dry-run needs to reach the end instead of stopping early.

    A preflight-scoped test can assert on a diagnostic and stop, but a test that
    claims an upgrade succeeds has to watch the run finish: without `uv` the
    installer prints every message these tests look for and then exits 1.
    """
    env = _env_with_working_deps(tmp_path)
    fake_bin = pathlib.Path(env["PATH"])
    _write_command(fake_bin, "uv", "#!/bin/sh\nexit 0\n")
    # The fixture stays ahead of everything, so uname/git/tmux/uv keep answering
    # from tmp_path. The standard directories only supply the ordinary tools the
    # run reaches after preflight (find, bash, …), not the developer's PATH.
    env["PATH"] = os.pathsep.join(
        [str(fake_bin), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    )
    # The read-only scope plan must not inspect the developer's real tmux
    # server, and the fake tmux above must remain the resolved tool even when
    # /usr/local/bin/tmux exists on the host.
    tmux_root = tmp_path / "tmux-tmp"
    tmux_root.mkdir(mode=0o700, exist_ok=True)
    env["TMPDIR"] = str(tmux_root)
    env["TMUX_TMPDIR"] = str(tmux_root)
    env["AGENTSTACK_SCOPE_TMUX_ROOT"] = str(tmux_root)
    env["AGENTSTACK_SCOPE_TMUX_ROOT_ONLY"] = "1"
    env["AGENTSTACK_SCOPE_TOOL_DIRS"] = str(fake_bin)
    return env


def test_child_default_tools_accepts_cli_grammar_before_installing(tmp_path):
    env = _env_for_a_complete_dry_run(tmp_path)
    selection = "browser,screen:operate;dsh=;hermes=mcp:notes"
    result = _run(env, "--dry-run", "--child-default-tools", selection)
    assert result.returncode == 0, result.stderr
    assert f"child default tools: {selection}" in result.stdout


def test_child_default_tools_rejects_invalid_syntax_before_writing(tmp_path):
    env = _env_for_a_complete_dry_run(tmp_path)
    result = _run(env, "--dry-run", "--child-default-tools", "browser,shell")
    assert result.returncode != 0
    assert "--child-default-tools must use the --tools grammar" in result.stderr
    assert not pathlib.Path(env["AGENTSTACK_HOME"]).exists()


@pytest.mark.parametrize("override, expected", [(None, "browser"), ("", "none"),
                                               ("mcp:notes", "mcp:notes")])
def test_child_default_tools_upgrade_preserves_saved_choice_and_explicit_clear(tmp_path, override, expected):
    env = _env_for_a_complete_dry_run(tmp_path)
    _installed_env_sh(env, 'export AGENTSTACK_CHILD_DEFAULT_TOOLS="browser"\n')
    flags = [] if override is None else ["--child-default-tools", override]
    result = _run(env, "--dry-run", *flags)
    assert result.returncode == 0, result.stderr
    assert f"child default tools: {expected}" in result.stdout


def test_upgrade_survives_the_managed_mail_env_its_own_env_sh_exported(tmp_path):
    """`git pull && ./scripts/install.sh` must not die on the installer's output.

    A render path is derived from the source id and a hash of venv, endpoint and
    state, so the path one install writes into env.sh does not match the next
    one. Shell startup exports that file, so the documented upgrade failed on
    the installer's own output and the only way through was to unset the
    variable by hand.
    """
    env = _env_for_a_complete_dry_run(tmp_path)
    inherited = _managed_render_env(env, "previous-render-id")
    _installed_env_sh(env, f"export AGENTSTACK_MAIL_ENV={inherited}\n")
    env["AGENTSTACK_MAIL_ENV"] = inherited

    result = _run(env, "--dry-run")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "must equal the native service env" not in result.stderr
    assert "ignoring a managed AGENTSTACK_MAIL_ENV" in result.stdout
    assert "Dry-run complete" in result.stdout


def test_upgrade_survives_a_shell_opened_before_the_last_mail_switch(tmp_path):
    """A terminal opened before `--mail update` still exports the render that was
    current then; env.sh already names the newer one. Both are this
    installation's own output, so the next update must not die on the older
    one (2026-10-03: an update from such a terminal stopped here)."""
    env = _env_for_a_complete_dry_run(tmp_path)
    current = _managed_render_env(env, "render-after-the-switch")
    stale = _managed_render_env(env, "render-before-the-switch")
    _installed_env_sh(env, f"export AGENTSTACK_MAIL_ENV={current}\n")
    env["AGENTSTACK_MAIL_ENV"] = stale

    result = _run(env, "--dry-run")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "must equal the native service env" not in result.stderr
    assert "ignoring a managed AGENTSTACK_MAIL_ENV" in result.stdout
    assert "Dry-run complete" in result.stdout


def test_a_stale_managed_value_needs_an_installed_managed_render_too(tmp_path):
    """The waiver rests on this installation having written a managed render
    into env.sh; a managed-looking value next to an env.sh that names some other
    path stays an error."""
    env = _env_for_a_complete_dry_run(tmp_path)
    stale = _managed_render_env(env, "render-before-the-switch")
    _installed_env_sh(env, f"export AGENTSTACK_MAIL_ENV={tmp_path / 'elsewhere' / 'service.env'}\n")
    env["AGENTSTACK_MAIL_ENV"] = stale

    result = _run(env, "--dry-run")

    assert result.returncode != 0
    assert "must equal the native service env" in result.stderr


@pytest.mark.parametrize("middle", ["$(printf old)", "$WH_RENDER", "`printf old`", "${OLD}x", "old render", "-old", "old;x"])
def test_an_env_sh_that_only_names_a_render_when_run_is_not_evidence(tmp_path, middle):
    """#187 review: shlex leaves "$(...)" in the literal, which used to pass as a
    render directory name; only names an install writes count."""
    env = _env_for_a_complete_dry_run(tmp_path)
    stale = _managed_render_env(env, "render-before-the-switch")
    renders = pathlib.Path(stale).parent.parent
    _installed_env_sh(env, f'export AGENTSTACK_MAIL_ENV="{renders}/{middle}/service.env"\n')
    env["AGENTSTACK_MAIL_ENV"] = stale
    env_file = pathlib.Path(env["AGENTSTACK_HOME"]) / "env.sh"
    before = env_file.read_bytes()

    result = _run(env, "--dry-run")

    assert result.returncode != 0
    assert "must equal the native service env" in result.stderr
    assert env_file.read_bytes() == before
    assert "ignoring a managed AGENTSTACK_MAIL_ENV" not in result.stdout


def test_a_matching_explicit_native_pair_is_left_alone(tmp_path):
    """Pinning both halves to the same native path keeps working untouched."""
    env = _env_for_a_complete_dry_run(tmp_path)
    pinned = str(tmp_path / "pinned" / "service.env")
    env["AGENTSTACK_MAIL_SERVICE_ENV"] = pinned
    env["AGENTSTACK_MAIL_ENV"] = pinned

    result = _run(env, "--dry-run")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "ignoring a managed AGENTSTACK_MAIL_ENV" not in result.stdout
    assert "Dry-run complete" in result.stdout


def test_an_explicit_native_pin_outranks_an_inherited_managed_value(tmp_path):
    """A deliberate native path is never waived, even for a managed leftover.

    Equal values cannot say who set the variable, so the operator's own
    mechanism has to win rather than be silently replaced.
    """
    env = _env_for_a_complete_dry_run(tmp_path)
    inherited = _managed_render_env(env, "previous-render-id")
    _installed_env_sh(env, f"export AGENTSTACK_MAIL_ENV={inherited}\n")
    env["AGENTSTACK_MAIL_ENV"] = inherited
    env["AGENTSTACK_MAIL_SERVICE_ENV"] = str(tmp_path / "chosen" / "service.env")

    result = _run(env, "--dry-run")

    assert result.returncode != 0
    assert "must equal the native service env" in result.stderr
    assert "ignoring a managed AGENTSTACK_MAIL_ENV" not in result.stdout


def test_an_installed_value_outside_the_render_layout_is_not_waived(tmp_path):
    """Matching env.sh is not enough; the path has to be where renders live."""
    env = _env_for_a_complete_dry_run(tmp_path)
    custom = str(tmp_path / "somewhere-else" / "service.env")
    _installed_env_sh(env, f"export AGENTSTACK_MAIL_ENV={custom}\n")
    env["AGENTSTACK_MAIL_ENV"] = custom

    result = _run(env, "--dry-run")

    assert result.returncode != 0
    assert "must equal the native service env" in result.stderr
    assert "ignoring a managed AGENTSTACK_MAIL_ENV" not in result.stdout


def test_nothing_in_env_sh_is_executed_to_produce_the_evidence(tmp_path):
    """The waiver rests on a literal assignment, not on running the file.

    The first implementation sourced env.sh under `|| true`, which both executed
    whatever else was in the file and kept a value that a half-failed run had
    already exported. Here the assignment only yields the inherited path if it
    is expanded, so a run that still matches would prove the file was executed.
    """
    env = _env_for_a_complete_dry_run(tmp_path)
    inherited = _managed_render_env(env, "previous-render-id")
    parent = str(pathlib.Path(inherited).parent)
    sentinel = tmp_path / "env-sh-executed"
    _installed_env_sh(
        env, f'export AGENTSTACK_MAIL_ENV="$(touch {shlex.quote(str(sentinel))}; printf %s {parent})/service.env"\n'
    )
    env_file = pathlib.Path(env["AGENTSTACK_HOME"]) / "env.sh"
    before = env_file.read_bytes()
    env["AGENTSTACK_MAIL_ENV"] = inherited

    result = _run(env, "--dry-run")

    assert result.returncode != 0
    # With no protection declarations, the original Mail evidence check owns
    # this rejection. The installed file remains data, never executed shell.
    assert "must equal the native service env" in result.stderr
    assert env_file.read_bytes() == before
    assert not sentinel.exists()
    assert "ignoring a managed AGENTSTACK_MAIL_ENV" not in result.stdout


def test_no_installed_env_sh_leaves_the_check_strict(tmp_path):
    """A first install has nothing of its own to recognise, so nothing is waived."""
    env = _env_for_a_complete_dry_run(tmp_path)
    env["AGENTSTACK_MAIL_ENV"] = _managed_render_env(env, "previous-render-id")

    result = _run(env, "--dry-run")

    assert result.returncode != 0
    assert "must equal the native service env" in result.stderr


def test_an_empty_mail_env_is_still_rejected(tmp_path):
    env = _env_for_a_complete_dry_run(tmp_path)
    env["AGENTSTACK_MAIL_ENV"] = ""

    result = _run(env, "--dry-run")

    assert result.returncode != 0
    assert "AGENTSTACK_MAIL_ENV was set but empty" in result.stderr


def test_existing_protection_settings_use_explicit_python_before_preflight(tmp_path):
    env = _env_with_working_deps(tmp_path)
    _installed_env_sh(env, "export AGENTSTACK_PROTECTED_ROOTS='/vault'\n")
    result = _run(env, "--dry-run")
    assert "python3: command not found" not in result.stderr
    assert "preflight: passed" in result.stdout
    assert "would migrate installed AGENTSTACK_PROTECTED_ROOTS" in result.stdout


def test_invalid_installed_protection_still_stops_with_only_explicit_python(tmp_path):
    env = _env_with_working_deps(tmp_path)
    _installed_env_sh(env, 'export AGENTSTACK_PROTECTED_ROOTS="$HOME/vault"\n')
    path = pathlib.Path(env["AGENTSTACK_HOME"]) / "env.sh"
    before = path.read_bytes()
    result = _run(env, "--dry-run")
    assert result.returncode == 2
    assert "expansion inside double quotes" in result.stderr
    assert path.read_bytes() == before
    assert "preflight: passed" not in result.stdout


@pytest.mark.parametrize("name", ["AGENTSTACK_PROTECTED_ROOTS", "AGENTSTACK_EXTRA_PROTECTED_ROOTS"])
@pytest.mark.parametrize("first", ["OTHER=value", "OTHER=value MORE=value"])
def test_multiple_export_operands_stop_real_dry_run_without_writing(tmp_path, name, first):
    env = _env_with_working_deps(tmp_path)
    _installed_env_sh(env, f"export {first} {name}=/previous/scope\n")
    path = pathlib.Path(env["AGENTSTACK_HOME"]) / "env.sh"
    before = path.read_bytes()

    result = _run(env, "--dry-run")

    assert result.returncode == 2, result.stdout + result.stderr
    assert "multiple export operands" in result.stderr
    assert path.read_bytes() == before
    assert not (path.parent / "install-state.json").exists()
    assert not list(path.parent.glob("env.sh.*"))
    assert "preflight: passed" not in result.stdout


@pytest.mark.parametrize("kind", ["directory", "dangling-symlink"])
def test_existing_nonregular_protection_file_is_not_absence(tmp_path, kind):
    env = _env_with_working_deps(tmp_path)
    path = pathlib.Path(env["AGENTSTACK_HOME"]) / "env.sh"
    path.parent.mkdir()
    if kind == "directory":
        path.mkdir()
    else:
        path.symlink_to(tmp_path / "missing-target")
    result = _run(env, "--dry-run")
    assert result.returncode == 2
    assert "env.sh must be a readable regular file" in result.stderr
    assert "preflight: passed" not in result.stdout
    assert path.is_dir() if kind == "directory" else path.is_symlink()
