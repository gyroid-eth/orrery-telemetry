"""Selected references use the existing one-line prepare/confirm transport."""
import base64
import json
import time
import os
from pathlib import Path

import pytest

from dashboard.mobile_history import project_page
from mobile_reader_browser import phone

PASSAGE="Show each agent's role beneath its name."
MESSAGE='Keep search and Focus above the graph. '+PASSAGE
STAMP='2026-11-13T04:10:00Z'
DOCUMENT_REPLY='Please verify | Reply: literally.'


def document_fixture(phone,path='/workspace/docs/rollout.md',text=PASSAGE,heading='Before switching'):
    _,js,wait,state=phone
    state['file_preview']=dict(ok=True,kind='text',label='rollout.md',document_path=path,
                               text=f'# Rollout\n\n## {heading}\n\n{text}')
    state['events']=[dict(id='file',kind='text',role='assistant',text='Rollout notes',ts=STAMP,
                          files=[dict(ref='a'*32,label='rollout.md',kind='file')])]
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("OrreryMobileTerminal.canReference()&&Boolean(document.querySelector('button[aria-label=\"Preview rollout.md\"]'))")


def open_document(js,wait):
    js("document.querySelector('button[aria-label=\"Preview rollout.md\"]').click()")
    wait("Boolean(document.querySelector('.conversation-preview-markdown p'))")


def select_document(js):
    js("""(()=>{const paragraph=document.querySelector('.conversation-preview-markdown p'),range=document.createRange();
      range.selectNodeContents(paragraph);getSelection().removeAllRanges();getSelection().addRange(range);})()""")


@pytest.mark.parametrize('provider',['claude','codex','dsh','hermes','antigravity'])
def test_document_selection_fills_the_normal_mobile_input_and_uses_its_transport(phone,provider):
    client,js,wait,state=phone
    path='/workspace/docs/rollout.md'
    state['provider']=provider
    document_fixture(phone,path)
    draft(js,DOCUMENT_REPLY)
    open_document(js,wait)
    select_document(js)
    wait("Boolean(document.querySelector('.document-quote-button:not([hidden])'))")
    assert js("document.querySelector('.document-quote-button').textContent")==''
    assert js("""(()=>{const button=document.querySelector('.document-quote-button').getBoundingClientRect(),range=getSelection().getRangeAt(0);
      return [...range.getClientRects()].every(r=>button.left>=r.right||button.top>=r.bottom||button.bottom<=r.top);})()""")
    if provider=='codex':capture(client,'document-phone-selection')
    point=js("""(()=>{const r=document.querySelector('.document-quote-button').getBoundingClientRect();
      return {x:r.x+r.width/2,y:r.y+r.height/2};})()""")
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(point,id=1)])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
    wait("document.activeElement===document.querySelector('#terminal-text')&&!document.querySelector('.conversation-preview')")
    assert not any(op in {'prepare','commit'} for op,_ in state['calls'])
    expected=f'Reference: SampleAgent · document | File: "{path}" | Heading: "Before switching" | Quote: {json.dumps(PASSAGE)} | Reply: {DOCUMENT_REPLY}'
    assert js("document.querySelector('#terminal-text').value")==DOCUMENT_REPLY
    assert path in js("document.querySelector('.reader-reference-label').textContent")
    assert js("document.querySelector('.reader-reference-edit').value")==PASSAGE
    if provider=='codex':capture(client,'document-phone-draft')
    edited=expected.replace('role beneath','role below')
    if provider=='codex':
        js("document.querySelector('.reader-reference-edit').value='Changed | Reply: quote';document.querySelector('.reader-reference-edit').dispatchEvent(new Event('input'));document.querySelector('.reader-reference-remove').click()")
        assert js("document.querySelector('#terminal-text').value")==DOCUMENT_REPLY
        assert js("document.querySelector('.reader-reference-card')===null")
        open_document(js,wait)
        select_document(js)
        wait("Boolean(document.querySelector('.document-quote-button:not([hidden])'))")
        js("document.querySelector('.document-quote-button').click()")
    js("const edit=document.querySelector('.reader-reference-edit');edit.value=edit.value.replace('role beneath','role below');edit.dispatchEvent(new Event('input'))")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert [body['text'] for op,body in state['calls'] if op=='prepare']==[edited]
    wait("Boolean(document.querySelector('.reader-receipt.accepted'))")
    assert js("[...document.querySelectorAll('.conversation-pending :is(.conversation-reply-reference>span,.conversation-text)')].map(n=>n.textContent)")==[
        'rollout.md',PASSAGE.replace('role beneath','role below'),DOCUMENT_REPLY]
    assert sum(op=='commit' for op,_ in state['calls'])==1


