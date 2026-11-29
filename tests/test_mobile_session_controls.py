"""The permission badges use one confirmation for Reader session actions."""
import threading

import pytest

from dashboard.mobile_input import InputUnavailable, _session_response, request_fields
from mobile_reader_browser import phone  # noqa: F401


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
           .find(b=>b.textContent==='My Chrome').disabled""")
    assert js("document.querySelector('#terminal-sheet').open && !!document.querySelector('[data-id=question]')")

    def press(text):
        return js(f"[...document.querySelectorAll('.reader-session-sheet button')].find(b=>b.textContent==={text!r}).click()")

    def mutations():
        return [p for op, p in state['calls'] if op == 'session' and p['action'] != 'view']

    press('Control')
    assert js("document.querySelector('#reader-session-title').textContent") == 'Restart SampleAgent?'
    assert not mutations()
    press('Cancel')
    press('Control')
    press('Restart')
    wait("document.querySelector('#reader-session-title').textContent==='Restarting…'")
    assert js("document.querySelector('#terminal-sheet').open")
    state['gate'].set()
    wait("document.querySelector('#reader-session-title').textContent==='Permissions updated'")
    assert mutations() == [dict(epoch='fixture-epoch', action='computer_use', ticket='a'*32, value='control')]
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


@pytest.mark.parametrize('action,extra,valid', [
    ('capability', {}, False),
    ('view', {'name':'FixtureTuring'}, True),
    ('permissions', {'ticket':'b'*32, 'value':{'computer_use':'view','browser_mode':'temporary'}}, True),
    ('permissions', {'ticket':'b'*32, 'value':{'computer_use':'view'}}, False),
    ('permissions', {'ticket':'b'*32, 'value':{'computer_use':'view','browser_mode':'unknown'}}, False),
    ('view', {'name':'FixtureTuring','mail_agent_id':9}, False),
    ('view', {'name':'FixtureTuring','mail_agent_id':9,'mail_instance_id':'a'*32}, True),
    ('exit', {'ticket':'b'*32}, True),
    ('exit', {'ticket':'b'*32,'name':'FixtureTuring'}, False),
    ('browser_mode', {'ticket':'b'*32,'value':'personal'}, True),
    ('computer_use', {'ticket':'b'*32,'value':'personal'}, False),
    ('/api/jump', {'ticket':'b'*32}, False),
])
def test_session_request_has_only_finite_fields(action, extra, valid):
    assert request_fields('session', dict(epoch='a'*32, action=action, **extra)) is valid


def test_session_response_never_forwards_raw_roster_data():
    base = dict(contract='orrery-mobile-pane-v1', epoch='a'*32, ok=True)
    with pytest.raises(InputUnavailable, match='input_response_invalid'):
        _session_response(dict(base, result='exited', history_session_id='private'), 'exit')
    result = dict(base, result='exited', stopped=True)
    assert _session_response(result, 'exit') == result
