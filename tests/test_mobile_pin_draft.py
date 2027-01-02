"""Phone draft persistence and delivery across independent browser windows."""
import base64
import json
import os
import pytest

from mobile_reader_browser import ROOT, cdp_reader, phone, serve_reader
from test_mobile_show_files_browser import shown


def test_legacy_notes_do_not_replace_a_quote(phone):
    _, js, wait, state = phone
    wait("!!document.querySelector('#terminal-text:enabled')")
    assert js("""OrreryMobileTerminal.reference({agent:'SampleAgent', text:'Keep this quote',
        role:'assistant', eventId:'result', isCurrent:()=>true})""")
    assert not js("""OrreryMobileTerminal.sendDocNotes([{id:'one',text:'Check this'}],
        {agent:'SampleAgent',path:'/work/test.md',storageKey:'legacy',isCurrent:()=>true})""")
    assert js("document.querySelector('.reader-reference-summary').textContent") == 'Keep this quote'
    assert not any(op in ('prepare','commit') for op,_ in state['calls'])


@pytest.mark.parametrize("case", ["accepted", "changed", "expired", "offline", "revision", "agent", "intent", "epoch", "missing", "pending", "refused"])
def test_reopen_checks_only_the_unchanged_pending_draft(phone, case):
    _, js, wait, state = phone
    identity = dict(mail_instance_id='d'*32, mail_agent_id=42)
    state.update(live_identity=identity, receipt_state=case if case in ('pending', 'refused') else 'accepted')
    pending = dict(epoch='fixture-epoch', intent='fixture-intent', revision='fixture-revision')
    if case in ('revision', 'intent', 'epoch'):
        pending[case] = 'other'
    if case == 'agent':
        state['prepared_target'] = dict(name='Other', revision='fixture-revision')
    draft = dict(version='saved', notes=[dict(id='one', path='/work/chart.md', text='Chart', comment='Check units')])
    if case != 'missing':
        draft['pending'] = pending
    js("""OrreryMobileTerminal.close();
       window.savedKey='orrery.mobile.pins.v1:'+'d'.repeat(32)+':42';
       localStorage[savedKey]=JSON.stringify("""+json.dumps(draft)+""");
       const normalFetch=window.fetch;window.lookups=0;
       window.fetch=async(url,...args)=>{
         if(!String(url).endsWith('/terminal/status'))return normalFetch(url,...args);
         lookups++;await new Promise(resolve=>window.releaseLookup=resolve);
         if('"""+case+"""'==='offline')throw Error('offline');
         if('"""+case+"""'==='expired')return Response.json({error:'input_intent_unavailable'},{status:404});
         return normalFetch(url,...args);
       };
       OrreryMobileTerminal.open('SampleAgent',"""+json.dumps(identity)+")")
    wait("!!document.querySelector('.pin-card')&&!!document.querySelector('#terminal-text:enabled')")
    if case in ('epoch', 'missing'):
        assert js("lookups===0&&!!localStorage[savedKey]")
        return
    wait("lookups===1")
    assert js("!document.querySelector('#terminal-review:enabled')&&!!document.querySelector('.pin-check')")
    js("OrreryMobileConversation.refreshPins()")
    if case == 'changed':
        js("""const api=OrreryMobileDocComments,latest=api.readDraft(savedKey);
            latest.notes[0].comment='New text';api.writeDraft(savedKey,latest)""")
    js("releaseLookup()")
    if case == 'accepted':
        wait("!localStorage[savedKey]&&!document.querySelector('.pin-card')")
    else:
        js("new Promise(r=>setTimeout(r,250))")
        assert js("JSON.parse(localStorage[savedKey]).notes[0].comment") == ('New text' if case=='changed' else 'Check units')
    assert js("lookups") == 1
    assert not any(op == 'commit' for op, _ in state['calls'])