def test_a_press_before_the_next_frame_quotes_the_whole_document_selection(phone):
    _,js,wait,_=phone
    document_fixture(phone)
    open_document(js,wait)
    padding="getComputedStyle(document.querySelector('.conversation-preview-body')).paddingInlineEnd"
    assert js(padding)=='0px'
    select_document(js)
    wait("Boolean(document.querySelector('.document-quote-button:not([hidden]) svg'))")
    assert js(padding)=='0px'  # Selecting does not move the text.
    js("window.passage=getSelection().getRangeAt(0).startContainer.firstChild;getSelection().setBaseAndExtent(passage,0,passage,8)")
    js('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
    # The selection grows and the button is pressed with no frame in between.
    js("getSelection().extend(passage,passage.length);document.querySelector('.document-quote-button').click()")
    assert js("document.querySelector('.reader-reference-edit').value")==PASSAGE


def test_long_selection_evacuates_bar_to_header_and_hides_speaker_offscreen(phone):
    client,js,wait,_=phone
    long_text='\n\n'.join(f'Paragraph {i} with enough words to fill the mobile viewport line cleanly.' for i in range(40))
    document_fixture(phone,text=long_text)
    open_document(js,wait)
    js("""(()=>{const view=document.querySelector('.conversation-preview-body');
      const ps=document.querySelectorAll('.conversation-preview-markdown p');
      view.scrollTop=ps[3].offsetTop-10;
      const r=document.createRange();r.setStart(ps[3].firstChild,0);r.setEnd(ps[25].firstChild,10);
      getSelection().removeAllRanges();getSelection().addRange(r);})()""")
    wait("Boolean(document.querySelector('.document-quote-button:not([hidden])'))")
    js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
    assert js("""(()=>{const view=document.querySelector('.conversation-preview-body').getBoundingClientRect();
      const head=document.querySelector('.conversation-preview-head').getBoundingClientRect();
      const btns=[...document.querySelectorAll('.document-quote-button,.doc-comment-trigger,.read-selection')].filter(b=>!b.hidden);
      return btns.length>=2&&btns.every(b=>{const r=b.getBoundingClientRect();return r.bottom<=view.top&&r.top>=head.top-1;});})()""")
    # Select only the first paragraph and scroll it out of view.
    js("""(()=>{const view=document.querySelector('.conversation-preview-body'),p=document.querySelector('.conversation-preview-markdown p');
      view.scrollTop=0;const r=document.createRange();r.selectNodeContents(p);
      getSelection().removeAllRanges();getSelection().addRange(r);})()""")
    wait("Boolean(document.querySelector('.document-quote-button:not([hidden])'))")
    js("document.querySelector('.conversation-preview-body').scrollTop=1200")
    wait("Boolean(document.querySelector('.document-quote-button[hidden]'))")
    assert js("(()=>{const s=document.querySelector('.read-selection');return !s||s.hidden;})()")
    # Scroll back and verify both quote and speaker recover.
    js("document.querySelector('.conversation-preview-body').scrollTop=0")
    wait("Boolean(document.querySelector('.document-quote-button:not([hidden])'))")
    assert js("(()=>{const s=document.querySelector('.read-selection');return !s||!s.hidden;})()")


def test_narrow_360_idle_comment_and_delete_restore_full_width(phone):
    client,js,wait,_=phone
    client.call('Emulation.setDeviceMetricsOverride',width=360,height=800,deviceScaleFactor=2,mobile=True)
    document_fixture(phone,text='Sample paragraph on a narrow 360px screen that wraps cleanly across lines with symmetric margins.')
    open_document(js,wait)
    wait("Boolean(document.querySelector('.doc-comment-badge'))")
    js("new Promise(r=>setTimeout(r,150))")
    assert js("""(()=>{const b=document.querySelector('.conversation-preview-body'),m=document.querySelector('.conversation-preview-markdown');
      return getComputedStyle(b).paddingInlineEnd==='0px'&&getComputedStyle(m).paddingRight==='0px'&&
        Math.round(m.querySelector('p').getBoundingClientRect().width)===Math.round(b.getBoundingClientRect().width);})()""")
    select_document(js)
    wait("Boolean(document.querySelector('.doc-comment-trigger:not([hidden])'))")
    js("document.querySelector('.doc-comment-trigger').click()")
    wait("Boolean(document.querySelector('.doc-comment-popover:not([hidden])'))")
    client.call('Input.insertText',text='Narrow note')
    wait("Boolean(document.querySelector('.doc-comment-tag'))")
    js("document.querySelector('.doc-comment-act.is-primary').click()")
    wait("document.querySelector('.doc-comment-popover')?.hidden!==false")
    js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
    assert js("""(()=>{const m=document.querySelector('.conversation-preview-markdown'),p=m.querySelector('p').getBoundingClientRect();
      const tag=document.querySelector('.doc-comment-tag').getBoundingClientRect();
      return getComputedStyle(m).paddingRight==='48px'&&tag.left>=p.right;})()""")
    js("document.querySelector('.doc-comment-badge').click()")
    wait("Boolean(document.querySelector('.doc-comment-sheet'))")
    js("document.querySelector('.doc-comment-sheet [title^=\"Remove note\"]').click()")
    wait("!document.querySelector('.doc-comment-tag')")
    js("document.querySelector('.doc-comment-sheet [title=\"Close\"]').click()")
    js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
    assert js("""(()=>{const b=document.querySelector('.conversation-preview-body'),m=document.querySelector('.conversation-preview-markdown');
      return getComputedStyle(m).paddingRight==='0px'&&
        Math.round(m.querySelector('p').getBoundingClientRect().width)===Math.round(b.getBoundingClientRect().width);})()""")


def test_document_quote_shortens_against_existing_attachment_markers(phone):
    _,js,wait,state=phone
    state['images']=True
    document_fixture(phone,text='Long passage. '*400)
    wait("document.querySelector('#terminal-image-add')&&!document.querySelector('#terminal-image-add').hidden")
    draft(js,'r'*600)
    js("""(()=>{const files=new DataTransfer();files.items.add(new File([new Uint8Array([137,80,78,71])],'phone.png',{type:'image/png'}));
      const picker=document.querySelector('#terminal-image-file');picker.files=files.files;picker.dispatchEvent(new Event('change'));})()""")
    wait("Boolean(document.querySelector('.reader-image-thumb'))")
    open_document(js,wait)
    select_document(js)
    wait("Boolean(document.querySelector('.document-quote-button:not([hidden])'))")
    js("document.querySelector('.document-quote-button').click()")
    assert js("!document.querySelector('#terminal-review').disabled")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    sent=state['draft']
    assert len(sent.encode())==4096
    assert ' (shortened) | Reply: ' in sent
    assert sent.endswith('r'*600+" [image: '/workspace/.orrery-input-images/"+'a'*32+".png']")
    assert [body['text'] for op,body in state['calls'] if op=='prepare']==[sent]


def test_overlong_document_citation_leaves_preview_open_with_reason(phone):
    _,js,wait,state=phone
    document_fixture(phone,path='/workspace/'+'folder/'*80+'rollout.md',heading='long heading '*280)
    draft(js,DOCUMENT_REPLY)
    open_document(js,wait)
    # The comment gutter rewraps the long heading when its stylesheet arrives.
    wait("Boolean(document.querySelector('link[data-doc-comments-css]')?.sheet)")
    js("document.querySelector('.conversation-preview-markdown p').scrollIntoView({block:'center'})")
    assert js("""(()=>{const p=document.querySelector('.conversation-preview-markdown p');
      const rect=p.getBoundingClientRect(),view=p.closest('.conversation-preview-body').getBoundingClientRect();
      return rect.top>=view.top&&rect.bottom<=view.bottom;})()""")
    select_document(js)
    wait("Boolean(document.querySelector('.document-quote-button:not([hidden])'))")
    js("document.querySelector('.document-quote-button').click()")
    assert js("document.querySelector('.conversation-preview').textContent.includes('leaves no room for a quote')")
    assert js("document.querySelector('#terminal-text').value")==DOCUMENT_REPLY
    assert not any(op=='prepare' for op,_ in state['calls'])


def test_source_edits_disable_document_quoting_until_original_is_restored(phone):
    _,js,wait,_=phone
    document_fixture(phone)
    open_document(js,wait)
    select_document(js)
    wait("Boolean(document.querySelector('.document-quote-button:not([hidden])'))")
    js("document.querySelector('.conversation-preview-toggle').click();window.originalSource=document.querySelector('.conversation-preview-source').value")
    js("document.querySelector('.conversation-preview-source').value='# Temporary heading\\n\\nChanged locally.';document.querySelector('.conversation-preview-toggle').click()")
    select_document(js)
    assert js("getSelection().toString()")=='Changed locally.'
    assert js("document.querySelector('.document-quote-button')===null")
    js("document.querySelector('.conversation-preview-toggle').click();document.querySelector('.conversation-preview-source').value=originalSource;document.querySelector('.conversation-preview-toggle').click()")
    select_document(js)
    wait("Boolean(document.querySelector('.document-quote-button:not([hidden])'))")


def setup(phone,text=MESSAGE):
    client,js,wait,state=phone
    state['events']=[dict(id='reference',kind='text',role='assistant',text=text,ts=STAMP),
                     dict(id='after',kind='text',role='assistant',text='Keep the existing logo and fonts.',ts=STAMP)]
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('[data-id=reference]')!==null&&OrreryMobileTerminal.canReference()")
    js("document.querySelector('.conversation-list').scrollTop=0")
    return client,js,wait,state


def select(js,wait,all_text=False):
    if all_text:
        js("(()=>{const box=document.querySelector('[data-id=reference] .conversation-text');box.scrollIntoView({block:'end'});const range=document.createRange();range.selectNodeContents(box);getSelection().removeAllRanges();getSelection().addRange(range);window.selectedAnchor=getSelection().anchorNode;window.selectedText=getSelection().toString();})()")
    else:
        js("(()=>{const box=document.querySelector('[data-id=reference] .conversation-text'),walker=document.createTreeWalker(box,NodeFilter.SHOW_TEXT);let node;while(node=walker.nextNode()){const at=node.textContent.indexOf("+json.dumps(PASSAGE)+");if(at<0)continue;node.parentElement.scrollIntoView({block:'center'});const range=document.createRange();range.setStart(node,at);range.setEnd(node,at+"+str(len(PASSAGE))+");getSelection().removeAllRanges();getSelection().addRange(range);window.selectedAnchor=node;window.selectedText=getSelection().toString();break;}})()")
    wait("document.querySelector('.reader-selection-reference')!==null")


def stage(client,js,wait,all_text=False):
    select(js,wait,all_text)
    point=js("(()=>{const r=document.querySelector('.reader-selection-reference').getBoundingClientRect();return{x:r.x+r.width/2,y:r.y+r.height/2}})()")
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(point,id=1)])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
    wait("document.querySelector('.reader-reference-card')!==null")


