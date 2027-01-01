"""A terminal that changes under the reader does not take the draft with it."""
import json
import time

import pytest

from mobile_reader_browser import phone  # noqa: F401
from test_mobile_multiple_images import select, start

FIELD = "document.querySelector('#terminal-text')"
SAME = dict(name='SampleAgent', pane_label='Window 0 · pane 0', choice='fixture-choice', revision='fixture-revision')
MAIL = dict(mail_instance_id='a' * 32, mail_agent_id=7)


def write(js, text='Keep these words'):
    js(FIELD + f".value={json.dumps(text)};{FIELD}.dispatchEvent(new Event('input',{{bubbles:true}}))")


def previews(state):
    return sum(op == 'preview' for op, _ in state['calls'])


def prepared(state):
    return [body for op, body in state['calls'] if op == 'prepare']


@pytest.mark.parametrize('phone', [{}, {'workspace': True}], indirect=True, ids=['phone', 'workspace-api'])
@pytest.mark.parametrize('preparing', [False, True])
def test_a_resize_keeps_the_draft_and_images_but_cancels_pending_preparation(phone, preparing):  # noqa: F811
    _, js, wait, state = phone
    # The bridge keeps the first 32 hex digits (pane identity) across resizes.
    state['targets'] = [dict(SAME, revision='a' * 64)]
    resized = 'a' * 32 + 'b' * 32
    start(js, wait, state)
    select(js, 1)
    wait("document.querySelector('.reader-image-thumb')!==null&&!document.querySelector('#terminal-review').disabled")
    if preparing:
        js("""const sendFetch=window.fetch;
        window.fetch=async(...a)=>{const r=await sendFetch(...a);
          if(a[0].endsWith('/prepare')){window.fetch=sendFetch;await new Promise(ok=>window.releasePrepare=ok);}
          return r};document.querySelector('#terminal-review').click()""")
        wait('!!window.releasePrepare')
        js("""Object.defineProperty(document,'hidden',{configurable:true,value:true});
              document.dispatchEvent(new Event('visibilitychange'));releasePrepare();delete document.hidden;
              document.dispatchEvent(new Event('visibilitychange'))""")
    state['targets'] = [dict(SAME, revision=resized)]
    seen = previews(state)
    wait(f"{FIELD}?.value==='Compare these'&&document.querySelector('.reader-review')===null", 8)
    deadline = time.monotonic() + 15
    while previews(state) < seen + 2:
        assert time.monotonic() < deadline, 'the resized pane is no longer read'
        time.sleep(.05)
    wait("document.querySelector('#terminal-review')?.disabled===false")
    assert js("document.querySelectorAll('.reader-image-thumb').length") == 1
    assert js("document.querySelector('.reader-pane-recovery')===null")
    assert not any(op == 'commit' for op, _ in state['calls'])
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert prepared(state)[-1]['revision'] == resized


@pytest.mark.parametrize('owner', ['same', 'another', 'late-roster', 'unknown'])
def test_a_draft_that_lost_its_pane_can_be_copied_but_not_sent(phone, owner):  # noqa: F811
    client, js, wait, state = phone
    if owner != 'unknown':
        state['snapshot']['agents'][0].update(MAIL)
    client.call('Page.reload', ignoreCache=True)
    wait("window.OrreryMobileTerminal&&document.querySelector('body>header>span')?.textContent==='History · Terminal'"
         + ("" if owner == 'unknown' else "&&OrreryMobileIdentity.forName('SampleAgent')!==null"), 15)
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait(FIELD + '?.disabled===false')
    write(js)
    state['reject_stale_terminal'] = True
    state['targets'] = [dict(SAME, choice='new-choice', revision='new-revision')]
    wait("document.querySelector('.terminal-message').textContent==='Pane changed. Copy your draft before you discard it.'", 20)
    if owner == 'another':
        state['snapshot']['agents'][0].update(mail_agent_id=8)
        js('OrreryMobileAgents.refresh()')
        wait("OrreryMobileIdentity.forName('SampleAgent')?.mail_agent_id===8")
    # A finger can select the words, but nothing can change or send them.
    assert js(f"(()=>{{const f={FIELD};f.focus();f.select();return [document.activeElement===f,f.readOnly,"
              "f.value.slice(f.selectionStart,f.selectionEnd)]})()") == [True, True, 'Keep these words']
    client.call('Input.insertText', text='x')
    assert js(FIELD + '.value') == 'Keep these words'
    assert js("document.querySelector('#terminal-review').disabled")
    js("document.querySelector('#terminal-review').click()")
    assert js("document.querySelector('.reader-pane-recovery').textContent") == 'Discard draft and refresh'
    js("document.querySelector('.reader-pane-recovery').click()")
    wait(FIELD + '?.disabled===false&&!' + FIELD + '.readOnly')
    if owner == 'late-roster':
        # The roster names the new agent only after its pane was selected.
        state['snapshot']['agents'][0].update(mail_agent_id=8)
        js('OrreryMobileAgents.refresh()')
        wait("OrreryMobileIdentity.forName('SampleAgent')?.mail_agent_id===8")
    assert js(FIELD + '.value') == ''
    js("document.querySelector('#terminal-review').click()")
    assert not any(op in {'prepare', 'commit'} for op, _ in state['calls'])


def test_an_answer_kept_after_its_question_closed_waits_for_a_new_tap(phone):  # noqa: F811
    _, js, wait, state = phone
    state['question'] = dict(token='a' * 32, kind='question', harness='claude', mode='other', body='Which report?',
                             choices=[], draft_empty=True)
    wait("document.querySelector('.reader-question-prompt')?.textContent==='Which report?'")
    write(js)
    state['question'] = None
    state['targets'] = [dict(SAME, revision='resized')]
    wait("document.querySelector('.reader-question').hidden", 8)
    assert js(FIELD + '.value') == 'Keep these words'
    assert not any(op=='commit' for op,_ in state['calls'])
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert state['draft']=='Keep these words'
    assert sum(op=='commit' for op,_ in state['calls'])==1
