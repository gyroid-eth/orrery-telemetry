"""No live profiles, daemon or installer required."""
from pathlib import Path
import os
import runpy
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
HEADER = '---\nname: delegate\ndescription: My delegation skill\n---\n'
COMMAND = 'PARENT_AGENT="$AGENT_NAME" bash ~/.agentstack/hooks/spawn_child.sh \\\n  --pre-registered "$name" --embed-task --task-file task.md\n'
OLD = HEADER + '\n```bash\n' + COMMAND + '```\n'


@pytest.fixture
def cli(tmp_path):
    install = tmp_path / 'custom install'
    tool = install / 'bin/agentstack-delegate-skill'
    tool.parent.mkdir(parents=True)
    shutil.copy2(ROOT / 'bin' / tool.name, tool)
    (tool.parent / 'lib').mkdir()
    shutil.copy2(ROOT / 'bin/lib/bundled_skill_links.py', tool.parent / 'lib')
    shutil.copytree(ROOT / 'skills', install / 'skills')

    def run(*args, **settings):
        return subprocess.run([sys.executable, str(tool), *args], input='', text=True,
                              capture_output=True, env={'HOME': str(tmp_path), **settings})
    run.install = install
    run.product = install / 'skills/delegate/SKILL.md'
    run.entry = tmp_path / '.claude/skills/delegate/SKILL.md'
    return run


def put(path, text=OLD):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_no_entry_and_product_links_are_silent(cli):
    path = cli.entry
    for linked in (False, True):
        if linked:
            path.parent.parent.mkdir(parents=True)
            path.parent.symlink_to(cli.product.parent)
        for args in [('audit',), ('check', path)]:
            result = cli(*args)
            assert (result.returncode, result.stdout, result.stderr) == (0, '', '')
    assert cli('migrate', path, '--yes').returncode == 0
    assert path.parent.is_symlink()


@pytest.mark.parametrize('key,relative', [
    ('CLAUDE_CONFIG_DIR', 'skills/delegate'),
    ('CODEX_HOME', 'skills/delegate'),
    ('AGENTSTACK_GEMINI_SKILLS_DIR', 'delegate'),
    ('DSH_AGENTS_HOME', 'skills/other'),
    ('HERMES_HOME', 'skills/delegate'),
])
def test_audit_advises_but_only_selected_entry_stops(cli, tmp_path, key, relative):
    home = tmp_path / 'alt'
    file = put(home / relative / 'SKILL.md')
    audit = cli('audit', **{key: str(home)})
    assert audit.returncode == 0 and str(file) in audit.stderr
    assert cli('check', cli.product, **{key: str(home)}).returncode == 0
    stopped = cli('check', file)
    assert stopped.returncode == 3 and 'migrate' in stopped.stderr
    assert file.read_text() == OLD


@pytest.mark.parametrize('text', [
    HEADER + '# Never use bash ~/.agentstack/hooks/spawn_child.sh --embed-task',
    HEADER + 'Do not use this obsolete command:\n```bash\n' + COMMAND + '```\n',
    HEADER + 'Read the product at ~/.agentstack/skills/delegate/SKILL.md\n' + COMMAND,
    HEADER + 'POST /api/spawn\n' + COMMAND,
    HEADER + 'Personal notes', COMMAND, OLD.replace('name: delegate', 'name: other'),
])
def test_uncertainty_and_forwarders_do_not_stop_delegation(cli, text):
    put(cli.entry, text)
    assert cli('check', cli.entry).returncode == 0
    cli.entry.write_bytes(b'\xff')
    assert cli('check', cli.entry).returncode == 0


