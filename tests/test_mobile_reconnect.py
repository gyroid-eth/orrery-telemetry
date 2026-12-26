"""Read-only recovery on the isolated phone page. No request is sent to a live relay."""
import json
import os
import time

import pytest

from mobile_reader_browser import phone


BENCHMARK = os.getenv('ORRERY_TEST_LINK_TIMINGS') == '1'


def test_old_switch_page_cannot_overwrite_new_poll():
    from test_mobile_history import run
    run(r"""
      El.prototype.getClientRects=()=>[];
      const listeners={};context.addEventListener=(k,f)=>listeners[k]=f;
      reply=async()=>page([ev(1)]);
      const root=C.mount('Vega');body.append(root);await settle();
      context.OrreryMobileTerminal={switchingModel:()=>true};
      let release;
      reply=url=>url.includes('&page=')?new Promise(r=>release=r):page([ev(2)],'a'.repeat(32));
      const old=pollTimer()();await settle();assert.ok(release);
      reply=async()=>page([ev(3)]);
      listeners['reader-reconnect']({type:'reader-reconnect'});await settle();
      assert.deepEqual(ids(root),['3']);
      release(page([ev(1)]));await old;await settle();
      assert.deepEqual(ids(root),['3']);
      assert.equal([...timers.values()].filter(t=>t.ms===5000).length,1);
      C.unmount();
    """)


@pytest.mark.parametrize('mode',['online','change','silent']+(['stall'] if BENCHMARK else []))
def test_reconnect(phone,mode):
    _,js,wait,state=phone
    wait("!!document.querySelector('#terminal-text')")
    js("""(()=>{
      const field=document.querySelector('#terminal-text');
      field.value='Keep my draft';field.dispatchEvent(new Event('input',{bubbles:true}));
      const get=window.fetch;
      window.attempts={snapshot:0,conversation:0};window.arrived={};
      window.down=true;
      window.fetch=async(url,options)=>{
        const kind=String(url).match(/^\\/view\\/(snapshot|conversation)\\?/)?.[1];
        if(!kind)return get(url,options);
        attempts[kind]++;
        if(down){
          if(MODE==='online'||(MODE==='silent'&&kind==='snapshot'))throw TypeError('offline');
          return new Promise((_,reject)=>options.signal.addEventListener('abort',()=>reject(options.signal.reason),{once:true}));
        }
        const response=await get(url,options);
        arrived[kind]??=performance.now()-back;
        return response;
      };
      OrreryMobileAgents.refresh();OrreryMobileConversation.refresh();
    })()""".replace('MODE',json.dumps(mode)))
    wait("attempts.snapshot>0&&attempts.conversation>0")
    time.sleep(25 if mode=='stall' else .15)
    state['events'].append(dict(id='fresh',kind='text',role='assistant',text='New record',ts='2026-01-01T08:47:00Z'))
    js("""window.back=performance.now();window.down=false;
      if(MODE==='online')window.dispatchEvent(new Event('online'));
      if(MODE==='change'){
        Object.defineProperty(navigator.connection,'type',{configurable:true,value:'cellular'});
        navigator.connection.dispatchEvent(new Event('change'));
      }""".replace('MODE',json.dumps(mode)))
    wait("!!document.querySelector('[data-id=fresh]')&&!!arrived.snapshot",35)
    elapsed=js('arrived')
    print(mode,'recovery ms',elapsed,'requests',js('attempts'))
    assert js("document.querySelector('#terminal-text').value")=='Keep my draft'
    assert not any(op=='commit' for op,_ in state['calls'])
    assert elapsed['conversation']<3000 and elapsed['snapshot']<3000


def test_normal_interval_and_hidden_link_changes(phone):
    _,js,wait,state=phone
    js("""window.reads=[];
      const read=window.fetch;
      window.fetch=(url,...args)=>{
        const route=String(url).match(/^\\/view\\/(conversation|snapshot)\\?/);
        if(route)reads.push(route[1]);
        return read(url,...args);
      };
      for(let i=0;i<8;i++)navigator.connection.dispatchEvent(new Event('change'))""")
    time.sleep(13.5 if BENCHMARK else .35)
    assert js('reads')==(['conversation','conversation','snapshot'] if BENCHMARK else [])
    js("""window.reads.length=0;
      Object.defineProperty(document,'hidden',{value:true,configurable:true});
      window.dispatchEvent(new Event('online'));
      Object.defineProperty(navigator.connection,'type',{configurable:true,value:'wifi'});
      navigator.connection.dispatchEvent(new Event('change'))""")
    time.sleep(.35)
    assert js('reads')==[]
