"""Follow an open Markdown file through the existing conversation refresh."""
import http.client
import os
from contextlib import closing

import pytest

from mobile_reader_browser import phone  # noqa: F401
from test_phone_read_aloud import tap


def test_document_changes_from_cockpit(monkeypatch):
    from dashboard import mobile_relay as relay
    from test_mobile_relay import Store, serving

    def asset(self, path, mime, limit):
        assert path == '/conversation_document_changes.js'
        return b'window.OrreryDocumentChanges={};'

    monkeypatch.setattr(relay.Upstream, '_read', asset)
    cfg = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                       history_enabled=True, phone_policy_reviewed=True)
    with serving(relay.make_server(cfg, store=Store(), test_port=0)) as port:
        with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=3)) as conn:
            conn.request('GET', '/view/conversation/document-changes.js', headers={
                'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': cfg.owner_login})
            response = conn.getresponse()
            assert response.status == 200 and response.read() == b'window.OrreryDocumentChanges={};'


PATH = '/fixture/notes.md'
TEXT = '# Review\n\n' + '\n\n'.join(f'Paragraph {i} with original words.' for i in range(65))


def show(state, js, text):
    state['file_preview'] = dict(ok=True, kind='text', text=text, document_path=PATH, document='d'*32)
    state['events'].append(dict(id='file'+str(len(state['events'])), kind='tool', role='assistant',
                                text='show_files', shown=True, ts='', files=[
                                    dict(ref='a'*32, kind='file', label='notes.md')]))
    if js("!!window.docView"):
        state['events'].append(dict(id='saved'+str(len(state['events'])), role='assistant',
                                    kind='text', text='Saved.', ts=''))
    js('OrreryMobileConversation.refresh()')


def open_notes(phone, peer=False, initial=TEXT):
    client, js, wait, state = phone
    if not os.getenv('ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT'):
        pytest.skip('needs the paired cockpit bridge')
    if peer:
        state['reader_peer'] = 'beta'
        js("""(() => {
          const mounted=OrreryMobileConversation.mount('SampleAgent',
              {relayPrefix:'/view/peer-relay/beta',baseName:'SampleAgent'});
          document.querySelector('.conversation-mode').append(mounted);
        })()""")
    show(state, js, initial)
    wait("!!document.querySelector('.conversation-chip')", 9)
    js("document.querySelector('.conversation-chip').scrollIntoView({block:'center',behavior:'instant'})")
    js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
    assert js("""(()=>{const b=document.querySelector('.conversation-chip'),r=b.getBoundingClientRect();
           return b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))})()"""), js(
        "[document.documentElement.dataset.demoSync,document.querySelector('.conversation-chip').getBoundingClientRect().toJSON()]")
    tap(client, js, '.conversation-chip')
    wait("!!document.querySelector('.conversation-preview-markdown p')")
    js("window.docView=()=>document.querySelector('.conversation-preview-markdown');"
       "window.scrollBox=document.querySelector('.conversation-preview-body')")
    return client, js, wait, state


@pytest.mark.parametrize('peer', [False, True])
def test_renew_at_reading_position(phone, peer):
    client, js, wait, state = open_notes(phone, peer)
    rect = js("scrollBox.getBoundingClientRect().toJSON()")
    client.call('Input.dispatchMouseEvent', type='mouseWheel', x=rect['x']+80, y=rect['y']+180,
                deltaX=0, deltaY=js("docView().querySelectorAll('p')[14].offsetTop-200"))
    wait('scrollBox.scrollTop>150')
    if peer:
        client.call('Emulation.setPageScaleFactor', pageScaleFactor=1.5)
        wait('visualViewport.scale>1.4')
    js("""window.anchor=()=>[...docView().children].find(n=>n.textContent.startsWith('Paragraph 13 '));
          window.topBefore=anchor().getBoundingClientRect().top""")
    state['get_calls'].clear()
    show(state, js, 'Inserted above.\n\n'+TEXT.replace('14 with original', '14 with revised'))
    wait("docView().textContent.includes('revised')", 9)
    assert abs(js('anchor().getBoundingClientRect().top-topBefore')) < 3
    if peer:
        assert js('visualViewport.scale') == pytest.approx(1.5)
    assert js("Array.from(CSS.highlights.get('document-changed'),String)") == [
        'Inserted above.', 'revised']
    calls = [p for p in state['get_calls'] if '/conversation/preview?' in p]
    assert len(calls) == 1
    assert calls[0].startswith('/view/peer-relay/beta/' if peer else '/view/conversation/')


