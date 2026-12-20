#!/usr/bin/env python3
"""The Mail watcher must run as a service, not only as an agent-start side effect.

hooks/watch_agent_mail_signals.sh is what turns a Mail signal file into a tmux
prompt injection. Until 2026-09-07 the only things that started it were
`bin/agent-start` and the Codex bootstrap (a detached tmux session), so a host
whose agents were all spawned from the dashboard delivered nothing: on WSL2,
after `wsl --shutdown`, the dashboard reported watcher_running=false with six
signals stuck while two live agents waited for mail that never came.

These assert that the installer registers a KeepAlive / Restart=always unit
for the watcher on both platforms, that a failed registration cleans up, that
the manifest records the unit for uninstall.sh, and that agent-start's tmux
fallback stands down when a watcher already holds the single-instance lock.
"""
from __future__ import annotations

if __name__ == "__main__":
    import os
    import sys
    from pathlib import Path

    test_file = Path(__file__).resolve()
    os.chdir(test_file.parents[1])
    os.execv(sys.executable, [sys.executable, "-m", "pytest", str(test_file), *sys.argv[1:]])


import importlib.util
import os
import pathlib
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "scripts" / "install.sh"
REGISTER_LIB = ROOT / "bin" / "lib" / "agentstack-register.sh"
SERVER = ROOT / "dashboard" / "server.py"
LABEL_PREFIX = "org.agentstack.test.mail-watcher"


def _autostart_helpers():
    spec = importlib.util.spec_from_file_location(
        "test_mail_autostart_helpers", ROOT / "tests" / "test_mail_autostart.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _run_enable(
    tmp: pathlib.Path, platform: str, *, fail: bool = False, legacy_dir: "pathlib.Path | None" = None
) -> tuple[subprocess.CompletedProcess, str]:
    helpers = _autostart_helpers()
    home = tmp / "home"
    (home / "Library" / "LaunchAgents").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "systemd" / "user").mkdir(parents=True, exist_ok=True)
    hooks = home / ".agentstack" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "watch_agent_mail_signals.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    fake, log = helpers._fake_manager_bin(tmp, platform, fail=fail)
    # No tmux session to retire; has-session must fail, everything else logs.
    helpers._write_command(
        fake, "tmux",
        f'#!/bin/sh\nprintf "tmux %s\\n" "$*" >> {log}\n[ "$1" = has-session ] && exit 1\nexit 0\n',
    )
    # Never the real, machine-wide /tmp default: migrate_legacy_mail_watcher_lock
    # reads AGENTSTACK_TEST_LEGACY_MAIL_WATCHER_LOCK_DIR instead when set, so
    # tests can exercise it (live/stale/foreign) without touching a real path.
    isolated_legacy = legacy_dir if legacy_dir is not None else tmp / "no-such-legacy-lock"
    script = tmp / "enable.sh"
    script.write_text(
        "set -euo pipefail\n"
        f"export PATH={fake}\n"
        "DRY_RUN=false\n"
        f"HOME='{home}'\n"
        f"BIN_DIR='{home}/.agentstack/bin'\n"
        f"HOOKS_DIR='{hooks}'\n"
        f"RUNTIME_DIR='{home}/.agentstack/runtime'\n"
        f"MAIL_HOME='{home}/.agentstack/mail'\n"
        f"SIGNALS_DIR='{home}/.agentstack/mail/signals'\n"
        f"PYTHON_BIN='{sys.executable}'\n"
        "PATH_VALUE=/usr/bin:/bin\n"
        f"MAIL_WATCHER_LABEL={LABEL_PREFIX}.mail-watcher\n"
        f"AGENTSTACK_TEST_LEGACY_MAIL_WATCHER_LOCK_DIR='{isolated_legacy}'\n"
        "AGENT_MAIL_WATCHER_KIND=\n"
        "AGENT_MAIL_WATCHER_PATH=\n"
        "say() { printf 'SAY %s\\n' \"$*\"; }\n"
        "warn() { printf 'WARN %s\\n' \"$*\"; }\n"
        "plan() { printf 'PLAN %s\\n' \"$*\"; }\n"
        f"eval \"$(sed -n '/^mail_watcher_environment()/,/^}} # end mail_watcher_environment/p' {INSTALLER})\"\n"
        f"eval \"$(sed -n '/^render_mail_watcher_unit()/,/^}} # end render_mail_watcher_unit/p' {INSTALLER})\"\n"
        f"eval \"$(sed -n '/^migrate_legacy_mail_watcher_lock()/,/^}} # end migrate_legacy_mail_watcher_lock/p' {INSTALLER})\"\n"
        f"eval \"$(sed -n '/^stop_tmux_mail_watcher()/,/^}} # end stop_tmux_mail_watcher/p' {INSTALLER})\"\n"
        "die() { printf \'DIE %s\\n\' \"$*\" >&2; exit 1; }\n"
        f". '{ROOT / 'scripts/lib/launchd_helpers.sh'}'\n"
        f"eval \"$(sed -n '/^restore_launchd_plist()/,/^}}$/p' {INSTALLER})\"\n"
        f"eval \"$(sed -n '/^validate_launchd_plist_backup()/,/^}}$/p' {INSTALLER})\"\n"
        f"eval \"$(sed -n '/^wait_for_launchd_unload()/,/^}} # end wait_for_launchd_unload/p' {INSTALLER})\"\n"
        f"eval \"$(sed -n '/^enable_mail_watcher()/,/^}} # end enable_mail_watcher/p' {INSTALLER})\"\n"
        "enable_mail_watcher\n"
        'printf "KIND=%s\\nPATH_OUT=%s\\n" "$AGENT_MAIL_WATCHER_KIND" "$AGENT_MAIL_WATCHER_PATH"\n',
        encoding="utf-8",
    )
    r = subprocess.run(["/bin/bash", str(script)], capture_output=True, text=True, timeout=180)
    return r, (log.read_text(encoding="utf-8") if log.exists() else "")


