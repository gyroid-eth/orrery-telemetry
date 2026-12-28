"""A loaded document belongs to the current conversation, even between polls."""
import base64
import io
import os
from pathlib import Path
import pytest
from test_mobile_pdf_viewer_browser import _make_state, _new_page, make_text_pdf, serve_pdf_reader, wait_until


@pytest.fixture(scope='module')
def browser():
    pw = pytest.importorskip('playwright.sync_api')
    with pw.sync_playwright() as p:
        if not os.getenv('ORRERY_CDP_URL'):
            pytest.skip('Needs a disposable ORRERY_CDP_URL')
        yield p.chromium.connect_over_cdp(os.environ['ORRERY_CDP_URL'])


@pytest.fixture
def reader(browser, request):
    case = getattr(request.node, 'callspec', None)
    kind = case.params.get('kind') if case else None
    label = {'image':'chart.png','video':'clip.webm','text':'draft.md'}.get(kind,'report.pdf')
    state = _make_state(make_text_pdf(24), label=label)
    if request.node.name.startswith('test_denied_other_file'):
        state['events_by_agent']['SampleAgent'][0]['files'].append(dict(label='other.md',kind='file',ref='c'*32))
    state['events_by_agent']['SampleAgent'].append(dict(
        id='q', kind='text', role='user', text='Review', ts='2026-01-01T08:45:01Z'))
    with serve_pdf_reader(state) as url:
        context, page, errors, _ = _new_page(browser, url)
        try:
            page.set_default_timeout(4500)
            page.evaluate("""()=>{
              window.mode='ok';window.calls=0;
              const fetch0=window.fetch.bind(window);
              window.fetch=async(url,opts)=>{
                const p=new URL(url,location.href).pathname;
                if(p==='/view/conversation/document-media'&&window.denyMedia)
                  return new Response('',{status:denyMedia});
                if(p==='/view/conversation/preview'){
                  if(window.denyPreview)return new Response('',{status:denyPreview});
                  if(mode==='down')throw TypeError('offline');
                  if(mode==='slow'||mode==='background')await new Promise(r=>setTimeout(r,450));
                  if(mode==='history_unavailable')return Response.json({ok:false,error:mode},{status:503});
                }
                if(p==='/view/conversation'){
                  calls++;
                  if(mode==='401'||mode==='403')return new Response('',{status:Number(mode)});
                  if(mode==='slow')await new Promise(r=>setTimeout(r,500));
                  if(mode==='down')throw TypeError('offline');
                  if(!['ok','slow'].includes(mode))return Response.json({ok:false,error:mode},{status:503});
                }
                return fetch0(url,opts);
              };
              window.visibility=hidden=>{
                Object.defineProperty(document,'hidden',{value:hidden,configurable:true});
                document.dispatchEvent(new Event('visibilitychange'));
              };
              OrreryMobileTerminal.open('SampleAgent')
            }""")
            page.locator('.conversation-chip').first.wait_for()
            yield page,state
            assert not errors, errors
        finally:
            context.close()


def open_pdf(page):
    page.locator('.conversation-chip').first.click()
    page.locator('.pdf-viewer[data-state=ready]').wait_for(timeout=12000)
    page.locator('.pdf-page.is-rendered[data-page="1"] canvas').wait_for()


def read_page(page, number):
    target=page.locator(f'.pdf-page[data-page="{number}"]')
    target.evaluate("""p=>{
      const s=p.closest('.pdf-viewer-scroll');
      s.scrollTop+=p.getBoundingClientRect().top-s.getBoundingClientRect().top;
    }""")
    page.locator(f'.pdf-page.is-rendered[data-page="{number}"] canvas').wait_for()
    assert target.evaluate("""p=>{
      const a=p.getBoundingClientRect(),b=p.closest('.pdf-viewer-scroll').getBoundingClientRect();
      return a.top<b.bottom&&a.bottom>b.top;
    }""")


def poll(page, mode):
    page.evaluate("""value=>{
      mode=value;window.start=calls;
      if(value==='background'){mode='ok';visibility(true);visibility(false)}
      else OrreryMobileConversation.refresh()
    }""",mode)
    wait_until(page,'calls>start')
    page.wait_for_timeout(650 if mode=='slow' else 150)


@pytest.mark.parametrize('mode',['down','slow','history_unavailable','peer_relay_unavailable','agent_unavailable','background','history_changed','history_unconfirmed','unknown','invalid_agent','history_unreadable'])
def test_poll(reader,mode):
    page,_=reader
    open_pdf(page)
    page.evaluate("window.before=document.querySelector('.pdf-viewer')")
    poll(page,mode)
    assert page.evaluate('before.isConnected') == (mode not in ('history_changed','history_unconfirmed','unknown','invalid_agent','history_unreadable'))


@pytest.mark.parametrize('mode',['history_changed','history_unconfirmed'])
def test_model_switch(reader,mode):
    page,_=reader
    open_pdf(page)
    page.evaluate("window.before=document.querySelector('.pdf-viewer');OrreryMobileTerminal.switchingModel=()=>true")
    poll(page,mode)
    assert page.evaluate('before.isConnected')
    page.evaluate('OrreryMobileTerminal.switchingModel=()=>false')
    poll(page,'ok')
    assert page.evaluate('before.isConnected')