def test_new_save_cancels_pending_highlights(phone):
    _, js, wait, state = open_notes(phone)
    js("""(()=>{
      window.scheduler??={};
      scheduler.yield=()=>new Promise(resolve=>{
        window.resumeMark=resolve;delete scheduler.yield;delete performance.now;
      });
      let tick=performance.now();performance.now=()=>tick+=20;
    })()""")
    show(state, js, TEXT.replace('Paragraph 0 with original', 'Paragraph 0 with stale'))
    wait("typeof window.resumeMark==='function'", 9)
    show(state, js, TEXT.replace('Paragraph 1 with original', 'Paragraph 1 with fresh'))
    wait("String(Array.from(CSS.highlights.get('document-changed')||[]))==='fresh'", 9)
    js("resumeMark();new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))")
    assert js("Array.from(CSS.highlights.get('document-changed'),String)") == ['fresh']


def test_large_replacement_skips_word_diff(phone):
    _, js, wait, state = open_notes(phone)
    show(state, js, 'Large replacement ' + 'word ' * 40000)
    wait("docView().textContent.includes('Large replacement')", 10)
    assert not js("CSS.highlights.get('document-changed')?.size")


@pytest.mark.parametrize('phone,case', [
    ({}, 'plain'), ({}, 'code'), ({}, 'legacy'),
    pytest.param(dict(demo=dict(version=1, supported=True, on=True, words=['original'],
                               identity=dict(users=['mira'], hosts=['test-node']))), 'demo',
                 marks=pytest.mark.skipif(not os.getenv('ORRERY_DEMO_BRIDGE_ROOT'), reason='needs Demo')),
], indirect=['phone'])
def test_comment_selection_and_unsent_pin_survive(phone, case):
    if case == 'demo':
        phone[2]("document.documentElement.dataset.demoSync==='ready'&&window.OrreryDemo?.on", 12)
    text = ('```js\nlet x = 1;\n```\n\n' if case == 'code' else '') + TEXT
    client, js, wait, state = open_notes(phone, initial=text)
    if case == 'legacy':
        client.call('Network.enable')
        client.call('Network.setBlockedURLs', urls=['*document-changes.js'])
    wait("!!document.querySelector('.doc-comment-badge')")
    js('OrreryMobileTerminal.canReference=()=>true')
    rect = js("docView().querySelector('p').getBoundingClientRect().toJSON()")
    x, y = rect['x']+1, rect['y']+10
    client.call('Input.dispatchMouseEvent', type='mousePressed', button='left', clickCount=1, x=x, y=y)
    client.call('Input.dispatchMouseEvent', type='mouseMoved', button='left', buttons=1, x=x+65, y=y)
    client.call('Input.dispatchMouseEvent', type='mouseReleased', button='left', clickCount=1, x=x+65, y=y)
    wait("!!document.querySelector('.doc-comment-trigger:not([hidden])')")
    selected = js("getSelection().toString()")
    assert selected
    show(state, js, text.replace('1 with original', '1 with revised'))
    wait("!!document.querySelector('[data-id=saved5]')", 9)
    assert js('getSelection().toString()') == selected
    tap(client, js, '.doc-comment-trigger')
    wait("!!document.querySelector('.doc-comment-popover:not([hidden])')")
    client.call('Input.insertText', text='Check my note')
    show(state, js, text.replace('1 with original', '1 with corrected'))
    wait("!!document.querySelector('[data-id=saved7]')", 9)
    assert js("document.querySelector('.doc-comment-input').value") == 'Check my note'
    assert not js("docView().textContent.includes('corrected')")
    tap(client, js, '.doc-comment-act.is-primary')
    wait("docView().textContent.includes('corrected')", 9)
    assert js("!!document.querySelector('.doc-comment-tag')")
    if case != 'plain':
        return
    tap(client, js, '.doc-comment-tag')
    wait("document.querySelector('.doc-comment-input')?.value==='Check my note'")
    js('OrreryMobileConversation.dismissPreview()')
    show(state, js, '# Different section\n\nParagraph about someone else.')
    wait("docView().textContent.includes('Different section')", 9)
    assert not js("!!document.querySelector('.doc-comment-tag')")
    assert js("document.querySelector('.doc-comment-badge').textContent.includes('1')")