def _path_out(stdout: str) -> pathlib.Path:
    return pathlib.Path(re.search(r"^PATH_OUT=(.*)$", stdout, re.M).group(1))


def test_launchd_unit_keeps_the_watcher_alive():
    with tempfile.TemporaryDirectory() as td:
        r, calls = _run_enable(pathlib.Path(td), "Darwin")
        assert r.returncode == 0, r.stdout + r.stderr
        assert "KIND=launchd" in r.stdout, r.stdout
        plist = plistlib.loads(_path_out(r.stdout).read_bytes())
    assert plist["Label"] == f"{LABEL_PREFIX}.mail-watcher"
    # The watcher IS the long-running process (unlike mailctl, which exits), so
    # the unit must keep it alive and pace restarts.
    assert plist["KeepAlive"] is True and plist["RunAtLoad"] is True
    assert plist["ThrottleInterval"] >= 1
    assert plist["ProgramArguments"][0] == "/bin/bash"
    assert plist["ProgramArguments"][1].endswith("hooks/watch_agent_mail_signals.sh")
    env = plist["EnvironmentVariables"]
    assert env["AGENTSTACK_SIGNALS_DIR"].endswith("mail/signals")
    assert env["AGENTSTACK_RUNTIME_DIR"].endswith(".agentstack/runtime")
    assert plist["StandardOutPath"].endswith("mail-watcher.log")
    assert f"launchctl bootstrap gui/" in calls and ".mail-watcher.plist" in calls, calls
    # Bootstrapped from a non-GUI context (ssh), RunAtLoad never fires: the Air
    # showed the job loaded with runs = 0. kickstart makes the start explicit.
    assert f"launchctl kickstart gui/" in calls, calls
    lines = calls.splitlines()
    bootstrap = next(i for i, line in enumerate(lines) if "launchctl bootstrap " in line)
    kickstart = next(i for i, line in enumerate(lines) if "launchctl kickstart " in line)
    assert bootstrap < kickstart, calls


def test_systemd_unit_restarts_the_watcher():
    with tempfile.TemporaryDirectory() as td:
        r, calls = _run_enable(pathlib.Path(td), "Linux")
        assert r.returncode == 0, r.stdout + r.stderr
        assert "KIND=systemd-user" in r.stdout, r.stdout
        text = _path_out(r.stdout).read_text(encoding="utf-8")
    assert re.search(r"^Type=simple$", text, re.M), text
    assert re.search(r"^Restart=always$", text, re.M), text
    assert re.search(r'^ExecStart=/bin/bash ".*hooks/watch_agent_mail_signals\.sh"$', text, re.M), text
    assert re.search(r'^Environment=AGENTSTACK_SIGNALS_DIR=".*mail/signals"$', text, re.M), text
    assert re.search(r"^WantedBy=default\.target$", text, re.M), text
    assert f"systemctl --user enable --now {LABEL_PREFIX}.mail-watcher.service" in calls, calls
    # `enable --now` leaves an already-running service on the old unit file.
    assert f"systemctl --user restart {LABEL_PREFIX}.mail-watcher.service" in calls, calls


def test_enable_removes_its_own_stale_legacy_lock():
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        legacy = tmp / "legacy-lock"
        legacy.mkdir()
        (legacy / "watcher.pid").write_text(f"{2**31 - 2}\n", encoding="utf-8")
        r, _ = _run_enable(tmp, "Darwin", legacy_dir=legacy)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "remove the leftover pre-2026-10-05 watcher lock" in r.stdout, r.stdout
        assert not legacy.exists()


