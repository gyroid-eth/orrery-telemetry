"""Find in the phone's conversation, over a made-up record of 900 messages."""
import os
import time

import pytest

from mobile_reader_browser import phone  # noqa: F401
from test_phone_read_aloud import tap

RECORD = r"""(()=>{
window.record=Array.from({length:900},(_,n)=>({id:'m'+n,kind:'text',role:n%7===3?'user':'assistant',ts:new Date(Date.UTC(2026,10,1)+n*6e5).toISOString(),truncated:false,
  text:n%200===50?'綴じる側の **余白** を '+n+' mm にしました。':'Generated message '+n+'. '+'This sentence is long enough to wrap. '.repeat(n%4)}));
window.old=Array.from({length:400},(_,n)=>({id:'o'+n,kind:'text',role:n%5===2?'user':'assistant',ts:new Date(Date.UTC(2026,9,1)+n*6e5).toISOString(),truncated:false,
  text:n%150===40?'前の号の余白は '+n+' mm でした。':'Earlier message '+n+'. '+'This sentence is long enough to wrap. '.repeat(n%3)}));
window.wides=[];window.reads=[];window.partial=false;window.asked=[];const real=window.fetch.bind(window),answer=v=>new Response(JSON.stringify({ok:true,agent:'SampleAgent',...v}),{headers:{'Content-Type':'application/json'}});
window.fetch=async(url,o={})=>{
  const at=new URL(url,location.href);
  if((at.searchParams.get('name')||'').startsWith('record-')||at.pathname.endsWith('/view/conversation/find')&&JSON.parse(o.body).name.startsWith('record-')){
    const q=o.body&&JSON.parse(o.body),name=q?.name||at.searchParams.get('name');reads.push([at.pathname,name]);
    if(q)return answer({agent:name,hits:old.slice().reverse().filter(e=>e.text.includes(q.words)).map(e=>{const n=Number(e.id.slice(1))+1;return {id:e.id,role:e.role,ts:e.ts,excerpt:e.text,page:'b'+n,next:'a'+n}}),read:400,before:null,since:old[0].ts});
    const token=at.searchParams.get('page')||'b400',n=Number(token.slice(1)),forward=token[0]==='a',from=forward?n:Math.max(0,n-40),to=forward?Math.min(400,n+40):n;
    return answer({agent:name,provider:'claude',events:old.slice(from,to),older:from?'b'+from:null,limited:false,omitted:false,tail_only:false,...(forward&&{newer:to<400?'a'+to:null})});
  }
  if(at.pathname==='/view/conversation'){
    const token=at.searchParams.get('page')||'b'+record.length,n=Number(token.slice(1)),forward=token[0]==='a';
    const from=forward?n:Math.max(0,n-40),to=forward?Math.min(record.length,n+40):n;
    return answer({provider:'claude',events:record.slice(from,to),older:from?'b'+from:null,limited:false,omitted:false,tail_only:false,...(forward&&{newer:to<record.length?'a'+to:null})});
  }
  if(at.pathname==='/view/conversation/find'){
    const q=JSON.parse(o.body);asked.push([at.search,q]);const from=partial&&!q.page?500:0,rows=record.slice(from,q.page?Number(q.page.slice(1)):undefined).reverse();
    return answer({hits:rows.filter(e=>e.text.replaceAll('**','').includes(q.words)).map(e=>{const n=Number(e.id.slice(1))+1;return {id:e.id,role:e.role,ts:e.ts,excerpt:e.text.replaceAll('**',''),page:'b'+n,next:'a'+n}}),
      read:rows.length,before:from?'b'+from:null,since:record[from].ts,limited:false,blocked:false});
  }
  if(at.pathname.endsWith('/view/find')){
    const far=at.pathname.includes('peer-relay');wides.push([at.pathname,JSON.parse(o.body)]);
    if(at.pathname.includes('studio'))return new Response('{"ok":false,"error":"mail_only"}',{status:403});
    const hit=n=>({id:'c1:'+n,ts:Date.parse(old[n].ts)/1000,agent:far?'SnowBay':'CoralHill',harness:'claude',kind:n%5===2?'user':'agent',excerpt:old[n].text,live:far||window.localLive===true,record:far?'record-c22222222':'record-c11111111'});
    return answer({hits:far?[hit(190)]:[hit(340),hit(40)],next:null,back:null,unnamed:0,unread:0});
  }
  return real(url,o);
};
window.box=()=>document.querySelector('.conversation-find');window.field=()=>box().querySelector('input');
window.found=()=>document.querySelector('.conversation-find-list');window.hits=()=>[...found().querySelectorAll('.conversation-find-hit')];
window.rows=()=>document.querySelector('.conversation-list');window.at=id=>rows().querySelector('[data-id='+id+']');
window.type=v=>{field().value=v;field().dispatchEvent(new InputEvent('input',{bubbles:true}))};
window.top_=id=>at(id).getBoundingClientRect().top;
})()"""


