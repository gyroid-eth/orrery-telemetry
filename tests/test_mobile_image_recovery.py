"""Delivery-bound image recovery. No external services or real documents."""
import base64
import hashlib
import json
from unittest.mock import Mock

import pytest

from dashboard import mobile_history as history, mobile_stickers
from mobile_reader_browser import phone  # noqa: F401
from test_mobile_doc_comments import _make_png, _run_node


def test_origin_and_version_are_not_interchangeable():
    sha = hashlib.sha256(b'1').hexdigest()
    assert history._origin({'image_origin': sha}) == {'image_origin': sha}
    for bad in (sha.upper(), sha[:-1], sha+'\n', None, [sha]):
        assert not history._origin({'image_origin': bad})
    image = dict(id='b'*32, kind='image', label='sample.png', image_origin=sha)
    md = history.project_markdown_images([dict(image, target='/sample.png')], ['/sample.png'], str)
    assert md[0]['image_origin'] == sha
    for provider in ('claude', 'codex', 'antigravity', 'dsh', 'hermes'):
        event = history.project_event(dict(id='1', kind='tool', role='assistant', text='read',
                                            step=dict(id='a'*32, phase='call', tool='Read', image=image)),
                                      issue=str, provider=provider)
        assert event['step']['image']['image_origin'] == sha
    client = history.HistoryClient(port=19999)
    ref = client._issue_ref('Example', 'b'*32)
    args = dict(ref=ref, image_version=sha, box=[1, 2, 3, 4])
    client._get = Mock()
    for status in (400, 410, 503):
        for code in ('reference_expired', None):
            client._get.return_value = status, dict(error='reference_expired', code=code)
            with pytest.raises((history.HistoryUnavailable, history.ReferenceExpired)) as err:
                client.image_region('Example', args)
            assert getattr(err.value, 'status', None) == (status if code and status != 503 else None)
    client._get.return_value = 200, dict(ok=True, kind='image-crop', mime='image/png',
                                         image_version=hashlib.sha256(b'2').hexdigest())
    with pytest.raises(history.HistoryUnavailable) as err:
        client.image_region('Example', args)
    assert err.value.code == 'preview_changed'
    with pytest.raises(history.HistoryUnavailable):
        client.image_region('Other', args)
    with pytest.raises(history.ReferenceExpired) as err:
        history.HistoryClient(port=19999).image_region('Example', args)
    assert err.value.status == 410


@pytest.mark.parametrize('route', ['phone', 'peer', 'sticker'])
@pytest.mark.parametrize('reset', ['reload', 'owner', 'relay', 'both', 'eviction'])
def test_relay_lifetime(tmp_path, monkeypatch, route, reset):
    """Issue real phone tokens and replace the relay, upstream IDs, or both."""
    name, digest, original = 'Sample', 'a'*64, 'b'*32
    path = tmp_path/'chart.png'
    path.write_bytes(_make_png())
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    png = dict(ok=True, kind='image', mime='image/png', width=4, height=4, image_version=sha,
               data=base64.b64encode(path.read_bytes()).decode())
    ticket = dict(status=200, name=name, file=str(path), reopen='d'*32, image_origin=digest,
                  mail_instance_id='e'*32, mail_agent_id=1)
    calls = []

    def upstream(url, *, body=None, **kw):
        if url.startswith('/telemetry/conversation?'):
            return 200, dict(ok=True, provider='codex', events=[dict(
                id='sample', kind='text', role='user', ts='2026-01-01', text='Chart',
                references=[dict(id=original, kind='image', label=path.name, image_origin=digest)])])
        if 'image-region' in url:
            if route != 'sticker' and body['ref'] != original:
                return 400, dict(error='reference_expired', code='reference_expired')
            assert body['box'] == [1, 2, 3, 4] and body['image_version'] == sha
            calls.append(body)
            return 200, dict(png, kind='image-crop', crop_width=4, crop_height=4,
                             pixels=[0, 0, 4, 4], orig_width=4, orig_height=4)
        return 200, dict(png)

    def relay():
        client = history.HistoryClient(port=19999)
        client._get = upstream
        client.sticker_file = lambda key: str(path)
        client.sticker_sender = client.sticker_image_check = lambda key: ticket
        return client

    def issue(client):
        if route == 'sticker':
            file = client.preview(name, client.sticker_ref(name, 'f'*32))
            source = client.preview(name, file['expand'])
        else:
            source = client.page(name)['events'][0]['files'][0]
        assert source['image_origin'] == digest
        return source['ref']

    client = relay()
    args = json.loads(json.dumps(dict(ref=issue(client), box=[1, 2, 3, 4], image_version=sha)))
    if reset in ('owner', 'both'):
        original = 'c'*32
    if reset in ('relay', 'both'):
        client = relay()
    elif reset in ('eviction', 'reload') or reset == 'owner' and route == 'sticker':
        monkeypatch.setattr(history, 'MAX_REFS', 1)
        client._issue_ref(name, '9'*32)
    with pytest.raises(history.ReferenceExpired):
        client.image_region(name, args)
    assert client.image_region(name, dict(args, ref=issue(client)))['image_version'] == sha
    assert len(calls) == 1