@pytest.mark.parametrize('status',[401,403])
def test_denied_other_file(reader,status):
    page,_=reader
    open_pdf(page)
    page.locator('.conversation-preview-close').click()
    page.evaluate('status=>window.denyPreview=status',status)
    page.locator('.conversation-chip').nth(1).click()
    page.locator('.conversation-preview').wait_for(state='detached')
    page.evaluate('window.denyPreview=null')
    page.context.set_offline(True)
    page.locator('.conversation-chip').first.click()
    wait_until(page,"!document.querySelector('.conversation-preview-status').textContent.includes('Loading')")
    assert not page.locator('.pdf-viewer').count()


@pytest.mark.parametrize('kind',['text'])
def test_denied_refresh(reader,kind):
    page,state=reader
    state['previews']['b'*32].update(kind=kind,text='# Original')
    page.locator('.conversation-chip').first.click()
    page.locator('.conversation-preview-markdown').wait_for()
    page.evaluate("window.denyPreview=403;visibility(true);visibility(false)")
    page.locator('.conversation-preview').wait_for(state='detached')


def test_denied_pdf_head(reader):
    page,_=reader
    page.route('**/read_aloud.js',lambda route:route.fulfill(content_type='text/javascript',
        body='export async function play({signal,getViewer}){await (await getViewer(null,signal)).same()}'))
    open_pdf(page)
    page.evaluate('window.denyMedia=403')
    page.locator('.read-document').click()
    page.locator('.conversation-preview').wait_for(state='detached')


@pytest.mark.parametrize('gap',['none','agent_unavailable','switch'])
def test_owner_changes_under_same_name(reader,gap):
    page,_=reader
    page.evaluate("""()=>{window.owner=1;
      OrreryMobileIdentity.forName=()=>({mail_instance_id:'b'.repeat(32),mail_agent_id:owner});
    }""")
    open_pdf(page)
    if gap=='switch':
        page.evaluate("OrreryMobileTerminal.switchingModel=()=>true")
        poll(page,'history_changed')
    elif gap=='agent_unavailable':
        poll(page,gap)
    assert page.locator('.pdf-viewer').is_visible()
    page.evaluate('owner=2;OrreryMobileTerminal.refreshAgent()')
    assert not page.locator('.conversation-preview').count()
    page.context.set_offline(True)
    page.locator('.conversation-chip').first.click()
    wait_until(page,"!document.querySelector('.conversation-preview-status').textContent.includes('Loading')")
    assert not page.locator('.pdf-viewer').count()


@pytest.mark.parametrize('mode',['401','403','history_changed','remote_history_disabled','not_found'])
def test_revocation_discards_last_file(reader,mode):
    page,_=reader
    open_pdf(page)
    poll(page,mode)
    assert not page.locator('.conversation-preview').count()
    poll(page,'ok')
    page.context.set_offline(True)
    page.locator('.conversation-chip').first.click()
    wait_until(page,"!document.querySelector('.conversation-preview-status').textContent.includes('Loading')")
    assert not page.locator('.pdf-viewer').count()


@pytest.mark.parametrize('mode',['down','slow','history_unavailable','background'])
@pytest.mark.parametrize('phase',['before','reading','drag'])
def test_phases(reader,mode,phase):
    page,state=reader
    if phase=='before':
        page.evaluate('value=>mode=value',mode)
        page.locator('.conversation-chip').first.click()
        if mode=='background':
            page.evaluate("visibility(true);mode='ok';visibility(false)")
        if mode in ('down','history_unavailable'):
            wait_until(page,"!document.querySelector('.conversation-preview-status').textContent.includes('Loading')")
            assert not page.locator('.pdf-viewer').count()
            return
        page.locator('.pdf-viewer[data-state=ready]').wait_for()
        return
    open_pdf(page)
    if phase=='reading':
        read_page(page,16)
    else:
        page.locator('.pdf-viewer-frame').click()
        box=page.locator('.doc-region-layer').first.bounding_box()
        page.mouse.move(box['x']+40,box['y']+40)
        page.mouse.down()
        page.mouse.move(box['x']+155,box['y']+110,steps=4)
        assert page.locator('.doc-comment-box.is-draft').count()
    page.evaluate("""()=>{
      window.paper=document.querySelector('.pdf-viewer-scroll');window.y=paper.scrollTop;
    }""")
    poll(page,mode)
    assert page.evaluate("paper.isConnected&&Math.abs(paper.scrollTop-y)<8")
    if phase=='drag':
        page.mouse.up()
        page.locator('.doc-comment-input').fill('Review this')
        assert page.locator('.doc-comment-input').input_value()=='Review this'
        page.locator('.doc-comment-act.is-primary').click()
        page.locator('.doc-comment-box:not(.is-draft)').first.wait_for()