GLOW = "document.getAnimations().filter(a=>a.animationName==='conversation-find-land').forEach(a=>{a.pause();a.currentTime=300})"




@pytest.fixture
def talk(phone):
    client, js, wait, state = phone
    js(RECORD)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("Boolean(rows()&&at('m899'))")
    return client, js, wait


def test_find_twentieth_sent_note(talk):
    client, js, wait = talk
    js("""record[10].text=Array.from({length:20},(_,i)=>
        'Note '+(i+1)+': File: "draft.md" | Quote: "Paragraph" | Instruction: "amendment'+(i+1)+'"').join(' | ')""")
    tap(client, js, '.reader-icon[data-tab=conversation]')
    wait("document.activeElement===field()")
    js("type('amendment20')")
    wait("hits().length===1")
    js("hits()[0].click()")
    wait("!!document.querySelector('.sent-notes button[aria-expanded=true]')")
    wait("""(()=>{const rect=document.querySelectorAll('.sent-notes b')[19].getBoundingClientRect();
        const view=rows().getBoundingClientRect();return rect.top>view.top && rect.bottom<view.bottom})()""")


def test_twentieth_note_in_another_record_does_not_expand_the_same_id_here(talk):
    client, js, wait = talk
    js("""old[340]={...record[340],role:'user',text:Array.from({length:20},(_,i)=>
        'Note '+(i+1)+': File: "draft.md" | Quote: "Paragraph" | Instruction: "amendment'+(i+1)+'"').join(' | ')};
        record.length=341;record[340]={...old[340]};""")
    tap(client, js, '.reader-icon[data-tab=conversation]')
    wait("document.activeElement===field()")
    js("type('amendment20')")
    wait("hits().length===1")
    js("found().querySelector('.conversation-find-more:last-child').click()")
    wait("hits().length===3")
    js("hits().find(h=>h.innerText.includes('CoralHill')&&h.innerText.includes('amendment20')).click()")
    wait("!!at('m340')?.querySelector('button[aria-expanded=true]')")
    wait("at('m340').querySelectorAll('b')[19].getBoundingClientRect().bottom<rows().getBoundingClientRect().bottom")
    js("box().querySelector('.conversation-find-close').click()")
    wait("!!at('m340')?.querySelector('button[aria-expanded=false]')")


