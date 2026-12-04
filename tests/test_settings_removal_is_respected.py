"""A hook the operator removed must not come back on the next install.

Reported by a tester on 2026-08-22, after patching two guards out of their
settings and finding them restored: the merge adds every template entry that is
absent, which cannot distinguish "never installed" from "installed, then removed
on purpose". The upgrade path silently undid a deliberate decision, and nothing
in the output said so.
"""

from __future__ import annotations

import json
import os
import runpy
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MERGE = REPO_ROOT / "scripts" / "lib" / "merge_settings.py"
TEMPLATE = REPO_ROOT / "hooks" / "settings.template.json"

GUARD = "check-agent-registered.sh"
OBSERVER = "claude_quota_observe.py"
USER_STATUS_LINE = {"type": "command", "command": "printf '%s\\n' \"$HOME\" | cat", "padding": 2}


def _merge_command(tmp_path: Path, settings: Path, *extra: str) -> list[str]:
    return [
        sys.executable,
        str(MERGE),
        "--settings",
        str(settings),
        "--template",
        str(TEMPLATE),
        "--hooks-dir",
        str(tmp_path / "hooks"),
        "--bin-dir",
        str(tmp_path / "bin"),
        "--skills-dir",
        str(tmp_path / "skills"),
        "--backup-dir",
        str(tmp_path / "backups"),
        "--installed-entries",
        str(tmp_path / "installed-entries.json"),
        *extra,
    ]