def test_sticker_must_stay_pending_even_during_read():
    client = history.HistoryClient(port=19999)
    digest = 'e'*64
    ref = client._issue_ref('Example', ('full', 'b'*32, '/sample/chart.png', 'c'*32, digest))
    client._get = Mock(return_value=(200, dict(ok=True)))
    client.sticker_image_check = Mock(side_effect=[dict(status=200, image_origin=digest),
                                                   dict(status=409), dict(status=200, image_origin='d'*64)])
    for _ in range(2):
        with pytest.raises(history.HistoryUnavailable) as err:
            client.image_region('Example', dict(ref=ref, image_version='a'*64))
        assert err.value.code == 'sticker_closed'
    assert client._get.call_count == 1


def test_png_client_limit():
    def header(w, h):
        return dict(kind='image', width=w, height=h,
                    data=base64.b64encode(_make_png(w, h)[:33]).decode())
    _run_node(r"""
const assert=require('node:assert/strict'),js=require('fs').readFileSync('dashboard/mobile/conversation.js','utf8');
const MAX_SIDE=8192,MAX_PIXELS=8000000,MAX_PREVIEW_BYTES=6000000,BASE64=/^[A-Za-z0-9+/]+={0,2}$/;
const [ok,big,tall]=""" + json.dumps([header(4000, 2000), header(4001, 2000), header(1, 8193)]) + r""";
eval(js.slice(js.indexOf('function validImage('),js.indexOf('function imageDelivery('))+
 'assert(pngSource(ok));assert(!pngSource(big)&&pixelLimit(big));assert(!pixelLimit(tall));'+
 'assert(!pixelLimit({...big,data:ok.data}));assert(!pixelLimit({...big,data:big.data.slice(0,-4)+"AAAA"}));');
""")


def open_pins(js, wait, identity, notes):
    js("""OrreryMobileTerminal.close();
        window.savedKey='orrery.mobile.pins.v1:'+""" + json.dumps(identity['mail_instance_id'].replace('-', '')) +
       """+':42';
        localStorage[savedKey]=JSON.stringify({version:'saved',notes:""" + json.dumps(notes) + """});
        OrreryMobileTerminal.open('SampleAgent',""" + json.dumps(identity) + ")")
    # A click before the terminal check has finished is ignored.
    wait("!!document.querySelector('.pin-card')&&!!document.querySelector('#terminal-review:enabled')")


