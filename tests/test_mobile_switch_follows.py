"""After a model switch the phone goes on in the new pane without a press."""
import json
import time

import pytest

from mobile_reader_browser import phone  # noqa: F401
from test_mobile_model_switch import page, session  # noqa: F401

MAIL = dict(mail_instance_id='a' * 32, mail_agent_id=7)
OLD = dict(choice='fixture-choice', name='SampleAgent', pane_label='Window 0 · pane 0', revision='fixture-revision')
NEW = dict(OLD, choice='new-choice', revision='new-revision')
READY = "!!field()&&!field().disabled&&!field().readOnly"
# Every word that would ask for a press or look like a failure, in any frame.
WATCH = """window.asked=new Set();{const look=()=>{const text=document.querySelector('#terminal-sheet').innerText;
  for(const word of ['Refresh panes','Pane changed','Preview unavailable','not yet in the record','Terminal unavailable','No selectable'])
   if(text.includes(word))asked.add(word);requestAnimationFrame(look)};look()}0"""


def sent(state, *operations):
    return [(op, body) for op, body in state['calls'] if op in operations]


def leave(js, wait, state, text='Next step'):
    js(WATCH)
    js(f"type({json.dumps(text)});press()")
    wait("S.length===2")
    state['reject_stale_terminal'] = True
    state['targets'] = []


def known(phone, owner=MAIL):  # noqa: F811
    """Open the Reader again on an agent whose Mail identity the roster knows."""
    _, js, wait, state = phone
    state['snapshot']['agents'][0].update(MAIL)
    state['live_identity'] = owner
    js("OrreryMobileAgents.refresh()")
    wait("OrreryMobileIdentity.forName('SampleAgent')?.mail_agent_id===7", 15)