@pytest.fixture
def html_reader(browser,request):
    from mobile_reader_browser import serve_reader
    from dashboard.mobile_relay import HTML_HOST, HTML_HOST_CSP
    if not os.getenv('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    bridge=Path(os.environ['ORRERY_DEMO_BRIDGE_ROOT'])
    with serve_reader() as (url,state):
        identity=dict(mail_instance_id='12345678-1234-1234-1234-123456789abc',mail_agent_id=42)
        state.update(live_identity=identity,reader_peer='beta',file_preview=dict(
            ok=True,kind='html',document_path='/papers/paper.html',
            text='<section><h1>Overview</h1><button onclick="this.textContent=2">1</button></section>'))
        state['events'][0].update(kind='tool',text='mcp__orrery_mail__show_files',shown=True,
            files=[dict(label='paper.html',kind='file',ref='b'*32,format='html')])
        context,page,errors,_=_new_page(browser,url,dpr=getattr(request,'param',2))
        try:
            context.new_cdp_session(page).send('Emulation.setDeviceMetricsOverride',dict(
                mobile=True,width=390,height=844,deviceScaleFactor=getattr(request,'param',2)))
            page.set_default_timeout(5000)
            page.route('**/view/conversation/html.js',lambda r:r.fulfill(
                content_type='text/javascript',path=bridge/'conversation_html.js'))
            page.route('**/view/conversation/html-host',lambda r:r.fulfill(
                content_type='text/html',body=HTML_HOST,headers={'Content-Security-Policy':HTML_HOST_CSP}))
            page.evaluate("id=>OrreryMobileTerminal.open('SampleAgent',id)",identity)
            page.locator('.conversation-chip').first.wait_for()
            yield page,state
            assert not errors,errors
        finally:
            context.close()


@pytest.mark.parametrize('html_reader',[1,2],indirect=True)
def test_browser_document(html_reader):
    page,state=html_reader
    state['file_preview']['text']='''<section id="first"><h1>Start</h1>
        <button style="width:90%;height:40vh" onclick="advance()">1</button></section>
        <section id="second" hidden><h1>Overview</h1></section>
        <script>function advance(){first.hidden=true;second.hidden=false}
        document.addEventListener('keydown',e=>{if(e.key==='ArrowRight')advance()})</script>'''
    page.locator('.conversation-chip').first.click()
    document=page.frame_locator('.conversation-preview-body iframe').frame_locator('iframe').frame_locator('iframe')
    button=document.locator('button')
    button.wait_for()
    assert button.evaluate("()=>typeof RTCPeerConnection==='undefined' && origin==='null'")
    edit=page.get_by_role('button',name='Add notes')
    edit.wait_for()
    page.wait_for_function("!document.querySelector('.conversation-preview-frame').disabled")
    page.context.set_offline(True)
    host=page.locator('.conversation-preview-body iframe').bounding_box()
    button.tap()
    document.get_by_text('Overview').wait_for()
    edit.tap()
    document.locator('[data-reader-ink]').first.wait_for()
    page.touchscreen.tap(host['x']+host['width']/3,host['y']+host['height']*.54)
    page.locator('.doc-comment-input').fill('Review this slide')
    page.locator('.doc-comment-act.is-primary').click()
    assert document.get_by_text('Overview').is_visible()
    page.context.set_offline(False)
    page.locator('.conversation-preview-close').click()
    page.locator('.pin-number').first.click()
    page.locator('.doc-comment-input').wait_for()
    assert page.locator('.doc-comment-input').input_value()=='Review this slide'
    document.get_by_text('Overview').wait_for()
    page.locator('.conversation-preview-close').click()
    page.locator('#terminal-review').click()
    page.locator('.reader-receipt.accepted').wait_for()
    assert sum(op=='commit' for op,_ in state['calls'])==1
    for part in ('/papers/paper.html','Slide 2','Overview','Point ','Review this slide'):
        assert part in state['draft']


def test_browser_document_legacy_local(html_reader):
    page,state=html_reader
    state['file_preview']=dict(ok=False,error='html_update_required')
    page.locator('.conversation-chip').first.click()
    page.get_by_text('Update cockpit',exact=False).wait_for()
    link=page.get_by_role('link',name='Open in browser')
    assert link.get_attribute('href')=='/view/conversation/html?name=SampleAgent&ref='+'b'*32
    assert link.get_attribute('rel')=='noopener noreferrer'


def test_browser_document_legacy_peer(html_reader):
    page,state=html_reader
    page.evaluate("""()=>{
      const parent=document.querySelector('#conversation').parentNode;
      parent.append(OrreryMobileConversation.mount('SampleAgent',
        {relayPrefix:'/view/peer-relay/beta',baseName:'SampleAgent'}));
    }""")
    calls=[]
    def legacy(route):
        calls.append(route.request.url)
        if route.request.url.endswith('&html=1'):
            route.fulfill(status=400,json=dict(ok=False,error='invalid_preview_query'))
        else:
            route.fulfill(json=dict(ok=True,kind='text',text='<b>Old slide</b>'))
    page.route('**/view/peer-relay/beta/view/conversation/preview?*',legacy)
    page.locator('.conversation-chip').first.click()
    page.get_by_text('<b>Old slide</b>',exact=True).wait_for()
    page.get_by_text('Update ORRERY',exact=False).wait_for()
    assert len(calls)==2 and calls[0]==calls[1]+'&html=1'
    assert not page.locator('.conversation-preview a').count()


def test_browser_document_peer(html_reader):
    page,state=html_reader
    page.evaluate("""()=>{
      const parent=document.querySelector('#conversation').parentNode;
      parent.append(OrreryMobileConversation.mount('SampleAgent',
        {relayPrefix:'/view/peer-relay/beta',baseName:'SampleAgent'}));
    }""")
    page.locator('.conversation-chip').first.click()
    document=page.frame_locator('.conversation-preview-body iframe').frame_locator('iframe').frame_locator('iframe')
    document.get_by_text('Overview').wait_for()
    assert any(path.startswith('/view/peer-relay/beta/view/conversation/preview?') and '&html=1' in path
               for path in state['get_calls'])


@pytest.mark.parametrize('html_reader',[1],indirect=True)
def test_browser_document_selection(html_reader):
    page,_=html_reader
    page.locator('.conversation-chip').first.click()
    doc=page.frame_locator('.conversation-preview-body iframe').frame_locator('iframe').frame_locator('iframe')
    page.get_by_role('button',name='Add notes').click()
    doc.locator('h1[data-reader-ink]').dblclick(position={'x':35,'y':15})
    page.locator('.doc-comment-input').wait_for()
    assert page.locator('.doc-comment-pop-title').inner_text()=='Overview'


@pytest.mark.parametrize('html_reader,gesture',[(1,'tap'),(1,'hold'),(1,'scroll'),(2,'wide')],indirect=['html_reader'])
def test_browser_document_touch_text(html_reader,gesture):
    page,state=html_reader
    style='font:140px monospace;white-space:nowrap;margin:0' if gesture=='wide' else ''
    state['file_preview']['text']=f'<section style="height:220vh;padding-top:30vh"><p style="{style}">Slide details</p></section>'
    page.locator('.conversation-chip').first.click()
    doc=page.frame_locator('.conversation-preview-body iframe').frame_locator('iframe').frame_locator('iframe')
    page.get_by_role('button',name='Add notes').tap()
    paragraph=doc.locator('p[data-reader-ink]')
    paragraph.wait_for()
    box=paragraph.bounding_box()
    if gesture=='wide':
        assert paragraph.evaluate('p=>p.scrollWidth>innerWidth')
    cdp=page.context.new_cdp_session(page)
    def touch(kind,dy=0):
        points=[] if kind=='End' else [dict(x=box['x']+25,y=box['y']+box['height']/2-dy)]
        cdp.send('Input.dispatchTouchEvent',dict(type='touch'+kind,touchPoints=points))
    touch('Start')
    if gesture=='hold':
        page.wait_for_timeout(800)
        # Desktop CDP does not supply Android's native selection handles.
        paragraph.evaluate("p=>getSelection().setBaseAndExtent(p.firstChild,0,p.firstChild,5)")
        page.locator('.doc-comment-trigger').wait_for()
    if gesture=='scroll':
        for dy in (12,36,60,84):
            touch('Move',dy)
    touch('End')
    if gesture=='scroll':
        page.wait_for_timeout(250)
        assert paragraph.evaluate('()=>scrollY')>0
        assert not page.locator('.doc-comment-input').is_visible()
    elif gesture=='hold':
        pencil=page.get_by_role('button',name='Add comment on selection')
        pencil.wait_for(timeout=1800)
        assert not page.locator('.doc-comment-input').is_visible()
        assert paragraph.evaluate("()=>getSelection().toString().trim()")=='Slide'
        pencil.tap()
        page.locator('.doc-comment-input').wait_for()
        assert page.locator('.doc-comment-pop-title').inner_text()=='Slide'
    else:
        page.locator('.doc-comment-input').wait_for(timeout=1800)
        assert page.locator('.doc-comment-pop-title').inner_text()=='Slide details'


@pytest.mark.parametrize('html_reader',[1],indirect=True)
def test_browser_document_adjust_selection(html_reader):
    page,state=html_reader
    page.set_viewport_size(dict(width=374,height=665))
    state['file_preview']['text']="""<style>body{font:20px/1.6 sans-serif;margin:24px}</style>
        <section><h1>River map</h1><p style="margin-top:60vh">Follow the river past the <b>old bridge</b>. Turn left at the gate.</p></section>"""
    page.locator('.conversation-chip').first.tap()
    doc=page.frame_locator('.conversation-preview-body iframe').frame_locator('iframe').frame_locator('iframe')
    page.get_by_role('button',name='Add notes').tap()
    p=doc.locator('p[data-reader-ink]')
    box=p.bounding_box()
    cdp=page.context.new_cdp_session(page)
    cdp.send('Input.dispatchTouchEvent',dict(type='touchStart',touchPoints=[dict(x=box['x']+122,y=box['y']+16)]))
    p.evaluate('e=>getSelection().setBaseAndExtent(e.firstChild,11,e.firstChild,16)')
    pencil=page.get_by_role('button',name='Add comment on selection')
    pencil.wait_for()
    cdp.send('Input.dispatchTouchEvent',dict(type='touchEnd',touchPoints=[]))
    p.evaluate('e=>getSelection().extend(e.lastChild,6)')
    assert not page.locator('.doc-comment-input').is_visible()
    pencil.tap()
    title=page.locator('.doc-comment-pop-title')
    title.wait_for()
    assert title.inner_text()=='river past the old bridge. Turn'
    rect=p.evaluate('()=>getSelection().getRangeAt(0).getBoundingClientRect().bottom')
    frame=page.locator('.conversation-preview-body iframe').bounding_box()
    assert frame['y']+rect<page.locator('.doc-comment-popover').bounding_box()['y']
    page.locator('.doc-comment-input').fill('Review the turn')
    page.locator('.doc-comment-act.is-primary').tap()
    page.locator('.doc-comment-badge').tap()
    assert 'river past the old bridge. Turn' in page.locator('.doc-comment-sheet').inner_text()


def select_area(tool):
    tool.click()
    # Let the new drawing layer paint before CDP picks a frame for touchStart.
    tool.page.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))')
    assert tool.get_attribute('aria-pressed')=='true'


