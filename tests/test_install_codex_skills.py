"""Run the installer's link/manifest functions and real uninstall in fake homes.

No services, user settings, or managed instruction files are changed.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import pathlib
import re
import runpy
import shlex
import shutil
import stat
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
INSTALLER = (ROOT / "scripts/install.sh").read_text(encoding="utf-8")
BUNDLED_SKILLS = sorted(path.parent.name for path in (ROOT / "skills").glob("*/SKILL.md"))


def _function(name):
    if name == "write_manifest":
        # Its Python heredoc contains unindented closing braces.
        body = INSTALLER.split("write_manifest() {", 1)[1].split("\nmain() {", 1)[0]
        return "write_manifest() {" + body
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALLER, re.M | re.S)
    assert match, name
    return match.group(0)


def _install(home, *, codex_home=None, gemini_skills_dir=None, tier="tier1", dry_run=False, bundle=None):
    install_dir = home / ".agentstack"
    (install_dir / "runtime").mkdir(parents=True, exist_ok=True)
    shutil.copytree(bundle or ROOT / "skills", install_dir / "skills", dirs_exist_ok=True)
    functions = "\n".join(_function(name) for name in (
        "plan", "run", "symlink_points_to", "install_skill_links_for",
        "install_claude_skill_links", "install_codex_skill_links",
        "install_gemini_skill_links", "write_manifest",
    ))
    # The manifest has unrelated service metadata. Initialize its variables to
    # empty values, then provide only the isolated paths and required JSON.
    variables = sorted(set(re.findall(r"\$(?:\{)?([A-Z][A-Z_0-9]*)", functions)))
    values = {key: "" for key in variables}
    values.update({
        "PYTHON_BIN": sys.executable, "REPO_ROOT": str(ROOT), "SCRIPT_DIR": str(ROOT / "scripts"),
        "INSTALL_DIR": str(install_dir), "SKILLS_DIR": str(install_dir / "skills"),
        "RUNTIME_DIR": str(install_dir / "runtime"), "TIER": tier,
        "DRY_RUN": "true" if dry_run else "false",
        "MANIFEST": str(install_dir / "install-state.json"),
        "ENV_FILE": str(install_dir / "env.sh"),
        "SAFE_MERGE_RESULT_FILE": str(install_dir / "runtime/settings.json"),
        "MCP_MERGE_RESULT_FILE": str(install_dir / "runtime/mcp.json"),
        "AGENT_MAIL_NAME_CAPABILITY_JSON": "{}",
    })
    script = "\n".join([
        "set -euo pipefail",
        *[f"{key}={shlex.quote(value)}" for key, value in values.items()],
        # Use the actual installer declarations, including CODEX_HOME fallback.
        *[re.search(rf'^{key}=.*$', INSTALLER, re.M).group(0)
          for key in ("CLAUDE_SKILLS_DIR", "CODEX_SKILLS_DIR", "GEMINI_SKILLS_DIR")],
        'warn() { printf "warning: %s\\n" "$*" >&2; }',
        'say() { printf "%s\\n" "$*"; }',
        functions, "install_claude_skill_links", "install_codex_skill_links",
        "install_gemini_skill_links",
        'write_manifest "" ""',
    ])
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("AGENTSTACK_") and key not in ("CODEX_HOME", "HOME")}
    env["HOME"] = str(home)
    if codex_home is not None:
        env["CODEX_HOME"] = str(codex_home)
    if gemini_skills_dir is not None:
        env["AGENTSTACK_GEMINI_SKILLS_DIR"] = str(gemini_skills_dir)
    result = subprocess.run(["/bin/bash", "-c", script], env=env,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result, install_dir


def _manifest(install_dir):
    return json.loads((install_dir / "install-state.json").read_text())


def _expected_record(link, target):
    parent, info = link.parent.stat(), link.lstat()
    return {"path": str(link), "target": str(target),
            "parent_id": [parent.st_dev, parent.st_ino],
            "link_id": [info.st_dev, info.st_ino, info.st_ctime_ns]}


def _use_legacy_skill_records(install_dir):
    manifest = _manifest(install_dir)
    manifest["skill_links"] = [{key: row[key] for key in ("path", "target")}
                               for row in manifest["skill_links"]]
    (install_dir / "install-state.json").write_text(json.dumps(manifest))
    shutil.rmtree(install_dir / "runtime/bundled-skill-links")


def _uninstall(home, install_dir, *, dry_run=False):
    # No service records are created by this fixture; uninstall has no daemon
    # to stop and receives an explicit temporary install directory.
    return subprocess.run(
        ["/bin/bash", str(ROOT / "scripts/uninstall.sh"), "--install-dir", str(install_dir),
         *(["--dry-run"] if dry_run else [])],
        env={"HOME": str(home), "PATH": os.environ["PATH"]},
        capture_output=True, text=True, check=True,
    )


@pytest.mark.parametrize("codex_home_name", [None, "custom codex", 'codex"home', r"codex	home"])
def test_install_reinstall_and_uninstall_codex_links(tmp_path, codex_home_name):
    home = tmp_path / "home"
    codex_home = tmp_path / codex_home_name if codex_home_name is not None else None
    skills_dir = (codex_home or home / ".codex") / "skills"
    _, install_dir = _install(home, codex_home=codex_home)
    manifest = _manifest(install_dir)
    expected = [_expected_record(skills_dir / name, install_dir / "skills" / name)
                for name in BUNDLED_SKILLS]
    assert manifest["skill_links"][-len(expected):] == expected
    for record in expected:
        link = pathlib.Path(record["path"])
        assert link.is_symlink() and str(link.resolve()) == record["target"]
        assert record["path"] in manifest["owned_files"]
    if codex_home is not None:
        assert not (home / ".codex/skills").exists()
    result, _ = _install(home, codex_home=codex_home)
    assert "reuse Codex skill link" in result.stdout
    assert _manifest(install_dir)["skill_links"] == manifest["skill_links"]
    _uninstall(home, install_dir)
    assert all(not pathlib.Path(record["path"]).is_symlink() for record in expected)


@pytest.mark.parametrize("kind", ["directory", "file", "symlink", "dangling-symlink"])
def test_user_skill_is_preserved_and_not_owned(tmp_path, kind):
    home = tmp_path / "home"
    user_skill = home / ".codex/skills/delegate"
    user_skill.parent.mkdir(parents=True)
    if kind == "directory":
        user_skill.mkdir()
        (user_skill / "SKILL.md").write_text("user skill")
    elif kind == "file":
        user_skill.write_text("user skill")
    else:
        target = home / "user-skills"
        if kind == "symlink":
            target.mkdir()
        user_skill.symlink_to(target)
    result, install_dir = _install(home)
    assert "Codex skill 'delegate' already exists; leaving it untouched" in result.stderr
    manifest = _manifest(install_dir)
    assert str(user_skill) not in manifest["owned_files"]
    assert all(record["path"] != str(user_skill) for record in manifest["skill_links"])
    _uninstall(home, install_dir)
    if "symlink" in kind:
        assert user_skill.is_symlink() and os.readlink(user_skill) == str(home / "user-skills")
    else:
        assert (user_skill / "SKILL.md" if kind == "directory" else user_skill).read_text() == "user skill"


@pytest.mark.parametrize("kind", ["retargeted", "directory"])
def test_uninstall_keeps_modified_owned_codex_link(tmp_path, kind):
    home = tmp_path / "home"
    _, install_dir = _install(home)
    link = home / ".codex/skills/log"
    link.unlink()
    if kind == "retargeted":
        link.symlink_to(home / "other-log")
    else:
        link.mkdir()
    result = _uninstall(home, install_dir)
    if kind == "retargeted":
        assert "kept retargeted skill link" in result.stderr
        assert link.is_symlink()
    else:
        assert "kept modified skill path" in result.stderr
        assert link.is_dir()


def test_antigravity_migrates_owned_link_and_refreshes_copy(tmp_path):
    home = tmp_path / "home"
    bundle = tmp_path / "bundle"
    shutil.copytree(ROOT / "skills", bundle)
    (bundle / "delegate/SKILL.md").write_text("old version")
    install = home / ".agentstack"
    path = home / ".gemini/config/skills/delegate"
    path.parent.mkdir(parents=True)
    create = runpy.run_path(str(ROOT / "bin/lib/bundled_skill_links.py"))["create"]
    assert create(install, path, install / "skills/delegate")
    _install(home, bundle=bundle)
    assert not path.is_symlink()
    assert (path / "SKILL.md").read_text() == "old version"
    _install(home)
    assert "POST /api/spawn" in (path / "SKILL.md").read_text()
    assert len(_manifest(install)["skill_copies"]) == len(BUNDLED_SKILLS)
    (path / "SKILL.md").write_text("personal")
    _install(home)
    _uninstall(home, install)
    assert (path / "SKILL.md").read_text() == "personal"
    assert not (path.parent / "log").exists()


@pytest.mark.parametrize("verified", [False, True])
def test_migrate_manifest_only_gemini_link(tmp_path, verified):
    home = tmp_path / "home"
    install = home / ".agentstack"
    link = home / ".gemini/config/skills/delegate"
    target = install / "skills/delegate"
    link.parent.mkdir(parents=True)
    install.mkdir()
    link.symlink_to(target)
    row = _expected_record(link, target) if verified else {"path": str(link), "target": str(target)}
    (install / "install-state.json").write_text(json.dumps({"skill_links": [row]}))
    _install(home)
    assert link.is_symlink() is not verified
    assert (link / "SKILL.md").is_file()


@pytest.mark.parametrize("kind", ["original", "file", "link"])
def test_old_uninstaller_excludes_copies_from_generic_unlink(tmp_path, kind):
    home = tmp_path / "home"
    _, install = _install(home)
    manifest = _manifest(install)
    path = home / ".gemini/config/skills/delegate"
    if kind != "original":
        shutil.rmtree(path)
        if kind == "file":
            path.write_text("personal")
        else:
            path.symlink_to(tmp_path / "personal")
    # Simulate the old reader, which recognizes neither copies nor their receipts.
    manifest.pop("skill_copies")
    shutil.rmtree(install / "runtime/bundled-skill-links")
    assert str(path) not in manifest["owned_files"]
    assert str(path) in manifest["protected_skill_paths"]
    (install / "install-state.json").write_text(json.dumps(manifest))
    _uninstall(home, install)
    assert path.is_symlink() if kind == "link" else path.exists()


@pytest.mark.parametrize("failure", ["fsync", "receipt"])
def test_failed_copy_update_is_retryable(tmp_path, monkeypatch, failure):
    home = tmp_path / "home"
    _, install = _install(home)
    path = home / ".gemini/config/skills/delegate"
    source = install / "skills/delegate"
    old = (path / "SKILL.md").read_bytes()
    (source / "SKILL.md").write_text("updated")
    update = runpy.run_path(str(ROOT / "bin/lib/bundled_skill_links.py"))["install_copy"]

    def fail(*args, **kwargs):
        raise OSError(errno.ENOSPC, "simulated failure")

    with monkeypatch.context() as patch:
        if failure == "receipt":
            patch.setitem(update.__globals__, "_write_receipt", fail)
        else:
            patch.setattr(os, failure, fail)
        with pytest.raises(OSError):
            update(install, path, source)
    assert (path / "SKILL.md").read_bytes() == old
    assert not list(path.parent.glob(".orrery-skill-*"))
    update(install, path, source)
    assert (path / "SKILL.md").read_text() == "updated"


def test_new_notes_during_removal_fail_update_without_claiming_untouched(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    _, install = _install(home)
    path = home / ".gemini/config/skills/delegate"
    update = runpy.run_path(str(ROOT / "bin/lib/bundled_skill_links.py"))["install_copy"]
    rmdir = os.rmdir

    def add_notes(name, *, dir_fd=None):
        if name == path.name:
            (path / "notes").write_text("personal")
        rmdir(name, dir_fd=dir_fd)

    monkeypatch.setattr(os, "rmdir", add_notes)
    with pytest.raises(OSError, match="changed during update"):
        update(install, path, install / "skills/delegate")
    assert "leaving it untouched" not in capsys.readouterr().err
    assert (path / "notes").read_text() == "personal"


def test_remove_copy_without_hashlib_file_digest(tmp_path, monkeypatch):
    _, install = _install(tmp_path / "home")
    record = _manifest(install)["skill_copies"][0]
    monkeypatch.delattr(hashlib, "file_digest", raising=False)
    check = runpy.run_path(str(ROOT / "bin/lib/bundled_skill_links.py"))["check"]
    assert check(install, record, remove=True) == "owned"
    assert not pathlib.Path(record["path"]).exists()


def test_copy_in_place_edit_during_isolation_is_restored(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _, install = _install(home)
    record = _manifest(install)["skill_copies"][0]
    skill = pathlib.Path(record["path"]) / "SKILL.md"
    rename = os.rename

    def edit_then_rename(*args, **kwargs):
        skill.write_text("personal")
        rename(*args, **kwargs)

    check = runpy.run_path(str(ROOT / "bin/lib/bundled_skill_links.py"))["check"]
    monkeypatch.setattr(os, "rename", edit_then_rename)
    assert check(install, record, remove=True) == "unverified"
    assert skill.read_text() == "personal"


def test_extra_file_preserved_in_dry_run_and_uninstall(tmp_path):
    home = tmp_path / "home"
    _, install = _install(home)
    path = home / ".gemini/config/skills/delegate"
    (path / "notes").write_text("personal")
    for dry_run in (True, False):
        result = _uninstall(home, install, dry_run=dry_run)
        assert f"kept modified skill path: {path}" in result.stderr
        assert (path / "SKILL.md").is_file() and (path / "notes").read_text() == "personal"


def test_doctor_warns_on_linked_or_changed_antigravity_skill(tmp_path):
    home = tmp_path / "home"
    skills = tmp_path / "custom skills"
    _, install = _install(home, gemini_skills_dir=skills)
    doctor = (ROOT / "scripts/doctor.sh").read_text()
    function = re.search(r"^check_antigravity_skills\(\) \{\n.*?^\}", doctor, re.M | re.S)

    def check():
        return subprocess.check_output(
            ["bash", "-c", function.group() + "\ncheck_antigravity_skills"],
            env={"HOME": str(home), "INSTALL_DIR": str(install),
                 "MANIFEST": str(install / "install-state.json"), "PYTHON_BIN": sys.executable},
            text=True)

    assert check() == ""
    shutil.rmtree(skills / "delegate")
    (skills / "delegate").symlink_to(install / "skills/delegate")
    (skills / "log/SKILL.md").write_text("personal")
    assert check().count("WARN Antigravity") == 2
    (skills / "sticker/SKILL.md").unlink()
    assert str(skills / "sticker/SKILL.md") in check()
    # Interrupted update: the old link remains, or SKILL.md was isolated.
    shutil.rmtree(skills / "log")
    (skills / "log").mkdir()
    for name in ("delegate", "log"):
        assert str(skills / name / "SKILL.md") in check()
    stage = skills / "log/.orrery-skill-interrupted"
    stage.mkdir()
    (stage / "SKILL.md").write_text("previous")
    assert str(skills / "log/SKILL.md") in check()


def test_uninstall_keeps_track_of_links_after_discovery_directories_change(tmp_path):
    home = tmp_path / "home"
    codex_home = tmp_path / "custom codex"
    gemini_skills_dir = tmp_path / "custom gemini skills"
    _, install_dir = _install(home, codex_home=codex_home, gemini_skills_dir=gemini_skills_dir)
    assert not (home / ".codex/skills").exists()
    assert not (home / ".gemini/config/skills").exists()
    first_paths = {pathlib.Path(row["path"]) for row in _manifest(install_dir)["skill_links"]}
    replaced = gemini_skills_dir / "log"
    shutil.rmtree(replaced)
    replaced.symlink_to(tmp_path / "personal log")

    _install(home)
    updated = _manifest(install_dir)
    expected = first_paths | {home / ".codex/skills" / name for name in BUNDLED_SKILLS}
    copies = {directory / name for directory in (gemini_skills_dir, home / ".gemini/config/skills")
              for name in BUNDLED_SKILLS} - {replaced}
    assert {pathlib.Path(row["path"]) for row in updated["skill_copies"]} == copies
    paths = [pathlib.Path(row["path"]) for row in updated["skill_links"]]
    assert set(paths) == expected and len(paths) == len(expected)
    assert {str(path) for path in paths} <= set(updated["owned_files"])
    dry_run = _uninstall(home, install_dir, dry_run=True)
    for path in expected:
        assert f"DRY-RUN would remove owned skill link: {path}" in dry_run.stdout
        assert path.is_symlink()
    _uninstall(home, install_dir)
    assert all(not path.is_symlink() for path in expected)
    assert all(not path.exists() for path in copies)
    assert replaced.is_symlink() and replaced.readlink() == tmp_path / "personal log"


@pytest.mark.parametrize("reinstall", ["none", "default", "override"])
@pytest.mark.parametrize("legacy", [False, True])
def test_replaced_discovery_directory_never_adopts_same_target_links(tmp_path, reinstall, legacy):
    home = tmp_path / "home"
    discovery = tmp_path / "skills override"
    _, install_dir = _install(home, gemini_skills_dir=discovery)
    if legacy:
        _use_legacy_skill_records(install_dir)
    discovery.rename(tmp_path / "original skills")
    personal = tmp_path / "personal skills"
    personal.mkdir()
    user_link = personal / "delegate"
    user_link.symlink_to(install_dir / "skills/delegate")
    discovery.symlink_to(personal, target_is_directory=True)

    if reinstall != "none":
        _install(home, gemini_skills_dir=discovery if reinstall == "override" else None)
        assert str(discovery / "delegate") not in {row["path"] for row in _manifest(install_dir)["skill_links"]}
    _uninstall(home, install_dir)
    assert user_link.is_symlink()
    assert discovery.is_symlink()
    assert (home / ".claude/skills/delegate").is_symlink() is legacy


@pytest.mark.parametrize("reinstall", [False, True])
def test_legacy_record_does_not_own_same_target_in_replaced_regular_directory(tmp_path, reinstall):
    home = tmp_path / "home"
    discovery = tmp_path / "skills override"
    _, install_dir = _install(home, gemini_skills_dir=discovery)
    _use_legacy_skill_records(install_dir)
    discovery.rename(tmp_path / "previous skills")
    discovery.mkdir()
    link = discovery / "delegate"
    target = install_dir / "skills/delegate"
    link.symlink_to(target)
    if reinstall:
        _install(home, gemini_skills_dir=discovery)
        manifest = _manifest(install_dir)
        assert str(link) not in manifest["owned_files"]
        assert str(link) not in {row["path"] for row in manifest["skill_links"]}
    _uninstall(home, install_dir)
    assert link.readlink() == target


@pytest.mark.parametrize("replacement", ["file", "directory"])
def test_legacy_skill_payload_path_remains_protected_across_reinstalls(tmp_path, replacement):
    home = tmp_path / "home"
    discovery = home / ".agentstack/bin/custom-skills"
    _, install_dir = _install(home, gemini_skills_dir=discovery)
    _use_legacy_skill_records(install_dir)
    link = discovery / "delegate"
    shutil.rmtree(link)
    user_file = link
    if replacement == "directory":
        link.mkdir()
        user_file = link / "SKILL.md"
    user_file.write_text("preserve this skill")

    for _ in range(2):
        _install(home)
        manifest = _manifest(install_dir)
        assert str(link) in manifest["protected_skill_paths"]
        assert str(user_file) not in manifest["owned_files"]
        assert str(link) not in {row["path"] for row in manifest["skill_links"]}
    # A stale generic file row must not override the dedicated exclusion.
    manifest["owned_files"].append(str(user_file))
    (install_dir / "install-state.json").write_text(json.dumps(manifest))
    _uninstall(home, install_dir)
    assert user_file.read_text() == "preserve this skill"
    assert not (home / ".gemini/config/skills/delegate").is_symlink()


def test_reinstall_protects_physical_skill_path_after_discovery_alias_is_removed(tmp_path):
    home = tmp_path / "home"
    discovery = home / ".agentstack/bin/custom skills"
    discovery.mkdir(parents=True)
    alias = home / "skills alias"
    alias.symlink_to(discovery, target_is_directory=True)
    _, install_dir = _install(home, gemini_skills_dir=alias)
    skill = discovery / "delegate"
    [record] = [row for row in _manifest(install_dir)["skill_copies"]
                if row["path"] == str(alias / "delegate")]
    assert record["resolved_path"] == str(discovery.resolve() / skill.name)
    (skill / "SKILL.md").unlink()
    user_file = skill / "SKILL.md"
    user_file.write_text("personal skill")
    alias.unlink()

    for _ in range(2):
        _install(home)
        manifest = _manifest(install_dir)
        assert str(skill) in manifest["protected_skill_paths"]
        assert str(user_file) not in manifest["owned_files"]
    _uninstall(home, install_dir)
    assert user_file.read_text() == "personal skill"
    assert not (home / ".gemini/config/skills/delegate").is_symlink()


@pytest.mark.parametrize("when", ["before-publication", "after-publication"])
def test_create_does_not_register_concurrent_same_target_link(tmp_path, monkeypatch, when):
    home = tmp_path / "home"
    _, install_dir = _install(home)
    discovery = install_dir / "bin/custom-skills"
    discovery.mkdir(parents=True)
    link = discovery / "delegate"
    target = install_dir / "skills/delegate"
    competing = tmp_path / "competing skill"
    competing.symlink_to(target)
    competing_inode = competing.lstat().st_ino
    original_link = os.link

    def publish_with_replacement(src, dst, *, src_dir_fd, dst_dir_fd, follow_symlinks):
        assert stat.S_IMODE(os.fstat(src_dir_fd).st_mode) == 0o700
        assert stat.S_ISLNK(os.stat(src, dir_fd=src_dir_fd, follow_symlinks=False).st_mode)
        assert follow_symlinks is False
        if when == "before-publication":
            competing.replace(link)
        original_link(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd, follow_symlinks=False)
        if when == "after-publication":
            competing.replace(link)

    helper = runpy.run_path(str(ROOT / "bin/lib/bundled_skill_links.py"))
    with monkeypatch.context() as patch:
        patch.setattr(os, "link", publish_with_replacement)
        assert helper["create"](install_dir, link, target) is False
    assert str(link) not in {row["path"] for row in helper["records"](install_dir, [])}
    assert not list(discovery.glob(".orrery-skill-*"))

    _install(home, gemini_skills_dir=discovery)
    manifest = _manifest(install_dir)
    assert str(link) in manifest["protected_skill_paths"]
    assert str(link) not in manifest["owned_files"]
    _uninstall(home, install_dir)
    assert link.readlink() == target
    assert link.lstat().st_ino == competing_inode


def test_create_leaves_no_receipt_when_safe_publication_is_unsupported(tmp_path, monkeypatch):
    install_dir = tmp_path / "install"
    target = install_dir / "skills/delegate"
    target.mkdir(parents=True)
    link = tmp_path / "delegate"

    def unsupported(*args, **kwargs):
        raise OSError(errno.ENOTSUP, "hard links unsupported")

    helper = runpy.run_path(str(ROOT / "bin/lib/bundled_skill_links.py"))
    with monkeypatch.context() as patch:
        patch.setattr(os, "link", unsupported)
        assert helper["create"](install_dir, link, target) is False
    assert not link.is_symlink()
    assert not list(tmp_path.glob(".orrery-skill-*"))
    assert not list(helper["records"](install_dir, []))


def test_uninstall_keeps_regular_file_replaced_after_readlink(tmp_path, monkeypatch):
    _, install_dir = _install(tmp_path / "home")
    record = _manifest(install_dir)["skill_links"][0]
    link = pathlib.Path(record["path"])
    replacement = tmp_path / "replacement"
    replacement.write_text("keep this file")
    original_readlink = os.readlink

    def readlink_then_replace(name, *, dir_fd=None):
        raw = original_readlink(name, dir_fd=dir_fd)
        if dir_fd is not None and name == link.name:
            replacement.replace(link)
        return raw

    check = runpy.run_path(str(ROOT / "bin/lib/bundled_skill_links.py"))["check"]
    with monkeypatch.context() as patch:
        patch.setattr(os, "readlink", readlink_then_replace)
        assert check(install_dir, record, remove=True) == "unverified"
    assert link.read_text() == "keep this file"
    assert not list(link.parent.glob(".orrery-skill-*"))


@pytest.mark.parametrize("occupied", [False, True])
def test_uninstall_preserves_file_captured_after_inode_verification(tmp_path, monkeypatch, capsys, occupied):
    _, install_dir = _install(tmp_path / "home")
    record = _manifest(install_dir)["skill_links"][0]
    link = pathlib.Path(record["path"])
    replacement = tmp_path / "replacement"
    replacement.write_text("first replacement")
    original_inode = replacement.stat().st_ino
    original_rename = os.rename

    def rename_replacement(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
        assert src == link.name and src_dir_fd is not None and dst_dir_fd is not None
        replacement.replace(link)
        original_rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
        if occupied:
            link.write_text("second replacement")

    check = runpy.run_path(str(ROOT / "bin/lib/bundled_skill_links.py"))["check"]
    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", rename_replacement)
        assert check(install_dir, record, remove=True) == "unverified"
    if occupied:
        assert link.read_text() == "second replacement"
        [retained] = link.parent.glob(f".orrery-skill-*/{link.name}")
        assert f"kept staged skill item: {retained}" in capsys.readouterr().err
    else:
        retained = link
        assert not list(link.parent.glob(".orrery-skill-*"))
    assert retained.read_text() == "first replacement"
    assert retained.stat().st_ino == original_inode


@pytest.mark.parametrize("reinstall", [False, True])
def test_self_referential_old_link_survives_uninstall(tmp_path, reinstall):
    home = tmp_path / "home"
    old_dir = tmp_path / "skills override"
    _, install_dir = _install(home, gemini_skills_dir=old_dir)
    old_link = old_dir / "delegate"
    shutil.rmtree(old_link)
    old_link.symlink_to(old_link.name)
    if reinstall:
        _install(home)
        paths = {row["path"] for row in _manifest(install_dir)["skill_copies"]}
        assert str(old_link) not in paths
        assert str(home / ".gemini/config/skills/delegate") in paths
    _uninstall(home, install_dir)
    assert old_link.readlink() == pathlib.Path(old_link.name)
    assert not (old_dir / "log").exists()


@pytest.mark.parametrize("error", [RuntimeError, OSError])
def test_unresolvable_recorded_link_is_kept(tmp_path, monkeypatch, error):
    home = tmp_path / "home"
    _, install_dir = _install(home)
    record = _manifest(install_dir)["skill_links"][0]
    link = pathlib.Path(record["path"])
    link.unlink()
    link.symlink_to(link.name)
    physical_link = link.parent.resolve() / link.name
    resolve = pathlib.Path.resolve

    def resolve_with_loop(path, *args, **kwargs):
        if path == physical_link:
            raise error("Symlink loop")
        return resolve(path, *args, **kwargs)

    check = runpy.run_path(str(ROOT / "bin/lib/bundled_skill_links.py"))["check"]
    with monkeypatch.context() as patch:
        patch.setattr(pathlib.Path, "resolve", resolve_with_loop)
        assert check(install_dir, record, remove=True) == "retargeted"
    assert link.readlink() == pathlib.Path(link.name)


def test_same_target_replacement_in_original_directory_survives_uninstall(tmp_path):
    home = tmp_path / "home"
    _, install_dir = _install(home)
    link = home / ".codex/skills/delegate"
    original = link.with_name("original")
    link.rename(original)
    link.symlink_to(original.readlink())
    _install(home)
    _uninstall(home, install_dir)
    assert link.is_symlink() and original.is_symlink()
    assert not (link.parent / "log").is_symlink()


def test_uninstall_removes_only_recorded_native_skill_links(tmp_path):
    home = tmp_path / "home"
    _, install_dir = _install(home)
    ensure_native = runpy.run_path(str(ROOT / "bin/lib/bundled_skill_links.py"))["ensure_native"]
    dsh = install_dir / "runtime/native/dsh/child"
    hermes = install_dir / "harnesses/hermes/profiles/children/project/child"
    for profile in (dsh, hermes):
        for name in ("delegate", "log"):
            ensure_native(install_dir, profile / "skills" / name, install_dir / "skills" / name)
        (profile / "memory.md").write_text("profile data")
        (profile / "skills/personal").mkdir()
    older_home = install_dir / "runtime/native/dsh/old-child/skills"
    older_home.mkdir(parents=True)
    preexisting = older_home / "delegate"
    preexisting.symlink_to(install_dir / "skills/delegate")
    ensure_native(install_dir, preexisting, install_dir / "skills/delegate")
    loop = dsh / "skills/log"
    loop.unlink()
    loop.symlink_to(loop.name)

    dry_run = _uninstall(home, install_dir, dry_run=True)
    owned = [dsh / "skills/delegate", hermes / "skills/delegate", hermes / "skills/log"]
    for link in owned:
        assert f"DRY-RUN would remove owned skill link: {link}" in dry_run.stdout
        assert link.is_symlink()
    _uninstall(home, install_dir)
    assert all(not link.is_symlink() for link in owned)
    assert preexisting.is_symlink() and loop.is_symlink()
    for profile in (dsh, hermes):
        assert (profile / "memory.md").read_text() == "profile data"
        assert (profile / "skills/personal").is_dir()


@pytest.mark.parametrize("kind", ["directory", "file", "symlink", "dangling-symlink"])
def test_user_antigravity_skill_is_preserved_and_not_owned(tmp_path, kind):
    home = tmp_path / "home"
    user_skill = home / ".gemini/config/skills/log"
    user_skill.parent.mkdir(parents=True)
    if kind == "directory":
        user_skill.mkdir()
        (user_skill / "SKILL.md").write_text("user skill")
    elif kind == "file":
        user_skill.write_text("user skill")
    else:
        target = home / "user-skills"
        if kind == "symlink":
            target.mkdir()
        user_skill.symlink_to(target)
    result, install_dir = _install(home)
    assert "Antigravity skill 'log' already exists; leaving it untouched" in result.stderr
    assert (home / ".gemini/config/skills/delegate/SKILL.md").is_file()
    manifest = _manifest(install_dir)
    assert str(user_skill) not in manifest["owned_files"]
    assert all(record["path"] != str(user_skill) for record in manifest["skill_links"])
    _uninstall(home, install_dir)
    if "symlink" in kind:
        assert user_skill.is_symlink() and os.readlink(user_skill) == str(home / "user-skills")
    else:
        assert (user_skill / "SKILL.md" if kind == "directory" else user_skill).read_text() == "user skill"


@pytest.mark.parametrize("tier,dry_run", [("tier0", False), ("tier1", True)])
def test_dashboard_only_and_dry_run_do_not_create_skill_links(tmp_path, tier, dry_run):
    home = tmp_path / "home"
    _install(home, tier=tier, dry_run=dry_run)
    assert not (home / ".codex/skills").exists()
    assert not (home / ".claude/skills").exists()
    assert not (home / ".gemini/config/skills").exists()


def test_default_skill_links_match_manifest_sample(tmp_path):
    home = tmp_path / "home"
    _, install_dir = _install(home)
    sample = json.loads((ROOT / "scripts/install-state.sample.json").read_text())
    sample_home = pathlib.Path(sample["install_dir"]).parent
    normalized = [{key: value.replace(str(home), str(sample_home))
                        if isinstance(value, str) else [0] * len(value)
                   for key, value in record.items()}
                  for record in _manifest(install_dir)["skill_links"]]
    assert normalized == sample["skill_links"]