@session
@pytest.mark.parametrize('identity', [False, True], ids=['no-identity', 'identity'])
@pytest.mark.parametrize('new', [NEW, dict(NEW, pane_label='Window 1 · pane 0'), OLD], ids=['pane', 'label', 'same-pane'])
def test_the_reader_goes_on_in_the_new_pane_with_the_draft(phone, page, new, identity):  # noqa: F811
    _, _, _, state = phone
    js, wait = page
    if identity:
        known(phone)
    leave(js, wait, state)
    js("type('One more thing')")
    time.sleep(1)
    # A question that comes up meanwhile belongs to neither the old pane nor this message.
    state['question'] = dict(token='a' * 32, kind='question', harness='claude', mode='other', body='Which?', choices=[], draft_empty=True)
    time.sleep(6)
    js("press();document.querySelector('.reader-question button')?.click()")
    state['question'] = None
    assert not sent(state, 'prepare', 'commit', 'keys', 'interrupt')
    js("finish({ok:true,changes:[]})")
    time.sleep(1.2)  # The next pane is there a moment after the answer.
    state['targets'] = [new]
    began = time.monotonic()
    wait("!document.querySelector('#terminal-review').disabled", 4)
    assert time.monotonic() - began < 2.5
    assert js("field().value") == 'One more thing' and js(READY)
    assert js("[...asked]") == []
    js("press()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert [body['choice'] for _, body in sent(state, 'prepare')] == [new['choice']]


@session
@pytest.mark.parametrize('ok', [True, False])
def test_another_agent_with_the_same_name_gets_nothing(phone, page, ok):  # noqa: F811
    _, _, _, state = phone
    js, wait = page
    known(phone, dict(MAIL, mail_agent_id=8))
    leave(js, wait, state)
    js("type('One more thing')")
    js(f"finish({{ok:{json.dumps(ok)},error:'It could not start',changes:[]}})")
    state['targets'] = [NEW]
    wait("[...asked].includes('Pane changed')", 8)
    assert js("field().readOnly&&field().value.includes('One more thing')")
    js("press()")
    time.sleep(4)
    assert js("document.querySelector('.reader-pane-recovery').textContent") == 'Discard draft and refresh'
    assert not sent(state, 'prepare', 'commit', 'keys')


@session
def test_a_busy_pc_that_needs_12_seconds_to_name_the_agent_is_waited_for(phone, page):  # noqa: F811
    _, _, _, state = phone
    js, wait = page
    known(phone)
    leave(js, wait, state)
    js("type('One more thing')")
    state['identity_delay'] = 12
    state['targets'] = [NEW]
    js("finish({ok:true,changes:[]})")
    time.sleep(10)
    js("press()")
    assert not sent(state, 'prepare')  # Nothing goes before the agent is known.
    wait("!document.querySelector('#terminal-review').disabled", 5)
    assert js("field().value==='One more thing'&&!asked.size")


@session
def test_an_agent_that_came_back_after_a_failure_gets_its_text_back(phone, page):  # noqa: F811
    _, _, _, state = phone
    js, wait = page
    known(phone)
    leave(js, wait, state)
    js("finish({ok:false,error:'It is back on its earlier conversation'})")
    state['targets'] = [NEW]
    wait("!document.querySelector('#terminal-review').disabled", 6)
    assert js("field().value==='Next step'&&!kept()&&said().startsWith('It is back')")


@session
def test_a_failure_without_proof_stops_as_before(phone, page):  # noqa: F811
    _, _, _, state = phone
    js, wait = page
    leave(js, wait, state)
    js("finish({ok:false,error:'It is back on its earlier conversation'})")
    state['targets'] = [NEW]
    wait("[...asked].includes('Pane changed')", 6)
    assert not sent(state, 'prepare', 'commit')


@session
def test_no_pane_comes_after_a_switch(phone, page):  # noqa: F811
    _, _, _, state = phone
    js, wait = page
    leave(js, wait, state)
    js("{const now=Date.now;window.later=0;Date.now=()=>now()+later}finish({ok:true,changes:[]})")
    time.sleep(1.5)
    assert js("[...asked]") == []
    js("later=31000")
    wait("!!document.querySelector('.reader-pane-recovery')", 6)
    state['targets'] = [NEW]
    js("document.querySelector('.reader-pane-recovery').click()")
    wait(READY)


@session
def test_a_page_opened_or_shown_again_in_the_middle_goes_on_too(phone, page):  # noqa: F811
    _, _, _, state = phone
    js, wait = page
    leave(js, wait, state)
    js("OrreryMobileTerminal.open('SampleAgent')")
    time.sleep(1)
    assert js("[...asked].join()+said()").startswith('Switching to')
    js("""window.show=on=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>!on});
      document.dispatchEvent(new Event('visibilitychange'))};show(false);finish({ok:true,changes:[]})""")
    state['targets'] = [NEW]
    time.sleep(1)
    js("show(true)")
    wait(READY, 6)
    js("type('Go on');press()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert js("[...asked]") == [] and sent(state, 'prepare')[-1][1]['choice'] == NEW['choice']


@session
def test_the_name_and_the_open_details_change_at_once(phone, page):  # noqa: F811
    _, _, _, state = phone
    js, wait = page
    agent = state['snapshot']['agents'][0]
    agent.update(model='claude-opus-5-5', model_display='Opus 5.5', harness='claude', effort='high', effort_step=4)
    js("delete roster.model;OrreryMobileAgents.refresh()")
    wait("document.querySelector('.reader-summary').innerText.includes('Opus 5.5')", 15)
    leave(js, wait, state)
    js("document.querySelector('.reader-summary').click()")
    wait("document.querySelector('.reader-detail').hasAttribute('data-open')")
    js("finish({ok:true,changes:[]})")
    state['targets'] = [NEW]
    wait("document.querySelector('.reader-summary').innerText.includes('inkling-2-mini')&&document.querySelector('.reader-summary').innerText.includes('Hermes')", 1)
    # A roster that is still behind does not bring the earlier model back.
    js("window.back=0;{const look=()=>{if(document.querySelector('.reader-summary').innerText.includes('Opus'))back++;requestAnimationFrame(look)};look()}0")
    detail = "document.querySelector('.reader-detail').innerText"
    wait(f"{detail}.includes('inkling-2-mini')&&{detail}.includes('Hermes')")
    time.sleep(5)
    assert js("back") == 0
    # The roster has the last word, also in details that stay open.
    agent.update(model='inkling-2-mini', model_display='Inkling 2 mini', harness='hermes', effort='low', effort_step=1)
    wait(f"{detail}.includes('Inkling 2 mini')&&document.querySelector('.reader-summary').innerText.includes('Inkling 2 mini')", 6)


@session
def test_a_second_switch_keeps_everything_that_was_shown(phone, page):  # noqa: F811
    _, _, _, state = phone
    js, wait = page

    def say(ident, text, minute, model):
        return dict(id=ident, kind='text', role='assistant', text=text, ts=f'2026-01-01T08:{minute}:00Z', model=model)
    first, second = say('past.1.a', 'On the first', 10, 'first-model'), say('b', 'On the second', 20, 'second-model')
    state['events'] = [first, second]
    text = "document.querySelector('#conversation').textContent"
    wait(f"{text}.includes('On the second')", 15)
    leave(js, wait, state)
    state['error'] = 'history_changed'
    time.sleep(6)
    state['error'] = ''
    state['events'], state['older'] = [say('c', 'On the third', 30, 'third-model')], 'a' * 32
    state['conversation_pages'] = {'a' * 32: dict(events=[dict(second, id='past.2.b')], older='b' * 32),
                                   'b' * 32: dict(events=[first], older=None)}
    state['targets'] = [NEW]
    js("finish({ok:true,changes:[]})")
    wait(f"{text}.includes('On the third')", 3)
    assert js(f"{text}.includes('On the first')&&{text}.includes('On the second')")
    assert js("[...document.querySelectorAll('.conversation-switched')].map(n=>n.textContent)") == [
        'first-model → second-model', 'second-model → third-model']
    assert js("document.querySelector('.conversation-older').hidden")


def test_a_switch_made_on_the_pc_still_stops_for_a_press(phone):  # noqa: F811
    _, js, wait, state = phone
    known(phone)
    wait("document.querySelector('#terminal-text')?.disabled===false")
    js("window.field=()=>document.querySelector('#terminal-text');field().value='Keep these words';field().dispatchEvent(new Event('input',{bubbles:true}))")
    state['reject_stale_terminal'] = True
    state['snapshot']['agents'][0].update(model='gpt-6-luna', harness='codex')
    state['targets'] = [NEW]
    wait("document.querySelector('.terminal-message').textContent.startsWith('Pane changed')", 25)
    js("OrreryMobileAgents.refresh()")
    time.sleep(4)
    assert js("[field().readOnly,field().value,document.querySelector('.reader-pane-recovery').textContent]") == [
        True, 'Keep these words', 'Discard draft and refresh']
    assert not sent(state, 'prepare', 'commit', 'keys')
