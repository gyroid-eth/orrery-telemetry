"""Leave a paste behind deliberately. Only the original editor may finish it."""
import os
import runpy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from subprocess import CompletedProcess

import pytest

LIB = Path(__file__).resolve().parents[1] / "bin/lib"
api = runpy.run_path(str(LIB / "pane_submission.py"))
legacy = runpy.run_path(str(LIB / "legacy_consumer.py"))
core = api["_core"]
target = "100|$1|Fixture|123|%1|200"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(core, "try_lock", lambda _: os.open(tmp_path/"lock", os.O_CREAT | os.O_RDWR, 0o600))
    rig = SimpleNamespace(keys=[], target=target, state="stable", now=1000)
    monkeypatch.setattr(core, "time", SimpleNamespace(time=lambda: rig.now))
    rig.view = api["Frame"](tmp_path/"socket", 100, "%1", 200, "", False, bracketed=True,
                            editor="claude", foreground_command="node", key_state="4:100:%1:200:1:3:90:24:0:0:0")
    monkeypatch.setitem(api, "capture", lambda *a, **kw: rig.view)

    def command(*args):
        if args[0] == 'display-message':
            return CompletedProcess(args, 0, rig.target, '')
        assert args[0] == 'if-shell' and target in args[4]
        assert rig.view.key_state in args[5] and 'C-m' in args[5]
        rig.keys.append(rig.now)
        return CompletedProcess(args, 0, '', '')

    client = legacy['LegacyConsumer'](tmp_path, api={}, transport=SimpleNamespace(command=command),
                                      transport_api={'module_api': lambda _: api})
    client.admission = lambda *_: {"state_sha256": rig.state}
    rig.scan = lambda now, blocked=(): client.recover_drafts(tmp_path, now, blocked,
        lambda name, ref: name == 'Fixture' and ref['mail_agent_id'] == 123)
    return rig


@pytest.mark.parametrize('editor', ['claude', 'codex', 'dsh', 'hermes', 'agy'])
@pytest.mark.parametrize('source', ['mail', 'cockpit', 'mobile', 'remote'])
@pytest.mark.parametrize('long', [False, True])
@pytest.mark.parametrize('sent', [False, True])
@pytest.mark.parametrize('extra', ['', 'before', 'after'])
def test_recover(rig, editor, source, long, sent, extra, tmp_path):
    text = ('ORRERY Mail notification: message #1 ' if source == 'mail' else '') + 'Example'
    if long:
        text += 'abcdefgh' * 200
    before = replace(rig.view, editor=editor)
    registration = {'mail_agent_id': 123} if source == 'remote' else None
    receipt = core.DraftReceipt.start(before, target, text,
                                      registration=registration)
    shown = '\n  '.join(text[i:i+42] for i in range(0, len(text), 42))
    rig.view = replace(before, draft=shown)
    receipt.observe(rig.view, text)
    receipt.finish(sent)
    rig.view = replace(rig.view, draft='\n  '.join(text[i:i+30] for i in range(0, len(text), 30)))
    assert text not in next((tmp_path/'draft-recovery-v1').glob('*.json')).read_text()
    if extra:
        rig.view = replace(rig.view, draft='人'+shown if extra == 'before' else shown+'人')
    rig.scan(1005)
    assert not rig.keys
    rig.now = 1011
    rig.scan(rig.now)
    assert rig.keys == ([] if extra else [1011])
    if not extra:
        rig.view = replace(rig.view, draft='')
    waiting, resolved = rig.scan(1061)
    assert ('Fixture' in waiting) == bool(extra)
    assert ('Fixture' in resolved) != bool(extra)
    assert len(rig.keys) == int(not extra)


@pytest.mark.parametrize('change', ['target','waiting','generation','wrong_command','exhausted'])
def test_stop(rig, change):
    receipt = core.DraftReceipt.start(rig.view, target, 'Example')
    rig.view = replace(rig.view, draft='Example')
    receipt.observe(rig.view, 'Example')
    receipt.finish(True)
    if change == 'target':
        rig.target = target.replace('123', '124')
    if change == 'generation':
        rig.view = replace(rig.view, key_state=None)
    if change == 'waiting':
        rig.view = replace(rig.view, waiting=True)
    if change == 'wrong_command':
        rig.view = replace(rig.view, selected=True, selected_command='/logout')
    for rig.now in [1011, 1035, 1062, 1125]:
        rig.scan(rig.now)
    assert len(rig.keys) == int(change == 'exhausted')


