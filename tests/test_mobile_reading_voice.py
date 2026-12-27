"""Reading voice choices travel through the same private route as the audio."""
import http.client
import json
import os
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dashboard import mobile_relay as relay
from test_mobile_relay import Store, serving


def test_voices_and_choice():
    calls = []

    class Cockpit(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200)
            listing = self.path.endswith("/voices")
            self.send_header("Content-Type", "application/json" if listing else "audio/wav")
            self.end_headers()
            self.wfile.write(b'{"ja":["Curie"],"en":[]}' if listing else b"fixture")

    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Cockpit)) as cockpit:
        config = relay.Config("owner@example.test", "https://viewer.example.ts.net:9443", input_enabled=True,
                              history_enabled=True, phone_policy_reviewed=True, cockpit_port=cockpit)
        with serving(relay.make_server(config, store=Store(), test_port=0)) as port:
            def post(path, data, user=config.owner_login):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    conn.request("POST", "/voice/pdf/" + path, json.dumps(data),
                                 {"Host":"viewer.example.ts.net:9443", "Tailscale-User-Login":user,
                                  "Origin":config.public_origin, "Content-Type":"application/json"})
                    response = conn.getresponse()
                    return response.status, response.read()
                finally:
                    conn.close()
            assert post("voices", {}, "other@example.test")[0] == 403
            assert post("voices", {}) == (200, b'{"ja":["Curie"],"en":[]}')
            sample = {"text":"Fixture.", "voice":"Curie"}
            assert post("say", sample) == (200, b"fixture")
            assert calls == [("/voice/pdf/voices", {}), ("/voice/pdf/say", sample)]


def test_reading_head_distinguishes_unavailable_and_changed():
    from test_mobile_relay import request

    class History:
        def document_stream(self, name, ref, method, ranges):
            raise relay.mobile_history.HistoryUnavailable('preview_unavailable' if ref.startswith('a') else 'preview_changed')

    config = relay.Config("owner@example.test", "https://viewer.example.ts.net:9443",
                          history_enabled=True, phone_policy_reviewed=True)
    server = relay.make_server(config, store=Store(), test_port=0)
    server.mobile_history = History()
    server.ensure_known_name = lambda name: True
    with serving(server) as port:
        path = "/view/conversation/document-media?name=FixtureAgent&ref="
        assert request(port, path+'a'*32, method='HEAD')[0] == 503
        assert request(port, path+'b'*32, method='HEAD')[0] == 400


