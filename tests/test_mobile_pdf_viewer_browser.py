"""Browser tests for the lazy in-app PDF.js viewer (phone, tablet, security, edge cases)."""
from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image, ImageChops
import io

from dashboard.mobile_relay import CSP, PANE_CSP, SHELL_CSP, static_assets

ROOT = Path(__file__).resolve().parents[1]


def _build_pdf(objects: list[bytes], root_obj: int = 1, encrypt_obj: int | None = None) -> bytes:
    out = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
    offsets = [0]
    for idx, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f'{idx} 0 obj\n'.encode('ascii') + body + b'\nendobj\n'
    xref_pos = len(out)
    out += f'xref\n0 {len(objects) + 1}\n'.encode('ascii')
    out += b'0000000000 65535 f \n'
    for off in offsets[1:]:
        out += f'{off:010d} 00000 n \n'.encode('ascii')
    extra = f' /Encrypt {encrypt_obj} 0 R' if encrypt_obj else ''
    out += (
        f'trailer\n<< /Size {len(objects) + 1} /Root {root_obj} 0 R{extra} >>\n'
        f'startxref\n{xref_pos}\n%%EOF\n'
    ).encode('ascii')
    return bytes(out)


def make_text_pdf(page_count: int = 3, *, title_prefix: str = 'Synthetic PDF page',
                  extra_page_annots: list[bytes] | None = None,
                  extra_page_drawing: str = '',
                  open_action: bytes | None = None, landscape=()) -> bytes:
    # obj 1: Catalog, obj 2: Pages, obj 3: Font
    # pages start at obj 4 (pair: page, content)
    objs: list[bytes] = []
    kids = ' '.join(f'{4 + i * 2} 0 R' for i in range(page_count))
    cat = f'<< /Type /Catalog /Pages 2 0 R'
    if open_action:
        cat += ' ' + open_action.decode('ascii')
    cat += ' >>'
    objs.append(cat.encode('ascii'))
    objs.append(f'<< /Type /Pages /Kids [{kids}] /Count {page_count} >>'.encode('ascii'))
    objs.append(b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>')

    annot_objs: list[tuple[int, bytes]] = []
    next_id = 4 + page_count * 2
    annot_refs: list[str] = []
    if extra_page_annots:
        for ann in extra_page_annots:
            annot_refs.append(f'{next_id} 0 R')
            annot_objs.append((next_id, ann))
            next_id += 1

    for i in range(page_count):
        content_id = 5 + i * 2
        text = f'{title_prefix} {i + 1} of {page_count}'
        stream = (
            f'0.92 0.94 0.97 rg 36 720 523 64 re f\n'
            f'0.10 0.14 0.20 rg\n'
            f'BT /F1 26 Tf 50 744 Td ({text}) Tj ET\n'
            f'BT /F1 14 Tf 50 670 Td (Readable fixture line on page {i + 1}.) Tj ET\n'
            f'0.22 0.45 0.68 rg 36 520 523 110 re f\n'
            f'1 1 1 rg BT /F1 16 Tf 56 568 Td (Sample Box - Page {i + 1}) Tj ET\n'
            f'0.10 0.14 0.20 rg BT /F1 13 Tf 50 80 Td (Bottom line check: page {i + 1}) Tj ET\n'
            + (extra_page_drawing if i == 0 else '')
        ).encode('latin-1')
        annots = f' /Annots [{" ".join(annot_refs)}]' if (i == 0 and annot_refs) else ''
        size = '960 540' if i + 1 in landscape else '595 842'
        objs.append(
            f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {size}] '
            f'/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R{annots} >>'.encode('ascii')
        )
        objs.append(f'<< /Length {len(stream)} >>\nstream\n'.encode('ascii') + stream + b'\nendstream')

    for _, body in annot_objs:
        objs.append(body)
    return _build_pdf(objs)


def make_japanese_no_embed_pdf(text: str = '日本語テスト表示 123') -> bytes:
    """Create a PDF referencing HeiseiKakuGo-W5 + UniJIS-UTF16-H with NO embedded font."""
    hex_text = text.encode('utf-16-be').hex().upper()
    stream = (
        f'0.10 0.14 0.20 rg\n'
        f'BT /F1 28 Tf 48 730 Td <{hex_text}> Tj ET\n'
        f'BT /F2 16 Tf 48 680 Td (No embedded CJK font - CMap required) Tj ET\n'
    ).encode('ascii')
    objs = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R /F2 6 0 R >> >> /Contents 7 0 R >>',
        b'<< /Type /Font /Subtype /Type0 /BaseFont /HeiseiKakuGo-W5 /Encoding /UniJIS-UTF16-H /DescendantFonts [5 0 R] >>',
        (
            b'<< /Type /Font /Subtype /CIDFontType0 /BaseFont /HeiseiKakuGo-W5 '
            b'/CIDSystemInfo << /Registry (Adobe) /Ordering (Japan1) /Supplement 2 >> '
            b'/FontDescriptor << /Type /FontDescriptor /FontName /HeiseiKakuGo-W5 /Flags 4 '
            b'/FontBBox [-120 -250 1000 920] /ItalicAngle 0 /Ascent 880 /Descent -120 /CapHeight 730 /StemV 80 >> '
            b'/DW 1000 >>'
        ),
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
        f'<< /Length {len(stream)} >>\nstream\n'.encode('ascii') + stream + b'\nendstream',
    ]
    return _build_pdf(objs)


def make_password_pdf() -> bytes:
    # Minimal Standard security handler (triggers PasswordException in PDF.js)
    objs = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] >>',
        (
            b'<< /Filter /Standard /V 1 /R 2 /P -4 '
            b'/O <0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF> '
            b'/U <FEDCBA9876543210FEDCBA9876543210FEDCBA9876543210FEDCBA9876543210> >>'
        ),
    ]
    return _build_pdf(objs, encrypt_obj=4)


def make_security_pdf() -> bytes:
    return make_text_pdf(
        1,
        title_prefix='Security check',
        open_action=b'/OpenAction << /S /JavaScript /JS (window.__pdf_js_executed = true;) >>',
        extra_page_annots=[
            b'<< /Type /Annot /Subtype /Link /Rect [50 400 280 440] /A << /S /URI /URI (https://example.test/safe-doc) >> >>',
            b'<< /Type /Annot /Subtype /Link /Rect [50 330 280 370] /A << /S /URI /URI (javascript:window.__pdf_js_link=true) >> >>',
            b'<< /Type /Annot /Subtype /Widget /FT /Tx /T (evilField) /V (Injected) /Rect [50 250 280 290] >>',
        ],
    )


def canvas_nonwhite_ratio(png_bytes: bytes) -> float:
    img = Image.open(io.BytesIO(png_bytes)).convert('RGB')
    data = img.tobytes()
    pixels = list(zip(data[::3], data[1::3], data[2::3]))
    if not pixels:
        return 0.0
    nonwhite = sum(1 for r, g, b in pixels if r < 245 or g < 245 or b < 245)
    return nonwhite / len(pixels)


