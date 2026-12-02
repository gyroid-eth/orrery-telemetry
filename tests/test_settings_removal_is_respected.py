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
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MERGE = REPO_ROOT / "scripts" / "lib" / "merge_settings.py"
TEMPLATE = REPO_ROOT / "hooks" / "settings.template.json"

GUARD = "check-agent-registered.sh"


def _merge(tmp_path: Path, settings: Path, *extra: str) -> dict:
    result = subprocess.run(
        [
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
        ],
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