@pytest.mark.parametrize('html_reader',[1],indirect=True)
def test_browser_document_box(html_reader):
    page,state=html_reader
    state['file_preview']['text']='''<style>body{margin:0;font:18px system-ui;color:#203856;background:#fffdfa}
        section{padding:24px;height:110vh}h1{font-size:26px;margin:0 0 12px}
        svg{display:block;background:#eef6fa;border-radius:12px}</style>
        <section><h1>River flow</h1><svg id="delta" width="260" height="110">
        <path d="M0 95 Q100 90 130 63 T260 24" stroke="#228083" fill="none" stroke-width="5"/>
        <text x="24" y="34">Spring</text></svg></section>
        <section hidden><h1>Wind map</h1><canvas id="gust" width="260" height="110"></canvas></section>
        <script>
        const c=gust.getContext('2d');c.fillStyle='#ecf6fa';c.fillRect(0,0,260,110);
        c.lineWidth=3;c.lineCap='round';
        for(let i=0;i<5;i++){
          c.strokeStyle=['#1a657e','#218d91','#20adab','#edac4d','#ef804b'][i];
          const y=i*14+25;c.beginPath();c.moveTo(12,y);
          c.bezierCurveTo(118,y+48,130,y-47,247,y);c.stroke();
        }
        function next(){document.querySelector('section').hidden=true;
        document.querySelectorAll('section')[1].hidden=false}
        document.onclick=next;document.onkeydown=e=>{if(e.key==='ArrowRight')next()}</script>'''
    page.locator('.conversation-chip').first.tap()
    doc=page.frame_locator('.conversation-preview-body iframe').frame_locator('iframe').frame_locator('iframe')
    pencil=page.get_by_role('button',name='Add notes')
    tool=page.get_by_role('button',name='Select area')
    cdp=page.context.new_cdp_session(page)

    def save(comment):
        page.locator('.doc-comment-input').fill(comment)
        page.get_by_role('button',name='Add',exact=True).click()
        page.locator('.doc-comment-input').wait_for(state='hidden')

    def area(target,comment):
        pencil.click()
        # The fixture deliberately serves no optional pen script.
        if target=='#delta':
            page.locator('.conversation-preview .reader-toast').wait_for()
            assert page.locator('.conversation-preview-status').inner_text()==''
        select_area(tool)
        r=doc.locator(target).bounding_box()
        for event,x,y in [('Start',3,3),('Move',120,60),('Move',240,100),('End',0,0)]:
            points=[] if event=='End' else [dict(x=r['x']+x,y=r['y']+y)]
            cdp.send('Input.dispatchTouchEvent',dict(type='touch'+event,touchPoints=points))
        save(comment)
        assert tool.get_attribute('aria-pressed')=='false'
    area('#delta','Label the curve')
    shell=page.frame_locator('.conversation-preview-body iframe').frame_locator('iframe')
    mark=shell.locator('body > div')
    mark.wait_for()
    cdp.send('Emulation.setDeviceMetricsOverride',dict(mobile=True,width=700,height=390,deviceScaleFactor=1))
    mark.wait_for(state='detached')
    cdp.send('Emulation.setDeviceMetricsOverride',dict(mobile=True,width=390,height=844,deviceScaleFactor=1))
    pencil.click()
    doc.locator('#delta').tap()
    doc.locator('#gust').wait_for()
    area('#gust','Draw the wind')
    rect=doc.get_by_text('Wind map').bounding_box()
    page.touchscreen.tap(rect['x']+25,rect['y']+15)
    save('Shorten the heading')
    mark.wait_for(state='detached')
    page.touchscreen.tap(rect['x']+55,rect['y']+125)
    save('Move this point')
    page.locator('.doc-comment-badge').click()
    page.get_by_role('button',name='Return to draft').click()
    page.locator('#terminal-review').click()
    page.locator('.reader-receipt.accepted').wait_for()
    assert sum(op=='commit' for op,_ in state['calls'])==1
    for part in ['Slide 1','River flow','Spring','svg#delta','Slide 2','canvas#gust','Wind map','Point ',
                 'Label the curve','Draw the wind','Shorten the heading','Move this point']:
        assert part in state['draft']
    assert state['draft'].count('Box left ')==2 and state['draft'].count('%, top ')==2