@pytest.mark.parametrize('action', ['escape', 'back', 'switch', 'resume', 'offline', 'stop', 'missing', 'portrait'])
def test_voice_offline_and_resume(action):
    from test_phone_read_aloud import document, tap
    if not (player := os.getenv("READ_PLAYER")):
        pytest.skip("requires cockpit READ_PLAYER")
    with document("md", (360, 844), True) as (client, js, wait):
        js(Path(player).read_text())
        js(Path(player).with_name("voice_scientists.js").read_text())
        js("""(()=>{
          const request=fetch;window.calls=[];
          window.fetch=async(url,opt)=>{
            if(url==='/voice/pdf/voices')return Response.json({ja:[],en:['Curie']});
            if(url==='/voice/pdf/split'){
              const {text,runs:[[a,n]]}=JSON.parse(opt.body);
              return Response.json({clips:[{text,spans:[[a,a+n]]}]})
            }
            if(url!=='/voice/pdf/say')return request(url,opt);
            const body=JSON.parse(opt.body);
            if(window.delay){
              window.pending=body.text;
              return new Promise((_,reject)=>opt.signal.addEventListener('abort',()=>reject(opt.signal.reason)));
            }
            if(body.voice&&body.text==='Second sentence.'&&!window.up)
              return Response.json({error:'voice_unavailable'},{status:503});
            calls.push(body);
            const wav=new DataView(new ArrayBuffer(16044));
            wav.setUint32(8,0x57415645);wav.setUint16(22,1,true);wav.setUint32(24,8000,true);
            wav.setUint16(34,16,true);wav.setUint32(36,0x64617461);wav.setUint32(40,16000,true);
            return new Response(wav.buffer);
          };
          window.Audio=class extends EventTarget{
            play(){window.sound=this;this.currentTime=.1}
            pause(){}removeAttribute(){}
          };
        })()""")
        if action in ('missing','portrait'):
            js("""localStorage.setItem('orrery.reading.recent','Curie,Einstein,Pascal');
              const ui=OrreryPdfSpeech.controls;
              window.OrreryPdfSpeech={...OrreryPdfSpeech,controls(...args){return window.readerKeys=ui(...args)}};
              window.up=true;const fetchVoice=fetch;window.fetch=(url,opt)=>url==='/voice/pdf/voices'
                ?Promise.resolve(Response.json({ja:[],en:['Curie','Einstein','Pascal']})):fetchVoice(url,opt)""")
            js("localStorage.setItem('orrery.reading.voice'," + ("'Removed'" if action=='missing' else "'Curie'") + ")")
        tap(client, js, '.read-document')
        if action in ('missing','portrait'):
            wait("!!document.querySelector('.reading-recent [data-name]')")
            tap(client,js,'.reading-voice')
            if action=='portrait':
                js("document.querySelector('.read-bar>.reading-voice img')?.dispatchEvent(new Event('error'))")
                js("readerKeys.open()")
                assert js("document.querySelector('.reading-current').textContent") == 'Curie'
            assert js("localStorage.getItem('orrery.reading.recent')") == 'Curie,Einstein,Pascal'
            return
        wait("calls.length===3")
        assert js("""(()=>{
          const body=document.querySelector('.conversation-preview-body'), end=document.querySelector('.conversation-reading-block');
          const gap=body.getBoundingClientRect().bottom-document.querySelector('.read-bar').getBoundingClientRect().top;
          return end&&parseFloat(getComputedStyle(body).scrollPaddingBottom)>=gap
        })()""")
        if action == 'offline':
            wait("!!document.querySelector('.read-bar[data-reading]')")
            js("""window.fetch=async()=>{throw TypeError('Failed to fetch')};
                window.dispatchEvent(new Event('offline'));
                sound.dispatchEvent(new Event('ended'))""")
            wait("document.querySelector('.conversation-reading-block')?.textContent==='First sentence.'")
            tap(client, js, '.read-bar [title="Pause"]')
            tap(client, js, '.read-bar [title="Resume"]')
            js("sound.dispatchEvent(new Event('ended'))")
            wait("document.querySelector('.read-bar').textContent.includes('Reading finished.')")
            return
        assert js("document.querySelectorAll('.read-bar > button').length===3 && !!document.querySelector('.read-bar[data-reading] [title=\"Stop reading\"]')")
        depth=js('history.state.orreryLayer')
        tap(client, js, '.reading-more')
        # The popover can be visible before its toggle event adds a Back entry.
        wait(f"history.state.orreryLayer==={depth+1}")
        if action=='stop':
            tap(client,js,'.reading-actions [title="Stop reading"]')
            wait("!document.querySelector('.read-bar')")
            wait(f"history.state.orreryLayer==={depth}")
            return
        wait("document.querySelector('.reading-actions:popover-open')?.getBoundingClientRect().bottom < document.querySelector('.read-bar').getBoundingClientRect().top")
        for button in ('Pause','Resume'):
            tap(client, js, f'.read-bar [title="{button}"]')
            assert js("!!document.querySelector('.reading-actions:popover-open')")
        for label in ('Next sentence', 'Previous sentence', 'Next sentence'):
            tap(client, js, f'.read-bar [title="{label}"]')
            assert js("!!document.querySelector('.reading-actions:popover-open')")
        js("history.back()")
        wait("!document.querySelector('.reading-actions:popover-open')")
        wait(f"history.state.orreryLayer==={depth}")
        assert js("!!document.querySelector('.conversation-preview .read-bar[data-reading] .reading-voice')")
        tap(client, js, '.read-bar .reading-voice')
        wait("document.querySelector('.reading-faces button')?.offsetWidth>0")
        if action in ('escape','back'):
            wait(f"history.state.orreryLayer==={depth+1}")
            if action == 'escape':
                js("document.querySelector('.reading-faces button').focus()")
                for kind in ('keyDown','keyUp'):
                    client.call('Input.dispatchKeyEvent', type=kind, key='Escape', code='Escape', windowsVirtualKeyCode=27)
            else:
                js("history.back()")
            wait("!document.querySelector('.reading-menu:popover-open')")
            wait(f"history.state.orreryLayer==={depth}")
            assert js("!!document.querySelector('.conversation-preview .read-bar[data-reading]')")
            return
        tap(client, js, '.reading-faces button')
        wait("calls.length===4")
        assert js("calls.at(-1)") == {"voice":"Curie","text":"First sentence."}
        assert js("document.querySelector('.reading-languages').textContent.includes('JA Default')")
        js("sound.dispatchEvent(new Event('ended'))")
        wait("document.querySelector('.read-bar[data-reading]')?.textContent.includes('connection')")
        tap(client, js, '.read-bar [title="Pause"]')
        assert not js("!!document.querySelector('.read-bar[data-reading]')")
        tap(client, js, '.read-bar [title="Resume"]')
        js("window.up=true")
        wait("calls.length===5")
        assert js("calls.at(-1).text") == "Second sentence."
        tap(client, js, '.reading-more')
        tap(client, js, '.read-bar [title="Stop reading"]')
        if action == 'switch':
            js("window.delay=true")
        tap(client, js, '.read-document')
        if action == 'switch':
            wait("window.pending==='Second sentence.'")
            tap(client, js, '.read-bar .reading-voice')
            wait("document.querySelector('.reading-recent [data-name=Curie]')?.offsetWidth>0")
            assert js("document.querySelector('.reading-recent [title=Default]').offsetWidth>=44")
            js("window.delay=false")
            tap(client, js, '.reading-recent [title=Default]')
            wait("calls.length>5")
            assert js("calls[5].text") == "Second sentence."
            return
        wait("calls.length>5")
        assert js("calls[5]") == js("calls[4]")
        tap(client, js, '.reading-more')
        tap(client, js, '.read-bar [title="Start over"]')
        wait("calls.at(-3)?.text==='Reading notes'&&calls.length>=9")