def wait_until(page, expr: str, timeout_ms: int = 12000):
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        if page.evaluate(expr):
            return
        page.wait_for_timeout(60)
    raise AssertionError(f'Timed out waiting for: {expr}')


@contextmanager
def serve_pdf_reader(state: dict):
    assets = static_assets(ROOT / 'dashboard')
    css_match = re.search(r'<style id="agentstack-dashboard-styles">(.*?)</style>',
                          (ROOT / 'dashboard/index.html').read_text(encoding='utf-8'), re.S)
    network_css = css_match.group(1).encode('utf-8') if css_match else b''

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, data: bytes | dict, mime='application/json; charset=utf-8', status=200, extra=()):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', mime)
            path = urlsplit(self.path).path
            csp = {'/': SHELL_CSP, '/reader-pane': PANE_CSP,
                   '/view/conversation/document-media': "default-src 'none'; frame-ancestors 'self'"}.get(path, CSP)
            self.send_header('Content-Security-Policy', csp)
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Length', str(len(data)))
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            parts = urlsplit(self.path)
            path = parts.path
            state['requests'].append(path)
            if path == '/view/demo':
                return self.send(state.get('demo', dict(version=1, supported=True, on=False, words=[], identity=None)))
            if path == '/demo-mask.js':
                return self.send(b'window.OrreryDemoMask={};', 'text/javascript; charset=utf-8')
            if path == '/demo-mode.js':
                return self.send(
                    b'window.OrreryDemo={ready:Promise.resolve(),refresh(s){document.documentElement.dataset.demo=s.on?"on":"off";}};',
                    'text/javascript; charset=utf-8',
                )
            if path == '/view/history':
                return self.send(dict(enabled=True, page_events=40))
            if path == '/view/quotas':
                return self.send({}, status=503)
            if path == '/view/peer-snapshot':
                return self.send(dict(configured=False, version=1, machines=[], agents=[], messages=[]))
            if path == '/view/snapshot':
                now = time.time()
                agent = dict(name='SampleAgent', provider='openai', model='', running=True, state='run',
                             act_state='work', retired=False, ctx_used=20, last_active=None)
                agent2 = dict(name='OtherAgent', provider='anthropic', model='', running=True, state='run',
                              act_state='wait', retired=False, ctx_used=10, last_active=None)
                src = dict(status='available', observed_at=now, age_seconds=0)
                return self.send(dict(
                    schema=1, window='day', observed_at=now,
                    sources={k: src for k in ['agents', 'graph', 'mail']},
                    agents=[agent, agent2],
                    period=dict(seconds=86400, activity_unknown=0),
                    graph=dict(nodes=[agent, agent2], edges=[], spawn=[], degraded=False, unrepresented_edges=0),
                    timeline=dict(scope='0' * 32, mail=[], states=[], events_truncated=False,
                                  edges_truncated=False, states_truncated=False),
                ))
            if path == '/view/terminal':
                return self.send(dict(contract='orrery-mobile-pane-v1', epoch='fixture', api=31,
                                      supported='legacy-managed-pane', enabled=True, ack='tmux-command-accepted'))
            if path == '/view/stickers':
                return self.send(dict(status=200, writable=True, items=state.get('stickers', []), more=False))
            if path == '/view/conversation':
                q = parse_qs(parts.query)
                agent = q.get('name', ['SampleAgent'])[0]
                return self.send(dict(ok=True, agent=agent, provider='openai', limited=False,
                                      tail_only=False, events=state['events_by_agent'].get(agent, []), older=None))
            if path == '/view/conversation/preview':
                q = parse_qs(parts.query)
                ref = q.get('ref', [''])[0]
                item = state['previews'].get(ref)
                if not item:
                    return self.send(dict(ok=False, error='preview_expired'), status=410)
                return self.send(item)
            if path == '/view/conversation/document-media':
                q = parse_qs(parts.query)
                ref = q.get('ref', [''])[0]
                entry = state['media'].get(ref)
                if entry is None:
                    return self.send(dict(ok=False, error='preview_expired'), status=410)
                if entry.get('delay'):
                    time.sleep(entry['delay'])
                if entry.get('status', 200) != 200:
                    return self.send(entry.get('body', dict(ok=False, error='preview_expired')), status=entry['status'])
                data = entry['data']
                if entry.get('truncate'):
                    # Advertise full Content-Length, drop connection partway through.
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/pdf')
                    self.send_header('Content-Length', str(len(data)))
                    self.send_header('Content-Security-Policy', CSP)
                    self.end_headers()
                    self.wfile.write(data[: max(1, len(data) // 3)])
                    self.close_connection = True
                    return
                if entry.get('oversize_header'):
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/pdf')
                    self.send_header('Content-Length', str(17 * 1024 * 1024))
                    self.send_header('Content-Security-Policy', CSP)
                    self.end_headers()
                    self.close_connection = True
                    return
                return self.send(data, entry.get('mime', 'application/pdf'), status=200)
            if path == '/network.css':
                return self.send(network_css, 'text/css; charset=utf-8')
            if path in assets:
                p, mime = assets[path]
                return self.send(p.read_bytes(), mime)
            return self.send(b'', status=404)

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))))
            if self.path == '/view/conversation/document':
                if 'links' in payload:
                    return self.send(dict(ok=True, available=[False] * len(payload['links'])))
                ref = state.get('embed_media_ref', '')
                return self.send(dict(ok=True, kind='pdf', mime='application/pdf', label='embed.pdf', media_ref=ref))
            return self.send(dict(ok=True))

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.fixture
def pdf_browser():
    import shutil
    pw = pytest.importorskip('playwright.sync_api')
    exe = os.environ.get('ORRERY_TEST_BROWSER_BIN') or shutil.which('chromium') or shutil.which('google-chrome')
    if not exe:
        for candidate in (
            Path.home() / '.cache/ms-playwright/chromium_headless_shell-1255/chrome-headless-shell-linux64/chrome-headless-shell',
            Path.home() / '.cache/ms-playwright/chromium-1255/chrome-linux64/chrome',
        ):
            if candidate.is_file():
                exe = str(candidate)
                break
    kwargs = {'headless': True}
    if exe:
        kwargs['executable_path'] = exe
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(**kwargs)
        try:
            yield browser
        finally:
            browser.close()


ANDROID_UA = 'Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36'
IPAD_UA = 'Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1'
DESKTOP_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36'


def _new_page(browser, url: str, *, width=390, height=844, theme='dark', dpr=2, user_agent=None):
    ua = user_agent or (IPAD_UA if width >= 700 else ANDROID_UA)
    context = browser.new_context(
        viewport={'width': width, 'height': height},
        device_scale_factor=dpr,
        has_touch=(ua != DESKTOP_UA),
        user_agent=ua,
    )
    page = context.new_page()
    errors: list[str] = []
    csp_errors: list[str] = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.on('console', lambda m: (
        csp_errors.append(m.text) if 'Content Security Policy' in m.text or 'violates the following' in m.text else None
    ))
    page.goto(url, wait_until='domcontentloaded')
    wait_until(page, "!!window.OrreryMobileTerminal && !!window.OrreryMobileConversation")
    if theme == 'light':
        page.click('#home-more')
        page.click('[data-home=settings]')
        page.click('[data-page=display]')
        page.click('[data-choice=light]')
        wait_until(page, "document.documentElement.dataset.colorTheme==='light'")
        page.mouse.click(4, 4)
    return context, page, errors, csp_errors


