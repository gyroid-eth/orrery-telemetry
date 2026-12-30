"""Opt-in file and image previews in the mobile conversation, on loopback fixtures.

The relay keeps cockpit reference IDs to itself and gives the phone its own
opaque IDs. Only a synthetic cockpit is used; no real file, transcript,
cockpit, Tailscale, Mail database or production port is touched.
"""
import base64
from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import struct
import threading
import zlib
from urllib.parse import parse_qs, urlsplit

import pytest

from dashboard import mobile_history as history
from test_mobile_history import OWNER, Store, cockpit, Cockpit, event, get, reader, run, serving

COCKPIT_REF = 'Ck' + 'x' * 28 + '_-'
SECRET = '/Users/someone/private/notes.md'
SIDE = getattr(history, 'MAX_PREVIEW_SIDE', 8192)


def chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))


def png(width=3, height=2, extra=()):
    raw = b''.join(b'\0' + b'\x10\x20\x30\xff' * width for _ in range(height))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0))
            + b''.join(chunk(k, d) for k, d in extra)
            + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


def image(data=None, **extra):
    data = png() if data is None else data
    return {'ok': True, 'kind': 'image', 'mime': 'image/png', 'data': base64.b64encode(data).decode(),
            'width': 3, 'height': 2, 'label': 'chart.png', 'notice': 'Current file · may differ from the recorded edit',
            **extra}


def text(body, **extra):
    return {'ok': True, 'kind': 'text', 'mime': 'text/plain', 'text': body, 'label': 'notes.md',
            'notice': 'Current file · may differ from the recorded edit', 'path': SECRET, **extra}


def fake_cockpit(preview):
    """Conversation pages carry one cockpit reference; previews answer with ``preview``."""
    def reply(q):
        if 'ref' in q:
            return preview(q['ref'][0])
        return 200, {'ok': True, 'agent': q['agent'][0], 'provider': 'claude', 'has_older': False,
                     'events': [event(1, references=[{'id': COCKPIT_REF, 'label': 'notes.md', 'kind': 'file', 'path': SECRET},
                                                     {'id': 'not-a-cockpit-ref', 'label': 'other.md', 'kind': 'file'}])]}
    return cockpit(reply)


def chip_ref(page):
    return page['events'][0]['files'][0]['ref']


# --- reference IDs ------------------------------------------------------------

def test_page_gives_relay_issued_reference_ids_and_never_the_cockpit_ones():
    with fake_cockpit(lambda ref: (200, text('x'))) as port:
        client = history.HistoryClient(port)
        first, again = client.page('Vega'), client.page('Vega')
    dumped = json.dumps(first)
    assert COCKPIT_REF not in dumped and SECRET not in dumped
    files = first['events'][0]['files']
    assert history.TOKEN.fullmatch(files[0]['ref']) and files[0]['label'] == 'notes.md'
    assert files[1] == {'label': 'other.md', 'kind': 'file'}, 'a malformed cockpit reference is not previewable'
    assert chip_ref(again) == chip_ref(first), 'polling reuses the ID instead of growing the table'


def test_preview_calls_the_fixed_cockpit_route_for_a_mobile_rendition():
    with fake_cockpit(lambda ref: (200, text('# Notes\n<script>x</script>'))) as port:
        client = history.HistoryClient(port)
        with serving(reader(client=client)) as relay_port:
            status, body = get(relay_port, '/view/conversation?name=Vega')
            ref = chip_ref(json.loads(body))
            Cockpit.requests.clear()
            status, body = get(relay_port, '/view/conversation/preview?name=Vega&ref=' + ref)
        path, headers = Cockpit.requests[0]
    assert status == 200
    assert urlsplit(path).path == '/telemetry/conversation/preview'
    assert parse_qs(urlsplit(path).query) == {'ref': [COCKPIT_REF], 'mobile': ['1']}
    assert not {'Origin', 'Tailscale-User-Login', 'Cookie'} & set(headers)
    result = json.loads(body)
    assert result == {'ok': True, 'kind': 'text', 'label': 'notes.md', 'text': '# Notes\n<script>x</script>',
                      'truncated': False, 'notice': 'Current file · may differ from the recorded edit'}


def test_html_preview_only_forwards_the_bound_ref_and_optional_image():
    calls = []
    def post(payload):
        calls.append(payload)
        if 'image' in payload:
            return 200, dict(ok=True, png='AAAA')
        return 200, dict(ok=True, kind='html', mime='text/html', text='<h1>Title</h1>',
                         document_path='/tmp/deck.html', editable=['Title'], version='hidden')
    with cockpit(lambda _: (200, dict(ok=True, events=[event(1, references=[
            dict(id=COCKPIT_REF, label='deck.html', kind='file', format='html')])]))) as port:
        Cockpit.post_reply = staticmethod(post)
        with serving(reader(client=history.HistoryClient(port))) as relay:
            ref = chip_ref(json.loads(get(relay, '/view/conversation?name=Vega')[1]))
            url = '/view/conversation/preview?name=Vega&ref=' + ref + '&html=1'
            assert get(relay, url, headers={'Host': OWNER['Host']})[0] == 403
            assert get(relay, url.replace('Vega', 'Atlas'))[0] == 410
            for extra in ('&edit=x', '&path=/tmp/a', '&thumbnail=1', '&image=a&image=b'):
                assert get(relay, url + extra)[0] == 400
            assert json.loads(get(relay, url)[1]) == dict(
                ok=True, kind='html', text='<h1>Title</h1>', document_path='/tmp/deck.html')
            image = 'p/図 1.png'
            assert json.loads(get(relay, url + '&image=' + image.encode().hex())[1]) == dict(ok=True, png='AAAA')
            assert calls == [{'ref': COCKPIT_REF}, {'ref': COCKPIT_REF, 'image': image}]
            assert get(relay, '/view/conversation/html-host')[0] == 200