def test_consent_external_update_and_restore(cli):
    path = put(cli.entry)
    put(path.parent / 'notes', 'keep me')
    preview = cli('migrate', path)
    assert preview.returncode and 'product entry' in preview.stdout
    assert path.read_text() == OLD
    assert not list(path.parents[2].glob('.orrery*'))
    original = cli.product.read_bytes()
    assert cli('migrate', path, '--yes').returncode == 0
    assert not path.parent.is_symlink() and str(cli.product) in path.read_text()
    assert cli('check', path).returncode == 0
    path.write_text(HEADER + 'externally synced')
    assert cli('audit').stderr == ''
    assert cli('migrate', path, '--yes').returncode != 0
    assert cli('restore', path).returncode != 0
    assert 'externally synced' in path.read_text()
    assert cli('restore', path, '--yes').returncode == 0
    assert path.read_text() == OLD and (path.parent / 'notes').read_text() == 'keep me'
    assert cli.product.read_bytes() == original
    saved, = path.parents[2].glob('.orrery-delegate-backups/*/restored-*/archive/replaced/SKILL.md')
    assert 'externally synced' in saved.read_text()


def test_link_moves_without_changing_its_target(cli):
    path = cli.entry
    source = put(path.parents[2] / 'source/SKILL.md')
    path.parent.parent.mkdir()
    path.parent.symlink_to('../source')
    assert cli('migrate', path, '--yes').returncode == 0
    assert source.read_text() == OLD
    assert cli('restore', path, '--yes').returncode == 0
    assert os.readlink(path.parent) == '../source' and path.samefile(source)


def test_supplement_is_opt_in_and_does_not_replace_synced_files(cli):
    source = put(cli.entry, HEADER + 'Custom conventions')
    pointer = cli.install / 'delegate-supplement.path'
    assert cli('supplement', source).returncode and not pointer.exists()
    assert cli('supplement', source, '--yes').returncode == 0
    assert Path(pointer.read_text().strip()).samefile(source)
    source.write_text(HEADER + 'Updated by sync')
    assert cli('audit').stderr == ''
    assert source.read_text().endswith('Updated by sync')
    assert cli('clear', '--yes').returncode == 0
    assert not pointer.exists() and source.exists()
    assert cli('supplement', put(source), '--yes').returncode and not pointer.exists()


@pytest.mark.parametrize('provider', ['claude', 'codex', 'harness', 'gemini'])
def test_managed_delegation_uses_product_first(provider):
    lib = runpy.run_path(str(ROOT / 'bin/lib/instruction_blocks.py'))
    source = 'claude/CLAUDE.md' if provider == 'claude' else 'codex/AGENTS.md'
    output = lib['render'](provider, (ROOT / source).read_bytes(), '/custom', '/project')
    assert b'/custom/skills/delegate/SKILL.md' in output
    assert b'/custom/bin/agentstack-delegate-skill' in output
    assert b'Only exit 3 stops delegation' in output


def test_migration_wont_move_the_selected_supplement(cli):
    source = put(cli.entry, HEADER + 'Local notes')
    assert cli('supplement', source, '--yes').returncode == 0
    result = cli('migrate', source, '--yes')
    assert result.returncode and 'supplement would move' in result.stderr
    assert source.read_text() == HEADER + 'Local notes'


def test_sync_reintroducing_old_steps_only_affects_that_entry(cli):
    source = put(cli.entry)
    assert cli('migrate', source, '--yes').returncode == 0
    source.write_text(OLD)
    assert cli('check', source).returncode == 3
    assert cli('check', cli.product).returncode == 0
    assert cli('audit').returncode == 0
    assert source.read_text() == OLD
    assert cli('restore', source, '--yes').returncode == 0


def test_installer_payload_includes_a_working_command(tmp_path):
    from test_gemini_core_install_boundary import _run_install_payload

    install = tmp_path / 'installed'
    result = _run_install_payload(install)
    assert result.returncode == 0, result.stderr
    tool = install / 'bin/agentstack-delegate-skill'
    assert os.access(tool, os.X_OK)
    old = put(tmp_path / 'skills/delegate/SKILL.md')
    result = subprocess.run([sys.executable, tool, 'check', old], capture_output=True, text=True)
    assert result.returncode == 3 and str(install / 'skills/delegate/SKILL.md') in result.stderr


