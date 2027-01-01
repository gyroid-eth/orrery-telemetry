"""Real touch input in the tablet home and Reader, using synthetic local data."""
import base64
import json
import os
from pathlib import Path

import pytest

from mobile_reader_browser import phone
from test_mobile_graph_updates import graph


def shot(client, name):
    if folder := os.environ.get('TABLET_RESIZE_SHOTS'):
        Path(folder).mkdir(parents=True, exist_ok=True)
        image = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        (Path(folder) / (name + '.png')).write_bytes(base64.b64decode(image['data']))


def controls(client, js):
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    js("""window.q=s=>document.querySelector(s);
        window.box=s=>q(s).getBoundingClientRect();
        window.grip=q('.tablet-grip');
        window.restore=q('.tablet-restore');
        window.size=()=>innerWidth>innerHeight?box('#terminal-sheet').width:box('#terminal-sheet').height;
        window.key=k=>grip.dispatchEvent(new KeyboardEvent('keydown',{key:k,bubbles:true}));""")

    def touch(kind, pos=None, selector='.tablet-grip'):
        points = []
        if kind in ('Start','Move'):
            x,y = js(f"(()=>{{const r=box('{selector}');return [r.x+r.width/2,r.y+r.height/2]}})()")
            if pos is not None:
                if js('innerWidth>innerHeight'):
                    x = pos
                else:
                    y = pos
            points = [dict(x=x,y=y,id=1)]
        client.call('Input.dispatchTouchEvent',type='touch'+kind,touchPoints=points)

    return touch


@pytest.mark.parametrize("phone", [(1112, 834), (834, 1112)], indirect=True)
def test_graph_pans_under_tablet_header_but_fits_below_it(phone):
    client, js, wait, state = phone
    client.call('Emulation.setSafeAreaInsetsOverride', insets={'top': 24, 'topMax': 24})
    controls(client, js)
    graph(js, wait, state, 6)
    wait("box('header').top===24 && box('#net').top===0")
    js("""const n=testNetwork;
        [...n.map.values()].forEach((g,i)=>{g.x=150;g.y=i*210});
        OrreryNetworkCore.paint(n.map,n.elements,n.params.NSIZE);
        n.userView=false;n.fit();
        window.topRing=()=>Math.min(...[...document.querySelectorAll('#gsvg .ring')]
            .map(r=>r.getBoundingClientRect().top))""")
    assert js("topRing() >= box('header').bottom")
    x = js("box('.mobile-brand').right+3")
    assert js(f"!!document.elementFromPoint({x},54).closest('#gsvg')")
    for kind, y in [('Start', 54), ('Move', 120), ('End', None)]:
        points = [dict(x=x, y=y, id=1)] if y else []
        client.call('Input.dispatchTouchEvent', type='touch'+kind, touchPoints=points)
    wait("testNetwork.userView")
    js("testNetwork.fit()")
    assert js("topRing() >= box('header').bottom")


@pytest.mark.parametrize("phone", [(1180,820)], indirect=True)
def test_grip_scripted_focus_after_input(phone):
    client, js, wait, _ = phone
    touch = controls(client, js)
    wait("q('#terminal-text')&&!q('#terminal-text').disabled")
    js("""window.thickness=()=>getComputedStyle(grip,'::before').width;
        q('#terminal-text').focus();grip.focus({preventScroll:true})""")
    assert js("document.activeElement===grip && thickness()==='3px'")
    client.call('Input.dispatchKeyEvent', type='keyDown', key='ArrowLeft', code='ArrowLeft')
    client.call('Input.dispatchKeyEvent', type='keyUp', key='ArrowLeft', code='ArrowLeft')
    assert js("thickness()") == '6px'
    touch('Start')
    wait("thickness()==='5px'")
    touch('End')
    wait("thickness()==='3px'")


@pytest.mark.parametrize("phone", [(1180,820),(820,1180)], indirect=True)
def test_resize_restore_reader(phone):
    client, js, wait, state = phone
    touch = controls(client, js)
    wide = js('innerWidth>innerHeight')
    tag = 'land' if wide else 'port'
    assert js("[grip.offsetWidth,grip.offsetHeight]") == ([44,136] if wide else [136,44])
    js("window.markSize=e=>{const s=getComputedStyle(e,'::before');return [s.width,s.height]}")
    assert js("markSize(grip)") == (['3px','48px'] if wide else ['48px','3px'])
    js("window.markColor=e=>getComputedStyle(e,'::before').backgroundColor")
    assert js("markColor(grip)!==markColor(restore)")
    wait("q('#terminal-text')&&!q('#terminal-text').disabled")
    js("""let input=q('#terminal-text');input.value='Keep my draft';
        input.dispatchEvent(new Event('input',{bubbles:true}))""")
    touch('Start')
    touch('Move', 40)
    wait("!q('.tablet-snap').hidden")
    touch('Move', 670)
    wait("q('.tablet-snap').hidden")
    assert js("markSize(grip)") == (['5px','60px'] if wide else ['60px','5px'])
    assert js("markColor(grip)===markColor(restore)")
    touch('End')
    wait("!grip.classList.contains('dragging')")
    wait("Math.abs(size()-510)<3")
    original = js("size()")
    js("""q('#terminal-sheet').setAttribute('data-reader-keyboard','')""")
    wait('grip.hidden')
    js("""q('#terminal-sheet').removeAttribute('data-reader-keyboard')""")
    wait('!grip.hidden')
    assert js('size()') == original
    shot(client, tag+'-split')
    for pos, edge in [(1140,'tablet-folded'),(40,'tablet-panel-only')]:
        touch('Start')
        touch('Move', pos)
        wait("!q('.tablet-snap').hidden")
        js('new Promise(r=>setTimeout(r,180))')
        if edge == 'tablet-panel-only':
            shot(client, tag+'-preview')
        touch('End')
        wait(f"document.body.classList.contains('{edge}')&&document.activeElement===restore")
        assert js("markSize(restore)") == (['6px','66px'] if wide else ['66px','6px'])
        wait("!document.body.classList.contains('tablet-snapping')")
        if edge == 'tablet-panel-only':
            assert js("size()") == 1180
            shot(client, tag+'-full')
        else:
            assert js("getComputedStyle(q('#terminal-sheet')).visibility==='hidden'")
        touch('Start', selector='.tablet-restore')
        touch('End')
        wait("!restore.offsetWidth && !document.body.classList.contains('tablet-snapping')")
        assert js("size()") == original
        assert js("q('#terminal-text').value") == 'Keep my draft'
    shot(client, tag+'-restored')
    assert not state.get('sent')