def test_the_magnifier_folds_opens_an_old_message_steps_and_goes_back(talk):
    client, js, wait = talk
    js("rows().scrollTop-=700")
    time.sleep(.1)
    before = js("(()=>{const r=[...rows().querySelectorAll('[data-id]')].find(e=>e.getBoundingClientRect().top>120);return [r.dataset.id,top_(r.dataset.id)]})()")
    tap(client, js, '.reader-icon[data-tab=conversation]')
    wait("document.activeElement===field()")
    client.call('Input.insertText', text='余白')
    wait("hits().length===5")
    # The names line up, and the person can still stop the agent and write.
    assert len(set(js("hits().map(h=>h.querySelector('b').getBoundingClientRect().left)"))) == 1
    assert js("['#terminal-text','#terminal-stop'].map(s=>document.querySelector(s)).filter(e=>e&&e.offsetWidth).map(e=>{const r=e.getBoundingClientRect();"
              "return [e.id,e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)),e.disabled]})") == [
        ['terminal-text', True, False], ['terminal-stop', True, False]]
    js("hits()[3].click()")
    wait("found().hidden&&Boolean(document.querySelector('.conversation-find-landed'))")
    assert js("document.querySelector('.conversation-find-landed').dataset.id") == 'm250'
    assert js("Boolean(at('m240')&&at('m260'))&&document.activeElement!==field()")
    assert js("[...box().querySelectorAll('button')].filter(b=>b.offsetWidth).map(b=>[b.offsetWidth,b.offsetHeight]).filter(([w,h])=>w<44||h<44)") == []
    assert 60 < js("top_('m250')") < 500 and js("box().querySelector('.conversation-find-count').textContent") == '2/5'
    js(GLOW)
    js("document.documentElement.dataset.colorTheme='light';Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables).forEach(([k,v])=>document.documentElement.style.setProperty(k,v))")
    js("box().querySelector('.conversation-find-up').click()")
    wait("document.querySelector('.conversation-find-landed')?.dataset.id==='m50'")
    js("box().querySelector('.conversation-find-all').click()")
    wait("!found().hidden")
    js("box().querySelector('.conversation-find-close').click()")
    wait(f"Boolean(at('{before[0]}'))")
    time.sleep(.3)
    assert abs(js(f"top_('{before[0]}')") - before[1]) <= 2
    assert js("asked.every(([address])=>address==='')")


def test_reading_on_from_an_old_message_has_no_gap_and_ends_at_the_live_record(talk):
    client, js, wait = talk
    js("OrreryMobileConversation.find();type('余白')")
    wait("hits().length===5")
    js("hits()[1].click()")
    wait("found().hidden&&Boolean(at('m650'))")
    js("box().querySelector('.conversation-find-close').click()")
    assert js("Boolean(at('m650'))")
    for _ in range(80):
        if js("Boolean(at('m899'))"):
            break
        js("rows().scrollTop+=1500")
        time.sleep(.06)
    ids = js("[...rows().querySelectorAll(':scope>[data-id^=m]')].map(e=>Number(e.dataset.id.slice(1)))")
    assert ids == list(range(ids[0], 900))
    js("rows().scrollTop=1e9;record.push({...record[899],id:'m900',text:'New'});document.dispatchEvent(new Event('visibilitychange'))")
    wait("Boolean(at('m900'))")


def test_sending_or_latest_leaves_the_old_part_and_none_is_told_from_not_yet(talk):
    client, js, wait = talk
    js("OrreryMobileConversation.find();type('kraken')")
    wait("found().textContent.includes('messages were read')")
    js("partial=true;type('を 250')")
    wait("found().textContent.includes('No matches yet')")
    js("found().querySelector('.conversation-find-more').click()")
    wait("hits().length===1")
    js("hits()[0].click()")
    wait("found().hidden&&Boolean(at('m250'))")
    js("OrreryMobileConversation.beginPending('A new message')")
    wait("Boolean(at('m899'))&&!at('m250')")
    assert js("Boolean(document.querySelector('.conversation-pending'))")