def draft(js,text):
    js("(()=>{const field=document.querySelector('#terminal-text');field.value="+json.dumps(text)+";field.dispatchEvent(new Event('input',{bubbles:true}));})()")


def capture(client,name):
    directory=os.environ.get('MOBILE_REFERENCE_CAPTURE_DIR')
    if directory:
        path=Path(directory);path.mkdir(parents=True,exist_ok=True)
        (path/(name+'.png')).write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))


@pytest.mark.parametrize('theme',['dark','light'])
def test_selected_reference_sends_once(phone,theme):
    client,js,wait,state=setup(phone)
    if theme=='light':
        js((Path(__file__).resolve().parents[1]/'dashboard/theme_core.js').read_text())
        js("document.documentElement.dataset.colorTheme='light';Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables).forEach(([k,v])=>document.documentElement.style.setProperty(k,v))")
    select(js,wait)
    assert js("document.querySelector('.reader-selection-reference').getBoundingClientRect().top>=getSelection().getRangeAt(0).getBoundingClientRect().bottom")
    capture(client,theme+'-selection')
    js("document.querySelector('.reader-selection-reference').click()")
    wait("document.querySelector('.reader-reference-card')!==null")
    assert js("document.querySelector('.reader-reference-card').offsetHeight<=48")
    js("document.querySelector('.reader-reference-summary').click()")
    wait("document.querySelector('.reader-reference-quote').offsetHeight>0")
    js("document.querySelector('.reader-reference-summary').click()")
    wait("!document.querySelector('.reader-reference-body').open && document.querySelector('.reader-reference-card').offsetHeight<=48")
    assert js("document.querySelector('.reader-reference-quote').textContent")==PASSAGE
    draft(js,'Keep the role visible in Focus.')
    capture(client,theme+'-reference')
    js("const send=document.querySelector('#terminal-review');send.click();send.click()")
    wait("document.querySelector('.reader-receipt.accepted')!==null")
    expected='Reference: SampleAgent · assistant · '+STAMP+' | Recorded message: reference | Quote: '+json.dumps(PASSAGE)+' | Reply: Keep the role visible in Focus.'
    assert state['draft']==expected and js("!document.querySelector('.terminal-exact')")
    assert not any(c in expected for c in '\r\n')
    assert [body['text'] for op,body in state['calls'] if op=='prepare']==[expected]
    capture(client,theme+'-sent')
    assert sum(op=='commit' for op,_ in state['calls'])==1
    assert js("document.querySelector('.reader-reference-card')===null")
    state['events'].append(dict(id='recorded',kind='text',role='user',text=expected,ts=STAMP))
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.conversation-pending')===null")
    wait("document.querySelector('[data-id=recorded] .conversation-reply-reference')!==null")
    assert js("document.querySelector('[data-id=recorded] .conversation-reply-reference-quote').textContent")==PASSAGE
    assert js("document.querySelector('[data-id=recorded] .conversation-text').textContent")=='Keep the role visible in Focus.'