def test_enable_leaves_its_own_live_legacy_lock_alone():
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        legacy = tmp / "legacy-lock"
        legacy.mkdir()
        (legacy / "watcher.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        r, _ = _run_enable(tmp, "Darwin", legacy_dir=legacy)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "remove the leftover" not in r.stdout, r.stdout
        assert legacy.exists()
        assert (legacy / "watcher.pid").read_text(encoding="utf-8").strip() == str(os.getpid())


def test_enable_leaves_a_legacy_lock_owned_by_someone_else_alone():
    # Simulated the same way as the watcher's own tests: a fake `id` stands in
    # for a different caller UID against a dir the test process really owns.
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        legacy = tmp / "legacy-lock"
        legacy.mkdir()
        (legacy / "watcher.pid").write_text("123\n", encoding="utf-8")
        helpers = _autostart_helpers()
        home = tmp / "home"
        (home / "Library" / "LaunchAgents").mkdir(parents=True, exist_ok=True)
        (home / ".config" / "systemd" / "user").mkdir(parents=True, exist_ok=True)
        hooks = home / ".agentstack" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "watch_agent_mail_signals.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        fake, log = helpers._fake_manager_bin(tmp, "Darwin")
        helpers._write_command(
            fake, "tmux",
            f'#!/bin/sh\nprintf "tmux %s\\n" "$*" >> {log}\n[ "$1" = has-session ] && exit 1\nexit 0\n',
        )
        script = tmp / "enable.sh"
        script.write_text(
            "set -euo pipefail\n"
            f"export PATH={fake}\n"
            "DRY_RUN=false\n"
            f"HOME='{home}'\n"
            f"BIN_DIR='{home}/.agentstack/bin'\n"
            f"HOOKS_DIR='{hooks}'\n"
            f"RUNTIME_DIR='{home}/.agentstack/runtime'\n"
            f"MAIL_HOME='{home}/.agentstack/mail'\n"
            f"SIGNALS_DIR='{home}/.agentstack/mail/signals'\n"
            f"PYTHON_BIN='{sys.executable}'\n"
            "PATH_VALUE=/usr/bin:/bin\n"
            f"MAIL_WATCHER_LABEL={LABEL_PREFIX}.mail-watcher\n"
            f"AGENTSTACK_TEST_LEGACY_MAIL_WATCHER_LOCK_DIR='{legacy}'\n"
            f"id() {{ if [ \"$1\" = -u ]; then echo {os.getuid() + 1}; else command id \"$@\"; fi; }}\n"
            "AGENT_MAIL_WATCHER_KIND=\nAGENT_MAIL_WATCHER_PATH=\n"
            "say() { printf 'SAY %s\\n' \"$*\"; }\n"
            "warn() { printf 'WARN %s\\n' \"$*\"; }\n"
            "plan() { printf 'PLAN %s\\n' \"$*\"; }\n"
            f"eval \"$(sed -n '/^mail_watcher_environment()/,/^}} # end mail_watcher_environment/p' {INSTALLER})\"\n"
            f"eval \"$(sed -n '/^render_mail_watcher_unit()/,/^}} # end render_mail_watcher_unit/p' {INSTALLER})\"\n"
            f"eval \"$(sed -n '/^migrate_legacy_mail_watcher_lock()/,/^}} # end migrate_legacy_mail_watcher_lock/p' {INSTALLER})\"\n"
            f"eval \"$(sed -n '/^stop_tmux_mail_watcher()/,/^}} # end stop_tmux_mail_watcher/p' {INSTALLER})\"\n"
            "die() { printf \'DIE %s\\n\' \"$*\" >&2; exit 1; }\n"
            f". '{ROOT / 'scripts/lib/launchd_helpers.sh'}'\n"
            f"eval \"$(sed -n '/^restore_launchd_plist()/,/^}}$/p' {INSTALLER})\"\n"
            f"eval \"$(sed -n '/^validate_launchd_plist_backup()/,/^}}$/p' {INSTALLER})\"\n"
            f"eval \"$(sed -n '/^wait_for_launchd_unload()/,/^}} # end wait_for_launchd_unload/p' {INSTALLER})\"\n"
            f"eval \"$(sed -n '/^enable_mail_watcher()/,/^}} # end enable_mail_watcher/p' {INSTALLER})\"\n"
            "enable_mail_watcher\n"
            'printf "KIND=%s\\nPATH_OUT=%s\\n" "$AGENT_MAIL_WATCHER_KIND" "$AGENT_MAIL_WATCHER_PATH"\n',
            encoding="utf-8",
        )
        r = subprocess.run(["/bin/bash", str(script)], capture_output=True, text=True, timeout=180)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "remove the leftover" not in r.stdout, r.stdout
        assert legacy.exists()
        assert (legacy / "watcher.pid").read_text(encoding="utf-8").strip() == "123"


def test_a_failed_registration_cleans_up_and_reports():
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        r, _ = _run_enable(tmp, "Darwin", fail=True)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "KIND=\n" in r.stdout and "PATH_OUT=\n" in r.stdout, r.stdout
        assert "WARN could not register the ORRERY Mail watcher unit" in r.stdout, r.stdout
        leftovers = list((tmp / "home" / "Library" / "LaunchAgents").glob("*.plist"))
    assert not leftovers, leftovers


def test_installer_registers_the_watcher_after_mail_and_records_it():
    text = INSTALLER.read_text(encoding="utf-8")
    main = text[text.index("\nmain() {"):]
    assert main.index("  enable_mail_autostart\n") < main.index("  enable_mail_watcher\n"), (
        "the watcher unit must be registered from main(), after the mail autostart"
    )
    block = text[text.index("owned_files = []"):text.index("owned_dirs =")]
    assert "owned_files.append(mail_watcher_path)" in block, (
        "the watcher unit file is not installer-owned, so uninstall leaves it behind"
    )
    assert '"role": "mail-watcher"' in text, (
        "the installer does not record the watcher unit in manifest['services']"
    )
    # uninstall.sh iterates services by kind; both kinds are emitted.
    assert re.search(r'"kind": "launchd", "label": mail_watcher_label', text)
    assert re.search(r'"kind": "systemd-user", "unit": f"\{mail_watcher_label\}\.service"', text)


@pytest.mark.parametrize("scenario", ["absent", "fallback", "exits-before-kill"])
def test_watcher_does_not_mistake_a_longer_tmux_session_name(scenario):
    if not shutil.which("tmux"):
        pytest.skip("requires tmux")
    # Keep the socket path short even on macOS. Only these two functions run,
    # with a sleeping stand-in for the watcher and no service manager.
    with tempfile.TemporaryDirectory(dir="/tmp") as home:
        env = {"HOME": home, "PATH": os.environ["PATH"], "TMUX_TMPDIR": home}
        (pathlib.Path(home) / "watch_agent_mail_signals.sh").write_text("exec sleep 30\n")
        script = r'''
set -eu
scenario="$3"
tmux() {
    # The watcher can exit after the installer's successful has-session.
    if [[ "$scenario" == exits-before-kill && "$1" == kill-session ]]; then
        command tmux -L watcher-test kill-session -t '=mail-watcher'
    fi
    command tmux -L watcher-test -f /dev/null "$@"
}
say() { echo "$*"; }
eval "$(sed -n '/^stop_tmux_mail_watcher()/,/^} # end stop_tmux_mail_watcher/p' "$1")"
eval "$(sed -n '/^ags_start_mail_watcher()/,/^}/p' "$2")"
tmux new-session -d -s mail-watcher-x 'sleep 30'
if [[ "$scenario" == fallback ]]; then
    ags_start_mail_watcher tmux "$HOME"
    tmux has-session -t '=mail-watcher'
elif [[ "$scenario" == exits-before-kill ]]; then
    tmux new-session -d -s mail-watcher 'sleep 30'
fi
stop_tmux_mail_watcher
tmux has-session -t '=mail-watcher-x'
if tmux has-session -t '=mail-watcher' 2>/dev/null; then exit 1; fi
'''
        try:
            result = subprocess.run(
                ["/bin/bash", "-c", script, "test", INSTALLER, REGISTER_LIB, scenario],
                env=env, capture_output=True, text=True, timeout=10,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            if scenario == "absent":
                assert not result.stdout
        finally:
            subprocess.run(["tmux", "-L", "watcher-test", "kill-server"],
                           env=env, capture_output=True, timeout=10)


def _run_tmux_fallback(tmp: pathlib.Path, pid: int) -> str:
    fake = tmp / "fake-bin"
    fake.mkdir()
    log = tmp / "tmux.log"
    tmux = fake / "tmux"
    tmux.write_text(
        f'#!/bin/sh\nprintf "tmux %s\\n" "$*" >> {log}\n[ "$1" = has-session ] && exit 1\nexit 0\n',
        encoding="utf-8",
    )
    tmux.chmod(0o755)
    hooks = tmp / "hooks"
    hooks.mkdir()
    (hooks / "watch_agent_mail_signals.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    lock = tmp / "lock"
    lock.mkdir()
    (lock / "watcher.pid").write_text(f"{pid}\n", encoding="utf-8")
    script = tmp / "run.sh"
    script.write_text(
        "set -euo pipefail\n"
        f"export AGENTSTACK_MAIL_WATCHER_PIDFILE='{lock}/watcher.pid'\n"
        f"eval \"$(sed -n '/^ags_start_mail_watcher()/,/^}}/p' {REGISTER_LIB})\"\n"
        f"ags_start_mail_watcher '{tmux}' '{hooks}'\n",
        encoding="utf-8",
    )
    r = subprocess.run(["/bin/bash", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    return log.read_text(encoding="utf-8") if log.exists() else ""


def test_agent_start_does_not_start_a_second_watcher_when_one_holds_the_lock():
    with tempfile.TemporaryDirectory() as td:
        calls = _run_tmux_fallback(pathlib.Path(td), os.getpid())
    assert "new-session" not in calls, (
        "a service-managed watcher holds the lock; a tmux copy would only exit as a duplicate\n" + calls
    )


def test_agent_start_still_starts_the_fallback_when_the_lock_is_stale():
    with tempfile.TemporaryDirectory() as td:
        # A pid that cannot be alive on this host: beyond the kernel's range.
        calls = _run_tmux_fallback(pathlib.Path(td), 2**31 - 2)
    assert "new-session -d -s mail-watcher" in calls, calls


def _load_server():
    env_backup = dict(os.environ)
    os.environ.setdefault("AGENTSTACK_TERMINAL", "none")
    try:
        spec = importlib.util.spec_from_file_location(
            f"agentstack_server_watcher_test_{id(SERVER)}", SERVER
        )
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        module_name = spec.name
        previous = sys.modules.get(module_name)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
            return module
        finally:
            if previous is None:
                sys.modules.pop(module_name, None)
            else:
                sys.modules[module_name] = previous
    finally:
        os.environ.clear()
        os.environ.update(env_backup)


def test_dashboard_health_counts_a_systemd_watcher():
    server = _load_server()
    calls = []

    class _Done:
        def __init__(self, stdout, returncode=0):
            self.stdout, self.returncode = stdout, returncode

    def fake_run(argv, **_):
        calls.append(argv)
        return _Done("active\n")

    original_run, original_platform = server.subprocess.run, server.sys.platform
    try:
        server.subprocess.run = fake_run
        server.sys.platform = "linux"
        assert server._systemd_user_unit_running("x.mail-watcher.service") is True
        server.sys.platform = "darwin"
        assert server._systemd_user_unit_running("x.mail-watcher.service") is False
    finally:
        server.subprocess.run, server.sys.platform = original_run, original_platform
    assert calls == [["systemctl", "--user", "is-active", "x.mail-watcher.service"]]
    health = SERVER.read_text(encoding="utf-8")
    assert "watcher_launchd or watcher_systemd or watcher_pidfile" in health
    assert 'result["watcher_mode"] = "systemd-user"' in health



WATCHER = ROOT / "hooks" / "watch_agent_mail_signals.sh"


def _heartbeat_settings(source: str) -> str:
    start = source.index("WATCHER_HEARTBEAT=")
    return source[start:source.index('WATCH_FIFO=""', start)]


def _run_heartbeat_updates(tmp_path: pathlib.Path, commands: str):
    heartbeat = tmp_path / "custom heartbeat" / "nested" / "pulse"
    old_file = tmp_path / "old"
    old_file.touch()
    os.utime(old_file, (946684800, 946684800))
    calls = tmp_path / "calls"
    calls.touch()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("dirname", "mkdir"):
        command = bin_dir / name
        command.write_text(
            f'#!/bin/sh\nprintf "%s\\n" {name} >> "$HEARTBEAT_CALLS"\n'
            f'PATH=/usr/bin:/bin exec {name} "$@"\n',
            encoding="utf-8",
        )
        command.chmod(0o755)

    source = WATCHER.read_text(encoding="utf-8")
    start = source.index("write_heartbeat() {")
    write_heartbeat = source[start:source.index("\n}", start) + 2]
    script = f"set -euo pipefail\n{_heartbeat_settings(source)}{write_heartbeat}\n{commands}"
    subprocess.run(
        ["/bin/bash", "-c", script, "fixture", str(heartbeat.parent), str(old_file)],
        env={"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin",
             "AGENTSTACK_MAIL_WATCHER_HEARTBEAT": str(heartbeat), "HEARTBEAT_CALLS": str(calls)},
        capture_output=True, text=True, check=True, timeout=10,
    )
    return heartbeat, calls.read_text(encoding="utf-8").splitlines()


def test_heartbeat_creates_a_custom_parent_on_first_write(tmp_path):
    heartbeat, calls = _run_heartbeat_updates(tmp_path, "write_heartbeat")
    assert heartbeat.read_bytes() == b""
    assert calls == ["dirname", "mkdir"]


def test_heartbeat_recreates_a_removed_parent_on_the_next_write(tmp_path):
    heartbeat, calls = _run_heartbeat_updates(tmp_path, """
write_heartbeat
rm "$WATCHER_HEARTBEAT"
rmdir "$1"
: > "$HEARTBEAT_CALLS"
write_heartbeat
""")
    assert heartbeat.read_bytes() == b""
    assert calls == ["mkdir"]


def test_heartbeat_refreshes_mtime_without_running_external_commands(tmp_path):
    _, calls = _run_heartbeat_updates(tmp_path, """
write_heartbeat
: > "$HEARTBEAT_CALLS"
for ((i=0; i<14; i++)); do
    touch -r "$2" "$WATCHER_HEARTBEAT"
    write_heartbeat
    [[ "$WATCHER_HEARTBEAT" -nt "$2" ]]
done
""")
    assert calls == []


def _acquire_lock_against(
    lock: pathlib.Path,
    pid: int,
    *,
    legacy_lock: "pathlib.Path | None" = None,
    fake_uid: "int | None" = None,
    pidfile: "pathlib.Path | None" = None,
    fake_stat_dir: "pathlib.Path | None" = None,
) -> "subprocess.CompletedProcess[str]":
    """Run the watcher's real acquire_lock() against a pre-populated lock dir.

    fake_uid exercises the "path owned by another user" check: we cannot
    chown a tempdir to an actual other UID in a test, so a fake `id` shell
    function stands in for a different caller UID against a dir that is
    really owned by the test process. legacy_lock isolates the pre-2026-10-05
    shared default (tests must never point this at the real /tmp path).
    """
    funcs = " ".join(
        f"/^{name}()/,/^}}/p;"
        for name in (
            "log", "is_pid_running", "lock_owner_uid", "path_is_foreign",
            "is_own_watcher_process", "write_heartbeat", "acquire_lock",
        )
    )
    script = lock.parent / "acquire.sh"
    preamble = "set -euo pipefail\nLOCK_ACQUIRED=0\n"
    if fake_stat_dir is not None:
        preamble += f"export PATH='{fake_stat_dir}':\"$PATH\"\n"
    if fake_uid is not None:
        preamble += f"id() {{ echo {fake_uid}; }}\n"
    legacy = legacy_lock if legacy_lock is not None else lock.parent / "no-such-legacy-lock"
    script.write_text(
        preamble
        + f"DEFAULT_WATCHER_LOCK_DIR='{lock}'\n"
        + f"LEGACY_WATCHER_LOCK_DIR='{legacy}'\n"
        + f"WATCHER_LOCK_DIR='{lock}'\n"
        + f"WATCHER_PIDFILE='{pidfile or lock / 'watcher.pid'}'\n"
        + _heartbeat_settings(WATCHER.read_text(encoding="utf-8"))
        + f"eval \"$(sed -n '{funcs}' {WATCHER})\"\n"
        + "acquire_lock\n"
        + "echo acquired=$LOCK_ACQUIRED\n"
        + "echo lockdir=$WATCHER_LOCK_DIR\n",
        encoding="utf-8",
    )
    return subprocess.run(["/bin/bash", str(script)], capture_output=True, text=True, timeout=60)


def test_watcher_takes_over_a_stale_lock_that_still_holds_a_heartbeat():
    # A watcher killed without its EXIT trap (SIGKILL, host crash, a deploy that
    # replaced the process) leaves heartbeat + pidfile inside the lock dir.
    # 2026-09-11: takeover did `rmdir || true` then `mkdir`, so the non-empty dir
    # made every restart exit 1 and launchd relaunched it every 5 s for 32 hours.
    # Mail kept landing in inboxes; nothing was injected into any tmux session.
    with tempfile.TemporaryDirectory() as td:
        lock = pathlib.Path(td) / "lock"
        lock.mkdir()
        (lock / "watcher.pid").write_text(f"{2**31 - 2}\n", encoding="utf-8")
        (lock / "heartbeat").write_text("", encoding="utf-8")
        r = _acquire_lock_against(lock, os.getpid())
        assert r.returncode == 0, r.stdout + r.stderr
        assert "Stale watcher lock detected" in r.stdout
        assert "acquired=1" in r.stdout
        assert (lock / "watcher.pid").read_text(encoding="utf-8").strip().isdigit()
        assert (lock / "heartbeat").exists()


def test_watcher_still_yields_to_a_live_holder():
    with tempfile.TemporaryDirectory() as td:
        lock = pathlib.Path(td) / "lock"
        lock.mkdir()
        (lock / "watcher.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        (lock / "heartbeat").write_text("", encoding="utf-8")
        r = _acquire_lock_against(lock, os.getpid())
        assert r.returncode == 0, r.stdout + r.stderr
        assert "already running" in r.stdout
        assert (lock / "watcher.pid").read_text(encoding="utf-8").strip() == str(os.getpid())


def test_watcher_stops_without_touching_anything_for_a_lock_owned_by_someone_else():
    # 2026-10-05: before the lock default moved under $HOME, a second account
    # on the same Mac shared the first account's /tmp lock dir, could never
    # write into it, and retried "Stale watcher lock detected" every few
    # seconds forever. A path this process cannot claim as its own must never
    # be treated as stale or taken over. An earlier draft of this fix fell
    # back to the per-user default instead of stopping, but a dashboard or
    # agent-start started with the same override would keep reading the
    # overridden (foreign) path and never notice the fallback, reporting the
    # watcher as down while it actually ran elsewhere — so it must stop
    # instead, leaving every consumer of the override consistently wrong in
    # the same, detectable way (watcher not running at all).
    with tempfile.TemporaryDirectory() as td:
        shared = pathlib.Path(td) / "shared-by-someone-else"
        shared.mkdir()
        (shared / "watcher.pid").write_text(f"{2**31 - 2}\n", encoding="utf-8")
        r = _acquire_lock_against(shared, os.getpid(), fake_uid=os.getuid() + 1)
        assert r.returncode == 1
        assert "belongs to another user" in r.stdout
        assert "Stale watcher lock detected" not in r.stdout
        assert "acquired=" not in r.stdout
        # The dir someone else owns is left exactly as it was found.
        assert (shared / "watcher.pid").read_text(encoding="utf-8").strip() == str(2**31 - 2)


def test_watcher_stops_for_an_explicit_pidfile_override_owned_by_someone_else():
    # The lock dir itself can be this user's own fresh dir while an explicit
    # AGENTSTACK_MAIL_WATCHER_PIDFILE/_HEARTBEAT still points into someone
    # else's directory (carried over from an old shared-lock config). Since
    # PIDFILE/HEARTBEAT are not derived from WATCHER_LOCK_DIR once set
    # explicitly, acquire_lock must check their directories independently
    # instead of writing a pidfile into a path it does not own.
    with tempfile.TemporaryDirectory() as td:
        own_lock = pathlib.Path(td) / "own-lock"
        foreign_pidfile_dir = pathlib.Path(td) / "foreign-pidfile-dir"
        foreign_pidfile_dir.mkdir()
        (foreign_pidfile_dir / "watcher.pid").write_text("999\n", encoding="utf-8")
        funcs = " ".join(
            f"/^{name}()/,/^}}/p;"
            for name in (
                "log", "is_pid_running", "lock_owner_uid", "path_is_foreign",
                "is_own_watcher_process", "write_heartbeat", "acquire_lock",
            )
        )
        script = pathlib.Path(td) / "acquire.sh"
        script.write_text(
            "set -euo pipefail\nLOCK_ACQUIRED=0\n"
            f"id() {{ echo {os.getuid() + 1}; }}\n"
            f"DEFAULT_WATCHER_LOCK_DIR='{own_lock}'\n"
            f"LEGACY_WATCHER_LOCK_DIR='{pathlib.Path(td) / 'no-such-legacy-lock'}'\n"
            f"WATCHER_LOCK_DIR='{own_lock}'\n"
            f"WATCHER_PIDFILE='{foreign_pidfile_dir}/watcher.pid'\n"
            + _heartbeat_settings(WATCHER.read_text(encoding="utf-8"))
            + f"eval \"$(sed -n '{funcs}' {WATCHER})\"\n"
            "acquire_lock\n"
            "echo acquired=$LOCK_ACQUIRED\n",
            encoding="utf-8",
        )
        r = subprocess.run(["/bin/bash", str(script)], capture_output=True, text=True, timeout=60)
        assert r.returncode == 1
        assert "belongs to another user" in r.stdout
        assert "acquired=" not in r.stdout
        assert not own_lock.exists()
        assert (foreign_pidfile_dir / "watcher.pid").read_text(encoding="utf-8").strip() == "999"


def _fake_stat_dir(td: pathlib.Path, foreign_suffix: str, *, only_when_following: bool) -> pathlib.Path:
    """A `stat` that reports another UID for paths ending in foreign_suffix.

    With only_when_following the foreign UID is reported only for `stat -L`
    (a symlink we own that points at someone else's file); otherwise for both.
    Every other path gets the caller's real UID.
    """
    fake = td / "fake-stat-bin"
    fake.mkdir()
    # Built outside the f-string: Python < 3.12 rejects a backslash inside {...}.
    condition = '"$follow" = 1' if only_when_following else "true"
    (fake / "stat").write_text(
        "#!/bin/sh\n"
        "follow=0; last=\n"
        "for a in \"$@\"; do [ \"$a\" = -L ] && follow=1; last=$a; done\n"
        f"case \"$last\" in *{foreign_suffix})\n"
        f"  if [ {condition} ]; then echo 4242; exit 0; fi ;;\n"
        "esac\n"
        "id -u\n",
        encoding="utf-8",
    )
    (fake / "stat").chmod(0o755)
    return fake


def test_watcher_stops_for_an_existing_pidfile_owned_by_someone_else():
    # Parent dir is ours, only the existing file belongs to someone else.
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        lock = tmp / "own-lock"
        lock.mkdir()
        (lock / "watcher.pid").write_text("999\n", encoding="utf-8")
        fake = _fake_stat_dir(tmp, "watcher.pid", only_when_following=False)
        r = _acquire_lock_against(lock, os.getpid(), fake_stat_dir=fake)
        assert r.returncode == 1
        assert "belongs to another user" in r.stdout
        assert "acquired=" not in r.stdout
        assert (lock / "watcher.pid").read_text(encoding="utf-8").strip() == "999"


def test_watcher_stops_for_a_pidfile_symlink_pointing_at_someone_elses_file():
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        lock = tmp / "own-lock"
        lock.mkdir()
        elsewhere = tmp / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "target.pid").write_text("999\n", encoding="utf-8")
        (lock / "watcher.pid").symlink_to(elsewhere / "target.pid")
        fake = _fake_stat_dir(tmp, "watcher.pid", only_when_following=True)
        r = _acquire_lock_against(lock, os.getpid(), fake_stat_dir=fake)
        assert r.returncode == 1
        assert "belongs to another user" in r.stdout
        assert (elsewhere / "target.pid").read_text(encoding="utf-8").strip() == "999"


def _spawn_fake_watcher() -> "subprocess.Popen":
    # Keep the watcher identity in argv, but block in a shell builtin rather
    # than spawning sleep: killing the shell must not leave a child behind.
    return subprocess.Popen(
        ["/bin/bash", "-c", "read -r line", "watch_agent_mail_signals.sh"],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def test_fake_watcher_blocks_without_child_processes():
    with _spawn_fake_watcher() as old:
        try:
            assert old.stdin is not None
            assert old.poll() is None
            processes = subprocess.check_output(
                ["ps", "-axo", "pid=,ppid="], text=True, timeout=5,
            )
            assert not any(
                int(parent) == old.pid
                for _, parent in (line.split() for line in processes.splitlines() if line.strip())
            )
        finally:
            old.kill()
            old.wait()


def test_watcher_defers_to_a_live_legacy_holder():
    # A watcher from before 2026-10-05 (or one started by hand per this
    # file's own Usage comment, which install.sh's service restart does not
    # reach) can still be running on the old shared default while this
    # process starts fresh on the new per-user default. Since the two lock
    # dirs no longer coincide, acquiring the new one would not detect the old
    # one, and both would deliver the same mail.
    with tempfile.TemporaryDirectory() as td:
        own_lock = pathlib.Path(td) / "own-lock"
        legacy = pathlib.Path(td) / "legacy-lock"
        legacy.mkdir()
        with _spawn_fake_watcher() as old:
            try:
                (legacy / "watcher.pid").write_text(f"{old.pid}\n", encoding="utf-8")
                r = _acquire_lock_against(own_lock, os.getpid(), legacy_lock=legacy)
            finally:
                old.kill()
                old.wait()
        assert r.returncode == 1
        assert "still running on the old shared lock" in r.stdout
        assert "acquired=" not in r.stdout
        assert not own_lock.exists()


def test_watcher_does_not_mistake_a_reused_pid_for_a_live_legacy_watcher():
    # The old pidfile can name a pid since reused by an unrelated process.
    # Refusing to start and telling the user to kill it would be wrong on
    # both counts; only a live process of this user whose command line is
    # this script counts.
    with tempfile.TemporaryDirectory() as td:
        own_lock = pathlib.Path(td) / "own-lock"
        legacy = pathlib.Path(td) / "legacy-lock"
        legacy.mkdir()
        (legacy / "watcher.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        r = _acquire_lock_against(own_lock, os.getpid(), legacy_lock=legacy)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "acquired=1" in r.stdout
        assert "kill" not in r.stdout


def test_watcher_starts_normally_when_the_legacy_lock_is_stale():
    with tempfile.TemporaryDirectory() as td:
        own_lock = pathlib.Path(td) / "own-lock"
        legacy = pathlib.Path(td) / "legacy-lock"
        legacy.mkdir()
        (legacy / "watcher.pid").write_text(f"{2**31 - 2}\n", encoding="utf-8")
        r = _acquire_lock_against(own_lock, os.getpid(), legacy_lock=legacy)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "acquired=1" in r.stdout
        assert own_lock.exists()
        # The stale legacy lock is install.sh's migration's job, not the
        # watcher's; it is left exactly as it was found.
        assert legacy.exists()


def test_watcher_ignores_a_legacy_lock_owned_by_someone_else():
    with tempfile.TemporaryDirectory() as td:
        own_lock = pathlib.Path(td) / "own-lock"
        legacy = pathlib.Path(td) / "legacy-lock"
        legacy.mkdir()
        (legacy / "watcher.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        r = _acquire_lock_against(
            own_lock, os.getpid(), legacy_lock=legacy, fake_uid=os.getuid() + 1
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert "acquired=1" in r.stdout
        assert "still running on the old shared lock" not in r.stdout
        assert (legacy / "watcher.pid").read_text(encoding="utf-8").strip() == str(os.getpid())


def test_lock_owner_uid_ignores_gnu_dash_f_filesystem_noise():
    # GNU `stat -f FORMAT` means "filesystem status", not BSD's "use this
    # FORMAT" - an unknown directive like %u still prints the filesystem's
    # default multi-line report to stdout before failing (confirmed on WSL,
    # GNU coreutils 9.4, ext4). Trying `-f` before `-c` let that leak through
    # `2>/dev/null` (which only hides stderr) and get concatenated with `-c`'s
    # real answer under `||`, so the owner check always disagreed with the
    # real UID. This fakes exactly that GNU shape and checks our `-c`-first
    # order reads a clean UID without ever reaching the noisy `-f` branch.
    with tempfile.TemporaryDirectory() as td:
        target = pathlib.Path(td) / "dir"
        target.mkdir()
        fake_bin = pathlib.Path(td) / "fakebin"
        fake_bin.mkdir()
        (fake_bin / "stat").write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "  -c) printf '%s\\n' 4242; exit 0 ;;\n"
            "  -f) printf 'File: %s\\n  ID: 1 Namelen: 255 Type: ext4\\n"
            "Block size: 4096 Fundamental block size: 4096\\n"
            "Blocks: Total: 1 Free: 1 Available: 1\\n"
            "Inodes: Total: 1 Free: 1\\n' \"$3\"; exit 1 ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        (fake_bin / "stat").chmod(0o755)
        wrapper = pathlib.Path(td) / "owner.sh"
        wrapper.write_text(
            f"export PATH='{fake_bin}:'\"$PATH\"\n"
            f"eval \"$(sed -n '/^lock_owner_uid()/,/^}}/p' {WATCHER})\"\n"
            f"lock_owner_uid '{target}'\n",
            encoding="utf-8",
        )
        owner = subprocess.run(["/bin/bash", str(wrapper)], capture_output=True, text=True, timeout=60)
        assert owner.stdout.strip() == "4242", (owner.stdout, owner.stderr)


def test_fresh_watcher_render_removes_context_key_and_uses_same_config_for_both_managers(tmp_path):
    import json
    from test_install_service_path import _fresh_render
    target,values=_fresh_render(tmp_path,'fresh_environment_json','mail_watcher_environment','render_mail_watcher_unit',
        commands='MAIL_WATCHER_LABEL=org.orrery.test.normal.watcher\nrender_mail_watcher_unit launchd\nrender_mail_watcher_unit systemd-user\n')
    plist=plistlib.loads((tmp_path/'Library/LaunchAgents/org.orrery.test.normal.watcher.plist').read_bytes())
    args=plist['ProgramArguments'];env=plist['EnvironmentVariables']
    assert args[:3]==['/usr/bin/env','-u','AGENTSTACK_FRESH_CLIENT_CONTEXT']
    assert args[-2:]==['--fresh-config',values['AGENTSTACK_FRESH_SERVER_CONFIG']]
    assert 'AGENTSTACK_FRESH_CLIENT_CONTEXT' not in env
    assert env['AGENTSTACK_FRESH_SERVER_CONFIG']==values['AGENTSTACK_FRESH_SERVER_CONFIG']
    done=subprocess.run([*args[:3],sys.executable,'-c','import os,json;print(json.dumps(dict(os.environ)))'],
        env={'AGENTSTACK_FRESH_CLIENT_CONTEXT':'must-not-inherit','PATH':'/usr/bin:/bin'},capture_output=True,text=True,timeout=5)
    assert done.returncode==0 and 'AGENTSTACK_FRESH_CLIENT_CONTEXT' not in json.loads(done.stdout)
    unit=(tmp_path/'.config/systemd/user/org.orrery.test.normal.watcher.service').read_text()
    assert 'ExecStart=/usr/bin/env -u AGENTSTACK_FRESH_CLIENT_CONTEXT /bin/bash' in unit
    assert ' --fresh-config ' in unit and values['AGENTSTACK_FRESH_SERVER_CONFIG'] in unit