def _make_state(pdf_bytes: bytes, *, media_ref='a' * 32, file_ref='b' * 32, label='report.pdf'):
    ts = '2026-01-01T08:45:00Z'
    if label.lower().endswith(('.pdf', '.docx', '.pptx')):
        from dashboard.mobile_history import project_event
        shown = project_event(dict(id='m1', kind='tool_result', role='assistant', text='', ts=ts,
            step=dict(id='1'*32, phase='result', status='done'),
            references=[dict(id='2'*32, label=label, kind='file', pdf_pin_key='3'*64)]),
            issue=lambda _: file_ref, provider='claude')
    else:
        shown = dict(id='m1', kind='tool', role='assistant', text='mcp__orrery_mail__show_files',
                     shown=True, ts=ts, files=[dict(label=label, kind='file', ref=file_ref)])
    return dict(
        requests=[],
        previews={
            file_ref: dict(ok=True, kind='pdf', mime='application/pdf', label=label, media_ref=media_ref),
        },
        media={
            media_ref: dict(data=pdf_bytes, mime='application/pdf'),
        },
        events_by_agent={
            'SampleAgent': [shown],
            'OtherAgent': [
                dict(id='o1', kind='text', role='assistant', text='Other conversation.',
                     ts='2026-01-01T08:46:00Z'),
            ],
        },
        stickers=[],
    )


@pytest.mark.parametrize('size,moved', [((412, 915), False), ((412, 915), True), ((844, 390), False)])
def test_sticker_clears_comment_dictation_and_returns(size, moved):
    import base64
    from mobile_reader_browser import cdp_reader

    url = os.environ.get('ORRERY_CDP_URL')
    if not url:
        pytest.skip('ORRERY_CDP_URL is required for touch controls')
    state = _make_state(b'', label='chart.png')
    image = io.BytesIO()
    Image.new('RGB', (320, 200)).save(image, 'PNG')
    state['previews']['b' * 32].update(kind='image', mime='image/png', width=320, height=200,
                                      image_version='1' * 64, data=base64.b64encode(image.getvalue()).decode())
    state['block_quota'] = True
    state['events_by_agent']['SampleAgent'].append(
        dict(id='question', kind='text', role='user', text='Review', ts='2026-01-01T08:45:01Z'))
    with serve_pdf_reader(state) as origin, contextmanager(cdp_reader)(url, origin, size, state) as tab:
        client, js, wait, _ = tab
        client.call('Emulation.setTouchEmulationEnabled', enabled=True)
        js("""OrreryStickers.observe({revision:1,count:1});
          OrreryMobileTerminal.startCommentDictation=(_write,_end,report)=>{report('Ready');return true}""")

        def touch(selector, drag=False):
            wait(f"!!document.querySelector('{selector}')?.offsetWidth")
            r = js(f"document.querySelector('{selector}').getBoundingClientRect().toJSON()")
            for event, fraction in ([('touchStart', .1), ('touchMove', .35)] if drag else [('touchStart', .5)]):
                point = dict(x=r['left'] + fraction*r['width'], y=r['top'] + fraction*r['height'])
                client.call('Input.dispatchTouchEvent', type=event, touchPoints=[point])
            client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])

        pill = "document.querySelector('.sticker-pill').getBoundingClientRect()"
        wait(f"{pill}.width>0 && !document.querySelector('.sticker-pill').getAnimations().length")
        if moved:
            start = js(f"{pill}.toJSON()")
            for event, dx in [('touchStart', 0), ('touchMove', -110)]:
                point = dict(x=start['left'] + 24 + dx, y=start['top'] + 24)
                client.call('Input.dispatchTouchEvent', type=event, touchPoints=[point])
            client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
            wait(f"{pill}.left < {start['left'] - 100}")
        saved = js("localStorage.getItem('orrery.mobile.sticker-spot')")
        assert bool(saved) == moved
        before = js(f"[{pill}.left,{pill}.top]")
        touch('.conversation-chip')
        wait("!!document.querySelector('.conversation-preview-frame')")
        initial = js(f"{pill}.bottom")
        touch('.conversation-preview-frame')
        touch('.doc-region-layer.is-active', drag=True)
        touch('.doc-comment-input')
        touch('.doc-comment-ico')
        wait("!!document.querySelector('.doc-comment-voice-pill:not([hidden])')")
        if size[0] == 844:
            js("""window.pop=document.querySelector('.doc-comment-popover');
              window.keyboard=height=>{
                if(height)Object.defineProperty(visualViewport,'height',{value:height,configurable:true});
                else delete visualViewport.height;
                visualViewport.dispatchEvent(new Event('resize'));
                return new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done(true))));
              }""")
            full = js("pop.offsetHeight")
            for height in (170, 200):
                js(f"keyboard({height})")
                assert js("pop.offsetHeight") == full
                assert js("""[...pop.querySelectorAll('button,textarea')].filter(b=>b.offsetWidth).every(b=>{
                  const r=b.getBoundingClientRect();
                  return r.top>=0 && r.bottom<=visualViewport.height &&
                    b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
                })""")
            js("keyboard(0)")
            assert js(f"""(()=>{{const s={pill},p=pop.getBoundingClientRect();
                return s.right<=p.left||p.right<=s.left||s.bottom<=p.top||p.bottom<=s.top}})()""")
            assert js(f"Math.abs({pill}.bottom-{initial}) < 1")
        else:
            wait(f"{pill}.width>0 && {pill}.bottom <= document.querySelector('.doc-comment-popover').getBoundingClientRect().top")
        touch('.doc-comment-close-x')
        wait("document.querySelector('.doc-comment-popover').hidden")
        wait(f"Math.abs({pill}.bottom-{initial}) < 1")
        assert js("localStorage.getItem('orrery.mobile.sticker-spot')") == saved
        touch('.conversation-preview-close')
        wait("!document.querySelector('.conversation-preview')&&!document.querySelector('.sticker-pill').getAnimations().length")
        assert js(f"[{pill}.left,{pill}.top]")==pytest.approx(before,abs=1)


