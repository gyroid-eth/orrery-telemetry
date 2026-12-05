"""Runtime fixes: launchd unload observation, private signals, tmux targets.

The tests use fake ``launchctl`` output and throwaway tmux sockets.  They never
touch the machine's own services.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import pathlib
import plistlib
import re
import shlex
import stat
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PACKAGE_SRC = ROOT / "packages" / "agentstack_mail" / "src"
LAUNCHD_HELPER = ROOT / "scripts" / "lib" / "launchd_helpers.sh"
if str(PACKAGE_SRC) not in sys.path:
    sys.path.insert(0, str(PACKAGE_SRC))


def _fake_launchctl(tmp_path: pathlib.Path, body: str) -> pathlib.Path:
    directory = tmp_path / "fake-bin"
    directory.mkdir()
    script = directory / "launchctl"
    script.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    script.chmod(0o755)
    return directory


def _run_with_helper(
    tmp_path: pathlib.Path,
    fake: pathlib.Path,
    call: str,
) -> int:
    script = "\n".join(
        [
            "set -u",
            f"PATH={shlex.quote(str(fake))}:/usr/bin:/bin",
            "export PATH",
            "AGENTSTACK_LAUNCHD_POLL_INTERVAL=0.02",
            "export AGENTSTACK_LAUNCHD_POLL_INTERVAL",
            f". {shlex.quote(str(LAUNCHD_HELPER))}",
            "rc=0",
            call + " || rc=$?",
            'printf "%s" "$rc"',
        ]
    )
    done = subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert done.returncode == 0, done.stderr
    return int(done.stdout.strip())


SERVICE_LOOKUP = '[[ "$*" == "print gui/501/org.example.job" ]] || exit 90\n'
SERVICE_ABSENCE = 'Could not find service "org.example.job" in domain for user gui: 501'
SERVICE_UNLOADED = SERVICE_LOOKUP + f"printf '%s\\n' {shlex.quote(SERVICE_ABSENCE)} >&2\nexit 113\n"
SERVICE_LOADED = SERVICE_LOOKUP + "exit 0\n"


@pytest.mark.parametrize(("status", "diagnostic", "stream", "expected"), [
    pytest.param(0, "", 2, 1, id="registered"),
    pytest.param(113, "Bad request.\n" + SERVICE_ABSENCE, 2, 0, id="absent"),
    pytest.param(113, SERVICE_ABSENCE, 1, 2, id="stdout-is-not-evidence"),
    pytest.param(113, "No such process", 2, 2, id="unknown-diagnostic"),
    pytest.param(113, SERVICE_ABSENCE.replace(".job\"", ".job+helper\""), 2, 2, id="other-label"),
    pytest.param(113, SERVICE_ABSENCE.replace("501", "502"), 2, 2, id="other-domain"),
    pytest.param(113, 'Could not find service "org.example.job"', 2, 2, id="missing-domain"),
    pytest.param(112, "Could not find domain for user gui: 501", 2, 2, id="missing-domain-status"),
    pytest.param(1, "Permission denied", 2, 2, id="permission"),
    pytest.param(1, SERVICE_ABSENCE, 2, 2, id="wrong-status"),
])
def test_wait_classifies_the_target_service_lookup(tmp_path, status, diagnostic, stream, expected):
    body = SERVICE_LOOKUP + f"printf '%s\\n' {shlex.quote(diagnostic)} >&{stream}\nexit {status}\n"
    fake = _fake_launchctl(tmp_path, body)
    assert _run_with_helper(
        tmp_path, fake, "agentstack_wait_launchd_unloaded gui/501 org.example.job 0",
    ) == expected


@pytest.mark.parametrize("domain", ["gui/", "gui/abc", "gui/501/extra", "user/abc", "pid/"])
def test_wait_rejects_invalid_domains_before_querying_launchctl(tmp_path, domain):
    queried = tmp_path / "queried"
    fake = _fake_launchctl(tmp_path, f"touch {shlex.quote(str(queried))}\nexit 0\n")
    assert _run_with_helper(
        tmp_path, fake, f"agentstack_wait_launchd_unloaded {shlex.quote(domain)} org.example.job 0",
    ) == 2
    assert not queried.exists()


def test_service_absence_is_case_sensitive_even_with_nocasematch(tmp_path):
    wrong_case = SERVICE_ABSENCE.replace("org.example.job", "org.example.Job")
    body = SERVICE_LOOKUP + f"printf '%s\\n' {shlex.quote(wrong_case)} >&2\nexit 113\n"
    fake = _fake_launchctl(tmp_path, body)
    assert _run_with_helper(
        tmp_path, fake, "shopt -s nocasematch\nagentstack_wait_launchd_unloaded gui/501 org.example.job 0",
    ) == 2


@pytest.mark.parametrize(("replies", "timeout", "expected"), [
    pytest.param([0, 113, 113], 2, 0, id="asynchronous-unload"),
    pytest.param([113, 112], 2, 2, id="domain-disappears-on-confirmation"),
    pytest.param([113, 0], 0, 1, id="service-reappears-at-deadline"),
    pytest.param([113, 0, 113, 113], 2, 0, id="reappearance-resets-confirmation"),
])
def test_wait_rechecks_only_the_target_service(tmp_path, replies, timeout, expected):
    counter = tmp_path / "calls"
    cases = []
    for count, status in enumerate(replies, 1):
        diagnostic = {
            0: "",
            112: "Could not find domain for user gui: 501",
            113: SERVICE_ABSENCE,
        }[status]
        cases.append(f"{count}) printf '%s\\n' {shlex.quote(diagnostic)} >&2; exit {status} ;;")
    body = SERVICE_LOOKUP + (
        f"counter={shlex.quote(str(counter))}\n"
        'count=0\n[[ ! -f "$counter" ]] || count=$(cat "$counter")\n'
        'count=$((count + 1))\nprintf "%s" "$count" > "$counter"\n'
        'case "$count" in\n' + "\n".join(cases) + "\nesac\nexit 90\n"
    )
    fake = _fake_launchctl(tmp_path, body)
    # Check the reply sequence independently of worker scheduling delays.
    # Unsetting SECONDS removes Bash's special wall-clock behavior.
    script = (
        "unset SECONDS\nSECONDS=0\n"
        f"agentstack_wait_launchd_unloaded gui/501 org.example.job {timeout}"
    )
    assert _run_with_helper(
        tmp_path, fake, script,
    ) == expected
    assert int(counter.read_text()) == len(replies)


def _extract_function(path: pathlib.Path, name: str, end_marker: str | None = None) -> str:
    text = path.read_text(encoding="utf-8")
    start = text.index(name + "() {")
    marker = end_marker or "\n}\n"
    end = text.index(marker, start) + len(marker)
    return text[start:end]


def test_installer_wrapper_keeps_the_three_values(tmp_path):
    wrapper = _extract_function(
        ROOT / "scripts" / "install.sh",
        "wait_for_launchd_unload",
        "\n} # end wait_for_launchd_unload",
    )
    scenarios = {
        "unloaded": (SERVICE_UNLOADED, 0),
        "loaded": (SERVICE_LOADED, 1),
        "unobservable": (
            """\
case "$1" in
  print) echo 'Could not find domain gui/501' >&2; exit 1 ;;
