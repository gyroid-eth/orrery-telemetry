"""Claude write-in choices pass preview and stay on the terminal path."""
import base64
import json
import os
from pathlib import Path
import subprocess

import pytest

from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable
from mobile_reader_browser import phone  # noqa: F401


def claude_question(*choices):
    return dict(token='a' * 32, kind='question', harness='claude', mode='choice',
                body='Which option should I use?', choices=list(choices), draft_empty=True)


def mixed_question():
    return claude_question(dict(id=1, label='Option A'), dict(id=2, label='Option B'),
                           dict(id=3, label='Type something.', input=True),
                           dict(id=4, label='Chat about this'))


def preview_question(monkeypatch, question):
    epoch = 'b' * 32
    target = dict(name='SampleAgent', pane_label='Window 0 · pane 0',
                  choice='c' * 64, revision='d' * 64)
    preview = dict(contract=CONTRACT, epoch=epoch, target=target, text='Terminal preview',
                   truncated=False, controls_removed=False, observed_at=1,
                   max_lines=120, max_bytes=12288, question=question)
    client = InputClient(1, 'fixture@example.invalid')
    monkeypatch.setattr(client, '_post', lambda operation, payload: preview)
    return client.call('preview', dict(epoch=epoch, choice=target['choice']))['question']


def test_preview_accepts_a_terminal_input_choice_before_a_normal_choice(monkeypatch):
    question = mixed_question()
    assert preview_question(monkeypatch, question) == question


@pytest.mark.parametrize('flags', [
    {'input': False},
    {'input': 1},
    {'input': 'true'},
    {'input': None},
    {'input': True, 'other': True},
])
def test_preview_rejects_invalid_terminal_input_flags(monkeypatch, flags):
    # The final position would otherwise allow an `other` marker.
    question = claude_question(dict(id=1, label='Type something.', **flags))
    with pytest.raises(InputUnavailable, match='^input_response_invalid$'):
        preview_question(monkeypatch, question)


def test_preview_still_requires_other_to_be_last(monkeypatch):
    first = dict(id=1, label='Write an answer', other=True)
    second = dict(id=2, label='Option B')
    with pytest.raises(InputUnavailable, match='^input_response_invalid$'):
        preview_question(monkeypatch, claude_question(first, second))
    question = claude_question(dict(second, id=1), dict(first, id=2))
    assert preview_question(monkeypatch, question) == question


def test_multiple_selection_survives_failed_prepare_for_same_question(phone):
    _, js, wait, state = phone
    state['question'] = dict(claude_question(dict(id=1, label='A', checked=False),
                                             dict(id=2, label='B', checked=False)), multiple=True)
    wait("!!document.querySelector('.reader-question-submit')")
    js("""document.querySelector('.reader-question-choice').click();
        const real=fetch;window.fetch=async(...args)=>{
          if(String(args[0]).endsWith('/prepare'))return new Response('',{status:409});
          return real(...args)};
        document.querySelector('.reader-question-submit').click()""")
    wait("document.querySelector('.terminal-message')?.textContent.includes('Nothing sent') && !!document.querySelector('.reader-question-submit')")
    assert js("document.querySelector('.reader-question-choice').getAttribute('aria-pressed')") == 'true'
    assert not any(op=='commit' for op,_ in state['calls'])
    state['question'] = dict(state['question'], token='b'*32, body='Next question')
    wait("document.querySelector('.reader-question-prompt')?.textContent==='Next question'", timeout=8)
    assert js("document.querySelector('.reader-question-submit').disabled")
    js("document.querySelector('.reader-question-choice').click()")
    assert not js("document.querySelector('.reader-question-submit').disabled")
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("!!document.querySelector('.reader-question-submit')")
    assert js("document.querySelector('.reader-question-submit').disabled")


