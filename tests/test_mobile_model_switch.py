"""Continuing an agent on another model from the phone, against the private browser fixture."""
import json
import os
import time

import pytest

from dashboard import server
from dashboard.mobile_projection import project_agent
from dashboard.mobile_spawn import MobileSpawn
from mobile_reader_browser import READY_APPROVAL, phone  # noqa: F401
from test_mobile_input_question import claude_question
from test_mobile_spawn import local_catalog

HOOK = """window.S=[];window.roster={act_state:'wait',model:'claude-opus-5-5',provider:'anthropic'};
  {const real=OrreryMobileProfile.agent;OrreryMobileProfile.agent=name=>{const row=real(name);return row&&{...row,...roster}};
   const fetched=window.fetch;window.fetch=async(url,options)=>{
    const body=String(url)==='/view/terminal/session'&&JSON.parse(options.body);
    if(body?.action!=='switch')return fetched(url,options);
    S.push(body.value);const reply=value=>new Response(JSON.stringify({contract,epoch:body.epoch,...value}));
    if(body.value.check_only)return reply({ok:true,seen:'s1',kept:12,total:12,changes:[{code:'no_approval'}]});
    return new Promise((done,lost)=>{window.finish=value=>done(reply(value));window.lose=()=>lost(new TypeError('gone'))});}}
  window.said=()=>{const line=document.querySelector('.switch-line');return !line||line.hidden?'':line.innerText.replace(/\\s+/g,' ')};
  window.kept=()=>document.querySelector('.switch-kept')?.textContent;
  window.field=()=>document.querySelector('#terminal-text');
  window.type=text=>{field().value=text;field().dispatchEvent(new Event('input'))};
  window.press=()=>document.querySelector('#terminal-review').click();0"""


@pytest.fixture
def page(phone):  # noqa: F811
    _, js, wait, state = phone
    state['spawn_catalog'] = MobileSpawn(local_catalog, None, None).catalog('fixture', configurable=True)
    wait("!!document.querySelector('.reader-session-trigger')")
    js("fetch('/view/terminal').then(r=>r.json()).then(value=>{window.contract=value.contract})")
    js(HOOK)
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!!document.querySelector('.spawn-provider-tab[aria-label=Local]')")
    assert js("document.querySelector('#spawn-switch-use').disabled") is True
    js("document.querySelector('.spawn-provider-tab[aria-label=Local]').click()")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    assert js("S.length===0&&document.querySelector('#spawn-settings').open&&!document.querySelector('#spawn-sheet').open")
    js("document.querySelector('#spawn-switch-use').click()")
    wait("said().includes('messages')")
    return js, wait


session = pytest.mark.parametrize('phone', [{'session': True, 'block_quota': True}], indirect=True)


@session
@pytest.mark.parametrize("launch", [False, True], ids=["switch", "new-agent"])
def test_immediate_reopen_keeps_the_new_catalog(phone, launch):
    _, js, wait, state = phone
    state['spawn_catalog'] = MobileSpawn(local_catalog, None, None).catalog('fixture', configurable=True)
    wait("!!document.querySelector('.reader-session-trigger')")
    if launch:
        js("OrreryMobileTerminal.close()")
        open_picker = "document.querySelector('#mobile-new-agent').click()"
        dialog, close = 'spawn-sheet', 'spawn-close'
    else:
        js(HOOK)
        open_picker = """document.querySelector('.reader-summary').click();
            document.querySelector('.reader-detail-row[aria-label=Model] button').click()"""
        dialog, close = 'spawn-settings', 'spawn-settings-close'
    js(open_picker)
    wait("!!document.querySelector('.spawn-provider-tab')")
    # Reopen in the same task, keeping the second fetch pending until close fires.
    js(f"""(async()=>{{
        const closed=new Promise(done=>document.getElementById('{dialog}').addEventListener('close',done,{{once:true}}));
        const real=window.fetch;
        window.fetch=async(url,options)=>{{
            if(String(url)==='/view/spawn'){{window.catalogSignal=options.signal;await closed;}}
            return real(url,options);
        }};
        document.getElementById('{close}').click();
        {open_picker};
        await closed;
    }})()""")
    assert js("window.catalogSignal?.aborted") is False
    if launch:
        wait("!document.querySelector('#spawn-editor').hidden")
        js("document.querySelector('#spawn-model-chip').click()")
    wait("!!document.querySelector('.spawn-provider-tab[aria-label=Local]')")
    js("document.querySelector('.spawn-provider-tab[aria-label=Local]').click()")
    if not launch:
        wait("!document.querySelector('#spawn-switch-use').disabled")


@session
def test_choice_waits_for_the_message_and_a_failure_gives_the_text_back(page):
    js, wait = page
    assert js("said()") == "Next inkling-2-mini (URL 1) All 12 messages go to a local model · No approval prompts ↩"
    assert js("S[0]") == {'provider': 'strata-epyc', 'model': 'inkling-2-mini', 'harness': 'hermes', 'url_index': 0,
                          'check_only': True}
    js("type('Next step');press()")
    wait("S.length===2")
    assert js("S[1].message==='Next step'&&S[1].seen==='s1'&&!('check_only' in S[1])&&field().value===''&&said().startsWith('Switching to inkling-2-mini (URL 1), 0:0')")
    # The conversation shows no loading of its own beside this line.
    assert js("OrreryMobileTerminal.switchingModel(OrreryMobileTerminal.current())")
    js("type('One more thing');press()")
    assert js("S.length===2&&field().value==='One more thing'")
    js("finish({ok:false,error:'It is back on its earlier conversation'})")
    wait("said().startsWith('It is back on its earlier conversation')")
    assert js("field().value") == 'Next step\n\nOne more thing'


@session
def test_message_during_a_reply_waits_and_can_be_taken_back(page):
    js, wait = page
    js("roster.act_state='work';type('After that');press()")
    assert js("S.length===1&&said().includes('After this reply, all 12 messages')")
    js("document.querySelector('.switch-action').click()")
    assert js("said()===''&&field().value==='After that'&&S.length===1")


@session
def test_lost_answer_is_settled_by_the_roster(page):
    js, wait = page
    assert js("field().placeholder==='Continue'&&!document.querySelector('#terminal-review').disabled")
    js("press()")
    wait("S.length===2")
    js("lose()")
    assert js("new Promise(done=>setTimeout(()=>done(said().startsWith('Switching to')),300))")
    js("roster.model='inkling-2-mini'")
    wait("said()===''")
    assert js("S.length") == 2


@session
def test_no_call_is_offered_to_an_agent_that_is_being_switched(phone, page):  # noqa: F811
    js, wait = page
    phone[3]['snapshot']['agents'][0]['act_state'] = 'wait'  # A working agent has Stop in this place.
    js("void OrreryMobileAgents.refresh?.()")
    wait("document.querySelector('#terminal-stop').hidden", timeout=20)
    js("type('Next step');press()")
    wait("S.length===2")
    shown = "[...document.querySelectorAll('.voice-call,#terminal-review,#terminal-stop')].filter(b=>b.getClientRects().length).map(b=>b.id||'call').join()"
    assert js(f"new Promise(done=>setTimeout(()=>done({shown}),1500))") == 'terminal-review'
    js("finish({ok:true,changes:[]})")
    wait(f"said()===''&&{shown}==='call'")