def test_document_control_geometry():
    from mobile_reader_browser import cdp_reader

    url = os.environ.get('ORRERY_CDP_URL')
    if not url:
        pytest.skip('ORRERY_CDP_URL is required for touch controls')
    state = _make_state(make_text_pdf(), label='long-report-' * 12 + '.pdf')
    state['block_quota'] = True
    state['events_by_agent']['SampleAgent'].append(
        dict(id='question', kind='text', role='user', text='Review', ts='2026-01-01T08:45:01Z'))
    with serve_pdf_reader(state) as origin, contextmanager(cdp_reader)(url, origin, (360, 800), state) as tab:
        client, js, wait, _ = tab
        client.call('Network.setUserAgentOverride', userAgent=ANDROID_UA)
        client.call('Emulation.setTouchEmulationEnabled', enabled=True)

        def tap(selector):
            wait(f"!!document.querySelector('{selector}')")
            rect = js(f"document.querySelector('{selector}').getBoundingClientRect().toJSON()")
            point = dict(x=rect['x'] + rect['width']/2, y=rect['y'] + rect['height']/2)
            client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
            client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])

        tap('.conversation-chip')
        wait("document.querySelector('.pdf-viewer')?.dataset.state==='ready'")
        tap('.doc-comment-badge')
        wait("!!document.querySelector('.doc-comment-sheet-backdrop')")
        sizes = js("""Array.from(document.querySelectorAll(
          '.conversation-preview-head button,.pdf-viewer-bar button,.doc-comment-sheet-backdrop button'
        )).map(b=>[b.offsetWidth,b.offsetHeight,getComputedStyle(b).borderRadius,
                   !!(b.title && b.getAttribute('aria-label'))])""")
        assert len(sizes) >= 8
        assert all(size == [44, 44, '9px', True] for size in sizes), sizes


def test_lazy_load_and_show_files_pdf_scroll_zoom_close_back(pdf_browser):
    pdf_bytes = make_text_pdf(4, title_prefix='Report Page')
    state = _make_state(pdf_bytes, label='report-4p.pdf')
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(pdf_browser, url, width=390, height=844, theme='dark')
        try:
            page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
            wait_until(page, "!!document.querySelector('.conversation-chip')")
            # PDF.js must NOT be requested before opening a PDF.
            assert not any(p.startswith('/pdf_viewer') or p.startswith('/vendor/pdfjs') for p in state['requests'])

            page.click('.conversation-chip')
            wait_until(page, "document.querySelector('.pdf-viewer')?.dataset.state==='ready'")
            wait_until(page, "document.querySelector('.pdf-page[data-page=\"1\"] canvas')?.width > 0")

            # Verify PDF rendered non-white content.
            png = page.locator('.pdf-page[data-page="1"] canvas').screenshot()
            assert canvas_nonwhite_ratio(png) > 0.05

            # Zoom in and confirm canvas resolution increases (sharp rendering).
            w1 = page.evaluate("document.querySelector('.pdf-page[data-page=\"1\"] canvas').width")
            page.click('.pdf-viewer-zoom button[aria-label="Zoom in"]')
            wait_until(page, f"document.querySelector('.pdf-page[data-page=\"1\"] canvas')?.width > {w1}")
            w2 = page.evaluate("document.querySelector('.pdf-page[data-page=\"1\"] canvas').width")
            assert w2 > w1

            # Fit back to 100% and scroll to page 4.
            page.click('.pdf-viewer-fit')
            wait_until(page, "document.querySelector('.pdf-viewer').dataset.zoom==='1'")
            page.evaluate("document.querySelector('.pdf-page[data-page=\"4\"]').scrollIntoView()")
            wait_until(page, "document.querySelector('.pdf-page[data-page=\"4\"] canvas')?.width > 0")
            assert int(page.evaluate("document.querySelector('.pdf-viewer').dataset.page")) >= 3

            # Close via Close button.
            page.click('.conversation-preview-close')
            wait_until(page, "!document.querySelector('.conversation-preview')")

            # Reopen and close via browser Back (history.back()).
            page.click('.conversation-chip')
            wait_until(page, "document.querySelector('.pdf-viewer')?.dataset.state==='ready'")
            page.go_back()
            wait_until(page, "!document.querySelector('.conversation-preview')")

            assert not errors, errors
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


def test_sticker_and_embedded_markdown_pdf_open_in_dialog_and_back_closes(pdf_browser):
    pdf_bytes = make_text_pdf(2, title_prefix='Embed & Sticker')
    state = _make_state(pdf_bytes, label='doc-2p.pdf')
    doc_ref = 'c' * 32
    media_ref = 'a' * 32
    state['embed_media_ref'] = media_ref
    state['previews'][doc_ref] = dict(
        ok=True, kind='text', label='note.md', document='d' * 32,
        text='Header\n\n![[doc-2p.pdf]]\n', truncated=False,
    )
    state['events_by_agent']['SampleAgent'].append(
        dict(id='m2', kind='tool', role='assistant', text='mcp__orrery_mail__show_files',
             shown=True, ts='2026-01-01T08:47:00Z',
             files=[dict(label='note.md', kind='file', ref=doc_ref)])
    )
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(pdf_browser, url, width=390, height=844, theme='dark')
        try:
            # 1) Embedded Markdown PDF
            page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
            wait_until(page, "document.querySelectorAll('.conversation-chip').length === 2")
            page.evaluate("[...document.querySelectorAll('.conversation-chip')].find(b=>b.textContent.includes('note.md')).click()")
            wait_until(page, "!!document.querySelector('.conversation-pdf-link')")
            page.click('.conversation-pdf-link')
            wait_until(page, "document.querySelector('.conversation-pdf-viewer .pdf-viewer')?.dataset.state==='ready'")
            wait_until(page, "document.querySelector('.conversation-pdf-viewer .pdf-page[data-page=\"1\"] canvas')?.width > 0")
            # Back closes the PDF dialog while leaving the Markdown preview open.
            page.go_back()
            wait_until(page, "!document.querySelector('.conversation-pdf-viewer')")
            assert page.evaluate("!!document.querySelector('.conversation-preview')")

            # 2) Sticker PDF via nativeDocumentMedia with explicit host=document.body
            page.evaluate(f"""() => {{
              const holder = window.OrreryMobileConversation.nativeDocumentMedia(
                {{ok:true, kind:'pdf', mime:'application/pdf', media_ref:'{media_ref}'}},
                'sticker-2p.pdf', undefined, {{prefix:'', targetName:'SampleAgent', host:document.body}}
              );
              holder.id = 'test-sticker-pdf';
              document.body.append(holder);
              holder.querySelector('button').click();
            }}""")
            wait_until(page, "document.querySelector('.conversation-pdf-viewer .pdf-viewer')?.dataset.state==='ready'")
            wait_until(page, "document.querySelector('.conversation-pdf-viewer .pdf-page[data-page=\"1\"] canvas')?.width > 0")
            # Back closes the sticker PDF dialog too.
            page.go_back()
            wait_until(page, "!document.querySelector('.conversation-pdf-viewer')")
            assert page.evaluate("!!document.querySelector('#test-sticker-pdf')")
            assert not errors, errors
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