@pytest.mark.parametrize('phone', [
    dict(block_quota=True, agent_fields=dict(provider='anthropic', act_state='ask'),
         events=[dict(id='question', kind='text', role='user', text='Review the project and summarize its tests.')],
         demo=dict(version=1,supported=True,on=demo,words=['PrivateLabel'],
                   identity=dict(users=['fixture'],hosts=['fixture-host'])))
    for demo in (False, True)
], indirect=True)
def test_phone_startup_confirmation(phone):
    client, js, wait, state = phone
    if state.get('demo', {}).get('on'):
        wait("document.documentElement.dataset.demoSync==='ready' && window.OrreryDemo?.on", 12)
    question = claude_question(dict(id=1, label='No, exit'), dict(id=2, label='Yes, I accept'))
    question['body'] = """WARNING: Claude Code running in Bypass Permissions mode
In Bypass Permissions mode, Claude Code will not ask for your approval before running potentially dangerous commands.
This mode should only be used in a sandboxed container/VM that has restricted internet access and can easily be restored if damaged.
By proceeding, you accept all responsibility for actions taken while running in Bypass Permissions mode."""
    state['question'] = question
    wait("document.querySelector('.reader-question strong')?.textContent==='Awaiting confirmation'")
    wait("document.querySelector('.reader-question-choice:enabled')?.checkVisibility({visibilityProperty:true,opacityProperty:true})")
    assert 'all responsibility' in js("document.querySelector('.reader-question-prompt').textContent")
    wait("""[...document.querySelectorAll('.reader-question-choice')].every(b=>{
      const r=b.getBoundingClientRect();
      return r.height>=44 && document.elementFromPoint(r.x+12,r.y+r.height/2)?.closest('button')===b;
    })""")
    assert js("[...document.querySelectorAll('.reader-question-choice')].map(b=>b.textContent)") == [
        'No, exit', 'Yes, I accept']
    if (folder := os.environ.get('ORRERY_SHOT_DIR')) and not state.get('demo', {}).get('on'):
        js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true))))")
        shot = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        (Path(folder)/'phone.png').write_bytes(base64.b64decode(shot['data']))
    js("document.querySelectorAll('.reader-question-choice')[1].click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert state['draft'] == 'Yes, I accept'


def test_choice_preserves_unsent_message(phone):
    client, js, wait, state = phone
    wait("document.querySelector('#terminal-text')?.disabled===false")
    js("document.querySelector('#terminal-text').focus()")
    client.call('Input.insertText', text='For later')
    state['question'] = mixed_question()
    js("document.activeElement.blur()")
    wait("!!document.querySelector('.reader-question-choice')", timeout=10)
    js("document.querySelector('.reader-question-choice').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert state['draft'] == 'Option A'
    state['question'] = None
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert js("document.querySelector('#terminal-text').value") == 'For later'


def test_terminal_choice_is_disabled_and_a_normal_choice_can_be_sent(phone):
    client, js, wait, state = phone
    question = state['question'] = mixed_question()
    write_in = """document.querySelector('.reader-question-choice[data-choice="3"]')"""
    wait(write_in + '!==null')
    assert js(write_in + '.disabled')
    assert js(write_in + '.textContent') == 'Type something. · Use terminal'
    assert js(write_in + '.title') == 'Use the terminal to enter an answer.'
    assert js(write_in + ".getAttribute('aria-label')") == 'Type something. · Use terminal'
    js(write_in + '.click()')
    assert not any(op in {'prepare', 'commit'} for op, _ in state['calls'])

    js("document.querySelector('[aria-label=Terminal]').click()")
    wait("document.querySelectorAll('.terminal-key:not([disabled])').length===6")
    if folder := os.environ.get('ORRERY_SHOT_DIR'):
        for theme in ('dark', 'light'):
            if js('document.documentElement.dataset.colorTheme') != theme:
                js("document.querySelector('#mobile-theme').click()")
            shot = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
            (Path(folder) / f'question-{theme}.png').write_bytes(base64.b64decode(shot['data']))
    js("document.querySelector('.terminal-key[data-key=down]').click()")
    wait("document.querySelectorAll('.terminal-key:not([disabled])').length===6")
    assert [body['key'] for op, body in state['calls'] if op == 'keys'] == ['down']

    js("""document.querySelector('.reader-question-choice[data-choice="2"]').click()""")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    prepared, = [body for op, body in state['calls'] if op == 'prepare']
    assert prepared['question'] == dict(token=question['token'], choice=2)
    assert prepared['text'] == 'Option B'
    assert sum(op == 'commit' for op, _ in state['calls']) == 1


@pytest.mark.parametrize('history', [True, False], ids=['reader', 'terminal-only'])
def test_terminal_input_choice_does_not_enable_text_send(phone, history):
    client, js, wait, state = phone
    state['question'] = claude_question(dict(id=1, label='Type something.', input=True))
    if not history:
        client.call('Page.addScriptToEvaluateOnNewDocument', source="""
            const realFetch = window.fetch.bind(window);
            window.fetch = (url, ...args) => url === '/view/history'
                ? Promise.resolve(new Response(JSON.stringify({enabled:false})))
                : realFetch(url, ...args);
        """)
        client.call('Page.reload', ignoreCache=True)
        wait("typeof OrreryMobileTerminal!=='undefined'&&document.querySelector('body>header>span').textContent==='Terminal enabled'")
        js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('.reader-question-choice[data-choice=\"1\"]')?.disabled")
    js("""(() => {
        const field = document.querySelector('#terminal-text');
        field.value = 'A custom answer';
        field.dispatchEvent(new Event('input', {bubbles:true}));
    })()""")
    assert js("document.querySelector('#terminal-review').disabled")
    js("document.querySelector('#terminal-review').click()")
    assert not any(op in {'prepare', 'commit'} for op, _ in state['calls'])


@pytest.mark.parametrize('multiple', [False, True])
def test_a_claude_answer_with_line_breaks_can_be_written_and_sent(phone, multiple):
    client, js, wait, state = phone
    mark = dict(checked=False) if multiple else {}
    question = state['question'] = dict(claude_question(
        dict(id=1, label='Option A', **mark), dict(id=2, label='Type something else', other=True, **mark)),
        multiple=multiple)
    wait("""document.querySelector('.reader-question-choice[data-choice="2"]')?.disabled===false""")
    if multiple:
        js("""document.querySelector('.reader-question-choice[data-choice="1"]').click()""")
    js("""document.querySelector('.reader-question-choice[data-choice="2"]').click()""")
    wait("document.activeElement?.id==='terminal-text'")
    client.call('Input.insertText', text='first line')
    client.call('Input.dispatchKeyEvent', type='keyDown', key='Enter', code='Enter', text='\r', windowsVirtualKeyCode=13)
    client.call('Input.dispatchKeyEvent', type='keyUp', key='Enter', code='Enter', windowsVirtualKeyCode=13)
    client.call('Input.insertText', text='2 行目')
    if folder := os.environ.get('ORRERY_SHOT_DIR'):
        shot = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        (Path(folder) / f'typed-{multiple}.png').write_bytes(base64.b64decode(shot['data']))
    wait("!document.querySelector('#terminal-review').disabled")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    prepared, = [body for op, body in state['calls'] if op == 'prepare']
    assert prepared['text'] == 'first line\n2 行目'
    assert prepared['question'] == dict(token=question['token'], choice=[1, 2] if multiple else 2)
    assert sum(op == 'commit' for op, _ in state['calls']) == 1


@pytest.mark.parametrize('preview,one_line,answering', [
    ({'question': {'harness': 'claude'}}, False, True),
    ({'question': {'harness': 'hermes'}}, True, True),
    ({'approval': {'harness': 'claude'}}, True, True),
    ({}, False, False),
])
def test_only_a_claude_question_accepts_line_breaks_and_voice_stays_off(preview, one_line, answering):
    source = (Path(__file__).parents[1] / 'dashboard/mobile/mobile.js').read_text(encoding='utf-8')
    rules = source[source.index('const lineEndings='):source.index('function clearAttachments()')]
    def cut(start, end):
        return source[source.index(start):source.index(end, source.index(start)) + len(end)]
    # Everything else is ready for speech, so only the question can stop it.
    script = f"const preview={json.dumps(preview)};{rules}" + """
      const previewOK=true,failures=0,target={choice:'a'},choice=target,conversation=()=>({voiceRecord:()=>['record']});
      const field={value:'',oninput(){}},q=()=>field,voiceTarget=()=>'recipient';
      let commentDictation=null;
      """ + cut('const voiceReady=', ';\n') + cut('function dictate(', '\n}') + """
      const ready=voiceReady(),written=dictate('Yes');
      console.log(JSON.stringify([!validText('one\\ntwo'),answeringInTerminal(),validText('one'),ready,written,field.value]))"""
    result = subprocess.run(['node', '-e', script], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == [one_line, answering, True, not answering, not answering, '' if answering else 'Yes']
