"""Find on the phone: words go to cockpit in a body, cursors stay on the PC."""
import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from dashboard import mobile_history as history, server
from test_mobile_history import OWNER, Cockpit, cockpit, event, reader, serving

HIT = {'id': 'past.a1.7', 'role': 'assistant', 'ts': '2026-12-01T10:00:00Z', 'excerpt': '余白', 'cursor_after': 'past.a1.f:8', 'path': '/private'}
FOUND = {'ok': True, 'hits': [HIT, {'id': '3', 'role': 'user', 'ts': 'x', 'excerpt': '余白', 'sender': 'Lead', 'to': ['Vega'], 'cursor_after': None},
                              {'id': '日', 'role': 'user'}], 'read': 9, 'before': 'f:2', 'since': '2026-12-01T09:00:00Z',
         'limited': False, 'blocked': False}


def post(port, body, headers=(), path='/view/conversation/find'):
    con = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        con.request('POST', path, body=json.dumps(body), headers={
            **OWNER, 'Origin': 'https://viewer.example.ts.net:9443', 'Content-Type': 'application/json', 'Sec-Fetch-Site': 'same-origin', **dict(headers)})
        response = con.getresponse()
        return response.status, json.loads(response.read())
    finally:
        con.close()


def test_find_gives_a_page_that_ends_with_the_hit_the_page_after_it_and_a_way_on():
    asked, pages = [], []

    def page(query):
        pages.append({key: value[0] for key, value in query.items()})
        forward = 'after' in query
        return 200, {'ok': True, 'events': [event(8 if forward else 7)], 'before': 'f:0', 'has_older': True,
                     'after': 'past..', 'has_newer': forward, 'provider': 'claude'}
    with cockpit(page) as port:
        Cockpit.post_reply = staticmethod(lambda payload: asked.append(payload) or (200, FOUND))
        client = history.HistoryClient(port)
        found = client.find('Vega', '余白')
        assert [hit['id'] for hit in found['hits']] == ['past.a1.7', '3']
        assert (found['hits'][1]['sender'], found['hits'][1]['to'], 'page' in found['hits'][1]) == ('Lead', ['Vega'], False)
        assert 'f:' not in json.dumps(found) and '/private' not in json.dumps(found)
        client.find('Vega', '余白', found['before'])
        assert asked == [{'agent': 'Vega', 'words': '余白'}, {'agent': 'Vega', 'words': '余白', 'before': 'f:2'}]
        around = client.page('Vega', found['hits'][0]['page'])
        after = client.page('Vega', found['hits'][0]['next'])
        client.page('Vega', after['newer'])
        assert 'newer' not in around and after['omitted'] is False
        assert [(p.get('before'), p.get('after')) for p in pages] == [('past.a1.f:8', None), (None, 'past.a1.f:8'), (None, 'past..')]
        assert all('%E4%BD%99' not in path for path, _ in Cockpit.requests)
        with pytest.raises(LookupError):
            client.find('Atlas', '余白', found['before'])


def test_full_masking_context_survives_both_phone_searches():
    excerpt = '…' + '𠮷' * 282 + '余白' + '続' * 468 + '…'
    assert len(excerpt) == 754 and len(excerpt.encode()) > 2048
    hit = dict(HIT, excerpt=excerpt, agent='Vega', kind='agent', ts=10)
    with cockpit(lambda query: (200, {})) as port:
        Cockpit.post_reply = staticmethod(lambda payload: (200, dict(FOUND, hits=[hit])))
        local = reader()
        with serving(reader(client=history.HistoryClient(port))) as phone, serving(local) as relay:
            def forward(method, machine, target, *, body, **kwargs):
                assert method == 'POST' and machine == 'beta'
                status, result = post(phone, json.loads(body), path=target)
                return status, 'application/json', history.encode(result), [], None

            local.mobile_upstream.peer_relay = forward
            for path, body in [('/view/find', {}), ('/view/conversation/find', {'name': 'Vega'})]:
                for dest, prefix in [(phone, ''), (relay, '/view/peer-relay/beta')]:
                    status, result = post(dest, dict(body, words='余白'), path=prefix + path)
                    assert status == 200 and result['hits'][0]['excerpt'] == excerpt