def test_japanese_pdf_without_embedded_font_loads_cmap_and_renders(pdf_browser, tmp_path):
    pdf_bytes = make_japanese_no_embed_pdf('日本語の表示確認 ABC 123')
    state = _make_state(pdf_bytes, label='japanese.pdf')
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(pdf_browser, url, width=390, height=844, theme='light')
        try:
            page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
            wait_until(page, "!!document.querySelector('.conversation-chip')")
            page.click('.conversation-chip')
            wait_until(page, "document.querySelector('.pdf-viewer')?.dataset.state==='ready'")
            wait_until(page, "document.querySelector('.pdf-page[data-page=\"1\"] canvas')?.width > 0")
            page.wait_for_timeout(300)
            assert any('/vendor/pdfjs/cmaps/UniJIS-UTF16-H.bcmap' == p for p in state['requests']), state['requests']
            # Verify CMap actually decodes Japanese Unicode text without replacement chars.
            decoded = page.evaluate("""async () => {
              const mod = await import('/vendor/pdfjs/pdf.min.mjs');
              mod.GlobalWorkerOptions.workerSrc = '/vendor/pdfjs/pdf.worker.min.mjs';
              const res = await fetch('/view/conversation/document-media?name=SampleAgent&ref=' + 'a'.repeat(32));
              const data = new Uint8Array(await res.arrayBuffer());
              const task = mod.getDocument({
                data, cMapUrl: '/vendor/pdfjs/cmaps/', cMapPacked: true,
                standardFontDataUrl: '/vendor/pdfjs/standard_fonts/',
                disableWorkerRendering: true, useWasm: false,
                enableXfa: false,
              });
              const doc = await task.promise;
              const pg = await doc.getPage(1);
              const tc = await pg.getTextContent();
              const text = tc.items.map(i => i.str).join('');
              await task.destroy();
              return text;
            }""")
            assert '日本語の表示確認' in decoded and '\ufffd' not in decoded, decoded
            png = page.locator('.pdf-page[data-page="1"] canvas').screenshot()
            assert canvas_nonwhite_ratio(png) > 0.005
            page.screenshot(path=str(tmp_path / 'after-japanese-390x844-light.png'))
            assert not errors, errors
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


def test_over_100_page_pdf_virtualizes_canvases(pdf_browser):
    pdf_bytes = make_text_pdf(120, title_prefix='Long Doc Page')
    state = _make_state(pdf_bytes, label='long-120p.pdf')
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(pdf_browser, url, width=390, height=844, theme='dark')
        try:
            page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
            wait_until(page, "!!document.querySelector('.conversation-chip')")
            t0 = time.monotonic()
            page.click('.conversation-chip')
            wait_until(page, "document.querySelector('.pdf-page[data-page=\"1\"] canvas')?.width > 0")
            first_page_s = time.monotonic() - t0
            assert first_page_s < 8.0
            assert page.evaluate("document.querySelector('.pdf-viewer').dataset.pages") == '120'
            count_initial = int(page.evaluate("document.querySelector('.pdf-viewer').dataset.renderedCount"))
            assert 1 <= count_initial <= 12

            # Jump deep into the document and verify eviction keeps rendered count bounded.
            for target in (40, 80, 118):
                page.evaluate(f"document.querySelector('.pdf-page[data-page=\"{target}\"]').scrollIntoView()")
                wait_until(page, f"document.querySelector('.pdf-page[data-page=\"{target}\"] canvas')?.width > 0")
                rendered = int(page.evaluate("document.querySelectorAll('.pdf-page canvas').length"))
                assert rendered <= 12, f'Expected <= 12 canvases, got {rendered}'
            assert not errors, errors
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


@pytest.mark.parametrize('case,expected', [
    ('damaged', 'This PDF is damaged or invalid.'),
    ('password', 'This PDF is password-protected.'),
    ('interrupted', 'Connection was interrupted. Reopen to try again.'),
    ('expired', 'This PDF has expired. Reopen it to try again.'),
    ('too_large', 'Too large to preview on the phone. Open it on the computer.'),
])
def test_pdf_error_messages(pdf_browser, case, expected):
    media_ref = 'a' * 32
    state = _make_state(b'%PDF-1.4\n', media_ref=media_ref, label=f'{case}.pdf')
    if case == 'damaged':
        state['media'][media_ref] = dict(data=b'%PDF-1.4\nnot valid xref', mime='application/pdf')
    elif case == 'password':
        state['media'][media_ref] = dict(data=make_password_pdf(), mime='application/pdf')
    elif case == 'interrupted':
        state['media'][media_ref] = dict(data=make_text_pdf(20), mime='application/pdf', truncate=True)
    elif case == 'expired':
        del state['media'][media_ref]
    elif case == 'too_large':
        state['media'][media_ref] = dict(data=b'', mime='application/pdf', oversize_header=True)
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(pdf_browser, url)
        try:
            page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
            wait_until(page, "!!document.querySelector('.conversation-chip')")
            page.click('.conversation-chip')
            wait_until(page, "document.querySelector('.pdf-viewer')?.dataset.state==='error'")
            assert page.locator('.pdf-viewer-status').text_content() == expected
            if case == 'password':
                page.wait_for_timeout(200)
                assert page.locator('.pdf-viewer-status').text_content() == expected
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


def test_switching_conversation_mid_load_aborts_cleanly(pdf_browser):
    pdf_bytes = make_text_pdf(3)
    state = _make_state(pdf_bytes, label='slow.pdf')
    state['media']['a' * 32]['delay'] = 1.5
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(pdf_browser, url)
        try:
            page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
            wait_until(page, "!!document.querySelector('.conversation-chip')")
            page.click('.conversation-chip')
            wait_until(page, "!!document.querySelector('.conversation-preview')")
            page.evaluate('OrreryMobileTerminal.open("OtherAgent")')
            page.wait_for_timeout(1800)
            assert page.evaluate("!document.querySelector('.conversation-preview')")
            assert page.evaluate("!document.querySelector('.pdf-viewer')")
            assert not errors, errors
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


def test_pdf_security_blocks_scripts_forms_and_unsafe_links(pdf_browser):
    state = _make_state(make_security_pdf(), label='security.pdf')
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(pdf_browser, url)
        try:
            page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
            wait_until(page, "!!document.querySelector('.conversation-chip')")
            page.click('.conversation-chip')
            wait_until(page, "document.querySelector('.pdf-page[data-page=\"1\"] canvas')?.width > 0")
            wait_until(page, "document.querySelectorAll('.pdf-link-hit').length >= 1")
            assert page.evaluate('window.__pdf_js_executed === undefined')
            assert page.evaluate('window.__pdf_js_link === undefined')
            links = page.evaluate("""[...document.querySelectorAll('.pdf-link-hit')].map(a => ({
              href: a.getAttribute('href'), target: a.target, rel: a.rel
            }))""")
            assert links == [{'href': 'https://example.test/safe-doc', 'target': '_blank', 'rel': 'noopener noreferrer'}]
            assert page.evaluate("document.querySelectorAll('.pdf-viewer input, .pdf-viewer textarea, .pdf-viewer select, .pdf-viewer iframe').length") == 0
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