@pytest.mark.parametrize("phone", [(1180,820),(820,1180)], indirect=True)
def test_folded_reader_reveals_graph_target_and_draft(phone):
    client, js, wait, state = phone
    controls(client, js)
    snapshot = state['snapshot']
    snapshot['agents'].append(dict(snapshot['agents'][0], name='OtherAgent'))
    snapshot['graph']['nodes'] = snapshot['agents']
    js("""OrreryMobileTerminal.close();
        const update=OrreryMobileNetwork.prototype.update;
        OrreryMobileNetwork.prototype.update=function(...args){window.graphTest=this;return update.apply(this,args)};
        document.dispatchEvent(new Event('visibilitychange'))""")
    wait('!!window.graphTest',12)
    js("graphTest.mode='all';graphTest.update("+json.dumps(snapshot)+");OrreryMobileTerminal.open('SampleAgent')")
    wait("q('#terminal-text')&&!q('#terminal-text').disabled&&!!q('.node[data-name=OtherAgent]')")
    js("""window.inputBefore=q('#terminal-text');inputBefore.value='Keep';
        inputBefore.dispatchEvent(new Event('input'));key('ArrowRight')""")
    original = js("size()")
    for target, draft in [('SampleAgent',True), ('OtherAgent',True), ('OtherAgent',False)]:
        if not draft:
            js("inputBefore.value='';inputBefore.dispatchEvent(new Event('input'))")
        js("key('End')")
        wait("document.body.matches('.tablet-folded:not(.tablet-snapping)')")
        js("OrreryStickers.observe({revision:41,count:1,origin_instance:'f'.repeat(32)})")
        wait("q('.reader-bar .sticker-pill')?.offsetWidth===52")
        assert js("""(()=>{
          const more='#home-more', pill='.reader-bar .sticker-pill';
          const hit=s=>{const r=box(s);return q(s).contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))};
          return box(more).right<=box(pill).left && box(more).top===box(pill).top && hit(more) && hit(pill)
        })()""")
        x,y = js("(()=>{const m=q('.node[data-name="+target+"]').getScreenCTM();return [m.e,m.f]})()")
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[dict(x=x,y=y,id=1)])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
        wait("!restore.offsetWidth&&!document.body.matches('.tablet-folded,.tablet-snapping')")
        assert js("size()") == original
        if draft:
            assert js("OrreryMobileTerminal.current()==='SampleAgent'&&inputBefore===q('#terminal-text')&&inputBefore.value==='Keep'")
            if target == 'OtherAgent':
                assert js("!!q('.reader-toast.on')?.offsetWidth")
        else:
            wait("OrreryMobileTerminal.current()==='OtherAgent'")


def test_tablet_keyboard_and_rotation(phone):
    client, js, wait, _ = phone

    def resize(w,h):
        client.call('Emulation.setDeviceMetricsOverride',width=w,height=h,deviceScaleFactor=2,mobile=True)
        wait(f"innerWidth==={w} && innerHeight==={h}")

    resize(1180,820)
    wait("document.querySelector('.tablet-grip')?.offsetWidth")
    touch = controls(client, js)
    js("key('ArrowRight')")
    wait("size()===590")
    touch('Start')
    touch('Move', 810)
    wait("size()<400")
    touch('Cancel')
    wait("size()===590")
    assert js("!grip.classList.contains('dragging')")
    js("key('Home')")
    wait("!restore.hidden")
    js("restore.click();key('End')")
    wait("document.body.classList.contains('tablet-folded')")
    js("restore.click()")
    wait("size()===590")
    touch('Start')
    touch('Move', 470)
    resize(820,1180)
    touch('Cancel')
    wait("grip.getAttribute('aria-orientation')==='horizontal'")
    js("key('ArrowDown')")
    wait("size()===684")
    resize(390,844)
    wait("!grip.offsetWidth&&size()===844")
    resize(1180,820)
    wait("grip.offsetWidth===44&&size()===590")
    js("OrreryMobileTerminal.close()")
    wait("box('.mobile-sidebar').width===354")
    touch('Start')
    touch('Move', 230)
    wait("!q('.tablet-snap').offsetWidth && box('#orbit-entry').top >= box('.mobile-brand').bottom")
    touch('End')
    assert js("box('#graph-panel').width") == 340
    js("key('Home')")
    wait("!document.body.classList.contains('tablet-snapping')")
    wait("box('.mobile-sidebar').width===1144")
    js("restore.click()")
    wait("!document.body.classList.contains('tablet-snapping')")
    touch('Start')
    touch('Move', 990)
    touch('End')
    wait("box('.mobile-sidebar').width===354")
    js("q('#tablet-trees').click();key('ArrowLeft')")
    wait("box('.mobile-sidebar').width===378")
    js("q('#tablet-fold').click();restore.click()")
    wait("box('.mobile-sidebar').width===378&&!q('.wt-view').hidden")