def _merge(tmp_path: Path, settings: Path, *extra: str) -> dict:
    result = subprocess.run(
        _merge_command(tmp_path, settings, *extra),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    if "--dry-run" in extra:
        # A dry run prints a diff, not a result document.
        return {}
    return json.loads(result.stdout)


def _uninstall(tmp_path: Path, *extra: str) -> subprocess.CompletedProcess:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "uninstall.sh"),
         "--install-dir", str(tmp_path), *extra],
        env={
            "HOME": str(home),
            "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.defpath)),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )


def _commands(settings: Path) -> list[str]:
    data = json.loads(settings.read_text(encoding="utf-8"))
    found = []
    for entries in (data.get("hooks") or {}).values():
        for entry in entries:
            for hook in entry.get("hooks", []):
                command = hook.get("command")
                if isinstance(command, str):
                    found.append(command)
    return found


def _drop(settings: Path, needle: str) -> None:
    data = json.loads(settings.read_text(encoding="utf-8"))
    for event, entries in list((data.get("hooks") or {}).items()):
        kept_entries = []
        for entry in entries:
            hooks = [h for h in entry.get("hooks", []) if needle not in (h.get("command") or "")]
            if hooks:
                entry["hooks"] = hooks
                kept_entries.append(entry)
        data["hooks"][event] = kept_entries
    settings.write_text(json.dumps(data, indent=2), encoding="utf-8")


def test_status_line_uses_default_dashboard_path_and_is_idempotent(tmp_path):
    settings = tmp_path / "settings.json"
    result = tmp_path / "result.json"
    first = _merge(tmp_path, settings, "--result-json", str(result))
    managed = {"type": "command", "command": shlex.join(["python3", str(tmp_path / "dashboard" / OBSERVER)])}
    assert json.loads(settings.read_text())["statusLine"] == managed
    assert first["status_line"] == {"mode": "set", "managed_status_line": managed}
    assert Path(first["backup"]["absence_marker"]).is_file()
    again = _merge(tmp_path, settings, "--result-json", str(result))
    assert again["status_line"] == first["status_line"]
    assert not again["changed"] and again["backup"] is None


def test_status_line_path_refresh_preserves_the_wrapped_command(tmp_path):
    settings = tmp_path / "settings.json"
    result = tmp_path / "result.json"
    settings.write_text(json.dumps({"statusLine": USER_STATUS_LINE}))
    first = _merge(tmp_path, settings, "--result-json", str(result))
    assert first["status_line"]["mode"] == "wrap"
    installed = settings.read_bytes()
    again = _merge(tmp_path, settings, "--result-json", str(result))
    assert not again["changed"] and again["backup"] is None
    assert settings.read_bytes() == installed
    dashboard = tmp_path / "dashboard's new location"
    refreshed = _merge(tmp_path, settings, "--dashboard-dir", str(dashboard), "--result-json", str(result))
    managed = json.loads(settings.read_text())["statusLine"]
    assert shlex.split(managed["command"]) == [
        "python3", str(dashboard / OBSERVER), "--exec", "/bin/sh", "-c", USER_STATUS_LINE["command"],
    ]
    assert managed["padding"] == USER_STATUS_LINE["padding"]
    assert refreshed["status_line"]["original_status_line"] == USER_STATUS_LINE
    assert json.loads(Path(first["backup"]["backup_path"]).read_text())["statusLine"] == USER_STATUS_LINE


def _interrupt_merge(monkeypatch, argv, write_completed):
    run = runpy.run_path(str(MERGE))["run"]
    write_settings = run.__globals__["atomic_write_settings"]

    def interrupted_write(*args):
        if write_completed:
            write_settings(*args)
        raise OSError("interrupted merge")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(sys, "argv", argv[1:])
        interrupted.setitem(run.__globals__, "atomic_write_settings", interrupted_write)
        with pytest.raises(OSError, match="interrupted merge"):
            run()


@pytest.mark.parametrize("write_completed,after_uninstall", [(False, False), (True, False), (True, True)])
def test_status_line_reinstall_recovers_ownership_after_an_interruption(
    tmp_path, monkeypatch, write_completed, after_uninstall,
):
    settings = tmp_path / "settings.json"
    result = tmp_path / "result.json"
    result_args = ("--result-json", str(result))
    settings.write_text(json.dumps({"statusLine": USER_STATUS_LINE}))
    if after_uninstall:
        _merge(tmp_path, settings, *result_args)
        _merge(tmp_path, settings, "--remove", "--existing-result", str(result))
        result.unlink()
    _interrupt_merge(monkeypatch, _merge_command(tmp_path, settings, *result_args), write_completed)

    before_retry = json.loads(settings.read_text())["statusLine"]
    assert (before_retry != USER_STATUS_LINE) == write_completed
    assert not result.exists()
    recovered = _merge(tmp_path, settings, *result_args)
    assert recovered["status_line"]["original_status_line"] == USER_STATUS_LINE
    assert recovered["status_line"]["managed_status_line"]["command"].count(OBSERVER) == 1
    _merge(tmp_path, settings, "--remove", "--existing-result", str(result))
    assert json.loads(settings.read_text())["statusLine"] == USER_STATUS_LINE


@pytest.mark.parametrize("retry", [False, True])
def test_uninstall_recovers_interrupted_status_line_after_unrelated_edit(tmp_path, monkeypatch, retry):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"statusLine": USER_STATUS_LINE}))
    (tmp_path / "install-state.json").write_text(json.dumps({"install_dir": str(tmp_path), "tier": "tier0"}))
    runtime = tmp_path / "runtime"
    result = runtime / "settings-merge-result.json"
    args = ("--installed-entries", str(runtime / "settings-installed-entries.json"), "--result-json", str(result))
    _interrupt_merge(monkeypatch, _merge_command(tmp_path, settings, *args), write_completed=True)
    assert not result.exists()
    data = json.loads(settings.read_text())
    data["theme"] = "dark"
    settings.write_text(json.dumps(data))

    if retry:
        merged = _merge(tmp_path, settings, *args)
        assert merged["status_line"]["original_status_line"] == USER_STATUS_LINE
        assert json.loads(settings.read_text())["statusLine"] == data["statusLine"]
    before = settings.read_bytes()
    preview = _uninstall(tmp_path, "--dry-run")
    assert preview.returncode == 0, preview.stderr
    assert settings.read_bytes() == before
    removed = _uninstall(tmp_path)
    assert removed.returncode == 0, removed.stderr
    restored = json.loads(settings.read_text())
    assert restored["statusLine"] == USER_STATUS_LINE and restored["theme"] == "dark"


def test_status_line_ownership_records_are_private_under_umask_022(tmp_path):
    settings = tmp_path / "settings.json"
    runtime = tmp_path / "runtime"
    journal = runtime / "settings-installed-entries.json"
    result = runtime / "settings-merge-result.json"
    settings.write_text(json.dumps({"statusLine": USER_STATUS_LINE}))
    settings.chmod(0o600)
    arguments = _merge_command(tmp_path, settings, "--installed-entries", str(journal), "--result-json", str(result))
    for existing in (False, True):
        if existing:
            journal.chmod(0o644)
            result.chmod(0o644)
        subprocess.run(arguments, umask=0o022, capture_output=True, check=True, timeout=10)
        assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in (journal, result))
        assert not list(runtime.glob("*.tmp"))