def test_referenced_send_with_no_receipt_stops_waiting_without_resending(phone):
    client,js,wait,state=setup(phone)
    stage(client,js,wait)
    draft(js,'Keep the role visible in Focus.')
    client.call('Fetch.enable',patterns=[dict(urlPattern='*/view/terminal/commit',requestStage='Response')])
    try:
        js("document.querySelector('#terminal-review').click()")
        wait("Boolean(document.querySelector('.reader-receipt.sending'))")
        wait("Boolean(document.querySelector('.reader-receipt.unknown'))", timeout=10)
        assert js("document.querySelector('.reader-receipt.unknown strong').textContent")=='Delivery unknown'
        assert not js("Boolean(document.querySelector('.reader-receipt.sending,.conversation-pending[data-state=sending]'))")
        assert sum(op=='commit' for op,_ in state['calls'])==1
    finally:
        client.call('Fetch.disable')


def test_reference_preview_exception_restores_the_unsent_draft(phone):
    client,js,wait,state=setup(phone)
    stage(client,js,wait)
    draft(js,'Keep the role visible in Focus.')
    js("""OrreryMobileConversation.beginPending=()=>{throw Error('fixture preview error');};
       document.querySelector('#terminal-review').click();""")
    wait("Boolean(document.querySelector('.reader-receipt.refused'))")
    assert js("document.querySelector('#terminal-text').value")=='Keep the role visible in Focus.'
    assert js("document.querySelector('.reader-reference-quote').textContent")==PASSAGE
    assert not any(op=='commit' for op,_ in state['calls'])