@pytest.mark.parametrize('case', ['valid', 'expired', 'positions', 'wrong-grant', 'closed-before-commit'])
def test_sticker_pin_through_prepare(phone, case):
    _, js, wait, state = phone
    uuid = '12345678-1234-1234-1234-123456789abc'
    identity = dict(mail_instance_id=uuid, mail_agent_id=42)
    instance = mobile_stickers.origin(uuid)
    assert instance != uuid.replace('-', '')
    key, old, fresh, expand, digest, version = (c*n for c,n in zip('abcdef', (32,32,32,32,64,64)))
    row = dict(name='SampleAgent', key=key, revision=1, origin_instance=instance,
               image_origin=digest, file=dict(ref=key))
    image = dict(ok=True, kind='image', mime='image/png', width=4, height=4, image_version=version,
                 data=base64.b64encode(_make_png()).decode())
    checks, crops = [], []

    def paired(url, payload=None):
        if url == '/view/stickers':
            prepared = any(op == 'prepare' for op, _ in state['calls'])
            checks.append(prepared)
            closed = case == 'closed-before-commit' and prepared
            return 200, dict(origin_instance=instance, items=[] if closed else [row])
        if url.endswith('/image-region'):
            crops.append(payload['ref'])
            if case == 'positions':
                return 400, dict(error='preview_changed')
            if case in ('expired', 'wrong-grant') and payload['ref'] == old:
                return 410, dict(code='reference_expired')
            return 200, dict(image, kind='image-crop', orig_width=4, orig_height=4)
        if url.endswith('ref='+key):
            return 200, dict(image, expand=expand)
        if url.endswith('ref='+expand):
            grant = dict(identity, ok=True, ref=fresh, image_origin=digest)
            if case == 'wrong-grant':
                grant['mail_instance_id'] = '0'*32
            return 200, grant
        return 200, image

    state.update(sticker_transport=paired, images=True, live_identity=identity)
    origin = dict(name='SampleAgent', prefix='', owner='orrery.mobile.pins.v1:'+uuid.replace('-', '')+':42',
                  width=4, height=4, sticker=dict(instance=instance, key=key, revision=1, digest=digest))
    note = dict(id='one', path='chart.png', storagePath='chart.png', imageVersion=version, box=[1,2,3,4],
                comment='Check units', source=dict(ref=old, expand=True, origin=origin))
    open_pins(js, wait, identity, [note])
    # The text field is editable before the terminal preview verifies the target.
    wait("!!document.querySelector('#terminal-review:enabled')")
    js("document.querySelector('#terminal-review').click()")
    if case in ('positions', 'wrong-grant'):
        wait("!!document.querySelector('.pin-card .doc-comment-status button')")
        if case == 'wrong-grant':
            assert crops == [old] and not any(op == 'prepare' for op, _ in state['calls'])
            return
        js("window.confirm=()=>true;document.querySelector('.pin-card .doc-comment-status button').click()")
    if case == 'closed-before-commit':
        wait("document.body.innerText.includes('Draft or recipient changed')")
        assert js("!!localStorage[savedKey]")
    else:
        wait("!!document.querySelector('.reader-receipt.accepted')")
    assert checks[-1] and crops == ([old, fresh] if case == 'expired' else [old])
    assert sum(op == 'prepare' for op, _ in state['calls']) == 1
    assert sum(op == 'commit' for op, _ in state['calls']) == (case != 'closed-before-commit')


def test_same_path_boxes_are_grouped_by_image_version(phone):
    _, js, wait, state = phone
    identity = dict(mail_instance_id='a'*32, mail_agent_id=42)
    image = dict(ok=True, kind='image', mime='image/png', width=4, height=4,
                 data=base64.b64encode(_make_png()).decode())
    state.update(live_identity=identity, previews={'a'*32:dict(image,image_version='a'*64),
                  'b'*32:dict(image,image_version='b'*64), 'c'*32:image})
    notes = [dict(id=str(i), path='chart.png', storagePath='chart.png', source=dict(ref=c*32),
                  imageVersion=c*64, box=[i*1000,100,5000,9000], comment='Check') for i,c in enumerate('abac')]
    open_pins(js, wait, identity, notes)
    wait("document.querySelectorAll('.pin-group .pin-preview img').length>=2")
    assert js("""[...document.querySelectorAll('.pin-group .pin-preview')].map(el=>[
       !!el.querySelector('img'),[...el.querySelectorAll('.pin-box')].map(box=>box.textContent)])""") == [
           [True, ['1','3']], [True, ['2']], [False, ['4']]]