def test_pdf_screenshots_phone_and_ipad_dark_and_light(pdf_browser, tmp_path):
    pdf_bytes = make_text_pdf(3, title_prefix='Synthetic PDF')
    state = _make_state(pdf_bytes, label='sample-3p.pdf')
    with serve_pdf_reader(state) as url:
        for width, height, theme in [
            (390, 844, 'dark'),
            (390, 844, 'light'),
            (820, 1180, 'dark'),
            (820, 1180, 'light'),
        ]:
            ctx, page, errors, csp_errors = _new_page(pdf_browser, url, width=width, height=height, theme=theme)
            try:
                page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
                wait_until(page, "!!document.querySelector('.conversation-chip')")
                page.click('.conversation-chip')
                wait_until(page, "document.querySelector('.pdf-page[data-page=\"1\"] canvas')?.width > 0")
                page.wait_for_timeout(200)
                png = page.locator('.pdf-page[data-page="1"] canvas').screenshot()
                assert canvas_nonwhite_ratio(png) > 0.05
                page.screenshot(path=str(tmp_path / f'after-{width}x{height}-{theme}.png'))
                assert not errors, errors
                assert not csp_errors, csp_errors
            finally:
                ctx.close()


def test_synthetic_3page_pdf_renders_nonblank(pdf_browser):
    state = _make_state(make_text_pdf(3, title_prefix='Fixture 3p'), label='fixture-3p.pdf')
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(pdf_browser, url, width=390, height=844, theme='dark')
        try:
            page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
            wait_until(page, "!!document.querySelector('.conversation-chip')")
            page.click('.conversation-chip')
            wait_until(page, "document.querySelector('.pdf-page[data-page=\"1\"] canvas')?.width > 0")
            assert page.evaluate("document.querySelector('.pdf-viewer').dataset.pages") == '3'
            png = page.locator('.pdf-page[data-page="1"] canvas').screenshot()
            assert canvas_nonwhite_ratio(png) > 0.05
            assert not errors, errors
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


def test_desktop_browser_keeps_native_pdf_iframe(pdf_browser):
    pdf_bytes = make_text_pdf(2, title_prefix='Desktop PDF')
    state = _make_state(pdf_bytes, label='desktop-2p.pdf')
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(
            pdf_browser, url, width=1280, height=800, theme='dark', user_agent=DESKTOP_UA,
        )
        try:
            page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
            wait_until(page, "!!document.querySelector('.conversation-chip')")
            page.click('.conversation-chip')
            wait_until(page, "!!document.querySelector('.conversation-markdown-pdf')")
            assert page.evaluate("!document.querySelector('.pdf-viewer')")
            assert page.evaluate("document.querySelector('.conversation-markdown-expand')?.textContent") == 'Full screen PDF'
            assert not any(p.startswith('/vendor/pdfjs') for p in state['requests'])
            assert not errors, errors
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


def test_pdf_pinch_zoom_and_demo_mode(pdf_browser):
    pdf_bytes = make_text_pdf(2, title_prefix='Pinch Demo')
    state = _make_state(pdf_bytes, label='pinch.pdf')
    state['demo'] = dict(version=1, supported=True, on=True, words=['SampleAgent'], identity=dict(users=['sample'], hosts=['sample-host']))
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(pdf_browser, url, width=390, height=844, theme='dark')
        try:
            wait_until(page, "document.documentElement.dataset.demo==='on'")
            page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
            wait_until(page, "!!document.querySelector('.conversation-chip')")
            page.click('.conversation-chip')
            wait_until(page, "document.querySelector('.pdf-page[data-page=\"1\"] canvas')?.width > 0")
            png = page.locator('.pdf-page[data-page="1"] canvas').screenshot()
            assert canvas_nonwhite_ratio(png) > 0.05
            w1 = page.evaluate("document.querySelector('.pdf-page[data-page=\"1\"] canvas').width")
            # Simulate a 2-finger pinch gesture expanding from 100px to 200px (~2x zoom).
            page.evaluate("""() => {
              const scroller = document.querySelector('.pdf-viewer-scroll');
              const mk = (id, x, y) => new Touch({identifier: id, target: scroller, clientX: x, clientY: y});
              const t1a = mk(1, 140, 300), t2a = mk(2, 240, 300);
              scroller.dispatchEvent(new TouchEvent('touchstart', {touches: [t1a, t2a], targetTouches: [t1a, t2a], changedTouches: [t1a, t2a], bubbles: true, cancelable: true}));
              const t1b = mk(1, 90, 300), t2b = mk(2, 290, 300);
              scroller.dispatchEvent(new TouchEvent('touchmove', {touches: [t1b, t2b], targetTouches: [t1b, t2b], changedTouches: [t1b, t2b], bubbles: true, cancelable: true}));
              scroller.dispatchEvent(new TouchEvent('touchend', {touches: [], targetTouches: [], changedTouches: [t1b, t2b], bubbles: true, cancelable: true}));
            }""")
            wait_until(page, f"Number(document.querySelector('.pdf-viewer').dataset.zoom) >= 1.8 && document.querySelector('.pdf-page[data-page=\"1\"] canvas')?.width > {w1}")
            assert not errors, errors
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


LANDSCAPE, PORTRAIT = (844, 390), (390, 844)


def make_linked_box_pdf(page_count: int = 1) -> bytes:
    """Page 1 draws a green box and has a link on exactly that box."""
    return make_text_pdf(
        page_count,
        extra_page_drawing='0 0.7 0.2 rg 50 400 230 40 re f\n',
        extra_page_annots=[
            b'<< /Type /Annot /Subtype /Link /Rect [50 400 280 440] /A << /S /URI /URI (https://example.test/box) >> >>',
        ],
    )


def assert_link_on_drawn_box(page):
    """The link is where the reader sees its box, so the page is whole and in scale."""
    page.evaluate("document.querySelector('.pdf-link-hit').scrollIntoView({block: 'center'})")
    dpr = page.evaluate('devicePixelRatio')
    red, green, blue = Image.open(io.BytesIO(page.screenshot())).convert('RGB').split()
    box = ImageChops.subtract(green, ImageChops.lighter(red, blue)).point(lambda v: 255 if v > 90 else 0).getbbox()
    assert box, 'the box under the link is not on the screen'
    link = page.evaluate("""() => {
      const r = document.querySelector('.pdf-link-hit').getBoundingClientRect();
      return [r.left, r.top, r.right, r.bottom];
    }""")
    drawn = [v / dpr for v in box]
    assert all(abs(a - b) <= 2.5 for a, b in zip(drawn, link)), f'box drawn at {drawn}, link at {link}'


def wait_until_page_1_is_drawn_for(page, size):
    page.set_viewport_size({'width': size[0], 'height': size[1]})
    # Sharp for this width: one canvas pixel for each pixel of the screen.
    wait_until(page, f"""(() => {{
      const sheet = document.querySelector('.pdf-page[data-page="1"]');
      const width = sheet.querySelector('canvas')?.width || 0;
      return innerWidth === {size[0]} && sheet.offsetWidth > {size[0]} * 0.8
        && sheet.offsetWidth < {size[0]} && Math.abs(width - sheet.offsetWidth * devicePixelRatio) <= 2;
    }})()""", timeout_ms=6000)