def test_html_legacy_requires_the_missing_route_and_a_valid_read_grant(monkeypatch):
    def missing(self):
        # macOS resets the connection when a request body is left unread.
        self.rfile.read(int(self.headers['Content-Length']))
        self.send_response(404)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.end_headers()
        self.wfile.write(b'404: Not Found')

    answer = dict(ok=True, kind='html', mime='text/html', text='<p>Deck</p>')
    with cockpit(lambda query: (200 if answer['ok'] else 400, answer)) as port:
        api = history.HistoryClient(port)
        ref = api._issue_ref('Vega', COCKPIT_REF)
        # A JSON 404 from a handler is not the missing aiohttp route.
        with pytest.raises(history.HistoryUnavailable, match='history_unavailable'):
            api.html_document('Vega', ref)
        monkeypatch.setattr(Cockpit, 'do_POST', missing)
        assert api.html_document('Vega', ref)['error'] == 'html_update_required'
        assert api.preview('Vega', ref, html=True) == b'<p>Deck</p>'
        answer = dict(ok=False, error='reference_expired')
        with pytest.raises(LookupError):
            api.html_document('Vega', ref)
        answer = dict(ok=False, error='preview_too_large')
        with pytest.raises(history.HistoryUnavailable, match='preview_too_large'):
            api.html_document('Vega', ref)


def test_html_navigation_is_full_length_sandboxed_and_owner_authenticated():
    import http.client

    document = '<!doctype html><h1>Local example</h1><!--' + 'x' * (3584 * 1024) + '-->'
    def reply(query):
        if 'ref' not in query:
            return 200, dict(ok=True, events=[event(1, references=[
                dict(id=COCKPIT_REF, label='demo.html', kind='file', format='html')])])
        assert query == {'ref': [COCKPIT_REF], 'mobile': ['1'], 'html': ['1']}
        return 200, dict(ok=True, kind='html', mime='text/html', text=document)

    with cockpit(reply) as port, serving(reader(client=history.HistoryClient(port))) as relay_port:
        status, raw = get(relay_port, '/view/conversation?name=Vega')
        chip = json.loads(raw)['events'][0]['files'][0]
        assert status == 200 and chip['format'] == 'html'
        url = '/view/conversation/html?name=Vega&ref=' + chip['ref']
        assert get(relay_port, url, headers={'Host': OWNER['Host']})[0] == 403
        assert get(relay_port, url.replace('Vega', 'Atlas'))[0] == 410

        con = http.client.HTTPConnection('127.0.0.1', relay_port, timeout=5)
        try:
            con.request('GET', url, headers=OWNER)
            response = con.getresponse()
            assert response.status == 200
            assert response.getheader('Content-Type') == 'text/html; charset=utf-8'
            assert response.getheader('Cache-Control') == 'no-store'
            policy = response.getheader('Content-Security-Policy')
            assert "sandbox allow-scripts; default-src 'none'" in policy
            assert response.read().decode() == document
        finally:
            con.close()


def test_html_limit_counts_utf8_bytes_after_json_unescaping():
    document = '"' * (8 * 1024 * 1024 - 2) + 'é'
    with fake_cockpit(lambda ref: (200, dict(ok=True, kind='html', mime='text/html', text=document))) as port:
        client = history.HistoryClient(port)
        ref = chip_ref(client.page('Vega'))
        assert client.preview('Vega', ref, html=True) == document.encode()
        document += 'x'
        with pytest.raises(history.HistoryUnavailable) as error:
            client.preview('Vega', ref, html=True)
        assert error.value.code == 'preview_too_large'


def test_html_at_sixfold_json_escape_limit():
    document = '\x7f' * (8 * 1024 * 1024)
    with fake_cockpit(lambda ref: (200, dict(ok=True, kind='html', mime='text/html', text=document))) as port:
        client = history.HistoryClient(port)
        assert client.preview('Vega', chip_ref(client.page('Vega')), html=True) == document.encode()


@pytest.mark.parametrize('legacy', [False, True])
def test_direct_image_path_requests_mobile_rendition(legacy):
    bodies = []

    def post(body):
        bodies.append(body)
        if legacy and 'name' in body:
            return 400, {'error': 'invalid_query'}
        return 200, image()

    with fake_cockpit(None) as port:
        Cockpit.post_reply = staticmethod(post)
        assert history.HistoryClient(port).path('Vega', '/fixture/chart.png')['data'] == image()['data']
    route = '/telemetry/conversation/path-image'
    assert [path for path, _ in Cockpit.requests] == [route + '?mobile=1'] + ([route] if legacy else [])
    assert bodies == [dict(name='Vega', path='/fixture/chart.png')] + ([dict(path='/fixture/chart.png')] if legacy else [])