def test_all_agents_and_computers_are_searched_and_an_ended_one_is_read_in_place(talk):
    client, js, wait = talk
    js("""OrreryMobileProfile.machines=()=>[{prefix:'/view/peer-relay/laptop',machine:'Laptop'},{prefix:'/view/peer-relay/studio',machine:'Studio'},{prefix:'/view/peer-relay/desk',machine:'Desk',offline:true}];
      """)
    tap(client, js, '.reader-icon[data-tab=conversation]')
    wait("document.activeElement===field()")
    client.call('Input.insertText', text='余白')
    wait("hits().length===5")
    js("rows().dataset.before='1';window.more=()=>[...found().querySelectorAll('.conversation-find-more')].at(-1);found().scrollTop=1e6")
    tap(client, js, '.conversation-find-more:last-child')
    wait("hits().length===8")
    assert js("hits().slice(5).map(h=>[h.querySelector('b').textContent,h.querySelector('small').textContent])") == [
        ['CoralHill', 'ended'], ['SnowBay', 'Laptop'], ['CoralHill', 'ended']]
    said = js("found().textContent")
    assert 'Studio was not searched. It is connected as Mail only.' in said and 'Desk was not searched. It could not be reached.' in said
    assert js("wides.map(([path])=>path)") == ['/view/find', '/view/peer-relay/laptop/view/find', '/view/peer-relay/studio/view/find']
    js("found().scrollTop=1e6")
    js("hits()[5].scrollIntoView({block:'center'});window.kept=found().scrollTop;hits()[5].dataset.pick='yes'")
    tap(client, js, '[data-pick=yes]')
    wait("document.querySelector('.conversation-find-landed')?.dataset.id==='o340'")
    assert js("document.querySelector('.conversation-record-bar').textContent") == 'CoralHillended, read only'
    assert js("document.querySelector('.reader-input-bar').offsetHeight") == 0
    assert js("OrreryMobileConversation.reading()") is True
    assert js("[...rows().querySelectorAll('.conversation-speaker-name')].every(e=>e.textContent==='CoralHill')")
    js(GLOW)
    js("document.documentElement.dataset.colorTheme='light';Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables).forEach(([k,v])=>document.documentElement.style.setProperty(k,v))")
    js("box().querySelector('.conversation-find-up').click()")
    wait("document.querySelector('.conversation-find-landed')?.dataset.id==='o190'")
    js("box().querySelector('.conversation-find-close').click()")
    wait("!found().hidden&&hits().length===8&&Boolean(at('m899'))&&!at('o340')")
    assert js("document.querySelector('.reader-input-bar').offsetHeight") > 0 and abs(js("found().scrollTop-kept")) <= 1
    assert js("OrreryMobileConversation.reading()") is False
    js("hits()[6].click()")
    wait("document.querySelector('.conversation-find-landed')?.dataset.id==='o190'")
    assert js("document.querySelector('.conversation-record-bar').textContent") == 'SnowBayread only · Laptop'
    assert js("reads.at(-1)") == ['/view/peer-relay/laptop/view/conversation', 'record-c22222222']
    js("box().querySelector('.conversation-find-all').click();box().querySelector('.conversation-find-close').click()")
    wait("!box().classList.contains('open')&&Boolean(at('m899'))")
    assert js("document.querySelector('.conversation-record-bar').hidden")


def open_ended(js, wait):
    js("OrreryMobileConversation.find();type('余白')")
    wait("hits().length===5")
    js("[...found().querySelectorAll('.conversation-find-more')].at(-1).click()")
    wait("hits().length===7")
    js("hits()[5].click()")
    wait("document.querySelector('.conversation-find-landed')?.dataset.id==='o340'")


@pytest.mark.parametrize('phone', [dict(block_quota=True, live_identity=dict(
    mail_instance_id='c'*32, mail_agent_id=42))], indirect=True)
