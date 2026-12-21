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
// Exercise real pending rows and page merging. Only drawing and scrolling are stubbed.
function record(){
 const noop=()=>{};
 const heads=[];
 const ctx={heads,make:()=>new Element(),clock:noop,paintSpeaker:noop,root:{},events:[],latestPage:[],pending:[],seen:new Set(),matchedSends:new Set(),recordConfirmed:true,
  pendingRows:new WeakMap(),list:{children:[],querySelector:noop,querySelectorAll:()=>heads,insertBefore:noop,scrollHeight:0},
  MAX_KEPT:100,olderButton:{},CSS:{escape:x=>x},markdown:noop,replyMotion:noop,row:noop,eventRows:new Map(),syncFileChips:noop,
  atBottom:()=>false,loadThumbnails:noop,setStatus:noop,flyLandings:noop,releasePendingRow:noop,
  renderPending:noop,restore:noop,groupShellRows:noop,regroupTools:noop,refreshProfiles:noop,activity:noop};
 const between=(a,b)=>conversation.slice(conversation.indexOf('function '+a+'('),conversation.indexOf('function '+b+'('));
 vm.runInNewContext(conversation.slice(conversation.indexOf('let playbackButton='),conversation.indexOf('function refreshProfiles('))+
  between('keepPending','paintQueueAction')+between('settlePending','flyLandings')+
  between('append','reset')+between('beginPending','addPending'),ctx);
 ctx.row=e=>{if(e.role==='assistant')heads.push(ctx.speaker(e))};
 return ctx;
}
const commitTime=Date.parse('2030-01-01T10:00:00.500Z');
const entry=(id,role,text)=>({id,role,text,kind:'text',ts:'2030-01-01T10:00:01Z'});
function olderPages(){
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
 assert.equal(r.voiceReply(pending),'Current answer');
 const duplicate=r.beginPending(ask);duplicate.commitMs=commitTime;
 r.append([...fresh,entry('a','user',ask),entry('b','user',ask),entry('c','assistant','Ambiguous')],null);
 assert.equal(r.voiceReply(duplicate),false);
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
 assert.equal(delayed.voiceReply(waiting),null,'A late backfill must not be spoken after the prompt was matched');
 delayed.append([base,...fresh],null);
 assert.equal(delayed.voiceReply(waiting),'Current answer');
 delayed.append([base,...fresh,entry('extra','assistant','Another reply')],null);
 assert.equal(delayed.voiceReply(waiting),false);
 delayed.append(fresh,null);
 assert.equal(delayed.voiceReply(waiting),false,'Refuse a page with no pre-send boundary');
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
 for(let i=0;i<200;i++){if(fn())return;await delay(10)}
 assert.fail(String(fn));
};
class Element{
 constructor(){this.children=[];this.style={setProperty(){},getPropertyValue(){}};this.dataset={};this.isConnected=true;
  this.classList={toggle(){},contains(){return false},add(){},remove(){}}}
 append(...nodes){this.children.push(...nodes)}
 replaceChildren(...nodes){this.children=nodes}
 setAttribute(k,v){this[k]=v}
 addEventListener(){} remove(){} focus(){} after(){} closest(){} querySelectorAll(){return []}
 toggleAttribute(){} contains(){return false} matches(){return false}
 querySelector(s){return this.find(n=>s.startsWith('#')?n.id===s.slice(1):n.className?.split(' ').includes(s.slice(1)))||null}
 getBoundingClientRect(){return {top:0,right:300,width:300,height:60}}
 showModal(){this.open=true}
 close(){this.open=false}
 find(test){if(test(this))return this;for(const child of this.children){const n=child?.find?.(test);if(n)return n}}
}
async function run(harness,peer){
 const sheet=new Element(),calls=[],stream={getTracks:()=>[track],getAudioTracks:()=>[track]};
 const track={getSettings:()=>({echoCancellation:true}),stop(){this.stopped=true},addEventListener(){}};
 const find=title=>sheet.find(e=>e.title===title);
 const listeners={};
 const doc={querySelector:s=>s==='#terminal-sheet'?sheet:s.startsWith('#')?sheet.find(e=>e.id===s.slice(1))||new Element():null,
  querySelectorAll:()=>[],createElement:()=>new Element(),createElementNS:()=>new Element(),hidden:false,
  activeElement:new Element(),addEventListener(k,fn){(listeners[k]??=[]).push(fn)},documentElement:{dataset:{demoSync:'ready'}}};
 const state={plays:0,stops:0,streams:0},name='Atlas',prefix=peer?'/view/peer-relay/east':'';
 const fresh=['hermes','codex'].includes(harness);
 const identity=fresh?{mail_instance_id:'a'.repeat(32),mail_agent_id:9}:{};
 const target={choice:'c'.repeat(64),revision:'d'.repeat(64),name,pane_label:'Pane 1',harness,...identity};
 const r=record();
 if(scenario!=='empty')r.append([entry('base','assistant','Earlier answer')],null);
 const history={enabled:async()=>true,mount(){},element:()=>new Element(),unmount(){},restore(){},voiceRecord:()=>[1,harness],
  setVoicePlayback:r.setVoicePlayback,beginPending:r.beginPending,finishPending(item,ok){
   assert.ok(ok);
   r.finishPending(item,ok);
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
   if(!scenario)assert.equal(r.voiceReply(item),null);
   r.append([...r.events,entry('reply'+key,'assistant','Offline mode works.')],null);
  },voiceReply:r.voiceReply};
 const context={console,Date:class extends Date{static now(){return Date.now()+(state.elapsed||0)}},node:()=>new Element(),document:doc,TextEncoder,AbortController,MutationObserver:class{observe(){}},
  innerHeight:844,queueMicrotask,setTimeout,clearTimeout,ArrayBuffer,Uint8Array,DataView,
  addEventListener(){},scrollTo(){},history:{pushState(){}},location:{host:'reader.example.ts.net',protocol:'https:'},isSecureContext:true,
  navigator:{mediaDevices:{addEventListener(){},removeEventListener(){},async getUserMedia(){state.streams++;return stream}}},
  AudioContext:class{
   state='running';currentTime=0;constructor(){state.ctx=this}audioWorklet={addModule:async path=>assert.equal(path,'/view/voice/worklet.js')};
   async resume(){}async close(){}createMediaStreamSource(){return {connect(){},disconnect(){}}}
   async decodeAudioData(data){assert.equal(Buffer.from(data).toString('ascii',0,4),'RIFF');return {duration:3}}
   createBufferSource(){return state.source={connect(){},start(when,offset){state.offset=offset;state.plays++},stop(){state.stops++}}}
  },
  AudioWorkletNode:class{constructor(){state.port=this.port={postMessage(data){state.mode=data}}}connect(){}disconnect(){}},
  WebSocket:class extends WebSocket{
   send(data){if(typeof data==='string'&&data.startsWith('tts:say:'))state.spoken=data;super.send(data)}
   constructor(url){
   assert.equal(url,'wss://reader.example.ts.net/view/voice/ws');
   super('ws://127.0.0.1:'+server.address().port+'/view/voice/ws');state.ws=this;
  }},
  AGENTSTACK_DEMO:{portraitURL:()=>''},OrreryMobileConversation:history,
  OrreryMobileProfile:{target:()=>peer?{isRemote:true,baseName:name,relayPrefix:prefix,machine:{name:'East'}}:null},
  OrreryMobileAgent:{forName:()=>({harness})},
  fetch:async(url,options)=>{
   const op=url.split('/').pop(),body=options.body?JSON.parse(options.body):null;
   calls.push({op,url,body});
   let value={contract:'orrery-mobile-pane-v1',epoch:'b'.repeat(32),target};
   if(!body)Object.assign(value,{api:fresh?34:31,supported:fresh?'fresh-managed-pane':'legacy-managed-pane',enabled:true,ack:'tmux-command-accepted'});
   if(op==='targets')value.targets=[target];
   if(op==='preview')value.text='';
   if(op==='prepare'&&scenario==='prepare')await new Promise(resolve=>state.release=resolve);
   if(op==='prepare')Object.assign(value,{intent:'i',confirmation:'x',text:body.text,state:'prepared',expires_in:30});
   if(op==='commit')Object.assign(value,{intent:'i',state:'accepted',commit_received_ms:scenario==='no-clock'?undefined:commitTime});
   return {ok:true,text:async()=>JSON.stringify(value)};
  }};
 context.window=context;
 vm.createContext(context);
 vm.runInContext(voice,context);
 vm.runInContext('/* Common, opt-in pane terminal.'+terminal,context);
 await delay(0);
 await context.OrreryMobileTerminal.open(peer?'Atlas@east':name,identity,'conversation');
 await delay(5);
 assert.equal(state.streams,0);
 context.isSecureContext=false;
 find('Start voice').onclick();
 assert.ok(sheet.find(e=>e.textContent==='Microphone requires HTTPS.'));
 assert.equal(state.streams,0);
 context.isSecureContext=true;
 const media=context.navigator.mediaDevices;
 const getMic=media.getUserMedia;
 media.getUserMedia=async()=>{throw Object.assign(Error(),{name:'NotAllowedError'})};
 find('Start voice').onclick();
 await wait(()=>sheet.find(e=>e.textContent==='Allow microphone access in browser settings.'));
 assert.equal(state.ws,undefined);
 media.getUserMedia=getMic;
 if(scenario==='fold'||scenario==='compact'){
  Object.assign(context,{frameElement:new Element(),matchMedia:()=>({matches:true}),
   ResizeObserver:class{observe(){} disconnect(){}},
   OrreryMobilePane:{name,compact:()=>scenario==='fold',fold(){},expand:()=>true}});
  doc.documentElement.toggleAttribute=()=>{};
  doc.getElementById=()=>sheet;
  const workspace=script('workspace.js'),create=doc.createElement;
  doc.createElement=()=>Object.assign(new Element(),{isConnected:false});
  vm.runInContext(workspace.slice(workspace.indexOf('function initComposer()'),workspace.lastIndexOf('})();'))+';initComposer()',context);
  doc.createElement=create;
  if(scenario==='fold')sheet.find(n=>n.className==='reader-icon workspace-compose-button').onclick();
 }
 find('Start voice').onclick();
 await wait(()=>find('Converse'));
 find('Dictation').onclick();
 const pcm=()=>{const data=new Uint8Array(641);data[0]=1;state.port.onmessage({data:{generation:state.mode.generation,pcm:data.buffer,level:.1}})};
 await wait(()=>state.mode?.mode==='listen');
 pcm();
 await wait(()=>doc.querySelector('#terminal-text').value==='Check offline mode');
 assert.ok(!calls.some(c=>c.op==='commit'));
 const field=doc.querySelector('#terminal-text');field.value='';field.oninput();
 find('Converse').onclick();
 assert.ok(!find('Allow auto-send'));
 assert.ok(!sheet.find(e=>String(e.textContent).startsWith('Auto-send speech')));
 assert.equal(sheet.find(e=>e.className==='voice-mode')?.textContent,'Converse');
 await wait(()=>state.mode.mode==='listen'&&state.mode.generation>0);
 if(scenario==='converse'){
  find('End voice').onclick();
  console.log(harness,peer?'peer':'local','converse ok');
  return;
 }
 if(scenario==='fold'||scenario==='compact'){
  const compose=context.OrreryMobileComposer;
  assert.ok(find('End voice'));
  if(scenario==='fold')compose.fold(true);else compose.setCompact(true);
  assert.ok(track.stopped,'compact/fold must synchronously stop the track');
  pcm();
  const count=state.streams;
  find('Start voice').onclick();
  await delay(50);
  assert.equal(state.streams,count);
  assert.ok(!calls.some(c=>['prepare','commit'].includes(c.op)));
  return;
 }
 const sentGeneration=state.mode.generation;
 pcm();
 if(scenario==='prepare'){
  await wait(()=>state.release);
  find('Dictation').onclick();
  state.release();
  await delay(50);
  assert.ok(!calls.some(c=>c.op==='commit'));
  assert.ok(calls.some(c=>c.op==='cancel'&&c.body.intent==='i'));
  assert.ok(find('End voice'));
  assert.equal(doc.querySelector('#terminal-text').value,'Check offline mode');
  find('End voice').onclick();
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
   find('Interrupt playback').onclick();find('End voice').onclick();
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
  find('End voice').onclick();
  return;
 }
 if(scenario){
  assert.equal(state.spoken,'tts:say:Preston:Offline mode works.');
  find('Interrupt playback').onclick();find('End voice').onclick();return;
 }
 assert.equal(calls.filter(c=>c.op==='commit').length,1);
 const prep=calls.find(c=>c.op==='prepare');
 assert.equal(prep.url,prefix+'/view/terminal/prepare');
 assert.equal(prep.body.text,'Check offline mode');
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
 state.ws.onmessage({data:late});
 await delay(10);
 assert.equal(state.plays,2);
 find('Interrupt playback').onclick();
 assert.equal(state.stops,2);
 if(peer){
  doc.hidden=true;
  for(const fn of listeners.visibilitychange)fn();
 }else find('End voice').onclick();
 assert.ok(track.stopped);
 console.log(harness,peer?'peer':'local','ok');
}
async function runLanguage(){
 const KEY='orrery.mobile.voice-language';
 async function session(initial,throws=false){
  const store=new Map();
  if(initial!==undefined)store.set(KEY,initial);
  const sheet=new Element(),track={getSettings:()=>({echoCancellation:true}),stop(){this.stopped=true},addEventListener(){}};
  const stream={getTracks:()=>[track],getAudioTracks:()=>[track]};
  const find=title=>sheet.find(e=>e.title===title);
  const doc={querySelector:s=>s==='#terminal-sheet'?sheet:s.startsWith('#')?sheet.find(e=>e.id===s.slice(1))||new Element():null,
   querySelectorAll:()=>[],createElement:()=>new Element(),createElementNS:()=>new Element(),hidden:false,
   activeElement:new Element(),addEventListener(){},documentElement:{dataset:{demoSync:'ready'}}};
  const sent=[],onOpenEvents=[];
  let ready=false,opened=false,closed=false;
  const target={choice:'c'.repeat(64),revision:'d'.repeat(64),name:'Atlas',pane_label:'Pane 1',harness:'codex',
   mail_instance_id:'a'.repeat(32),mail_agent_id:9};
  const storage={
   getItem(k){if(throws)throw Error('blocked');return store.has(k)?store.get(k):null},
   setItem(k,v){if(throws)throw Error('blocked');store.set(k,String(v))}
  };
  const history={enabled:async()=>true,mount(){},element:()=>new Element(),unmount(){},restore(){},
   voiceRecord:()=>[1,'codex'],setVoicePlayback(){},beginPending(){},finishPending(){},voiceReply:()=>null};
  const context={console,Date,node:()=>new Element(),document:doc,TextEncoder,AbortController,MutationObserver:class{observe(){}},
   innerHeight:844,queueMicrotask,setTimeout,clearTimeout,ArrayBuffer,Uint8Array,DataView,localStorage:storage,
   addEventListener(){},scrollTo(){},history:{pushState(){}},location:{host:'reader.example.ts.net',protocol:'https:'},isSecureContext:true,
   navigator:{mediaDevices:{addEventListener(){},removeEventListener(){},async getUserMedia(){return stream}}},
   AudioContext:class{
    state='running';currentTime=0;audioWorklet={addModule:async()=>{}};
    async resume(){}async close(){}createMediaStreamSource(){return {connect(){},disconnect(){}}}
   },
   AudioWorkletNode:class{constructor(){this.port={postMessage(){}}}connect(){}disconnect(){}},
   WebSocket:class extends WebSocket{
    send(data){if(typeof data==='string')sent.push(data);super.send(data)}
    constructor(url){
     assert.equal(url,'wss://reader.example.ts.net/view/voice/ws');
     super('ws://127.0.0.1:'+server.address().port+'/view/voice/ws');
     this.addEventListener('open',()=>{opened=true;onOpenEvents.push(...sent)});
     this.addEventListener('message',ev=>{if(typeof ev.data==='string'&&JSON.parse(ev.data).ready)ready=true});
     this.addEventListener('close',()=>{closed=true});
    }
   },
   AGENTSTACK_DEMO:{portraitURL:()=>''},OrreryMobileConversation:history,
   OrreryMobileProfile:{target:()=>null},OrreryMobileAgent:{forName:()=>({harness:'codex'})},
   fetch:async(url,options)=>{
    const op=url.split('/').pop(),body=options.body?JSON.parse(options.body):null;
    let value={contract:'orrery-mobile-pane-v1',epoch:'b'.repeat(32),target};
    if(!body)Object.assign(value,{api:34,supported:'fresh-managed-pane',enabled:true,ack:'tmux-command-accepted'});
    if(op==='targets')value.targets=[target];
    if(op==='preview')value.text='';
    return {ok:true,text:async()=>JSON.stringify(value)};
   }};
  context.window=context;
  vm.createContext(context);
  vm.runInContext(voice,context);
  vm.runInContext('/* Common, opt-in pane terminal.'+terminal,context);
  await delay(0);
  await context.OrreryMobileTerminal.open('Atlas',{mail_instance_id:'a'.repeat(32),mail_agent_id:9},'conversation');
  await delay(5);
  find('Start voice').onclick();
  await wait(()=>opened&&ready&&find('Voice details'));
  return {sheet,find,sent,onOpenEvents,store,async close(){find('End voice').onclick();await wait(()=>closed)}};
 }
 const s1=await session();
 assert.deepEqual(s1.sent,[],'Unset language must send nothing on open');
 assert.equal(s1.find('Voice details')['aria-expanded'],'false');
 s1.find('Voice details').onclick();
 assert.equal(s1.find('Voice details')['aria-expanded'],'true');
 assert.ok(s1.sheet.find(e=>e.className==='voice-note'&&e.textContent==='Language'));
 const group=s1.sheet.find(e=>e.className==='voice-languages');
 assert.ok(group,'Missing language pill group');
 assert.equal(group.role,'group');
 assert.equal(group['aria-label'],'Language');
 const pressed=()=>{
  const btn=name=>s1.find(name);
  return {auto:btn('Auto language')['aria-pressed'],ja:btn('Japanese')['aria-pressed'],en:btn('English')['aria-pressed']};
 };
 assert.equal(s1.find('Auto language').textContent,'自動');
 assert.equal(s1.find('Japanese').textContent,'JA');
 assert.equal(s1.find('English').textContent,'EN');
 assert.deepEqual(pressed(),{auto:'false',ja:'false',en:'false'});
 s1.find('Japanese').onclick();
 assert.equal(s1.store.get(KEY),'ja');
 assert.deepEqual(pressed(),{auto:'false',ja:'true',en:'false'});
 assert.deepEqual(s1.sent,['language:ja']);
 s1.find('Japanese').onclick();
 assert.deepEqual(s1.sent,['language:ja'],'Clicking active language must not resend');
 s1.find('English').onclick();
 assert.equal(s1.store.get(KEY),'en');
 assert.deepEqual(pressed(),{auto:'false',ja:'false',en:'true'});
 assert.deepEqual(s1.sent,['language:ja','language:en']);
 s1.find('Auto language').onclick();
 assert.equal(s1.store.get(KEY),'auto');
 assert.deepEqual(pressed(),{auto:'true',ja:'false',en:'false'});
 assert.deepEqual(s1.sent,['language:ja','language:en','language:auto']);
 await s1.close();
 const s2=await session('auto');
 await wait(()=>s2.sent.length===1);
 assert.deepEqual(s2.sent,['language:auto']);
 s2.find('Voice details').onclick();
 assert.equal(s2.find('Auto language')['aria-pressed'],'true');
 await s2.close();
 const s3=await session('ja');
 await wait(()=>s3.sent.length===1);
 assert.deepEqual(s3.sent,['language:ja']);
 s3.find('Voice details').onclick();
 assert.equal(s3.find('Japanese')['aria-pressed'],'true');
 await s3.close();
 const s4=await session('fr');
 await delay(30);
 assert.deepEqual(s4.sent,[],'Invalid stored language must not be sent');
 s4.find('Voice details').onclick();
 assert.equal(s4.find('Auto language')['aria-pressed'],'false');
 assert.equal(s4.find('Japanese')['aria-pressed'],'false');
 assert.equal(s4.find('English')['aria-pressed'],'false');
 await s4.close();
 const s5=await session(undefined,true);
 assert.deepEqual(s5.sent,[]);
 s5.find('Voice details').onclick();
 s5.find('Japanese').onclick();
 assert.equal(s5.find('Japanese')['aria-pressed'],'true');
 assert.deepEqual(s5.sent,['language:ja']);
 await s5.close();
 console.log('language ok');
}
try{
 if(scenario==='older')olderPages();
 else if(scenario==='language')await runLanguage();
 else if(scenario)await run('codex',false);
 else for(const harness of ['claude','codex','dsh','hermes','antigravity'])for(const peer of [false,true])await run(harness,peer);
}finally{server.close()}
process.exit(0);