def test_phone_document_tokens_and_native_range_are_pinned_to_the_owner():
    doc = 'D' * 32
    child = 'N' * 32
    binary = 'M' * 32
    pdf = b'%PDF-1.4\nfixture'
    target = '資料.pdf'
    note = '次のノート'
    relative = '../docs/Guide%20one.md'
    child_text = '# 次のノート\n\n' + 'Paragraph.\n\n' * 3000 + '## Linked heading'
    calls = []
    old_cockpit = False

    class DocumentCockpit(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, status, mime, data, content_range=None):
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data)))
            if content_range is not None:
                self.send_header('Content-Range', content_range)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append((self.command, self.path, request))
            assert self.path == '/telemetry/conversation/markdown-note?mobile=1'
            assert request['document'] == doc
            if 'links' in request:
                targets = request['links']
                assert targets in ([note, 'missing'], [{'target': relative}])
                if targets == [note, 'missing']:
                    result = dict(ok=True, available=[True, False])
                elif old_cockpit:
                    self.send(400, 'application/json', history.encode(dict(ok=False, error='invalid_query')))
                    return
                else:
                    result = dict(ok=True, available=[True])
            elif request.get('media') == 'pdf':
                assert request == dict(document=doc, target=target, wiki=True, media='pdf')
                result = dict(ok=True, kind='pdf', mime='application/pdf', label=target, media=binary)
            else:
                assert request in (dict(document=doc, target=note),
                                   dict(document=doc, target=relative, wiki=False))
                result = text(child_text, document=child, document_path='/fixture/vault/Guide one.md')
            self.send(200, 'application/json', history.encode(result))

        def do_GET(self):
            parts = urlsplit(self.path)
            query = parse_qs(parts.query)
            calls.append((self.command, parts.path, query))
            if parts.path == '/telemetry/conversation/preview':
                assert query == {'ref': [COCKPIT_REF], 'mobile': ['1']}
                self.send(200, 'application/json', history.encode(text('# Root', document=doc,
                                                                     document_path='/fixture/vault/root.md')))
                return
            assert parts.path == '/telemetry/conversation/markdown-media'
            assert query == {'media': [binary]}
            rng = self.headers.get('Range')
            if rng == 'bytes=0-3':
                self.send(206, 'application/pdf', pdf[:4], f'bytes 0-3/{len(pdf)}')
            elif rng == 'bytes=128-':
                self.send(416, 'application/octet-stream', b'', f'bytes */{len(pdf)}')
            else:
                assert rng is None
                self.send(200, 'application/pdf', pdf)

        do_HEAD = do_GET

    def request(port, method, path, payload=None, **extra):
        headers = {**OWNER, **extra}
        body = None
        if payload is not None:
            headers.update({'Content-Type': 'application/json', 'Origin': 'https://' + OWNER['Host']})
            body = history.encode(payload)
        con = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        try:
            con.request(method, path, body=body, headers=headers)
            result = con.getresponse()
            return result.status, result.headers, result.read()
        finally:
            con.close()

    now = [0]
    with serving(ThreadingHTTPServer(('127.0.0.1', 0), DocumentCockpit)) as upstream:
        client = history.HistoryClient(upstream, clock=lambda: now[0])
        ref = client._issue_ref('Vega', COCKPIT_REF)
        with serving(reader(client=client)) as port:
            status, body = get(port, '/view/conversation/preview?name=Vega&ref=' + ref)
            assert status == 200 and doc.encode() not in body
            initial = json.loads(body)
            assert initial['document_path'] == '/fixture/vault/root.md'
            document = initial['document']
            path = '/view/conversation/document'
            payload = dict(name='Vega', document=document, links=[{'target': relative}, note, 'missing'])
            assert request(port, 'POST', path, payload, **{'Tailscale-User-Login':'other@example.test'})[0] == 403
            assert request(port, 'POST', path, dict(payload,name='Atlas'))[0] == 410
            assert request(port, 'POST', path, dict(payload,document=doc))[0] == 400
            assert request(port, 'POST', path, dict(payload,links=[{'target': relative, 'wiki': True}]))[0] == 400
            assert len(calls) == 1
            status, _, body = request(port, 'POST', path, payload)
            assert status == 200 and json.loads(body)['available'] == [True, True, False]
            old_cockpit = True
            status, _, body = request(port, 'POST', path, payload)
            assert status == 200 and json.loads(body)['available'] == [False, True, False]
            old_cockpit = False
            request_body = dict(name='Vega', document=document)
            status, _, body = request(port, 'POST', path, dict(request_body,target=note))
            assert status == 200 and child.encode() not in body
            assert history.TOKEN.fullmatch(json.loads(body)['document'])
            status, _, body = request(port, 'POST', path, dict(request_body,target=relative,wiki=False))
            assert status == 200 and child.encode() not in body
            assert json.loads(body)['text'] == child_text
            assert json.loads(body)['truncated'] is False
            assert json.loads(body)['document_path'] == '/fixture/vault/Guide one.md'
            status, _, body = request(port, 'POST', path, dict(request_body,target=target,wiki=True,media='pdf'))
            assert status == 200 and binary.encode() not in body
            assert [call[0] for call in calls] == ['GET'] + ['POST'] * 7
            media_ref = json.loads(body)['media_ref']
            url = '/view/conversation/document-media?name=Vega&ref=' + media_ref
            status, headers, body = request(port, 'HEAD', url)
            assert status == 200 and headers['Content-Type'] == 'application/pdf' and body == b''
            assert headers['X-Frame-Options'] == 'SAMEORIGIN'
            assert request(port, 'GET', url.replace('Vega','Atlas'))[0] == 410
            assert request(port, 'GET', url, Range='bytes=0-3,5-8')[0] == 400
            status, headers, body = request(port, 'GET', url, Range='bytes=0-3')
            assert status == 206 and headers['Content-Range'] == f'bytes 0-3/{len(pdf)}' and body == pdf[:4]
            status, headers, body = request(port, 'GET', url, Range='bytes=128-')
            assert status == 416 and headers['Content-Range'] == f'bytes */{len(pdf)}' and body == b''
            now[0] += history.DOCUMENT_SECONDS
            assert request(port, 'POST', path, payload)[0] == 410
            assert request(port, 'GET', url)[0] == 410



def test_markdown_images_relay_distinct_visible_targets_and_use_the_existing_preview():
    local = '/private/tmp/plot.png'
    home = '~/reports/図 1.JPEG'
    hidden = '/private/tmp/unshown.png'
    remote = 'https://fixture.invalid/remote.png'
    home_ref = 'Home' + 'a' * 28
    raw = event(1, text=f'![Graph]({local}) ![Web]({remote})',
                mail=[dict(direction='received', body=f'![図](<{home}>)')],
                markdown_images=[
                    {'target': local, 'id': COCKPIT_REF},
                    {'target': local, 'id': 'b' * 32},
                    {'target': home, 'id': home_ref},
                    {'target': hidden, 'id': 'c' * 32},
                    {'target': remote, 'id': 'd' * 32},
                ])

    def reply(query):
        if 'ref' in query:
            return 200, image()
        return 200, dict(ok=True, events=[raw])

    with cockpit(reply) as port:
        client = history.HistoryClient(port)
        with serving(reader(client=client)) as relay_port:
            status, body = get(relay_port, '/view/conversation?name=Vega')
            assert status == 200
            refs = json.loads(body)['events'][0]['markdown_images']
            assert [item['target'] for item in refs] == [local, home]
            assert all(history.TOKEN.fullmatch(item['ref']) for item in refs)
            assert all(secret not in body.decode() for secret in (COCKPIT_REF, home_ref, hidden))
            Cockpit.requests.clear()
            other_route = '/view/conversation/preview?name=Atlas&ref=' + refs[0]['ref']
            assert get(relay_port, other_route)[0] == 410
            assert Cockpit.requests == []
            route = '/view/conversation/preview?name=Vega&ref=' + refs[1]['ref'] + '&thumbnail=1'
            status, body = get(relay_port, route)
    path, _ = Cockpit.requests[0]
    assert urlsplit(path).path == '/telemetry/conversation/preview'
    assert parse_qs(urlsplit(path).query) == {'ref': [home_ref], 'mobile': ['1'], 'thumbnail': ['1']}
    assert status == 200 and json.loads(body)['kind'] == 'image'