@pytest.mark.parametrize('remote', [False, True])
def test_other_record_allows_reading_aloud_but_never_the_original_draft(talk, remote):
    client, js, wait = talk
    js("""const recipient={mail_instance_id:'c'.repeat(32),mail_agent_id:42};
        OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',recipient)""")
    wait("!!OrreryMobileTerminal.pinKey()&&!!at('m899')")
    js("""window.key=OrreryMobileTerminal.pinKey();
        localStorage[key]=JSON.stringify({notes:[{id:'one',path:'chart.md',storagePath:'chart.md',
           text:'Results',comment:'My private note',attachments:[]}]});
        OrreryMobileConversation.refreshPins(true);
        window.spoken=[];window.writes=[];
        const prev=window.fetch;
        window.fetch=(url,o)=>{
          const op=String(url).split('/').at(-1);
          // Access probes send a null image/file. An upload carries data.
          if(o?.method==='POST'&&(['prepare','commit'].includes(op)||
             (['image','file'].includes(op)&&JSON.parse(o.body)[op]!==null)))writes.push(String(url));
          return prev(url,o);
        };
        window.OrreryPdfSpeech={SPEEDS:[1],makePlayer:()=>({newRun(){},listen(fn){this.update=fn},stop(){},
          complete(){this.update()},state:()=>({clip:{page:1,from:0}})}),textViewer:b=>b,
          read:async({viewer})=>{spoken.push(viewer[0].text);return {status:'done'}}};""")
    wait("!!document.querySelector('.pin-card')")
    if remote:
        js("OrreryMobileProfile.machines=()=>[{prefix:'/view/peer-relay/laptop',machine:'Laptop'}]")
    tap(client, js, '.reader-icon[data-tab=conversation]')
    wait("document.activeElement===field()")
    client.call('Input.insertText', text='余白')
    wait("hits().length===5")
    js("found().scrollTop=1e6")
    tap(client, js, '.conversation-find-more:last-child')
    wait("hits().length===%d" % (8 if remote else 7))
    js("hits()[%d].dataset.pick='yes';found().scrollTop=1e6" % (6 if remote else 5))
    tap(client, js, '[data-pick=yes]')
    wait("!!document.querySelector('.conversation-find-landed')")
    assert not js("document.querySelector('.pin-card')?.offsetHeight")
    assert not js("OrreryMobileTerminal.canReference()")
    assert not js("OrreryMobileTerminal.sendDocNotes(JSON.parse(localStorage[key]).notes,"
                  "{agent:'SampleAgent',path:'chart.md',storageKey:key,isCurrent:()=>true})")
    assert js("(()=>{let refused=false;OrreryMobileTerminal.pickCommentAttachment("
              "()=>{},()=>refused=true,1);return refused})()")
    assert not js("OrreryMobileTerminal.reference({agent:'SampleAgent',isCurrent:()=>true,text:'private'})")
    js("""const row=document.querySelector('.conversation-find-landed .conversation-text');
        row.scrollIntoView({block:'center'});getSelection().selectAllChildren(row)""")
    wait("!!document.querySelector('.read-selection')")
    tap(client, js, '.read-selection')
    wait("spoken.length===1")
    assert '余白' in js("spoken[0]")
    assert js("writes") == []
    tap(client, js, '.conversation-find-close')
    wait("!OrreryMobileConversation.reading()")
    assert 'My private note' in js("localStorage[key]")
    wait("!!document.querySelector('.pin-card')&&!!OrreryMobileTerminal.pinKey()")


@pytest.mark.parametrize('phone', [dict(block_quota=True, demo=dict(
    version=1, supported=True, on=True, words=['Orchid Flower'],
    identity=dict(users=['mira'], hosts=['test-node'])))], indirect=True)
@pytest.mark.skipif(not os.getenv('ORRERY_DEMO_BRIDGE_ROOT'), reason='needs cockpit Demo assets')
def test_demo_masks_before_clipping_search_results_here_and_on_a_peer(talk):
    client, js, wait = talk
    wait("document.documentElement.dataset.demoSync==='ready'&&window.OrreryDemo?.on", 12)
    # A cut 26 characters before the match would expose "ra/" from /home/mira/.
    # The other edge would leave the first five letters of a hidden phrase.
    js("""const sample='…'+'文'.repeat(248)+'/home/mira/'+'日'.repeat(23)+'余白'+'本'.repeat(206)
        +' Orchid Flower '+'文'.repeat(247)+'…';
        record[850].text=old[340].text=old[190].text=sample;
        OrreryMobileProfile.machines=()=>[{prefix:'/view/peer-relay/laptop',machine:'Laptop'}]""")
    tap(client, js, '.reader-icon[data-tab=conversation]')
    wait("document.activeElement===field()")
    client.call('Input.insertText', text='余白')
    wait("hits().length===5")
    js("found().scrollTop=1e6")
    tap(client, js, '.conversation-find-more:last-child')
    wait("hits().length===8")
    for index in (0, 5, 6):
        excerpt = js(f"hits()[{index}].querySelector('p').textContent")
        assert '余白' in excerpt and len(excerpt) <= 242
        assert 'ra/' not in excerpt and 'Orchi' not in excerpt
        assert '**' in excerpt