@pytest.mark.parametrize('case', ['expired', 'restarted', 'gone', 'blocked', 'registered', 'human'])
def test_lifetime(rig, case):
    receipt = core.DraftReceipt.start(rig.view, target, 'Example',
                                      registration={'mail_agent_id': 1} if case == 'registered' else None)
    rig.view = replace(rig.view, draft='Example')
    receipt.observe(rig.view, 'Example')
    receipt.finish(False)
    if case == 'restarted':
        rig.view = replace(rig.view, process=201)
    if case == 'gone':
        rig.view = None
        assert 'Fixture' in rig.scan(1061)[0]
    if case == 'human':
        rig.view = replace(rig.view, draft='Example!')
        rig.scan(1011)
        rig.view = replace(rig.view, draft='Example')
    rig.now = 1700 if case in ('expired','gone') else 1061
    waiting, resolved = rig.scan(rig.now, {'Fixture'} if case == 'blocked' else ())
    assert bool(resolved) == (case in ('restarted','gone'))
    assert bool(waiting) == receipt.path.exists() == (not resolved)
    assert not rig.keys


def test_idle_and_failed_consumer_do_not_stop_monitor(monkeypatch, tmp_path, caplog):
    from dashboard import server
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    monkeypatch.setattr(server, '_last_recovery_warning', 0)
    monkeypatch.setattr(server, '_legacy_tmux_consumer', lambda: pytest.fail('idle'))
    directory = tmp_path/'draft-recovery-v1'
    directory.mkdir()
    assert server._recover_pasted_drafts(1000) == ({}, {})
    (directory/'sample.json').write_text('{}')
    def fail():
        raise RuntimeError('fixture')
    reads = []
    monkeypatch.setattr(server, '_legacy_tmux_consumer', fail)
    monkeypatch.setattr(server.mail_signals, 'read_notification_state', lambda _: reads.append(1) or {})
    for _ in range(2):
        server._scan_stuck_mail_drafts()
    assert len(reads) == 2
    assert caplog.text.count('Draft recovery unavailable') == 1


def test_no_duplicate_human_alert(monkeypatch, tmp_path):
    from dashboard import server
    directory = tmp_path/'draft-recovery-v1'
    directory.mkdir()
    (directory/'sample.json').write_text('{}')
    consumer = SimpleNamespace(recover_drafts=lambda *a: ({'Fixture': 1000}, {}))
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    monkeypatch.setattr(server, '_legacy_tmux_consumer', lambda: consumer)
    monkeypatch.setattr(server, '_human_wait_screen_state', {'Fixture': ('x', True, None)})
    monkeypatch.setattr(server, '_notify_stuck_mail', lambda *a, **kw: pytest.fail('duplicate'))
    assert server._recover_pasted_drafts(1061) == ({'Fixture': 1000}, {})


@pytest.mark.parametrize('editor', ['claude','codex','dsh','hermes','agy'])
@pytest.mark.parametrize('long', [False, True])
@pytest.mark.parametrize('sent', [False, True])
def test_mail_handoff(monkeypatch, tmp_path, editor, long, sent):
    """A read can retire the signal, but must not discard the remaining paste."""
    import itertools
    from test_mail_draft_recovery import LAYOUT, adapter
    monkeypatch.setenv('AGENTSTACK_RUNTIME_DIR', str(tmp_path))
    scope = api['submit'].__globals__
    new_lock = lambda _: os.open(tmp_path/'lock', os.O_CREAT | os.O_RDWR, 0o600)
    monkeypatch.setitem(scope, 'try_lock', new_lock)
    monkeypatch.setattr(core, 'try_lock', new_lock)
    ticks = itertools.count()
    monkeypatch.setitem(scope, 'time', SimpleNamespace(monotonic=lambda: next(ticks)*.05, sleep=lambda _: None))
    signal = tmp_path/'8752.signal'
    signal.write_text('{}')
    notice = adapter['_NotificationHandoff'](signal, adapter['_signal_identity'](signal), 'Fixture:8752')
    text = 'ORRERY Mail notification: message #8752 from Fixture [normal]: ' + 'Example'*(200 if long else 1)
    upper, prompt, lower = LAYOUT[editor]
    draft, recovery, effects = '', False, []

    def command(*args, input=None):
        nonlocal draft
        out = ''
        if args[-1] == legacy['MAIL_TARGET']:
            out = target
        elif args[0] == 'display-message':
            lines = ['Working', *upper, prompt+draft, *lower]
            cursor, col = len(upper)+1, len(prompt+draft)
            meta = f'/tmp/fixture.sock\t100\t%1\t200\t{cursor}\t0\t{col}\t1\t{editor}'
            if recovery:
                meta += f'\t0\t2000\t{len(lines)}\t4:100:%1:200:{cursor}:{col}:2000:{len(lines)}:0:0:0'
            out = '\n'.join([meta, *lines, meta if recovery else '', ''])
        elif args[0] == 'if-shell':
            if 'paste-buffer' in args[5]:
                effects.append('paste')
                draft = text
                signal.unlink()
            elif not recovery:
                effects.append('first')
                return CompletedProcess(args, 1, '', '')
            else:
                assert 'C-m' in args[5] and target in args[4] and draft == text
                effects.append('retry')
                draft = ''
        return CompletedProcess(args, 0, out, '')

    def module(name):
        return api if name == 'pane_submission' else adapter

    client = legacy['LegacyConsumer'](tmp_path, transport=SimpleNamespace(command=command), api={},
                                      transport_api={'module_api': module})
    client.admission = lambda *_: {'state_sha256': 'same'}
    client._session_flag = lambda *_: False
    if not sent:
        monkeypatch.setattr(notice, 'mark_enter_attempted', lambda: False)
    client.submit_text('%1', text, notice=notice, mail_target=target)
    assert effects == ['paste'] + ['first']*sent
    recovery = True
    now = core.time.time()
    client.recover_drafts(tmp_path, now+12)
    assert effects == ['paste'] + ['first']*sent + ['retry']
    assert notice.enter_attempted()
    assert client.recover_drafts(tmp_path, now+24) == ({}, {'Fixture': now+24})