@pytest.mark.parametrize('query,status', [
    ('name=Vega&ref=' + 'a' * 32 + '&path=/tmp/x', 400), ('name=Vega&ref=' + COCKPIT_REF, 400),
    ('name=Vega&ref=/Users/x/notes.md', 400), ('name=Vega', 400), ('ref=' + 'a' * 32, 400),
    ('name=Nobody&ref=' + 'a' * 32, 404), ('name=Vega&ref=' + 'a' * 32, 410),
])
def test_preview_takes_only_a_name_and_an_issued_id(query, status):
    with fake_cockpit(lambda ref: pytest.fail('cockpit must not be asked')) as port:
        with serving(reader(client=history.HistoryClient(port))) as relay_port:
            assert get(relay_port, '/view/conversation/preview?' + query)[0] == status
        assert Cockpit.requests == []


def test_an_id_issued_for_one_agent_does_not_open_another_agents_file():
    with fake_cockpit(lambda ref: pytest.fail('cockpit must not be asked')) as port:
        client = history.HistoryClient(port)
        ref = chip_ref(client.page('Vega'))
        with serving(reader(client=client)) as relay_port:
            Cockpit.requests.clear()
            assert get(relay_port, '/view/conversation/preview?name=Atlas&ref=' + ref)[0] == 410
        assert Cockpit.requests == []


def test_preview_route_is_absent_when_history_is_off():
    with serving(reader(enabled=False)) as port:
        assert get(port, '/view/conversation/preview?name=Vega&ref=' + 'a' * 32)[0] == 404


def test_the_least_recent_preview_id_goes_first_and_cockpit_expiry_is_410(monkeypatch):
    monkeypatch.setattr(history, 'MAX_REFS', 2)
    with fake_cockpit(lambda ref: (400, {'ok': False, 'error': 'reference_expired'})) as port:
        client = history.HistoryClient(port)
        ref = chip_ref(client.page('Vega'))
        with pytest.raises(LookupError):
            client.preview('Vega', ref)
        for name in ('Atlas', 'Lyra'):
            client.page(name)
        assert len(client._refs) == len(client._ref_keys) == 2
        Cockpit.requests.clear()
        with pytest.raises(LookupError):
            client.preview('Vega', ref)
        assert Cockpit.requests == []


# --- bounded results ------------------------------------------------------------

def preview_of(answer):
    with fake_cockpit(lambda ref: answer) as port:
        client = history.HistoryClient(port)
        return client.preview('Vega', chip_ref(client.page('Vega')))


def test_text_preview_keeps_only_the_start():
    result = preview_of((200, text('あ' * history.MAX_PREVIEW_TEXT)))
    assert len(result['text'].encode()) <= history.MAX_PREVIEW_TEXT and result['truncated'] is True
    assert 'path' not in result


def test_image_preview_passes_only_a_plain_bounded_png():
    result = preview_of((200, image()))
    assert result == {'ok': True, 'kind': 'image', 'label': 'chart.png', 'width': 3, 'height': 2,
                      'data': base64.b64encode(png()).decode(), 'notice': 'Current file · may differ from the recorded edit'}


@pytest.mark.parametrize('answer,code', [
    (image(png(extra=[(b'tEXt', b'Comment\0' + SECRET.encode())])), 'preview_unavailable'),
    (image(png(), width=4), 'preview_unavailable'),
    (image(png()[:-4] + b'\0\0\0\0'), 'preview_unavailable'),
    (image(png(), mime='text/html'), 'preview_type_denied'),
    ({**image(), 'data': '<svg onload=x>'}, 'preview_unavailable'),
    (image(png(4001, 2000), width=4001, height=2000), 'preview_pixel_limit'),
    (image(png(SIDE + 1, 1), width=SIDE + 1, height=1), 'preview_too_large'),
    ({'ok': True, 'kind': 'html', 'text': '<b>x</b>'}, 'preview_type_denied'),
])
def test_unsafe_or_oversized_images_are_refused(answer, code):
    with pytest.raises(history.HistoryUnavailable) as caught:
        preview_of((200, answer))
    assert caught.value.code == code


def test_an_oversized_cockpit_answer_is_refused_before_reading(monkeypatch):
    monkeypatch.setattr(history, 'MAX_PREVIEW_UPSTREAM', 4096)
    with pytest.raises(history.HistoryUnavailable) as caught:
        preview_of((200, text('x' * 8192)))
    assert caught.value.code == 'preview_too_large'


@pytest.mark.parametrize('error', ['preview_path_denied', 'preview_too_large', 'preview_type_denied',
                                   'preview_changed', 'preview_permission_denied', 'history_unconfirmed',
                                   'something /Users/x', ['preview_changed']])
def test_cockpit_refusals_reach_the_phone_as_fixed_codes(error):
    with fake_cockpit(lambda ref: (400, {'ok': False, 'error': error, 'path': SECRET})) as port:
        client = history.HistoryClient(port)
        with serving(reader(client=client)) as relay_port:
            ref = chip_ref(json.loads(get(relay_port, '/view/conversation?name=Vega')[1]))
            status, body = get(relay_port, '/view/conversation/preview?name=Vega&ref=' + ref)
    assert SECRET.encode() not in body
    assert json.loads(body)['error'] == (error if isinstance(error, str) and error.startswith(('preview_', 'history_')) else 'preview_unavailable')


# --- phone ---------------------------------------------------------------------

PNG64 = base64.b64encode(png()).decode()
REF = 'b' * 32


def phone(body):
    run(r'''
      const PNG64=%s,REF=%s;
      const withFile=(files)=>({body:{ok:true,agent:'Vega',older:null,limited:false,events:[{id:'1',kind:'text',role:'assistant',text:'see file',ts:'',truncated:false,files}]}});
      const chip=root=>root.all().find(e=>e.className.startsWith('conversation-chip'));
      const panel=root=>root.all().find(e=>e.className==='conversation-preview');
      ''' % (json.dumps(PNG64), json.dumps(REF)) + body)


