// A loopback stand-in for Serve adds its owner header before the real relay.
import assert from 'node:assert/strict';
import net from 'node:net';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {setTimeout as delay} from 'node:timers/promises';

const script=name=>readFileSync(new URL('../dashboard/mobile/'+name,import.meta.url),'utf8');
const voice=script('reader_voice.js');
const terminal=script('mobile.js').split('/* Common, opt-in pane terminal.')[1];
const conversation=script('conversation.js');
const scenario=process.argv[3];
const VOICE_BASE='Reply briefly in spoken language.';
const VOICE_GUIDANCE='Converse mode: reply in 1-3 spoken sentences of plain text with no markdown, lists, symbols, or code, using natural spoken phrasing such as katakana for English terms in Japanese. Before searching or running tools, say a short phrase like "Let me check." in the user\'s language first so the user does not wait in silence.';
const VOICE_INTERRUPTED='Previous spoken reply was interrupted; treat any unplayed part as unheard.';
const VOICE_TAG=/ \[Voice [a-f0-9]{8} · Reply briefly in spoken language\.(?: Converse mode: reply in 1-3 spoken sentences of plain text with no markdown, lists, symbols, or code, using natural spoken phrasing such as katakana for English terms in Japanese\. Before searching or running tools, say a short phrase like "Let me check\." in the user's language first so the user does not wait in silence\.)?(?: Previous spoken reply was interrupted; treat any unplayed part as unheard\.)?\]$/;
const between=(a,b)=>conversation.slice(conversation.indexOf('function '+a+'('),conversation.indexOf('function '+b+'('));
// Exercise real pending rows and page merging. Only drawing and scrolling are stubbed.
function record(){
 const noop=()=>{};
 const heads=[];
 const ctx={heads,make:()=>new Element(),clock:noop,paintSpeaker:noop,root:{},provider:'',relayPrefix:'',events:[],latestPage:[],pending:[],seen:new Set(),matchedSends:new Set(),recordConfirmed:true,detached:false,record:null,leaveOlder:noop,
  pendingRows:new WeakMap(),list:{children:[],querySelector:noop,querySelectorAll:()=>heads,insertBefore:noop,scrollHeight:0},
  MAX_KEPT:100,olderButton:{},CSS:{escape:x=>x},markdown:noop,replyMotion:noop,row:noop,eventRows:new Map(),syncFileChips:noop,
  atBottom:()=>false,loadThumbnails:noop,setStatus:noop,flyLandings:noop,releasePendingRow:noop,
  renderPending:noop,restore:noop,groupShellRows:noop,regroupTools:noop,refreshProfiles:noop,activity:noop};
 vm.runInNewContext(conversation.slice(conversation.indexOf('let playbackButton='),conversation.indexOf('function refreshProfiles('))+
  between('keepPending','paintQueueAction')+between('carryCrops','holdCrop')+
  conversation.slice(conversation.indexOf('let pendingOrder='),conversation.indexOf('function flyLandings('))+
  between('append','reset')+between('beginPending','addPending'),ctx);
 ctx.row=e=>{if(e.role==='assistant')heads.push(ctx.speaker(e))};
 return ctx;
}
function allText(el){
 return el?(el.textContent||'')+(el.children||[]).map(allText).join(''):'';
}
function voiceTagDisplay(){
 const noop=()=>{};
 const list=new Element();
 const ctx={make:(_,cls)=>{const e=new Element();e.className=cls||'';return e},
  clock:ts=>ts?'10:00':'',
  markdown:()=>({commandRecord:text=>text.startsWith('<command-name>')?{}:null}),
  replyReference:text=>text.startsWith('Ref: ')?{reply:text.slice(5)}:null,
  referenceCard:()=>new Element(),
  body:text=>{const e=new Element();e.className='conversation-text';e.textContent=text;return e},
  speaker:()=>new Element(),
  provider:'Claude',terminalCSI:/$^/,
  list,pending:[],pendingRows:new WeakMap(),document:{activeElement:null,createElementNS:()=>new Element()},
  keepPending:noop,activity:noop,paintQueueAction:noop,updateReferenceCards:noop,
  expandedNotes:new Set(),source:()=>({prefix:'',key:''}),
  chip:()=>new Element(),File:class{}};
 const start=conversation.indexOf('const VOICE_TAG=');
 assert.ok(start>=0,'conversation.js must define VOICE_TAG');
 const end=conversation.indexOf('function chip(',start);
 vm.runInNewContext(between('sentNotes','carryCrops')+conversation.slice(start,end)+between('renderPending','settlePending'),ctx);
 const base=' [Voice 0123abcd · '+VOICE_BASE;
 const validCases=[
  ['Check offline mode'+base+']',false],
  ['Check offline mode'+base+' '+VOICE_GUIDANCE+']',false],
  ['Check offline mode'+base+' '+VOICE_INTERRUPTED+']',false],
  ['Check offline mode'+base+' '+VOICE_GUIDANCE+' '+VOICE_INTERRUPTED+']',false],
  ['Check offline mode'+base+']',true],
 ];
 for(const [raw,hasRef] of validCases){
  const res=ctx.stripVoiceTag(raw,hasRef);
  assert.equal(res.voice,true,raw);
  assert.equal(res.body,'Check offline mode',raw);
 }
 const invalidCases=[
  [base.slice(1)+']',false],
  ['[Sticker] hi'+base+']',false],
  ['<command-name>/status</command-name>'+base+']',false],
  ['Reference: quote'+base+']',false],
  ['Check offline mode [Voice 0123abc · '+VOICE_BASE+']',false],
  ['Check offline mode [Voice 0123ABCD · '+VOICE_BASE+']',false],
  ['Check offline mode'+base+'] trailing',false],
  ['Check offline mode'+base+' extra]',false],
 ];
 for(const [raw,hasRef] of invalidCases){
  const res=ctx.stripVoiceTag(raw,hasRef);
  assert.equal(res.voice,false,raw);
  assert.equal(res.body,raw,raw);
 }
 const tagged='Check offline mode'+base+' '+VOICE_GUIDANCE+']';
 // Recorded row() must strip the tag and render the voice badge (guards M7).
 const recorded=ctx.row({id:'r1',kind:'text',role:'user',text:tagged,ts:'2030-01-01T10:00:00Z'});
 assert.ok(!allText(recorded).includes('[Voice'),'row() leaked raw voice tag');
 assert.ok(allText(recorded).includes('Check offline mode'));
 assert.ok(recorded.classList.contains('conversation-voice'));
 assert.ok(recorded.find(e=>e.className==='conversation-voice-source'));
 // Recorded row() with reference must mark .conversation-reference-body.
 const refRow=ctx.row({id:'r2',kind:'text',role:'user',text:'Ref: '+tagged,ts:'2030-01-01T10:00:00Z'});
 assert.ok(!allText(refRow).includes('[Voice'),'reference row() leaked raw voice tag');
 const refWash=refRow.find(e=>e.className==='conversation-reference-body');
 assert.ok(refWash?.classList.contains('conversation-voice'));
 assert.ok(refWash.find(e=>e.className==='conversation-voice-source'));
 // renderPending() must strip the tag and render the voice badge (guards M8).
 ctx.pending.push({displayText:tagged,attachments:[],at:Date.parse('2030-01-01T10:00:00Z'),accepted:false});
 ctx.pending.push({displayText:'Typed message',attachments:[],at:Date.parse('2030-01-01T10:00:00Z'),accepted:false});
 ctx.renderPending();
 const [voicePending,typedPending]=list.children;
 assert.ok(!allText(voicePending).includes('[Voice'),'renderPending() leaked raw voice tag');
 assert.ok(allText(voicePending).includes('Check offline mode'));
 assert.ok(voicePending.classList.contains('conversation-voice'));
 assert.ok(voicePending.find(e=>e.className==='conversation-voice-source'));
 assert.ok(!typedPending.classList.contains('conversation-voice'));
 assert.ok(!typedPending.find(e=>e.className==='conversation-voice-source'));
 const btn=recorded.find(e=>e.className==='conversation-voice-source');
 assert.equal(recorded.dataset.demoCopyMasked,'');
 assert.equal(btn.title,'Voice input');
 assert.equal(btn['aria-label'],'Voice input');
 assert.equal(btn['aria-expanded'],'false');
 assert.equal(btn.dataset.detail,'Voice input · 10:00');
 btn.onclick();
 assert.equal(btn['aria-expanded'],'true');
 assert.equal(btn['aria-label'],'Voice input · 10:00');
 btn.onblur();
 assert.equal(btn['aria-expanded'],'false');
 console.log('voice-tag ok');
}
const plain=value=>JSON.parse(JSON.stringify(value));  // From another realm.
const commitTime=Date.parse('2030-01-01T10:00:00.500Z');
const entry=(id,role,text)=>({id,role,text,kind:'text',ts:'2030-01-01T10:00:01Z'});
function olderPages(){
 const heard=(r,item,prompt,...replies)=>assert.deepEqual(plain(r.voiceReply(item)),{replies,ended:false,prompt});
 const told=(r,item,...replies)=>heard(r,item,'new',...replies);
 const r=record(),base=entry('baseline','assistant','Earlier answer');
 r.append([base],null);
 const ask='Run again',pending=r.beginPending(ask);
 pending.commitMs=commitTime;
 const old=[entry('older','user',ask),entry('past','assistant','Stale answer')];
 r.prepend(old,false);
 r.append([base],null);
 assert.equal(r.voiceReply(pending),null,'Show older must not match the pending request');
 const fresh=[entry('new','user',ask),entry('result','assistant','Current answer')];
 r.append([base,...fresh],null);
 told(r,pending,'Current answer');
 const duplicate=r.beginPending(ask);duplicate.commitMs=commitTime;
 r.append([...fresh,entry('a','user',ask),entry('b','user',ask),entry('c','assistant','Ambiguous')],null);
 assert.deepEqual(plain(r.voiceReply(duplicate)),{lost:'prompt_ambiguous'});
 const reloaded=record();
 reloaded.append([base],null);
 const next=reloaded.beginPending(ask);next.commitMs=commitTime;
 reloaded.append([...old,base],null);
 assert.equal(reloaded.voiceReply(next),null,'Backfill before the known tail is not a new turn');
 const delayed=record();
 delayed.append([base],null);
 const waiting=delayed.beginPending(ask);waiting.commitMs=commitTime;
 delayed.append([base,fresh[0]],null);
 delayed.append([old[1],base,fresh[0]],null);
 told(delayed,waiting);  // A late backfill must not be spoken after the prompt was matched.
 delayed.append([base,...fresh],null);
 told(delayed,waiting,'Current answer');
 delayed.append([base,...fresh,entry('extra','assistant','Another reply')],null);
 told(delayed,waiting,'Current answer','Another reply');
 // The page can move past the prompt, and a rewritten record can rename its events.
 delayed.append([entry('extra','assistant','Another reply'),entry('third','assistant','Third reply')],null);
 told(delayed,waiting,'Current answer','Another reply','Third reply');
 delayed.append(fresh.map(e=>({...e,id:e.id+'-renamed'})),null);
 told(delayed,waiting,'Current answer','Another reply','Third reply');
 delayed.append([base,...fresh,{id:'end',kind:'system',step_turn:{phase:'end'}},entry('later','assistant','Different turn')],null);
 assert.deepEqual(plain(delayed.voiceReply(waiting)),{replies:['Current answer','Another reply','Third reply'],ended:true,prompt:'new'});
 const late=delayed.beginPending(ask);late.commitMs=commitTime;
 delayed.append([entry('newer','user',ask)],null);
 assert.deepEqual(plain(delayed.voiceReply(late)),{lost:'reply_boundary'},'Refuse a page with no pre-send boundary');
 // The agent can take a spoken prompt together with a queued notice.
 const spoken=ask+' [Voice 0123abcd · Reply briefly in spoken language.]',merged=delayed.beginPending(spoken);
 merged.commitMs=commitTime;
 delayed.append([entry('merged','user',spoken+'\n\nA notice'),entry('merged-reply','assistant','Merged reply')],null);
 heard(delayed,merged,'merged','Merged reply');
 // Whole seconds can put a new prompt before the moment it was sent.
 for(const [ts,found] of [['10:00:00Z',true],['10:00:00.499Z',false],['09:59:59Z',false]]){
  const rounded=record();rounded.append([base],null);
  const asked=rounded.beginPending(ask);asked.commitMs=commitTime;
  rounded.append([base,{...entry('rounded','user',ask),ts:'2030-01-01T'+ts},entry('answer','assistant','Current answer')],null);
  if(found)heard(rounded,asked,'rounded','Current answer');else assert.equal(rounded.voiceReply(asked),null,ts);
 }
}
const server=net.createServer(client=>{
 const upstream=net.connect(+process.argv[2],'127.0.0.1');
 client.once('data',data=>{
  const head=data.toString().replace(/^host:.*$/im,'Host: reader.example.ts.net\r\nOrigin: https://reader.example.ts.net\r\nTailscale-User-Login: reader@example.test');
  upstream.write(head);
  client.pipe(upstream).pipe(client);
 });
 client.on('error',()=>upstream.destroy());
 upstream.on('error',()=>client.destroy());
});
await new Promise(r=>server.listen(0,'127.0.0.1',r));
const wait=async fn=>{
 for(let i=0;i<1000;i++){if(fn())return;await delay(10)}
 assert.fail(String(fn));
};
class Element{
 constructor(){this.children=[];this.style={setProperty(){},getPropertyValue(){}};this.dataset={};this.isConnected=true;
  const classes=new Set();
  this.classList={toggle(k,on){on??=!classes.has(k);on?classes.add(k):classes.delete(k)},contains(k){return classes.has(k)},add(...ks){ks.forEach(k=>classes.add(k))},remove(...ks){ks.forEach(k=>classes.delete(k))}}}
 append(...nodes){this.children.push(...nodes)}
 prepend(...nodes){this.children.unshift(...nodes)}
 replaceChildren(...nodes){this.children=nodes}
 insertBefore(node,anchor){const i=anchor?this.children.indexOf(anchor):-1;if(i>=0)this.children.splice(i,0,node);else this.children.push(node)}
 hasAttribute(k){return Object.hasOwn(this,k)}
 setAttribute(k,v){this[k]=v}
 getAttribute(k){return this[k]??null}
 addEventListener(){} remove(){} focus(){} after(){} closest(){} querySelectorAll(){return []}
 toggleAttribute(){} contains(node){return this===node||this.children.some(child=>child?.contains?.(node))} matches(){return false}
 querySelector(s){return this.find(n=>s.startsWith('#')?n.id===s.slice(1):n.className?.split(' ').includes(s.slice(1)))||null}
 getBoundingClientRect(){return {top:0,right:300,width:300,height:60}}
 showModal(){this.open=true}
 close(){this.open=false}
 find(test){if(test(this))return this;for(const child of this.children){const n=child?.find?.(test);if(n)return n}}
}
async function run(harness,peer,lang){
 const sheet=new Element(),calls=[],stream={getTracks:()=>[track],getAudioTracks:()=>[track]};
 const track={getSettings:()=>lang?.aecThrow?(()=>{throw Error('blocked')})():({echoCancellation:lang&&'aec' in lang?lang.aec:true}),stop(){this.stopped=true},addEventListener(){}};
 const find=title=>sheet.find(e=>e.title===title);
 const ending=()=>find('End call')||find('End dictation');
 // Right after the start, End call ignores the second press of a double press.
 const end=()=>{state.elapsed=(state.elapsed||0)+1000;ending().onclick()};
 const listeners={};
 const doc={dispatchEvent(event){for(const fn of listeners[event.type]||[])fn(event);return !event.defaultPrevented},querySelector:s=>s==='#terminal-sheet'?sheet:s.startsWith('#')?sheet.find(e=>e.id===s.slice(1))||new Element():null,
  querySelectorAll:()=>[],createElement:()=>new Element(),createElementNS:()=>new Element(),hidden:false,
  activeElement:new Element(),addEventListener(k,fn){(listeners[k]??=[]).push(fn)},body:new Element(),documentElement:Object.assign(new Element(),{dataset:{demoSync:'ready'}})};
 const follow=scenario?.startsWith('steer-'),hand=scenario?.startsWith('hand-');
 const state={working:false,photos:0,plays:0,stops:0,streams:0,sent:[]},name='Atlas',prefix=peer?'/view/peer-relay/east':'';
 const fresh=['hermes','codex'].includes(harness);
 const identity=fresh?{mail_instance_id:'a'.repeat(32),mail_agent_id:9}:{};
 const remote={isRemote:true,baseName:name,relayPrefix:prefix,machine:{name:'East',connection:{state:'connected',directory_stale:false}},
  agent:{running:true,presence_observed:true,mail_instance_id:'e'.repeat(32),agent_id:'17',created:123}};
 const target={choice:'c'.repeat(64),revision:'d'.repeat(64),name,pane_label:'Pane 1',harness,...identity};
 const r=record();
 r.recordVersion=1;r.provider=harness;
 if(scenario!=='empty')r.append([entry('base','assistant','Earlier answer')],null);
 const history={enabled:async()=>true,mount(){},element:()=>new Element(),unmount(){},restore(){},voiceRecord:r.voiceRecord,reading:()=>state.reading===true,
  voiceHistoryAt:()=>scenario==='steer-refused'?state.historyAt||1:undefined,
  setVoicePlayback:r.setVoicePlayback,beginPending:r.beginPending,voiceTyped:r.voiceTyped,finishPending(item,ok){
   if(!follow&&!hand&&scenario!=='first-unknown')assert.ok(ok);
   r.finishPending(item,ok);
   if(!ok)return;
   if(follow&&!state.asked){
    state.asked=true;
    r.append([...r.events,entry('first','user',item.text)],null);
    return;
   }
   const key=String(r.events.length);
   if(scenario==='race'){
    r.append([...r.events,{...entry('other','user',item.text),ts:'2030-01-01T10:00:00.499Z'},
     {...entry('otherAnswer','assistant','Wrong answer'),ts:'2030-01-01T10:00:00.499Z'}],null);
    state.nextPage=()=>r.append([...r.events,entry('mine','user',item.text),entry('mineAnswer','assistant','Offline mode works.')],null);
    return;
   }
   const prompt=entry('prompt'+key,'user',scenario==='missing'?'Other text':item.text);
   if(scenario==='undated')prompt.ts='';
   if(scenario==='no-zone')prompt.ts='2030-01-01T11:00:00';
   r.append([...r.events,prompt,
    {...entry('progress'+key,'assistant','Working'),variant:'update'}],null);
   if(!scenario)assert.deepEqual(plain(r.voiceReply(item)),{replies:[],ended:false,prompt:'prompt'+key});
   r.append([...r.events,entry('reply'+key,'assistant','Offline mode works.')],null);
  },voiceReply:r.voiceReply};
 const context={console,crypto:globalThis.crypto,Date:class extends Date{static now(){return Date.now()+(state.elapsed||0)}},node:()=>new Element(),document:doc,Event,TextEncoder,AbortController,MutationObserver:class{observe(){}},
  innerHeight:844,queueMicrotask,setTimeout,clearTimeout,ArrayBuffer,Uint8Array,DataView,
  URL:{createObjectURL:()=>'blob:photo',revokeObjectURL(){}},
  XMLHttpRequest:class{
   upload={};
   open(method,url){this.url=url;assert.equal(method,'POST')}
   setRequestHeader(){}
   abort(){this.aborted=true;this.onabort()}
   async send(body){
    this.upload.onload();
    try{
     const response=await context.fetch(this.url,{body});
     this.responseText=await response.text();
    }catch{if(!this.aborted)this.onerror();return}
    if(!this.aborted){this.status=200;this.onload()}
   }
  },
  FileReader:class{readAsDataURL(){setTimeout(()=>{this.result='data:image/png;base64,AAAA';this.onload()},5)}},
  addEventListener(){},scrollTo(){},history:{pushState(){}},location:{host:'reader.example.ts.net',protocol:'https:'},isSecureContext:true,
  navigator:{mediaDevices:{addEventListener(){},removeEventListener(){},async getUserMedia(){state.streams++;return stream}}},
  AudioContext:class{
   state='running';currentTime=0;constructor(){state.ctx=this}audioWorklet={addModule:async path=>assert.equal(path,'/view/voice/worklet.js')};
   async resume(){}async close(){}createMediaStreamSource(){return {connect(){},disconnect(){}}}
   async decodeAudioData(data){assert.equal(Buffer.from(data).toString('ascii',0,4),'RIFF');return {duration:3}}
   createBufferSource(){return state.source={connect(){},start(when,offset){state.offset=offset;state.plays++},stop(){state.stops++}}}
  },
  AudioWorkletNode:class{constructor(on){this.context=on;state.port=this.port={postMessage(data){state.mode=data}}}connect(){}disconnect(){}},
  WebSocket:class extends WebSocket{
   send(data){
    if(typeof data==='string'){
     if(data.startsWith('tts:say:'))state.spoken=data;
     state.sent.push(data);
    }
    super.send(data);
   }
   constructor(url){
    assert.match(url,/^wss:\/\/reader\.example\.ts\.net\/view\/voice\/ws(?:\?language=(?:auto|ja|en))?$/);
    const suffix=url.slice('wss://reader.example.ts.net'.length);
    super('ws://127.0.0.1:'+server.address().port+suffix);state.ws=this;
    this.addEventListener('open',()=>{state.opened=true});
    this.addEventListener('message',ev=>{if(typeof ev.data==='string'&&JSON.parse(ev.data).ready)state.ready=true});
    this.addEventListener('close',()=>{state.closed=true});
   }
  },
  AGENTSTACK_DEMO:{portraitURL:()=>''},OrreryMobileConversation:history,
  OrreryMobileProfile:{face:()=>new Element(),target:()=>peer?remote:null},
  OrreryMobileAgent:{forName:()=>({harness:['steer-unsupported','steer-expired','steer-dictation'].includes(scenario)?'other':harness,
   running:true,state:state.working?'work':state.activity||'wait'})},
  fetch:async(url,options)=>{
   if(url.startsWith('/view/agent-identity'))return {ok:true,json:async()=>({ok:true,found:true,name,...context.fetchIdentity})};
   const op=url.split('/').pop(),body=options.body?JSON.parse(options.body):null;
   calls.push({op,url,body});
   let value={contract:'orrery-mobile-pane-v1',epoch:'b'.repeat(32),target};
   if(!body)Object.assign(value,{api:31,supported:'legacy-managed-pane',enabled:true,ack:'tmux-command-accepted'});
   if(op==='terminal'&&follow)value.steer=true;
   if(op==='targets')value.targets=[target];
   if(op==='preview'&&state.previewFailed)throw Error('temporary preview outage');
   if(op==='preview')value.text='';
   if(op==='prepare'&&scenario==='prepare')await new Promise(resolve=>state.release=resolve);
   if(op==='prepare')state.modeSent=body.mode;
   if(state.modeSent&&['prepare','commit','status'].includes(op)){
    assert.equal(options.headers['X-ORRERY-Mobile-Steer'],'1');
    value.mode=state.modeSent;
   }
   if(hand&&op==='image'){
    if(body.image&&state.uploading)await state.uploading;
    if(body.image&&state.uploadFailed)throw Error('image_pixels_too_large');
    Object.assign(value,{enabled:true,...body.image&&{path:'/work/photo-'+(++state.photos)+'.png'}});
   }
   if(op==='preview'&&state.question)value.question=state.question;
   if(op==='preview'&&state.approval)value.approval=state.approval;
   if(op==='prepare')Object.assign(value,{intent:'i',confirmation:'x',text:body.text,state:'prepared',expires_in:30});
   if(op==='commit')Object.assign(value,{intent:'i',state:'accepted',commit_received_ms:scenario==='no-clock'?undefined:commitTime});
   if(scenario==='first-unknown'&&['commit','status'].includes(op)&&calls.filter(c=>c.op==='commit').length===1){
    Object.assign(value,{intent:'i',state:'unknown'});delete value.commit_received_ms;
   }
   if((hand||scenario==='steer-queued')&&op==='queue')Object.assign(value,body.action==='capability'?{native_queue:true}:{state:'accepted',commit_received_ms:commitTime});
   if(hand&&['commit','status'].includes(op)){
    if(op==='commit'&&state.committing)await state.committing;
    value.intent='i';
    if(state.result){value.state=state.result;delete value.commit_received_ms}
   }
   if(state.modeSent&&['commit','status'].includes(op)){
    value.intent='i';
    if(scenario==='steer-refused')Object.assign(value,{state:'refused',error:'steer-state-changed'});
    if(scenario==='steer-queued')Object.assign(value,{state:'refused',error:'steer-unavailable'});
    if(scenario==='steer-draft')Object.assign(value,{state:'refused',error:'editor-not-empty'});
    if(scenario==='steer-unknown'){value.state='unknown';delete value.commit_received_ms}
   }
   return {ok:true,text:async()=>JSON.stringify(value)};
  }};
 const store=new Map();
 if(lang){
  if(lang.initial!==undefined)store.set(lang.key,lang.initial);
  if(lang.languages!==undefined)context.navigator.languages=lang.languages;
  if(lang.language!==undefined)context.navigator.language=lang.language;
  context.localStorage={
   getItem(k){if(lang.throws)throw Error('blocked');return store.has(k)?store.get(k):null},
   setItem(k,v){if(lang.throws)throw Error('blocked');store.set(k,String(v))}
  };
 }
 if(scenario?.startsWith('moved'))context.OrreryMobileModelSwitch={create:host=>(context.modelSwitchHost=host,
  {switching:()=>state.moving,moved(){},refresh(){},busy:()=>false,holds:()=>false,empty:()=>false,unsure:()=>false,line:()=>new Element()})};
 context.window=context;
 vm.createContext(context);
 vm.runInContext(voice,context);
 vm.runInContext('/* Common, opt-in pane terminal.'+
  terminal.replace('window.OrreryMobileTerminal={','window.testPoll=poll;window.OrreryMobileTerminal={'),context);
 await delay(0);
 await context.OrreryMobileTerminal.open(peer?'Atlas@east':name,identity,'conversation');
 await delay(5);
 if(lang?.kanaria){
  const byText=t=>sheet.find(e=>e.textContent===t);
  find('Dictation').onclick();
  if(lang.kanaria==='kanaria-mandatory'){
   await wait(()=>byText('Set up voice in cockpit first.'));
   assert.ok(!byText('Install & Start'));
   await wait(()=>state.closed);
   console.log(lang.kanaria,'ok');
   return {mode:'ok'};
  }
  await wait(()=>byText('Install Kanaria (JA) · ~350 MB'));
  assert.ok(byText('Skip & use Whisper'));
  assert.ok(byText('Install & Start'));
  byText(lang.kanaria==='kanaria-skip'?'Skip & use Whisper':'Install & Start').onclick();
  await wait(()=>sheet.find(e=>e.className==='voice-status')?.textContent==='Ready');
  assert.ok(!sheet.find(e=>e.className==='voice-install'));
  end();
  await wait(()=>state.closed);
  console.log(lang.kanaria,'ok');
  return {mode:'ok'};
 }
 if(lang){
  find('Dictation').onclick();
  await wait(()=>state.opened&&state.ready&&find('Voice details'));
  return {sheet,find,sent:state.sent,store,state,async close(){end();await wait(()=>state.closed)}};
 }
 assert.equal(state.streams,0);
 context.isSecureContext=false;
 find('Dictation').onclick();
 assert.ok(sheet.find(e=>e.textContent==='Microphone requires HTTPS.'));
 assert.equal(state.streams,0);
 context.isSecureContext=true;
 const media=context.navigator.mediaDevices;
 const getMic=media.getUserMedia;
 media.getUserMedia=async()=>{throw Object.assign(Error(),{name:'NotAllowedError'})};
 find('Dictation').onclick();
 await wait(()=>sheet.find(e=>e.textContent==='Allow microphone access in browser settings.'));
 assert.equal(state.ws,undefined);
 media.getUserMedia=getMic;
 if(scenario==='fold'||scenario==='compact'){
  const OrreryPeople={masked:()=>false,onDemoChange(){}};
  Object.assign(context,{OrreryPeople,frameElement:new Element(),matchMedia:()=>({matches:true}),
   ResizeObserver:class{observe(){} disconnect(){}},
   OrreryMobilePane:{name,parent:{OrreryPeople},compact:()=>scenario==='fold',fold(){},expand:()=>true}});
  doc.documentElement.toggleAttribute=()=>{};
  doc.getElementById=()=>sheet;
  const workspace=script('workspace.js'),create=doc.createElement;
  doc.createElement=()=>Object.assign(new Element(),{isConnected:false});
  vm.runInContext(workspace.slice(workspace.indexOf('function initComposer()'),workspace.lastIndexOf('})();'))+';initComposer()',context);
  doc.createElement=create;
  if(scenario==='fold')sheet.find(n=>n.className==='reader-icon workspace-compose-button').onclick();
 }
 find('Dictation').onclick();
 await wait(()=>find('End dictation'));
 const pcm=()=>{const data=new Uint8Array(641);data[0]=1;state.port.onmessage({data:{generation:state.mode.generation,pcm:data.buffer,level:.1}})};
 await wait(()=>state.mode?.mode==='listen');
 pcm();
 if(scenario==='record-dictation'){
  state.reading=true;
  context.OrreryMobileTerminal.stopVoice();
  assert.ok(track.stopped);
  state.reading=false;
  await wait(()=>state.closed);
  assert.equal(doc.querySelector('#terminal-text').value,'');
  assert.ok(!calls.some(c=>['prepare','commit'].includes(c.op)));
  return;
 }
 await wait(()=>doc.querySelector('#terminal-text').value==='Check offline mode');
 assert.ok(!calls.some(c=>c.op==='commit'));
 const field=doc.querySelector('#terminal-text');field.value='';field.oninput();
 find('Call').onclick();
 assert.ok(!find('Allow auto-send'));
 assert.ok(!sheet.find(e=>String(e.textContent).startsWith('Auto-send speech')));
 assert.equal(sheet.find(e=>e.title==='End call')?.title,'End call');
 await wait(()=>state.mode.mode==='listen'&&state.mode.generation>0);
 if(scenario?.startsWith('notify')){
  const row={name,...identity};
  history.showLatest=()=>{state.latest=true};
  context.OrreryMobileIdentity={roster:()=>[row]};
  context.history.replaceState=()=>{context.location.hash=''};
  const tap=()=>{
   context.location.hash='#notify='+row.name;
   context.OrreryMobileTerminal.restore();
   assert.equal(context.location.hash,'');
  };
  const input=doc.querySelector('#terminal-text');
  input.value='Still writing';input.oninput();
  const previews=calls.filter(c=>c.op==='preview').length;
  if(scenario==='notify-peer'){
   context.OrreryMobileProfile.target=()=>null;
   tap();
   assert.ok(!find('End call'));
   assert.equal(context.OrreryMobileTerminal.current(),name);
   console.log(harness,'remote notification converse ok');
   return;
  }
  if(peer){
   row.name='Atlas@east';
   if(scenario==='notify-west'){row.name='Atlas@west';remote.relayPrefix='/view/peer-relay/west'}
   if(scenario==='notify-offline')remote.machine.connection.state='offline';
   if(scenario==='notify-replaced')remote.agent.mail_instance_id='f'.repeat(32);
   if(scenario==='notify-restarted')remote.agent.created++;
   if(scenario==='notify-other-id')remote.agent.agent_id='18';
   if(scenario==='notify-stale')remote.machine.connection.directory_stale=true;
   if(scenario!=='notify-east'){
    tap();
    assert.ok(!find('End call'),'changed or unverified peer must reopen');
    assert.equal(context.OrreryMobileTerminal.current(),row.name);
    console.log(harness,scenario,'converse ok');
    return;
   }
  }
  state.question={token:'q',title:'Which?',body:'Which?',draft_empty:true,multiple:false,choices:[{id:1,label:'One'}]};
  tap();
  assert.ok(find('End call'),'the same notification must keep Converse open');
  assert.ok(state.latest);
  await wait(()=>calls.filter(c=>c.op==='preview').length>previews);
  await delay(0);
  assert.ok(find('End call'));
  assert.equal(calls.filter(c=>c.op==='preview').at(-1).body.choice,target.choice);
  assert.equal(doc.querySelector('#terminal-text').value,'Still writing');
  assert.equal(calls.filter(c=>c.op==='targets').length,1);
  assert.ok(!track.stopped);
  if(peer){end();console.log(harness,scenario,'converse ok');return}
  if(fresh)row.mail_agent_id++;
  else row.name='Other';
  tap();
  assert.ok(!find('End call'),'a different recipient must not inherit the call');
  console.log(harness,'notification converse ok');
  return;
 }
 if(scenario==='converse'){
  end();
  console.log(harness,peer?'peer':'local','converse ok');
  return;
 }
 if(scenario==='record'){
  assert.ok(ending());
  state.reading=true;pcm();
  assert.ok(track.stopped,'Reading another conversation stops the microphone');
  await delay(50);
  assert.ok(!calls.some(c=>['prepare','commit'].includes(c.op)));
  return;
 }
 if(scenario==='fold'||scenario==='compact'){
  const compose=context.OrreryMobileComposer;
  assert.ok(ending());
  if(scenario==='fold')compose.fold(true);else compose.setCompact(true);
  assert.ok(track.stopped,'compact/fold must synchronously stop the track');
  pcm();
  const count=state.streams;
  find('Dictation').onclick();
  await delay(50);
  assert.equal(state.streams,count);
  assert.ok(!calls.some(c=>['prepare','commit'].includes(c.op)));
  return;
 }
 const sentGeneration=state.mode.generation;
 if(hand){
  const field=()=>doc.querySelector('#terminal-text'),clean=text=>text.replace(/ \[Voice [a-f0-9]{8} · [^\]]*\]/,'');
  const texts=()=>calls.filter(c=>c.op==='prepare').map(c=>clean(c.body.text));
  const commits=()=>calls.filter(c=>c.op==='commit').length;
  const live=()=>{
   assert.ok(!track.stopped,'The microphone must stay open');
   assert.equal(sheet.find(e=>e.title==='End call')?.title,'End call');
  };
  const type=text=>{const f=field();f.value=text;f.oninput()};
  const picker=()=>{
   sheet.find(e=>e.refreshAttachmentPicker)?.refreshAttachmentPicker();
   return sheet.find(e=>e.id==='terminal-image-file');
  };
  const photo=()=>{
   const input=picker();input.files=[{name:'photo.png',type:'image/png',size:3}];input.onchange();
  };
  const attached=()=>sheet.find(e=>e.className==='reader-image');
  const review=()=>doc.querySelector('#terminal-review').onclick();
  const byHand=async()=>{const n=commits();review();await wait(()=>commits()===n+1);live()};
  // The reply is read to its end, then the microphone listens again.
  const readAloud=async()=>{
   await wait(()=>state.plays===1);
   assert.equal(state.spoken,'tts:say:Preston:Offline mode works.');
   for(let i=1;i<=3;i++){state.source.onended();await wait(()=>i===3?state.mode.mode==='listen':state.plays===i+1)}
   await delay(400);assert.equal(state.sent.filter(x=>x.startsWith('tts:say:')).length,1,'Read once');
   live();
  };
  await wait(()=>picker()&&!picker().disabled);
  const marker=n=>"[image: '/work/photo-"+n+".png']";
  if(scenario==='hand-text'||scenario==='hand-image'||scenario==='hand-both'){
   const written=scenario!=='hand-image',pictured=scenario!=='hand-text';
   if(written)type('Look at this');
   if(pictured){photo();await wait(attached)}
   live();
   await byHand();
   assert.deepEqual(texts(),[[written&&'Look at this',pictured&&marker(1)].filter(Boolean).join(' ')],'Exactly what was reviewed');
   await readAloud();
   pcm();await wait(()=>commits()===2);
   assert.equal(texts()[1],'Check offline mode','Speech after it goes alone');
  }else if(scenario==='hand-words'){
   photo();await wait(attached);
   pcm();await wait(()=>commits()===1);
   assert.deepEqual(texts(),['Check offline mode '+marker(1)]);
   assert.match(calls.find(c=>c.op==='prepare').body.text,/^Check offline mode \[Voice [a-f0-9]{8} · [^\]]*\] \[image: '\/work\/photo-1\.png'\]$/);
   assert.ok(!attached());
   await readAloud();
   pcm();await wait(()=>commits()===2);
   assert.equal(texts()[1],'Check offline mode','The image goes once');
  }else if(scenario==='hand-removed'){
   photo();await wait(attached);
   sheet.find(e=>e.className?.includes('reader-image-remove')).onclick();
   pcm();await wait(()=>commits()===1);
   assert.deepEqual(texts(),['Check offline mode']);
  }else if(scenario==='hand-choosing'||scenario==='hand-failed'){
   if(scenario==='hand-choosing')picker().onclick();
   else{state.uploadFailed=true;photo();await wait(()=>calls.filter(c=>c.op==='image'&&c.body.image).length===1);await delay(30);state.uploadFailed=false}
   pcm();
   await wait(()=>field().value==='Check offline mode');
   await wait(()=>sheet.find(e=>e.textContent==='Not sent · Added to your message'));
   await delay(400);
   assert.equal(commits(),0,'Nothing goes by itself');assert.deepEqual(texts(),[]);live();
   if(scenario==='hand-failed'){
    assert.equal(field().value,'Check offline mode');
    assert.ok(find('Retry upload'),'Failed photo remains with the spoken draft');
    find('Retry upload').onclick();
   }
   else photo();
   await wait(attached);
   await byHand();
   assert.deepEqual(texts(),['Check offline mode '+marker(1)]);
   await readAloud();
  }else if(scenario==='hand-nearby'){
   // Voices nearby while a photo is chosen. The agent works, or their words
   // come only after the photo. They still never go by themselves.
   state.working=true;picker().onclick();
   pcm();await delay(500);
   picker().oncancel();
   assert.equal(field().value,'Check offline mode');
   type('');picker().onclick();
   // The sound is heard now, and recognized after the photo is attached.
   const {generation}=state.mode,late=new Uint8Array(641);late[0]=1;
   const send=state.ws.send;state.ws.send=()=>{};
   for(let i=0;i<5;i++)state.port.onmessage({data:{generation,pcm:late.buffer,level:.1}});
   state.ws.send=send;
   photo();await wait(attached);
   state.working=false;
   await state.ws.onmessage({data:JSON.stringify({generation,text:'Talk nearby'})});
   await wait(()=>field().value==='Talk nearby');await delay(500);
   assert.deepEqual(texts(),[]);assert.ok(attached());live();
   // Words after that go as before.
   type('');pcm();await wait(()=>commits()===1);
   assert.deepEqual(texts(),['Check offline mode '+marker(1)]);
  }else if(scenario==='hand-uploading'){
   let done;state.uploading=new Promise(resolve=>done=resolve);
   photo();await wait(()=>calls.some(c=>c.op==='image'&&c.body.image));
   pcm();await delay(400);assert.equal(commits(),0);live();
   done();
   await wait(()=>commits()===1);
   assert.deepEqual(texts(),['Check offline mode '+marker(1)]);
  }else if(scenario==='hand-meanwhile'){
   // Speech during the send waits, and goes once.
   let done;state.committing=new Promise(resolve=>done=resolve);
   type('Look at this');review();
   await wait(()=>commits()===1);
   pcm();await delay(400);assert.deepEqual(texts(),['Look at this']);
   await delay(400);assert.deepEqual(texts(),['Look at this']);
   state.committing=null;done();
   await readAloud();
   await wait(()=>commits()===2);
   assert.deepEqual(texts(),['Look at this','Check offline mode']);live();
  }else if(scenario==='hand-queued'){
   // The agent works, so its own terminal queues the message.
   state.working=true;type('Look at this');review();
   await wait(()=>calls.some(c=>c.op==='queue'&&c.body.action==='queue'));
   state.working=false;
   await readAloud();
   assert.equal(commits(),0);
  }else if(scenario==='hand-refused'){
   state.result='refused';photo();await wait(attached);type('Look at this');
   await byHand();
   await wait(attached);assert.equal(field().value,'Look at this');live();
   pcm();await wait(()=>field().value==='Look at this Check offline mode');
   assert.equal(commits(),1);
  }else if(scenario==='hand-unknown'){
   state.result='unknown';type('Look at this');
   await byHand();
   await wait(()=>calls.some(c=>c.op==='commit'));await delay(50);live();
   // As after speech: it is never sent again, and the next words go once.
   state.result=null;pcm();await wait(()=>commits()===2);await delay(400);
   assert.deepEqual(texts(),['Look at this','Check offline mode']);live();
  }else if(scenario==='hand-hidden'){
   // The page is hidden before the result, so the delivery is unknown.
   let done;state.committing=new Promise(resolve=>done=resolve);
   type('Look at this');review();
   await wait(()=>commits()===1);
   const opened=state.ws,show=on=>{doc.hidden=!on;listeners.visibilitychange.forEach(f=>f())};
   show(false);await delay(50);state.committing=null;done();show(true);
   for(let i=0;i<300&&!(state.ws!==opened&&state.mode.mode==='listen'&&sheet.find(e=>e.textContent==='Ready'));i++)await delay(10);
   assert.ok(!sheet.find(e=>e.textContent==='Paused'));assert.ok(ending());
   pcm();await wait(()=>commits()===2);
   assert.deepEqual(texts(),['Look at this','Check offline mode']);
  }else if(scenario==='hand-question'){
   type('Two');
   state.question={token:'q',title:'Which?',draft_empty:true,multiple:false,choices:[{id:1,label:'One'}]};
   await context.testPoll();
   live();assert.equal(field().value,'Two','A question keeps the call and the message');
   // An answer by touch goes as an answer, and the call goes on.
   const host=new Element(),before=doc.querySelector;doc.querySelector=s=>s==='.reader-question'?host:before(s);
   type('');await context.testPoll();host.find(e=>e.dataset?.choice===1).onclick();
   await wait(()=>commits()===1);live();
   assert.equal(calls.filter(c=>c.op==='prepare').at(-1).body.question.choice,1);
   state.question=undefined;await wait(()=>commits()===1);await context.testPoll();live();end();return;
  }else assert.fail(scenario);
  await delay(400);
  const wires=calls.filter(c=>c.op==='prepare').map(c=>c.body.text);
  assert.equal(new Set(wires).size,wires.length,'No message twice');
  if(state.mode.mode!=='listen')find('Interrupt playback')?.onclick();
  end();
  return;
 }
 if(scenario?.startsWith('moved')){
  // The agent goes on with another model, in another pane and with another company's record.
  const last=scenario==='moved'?'same':scenario.slice(6),host=context.modelSwitchHost,streams=state.streams;
  const conversation=sheet.find(e=>e.title==='End call'),opened=state.ws;assert.ok(conversation);
  context.fetchIdentity={...identity,mail_agent_id:last==='other'?10:9};
  state.moving=true;host.leave(name);
  await wait(()=>track.stopped);
  r.recordConfirmed=false;r.recordVersion++;
  pcm();
  for(let i=0;i<4;i++){state.elapsed=(state.elapsed||0)+9000;await delay(600)}   // The switch takes 36 seconds.
  assert.ok(find('End call'),'the call waits');assert.ok(!sheet.find(e=>e.textContent==='Recipient changed'));
  assert.equal(state.streams,streams,'the microphone stays closed');
  Object.assign(target,{choice:'e'.repeat(64),revision:'f'.repeat(64)});
  state.moving=false;host.landed({key:name,identity,relay:''},true,{from:{},value:{},label:''});
  await delay(300);r.provider='Another';r.recordVersion++;r.recordConfirmed=true;
  if(last==='other'){
   await wait(()=>sheet.find(e=>e.textContent==='Recipient changed'));
   assert.ok(!find('End call'));assert.equal(state.streams,streams);
  }else{
   await wait(()=>state.ws!==opened&&state.mode.mode==='listen'&&sheet.find(e=>e.textContent==='Ready'));
   await context.testPoll();
   assert.ok(find('End call'));assert.ok(!sheet.find(e=>e.textContent==='Recipient changed · Dictation'));
   pcm();await wait(()=>calls.some(c=>c.op==='commit'));
   assert.equal(calls.find(c=>c.op==='prepare').body.choice,target.choice);
   end();
  }
  assert.equal(calls.filter(c=>c.op==='prepare'&&c.body.choice!==target.choice).length,0);
  console.log(harness,'moved converse ok');
  return;
 }
 if(scenario==='recipient'){
  context.frameElement={closest:()=>true};
  await context.testPoll();
  assert.ok(track.stopped);
  state.elapsed=(state.elapsed||0)+11000;
  await wait(()=>sheet.find(e=>e.textContent==='Recipient changed'));
  assert.ok(!calls.some(c=>c.op==='commit'));
  return;
 }
 if(['turn-end','question','approval'].includes(scenario)){
  const calling=()=>{assert.ok(!track.stopped,'The microphone stays open');assert.ok(find('End call'))};
  const readOn=async()=>{for(let i=state.plays;i<=3;i++){state.source.onended();await wait(()=>i===3?state.mode.mode==='listen':state.plays===i+1)}};
  state.working=true;pcm();await delay(50);state.working=false;
  await wait(()=>state.plays===1);
  if(scenario==='turn-end'){
   // The reply is still read when the agent stops working and everything is read again.
   for(const change of [()=>{state.working=true},()=>{state.working=false;state.activity='wait'},()=>{r.recordConfirmed=false;r.recordVersion++;r.provider=''},
     ()=>{state.previewFailed=true},()=>{},()=>{state.previewFailed=false;r.recordVersion++;r.provider=harness;r.recordConfirmed=true},()=>{target.revision='e'.repeat(64)}]){
    change();await context.testPoll();calling();
   }
   await context.testPoll(true);calling();await readOn();calling();end();return;
  }
  const choices=[{id:1,label:'One'},{id:2,label:'Two'}];
  if(scenario==='question')state.question={token:'q',title:'Which?',body:'Which?',draft_empty:true,multiple:false,choices};
  else state.approval={token:'q',state:'ready',kind:'permission',title:'Run?',body:'Run?',choices};
  await context.testPoll();calling();await readOn();calling();
  // Spoken words never answer it, and do not wait behind it.
  const before=calls.filter(c=>['prepare','commit'].includes(c.op)).length;
  pcm();await wait(()=>sheet.find(e=>e.textContent==='Not sent · Answer on screen'));
  state.question=state.approval=undefined;await context.testPoll();await delay(1000);calling();
  assert.equal(calls.filter(c=>['prepare','commit'].includes(c.op)).length,before);
  assert.equal(doc.querySelector('#terminal-text').value,'');
  pcm();await wait(()=>calls.filter(c=>c.op==='commit').length===2);end();return;
 }
 if(scenario==='provider'){
  r.provider='Claude';r.recordVersion++;
  await context.testPoll();
  assert.equal(sheet.find(e=>e.className==='voice-mode')?.textContent,'Dictation');
  assert.ok(sheet.find(e=>e.textContent==='Recipient changed · Dictation'));
  assert.ok(!track.stopped);
  assert.equal(state.mode.mode,'listen');
  await state.ws.onmessage({data:JSON.stringify({generation:sentGeneration,text:'Late speech'})});
  pcm();
  await wait(()=>doc.querySelector('#terminal-text').value==='Check offline mode');
  assert.ok(!calls.some(c=>c.op==='commit'));
  end();
  return;
 }
 if(scenario==='revision'){
  target.revision='e'.repeat(64);
  await context.testPoll();
  assert.equal(sheet.find(e=>e.title==='End call')?.title,'End call');
  assert.ok(!track.stopped);
  pcm();
 }else if(scenario==='history'){
  r.recordConfirmed=false;r.recordVersion++;r.provider='';
  await context.testPoll();
  pcm();
  await wait(()=>sheet.find(e=>e.textContent==='Waiting to send follow-up'));
  assert.ok(!track.stopped);
  assert.ok(!calls.some(c=>c.op==='prepare'));
  r.recordVersion++;r.provider=harness;r.recordConfirmed=true;
  await context.testPoll();
  assert.equal(sheet.find(e=>e.title==='End call')?.title,'End call');
 }else if(scenario==='preview'){
  state.previewFailed=true;
  await context.testPoll();await context.testPoll();
  pcm();
  await wait(()=>sheet.find(e=>e.textContent==='Waiting to send follow-up'));
  assert.ok(!track.stopped);
  assert.ok(!calls.some(c=>c.op==='prepare'));
  state.previewFailed=false;
  await context.testPoll(true);
 }else pcm();
 if(scenario==='first-unknown'){
  await wait(()=>sheet.find(e=>e.textContent==='Delivery unconfirmed. Check the terminal.'));
  assert.ok(!track.stopped);
  assert.equal(calls.filter(c=>c.op==='status').length,1);
  assert.equal(calls.filter(c=>c.op==='commit').length,1);
  await state.ws.onmessage({data:JSON.stringify({generation:sentGeneration,text:'Another question'})});
  assert.equal(calls.filter(c=>c.op==='commit').length,2);
  assert.equal(calls.filter(c=>c.op==='prepare').at(-1).body.text.replace(VOICE_TAG,''),'Another question');
 }
 if(follow){
  const modes=()=>calls.filter(c=>c.op==='prepare').map(c=>c.body.mode||'normal');
  const commits=()=>calls.filter(c=>c.op==='commit').length;
  await wait(()=>state.asked);
  assert.equal(state.mode.mode,'listen');
  state.working=true;
  if(scenario==='steer-null'){
   const field=doc.querySelector('#terminal-text');
   field.value='Manual draft';field.oninput();
  }
  pcm();
  if(scenario==='steer-unsupported'||scenario==='steer-refused'){
   await wait(()=>sheet.find(e=>e.textContent==='Waiting to send follow-up'));
   const before=scenario==='steer-refused'?['normal','steer']:['normal'];
   assert.deepEqual(modes(),before);
   assert.equal(commits(),before.length);
   if(scenario==='steer-unsupported'){
    state.elapsed=121000;
    await delay(450);
    await state.ws.onmessage({data:JSON.stringify({generation:state.mode.generation,text:'Then check sync'})});
    assert.ok(sheet.find(e=>e.textContent==='Check offline mode Then check sync'));
    assert.equal(commits(),before.length);
   }
   state.working=false;
   if(scenario==='steer-unsupported'){
    state.activity='unknown';
    pcm();
   }else{
    await delay(850);
    assert.equal(commits(),before.length,'A local poll is not a history refresh');
    state.historyAt=Date.now();
    r.append([...r.events,entry('priorAnswer','assistant','Offline mode works.')],null);
    await wait(()=>state.plays===1);
    await delay(450);
    assert.equal(commits(),before.length,'Do not send over the earlier reply');
    for(let i=1;i<=3;i++){
     state.source.onended();
     await wait(()=>i===3?state.mode.mode==='listen':state.plays===i+1);
    }
   }
   await wait(()=>state.plays===(scenario==='steer-refused'?4:1));
   assert.deepEqual(modes(),[...before,'normal']);
   if(scenario==='steer-unsupported')assert.equal(calls.filter(c=>c.op==='prepare').at(-1).body.text.replace(VOICE_TAG,''),
    'Check offline mode Then check sync Check offline mode');
  }else if(['steer-expired','steer-dictation','steer-draft','steer-null'].includes(scenario)){
   if(scenario==='steer-expired'||scenario==='steer-dictation'){
    await wait(()=>sheet.find(e=>e.textContent==='Waiting to send follow-up'));
    assert.ok(sheet.find(e=>e.className==='voice-caption'&&e.textContent==='Check offline mode'));
    state.elapsed=121000;
    await delay(450);
    const field=doc.querySelector('#terminal-text');
    field.value='Manual draft';field.oninput();
    if(scenario==='steer-dictation'){
     find('Dictation').onclick();
     assert.ok(find('End dictation'));
    }else end();
    assert.equal(field.value,'Manual draft Check offline mode');
    if(scenario==='steer-dictation')end();
    assert.equal(commits(),1);
    return;
   }
   const note=scenario==='steer-draft'?'Check terminal draft':'Not sent · Added to your message';
   await wait(()=>sheet.find(e=>e.textContent===note));
   await delay(450);
   assert.equal(commits(),scenario==='steer-draft'?2:1);
   assert.ok(ending());
   assert.ok(!track.stopped);
   if(scenario==='steer-draft'||scenario==='steer-null'){
    const field=doc.querySelector('#terminal-text');
    if(scenario==='steer-null')assert.equal(field.value,'Manual draft Check offline mode');
    field.value='';field.oninput();
   }
   state.working=false;
   await state.ws.onmessage({data:JSON.stringify({generation:state.mode.generation,text:'Another question'})});
   await wait(()=>state.plays===1);
   assert.equal(calls.filter(c=>c.op==='prepare').at(-1).body.text.replace(VOICE_TAG,''),'Another question');
  }else if(scenario==='steer-unknown'){
   await wait(()=>sheet.find(e=>e.textContent==='Delivery unconfirmed. Check the terminal.'));
   assert.equal(calls.filter(c=>c.op==='status').length,1);
   assert.deepEqual(modes(),['normal','steer']);
   assert.equal(commits(),2);
   state.working=false;
   await state.ws.onmessage({data:JSON.stringify({generation:sentGeneration,text:'Another question'})});
   await wait(()=>state.plays===1);
   assert.equal(calls.filter(c=>c.op==='prepare').at(-1).body.text.replace(VOICE_TAG,''),'Another question');
  }else{
   await wait(()=>state.plays===1);
   assert.deepEqual(modes(),['normal','steer']);
  }
  assert.equal(state.spoken,'tts:say:Preston:Offline mode works.');
  assert.equal(commits(),modes().length);
  const wires=calls.filter(c=>c.op==='prepare').map(c=>c.body.text);
  for(const [i,wire] of wires.entries()){
   assert.match(wire,VOICE_TAG);
   assert.equal(wire.includes(VOICE_GUIDANCE),i===0);
   assert.equal(wire.split('[Voice ').length,2,'Only one tag per submission');
  }
  if(scenario==='steer-refused')assert.equal(wires[2],wires[1],'Retain the marker through fallback');
  if(scenario==='steer-queued')assert.deepEqual(calls.filter(c=>c.op==='queue'&&c.body.action==='queue').map(c=>c.body.text),[wires[1]]);
  find('Interrupt playback').onclick();
  end();
  return;
 }
 if(scenario==='prepare'){
  await wait(()=>state.release);
  find('Dictation').onclick();
  state.release();
  await delay(50);
  assert.ok(!calls.some(c=>c.op==='commit'));
  assert.ok(calls.some(c=>c.op==='cancel'&&c.body.intent==='i'));
  assert.ok(ending());
  assert.equal(doc.querySelector('#terminal-text').value,'Check offline mode');
  end();
  return;
 }
 if(scenario==='race'){
  await wait(()=>state.nextPage);
  await delay(420);
  assert.equal(state.spoken,undefined,'Do not read a different device’s answer');
  state.nextPage();
 }
 if(['empty','undated','no-clock','missing','no-zone'].includes(scenario)){
  await wait(()=>r.events.some(e=>e.id.startsWith('reply')));
  if(scenario==='missing')state.elapsed=20000;
  await wait(()=>state.spoken||r.heads.at(-1).find(e=>e.title==='Play reply'));
  assert.equal(state.spoken,undefined);
  const play=r.heads.at(-1).find(e=>e.title==='Play reply');
  assert.equal(play['aria-label'],'Play reply');
  // Recognition from the previous turn can arrive after capture resumes.
  await state.ws.onmessage({data:JSON.stringify({generation:sentGeneration,text:'Late speech'})});
  assert.equal(calls.filter(c=>c.op==='commit').length,1,'Late speech must not be sent');
  assert.equal(calls.filter(c=>c.op==='prepare').length,1);
  assert.equal(state.mode.mode,'listen');
  assert.equal(state.mode.generation,sentGeneration+1);
  play.onclick();
 }
 await wait(()=>state.plays===1);
 if(scenario==='echo'||scenario==='confirmed'){
  state.source.onended();
  await wait(()=>state.plays===2);
  state.ctx.currentTime=0.75;
  const previous=state.mode;
  state.port.onmessage({data:{...previous,detected:true}});
  assert.equal(state.mode.mode,'confirm');
  state.port.onmessage({data:{peak:0.06251,latency:20}});
  if(scenario==='confirmed'){
   const frame=new Uint8Array(641);frame[0]=1;
   state.port.onmessage({data:{generation:state.mode.generation,preRoll:[frame.buffer]}});
   await wait(()=>state.plays===3);
   assert.equal(calls.filter(c=>c.op==='commit').length,2);
   find('Interrupt playback').onclick();end();
   return;
  }
  state.port.onmessage({data:{generation:state.mode.generation,preRoll:[]}});
  assert.equal(state.plays,3,'Resume the interrupted clip after rejected detection');
  assert.equal(state.offset,0.75);
  assert.equal(state.mode.generation,previous.generation);
  state.source.onended();
  await wait(()=>state.plays===4);
  state.source.onended();
  await wait(()=>state.mode.mode==='listen');
  assert.equal(calls.filter(c=>c.op==='commit').length,1);
  end();
  return;
 }
 if(scenario==='voice-turns'){
  const preps=()=>calls.filter(c=>c.op==='prepare').map(c=>c.body.text);
  await wait(()=>state.plays===1);
  // Turn 1: fresh Converse turn carries guidance and not interrupted; input box stays clean.
  assert.equal(preps().length,1);
  assert.match(preps()[0],VOICE_TAG);
  assert.ok(preps()[0].includes(VOICE_GUIDANCE));
  assert.ok(!preps()[0].includes(VOICE_INTERRUPTED));
  assert.equal(doc.querySelector('#terminal-text').value,'','Sent draft must stay clean');
  // Manual interrupt sets interrupted for turn 2 only (guards M5).
  find('Interrupt playback').onclick();
  pcm();
  await wait(()=>state.plays===2);
  assert.equal(preps().length,2);
  assert.match(preps()[1],VOICE_TAG);
  assert.ok(!preps()[1].includes(VOICE_GUIDANCE));
  assert.ok(preps()[1].includes(VOICE_INTERRUPTED));
  // Normal playback end leaves interrupted cleared on turn 3 (guards M9).
  state.source.onended();
  await wait(()=>state.plays===3);
  state.source.onended();
  await wait(()=>state.plays===4);
  state.source.onended();
  await wait(()=>state.mode.mode==='listen');
  pcm();
  await wait(()=>state.plays===5);
  assert.equal(preps().length,3);
  assert.match(preps()[2],VOICE_TAG);
  assert.ok(!preps()[2].includes(VOICE_GUIDANCE));
  assert.ok(!preps()[2].includes(VOICE_INTERRUPTED));
  // Mode round-trip resets both guided and interrupted (guards M3).
  find('Interrupt playback').onclick();
  find('Dictation').onclick();
  const genBefore=state.mode.generation;
  find('Call').onclick();
  await wait(()=>state.mode.generation>genBefore&&state.mode.mode==='listen');
  pcm();
  await wait(()=>state.plays===6);
  assert.equal(preps().length,4);
  assert.match(preps()[3],VOICE_TAG);
  assert.ok(preps()[3].includes(VOICE_GUIDANCE));
  assert.ok(!preps()[3].includes(VOICE_INTERRUPTED));
  find('Interrupt playback').onclick();
  end();
  console.log('voice-turns ok');
  return;
 }
 if(scenario){
  if(['history','revision'].includes(scenario)){
   assert.equal(calls.filter(c=>c.op==='commit').length,1);
   assert.equal(calls.find(c=>c.op==='prepare').body.revision,target.revision);
  }
  assert.equal(state.spoken,'tts:say:Preston:Offline mode works.');
  find('Interrupt playback').onclick();end();return;
 }
 assert.equal(calls.filter(c=>c.op==='commit').length,1);
 const preps=calls.filter(c=>c.op==='prepare');
 assert.equal(preps[0].url,prefix+'/view/terminal/prepare');
 assert.ok(preps[0].body.text.startsWith('Check offline mode [Voice '),preps[0].body.text);
 assert.match(preps[0].body.text,VOICE_TAG);
 assert.ok(preps[0].body.text.includes(VOICE_GUIDANCE),'First Converse turn must include guidance');
 assert.ok(!preps[0].body.text.includes(VOICE_INTERRUPTED));
 assert.ok(!String(sheet.find(e=>e.className==='voice-caption')?.textContent||'').includes('[Voice '));
 const prior=state.mode;
 const stale=new ArrayBuffer(12);new DataView(stale).setUint32(0,prior.generation-1);
 state.ws.onmessage({data:stale});
 await delay(10);
 assert.equal(state.plays,1);
 state.port.onmessage({data:{...prior,detected:true}});
 assert.equal(state.stops,1);
 assert.equal(state.mode.mode,'confirm');
 const late=new ArrayBuffer(12);new DataView(late).setUint32(0,prior.generation);
 state.ws.onmessage({data:late});
 await delay(10);
 assert.equal(state.plays,1);
 // The worklet confirms post-stop speech and returns the buffered onset.
 const onset=new Uint8Array(641);onset[0]=1;
 state.port.onmessage({data:{generation:state.mode.generation,preRoll:[onset.buffer]}});
 await wait(()=>state.plays===2);
 assert.equal(calls.filter(c=>c.op==='commit').length,2);
 const second=calls.filter(c=>c.op==='prepare')[1].body.text;
 assert.ok(second.startsWith('Check offline mode [Voice '),second);
 assert.match(second,VOICE_TAG);
 assert.ok(!second.includes(VOICE_GUIDANCE),'Guided Converse turn must omit guidance');
 assert.ok(second.includes(VOICE_INTERRUPTED),'Interrupted Converse turn must include interrupted notice');
 state.ws.onmessage({data:late});
 await delay(10);
 assert.equal(state.plays,2);
 find('Interrupt playback').onclick();
 assert.equal(state.stops,2);
 if(peer){
  doc.hidden=true;
  for(const fn of listeners.visibilitychange)fn();
 }else end();
 assert.ok(track.stopped);
 console.log(harness,peer?'peer':'local','ok');
}
async function runLanguage(){
 const key='orrery.mobile.voice-language';
 const session=(initial,throws=false,locale={})=>run('codex',false,{key,initial,throws,...locale});
 const s1=await session();
 assert.deepEqual(s1.sent,[],'Unset language must send nothing on open');
 assert.equal(s1.find('Voice details')['aria-expanded'],'false');
 s1.find('Voice details').onclick();
 assert.equal(s1.find('Voice details')['aria-expanded'],'true');
 const dock=s1.sheet.find(e=>e.className==='voice-dock');
 assert.ok(dock.children[1].find(e=>e.className==='voice-note'&&e.textContent==='Language'),'Language row must appear first');
 assert.equal(dock.children[2].className,'voice-note','Echo cancellation note must appear between Language and Reply speed');
 assert.ok(dock.children[3].find(e=>e.className==='voice-note'&&String(e.textContent).startsWith('Reply speed')),'Reply speed must appear last');
 const group=s1.sheet.find(e=>e.className==='voice-languages');
 assert.equal(group?.role,'group');
 assert.equal(group['aria-label'],'Language');
 const pressed=s=>({auto:s.find('Auto language')['aria-pressed'],ja:s.find('Japanese')['aria-pressed'],en:s.find('English')['aria-pressed']});
 assert.equal(s1.find('Auto language').textContent,'Auto');
 assert.equal(s1.find('Japanese').textContent,'JA');
 assert.equal(s1.find('English').textContent,'EN');
 assert.deepEqual(pressed(s1),{auto:'false',ja:'false',en:'false'});
 s1.find('Japanese').onclick();
 assert.equal(s1.store.get(key),'ja');
 assert.deepEqual(pressed(s1),{auto:'false',ja:'true',en:'false'});
 assert.deepEqual(s1.sent,['language:ja']);
 s1.find('Japanese').onclick();
 assert.deepEqual(s1.sent,['language:ja'],'Clicking active language must not resend');
 s1.find('English').onclick();
 assert.equal(s1.store.get(key),'en');
 assert.deepEqual(pressed(s1),{auto:'false',ja:'false',en:'true'});
 s1.find('Auto language').onclick();
 assert.equal(s1.store.get(key),'auto');
 assert.deepEqual(pressed(s1),{auto:'true',ja:'false',en:'false'});
 assert.deepEqual(s1.sent,['language:ja','language:en','language:auto']);
 await s1.close();
 for(const [code,name] of [['auto','Auto language'],['ja','Japanese']]){
  const s=await session(code);
  await wait(()=>s.sent.length===1);
  assert.deepEqual(s.sent,['language:'+code]);
  s.find('Voice details').onclick();
  assert.equal(s.find(name)['aria-pressed'],'true');
  await s.close();
 }
 const bad=await session('fr');
 await delay(30);
 assert.deepEqual(bad.sent,[],'Invalid stored language must not be sent');
 bad.find('Voice details').onclick();
 assert.deepEqual(pressed(bad),{auto:'false',ja:'false',en:'false'});
 await bad.close();
 const blocked=await session(undefined,true);
 assert.deepEqual(blocked.sent,[]);
 blocked.find('Voice details').onclick();
 blocked.find('Japanese').onclick();
 assert.equal(blocked.find('Japanese')['aria-pressed'],'true');
 assert.deepEqual(blocked.sent,['language:ja']);
 await blocked.close();
 // Japanese browser locale defaults to JA when unset; explicit choice still wins.
 const jaDefault=await session(undefined,false,{languages:['ja-JP','en-US']});
 await wait(()=>jaDefault.sent.length===1);
 assert.deepEqual(jaDefault.sent,['language:ja']);
 jaDefault.find('Voice details').onclick();
 assert.deepEqual(pressed(jaDefault),{auto:'false',ja:'true',en:'false'});
 await jaDefault.close();
 const jaFallback=await session(undefined,false,{languages:[],language:'ja'});
 await wait(()=>jaFallback.sent.length===1);
 assert.deepEqual(jaFallback.sent,['language:ja']);
 await jaFallback.close();
 const enDefault=await session(undefined,false,{languages:['en-US','ja']});
 await delay(30);
 assert.deepEqual(enDefault.sent,[],'Non-ja primary locale must send nothing when unset');
 enDefault.find('Voice details').onclick();
 assert.deepEqual(pressed(enDefault),{auto:'false',ja:'false',en:'false'});
 await enDefault.close();
 const jaOverrideAuto=await session('auto',false,{languages:['ja-JP']});
 await wait(()=>jaOverrideAuto.sent.length===1);
 assert.deepEqual(jaOverrideAuto.sent,['language:auto']);
 jaOverrideAuto.find('Voice details').onclick();
 assert.deepEqual(pressed(jaOverrideAuto),{auto:'true',ja:'false',en:'false'});
 await jaOverrideAuto.close();
 const jaOverrideEn=await session('en',false,{languages:['ja-JP']});
 await wait(()=>jaOverrideEn.sent.length===1);
 assert.deepEqual(jaOverrideEn.sent,['language:en']);
 jaOverrideEn.find('Voice details').onclick();
 assert.deepEqual(pressed(jaOverrideEn),{auto:'false',ja:'false',en:'true'});
 await jaOverrideEn.close();
 console.log('language ok');
}
 async function runSensitivity(){
 const key='oc-voice-sensitivity';
 const session=(initial,throws=false,extra={})=>run('codex',false,{key,initial,throws,...extra});
 const pressed=s=>({low:s.find('Low sensitivity')['aria-pressed'],standard:s.find('Standard sensitivity')['aria-pressed'],high:s.find('High sensitivity')['aria-pressed']});
 const s1=await session();
 assert.equal(s1.state.mode.sensitivity,'standard','Default sensitivity must be standard');
 s1.find('Voice details').onclick();
 const group=s1.sheet.find(e=>e['aria-label']==='Interruption sensitivity');
 assert.equal(group?.role,'group');
 assert.equal(s1.find('Low sensitivity').textContent,'Low');
 assert.equal(s1.find('Standard sensitivity').textContent,'Standard');
 assert.equal(s1.find('High sensitivity').textContent,'High');
 assert.deepEqual(pressed(s1),{low:'false',standard:'true',high:'false'});
 const active=s1.state.mode;
 s1.find('High sensitivity').onclick();
 assert.equal(s1.store.get(key),'high');
 assert.deepEqual(pressed(s1),{low:'false',standard:'false',high:'true'});
 assert.equal(s1.state.mode,active,'Changing sensitivity must not interrupt active capture');
 s1.find('Low sensitivity').onclick();
 assert.equal(s1.store.get(key),'low');
 assert.deepEqual(pressed(s1),{low:'true',standard:'false',high:'false'});
 await s1.close();
 const s2=await session('low');
 assert.equal(s2.state.mode.sensitivity,'low','Saved sensitivity must apply to next session');
 s2.find('Voice details').onclick();
 assert.deepEqual(pressed(s2),{low:'true',standard:'false',high:'false'});
 await s2.close();
 const bad=await session('loud');
 assert.equal(bad.state.mode.sensitivity,'standard','Invalid stored sensitivity must fall back to standard');
 bad.find('Voice details').onclick();
 assert.deepEqual(pressed(bad),{low:'false',standard:'true',high:'false'});
 await bad.close();
 const blocked=await session(undefined,true);
 blocked.find('Voice details').onclick();
 blocked.find('High sensitivity').onclick();
 assert.deepEqual(pressed(blocked),{low:'false',standard:'false',high:'true'});
 await blocked.close();
 for(const extra of [{aec:undefined},{aecThrow:true}]){
  const noAec=await session('high',false,extra);
  noAec.find('Voice details').onclick();
  assert.ok(!noAec.sheet.find(e=>e['aria-label']==='Interruption sensitivity'),'Hide sensitivity when AEC cannot be verified');
  assert.ok(noAec.sheet.find(e=>e.textContent==='Tap the face to interrupt playback.'));
  await noAec.close();
 }
 console.log('sensitivity ok');
}
async function runKanaria(mode){
 const s=await run('codex',false,{key:'orrery.mobile.voice-language',languages:['ja-JP','en-US'],kanaria:mode});
 assert.equal(s.mode,'ok');
}
try{
 if(scenario==='older')olderPages();
 else if(scenario==='language')await runLanguage();
 else if(scenario==='sensitivity')await runSensitivity();
 else if(scenario==='voice-tag')voiceTagDisplay();
 else if(scenario?.startsWith('kanaria-'))await runKanaria(scenario);
 else if(scenario)await run(process.argv[4]||'codex',scenario.startsWith('notify-'));
 else for(const harness of ['claude','codex','dsh','hermes','antigravity'])for(const peer of [false,true])await run(harness,peer);
}finally{server.close()}
process.exit(0);