def test_pin_card_survives_new_window():
    cdp = os.getenv('ORRERY_CDP_URL')
    if not cdp:
        pytest.skip('ORRERY_CDP_URL required')
    with serve_reader() as (origin, state):
        shown(state)
        state['events'][-1]['id'] = 'question'
        state['events'][1]['files'][0]['image_origin'] = 'f'*64
        state.update(images=True, files=True, crop=dict(ok=True, kind='image-crop', image_version='a'*64,
                     data=state['file_preview']['data'], pixels=[10, 15, 60, 80], orig_width=640, orig_height=320))
        state['file_preview'].update(image_version='a'*64, orig_width=640, orig_height=320, document_path='/work/chart.png')
        identity = dict(mail_instance_id='12345678-1234-1234-1234-123456789abc', mail_agent_id=42)

        def open_agent(agent_id):
            state['live_identity'] = dict(identity, mail_agent_id=agent_id)
            js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+
               json.dumps(dict(identity, mail_agent_id=agent_id))+")")
            wait("document.querySelector('#terminal-image-add')?.disabled===false")
            wait("document.querySelector('.conversation-thumbnail-image')?.naturalWidth>0")

        def tap(selector):
            query = 'document.querySelector('+json.dumps(selector)+')'
            wait("!!"+query)
            js("new Promise(resolve=>{let n=20;function frame(){if(--n)requestAnimationFrame(frame);else resolve(true)}requestAnimationFrame(frame)})")
            point = js("""(()=>{const el="""+query+""";el.scrollIntoView({block:'nearest'});
              const r=el.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
              return {x,y,hit:el.contains(document.elementFromPoint(x,y))}})()""")
            assert point.pop('hit'), (selector, point)
            client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
            client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
            js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true))))")
            if not js("touches.slice(-4).some(t=>t.startsWith('click'))"):
                client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
                client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])

        def type_in(selector, text):
            tap(selector)
            js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true))))")
            assert js('document.activeElement===document.querySelector('+json.dumps(selector)+')'), js('[document.activeElement.className,window.touches.slice(-6)]')
            wait('document.activeElement===document.querySelector('+json.dumps(selector)+')')
            client.call('Input.insertText', text=text)

        def draw(i, comment):
            wait("!!document.querySelector('.doc-region-layer.is-active')")
            x, y, width, height = js("""(()=>{const r=document.querySelector('.doc-region-layer').getBoundingClientRect();
                return [r.x,r.y,r.width,r.height]})()""")
            start = dict(x=x+width*(.12+.265*(i%3)), y=y+height*(.25+.42*(i//3)))
            end = dict(x=start['x']+width*.13, y=start['y']+height*.25)
            client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[start])
            client.call('Input.dispatchTouchEvent', type='touchMove', touchPoints=[end])
            client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
            wait("document.querySelectorAll('.doc-comment-tag').length==="+str(i+1))
            wait("document.activeElement?.classList.contains('doc-comment-input')")
            client.call('Input.insertText', text=comment)

        for window in range(3):
            for client, js, wait, _ in cdp_reader(cdp, origin, (390, 844), state):
                client.call('Emulation.setTouchEmulationEnabled', enabled=True)
                js("window.touches=[];for(const t of ['click','pointerdown','pointerup','focusin'])document.addEventListener(t,e=>touches.push(t+' '+e.target.className),true)")
                if window == 2:
                    open_agent(42)
                    wait("!!document.querySelector('.pin-check')")
                    assert not js("!!document.querySelector('.pin-send')")
                    state['receipt_state'] = 'accepted'
                    tap('.pin-check')
                    wait("!document.querySelector('.pin-card')")
                    assert len([op for op, _ in state['calls'] if op == 'commit']) == 1
                    continue
                if window == 0:
                    open_agent(42)
                    tap('.conversation-thumbnail')
                    tap('.conversation-preview-frame')
                    draw(0, '左の棒を太く')
                    draw(1, '目盛りを大きく')
                    tap('.conversation-preview-close')
                    wait("document.querySelectorAll('.pin-line').length===2")
                    wait("document.querySelector('.pin-preview img')?.naturalWidth>0")
                    assert not js("!!document.querySelector('.pin-overall')")
                    js("""Object.defineProperty(document,'hidden',{configurable:true,value:true});
                       document.dispatchEvent(new Event('visibilitychange'));delete document.hidden;
                       document.dispatchEvent(new Event('visibilitychange'))""")
                    tap('.pin-head [aria-label="Collapse draft"]')
                    type_in('#terminal-text', '/compact')
                    tap('#terminal-review')
                    wait("!!document.querySelector('.reader-receipt.accepted')")
                    assert state['draft'] == '/compact'
                    assert js("!!document.querySelector('.pin-card')")
                    state['calls'].clear()
                    continue
                assert not js("Object.keys(sessionStorage).some(k=>k.includes('pins.')||k.includes('doc-notes.'))")
                open_agent(43)
                assert not js("!!document.querySelector('.pin-card')")
                open_agent(42)
                wait("!!document.querySelector('.pin-card.is-folded') && !document.querySelector('#terminal-review')?.dataset.pins")
                assert js("document.querySelector('.pin-text').value") == '左の棒を太く'
                wait("document.querySelector('.pin-body').hidden")
                wait("document.querySelector('.pin-mini img')?.naturalWidth>0")
                tap('.pin-head [aria-label="Expand draft"]')
                wait("document.querySelector('#terminal-review')?.dataset.pins==='2'")
                js("document.documentElement.dataset.demo='on'")
                assert js("getComputedStyle(document.querySelector('.pin-preview img')).opacity==='1'")
                assert js("getComputedStyle(document.querySelector('.pin-text')).color!=='rgba(0, 0, 0, 0)'")
                js("delete document.documentElement.dataset.demo")
                saved = state['file_preview']
                state['file_preview'] = dict(ok=True,kind='text',text='## Findings\n\nCompare the samples.',
                                             document_path='/work/notes.md',label='notes.md')
                js("document.querySelector('.conversation-list').scrollTop=0")
                tap('.conversation-chip')
                wait("!!document.querySelector('.conversation-preview-markdown p')")
                js("getSelection().selectAllChildren(document.querySelector('.conversation-preview-markdown p'))")
                wait("document.querySelector('.doc-comment-trigger')?.hidden===false")
                tap('.doc-comment-trigger')
                wait("document.activeElement?.classList.contains('doc-comment-input')")
                client.call('Input.insertText', text='対象期間を追記')
                state['file_preview']=saved
                tap('.conversation-preview-close')
                wait("document.querySelectorAll('.pin-group').length===2")
                wait("document.querySelector('.pin-preview img')?.naturalWidth>0")
                tap('.pin-line .pin-text')
                wait("document.querySelector('.pin-remove').offsetWidth>0")
                tap('.pin-number')
                wait("document.querySelector('.doc-comment-input')?.value==='左の棒を太く'")
                tap('.conversation-preview-frame')
                for i, comment in enumerate(['青を濃く','単位を明記','凡例を追加'], 2):
                    draw(i, comment)
                tap('.conversation-preview-close')
                wait("document.querySelectorAll('.pin-line').length===6")
                wait("document.querySelector('.pin-preview img')?.naturalWidth>0")
                metrics = js("""(()=>{
                    const field=document.querySelector('.pin-text'),old=field.value;
                    const row=document.querySelector('[data-id=question]'),list=document.querySelector('.conversation-list');
                    let reads=0,writes=0;
                    const proto=Storage.prototype,get=proto.getItem,set=proto.setItem;
                    proto.getItem=function(k){reads++;return get.call(this,k)};
                    proto.setItem=function(k,v){writes++;return set.call(this,k,v)};
                    for(let i=0;i<100;i++){field.value=i===99?old:old+i;field.dispatchEvent(new Event('input'));}
                    reads=writes=0;
                    for(let i=0;i<100;i++)list.dispatchEvent(new Event('scroll'));
                    proto.getItem=get;proto.setItem=set;
                    return {scrollReads:reads,scrollWrites:writes,rowKept:row===document.querySelector('[data-id=question]')};
                })()""")
                assert metrics['rowKept'] and metrics['scrollReads']==metrics['scrollWrites']==0
                js((ROOT/'dashboard/theme_core.js').read_text())
                js((ROOT/'dashboard/theme_controller.js').read_text())
                js("AgentStackColorTheme.apply({preference:'light',resolved:'light'})")
                type_in('#terminal-text', ' 比較の条件がひと目で分かるように、見出しに対象期間を加えてください。'*4)
                state['native_queue'] = True
                js("OrreryMobileAgent.forName=()=>({running:true,state:'work',harness:'codex'})")
                good = state['crop']
                state.update(crop=dict(ok=False,error='preview_changed'), crop_status=400)
                tap('#terminal-review')
                wait("document.querySelector('.pin-card .doc-comment-status').textContent.includes('Image changed')")
                assert not any(op=='prepare' for op, _ in state['calls'])
                state.update(crop=good,crop_status=200,crops=[])
                # The original phone references no longer exist. Re-read the same delivery.
                state['events'][1]['files'][0]['ref'] = 'e'*32
                js("""window.originalFetch=window.fetch; window.refreshes=0;
                   window.fetch=async(url,opts)=>{
                     if(String(url).includes('/conversation?name='))refreshes++;
                     if(String(url).endsWith('/image-region')&&JSON.parse(opts.body).ref==='b'.repeat(32))
                       return Response.json({code:'reference_expired'},{status:410});
                     return originalFetch(url,opts);
                   }""")
                state['commit_state'] = 'unknown'
                tap('#terminal-review')
                wait("!!document.querySelector('.reader-receipt.unknown')")
                assert not any(op == 'queue' for op, _ in state['calls'])
                assert state['draft'].startswith('Overall: ')
                assert 'Note 6:' in state['draft'] and '比較の条件' in state['draft']
                assert len(state['crops']) == 5 and '/work/notes.md' in state['draft']
                assert all(p['ref']=='e'*32 and p['image_version']=='a'*64 for p in state['crops'])
                wait("!!document.querySelector('.pin-check')")
                assert not js("document.querySelector('.pin-card').textContent.includes('比較の条件')")
                assert js("document.querySelectorAll('.pin-body p').length===6")
                assert len([op for op, _ in state['calls'] if op == 'commit']) == 1

@pytest.mark.parametrize("case", ["unknown", "expired", "first_id", "demo", "uuid", "storage", "bundle"])
def test_draft_recovery(phone, case):
    client, js, wait, state = phone
    shown(state)
    state['events'][-1]['id'] = 'question'
    identity = dict(mail_instance_id='12345678-1234-1234-1234-123456789abc', mail_agent_id=42)
    state.update(images=True, files=True, live_identity=identity)
    state['file_preview'].update(image_version='a'*64, document_path='/work/chart.png')
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+json.dumps(identity)+")")
    wait("document.querySelector('#terminal-image-add')?.disabled===false")
    wait("document.querySelector('.conversation-thumbnail-image')?.naturalWidth>0")
    js("window.key=OrreryMobileTerminal.pinKey()")
    if case == 'first_id':
        js("""window.originalKey=OrreryMobileTerminal.pinKey;
            OrreryMobileTerminal.pinKey=()=>'';OrreryMobileConversation.syncPinOwner();
            document.querySelector('.conversation-thumbnail').click()""")
        wait("!!document.querySelector('.doc-comment-badge')")
        js("OrreryMobileTerminal.pinKey=originalKey;OrreryMobileConversation.syncPinOwner()")
        assert js("!!document.querySelector('.doc-comment-badge')")
        return
    if case == 'uuid':
        assert js("key.endsWith('12345678123412341234123456789abc:42')")
        js("""localStorage.setItem('orrery.mobile.pins.v1:12345678-1234-1234-1234-123456789abc:42',
            JSON.stringify({summary:'Legacy',notes:[]}));
            OrreryMobileConversation.refreshPins()""")
        wait("document.querySelector('#terminal-text')?.value==='Legacy'")
        return
    draft = dict(version='v1', summary='Overall text', notes=[dict(
        path='/work/chart.png', storagePath='/work/chart.png', id='one', kind='area',
        imageVersion='a'*64, box=[100,100,6000,8000], comment='Fix chart', text='Image area',
        source=dict(label='chart.png', ref='b'*32))])
    if case == 'bundle':
        draft.update(summary='比較'*1000)
        draft['notes']=[dict(id='one',path='/work/test.md',text='Chart')]
    if case == 'unknown':
        draft['pending'] = dict(epoch='old', intent='old-intent')
    if case == 'expired':
        state.update(path_previews={'/work/chart.png':state['file_preview']},
                     file_preview=dict(ok=False,error='preview_expired'))
    js("localStorage.setItem(key,JSON.stringify("+json.dumps(draft)+"));OrreryMobileConversation.refreshPins(true)")
    wait("!!document.querySelector('.pin-card')")
    if case == 'unknown':
        assert js("document.querySelector('.pin-card').textContent.includes('Fix chart')")
        js("window.confirm=()=>true;document.querySelector('.pin-restore').click()")
        wait("document.querySelector('#terminal-text')?.value==='Overall text'")
        assert not any(op=='commit' for op,_ in state['calls'])
    elif case == 'expired':
        # A legacy pin cannot prove that the current path is the same delivery.
        js("document.querySelector('.pin-number').click()")
        wait("document.querySelector('.conversation-preview-status')?.textContent.includes('expired')")
        assert not state.get('path_calls')
        assert js("JSON.parse(localStorage[key]).notes[0].comment") == 'Fix chart'
    elif case == 'bundle':
        client.call('Emulation.setTouchEmulationEnabled',enabled=True)
        touch_button(client,js,wait,'#terminal-review')
        wait("!!document.querySelector('.reader-receipt.accepted')")
        assert state['draft'] == "Document notes: [file: '/workspace/.orrery-input-files/" + 'b'*32 + ".txt']"
        uploaded, = [body['file'] for op,body in state['calls'] if op=='file' and body.get('file')]
        assert base64.b64decode(uploaded['data']).decode().startswith('Overall: "' + draft['summary'] + '" | Note 1:')
    elif case == 'demo':
        js("document.documentElement.dataset.demo='on'")
        assert js("getComputedStyle(document.querySelector('.pin-text')).color!=='rgba(0, 0, 0, 0)'")
        if os.getenv('ORRERY_DEMO_BRIDGE_ROOT'):
            from test_mobile_demo_sync import ON
            state['demo'] = dict(ON, words=['chart'])
            js('OrreryMobileDemo.refresh()')
            wait("document.querySelector('.pin-text').__demoOverlay?.textContent.trim()==='Fix *****'")
            assert js("getComputedStyle(document.querySelector('.pin-text').__demoOverlay).color!=='rgba(0, 0, 0, 0)'")
            assert js("document.querySelector('.pin-text').value==='Fix chart'")
    else:
        js("""localStorage.setItem(key,JSON.stringify({...JSON.parse(localStorage[key]),version:'v2',summary:'New'}));
              dispatchEvent(new StorageEvent('storage',{key}))""")
        wait("document.querySelector('.pin-card')?.draft.version==='v2'")
        assert js("document.querySelector('#terminal-text').value")=='Overall text'
        assert js("JSON.parse(localStorage[key]).summary==='New'")


@pytest.mark.parametrize('phone', [(412, 915), (360, 780)], indirect=True)
def test_pin_sticker_controls(phone):
    client, js, wait, state = phone
    width, height = js('[innerWidth,innerHeight]')
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    identity = dict(mail_instance_id='a'*32, mail_agent_id=42)
    state.update(images=True, live_identity=identity)
    state['events'].insert(0,dict(id='earlier',role='assistant',text='Earlier messages. '*250,ts=''))
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+json.dumps(identity)+")")
    wait("document.querySelector('#terminal-image-add')?.disabled===false")
    js("""window.key=OrreryMobileTerminal.pinKey();
        window.seed=n=>{
          const notes=Array.from({length:n},(_,i)=>({id:String(i),path:'chart.md',storagePath:'chart.md',
             text:'Sample',comment:i?'Make the labels clearer':'Enlarge the title'}));
          localStorage.setItem(key,JSON.stringify({version:String(n),notes}));
          OrreryMobileConversation.refreshPins(true);
        };
        seed(2);OrreryStickers.observe({revision:1,count:1,origin_instance:'f'.repeat(32)});
        window.listEl=document.querySelector('.conversation-list');
        window.boxOf=q=>document.querySelector(q).getBoundingClientRect();
        window.collisions=()=>{
          const p=boxOf('.sticker-pill');
          return [...document.querySelectorAll('.pin-card button,.pin-card textarea')].filter(el=>{
            const r=el.getBoundingClientRect();
            return r.width&&r.height&&r.left<p.right&&p.left<r.right&&r.top<p.bottom&&p.top<r.bottom;
          }).map(el=>el.className);
        }""")
    wait("!!document.querySelector('.pin-head')&&boxOf('.sticker-pill').width>0")

    def settle():
        js("""(async()=>{await Promise.all(document.querySelector('.sticker-pill').getAnimations().map(a=>a.finished.catch(()=>{})));
             for(let i=0;i<5;i++)await new Promise(requestAnimationFrame)})()""")

    def clear():
        settle()
        assert js("collisions()") == []
        assert js("""(()=>{const el=document.querySelector('.sticker-pill [title="Open stickers"]'),
          r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))})()""")

    def tap(selector):
        settle()
        point = js("(()=>{const b=boxOf("+json.dumps(selector)+");return {x:b.x+b.width/2,y:b.y+b.height/2}})()")
        client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[point])
        client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])

    clear()
    js("""Object.defineProperty(visualViewport,'height',{value:innerHeight-320,configurable:true});
       visualViewport.dispatchEvent(new Event('resize'))""")
    clear()
    assert js("boxOf('.sticker-pill').bottom<=visualViewport.height")
    js("delete visualViewport.height;visualViewport.dispatchEvent(new Event('resize'))")
    settle()
    js('listEl.scrollTop-=130')
    clear()
    js('listEl.scrollTop=listEl.scrollHeight')
    tap('.pin-head [aria-expanded=true]')
    wait("!!document.querySelector('.pin-card.is-folded')")
    clear()
    tap('.pin-head [aria-expanded=false]')
    js('seed(25)')
    wait("document.querySelectorAll('.pin-line').length===25")
    for w,h in [(width,height-310),(height,width),(width,height)]:
        client.call('Emulation.setDeviceMetricsOverride',width=w,height=h,deviceScaleFactor=2,mobile=True)
        settle()
        js('listEl.scrollTop=listEl.scrollHeight')
        clear()
        js('listEl.scrollTop-=200')
        clear()
    js('seed(2)')
    wait("document.querySelectorAll('.pin-line').length===2")
    clear()
    if width==360:
        # Even a deliberate drop should not cover the only composer.
        for event,selector in [('touchStart','.sticker-pill'),('touchMove','#terminal-review')]:
            point = js("(()=>{const r=boxOf("+json.dumps(selector)+");return {x:r.x+r.width/2,y:r.y+r.height/2}})()")
            client.call('Input.dispatchTouchEvent',type=event,touchPoints=[point])
        client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
        clear()
        assert js("boxOf('.sticker-pill').bottom<=boxOf('.reader-composer').top")
    # Drop on the fold button. The saved position returns when the card scrolls away.
    for event,selector in [('touchStart','.sticker-pill'),('touchMove','.pin-head [aria-expanded=true]')]:
        point = js("(()=>{const r=boxOf("+json.dumps(selector)+");return {x:r.x+r.width/2,y:r.y+r.height/2}})()")
        client.call('Input.dispatchTouchEvent',type=event,touchPoints=[point])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
    clear()
    saved=js("localStorage.getItem('orrery.mobile.sticker-spot')")
    assert saved
    js('listEl.scrollTop=0')
    clear()
    assert js("boxOf('.sticker-pill').left>innerWidth/2")
    js('listEl.scrollTop=listEl.scrollHeight')
    clear()
    assert js("localStorage.getItem('orrery.mobile.sticker-spot')")==saved
    if width==412:
        js("OrreryStickers.observe({revision:2,count:0,origin_instance:'f'.repeat(32)})")
    tap('#terminal-text')
    client.call('Input.insertText',text='Check the chart for readability.')
    settle()
    tap('#terminal-review')
    wait("!!document.querySelector('.reader-receipt.accepted')")
    wait("!document.querySelector('.pin-card')")
    assert len([op for op,_ in state['calls'] if op=='commit'])==1
    settle()


