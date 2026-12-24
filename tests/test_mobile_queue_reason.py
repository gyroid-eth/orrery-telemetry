"""Queue receipts keep the old shape unless a send was definitely refused."""
import pytest

from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable


@pytest.mark.parametrize('state', ['accepted', 'drafted', 'unknown', 'refused'])
@pytest.mark.parametrize('extra', [
    {}, {'error': 'editor-not-empty'}, {'error': 'future-reason'}, {'error': ['editor-not-empty']},
    {'error': 'private draft'}, {'error': 'a'*65},
    {'error': 'editor-not-empty', 'text': 'never forward'},
])
def test_queue_receipt_schema(monkeypatch, state, extra):
    client = InputClient(1, 'fixture@example.invalid')
    payload = dict(epoch='a'*32, action='queue', choice='b'*64, revision='c'*64, text='Example')
    reply = dict(contract=CONTRACT, epoch=payload['epoch'], state=state, **extra)
    calls = []

    def post(operation, data, **kwargs):
        calls.append(operation)
        return reply

    monkeypatch.setattr(client, '_post', post)
    if not extra or state == 'refused' and extra in ({'error': 'editor-not-empty'}, {'error': 'future-reason'}):
        assert client.call('queue', payload) == reply
    else:
        with pytest.raises(InputUnavailable, match='input_response_invalid'):
            client.call('queue', payload)
    assert calls == ['queue']