esac
exit 1
""",
            2,
        ),
    }
    for name, (body, expected) in scenarios.items():
        case_dir = tmp_path / name
        case_dir.mkdir()
        fake = _fake_launchctl(case_dir, body)
        script = "\n".join(
            [
                "set -u",
                f"PATH={shlex.quote(str(fake))}:/usr/bin:/bin",
                "export PATH",
                "AGENTSTACK_LAUNCHD_POLL_INTERVAL=0.02",
                "export AGENTSTACK_LAUNCHD_POLL_INTERVAL",
                f". {shlex.quote(str(LAUNCHD_HELPER))}",
                wrapper,
                "rc=0",
                'wait_for_launchd_unload "gui/501/org.example.job" 1 || rc=$?',
                'printf "%s" "$rc"',
            ]
        )
        done = subprocess.run(
            ["/bin/bash", "-c", script],
            env={"PATH": "/usr/bin:/bin", "HOME": str(case_dir)},
            text=True,
            capture_output=True,
            timeout=20,
        )
        assert done.returncode == 0, done.stderr
        assert done.stdout.strip() == str(expected), name


@contextlib.contextmanager
def _umask(value: int):
    previous = os.umask(value)
    try:
        yield
    finally:
        os.umask(previous)


def _notification_settings(signals_dir: pathlib.Path):
    import types

    return types.SimpleNamespace(
        notifications=types.SimpleNamespace(
            enabled=True,
            include_metadata=True,
            signals_dir=str(signals_dir),
            debounce_ms=0,
        )
    )


def test_storage_creates_private_signal_tree_under_group_writable_umask(tmp_path):
    storage = pytest.importorskip("agentstack_mail.storage")
    assert pathlib.Path(storage.__file__).resolve().is_relative_to(ROOT.resolve())
    import asyncio

    signals = tmp_path / "signals"
    settings = _notification_settings(signals)
    with _umask(0o0002):
        emitted = asyncio.run(
            storage.emit_notification_signal(
                settings,
                "project-one",
                "AgentOne",
                {"id": 7, "from": "Sender", "subject": "hello", "importance": "normal"},
            )
        )
    assert emitted is True
    paths = [
        signals,
        signals / "projects",
        signals / "projects" / "project-one",
        signals / "projects" / "project-one" / "agents",
        signals / "projects" / "project-one" / "agents" / "AgentOne",
    ]
    for path in paths:
        assert stat.S_IMODE(path.stat().st_mode) == 0o700, path
    signal_file = paths[-1] / "7.signal"
    assert stat.S_IMODE(signal_file.stat().st_mode) == 0o600
    assert json.loads(signal_file.read_text())["message"]["id"] == 7


def test_storage_refuses_a_symlinked_signal_root(tmp_path):
    storage = pytest.importorskip("agentstack_mail.storage")
    import asyncio

    target = tmp_path / "elsewhere"
    target.mkdir()
    signals = tmp_path / "signals"
    signals.symlink_to(target, target_is_directory=True)
    settings = _notification_settings(signals)
    with _umask(0o0002):
        emitted = asyncio.run(
            storage.emit_notification_signal(
                settings,
                "project-one",
                "AgentOne",
                {"id": 8, "from": "Sender", "subject": "hello", "importance": "normal"},
            )
        )
    assert emitted is False
    assert not list(target.rglob("*.signal"))


def test_watcher_signal_directory_snippet_is_private_under_group_writable_umask(tmp_path):
    text = (ROOT / "hooks" / "watch_agent_mail_signals.sh").read_text(encoding="utf-8")
    match = re.search(r"# Ensure signals directory exists.*?\nfi\n", text, re.DOTALL)
    assert match, "signal directory bootstrap missing from the watcher"
    signals = tmp_path / "signals"
    script = "\n".join(
        [
            "set -eu",
            f"SIGNALS_DIR={shlex.quote(str(signals))}",
            "umask 0002",
            match.group(0),
        ]
    )
    done = subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        text=True,
        capture_output=True,
    )
    assert done.returncode == 0, done.stderr
    assert stat.S_IMODE(signals.stat().st_mode) == 0o700


def test_installer_creates_signals_private_under_group_writable_umask(tmp_path):
    function = _extract_function(
        ROOT / "scripts" / "install.sh",
        "write_native_mail_env",
    )
    state = tmp_path / "state"
    (state / "archive").mkdir(parents=True)
    database = tmp_path / "storage.sqlite3"
    database.write_text("", encoding="utf-8")
    signals = state / "signals"
    script = "\n".join(
        [
            "set -eu",
            "MCP_URL=http://127.0.0.1:19876/mcp",
            "DRY_RUN=false",
            f"NATIVE_MAIL_ENV={shlex.quote(str(tmp_path / 'run' / 'service.env'))}",
            f"NATIVE_MAIL_SERVICE_ROOT={shlex.quote(str(tmp_path / 'mail'))}",
            f"SIGNALS_DIR={shlex.quote(str(signals))}",
            f"NATIVE_MAIL_STATE_ROOT={shlex.quote(str(state))}",
            f"MAIL_DB={shlex.quote(str(database))}",
            f"NATIVE_MAIL_MANAGEMENT_SOCKET={shlex.quote(str(tmp_path / 'mail.sock'))}",
            "umask 0002",
            "plan() { :; }",
            'die() { printf "%s\\n" "$*" >&2; exit 1; }',
            "mcp_local_server_parts() { printf '127.0.0.1|19876|/mcp'; }",
            "emit_native_mail_env() { :; }",
            function,
            "write_native_mail_env",
        ]
    )
    done = subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        text=True,
        capture_output=True,
    )
    assert done.returncode == 0, done.stderr
    assert stat.S_IMODE(signals.stat().st_mode) == 0o700


def test_installer_initializes_signals_for_an_existing_state_root(tmp_path):
    function = _extract_function(
        ROOT / "scripts" / "install.sh",
        "initialize_native_mail_state",
    )
    state = tmp_path / "state"
    (state / "archive").mkdir(parents=True)
    database = tmp_path / "storage.sqlite3"
    database.write_text("", encoding="utf-8")
    signals = state / "signals"
    script = "\n".join(
        [
            "set -eu",
            f"MAIL_DB={shlex.quote(str(database))}",
            f"NATIVE_MAIL_STATE_ROOT={shlex.quote(str(state))}",
            f"SIGNALS_DIR={shlex.quote(str(signals))}",
            "DRY_RUN=false",
            "umask 0002",
            function,
            "initialize_native_mail_state",
        ]
    )
    done = subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        text=True,
        capture_output=True,
    )
    assert done.returncode == 0, done.stderr
    assert stat.S_IMODE(signals.stat().st_mode) == 0o700


def test_mail_units_pin_a_private_umask(tmp_path):
    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    runner_payload = text.split("payload = \"\\n\".join([", 1)[1].split("])", 1)[0]
    assert '"set -u",' in runner_payload
    assert '"umask 077",' in runner_payload
    assert "UMask=0077" in text
    assert '"Umask": 63' in text


def test_render_mail_autostart_units_apply_private_umask(tmp_path):
    import plistlib

    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    function = _extract_function(
        ROOT / "scripts" / "install.sh",
        "render_mail_autostart_unit",
        "\n} # end render_mail_autostart_unit",
    )
    python_bin = sys.executable
    for kind in ("launchd", "systemd-user"):
        home = tmp_path / kind
        home.mkdir()
        script = "\n".join(
            [
                "set -eu",
                f"HOME={shlex.quote(str(home))}",
                f"PYTHON_BIN={shlex.quote(python_bin)}",
                f"BIN_DIR={shlex.quote(str(tmp_path / 'bin'))}",
                "DRY_RUN=false",
                "MAIL_AUTOSTART_LABEL=org.example.mail",
                f"NATIVE_MAIL_SERVICE_ROOT={shlex.quote(str(tmp_path / 'mail-service'))}",
                "PATH_VALUE=/usr/bin:/bin",
                "say() { :; }",
                "plan() { :; }",
                'mail_autostart_environment() { printf "HOME=%s\\n" "$HOME"; }',
                function,
                f"render_mail_autostart_unit {shlex.quote(kind)}",
            ]
        )
        done = subprocess.run(
            ["/bin/bash", "-c", script],
            env={"PATH": "/usr/bin:/bin", "HOME": str(home)},
            text=True,
            capture_output=True,
            timeout=20,
        )
        assert done.returncode == 0, done.stderr
        if kind == "launchd":
            plist = plistlib.loads(
                (home / "Library/LaunchAgents/org.example.mail.plist").read_bytes()
            )
            assert plist["Umask"] == 63
        else:
            unit = (home / ".config/systemd/user/org.example.mail.service").read_text()
            assert "UMask=0077" in unit.splitlines()


def test_codex_bridge_does_not_fall_back_when_unload_is_unconfirmed(tmp_path):
    text = (ROOT / "scripts" / "lib" / "codex-app-integration.sh").read_text(encoding="utf-8")
    function = _extract_function(
        ROOT / "scripts" / "lib" / "codex-app-integration.sh",
        "install_service",
    )
    assert "agentstack_wait_launchd_unloaded" in function

    scenarios = {
        "timeout": ("return 1", 1, ()),
        "unobservable": ("return 2", 1, ()),
        "unloaded": ("return 0", 0, ("bootstrap", "kickstart")),
    }
    for name, (stub, expected_rc, expected_calls) in scenarios.items():
        home = tmp_path / name
        home.mkdir()
        (home / "Library/LaunchAgents").mkdir(parents=True)
        installed = tmp_path / f"{name}-installed.plist"
        installed.write_text("<plist><dict/></plist>", encoding="utf-8")
        calls = tmp_path / f"{name}-calls"
        script = "\n".join(
            [
                "set -eu",
                f"HOME={shlex.quote(str(home))}",
                "NO_SERVICE=false",
                "DRY_RUN=false",
                "LABEL=org.example.bridge",
                f"PLIST_INSTALLED={shlex.quote(str(installed))}",
                f"PLIST_LIVE={shlex.quote(str(home / 'Library/LaunchAgents/org.example.bridge.plist'))}",
                "SERVICE_KIND=manual",
                "SERVICE_PATH=''",
                "say() { :; }",
                "plan() { :; }",
                "warn() { :; }",
                'die() { printf "%s\\n" "$*" >&2; exit 1; }',
                f"stop_supervised_background() {{ printf 'stop\\n' >> {shlex.quote(str(calls))}; }}",
                f"start_supervised_background() {{ printf 'fallback\\n' >> {shlex.quote(str(calls))}; }}",
                f"launchctl() {{ printf '%s\\n' \"$*\" >> {shlex.quote(str(calls))}; return 0; }}",
                f"agentstack_wait_launchd_unloaded() {{ {stub}; }}",
                function,
                "install_service",
                f"printf '%s' \"$SERVICE_KIND\"",
            ]
        )
        done = subprocess.run(
            ["/bin/bash", "-c", script],
            env={"PATH": "/usr/bin:/bin", "HOME": str(home)},
            text=True,
            capture_output=True,
            timeout=20,
        )
        assert done.returncode == expected_rc, (name, done.stdout, done.stderr)
        logged = calls.read_text() if calls.exists() else ""
        if expected_calls:
            assert "bootstrap" in logged
            assert "fallback" not in logged
        else:
            assert "bootstrap" not in logged
            assert "fallback" not in logged


def test_tmux_pane_targets_use_the_session_colon_form(tmp_path):
    import shutil

    if not shutil.which("tmux"):
        pytest.skip("tmux is not installed")
    socket = f"scope-runtime-target-{os.getpid()}"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)}
    try:
        subprocess.run(
            ["tmux", "-L", socket, "new-session", "-d", "-s", "probe", "cat"],
            env=env, check=True, timeout=10,
        )
        subprocess.run(
            ["tmux", "-L", socket, "send-keys", "-t", "=probe:", "Updating Codex via", "Enter"],
            env=env, check=True, timeout=10,
        )
        mixed = subprocess.run(
            ["tmux", "-L", socket, "capture-pane", "-t", "=probe", "-p"],
            env=env, text=True, capture_output=True, timeout=10,
        )
        fixed = subprocess.run(
            ["tmux", "-L", socket, "capture-pane", "-t", "=probe:", "-p"],
            env=env, text=True, capture_output=True, timeout=10,
        )
        assert fixed.returncode == 0, fixed.stderr
        assert "Updating Codex via" in fixed.stdout
        # The exact-session form used before the fix is not a pane target on
        # tmux versions that apply the window/pane rules strictly.
        assert mixed.returncode != 0
    finally:
        subprocess.run(
            ["tmux", "-L", socket, "kill-server"],
            env=env, check=False, capture_output=True, timeout=10,
        )

    watcher = (ROOT / "hooks" / "watch_agent_mail_signals.sh").read_text(encoding="utf-8")
    spawn = (ROOT / "hooks" / "spawn_child.sh").read_text(encoding="utf-8")
    assert 'display-message -p -t "=$session_name:"' in watcher
    assert 'capture-pane -t "=$1:"' in spawn
    assert 'capture-pane -t "=$session:"' in spawn
    assert 'display-message -t "=$CHILD_NAME:"' in spawn


def test_installer_records_capabilities_and_resolved_tools():
    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert '"installed_capabilities"' in text
    assert '"instance_origin_key_v1"' in text
    assert '"dashboard_instance_resume_v1"' in text
    assert '"resolved_tools"' in text
    for tool in ("tmux", "lsof", "launchctl", "systemd-run", "systemctl"):
        assert f'"{tool}"' in text
    assert 'scope_migrate_checks.py' in text
    assert 'scripts/lib/launchd_helpers.sh' in text


def test_storage_rejects_a_group_writable_signals_directory(tmp_path):
    storage = pytest.importorskip("agentstack_mail.storage")
    import asyncio

    signals = tmp_path / "signals"
    signals.mkdir(mode=0o775)
    signals.chmod(0o775)
    settings = _notification_settings(signals)
    with _umask(0o0002):
        emitted = asyncio.run(
            storage.emit_notification_signal(
                settings,
                "project-one",
                "AgentOne",
                {"id": 21, "from": "Sender", "subject": "hello", "importance": "normal"},
            )
        )
    assert emitted is False
    assert not list(signals.rglob("*.signal"))


def test_storage_warns_once_for_a_group_writable_parent_directory(tmp_path, caplog):
    storage = pytest.importorskip("agentstack_mail.storage")
    import asyncio
    import logging

    unsafe = tmp_path / "unsafe"
    unsafe.mkdir(mode=0o775)
    unsafe.chmod(0o775)
    signals = unsafe / "signals"
    settings = _notification_settings(signals)
    with _umask(0o0002), caplog.at_level(logging.WARNING, logger=storage.__name__):
        for message_id in (22, 23):
            emitted = asyncio.run(
                storage.emit_notification_signal(
                    settings, "project-one", "AgentOne",
                    {"id": message_id, "subject": "private subject"},
                )
            )
            assert emitted is False
    assert not signals.exists()
    assert not list(unsafe.rglob("*.signal"))
    records = [record for record in caplog.records if record.name == storage.__name__]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    warning = records[0].getMessage()
    assert "PermissionError" in warning
    assert f"errno={errno.EPERM}" in warning
    assert f"path={str(unsafe)!r}" in warning
    assert "signal path ancestor is writable by others" in warning
    assert "private subject" not in warning


@pytest.mark.parametrize("error_number", [errno.EACCES, errno.ENOSPC])
@pytest.mark.parametrize("absolute_filename", [False, True])
def test_storage_warns_once_for_different_temporary_signal_names(
    tmp_path, monkeypatch, caplog, error_number, absolute_filename,
):
    storage = pytest.importorskip("agentstack_mail.storage")
    import asyncio

    settings = _notification_settings(tmp_path / "signals")
    filenames = []

    def fail_write(root, project, agent, message_id, payload):
        filename = f".{message_id}.signal.100.{len(filenames)}.tmp"
        if absolute_filename:
            filename = str(root / "projects" / project / "agents" / agent / filename)
        filenames.append(filename)
        raise OSError(error_number, os.strerror(error_number), filename)

    monkeypatch.setattr(storage, "_SIGNAL_WRITE_WARNED", set())
    monkeypatch.setattr(storage, "_write_notification_signal_fd_relative", fail_write)
    monkeypatch.setattr(storage, "_write_notification_signal_portable", fail_write)
    with caplog.at_level("WARNING", logger=storage.__name__):
        for message_id in (1, 2, 3):
            assert not asyncio.run(storage.emit_notification_signal(
                settings, "project-one", "AgentOne", {"id": message_id},
            ))

    assert len(set(filenames)) == 3
    assert len(storage._SIGNAL_WRITE_WARNED) == 1
    records = [record for record in caplog.records if record.name == storage.__name__]
    assert len(records) == 1
    assert f"path={filenames[0]!r}" in records[0].getMessage()


def test_storage_limits_warning_state_and_output_for_distinct_destinations(tmp_path, monkeypatch, caplog):
    storage = pytest.importorskip("agentstack_mail.storage")
    import asyncio

    settings = _notification_settings(tmp_path / "signals")
    limit = storage._SIGNAL_WRITE_WARNING_LIMIT

    def fail_write(root, project, agent, message_id, payload):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), f".{message_id}.signal.100.tmp")

    async def emit_distinct():
        for index in range(limit + 5):
            assert not await storage.emit_notification_signal(
                settings, "project-one", f"Agent{index}", {"id": index},
            )
            assert len(storage._SIGNAL_WRITE_WARNED) <= limit

    monkeypatch.setattr(storage, "_SIGNAL_WRITE_WARNED", set())
    monkeypatch.setattr(storage, "_write_notification_signal_fd_relative", fail_write)
    monkeypatch.setattr(storage, "_write_notification_signal_portable", fail_write)
    with caplog.at_level("WARNING", logger=storage.__name__):
        asyncio.run(emit_distinct())

    assert len(storage._SIGNAL_WRITE_WARNED) == limit
    assert len([record for record in caplog.records if record.name == storage.__name__]) == limit


def test_storage_rejects_a_symlinked_ancestor(tmp_path):
    storage = pytest.importorskip("agentstack_mail.storage")
    import asyncio

    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    signals = link / "signals"
    settings = _notification_settings(signals)
    with _umask(0o0002):
        emitted = asyncio.run(
            storage.emit_notification_signal(
                settings,
                "project-one",
                "AgentOne",
                {"id": 23, "from": "Sender", "subject": "hello", "importance": "normal"},
            )
        )
    assert emitted is False
    assert not list(real.rglob("*.signal"))


def test_windows_portable_writer_does_not_require_fchmod(tmp_path, monkeypatch):
    storage = pytest.importorskip("agentstack_mail.storage")
    signals = tmp_path / "signals"
    monkeypatch.delattr(os, "fchmod", raising=False)
    storage._write_notification_signal_portable(
        signals, "project-one", "AgentOne", 31, '{"ok": true}'
    )
    target = signals / "projects/project-one/agents/AgentOne/31.signal"
    assert json.loads(target.read_text())["ok"] is True


def test_windows_portable_writer_cleans_up_a_failed_write(tmp_path, monkeypatch):
    storage = pytest.importorskip("agentstack_mail.storage")
    signals = tmp_path / "signals"

    def fail_replace(*_args, **_kwargs):
        raise OSError("replace failed")

    monkeypatch.setattr(storage.os, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        storage._write_notification_signal_portable(
            signals, "project-one", "AgentOne", 32, '{"ok": true}'
        )
    assert not list(signals.rglob("*.tmp"))


def test_installer_refuses_a_symlinked_mail_service_directory(tmp_path):
    function = _extract_function(
        ROOT / "scripts" / "install.sh",
        "write_native_mail_env",
    )
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    script = "\n".join(
        [
            "set -eu",
            "MCP_URL=http://127.0.0.1:19876/mcp",
            "DRY_RUN=false",
            f"NATIVE_MAIL_ENV={shlex.quote(str(link / 'service.env'))}",
            f"NATIVE_MAIL_SERVICE_ROOT={shlex.quote(str(tmp_path / 'mail'))}",
            "SIGNALS_DIR=",
            "umask 0002",
            "plan() { :; }",
            'die() { printf "DIE %s\\n" "$*" >&2; exit 1; }',
            "mcp_local_server_parts() { printf '127.0.0.1|19876|/mcp'; }",
            "emit_native_mail_env() { :; }",
            function,
            "write_native_mail_env",
        ]
    )
    done = subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        text=True,
        capture_output=True,
    )
    assert done.returncode != 0
    assert "unsafe Mail service directory" in done.stderr


def test_git_matched_mail_build_claims_the_origin_capability(tmp_path):
    head = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        text=True, capture_output=True, check=True,
    ).stdout.strip()
    repo_package = str(ROOT / "packages" / "agentstack_mail")
    service_root = tmp_path / "mail-service"
    managed_venv = service_root / "candidates" / "build" / "venv"
    managed_venv.mkdir(parents=True)
    deployment = service_root / "renders" / "deployment.json"
    deployment.parent.mkdir(parents=True)
    deployment.write_text("{}", encoding="utf-8")
    (deployment.parent / "mail-origin.json").write_text(
        '{"managed_checkout_build":true}', encoding="utf-8"
    )
    external_venv = tmp_path / "external" / "venv"
    external_venv.mkdir(parents=True)
    unrecorded_venv = service_root / "candidates" / "unrecorded" / "venv"
    unrecorded_venv.mkdir(parents=True)
    for venv in (managed_venv, external_venv):
        (venv / ".orrery-venv-origin.json").write_text(
            '{"managed_checkout_build":true}', encoding="utf-8"
        )
    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    start = text.index("  # `instance_origin_key_v1` describes")
    end = text.index('  if [[ -n "$MAIL_UPDATE_RESULT" ]]; then', start)
    block = "capability_fixture() {\n" + text[start:end] + "\nprintf '%s' \"$mail_origin_capable\"\n}"
    scenarios = [
        # source id, tree, identified, explicit, package, venv, expected
        ("old-source", "return 1", "true", "", repo_package, managed_venv, "false"),
        (head, "return 1", "true", "", repo_package, managed_venv, "true"),
        ("other-commit", "return 0", "true", "", repo_package, managed_venv, "true"),
        # The source id defaults to HEAD even when deployment is unidentified.
        (head, "return 0", "false", "", repo_package, managed_venv, "false"),
        # An explicit venv or an external package tree is not this checkout.
        (head, "return 0", "true", "1", repo_package, managed_venv, "false"),
        (head, "return 0", "true", "", str(tmp_path / "external"), managed_venv, "false"),
        # A second no-flag install still adopts the external venv; provenance
        # (managed candidates path) must keep the flag false.
        (head, "return 0", "true", "", repo_package, external_venv, "false"),
        # A candidate without a build-time provenance record is not proven.
        (head, "return 0", "true", "", repo_package, unrecorded_venv, "false"),
    ]
    for source, tree_result, identified, explicit, package, venv, expected in scenarios:
        script = "\n".join(
            [
                "set -eu",
                f"REPO_ROOT={shlex.quote(str(ROOT))}",
                f"NATIVE_MAIL_SOURCE_ID={shlex.quote(source)}",
                f"NATIVE_MAIL_DEPLOYMENT_IDENTIFIED={identified}",
                f"NATIVE_MAIL_VENV_EXPLICIT={shlex.quote(explicit)}",
                f"NATIVE_MAIL_PACKAGE_SOURCE={shlex.quote(package)}",
                f"NATIVE_MAIL_SERVICE_ROOT={shlex.quote(str(service_root))}",
                f"NATIVE_MAIL_VENV={shlex.quote(str(venv))}",
                f"NATIVE_MAIL_DEPLOYMENT={shlex.quote(str(deployment))}",
                f"mail_package_unchanged() {{ {tree_result}; }}",
                block,
                "capability_fixture",
            ]
        )
        done = subprocess.run(
            ["/bin/bash", "-c", script],
            env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
            text=True, capture_output=True,
        )
        assert done.returncode == 0, done.stderr
        assert done.stdout.strip() == expected, (source, done.stdout, done.stderr)


def _resolved_tool_function():
    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    start = text.index("def _resolved_tool(name):")
    end = text.index('\n\nmanifest["resolved_tools"]', start)
    namespace = {"os": os, "pathlib": pathlib, "shutil": __import__("shutil")}
    exec(text[start:end], namespace)
    return namespace["_resolved_tool"]


def test_resolved_tools_reject_a_writable_ancestor(tmp_path, monkeypatch):
    resolve = _resolved_tool_function()
    safe = tmp_path / "safe" / "bin"
    safe.mkdir(parents=True, mode=0o755)
    tool = safe / "tool"
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(safe))
    assert resolve("tool") == str(tool.resolve())

    writable = tmp_path / "writable" / "bin"
    writable.mkdir(parents=True, mode=0o777)
    writable.chmod(0o777)
    tool2 = writable / "tool"
    tool2.write_text("#!/bin/sh\n", encoding="utf-8")
    tool2.chmod(0o755)
    monkeypatch.setenv("PATH", str(writable))
    assert resolve("tool") is None


def test_dashboard_unobservable_unload_keeps_the_plist_and_does_not_fallback(tmp_path):
    function = _extract_function(ROOT / "scripts" / "install.sh", "start_service")
    plist = tmp_path / "org.example.dashboard.plist"
    plist.write_text("DASHBOARD", encoding="utf-8")
    fallback = tmp_path / "fallback"
    script = "\n".join(
        [
            "set -eu",
            "LABEL=org.example.dashboard",
            "SERVICE_PATH=''",
            "DRY_RUN=false",
            "ACTIVE_SERVICE_KIND=''",
            "SERVICE_FALLBACK_USED=false",
            f"TEST_PLIST={shlex.quote(str(plist))}",
            f"TEST_FALLBACK={shlex.quote(str(fallback))}",
            "say() { :; }",
            "warn() { :; }",
            'die() { printf "DIE %s\\n" "$*" >&2; exit 1; }',
            f"render_launchd_plist() {{ SERVICE_PATH='{plist}'; }}",
            "launchctl() { return 0; }",
            "wait_for_launchd_unload() { return 2; }",
            f"start_supervised_background() {{ printf 'started\\n' > {shlex.quote(str(fallback))}; }}",
            function,
            "start_service launchd",
        ]
    )
    done = subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        text=True,
        capture_output=True,
    )
    assert done.returncode != 0
    assert "could not observe launchd domain" in done.stderr
    assert plist.read_text() == "DASHBOARD"
    assert not fallback.exists()


def _autostart_staging_scenario(tmp_path, unit, *, restore_copy_fails=False, backup=None,
                                enable_fails=False):
    installer = ROOT / "scripts/install.sh"
    render_name = f"render_mail_{unit}_unit"
    enable_name = f"enable_mail_{unit}"
    end = "\n} # end " + enable_name if unit == "watcher" else None
    render = _extract_function(installer, render_name, "\n} # end " + render_name)
    enable = _extract_function(installer, enable_name, end)
    home = tmp_path / "home"
    (home / "Library/LaunchAgents").mkdir(parents=True)
    label = "org.example.watcher" if unit == "watcher" else "org.example.trigger"
    live = home / "Library/LaunchAgents" / f"{label}.plist"
    original = plistlib.dumps({"Label": label, "ProgramArguments": ["/bin/sleep", "1"]})
    live.write_bytes(original)
    if backup is not None:
        live.with_suffix(".plist.prev").write_bytes(backup)
    (tmp_path / "service.env").write_text("# live\n", encoding="utf-8")
    calls = tmp_path / "launchctl-calls"
    launchctl_body = """\
