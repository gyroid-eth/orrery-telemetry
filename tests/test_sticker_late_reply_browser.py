"""Real phone page: a written reply stays on screen when its sender closes the sticker first."""
import base64
import json
import os
from pathlib import Path

import pytest

from mobile_reader_browser import phone  # noqa: F401

TEXT = 'Yes, use the second plan and keep the old one until Friday.'


def shot(client, name):
    folder = os.environ.get('ORRERY_SHOT_DIR')
    if folder:
        client.call('Runtime.evaluate', expression='new Promise(d=>setTimeout(d,350))', awaitPromise=True)
        (Path(folder) / f'{name}.png').write_bytes(base64.b64decode(client.call('Page.captureScreenshot', format='png')['data']))


def open_deck(js, wait, status):
    rows = [dict(key='a'*32, revision=2, created=1797900000, name='SampleAgent', color='gold', detail='The build waits for this.',
                 question='Which plan should the build use?', origin_instance='f'*32)]
    js("""(()=>{
      const request=window.fetch.bind(window),reply=(v,status=200)=>new Response(JSON.stringify(v),{status,headers:{'Content-Type':'application/json'}});
      window.rows=%s;window.revision=2;window.sent=[];window.answer=%d;
      window.fetch=async(url,...rest)=>{
        if(url==='/view/stickers/reply'){window.sent.push(JSON.parse(rest[0].body));window.rows=[];window.revision++;
          return reply({status:window.answer},window.answer);}
        if(String(url).startsWith('/view/stickers'))return reply({origin_instance:'f'.repeat(32),revision:window.revision,
          count:window.rows.length,items:window.rows,before:null,writable:true});
        return request(url,...rest);
      };
      document.documentElement.dataset.demoSync='ready';
      window.tell=()=>OrreryStickers.observe({revision:window.revision,count:window.rows.length,origin_instance:'f'.repeat(32)});
      window.tell();
    })()""" % (json.dumps(rows), status))
    js("document.querySelector('[title=\"Open stickers\"]').click()")
    wait("!!document.querySelector('.sticker-field')")
    js("(()=>{const i=document.querySelector('.sticker-field input');i.focus();i.value=%s;i.oninput()})()" % json.dumps(TEXT))


def fail_list_once(js, wait):
    js("""(()=>{
      const request=window.fetch;
      window.reads=0;
      window.fetch=async(url,...args)=>{
        if(url==='/view/stickers'&&++window.reads===1)return new Response('',{status:503});
        return request(url,...args);
      };
      window.revision++;window.tell();
      OrreryStickers.observe=()=>{}; // No further roster updates.
    })()""")
    wait("document.querySelector('.sticker-deck .sticker-count').textContent.includes('Stale')")


@pytest.mark.parametrize('status', [200, 409])
def test_reply_after_failed_list(phone, status):  # noqa: F811
    client, js, wait, _ = phone
    open_deck(js, wait, status)
    fail_list_once(js, wait)
    if status == 200:
        shot(client, 'stale')
    assert js("!document.querySelector('.sticker-field input').disabled")
    js("""document.querySelector('[title="Send reply"]').click()""")
    if status == 409:
        wait("!!document.querySelector('.sticker-unsent')")
        unsent(js)
    else:
        wait("!document.querySelector('.sticker-deck').open")
    assert js('sent.length===1&&sent[0].revision===2&&!!sent[0].operation_id')
    assert js('sent[0].text') == TEXT


@pytest.mark.parametrize('event', ['online', 'visibilitychange', 'timer'])
def test_stale_recovers_without_roster(phone, event):  # noqa: F811
    _, js, wait, _ = phone
    open_deck(js, wait, 200)
    js("window.field=document.activeElement;field.setSelectionRange(3,3)")
    fail_list_once(js, wait)
    if event != 'timer':
        target = 'window' if event == 'online' else 'document'
        js(f"{target}.dispatchEvent(new Event('{event}'))")
    wait("!document.querySelector('.sticker-deck').textContent.includes('Stale')", timeout=6 if event == 'timer' else 1)
    assert js("document.querySelector('.sticker-field input').value") == TEXT
    assert js("document.activeElement===field&&field.selectionStart===3")
    assert js('reads===2&&sent.length===0')


