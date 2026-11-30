"""The reader accepts only fixed terminal keys and validates their receipt."""
import json

import pytest

import dashboard.mobile_input as mobile


def target(choice='a' * 64, revision='b' * 64):
    return {'name': 'Fixture', 'pane_label': 'Window 0 · pane 0', 'choice': choice, 'revision': revision}


def test_keys_request_shape_and_whitelist():
    epoch = 'c' * 32
    choice, revision = 'a' * 64, 'b' * 64
    assert mobile.request_fields('keys', {'epoch': epoch, 'choice': choice, 'revision': revision, 'key': 'up'})
    assert not mobile.request_fields('keys', {'epoch': epoch, 'choice': choice, 'revision': revision, 'key': 'C-c'})
    assert not mobile.request_fields('keys', {'epoch': epoch, 'choice': choice, 'revision': revision})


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