def touch_button(client, js, wait, selector):
    query = 'document.querySelector('+json.dumps(selector)+')'
    wait("!!"+query+"?.offsetWidth && !"+query+".disabled")
    point = js("""(async()=>{for(let i=0;i<5;i++)await new Promise(requestAnimationFrame);
       const el="""+query+""", r=el.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
       return {x,y,hit:el.contains(document.elementFromPoint(x,y))}})()""")
    assert point.pop('hit'), (selector, point)
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[point])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])


@pytest.mark.parametrize('phone',[dict(images=True, steer=True, capture_voice=True)],indirect=True)
@pytest.mark.parametrize('case',['pins','text','photo','failure','command','approval','question','dictation',
                                 'converse','remote','legacy','terminal','sticker','unknown','early','tab','question_text','slash','remove','other_window','reopen','clear_legacy',
    *(mode+'-'+h for mode in ('queue','steer') for h in ('claude','codex','dsh','hermes','antigravity'))])
def test_one_composer(phone,case):
    from mobile_reader_browser import READY_APPROVAL
    from test_mobile_pasted_image import ROOM_SCRIPT
    from test_mobile_input_question import mixed_question
    from test_mobile_multiple_images import select
    case,_,harness=case.partition('-')
    client,js,wait,state=phone
    client.call('Emulation.setTouchEmulationEnabled',enabled=True)
    identity=dict(mail_instance_id='c'*32,mail_agent_id=42)
    state.update(live_identity=identity,native_queue=True)
    if case in ('photo', 'failure', 'unknown', 'slash', 'reopen'):
        js(ROOM_SCRIPT)
    if case=='failure':
        state['commit_state']='refused'
    if case=='unknown':state['commit_state']='unknown'
    if case=='approval':
        state['approval']=dict(READY_APPROVAL)
    if case=='question':
        state['question']=mixed_question()
    name='SampleAgent'
    if case=='remote':
        peer=dict(identity,name=name,isLocal=False,machine_slug='beta',shareable=True,presence_observed=True)
        state['reader_peer']='beta'
        state['peer_snapshot']=dict(agents=[peer],machines=[],configured=True,version=1,messages=[])
        name+='@beta'
        js("""window.remoteAgent="""+json.dumps(peer)+""";
            OrreryMobileProfile.target=()=>({agent:remoteAgent,isRemote:true,baseName:'SampleAgent',
              machine:{slug:'beta'},relayPrefix:'/view/peer-relay/beta'});
            OrreryMobileProfile.agent=()=>remoteAgent""")
    if case=='early':
        js("""const fetchNow=window.fetch.bind(window);
            window.fetch=async(url,...args)=>{
              if(!window.resumePreview && String(url).includes('/terminal/preview'))await new Promise(r=>window.resumePreview=r);
              return fetchNow(url,...args)
            }""")
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open("+json.dumps(name)+","+json.dumps(identity)+")")
    wait("!!OrreryMobileTerminal.pinKey() && !!document.querySelector('[data-id=question]')")
    draft=dict(version='old',notes=[dict(id='one',path='/work/chart.md',storagePath='/work/chart.md',
        text='Results',comment='Show units on both axes')])
    if case=='clear_legacy':
        draft.update(notes=[],summary='Earlier')
    if case in ('legacy','early'):
        draft.update(summary='Earlier',attachments=[dict(kind='file',label='notes.txt',
                    marker="[file: '/work/notes.txt']",uploaded=4102444800000)])
    def type_text(value):
        wait("document.querySelector('#terminal-text')?.disabled===false")
        js("document.querySelector('#terminal-text').focus()")
        client.call('Input.insertText',text=value)
    if case=='other_window':
        type_text('My unrelated message')
    js("window.key=OrreryMobileTerminal.pinKey();localStorage.setItem(key,JSON.stringify("+json.dumps(draft)+"));OrreryMobileConversation.refreshPins(true)")
    if case!='clear_legacy':
        wait("!!document.querySelector('.pin-card')")
    assert not js("!!document.querySelector('.pin-overall,.pin-actions,.pin-send')")
    def tap(selector):
        touch_button(client,js,wait,selector)
    if case=='clear_legacy':
        wait("document.querySelector('#terminal-text')?.value==='Earlier'")
        assert js("!document.querySelector('.pin-card') && !localStorage[key]")
        return
    if case=='early':
        wait("!!window.resumePreview")
        type_text('Hi')
        js("resumePreview()")
        wait("document.querySelector('#terminal-image-add')?.disabled===false")
        assert js("document.querySelector('#terminal-text').value==='Hi' && !document.querySelector('.reader-image')")
        assert js("JSON.parse(localStorage[key]).summary==='Earlier' && JSON.parse(localStorage[key]).attachments.length===1")
        tap('.pin-text')
        tap('.pin-remove')
        assert js("!document.querySelector('.pin-card')?.offsetHeight && !document.querySelector('#terminal-review').dataset.pins")
        assert js("JSON.parse(localStorage[key]).summary==='Earlier' && !JSON.parse(localStorage[key]).notes.length")
        js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+json.dumps(identity)+")")
        wait("document.querySelector('#terminal-text')?.value==='Earlier' && !!document.querySelector('.reader-image')")
        assert js("!localStorage[key]")
        return
    if case=='question_text':
        type_text('Important overall comment')
        js("document.activeElement.blur()")
        state['question']=mixed_question()
        wait("!!document.querySelector('.reader-question-choice')",timeout=10)
        tap('.reader-question-choice')
        wait("!!document.querySelector('.reader-receipt.accepted')")
        assert state['draft']=='Option A'
        state['question']=None
        wait("document.querySelector('#terminal-review')?.dataset.pins==='1'")
        assert js("document.querySelector('#terminal-text').value")=='Important overall comment'
        tap('#terminal-review')
        wait("!!document.querySelector('.reader-receipt.accepted')")
        assert 'Important overall comment' in state['draft'] and 'Note 1:' in state['draft']
        return
    if case=='other_window':
        js("localStorage.removeItem(key);dispatchEvent(new StorageEvent('storage',{key}))")
        wait("!document.querySelector('.pin-card')")
        assert js("document.querySelector('#terminal-text').value")=='My unrelated message'
        return
    if case=='tab':
        type_text('Check scale')
        tap('.reader-more')
        wait("!!document.querySelector('.reader-tools:popover-open')")
        tap('[aria-label=Terminal]')
        js("document.querySelector('#terminal-text').select()")
        type_text('Check scale please')
        tap('.reader-more')
        wait("!!document.querySelector('.reader-tools:popover-open')")
        tap('[aria-label=Conversation]')
        wait("!!document.querySelector('.pin-card')")
        js("OrreryMobileConversation.refreshPins(true)")
        wait("!!document.querySelector('.pin-card')")
        assert js("document.querySelector('#terminal-text').value")=='Check scale please'
        return
    if case=='remove':
        type_text('Please run tests')
        tap('.pin-text')
        tap('.pin-remove')
        assert js("!localStorage[key] && !document.querySelector('.pin-card')")
        tap('#terminal-review')
        wait("!!document.querySelector('.reader-receipt.accepted')")
        assert state['draft']=='Please run tests'
        return
    if case=='slash':
        type_text('Check the chart')
        wait("document.querySelector('#terminal-image-add')?.disabled===false")
        select(js,1)
        wait("!!document.querySelector('.reader-image-thumb')")
        js("document.querySelector('#terminal-text').select()")
        type_text('/compact')
        tap('#terminal-review')
        wait("!!document.querySelector('.reader-receipt.accepted')")
        assert js("!JSON.parse(localStorage[key]).summary && !JSON.parse(localStorage[key]).attachments?.length")
        js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+json.dumps(identity)+")")
        wait("document.querySelector('#terminal-review')?.dataset.pins==='1'")
        assert js("!document.querySelector('#terminal-text').value && !document.querySelector('.reader-image')")
        assert state['draft'].startswith('/compact [image:') and state['draft'].count('[image:')==1
        return
    if case=='sticker':
        js("""window.realFetch=window.fetch.bind(window);
        window.fetch=async(url,opts)=>{
          if(url==='/view/stickers/reply'){window.stickerReply=JSON.parse(opts.body);return Response.json({status:200})}
          if(url==='/view/stickers')return Response.json({revision:2,count:1,writable:true,origin_instance:'f'.repeat(32),
            items:[{origin_instance:'f'.repeat(32),name:'SampleAgent',revision:2,key:'a'.repeat(32),question:'Proceed?'}]});
          return realFetch(url,opts)
        };OrreryStickers.observe({revision:1,count:1,origin_instance:'f'.repeat(32)})""")
        tap('.sticker-pill [title="Open stickers"]')
        tap('.sticker-field')
        client.call('Input.insertText',text='Yes please')
        tap('.sticker-deck [title="Send reply"]')
        wait("window.stickerReply?.text==='Yes please'")
        assert js("!!localStorage[key]") and not state['draft']
        return
    if harness:
        js("OrreryMobileAgent.forName=()=>({running:true,state:'work',harness:"+json.dumps(harness)+"});OrreryMobileTerminal.refreshAgent()")
    if case=='terminal':
        js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+json.dumps(identity)+",'terminal')")
    if case=='legacy':
        wait("document.querySelector('#terminal-text')?.value==='Earlier' && !!document.querySelector('.reader-image')")
        assert js("!JSON.parse(localStorage[key]).summary && !JSON.parse(localStorage[key]).attachments")
    if case in ('command','text','photo','failure','legacy','terminal','unknown','reopen'):
        wait("document.querySelector('#terminal-text')?.disabled===false")
        tap('#terminal-text')
        if case=='legacy':js("document.activeElement.setSelectionRange(7,7)")
        client.call('Input.insertText',text='/compact' if case=='command' else 'Check the scale')
    if case in ('photo','failure','unknown','reopen'):
        wait("document.querySelector('#terminal-image-add')?.disabled===false")
        select(js,1)
        wait("!!document.querySelector('.reader-image-thumb')")
    if case=='reopen':
        js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+json.dumps(identity)+")")
        wait("document.querySelector('#terminal-review')?.dataset.pins==='1'")
        assert js("!document.querySelector('#terminal-text').value && !document.querySelector('.reader-image')")
        return
    if case in ('dictation','converse'):
        wait("window.voiceTest?.ready()")
        if case=='dictation':
            assert js("voiceTest.draft('Spoken words')")
        else:
            js("voiceTest.send('Spoken words',()=>true,'Spoken words',false,false,()=>true)")
            assert state['draft']=='Spoken words' and js('!!localStorage[key]')
            return
    if case in ('question','approval'):
        tap('.reader-question-choice')
    elif harness:
        tap('.terminal-options-toggle')
        tap('#terminal-send-menu button:nth-child(2)' if case=='steer' else '#terminal-send-menu button:first-child')
    else:
        tap('#terminal-review')
    expected={'failure':'refused','unknown':'unknown'}.get(case,'accepted')
    wait(f"!!document.querySelector('.reader-receipt.{expected}')")
    wire=state['draft']
    if case in ('approval','question','command','terminal'):
        assert 'Note 1:' not in wire and js('!!localStorage[key]')
        assert js("!!localStorage[key]")
        return
    assert wire.count('Note 1:')==1 and 'Show units on both axes' in wire
    if case in ('text','photo','failure','legacy'):
        assert wire.count('Check the scale')==1
    if case in ('photo','failure','unknown','reopen'):
        assert 'Overall attachments:' in wire and wire.count("[image: '")==1
    if case=='dictation':
        assert 'Overall: "Spoken words"' in wire
    if case=='legacy':
        assert 'Earlier' in wire and wire.count("[file: '/work/notes.txt']")==1
    assert state['prepared_mode']==({'mode':'steer'} if case=='steer' else {})
    if case=='remote':
        wait("!localStorage[key]")
        assert '/view/peer-relay/beta/view/terminal/commit' in state['post_paths']
    if case=='unknown':
        wait("!!document.querySelector('.pin-check')")
        assert js("!JSON.parse(localStorage[key]).summary && !JSON.parse(localStorage[key]).attachments")
        state['receipt_state']='refused'
        tap('.pin-check')
        wait("document.querySelector('#terminal-text')?.value==='Check the scale'")
        wait("!!document.querySelector('.reader-image-thumb')")
        assert js("!JSON.parse(localStorage[key]).summary && !JSON.parse(localStorage[key]).pending")
    elif case=='failure':
        wait("document.querySelector('#terminal-text')?.value==='Check the scale'")
        assert js("!!document.querySelector('.pin-card') && !!document.querySelector('.reader-image-thumb')")
    else:
        wait("!localStorage[key]")
    queued = case == 'queue' and harness in ('codex','dsh','antigravity')
    assert sum(op=='commit' for op,_ in state['calls']) == int(not queued)
    assert sum(op=='queue' and body['action']=='queue' for op,body in state['calls']) == int(queued)