@session
def test_lost_answer_never_proves_that_a_message_arrived(page):
    js, wait = page
    js("type('Next step');press()")
    wait("S.length===2")
    js("lose();roster.model='inkling-2-mini'")
    wait("said().startsWith('Could not confirm the switch')")
    assert js("S.length===2&&field().value==='Next step'")
    js("roster.model='claude-opus-5-5'")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!!document.querySelector('.spawn-provider-tab[aria-label=Local]')")
    assert js("document.querySelector('#spawn-switch-use').disabled") is True
    js("document.querySelector('.spawn-provider-tab[aria-label=Local]').click()")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    js("document.querySelector('#spawn-switch-use').click()")
    wait("said().includes('messages')")
    js("press()")
    wait("!!document.querySelector('.terminal-confirm')||S.filter(value=>value.message).length>1")
    assert js("S.filter(value=>value.message).length") == 1
    js("document.querySelector('.terminal-confirm').click()")
    wait("S.filter(value=>value.message).length===2")


@session
def test_a_longer_conversation_is_sent_once_more(page):
    js, wait = page
    js("type('Next step');press()")
    wait("S.length===2")
    js("finish({ok:false,error:'More messages now',count_only:true,seen:'s2'})")
    wait("S.length===3")
    assert js("S[2].seen==='s2'&&S[2].message==='Next step'&&said().startsWith('Switching to')")
    js("finish({ok:false,error:'The session changed'})")
    wait("said().startsWith('The session changed')")
    assert js("S.length===3&&field().value==='Next step'")