@pytest.mark.parametrize('first', [LANDSCAPE, PORTRAIT], ids=['landscape-first', 'portrait-first'])
def test_pdf_left_open_while_the_phone_turns_is_drawn_again(pdf_browser, first):
    state = _make_state(make_linked_box_pdf(12), label='turn.pdf')
    second = PORTRAIT if first == LANDSCAPE else LANDSCAPE
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(
            pdf_browser, url, width=first[0], height=first[1], user_agent=ANDROID_UA)
        try:
            page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
            wait_until(page, "!!document.querySelector('.conversation-chip')")
            page.click('.conversation-chip')
            wait_until(page, "!!document.querySelector('.pdf-link-hit')")
            assert_link_on_drawn_box(page)
            for size in (second, first):
                wait_until_page_1_is_drawn_for(page, size)
                assert_link_on_drawn_box(page)

            # A page that was far away during the turn is drawn again on the way back to it.
            page.evaluate("document.querySelector('.pdf-page[data-page=\"12\"]').scrollIntoView()")
            wait_until(page, "document.querySelector('.pdf-page[data-page=\"12\"] canvas')?.width > 0")
            page.set_viewport_size({'width': second[0], 'height': second[1]})
            page.wait_for_timeout(300)
            page.evaluate("document.querySelector('.pdf-page[data-page=\"1\"]').scrollIntoView()")
            wait_until_page_1_is_drawn_for(page, second)
            assert_link_on_drawn_box(page)
            assert not errors, errors
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


@pytest.mark.parametrize('start, zoom, scroll, pages, number, down', [
    (PORTRAIT, 1, '', 12, 6, 0.7),
    (LANDSCAPE, 1, '', 12, 6, 0.3),
    (LANDSCAPE, 2, '', 12, 6, 0.3),
    (PORTRAIT, 2, 'turn', 12, 6, 0.3),
    (LANDSCAPE, 1, 'late page', 12, 8, 0.6),
    (LANDSCAPE, 1, '', 12, 12, 0.6),
    (LANDSCAPE, 1, '', 5, 5, 0.2),
    ((844, 844), 1, '', 12, 12, 0.6),
], ids=['portrait', 'landscape', 'zoomed', 'scroll-during-turn', 'scroll-before-late-page', 'near-end', 'mixed-sizes',
        'split-full-split'])
def test_pdf_keeps_reading_position_on_rotation(pdf_browser, start, zoom, scroll, pages, number, down):
    landscape = range(2, 6) if pages == 5 else [7] if scroll == 'late page' else []
    state = _make_state(make_text_pdf(pages, landscape=landscape), label='turn.pdf')
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(
            pdf_browser, url, width=start[0], height=start[1], user_agent=ANDROID_UA)
        try:
            page.evaluate('OrreryMobileTerminal.open("SampleAgent")')
            wait_until(page, "!!document.querySelector('.conversation-chip')")
            page.click('.conversation-chip')
            wait_until(page, "!!document.querySelector('.pdf-page canvas')")
            if zoom == 2:
                for _ in range(3):
                    page.get_by_label('Zoom in', exact=True).click()
            sheet = page.locator(f'.pdf-page[data-page="{number}"]')
            sheet.evaluate("""(el, [x, y]) => {
              const view = el.closest('.pdf-viewer-scroll');
              const box = el.getBoundingClientRect(), frame = view.getBoundingClientRect();
              view.scrollBy(box.left - frame.left + x * box.width, box.top - frame.top + y * box.height);
            }""", [0.25 if zoom > 1 else 0, down])
            # Near a page break the toolbar already counts the next page.
            shown = number + 1 if down == 0.7 else number
            sheet.locator('canvas').wait_for()
            wait_until(page, f"document.querySelector('.pdf-viewer-page-info').textContent === '{shown} / {pages}'")

            def position():
                return sheet.evaluate("""el => {
                  const frame = el.closest('.pdf-viewer-scroll').getBoundingClientRect();
                  const box = el.getBoundingClientRect();
                  return [Math.max(0, (frame.left - box.left) / box.width), (frame.top - box.top) / box.height];
                }""")

            def turn(size):
                page.set_viewport_size({'width': size[0], 'height': size[1]})
                wait_until(page, f"document.querySelector('.pdf-page').offsetWidth / {zoom} "
                                 f"{'>' if size[0] == LANDSCAPE[0] else '<'} 390")
                page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")

            expected = position()
            if scroll == 'turn':
                # The last scroll can arrive before ResizeObserver sees the new width.
                box = sheet.bounding_box()
                expected[0] += 40 / box['width']
                expected[1] += 60 / box['height']
                page.evaluate("""addEventListener('resize', () =>
                    document.querySelector('.pdf-viewer-scroll').scrollBy(40, 60), {once: true})""")
            elif scroll == 'late page':
                # Scroll right after the turn. The viewer records that scroll only when record() is called.
                page.evaluate("""() => {
                  const view = document.querySelector('.pdf-viewer-scroll');
                  const frame = requestAnimationFrame, width = view.clientWidth;
                  new ResizeObserver((_, observer) => {
                    if (view.clientWidth === width) return;
                    observer.disconnect();
                    addEventListener('scroll', () => {
                      window.requestAnimationFrame = run => (window.record = run, 1);
                    }, {capture: true, once: true});
                    view.addEventListener('scroll', () => { window.requestAnimationFrame = frame; }, {once: true});
                    view.scrollBy(0, -100);
                  }).observe(view);
                }""")
            if start == (844, 844):
                turn(LANDSCAPE)
                assert page.locator('#terminal-sheet:modal').count() == 1
                assert position() == pytest.approx(expected, abs=0.004)
                turn(start)
                assert page.locator('#terminal-sheet:modal').count() == 0
            else:
                turn(LANDSCAPE if start == PORTRAIT else PORTRAIT)
            if scroll == 'late page':
                expected[1] -= 100 / sheet.bounding_box()['height']
                page.locator('.pdf-page[data-page="7"] canvas').wait_for()
                page.evaluate('record()')
            if number == pages and start == LANDSCAPE:
                if pages == 5:
                    # Earlier pages get their actual heights as they come into view.
                    page.locator('.pdf-page[data-page="2"] canvas').wait_for()
                # Portrait runs out of scroll. The shorter split pane may already fit the target.
                assert position()[1] < expected[1]
                turn((LANDSCAPE[0], PORTRAIT[1]))
                if pages == 5:
                    assert position()[1] < expected[1]
                else:
                    assert position() == pytest.approx(expected, abs=0.004)
                turn(LANDSCAPE)
            assert position() == pytest.approx(expected, abs=0.004)
            if zoom > 1:
                assert sheet.evaluate("el => el.closest('.pdf-viewer-scroll').scrollWidth - el.offsetWidth") <= 40
            assert page.locator('.pdf-viewer-page-info').text_content() == f'{number} / {pages}'
            assert not errors, errors
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