@pytest.mark.parametrize('phone', [(412,915),(360,780)], indirect=True)
def test_folded_pins_leave_stop_and_plain_send_available(phone):
    from test_mobile_multiple_images import select
    from test_mobile_pasted_image import ROOM_SCRIPT
    client, js, wait, state = phone
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    identity = dict(mail_instance_id='c'*32, mail_agent_id=42)
    state.update(live_identity=identity, images=True)
    js(ROOM_SCRIPT)
    def reopen():
        js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+json.dumps(identity)+")")
        wait("document.querySelector('#terminal-image-add')?.disabled===false")
    def tap(selector):
        touch_button(client,js,wait,selector)
    reopen()
    js("""window.key=OrreryMobileTerminal.pinKey();
        localStorage.setItem(key,JSON.stringify({version:'1',notes:[{id:'a',path:'chart.md',
          storagePath:'chart.md',text:'Results',comment:'Show units'}]}));
        OrreryMobileConversation.refreshPins(true)""")
    wait("document.querySelector('#terminal-review')?.dataset.pins==='1'")
    tap('.pin-head [aria-expanded=true]')
    wait("!!document.querySelector('.pin-card.is-folded')")
    wait("!document.querySelector('#terminal-stop').hidden")
    assert js("document.querySelector('.pin-head').innerText.includes('Not attached')")
    assert js("!document.querySelector('#terminal-review').dataset.pins")
    tap('#terminal-stop')
    wait("document.querySelector('.terminal-message')?.textContent==='Interrupted'")
    assert [p['revision'] for op,p in state['calls'] if op=='interrupt']==['fixture-revision']
    assert js("JSON.parse(localStorage[key]).notes.length===1")
    tap('.pin-head [aria-expanded=false]')
    wait("document.querySelector('#terminal-review')?.dataset.pins==='1'")
    tap('#terminal-text')
    client.call('Input.insertText',text='Separate message')
    select(js,1)
    wait("!!document.querySelector('.reader-image-thumb')")
    js("document.querySelector('.pin-head').scrollIntoView({block:'center'})")
    tap('.pin-head [aria-expanded=true]')
    wait("!!document.querySelector('.pin-card.is-folded')")
    assert js("document.querySelector('#terminal-text').value==='Separate message' && !!document.querySelector('.reader-image-thumb')")
    assert js("!JSON.parse(localStorage[key]).summary && !JSON.parse(localStorage[key]).attachments?.length")
    tap('#terminal-review')
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert 'Separate message' in state['draft'] and state['draft'].count('[image:')==1
    assert 'Note 1:' not in state['draft']
    # The sent bubble flies up across the folded note for a few frames.
    wait("!document.querySelector('.conversation-pending')?.getAnimations({subtree:true}).length")
    js("document.querySelector('.pin-head').scrollIntoView({block:'center'})")
    tap('.pin-head [aria-expanded=false]')
    wait("document.querySelector('#terminal-review')?.dataset.pins==='1'")
    assert js("document.querySelector('#terminal-text').value==='' && !document.querySelector('.reader-image')")
    tap('#terminal-review')
    wait("!!document.querySelector('.conversation-pending[data-state=accepted]') && !document.querySelector('.pin-card')")
    assert 'Show units' in state['draft'] and 'Separate message' not in state['draft'] and '[image:' not in state['draft']