def test_mobile_recovery_send_matrix():
    _run_node(r"""
const assert=require('node:assert/strict'),read=f=>require('fs').readFileSync('dashboard/mobile/'+f+'.js','utf8');
const js=read('mobile'),conv=read('conversation');
global.window=global;
require('./dashboard/mobile/conversation_document_quote.js');
const uuid='12345678-1234-1234-1234-123456789abc',instance=require('crypto').createHash('sha256').update(uuid).digest('hex').slice(0,32);
const name='Example',baseName=name,old='a'.repeat(32),fresh='b'.repeat(32),
 key='c'.repeat(32),digest='d'.repeat(64),sha='e'.repeat(64),owner='orrery.mobile.pins.v1:'+uuid.replaceAll('-','')+':1';
const record=null,REF=/^[a-f0-9]{32}$/,MAX_KEPT=200,PAGE_EVENTS=40,WAIT=5000,controllers={},MAX_BYTES=786432;
const pane=null,replyReference=null,preview={},modelSwitch=null,identityVerified=()=>true,previewOK=true,
 target={choice:'a',revision:'v'},pendingAttachmentSelection=false,attachments=[],MAX_ATTACHMENTS=10,
 draftText=()=>'',text='',replyDestination=()=>name,sheet={open:true},document={hidden:false},pinCard=()=>true,
 stillAgent=async()=>true,sessionIdentity=()=>owner,canSubmit=()=>true,inputError=()=>'',q=()=>null,
 capability={},attachmentReasons={},conversation=()=>window.OrreryMobileConversation;
let relayPrefix='',events=[],generation=1,phase='editing',attachmentController=null,batch,uploads,sends,claims,wire,options,
 crops,reads,problem,fallback,mode,valid=true,identity=owner;
window.OrreryMobileTerminal={pinKey:()=>identity};
window.OrreryMobileDocComments={expiredAttachment:()=>false,readDraft:()=>batch,writeDraft:(k,b)=>batch=b};
window.OrreryInk={claim:()=>claims++};
window.confirm=msg=>{assert(!msg.includes('Check this'));return true;};
window.OrreryDemo={on:true,mask:s=>s.replaceAll('Check this','*****')};
async function storeAttachment(file,opts,where){where();uploads++;if(mode==='upload')throw Error();return 'crop.png';}
async function prepareInput(a,b,c,d,body,pins){sends++;wire=body;options=pins;phase=mode==='lost'?'unknown':'accepted';}
async function run(){
 window.OrreryMobileConversation={ownsImage,renewImage,pendingImage,refreshPins(){}};
 for(const route of ['phone','peer','sticker']){
  relayPrefix=route==='peer'?'/peer/example':'';
  const event={id:'row',ts:'2026-01-01',kind:'text',role:'assistant',files:[{ref:old,image_origin:digest},{ref:key}]};
  events=[event];
  const sticker={key,revision:1,instance,digest};
  const origin={...imageOwner(),width:4,height:3,...(route==='sticker'?{sticker}:{delivery:deliveryFor(old)})};
  const note={id:'one',path:'private.png',comment:'Check this',imageVersion:sha,box:[1,2,3,4],source:{origin},
   region:{prefix:relayPrefix,body:{name,ref:old}}};
  const saved=JSON.stringify([note,{...note,id:'two',box:[5,6,7,8]}]);
  events=[];
  if(route==='phone'){
   const parent={...origin,document:{hash:await documentHash('original'),target:'chart.png',wiki:true}};
   const cursor=new AbortController();
   global.fetch=async url=>url.includes('preview?')?Response.json({ok:true,document:key,text:'other'}):
     Response.json({ok:true,agent:name,events:[event]});
   assert.equal(await renewImage(parent,cursor.signal),undefined);
   relayPrefix='/different';
   assert.equal(await renewImage(origin,cursor.signal),undefined);
   relayPrefix='';
  }
  global.fetch=async(url,opts)=>{
   assert(url.startsWith(relayPrefix+'/view/'));
   if(url.endsWith('/image-region')){
    const p=JSON.parse(opts.body);crops.push(p);
    assert(!p.path&&p.image_version===sha);
    if(mode==='disconnect')throw Error();
    if(mode==='edit')valid=false;
    if(mode==='other'){attachmentController.abort();attachmentController=null;generation++;} // Reader stop()
    if(mode==='timeout')return Response.json({code:'reference_expired'},{status:504});
    if(mode==='changed'&&p.box[0]===5)return Response.json({error:'preview_changed'},{status:400});
    if(mode==='again'||p.ref===old&&mode!=='valid')return Response.json({code:'reference_expired'},{status:mode==='restart'?400:410});
    return Response.json({ok:true,kind:'image-crop',data:'png',orig_width:4,orig_height:3,image_version:sha});
   }
   if(url.endsWith('/stickers')){
    reads++;
    return Response.json({origin_instance:instance,items:[{key,name,origin_instance:instance,revision:1,image_origin:digest,file:{ref:key}}]});
   }
   if(url.includes('/preview?'))return Response.json(url.endsWith(key)?{ok:true,expand:old}:
    {ok:true,image_origin:digest,ref:fresh,mail_instance_id:uuid,mail_agent_id:1});
   reads++;
   const row={...event,files:[{ref:fresh,image_origin:digest},{ref:key}]};
   if(mode==='order')row.files.reverse();
   if(mode==='row')row.id='other';
   if(mode==='launch')row.files[0].image_origin='f'.repeat(64);
   return Response.json({ok:true,agent:name,events:[row]});
  };
  const reset=m=>{
   mode=m;phase='editing';reads=uploads=sends=claims=0;crops=[];problem=fallback=null;
   batch={notes:JSON.parse(saved),version:'v'};
  };
  const send=()=>sendDocNotes(batch.notes,{pins:batch,agent:name,isCurrent:()=>valid,pngBytes:()=>new Uint8Array(1),
    onError:(msg,cb)=>{problem=msg;fallback=cb;}});
  for(const condition of ['reload','restart','eviction','valid']){
   reset(condition);
   const [sent,duplicate]=await Promise.all([send(),send()]);
   assert(sent,problem);assert(!duplicate);
   assert.deepEqual([sends,uploads,reads],[1,2,condition==='valid'?0:1]);
   assert.deepEqual(crops.filter(p=>p.ref===(reads?fresh:old)).map(p=>p.box),batch.notes.map(n=>n.box));
  }
  for(const condition of ['disconnect','timeout','again','changed',...(route==='sticker'?[]:['order','row','launch'])]){
   reset(condition);assert(!await send());assert.deepEqual([uploads,sends],[0,0]);
   assert.equal(reads,['disconnect','timeout'].includes(mode)?0:1);
  }
  for(const condition of ['edit','other']){
   reset(condition);assert(!await send());assert.equal(sends+uploads,0);valid=true;
  }
  reset('upload');assert(!await send());assert.equal(uploads,1);assert.equal(sends,0);
  reset('lost');assert(!await send());assert.equal(sends,1);
  reset('reload');identity='other';assert(!await send());assert(!crops.length);identity=owner;
  reset('again');batch.notes[1].ink={items:[]};
  assert(!await send());assert(fallback);const count=crops.length;
  valid=false;await fallback();valid=true;assert.equal(sends,0);
  assert(!await send());await fallback();assert.deepEqual([sends,claims,uploads,crops.length],[1,0,0,count*2]);
  assert(wire.includes('Check this')&&wire.includes('1, 2, 3, 4')&&!wire.includes('private.png')&&!wire.includes(old));
  batch.pending={intent:'ticket',positions:options.positions};
  settlePins(owner,'ticket','unknown');settlePins(owner,'ticket','accepted','newer');assert.equal(batch.notes.length,2);
  settlePins(owner,'ticket','accepted','v');assert.equal(batch.notes.length,1);assert(batch.notes[0].ink);
  assert.deepEqual(batch.notes[0].box,[5,6,7,8]);assert.equal(batch.notes[0].comment,'');
 }
}
const fragment=(src,a,b)=>src.slice(src.indexOf(a),src.indexOf(b));
eval(fragment(conv,'async function request(token,slot','async function loadStepDetail')+
 fragment(conv,'function imageDelivery(','function stopPreviewMedia(')+
 fragment(js,'async function cropRegion','function refreshReference(')+
 fragment(js,'function settlePins(','const canCheckPins=')+';('+run.toString()+')()');
""")