def test_phone_shows_a_text_preview_as_text_and_closes_it():
    phone(r'''
      const evil='<img src=x onerror=alert(1)><script>alert(2)</script>';
      reply=async url=>url.startsWith('/view/conversation/preview?')
        ?{body:{ok:true,kind:'text',label:'notes.txt',text:evil,truncated:true,notice:'Current file · may differ from the recorded edit'}}
        :withFile([{label:'notes.txt',kind:'file',ref:REF},{label:'plain.txt',kind:'file'}]);
      const root=C.mount('Vega');body.append(root);await settle();
      const chips=root.all().filter(e=>e.className.startsWith('conversation-chip'));
      assert.equal(chips[0].tagName,'BUTTON');assert.equal(chips[1].tagName,'SPAN','no ID, no preview');
      await chips[0].onclick();await settle();
      assert.equal(fetches.at(-1).url,'/view/conversation/preview?name=Vega&ref='+REF);
      const p=panel(root);assert.ok(p);
      const pre=p.all().find(e=>e.tagName==='PRE');assert.equal(pre.textContent,evil);
      assert.ok(!p.all().some(e=>['IMG','SCRIPT'].includes(e.tagName)));
      assert.ok(p.textContent.includes('Showing the start of the file'));
      assert.ok(p.textContent.includes('may differ'));
      p.all().find(e=>e.tagName==='BUTTON'&&e.title==='Close').onclick();
      assert.equal(panel(root),undefined);
      C.unmount();
    ''')


def apng(side, frames=2, sequence=2, offset=0):
    def control(seq, x):
        return chunk(b'fcTL', struct.pack('>IIIIIHHBB', seq, side, side, x, 0, 1, 10, 0, 0))

    def pixels(color):
        return zlib.compress((b'\0' + color * side) * side, level=0)

    return (png(side, side)[:33] + chunk(b'acTL', struct.pack('>II', frames, 0))
            + control(0, 0) + chunk(b'IDAT', pixels(b'\xff\0\0\xff'))
            + control(1, offset) + chunk(b'fdAT', struct.pack('>I', sequence) + pixels(b'\0\xff\0\xff'))
            + chunk(b'IEND', b''))


@pytest.mark.parametrize('bad', [apng(2, frames=3), apng(2, sequence=4), apng(2, offset=1)])
def test_invalid_animation_is_refused(bad):
    with pytest.raises(history.HistoryUnavailable):
        history.png_size(bad)


def with_palette(data, colors=b'\0\0\0\xff\xff\xff', at=33):
    return data[:at] + chunk(b'PLTE', colors) + data[at:]


@pytest.mark.parametrize('data', [png(2, 2), apng(2)])
def test_one_palette_after_the_header_is_allowed(data):
    assert history.png_size(with_palette(data)) == (2, 2)
    for bad in (with_palette(data, b''), with_palette(data, bytes(4)), with_palette(data, bytes(771)),
                with_palette(with_palette(data)), with_palette(data, at=len(data) - 12)):
        with pytest.raises(history.HistoryUnavailable):
            history.png_size(bad)


@pytest.mark.parametrize('colors', [bytes(3), bytes(768)])
def test_thumbnail_rejects_an_animation_with_a_palette(colors):
    data = with_palette(apng(2), colors)
    with pytest.raises(history.HistoryUnavailable) as error:
        history.thumbnail_preview(history.project_preview(image(data, width=2, height=2)), resize=False)
    assert error.value.code == 'preview_type_denied'


def delta_animation(width, height, frames, *, first=True, later=True):
    def control(seq, w, h):
        return chunk(b'fcTL', struct.pack('>IIIIIHHBB', seq, w, h, 0, 0, 1, 10, 0, 0))

    parts = [history.PNG_SIGNATURE, chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)),
             chunk(b'acTL', struct.pack('>II', frames, 0)), control(0, width, height), chunk(b'IDAT', b'')]
    if first:
        parts.append(chunk(b'IDAT', zlib.compress(bytes((4 * width + 1) * height))))
    for n in range(frames - 1):
        seq = 1 + n * 3
        parts.extend([control(seq, 1, 1), chunk(b'fdAT', struct.pack('>I', seq + 1))])
        if later:
            parts.append(chunk(b'fdAT', struct.pack('>I', seq + 2) + zlib.compress(bytes(5))))
    return b''.join(parts) + chunk(b'IEND', b'')


@pytest.mark.parametrize('w,h,count', [(1, 1, 299), (1, 1, 300), (2000, 3999, 2), (2000, 4000, 2)])
def test_animation_limits_allow_split_data(w, h, count):
    assert history.png_size(delta_animation(w, h, count)) == (w, h)


@pytest.mark.parametrize('w,h,count', [(1, 1, 301), (2000, 4001, 2), (2000, 2667, 3)])
def test_animation_limits_charge_full_canvas_for_deltas(w, h, count):
    with pytest.raises(history.HistoryUnavailable) as error:
        history.png_size(delta_animation(w, h, count))
    assert error.value.code == 'preview_too_large'


def test_animation_rejects_empty_frames_bad_crc_order_and_metadata():
    data = apng(2)
    damaged = bytearray(data)
    damaged[damaged.index(b'fdAT') + 8] ^= 1
    for bad in (delta_animation(2, 2, 2, first=False), delta_animation(2, 2, 2, later=False),
                apng(2, frames=0), apng(2, frames=1), bytes(damaged),
                data[:33] + data[53:91] + data[33:53] + data[91:],  # fcTL before acTL
                data[:-12] + chunk(b'tEXt', b'Comment\0hidden') + data[-12:],
                png()[:33] + chunk(b'IDAT', b'') + png()[-12:]):
        with pytest.raises(history.HistoryUnavailable):
            history.png_size(bad)


@pytest.mark.parametrize('legacy', [False, True])
def test_thumbnail_rejects_animation_before_pillow(legacy, monkeypatch):
    client = history.HistoryClient(1)
    ref = client._issue_ref('Vega', COCKPIT_REF)

    def get_preview(route, **kwargs):
        if legacy and 'mobile=1' in route:
            return 400, {'error': 'invalid_query'}
        return 200, image(apng(2), width=2, height=2)

    monkeypatch.setattr(client, '_get', get_preview)
    with pytest.raises(history.HistoryUnavailable) as error:
        client.preview('Vega', ref, thumbnail=True)
    assert error.value.code == 'preview_type_denied'


def test_large_animation_reaches_phone_unchanged():
    data = apng(720)
    assert 3 * 1024 * 1024 < len(data) <= 4 * 1024 * 1024
    answer = preview_of((200, image(data, width=720, height=720)))
    assert base64.b64decode(answer['data']) == data
    phone(r'''
      const answer=%s;
      reply=async url=>url.startsWith('/view/conversation/preview?')?{body:answer}:withFile([{label:'chart.png',kind:'image',ref:REF}]);
      const root=C.mount('Vega');body.append(root);await settle();
      await chip(root).onclick();await settle();
      const img=panel(root).all().find(e=>e.tagName==='IMG');
      assert.equal(img.src,'data:image/png;base64,'+answer.data);
      C.unmount();
    ''' % json.dumps(answer))