def test_remove_reference_keeps_the_reply(phone):
    client,js,wait,_=setup(phone)
    stage(client,js,wait)
    draft(js,'Keep this reply unchanged.')
    js("document.querySelector('.reader-reference-remove').click()")
    assert js("document.querySelector('.reader-reference-card')===null")
    assert js("document.querySelector('#terminal-text').value")=='Keep this reply unchanged.'


def test_reference_tap_keeps_the_composer_focused_at_the_end(phone):
    client,js,wait,_=setup(phone)
    text='This is the current draft'
    draft(js,text)
    js("document.querySelector('#terminal-text').setSelectionRange(3,3)")
    stage(client,js,wait)
    assert js("document.activeElement===document.querySelector('#terminal-text')"), js("document.activeElement.outerHTML.slice(0,160)")
    assert js("getSelection().isCollapsed&&document.activeElement.selectionStart===document.activeElement.value.length")
    capture(client,'mobile-caret')
    client.call('Input.insertText', text='!')
    assert js("document.querySelector('#terminal-text').value")==text+'!'


def test_reference_and_reply_share_the_byte_limit(phone):
    client,js,wait,state=setup(phone)
    stage(client,js,wait)
    draft(js,'x')
    overhead=int(js("document.querySelector('.reader-input-count').textContent.split(' / ')[0]"))-1
    draft(js,'x'*(4096-overhead))
    assert js("!document.querySelector('#terminal-review').disabled")
    draft(js,'x'*(4097-overhead))
    assert js("document.querySelector('#terminal-review').disabled")
    assert '4096 bytes' in js("document.querySelector('.terminal-input-error').textContent")
    js("document.querySelector('#terminal-review').click()")
    assert not any(op=='prepare' for op,_ in state['calls'])


