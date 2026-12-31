"""The permission badges use one confirmation for Reader session actions."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dashboard import http_operator
from dashboard.mobile_input import (BROWSER_MODES, CONTRACT, INSTANCE_IDENTITY_HEADER, SESSION_ACTIONS, InputClient,
                                    InputUnavailable, _session_response, request_fields)
from mobile_reader_browser import phone  # noqa: F401


@pytest.mark.parametrize('phone', [{'session': True, 'computer_off': True, 'block_quota': True}], indirect=True)
@pytest.mark.parametrize('missing', [False, True], ids=['old-roster','missing-row'])
def test_permission_reload_waits_for_a_new_roster(phone, missing):
    client, js, wait, state = phone
    client.call('Emulation.setDeviceMetricsOverride', width=412, height=915, deviceScaleFactor=2, mobile=True)
    state['snapshot']['agents'][0].update(computer_use='off', model='sample')
    badge = "document.querySelector('.reader-session-trigger')?.title"

    def reload(ready=badge):
        js('window.beforeReload=true')
        client.call('Page.reload', ignoreCache=True)
        wait(f"!window.beforeReload && {ready}", 20)

    reload()
    assert 'Computer use: Off' in js(badge)
    state['gate'] = threading.Event()
    state['gate'].set()
    for selector in [".reader-session-trigger", ".reader-session-options button[value=view]", ".reader-session-submit"]:
        wait(f"!!document.querySelector('{selector}')")
        point = js(f"""(()=>{{const b=document.querySelector('{selector}');b.scrollIntoView({{block:'center'}});
          const r=b.getBoundingClientRect();return {{x:r.left+r.width/2,y:r.top+r.height/2}}}})()""")
        for event in ('mousePressed', 'mouseReleased'):
            client.call('Input.dispatchMouseEvent', type=event, **point, button='left', clickCount=1)
    wait("document.querySelector('#reader-session-title').textContent==='Permissions updated'")
    snapshot = state['snapshot']
    rows = snapshot['agents']
    if missing:
        snapshot['agents'] = snapshot['graph']['nodes'] = []
        snapshot['sources']['agents']['observed_at'] = time.time() + 1
    reload("window.OrreryMobileProfile?.rosterObservation() && !!document.querySelector('#terminal-title')" if missing else badge)
    if missing:
        assert js("OrreryMobileTerminal.checkingSettings()") == 'local'
        assert js("""(() => {
          const now=Date.now;
          try { Date.now=()=>now()+46000; return !OrreryMobileTerminal.checkingSettings(); }
          finally { Date.now=now; }
        })()""")
        snapshot['agents'] = snapshot['graph']['nodes'] = rows
    old = js(badge) or ''
    time.sleep(1.1)
    state['snapshot']['agents'][0]['computer_use'] = 'view'
    state['snapshot']['sources']['agents']['observed_at'] = time.time()
    wait(f"{badge}?.includes('Computer use: View')", 6)
    assert 'Computer use: Off' not in old


@pytest.mark.parametrize('phone', [{'session': True}], indirect=True)
def test_session_controls_restart_and_exit_keep_the_reader_open(phone):
    cdp, js, wait, state = phone
    state['gate'] = threading.Event()
    wait("!!document.querySelector('.reader-session-trigger')")
    assert js("document.querySelector('.reader-session-trigger').innerText.includes('Unknown')")
    js("document.querySelector('.reader-session-trigger').click()")
    wait("document.querySelector('.reader-session-options') !== null")
    assert js("""document.querySelector('.reader-session-sheet').innerText.includes('Screen relay mode could not be verified')
       && [...document.querySelectorAll('.reader-session-options button')]
           .find(b=>b.textContent==='My Browser').disabled""")
    assert js("document.querySelector('#terminal-sheet').open && !!document.querySelector('[data-id=question]')")

    def press(text):
        return js(f"[...document.querySelectorAll('.reader-session-sheet button')].find(b=>b.textContent==={text!r}).click()")

    def mutations():
        return [p for op, p in state['calls'] if op == 'session' and p['action'] != 'view']

    press('Control')
    assert js("document.querySelector('#reader-session-title').textContent") == 'Restart SampleAgent?'
    assert not mutations()
    press('Cancel')
    for label in ('Control', 'Restart'):
        point = js(f"""(() => {{
          const button=[...document.querySelectorAll('.reader-session-sheet button')]
            .find(b=>b.textContent==={label!r});
          button.scrollIntoView({{block:'center'}});
          const r=button.getBoundingClientRect();
          return {{x:r.left+r.width/2,y:r.top+r.height/2}};
        }})()""")
        for event in ('mousePressed', 'mouseReleased'):
            cdp.call('Input.dispatchMouseEvent', type=event, **point, button='left', clickCount=1)
    wait("document.querySelector('#reader-session-title').textContent==='Restarting…'")
    assert js("document.querySelector('#terminal-sheet').open")
    state['gate'].set()
    wait("document.querySelector('#reader-session-title').textContent==='Permissions updated'")
    assert mutations() == [dict(epoch='fixture-epoch', action='computer_use', ticket='a'*32, value='control')]
    badge = "document.querySelector('.reader-session-trigger').title"
    wait(f"{badge}.includes('Computer use: Control') && {badge}.includes('Checking roster')")
    state['snapshot']['agents'][0]['computer_use'] = 'control'
    wait(f"{badge}.includes('Computer use: Control') && !{badge}.includes('Checking roster')")
    press('Done')
    js("document.querySelector('.reader-session-trigger').click()")
    wait("document.querySelector('.reader-session-exit') !== null")
    def bounds(label):
        return js(f"""(() => {{
          const box=[...document.querySelectorAll('.reader-session-sheet button')]
              .find(b=>b.textContent==={label!r}).getBoundingClientRect();
          return [box.left,box.top,box.right,box.bottom];
        }})()""")

    def tap(x, y):
        for event in ('mousePressed', 'mouseReleased'):
            cdp.call('Input.dispatchMouseEvent', type=event, x=x, y=y, button='left', clickCount=1)

    left, top, right, bottom = bounds('Exit agent')
    x, y = (left+right)/2, (top+bottom)/2
    tap(x, y)
    assert js("document.querySelector('#reader-session-title').textContent") == 'Exit SampleAgent?'
    confirm_left, confirm_top, confirm_right, confirm_bottom = bounds('Confirm Exit')
    assert right <= confirm_left or confirm_right <= left or bottom <= confirm_top or confirm_bottom <= top
    assert js("document.activeElement.textContent") == 'Cancel'
    tap(x, y)
    assert len(mutations()) == 1
    wait("document.querySelector('#reader-session-title').textContent==='Session controls'")
    press('Exit agent')
    press('Confirm Exit')
    wait("document.querySelector('.reader-session-message').textContent==='The session no longer exists'")
    assert [p['action'] for p in mutations()] == ['computer_use', 'exit']


BOOKED = dict(ok=True, result='booked', stopped=False)
CLOSED = dict(ok=True, result='exited', stopped=True)


@pytest.mark.parametrize('phone', [{'session': True}], indirect=True)
def test_exit_waits_for_the_work_and_stops_it_only_after_saying_so(phone):
    _, js, wait, state = phone
    state['gate'] = threading.Event()
    state['gate'].set()
    title = "document.querySelector('#reader-session-title')?.textContent"
    sheet = "document.querySelector('.reader-session-sheet').innerText"

    def press(text):
        js(f"[...document.querySelectorAll('.reader-session-sheet button')].find(b=>b.textContent==={text!r}).click()")

    def leave(shown, review, reply, outcome):
        """Read the sheet, confirm Exit, and return what was sent."""
        wait("document.querySelector('.reader-session-exit') !== null")
        assert shown in js(sheet)
        press('Exit agent')
        assert review in js(sheet)
        state['exit_reply'] = reply
        press('Confirm Exit')
        wait(f"{title}==={outcome!r}")
        sent = [p for op, p in state['calls'] if op == 'session' and p['action'] == 'exit'][-1]
        return {key: value for key, value in sent.items() if key in ('after_turn', 'stop_now')}

    def opened(after):
        state['exit_after_turn'] = after
        wait("!!document.querySelector('.reader-session-trigger')")
        js("document.querySelector('.reader-session-trigger').click()")

    opened('available')
    assert leave('Exit agent', 'closes when its work is done', BOOKED, 'Exit accepted') == {'after_turn': True}
    assert 'Closes when the work is done.' in js(sheet)
    press('Done')
    opened('booked')  # Accepted, and this harness cannot be stopped.
    assert 'Exit again' not in js(sheet)
    assert leave('Closes when the work is done', 'closes when its work is done', BOOKED, 'Exit accepted') == {'after_turn': True}
    press('Done')
    opened('working')
    assert leave('Exit again to stop now', 'stops the work now', BOOKED | {'stop_now': 'working'},
                 'Exit accepted') == {'after_turn': True, 'stop_now': 'working'}
    press('Done')
    opened('available')  # An approval the phone did not know about.
    assert leave('Exit agent', 'closes when its work is done', dict(ok=False, error='It asks', stopped=False, stop_now='waiting'),
                 'Waiting for your answer') == {'after_turn': True}
    assert 'Exit again to decline it and close.' in js(sheet)
    press('Refresh controls')
    assert leave('Exit again to decline it and close', 'declines the request', CLOSED | {'interrupted': 'waiting'},
                 'Agent exited') == {'after_turn': True, 'stop_now': 'waiting'}
    assert 'Declined the request.' in js(sheet)


@pytest.mark.parametrize('phone', [{'session': True, 'read_only': True}], indirect=True)
def test_read_only_retains_unknown_disclosure_and_hides_session_actions(phone):
    _, js, wait, state = phone
    wait("!!document.querySelector('.reader-permission-details')")
    js("document.querySelector('.reader-permission-summary').click()")
    assert js("document.querySelector('.reader-permission-details[open]').innerText.includes('Screen relay mode could not be verified')")
    assert js("!document.querySelector('.reader-session-trigger')")
    assert all(op != 'session' for op, payload in state['calls'])


@pytest.mark.parametrize('phone', [{'session': True, 'permission_batch': True}], indirect=True)
@pytest.mark.parametrize('both', [True, False])
def test_phone_stages_permissions_and_confirms_once(phone, both):
    _, js, wait, state = phone
    state['gate'] = threading.Event()
    wait("!!document.querySelector('.reader-session-trigger')")
    js("document.querySelector('.reader-session-trigger').click()")
    wait("document.querySelector('.reader-session-apply-permissions')?.disabled === true")
    assert js("document.querySelector('.reader-session-options button[value=personal]').disabled")
    js("document.querySelector('.reader-session-options button[value=control]').click()")
    js("document.querySelector('.reader-session-options button[value=temporary]').click()")
    if not both:
        js("document.querySelector('.reader-session-options button[value=temporary]').click()")
    assert [payload['action'] for op, payload in state['calls'] if op == 'session'] == ['view']
    js("document.querySelector('.reader-session-apply-permissions').click()")
    wait("document.querySelector('#reader-session-title').textContent==='Restarting…'")
    state['gate'].set()
    wait("document.querySelector('#reader-session-title').textContent==='Permissions updated'")
    expected = (dict(action='permissions', value=dict(computer_use='control', browser_mode='temporary'))
                if both else dict(action='computer_use', value='control'))
    assert [payload for op, payload in state['calls'] if op == 'session' and payload['action'] != 'view'] == [
        dict(epoch='fixture-epoch', ticket='a'*32, **expected)
    ]


@pytest.mark.parametrize('phone', [{'session': True, 'permission_batch': True, 'browser_ego': True}], indirect=True)
def test_phone_offers_and_sends_ego_lite(phone):
    _, js, wait, state = phone
    state['gate'] = threading.Event()
    wait("!!document.querySelector('.reader-session-trigger')")
    js("document.querySelector('.reader-session-trigger').click()")
    wait("document.querySelector('.reader-session-options') !== null")
    assert js("[...document.querySelectorAll('.reader-session-options button')].some(b=>b.textContent==='ego lite' && !b.disabled)")
    js("[...document.querySelectorAll('.reader-session-options button')].find(b=>b.textContent==='ego lite').click()")
    js("document.querySelector('.reader-session-apply-permissions').click()")
    wait("document.querySelector('#reader-session-title').textContent==='Restarting…'")
    state['gate'].set()
    wait("document.querySelector('#reader-session-title').textContent==='Permissions updated'")
    assert [payload for op, payload in state['calls'] if op == 'session' and payload['action'] != 'view'] == [
        dict(epoch='fixture-epoch', action='browser_mode', ticket='a'*32, value='ego')
    ]


@pytest.mark.parametrize('phone', [
    {'session':True, 'resume':True}, {'session':True, 'resume':True, 'permission_batch':True},
], indirect=True)
def test_stopped_reader_confirms_plain_resume_once_and_reloads_the_pane(phone):
    cdp,js,wait,state=phone
    state['gate']=threading.Event()
    js("OrreryMobileTerminal.close();OrreryMobileGraph.show();document.querySelector('[data-mode=all]').click()")
    wait("document.querySelector('#graph-past b').textContent==='1'")
    js("document.querySelector('#graph-past').click()")
    wait("Boolean(document.querySelector('#gsvg .node[data-name=SampleAgent]'))")
    js("document.querySelector('#gsvg .node[data-name=SampleAgent]').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    wait("Boolean(document.querySelector('.reader-session-trigger'))")
    js("document.querySelector('.reader-session-trigger').click()")
    wait("document.querySelector('.reader-session-submit')?.textContent==='Resume'")
    assert js("document.querySelectorAll('.reader-session-submit').length") == 1
    assert js("document.querySelector('.reader-session-submit use').getAttribute('href')")=='#icon-forward'
    assert js("document.querySelector('.reader-session-current').textContent")=='View'
    assert not js("document.querySelector('.reader-session-exit')")

    def mutations():
        return [p for op,p in state['calls'] if op=='session' and p['action']!='view']

    bounds=js("""(()=>{const {x,y,width,height}=document.querySelector('.reader-session-submit').getBoundingClientRect();
      return [x+width/2,y+height/2];})()""")
    for _ in range(2):
        for event_type in ('mousePressed','mouseReleased'):
            cdp.call('Input.dispatchMouseEvent',type=event_type,x=bounds[0],y=bounds[1],button='left',clickCount=1)
    assert not mutations()
    js("if(document.querySelector('#reader-session-title').textContent==='Session controls')document.querySelector('.reader-session-submit').click()")
    assert js("document.querySelector('#reader-session-title').textContent")=='Resume SampleAgent?'
    assert js("document.activeElement.textContent")=='Cancel'
    assert 'saved permissions' in js("document.querySelector('.reader-session-message').textContent")
    js("document.querySelector('.reader-session-submit').click()")
    wait("document.querySelector('#reader-session-title').textContent==='Resuming…'")
    state['gate'].set()
    wait("document.querySelector('#reader-session-title').textContent==='Agent resumed'")
    wait("OrreryMobileTerminal.canReference()")
    assert mutations()==[dict(epoch='fixture-epoch', action='resume', ticket='a'*32)]
    assert js("document.querySelector('#terminal-sheet').open && Boolean(document.querySelector('[data-id=question]'))")


@pytest.mark.parametrize('phone', [{'session':True, 'resume':True, 'permission_batch':True}], indirect=True)
@pytest.mark.parametrize('both', [False, True])
def test_stopped_reader_confirms_the_selected_permissions_in_the_same_resume(phone, both):
    _, js, wait, state = phone
    state['gate'] = threading.Event()
    wait("Boolean(document.querySelector('.reader-session-trigger'))")
    js("document.querySelector('.reader-session-trigger').click()")
    wait("document.querySelector('.reader-session-resume')?.disabled === false")
    js("document.querySelector('.reader-session-options button[value=control]').click()")
    if both:
        js("document.querySelector('.reader-session-options button[value=temporary]').click()")
    assert js("document.querySelectorAll('.reader-session-submit').length") == 1
    js("document.querySelector('.reader-session-resume').click()")
    assert js("document.querySelector('#reader-session-title').textContent") == 'Resume SampleAgent?'
    assert js("document.activeElement.textContent") == 'Cancel'
    summary = js("document.querySelector('.reader-session-message').textContent")
    assert 'Computer use will be set to Control' in summary
    assert ('Browser use will be set to Temporary' in summary) is both
    assert 'Temporary Chrome' not in summary
    js("document.activeElement.click()")
    assert js("document.querySelector('.reader-session-options button[value=control]').getAttribute('aria-pressed')") == 'true'
    js("document.querySelector('.reader-session-resume').click()")
    assert [payload['action'] for op, payload in state['calls'] if op == 'session'] == ['view']
    assert js("document.querySelector('.reader-session-submit').textContent") == 'Confirm Resume'
    js("document.querySelector('.reader-session-submit').click()")
    wait("document.querySelector('#reader-session-title').textContent==='Resuming…'")
    state['gate'].set()
    wait("document.querySelector('#reader-session-title').textContent==='Permissions updated'")
    wait("OrreryMobileTerminal.canReference()")
    expected = (dict(action='permissions', value=dict(computer_use='control', browser_mode='temporary'))
                if both else dict(action='computer_use', value='control'))
    assert [p for op, p in state['calls'] if op == 'session' and p['action'] != 'view'] == [
        dict(epoch='fixture-epoch', ticket='a'*32, **expected)
    ]


@pytest.mark.parametrize('phone', [{'session': True, 'resume': True}], indirect=True)
def test_stopped_reader_shows_resume_remedy(phone):
    from dashboard import server
    _, js, wait, state = phone
    state['gate'] = threading.Event()
    state['gate'].set()
    state['resume_error'] = server._public_resume_failure(
        dict(ok=False, resume_capability='config_unrestorable'), ['ego_profile_missing: private'])['error']
    wait("Boolean(document.querySelector('.reader-session-trigger'))")
    js("document.querySelector('.reader-session-trigger').click()")
    wait("document.querySelector('.reader-session-resume')?.disabled === false")
    js("document.querySelector('.reader-session-resume').click()")
    js("document.querySelector('.reader-session-submit').click()")
    wait("document.querySelector('.reader-session-message')?.textContent.includes('Browser Off')")
    assert js("document.querySelector('.reader-session-message').textContent") == state['resume_error']


@pytest.mark.parametrize('phone', [{'session':True, 'resume':True, 'resume_reason':'No verified conversation'}], indirect=True)
def test_stopped_reader_explains_unavailable_resume(phone):
    _,js,wait,state=phone
    wait("Boolean(document.querySelector('.reader-session-trigger'))")
    js("document.querySelector('.reader-session-trigger').click()")
    wait("document.querySelector('.reader-session-body')?.textContent.includes('No verified conversation')")
    assert not js("[...document.querySelectorAll('.reader-session-body button')].some(button=>button.textContent==='Resume')")
    assert all(op!='session' or payload['action']=='view' for op,payload in state['calls'])


@pytest.mark.parametrize('action,extra,valid', [
    ('capability', {}, False),
    ('view', {'name':'FixtureTuring'}, True),
    ('permissions', {'ticket':'b'*32, 'value':{'computer_use':'view','browser_mode':'temporary'}}, True),
    ('permissions', {'ticket':'b'*32, 'value':{'computer_use':'view'}}, False),
    ('permissions', {'ticket':'b'*32, 'value':{'computer_use':'view','browser_mode':'unknown'}}, False),
    ('view', {'name':'FixtureTuring','mail_agent_id':9}, False),
    ('view', {'name':'FixtureTuring','mail_agent_id':9,'mail_instance_id':'a'*32}, True),
    ('view', {'name':'FixtureTuring','resume':True}, True),
    ('view', {'name':'FixtureTuring','resume':1}, False),
    ('exit', {'ticket':'b'*32}, True),
    ('exit', {'ticket':'b'*32,'after_turn':True}, True),
    ('exit', {'ticket':'b'*32,'after_turn':True,'stop_now':'waiting'}, True),
    ('exit', {'ticket':'b'*32,'after_turn':1}, False),
    ('exit', {'ticket':'b'*32,'stop_now':'working'}, False),
    ('exit', {'ticket':'b'*32,'after_turn':True,'stop_now':'ready'}, False),
    ('resume', {'ticket':'b'*32,'after_turn':True}, False),
    ('resume', {'ticket':'b'*32}, True),
    ('resume', {'ticket':'b'*32,'name':'FixtureTuring'}, False),
    ('resume', {'ticket':'b'*32,'value':'control'}, False),
    ('exit', {'ticket':'b'*32,'name':'FixtureTuring'}, False),
    ('browser_mode', {'ticket':'b'*32,'value':'personal'}, True),
    ('browser_mode', {'ticket':'b'*32,'value':'ego','browser_auth':'public'}, True),
    ('browser_mode', {'ticket':'b'*32,'value':'off','browser_auth':'public'}, False),
    ('browser_mode', {'ticket':'b'*32,'value':'ego','browser_profile':'a,b'}, False),
    ('permissions', {'ticket':'b'*32,'value':{'computer_use':'view','browser_mode':'ego',
                                             'browser_auth':'login','browser_profile':'Profile 1'}}, True),
    ('computer_use', {'ticket':'b'*32,'value':'personal'}, False),
    ('speed', {'ticket':'b'*32,'value':'fast'}, True),
    ('speed', {'ticket':'b'*32,'value':'standard'}, True),
    ('speed', {'ticket':'b'*32,'value':'max'}, False),
    ('speed', {'ticket':'b'*32}, False),
    ('/api/jump', {'ticket':'b'*32}, False),
])
def test_session_request_has_only_finite_fields(action, extra, valid):
    assert request_fields('session', dict(epoch='a'*32, action=action, **extra)) is valid


@pytest.mark.parametrize('mode', BROWSER_MODES)
def test_every_browser_mode_round_trips_through_the_phone_contract(mode):
    # The phone's request validator and the session view parser must accept the
    # same values the Telemetry card offers, including ego lite.
    assert request_fields('session', dict(
        epoch='a'*32, action='browser_mode', ticket='b'*32, value=mode))
    assert request_fields('session', dict(
        epoch='a'*32, action='permissions', ticket='b'*32,
        value={'computer_use': 'view', 'browser_mode': mode}))
    computer = dict(value='view', action='restart', options=['off', 'view', 'control'],
                    reason='', observation='', unavailable={})
    browser = dict(value=mode, action='restart', options=list(BROWSER_MODES),
                   reason='', observation='', unavailable={'personal': 'My Browser is unavailable'})
    view = dict(contract='orrery-mobile-pane-v1', epoch='a'*32, ok=True,
                controls=dict(computer_use=computer, browser_use=browser), ticket='b'*32,
                can_exit=True, managed_launch=False)
    assert _session_response(view, 'view') == view


def test_unknown_browser_mode_stays_rejected():
    assert not request_fields('session', dict(
        epoch='a'*32, action='browser_mode', ticket='b'*32, value='unknown'))
    computer = dict(value='view', action='restart', options=['off', 'view', 'control'],
                    reason='', observation='', unavailable={})
    browser = dict(value='unknown', action='restart', options=list(BROWSER_MODES),
                   reason='', observation='', unavailable={})
    view = dict(contract='orrery-mobile-pane-v1', epoch='a'*32, ok=True,
                controls=dict(computer_use=computer, browser_use=browser), ticket='b'*32,
                can_exit=True, managed_launch=False)
    with pytest.raises(InputUnavailable, match='input_response_invalid'):
        _session_response(view, 'view')


def test_session_response_never_forwards_raw_roster_data():
    base = dict(contract='orrery-mobile-pane-v1', epoch='a'*32, ok=True)
    with pytest.raises(InputUnavailable, match='input_response_invalid'):
        _session_response(dict(base, result='exited', history_session_id='private'), 'exit')
    result = dict(base, result='exited', stopped=True)
    assert _session_response(result, 'exit') == result
    for reply in (dict(result, interrupted='waiting'), dict(base, result='booked', stopped=False),
                  dict(base, result='booked', stopped=False, stop_now='working'),
                  dict(base, ok=False, error='It asks', stopped=False, stop_now='waiting')):
        assert _session_response(reply, 'exit') == reply
    for reply in (dict(base, result='booked', stopped=True), dict(result, stop_now='all'), dict(result, name='x')):
        with pytest.raises(InputUnavailable, match='input_response_invalid'):
            _session_response(reply, 'exit')
    resumed=dict(base,result='resumed',warning='')
    assert _session_response(resumed,'resume')==resumed
    with pytest.raises(InputUnavailable, match='input_response_invalid'):
        _session_response(dict(resumed,result='restarted'),'resume')


def test_session_view_accepts_both_negotiated_features_without_leaking_proof():
    control = dict(value='off', action='resume', options=['off'], reason='', observation='', unavailable={})
    view = dict(contract='orrery-mobile-pane-v1', epoch='a'*32, ok=True,
                controls=dict(computer_use=control, browser_use=control), ticket='b'*32,
                can_exit=False, managed_launch=False, can_resume=True, resume_reason='', permission_batch=True)
    assert _session_response(view, 'view') == view
    without_reason = {key: value for key, value in view.items() if key != 'resume_reason'}
    for malformed in (without_reason, dict(view, session_action_revision='c'*64)):
        with pytest.raises(InputUnavailable, match='input_response_invalid'):
            _session_response(malformed, 'view')


@pytest.mark.parametrize('phone', [{'session': True, 'permission_batch': True, 'computer_off': True}], indirect=True)
def test_running_off_restarts_with_the_current_permission(phone):
    _, js, wait, state = phone
    state['gate'] = threading.Event()
    wait("!!document.querySelector('.reader-session-trigger')")
    js("document.querySelector('.reader-session-trigger').click()")
    wait("document.querySelector('.reader-session-apply-permissions')?.disabled === false")
    note = js("document.querySelector('.reader-session-help').innerText")
    assert 'tools provided by ORRERY' in note and 'directly from the shell' in note
    assert js("""[...document.querySelectorAll('.reader-session-options button[value=off]')]
        .map(b=>[b.textContent,b.title,b.getAttribute('aria-label')])""") == [
        ['Off', f'{label}: Off. {note}', f'{label}: Off. {note}'] for label in ('Computer use', 'Browser use')]
    assert js("document.querySelector('.reader-session-apply-permissions').textContent") == 'Restart'
    js("document.querySelector('.reader-session-apply-permissions').click()")
    assert js("document.querySelector('#reader-session-title').textContent") == 'Restart SampleAgent?'
    js("document.querySelector('.reader-session-submit').click()")
    wait("document.querySelector('#reader-session-title').textContent==='Restarting…'")
    state['gate'].set()
    wait("document.querySelector('#reader-session-title').textContent==='Permissions updated'")
    assert [p for op, p in state['calls'] if op == 'session' and p['action'] != 'view'] == [
        dict(epoch='fixture-epoch', action='computer_use', ticket='a'*32, value='off')
    ]


@pytest.mark.parametrize('phone', [{
    'session': True, 'permission_batch': True, 'computer_off': True,
    'computer_unavailable': {'view': 'cua-driver is not defined; add it or choose Off',
                             'control': 'cua-driver is not defined; add it or choose Off'},
}], indirect=True)
def test_phone_shows_one_shared_unavailable_reason(phone):
    _, js, wait, state = phone
    wait("!!document.querySelector('.reader-session-trigger')")
    js("document.querySelector('.reader-session-trigger').click()")
    wait("document.querySelector('.reader-session-reason li') !== null")
    items = js("[...document.querySelectorAll('.reader-session-reason li')].map(li=>li.textContent)")
    assert items.count('View / Control · cua-driver is not defined; add it or choose Off') == 1


@pytest.mark.parametrize('value,valid', [({'provider': 'codex', 'model': 'x'}, True), ('codex', False), (None, False)])
def test_phone_can_ask_for_another_provider(value, valid):
    payload = {'epoch': 'a' * 32, 'action': 'switch', 'ticket': 'b' * 32, 'value': value}
    assert bool(request_fields('session', payload)) is valid


def test_phone_gets_what_would_be_carried_before_and_after_the_change():
    answer = {'contract': 1, 'epoch': 'a' * 32, 'ok': True, 'kept': 3, 'total': None, 'changes': [{'code': 'tools'}], 'whole': False, 'seen': 'a' * 16}
    for result in ('checked', 'restarted'):
        assert _session_response({**answer, 'result': result}, 'switch')['kept'] == 3
    for wrong in ({'result': 'exited'}, {'result': 'checked', 'kept': '3'}, {'result': 'checked', 'whole': 1}, {'result': 'checked', 'seen': 1}, {'result': 'checked', 'path': '/x'}):
        with pytest.raises(InputUnavailable):
            _session_response({**answer, **wrong}, 'switch')


def test_phone_learns_that_only_the_count_changed():
    refusal = {'contract': 1, 'epoch': 'a' * 32, 'ok': False, 'error': 'Check again', 'count_only': True, 'seen': 'a' * 32}
    assert _session_response(refusal, 'switch') == refusal
    for wrong in ({'count_only': False}, {'seen': 1}, {'path': '/x'}):
        with pytest.raises(InputUnavailable):
            _session_response({**refusal, **wrong}, 'switch')


@pytest.mark.parametrize('identity', [True, False], ids=['instance-identity', 'no-instance-identity'])
def test_every_session_action_reaches_the_cockpit(identity, tmp_path, monkeypatch):
    """The real client against the Cockpit's contract, which refuses the identity header on session controls."""
    home = tmp_path / 'operator'
    monkeypatch.setenv('AGENTSTACK_HOME', str(home))
    http_operator.configure(home)
    epoch, ticket, sent = 'a' * 32, 'b' * 32, []
    control = dict(value='off', action='restart', options=['off'], reason='', observation='', unavailable={})
    changed = dict(result='restarted', warning='')
    answers = {
        'view': dict(controls=dict(computer_use=control, browser_use=control), ticket=ticket, can_exit=True,
                     managed_launch=False),
        'exit': dict(result='exited', stopped=True), 'resume': dict(result='resumed', warning=''),
        'effort': dict(result='effort', value='high', pending=False),
        'browser_mode': changed, 'computer_use': changed, 'permissions': changed,
        'reconfigure': dict(action='restart', before={'model': 'old'}, after={'model': 'fixture'},
                            review='d' * 32, expires_in=90, expands=[]),
        'switch': dict(result='checked', kept=3, total=3, changes=[], whole=True, seen='c' * 32),
        'speed': dict(result='speed', value='fast', pending=True)}
    values = {'effort': 'high', 'browser_mode': 'off', 'computer_use': 'off',
              'permissions': {'computer_use': 'off', 'browser_mode': 'off'},
              'reconfigure': {'reconfigure': {'model': 'fixture'}, 'check_only': True},
              'switch': {'provider': 'codex', 'model': 'fixture', 'check_only': True}, 'speed': 'fast'}
    assert set(answers) == set(SESSION_ACTIONS)

    class Cockpit(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            status, value = 200, dict(contract=CONTRACT, epoch=epoch)
            if self.path == '/_mobile/terminal/capability':
                value.update(api=31, supported='legacy-managed-pane', enabled=True, ack='tmux-command-accepted',
                             session_controls=True, session_speed=True,
                             **({'instance_identity': True} if identity else {}))
            elif self.path != '/_mobile/terminal/session' or self.headers.get_all(INSTANCE_IDENTITY_HEADER):
                status, value = 403, {'error': 'input_request_denied'}
            else:
                if payload['action'] == 'reconfigure':
                    assert payload['value'] == values['reconfigure']
                    assert self.headers.get_all('X-ORRERY-Mobile-Reconfigure') == ['1']
                    assert self.headers.get_all('Authorization') == ['Bearer ' + http_operator.read_capability(home)]
                sent.append(payload['action'])
                value.update(ok=True, **answers[payload['action']])
            body = json.dumps(value).encode()
            self.send_response(status)
            for key, item in (('Content-Type', 'application/json'), ('Cache-Control', 'no-store'),
                              ('Content-Length', str(len(body)))):
                self.send_header(key, item)
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Cockpit)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = InputClient(server.server_address[1], 'fixture@example.invalid', managed_send=True)
        client.call('capability')
        assert client.instance_identity is identity
        for action in answers:
            payload = dict(epoch=epoch, action=action,
                           **({'name': 'FixtureTuring'} if action == 'view' else {'ticket': ticket}),
                           **({'value': values[action]} if action in values else {}))
            assert client.call('session', payload)['ok'] is True
            with pytest.raises(InputUnavailable, match='input_request_invalid'):
                client.call('session', payload, instance_identity=True)
        assert sent == list(answers)
    finally:
        server.shutdown()
        server.server_close()