def test_phone_keeps_checked_png_in_background_and_clears_it_on_close():
    phone(r'''
      let answer={ok:true,kind:'image',label:'chart.png',data:PNG64,width:3,height:2,notice:'n'};
      reply=async url=>url.startsWith('/view/conversation/preview?')?{body:answer}:withFile([{label:'chart.png',kind:'image',ref:REF}]);
      let root=C.mount('Vega');body.append(root);await settle();
      await chip(root).onclick();await settle();
      let img=panel(root).all().find(e=>e.tagName==='IMG');
      assert.equal(img.src,'data:image/png;base64,'+PNG64);
      // Polls keep the open preview.
      await tick();assert.ok(panel(root));
      doc.hidden=true;docListeners.visibilitychange();
      assert.equal(img.src,'data:image/png;base64,'+PNG64);assert.ok(panel(root));
      doc.hidden=false;docListeners.visibilitychange();await settle();assert.ok(panel(root));
      C.unmount();assert.equal(img.src,'','leaving drops the image data');assert.equal(root.textContent,'');
      for(const bad of [{...answer,mime:'text/html'},{...answer,data:'<svg onload=x>'},{...answer,data:'iVBO'.repeat(3)},{...answer,width:0},{...answer,kind:'html'}]){
        answer=bad;root=C.mount('Vega');body.append(root);await settle();
        await chip(root).onclick();await settle();
        assert.ok(!panel(root).all().some(e=>e.tagName==='IMG'),JSON.stringify(bad));
        assert.ok(panel(root).textContent.includes('unavailable'));
        C.unmount();
      }
    ''')


def test_phone_ignores_a_preview_that_answers_after_close():
    phone(r'''
      let release;
      reply=url=>url.startsWith('/view/conversation/preview?')?new Promise(r=>release=r):Promise.resolve(withFile([{label:'chart.png',kind:'image',ref:REF}]));
      const root=C.mount('Vega');body.append(root);await settle();
      chip(root).onclick();await settle();
      panel(root).all().find(e=>e.tagName==='BUTTON'&&e.title==='Close').onclick();
      release({body:{ok:true,kind:'image',label:'chart.png',data:PNG64,width:3,height:2,notice:'n'}});await settle();
      assert.equal(panel(root),undefined);assert.ok(!root.all().some(e=>e.tagName==='IMG'));
      C.unmount();
    ''')


def test_phone_explains_expired_and_refused_previews():
    phone(r'''
      let answer={status:410,body:{ok:false,error:'preview_expired'}};
      reply=async url=>url.startsWith('/view/conversation/preview?')?answer:withFile([{label:'a.md',kind:'file',ref:REF}]);
      const root=C.mount('Vega');body.append(root);await settle();
      await chip(root).onclick();await settle();
      assert.ok(panel(root).textContent.includes('expired'));
      answer={body:{ok:false,error:'preview_path_denied'}};
      await chip(root).onclick();await settle();
      assert.equal(root.all().filter(e=>e.className==='conversation-preview').length,1,'one preview at a time');
      assert.ok(panel(root).textContent.includes('outside the agent’s folders'));assert.ok(!panel(root).textContent.includes('private'));
      answer={body:{ok:false,error:'preview_permission_denied'}};
      await chip(root).onclick();await settle();
      assert.ok(panel(root).textContent.includes('OS permissions do not allow reading this file'));
      C.unmount();
    ''')


# --- r2: review follow-ups ------------------------------------------------------

def test_a_cockpit_record_too_large_reads_as_a_preview_limit():
    with pytest.raises(history.HistoryUnavailable) as caught:
        preview_of((400, {'ok': False, 'error': 'record_too_large'}))
    assert caught.value.code == 'preview_too_large'


def test_png_bytes_after_iend_are_refused():
    with pytest.raises(history.HistoryUnavailable) as caught:
        preview_of((200, image(png() + b'hidden')))
    assert caught.value.code == 'preview_unavailable'


def test_issuing_ids_for_a_page_does_not_walk_the_whole_table():
    from collections import OrderedDict

    class Counting(OrderedDict):
        walked = 0
        def __iter__(self):
            for key in super().__iter__():
                type(self).walked += 1
                yield key
        def items(self):
            for key, value in super().items():
                type(self).walked += 1
                yield key, value
        def values(self):
            for value in super().values():
                type(self).walked += 1
                yield value

    client = history.HistoryClient(1)
    client._refs = Counting()
    for i in range(history.MAX_REFS):
        client._issue_ref('Vega', 'R%031d' % i)
    Counting.walked = 0
    page_refs = ['R%031d' % i for i in range(history.MAX_REFS - 320, history.MAX_REFS)]
    issued = [client._issue_ref('Vega', ref) for ref in page_refs]
    # At most a peek at the oldest entry per issue, not a walk of the table.
    assert Counting.walked <= 2 * len(page_refs), Counting.walked
    assert issued == [client._issue_ref('Vega', ref) for ref in page_refs]


@contextmanager
def raw_cockpit(preview_bytes):
    """A cockpit that answers previews with hand-written bytes, headers and all."""
    import socket
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0)); listener.listen(8)
    stop = threading.Event()
    def serve():
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                request = conn.recv(65536).decode('latin-1')
                if 'preview?' in request:
                    head, body, hold = preview_bytes()
                    conn.sendall(head + body)
                    stop.wait(hold)
                    continue
                payload = json.dumps({'ok': True, 'has_older': False, 'events': [
                    event(1, references=[{'id': COCKPIT_REF, 'label': 'chart.png', 'kind': 'image'}])]}).encode()
                conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n'
                             b'Connection: close\r\n\r\n' % len(payload) + payload)
    worker = threading.Thread(target=serve, daemon=True); worker.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set(); listener.close(); worker.join(3)


def headers(length):
    return b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n' % length


def test_a_declared_oversized_answer_is_refused_without_waiting_for_its_body():
    import time
    with raw_cockpit(lambda: (headers(history.MAX_PREVIEW_UPSTREAM + 1), b'', 4)) as port:
        client = history.HistoryClient(port)
        ref = chip_ref(client.page('Vega'))
        started = time.monotonic()
        with pytest.raises(history.HistoryUnavailable) as caught:
            client.preview('Vega', ref)
        elapsed = time.monotonic() - started
    assert caught.value.code == 'preview_too_large' and elapsed < 2, (caught.value.code, elapsed)