def test_multiline_selection_survives_unchanged_in_the_one_line_payload(phone):
    client,js,wait,state=setup(phone,'First "quoted" line.\n\nSecond | Reply: quoted line.')
    stage(client,js,wait,True)
    selected = js("selectedText")
    assert '\n' in selected and 'Second | Reply: quoted line.' in selected
    assert js("document.querySelector('.reader-reference-quote').textContent")==selected
    draft(js,'Check both lines.')
    js("document.querySelector('#terminal-review').click()")
    wait("document.querySelector('.reader-receipt.accepted')!==null")
    sent=[body['text'] for op,body in state['calls'] if op=='prepare'][-1]
    encoded = sent.split(' | Quote: ', 1)[1]
    quoted, end = json.JSONDecoder().raw_decode(encoded)
    assert quoted == selected and encoded[end:] == ' | Reply: Check both lines.'
    assert '\n' not in sent and '\r' not in sent


def test_long_quote_is_retained_and_blocked_without_truncation(phone):
    text='long quote '*600
    client,js,wait,state=setup(phone,text)
    stage(client,js,wait,True)
    draft(js,'Check this quote.')
    assert js("document.querySelector('.reader-reference-quote').textContent")==js('selectedText')
    assert js("document.querySelector('#terminal-review').disabled")
    assert '4096 bytes' in js("document.querySelector('.terminal-input-error').textContent")
    capture(client,'long-quote-limit')
    assert not any(op=='prepare' for op,_ in state['calls'])


@pytest.mark.parametrize('when',['editing','preparing'])
def test_history_reset_blocks_reference_and_keeps_draft(phone,when):
    client,js,wait,state=setup(phone)
    stage(client,js,wait);draft(js,'/keep this draft.')
    if when=='preparing':
        js("const original=fetch;window.fetch=async(...a)=>{let r=await original(...a);if(a[0].endsWith('/prepare'))await new Promise(ok=>window.release=ok);return r}")
        js("document.querySelector('#terminal-review').click()")
        wait("!!window.release")
    state['error']='history_changed'
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('.terminal-input-error')?.textContent.includes('changed')")
    if when=='preparing':js('release()')
    assert js("document.querySelector('#terminal-review').disabled")
    assert not any(op=='commit' for op,_ in state['calls'])
    js("document.querySelector('.reader-reference-remove').click()")
    assert js("document.querySelector('#terminal-text').value")=='/keep this draft.'


@pytest.mark.parametrize('agent',['same','another'])
def test_only_another_agent_blocks_the_reference(phone,agent):
    client,js,wait,state=setup(phone)
    stage(client,js,wait);draft(js,'Check this part.')
    state['targets']=[dict(choice='fixture-choice',name='SampleAgent',pane_label='Window 0 · pane 0',revision='new-revision',
                           **({} if agent=='same' else dict(mail_instance_id='b'*32,mail_agent_id=8)))]
    js("document.dispatchEvent(new Event('visibilitychange'))")
    if agent=='same':
        state['calls'].clear()
        deadline=time.monotonic()+15
        while sum(op=='preview' for op,_ in state['calls'])<2:
            assert time.monotonic()<deadline,'the resized pane is no longer read'
            time.sleep(.05)
        wait("document.querySelector('#terminal-review')?.disabled===false")
        js("document.querySelector('#terminal-review').click()")
        wait("!!document.querySelector('.reader-receipt.accepted')")
        assert [body['revision'] for op,body in state['calls'] if op=='prepare']==['new-revision']
        assert 'Check this part.' in state['draft'] and state['draft']!='Check this part.'
        return
    wait("document.querySelector('.terminal-message')?.textContent.includes('Pane changed')")
    assert js("document.querySelector('#terminal-review').disabled&&document.querySelector('.reader-reference-card')!==null")
    assert not any(op in {'prepare','commit'} for op,_ in state['calls'])


def test_agent_change_clears_the_previous_reference(phone):
    client,js,wait,state=setup(phone)
    stage(client,js,wait);draft(js,'Stay with the original agent.')
    js("OrreryMobileTerminal.open('OtherAgent')")
    wait("document.querySelector('.reader-name')?.textContent==='OtherAgent'||document.querySelector('.reader-bar')?.textContent.includes('OtherAgent')")
    assert js("document.querySelector('.reader-reference-card')===null")
    assert not any(op=='commit' for op,_ in state['calls'])