def test_expired_image_explicit_position_send(phone):
    _, js, wait, state = phone
    identity = dict(mail_instance_id='a'*32, mail_agent_id=42)
    state.update(live_identity=identity, crop_status=410,
                 crop=dict(error='reference_expired', code='reference_expired'))
    js("""OrreryMobileTerminal.close();
       window.savedKey='orrery.mobile.pins.v1:'+'a'.repeat(32)+':42';
       localStorage[savedKey]=JSON.stringify({version:'saved',notes:[
         {id:'one',path:'/example/chart.png',text:'Frame',comment:'Check units',imageVersion:'a'.repeat(64),
          source:{ref:'b'.repeat(32)},box:[10,20,1000,2000]},
         {id:'two',path:'separate.md',text:'Other file',comment:'Keep this'}]});
       window.confirm=value=>{window.confirmation=value;return true};
       OrreryMobileTerminal.open('SampleAgent',"""+json.dumps(identity)+")")
    wait("!!document.querySelector('.pin-card')&&!!document.querySelector('#terminal-text:enabled')&&!!document.querySelector('#terminal-review:enabled')")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.pin-card .doc-comment-status button')")
    assert not any(op in ('prepare','commit') for op,_ in state['calls'])
    js("document.querySelector('.pin-card .doc-comment-status button').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert len(state['crops']) == 1
    assert 'Check units' in state['draft'] and '10, 20, 1000, 2000' in state['draft']
    assert 'chart.png' not in state['draft'] and 'Keep this' not in state['draft']
    assert js("confirmation.includes('SampleAgent')&&confirmation.includes('Check units')")
    assert js("JSON.parse(localStorage[savedKey]).notes.map(n=>n.id)") == ['two']
    assert sum(op == 'commit' for op,_ in state['calls']) == 1
