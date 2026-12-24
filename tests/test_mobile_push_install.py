"""Optional installer rehearsals: no production install, pip or service changes."""
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

from dashboard import mobile_push as push, mobile_settings as settings

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('mobile_push_install',ROOT/'dashboard/mobile_push_install.py')
installer=importlib.util.module_from_spec(spec);spec.loader.exec_module(installer)


def test_optional_dry_run_has_no_side_effects(tmp_path):
    target=tmp_path/'install'
    installer.install(target,'/python',ROOT/'dashboard/mobile-push-requirements.txt',dry_run=True,run=lambda *a,**k:pytest.fail('executed'))
    assert not target.exists()


def builder(calls,fail=lambda argv:False):
    """Stands in for uv and the environment's own check."""
    def run(argv,**kwargs):
        calls.append(argv)
        if argv[1]=='venv':
            candidate=Path(argv[-1]);(candidate/'bin').mkdir(parents=True)
            python=candidate/'bin/python';python.write_text('# fixture');python.chmod(0o755)
        elif argv[1]=='pip':
            if fail(argv):raise installer.subprocess.CalledProcessError(1,argv)
            (Path(argv[argv.index('--python')+1]).parent/'ready').touch()
        elif not (Path(argv[0]).parent/'ready').exists():raise FileNotFoundError(argv[0])
    return run


def test_prepares_checks_and_selects_one_immutable_environment(tmp_path,monkeypatch):
    monkeypatch.setattr(installer,'find_uv',lambda: '/fake/uv')
    calls=[]
    run=builder(calls)
    installer.install(tmp_path,'/python',ROOT/'dashboard/mobile-push-requirements.txt',run=run)
    python=push.runtime_python(tmp_path)
    assert python and 'deps/mobile-push' in python and len(calls)==4
    assert (tmp_path/'mobile-push-runtime.json').stat().st_mode&0o777==0o600
    installer.install(tmp_path,'/python',ROOT/'dashboard/mobile-push-requirements.txt',run=run)
    assert len(calls)==5 and calls[-1][0]==python
    monkeypatch.setenv('AGENTSTACK_HOME',str(tmp_path))
    assert settings.push_python()==python
    assert settings.relay_config(dict(settings.DEFAULTS,owner_login='o@example.test',public_origin='https://a.example.ts.net',policy_reviewed_at='2026-11-13T00:00:00Z')).push_enabled


@pytest.mark.parametrize('damage',['path','mode','symlink'])
def test_runtime_pointer_cannot_select_arbitrary_python(tmp_path,damage):
    path=tmp_path/'mobile-push-runtime.json';path.write_text(json.dumps(dict(version=1,python='/usr/bin/python3',candidate='a'*20)));path.chmod(0o600)
    if damage=='mode':path.chmod(0o644)
    if damage=='symlink':
        path.rename(tmp_path/'other');path.symlink_to(tmp_path/'other')
    with pytest.raises(push.PushError):push.runtime_python(tmp_path)


def test_partial_dependency_setup_does_not_select_runtime(tmp_path,monkeypatch):
    monkeypatch.setattr(installer,'find_uv',lambda: '/fake/uv')
    requirements=ROOT/'dashboard/mobile-push-requirements.txt'
    with pytest.raises(installer.subprocess.CalledProcessError):
        installer.install(tmp_path,'/python',requirements,run=builder([],fail=lambda argv:True))
    assert push.runtime_python(tmp_path) is None
    # The half-built environment does not stand in the way once the network is back.
    installer.install(tmp_path,'/python',requirements,run=builder([]))
    assert push.runtime_python(tmp_path)


def test_uv_is_found_outside_the_service_path(tmp_path,monkeypatch):
    uv=tmp_path/'.local/bin/uv';uv.parent.mkdir(parents=True);uv.write_text('');uv.chmod(0o755)
    monkeypatch.setenv('HOME',str(tmp_path));monkeypatch.setenv('PATH','/nonexistent')
    assert installer.find_uv()==str(uv)


def test_install_fetches_only_for_phone_access(tmp_path,monkeypatch,capsys):
    asked=[]
    monkeypatch.setattr(installer,'install',lambda *a,**k:asked.append(a))
    argv=['x','--install',str(tmp_path),'--python','/python','--if-phone-access']
    monkeypatch.setattr(sys,'argv',argv)
    for text in (None,'{','[]','{"access": false}'):
        if text is not None:(tmp_path/'mobile.json').write_text(text)
        installer.main()
    assert not asked
    (tmp_path/'mobile.json').write_text('{"access": true}');installer.main()
    assert len(asked)==1
    source=(ROOT/'scripts/install.sh').read_text()
    assert '[[ "$WITH_MOBILE_PUSH" == true ]] || args+=(--if-phone-access)' in source
    assert 'pywebpush' not in (ROOT/'packages/agentstack_mail/pyproject.toml').read_text()


def test_phone_reads_that_the_parts_are_on_their_way(tmp_path):
    assert not push.preparing(tmp_path)
    with installer.preparing(tmp_path):assert push.preparing(tmp_path)
    assert not push.preparing(tmp_path)
    service=push.PushService(tmp_path/'push','o@example.test','https://a.example.ts.net',list,None,dict)
    assert service.capability()=={'available':False,'reason':'push_unavailable'}
    service.preparing=lambda:True
    assert service.capability()=={'available':False,'reason':'push_preparing'}


def test_phone_access_goes_on_when_the_chosen_python_is_gone(tmp_path):
    path=tmp_path/'mobile-push-runtime.json';candidate='a'*20
    path.write_text(json.dumps(dict(version=1,python=str(tmp_path/'deps/mobile-push'/candidate/'bin/python'),candidate=candidate)));path.chmod(0o600)
    assert push.runtime_python(tmp_path) is None


def test_every_package_is_pinned_with_hashes():
    folder=ROOT/'dashboard'
    pinned=re.split(r'\n(?=[a-z])',(folder/'mobile-push-requirements.txt').read_text())[1:]
    assert len(pinned)>=20 and all('==' in row.split('\n')[0] and '--hash=sha256:' in row for row in pinned)
    chosen=[line.split()[0] for line in (folder/'mobile-push-requirements.in').read_text().splitlines() if line[0]!='#']
    assert len(chosen)==4 and all(any(row.startswith(name) for row in pinned) for name in chosen)