@pytest.mark.parametrize("command", [
    f"printf '%s\\n' {OBSERVER}",
    f"printf '%s\\n' '|' python3 /opt/orrery/dashboard/{OBSERVER}",
    f"printf '%s\\n' \\| python3 /opt/orrery/dashboard/{OBSERVER}",
    f"printf '%s\\n' status # | python3 /opt/orrery/dashboard/{OBSERVER}",
    f"cat <<'STATUS'\npython3 /opt/orrery/dashboard/{OBSERVER}\nSTATUS",
    f"""printf '%s' "$(printf '%s' "status|python3 /opt/orrery/dashboard/{OBSERVER}|cat")" """,
    f"""printf '%s' "$(printf '%s' "$(printf '%s' "status|python3 /opt/orrery/dashboard/{OBSERVER}|cat")")" """,
    pytest.param(
        f"""printf '%s' "$(printf '%s' ${{W34_UNSET:-status|python3 /fixture/{OBSERVER}|cat}})" """,
        id="parameter-default-pipes",
    ),
    pytest.param(
        f"""printf '%s' "$(printf '%s' ${{W34_OUTER:-${{W34_INNER:-"status }} text"}}|python3 /fixture/{OBSERVER}|cat}})" """,
        id="nested-parameter-default-pipes",
    ),
])
def test_printing_the_observer_name_still_wraps_the_status_line(tmp_path, command):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"statusLine": {"type": "command", "command": command}}))
    merged = _merge(tmp_path, settings)
    wrapped = merged["status_line"]
    assert wrapped["mode"] == "wrap"
    assert shlex.split(wrapped["managed_status_line"]["command"])[2:] == ["--exec", "/bin/sh", "-c", command]


@pytest.mark.parametrize("status_line", [
    {"type": "command", "command": f"python3 ~/.agentstack/dashboard/{OBSERVER}"},
    {"type": "command", "command": f"python3 \"$HOME/custom dashboard/{OBSERVER}\" --exec bash ~/.claude/status.sh"},
    {"type": "command", "command": 'python3 ~/.agentstack/dashboard/claude_quota_"observe".py'},
    {"type": "command", "command": f"$HOME/dashboard/{OBSERVER} --exec /bin/sh -c 'echo custom'"},
    {"type": "command", "command": f"env PYTHONUTF8=1 /usr/bin/python3.12 -X dev -u $HOME/dashboard/{OBSERVER}"},
    {"type": "command", "command": f"exec python3 /opt/orrery/dashboard/{OBSERVER}"},
    {"type": "command", "command": f"python3 /opt/orrery/dashboard/{OBSERVER}|cat"},
    {"type": "command", "command": f"printf '%s' status; exec env PYTHONUTF8=1 python3 '/opt/custom dashboard/{OBSERVER}'"},
    {"type": "command", "command": f"true && (python3 /opt/orrery/dashboard/{OBSERVER}|cat)"},
    {"type": "command", "command": f"python3 /opt/orrery/dashboard/{OBSERVER}>status.log"},
    {"type": "command", "command": f"python3 2>/dev/null /opt/orrery/dashboard/{OBSERVER}"},
    pytest.param(
        {"type": "command", "command": f"python3 2>\\\n /dev/null /fixture/{OBSERVER}"},
        id="redirect-line-continuation",
    ),
    pytest.param(
        {"type": "command", "command": f"python3 2> \\\n\t/dev/nu\\\nll /fixture/{OBSERVER}"},
        id="redirect-operand-line-continuation",
    ),
    {"type": "command", "command": f"exec python3 > 'status log' -u /opt/orrery/dashboard/{OBSERVER}|cat"},
    {"type": "command", "command": f"cat <<'STATUS'\nhello\nSTATUS\npython3 /opt/orrery/dashboard/{OBSERVER}"},
    {"type": "command", "command": f"cat <<-FIRST <<'SECOND'\n\tstatus\n\tFIRST\nstatus\nSECOND\nexec python3 /opt/orrery/dashboard/{OBSERVER}"},
    {"type": "command", "command": f"""printf '%s' "$(python3 /opt/orrery/dashboard/{OBSERVER})" """},
    {"type": "command", "command": f"""printf '%s' "${{W34_UNSET:-$(python3 /fixture/{OBSERVER})}}" """},
    None,
    "custom",
    ["echo hello"],
    {"type": "other", "command": "echo hello"},
    {"type": "command"},
    {"type": "command", "command": "  "},
    {"type": "command", "command": 3},
])
def test_status_line_manual_observers_and_unrecognized_values_are_unowned(tmp_path, status_line):
    settings = tmp_path / "settings.json"
    result = tmp_path / "result.json"
    settings.write_text(json.dumps({"statusLine": status_line}))
    merged = _merge(tmp_path, settings, "--result-json", str(result))
    assert json.loads(settings.read_text())["statusLine"] == status_line
    assert "status_line" not in merged
    removed = _merge(tmp_path, settings, "--remove", "--existing-result", str(result))
    assert json.loads(settings.read_text()) == {"statusLine": status_line}
    assert "removed_status_line" not in removed