@pytest.mark.parametrize('case', ['approval', 'unknown'])
def test_approval_and_receipt_cannot_be_pressed_over_another_record(talk, phone, case):
    from mobile_reader_browser import READY_APPROVAL

    client, js, wait = talk
    state = phone[3]
    if case == 'approval':
        state['approval'] = dict(READY_APPROVAL)
        js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
        selector = '.reader-question-choice'
    else:
        state['commit_state'] = 'unknown'
        wait("document.querySelector('#terminal-text')?.disabled===false")
        tap(client, js, '#terminal-text')
        client.call('Input.insertText', text='Check this')
        tap(client, js, '#terminal-review')
        wait("!!document.querySelector('.terminal-confirm')")
        tap(client, js, '.terminal-confirm')
        selector = '.reader-receipt.unknown button'
    wait(f"!!document.querySelector('{selector}')?.offsetHeight")
    point = js(f"document.querySelector('{selector}').getBoundingClientRect().toJSON()")
    open_ended(js, wait)
    assert not js(f"document.querySelector('{selector}')?.offsetHeight")
    state['calls'].clear()
    for kind in ('mousePressed', 'mouseReleased'):
        client.call('Input.dispatchMouseEvent', type=kind, button='left', clickCount=1,
                    x=point['x']+point['width']/2, y=point['y']+point['height']/2)
    assert js("OrreryMobileConversation.reading()")
    assert not any(op in ('prepare', 'commit', 'status') for op, _ in state['calls'])


@pytest.mark.parametrize('other', [True, False])
def test_swipe_stays_in_conversation_during_find(talk, other):
    from test_mobile_reader_browser import touch_swipe

    client, js, wait = talk
    if other:
        open_ended(js, wait)
    else:
        js("OrreryMobileConversation.find()")
    js("field().blur();getSelection().removeAllRanges()")
    y = js("""(()=>{const r=rows().getBoundingClientRect();
    for(let y=Math.max(120,r.top+20);y<Math.min(innerHeight-120,r.bottom);y+=10)
        if(document.elementFromPoint(285,y)?.closest('.conversation-text') &&
           !document.elementFromPoint(285,y).closest('button,a,[role=button]'))return y;
    })()""")
    assert y
    touch_swipe(client, (285, y), (95, y+4))
    assert js("document.querySelector('.reader-bar [data-tab=conversation]').getAttribute('aria-pressed')") == 'true', other
    assert js("OrreryMobileConversation.reading()") is other


def test_back_peels_record_then_search_before_closing_reader(talk):
    _, js, wait = talk
    open_ended(js, wait)
    js('history.back()')
    wait("!OrreryMobileConversation.reading()&&document.querySelector('#terminal-sheet').open&&hits().length===7")
    js('history.back()')
    wait("!box().classList.contains('open')&&document.querySelector('#terminal-sheet').open")