@session
def test_an_option_answers_the_question_and_does_not_switch(phone, page):  # noqa: F811
    js, wait = page
    state = phone[3]
    state['question'] = claude_question(dict(id=1, label='Option A'), dict(id=2, label='Option B'))
    wait("document.querySelectorAll('.reader-question-choice').length===2", timeout=10)
    js("document.querySelector('.reader-question-choice[data-choice=\"1\"]').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert [op for op, _ in state['calls'] if op in ('prepare', 'commit')] == ['prepare', 'commit']
    assert state['draft'] == 'Option A'
    assert js("S.length") == 1


@session
def test_a_waiting_message_is_kept_when_choosing_again(page):
    js, wait = page
    js("roster.act_state='work';type('After that');press()")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    assert js("document.querySelector('#spawn-settings').open") is False
    js("roster.act_state='wait'")
    wait("S.length===2")
    assert js("S[1].message") == 'After that'


@session
def test_a_reload_returns_the_waiting_message_without_sending_it(page):
    js, wait = page
    js("roster.act_state='work';type('After that');press()")
    js("window.before=true;setTimeout(()=>location.reload(),0)")
    wait("!window.before&&document.querySelector('.switch-line')?.textContent.startsWith('The page was reloaded')", timeout=15)
    js(HOOK)
    wait("kept()==='After that'")
    assert js("new Promise(done=>setTimeout(()=>done(S.length+field().value),1500))") == '0'


@session
def test_after_a_failure_another_pane_gets_the_text_only_to_copy(phone, page):  # noqa: F811
    js, wait = page
    js("type('Next step');press()")
    wait("S.length===2")
    js("finish({ok:false,error:'Codex could not start'})")
    wait("field().value==='Next step'&&!kept()")
    phone[3]['targets'] = [dict(choice='another-choice', name='SampleAgent', pane_label='Window 0 · pane 0', revision='another-revision')]
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("kept()==='Next step'&&!field().disabled")
    assert js("new Promise(done=>setTimeout(()=>done(field().value),1300))") == ''
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    assert js("document.querySelector('#spawn-settings').open") is False and js("kept()") == 'Next step'
    js("[...document.querySelectorAll('.switch-action')].at(-1).click()")
    wait("!kept()&&said()===''")


@session
def test_only_dismissing_removes_the_text_kept_to_copy(phone, page):  # noqa: F811
    js, wait = page
    js("type('Go on');press()")
    wait("S.length===2")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("said().startsWith('Switching to')&&!field().disabled")
    js("finish({ok:false,error:'Codex could not start'})")
    wait("kept()==='Go on'&&field().value===''")
    js("type('Go on is wrong')")
    wait("!document.querySelector('#terminal-review').disabled", 2)  # The pane is looked at again first.
    js("press()")
    wait("document.body.textContent.includes('Sent to terminal')||!!document.querySelector('.reader-receipt.accepted')")
    assert js("new Promise(done=>setTimeout(()=>done(kept()),1300))") == 'Go on'
    js("[...document.querySelectorAll('.switch-action')].at(-1).click()")
    wait("!kept()&&said()===''")


@session
def test_a_reconnect_does_not_add_the_returned_text_again(phone, page):  # noqa: F811
    js, wait = page
    js("type('Next step');press()")
    wait("S.length===2")
    js("finish({ok:false,error:'Codex could not start'})")
    wait("field().value==='Next step'")
    state = phone[3]
    before = len([1 for operation, _ in state['calls'] if operation == 'targets'])
    state['preview_error'] = True
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline and len([1 for operation, _ in state['calls'] if operation == 'targets']) == before:
        time.sleep(.1)
    assert len([1 for operation, _ in state['calls'] if operation == 'targets']) > before
    state['preview_error'] = False
    assert js("new Promise(done=>setTimeout(()=>done(field().value),2500))") == 'Next step'


@session
def test_a_waiting_switch_goes_on_while_another_agent_is_open(page):
    js, wait = page
    js("roster.act_state='work';type('After that');press();OrreryMobileTerminal.open('OtherAgent')")
    wait("OrreryMobileTerminal.current()==='OtherAgent'&&!!field()")
    js("roster.act_state='wait'")
    wait("S.length===2")
    assert js("S[1].message==='After that'&&OrreryMobileTerminal.current()==='OtherAgent'")
    js("finish({ok:false,error:'Codex could not start'})")
    assert js("new Promise(done=>setTimeout(()=>done(field().value+said()),300))") == ''
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("said().startsWith('Codex could not start')&&kept()==='After that'&&field().value===''")
    assert js("S.length") == 2


CLOCKS = """{const set=window.setInterval,clear=window.clearInterval;window.clocks=new Set();
  window.setInterval=(run,ms,...rest)=>{const id=set(run,ms,...rest);if(ms===1000)clocks.add(id);return id};
  window.clearInterval=id=>{clocks.delete(id);clear(id)}}"""


@session
def test_a_usage_limit_shows_with_the_roster_and_needs_no_clock(phone):  # noqa: F811
    _, js, wait, state = phone
    js(CLOCKS)
    js(HOOK)
    wait("!!document.querySelector('.switch-line')", timeout=15)
    agent = state['snapshot']['agents'][0]
    for shown in (True, False):
        agent['usage_limit'] = shown
        # Shown as soon as the roster arrives, not at a later tick.
        assert js("OrreryMobileAgents.refresh().then(()=>new Promise(done=>setTimeout(()=>done(said().startsWith('Usage limit reached')),50)))") is shown
    assert js("clocks.size") == 0


@session
def test_a_usage_limit_ask_row_switches_with_the_message(page):  # noqa: F811
    js, wait = page
    js("Object.assign(roster,{act_state:'ask',usage_limit:true})")
    js("type('Next step');press()")
    wait("S.length===2")
    assert js("S[1].message==='Next step'&&!('check_only' in S[1])")
    assert js("said().startsWith('Switching to')&&field().value===''")


@session
@pytest.mark.parametrize('prompt', ['question', 'approval'])
def test_a_usage_limit_with_a_terminal_prompt_still_switches(phone, page, prompt):  # noqa: F811
    js, wait = page
    state = phone[3]
    js("Object.assign(roster,{act_state:'ask',usage_limit:true})")
    if prompt == 'question':
        state['question'] = claude_question(dict(id=1, label='Option A'), dict(id=2, label='Option B'))
        wait("!!document.querySelector('.reader-question-choice')", timeout=10)
    else:
        state['approval'] = dict(READY_APPROVAL)
        wait("document.querySelector('.reader-question')?.textContent.includes('Approval needed')", timeout=10)
    js("type('Next step');press()")
    wait("S.length===2")
    assert js("S[1].message==='Next step'&&!('check_only' in S[1])")
    assert [op for op, _ in state['calls'] if op in ('prepare', 'commit')] == []


@session
def test_a_real_approval_still_answers_instead_of_switching(phone, page):  # noqa: F811
    js, wait = page
    state = phone[3]
    state['approval'] = dict(READY_APPROVAL)
    wait("document.querySelectorAll('.reader-question-choice').length===2", timeout=10)
    js("document.querySelector('.reader-question-choice[data-choice=\"1\"]').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert js("S.every(value=>!value.message)&&S.length===1")
    assert [op for op, _ in state['calls'] if op in ('prepare', 'commit')] == ['prepare', 'commit']
    assert state['draft'] == 'Yes'


@session
def test_a_real_approval_card_button_never_switches_with_a_stale_usage_limit(phone, page):  # noqa: F811
    js, wait = page
    state = phone[3]
    js("Object.assign(roster,{usage_limit:true})")
    js("type('Keep this draft')")
    state['approval'] = dict(READY_APPROVAL)
    wait("document.querySelectorAll('.reader-question-choice').length===2", timeout=10)
    before = js("S.length")
    js("document.querySelector('.reader-question-choice[data-choice=\"1\"]').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert js("S.length") == before and js("S.every(value=>!value.message)") is True
    assert [op for op, _ in state['calls'] if op in ('prepare', 'commit')] == ['prepare', 'commit']
    assert state['draft'] == 'Yes'
    js("document.querySelector('[aria-label=Terminal]')?.click()")
    wait("!!field()")
    assert js("field().value") == 'Keep this draft'


@session
def test_a_message_sent_while_checking_waits_for_another_press(page):  # noqa: F811
    js, wait = page
    js("Object.assign(roster,{act_state:'ask',usage_limit:true})")
    js("""(()=>{const real=window.fetch;window.gateCheck=true;window.fetch=(url,options)=>{
      const body=String(url)==='/view/terminal/session'&&JSON.parse(options.body);
      if(window.gateCheck&&body?.value?.check_only){
        window.gateCheck=false;
        return new Promise(resolve=>{window.releaseCheck=()=>real(url,options).then(resolve)});
      }
      return real(url,options);
    }})()""")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!!document.querySelector('.spawn-provider-tab[aria-label=Local]')")
    js("document.querySelector('.spawn-provider-tab[aria-label=Local]').click()")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    js("document.querySelector('#spawn-switch-use').click()")
    wait("said().includes('Next ')&&said().includes('…')")
    before = js("S.length")
    js("type('While checking');press()")
    assert js("new Promise(done=>setTimeout(()=>done([S.length,field().value]),300))") == [before, 'While checking']
    js("releaseCheck()")
    wait("!said().includes('…')&&said().startsWith('Next ')")
    assert js("S.length") == before + 1 and js("field().value") == 'While checking'
    js("press()")
    wait("S.some(value=>value.message==='While checking')")
    assert js("said().startsWith('Switching to')&&field().value===''")
    js("finish({ok:true,changes:[]})")


@session
def test_a_failed_check_keeps_the_text_typed_while_checking(page):  # noqa: F811
    js, wait = page
    js("Object.assign(roster,{act_state:'ask',usage_limit:true})")
    js("""(()=>{const real=window.fetch;window.gateCheck=true;window.fetch=(url,options)=>{
      const body=String(url)==='/view/terminal/session'&&JSON.parse(options.body);
      if(window.gateCheck&&body?.value?.check_only){
        window.gateCheck=false;
        return new Promise(resolve=>{window.releaseCheck=()=>resolve(new Response(
          JSON.stringify({contract,epoch:body.epoch,ok:false,error:'This agent cannot switch right now'})))});
      }
      return real(url,options);
    }})()""")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!!document.querySelector('.spawn-provider-tab[aria-label=Local]')")
    js("document.querySelector('.spawn-provider-tab[aria-label=Local]').click()")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    js("document.querySelector('#spawn-switch-use').click()")
    wait("said().includes('Next ')&&said().includes('…')")
    js("type('While checking');press()")
    js("releaseCheck()")
    wait("said().startsWith('This agent cannot switch right now')")
    assert js("field().value") == 'While checking'
    assert js("S.every(value=>!value.message)") is True


@session
def test_the_clock_runs_only_while_the_time_of_a_switch_is_shown(page):
    js, wait = page
    js(CLOCKS)
    js("type('Next step');press()")
    wait("S.length===2&&said().includes('0:02')")
    assert js("clocks.size") == 1
    js("OrreryMobileTerminal.close()")
    wait("clocks.size===0")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("said().startsWith('Switching to')&&clocks.size===1", timeout=15)
    js("finish({ok:true,changes:[]})")
    wait("said()===''&&clocks.size===0")


@session
def test_the_end_of_a_reply_changes_the_line_with_the_roster(phone, page):  # noqa: F811
    js, wait = page
    agent = phone[3]['snapshot']['agents'][0]
    js("delete roster.act_state")
    for act, after in (('work', True), ('wait', False)):
        agent['act_state'] = act
        assert js("OrreryMobileAgents.refresh().then(()=>new Promise(done=>setTimeout(()=>done(said().includes('After this reply')),50)))") is after


def test_demo_covers_the_line_between_two_models(phone):  # noqa: F811
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    _, js, wait, state = phone
    state['events'] = [dict(id='past.1.a', kind='text', role='assistant', model='Orchid-7b', text='Before', ts='2026-01-01T08:45:00Z'),
                       dict(id='b', kind='text', role='assistant', model='gpt-6.2-sol', text='After', ts='2026-01-01T08:46:00Z')]
    line = "document.querySelector('.conversation-switched')?.textContent"
    wait(line + "==='Orchid-7b → gpt-6.2-sol'", timeout=15)
    state['demo'] = dict(version=1, supported=True, on=True, words=['Orchid'], identity=dict(users=['mira'], hosts=['mira-node']))
    js('OrreryMobileDemo.refresh()')
    wait(line + "==='******-7b → gpt-6.2-sol'")


def test_only_a_usage_limit_is_marked_for_the_phone():
    row = dict(name='SampleAgent', running=True, category='agent', act_state='stalled', stall_reason_code='usage_limit')
    assert project_agent(row)['usage_limit'] is True
    assert 'usage_limit' not in project_agent({**row, 'stall_reason_code': 'unknown'})
    assert 'usage_limit' not in project_agent({**row, 'act_state': 'wait'})


def _multi_provider_catalog():
    return {
        'providers': [
            {
                'id': 'claude', 'label': 'Claude', 'efforts': ['low', 'high'], 'effort_default': 'high',
                'models': [
                    {'id': 'claude-opus-4-6', 'overflow': True},
                    {'id': 'claude-opus-5-5', 'default': True},
                    {'id': 'claude-sonnet-4-5'},
                ],
                'harnesses': [{'id': 'claude-code', 'label': 'Claude Code', 'available': True, 'default': True}],
            },
            {
                'id': 'codex', 'label': 'Codex', 'efforts': ['low', 'high'], 'effort_default': 'high',
                'models': [
                    {'id': 'gpt-5-codex', 'default': True},
                    {'id': 'gpt-5-codex-mini'},
                ],
                'harnesses': [{'id': 'codex-cli', 'label': 'Codex CLI', 'available': True, 'default': True}],
            },
            {
                'id': 'gemini', 'label': 'Gemini', 'efforts': ['low', 'high'], 'effort_default': 'high',
                'capabilities': {'effort_required': True, 'standalone': True},
                'models': [
                    {'id': 'gemini-3-pro-low', 'default': True},
                    {'id': 'gemini-3-pro-high'},
                    {'id': 'gemini-3-pro-image-low'},
                ],
                'harnesses': [{'id': 'antigravity', 'label': 'Antigravity', 'available': True, 'default': True}],
            },
            {
                'id': 'deepseek', 'label': 'DeepSeek',
                'models': [
                    {'id': 'deepseek-chat', 'default': True},
                    {'id': 'deepseek-v4.1-flash'},
                ],
                'harnesses': [
                    {'id': 'dsh', 'label': 'dsh', 'available': True, 'default': True},
                    {'id': 'hermes', 'label': 'Hermes', 'available': True},
                ],
            },
            {
                'id': 'opencode-go', 'label': 'OpenCode Go', 'workspace_restricted': True, 'relayed': True,
                'models': [
                    {'id': 'opencode-go-default', 'default': True},
                    {'id': 'deepseek-v4.1-flash'},
                ],
                'harnesses': [
                    {'id': 'dsh', 'label': 'dsh', 'available': True, 'default': True},
                    {'id': 'hermes', 'label': 'Hermes', 'available': True},
                ],
            },
            {
                'id': 'strata-epyc', 'label': 'Fixture connection', 'locality': 'local',
                'models': [
                    {'id': 'first-local', 'url_index': 0, 'url_key': 'b' * 64},
                    {'id': 'inkling-2-mini', 'url_index': 0, 'url_key': 'a' * 64},
                ],
                'harnesses': [
                    {'id': 'hermes', 'label': 'Hermes', 'available': True, 'default': True},
                    {'id': 'dsh', 'label': 'dsh', 'available': True},
                ],
            },
        ],
        'dirs': [{'path': '/workspace', 'label': 'Workspace'}],
    }


@session
def test_picker_opens_on_current_provider_and_model_across_providers(phone):  # noqa: F811
    import base64
    import json
    from pathlib import Path

    client, js, wait, state = phone
    state['spawn_catalog'] = MobileSpawn(_multi_provider_catalog, None, None).catalog('fixture', configurable=True)
    wait("!!document.querySelector('.reader-session-trigger')")
    js("fetch('/view/terminal').then(r=>r.json()).then(value=>{window.contract=value.contract})")
    js(HOOK)
    # (roster dict, expected tab label, expected checked label, expected submitted provider, expected submitted model)
    cases = [
        # Claude non-default & older overflow
        (dict(provider='anthropic', locality=None, harness='claude', model='claude-sonnet-4-5'),
         'Claude', 'claude-sonnet-4-5', 'claude', 'claude-sonnet-4-5'),
        (dict(provider='anthropic', locality=None, harness='claude', model='claude-opus-4-6'),
         'Claude', 'claude-opus-4-6', 'claude', 'claude-opus-4-6'),
        # Local (projected local row) for dsh and hermes, switched away from Claude
        (dict(provider='local', locality='local', harness='dsh', model='inkling-2-mini'),
         'Local', 'inkling-2-mini (URL 1)', 'strata-epyc', 'inkling-2-mini'),
        (dict(provider='local', locality='local', harness='hermes', model='inkling-2-mini'),
         'Local', 'inkling-2-mini (URL 1)', 'strata-epyc', 'inkling-2-mini'),
        # Remote peer Local row keeps raw backend id in provider with locality='local'
        (dict(provider='strata-epyc', locality='local', harness='dsh', model='inkling-2-mini'),
         'Local', 'inkling-2-mini (URL 1)', 'strata-epyc', 'inkling-2-mini'),
        # Codex non-default
        (dict(provider='openai', locality=None, harness='codex', model='gpt-5-codex-mini'),
         'Codex', 'gpt-5-codex-mini', 'codex', 'gpt-5-codex-mini'),
        # Antigravity effort-grouped model (must not match gemini-3-pro-image)
        (dict(provider='google', locality=None, harness='antigravity', model='gemini-3-pro-high'),
         'Gemini', 'gemini-3-pro', 'gemini', 'gemini-3-pro-low'),
        # Shared model ID must stay inside its own provider tab (opencode-go vs deepseek)
        (dict(provider='opencode-go', locality=None, harness='dsh', model='deepseek-v4.1-flash'),
         'OpenCode Go', 'deepseek-v4.1-flash', 'opencode-go', 'deepseek-v4.1-flash'),
        (dict(provider='deepseek', locality=None, harness='hermes', model='deepseek-v4.1-flash'),
         'DeepSeek', 'deepseek-v4.1-flash', 'deepseek', 'deepseek-v4.1-flash'),
        # Switched back to Claude
        (dict(provider='anthropic', locality=None, harness='claude', model='claude-opus-5-5'),
         'Claude', 'claude-opus-5-5', 'claude', 'claude-opus-5-5'),
    ]
    capture = os.environ.get('ORRERY_MODEL_MENU_CAPTURE')
    for idx, (row, want_tab, want_label, want_provider, want_model) in enumerate(cases):
        js(f"window.roster={{act_state:'wait',...{json.dumps(row)}}}")
        js("document.querySelector('.reader-summary').click()")
        js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
        wait("!document.querySelector('#spawn-switch-use').disabled")
        got = js("""({
          tab: document.querySelector('.spawn-provider-tab[aria-pressed="true"]')?.getAttribute('aria-label'),
          label: document.querySelector('.spawn-model-choice input:checked + .spawn-model-label')?.textContent,
          overflowOpen: document.querySelector('.spawn-model-overflow')?.open ?? null,
        })""")
        assert got['tab'] == want_tab, (idx, row, got)
        assert got['label'] == want_label, (idx, row, got)
        if row['model'] == 'claude-opus-4-6':
            assert got['overflowOpen'] is True
        if capture and row.get('provider') == 'local' and row.get('harness') == 'dsh':
            js("new Promise(done=>setTimeout(done,600))")
            shot = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
            Path(capture).write_bytes(base64.b64decode(shot['data']))
        before = js("S.length")
        js("document.querySelector('#spawn-switch-use').click()")
        wait(f"S.length==={before + 1}")
        sent = js(f"S[{before}]")
        assert sent['provider'] == want_provider and sent['model'] == want_model, (idx, row, sent)
        js("document.querySelector('.switch-action')?.click()")


@session
def test_picker_starts_on_the_effort_the_agent_has_now(phone):  # noqa: F811
    _, js, wait, state = phone
    state['spawn_catalog'] = MobileSpawn(_multi_provider_catalog, None, None).catalog('fixture', configurable=True)
    wait("!!document.querySelector('.reader-session-trigger')")
    js("fetch('/view/terminal').then(r=>r.json()).then(value=>{window.contract=value.contract})")
    js(HOOK)
    effort = "document.querySelector('#spawn-effort').value"
    choose = "[...document.querySelectorAll('.spawn-model-choice')].find(row=>row.textContent.includes('%s')).querySelector('input').click()"
    for now, shown in (('low', 'low'), ('default', ''), ('ultra', ''), (None, '')):
        js(f"window.roster={{act_state:'wait',provider:'anthropic',harness:'claude',model:'claude-sonnet-4-5',effort:{json.dumps(now)}}}")
        js("document.querySelector('.reader-summary').click()")
        js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
        wait("!document.querySelector('#spawn-switch-use').disabled")
        assert js(effort) == shown
        js(choose % 'claude-opus-5-5')
        assert js(effort) == ''
        js(choose % 'claude-sonnet-4-5')
        assert js(effort) == shown
        js("document.querySelector('#spawn-effort').value='';document.querySelector('#spawn-effort').onchange()")
        js("document.querySelector('#spawn-switch-use').click()")
        wait("said().includes('messages')")
        assert js("'effort' in S.at(-1)") is False  # The person can still go back to the default.
        js("document.querySelector('.switch-action').click()")


@session
def test_picker_starts_on_the_harness_the_agent_runs_on(phone):  # noqa: F811
    _, js, wait, state = phone
    source = _multi_provider_catalog()
    deepseek = next(row for row in source['providers'] if row['id'] == 'deepseek')
    deepseek['models'].append({'id': 'deepseek-dsh-only', 'harnesses': deepseek['harnesses'][:1]})
    state['spawn_catalog'] = MobileSpawn(lambda: source, None, None).catalog('fixture', configurable=True)
    wait("!!document.querySelector('.reader-session-trigger')")
    js("fetch('/view/terminal').then(r=>r.json()).then(value=>{window.contract=value.contract})")
    js(HOOK)
    harness = "document.querySelector('#spawn-harness').value"
    choose = "[...document.querySelectorAll('.spawn-model-choice')].find(row=>row.textContent.includes('%s')).querySelector('input').click()"

    def opened(name):
        js(f"window.roster={{act_state:'wait',provider:'deepseek',harness:'{name}',model:'deepseek-v4.1-flash'}}")
        js("document.querySelector('.reader-summary').click()")
        js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
        wait("!document.querySelector('#spawn-switch-use').disabled")
    before = js(harness)
    opened('hermes')
    assert js(harness) == 'hermes'
    js(choose % 'deepseek-dsh-only')  # Hermes cannot run this one.
    assert js(harness) == 'dsh'
    js(choose % 'deepseek-chat')
    assert js(harness) == 'hermes'
    js("{const box=document.querySelector('#spawn-harness');box.value='dsh';box.onchange()}")
    js(choose % 'deepseek-v4.1-flash')
    assert js(harness) == 'dsh'  # What the person picked stays.
    js("document.querySelector('#spawn-switch-use').click()")
    wait("said().includes('messages')")
    assert js("S.at(-1).harness") == 'dsh'
    js("document.querySelector('.switch-action').click()")
    opened('hermes')
    js("document.querySelector('#spawn-switch-use').click()")
    wait("said().includes('messages')")
    assert js("S.at(-1).harness") == 'hermes'
    assert js(harness) == before  # A new agent still starts where it did.


@session
def test_picker_starts_on_the_harness_of_an_agent_on_another_machine(phone):  # noqa: F811
    _, js, wait, state = phone
    state['spawn_catalog'] = MobileSpawn(_multi_provider_catalog, None, None).catalog('fixture', configurable=True)
    row = server._format_peer_snapshot_agent(
        dict(name='SampleAgent', running=True, act_state='wait', provider='deepseek', program='hermes', harness_kind='hermes',
             model='deepseek-v4.1-flash'),
        dict(id='peer-1', name='Peer Fixture', slug='peer-fixture', glyph='P', glyph_id='p', pattern_id='dots', peer_id='peer-1',
             mail_instance_id='b' * 32), is_local=False, directory_stale=False)
    shown = {key: row.get(key) for key in ('provider', 'harness', 'harness_kind', 'model', 'act_state')}
    wait("!!document.querySelector('.reader-session-trigger')")
    js("fetch('/view/terminal').then(r=>r.json()).then(value=>{window.contract=value.contract})")
    js(HOOK)
    js(f"window.roster={json.dumps(shown)}")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    assert js("document.querySelector('#spawn-harness').value") == 'hermes'
    js("document.querySelector('#spawn-switch-use').click()")
    wait("said().includes('messages')")
    assert js("S.at(-1).harness") == 'hermes'


@session
def test_missing_provider_leaves_use_disabled_until_person_picks_a_tab(phone):  # noqa: F811
    _, js, wait, state = phone
    state['spawn_catalog'] = MobileSpawn(local_catalog, None, None).catalog('fixture', configurable=True)
    wait("!!document.querySelector('.reader-session-trigger')")
    js("fetch('/view/terminal').then(r=>r.json()).then(value=>{window.contract=value.contract})")
    js(HOOK)
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!!document.querySelector('.spawn-provider-tab')")
    got = js("""({
      pressed: document.querySelector('.spawn-provider-tab[aria-pressed="true"]')?.getAttribute('aria-label') ?? null,
      checked: !!document.querySelector('.spawn-model-choice input:checked'),
      disabled: document.querySelector('#spawn-switch-use').disabled,
    })""")
    assert got == {'pressed': None, 'checked': False, 'disabled': True}
    js("document.querySelector('#spawn-switch-use').click()")
    assert js("S.length") == 0
    js("document.querySelector('.spawn-provider-tab[aria-label=Local]').click()")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    assert js("document.querySelector('.spawn-provider-tab[aria-pressed=\"true\"]').getAttribute('aria-label')") == 'Local'
    js("document.querySelector('#spawn-switch-use').click()")
    wait("S.length===1")
    assert js("S[0].provider==='strata-epyc'&&S[0].model==='inkling-2-mini'")


@session
def test_search_hiding_selected_model_disables_use_until_visible_choice(phone):  # noqa: F811
    _, js, wait, state = phone
    state['spawn_catalog'] = MobileSpawn(_multi_provider_catalog, None, None).catalog('fixture', configurable=True)
    wait("!!document.querySelector('.reader-session-trigger')")
    js("fetch('/view/terminal').then(r=>r.json()).then(value=>{window.contract=value.contract})")
    js(HOOK)
    js("window.roster={act_state:'wait',provider:'anthropic',locality:null,harness:'claude',model:'claude-sonnet-4-5'}")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    set_search = "q=>{const el=document.querySelector('#spawn-model-search');el.value=q;el.dispatchEvent(new Event('input'))}"
    js(f"({set_search})('opus')")
    assert js("!document.querySelector('.spawn-model-choice input:checked')")
    assert js("document.querySelector('#spawn-switch-use').disabled") is True
    js("document.querySelector('#spawn-switch-use').click()")
    assert js("S.length") == 0
    js("[...document.querySelectorAll('.spawn-model-choice')].find(el=>el.textContent.includes('claude-opus-5-5')).querySelector('input').click()")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    js(f"({set_search})('zzzz-no-match')")
    assert js("document.querySelector('#spawn-switch-use').disabled") is True
    js("document.querySelector('#spawn-switch-use').click()")
    assert js("S.length") == 0
    js(f"({set_search})('')")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    js("document.querySelector('#spawn-switch-use').click()")
    wait("S.length===1")
    assert js("S[0].provider==='claude'&&S[0].model==='claude-opus-5-5'")


@session
def test_per_effort_label_and_unmatched_model_leave_no_guess(phone):  # noqa: F811
    _, js, wait, state = phone

    def per_effort_catalog():
        return {
            'providers': [
                {
                    'id': 'gemini', 'label': 'Gemini', 'efforts': ['low', 'high'], 'effort_default': 'high',
                    'capabilities': {'effort_required': True, 'standalone': True},
                    'models': [
                        {'id': 'gemini-pro'},
                        {'id': 'gemini-pro-low'},
                        {'id': 'gemini-pro-high'},
                        {'id': 'gemini-other', 'default': True},
                    ],
                    'harnesses': [{'id': 'antigravity', 'label': 'Antigravity', 'available': True, 'default': True}],
                },
                {
                    'id': 'strata-epyc', 'label': 'Fixture connection', 'locality': 'local',
                    'models': [
                        {'id': 'SampleModel', 'url_index': 0, 'url_key': 'c' * 64},
                        {'id': 'samplemodel', 'url_index': 0, 'url_key': 'd' * 64},
                    ],
                    'harnesses': [{'id': 'dsh', 'label': 'dsh', 'available': True, 'default': True}],
                },
            ],
            'dirs': [{'path': '/workspace', 'label': 'Workspace'}],
        }

    state['spawn_catalog'] = MobileSpawn(per_effort_catalog, None, None).catalog('fixture', configurable=True)
    wait("!!document.querySelector('.reader-session-trigger')")
    js("fetch('/view/terminal').then(r=>r.json()).then(value=>{window.contract=value.contract})")
    js(HOOK)

    # 1. Effort-grouped row labeled "gemini-pro (per-effort)" matches "gemini-pro-high".
    js("window.roster={act_state:'wait',provider:'google',locality:null,harness:'antigravity',model:'gemini-pro-high'}")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    assert js("document.querySelector('.spawn-model-choice input:checked + .spawn-model-label')?.textContent") == 'gemini-pro (per-effort)'
    js("document.querySelector('#spawn-switch-use').click()")
    wait("S.length===1")
    assert js("S[0].provider==='gemini'&&S[0].model==='gemini-pro-low'")
    js("document.querySelector('.switch-action')?.click()")

    # 2. Exact plain model "gemini-pro" matches the ungrouped row, not "(per-effort)".
    js("window.roster={act_state:'wait',provider:'google',locality:null,harness:'antigravity',model:'gemini-pro'}")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    assert js("document.querySelector('.spawn-model-choice input:checked + .spawn-model-label')?.textContent") == 'gemini-pro'
    js("document.querySelector('#spawn-settings-close').click()")

    # 3. Case-sensitive exact ID wins when two local models differ only by case.
    js("window.roster={act_state:'wait',provider:'local',locality:'local',harness:'dsh',model:'samplemodel'}")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    assert js("document.querySelector('.spawn-model-choice input:checked + .spawn-model-label')?.textContent") == 'samplemodel (URL 1)'
    js("document.querySelector('#spawn-settings-close').click()")

    # 4. Unknown model in a known provider keeps the tab visible but leaves Use disabled.
    js("window.roster={act_state:'wait',provider:'google',locality:null,harness:'antigravity',model:'gemini-unknown-9'}")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!!document.querySelector('.spawn-provider-tab')")
    got = js("""({
      tab: document.querySelector('.spawn-provider-tab[aria-pressed="true"]')?.getAttribute('aria-label') ?? null,
      choices: document.querySelectorAll('.spawn-model-choice').length,
      checked: !!document.querySelector('.spawn-model-choice input:checked'),
      disabled: document.querySelector('#spawn-switch-use').disabled,
    })""")
    assert got == {'tab': 'Gemini', 'choices': 3, 'checked': False, 'disabled': True}
    js("document.querySelector('#spawn-switch-use').click()")
    assert js("S.length") == 1


@session
def test_the_receipt_of_an_earlier_message_does_not_stay_on_a_switch(phone, page):  # noqa: F811
    js, wait = page
    phone[3]['commit_state'] = 'refused'
    js("document.querySelector('.switch-action').click()")
    js("type('Next step');press()")
    assert not js("!!document.querySelector('.terminal-confirm')")
    wait("!!document.querySelector('.reader-receipt.refused')")
    js("document.querySelector('.reader-summary').click()")
    js("document.querySelector('.reader-detail-row[aria-label=Model] button').click()")
    wait("!!document.querySelector('.spawn-provider-tab[aria-label=Local]')")
    js("document.querySelector('.spawn-provider-tab[aria-label=Local]').click()")
    wait("!document.querySelector('#spawn-switch-use').disabled")
    js("document.querySelector('#spawn-switch-use').click()")
    wait("said().includes('messages')")
    js("press()")
    wait("said().startsWith('Switching to')")
    assert js("document.querySelector('.reader-receipt')===null&&field().value===''")
    js("finish({ok:false,error:'It is back on its earlier conversation'})")
    wait("field().value==='Next step'")
    assert js("document.querySelector('.reader-receipt')===null")


@session
@pytest.mark.parametrize('up,error', [
    pytest.param(False, 'history_changed', id='at-the-end'),
    pytest.param(True, 'history_changed', id='reading-further-up'),
    pytest.param(True, 'agent_unavailable', id='reading-while-closed'),
    pytest.param(True, '', id='no-error-between'),
    (True, 'history_unconfirmed'),
    (True, 'history_unavailable'),
    (True, 'dashboard_unavailable'),
    (True, 'peer_relay_unavailable'),
])
def test_the_conversation_stays_when_the_record_changes_during_a_switch(phone, page, up, error):  # noqa: F811
    _, _, _, state = phone
    js, wait = page
    say = lambda ident, role, text, **more: dict(id=ident, kind='text', role=role, text=text, ts='2026-01-01T08:45:00Z', **more)
    before = [say(f'{n}:0:0', 'assistant' if n % 2 else 'user', f'Earlier {n} ' + 'word ' * 40, model='old-model') for n in range(12)]
    # The last rows of a conversation are often tool steps, which are folded away.
    before += [dict(id=f'{n}:0:0', kind='tool', role='assistant', text='', tool='Read', ts='2026-01-01T08:46:00Z') for n in (12, 13)]
    state['events'] = before
    state['provider'] = 'claude'
    shown = "[...document.querySelectorAll('#conversation [data-id]')].map(row=>row.textContent)"
    wait(shown + ".some(text=>text.includes('Earlier 11'))", timeout=15)
    js("type('Next step');press()")
    wait("S.length===2")
    if up:
        js("{const list=document.querySelector('.conversation-list');list.scrollTop=list.scrollHeight/3;}0")
        time.sleep(.3)
    place = """(()=>{const top=document.querySelector('.conversation-list').getBoundingClientRect().top;
      const row=[...document.querySelectorAll('#conversation [data-id]')].find(row=>row.getBoundingClientRect().bottom>top+1);
      return [row.textContent.match(/Earlier \\d+/)?.[0],Math.round(row.getBoundingClientRect().top-top)]})()"""
    was = js(place)
    js(f"""window.gone=0;{{const look=()=>{{if(!{shown}.some(text=>text.includes('Earlier 11')))gone++;requestAnimationFrame(look)}};look()}}0""")
    js("""window.voices=new Set();{const look=()=>{const at=OrreryMobileConversation.voiceRecord();if(at)voices.add(at[1]);requestAnimationFrame(look)};look()}0""")
    state['error'] = error
    js("window.reads=performance.getEntriesByType('resource').length;0")
    wait("performance.getEntriesByType('resource').slice(reads).filter(({name})=>name.includes('/view/conversation?')).length>1", timeout=15)
    # The new record has nothing at first. Then it counts its places from the start again.
    state['events'], state['error'] = [], ''
    js("window.reads=performance.getEntriesByType('resource').length;0")
    wait("performance.getEntriesByType('resource').slice(reads).filter(({name})=>name.includes('/view/conversation?')).length>1", timeout=15)
    state['events'] = [say('0:0:0', 'user', 'Next step') | {'ts': '2099-01-01T00:00:00Z'}, say('90:0:0', 'assistant', 'A new answer', model='new-model')]
    state['older'] = 'a' * 32
    state['conversation_pages'] = {'a' * 32: dict(events=[event | {'id': 'past.k.' + event['id']} for event in before], older=None)}
    state['error'] = ''
    wait(shown + ".some(text=>text.includes('A new answer'))", timeout=15)
    time.sleep(.3)
    assert js("gone") == 0
    assert js(shown + ".length") == 16
    assert js("[...voices]") == ['Claude']  # A call goes on only while this stays the same.
    assert js("document.querySelector('.conversation-switched').textContent") == 'old-model → new-model'
    now = js(place)
    assert not up or now[0] == was[0] and abs(now[1] - was[1]) <= 2, (was, now)


@session
def test_another_conversation_is_not_kept_after_a_switch(phone, page):  # noqa: F811
    _, _, _, state = phone
    js, wait = page
    reads = "performance.getEntriesByType('resource').filter(({name})=>name.includes('/view/conversation?')).length"
    js("type('Next step');press()")
    wait("S.length===2")
    js(f"window.reads={reads};0")
    wait(f"{reads}>reads+1", timeout=15)
    js("finish({ok:true,changes:[]})")
    wait("!OrreryMobileTerminal.switchingModel(OrreryMobileTerminal.current())")
    js("OrreryMobileConversation.mount('OtherAgent');0")
    rows = "OrreryMobileConversation.element().querySelectorAll('[data-id]').length"
    wait(f"{rows}>0", timeout=15)
    state['error'] = 'history_changed'
    wait(f"{rows}===0", timeout=8)


# The clock of the long limits is moved by hand, so a 12 s answer costs no 12 s.
SLOW = """window.limits=[];window.E=[];window.views=[];
  {const timer=window.setTimeout;window.setTimeout=(run,delay,...rest)=>{
     if(delay>=8000)limits.push([delay,run]);return timer(run,delay,...rest);};
   const fetched=window.fetch;window.fetch=(url,options)=>{
    const body=String(url)==='/view/terminal/session'&&JSON.parse(options.body);
    const reply=value=>new Response(JSON.stringify({contract,epoch:body.epoch,...value}));
    if(body?.action==='effort'){
     E.push(body.value);
     const applied=reply({ok:true,result:'effort',value:body.value,pending:!!window.deferEffort});
     if(window.deferEffort)return new Promise(done=>window.ack=()=>done(applied));
     return Promise.resolve(applied);
    }
    if(body?.action!=='view')return fetched(url,options);
    return new Promise((done,lost)=>{views.push(value=>done(reply(value)));
     options.signal.addEventListener('abort',()=>lost(new DOMException('signal is aborted without reason','AbortError')));});}}
  window.answer=value=>{for(const [delay,run] of limits.splice(0))if(delay<=12000)run();
   for(const done of views.splice(0))done(value);};
  window.toast=()=>{const line=document.querySelector('.reader-toast');return line.classList.contains('on')?line.textContent:''};
  window.effort=key=>document.querySelector('.reader-scrubber').dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}));0"""


@session
def test_switch_and_effort_wait_for_a_roster_that_takes_12_seconds(page):
    js, wait = page
    js(SLOW)
    js("type('Next step');press()")
    wait("views.length===1")
    assert js("S.length===1&&said().startsWith('Switching to')")
    js("answer({ok:true,ticket:'a'.repeat(32)})")
    wait("S.length===2")
    js("finish({ok:false,error:'The session changed'})")
    wait("said().startsWith('The session changed')")

    js("Object.assign(roster,{efforts:['low','medium','high'],effort:'low',effort_count:3,effort_index:0,effort_live:true})")
    js("document.querySelector('.reader-summary').click()")
    wait("document.querySelector('.reader-scrubber')?.tabIndex===0")
    js("effort('ArrowRight');effort('Enter')")
    wait("views.length===1")
    assert js("toast()") == 'Changing effort…'
    # Chosen again while the first one still waits, on a bar that was drawn anew.
    js("window.old=document.querySelector('.reader-scrubber');document.querySelector('.reader-icon[aria-label=Terminal]').click()")
    js("document.querySelector('.reader-icon[aria-label=Conversation]').click();document.querySelector('.reader-summary').click()")
    wait("document.querySelector('.reader-scrubber')?.tabIndex===0&&document.querySelector('.reader-scrubber')!==old")
    js("effort('ArrowRight');effort('ArrowRight');effort('Enter')")
    wait("views.length===2")
    js("answer({ok:true,ticket:'a'.repeat(32)})")
    wait("E.length&&toast()==='Changing effort…'")
    assert js("E.join()") == 'high'
    js("effort('ArrowLeft');effort('Enter')")
    wait("views.length===1")
    js("answer({ok:false,error:'Could not verify the session in Telemetry'})")
    wait("toast()==='Could not verify the session in Telemetry'")
    assert js("E.join()") == 'high'


@session
@pytest.mark.parametrize('roster_first', [True, False])
def test_open_effort_detail_follows_only_the_roster(page, roster_first):
    js, wait = page
    js(SLOW)
    js("""window.deferEffort=true;
      Object.assign(roster,{efforts:['low','medium','high'],effort:'low',effort_count:3,effort_index:0,effort_live:true});
      document.querySelector('.reader-summary').click();
      window.level=()=>document.querySelector('.reader-detail[data-open] .reader-effort .reader-detail-word')?.textContent;
      window.refresh=()=>OrreryMobileProfile.paintRuntime(document.querySelector('.reader-summary'));
      effort('ArrowRight');effort('Enter')""")
    wait("views.length===1")
    js("answer({ok:true,ticket:'a'.repeat(32)})")
    wait("E.length===1")
    assert js("toast()==='Changing effort…' && level()==='medium'")
    thumb = "document.querySelector('.reader-scrubber').getAttribute('aria-valuenow')"
    js("refresh()")
    assert js(thumb) == '2'
    if not roster_first:
        js("ack()")
        js('refresh()')
        assert js("level()==='medium'")
        assert js(thumb) == '2'
    js("roster.effort='medium';roster.effort_index=1;refresh()")
    wait("toast()==='' && level()==='medium'")
    assert js(thumb) == '2'
    js("roster.effort='high';roster.effort_index=2;refresh()")
    if roster_first:
        js("ack()")
    wait("level()==='high' && document.querySelector('.reader-scrubber').getAttribute('aria-valuenow')==='3'")
    js("delete roster.effort;delete roster.effort_index;refresh()")
    assert js("level()") == '' and js(thumb) is None
    assert js("!!document.querySelector('.reader-scrubber-thumb.is-off')")


@session
@pytest.mark.parametrize('end', ['timeout', 'replacement', 'close', 'denied', 'undo'])
def test_pending_effort_is_scoped_to_the_latest_choice(phone, page, end):
    client = phone[0]
    js, wait = page
    js(SLOW)
    js("""Object.assign(roster,{efforts:['low','medium','high'],effort:'low',effort_count:3,effort_index:0,effort_live:true});
      document.querySelector('.reader-summary').click();
      window.level=()=>document.querySelector('.reader-effort .reader-detail-word')?.textContent;
      window.refresh=()=>OrreryMobileProfile.paintRuntime(document.querySelector('.reader-summary'))""")
    js("Promise.all(document.querySelector('.reader-detail').getAnimations().map(a=>a.finished)).then(()=>true)")
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    for fraction in (.5, .02 if end == 'undo' else .98):
        rect = js("document.querySelector('.reader-scrubber').getBoundingClientRect().toJSON()")
        point = dict(x=rect['left'] + rect['width'] * fraction, y=rect['top'] + rect['height'] / 2)
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
        wait("views.length===1")
        if end == 'denied' and fraction > .5:
            js("answer({ok:false,error:'Session changed'})")
            wait("toast()==='Session changed' && level()==='low'")
            return
        js("answer({ok:true,ticket:'a'.repeat(32)})")
        wait("!!OrreryMobileTerminal.checkingSettings()")
    js("roster.effort='medium';roster.effort_index=1;refresh()")
    if end == 'undo':
        assert js("level()") == 'low'
        js("roster.effort='low';roster.effort_index=0;refresh()")
        assert js("level()==='low' && toast()===''")
        return
    assert js("level()") == 'high'
    if end == 'close':
        js("OrreryMobileTerminal.close()")
        assert not js("!!OrreryMobileTerminal.checkingSettings()")
        return
    if end == 'timeout':
        js("Date.now=()=>new Date().getTime()+60000;refresh()")
        assert 'could not be confirmed' in js('toast()')
    else:
        js("roster.mail_agent_id=9999;refresh()")
        assert js('toast()') == ''
    assert js("level()") == 'medium'


@session
def test_effort_drag_survives_roster_update(phone, page):
    client, _, _, _ = phone
    js, wait = page
    js(SLOW)
    js("""Object.assign(roster,{efforts:['low','medium','high'],effort:'low',effort_count:3,effort_index:0,effort_live:true});
      document.querySelector('.reader-summary').click();
      window.slider=document.querySelector('.reader-scrubber')""")
    js("Promise.all(document.querySelector('.reader-detail').getAnimations().map(a=>a.finished)).then(()=>true)")
    rect = js("slider.getBoundingClientRect().toJSON()")
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)

    def touch(event, fraction):
        point = dict(x=rect['left'] + rect['width'] * fraction, y=rect['top'] + rect['height'] / 2)
        client.call('Input.dispatchTouchEvent', type=event, touchPoints=[point])

    touch('touchStart', .10)
    touch('touchMove', .40)
    wait("slider.getAttribute('aria-valuetext')==='medium'")
    js("roster.effort='medium';roster.effort_index=1;OrreryMobileProfile.paintRuntime(document.querySelector('.reader-summary'))")
    touch('touchMove', .95)
    client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
    wait("views.length===1")
    js("answer({ok:true,ticket:'a'.repeat(32)})")
    wait("E.length && toast()==='Changing effort…'")
    assert js("E") == ['high']


@session
def test_effort_toast_survives_redraw_and_cancels_copy_timer(page):
    js, wait = page
    js(SLOW)
    js("Object.assign(roster,{efforts:['low','medium','high'],effort:'low',effort_count:3,effort_index:0,effort_live:true})")
    js("document.querySelector('.reader-summary').click()")
    wait("document.querySelector('.reader-scrubber')?.tabIndex===0")
    # Simulate a recent copy toast whose 1.6s hide timer is still pending.
    js("""window.hideTimers=new Map();{const realSet=window.setTimeout,realClear=window.clearTimeout;
        window.setTimeout=(fn,ms,...rest)=>{const id=realSet(fn,ms,...rest);if(ms===1600)hideTimers.set(id,fn);return id;};
        window.clearTimeout=id=>{hideTimers.delete(id);return realClear(id);};}
        const t=document.querySelector('.reader-toast');
        t.textContent='Copied';t.classList.add('on');
        t._hide=window.setTimeout(()=>t.classList.remove('on'),1600);
        effort('ArrowRight');effort('Enter')""")
    wait("views.length===1")
    assert js("toast()") == 'Changing effort…'
    # A stale copy timer must have been cancelled and must not dismiss the effort toast.
    js("for(const fn of [...hideTimers.values()])fn()")
    assert js("toast()") == 'Changing effort…'
    # A redraw while waiting (e.g. tab switch or follow()) must keep the toast and
    # still display the failure on the visible element.
    js("document.querySelector('.reader-icon[aria-label=Terminal]').click()")
    js("document.querySelector('.reader-icon[aria-label=Conversation]').click();document.querySelector('.reader-summary').click()")
    wait("document.querySelector('.reader-scrubber')?.tabIndex===0")
    assert js("toast()") == 'Changing effort…'
    js("answer({ok:false,error:'Could not verify the session in Telemetry'})")
    wait("toast()==='Could not verify the session in Telemetry'")
    # Closing and reopening the reader must not carry the previous toast over.
    js("OrreryMobileTerminal.close()")
    assert js("document.querySelector('.reader-toast')") is None
