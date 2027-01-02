"""Real phone page: a sticker reply can carry images and files, stored the way the Reader stores them."""
import json
import os
import time

import pytest

from mobile_reader_browser import phone  # noqa: F401
from test_mobile_preview import png
from test_sticker_swipe_browser import CARD, Deck

IMAGE = "[image: '/workspace/.orrery-input-images/" + 'a'*32 + ".png']"
FILE = "[file: '/workspace/.orrery-input-files/" + 'b'*32 + ".md']"
READY = CARD + ".querySelector('.sticker-parcel .sticker-notice,.upload-row')===null"


def start(phone, **options):  # noqa: F811
    phone[3].update(images=options.pop('images', True), files=options.pop('files', True))
    deck = Deck(phone, **options)
    deck.rest()
    return deck


def choose(deck, kind, *names):
    deck.tap('[title=Attach]')
    deck.wait(READY)
    deck.js("""(()=>{const input=%s.querySelector('[aria-label="Choose a %s"]'),data=new DataTransfer();
      for(const name of %s)data.items.add(new File([Uint8Array.from(%s)],name,{type:name.endsWith('.png')?'image/png':'text/markdown'}));
      input.files=data.files;input.dispatchEvent(new Event('change'));})()""" % (CARD, kind, json.dumps(names), json.dumps(list(png()))))


def attached(deck, count):
    deck.wait(READY + "&&%s.querySelectorAll('.reader-image').length===%d" % (CARD, count))


def uploads(phone):  # noqa: F811
    return [op for op, body in phone[3]['calls'] if op in ('image', 'file') and body.get(op) is not None]


@pytest.mark.parametrize('phone', [(390, 844), (320, 640)], indirect=True)
def test_words_and_files_go_as_one_reply(phone):  # noqa: F811
    deck = start(phone)
    width = deck.js('innerWidth')
    deck.shot(f'attach-empty-{width}')
    deck.write('Like this')
    choose(deck, 'photo', 'layout.png')
    attached(deck, 1)
    deck.shot(f'attach-image-{width}')
    choose(deck, 'file', 'a_very_long_file_name_without_any_spaces_' * 3 + '.md')
    attached(deck, 2)
    deck.shot(f'attach-both-{width}')
    assert deck.js("(()=>{const d=document.querySelector('.sticker-deck');return d.scrollWidth<=d.clientWidth&&[...%s.querySelectorAll('button,label')].every(b=>b.getBoundingClientRect().right<=innerWidth)})()" % CARD)
    deck.swipe(-150, start=(width/2, deck.at('h3')[1]))
    deck.rest()
    assert not deck.js(CARD + ".querySelector('.reader-image')")
    deck.swipe(150)
    deck.rest()
    attached(deck, 2)
    deck.tap('[title="Send reply"]')
    deck.wait('window.sent.length===1')
    assert deck.js('window.sent[0].text') == f'Like this {IMAGE} {FILE}'
    assert uploads(phone) == ['image', 'file']


def test_an_image_alone_can_be_sent_and_turns_ok_off(phone):  # noqa: F811
    deck = start(phone, count=1)
    choose(deck, 'photo', 'layout.png')
    attached(deck, 1)
    assert deck.js(CARD + ".querySelector('.sticker-ok').disabled")
    deck.tap('.sticker-ok')
    choose(deck, 'photo', 'second.png')
    attached(deck, 2)
    deck.tap('[title="Remove second.png"]')
    attached(deck, 1)
    deck.tap('[title="Send reply"]')
    deck.wait("!document.querySelector('.sticker-deck').open")
    assert deck.js('window.sent.map(s=>s.text)') == [IMAGE]


