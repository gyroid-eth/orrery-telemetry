"""3D annotations in the actual relay UI with the shared bridge supplied by VISUAL_BRIDGE."""
import base64
import math
import os
from pathlib import Path
import time

import pytest
from mobile_reader_browser import phone
from test_mobile_visual import open_file, tap


def plate():
    lines=[]
    for i in range(64):
        x,y=math.cos(i*math.pi/32),math.sin(i*math.pi/32)
        for z in (0,4):
            for r in (4,14/max(abs(x),abs(y))):
                lines.append(f'v {r*x} {r*y} {z}')
    for i in range(0,256,4):
        j=(i+4)%256
        for a,b in ((1,2),(2,4),(4,3),(3,1)):
            lines.append(f'f {i+a} {i+b} {j+b} {j+a}')
    return ('\n'.join(lines)+'\n').encode()


@pytest.mark.parametrize('phone',[{'block_quota':True}],indirect=True)
@pytest.mark.parametrize('kind',['distance','bore','section','slice','span'])
def test_measure_touch(phone,kind):
    client,js,wait,state=phone
    client.call('Emulation.setDeviceMetricsOverride',width=374,height=810,deviceScaleFactor=1,mobile=True)
    open_file(phone,'plate.obj',kind='mesh',format='obj',mesh_version='b'*64,
              data=base64.b64encode(plate()).decode())
    wait("!!q('.conversation-preview-add-mesh-note')")
    wait("!!q('.mesh-hole')")
    assert js("document.querySelectorAll('.mesh-span').length===3")
    def frames():
        js('new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))')

    def picture(name):
        frames()
        path=os.getenv('MESH_SCREEN_'+name.upper())
        if path:
            Path(path).write_bytes(base64.b64decode(client.call('Page.captureScreenshot')['data']))

    picture('switch')
    if kind=='section':
        tap(phone,'.conversation-preview-add-mesh-note')
        tap(phone,'.mesh-slice')
    frames()
    x,y,s=js("""(()=>{const r=q('.conversation-preview-body canvas').getBoundingClientRect();
      return [r.x+r.width/2,r.y+r.height/2,Math.min(r.width,r.height)]})()""")

    def touch(event,*offsets):
        client.call('Input.dispatchTouchEvent',type='touch'+event,
                    touchPoints=[dict(id=i+1,x=x+dx,y=y+dy) for i,(dx,dy) in enumerate(offsets)])
        time.sleep(.05)

    def pick(u,v=0):
        touch('Start',(u,v))
        touch('End')
        frames()

    if kind=='section':
        tap(phone,'[aria-label="Return to original 3D view"]')
    before=client.call('Page.captureScreenshot')['data']
    touch('Start',(0,0))
    touch('Move',(22,-12))
    touch('Move',(46,-22))
    touch('End')
    frames()
    assert client.call('Page.captureScreenshot')['data']!=before
    if kind=='section':
        tap(phone,'.mesh-slice')
    touch('Start',(-30,0))
    touch('Start',(-30,0),(30,0))
    touch('Move',(-45,0),(45,0))
    touch('End')
    frames()
    assert not js("q('.mesh-pin')||q('.doc-comment-popover:not([hidden])')")
    if kind=='slice':
        tap(phone,'.mesh-slice')
        wait("q('.mesh-section-view').getAttribute('aria-busy')==='false'")
        tap(phone,'.mesh-aim')
        px,py=js("""(()=>{const r=q('[aria-label="Move on contour"]').getBoundingClientRect();
            return [r.left+r.width/2,r.top+r.height/2]})()""")
        for width in (26,69):
            touch('Start',(px-x,py-y))
            touch('Move',(px-x+width,py-y))
            touch('End')
            tap(phone,'[aria-label="Set point"]')
        wait("!!q('.mesh-distance')")
        assert float(js("q('.mesh-distance + span').textContent"))==pytest.approx(10,abs=.1)
        picture('slice')
        tap(phone,'[aria-label="Return to original 3D view"]')
        tap(phone,'.mesh-slice')
        wait("!!q('.mesh-distance')&&q('.mesh-section-view').getAttribute('aria-busy')==='false'")
        label,needle='Check wall','Slice Z = 2'
        assert js("q('.mesh-context').clientHeight>150&&q('.mesh-section-view').clientHeight>150")
        # Commenting from Scan must still capture the original section.
        tap(phone,'[aria-label="Return to original 3D view"]')
    elif kind=='span':
        tap(phone,'.mesh-span')
        label,needle='Check width','X span'
    elif kind=='section':
        tap(phone,'[aria-label="Change section axis"]')
        wait("q('.mesh-level input').title==='X = 0'")
        x,y,s=js("""(()=>{const r=q('.mesh-section-view').getBoundingClientRect();
          return [r.x+r.width/2,r.y+r.height/2,Math.min(r.width,r.height)]})()""")
        pick(.24*s)
        label,needle='Widen this web','Section plane X = 0'
    else:
        tap(phone,'.mesh-more')
        tap(phone,'[aria-label="View from +Z"]')
        wait("q('.mesh-views').inert")
        if kind=='distance':
            tap(phone,'.mesh-aim')
            pick(-.19*s,60)
            wait("q('.mesh-pin')?.textContent==='A'")
            pick(.19*s,60)
            label,needle='Check spacing','Straight-line distance'
        else:
            pick(4*.44*s/math.sqrt(396)+2)
            label,needle='Keep center. Bore to 9 mm','Circular rim fit'
    if kind!='section':
        wait("!q('.mesh-comment').hidden")
        assert js("!q('.doc-comment-popover:not([hidden])')")
        if kind in ('distance','bore'):
            picture('points' if kind=='distance' else 'scan')
        tap(phone,'.mesh-comment')
    wait("!q('.doc-comment-popover').hidden")
    if kind=='slice':
        assert js("!q('.mesh-section-view').hidden&&q('.mesh-context').clientHeight>0")
    tap(phone,'.doc-comment-input')
    client.call('Input.insertText',text=label)
    tap(phone,'.doc-comment-popover [title=Save]')
    wait("q('.doc-comment-popover').hidden&&!!q('.mesh-pin')")
    if kind=='bore':
        tap(phone,'.mesh-more')
        tap(phone,'.conversation-mesh-fit')
    if kind!='slice':
        picture(kind)
    if kind=='distance':
        assert js("!!q('.mesh-distance')&&document.querySelectorAll('.mesh-pin').length===2")
    if kind=='bore':
        assert js("!!q('.conversation-preview-body polygon')")
    tap(phone,'.conversation-preview-close')
    wait("!!q('.pin-line')")
    tap(phone,'.conversation-chip.previewable')
    wait("!!q('.mesh-pin')")
    if kind in ('distance','slice','span'):
        wait("!!q('.mesh-distance')")
        if kind=='span':
            assert js("q('.mesh-distance + span').textContent")=='X 28'
    if kind=='bore':
        wait("!!q('.conversation-preview-body polygon')")
    if kind in ('section','slice'):
        tap(phone,'.mesh-pin')
        wait("!q('.mesh-section-view').hidden&&q('.mesh-context').clientHeight>0&&q('.mesh-section-view').getAttribute('aria-busy')==='false'")
        tap(phone,'.doc-comment-popover [title=Save]')
        wait("q('.doc-comment-popover').hidden")
    tap(phone,'.conversation-preview-close')
    wait("!!q('.pin-line')")
    tap(phone,'#terminal-review')
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert all(s in state['draft'] for s in [needle,label,'no units specified','Frame: ']),state['draft']
    wait("!!q('.reader-receipt.accepted')")