def test_picker_result_waiting_for_return_needs_no_new_poll(talk, phone):
    from test_mobile_multiple_images import select, start, uploads

    client, js, wait = talk
    state = phone[3]
    start(js, wait, state)
    js("""const previous=window.fetch;
    window.fetch=(url,...args)=>String(url).endsWith('/terminal/preview')?new Promise(()=>{}):previous(url,...args);
    document.querySelector('#terminal-image-file').onclick()""")
    open_ended(js, wait)
    select(js, 1)
    assert not uploads(state)
    tap(client, js, '.conversation-find-close')
    wait("OrreryMobileTerminal.composerAttachmentCount()===1", timeout=0.8)
    assert len(uploads(state)) == 1
    assert not any(op in ('prepare', 'commit') for op, _ in state['calls'])


@pytest.mark.parametrize('phone', [(1024, 768)], indirect=True)
def test_local_live_result_stays_in_one_workspace_pane(phone):
    client, js, wait, state = phone
    state['workspace'] = True
    for name in ('Peer', 'CoralHill'):
        agent = dict(state['snapshot']['agents'][0], name=name)
        state['snapshot']['agents'].append(agent)
        state['snapshot']['graph']['nodes'].append(agent)
    state['snapshot']['graph']['edges'] = [dict(source='SampleAgent', target=name, kind='to', count=4)
                                         for name in ('CoralHill', 'Peer')]
    client.call('Page.addScriptToEvaluateOnNewDocument', source=RECORD + ';window.localLive=true')
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("OrreryMobileProfile.target('CoralHill')?.agent.running===true")
    js("""document.querySelector('[aria-label="Add SampleAgent to the workspace"]').click()""")
    wait("document.querySelector('.workspace-picker').open")
    js("""document.querySelector('.workspace-roster [data-agent=Peer]').click();
    document.querySelector('.workspace-picker .workspace-commit').click();
    window.pane=document.querySelector('.workspace-card[data-name=SampleAgent] iframe').contentWindow;void 0""")
    wait("!!pane.document.querySelector('[data-id=m899]')")
    js("pane.OrreryMobileConversation.find();pane.type('余白')")
    wait("pane.hits().length===5")
    js("[...pane.found().querySelectorAll('.conversation-find-more')].at(-1).click()")
    wait("pane.hits().length===7")
    js("pane.hits()[5].click()")
    wait("pane.document.querySelector('.conversation-find-landed')?.dataset.id==='o340'")
    assert js("document.querySelectorAll('.workspace-card').length") == 2
    assert js("pane.OrreryMobileTerminal.current()") == 'SampleAgent'


def test_local_live_hit_keeps_the_original_message_and_photo(talk, phone):
    from test_mobile_multiple_images import select, start, uploads

    client, js, wait = talk
    state = phone[3]
    roster = state['snapshot']['agents']
    roster.append(dict(roster[0], name='CoralHill'))
    js("window.localLive=true;OrreryMobileAgents.refresh()")
    wait("OrreryMobileProfile.target('CoralHill')?.agent.running===true")
    start(js, wait, state)
    select(js, 1)
    wait("!!document.querySelector('.reader-image-thumb')?.offsetHeight")
    original = js("document.querySelector('.reader-image-thumb').src")
    tap(client, js, '.reader-icon[data-tab=conversation]')
    wait("document.activeElement===field()")
    client.call('Input.insertText', text='余白')
    wait("hits().length===5")
    js("found().scrollTop=1e6")
    tap(client, js, '.conversation-find-more:last-child')
    wait("hits().length===7")
    js("hits()[5].dataset.pick='yes';found().scrollTop=1e6")
    tap(client, js, '[data-pick=yes]')
    wait("document.querySelector('.conversation-find-landed')?.dataset.id==='o340'")
    assert js("document.querySelector('.conversation-record-bar').textContent") == 'CoralHillread only'
    assert js("OrreryMobileTerminal.current()") == 'SampleAgent'
    assert not js("document.querySelector('.reader-input-bar').offsetHeight")
    tap(client, js, '.conversation-find-close')
    wait("!OrreryMobileConversation.reading()&&!!at('m899')")
    assert js("document.querySelector('#terminal-text').value") == 'Compare these'
    assert js("Array.from(document.querySelectorAll('.reader-image-thumb'),img=>img.src)") == [original]
    assert len(uploads(state)) == 1
    assert not any(op in ('prepare', 'commit') for op, _ in state['calls'])