def test_a_lost_answer_sends_the_same_files_again(phone):  # noqa: F811
    deck = start(phone, count=1, answer=0)
    choose(deck, 'photo', 'layout.png')
    attached(deck, 1)
    deck.tap('[title="Send reply"]')
    deck.wait("document.querySelector('.sticker-notice')?.textContent==='Unconfirmed · Retry'")
    assert deck.js("['Attach','Remove layout.png'].every(t=>%s.querySelector(`[title=\"${t}\"]`).disabled)" % CARD)
    deck.js('window.answer=200')
    deck.tap('[title="Send reply"]')
    deck.wait("!document.querySelector('.sticker-deck').open")
    assert deck.js('JSON.stringify(window.sent[0])===JSON.stringify(window.sent[1])')
    assert uploads(phone) == ['image']


def test_files_stay_when_the_sticker_closes_first(phone):  # noqa: F811
    deck = start(phone, count=1)
    choose(deck, 'photo', 'layout.png')
    attached(deck, 1)
    deck.js('window.rows=[];window.revision++;window.tell()')
    deck.wait("!!document.querySelector('.sticker-unsent')")
    assert deck.js("document.querySelector('.sticker-unsent').textContent") == 'Closed · Not sent'
    attached(deck, 1)
    assert not deck.js(CARD + ".querySelector('[title=\"Copy reply\"]').disabled")


def test_a_sender_that_cannot_take_files_says_so(phone):  # noqa: F811
    deck = start(phone, images=False, files=False)
    deck.tap('[title=Attach]')
    deck.wait("!!%s.querySelector('.sticker-parcel .sticker-notice')" % CARD)
    deck.wait(CARD + ".querySelector('.sticker-parcel').textContent==='Files cannot be attached to this agent now. Text still works.'")
    assert not deck.js(CARD + ".querySelector('[type=file]')")
    deck.shot('attach-unavailable')
    deck.tap('.sticker-ok')
    deck.wait('window.sent.length===1')


@pytest.mark.parametrize('phone,recovery', [
    ((390, 844), 'auto'), ((390, 844), 'retry'), ((390, 844), 'remove'), ((1180, 820), 'auto'),
], indirect=['phone'])
def test_second_sticker_photo_preview_busy(phone, recovery):  # noqa: F811
    second = IMAGE.replace('a'*32, 'b'*32)
    phone[3]['image_paths'] = [marker.split("'")[1] for marker in (IMAGE, second)]
    deck = start(phone, count=1, detail='Pick one: Merge | Wait')
    deck.write('note')
    deck.js("""(()=>{
      const request=window.fetch;
      window.failures=%d;
      window.fetch=async(url,...args)=>{
        if(String(url).endsWith('/terminal/preview')&&document.querySelector('.sticker-parcel .reader-image-thumb')
           &&window.failures-- > 0)return new Response('{"error":"input_unavailable"}',{status:503});
        return request(url,...args);
      };
    })()""" % (1 if recovery == 'auto' else 2))
    choose(deck, 'photo', 'one.png', 'two.png')
    if recovery != 'auto':
        deck.wait(CARD + ".querySelector('.sticker-parcel .sticker-notice')?.textContent.includes('reply without')")
        assert uploads(phone) == ['image']
        assert deck.js('window.sent.length') == 0
        deck.tap('.upload-retry' if recovery == 'retry' else '.upload-row .reader-image-remove')
    expected = [IMAGE] if recovery == 'remove' else [IMAGE, second]
    attached(deck, len(expected))
    deck.tap('.sticker-choice')
    deck.wait('window.sent.length===1')
    assert deck.js('window.sent[0].text') == 'Merge\n\nnote\n\n' + ' '.join(expected)
    assert uploads(phone) == ['image'] * len(expected)


def test_a_failed_upload_keeps_what_was_stored(phone):  # noqa: F811
    phone[3].update(image_error='image_folder_full', image_error_at=2)
    deck = start(phone, count=1)
    choose(deck, 'photo', 'one.png', 'two.png')
    deck.wait(CARD + ".querySelector('.upload-note')?.textContent.includes('already has 50 images')")
    assert deck.js(CARD + ".querySelectorAll('.reader-image-thumb').length") == 1
    deck.tap('[title="Send reply"]')
    assert deck.js('window.sent.length') == 0
    deck.tap('.upload-row .reader-image-remove')
    choose(deck, 'photo', *[f'{n}.png' for n in range(8)])
    deck.wait(CARD + ".querySelector('.sticker-parcel .sticker-notice')?.textContent.includes('up to 8')")
    assert uploads(phone) == ['image', 'image']


