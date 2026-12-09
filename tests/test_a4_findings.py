"""A4 screen and process evidence regressions; no live panes or services."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
TERMINAL = runpy.run_path(str(ROOT / 'dashboard/terminal_state.py'))


@pytest.mark.parametrize('text', [
    '› Ask Codex to do anything\ngpt-model medium · Context 70% left',
    '›\u00a0Ask Codex to do anything\n? for shortcuts',
])
def test_observed_codex_placeholder_is_an_empty_composer(text):
    value = TERMINAL['compact_readiness'](text, 'codex')
    assert value['state'] == 'idle' and value['input_empty'] is True
    assert TERMINAL['compact_refusal'](value) is None


@pytest.mark.parametrize('suffix', [
    'Ask Codex to do anything else', 'Ask a different assistant',
    '親からの RELEASE_REQUEST を確認して',
    '親から COMPLETE が届いたので確認して進めてください', '/quit',
])
@pytest.mark.parametrize('provider,glyph', [('codex', '›'), ('claude', '❯')])
def test_unknown_placeholder_and_observed_claude_suggestions_remain_pending_input(provider, glyph, suffix):
    value = TERMINAL['compact_readiness'](glyph + ' ' + suffix, provider)
    assert value['input_empty'] is False
    assert TERMINAL['compact_refusal'](value) == 'TMUX_TARGET_INPUT_NOT_EMPTY'


def test_observed_claude_empty_composer_with_status_footer():
    value = TERMINAL['compact_readiness']('❯\u00a0\n────────────────\n⏵⏵ auto mode on (shift+tab to cycle)', 'claude')
    assert value['state'] == 'idle' and value['input_empty'] is True


@pytest.mark.parametrize('locale', ['C', 'ja_JP.UTF-8'])
def test_birth_record_and_snapshot_share_c_locale(monkeypatch, locale):
    api = runpy.run_path(str(ROOT / 'bin/lib/process_observation.py'))
    monkeypatch.setenv('LC_ALL', locale)
    monkeypatch.setenv('LANG', locale)
    monkeypatch.setenv('A4_ENV_SENTINEL', 'preserved')
    seen = []
    def ps(argv, **kwargs):
        seen.append(kwargs.get('env', {}))
        # Same process observed on macOS with C and ja_JP.UTF-8, including
        # differing trailing padding. The original probe is kept privately.
        birth = 'Wed Oct 21 22:30:25 2026    ' if kwargs.get('env', {}).get('LC_ALL') == 'C' else '水 10/21 22:30:25 2026     '
        return SimpleNamespace(returncode=0, stderr='', stdout=birth if '-p' in argv else '    1     0     0 ' + birth)
    monkeypatch.setattr(api['subprocess'], 'run', ps)
    assert api['process_start'](1) == 'Wed Oct 21 22:30:25 2026'
    assert api['process_snapshot']()[1] == (0, 0, 'Wed Oct 21 22:30:25 2026')
    assert len(seen) == 2
    assert all(env['LC_ALL'] == 'C' and env['A4_ENV_SENTINEL'] == 'preserved' for env in seen)
    assert os.environ['LC_ALL'] == locale


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS display spawn path")
def test_display_spawn_does_not_inherit_extra_descriptors(tmp_path):
    # The test worker may itself have inherited its control pipe. Exercise a
    # fresh Dashboard-like process with the standard descriptor setup.
    source = """
import os, runpy, socket, sqlite3, subprocess, sys
from pathlib import Path

observe = runpy.run_path(sys.argv[1])['run_display_read']
child = '''
import os, sys
for entry in sys.argv[1:]:
    fd, dev, ino = map(int, entry.split(','))
    try: meta = os.fstat(fd)
    except OSError: continue
    assert (meta.st_dev, meta.st_ino) != (dev, ino)
'''

def run(argv, **options):
    observed.append(options.get('close_fds', True))
    return subprocess.run(argv, **options)

with Path('extra').open('wb') as stream, socket.socket() as sock, sqlite3.connect('fixture.sqlite') as db:
    db.execute('CREATE TABLE fixture (value)')
    inherited = [stream.fileno(), sock.fileno()]
    db_stat = os.stat('fixture.sqlite')
    for entry in os.listdir('/dev/fd'):
        fd = int(entry)
        try: meta = os.fstat(fd)
        except OSError: continue
        if (meta.st_dev, meta.st_ino) == (db_stat.st_dev, db_stat.st_ino):
            inherited.append(fd)
    assert len(inherited) > 2
    marks = []
    for fd in inherited:
        meta = os.fstat(fd)
        marks.append(f'{fd},{meta.st_dev},{meta.st_ino}')
    for force in (False, True):
        os.set_inheritable(stream.fileno(), force)
        observed = []
        observe([sys.executable, '-c', child, *marks], run=run, capture_output=True, check=True)
        assert observed == [force]
    os.set_inheritable(stream.fileno(), False)
    first_path = Path('first-bin').resolve()
    first_path.mkdir()
    broken = first_path / 'true'
    broken.write_text('not a binary')
    broken.chmod(0o700)
    observed = []
    observe(['true'], run=run, env={**os.environ, 'PATH': f'{first_path}:/usr/bin:/bin'},
            capture_output=True, check=True)
    assert observed == [False, True]
"""
    subprocess.run([sys.executable, "-c", source, str(ROOT / "bin/lib/process_observation.py")],
                   cwd=tmp_path, capture_output=True, check=True, timeout=30)