@pytest.mark.parametrize('html_reader,case',[(1,c) for c in
    ('busy','paragraph','outside','scroll','slide','heading','demo','point')],indirect=['html_reader'])
def test_browser_document_box_target(html_reader,case):
    from test_mobile_demo_sync import ON
    page,state=html_reader
    if case in ('demo','point'):
        state['demo']=dict(ON,words=['Orchid'])
        page.evaluate('OrreryMobileDemo.refresh()')
        page.wait_for_function("document.documentElement.dataset.demo==='on'")
    state['file_preview']['text']='''<style>*{margin:0}body{height:200vh}p{font:14px/18px monospace}</style>
        <section><h1>Orchid report</h1><canvas id="Orchid" width="180" height="64"></canvas>
        <p>Opening '''+'alpha '*98+'''Final line</p></section>
        <section hidden>Other slide</section><svg id="extra" width="200" height="60"></svg>'''
    page.locator('.conversation-chip').first.click()
    doc=page.frame_locator('.conversation-preview-body iframe').frame_locator('iframe').frame_locator('iframe')
    page.get_by_role('button',name='Add notes').click()
    doc.locator('h1[data-reader-ink]').wait_for()
    tool=page.get_by_role('button',name='Select area')
    title=page.locator('.doc-comment-pop-title')
    cdp=page.context.new_cdp_session(page)
    target=doc.locator({'paragraph':'p','outside':'svg'}.get(case,'canvas'))
    if case=='outside':
        # The full-width conversation list overflows its wrapper by 16px.
        # Even programmatic scrolling must not move the frame under the gutter.
        outer=page.locator('.terminal-scroll.conversation-mode')
        assert outer.evaluate('e=>{e.scrollLeft=16;return e.scrollLeft}')==0
    r=target.bounding_box()
    def touch(event,x,y):
        points=[] if event=='End' else [dict(x=r['x']+x,y=r['y']+r['height']-y)]
        cdp.send('Input.dispatchTouchEvent',dict(type='touch'+event,touchPoints=points))
    if case=='point':
        page.touchscreen.tap(r['x']+12,r['y']+10)
    else:
        select_area(tool)
        touch('Start',4,16 if case=='paragraph' else 48)
        touch('Move',min(r['width']-4,320),2)
        if case=='scroll':
            target.evaluate('()=>scrollBy(0,60)')
            target.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))')
        if case=='slide':
            target.evaluate('()=>document.querySelectorAll("section").forEach(s=>s.hidden=!s.hidden)')
        if case=='heading':
            target.evaluate('()=>document.querySelector("h1").textContent="Other report"')
        touch('End',0,0)
    if case in ('scroll','slide','heading'):
        page.get_by_text('View changed. Select the area again.').wait_for()
        assert tool.get_attribute('aria-pressed')=='false'
        assert not title.is_visible()
        return
    title.wait_for()
    if case=='busy':
        page.locator('.doc-comment-input').fill('First note')
        tool.click()
        assert tool.get_attribute('aria-pressed')=='false'
        assert page.locator('.doc-comment-input').input_value()=='First note'
        return
    if case=='paragraph':
        assert 'Final line' in title.inner_text() and 'Opening' not in title.inner_text()
        return
    assert 'Orchid' not in title.inner_text()
    page.locator('.doc-comment-input').fill('Check')
    page.get_by_role('button',name='Add',exact=True).click()
    page.locator('.conversation-preview-close').click()
    page.locator('#terminal-review').click()
    page.locator('.reader-receipt.accepted').wait_for()
    if case=='outside':
        assert 'svg#extra' in state['draft'] and 'Slide 1' not in state['draft'] and 'Orchid' not in state['draft']
    else:
        assert 'Orchid report' in state['draft']
        assert ('Point ' if case=='point' else 'canvas#Orchid') in state['draft']


