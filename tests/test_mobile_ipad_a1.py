"""Tablet home shares the phone actions without replacing Orbit."""
import pytest

from mobile_reader_browser import phone


@pytest.mark.parametrize("phone", [(1180, 820)], indirect=True)
def test_message_reopens_same_reader_but_keeps_refused_switch(phone):
    _, js, wait, _ = phone
    js("""window.q=s=>document.querySelector(s);
        window.reader=q('#terminal-sheet');window.message=q('#message-sheet')""")
    wait("reader.open && !reader.matches(':modal') && !!q('#terminal-text')")
    js("""window.draft=q('#terminal-text');
        draft.value='Unsent';draft.dispatchEvent(new Event('input'));
        message.showModal();
        OrreryMobileTerminal.mail({source:'SampleAgent',target:'OtherAgent'});
        window.buttons=message.querySelectorAll('.terminal-mail-person .terminal-entry')""")
    assert js("buttons.length===2 && [...buttons].every(b=>!b.disabled)")
    js("buttons[1].click()")
    assert js("message.matches(':modal') && OrreryMobileTerminal.current()==='SampleAgent'")
    assert js("q('#terminal-text')===draft && draft.value==='Unsent'")
    js("buttons[0].click()")
    assert js("!message.open && reader.open && !reader.matches(':modal')")
    assert js("OrreryMobileTerminal.current()==='SampleAgent' && q('#terminal-text')===draft && draft.value==='Unsent'")


@pytest.mark.parametrize("phone", [(1180, 820), (820, 1180)], indirect=True)
def test_tablet_panels(phone):
    _, js, wait, _ = phone
    js("""window.q=s=>document.querySelector(s);
        window.rect=s=>q(s).getBoundingClientRect();
        window.tap=s=>q(s).click();
        OrreryMobileTerminal.close();
        OrreryStickers.observe({revision:41,count:12,origin_instance:'f'.repeat(32)})""")
    wait("q('#tablet-tabs .auto-slot')?.offsetWidth===52")
    assert js("""!rect('#home-tabs').height && rect('#net').top===0 &&
        rect('#orbit-entry').bottom<=rect('header').bottom &&
        rect('.mobile-brand').right<rect('#orbit-entry').left &&
        (innerWidth>innerHeight ? rect('.mobile-sidebar').width===354 :
        rect('#net').bottom<=rect('.mobile-sidebar').top)""")
    js("tap('#tablet-trees')")
    wait("rect('.mobile-sidebar .wt-view').height>0")
    assert js("getComputedStyle(q('#net')).visibility==='visible'&&!rect('#activity').height")
    js("tap('#tablet-fold')")
    assert js("""!rect('.wt-view').width && rect('#tablet-fold').width>=44 &&
        rect('#home-more').right<=rect('.auto-slot').left""")
    js("tap('#tablet-fold');tap('#entry-work')")
    wait("!!q('#orbit-detail .person-row')")
    js("tap('#orbit-detail .person-row')")
    wait("q('#terminal-sheet').open && rect('.reader-bar .auto-slot').width===52")
    assert js("""innerWidth>innerHeight ? rect('#net').right<=rect('#terminal-sheet').left &&
        Math.abs(rect('#terminal-sheet').width-614)<1 :
        rect('#net').bottom<=rect('#terminal-sheet').top""")
    js("tap('.reader-bar .terminal-close')")
    wait("rect('.wt-view').height>0 && !!q('#tablet-tabs .auto-slot')")
    js("tap('#tablet-activity');tap('#usage-strip')")
    wait("q('#usage-sheet').open")
    js("history.back()")
    wait("!q('#usage-sheet').open && rect('#activity').height>0")


@pytest.mark.parametrize("phone", [{"agent_fields": {"act_state": "question"}}], indirect=True)
def test_attention_reveals_tablet_activity(phone):
    client, js, wait, state = phone
    js("""window.q=s=>document.querySelector(s);
        window.tap=s=>q(s).click();
        OrreryMobileTerminal.close()""")
    client.call("Emulation.setDeviceMetricsOverride", width=1180, height=820,
                deviceScaleFactor=2, mobile=True)
    wait("q('#tablet-tabs').offsetWidth>0 && !!q('.attention-row')")
    for opener, panel in (("#home-more", "#home-menu"), ("#entry-open", "#orbit-controls")):
        for folded in (False, True):
            js("tap('#tablet-trees')")
            if folded:
                js("tap('#tablet-fold')")
            assert js("!q('.wt-view').hidden && !q('.attention-row').offsetWidth")
            js(f"tap('{opener}')")
            wait(f"q('{panel} .home-needs')?.offsetWidth>0")
            js(f"tap('{panel} .home-needs')")
            assert js("""q('#tablet-fold').getAttribute('aria-expanded')==='true' &&
                q('#tablet-activity').getAttribute('aria-pressed')==='true' &&
                q('.wt-view').hidden && q('#activity').offsetHeight>0 &&
                q('.attention-row').offsetWidth>0 && q('.attention-row').offsetHeight>0""")
    assert not state.get('sent')