@pytest.mark.parametrize("linked_parent", [False, True])
def test_status_line_keeps_the_symlink_path_of_relative_python(tmp_path, monkeypatch, linked_parent):
    parent = tmp_path
    relative_parent = "."
    if linked_parent:
        parent = tmp_path / "physical"
        nested = parent / "nested"
        nested.mkdir(parents=True)
        (tmp_path / "link").symlink_to(nested, target_is_directory=True)
        relative_parent = "link/.."
    interpreter = parent / "selected venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.symlink_to(sys.executable)
    monkeypatch.chdir(tmp_path)
    settings = tmp_path / "settings.json"
    _merge(tmp_path, settings, "--python-bin", f"{relative_parent}/selected venv/bin/python")
    assert shlex.split(json.loads(settings.read_text())["statusLine"]["command"]) == [
        str(interpreter), str(tmp_path / "dashboard" / OBSERVER),
    ]


@pytest.mark.parametrize("unwrap", [False, True])
def test_status_line_deliberate_removal_survives_reinstall_until_restored(tmp_path, unwrap):
    settings = tmp_path / "settings.json"
    original = {"statusLine": USER_STATUS_LINE} if unwrap else {}
    settings.write_text(json.dumps(original))
    first = _merge(tmp_path, settings)
    unwrapped = {"statusLine": {**USER_STATUS_LINE, "padding": 3}} if unwrap else {}
    edited = json.loads(settings.read_text())
    edited.pop("statusLine")
    edited.update(unwrapped)
    settings.write_text(json.dumps(edited))
    for _ in range(2):
        respected = _merge(tmp_path, settings)
        assert respected["respected_status_line_removal"]
        assert json.loads(settings.read_text()) == edited

    restored = _merge(tmp_path, settings, "--restore-removed")
    assert "respected_status_line_removal" not in restored
    status_line = restored["status_line"]
    assert status_line["mode"] == first["status_line"]["mode"]
    assert status_line.get("original_status_line") == unwrapped.get("statusLine")
    assert json.loads(settings.read_text())["statusLine"] == status_line["managed_status_line"]


@pytest.mark.parametrize("case", ["set", "wrap", "replace", "edit_extra_key", "delete", "unwrap"])
def test_uninstall_only_removes_an_exact_owned_status_line(tmp_path, case):
    settings = tmp_path / "settings.json"
    runtime = tmp_path / "runtime"
    history_args = ("--installed-entries", str(runtime / "settings-installed-entries.json"))
    result_args = ("--result-json", str(runtime / "settings-merge-result.json"))
    original = {} if case == "set" else {"statusLine": USER_STATUS_LINE}
    settings.write_text(json.dumps(original))
    first = _merge(tmp_path, settings, *history_args, *result_args)
    (tmp_path / "install-state.json").write_text(json.dumps({"settings_merge": first}))
    data = json.loads(settings.read_text())
    if case == "replace":
        expected = {"statusLine": {"type": "command", "command": "echo 'my new status'"}}
    elif case == "edit_extra_key":
        expected = {"statusLine": {**data["statusLine"], "padding": 3}}
    elif case == "delete":
        expected = {}
    else:
        expected = original
    if case not in {"set", "wrap"}:
        data.pop("statusLine")
        data.update(expected)
        settings.write_text(json.dumps(data))

    before = settings.read_bytes()
    preview = _uninstall(tmp_path, "--dry-run")
    assert preview.returncode == 0, preview.stderr
    assert settings.read_bytes() == before
    removed = _uninstall(tmp_path)
    assert removed.returncode == 0, removed.stderr
    removal = json.loads((runtime / "settings-remove-result.json").read_text())
    assert removal.get("removed_status_line") == (case if case in {"set", "wrap"} else None)
    assert json.loads(settings.read_text()) == expected

    if case in {"set", "wrap", "delete", "unwrap"}:
        reinstalled = _merge(tmp_path, settings, *history_args, *result_args)
        if case in {"set", "wrap"}:
            assert not reinstalled.get("respected_status_line_removal")
            assert reinstalled["status_line"] == first["status_line"]
        else:
            assert reinstalled["respected_status_line_removal"]
            after = json.loads(settings.read_text())
            assert after.get("statusLine") == expected.get("statusLine")