def test_native_profiles_accept_only_the_exact_migrated_entry(cli):
    ensure = runpy.run_path(str(ROOT / 'bin/lib/bundled_skill_links.py'))['ensure_native']
    file = put(cli.entry)
    args = (cli.install, file.parent, cli.product.parent)
    with pytest.raises(ValueError, match='owned_link_conflict'):
        ensure(*args)
    assert cli('migrate', file, '--yes').returncode == 0
    ensure(*args)
    assert not file.parent.is_symlink()
    file.write_text(OLD)
    with pytest.raises(ValueError, match='owned_link_conflict'):
        ensure(*args)


@pytest.mark.parametrize('collision', ['file', 'directory'])
def test_restore_preserves_concurrent_writer_and_both_backups(cli, monkeypatch, collision):
    path = cli.entry
    source = put(path.parents[2] / 'source/SKILL.md')
    path.parent.parent.mkdir()
    if collision == 'file':
        path.parent.symlink_to('../source')
    else:
        put(path)
    assert cli('migrate', path, '--yes').returncode == 0
    migrated = path.read_bytes()
    module = runpy.run_path(str(cli.install / 'bin/agentstack-delegate-skill'))
    move = module['move_exclusive']

    def race(src, dst):
        if src.name == 'original':
            if collision == 'file':
                dst.write_text('new writer')
            else:
                dst.mkdir()
        move(src, dst)

    monkeypatch.setitem(module['migrate'].__globals__, 'move_exclusive', race)
    with pytest.raises(ValueError, match='original.*replaced'):
        module['migrate'](path, True, True)
    backup = path.parents[2] / '.orrery-delegate-backups/skills/delegate'
    assert (backup / 'replaced/SKILL.md').read_bytes() == migrated
    if collision == 'file':
        assert path.parent.read_text() == 'new writer'
        assert os.readlink(backup / 'original') == '../source'
        assert source.read_text() == OLD
    else:
        assert list(path.parent.iterdir()) == []
        assert (backup / 'original/SKILL.md').read_text() == OLD


def test_missing_relative_target_keeps_working_entry(cli):
    path = cli.entry
    source = put(path.parents[2] / 'source/SKILL.md')
    path.parent.parent.mkdir()
    path.parent.symlink_to('../source')
    assert cli('migrate', path, '--yes').returncode == 0
    migrated = path.read_bytes()
    moved = source.parent.rename(source.parent.with_name('moved'))
    result = cli('restore', path, '--yes')
    assert result.returncode and 'missing link target' in result.stderr
    assert 'Restored' not in result.stdout and path.read_bytes() == migrated
    moved.rename(source.parent)
    assert cli('restore', path, '--yes').returncode == 0
    assert path.samefile(source)


@pytest.mark.parametrize('example', [
    '次は実行しないでください。\n```bash\n' + COMMAND + '```',
    'bash ./vendor/hooks/spawn_child.sh --task-file plan.md',
    'bash ~/.agentstack/hooks/spawn_child.sh # --task-file plan.md',
    'bash ~/.agentstack/hooks/spawn_child.sh --help',
])
def test_ambiguous_commands_do_not_stop_delegation(cli, example):
    assert cli('check', put(cli.entry, HEADER + example)).returncode == 0


def test_explicit_instead_of_api_is_not_a_forwarder(cli):
    put(cli.entry, HEADER + 'Run this command instead of /api/spawn:\n' + COMMAND)
    assert cli('check', cli.entry).returncode == 3


def test_audit_skips_unexpandable_roots_and_checks_others(cli, tmp_path):
    missing = '~orrery-user-that-does-not-exist/config'
    settings = {key: missing for key in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'DSH_AGENTS_HOME',
                                         'DSH_HOME', 'HERMES_HOME')}
    result = cli('audit', **settings)
    assert (result.returncode, result.stdout, result.stderr) == (0, '', '')
    file = put(tmp_path / '.gemini/config/skills/delegate/SKILL.md')
    result = cli('audit', **settings)
    assert result.returncode == 0 and str(file) in result.stderr and missing not in result.stderr
