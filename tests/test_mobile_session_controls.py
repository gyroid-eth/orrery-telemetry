"""The permission badges use one confirmation for Reader session actions."""
import threading

import pytest

from dashboard.mobile_input import InputUnavailable, _session_response, request_fields
from mobile_reader_browser import phone  # noqa: F401


@pytest.mark.parametrize('phone', [{'session': True}], indirect=True)
def test_session_controls_restart_and_exit_keep_the_reader_open(phone):
    _, js, wait, state = phone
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
        return [p for op, p in state['calls'] if op == 'session' and p['action'] not in {'capability', 'view'}]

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
    press('Exit agent')
    assert js("document.querySelector('#reader-session-title').textContent") == 'Exit SampleAgent?'
    assert len(mutations()) == 1
    press('Exit agent')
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


@pytest.mark.parametrize('action,extra,valid', [
    ('capability', {}, True),
    ('view', {'name':'FixtureTuring'}, True),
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
    assert _session_response(dict(base, result='exited'), 'exit') == dict(base, result='exited')