def test_late_list_cannot_reopen_a_sent_sticker(phone):  # noqa: F811
    _, js, wait, _ = phone
    open_deck(js, wait, 200)
    fail_list_once(js, wait)
    js("""(()=>{
      const request=window.fetch;
      window.fetch=(url,...args)=>{
        const old=request(url,...args);
        if(url!=='/view/stickers')return old;
        window.fetch=request;
        return new Promise(resolve=>{window.releaseList=()=>resolve(old)});
      };
      window.dispatchEvent(new Event('online'));
    })()""")
    wait("typeof releaseList==='function'")
    js("""document.querySelector('[title="Send reply"]').click()""")
    wait("!document.querySelector('.sticker-deck').open")
    js("releaseList();new Promise(resolve=>setTimeout(resolve,0))")
    assert js("sent.length===1&&document.querySelector('.sticker-pill').hidden")


@pytest.mark.parametrize('outage', ['offline', 'missing', 'wake', 'restart', 'wrong', 'readonly', 'disconnected',
                                    'delayed', 'attachment', 'choices'])
def test_peer_draft_survives_interruption(phone, outage):  # noqa: F811
    _, js, wait, _ = phone
    js("""(mode=>{
      const real=window.fetch, origin='e'.repeat(32), prefix='/view/peer-relay/lab/view/stickers';
      const row={origin_instance:origin,key:'c'.repeat(32),revision:1,name:'SampleAgent',question:'Approve?',detail:''};
      if(mode==='choices')row.detail='Pick any: Yes | Later';
      window.sent=[];window.down=false;window.writable=true;window.originId=origin;
      window.fetch=async(url,...args)=>{
        if(url==='/view/stickers')return Response.json({revision:0,count:0,items:[],writable:true});
        if(url===prefix+'/reply'){
          sent.push(JSON.parse(args[0].body));return Response.json({status:200});
        }
        if(url===prefix){
          if(down)await new Promise(r=>setTimeout(r,1200));
          if(!originId)throw new TypeError('offline');
          return Response.json({origin_instance:originId,revision:sent.length+1,count:sent.length?0:1,
            items:sent.length?[]:[{...row,origin_instance:originId}],writable});
        }
        return real(url,...args);
      };
      window.peer=online=>OrreryStickers.peers(online===null?[]:[{name:'lab',online,stats:{origin_instance:origin,count:1,revision:1}}]);
      window.launch=()=>document.querySelector('[title="Open stickers"]').click();
      peer(true);launch();
    })(%s)""" % json.dumps(outage))
    wait("!!document.querySelector('.sticker-field input')")
    js("""window.field=document.querySelector('.sticker-field input');field.focus();
          field.value='書きかけ';field.oninput();field.setSelectionRange(2,2)""")
    if outage == 'choices':
        js("new Promise(r=>setTimeout(r,500))")
        js("document.querySelector('.sticker-choice').click()")
    if outage == 'attachment':
        js("""window.uploads=0;OrreryMobileTerminal.store=async(a,p,c,files)=>{uploads+=files.length};
              document.querySelector('.sticker-field [title="Attach"]').click()""")
    if outage == 'delayed':
        js("""(()=>{
          const real=window.fetch;
          window.fetch=(url,...args)=>{
            const old=real(url,...args);
            if(!url.includes('/lab/view/stickers'))return old;
            window.fetch=real;
            return new Promise(r=>{window.releaseOld=()=>r(old)});
          };
          OrreryStickers.observe(null,'lab');window.dispatchEvent(new Event('online'));
        })()""")
        wait("typeof releaseOld==='function'")
    elapsed = js("""(async mode=>{
      if(mode==='restart')document.querySelector('[title="Back to Reader"]').click();
      const start=performance.now();
      if(mode==='restart'){down=true;launch()}
      else{
        if(['wrong','delayed','attachment','choices'].includes(mode))originId='d'.repeat(32);
        if(mode==='readonly')writable=false;
        if(mode==='disconnected')originId=null;
        peer(mode==='missing'?null:false);
        if(mode==='wake')document.dispatchEvent(new Event('visibilitychange'));
        setTimeout(()=>peer(true),1200);
      }
      while(performance.now()-start<2200){
        if(document.querySelector('.sticker-field input:enabled')&&document.querySelector('.sticker-field [title^="Send "]:enabled'))break;
        await new Promise(requestAnimationFrame);
      }
      return performance.now()-start;
    })(%s)""" % json.dumps(outage))
    assert elapsed < 500
    if outage != 'restart':
        assert js("document.activeElement===field&&field.selectionStart===2")
    if outage == 'attachment':
        js("""(()=>{
          const input=document.querySelector('.sticker-parcel [aria-label="Choose a file"]'),data=new DataTransfer();
          data.items.add(new File(['abc'],'sample.md'));input.files=data.files;input.onchange();
        })()""")
        wait("document.querySelector('.sticker-parcel .sticker-notice')?.textContent.includes('Retry')")
        assert js("uploads===0")
        return
    js("""document.querySelector('.sticker-field [title^="Send "]').click()""")
    if outage == 'delayed':
        js("releaseOld()")
    if outage in ('wrong', 'readonly', 'disconnected', 'delayed', 'choices'):
        wait("document.querySelector('.sticker-notice')?.textContent.includes('Retry')")
        assert js('sent.length===0')
        assert js("document.querySelector('.sticker-field input:enabled:read-write').value") == '書きかけ'
        js("""originId='e'.repeat(32);writable=true;document.querySelector('.sticker-field [title^="Send "]').click()""")
    wait('sent.length===1')
    assert js("sent[0].origin_instance==='e'.repeat(32)")
    assert js("sent[0].text") == ('Yes\n\n書きかけ' if outage == 'choices' else '書きかけ')