@pytest.mark.parametrize('disconnect', [False, True])
def test_a_sticker_from_another_computer_stores_there(phone, disconnect):  # noqa: F811
    deck = start(phone, count=1)
    deck.js("""(()=>{
      const request=window.fetch,prefix='/view/peer-relay/lab',open=XMLHttpRequest.prototype.open;
      XMLHttpRequest.prototype.open=function(method,url,...rest){
        if(url.startsWith(prefix)){url=url.slice(prefix.length);window.relayed.push(url);}
        return open.call(this,method,url,...rest);
      };window.relayed=[];window.rows=[];window.revision++;window.tell();
      const row={key:'9'.repeat(32),revision:4,created:1797900000,name:'SampleAgent',question:'Over there?',detail:'',origin_instance:'e'.repeat(32)};
      window.fetch=async(url,...rest)=>{
        if(!String(url).startsWith(prefix))return request(url,...rest);
        const path=url.slice(prefix.length);window.relayed.push(path);
        if(path==='/view/stickers')return new Response(JSON.stringify({origin_instance:'e'.repeat(32),revision:4,count:1,items:[row],before:null,writable:true}),{headers:{'Content-Type':'application/json'}});
        return request(path,...rest);
      };
      document.querySelector('.sticker-deck').close();
      OrreryStickers.peers([{name:'lab',online:true,stats:{origin_instance:'e'.repeat(32),revision:4,count:1}}]);
    })()""")
    deck.js("document.querySelector('[title=\"Open stickers\"]').click()")
    deck.wait("document.querySelector('.sticker-card h3')?.textContent==='Over there?'")
    deck.rest()
    if disconnect:
        from mobile_reader_browser import hold_image_response
        hold_image_response(deck.js)
    choose(deck, 'photo', 'layout.png')
    if disconnect:
        deck.wait("!!window.releaseImage")
        deck.js("OrreryStickers.peers([{name:'lab',online:false}]);releaseImage()")
        deck.wait("!!document.querySelector('.upload-retry,.sticker-parcel .reader-image:not(.upload-row)')")
        assert deck.js("!!document.querySelector('.upload-retry')")
        deck.js("OrreryStickers.peers([{name:'lab',online:true,stats:{origin_instance:'e'.repeat(32),revision:4,count:1}}])")
        deck.rest()
        previews = "relayed.filter(path=>path==='/view/terminal/preview').length"
        before = deck.js(previews)
        deck.tap('.upload-retry')
        deck.wait(f"{previews}>{before}")
    attached(deck, 1)
    deck.tap('[title="Send reply"]')
    deck.wait('window.sent.length===1')
    assert deck.js('window.sent[0].text') == IMAGE
    assert deck.js("['','/targets','/preview','/image'].every(p=>window.relayed.includes('/view/terminal'+p))")
    time.sleep(.1)


def test_demo_hides_words_in_file_names_and_nothing_stops_working(phone):  # noqa: F811
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    phone[3]['demo'] = dict(version=1, supported=True, on=True, words=['Orchid'], identity=dict(users=['fixture'], hosts=['fixture-host']))
    deck = start(phone)
    deck.js('OrreryMobileDemo.refresh()')
    deck.wait('Boolean(window.OrreryDemo?.on)')
    choose(deck, 'file', 'Orchid-plan.md')
    attached(deck, 1)
    deck.js('new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))')
    assert deck.js("getComputedStyle("+CARD+".querySelector('.reader-attachment-label')).visibility==='visible'")
    assert deck.js(CARD + ".querySelector('.reader-attachment-label').textContent") == '******-plan.md'
    assert 'Orchid' not in deck.js(CARD + '.outerHTML')
    deck.tap('[title="Send reply"]')
    deck.wait('window.sent.length===1')
    assert deck.js('window.sent[0].text') == FILE