def test_a_body_shorter_than_its_content_length_is_refused():
    body = json.dumps(image()).encode()
    with raw_cockpit(lambda: (headers(len(body) + 100), body, 0)) as port:
        client = history.HistoryClient(port)
        ref = chip_ref(client.page('Vega'))
        with pytest.raises(history.HistoryUnavailable) as caught:
            client.preview('Vega', ref)
    assert caught.value.code == 'history_unavailable'


def test_phone_closes_an_open_preview_when_history_is_hidden_or_changed():
    phone(r'''
      for(const [status,error] of [[200,'history_stale'],[200,'history_unconfirmed'],[409,'history_changed']]){
        let hidden=false;
        reply=async url=>url.startsWith('/view/conversation/preview?')
          ?{body:{ok:true,kind:'text',label:'notes.md',text:'secret-ish text',truncated:false,notice:'n'}}
          :hidden?{status,body:{ok:false,error,reason_code:''}}:withFile([{label:'notes.md',kind:'file',ref:REF}]);
        const root=C.mount('Vega');body.append(root);await settle();
        await chip(root).onclick();await settle();assert.ok(panel(root));
        hidden=true;await tick();
        assert.equal(panel(root),undefined,error);assert.ok(!root.textContent.includes('secret-ish text'),error);
        C.unmount();
      }
    ''')


def test_phone_builds_nothing_from_a_preview_that_answers_after_close():
    phone(r'''
      const made=[];const create=doc.createElement;doc.createElement=t=>{const e=create(t);made.push(e);return e;};
      let release;
      reply=url=>url.startsWith('/view/conversation/preview?')?new Promise(r=>release=r):Promise.resolve(withFile([{label:'chart.png',kind:'image',ref:REF}]));
      const root=C.mount('Vega');body.append(root);await settle();
      chip(root).onclick();await settle();
      panel(root).all().find(e=>e.tagName==='BUTTON'&&e.title==='Close').onclick();
      const before=made.length;
      release({body:{ok:true,kind:'image',label:'chart.png',data:PNG64,width:3,height:2,notice:'n'}});await settle();
      assert.equal(made.length,before,'no element is built for a closed preview');
      assert.ok(!made.some(e=>e.tagName==='IMG'));
      C.unmount();
    ''')


def test_a_slow_poll_keeps_the_preview_and_a_slow_reopen_uses_the_offline_copy():
    phone(r'''
      let slowPoll=false,slowPreview=true;
      reply=async url=>url.startsWith('/view/conversation/preview?')
        ?(slowPreview?{status:503,body:{ok:false,error:'history_slow'}}:{body:{ok:true,kind:'text',label:'notes.md',text:'kept text',truncated:false,notice:'n'}})
        :slowPoll?{status:503,body:{ok:false,error:'history_slow',reason_code:''}}:withFile([{label:'notes.md',kind:'file',ref:REF}]);
      const root=C.mount('Vega');body.append(root);await settle();
      await chip(root).onclick();await settle();
      assert.ok(panel(root).textContent.includes('Tap the file again'),panel(root).textContent);
      slowPreview=false;await chip(root).onclick();await settle();
      slowPoll=true;await tick();
      assert.ok(panel(root)&&panel(root).textContent.includes('kept text'),'a slow poll is only a delay');
      slowPreview=true;await chip(root).onclick();await settle();
      assert.ok(panel(root).textContent.includes('kept text'));
      assert.ok(panel(root).all().some(e=>e.title==='Offline copy'));
      C.unmount();
    ''')


# --- Save ------------------------------------------------------------------------

def save_phone(body):
    phone(r'''
      const made=[],revoked=[],clicks=[];
      context.Blob=Blob;context.atob=atob;
      context.URL={createObjectURL(b){made.push(b);return 'blob:saved-'+made.length;},revokeObjectURL(u){revoked.push(u);}};
      El.prototype.click=function(){clicks.push({download:this.download,href:this.href,attached:this.isConnected,tag:this.tagName});};
      const save=root=>panel(root)?.all().find(e=>e.tagName==='BUTTON'&&e.title==='Download file');
      const close=root=>panel(root).all().find(e=>e.tagName==='BUTTON'&&e.title==='Close');
      ''' + body)


def test_save_writes_the_previewed_text_and_makes_no_request():
    save_phone(r'''
      const shown='line 1\n<script>alert(1)</script>\n';
      reply=async url=>url.startsWith('/view/conversation/preview?')
        ?{body:{ok:true,kind:'text',label:'notes.md',text:shown,truncated:false,notice:'n'}}
        :withFile([{label:'notes.md',kind:'file',ref:REF}]);
      const root=C.mount('Vega');body.append(root);await settle();
      await chip(root).onclick();await settle();
      const before=fetches.length;
      save(root).onclick();
      assert.equal(fetches.length,before,'Save sends nothing');
      assert.equal(clicks.length,1);assert.equal(clicks[0].tag,'A');assert.equal(clicks[0].download,'notes.md');
      assert.equal(clicks[0].href,'blob:saved-1');assert.ok(clicks[0].attached);
      assert.equal(made[0].type,'text/plain;charset=utf-8');assert.equal(await made[0].text(),shown);
      assert.ok(!panel(root).all().some(e=>e.tagName==='A'),'the anchor does not stay');
      // A second Save replaces the first URL; Close revokes the last one.
      save(root).onclick();assert.deepEqual(revoked,['blob:saved-1']);
      close(root).onclick();assert.deepEqual(revoked,['blob:saved-1','blob:saved-2']);
      C.unmount();
    ''')


def test_saved_text_that_a_viewer_could_render_gets_a_txt_name():
    save_phone(r'''
      let label;
      reply=async url=>url.startsWith('/view/conversation/preview?')
        ?{body:{ok:true,kind:'text',label,text:'<svg onload=x>',truncated:false,notice:'n'}}
        :withFile([{label,kind:'file',ref:REF}]);
      for(const [given,want] of [['page.html','page.html.txt'],['x.SVG','x.SVG.txt'],['a.xhtml','a.xhtml.txt'],['feed.xml','feed.xml.txt'],
                                 ['notes.md','notes.md'],['report\u202etxt.html','reporttxt.html.txt']]){
        label=given;clicks.length=0;const root=C.mount('Vega');body.append(root);await settle();
        await chip(root).onclick();await settle();save(root).onclick();
        assert.equal(clicks[0].download,want,given);C.unmount();
      }
    ''')