@pytest.mark.parametrize("phone", [(1180, 820), (820, 1180), (390, 844)], indirect=True)
def test_reader_orbit_gestures(phone):
    client, js, wait, state = phone
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    js("""window.sheet=document.querySelector('#terminal-sheet');
        window.svg=document.querySelector('#gsvg');
        window.graphView=()=>svg.getAttribute('viewBox').split(' ').map(Number);
        window.pick=()=>svg.querySelector('.node[data-name]');
        window.tapped='';
        const activate=OrreryMobileNetwork.prototype.activateNode;
        OrreryMobileNetwork.prototype.activateNode=function(n,...args){
          window.tapped=n;return activate.call(this,n,...args);
        }""")
    if js('innerWidth') == 390:
        assert js("sheet.matches(':modal')")
        return
    wait("sheet.open&&!sheet.matches(':modal')&&!!pick()")
    assert js("""(()=>{
      const header=document.querySelector('body > header'),usage=header.querySelector('#usage-strip');
      const allowed=(...targets)=>usage.dispatchEvent(Object.assign(
        new Event('touchstart',{bubbles:true,cancelable:true}),{touches:targets.map(target=>({target}))}));
      return allowed(usage)&&allowed(usage,sheet)&&!allowed(usage,header)&&!allowed(usage,svg);
    })()""")
    js('new Promise(resolve=>setTimeout(resolve,300))')
    x, y = js("(()=>{let r=svg.getBoundingClientRect();return [r.x+70,r.y+70]})()")

    def touch(kind, *points):
        client.call("Input.dispatchTouchEvent", type="touch"+kind,
                    touchPoints=[dict(x=a, y=b, id=i+1) for i,(a,b) in enumerate(points)])

    before = js("graphView()")
    touch("Start", (x,y), (x+80,y))
    touch("Move", (x-12,y), (x+92,y))
    touch("End")
    zoom = js("graphView()")
    assert zoom[2] != before[2]
    touch("Start", (x,y))
    touch("Move", (x+20,y+16))
    touch("End")
    assert js("graphView()")[:2] != zoom[:2]
    point = js("(()=>{const m=pick().getScreenCTM();return [m.e,m.f]})()")
    touch("Start", point)
    touch("End")
    wait("tapped==='SampleAgent'&&sheet.open")
    for w,h in [(390,844), (1180,820)]:
        client.call('Emulation.setDeviceMetricsOverride',width=w,height=h,deviceScaleFactor=2,mobile=True)
        wait("sheet.open&&sheet.matches(':modal')==="+str(w==390).lower())
        assert js("OrreryMobileTerminal.current()") == 'SampleAgent'
    js("svg.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
    wait("!sheet.open")


@pytest.mark.parametrize("phone", [(1180, 820), (820, 1180)], indirect=True)
def test_orbit_preserves_reader_draft(phone):
    client, js, wait, state = phone
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    import json
    state['images'] = True
    snapshot = state['snapshot']
    snapshot['agents'].append(dict(snapshot['agents'][0], name='OtherAgent'))
    snapshot['graph']['nodes'] = snapshot['agents']
    js('''OrreryMobileTerminal.close();
        window.q=s=>document.querySelector(s);
        const update=OrreryMobileNetwork.prototype.update;
        OrreryMobileNetwork.prototype.update=function(...args){window.networkForTest=this;return update.apply(this,args)};
        document.dispatchEvent(new Event('visibilitychange'))''')
    wait('!!window.networkForTest',12)
    js("networkForTest.mode='all';networkForTest.update("+json.dumps(snapshot)+");OrreryMobileTerminal.open('SampleAgent')")
    wait("q('#terminal-image-add')&&!q('#terminal-image-add').hidden&&!!q('.node[data-name=OtherAgent]')", 12)
    js('''window.originalText=q('#terminal-text');
        originalText.value='Unsent';originalText.dispatchEvent(new Event('input'));
        const files=new DataTransfer();
        files.items.add(new File([Uint8Array.from([137,80,78,71])],'image.png',{type:'image/png'}));
        const file=q('#terminal-image-file');file.files=files.files;file.dispatchEvent(new Event('change'))''')
    wait("!!q('.reader-image-remove')&&!OrreryMobileTerminal.attachmentBusy()")
    js('''window.taps=[];
        const activate=OrreryMobileNetwork.prototype.activateNode;
        OrreryMobileNetwork.prototype.activateNode=function(n,...rest){taps.push(n);return activate.call(this,n,...rest)}''')

    def tap(name):
        x,y = js("(()=>{const m=q('.node[data-name="+name+"]').getScreenCTM();return [m.e,m.f]})()")
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[dict(x=x,y=y,id=1)])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
        wait("taps.at(-1)==='"+name+"'")

    wait("OrreryMobileTerminal.composerAttachmentCount()===1")
    js("window.beforeTap=q('#terminal-text')")
    for name in ('SampleAgent', 'OtherAgent'):
        tap(name)
        assert js("[OrreryMobileTerminal.current(),beforeTap===q('#terminal-text'),q('#terminal-text')?.value,OrreryMobileTerminal.composerAttachmentCount()]")==['SampleAgent',True,'Unsent',1]
    js('''taps.length=0;q('.reader-image-remove').click();
        q('#terminal-text').value='';q('#terminal-text').dispatchEvent(new Event('input'))''')
    tap('OtherAgent')
    wait("OrreryMobileTerminal.current()==='OtherAgent'")
    assert not any(op in ('prepare','commit') for op,_ in state['calls'])