def test_the_route_takes_words_from_the_owner_only():
    calls = []

    class Client:
        def find(self, name, words, page=None):
            calls.append((name, words, page))
            return {'ok': True}
    with serving(reader(client=Client())) as port:
        assert post(port, {'name': 'Vega', 'words': '余白'}) == (200, {'ok': True})
        assert post(port, {'name': 'Vega', 'words': '余白', 'path': '/x'})[0] == 400
        assert post(port, {'name': 'Nobody', 'words': '余白'})[0] == 404
        assert [post(port, {'name': name, 'words': '余白'})[0] for name in (['Vega'], {}, None, 3)] == [400] * 4
        assert post(port, {'name': 'Vega', 'words': '余白'}, {'Tailscale-User-Login': 'other@example.test'})[0] == 403
        assert post(port, {'name': 'Vega', 'words': '余白'}, {'Origin': 'https://other.example.ts.net'})[0] == 403
    assert calls == [('Vega', '余白', None)]


def test_all_agents_are_searched_without_a_path_or_a_cursor_reaching_the_phone():
    hit = {'id': 'c12345678:9', 'ts': 1796119200.5, 'agent': 'CoralHill', 'harness': 'claude', 'kind': 'agent', 'excerpt': '余白', 'live': False,
           'record': 'record-c12345678', 'path': '/private'}
    asked = []
    with cockpit(lambda query: (200, {})) as port:
        Cockpit.post_reply = staticmethod(lambda payload: asked.append(payload) or (200, {
            'ok': True, 'hits': [hit, {**hit, 'record': '../x'}, {**hit, 'agent': '/etc'}, {**hit, 'kind': 'tool'}], 'next': '1.5-c00000000-2-read',
            'back': 1796000000, 'unnamed': 2, 'unread': True}))
        found = history.HistoryClient(port).find_all('余白', '9-c00000000-1-read')
    assert asked == [{'words': '余白', 'next': '9-c00000000-1-read'}]
    assert [one['record'] for one in found['hits']] == ['record-c12345678', None]
    assert (found['next'], found['unnamed'], found['unread']) == ('1.5-c00000000-2-read', 2, 0) and '/private' not in json.dumps(found)


def test_a_recorded_conversation_can_be_read_by_its_name_and_nothing_else_new_can():
    names = []

    class Client:
        def find(self, name, words, page=None):
            names.append(name)
            return {'ok': True}

        def find_all(self, words, next=None):
            names.append('*')
            return {'ok': True}
    with serving(reader(client=Client())) as port:
        assert post(port, {'name': 'record-c12345678', 'words': 'x'})[0] == 200
        assert post(port, {'name': 'record-c12345678-../x', 'words': 'x'})[0] == 404
        assert post(port, {'name': 'record-c1', 'words': 'x'})[0] == 404
        assert post(port, {'words': 'x'}, path='/view/find')[0] == 200
        assert post(port, {'words': 'x', 'name': 'Vega'}, path='/view/find')[0] == 400
        assert post(port, {'words': 'x'}, {'Tailscale-User-Login': 'other@example.test'}, path='/view/find')[0] == 403
    assert names == ['record-c12345678', '*']


@pytest.mark.parametrize('path', ['/view/find', '/view/conversation/find'])
def test_words_never_leave_for_a_mail_only_computer(monkeypatch, path):
    sent = []
    peer = {'label': 'other', 'base_url': 'https://other.example:1', 'ca_cert_path': '', 'cert_sha256': ''}
    monkeypatch.setattr(server, '_mtls_peer_relay', lambda *args, **kw: sent.append(args[3]) or (200, 'application/json', b'{"ok":true}', [], None))
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        for mail_only, status in ((True, 403), (False, 200)):
            monkeypatch.setattr(server, '_load_peer_snapshot_config', lambda: {'peers': {'other': {**peer, 'mail_only': mail_only}}})
            con = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=5)
            con.request('POST', '/api/peer-relay/other' + path, body='{"words":"x"}', headers={'Content-Type': 'application/json'})
            assert con.getresponse().status == status
            assert len(sent) == (0 if mail_only else 1)
    finally:
        httpd.shutdown()
        httpd.server_close()