def test_save_writes_the_checked_png_bytes_with_a_png_name():
    save_phone(r'''
      let label='shots/photo.jpg';
      reply=async url=>url.startsWith('/view/conversation/preview?')
        ?{body:{ok:true,kind:'image',label,data:PNG64,width:3,height:2,notice:'n'}}
        :withFile([{label,kind:'image',ref:REF}]);
      let root=C.mount('Vega');body.append(root);await settle();
      await chip(root).onclick();await settle();
      save(root).onclick();
      assert.equal(clicks[0].download,'photo.jpg.png');
      assert.equal(made[0].type,'image/png');
      assert.deepEqual(Buffer.from(await made[0].arrayBuffer()),Buffer.from(PNG64,'base64'));
      // Background retains this in-memory preview; leaving revokes its URL.
      doc.hidden=true;docListeners.visibilitychange();assert.deepEqual(revoked,[]);
      doc.hidden=false;docListeners.visibilitychange();await settle();C.unmount();
      assert.deepEqual(revoked,['blob:saved-1']);
      for(const [given,want] of [['..','image.png'],['a\\b\u0007c.PNG','bc.PNG'],['x'.repeat(300),'x'.repeat(120)+'.png'],
                                 ['shot\u202egnp.html','shotgnp.html.png'],['a\u0085\u200e\u2066b.png','ab.png']]){
        label=given;clicks.length=0;root=C.mount('Vega');body.append(root);await settle();
        await chip(root).onclick();await settle();save(root).onclick();
        assert.equal(clicks[0].download,want,given);C.unmount();
      }
    ''')


def test_no_save_without_a_shown_preview():
    save_phone(r'''
      let answer={ok:false,error:'preview_type_denied'};
      reply=async url=>url.startsWith('/view/conversation/preview?')?{body:answer}:withFile([{label:'chart.png',kind:'image',ref:REF}]);
      for(const bad of [answer,{ok:true,kind:'image',label:'chart.png',data:'<svg onload=x>',width:3,height:2},{ok:true,kind:'html',label:'a.html',text:'<b>'}]){
        answer=bad;const root=C.mount('Vega');body.append(root);await settle();
        await chip(root).onclick();await settle();
        assert.equal(save(root),undefined,JSON.stringify(bad));C.unmount();
      }
      assert.equal(made.length,0);
    ''')


def test_phone_shows_chips_on_a_tool_row_and_opens_the_preview():
    # The cockpit attaches references to file tool calls, not to text bubbles.
    phone(r'''
      reply=async url=>url.startsWith('/view/conversation/preview?')
        ?{body:{ok:true,kind:'text',label:'notes.md',text:'# Notes',truncated:false,notice:'n'}}
        :{body:{ok:true,agent:'Vega',older:null,limited:false,events:[
           {id:'1',kind:'tool',role:'assistant',text:'Write',ts:'',truncated:false,files:[{label:'notes.md',kind:'file',ref:REF}]}]}};
      const root=C.mount('Vega');body.append(root);await settle();
      const row=root.all().find(e=>e.className==='conversation-tool');
      const c=row.all().find(e=>e.className.startsWith('conversation-chip'));
      assert.ok(c,'the chip is inside the tool row');assert.equal(c.tagName,'BUTTON');
      await c.onclick();await settle();
      assert.equal(fetches.at(-1).url,'/view/conversation/preview?name=Vega&ref='+REF);
      assert.ok(panel(root));
      C.unmount();
    ''')


def test_a_recorded_claude_write_call_reaches_the_phone_as_a_previewable_chip():
    # The shape the cockpit returns for a Claude record (measured with the real
    # backend over a Claude transcript): the reference rides on the tool event.
    cockpit_page = {'ok': True, 'agent': 'Vega', 'provider': 'claude', 'mode': 'cursor', 'events': [
        {'kind': 'text', 'role': 'user', 'text': 'Write the notes and show them.', 'ts': '2026-11-06T03:20:00Z',
         'id': '0:0:0', 'cursor_before': 'e3a9b3c20f3ba97fb963d683:0:0:0', 'cursor_after': 'e3a9b3c20f3ba97fb963d683:394:0:0'},
        {'kind': 'tool', 'role': 'assistant', 'text': 'Write', 'ts': '2026-11-06T03:21:00Z',
         'id': '394:0:1', 'cursor_before': 'e3a9b3c20f3ba97fb963d683:394:0:1', 'cursor_after': 'e3a9b3c20f3ba97fb963d683:890:0:0',
         'references': [{'id': COCKPIT_REF, 'label': 'notes.md', 'kind': 'file'}]},
        {'kind': 'tool', 'role': 'user', 'text': 'Tool result', 'ts': '2026-11-06T03:21:01Z', 'id': '890:0:0',
         'cursor_before': 'e3a9b3c20f3ba97fb963d683:890:0:0', 'cursor_after': 'e3a9b3c20f3ba97fb963d683:1294:0:0'},
    ], 'before': 'e3a9b3c20f3ba97fb963d683:0:0:0', 'after': 'e3a9b3c20f3ba97fb963d683:1294:0:0', 'has_older': False}
    events = history.project_page(cockpit_page, lambda ref: REF)[0]
    tool = next(e for e in events if e['kind'] == 'tool' and e['text'] == 'Write')
    assert tool['files'] == [{'label': 'notes.md', 'kind': 'file', 'ref': REF}]
    phone(r'''
      const events=%s;
      reply=async url=>url.startsWith('/view/conversation/preview?')
        ?{body:{ok:true,kind:'text',label:'notes.md',text:'# Notes',truncated:false,notice:'n'}}
        :{body:{ok:true,agent:'Vega',older:null,limited:false,events}};
      const root=C.mount('Vega');body.append(root);await settle();
      const c=chip(root);assert.ok(c);assert.equal(c.tagName,'BUTTON');
      assert.ok(c.textContent.includes('notes.md'));
      await c.onclick();await settle();assert.ok(panel(root));
      C.unmount();
    ''' % json.dumps(events))


def test_pixel_limit_inclusive():
    assert preview_of((200, image(png(4000, 2000), width=4000, height=2000)))['width'] == 4000