case "$1" in
  bootstrap) exit 1 ;;
  *) exit 0 ;;
esac
"""
    if enable_fails:
        launchctl_body = "exit 1\n"
    log = shlex.quote(str(calls))
    fake = _fake_launchctl(
        tmp_path, f"""printf '%s\\n' "$1" >> {log}\n""" + launchctl_body,
    )
    (fake / "uname").write_text("#!/bin/sh\necho Darwin\n", encoding="utf-8")
    (fake / "uname").chmod(0o755)
    script = "\n".join(
        [
            "set -eu",
            f"HOME={shlex.quote(str(home))}",
            f"BIN_DIR={shlex.quote(str(tmp_path / 'bin'))}",
            f"PYTHON_BIN={shlex.quote(sys.executable)}",
            "PATH_VALUE=/usr/bin:/bin",
            f"NATIVE_MAIL_SERVICE_ROOT={shlex.quote(str(tmp_path / 'mail'))}",
            f"MAIL_ENV={shlex.quote(str(tmp_path / 'service.env'))}",
            f"HOOKS_DIR={shlex.quote(str(tmp_path / 'hooks'))}",
            f"RUNTIME_DIR={shlex.quote(str(tmp_path / 'runtime'))}",
            "MAIL_AUTOSTART_LABEL=org.example.trigger",
            "MAIL_WATCHER_LABEL=org.example.watcher",
            "MAIL_AUTOSTART_SERVICE_PATH=''",
            "AGENT_MAIL_AUTOSTART_PATH=''",
            "AGENT_MAIL_WATCHER_PATH=''",
            "AGENT_MAIL_AUTOSTART_KIND=''",
            "AGENT_MAIL_WATCHER_KIND=''",
            "DRY_RUN=false",
            "say() { :; }",
            'warn() { printf "%s\\n" "$*" >&2; }',
            "plan() { :; }",
            'die() { printf "DIE %s\\n" "$*" >&2; exit 1; }',
            f"wait_for_launchd_unload() {{ echo wait >> {log}; "
            f"return {0 if restore_copy_fails else 2}; }}",
            'cp() { [[ "$1" != *.prev ]] && command cp "$@"; }' if restore_copy_fails else "",
            "mail_autostart_environment() { printf 'HOME=%s\\n' \"$HOME\"; }",
            "mail_watcher_environment() { printf 'HOME=%s\\n' \"$HOME\"; }",
            "migrate_legacy_mail_watcher_lock() { :; }",
            f"stop_tmux_mail_watcher() {{ echo stop-tmux >> {log}; }}",
            "start_supervised_background() { :; }",
            f". {shlex.quote(str(ROOT / 'scripts/lib/launchd_helpers.sh'))}",
            _extract_function(installer, "restore_launchd_plist"),
            _extract_function(installer, "validate_launchd_plist_backup"),
            render,
            enable,
            enable_name,
            "echo install-continued",
        ]
    )
    done = None
    for _ in range(2):
        done = subprocess.run(
            ["/bin/bash", "-c", script],
            env={"PATH": f"{fake}:/usr/bin:/bin", "HOME": str(home)},
            text=True,
            capture_output=True,
        )
    return done, live, original


@pytest.mark.parametrize("unit,label", [
    ("autostart", "org.example.trigger"),
    ("watcher", "org.example.watcher"),
])
def test_launchd_install_continues_when_mail_enable_fails(tmp_path, unit, label):
    backup = plistlib.dumps({"Label": label, "ProgramArguments": ["/bin/sleep", "2"]})
    done, live, original = _autostart_staging_scenario(
        tmp_path, unit, backup=backup, enable_fails=True,
    )

    assert done.returncode == 0, done.stderr
    assert "install-continued" in done.stdout
    assert "could not enable the ORRERY Mail" in done.stderr
    assert live.read_bytes() == original
    assert live.with_suffix(".plist.prev").read_bytes() == backup
    assert not list(live.parent.glob("*.staging*"))
    assert (tmp_path / "launchctl-calls").read_text().splitlines() == ["enable", "enable"]


@pytest.mark.parametrize("unit", ["autostart", "watcher"])
@pytest.mark.parametrize("restore_copy_fails", [False, True])
def test_launchd_install_retry_keeps_original_plist_backup(tmp_path, unit, restore_copy_fails):
    done, plist, original = _autostart_staging_scenario(
        tmp_path, unit, restore_copy_fails=restore_copy_fails,
    )
    assert done.returncode != 0
    assert plist.with_suffix(".plist.prev").read_bytes() == original
    assert not list(plist.parent.glob("*.staging*"))
    if restore_copy_fails:
        assert "could not restore" in done.stderr
        assert plistlib.loads(plist.read_bytes())["Label"] == plist.stem
    else:
        assert "could not observe launchd domain" in done.stderr
        assert plist.read_bytes() == original


@pytest.mark.parametrize("unit", ["autostart", "watcher"])
@pytest.mark.parametrize("backup", [b"<plist><dict>", plistlib.dumps({"Label": "org.example.other"})],
                         ids=["malformed", "other-label"])
def test_launchd_install_rejects_invalid_backup_before_bootout(tmp_path, unit, backup):
    done, plist, original = _autostart_staging_scenario(tmp_path, unit, backup=backup)
    assert done.returncode == 1
    assert "cannot reuse launchd backup" in done.stderr
    assert plist.read_bytes() == original
    assert plist.with_suffix(".plist.prev").read_bytes() == backup
    assert not (tmp_path / "launchctl-calls").exists()


@pytest.mark.skipif(not os.access("/usr/bin/plutil", os.X_OK), reason="system plutil unavailable")
def test_launchd_install_rejects_an_unknown_xml_tag_before_bootout(tmp_path):
    payload = {"Label": "org.example.trigger"}
    backup = plistlib.dumps(payload).replace(b"</dict>", b"<invalid/>\n</dict>")
    assert plistlib.loads(backup) == payload

    done, plist, original = _autostart_staging_scenario(tmp_path, "autostart", backup=backup)
    assert done.returncode == 1
    assert "cannot reuse launchd backup" in done.stderr
    assert plist.read_bytes() == original
    assert plist.with_suffix(".plist.prev").read_bytes() == backup
    assert not (tmp_path / "launchctl-calls").exists()


def test_launchd_plist_restore_reports_copy_failure_without_replacing_live_file(tmp_path):
    live = tmp_path / "job.plist"
    previous = tmp_path / "job.plist.prev"
    staging = tmp_path / "job.plist.staging"
    live.write_text("current")
    previous.write_text("previous")
    restore = _extract_function(ROOT / "scripts/install.sh", "restore_launchd_plist")
    script = "\n".join([
        'die() { printf "%s\\n" "$*" >&2; exit 1; }',
        'cp() { echo partial > "$2"; return 1; }',
        restore,
        'restore_launchd_plist "$@"',
    ])
    result = subprocess.run(
        ["/bin/bash", "-c", script, "restore", str(previous), str(live), str(staging)],
        capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert f"previous definition retained at {previous}" in result.stderr
    assert live.read_text() == "current"
    assert previous.read_text() == "previous"
    assert not staging.exists()


def test_installed_capabilities_record_the_origin_flag_as_a_boolean():
    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    start = text.index('origin_capable = os.environ.get("AGENTSTACK_INSTALL_MAIL_ORIGIN_CAPABLE")')
    end = text.index("\n\n\ndef _resolved_tool(name):", start)
    snippet = text[start:end]
    for value, expected in (("true", True), ("false", False)):
        namespace = {"os": os, "manifest": {}}
        os.environ["AGENTSTACK_INSTALL_MAIL_ORIGIN_CAPABLE"] = value
        try:
            exec(snippet, namespace)
        finally:
            os.environ.pop("AGENTSTACK_INSTALL_MAIL_ORIGIN_CAPABLE", None)
        caps = namespace["manifest"]["installed_capabilities"]
        assert caps["instance_origin_key_v1"] is expected
        assert caps["dashboard_instance_resume_v1"] is True


def test_storage_creates_multiple_missing_levels_seven_zero_zero(tmp_path):
    storage = pytest.importorskip("agentstack_mail.storage")
    import asyncio

    signals = tmp_path / "new" / "state" / "signals"
    settings = _notification_settings(signals)
    with _umask(0o0002):
        for message_id in (41, 42):
            emitted = asyncio.run(
                storage.emit_notification_signal(
                    settings,
                    "project-one",
                    "AgentOne",
                    {"id": message_id, "from": "Sender", "subject": "hello", "importance": "normal"},
                )
            )
            assert emitted is True
    for path in (tmp_path / "new", tmp_path / "new" / "state", signals):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700, path
    assert (signals / "projects/project-one/agents/AgentOne/42.signal").is_file()


def test_bridge_staging_is_removed_and_live_plist_survives_unobservable(tmp_path):
    function = _extract_function(
        ROOT / "scripts" / "lib" / "codex-app-integration.sh",
        "install_service",
    )
    home = tmp_path / "home"
    (home / "Library/LaunchAgents").mkdir(parents=True)
    live = home / "Library/LaunchAgents/org.example.bridge.plist"
    live.write_text("OLD", encoding="utf-8")
    installed = tmp_path / "installed.plist"
    installed.write_text("NEW", encoding="utf-8")
    script = "\n".join(
        [
            "set -eu",
            f"HOME={shlex.quote(str(home))}",
            "NO_SERVICE=false",
            "DRY_RUN=false",
            "LABEL=org.example.bridge",
            f"PLIST_INSTALLED={shlex.quote(str(installed))}",
            f"PLIST_LIVE={shlex.quote(str(live))}",
            "SERVICE_KIND=manual",
            "SERVICE_PATH=''",
            "say() { :; }",
            "plan() { :; }",
            "warn() { :; }",
            'die() { printf "DIE %s\\n" "$*" >&2; exit 1; }',
            "stop_supervised_background() { :; }",
            "launchctl() { return 0; }",
            "agentstack_wait_launchd_unloaded() { return 2; }",
            function,
            "install_service",
        ]
    )
    done = subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "HOME": str(home)},
        text=True, capture_output=True,
    )
    assert done.returncode != 0
    assert live.read_text() == "OLD"
    assert not list(live.parent.glob("*.staging*"))


def test_dashboard_staging_is_removed_and_live_plist_survives_unobservable(tmp_path):
    function = _extract_function(ROOT / "scripts" / "install.sh", "start_service")
    home = tmp_path / "home"
    (home / "Library/LaunchAgents").mkdir(parents=True)
    live = home / "Library/LaunchAgents/org.example.dashboard.plist"
    live.write_text("OLD", encoding="utf-8")
    script = "\n".join(
        [
            "set -eu",
            "LABEL=org.example.dashboard",
            "SERVICE_PATH=''",
            "DRY_RUN=false",
            "ACTIVE_SERVICE_KIND=''",
            "SERVICE_FALLBACK_USED=false",
            f"HOME={shlex.quote(str(home))}",
            f"TEST_LIVE={shlex.quote(str(live))}",
            "say() { :; }",
            "warn() { :; }",
            'die() { printf "DIE %s\\n" "$*" >&2; exit 1; }',
            '''render_launchd_plist() {
  if [[ -n "${AGENTSTACK_DASHBOARD_STAGING_PATH:-}" ]]; then
    printf 'NEW' > "$AGENTSTACK_DASHBOARD_STAGING_PATH"
  fi
  SERVICE_PATH="$TEST_LIVE"
}''',
            "launchctl() { return 0; }",
            "wait_for_launchd_unload() { return 2; }",
            "start_supervised_background() { printf 'started\\n'; }",
            function,
            "start_service launchd",
        ]
    )
    done = subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "HOME": str(home)},
        text=True, capture_output=True,
    )
    assert done.returncode != 0
    assert live.read_text() == "OLD"
    assert "started" not in done.stdout
    assert not list(live.parent.glob("*.staging*"))


def test_dashboard_removes_the_old_plist_before_supervised_fallback(tmp_path):
    function = _extract_function(ROOT / "scripts" / "install.sh", "start_service")
    home = tmp_path / "home"
    (home / "Library/LaunchAgents").mkdir(parents=True)
    live = home / "Library/LaunchAgents/org.example.dashboard.plist"
    live.write_text("OLD", encoding="utf-8")
    started = tmp_path / "started"
    script = "\n".join(
        [
            "set -eu",
            "LABEL=org.example.dashboard",
            "SERVICE_PATH=''",
            "DRY_RUN=false",
            "ACTIVE_SERVICE_KIND=''",
            "SERVICE_FALLBACK_USED=false",
            f"HOME={shlex.quote(str(home))}",
            f"TEST_LIVE={shlex.quote(str(live))}",
            "say() { :; }",
            "warn() { :; }",
            'die() { printf "DIE %s\\n" "$*" >&2; exit 1; }',
            '''render_launchd_plist() {
  if [[ -n "${AGENTSTACK_DASHBOARD_STAGING_PATH:-}" ]]; then
    printf 'NEW' > "$AGENTSTACK_DASHBOARD_STAGING_PATH"
  fi
  SERVICE_PATH="$TEST_LIVE"
}''',
            '''launchctl() {
  [[ "$1" == enable ]] && return 1
  return 0
}''',
            "wait_for_launchd_unload() { return 0; }",
            f"start_supervised_background() {{ printf 'started' > {shlex.quote(str(started))}; }}",
            function,
            "start_service launchd",
        ]
    )
    done = subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "HOME": str(home)},
        text=True, capture_output=True,
    )
    assert done.returncode == 0, done.stderr
    assert not live.exists()
    assert started.read_text() == "started"
    assert not list(live.parent.glob("*.staging*"))


def test_storage_resolves_an_allowed_os_alias_parent(tmp_path, monkeypatch):
    storage = pytest.importorskip("agentstack_mail.storage")
    import asyncio

    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(
        storage,
        "_SIGNAL_SYSTEM_SYMLINKS",
        set(storage._SIGNAL_SYSTEM_SYMLINKS) | {str(alias)},
    )
    signals = alias / "new" / "signals"
    settings = _notification_settings(signals)
    with _umask(0o0002):
        emitted = asyncio.run(
            storage.emit_notification_signal(
                settings,
                "project-one",
                "AgentOne",
                {"id": 51, "from": "Sender", "subject": "hello", "importance": "normal"},
            )
        )
    assert emitted is True
    for path in (real / "new", real / "new" / "signals"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700, path


def test_storage_rejects_a_writable_directory_on_the_alias_real_side(tmp_path, monkeypatch):
    storage = pytest.importorskip("agentstack_mail.storage")
    import asyncio

    writable = tmp_path / "writable"
    writable.mkdir(mode=0o777)
    writable.chmod(0o777)
    real = writable / "real"
    real.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(
        storage,
        "_SIGNAL_SYSTEM_SYMLINKS",
        set(storage._SIGNAL_SYSTEM_SYMLINKS) | {str(alias)},
    )
    signals = alias / "signals"
    settings = _notification_settings(signals)
    with _umask(0o0002):
        emitted = asyncio.run(
            storage.emit_notification_signal(
                settings,
                "project-one",
                "AgentOne",
                {"id": 61, "from": "Sender", "subject": "hello", "importance": "normal"},
            )
        )
    assert emitted is False
    assert not list(real.rglob("*.signal"))


def test_explicit_candidate_venv_stays_unmanaged_across_two_installs(tmp_path):
    head = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        text=True, capture_output=True, check=True,
    ).stdout.strip()
    render = _extract_function(
        ROOT / "scripts" / "install.sh",
        "render_native_mail_runner",
        "\n}\n\nstart_native_mail",
    ).replace("\nstart_native_mail", "")
    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    start = text.index("  # `instance_origin_key_v1` describes")
    end = text.index('  if [[ -n "$MAIL_UPDATE_RESULT" ]]; then', start)
    capability = "capability_fixture() {\n" + text[start:end] + "\nprintf '%s' \"$mail_origin_capable\"\n}"
    render_dir = tmp_path / "mail-service/renders/build"
    state = tmp_path / "state"
    candidate = tmp_path / "mail-service/candidates/build/venv"
    (render_dir / "lib").mkdir(parents=True)
    state.mkdir()
    candidate.mkdir(parents=True)
    script = "\n".join(
        [
            "set -eu",
            f"REPO_ROOT={shlex.quote(str(ROOT))}",
            f"NATIVE_MAIL_RUNNER={shlex.quote(str(render_dir / 'run.sh'))}",
            f"NATIVE_MAIL_VENV={shlex.quote(str(candidate))}",
            f"NATIVE_MAIL_ENV={shlex.quote(str(render_dir / 'service.env'))}",
            f"NATIVE_MAIL_STATE_ROOT={shlex.quote(str(state))}",
            f"NATIVE_MAIL_SOURCE_ID={shlex.quote(head)}",
            f"NATIVE_MAIL_DEPLOYMENT={shlex.quote(str(render_dir / 'deployment.json'))}",
            f"NATIVE_MAIL_SERVICE_ROOT={shlex.quote(str(tmp_path / 'mail-service'))}",
            f"NATIVE_MAIL_PACKAGE_SOURCE={shlex.quote(str(ROOT / 'packages' / 'agentstack_mail'))}",
            "NATIVE_MAIL_VENV_EXPLICIT=1",
            "MCP_URL=http://127.0.0.1:19876/mcp",
            "NATIVE_MAIL_ENROLL_BIN=''",
            f"BIN_DIR={shlex.quote(str(render_dir / 'lib'))}",
            f"PYTHON_BIN={shlex.quote(sys.executable)}",
            "AGENTSTACK_RUNTIME_MODE=legacy",
            "AGENTSTACK_FRESH_SERVER_CONFIG=''",
            "ORRERY_FRESH_MAIL_INSTANCE_ID=''",
            render,
            "render_native_mail_runner",
            # Second install has no explicit flag, but it adopts the same venv;
            # the persisted provenance must keep the capability false.
            "NATIVE_MAIL_VENV_EXPLICIT=''",
            "NATIVE_MAIL_DEPLOYMENT_IDENTIFIED=true",
            capability,
            "capability_fixture",
        ]
    )
    done = subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        text=True, capture_output=True,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "false"
    origin = json.loads((render_dir / "mail-origin.json").read_text())
    assert origin["managed_checkout_build"] is False


def test_storage_rejects_a_writable_real_side_behind_an_alias_subdirectory(tmp_path, monkeypatch):
    storage = pytest.importorskip("agentstack_mail.storage")
    import asyncio

    writable = tmp_path / "writable"
    writable.mkdir(mode=0o777)
    writable.chmod(0o777)
    real = writable / "real"
    real.mkdir(mode=0o700)
    existing_sub = real / "existing_sub"
    existing_sub.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(
        storage,
        "_SIGNAL_SYSTEM_SYMLINKS",
        set(storage._SIGNAL_SYSTEM_SYMLINKS) | {str(alias)},
    )
    signals = alias / "existing_sub" / "signals"
    settings = _notification_settings(signals)
    with _umask(0o0002):
        emitted = asyncio.run(
            storage.emit_notification_signal(
                settings,
                "project-one",
                "AgentOne",
                {"id": 62, "from": "Sender", "subject": "hello", "importance": "normal"},
            )
        )
    assert emitted is False
    assert not list(existing_sub.rglob("*.signal"))


def test_managed_candidate_venv_provenance_survives_a_new_render(tmp_path):
    head = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        text=True, capture_output=True, check=True,
    ).stdout.strip()
    render = _extract_function(
        ROOT / "scripts" / "install.sh",
        "render_native_mail_runner",
        "\n}\n\nstart_native_mail",
    ).replace("\nstart_native_mail", "")
    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    start = text.index("  # `instance_origin_key_v1` describes")
    end = text.index('  if [[ -n "$MAIL_UPDATE_RESULT" ]]; then', start)
    capability = "capability_fixture() {\n" + text[start:end] + "\nprintf '%s' \"$mail_origin_capable\"\n}"
    render_dir = tmp_path / "mail-service/renders/new-state"
    state = tmp_path / "other-state"
    candidate = tmp_path / "mail-service/candidates/build/venv"
    (render_dir / "lib").mkdir(parents=True)
    state.mkdir()
    candidate.mkdir(parents=True)
    (candidate / ".orrery-venv-origin.json").write_text(
        '{"managed_checkout_build":true,"source_id":"%s"}' % head,
        encoding="utf-8",
    )
    script = "\n".join(
        [
            "set -eu",
            f"REPO_ROOT={shlex.quote(str(ROOT))}",
            f"NATIVE_MAIL_RUNNER={shlex.quote(str(render_dir / 'run.sh'))}",
            f"NATIVE_MAIL_VENV={shlex.quote(str(candidate))}",
            f"NATIVE_MAIL_ENV={shlex.quote(str(render_dir / 'service.env'))}",
            f"NATIVE_MAIL_STATE_ROOT={shlex.quote(str(state))}",
            f"NATIVE_MAIL_SOURCE_ID={shlex.quote(head)}",
            f"NATIVE_MAIL_DEPLOYMENT={shlex.quote(str(render_dir / 'deployment.json'))}",
            f"NATIVE_MAIL_SERVICE_ROOT={shlex.quote(str(tmp_path / 'mail-service'))}",
            f"NATIVE_MAIL_PACKAGE_SOURCE={shlex.quote(str(ROOT / 'packages' / 'agentstack_mail'))}",
            "NATIVE_MAIL_VENV_EXPLICIT=''",
            "MCP_URL=http://127.0.0.1:19999/mcp",
            "NATIVE_MAIL_ENROLL_BIN=''",
            f"BIN_DIR={shlex.quote(str(render_dir / 'lib'))}",
            f"PYTHON_BIN={shlex.quote(sys.executable)}",
            "AGENTSTACK_RUNTIME_MODE=legacy",
            "AGENTSTACK_FRESH_SERVER_CONFIG=''",
            "ORRERY_FRESH_MAIL_INSTANCE_ID=''",
            render,
            "render_native_mail_runner",
            "NATIVE_MAIL_DEPLOYMENT_IDENTIFIED=true",
            capability,
            "capability_fixture",
        ]
    )
    done = subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        text=True, capture_output=True,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "true"
    origin = json.loads((render_dir / "mail-origin.json").read_text())
    assert origin["managed_checkout_build"] is True
