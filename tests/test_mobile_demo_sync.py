"""Real phone display changes preserve the original text, draft and pictures."""
import base64
import json
import os
from pathlib import Path

import pytest

from mobile_reader_browser import phone
from test_mobile_multiple_images import start, select


ON=dict(version=1,supported=True,on=True,words=['Orchid'],identity=dict(users=['mira'],hosts=['mira-node']))
OFF=dict(version=1,supported=True,on=False,words=[],identity=None)


def test_demo_changes_only_selected_text(phone):
    """Compare rendered controls and pictures, including label restoration."""
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    from test_mobile_show_files_browser import shown
    _, js, wait, state = phone
    shown(state)
    state['events'][-1].update(id='question', role='user', text='[Sticker] Review Orchid?\n\nYes, Orchid')
    state['file_preview'].update(image_version='a'*64, document_path='/work/chart.png')
    identity = dict(mail_instance_id='a'*32, mail_agent_id=42)
    state.update(images=True, files=True, live_identity=identity,
                 portrait=(Path(__file__).parents[1]/'dashboard/portraits_64/Curie.png').read_bytes())
    js("""window.q=s=>document.querySelector(s);
        window.inspectDemo=selector=>{
          const root=q(selector), nodes=[root,...root.querySelectorAll(
            'img,svg image,.face,.initials,.portrait-initials,button,input,textarea,select,[role=button],[aria-label],a')];
          const text=[], walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
          for(let n; (n=walker.nextNode());){
            if(!n.parentElement.closest('.demo-field-mask') && n.parentElement.checkVisibility() && n.data.trim())
              text.push(n.data);
          }
          return [text.join(' '),nodes.map(e=>{
            const css=getComputedStyle(e);
            return [e.localName,e.title||'',e.getAttribute('aria-label'),e.getAttribute('src'),
              e.checkVisibility({opacityProperty:true,visibilityProperty:true}),
              e.matches(':disabled, [aria-disabled=true]'),!!e.closest('[inert]'),css.pointerEvents];
          })];
        };
        OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"""+json.dumps(identity)+")")
    wait("!!q('.conversation-sticker-question') && !!q('#terminal-text')")
    js("""localStorage.setItem(OrreryMobileTerminal.pinKey(),JSON.stringify({version:'v1',notes:[
        {id:'one',kind:'area',path:'/work/chart.png',storagePath:'/work/chart.png',imageVersion:'a'.repeat(64),
         source:{label:'chart.png',ref:'b'.repeat(32)},box:[100,100,6000,8000],comment:'Review Orchid'}]}));
        OrreryMobileConversation.refreshPins(true)""")
    wait("q('.pin-preview img')?.naturalWidth>0 && q('.conversation-thumbnail-image')?.naturalWidth>0")

    def compare(selector, word='Orchid'):
        def read():
            return js(f"inspectDemo('{selector}')")
        before = read()
        assert word in before[0]
        masked = json.loads(json.dumps(before).replace(word, '*' * len(word)))
        for demo, expected in [(dict(ON, words=[word]), masked), (OFF, before)]:
            state['demo'] = demo
            js('OrreryMobileDemo.refresh()')
            wait(f"document.documentElement.dataset.demoSync==='ready' && window.OrreryDemo?.on==={str(demo['on']).lower()}")
            actual = read()
            assert actual[0] == expected[0]
            assert actual[1] == expected[1]
            assert actual[2:] == before[2:]  # artwork URLs always identify the real portrait

    compare('#terminal-sheet')
    snap = state['snapshot']
    snap['timeline']['mail'] = state['mail_page'] = [
        dict(key='a'*32,source='SampleAgent',target='Peer',kind='to',event_at=snap['observed_at'],
             subject='Orchid report',excerpt='Review Orchid today')]
    js("OrreryMobileTerminal.close();q('#home-activity').click();OrreryMobileAgents.refresh()")
    wait("q('.activity-mail .face img')?.naturalWidth>0 && !!q('.mail-title')")
    compare('.activity-mail')
    js("""const original=window.fetch;
        window.fetch=(url,...args)=>String(url).startsWith('/view/worktrees')
          ? Promise.resolve(Response.json({v:2,revision:'1',machine:'Office',activities:[],repos:url.includes('/peers')?[]:[
              {id:'repo',name:'Orchid',trees:[{id:'tree',title:'Orchid report',branch:'main',agents:[{name:'SampleAgent',state:'work'}]}]}]}))
          : original(url,...args);
        q('#home-trees').click()""")
    wait("q('.wt-view').innerText.includes('Orchid')")
    compare('.wt-view')

    from test_mobile_home import quotas
    state['usage'] = quotas()
    state['usage']['providers'] = state['usage']['providers'][:1]
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("q('#usage-readings .usage-compact b')?.textContent.includes('%')")
    js("""window.grid=document.body.appendChild(document.createElement('div'));
        grid.className='provider-grid';grid.id='usage-demo';OrreryUsage.summary(grid)""")
    wait("grid.querySelector('.usage-name')?.offsetWidth>0")
    compare('#usage-demo', 'Claude')

    js("""window.readingTest=(async()=>{
        const {play}=await import('/read_aloud.js');
        const host=document.body.appendChild(document.createElement('section'));
        host.id='playback-demo';
        host.innerHTML='<div class="conversation-preview-head"><strong>Orchid.md</strong></div><div class="read-bar"></div>';
        window.OrreryPdfSpeech={SPEEDS:[1],controls:()=>({scientist:'Curie',open:()=>'Curie',
          first:document.createElement('button'),voice:document.createElement('button'),update(){}}),
          makePlayer:()=>({newRun(){},listen(fn){this.update=fn},complete(){this.update()},
            state:()=>({clip:{page:1},paused:false})}),read:async()=>({status:'done'})};
        await play({bar:host.lastChild,note:document.createElement('span'),exit:document.createElement('button'),
          signal:new AbortController().signal,getViewer:()=>({})});
        const inspect=inspectDemo;
        window.inspectDemo=selector=>{
          const [text,nodes]=inspect(selector),{title,artist,artwork}=navigator.mediaSession.metadata;
          return [[text,title,artist,OrreryReading.state.title,OrreryReading.state.artist].join('|'),
                  nodes,artwork.map(a=>a.src)];
        };
    })()""")
    assert js("navigator.mediaSession.metadata.artwork[0].src.endsWith('/Curie.png')")
    compare('#playback-demo')
    compare('#playback-demo', 'Curie')