def test_read_from_visible_page():
    from test_phone_read_aloud import document, tap
    with document("pdf", (412, 850), False) as (client, js, wait):
        js("""OrreryPdfSpeech.read=async({start})=>{window.initial=start.page;return {status:'done'}};
            document.querySelector('.pdf-page[data-page="2"]').scrollIntoView()""")
        wait("document.querySelector('.pdf-viewer-pages').closest('[data-page]')?.dataset.page==='2'")
        tap(client, js, '.read-document')
        wait("!!window.initial")
        assert js("initial") == 2


def test_pdf_relay_loss_is_not_a_new_edition():
    from test_phone_read_aloud import document, tap
    if not (player := os.getenv("READ_PLAYER")):
        pytest.skip("requires cockpit READ_PLAYER")
    with document("pdf", (412, 850), True) as (client, js, wait):
        js(Path(player).read_text())
        js("""(()=>{
          const request=fetch;window.checks=0;
          window.fetch=async(url,opt)=>{
            if(opt?.method==='HEAD')return new Response(null,{status:++checks===1?503:409});
            if(url==='/voice/pdf/voices')return Response.json({ja:[],en:[]});
            return request(url,opt);
          };
        })()""")
        tap(client, js, '.read-document')
        wait("document.querySelector('.read-bar').textContent.includes('connection')")
        wait("document.querySelector('.read-bar').textContent.includes('Document changed')")
        assert js("checks") == 2
