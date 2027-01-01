"""Synthetic local phone subscriptions, with no production relay."""
import http.client
import json

from test_mobile_history import OWNER, reader, serving
from dashboard.mobile_history import HistoryClient


def test_ink_requires_owner_and_reviewed_input_and_accepts_long_replay():
    class Sink:
        def ink(self, name, payload):
            assert name == 'Vega' and len(payload['delta']) == 96000
            return {'ok': True}

    server = reader(client=Sink(), terminal=True)
    server.mobile_can_send = lambda: True
    with serving(server) as port:
        def post(owner, size=96000):
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
            try:
                conn.request('POST', '/view/conversation/ink', json.dumps(
                    dict(action='push', name='Vega', delta='a'*size)), headers={
                        **owner, 'Origin':'https://viewer.example.ts.net:9443', 'Content-Type':'application/json'})
                return conn.getresponse().status
            finally:
                conn.close()
        assert post(OWNER) == 200
        # A refusal closes the connection without reading the body, so keep it small
        # enough to be sent before the close.
        assert post({**OWNER, 'Tailscale-User-Login':'other@example.test'}, size=1) == 403
        server.mobile_can_send = lambda: False
        assert post(OWNER, size=1) == 403


def test_document_grant_is_specific_to_agent():
    import pytest
    client = HistoryClient(1)
    media = client._issue_ref('Vega', ('x'*32,'pdf'), kind='document-media')
    with pytest.raises(LookupError):
        client.ink('Atlas', dict(action='join',target=dict(version='b'*64,media=media)))


def test_only_ink_wait_skips_read_diagnostics(monkeypatch):
    import pytest
    from dashboard import mobile_history
    reads = []
    monkeypatch.setattr(mobile_history, 'log_cockpit_read', lambda *args: reads.append(args[0]))
    def unavailable(connection):
        raise ConnectionRefusedError
    monkeypatch.setattr(http.client.HTTPConnection, 'connect', unavailable)
    client = HistoryClient(1)
    for action, count in [('join', 1), ('wait', 1), ('push', 2)]:
        with pytest.raises(mobile_history.HistoryUnavailable):
            client._get('/telemetry/conversation/ink?mobile=1', body={'action':action})
        assert len(reads) == count