def test_desktop_demo_changes_mask_and_restore_without_losing_the_draft(phone):
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    client,js,wait,state=phone
    start(js,wait,state);select(js,1)
    wait("document.querySelectorAll('.reader-image-thumb').length===1")
    raw='Orchid on mira-node /Users/mira/notes'
    js("document.querySelector('#terminal-text').value='Orchid on mira-node /Users/mira/notes';document.querySelector('#terminal-text').dispatchEvent(new Event('input'));const probe=document.createElement('p');probe.id='demo-probe';probe.title='mira-node Orchid';probe.textContent='Orchid on mira-node /Users/mira/notes';document.querySelector('.conversation-list').prepend(probe)")
    original_url=js("document.querySelector('.reader-image-thumb').src")
    state['demo']=ON
    wait("document.documentElement.dataset.demoSync==='ready'&&window.OrreryDemo?.on")
    assert js("document.querySelector('#demo-probe').textContent")=='****** on ********* /Users/****/notes'
    assert js("document.querySelector('#demo-probe').title")=='********* ******'
    assert js("document.querySelector('#terminal-text').value")==raw
    # Pasted images stay visible and usable during Demo; only text is masked.
    assert js("document.querySelector('.reader-image-thumb')!==null && getComputedStyle(document.querySelector('.reader-image-thumb')).visibility==='visible'")
    js("const range=document.createRange();range.selectNodeContents(document.querySelector('#demo-probe'));getSelection().removeAllRanges();getSelection().addRange(range);window.copied='';const copy=new Event('copy',{bubbles:true,cancelable:true});Object.defineProperty(copy,'clipboardData',{value:{getData:()=>'',setData:(_,text)=>window.copied=text}});document.querySelector('#demo-probe').dispatchEvent(copy);getSelection().removeAllRanges()")
    assert js('copied')==raw
    state['demo']=dict(ON,words=['notes'])
    js('OrreryMobileDemo.refresh()')
    assert js("document.querySelector('#demo-probe').textContent")=='Orchid on ********* /Users/****/*****'
    state['demo']=OFF
    js('OrreryMobileDemo.refresh()')
    assert js("document.querySelector('#demo-probe').textContent")==raw
    assert js("document.querySelector('#demo-probe').title")=='mira-node Orchid'
    assert js("document.querySelector('#terminal-text').value")==raw
    assert js("document.querySelector('.reader-image-thumb').src")==original_url
    assert not any(op in {'prepare','commit'} for op,_ in state['calls'])
    state['demo']=ON
    js('OrreryMobileDemo.refresh()')
    folder=os.environ.get('MOBILE_DEMO_CAPTURE_DIR')
    if folder:
        output=Path(folder);output.mkdir(parents=True,exist_ok=True)
        (output/'mobile-demo.png').write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))
    state['demo_error']=True
    js('OrreryMobileDemo.refresh()')
    assert js("document.documentElement.dataset.demoSync")=='ready'
    state['demo_error']=False
    state['demo']=dict(OFF,supported=False)
    js('OrreryMobileDemo.refresh()')
    assert js("document.documentElement.dataset.demoSync")=='ready'
    assert js("document.querySelector('#demo-probe').textContent")=='****** on ********* /Users/****/notes'
    assert js("document.querySelector('#terminal-text').value")==raw