@pytest.mark.parametrize('html_reader',[1],indirect=True)
@pytest.mark.parametrize('gesture',['range','tap'])
def test_browser_document_demo_quote(html_reader,gesture):
    from test_mobile_demo_sync import ON
    page,state=html_reader
    state['demo']=ON
    page.evaluate('OrreryMobileDemo.refresh()')
    page.wait_for_function("document.documentElement.dataset.demo==='on'")
    state['file_preview']['text']='<section><h1>Survey</h1><p>Orchid   report <b>and Orchid</b> results here</p></section>'
    page.locator('.conversation-chip').first.tap()
    doc=page.frame_locator('.conversation-preview-body iframe').frame_locator('iframe').frame_locator('iframe')
    page.get_by_role('button',name='Add notes').tap()
    p=doc.locator('p[data-reader-ink]')
    assert 'Orchid' not in p.inner_text()
    box=p.bounding_box()
    cdp=page.context.new_cdp_session(page)
    cdp.send('Input.dispatchTouchEvent',dict(type='touchStart',touchPoints=[dict(x=box['x']+12,y=box['y']+8)]))
    pencil=page.get_by_role('button',name='Add comment on selection')
    if gesture=='range':
        p.evaluate("p=>getSelection().setBaseAndExtent(p.firstChild,0,p.lastChild,8)")
        pencil.wait_for()
    cdp.send('Input.dispatchTouchEvent',dict(type='touchEnd',touchPoints=[]))
    if gesture=='range':
        pencil.tap()
    title=page.locator('.doc-comment-pop-title')
    title.wait_for()
    assert 'Orchid' not in title.inner_text() and 'report' in title.inner_text()
    page.locator('.doc-comment-input').fill('Check')
    page.locator('.doc-comment-act.is-primary').tap()
    page.locator('.conversation-preview-close').tap()
    page.locator('#terminal-review').tap()
    page.locator('.reader-receipt.accepted').wait_for()
    quote='Orchid report and Orchid results' if gesture=='range' else 'Orchid report'
    assert quote in state['draft'] and 'results here' not in state['draft']


