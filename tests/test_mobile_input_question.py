"""Claude write-in choices pass preview and stay on the terminal path."""
import base64
import os
from pathlib import Path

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
    wait("document.querySelector('.reader-review .terminal-exact')?.textContent==='Option B'")
    prepared, = [body for op, body in state['calls'] if op == 'prepare']
    assert prepared['question'] == dict(token=question['token'], choice=2)
    assert prepared['text'] == 'Option B'
    assert not any(op == 'commit' for op, _ in state['calls'])
    js("document.querySelector('.terminal-confirm').click()")
    wait("document.querySelector('.reader-receipt.accepted')?.textContent.includes('Answer sent')")
    assert sum(op == 'commit' for op, _ in state['calls']) == 1


@pytest.mark.parametrize('history', [True, False], ids=['reader', 'terminal-only'])
def test_terminal_input_choice_does_not_enable_text_review(phone, history):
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
