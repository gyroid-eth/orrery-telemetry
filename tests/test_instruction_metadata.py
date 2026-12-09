"""Real metadata and cooperative alias races, confined to the fixture HOME."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import subprocess
import sys

import pytest
from test_instruction_blocks import env, engine, apply, legacy, m


def simulate_wsl_mount(monkeypatch, tmp_path, mount, filesystem, options):
    test_mountinfo = tmp_path / 'mountinfo'
    st = mount.stat()
    device = f'{os.major(st.st_dev)}:{os.minor(st.st_dev)}'
    mountpoint = str(mount).replace(' ', r'\040')
    test_mountinfo.write_text(f'17 1 {device} / {mountpoint} rw,noatime - {filesystem} C: {options}\n')
    monkeypatch.setattr(m, 'MOUNTINFO', test_mountinfo)
    monkeypatch.setattr(m, '_running_in_wsl', lambda: True)
    return test_mountinfo


@pytest.mark.parametrize(('filesystem', 'options', 'mode'), [
    ('drvfs', 'rw,uid=1000,gid=1000', 0o777),
    ('9p', 'rw,aname=drvfs;path=C:;uid=1000;gid=1000,trans=fd', 0o777),
    ('9p', 'rw,aname=drvfs;path=C:;metadata,trans=fd', 0o644),
])
def test_drvfs_instruction_migration_keeps_the_original_inode_and_backup(
        env, monkeypatch, tmp_path, filesystem, options, mode):
    mount = tmp_path.resolve() / 'Windows ドライブ'
    work = mount / 'Obsidian vault'
    work.mkdir(parents=True)
    simulate_wsl_mount(monkeypatch, tmp_path, mount, filesystem, options)
    monkeypatch.chdir(work)
    e = engine(env)
    source = work / 'CLAUDE.md'
    before = legacy(e, source)
    source.chmod(mode)
    inode = source.stat().st_ino

    assert next(f for f in e.detect() if f['source_path'] == str(source))['kind'] == 'legacy'
    result = apply(e)
    record, = result['sources_progress']
    assert result['stage'] == record['stage'] == 'complete'
    assert source.stat().st_ino == inode
    assert source.read_bytes() == b'\xef\xbb\xbfMy notes\r\n\r\n\r\nLast line'
    assert Path(record['backup']).read_bytes() == before
    assert not [f for f in e.detect() if f['source_path'] == str(source)]


@pytest.mark.parametrize(('filesystem', 'options', 'mode', 'is_wsl'), [
    ('ext4', 'rw', 0o777, True),
    ('9p', 'rw,aname=other', 0o777, True),
    ('9p', 'rw,aname=other;aname=drvfs', 0o777, True),
    ('9p', 'rw,aname=drvfs;path=C:;metadata', 0o777, True),
    ('9p', 'rw,aname=drvfs;path=C:', 0o664, True),
    ('drvfs', 'rw', 0o777, False),
])
def test_writable_instruction_refusal_needs_proven_synthetic_drvfs_bits(
        monkeypatch, tmp_path, filesystem, options, mode, is_wsl):
    mount = tmp_path.resolve()
    source = mount / 'CLAUDE.md'
    source.write_bytes(b'ordinary instructions')
    source.chmod(mode)
    simulate_wsl_mount(monkeypatch, tmp_path, mount, filesystem, options)
    monkeypatch.setattr(m, '_running_in_wsl', lambda: is_wsl)
    with pytest.raises(m.Refused, match='INSTRUCTION_PATH_UNSAFE'):
        m.snapshot(source)


def test_drvfs_does_not_exempt_files_under_a_linux_submount_or_a_different_owner(monkeypatch, tmp_path):
    mount = tmp_path.resolve()
    submount = mount / 'linux'
    submount.mkdir()
    source = mount / 'CLAUDE.md'
    source.write_bytes(b'ordinary instructions')
    source.chmod(0o777)
    nested = submount / source.name
    nested.write_bytes(source.read_bytes())
    nested.chmod(0o777)
    mountinfo = simulate_wsl_mount(monkeypatch, tmp_path, mount, 'drvfs', 'rw')
    mountpoint = str(submount).replace(' ', r'\040')
    with mountinfo.open('a') as additions:
        additions.write(f'18 17 99:99 / {mountpoint} rw - ext4 /dev/sda rw\n')
    assert m.snapshot(source)[1] == b'ordinary instructions'
    with pytest.raises(m.Refused, match='INSTRUCTION_PATH_UNSAFE'):
        m.snapshot(nested)
    uid = os.getuid()
    monkeypatch.setattr(m.os, 'getuid', lambda: uid + 1)
    with pytest.raises(m.Refused, match='INSTRUCTION_PATH_UNSAFE'):
        m.snapshot(source)


def test_drvfs_readback_mismatch_restores_the_backup_to_the_same_file(env, monkeypatch, tmp_path):
    mount = tmp_path.resolve() / 'Windows ドライブ'
    mount.mkdir()
    simulate_wsl_mount(monkeypatch, tmp_path, mount, '9p', 'rw,aname=drvfs;path=C:')
    monkeypatch.chdir(mount)
    e = engine(env)
    source = mount / 'CLAUDE.md'
    before = legacy(e, source)
    source.chmod(0o777)
    inode = source.stat().st_ino
    fsync = os.fsync
    corrupted = False

    def corrupt_once(fd):
        nonlocal corrupted
        if not corrupted and os.fstat(fd).st_ino == inode:
            corrupted = True
            os.pwrite(fd, b'corrupt', 0)
        fsync(fd)

    monkeypatch.setattr(m.os, 'fsync', corrupt_once)
    with pytest.raises(OSError, match='written content did not match'):
        apply(e)
    assert corrupted
    assert source.stat().st_ino == inode and source.read_bytes() == before
    receipt = e.receipt()
    record, = receipt['sources_progress']
    assert Path(record['backup']).read_bytes() == before
    assert e.resume(receipt['plan_id'])['stage'] == 'complete'


def test_drvfs_refuses_to_write_before_a_backup_exists(monkeypatch, tmp_path):
    mount = tmp_path.resolve()
    simulate_wsl_mount(monkeypatch, tmp_path, mount, 'drvfs', 'rw')
    target = mount / 'CLAUDE.md'
    target.write_bytes(b'original instructions')
    target.chmod(0o777)
    entry, before = m.snapshot(target)
    entry['before_sha256'] = m.sha(before)
    with pytest.raises(m.Refused, match='INSTRUCTION_DRVFS_BACKUP_REQUIRED'):
        m.atomic(target, b'new instructions', entry=entry)
    assert target.read_bytes() == before


@pytest.mark.skipif(sys.platform!='darwin',reason='macOS ACL preservation')
def test_acl_survives_managed_block_replacement(env):
    e=engine(env);e.home.mkdir();e.target.write_text('outside\n')
    subprocess.run(['/bin/chmod','+a','everyone allow read',str(e.target)],check=True)
    before=m.acl(e.target)
    assert before
    apply(e)
    assert m.acl(e.target)==before
    e.uninstall()
    assert m.acl(e.target)==before and e.target.read_text()=='outside\n'


@pytest.mark.parametrize(("platform", "old", "actual", "accepted"), [
    ("darwin", {"user.note": "YQ=="}, {"user.note": "YQ==", "com.apple.provenance": "Yg=="}, True),
    ("linux", {"user.note": "YQ=="}, {"user.note": "YQ==", "com.apple.provenance": "Yg=="}, False),
    ("darwin", {"com.apple.provenance": "YQ=="}, {"com.apple.provenance": "Yg=="}, False),
    ("darwin", {"com.apple.provenance": "YQ=="}, {}, False),
    ("darwin", {"user.note": "YQ=="}, {"user.note": "Yg==", "com.apple.provenance": "Yg=="}, False),
    ("darwin", {"user.note": "YQ=="}, {"user.note": "YQ==", "user.extra": "Yg==", "com.apple.provenance": "Yg=="}, False),
    ("darwin", {"user.note": "YQ=="}, {"com.apple.provenance": "Yg=="}, False),
    ("linux", {"user.note": "YQ=="}, {"user.note": "YQ=="}, True),
])
def test_provenance_comparison_is_addition_only(monkeypatch, platform, old, actual, accepted):
    monkeypatch.setattr(m.sys, "platform", platform)
    assert m.attrs_match_recorded(m.sha(m.canonical(old)), actual) is accepted


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS synthetic provenance')
def test_new_file_provenance_does_not_block_legacy_user_instructions(env, monkeypatch):
    e = engine(env)
    e.home.mkdir()
    e.target.write_text('Personal notes before ORRERY\n')
    original_inode = e.target.stat().st_ino
    original_attrs = m.attrs
    if 'com.apple.provenance' not in original_attrs(e.target):
        pytest.skip('This macOS host does not synthesize provenance on new files')

    # Simulate an older real user file that predates automatic provenance.
    # New, atomically created files retain the macOS attribute.
    def attrs(path):
        result = original_attrs(path)
        if Path(path) == e.target and e.target.stat().st_ino == original_inode:
            return {key: value for key, value in result.items() if key != 'com.apple.provenance'}
        return result

    monkeypatch.setattr(m, 'attrs', attrs)
    assert apply(e)['stage'] == 'complete'
    assert e.target.read_text().startswith('Personal notes before ORRERY\n')
    assert 'com.apple.provenance' in original_attrs(e.target)
    assert e.receipt()['target_backup']


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS synthetic provenance')
def test_unrelated_new_xattr_still_refuses_atomic_instruction_update(env, monkeypatch):
    e = engine(env)
    e.home.mkdir()
    e.target.write_text('Keep this user text\n')
    before = e.target.read_bytes()
    original_attrs = m.attrs

    def attrs(path):
        found = original_attrs(path)
        if Path(path).name.startswith('.orrery-instructions-'):
            return {**found, 'com.example.unexpected': 'YQ=='}
        return found

    monkeypatch.setattr(m, 'attrs', attrs)
    with pytest.raises(m.Refused, match='INSTRUCTION_PATH_UNSAFE'):
        apply(e)
    assert e.target.read_bytes() == before


def test_symlink_aliases_share_resolved_target_mutex_and_compare_inputs(env):
    e=engine(env);e.home.mkdir();e.target.write_text('outside\n')
    alias=e.home/'alias';alias.symlink_to(e.target.name)
    other=engine(env);other.target=alias
    plans=[e.plan(),other.plan()]
    def update(pair):
        instance,plan=pair
        try:return instance.apply(plan,m.sha(m.canonical(plan)),assume_yes=True)['stage']
        except m.Refused as exc:return exc.reason
    with ThreadPoolExecutor(2) as workers:
        results=list(workers.map(update,zip([e,other],plans)))
    assert results.count('complete')==1 and results.count('INSTRUCTION_PLAN_CHANGED')==1
    assert alias.is_symlink() and m.block_bytes(e.target.read_bytes())==e.block


@pytest.mark.parametrize('resolved,source,flag,expected',[
    ('','none',False,'unrelated'),('','none',True,'unresolved'),
    ('Existing','env',False,'participant'),('Existing','tmux',False,'participant'),
    ('','identity-conflict',False,'unresolved'),
])
def test_instruction_admission_uses_existing_resolution_without_registering(env,resolved,source,flag,expected):
    import uuid
    from test_instruction_blocks import ROOT
    sid='instruction-admission-'+uuid.uuid4().hex
    path=Path('/tmp/.claude-agent-registered-'+sid)
    try:
        if flag:path.touch()
        result=subprocess.run(['/bin/bash','-c',
            '. "$1"; agentstack_instruction_admission','fixture',str(ROOT/'hooks/session-identity-policy.sh')],
            env={**env,'RESOLVED_AGENT':resolved,'RESOLVED_AGENT_SRC':source,'AGENTSTACK_SESSION_ID':sid},
            capture_output=True,text=True,check=True)
        assert result.stdout.strip()==expected and not result.stderr
    finally:path.unlink(missing_ok=True)



def test_provider_instruction_symlink_never_writes_user_target(env):
    from test_instruction_blocks import ROOT
    e=engine(env);e.home.mkdir();e.target.write_text('user note')
    home=e.install/'runtime/provider-home/claude';home.mkdir(parents=True)
    (home/'CLAUDE.md').symlink_to(e.target)
    with pytest.raises(m.Refused,match='PROVIDER_CONFIG_REQUIRED'):
        m.provider_instructions(home,'claude',ROOT,'',configure=True)
    assert e.target.read_text()=='user note' and (home/'CLAUDE.md').is_symlink()



def test_same_referent_source_is_updated_once_and_has_no_cleanup_notice(env):
    e=engine(env);e.home.mkdir();e.target.write_text('outside\n')
    source=Path(env['AGENTSTACK_PROJECT_KEY'])/'CLAUDE.md';source.symlink_to(e.target)
    assert e.plan()['sources']==[]
    apply(e)
    findings=e.detect()
    assert {f['kind'] for f in findings}=={'current'}
    assert all(not f['cleanup_argv'] for f in findings)
    assert source.is_symlink()


def test_existing_directory_symlink_allows_new_user_file_but_broken_link_refuses(env):
    e=engine(env)
    real=Path(env['HOME'])/'real-config';real.mkdir()
    e.home.symlink_to(real, target_is_directory=True)
    assert apply(e)['stage']=='complete'
    assert e.home.is_symlink() and (real/'CLAUDE.md').read_bytes()==e.block
    broken=Path(env['HOME'])/'broken-config';broken.symlink_to('missing-directory', target_is_directory=True)
    with pytest.raises(m.Refused,match='INSTRUCTION_PATH_UNSAFE'):
        m.snapshot(broken/'CLAUDE.md')


@pytest.mark.parametrize('provider', ['claude', 'codex'])
def test_installed_coordination_rules_preserve_personal_metadata(env, provider):
    e = engine(env, provider)
    e.home.mkdir()
    e.target.write_text('Personal instructions\n')
    e.target.chmod(0o640)
    before = m.attrs(e.target)
    apply(e)
    installed = e.target.read_text()
    assert installed.startswith('Personal instructions\n')
    assert installed.count('## MCP tool approval refusals') == 1
    assert '`MCP tool <tool-name> is blocked: <exact message>.`' in installed
    assert 'If you have no parent (standalone), tell the user the same line and stop.' in installed
    assert 'a Claude tool missing from `--allowed-tools`' in installed
    assert 'A pending Allow prompt blocks the tool call.' in installed
    assert 'report that message then. Do not attempt to report while the call is waiting.' in installed
    assert 'the parent chooses the documented recovery.' in installed
    assert 'agentstack-resume <your-name>' not in installed
    normalized = ' '.join(installed.split())
    if provider == 'claude':
        assert 'hooks neither check nor release reservations for writes through `Bash`, scripts, or other tools.' in normalized
        assert 'yourself immediately after writing: bound proxy `release_reservations`, raw/direct `release_file_reservations`.' in normalized
    else:
        assert 'In Claude Code, use `Edit`/`Write` for reserved files.' not in normalized
        assert 'Nothing releases for you after an edit' in normalized
        assert 'renew long edits and release the reservation when done.' in normalized
    assert e.receipt()['plan']['target']['template_id'] == m.sha(e.template)
    assert e.target.stat().st_mode & 0o777 == 0o640
    assert m.attrs(e.target) == before

@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS provenance')
@pytest.mark.parametrize('tampered', [False, True])
def test_provenance_resume_after_atomic_target_write(env, monkeypatch, tampered):
    e = engine(env)
    e.home.mkdir()
    e.target.write_text('Personal legacy notes\n')
    source = Path(env['AGENTSTACK_PROJECT_KEY']) / 'CLAUDE.md'
    original_source = legacy(e, source)
    old_inode = e.target.stat().st_ino
    original_attrs = m.attrs
    if 'com.apple.provenance' not in original_attrs(e.target):
        pytest.skip('host does not synthesize provenance')
    inject = False
    def read_attrs(path):
        values = original_attrs(path)
        if Path(path) == e.target:
            if e.target.stat().st_ino == old_inode:
                return {k: v for k, v in values.items() if k != 'com.apple.provenance'}
            if inject:
                return {**values, 'com.example.unexpected': 'YQ=='}
        return values
    monkeypatch.setattr(m, 'attrs', read_attrs)
    original_save = e.save
    def interrupt(receipt, stage=None):
        if stage == 'target_verified':
            raise OSError('power loss after atomic replacement')
        return original_save(receipt, stage)
    monkeypatch.setattr(e, 'save', interrupt)
    with pytest.raises(OSError, match='power loss'):
        apply(e)
    receipt = e.receipt()
    assert receipt['stage'] == 'writing'
    assert e.target.stat().st_ino != old_inode
    assert m.block_bytes(e.target.read_bytes()) == e.block
    assert Path(receipt['target_backup']).read_bytes() == b'Personal legacy notes\n'
    assert source.read_bytes() == original_source
    monkeypatch.setattr(e, 'save', original_save)
    inject = tampered
    if tampered:
        with pytest.raises(m.Refused, match='INSTRUCTION_PLAN_CHANGED'):
            e.resume(receipt['plan_id'])
        assert source.read_bytes() == original_source
        assert e.receipt()['stage'] == 'writing'
    else:
        assert e.resume(receipt['plan_id'])['stage'] == 'complete'
        assert m.block_bytes(source.read_bytes()) is None
        assert e.target.read_bytes().startswith(b'Personal legacy notes\n')


@pytest.mark.parametrize("changed", ["xattrs", "acl"])
def test_atomic_refuses_copy_metadata_inconsistent_with_plan(tmp_path, monkeypatch, changed):
    """A transient copy-time observation must never discard recorded metadata."""
    from types import SimpleNamespace

    target = tmp_path.resolve() / "instructions"
    target.write_bytes(b"original")
    old_inode = target.stat().st_ino
    old_attrs = {"user.note": "YQ=="} if changed == "xattrs" else {}
    old_acl = b"recorded acl" if changed == "acl" else b""
    reads = {"xattrs": 0, "acl": 0}

    def observed(path, field, original, transient, replacement):
        if Path(path) != target:
            return replacement
        reads[field] += 1
        return transient if field == changed and reads[field] == 2 else original

    monkeypatch.setattr(m, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(m, "attrs", lambda path: observed(
        path, "xattrs", old_attrs, {}, {"com.apple.provenance": "Yg=="}))
    monkeypatch.setattr(m, "acl", lambda path: observed(
        path, "acl", old_acl, b"", b""))
    entry, data = m.snapshot(target)
    entry["before_sha256"] = m.sha(data)
    reads.update(xattrs=0, acl=0)

    with pytest.raises(m.Refused, match="INSTRUCTION_PLAN_CHANGED"):
        m.atomic(target, b"replacement", entry=entry)
    assert target.stat().st_ino == old_inode
    assert target.read_bytes() == b"original"
    assert m.attrs(target) == old_attrs
    assert m.acl(target) == old_acl


def test_completed_verify_refuses_inconsistent_provenance_observations(tmp_path, monkeypatch):
    from types import SimpleNamespace

    target = tmp_path.resolve() / "instructions"
    target.write_bytes(b"original")
    monkeypatch.setattr(m, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(m, "acl", lambda path: b"")
    monkeypatch.setattr(m, "attrs", lambda path: {})
    entry, data = m.snapshot(target)
    observations = iter([{}, {"com.apple.provenance": "Yg=="}])
    monkeypatch.setattr(m, "attrs", lambda path: next(observations))
    with pytest.raises(m.Refused, match="INSTRUCTION_PLAN_CHANGED"):
        m.verify(entry, m.sha(data), completed=True)
