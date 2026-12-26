import json
import os

import pytest

from mobile_reader_browser import phone

SAMPLES = [
    'サンプルの保存先を確認します。/Users/example/Sample Projects/demo/notes/index.txt',
    'See this report https://example.test/dashboard/history/items?session=abc1234567890',
    '確認してください ' + '01abcDEF' * 9,
    '短い文',
    'Ordinary English sentences should wrap between words even on narrow screens.',
    '改行を残す。\n- list item\n```sh\necho test\n```',
]
REFERENCE='Reference: SampleAgent · assistant\nRecorded message: question\n> Prior question\n\n'+SAMPLES[0]


def measure(js, selector="[data-id^=wrap] .conversation-text"):
    return js("""(() => Array.from(document.querySelectorAll('TARGET'), el => {
      const r=document.createRange();r.selectNodeContents(el);
      const lines=new Map(),box=el.getBoundingClientRect();
      for(const rect of r.getClientRects()){
        if(!rect.width)continue;
        const key=Math.round(rect.bottom);
        lines.set(key,Math.max(lines.get(key)||0,rect.right));
      }
      return [r.toString(),box.width,Array.from(lines.values(),x=>Math.round(box.right-x))];
    }))()""".replace("TARGET",selector))


@pytest.mark.parametrize('width',[360,800,1500])
def test_user_bubble_wrap(phone,width):
    client,js,wait,state=phone
    state['events'].extend(dict(id=f'wrap{i}',kind='text',role='user',text=t,ts='')
                           for i,t in enumerate(SAMPLES))
    state['events'].append(dict(id='quoted',kind='text',role='user',text=REFERENCE,ts='',
                                files=[dict(kind='image',label='Chart.png',ref='a'*32)]))
    wait("!!document.querySelector('[data-id=quoted]')",10)
    client.call('Emulation.setDeviceMetricsOverride',width=width,height=960,deviceScaleFactor=1,mobile=True)
    js("document.fonts.ready.then(()=>new Promise(done=>requestAnimationFrame(()=>done(true))))")
    js("window.wrapSample=document.querySelector('[data-id=wrap0] .conversation-text').textContent")
    js("OrreryMobileConversation.beginPending(wrapSample,null,null,true);true")
    wait("!!document.querySelector('.conversation-pending .conversation-text')")
    js("window.withQuote=document.querySelector('[data-id=quoted] .conversation-reference-body .conversation-text').textContent")
    js("window.quotedInput='Reference: SampleAgent · assistant\\nRecorded message: question\\n> Prior question\\n\\n'+withQuote")
    js("OrreryMobileConversation.beginPending(quotedInput,null,null,true);true")
    wait("!!document.querySelector('.conversation-pending .conversation-reference-body .conversation-text')")
    assert js("""(() => {
      const el=document.querySelector('[data-id=wrap4] .conversation-text'),r=document.createRange();
      for(const m of el.textContent.matchAll(/[A-Za-z]+/g)){
        r.setStart(el.firstChild,m.index);r.setEnd(el.firstChild,m.index+m[0].length);
        if(r.getClientRects().length!==1)return false;
      }
      return true;
    })()""")
    for theme in ('dark','light'):
        js(f"document.documentElement.dataset.colorTheme='{theme}'")
        rows=measure(js)
        assert [r[0] for r in rows]==SAMPLES
        assert measure(js,'.conversation-pending:not(.conversation-has-reference) .conversation-text')[0][2]==rows[0][2]
        quoted=measure(js,'[data-id=quoted] .conversation-reference-body .conversation-text')
        assert quoted[0][0]==SAMPLES[0] and all(-2<=gap<=17 for gap in quoted[0][2][:-1])
        assert measure(js,'.conversation-pending .conversation-reference-body .conversation-text')[0][2]==quoted[0][2]
        assert rows[3][1]<100
        for value,_,gaps in rows[:3]:
            assert all(-2<=gap<=17 for gap in gaps[:-1]),(value,gaps)
        assert all(min(gaps,default=0)>=-2 for _,_,gaps in rows)


DEMO_PATHS = [
    r'C:\Users\Sample Person\Secret\doc.txt',
    '/tmp/Acme Corp/report.md',
    '/Users/Sample Person/Sample Projects/demo/notes/index.txt',
    '/mnt/c/Users/Sample Person/Sample Projects/demo/file.txt',
    '/home/example/Sample Projects/demo/index.txt',
]


def test_mobile_demo_wrap(phone):
    if not os.getenv('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    _,js,wait,state=phone
    state['events'].extend(dict(id=f'mask{i}',kind='text',role='user',text=t,ts='')
                           for i,t in enumerate(DEMO_PATHS))
    wait("!!document.querySelector('[data-id=mask4]')",10)
    state['demo']=dict(version=1,supported=True,on=True,identity=dict(users=['Sample Person'],hosts=[]),words=['Acme Corp'])
    js("OrreryMobileDemo.refresh()")
    wait("document.documentElement.dataset.demoSync==='ready'&&window.OrreryDemo?.known")
    selector='[data-id^=mask] .conversation-text'
    for locations in (False,True):
        if locations:
            js("""OrreryDemo.project=OrreryDemoMask.create({users:['Sample Person'],words:['Acme Corp'],hideLocations:true}).project;
                  OrreryDemo.maskContent(document.body)""")
        expected=js(json.dumps(DEMO_PATHS)+'.map(t=>OrreryDemo.mask(t))')
        assert expected[0]!=DEMO_PATHS[0] and expected[1]!=DEMO_PATHS[1]
        assert [r[0] for r in measure(js,selector)]==expected
    js("OrreryDemo.refresh({on:false})")
    assert [r[0] for r in measure(js,selector)]==DEMO_PATHS