def test_known_off_allows_short_outages_without_losing_the_draft(phone):
    _,js,wait,state=phone
    wait("document.documentElement.dataset.demoSync==='ready'")
    js("document.querySelector('#terminal-text').value='Keep this draft';document.querySelector('#terminal-text').dispatchEvent(new Event('input'))")
    # Advance only the outage grace timer. Network and reader timers run normally.
    js("""(() => {
        const schedule=window.setTimeout, cancel=window.clearTimeout;
        window.setTimeout=(fn,delay,...args)=>{
            if(delay!==12000)return schedule(fn,delay,...args);
            window.demoGrace=fn;
            return -1;
        };
        window.clearTimeout=id=>id===-1 ? delete window.demoGrace : cancel(id);
    })()""")
    state['demo_error']=True
    js('OrreryMobileDemo.refresh()')
    assert js("document.documentElement.dataset.demoSync")=='ready'
    assert js("getComputedStyle(document.body).visibility")=='visible'
    assert js("typeof demoGrace")=='function'
    state['demo_error']=False
    js('OrreryMobileDemo.refresh()')
    assert js("typeof demoGrace")=='undefined'

    state['demo']=dict(OFF,supported=False)
    js('OrreryMobileDemo.refresh();')
    assert js("document.documentElement.dataset.demoSync")=='ready'
    js('window.firstGrace=window.demoGrace;OrreryMobileDemo.refresh()')
    assert js("typeof demoGrace==='function'&&window.firstGrace===demoGrace")
    js('demoGrace()')
    assert js("document.documentElement.dataset.demoSync")=='failed'
    assert js("getComputedStyle(document.body).visibility")=='hidden'
    assert js("getComputedStyle(document.querySelector('#terminal-sheet')).visibility")=='hidden'
    assert js("getComputedStyle(document.querySelector('.mobile-demo-status')).visibility")=='visible'
    assert js("document.querySelector('.mobile-demo-status').matches(':modal')")
    state['demo']=OFF
    js('OrreryMobileDemo.refresh()')
    assert js("document.documentElement.dataset.demoSync")=='ready'
    assert js("document.querySelector('#terminal-text').value")=='Keep this draft'


def test_first_failed_read_hides_until_retry_succeeds(phone):
    client,js,wait,state=phone
    state['demo_error']=True
    client.call('Page.reload')
    wait("document.querySelector('.mobile-demo-status')?.matches(':modal')")
    assert js("getComputedStyle(document.body).visibility")=='hidden'
    folder=os.environ.get('MOBILE_DEMO_CAPTURE_DIR')
    if folder:
        output=Path(folder);output.mkdir(parents=True,exist_ok=True)
        (output/'mobile-demo-error.png').write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))
    state['demo_error']=False
    js("document.querySelector('.mobile-demo-status button').click()")
    wait("document.documentElement.dataset.demoSync==='ready'")
    assert js("getComputedStyle(document.body).visibility")=='visible'


