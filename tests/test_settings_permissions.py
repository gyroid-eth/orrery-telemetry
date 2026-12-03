#!/usr/bin/env python3
"""Regression tests for permission merging into Claude Code settings.

Answers the 2026-07-22 tester question "is there an intended permissions
block?": there is now, it ships in hooks/settings.template.json, and the
installer merges it additively. Before this, merge_settings.py read only the
template's "hooks" key, so any permissions block would have been ignored.

Runnable two ways (no third-party dependency required):
    python3 tests/test_settings_permissions.py
    pytest tests/test_settings_permissions.py
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_MERGE = _ROOT / "scripts" / "lib" / "merge_settings.py"
_TEMPLATE = _ROOT / "hooks" / "settings.template.json"


def _merge(tmpdir: pathlib.Path, settings: dict | None, *extra: str,
           manifest: pathlib.Path | None = None) -> tuple[dict, dict, int]:
    settings_path = tmpdir / "settings.json"
    if settings is not None:
        settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    result_json = tmpdir / "result.json"
    cmd = [
        sys.executable, str(_MERGE),
        "--settings", str(settings_path),
        "--template", str(_TEMPLATE),
        "--hooks-dir", str(tmpdir / "hooks"),
        "--bin-dir", str(tmpdir / "bin"),
        "--skills-dir", str(tmpdir / "skills"),
        "--backup-dir", str(tmpdir / "backups"),
        "--result-json", str(result_json),
        *extra,
    ]
    if manifest is not None:
        cmd += ["--manifest", str(manifest)]
    proc = subprocess.run(cmd, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=False)
    written = json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.exists() else {}
    detail = json.loads(result_json.read_text(encoding="utf-8")) if result_json.exists() else {}
    if proc.returncode != 0:
        detail = {"stderr": proc.stderr}
    return written, detail, proc.returncode


def test_template_ships_a_permissions_block():
    template = json.loads(_TEMPLATE.read_text(encoding="utf-8"))
    permissions = template["permissions"]
    assert permissions["allow"], "no allow rules"
    assert permissions["deny"], "no deny rules"
    # The startup calls the tester saw prompting every time.  runtime_status is
    # the first call a child's proxy makes, so omitting it stops the child
    # before any of the others is ever reached.
    for tool in (
        "ensure_project",
        "register_agent",
        "fetch_inbox",
        "runtime_status",
        # Read-only and local: an agent shows a file without a prompt.
        "show_files",
    ):
        assert f"mcp__orrery-mail__{tool}" in permissions["allow"], tool
    # Only irreversible tools without a recovery path are denied outright.
    denied = {
        rule.removeprefix("mcp__orrery-mail__")
        for rule in permissions["deny"]
        if rule.startswith("mcp__")
    }
    assert denied == {
        "hard_delete_agent",
        "hard_delete_project",
        "purge_old_messages",
    }
    # Recoverable destructive tools are neither pre-approved nor denied: the
    # runtime must ask the human. A deny is also pointless when an allowed tool
    # can reach the same state (set_contact_policy can reproduce deregister).
    for tool in (
        "archive_project",
        "deregister_agent",
        "force_release_file_reservation",
        "retire_agent",
        # Recovery is state-changing too, and it is reached during incidents:
        # pre-approving it would let a stray call resurrect an agent that was
        # retired on purpose, and denying it would recreate the dead end this
        # tool was published to remove.
        "unretire_agent",
    ):
        rule = f"mcp__orrery-mail__{tool}"
        assert rule not in permissions["deny"], tool
        assert rule not in permissions["allow"], tool
    # No blanket approvals.
    assert "Bash(:*)" not in permissions["allow"]
    assert not any(rule.strip() in ("*", "Bash", "Bash(*)") for rule in permissions["allow"])


def test_merge_installs_permissions_into_fresh_settings():
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        written, detail, rc = _merge(tmpdir, {})
        assert rc == 0, detail
        allow = written["permissions"]["allow"]
        assert "mcp__orrery-mail__register_agent" in allow
        assert written["permissions"]["deny"] == [
            "mcp__orrery-mail__hard_delete_agent",
            "mcp__orrery-mail__hard_delete_project",
            "mcp__orrery-mail__purge_old_messages",
            f"Edit(/{tmpdir / 'skills'}/**)",
        ]
        # The Bash rule is rendered with the real bin directory, not the token.
        assert any(str(tmpdir / "bin") in rule for rule in allow), allow
        assert "__AGENTSTACK_BIN_DIR__" not in json.dumps(written)
        assert detail["permissions"]["added"]["allow"], detail
        assert "skillsDirectories" not in written
        assert detail["skills_dirs"] == {
            "added": [], "skipped_existing": [], "removed_legacy": []
        }


def test_installed_skills_are_readable_but_not_editable():
    # A fresh workshop parent was stopped by Claude Code's question about
    # reading outside the working directory the first time it read the
    # delegate skill.  Only the installed skills are opened up, and only for
    # reading: edits there stay denied.
    template = json.loads(_TEMPLATE.read_text(encoding="utf-8"))
    assert template["permissions"]["additionalDirectories"] == [
        "__AGENTSTACK_SKILLS_DIR__"
    ]
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        written, detail, rc = _merge(tmpdir, {})
        assert rc == 0, detail
        skills = str(tmpdir / "skills")
        assert written["permissions"]["additionalDirectories"] == [skills]
        assert f"Edit(/{skills}/**)" in written["permissions"]["deny"]
        assert detail["permissions"]["added"]["additionalDirectories"] == [skills]
        assert "__AGENTSTACK_SKILLS_DIR__" not in json.dumps(written)


def test_only_links_into_the_install_are_made_readable():
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        for name in ("delegate", "log", "mine"):
            (tmpdir / "skills" / name).mkdir(parents=True)
            (tmpdir / "skills" / name / "SKILL.md").write_text("x", encoding="utf-8")
        claude_skills = tmpdir / "claude-skills"
        claude_skills.mkdir()
        (claude_skills / "delegate").symlink_to(tmpdir / "skills" / "delegate")
        (claude_skills / "log").symlink_to(tmpdir / "skills" / "log")
        # The user's own skill of the same name is left out.
        (claude_skills / "mine").mkdir()
        written, detail, rc = _merge(
            tmpdir, {}, "--claude-skills-dir", str(claude_skills)
        )
        assert rc == 0, detail
        assert written["permissions"]["additionalDirectories"] == [
            str(tmpdir / "skills"),
            str(claude_skills / "delegate"),
            str(claude_skills / "log"),
        ]


def test_skills_token_without_skills_dir_is_an_error_not_a_literal():
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        settings_path = tmpdir / "settings.json"
        settings_path.write_text("{}", encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(_MERGE),
             "--settings", str(settings_path),
             "--template", str(_TEMPLATE),
             "--hooks-dir", str(tmpdir / "hooks"),
             "--bin-dir", str(tmpdir / "bin"),
             "--backup-dir", str(tmpdir / "backups")],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        assert proc.returncode != 0
        assert "--skills-dir" in proc.stderr
        assert settings_path.read_text(encoding="utf-8") == "{}", "settings rewritten on error"


def test_merge_removes_only_legacy_agentstack_skills_directory():
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        legacy = str(tmpdir / "skills")
        user_skills = str(tmpdir / "user-skills")
        existing = {
            "theme": "dark",
            "skillsDirectories": [legacy, user_skills],
        }
        written, detail, rc = _merge(tmpdir, existing)
        assert rc == 0, detail
        assert written["theme"] == "dark"
        assert written["skillsDirectories"] == [user_skills]
        assert detail["skills_dirs"] == {
            "added": [], "skipped_existing": [], "removed_legacy": [legacy]
        }


def test_merge_preserves_user_rules_and_is_idempotent():
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        existing = {"permissions": {"allow": ["Bash(git status:*)"], "deny": ["Bash(rm:*)"]}}
        written, _, rc = _merge(tmpdir, existing)
        assert rc == 0
        assert written["permissions"]["allow"][0] == "Bash(git status:*)", "user rule moved"
        assert "Bash(rm:*)" in written["permissions"]["deny"], "user deny rule lost"

        before = json.dumps(written, sort_keys=True)
        written2, detail2, rc2 = _merge(tmpdir, written)
        assert rc2 == 0
        assert json.dumps(written2, sort_keys=True) == before, "second merge changed settings"
        assert detail2["permissions"]["added"]["allow"] == []


def test_merge_replaces_legacy_product_permissions_and_hook_matchers():
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        hook_command = f"/bin/bash {tmpdir / 'hooks' / 'mark-agent-registered.sh'}"
        existing = {
            "permissions": {
                "allow": ["mcp__mcp-agent-mail__register_agent"],
                "deny": ["mcp__mcp-agent-mail__hard_delete_agent"],
            },
            "hooks": {
                "PostToolUse": [{
                    "matcher": "mcp__mcp-agent-mail__register_agent|mcp__agent_mail__register_agent",
                    "hooks": [{"type": "command", "command": hook_command}],
                }],
            },
        }

        written, detail, rc = _merge(tmpdir, existing)

        assert rc == 0, detail
        serialized = json.dumps(written)
        assert "mcp__orrery-mail__register_agent" in serialized
        assert "mcp__orrery-mail__hard_delete_agent" in serialized
        assert serialized.count("mark-agent-registered.sh") == 1
        matcher = next(
            entry["matcher"]
            for entry in written["hooks"]["PostToolUse"]
            if hook_command in [hook.get("command") for hook in entry["hooks"]]
        )
        assert matcher.startswith("mcp__orrery-mail__register_agent|")
        assert detail["permissions"]["migrated_legacy"]["allow"] == [
            "mcp__mcp-agent-mail__register_agent"
        ]


def test_merge_deduplicates_coexisting_legacy_and_current_permissions():
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        existing = {
            "permissions": {
                "allow": [
                    "mcp__mcp-agent-mail__register_agent",
                    "mcp__orrery-mail__register_agent",
                    "mcp__mcp-agent-mail__legacy_extra_tool",
                    "mcp__orrery-mail__legacy_extra_tool",
                ]
            }
        }

        written, detail, rc = _merge(tmpdir, existing)

        assert rc == 0, detail
        assert written["permissions"]["allow"].count(
            "mcp__orrery-mail__register_agent"
        ) == 1
        assert "mcp__mcp-agent-mail__register_agent" not in (
            written["permissions"]["allow"]
        )
        assert written["permissions"]["allow"].count(
            "mcp__orrery-mail__legacy_extra_tool"
        ) == 1


def test_remove_takes_back_only_what_the_installer_added():
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        existing = {"permissions": {"allow": ["Bash(git status:*)"], "deny": ["Bash(rm:*)"]}}
        written, detail, rc = _merge(tmpdir, existing)
        assert rc == 0

        manifest = tmpdir / "manifest.json"
        manifest.write_text(json.dumps({"settings_merge": {
            "added_entries": detail.get("added_entries", []),
            "permissions": detail["permissions"],
        }}), encoding="utf-8")

        written_after, _, rc2 = _merge(tmpdir, written, "--remove", manifest=manifest)
        assert rc2 == 0
        permissions = written_after.get("permissions", {})
        assert permissions.get("allow") == ["Bash(git status:*)"], permissions
        assert permissions.get("deny") == ["Bash(rm:*)"], permissions
        assert "additionalDirectories" not in permissions, permissions


def test_remove_keeps_backward_compatibility_with_old_skills_manifest():
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        legacy = str(tmpdir / "skills")
        user_skills = str(tmpdir / "user-skills")
        manifest = tmpdir / "manifest.json"
        manifest.write_text(json.dumps({"settings_merge": {
            "added_entries": [],
            "skills_dirs": {"added": [legacy], "skipped_existing": []},
            "permissions": {"added": {"allow": [], "deny": []}},
        }}), encoding="utf-8")

        written, detail, rc = _merge(
            tmpdir,
            {"skillsDirectories": [legacy, user_skills], "theme": "dark"},
            "--remove",
            manifest=manifest,
        )
        assert rc == 0, detail
        assert written == {"skillsDirectories": [user_skills], "theme": "dark"}
        assert detail["skills_dirs"]["removed"] == [legacy]


def test_reinstall_carries_legacy_manifest_ownership_through_migrations():
    for preexisting in (False, True):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            settings_path = root / "settings.json"
            hooks_dir = root / "hooks"
            command = f"/bin/bash {hooks_dir / 'mark-agent-registered.sh'}"
            legacy_matcher = "mcp__mcp-agent-mail__register_agent"
            current_matcher = next(
                entry["matcher"]
                for entry in json.loads(_TEMPLATE.read_text())["hooks"]["PostToolUse"]
                if "mark-agent-registered.sh" in entry["hooks"][0]["command"]
            )
            legacy_hook = {
                "matcher": legacy_matcher,
                "hooks": [{"type": "command", "command": command}],
            }
            current_hook = {**legacy_hook, "matcher": current_matcher}
            legacy_deny = "mcp__mcp-agent-mail__hard_delete_agent"
            current_allow = "mcp__orrery-mail__register_agent"
            original = {
                "hooks": {"PostToolUse": [legacy_hook]},
                "permissions": {"allow": [legacy_matcher], "deny": [legacy_deny]},
            }
            if preexisting:
                original["hooks"]["PostToolUse"].append(current_hook)
                original["permissions"]["allow"].append(current_allow)

            manifest = root / "install-state.json"
            manifest.write_text(json.dumps({"settings_merge": {
                "settings_path": str(settings_path.resolve()),
                "hooks_dir": str(hooks_dir),
                "entries": [{"event": "PostToolUse", "matcher": legacy_matcher, "command": command}],
                "permissions": {"added": {"allow": [legacy_matcher], "deny": [legacy_deny]}},
            }}))
            _, merged, rc = _merge(root, original, manifest=manifest)
            assert rc == 0, merged

            manifest.write_text(json.dumps({"settings_merge": merged}))
            after, removed, rc = _merge(root, None, "--remove", manifest=manifest)
            assert rc == 0, removed
            expected = {
                "hooks": {"PostToolUse": [current_hook]},
                "permissions": {"allow": [current_allow]},
            } if preexisting else {}
            assert after == expected


def test_uninstall_uses_runtime_merge_result_without_manifest_settings():
    with tempfile.TemporaryDirectory() as tmp:
        home = pathlib.Path(tmp)
        install = home / ".agentstack"
        runtime = install / "runtime"
        runtime.mkdir(parents=True)
        merged, detail, rc = _merge(install, {})
        assert rc == 0, detail
        assert merged["hooks"] and merged["permissions"]
        (install / "result.json").rename(runtime / "settings-merge-result.json")
        manifest = install / "install-state.json"
        manifest.write_text(json.dumps({"install_dir": str(install)}))

        uninstalled = subprocess.run(
            ["bash", str(_ROOT / "scripts" / "uninstall.sh"), "--install-dir", str(install)],
            env={
                "HOME": str(home),
                "PATH": os.pathsep.join((str(pathlib.Path(sys.executable).parent), os.defpath)),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            capture_output=True, text=True, timeout=20,
        )
        assert uninstalled.returncode == 0, uninstalled.stdout + uninstalled.stderr
        assert json.loads((install / "settings.json").read_text()) == {}
        assert not (runtime / "settings-merge-result.json").exists()


def test_reinstall_revokes_ownership_when_a_user_added_an_equivalent_legacy_rule():
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        settings, first, rc = _merge(root, {})
        assert rc == 0, first
        manifest = root / "install-state.json"
        manifest.write_text(json.dumps({"settings_merge": first}))

        settings["permissions"]["allow"].append("mcp__mcp-agent-mail__register_agent")
        settings["permissions"]["deny"].append("mcp__agent_mail__hard_delete_agent")
        normalized, result, rc = _merge(root, settings, manifest=manifest)
        assert rc == 0, result
        assert normalized["permissions"]["allow"].count("mcp__orrery-mail__register_agent") == 1
        assert normalized["permissions"]["deny"].count("mcp__orrery-mail__hard_delete_agent") == 1

        # A later no-op must honor the newer runtime snapshot while the
        # manifest on disk still lists the original additions.
        _, result, rc = _merge(root, None, manifest=manifest)
        assert rc == 0 and not result["changed"], result
        after, removed, rc = _merge(
            root, None, "--remove", "--existing-result", str(root / "result.json"),
            manifest=manifest,
        )
        assert rc == 0, removed
        assert after == {"permissions": {
            "allow": ["mcp__orrery-mail__register_agent"],
            "deny": ["mcp__orrery-mail__hard_delete_agent"],
        }}


def test_bin_token_without_bin_dir_is_an_error_not_a_literal():
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        settings_path = tmpdir / "settings.json"
        settings_path.write_text("{}", encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(_MERGE),
             "--settings", str(settings_path),
             "--template", str(_TEMPLATE),
             "--hooks-dir", str(tmpdir / "hooks"),
             "--backup-dir", str(tmpdir / "backups")],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        assert proc.returncode != 0
        assert "--bin-dir" in proc.stderr
        assert settings_path.read_text(encoding="utf-8") == "{}", "settings rewritten on error"


def test_installer_passes_the_bin_dir():
    install = (_ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert "--bin-dir \"$BIN_DIR\"" in install
    assert "--claude-skills-dir \"$CLAUDE_SKILLS_DIR\"" in install


def _main() -> int:
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    print("\n" + ("ALL PASSED" if not failures else f"{failures} FAILED"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_main())