@pytest.mark.parametrize('editor', ['claude', 'codex', 'dsh', 'hermes', 'agy'])
def test_native_marker(rig, editor):
    text = 'abcdefgh' * 200
    before = replace(rig.view, editor=editor, hermes=editor=='hermes', dsh=editor=='dsh')
    receipt = core.DraftReceipt.start(before, target, text)
    shown = {'claude': '[Pasted text #1]', 'codex': f'[Pasted Content {len(text)} chars]',
             'dsh': f'▸ 1 line・{len(text)} chars・hover to peek',
             'hermes': '[Pasted text #1: 1 lines → /tmp/pastes/paste_1_123456.txt]',
             'agy': '[Pasted text #1 +1 line]'}[editor]
    rig.view = replace(before, draft=shown, paste_chars=len(text) if editor in ('dsh','codex') else None,
                       paste_lines=1 if editor == 'dsh' else None)
    receipt.observe(rig.view, text)
    receipt.finish(True)
    rig.scan(1011)
    assert len(rig.keys) == 1


@pytest.mark.parametrize('case', ['shown', 'surface', 'history', 'shell', 'original_command', 'invalid',
                                  'display_command', 'negative', 'boolean', 'future', 'nan'])
def test_missing_or_unsafe_evidence(rig, case):
    text = '  !run' if case == 'original_command' else '/lo' if case == 'display_command' else 'OK'
    receipt = core.DraftReceipt.start(rig.view, target, text)
    rig.view = replace(rig.view, draft=text, selected=text=='/lo', selected_command='/lo',
                       command_ends_at_cursor=True)
    receipt.observe(rig.view, text)
    if case == 'history':
        receipt.observe(replace(rig.view, draft=''), text)
    if case in ('shown', 'surface'):
        receipt.data.pop(case, None)
    receipt.finish(True)
    if case == 'invalid':
        receipt.data['shown'] = True
        receipt.save()
    if case == 'shell':
        rig.view = replace(rig.view, editor=None, foreground_command='bash', draft=None)
    if case in ('negative','boolean','future','nan'):
        receipt.data.update({'negative':dict(tries=-5), 'boolean':dict(tries=True),
                             'future':dict(since=9e12), 'nan':dict(since=float('nan'))}[case])
        receipt.save()
    for rig.now in (1011,1075,1750):
        rig.scan(rig.now)
    assert not rig.keys
    if case == 'shell':
        assert not receipt.path.exists()


@pytest.mark.parametrize('prefix', ['/', '!', '$', '  /', '\n!'])
def test_command_hidden_by_paste_marker(rig, prefix):
    text = prefix+'example' * 300
    receipt = core.DraftReceipt.start(rig.view, target, text)
    rig.view = replace(rig.view, draft='[Pasted text #1]')
    receipt.observe(rig.view, text)
    receipt.finish(False)
    assert rig.scan(1061)[0] and not rig.keys