def test_browser_document_demo_and_isolation(html_reader):
    from test_mobile_demo_sync import ON
    page,state=html_reader
    state['demo']=dict(ON,words=['Overview'])
    page.evaluate('OrreryMobileDemo.refresh()')
    page.wait_for_function("document.documentElement.dataset.demo==='on'")
    state['file_preview']['text']+='<img src="p/chart.png"><script>fetch("https://example.invalid/blocked").catch(()=>{})</script>'
    blocked=[]
    page.route('https://example.invalid/**',lambda r:(blocked.append(r.request.url),r.abort()))
    page.route('**/view/conversation/preview?*image='+b'p/chart.png'.hex(),lambda r:r.fulfill(json=dict(
        ok=True,png='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg==')))
    page.locator('.conversation-chip').first.click()
    doc=page.frame_locator('.conversation-preview-body iframe').frame_locator('iframe').frame_locator('iframe')
    doc.locator('img[src^="data:"]').wait_for()
    assert doc.locator('img').evaluate("e=>e.naturalWidth===1")
    assert 'Overview' not in doc.locator('h1').inner_text()
    assert doc.locator('h1').evaluate("""()=>{
      try{return !parent.document}catch(e){return e.name==='SecurityError'}
    }""")
    page.get_by_role('button',name='Add notes').click()
    tool=page.get_by_role('button',name='Select area')
    select_area(tool)
    host=page.locator('.conversation-preview-body iframe').bounding_box()
    cdp=page.context.new_cdp_session(page)
    for event,x,y in [('Start',120,70),('Move',4,5),('End',0,0)]:
        points=[] if not x else [dict(x=host['x']+x,y=host['y']+y)]
        cdp.send('Input.dispatchTouchEvent',dict(type='touch'+event,touchPoints=points))
    page.locator('.doc-comment-input').wait_for()
    title=page.locator('.doc-comment-pop-title').inner_text()
    assert title.startswith('Box left ') and '%, top ' in title and 'Overview' not in title
    assert not blocked


def test_offline_redraw(reader):
    page,state=reader
    open_pdf(page)
    page.context.set_offline(True)
    read_page(page,24)
    page.get_by_label('Zoom in',exact=True).click()
    page.locator('.pdf-viewer-scroll').evaluate('s=>s.scrollTop=0')
    wait_until(page,"document.querySelector('.pdf-page[data-page=\"1\"] canvas')?.width>0")
    assert sum(p.endswith('/document-media') for p in state['requests'])==1
    page.locator('.conversation-preview-close').click()
    open_pdf(page)
    assert sum(p.endswith('/document-media') for p in state['requests'])==1


def test_comment_focus_survives_rebuild(reader):
    page,_=reader
    open_pdf(page)
    page.locator('.pdf-viewer-frame').click()
    box=page.locator('.doc-region-layer').first.bounding_box()
    page.mouse.move(box['x']+40,box['y']+40)
    page.mouse.down()
    page.mouse.move(box['x']+155,box['y']+110,steps=4)
    page.mouse.up()
    field=page.locator('.doc-comment-input')
    field.fill('Draft')
    field.evaluate("n=>{window.lost=0;n.onblur=()=>lost++}")
    poll(page,'background')
    assert page.evaluate('lost')==0
    assert field.evaluate('n=>document.activeElement===n')


def test_background_offline(reader):
    page,_=reader
    open_pdf(page)
    read_page(page,16)
    page.context.set_offline(True)
    page.evaluate("""()=>{
      window.paper=document.querySelector('.pdf-viewer-scroll');window.y=paper.scrollTop;
      visibility(true)
    }""")
    page.wait_for_timeout(12000)
    page.evaluate('visibility(false)')
    page.wait_for_timeout(500)
    assert page.evaluate("""()=>{
      const c=document.querySelector('.pdf-page[data-page="16"] canvas');
      return paper.isConnected&&Math.abs(paper.scrollTop-y)<8&&c?.width>0&&
        c.getContext('2d').getImageData(10,10,1,1).data[0]>200
    }""")
    page.get_by_label('Zoom in',exact=True).click()
    page.locator('.pdf-page[data-page="16"] canvas').wait_for()