def test_uninstall_restores_status_lines_in_archived_settings_files(tmp_path):
    runtime = tmp_path / "runtime"
    result_args = ("--result-json", str(runtime / "settings-merge-result.json"))
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text(json.dumps({"statusLine": USER_STATUS_LINE}))
    _merge(tmp_path, first, *result_args)
    moved = _merge(tmp_path, second, *result_args)
    assert moved["other_settings"][0]["status_line"]["original_status_line"] == USER_STATUS_LINE
    (tmp_path / "install-state.json").write_text("{}")
    removed = _uninstall(tmp_path)
    assert removed.returncode == 0, removed.stderr
    assert json.loads(first.read_text()) == {"statusLine": USER_STATUS_LINE}
    assert json.loads(second.read_text()) == {}


def test_a_removed_hook_stays_removed(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")

    _merge(tmp_path, settings)
    assert any(GUARD in command for command in _commands(settings))

    _drop(settings, GUARD)
    assert not any(GUARD in command for command in _commands(settings))

    result = _merge(tmp_path, settings)
    assert not any(GUARD in command for command in _commands(settings)), (
        "the installer restored a hook the operator had removed"
    )
    respected = json.dumps(result.get("details", result), ensure_ascii=False)
    assert GUARD in respected and "respected_removals" in respected, (
        "the decision was silent; it has to be reported"
    )


def test_a_first_install_still_installs_everything(tmp_path: Path) -> None:
    """The null case: absent is only a removal if we put it there before.

    Without this, "never re-add what is missing" would pass the test above and
    install nothing at all.
    """
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    _merge(tmp_path, settings)
    assert any(GUARD in command for command in _commands(settings))


def test_an_operator_can_ask_for_it_back(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    _merge(tmp_path, settings)
    _drop(settings, GUARD)
    _merge(tmp_path, settings, "--restore-removed")
    assert any(GUARD in command for command in _commands(settings))


def test_a_dry_run_does_not_record_anything(tmp_path: Path) -> None:
    """A preview that writes state would make the next real run behave differently."""
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    _merge(tmp_path, settings, "--dry-run")
    assert not (tmp_path / "installed-entries.json").exists()


def test_legacy_manifest_alone_suppresses_a_removed_hook_after_matcher_rename(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    hooks = tmp_path / "hooks"
    mark = "mark-agent-registered.sh"
    manifest = tmp_path / "install-state.json"
    manifest.write_text(json.dumps({"settings_merge": {
        "settings_path": str(settings.resolve()),
        "hooks_dir": str(hooks),
        "entries": [{
            "event": "PostToolUse",
            "matcher": "mcp__mcp-agent-mail__register_agent",
            "command": f"/bin/bash {hooks / mark}",
        }],
    }}), encoding="utf-8")

    result = _merge(tmp_path, settings, "--manifest", str(manifest))
    respected = result["respected_removals"]
    assert len(respected) == 1 and mark in respected[0]["command"]
    assert "mcp__orrery-mail__register_agent" in respected[0]["matcher"]
    assert not any(mark in command for command in _commands(settings))


def test_legacy_history_with_a_known_target_suppresses_a_removed_alias(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    hooks = tmp_path / "hooks"
    mark = "mark-agent-registered.sh"
    manifest = tmp_path / "install-state.json"
    manifest.write_text(json.dumps({"settings_merge": {
        "settings_path": str(settings.resolve()), "hooks_dir": str(hooks), "added_entries": [],
    }}), encoding="utf-8")
    history = tmp_path / "installed-entries.json"
    history.write_text(json.dumps({"installed_entry_keys": [
        f"PostToolUse\tmcp__agent_mail__register_agent\t/bin/bash {hooks / mark}",
    ]}), encoding="utf-8")

    result = _merge(tmp_path, settings, "--manifest", str(manifest))
    assert mark in result["respected_removals"][0]["command"]
    assert not any(mark in command for command in _commands(settings))
    saved = json.loads(history.read_text(encoding="utf-8"))
    assert set(saved["installed_entry_keys_by_settings"]) == {str(settings.resolve())}


def test_switching_settings_files_keeps_the_first_files_removal_history(tmp_path: Path) -> None:
    first = tmp_path / "settings.json"
    second = tmp_path / "other-settings.json"
    _merge(tmp_path, first)
    _drop(first, GUARD)

    _merge(tmp_path, second)
    assert any(GUARD in command for command in _commands(second))

    result = _merge(tmp_path, first)
    assert any(GUARD in key["command"] for key in result["respected_removals"])
    assert not any(GUARD in command for command in _commands(first))


@pytest.mark.parametrize("contents,retry", [(None, None), ("", None), ("{}", "format"), ("{}", "edit")])
def test_uninstall_recovers_missing_hook_history(tmp_path: Path, contents, retry) -> None:
    settings = tmp_path / "settings.json"
    manifest = tmp_path / "install-state.json"
    runtime = tmp_path / "runtime"
    history = runtime / "settings-installed-entries.json"
    result = runtime / "settings-merge-result.json"
    history_args = ("--installed-entries", str(history))
    first = _merge(tmp_path, settings, *history_args, "--result-json", str(result))
    _drop(settings, GUARD)
    expected_commands = _commands(settings)
    if contents is None:
        history.unlink()
        result.unlink()
        manifest.write_text(json.dumps({"settings_merge": first}), encoding="utf-8")
    else:
        history.write_text(contents, encoding="utf-8")
        manifest.write_text("{}", encoding="utf-8")

    preview = _uninstall(tmp_path, "--dry-run")
    assert preview.returncode == 0, preview.stderr
    assert _commands(settings) == expected_commands
    assert (history.read_text(encoding="utf-8") if history.exists() else None) == contents

    user_settings = {}
    if retry is not None:
        # Repeat settings removal while the ownership record is still on disk.
        _merge(tmp_path, settings, "--remove", *history_args, "--existing-result", str(result))
        assert not _commands(settings)
        if retry == "edit":
            user_settings["theme"] = "dark"
        settings.write_text(json.dumps(user_settings, indent=4) + "\n\n", encoding="utf-8")
    removed = _uninstall(tmp_path)
    assert removed.returncode == 0, removed.stderr
    assert json.loads(settings.read_text(encoding="utf-8")) == user_settings

    reinstalled = _merge(tmp_path, settings, *history_args, "--result-json", str(result))
    assert any(GUARD in key["command"] for key in reinstalled["respected_removals"])
    assert _commands(settings) == expected_commands


@pytest.mark.parametrize("parent_step", [False, True])
def test_settings_aliases_use_the_same_physical_target(tmp_path: Path, parent_step: bool) -> None:
    actual = tmp_path / "physical"
    nested = actual / "nested"
    nested.mkdir(parents=True)
    link = tmp_path / "alias"
    link.symlink_to(nested if parent_step else actual, target_is_directory=True)
    requested = link / ".." / "settings.json" if parent_step else link / "settings.json"
    settings = actual / "settings.json"
    neighbor = tmp_path / "settings.json"
    neighbor.write_text('{"theme":"dark"}', encoding="utf-8")
    result = tmp_path / "result.json"

    first = _merge(tmp_path, requested, "--result-json", str(result))
    assert first["settings_path"] == str(settings.resolve())
    assert any(GUARD in command for command in _commands(settings))
    assert neighbor.read_text(encoding="utf-8") == '{"theme":"dark"}'
    second = _merge(tmp_path, settings, "--result-json", str(result))
    assert not second["changed"] and "other_settings" not in second
    manifest = tmp_path / "install-state.json"
    manifest.write_text(json.dumps({"settings_merge": second}), encoding="utf-8")
    removed = _uninstall(tmp_path)
    assert removed.returncode == 0, removed.stderr
    assert json.loads(settings.read_text(encoding="utf-8")) == {}


def test_retargeted_alias_preserves_existing_permissions_at_the_new_target(tmp_path: Path) -> None:
    initial = tmp_path / "initial"
    alternate = tmp_path / "alternate"
    initial.mkdir()
    alternate.mkdir()
    link = tmp_path / "alias"
    link.symlink_to(initial, target_is_directory=True)
    result = tmp_path / "result.json"
    requested = link / "settings.json"
    _merge(tmp_path, requested, "--result-json", str(result))
    existing = {"permissions": {"allow": ["mcp__orrery-mail__register_agent"]}}
    alternate.joinpath("settings.json").write_text(json.dumps(existing), encoding="utf-8")
    link.unlink()
    link.symlink_to(alternate, target_is_directory=True)

    current = _merge(tmp_path, requested, "--result-json", str(result))
    assert current["settings_path"] == str((alternate / "settings.json").resolve())
    assert [record["settings_path"] for record in current["other_settings"]] == [
        str((initial / "settings.json").resolve()),
    ]
    manifest = tmp_path / "install-state.json"
    manifest.write_text(json.dumps({"settings_merge": current}), encoding="utf-8")
    removed = _uninstall(tmp_path)
    assert removed.returncode == 0, removed.stderr
    assert json.loads((initial / "settings.json").read_text(encoding="utf-8")) == {}
    assert json.loads(requested.read_text(encoding="utf-8")) == existing


def test_uninstall_refuses_when_the_recorded_physical_path_becomes_a_symlink(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    result = _merge(tmp_path, settings)
    manifest = tmp_path / "install-state.json"
    manifest.write_text(json.dumps({"settings_merge": result}), encoding="utf-8")
    alternate = tmp_path / "other-settings.json"
    settings.rename(alternate)
    before = alternate.read_bytes()
    settings.symlink_to(alternate)

    removed = _uninstall(tmp_path)
    assert removed.returncode != 0
    assert "recorded settings path now resolves to a different location" in removed.stderr
    assert alternate.read_bytes() == before
    assert manifest.is_file()


def test_legacy_alias_upgrades_to_the_same_physical_target(tmp_path: Path) -> None:
    physical = tmp_path / "physical"
    physical.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(physical, target_is_directory=True)
    requested = alias / "settings.json"
    settings = physical / "settings.json"
    user_settings = {"permissions": {"allow": ["mcp__orrery-mail__register_agent"]}}
    settings.write_text(json.dumps(user_settings), encoding="utf-8")
    legacy = _merge(tmp_path, requested)
    legacy.pop("ownership_version")
    legacy["settings_path"] = str(requested)
    manifest = tmp_path / "install-state.json"
    manifest.write_text(json.dumps({"settings_merge": legacy}), encoding="utf-8")
    runtime = tmp_path / "runtime" / "settings-merge-result.json"

    current_settings = json.loads(settings.read_text(encoding="utf-8"))
    user_settings["theme"] = current_settings["theme"] = "dark"
    settings.write_text(json.dumps(current_settings), encoding="utf-8")
    upgraded = _merge(tmp_path, requested, "--manifest", str(manifest), "--result-json", str(runtime))
    assert not upgraded["changed"]
    assert upgraded["settings_path"] == str(settings.resolve())
    assert "other_settings" not in upgraded
    assert any(GUARD in entry["command"] for entry in upgraded["owned_entries"])

    # A stale legacy manifest may coexist with a newer runtime result.
    removed = _uninstall(tmp_path)
    assert removed.returncode == 0, removed.stderr
    assert alias.is_symlink()
    assert json.loads(settings.read_text(encoding="utf-8")) == user_settings


def test_uninstall_refuses_a_retargeted_legacy_alias_even_with_identical_settings(tmp_path: Path) -> None:
    initial = tmp_path / "initial"
    alternate = tmp_path / "alternate"
    initial.mkdir()
    alternate.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(initial, target_is_directory=True)
    requested = alias / "settings.json"
    legacy = _merge(tmp_path, requested)
    legacy.pop("ownership_version")
    legacy["settings_path"] = str(requested)
    manifest = tmp_path / "install-state.json"
    manifest.write_text(json.dumps({"settings_merge": legacy}), encoding="utf-8")
    before = (initial / "settings.json").read_bytes()
    (alternate / "settings.json").write_bytes(before)
    alias.unlink()
    alias.symlink_to(alternate, target_is_directory=True)

    removed = _uninstall(tmp_path)
    assert removed.returncode != 0
    assert "recorded settings path now resolves to a different location" in removed.stderr
    assert requested.read_bytes() == before
    assert manifest.is_file()
