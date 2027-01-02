"""The reader validates named keys, literal characters, and their receipts."""
import json

import pytest

import dashboard.mobile_input as mobile
from mobile_reader_browser import phone  # noqa: F401


def test_blocked_enter_reports_the_selection(phone):
    _, js, wait, _ = phone
    js("""document.querySelector('[aria-label=Terminal]').click();
      const real=window.fetch;
      window.fetch=(url,opts)=>String(url).endsWith('/terminal/keys')?
        Promise.resolve(Response.json({error:'input_command_mismatch',state:'refused'},{status:403})):real(url,opts)""")
    wait("!!document.querySelector('.terminal-key[data-key=enter]:enabled')")
    js("document.querySelector('.terminal-key[data-key=enter]').click()")
    wait("document.querySelector('#terminal-sheet').innerText.includes('Enter blocked')")


def target(choice='a' * 64, revision='b' * 64):
    return {'name': 'Fixture', 'pane_label': 'Window 0 · pane 0', 'choice': choice, 'revision': revision}


def test_keys_request_shape_and_whitelist():
    assert mobile.key_error('keys', 'input_command_mismatch')
    assert not mobile.key_error('commit', 'input_command_mismatch')
    epoch = 'c' * 32
    choice, revision = 'a' * 64, 'b' * 64
    assert mobile.request_fields('keys', {'epoch': epoch, 'choice': choice, 'revision': revision, 'key': 'up'})
    assert not mobile.request_fields('keys', {'epoch': epoch, 'choice': choice, 'revision': revision, 'key': 'C-c'})
    assert not mobile.request_fields('keys', {'epoch': epoch, 'choice': choice, 'revision': revision})


@pytest.mark.parametrize(('key', 'valid'), [
    ('2', True), ('日', True), (';', True), ('tab', True), ('backspace', True), ('ctrl-c', True),
    ('Enter', False), ('\x1b', False), ('\n', False), ('\u202e', False), (['enter'], False),
])
def test_keys_distinguishes_literal_characters_from_terminal_key_names(key, valid):
    assert mobile.request_fields('keys', dict(epoch='c' * 32, choice='a' * 64,
                                              revision='b' * 64, key=key)) is valid


def test_keys_response_is_bound_to_target_and_key():
    client = mobile.InputClient(1, 'fixture@example.invalid')
    payload = {'epoch': 'c' * 32, 'choice': 'a' * 64, 'revision': 'b' * 64, 'key': 'enter'}

    def post(operation, data, **kwargs):
        assert operation == 'keys'
        assert json.loads(data)['key'] == 'enter'
        return {'contract': mobile.CONTRACT, 'epoch': payload['epoch'], 'target': target(),
                'state': 'accepted', 'key': 'enter'}

    client._post = post
    value = client.call('keys', dict(payload))
    assert value['state'] == 'accepted' and value['key'] == 'enter'

    def wrong_key(operation, data, **kwargs):
        return {'contract': mobile.CONTRACT, 'epoch': payload['epoch'], 'target': target(),
                'state': 'accepted', 'key': 'esc'}

    client._post = wrong_key
    with pytest.raises(mobile.InputUnavailable):
        client.call('keys', dict(payload))


def test_interrupt_request_shape_has_no_key_and_needs_a_revision():
    epoch = 'c' * 32
    choice, revision = 'a' * 64, 'b' * 64
    assert mobile.request_fields('interrupt', {'epoch': epoch, 'choice': choice, 'revision': revision})
    assert not mobile.request_fields('interrupt', {'epoch': epoch, 'choice': choice})
    assert not mobile.request_fields('interrupt', {'epoch': epoch, 'choice': choice, 'revision': revision, 'key': 'esc'})
    assert not mobile.request_fields('interrupt', {'epoch': epoch, 'choice': choice, 'revision': revision, 'text': 'hi'})


def test_interrupt_response_is_bound_to_the_verified_target():
    client = mobile.InputClient(1, 'fixture@example.invalid')
    payload = {'epoch': 'c' * 32, 'choice': 'a' * 64, 'revision': 'b' * 64}

    def post(operation, data, **kwargs):
        assert operation == 'interrupt'
        assert json.loads(data) == {**payload, 'contract': mobile.CONTRACT,
                                   'owner': 'fixture@example.invalid',
                                   'reader_epoch': client.reader_epoch}
        return {'contract': mobile.CONTRACT, 'epoch': payload['epoch'], 'target': target(),
                'state': 'accepted'}

    client._post = post
    value = client.call('interrupt', dict(payload))
    assert value['state'] == 'accepted'

    def stale_revision(operation, data, **kwargs):
        return {'contract': mobile.CONTRACT, 'epoch': payload['epoch'],
                'target': target(revision='d' * 64), 'state': 'accepted'}

    client._post = stale_revision
    with pytest.raises(mobile.InputUnavailable):
        client.call('interrupt', dict(payload))

    def unmapped_state(operation, data, **kwargs):
        return {'contract': mobile.CONTRACT, 'epoch': payload['epoch'], 'target': target(),
                'state': 'sent'}

    client._post = unmapped_state
    with pytest.raises(mobile.InputUnavailable):
        client.call('interrupt', dict(payload))

@pytest.mark.parametrize('state', [[], {}, None, 1, True])
def test_interrupt_rejects_malformed_receipt_state(state):
    client = mobile.InputClient(1, 'fixture@example.invalid')
    payload = {'epoch': 'c' * 32, 'choice': 'a' * 64, 'revision': 'b' * 64}
    client._post = lambda *args, **kwargs: {
        'contract': mobile.CONTRACT, 'epoch': payload['epoch'], 'target': target(),
        'state': state}
    with pytest.raises(mobile.InputUnavailable):
        client.call('interrupt', dict(payload))
