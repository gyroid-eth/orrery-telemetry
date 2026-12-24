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
      window.rows=%s;window.revision=2;window.sent=[];window.status=%d;
      window.fetch=async(url,...rest)=>{
        if(url==='/view/stickers/reply'){window.sent.push(JSON.parse(rest[0].body));window.rows=[];window.revision++;
          return reply({status:window.status},window.status);}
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


def unsent(js):
    assert js("document.querySelector('.sticker-deck').open")
    assert js("document.querySelector('.sticker-unsent').textContent") == 'Closed · Not sent'
    assert js("document.querySelector('.sticker-field input').value") == TEXT
    assert js("document.querySelector('.sticker-deck').scrollWidth<=innerWidth")
    note, field = (js("document.querySelector('%s').getBoundingClientRect().%s" % pair)
                   for pair in (('.sticker-unsent', 'bottom'), ('.sticker-field', 'top')))
    assert 0 <= field - note <= 12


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
    assert js("!document.querySelector('.sticker-pill').hidden")
    shot(client, 'folded-%d' % js('innerWidth'))
    js("document.querySelector('[title=\"Open stickers\"]').click()")
    wait("!!document.querySelector('.sticker-field')")
    unsent(js)
    js("document.querySelector('[title=\"Discard reply\"]').click()")
    assert js("!document.querySelector('.sticker-deck').open&&document.querySelector('.sticker-pill').hidden")
    assert js('window.sent.length') == 1


def test_closing_the_sticker_while_writing_keeps_the_words(phone):  # noqa: F811
    client, js, wait, _ = phone
    open_deck(js, wait, 200)
    js("window.rows=[];window.revision++;window.tell()")
    wait("!!document.querySelector('.sticker-unsent')")
    unsent(js)
    assert js('window.sent.length') == 0


def test_a_delivered_reply_closes_as_before(phone):  # noqa: F811
    _, js, wait, _ = phone
    open_deck(js, wait, 200)
    js("document.querySelector('[title=\"Send reply\"]').click()")
    wait("!document.querySelector('.sticker-deck').open&&document.querySelector('.sticker-pill').hidden")
    assert js('window.sent[0].text') == TEXT