def test_selection_survives_poll_and_prevents_tab_swipe(phone):
    client,js,wait,state=setup(phone)
    select(js,wait)
    js("window.selectedButton=document.querySelector('.reader-selection-reference')")
    state['events'].append(dict(id='new',kind='text',role='assistant',text='A new update.',ts=STAMP))
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('[data-id=new]')!==null")
    assert js("getSelection().anchorNode===selectedAnchor&&getSelection().toString()===selectedText")
    assert js("document.querySelector('.reader-selection-reference')===selectedButton")
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(x=300,y=450,id=1)])
    client.call('Input.dispatchTouchEvent',type='touchMove',touchPoints=[dict(x=90,y=450,id=1)])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
    assert js("document.querySelector('.reader-bar [data-tab=conversation]').getAttribute('aria-pressed')")=='true'


def test_scrolled_selection_stays_with_its_message(phone):
    text='\n\n'.join(['Earlier paragraph '+str(i)+'. Read the saved layout.' for i in range(15)]+[PASSAGE]+['Later paragraph '+str(i)+'. More discussion follows.' for i in range(15)])
    client,js,wait,_=setup(phone,text)
    select(js,wait)
    assert js("document.querySelector('.conversation-list').scrollTop>100")
    capture(client,'scrolled-selection')
    js("document.querySelector('.reader-selection-reference').click()")
    assert js("document.querySelector('.reader-reference-quote').textContent")==PASSAGE


def test_selection_across_messages_is_not_a_reference(phone):
    _,js,_,_=setup(phone)
    js("(()=>{const first=document.querySelector('[data-id=reference] .conversation-text'),last=document.querySelector('[data-id=after] .conversation-text'),range=document.createRange();range.setStart(first,0);range.setEnd(last,last.childNodes.length);getSelection().removeAllRanges();getSelection().addRange(range);document.dispatchEvent(new Event('selectionchange'));})()")
    assert js("document.querySelector('.reader-selection-reference')===null")


@pytest.mark.parametrize('provider',['claude','codex','hermes'])
@pytest.mark.parametrize('outside',['','\n\n'])
def test_native_wrapper_projection_only_changes_claude_user_text(provider,outside):
    text='Reference: agent\nRecorded message: quote\n> Keep it\n\nCheck again.'
    wrapped=outside+'<pasted_content id="0c0d">\n'+text+'\n</pasted_content id="0c0d">'
    events,_,_,_=project_page(dict(ok=True,provider=provider,events=[dict(id='1',kind='text',role='user',text=wrapped)]))
    assert events[0]['text']==(text if provider=='claude' else wrapped)


@pytest.mark.parametrize('text',[
    'plain\n\ntext',
    '<pasted_content id="x">\nbody\n</pasted_content id="y">',
    'prefix <pasted_content id="x">\nbody\n</pasted_content id="x">',
    '<pasted_content id="x">\nbody\n</pasted_content id="x"> suffix',
    '<pasted_content id="x">a</pasted_content id="x"><pasted_content id="x">b</pasted_content id="x">',
    '<pasted_content id="x"><pasted_content id="y">body</pasted_content id="y"></pasted_content id="x">',
])
def test_mixed_or_inconsistent_paste_wrappers_stay_literal(text):
    events,_,_,_=project_page(dict(ok=True,provider='claude',events=[dict(id='1',kind='text',role='user',text=text)]))
    assert events[0]['text']==text


def test_unwrapped_mobile_record_settles_local_receipt(phone):
    _,js,wait,state=setup(phone)
    text='Reference: sample\nRecorded message: quote\n> Keep this\n\nCheck again.'
    js('OrreryMobileConversation.addPending('+json.dumps(text)+')')
    wrapped='\n\n<pasted_content id="0c0d">\n'+text+'\n</pasted_content id="0c0d">'
    state['events']=project_page(dict(ok=True,provider='claude',events=[dict(id='wrapped',kind='text',role='user',text=wrapped,ts=STAMP)]))[0]
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelector('[data-id=wrapped]')!==null&&document.querySelector('.conversation-pending')===null")
    assert '<pasted_content' not in js("document.querySelector('.conversation-list').textContent")