def test_second_sticker_can_send_while_first_waits(phone):  # noqa: F811
    from test_sticker_swipe_browser import Deck
    d = Deck(phone, count=2, wait_ms=1200)
    elapsed = d.js("""(async()=>{
      const field=()=>document.querySelector('.sticker-card:not(.sticker-loose) input');
      const send=()=>document.querySelector('.sticker-card:not(.sticker-loose) [title="Send reply"]').click();
      field().value='first';field().oninput();send();
      document.querySelector('[title="Next"]').click();
      const start=performance.now();
      while(field().disabled&&performance.now()-start<2200)await new Promise(requestAnimationFrame);
      return performance.now()-start;
    })()""")
    assert elapsed < 500
    d.js("""window.second=document.querySelector('.sticker-card:not(.sticker-loose) input');
            second.focus();second.value='second';second.oninput();second.oncompositionstart()""")
    d.wait('rows.length===1')
    assert d.js('document.activeElement===second&&second.value==="second"')
    d.js("""second.oncompositionend();document.querySelector('[title="Send reply"]').click()""")
    d.wait('sent.length===2')
    assert d.js("sent.map(s=>s.text)") == ['first', 'second']


def test_two_stickers_in_flight_have_independent_receipts(phone):  # noqa: F811
    from test_sticker_swipe_browser import Deck
    d = Deck(phone, count=2, wait_ms=600)
    d.js("""(()=>{
      function send(text){
        const card=document.querySelector('.sticker-card:not(.sticker-loose)');
        const field=card.querySelector('input');field.value=text;field.oninput();
        const button=card.querySelector('[title="Send reply"]');button.click();button.click();
      }
      send('first');document.querySelector('[title="Next"]').click();send('second');
    })()""")
    d.wait("!document.querySelector('.sticker-deck').open")
    assert d.js("sent.map(r=>[r.key[0],r.text])") == [['1', 'first'], ['2', 'second']]
    assert d.js("sent[0].operation_id!==sent[1].operation_id")