@pytest.mark.parametrize('scenario',['rotation','keyboard'])
def test_resize_during_first_render(reader,scenario):
    page,_=reader
    # Hold worker replies only after PDF.js has started painting. Let the
    # actual viewport resize and the viewer's debounce finish before delivery.
    page.evaluate("""()=>{
      window.pending=[];window.hold=true;
      window.Worker=class extends Worker{
        constructor(...args){
          super(...args);
          this.addEventListener('message',e=>{
            if(!hold||!document.querySelector('.pdf-page'))return;
            e.stopImmediatePropagation();
            pending.push(()=>this.dispatchEvent(new MessageEvent('message',{data:e.data})));
          });
        }
      }
    }""")
    page.locator('.conversation-chip').first.click()
    wait_until(page,'pending.length>0')
    paper=page.locator('.pdf-page[data-page="1"]')
    before=paper.evaluate('p=>p.style.width')
    if scenario=='rotation':
        page.set_viewport_size({'width':844,'height':390})
    else:
        page.locator('.pdf-viewer-frame').click()
        box=page.locator('.doc-region-layer').first.bounding_box()
        page.mouse.move(box['x']+40,box['y']+40)
        page.mouse.down()
        page.mouse.move(box['x']+155,box['y']+110,steps=4)
        page.mouse.up()
        page.locator('.doc-comment-input').fill('Keep this note')
        page.set_viewport_size({'width':350,'height':480})
    wait_until(page,f"document.querySelector('.pdf-page').style.width!=='{before}'")
    page.evaluate('hold=false;pending.splice(0).forEach(deliver=>deliver())')
    canvas=paper.locator('canvas')
    canvas.wait_for()
    assert canvas.evaluate("c=>c.clientWidth===parseInt(c.closest('.pdf-page').style.width)")
    if scenario=='keyboard':
        assert page.locator('.doc-comment-input').input_value()=='Keep this note'


@pytest.mark.parametrize('kind',['image','video','text'])
def test_cached_media(reader,kind):
    page,state=reader
    card=state['previews']['b'*32]
    if kind=='image':
        from PIL import Image
        out=io.BytesIO()
        Image.new('RGB',(320,200),'green').save(out,'PNG')
        card.update(kind=kind,mime='image/png',width=320,height=200,data=base64.b64encode(out.getvalue()).decode())
        ready="document.querySelector('.conversation-preview-body img')?.naturalWidth===320"
    elif kind=='video':
        encoded=page.evaluate("""async()=>{
          const c=document.createElement('canvas'),ctx=c.getContext('2d'),chunks=[];
          const stream=c.captureStream(10),rec=new MediaRecorder(stream,{mimeType:'video/webm'});
          rec.ondataavailable=e=>chunks.push(e.data);
          const done=new Promise(resolve=>rec.onstop=resolve);
          rec.start();
          for(let i=0;i<8;i++){
            ctx.fillStyle=i%2?'green':'blue';ctx.fillRect(0,0,c.width,c.height);
            await new Promise(resolve=>setTimeout(resolve,110));
          }
          rec.stop();await done;stream.getTracks().forEach(t=>t.stop());
          return btoa(String.fromCharCode(...new Uint8Array(await new Blob(chunks).arrayBuffer())))
        }""")
        card.update(kind=kind,mime='video/webm')
        state['media']['a'*32].update(data=base64.b64decode(encoded),mime='video/webm')
        ready="document.querySelector('.conversation-preview-body video')?.readyState>=2"
    else:
        card.update(kind=kind,label='draft.md',text='# Original',mime='text/markdown')
        ready="document.querySelector('.conversation-preview-markdown')?.textContent.includes('Original')"
    chip=page.locator('.conversation-chip').first
    chip.click()
    if kind=='video':
        page.locator('.conversation-preview-body video').evaluate('v=>v.play()')
    wait_until(page,ready)
    page.context.set_offline(True)
    page.evaluate("visibility(true)")
    if kind=='video':
        page.wait_for_timeout(12000)
    page.evaluate("visibility(false)")
    page.wait_for_timeout(250)
    wait_until(page,ready)
    if kind=='video':
        assert page.evaluate("""()=>{
          const video=document.querySelector('.conversation-preview-body video');
          const ctx=document.createElement('canvas').getContext('2d');
          ctx.drawImage(video,0,0);
          return ctx.getImageData(5,5,1,1).data.slice(0,3).some(x=>x>100);
        }""")
    page.locator('.conversation-preview-close').click()
    chip.click()
    wait_until(page,ready)
    if kind=='text':
        page.locator('.conversation-preview-close').click()
        page.context.set_offline(False)
        card.update(text='# Updated')
        chip.click()
        wait_until(page,ready.replace('Original','Updated'))