def test_first_demo_load_is_hidden_until_the_mask_is_ready(phone):
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    client,js,wait,state=phone
    state['demo']=dict(ON,words=['Orchid','SampleAgent']);state['demo_delay']=.6
    state['snapshot']['timeline']['mail'] = [dict(key='b'*32, source='SampleAgent',
        target='Peer', kind='to', event_at=state['snapshot']['observed_at'])]
    state['events'][0]['text']='Orchid on mira-node /Users/mira/notes'
    client.call('Page.addScriptToEvaluateOnNewDocument',source="""
      window.demoLeaks=[];
      function probe(){
        for(const el of document.querySelectorAll('.conversation-list,#gsvg text,.activity-person .name,#terminal-title')){
          if(getComputedStyle(el).visibility==='visible' && /mira-node|SampleAgent/.test(el.textContent))
            demoLeaks.push([document.documentElement.dataset.demoSync,el.tagName]);
        }
        requestAnimationFrame(probe);
      }
      requestAnimationFrame(probe)""")
    client.call('Page.reload')
    wait("document.documentElement.dataset.demoSync==='ready'&&window.OrreryDemo?.known")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('[data-id=result]')!==null")
    js('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
    assert js('demoLeaks')==[]
    assert 'mira-node' not in js("document.querySelector('.conversation-list').textContent")


def test_a_masked_agent_label_still_opens_the_original_agent(phone):
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    _,js,wait,state=phone
    state['demo']=dict(ON,words=['SampleAgent'])
    js('OrreryMobileDemo.refresh();OrreryMobileTerminal.close()')
    wait("document.querySelector('#gsvg .node text:not([class])').textContent==='***********'")
    js("document.querySelector('#gsvg .node').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    wait("document.querySelector('#terminal-sheet').open")
    assert any('/view/conversation?name=SampleAgent' in path for path in state['get_calls'])
    assert not any('name=%2A' in path for path in state['get_calls'])


@pytest.mark.parametrize('provider', ['claude', 'codex', 'antigravity', 'dsh', 'hermes'])
def test_demo_sync_failed_does_not_drop_voice_target_across_harnesses(provider):
    import json
    import re
    import subprocess

    source = (Path(__file__).parents[1] / 'dashboard/mobile/mobile.js').read_text(encoding='utf-8')
    match = re.search(r'function voiceTarget\(\)\{.*?\n\}', source, re.S)
    assert match is not None, 'voiceTarget() not found in mobile.js'
    fn_code = match.group(0)
    script = f"""
    let generation=1, relayPrefix='', name='SampleAgent', tab='conversation', history=true, enabled=true;
    let sheet={{open:true}}, phase='editing', receipt=null, voiceProvider=undefined, providerNow=undefined, providerMoves=0;
    const switching=()=>false, commentDictation=null;
    let target={{epoch:'ep1', pane_label:'Window 0 · pane 0', mail_instance_id:'{'a'*32}', mail_agent_id:7, choice:'c1'}};
    let choice={{choice:'c1'}};
    const identityVerified=()=>true;
    const answeringInTerminal=()=>false;
    const conversation=()=>({{voiceRecord:()=>['v1', {json.dumps(provider)}]}});
    const window={{OrreryMobileComposer:{{voiceVisible:()=>true}}, frameElement:null}};
    const document={{hidden:false, querySelector:()=>null, documentElement:{{dataset:{{demoSync:'ready'}}}}}};
    {fn_code}
    const before = voiceTarget();
    document.documentElement.dataset.demoSync = 'failed';
    const duringOutage = voiceTarget();
    document.documentElement.dataset.demoSync = 'ready';
    const afterRecovery = voiceTarget();
    // Recipient changes must still change or clear voiceTarget().
    name = 'OtherAgent';
    const renamedTarget = voiceTarget();
    name = 'SampleAgent';
    target = {{...target, mail_agent_id: 8}};
    const reassignedTarget = voiceTarget();
    target = {{...target, mail_agent_id: 7}};
    sheet.open = false;
    const closedTarget = voiceTarget();
    console.log(JSON.stringify({{before, duringOutage, afterRecovery, renamedTarget, reassignedTarget, closedTarget}}));
    """
    proc = subprocess.run(['node', '-e', script], capture_output=True, text=True, check=True)
    result = json.loads(proc.stdout)
    assert result['before']
    assert result['duringOutage'] == result['before'], 'Demo outage must not drop voiceTarget()'
    assert result['afterRecovery'] == result['before']
    assert result['renamedTarget'] != result['before']
    assert result['reassignedTarget'] != result['before']
    assert result['closedTarget'] == ''


def test_demo_outage_30s_hides_screen_and_keeps_conversation_open(phone):
    _, js, wait, state = phone
    wait("document.documentElement.dataset.demoSync==='ready'")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('#terminal-text')?.disabled===false")
    js("document.querySelector('#terminal-text').value='Voice draft';document.querySelector('#terminal-text').dispatchEvent(new Event('input'))")
    js("""(() => {
        const schedule=window.setTimeout, cancel=window.clearTimeout;
        window.setTimeout=(fn,delay,...args)=>{
            if(delay!==12000)return schedule(fn,delay,...args);
            window.demoGrace=fn;
            return -1;
        };
        window.clearTimeout=id=>id===-1 ? delete window.demoGrace : cancel(id);
    })()""")
    state['demo_error'] = True
    js('OrreryMobileDemo.refresh()')
    wait("typeof window.demoGrace==='function'")
    js('window.demoGrace()')
    assert js("document.documentElement.dataset.demoSync") == 'failed'
    assert js("getComputedStyle(document.body).visibility") == 'hidden'
    assert js("getComputedStyle(document.querySelector('#terminal-sheet')).visibility") == 'hidden'
    assert js("getComputedStyle(document.querySelector('.mobile-demo-status')).visibility") == 'visible'
    assert js("document.querySelector('.mobile-demo-status').matches(':modal')")
    state['demo_error'] = False
    js('OrreryMobileDemo.refresh()')
    wait("document.documentElement.dataset.demoSync==='ready'")
    assert js("getComputedStyle(document.body).visibility") == 'visible'
    assert js("document.querySelector('#terminal-sheet').open") is True
    assert js("document.querySelector('#terminal-text').value") == 'Voice draft'


def test_phone_demo_independent_and_fail_closed(phone):
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    _,js,wait,state=phone
    js("""OrreryMobileTerminal.close();window.q=s=>document.querySelector(s);
        q('#home-more').click();q('[data-home=settings]').click();
        window.probe=document.createElement('p');probe.textContent='mira-node Orchid https://example.org/a';
        document.body.append(probe)""")
    wait("q('.pref-demo button[role=switch]')?.offsetWidth")
    state['identity_error']=True
    js("q('.pref-demo button[role=switch]').click()")
    wait("document.documentElement.dataset.demoSync==='failed'")
    assert js("getComputedStyle(probe).visibility==='hidden'")
    state['identity_error']=False
    js('OrreryMobileDemo.refresh()')
    wait("OrreryDemo.on&&!probe.textContent.includes('mira')")
    js("OrreryMobileDemo.change({words:['Orchid'],locations:true})")
    wait("!probe.textContent.includes('Orchid')&&!probe.textContent.includes('example.org')")
    js("q('[data-page=demo]').click()")
    assert js("q('#preferences [role=switch]').ariaChecked==='true'")
    state['demo_error']=True
    js('OrreryMobileDemo.refresh()')
    assert js("OrreryDemo.on&&!probe.textContent.includes('mira')")
    state['demo_error']=False
    state['demo']=ON
    js('OrreryMobileDemo.change({on:false})')
    wait("q('#preferences [role=switch]').disabled&&OrreryDemo.on")
    state['demo']=OFF
    js('OrreryMobileDemo.refresh()')
    wait("!OrreryDemo.on&&probe.textContent.includes('mira-node Orchid')")