def test_source_editor_never_overwrites_a_local_edit(phone):
    client, js, wait, state = open_notes(phone)
    tap(client, js, '.conversation-preview-toggle')
    wait("!!document.querySelector('.conversation-preview-source')")
    client.call('Input.insertText', text='My edit ')
    show(state, js, 'New server text')
    wait("!!document.querySelector('[data-id=saved5]')", 9)
    assert 'My edit' in js("document.querySelector('.conversation-preview-source').value")
    tap(client, js, '.conversation-preview-toggle')
    wait("docView()?.textContent.includes('My edit')")
    show(state, js, 'Another server text')
    wait("!!document.querySelector('[data-id=saved7]')", 9)
    assert js("docView().textContent.includes('My edit')")


@pytest.mark.parametrize('phone', [dict(demo=dict(version=1, supported=True, on=True,
                                                words=['Orchid Flower'], identity=dict(users=['mira'], hosts=['test-node'])))], indirect=True)
@pytest.mark.skipif(not os.getenv('ORRERY_DEMO_BRIDGE_ROOT'), reason='needs cockpit Demo assets')
def test_demo_masks_the_new_words(phone):
    client, js, wait, state = phone
    wait("document.documentElement.dataset.demoSync==='ready'&&window.OrreryDemo?.on", 12)
    open_notes(phone)
    show(state, js, TEXT.replace('0 with original', '0 with revised Orchid Flower'))
    wait("docView().textContent.includes('revised')", 9)
    assert not js("docView().textContent.includes('Orchid')")
    assert js("CSS.highlights.get('document-changed').size>0")
    state['demo'] = dict(version=1, supported=True, on=False, words=[], identity=None)
    js('OrreryMobileDemo.refresh()')
    wait("docView().textContent.includes('Orchid Flower')")


def test_work_end_hidden_and_closed(phone):
    client, js, wait, state = open_notes(phone)
    state['get_calls'].clear()
    state['file_preview']['text'] = 'Updated after work.'
    state['snapshot']['agents'][0]['act_state'] = 'idle'
    js('OrreryMobileAgents.refresh()')
    wait("docView().textContent.includes('Updated after work.')", 10)
    state['get_calls'].clear()
    state['file_preview']['text'] = 'Updated upon return.'
    js("Object.defineProperty(document,'hidden',{value:true,configurable:true});"
       "document.dispatchEvent(new Event('visibilitychange'));OrreryMobileConversation.refreshActivity()")
    assert not any('/conversation/preview?' in p for p in state['get_calls'])
    js("delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))")
    wait("docView().textContent.includes('Updated upon return.')")
    tap(client, js, '.conversation-preview-close')
    wait('!docView()')
    state['get_calls'].clear()
    show(state, js, 'Closed.')
    wait("!!document.querySelector('[data-id=saved5]')", 9)
    assert not any('/conversation/preview?' in p for p in state['get_calls'])