def test_late_photo_stays_only_with_the_original_draft(talk, phone):
    from test_mobile_multiple_images import select, start, uploads

    client, js, wait = talk
    state = phone[3]
    start(js, wait, state)
    js("""const beforeUpload=window.fetch;
        window.fetch=async(...args)=>{
          const result=await beforeUpload(...args);
          if(String(args[0]).endsWith('/image')&&JSON.parse(args[1].body).image!==null)
            await new Promise(resolve=>window.finishUpload=resolve);
          return result;
        }""")
    select(js, 1)
    wait("!!window.finishUpload")
    open_ended(js, wait)
    js("finishUpload()")
    wait("OrreryMobileTerminal.composerAttachmentCount()===1")
    assert js("OrreryMobileConversation.reading()")
    assert not js("document.querySelector('.reader-image-thumb')?.offsetHeight")
    # A second selection beginning here must never reach the original draft.
    select(js, 1)
    js("new Promise(resolve=>setTimeout(resolve,100))")
    tap(client, js, '.conversation-find-close')
    wait("!OrreryMobileConversation.reading()")
    assert len(uploads(state)) == 1
    assert js("document.querySelector('#terminal-text').value") == 'Compare these'
    assert js("OrreryMobileTerminal.composerAttachmentCount()") == 1
    wait("!!document.querySelector('.reader-image-thumb')?.offsetHeight")
    assert not any(op in ('prepare', 'commit') for op, _ in state['calls'])


def test_words_of_an_ended_conversation_cannot_be_quoted_to_the_agent_behind_it(talk):
    client, js, wait = talk
    js("""window.pick=id=>{const text=at(id).querySelector('.conversation-text'),range=document.createRange();range.selectNodeContents(text);
      const now=getSelection();now.removeAllRanges();now.addRange(range);document.dispatchEvent(new Event('selectionchange'));
      return Boolean(document.querySelector('.reader-selection-reference'))};
      rows().scrollTop-=700;window.seen=[...rows().querySelectorAll('[data-id]')].find(e=>e.getBoundingClientRect().top>120).dataset.id;0""")
    wait("OrreryMobileTerminal.canReference()&&pick(seen)")
    js("getSelection().removeAllRanges()")
    open_ended(js, wait)
    assert js("[OrreryMobileTerminal.canReference(),pick('o340')]") == [False, False]
    js("box().querySelector('.conversation-find-close').click()")
    wait("!OrreryMobileConversation.reading()&&OrreryMobileTerminal.canReference()")


def test_clearing_the_words_in_an_ended_conversation_stays_in_it(talk):
    client, js, wait = talk
    open_ended(js, wait)
    js("field().focus();type('前の号')")
    wait("!found().hidden&&hits().length===3")
    where = js("rows().scrollTop")
    js("type('')")
    wait("found().hidden")
    time.sleep(.3)
    assert js("[...rows().querySelectorAll(':scope>[data-id]')].every(e=>e.dataset.id.startsWith('o'))&&Boolean(at('o340'))")
    assert js("OrreryMobileConversation.reading()") and abs(js("rows().scrollTop") - where) <= 2
    js("box().querySelector('.conversation-find-close').click()")
    wait("!found().hidden&&hits().length===7&&Boolean(at('m899'))&&!at('o340')")


def test_a_phone_keyboard_searches_plain_words_while_it_composes_them(talk):
    client, js, wait = talk
    js("""OrreryMobileConversation.find();window.compose=v=>{field().value=v;field().dispatchEvent(new InputEvent('input',{bubbles:true,isComposing:true}))};
      compose('よは');compose('余白')""")
    time.sleep(.4)
    assert js("asked.length") == 0
    js("compose('message 7')")
    wait("asked.at(-1)?.[1].words==='message 7'&&hits().length>0")