def test_pdf_turned_while_a_page_is_being_drawn(pdf_browser):
    media_ref = 'a' * 32
    state = _make_state(make_linked_box_pdf(), media_ref=media_ref, label='turn.pdf')
    with serve_pdf_reader(state) as url:
        ctx, page, errors, csp_errors = _new_page(
            pdf_browser, url, width=LANDSCAPE[0], height=LANDSCAPE[1], user_agent=ANDROID_UA)
        try:
            # PDF.js draws in animation frames. Holding them keeps a page half drawn for as long as needed.
            page.evaluate("""() => {
              const frame = window.requestAnimationFrame.bind(window);
              let held = null;
              window.requestAnimationFrame = draw => held ? held.push(draw) : frame(draw);
              window.holdDrawing = () => { held = []; };
              window.heldDrawing = () => held.length;
              window.goOnDrawing = () => { const all = held; held = null; all.forEach(draw => frame(draw)); };
              holdDrawing();
              const context = HTMLCanvasElement.prototype.getContext;
              window.drawings = new Set();
              HTMLCanvasElement.prototype.getContext = function (kind, options) {
                if (options?.alpha === false) drawings.add(this);
                return context.call(this, kind, options);
              };
            }""")
            page.evaluate(f"""() => {{
              const holder = window.OrreryMobileConversation.nativeDocumentMedia(
                {{ok:true, kind:'pdf', mime:'application/pdf', media_ref:'{media_ref}'}},
                'sticker.pdf', undefined, {{prefix:'', targetName:'SampleAgent', host:document.body}}
              );
              document.body.append(holder);
              holder.querySelector('button').click();
            }}""")
            wait_until(page, "document.querySelector('.pdf-viewer')?.dataset.state==='ready' && heldDrawing() > 0")
            page.set_viewport_size({'width': PORTRAIT[0], 'height': PORTRAIT[1]})
            wait_until(page, "document.querySelector('.pdf-page').offsetWidth < 390 && drawings.size > 1")
            page.wait_for_timeout(200)
            assert page.evaluate('drawings.size') == 2  # the one before the turn and one after it
            page.evaluate('goOnDrawing()')
            wait_until_page_1_is_drawn_for(page, PORTRAIT)
            assert_link_on_drawn_box(page)

            # Until the next drawing is ready, the old one keeps to the new size, like the link on it.
            page.evaluate('holdDrawing()')
            page.set_viewport_size({'width': LANDSCAPE[0], 'height': LANDSCAPE[1]})
            wait_until(page, "document.querySelector('.pdf-page').offsetWidth > 390")
            assert_link_on_drawn_box(page)
            page.evaluate('goOnDrawing()')
            wait_until_page_1_is_drawn_for(page, LANDSCAPE)
            assert_link_on_drawn_box(page)
            assert not errors, errors
            assert not csp_errors, csp_errors
        finally:
            ctx.close()


@contextmanager
def _pdf_frame(pdf, *, has_text=True):
    """Use the bundled PDF.js and intercept just the normalized drag callback."""
    from mobile_reader_browser import cdp_reader

    cdp = os.environ.get('ORRERY_CDP_URL')
    if not cdp:
        pytest.skip('ORRERY_CDP_URL is required for PDF framing')
    state = _make_state(pdf)
    state['events_by_agent']['SampleAgent'].append(
        dict(id='question', kind='text', role='user', text='Review', ts='2026-01-01T08:45:01Z'))
    state['block_quota'] = True
    with serve_pdf_reader(state) as origin, contextmanager(cdp_reader)(cdp, origin, (390, 844), state) as tab:
        _, js, wait, _ = tab
        js("""(async()=>{
          const css=document.createElement('link');css.rel='stylesheet';css.href='/pdf_viewer.css';
          await new Promise(resolve=>{css.onload=resolve;document.head.append(css)});
          const host=document.createElement('div');
          host.style.cssText='position:fixed;inset:0;display:flex;flex-direction:column';
          document.querySelector('#terminal-sheet').append(host);
          const {mountPdfViewer}=await import('/pdf_viewer.js');
          mountPdfViewer(host,{
            url:'/view/conversation/document-media?name=SampleAgent&ref='+'a'.repeat(32),
            bindRegionDraw:(_,draw)=>window.frameArea=box=>{draw.onCommit(box,{});return window.note.text},
            onRegion:note=>window.note=note
          });
        })()""")
        wait("!!document.querySelector('.pdf-page canvas')", timeout=12)
        if has_text:
            wait("!!document.querySelector('.pdf-text-span')", timeout=12)
        yield js, wait


def test_pdf_frame_image_only_page():
    data = io.BytesIO()
    Image.new('RGB', (200, 300), 'navy').save(data, 'PDF')
    with _pdf_frame(data.getvalue(), has_text=False) as (js, _):
        note = js('frameArea([800,800,5000,3000])')
        assert note.startswith('PDF area: physical page 1; rotated CropBox top-left; scale 10000; ')
        assert note.endswith('left 8–50%, top 8–30%.')


@pytest.mark.parametrize('rotation,unit', [(0, 1), (90, 1), (0, 2)])
def test_pdf_frame_excludes_other_column_and_partial_lines(rotation, unit):
    stream = (b'BT /F1 18 Tf 50 700 Td (Introduction) Tj ET\n'
              b'BT /F1 18 Tf 330 700 Td (Methods) Tj ET\n'
              b'BT /F1 18 Tf 50 650 Td (Long line reaching outside the frame) Tj ET\n'
              b'0 0 1 rg 50 420 120 60 re f\n'
              b'BT /F1 18 Tf 50 220 Td (Pine) Tj 100 0 Td (47) Tj 200 0 Td (Elm) Tj ET\n'
              b'BT /F1 2 Tf 50 100 Td (' + b'x' * 300 + b') Tj ET\n'
              b'BT /F1 2 Tf 50 70 Td (' + b'x' * 350 + b') Tj ET\n')
    pdf = _build_pdf([
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Rotate %d /UserUnit %d '
        b'/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>' % (rotation, unit),
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
        b'<< /Length %d >>\nstream\n' % len(stream) + stream + b'endstream',
    ])
    with _pdf_frame(pdf) as (js, wait):
        def frame(x, y, right, bottom):
            box = [10000-bottom, x, 10000-y, right] if rotation else [x, y, right, bottom]
            return js(f'frameArea({box})')

        for zoom in (1, 2):
            if zoom == 2:
                js("""window.oldSpan=document.querySelector('.pdf-text-span');
                    document.querySelector('.pdf-viewer-zoom [aria-label="Zoom in"]').click()""")
                wait("!oldSpan.isConnected && !!document.querySelector('.pdf-text-span')")
            assert frame(500, 500, 4000, 2500).endswith('PDF text wholly inside: Introduction')
            assert frame(500, 6500, 4000, 8000).endswith('PDF text wholly inside: Pine 47')
            assert frame(0, 8500, 10000, 8900).endswith('PDF text wholly inside: ' + 'x' * 300)
            assert frame(0, 9000, 10000, 10000).endswith('PDF text wholly inside: ' + 'x' * 300 + '…')
            figure = frame(500, 3500, 4000, 5500)
            assert 'PDF text wholly inside:' not in figure
            assert ('left 45–65%, top 5–40%' if rotation else 'left 5–40%, top 35–55%') in figure