def unsent(js):
    assert js("document.querySelector('.sticker-deck').open")
    assert js("document.querySelector('.sticker-unsent').textContent") == 'Closed · Not sent'
    # Every word is on screen, right below the reason.
    assert js("document.querySelector('.sticker-field output').innerText") == TEXT
    assert js("(()=>{const e=document.querySelector('.sticker-field output');return e.scrollWidth<=e.clientWidth&&e.scrollHeight<=e.clientHeight+1})()")
    assert js("document.querySelector('.sticker-deck').scrollWidth<=innerWidth")
    gap = js("(()=>{const at=q=>document.querySelector(q).getBoundingClientRect();return at('.sticker-field').top-at('.sticker-unsent').bottom})()")
    assert 0 <= gap <= 12


@pytest.mark.parametrize('phone', [(390, 844), (320, 640)], indirect=True)
def test_a_refused_reply_stays_and_says_so(phone):  # noqa: F811
    client, js, wait, _ = phone
    open_deck(js, wait, 409)
    js("document.querySelector('[title=\"Send reply\"]').click()")
    wait("!!document.querySelector('.sticker-unsent')")
    unsent(js)
    shot(client, 'refused-%d' % js('innerWidth'))
    js("(()=>{window.copied=null;Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async t=>{window.copied=t}}})})()")
    js("document.querySelector('[title=\"Copy reply\"]').click()")
    wait("document.querySelector('.sticker-unsent').textContent==='Not sent · Copied'")
    assert js('window.copied') == TEXT
    js("document.querySelector('[title=\"Back to Reader\"]').click()")
    wait("!document.querySelector('.sticker-pill').hidden")
    shot(client, 'folded-%d' % js('innerWidth'))
    js("document.querySelector('[title=\"Open stickers\"]').click()")
    wait("!!document.querySelector('.sticker-field')")
    unsent(js)
    js("document.querySelector('[title=\"Discard reply\"]').click()")
    wait("!document.querySelector('.sticker-deck').open&&document.querySelector('.sticker-pill').hidden")
    assert js('window.sent.length') == 1


def test_closing_the_sticker_while_writing_keeps_the_words(phone):  # noqa: F811
    _, js, wait, _ = phone
    open_deck(js, wait, 200)
    js("window.rows=[];window.revision++;window.tell()")
    wait("!!document.querySelector('.sticker-unsent')")
    unsent(js)
    assert js('window.sent.length') == 0


def test_words_that_may_have_arrived_cannot_change(phone):  # noqa: F811
    _, js, wait, _ = phone
    open_deck(js, wait, 503)
    js("document.querySelector('[title=\"Send reply\"]').click()")
    wait("document.querySelector('.sticker-notice')?.textContent==='Unconfirmed · Retry'")
    assert js("(()=>{const i=document.querySelector('.sticker-field input');i.focus();document.execCommand('insertText',false,'x');return i.value})()") == TEXT
    js("window.answer=200;document.querySelector('[title=\"Send reply\"]').click()")
    wait("!document.querySelector('.sticker-deck').open")
    assert js('window.sent.length===2&&window.sent[0].operation_id===window.sent[1].operation_id')


def test_a_delivered_reply_closes_as_before(phone):  # noqa: F811
    client, js, wait, _ = phone
    open_deck(js, wait, 200)
    shot(client, 'writing-%d' % js('innerWidth'))
    js("document.querySelector('[title=\"Send reply\"]').click()")
    wait("!document.querySelector('.sticker-deck').open&&document.querySelector('.sticker-pill').hidden")
    assert js('window.sent[0].text') == TEXT
    shot(client, 'sent-%d' % js('innerWidth'))


def test_demo_hides_the_chosen_words_and_copy_still_works(phone):  # noqa: F811
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    _, js, wait, state = phone
    state['demo'] = dict(version=1, supported=True, on=True, words=['second'], identity=dict(users=['fixture'], hosts=['fixture-host']))
    js('OrreryMobileDemo.refresh()')
    wait('Boolean(window.OrreryDemo?.on)')
    open_deck(js, wait, 409)
    js("document.querySelector('[title=\"Send reply\"]').click()")
    wait("document.querySelector('.sticker-field output')?.innerText===%s" % json.dumps(TEXT.replace('second', '******')))
    js("(()=>{window.copied=null;Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async t=>{window.copied=t}}})})()")
    js("document.querySelector('[title=\"Copy reply\"]').click()")
    wait('window.copied===%s' % json.dumps(TEXT))
