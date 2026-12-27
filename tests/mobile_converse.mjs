// A whole spoken conversation on a virtual clock: the real voice controller and
// the real reply selection, with a scripted agent, history page, gateway and phone.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const source=name=>readFileSync(new URL('../dashboard/mobile/'+name,import.meta.url),'utf8');
const voice=source('reader_voice.js'),conversation=source('conversation.js');
const START=Date.parse('2030-01-01T10:00:00Z');

export function phone({page=40,poll=5000,steps=false,scientists,voices,name='Atlas',remote=false,demo=false,marks=false,language,provider='',agent:userAgent='',sinks=''}={}){
 let now=START,serial=0;
 const timers=new Map(),log=[],heard=[],started=[],spoke=[],sent=[],record=[],commands=[];
 const setTimeout=(f,ms=0)=>{timers.set(++serial,{at:now+Math.max(0,ms),f});return serial};
 const clearTimeout=id=>timers.delete(id);
 const settle=async()=>{for(let i=0;i<25;i++)await null};
 async function pass(ms){
  const end=now+ms;
  for(;;){
   await settle();
   const [id,next]=[...timers].reduce((a,b)=>!a||b[1].at<a[1].at?b:a,null)||[];
   if(!next||next.at>end)break;
   timers.delete(id);now=Math.max(now,next.at);next.f();
  }
  now=end;await settle();
 }
 class Clock extends Date{constructor(...a){super(...(a.length?a:[now]))}static now(){return now}}
 class Element{
  constructor(){this.children=[];this.style={};this.dataset={}}
  append(...n){this.children.push(...n)}replaceChildren(...n){this.children=n}setAttribute(){}
 }
 // --- the phone's history page, refreshed as the Reader does ---
 const root={},reader={latestPage:[],recordConfirmed:true,root,markdown:()=>null,Date:Clock,spoken:null,provider,
  // A token is the number of events before the page it opens.
  request:async token=>older?{ok:true,events:record.slice(Math.max(0,token-page),token),older:Math.max(0,token-page)||null}:{ok:false}};
 vm.createContext(reader);
 vm.runInContext(conversation.slice(conversation.indexOf('function voiceReply('),conversation.indexOf('function finishPending(')),reader);
 let historyAt=now,online=true,history=true,older=true,cut=0;
 const refresh=async()=>{
  if(online&&history&&!page_.document.hidden){
   const at=now,start=Math.max(0,record.length-page);
   reader.latestPage=await reader.joinedPage({events:record.slice(start),older:start||null},()=>true);historyAt=at;
  }
  setTimeout(refresh,poll);
 };
 const write=(kind,role,text,extra={})=>record.push({id:'e'+(++cut),kind,role,text,ts:new Clock().toISOString(),...extra});
 write('text','assistant','Earlier answer');
 reader.latestPage=[...record];setTimeout(refresh,poll);
 // --- the agent: replays one scripted turn for each prompt ---
 let working=false,turn=0,script=[];
 const agent={get working(){return working},plan:steps=>script.push(steps)};
 function take(text){
  if(steps)write('system','assistant','',{kind:'tool',step_turn:{phase:'start',id:'t'+(++turn)}});
  write('text','user',text);
  const id='t'+turn;
  setTimeout(()=>{working=true},1500);           // The roster lags behind the terminal.
  let at=0;
  for(const [delay,what,value] of script.shift()||[]){
   at+=delay;
   setTimeout(()=>{
    if(what==='say')write('text','assistant',value);
    else if(what==='tools')for(let i=0;i<value;i++)write('tool','assistant','Bash');
    else if(what==='mail')write('mail','user','Notice');
   },at);
  }
  setTimeout(()=>{if(steps)write('system','assistant','',{kind:'tool',step_turn:{phase:'end',id}})},at+100);
  setTimeout(()=>{working=false},at+1500);
 }
 // --- the gateway: one clip for each sentence, one second for ten characters ---
 let socket,port,context,capture={},source=null,clips=[],generation=0,text='';
 const connections=[],listen=data=>online&&socket.readyState===1&&socket.onmessage?.({data});
 const event=value=>setTimeout(()=>{if(socket.readyState===1)listen(JSON.stringify(value))},5);
 const clip=()=>{
  const g=generation;
  if(!clips.length)return event({tts:'end',generation:g});
  const [sentence]=clips;
  setTimeout(()=>{
   if(g!==generation||socket.readyState!==1)return;
   const data=new ArrayBuffer(12);new DataView(data).setUint32(0,g);
   data.sentence=sentence;clips.shift();listen(data);
  },300);
 };
 class WebSocket{
  static OPEN=1;readyState=1;bufferedAmount=0;
  constructor(){
   connections.push(now);socket=this;
   setTimeout(()=>{
    if(!online)return this.drop();
    generation=0;clips=[];this.onopen?.();event({ready:'fixture'});
   },5);
  }
  drop(){if(this.readyState===3)return;this.readyState=3;this.onclose?.()}
  close(){this.readyState=3}
  send(data){
   if(typeof data!=='string'||!online)return;
   if(data.startsWith('diag:'))log.push([Math.round((now-START)/1000),data.slice(5)]);
   else if(data==='tts:on')event({tts:'ready',...scientists&&{scientists},...marks&&{marks}});
   else if(/^(language|mark):/.test(data))commands.push(data);
   else if(['playback','barge_in','playback_end'].includes(data)){generation++;clips=[]}
   else if(data.startsWith('tts:say:')){
    text=data.split(':').slice(3).join(':');started.push(text);spoke.push(data.split(':')[2]);
    clips=text.match(/[^.]+\.?/g).map(x=>x.trim()).filter(Boolean);clip();
   }else if(data==='tts:next'){if(!clips.length)heard.push(text);clip()}
  }
 }
 let microphones=0,locks=0,blocked=false,silent=0,heardBy=null,track=null,opened=0,denied='',muted=false,devices=['Speakerphone','Headset earpiece'],asking=false,buzzes=0;const tones=[];const stops=[];
 // The output takes the volume for calls only if a microphone is open when it opens.
 // It closes after 35 s without sound, and opens again for the next one.
 const order=[],volumes=[];let output=null;
 const openOutput=()=>{output={volume:microphones?'call':'media',at:now}};
 const open=()=>{
  opened++;if(denied)throw Object.assign(Error(),{name:denied});
  microphones++;order.push('microphone');let live=true;
  track={muted,getSettings:()=>({echoCancellation:true}),stop(){if(live)microphones--;live=false}};
  return {getTracks:()=>[track],getAudioTracks:()=>[track]};
 };
 const listeners={},on=(name,f)=>(listeners[name]??=[]).push(f);
 const dispatchEvent=event=>{for(const f of listeners[event.type]||[])f(event);return !event.defaultPrevented};
 const fire=name=>dispatchEvent(new Event(name));
 const saved=new Map(language?[['orrery.mobile.voice-language',language]]:[]);
 const page_={localStorage:{getItem:key=>saved.get(key)??null,setItem:(key,value)=>saved.set(key,value)},
  Event,document:{hidden:false,createElement:()=>new Element(),addEventListener:on,dispatchEvent},
  navigator:{userAgent,vibrate(){buzzes++},mediaDevices:{getUserMedia:async()=>open(),addEventListener:on,
   enumerateDevices:async()=>devices.map(label=>({kind:'audioinput',label})),
   removeEventListener(name,f){listeners[name]=listeners[name]?.filter(x=>x!==f)}},
   wakeLock:{request:async()=>{locks++;return {release:async()=>{locks--}}}},languages:['ja']},location:{host:'reader',protocol:'https:'},
  isSecureContext:true,addEventListener:on,crypto:globalThis.crypto,setTimeout,clearTimeout,Date:Clock,WebSocket,
  ArrayBuffer,DataView,Uint8Array,console,OrreryDemo:{on:!!demo,mask:text=>demo&&text===demo?'hidden':text},
  fetch:async path=>{assert.equal(path,'/view/voice/voices');if(!voices)throw Error('offline');return {ok:true,json:async()=>voices}},
  AudioContext:class{
   get state(){return blocked||this.silent&&sinks==='stuck'?'suspended':'running'}audioWorklet={addModule:async()=>{}};constructor(options){this.silent=options?.sinkId?.type==='none';if(this.silent){if(sinks==='refused')throw Error('refused');silent++;return}context=this;order.push('output');openOutput()}
   get currentTime(){return (now-START)/1000+(this.silent?500:0)}get outputLatency(){return .1}
   resume(){return blocked||this.silent&&sinks==='stuck'?new Promise(()=>{}):Promise.resolve()}async close(){if(this.silent)silent--}createMediaStreamSource(){heardBy=this.silent?'silent':'output';return {connect(){},disconnect(){}}}
   async decodeAudioData(data){return {data}}
   createOscillator(){const tone={connect(){},frequency:{},start:()=>tones.push(tone.frequency.value),stop(){}};return tone}
   createGain(){return {connect(){},gain:{setValueAtTime(){},linearRampToValueAtTime(){}}}}
   createBufferSource(){
    let done;
    return {connect(){},stop(){clearTimeout(done);source=null},playbackRate:{value:1},
     start(_,offset){
      if(now-output.at>35000)openOutput();output.at=now;volumes.push(output.volume);
      source=this;const seconds=Math.max(1,this.buffer.data.sentence.length/10);
      done=setTimeout(()=>{if(blocked)return;source=null;this.onended?.()},(seconds-offset)*1000);
     }};
   }
  },
  AudioWorkletNode:class{constructor(on){this.context=on;port=this.port={postMessage:data=>{capture=data;if(data.stoppedAt!==undefined)stops.push(data.stoppedAt-on.currentTime)}}}connect(){}disconnect(){}}};
 // slice() on the clip must keep its sentence.
 ArrayBuffer.prototype.slice=new Proxy(ArrayBuffer.prototype.slice,{apply(f,self,args){
  const copy=Reflect.apply(f,self,args);copy.sentence=self.sentence;return copy}});
 if(sinks)page_.AudioContext.prototype.setSinkId=()=>{};
 page_.window=page_;vm.createContext(page_);vm.runInContext(voice,page_);
 let play=null,recipient='here',visits=0,ready=true;
 const ui=page_.OrreryReaderVoice.create({
  speaker:()=>({name,remote}),target:()=>page_.document.hidden||!recipient?'':recipient+visits,identity:()=>recipient,ready:()=>ready,asking:()=>asking,recipient:()=>'Atlas',draft:()=>true,working:()=>working,canSteer:()=>steer,
  historyAt:()=>historyAt,reply:(item,late)=>reader.voiceReply(item,late),
  playback:factory=>{play=factory},
  send:async(body,current,wire,steered)=>submit(body,wire,steered)});
 function submit(body,wire,steered,merged){
  const item={text:wire,owner:root,before:new Set(reader.latestPage.map(e=>e.id)),tailId:reader.latestPage.at(-1)?.id,
   commitMs:now};
  sent.push(body);
  const wait=()=>working&&!steered?setTimeout(wait,500):take(wire);
  if(!merged)setTimeout(wait,400);
  return item;
 }
 let steer=false;
 const dock=new Element(),row=new Element();ui.mount(dock,row);
 const find=(node,title)=>node.title===title?node:node.children?.map(x=>find(x,title)).find(Boolean);
 const click=title=>(find(dock,title)||find(row,title)).onclick();
 const texts=node=>[node.textContent,...(node.children||[]).flatMap(texts)].filter(Boolean);
 const frame=voiced=>{const data=new Uint8Array(641);data[0]=voiced;return data.buffer};
 // The microphone delivers 20 ms frames all the time.
 let voiced=0;
 (function hear(){
  if(microphones&&capture.mode==='listen')port.onmessage({data:{pcm:frame(voiced),level:voiced?.1:0,generation:capture.generation}});
  setTimeout(hear,20);
 })();
 const sound=async(ms,on=1)=>{voiced=on;await pass(ms);voiced=0};
 // What the browser says about the microphone.
 const mic=type=>{
  if(type==='devicechange')return fire(type);
  if(type!=='ended')track.muted=type==='mute';
  track['on'+type]?.({type});
 };
 return {
  mic,tones,look(){ui.check()},leave(){ui.close('Recipient changed','reader')},get buzzes(){return buzzes},set asking(v){asking=v},set devices(v){devices=v},set denied(v){denied=v},set muted(v){muted=v},get opened(){return opened},
  pass,agent,log,order,volumes,heard,started,spoke,sent,record,sound,write,commands,
  startReading(){
   page_.readerPlayback=new AbortController();
   vm.runInContext(conversation.slice(conversation.indexOf('const playbackHost='),conversation.indexOf('function stopReading(')),page_);
   return page_.readerPlayback.signal;
  },
  get screen(){return texts(dock)},
  has:title=>!!(find(dock,title)||find(row,title)),
  tell:value=>listen(JSON.stringify({generation:capture.generation,...value})),
  get play(){return play},get now(){return now-START},get speaking(){return !!source},get active(){return ui.active()},
  get heardBy(){return heardBy},get silent(){return silent},stops,
  get microphones(){return microphones},get locks(){return locks},get connections(){return connections.length},
  // A message sent by hand. mobile.js reports it once the terminal has it.
  hand(text,merged){const item=submit(text,text,false,merged);reader.voiceTyped(item);ui.follow(item)},
  set online(v){online=v},set history(v){history=v},set blocked(v){blocked=v},set recipient(v){recipient=v},set ready(v){ready=v},click,
  drop(){socket.drop()},
  hide(){page_.document.hidden=true;historyAt=null;fire('visibilitychange')},
  show(){page_.document.hidden=false;visits++;fire('visibilitychange')},set steer(v){steer=v},set page(v){page=v},set older(v){older=v},
  async open(){click('Call');await pass(1000)},
  // Talk for a moment. The gateway answers with the words, or with nothing for noise.
  async talk(words,ms=1000,recognition=500,note={}){
   await sound(ms);await sound(1000+recognition,0);
   if(words){listen(JSON.stringify({generation:capture.generation,text:words,...note}));await pass(10)}
  },
  // Sound over a playing reply. The worklet reports it, then confirms speech or an echo.
  async over(confirmed=true){
   assert.equal(capture.mode,'monitor');const {generation,clip}=capture;
   port.onmessage({data:{detected:true,generation,clip}});await pass(220);
   port.onmessage({data:{peak:.4,latency:20}});
   port.onmessage({data:{preRoll:confirmed?[frame(1)]:[],generation:capture.generation}});
   if(confirmed)capture={...capture,mode:'listen'};
   await pass(10);
  },
  async until(test,ms=60000){for(let t=0;t<ms&&!test();t+=100)await pass(100);assert.ok(test(),'timed out: '+test)},
 };
}

const cases={
 // An end that nobody asked for leaves its cause in the record.
 async closed_why(){
  const ends={cockpit:p=>p.tell({error:'x'})};
  for(const [why,end] of Object.entries(ends)){
   const p=phone();await p.open();p.agent.plan([[2400,'say','One. Two. A last long sentence.']]);
   await p.talk('How is it?');await p.until(()=>p.speaking);await p.pass(500);p.log.length=0;
   end(p);await p.pass(1000);assert.ok(!p.active,why);
   assert.deepEqual(p.log.map(x=>x[1]),['session_error','closed_'+why,'unread_closed'],why);
  }
 },
 // The Reader cannot tell for a moment who the call is with: it waits with a closed microphone.
 async lost_recipient(){
  // Off the screen meanwhile: the ten seconds count from the next look.
  const q=phone();await q.open();q.recipient='';await q.pass(1000);q.hide();await q.pass(60000);q.show();await q.pass(2000);
  q.recipient='here';await q.pass(8000);assert.deepEqual([q.active,q.microphones],[true,1]);
  for(const [away,back] of [[300,'here'],[7000,'here'],[3000,'other'],[60000,'here']]){
   const p=phone();await p.open();p.agent.plan([[2400,'say','One. Two. A last long sentence.']]);
   await p.talk('How is it?');await p.until(()=>p.speaking);await p.pass(500);
   p.recipient='';await p.pass(400);assert.deepEqual([p.microphones,p.speaking],[0,false]);await p.pass(away-400>0?away-400:0);
   p.recipient=back;await p.pass(30000);
   const stays=back==='here'&&away<10000;
   assert.deepEqual([p.active,p.heard,p.microphones],[stays,stays?['One. Two. A last long sentence.']:[],stays?1:0],away+back);
   if(!stays)assert.ok(p.screen.includes('Recipient changed'));
  }
 },
 // Whatever happens to the microphone, the call stays, the whole reply is read, and
 // the row never says that it listens while it cannot.
 async microphone(){
  const android='Mozilla/5.0 (Linux; Android 15) Chrome/140',iphone='Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)';
  const listens=p=>p.screen.some(x=>x==='Ready'||x==='Listening');
  const talk=async(options={})=>{
   const p=phone({agent:android,sinks:'work',...options});await p.open();p.agent.plan([[2400,'say','One. Two. A last long sentence.'],[3000,'say','More.']]);
   await p.talk('How is it?');await p.until(()=>p.speaking);await p.pass(500);p.log.length=0;return p;
  };
  const words=p=>p.log.map(x=>x[1]),all=['One. Two. A last long sentence.','More.'];
  for(const agent of [android,iphone]){
   // Another device appears: nothing stops.
   let p=await talk({agent});p.mic('devicechange');await p.pass(20000);
   assert.deepEqual([p.heard,p.started,words(p),p.opened],[all,all,['device_changed'],1]);assert.ok(listens(p));
   // A short silence: the reply goes on, and the same microphone listens again.
   p=await talk({agent});p.mic('mute');assert.ok(p.speaking);await p.pass(20000);
   assert.deepEqual([p.heard,p.opened],[all,1]);assert.ok(p.active&&!listens(p)&&p.screen.includes('Paused'));
   p.mic('unmute');assert.ok(listens(p));assert.deepEqual(words(p),['mic_muted','mic_back']);
   await p.pass(120000);assert.ok(p.active&&listens(p));assert.equal(p.opened,1);
   p.agent.plan([[2400,'say','Still here.']]);await p.talk('And now?');await p.pass(20000);assert.equal(p.heard.at(-1),'Still here.');
   // A long one: a touch brings it back. Nothing opens by itself, and no microphone stays open.
   p.mic('mute');await p.pass(600000);assert.deepEqual([p.opened,p.microphones,p.connections],[1,0,1]);assert.ok(p.active&&p.screen.includes('Tap to continue'));
   p.click('Continue call');await p.pass(5000);assert.deepEqual([p.opened,p.microphones],[2,1]);assert.ok(listens(p));
   // The microphone ends: a new one opens once, and the reply is read.
   p=await talk({agent});p.mic('ended');await p.pass(70000);
   assert.deepEqual(p.heard,all);assert.deepEqual([p.opened,p.microphones],[2,1]);assert.ok(listens(p));assert.deepEqual(words(p),['paused_microphone','resumed','reply_resumed']);
   p.mic('ended');await p.pass(1000);assert.ok(listens(p));                 // Much later: once more.
  }
  // A silent microphone does not cut a long line of replies off between two of them.
  const lines=Array.from({length:12},(_,i)=>'Reply number '+i+' has some words in it.');
  let p=phone({agent:iphone});await p.open();p.agent.plan(lines.map(x=>[1500,'say',x]));await p.talk('How is it?');await p.until(()=>p.speaking);
  p.mic('mute');await p.pass(120000);assert.deepEqual(p.heard,lines);
  // Safari can stop the output too. Nothing may stay open behind a reply that never ends.
  p=await talk({agent:iphone});p.blocked=true;p.mic('mute');await p.pass(60000);
  assert.deepEqual([p.microphones,p.speaking],[0,false]);assert.ok(p.screen.includes('Tap to continue'));
  p.blocked=false;p.click('Continue call');await p.pass(30000);assert.deepEqual(p.heard,all);
  // It ends again and again: no loop.
  p=await talk();p.mic('ended');await p.pass(3000);p.mic('ended');await p.pass(600000);
  assert.deepEqual([p.opened,p.microphones],[2,0]);assert.ok(p.active&&p.screen.includes('Tap to continue'));
  // No microphone, or one that another app holds: one attempt, then a touch, and the reply is still there.
  for(const denied of ['NotFoundError','NotReadableError']){
   p=await talk();p.denied=denied;p.mic('ended');await p.pass(600000);
   assert.equal(p.opened,2);assert.ok(p.active&&!listens(p)&&p.screen.includes('Tap to continue'));
   p.click('Continue call');await p.pass(20000);assert.equal(p.opened,3);
   p.denied='';p.click('Continue call');await p.pass(30000);assert.deepEqual(p.heard,all);assert.ok(listens(p));
  }
  // The permission is gone: a touch says so.
  p=await talk();p.denied='NotAllowedError';p.mic('ended');await p.pass(5000);assert.ok(!listens(p));
  p.click('Continue call');await p.pass(1000);assert.ok(!p.active&&p.screen.includes('Allow microphone access in browser settings.'));
  // A microphone that is already silent when it opens.
  p=phone({agent:iphone});p.muted=true;await p.open();assert.ok(p.active&&!listens(p));p.mic('unmute');assert.ok(listens(p));
  // Dictation has nothing to go on with.
  p=phone();p.click('Dictation');await p.pass(1000);p.mic('ended');assert.ok(!p.active&&p.screen.includes('Microphone stopped. Start again.'));
 },
 // A call that stops by itself is heard, felt and read. One that a person ends is not.
 async notices(){
  const talk=async(options={})=>{
   const p=phone(options);await p.open();p.agent.plan([[2400,'say','One. Two. A last long sentence.'],[3000,'say','More.']]);
   await p.talk('How is it?');await p.until(()=>p.speaking);await p.pass(500);return p;
  };
  const shows=(p,...texts)=>{for(const text of texts)assert.ok(p.screen.includes(text),text+' '+JSON.stringify(p.screen))};
  const ENDED=[660,440],PAUSED=[440,440],QUESTION=[523,784];
  let p=await talk();p.tell({error:'x'});await p.pass(1000);
  shows(p,'Call ended','Voice unavailable. Check cockpit.');assert.deepEqual([p.tones,p.buzzes],[ENDED,1]);
  p.click('Dismiss');assert.deepEqual(p.screen,[]);
  // Again within ten seconds: the words, no second sound.
  await p.open();await p.pass(500);p.tell({error:'x'});await p.pass(1000);shows(p,'Call ended');assert.deepEqual([p.tones.length,p.buzzes],[2,1]);
  await p.open();assert.ok(!p.screen.includes('Call ended'));
  // Ended by the person, or the Reader went to somebody else.
  for(const end of [p=>p.click('End call'),p=>p.leave()]){
   p=await talk();end(p);await p.pass(1000);assert.deepEqual([p.active,p.tones,p.buzzes,p.screen],[false,[],0,[]]);
  }
  // It never connected.
  p=phone();p.denied='NotAllowedError';await p.open();shows(p,"Call didn't start",'Allow microphone access in browser settings.');
  assert.deepEqual([p.tones,p.buzzes],[[],0]);
  p=phone();p.recipient='';await p.open();shows(p,"Call didn't start",'Wait for a verified conversation.');
  p=phone();p.denied='NotAllowedError';p.click('Dictation');await p.pass(100);assert.ok(!p.screen.includes("Call didn't start"));
  // The microphone does not come back: another sound.
  p=await talk();p.denied='NotFoundError';p.mic('ended');await p.pass(3000);shows(p,'Tap to continue','Microphone stopped');assert.deepEqual([p.tones,p.buzzes],[PAUSED,1]);
  // Without the headset nothing may sound: a buzz and the words, also where the call ends.
  const unplug=async(before=()=>{})=>{
   const p=phone();p.devices=['Speakerphone','Wired headset'];await p.open();await before(p);p.log.length=0;p.devices=['Speakerphone'];return p;
  };
  for(const type of ['devicechange','ended']){
   p=await unplug();p.mic(type);await p.pass(3000);
   shows(p,'Paused','Tap to continue','Headset disconnected');assert.deepEqual([p.tones,p.buzzes,p.microphones],[[],1,0],type);
   p.click('Continue call');await p.pass(3000);assert.ok(!p.screen.includes('Headset disconnected')&&p.microphones===1);
  }
  p=await unplug(p=>p.pass(1600000));p.mic('devicechange');await p.pass(1000);
  shows(p,'Call ended','Headset disconnected');assert.deepEqual([p.active,p.tones,p.buzzes,p.log.at(-1)[1]],[false,[],1,'closed_idle']);
  // Whatever stops the call next, a headset that is gone keeps it silent.
  for(const [name,text,stop] of [
   ['cannot reopen','Tap to continue',async p=>{p.denied='NotFoundError';p.mic('ended')}],
   ['stops twice','Tap to continue',async p=>{p.devices=['Speakerphone','Wired headset'];p.mic('ended');await p.pass(3000);assert.equal(p.microphones,1);p.devices=['Speakerphone'];p.denied='NotFoundError';p.mic('ended')}],
   ['recipient','Recipient changed',async p=>{p.mic('ended');await p.pass(100);p.recipient='Boreas';p.look()}],
   ['cockpit','Voice unavailable. Check cockpit.',async p=>{p.mic('devicechange');p.tell({error:'x'})}]]){
   p=await unplug();await stop(p);await p.pass(3000);shows(p,text);assert.deepEqual([p.tones,p.buzzes],[[],1],name);
   if(name==='recipient'){await p.open();assert.ok(p.active&&!p.screen.includes('Call ended'))}  // The new one can be called.
  }
  // A question: once, after the reply, and the words stay until it is answered.
  p=await talk();p.asking=true;p.look();assert.ok(p.speaking);assert.deepEqual(p.tones,[]);
  await p.until(()=>p.heard.length===2);await p.pass(1000);
  for(let i=0;i<5;i++){p.look();await p.pass(3000)}
  assert.deepEqual([p.tones,p.buzzes,p.active],[QUESTION,1,true]);shows(p,'Answer needed on screen');
  await p.sound(500);shows(p,'Answer needed on screen');
  p.asking=false;p.look();assert.ok(!p.screen.includes('Answer needed on screen'));
  p.asking=true;p.look();assert.deepEqual(p.tones,[...QUESTION,...QUESTION]);
  // No sound possible: the words are there.
  p=await talk();p.blocked=true;p.tell({error:'x'});await p.pass(100);shows(p,'Call ended');assert.deepEqual(p.tones,[]);
 },
 // Android: a headset that is gone stops the call until a touch, whenever it happens.
 async unplugged(){
  const phoneOnly=['Default','Speakerphone','Headset earpiece'],android='Mozilla/5.0 (Linux; Android 15) Chrome/140',all=['One. Two. A last long sentence.','More.'];
  const call=async(devices)=>{
   const p=phone({agent:android,sinks:'work'});p.devices=devices;await p.open();p.agent.plan([[2400,'say',all[0]],[9000,'say',all[1]]]);
   await p.talk('How is it?');await p.until(()=>p.speaking);await p.pass(500);p.log.length=0;return p;
  };
  const waits=async(p,why)=>{
   const {connections,opened}=p,started=p.started.length;await p.pass(60000);
   assert.deepEqual([p.active,p.speaking,p.microphones,p.connections,p.opened,p.started.length],[true,false,0,connections,opened,started],why);
   assert.ok(p.screen.includes('Tap to continue'),why);
   p.click('Continue call');await p.pass(40000);assert.deepEqual([p.heard,p.microphones],[all,1],why);
   p.mic('devicechange');await p.pass(3000);assert.equal(p.microphones,1,why);       // What is there now is accepted.
  };
  for(const headset of ['Wired headset','Bluetooth headset','USB audio']){
   const plugged=['Default','Speakerphone',headset];
   let p=await call(plugged);p.devices=phoneOnly;p.mic('devicechange');await p.pass(100);assert.ok(!p.speaking);await waits(p,headset);
   p=await call(plugged);p.devices=phoneOnly;p.mic('ended');await p.pass(3000);await waits(p,'the microphone first');
   p=await call(plugged);await p.until(()=>p.heard.length===1);await p.pass(300);assert.ok(!p.speaking);
   p.devices=phoneOnly;p.mic('devicechange');await p.pass(100);await waits(p,'between two replies');
   p=await call(plugged);p.hide();await p.pass(500);p.devices=phoneOnly;await p.pass(3000);p.show();await p.pass(3000);await waits(p,'off the screen');
  }
  // Back on the screen, the page still reads what it missed: one press is enough, also when that takes a while.
  for(const ms of [100,700,4000]){
   const p=await call(['Speakerphone','Bluetooth headset']);p.devices=phoneOnly;p.mic('devicechange');await p.pass(100);p.hide();await p.pass(3000);
   p.ready=false;p.show();await p.pass(1000);assert.ok(p.screen.includes('Tap to continue'));
   p.click('Continue call');await p.pass(ms);assert.ok(p.screen.includes('Reconnecting')&&!p.screen.includes('Headset disconnected'),'not ready for '+ms);
   p.ready=true;await p.pass(600);assert.equal(p.microphones,1,'soon after '+ms);await p.pass(40000);assert.deepEqual([p.heard,p.microphones],[all,1],ms);
  }
  // Plugged in, one of two left, only the earpiece, no names, or no list: the reply goes on.
  for(const [before,after] of [[phoneOnly,['Speakerphone','Wired headset']],[['Wired headset','Bluetooth headset'],['Bluetooth headset']],
    [phoneOnly,['Speakerphone']],[['Wired headset'],['','']],[['Wired headset'],[]],[['iPhone Microphone','AirPods'],['iPhone Microphone']]]){
   const p=await call(before);p.devices=after;p.mic('devicechange');await p.pass(40000);
   assert.deepEqual([p.heard,p.started,p.opened],[all,all,1],after.join());
  }
 },
 // One press starts a call. Its row shows the connected time, and the face and End call do one thing each.
 async call_row(){
  const p=phone(),shows=text=>assert.ok(p.screen.includes(text),text+' '+JSON.stringify(p.screen));
  p.click('Call');p.click('End call');assert.ok(p.active);          // A double press.
  await p.pass(66100);shows('1:05');
  p.drop();await p.pass(100);shows('Paused');shows('Reconnecting');await p.pass(5000);
  const time=()=>{const [,m,s]=p.screen.map(x=>/^(\d+):(\d\d)$/.exec(x)).find(Boolean);return m*60+ +s};
  assert.ok(time()>=66&&time()<71,'without the pause: '+time());
  p.agent.plan([[2400,'say','A long answer that goes on.']]);await p.talk('How is it?');await p.until(()=>p.speaking);
  p.click('Interrupt playback');await p.pass(100);assert.ok(!p.speaking&&p.active);
  assert.equal(p.has('Interrupt playback'),false);
  p.hide();await p.pass(130000);p.blocked=true;p.show();await p.pass(8000);shows('Tap to continue');
  assert.ok(p.has('Continue voice'));                                // For the Android app.
  p.blocked=false;p.click('Continue call');await p.pass(8000);assert.equal(p.microphones,1);
  p.click('Dictation');await p.pass(100);assert.ok(p.active&&p.has('End dictation'));shows('Dictation');
  p.click('Call');await p.pass(2500);shows('0:02');                  // A new call, a new time.
  p.click('End call');await p.pass(100);assert.ok(!p.active&&p.has('Call')&&p.has('Dictation'));
 },
 // One conversation keeps one kind of volume: after a silence, and after a new connection.
 async volume(){
  const run=async agent=>{
   const p=phone({agent});await p.open();
   for(const text of ['One.','Two.','Three.']){
    p.agent.plan([[2400,'say',text]]);await p.talk('next');await p.until(()=>p.heard.includes(text));
    if(text==='One.')await p.pass(60000);
    else if(text==='Two.'){p.drop();await p.pass(8000);assert.equal(p.microphones,1);assert.ok(p.active)}
   }
   return p;
  };
  const android=await run('Mozilla/5.0 (Linux; Android 15) Chrome/140');
  assert.deepEqual([...new Set(android.volumes)],['call']);
  assert.deepEqual(android.order,['microphone','output','microphone','output']);
  // Safari must open the output under the touch, before it asks for the microphone.
  for(const agent of ['Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)','Mozilla/5.0 (Macintosh)'])
   assert.deepEqual((await run(agent)).order,['output','microphone','microphone']);
 },
 // On Android the microphone does not depend on the sound output. Elsewhere nothing changes.
 async own_clock(){
  const android='Mozilla/5.0 (Linux; Android 15) Chrome/140';
  for(const [options,by] of [[{agent:android,sinks:'work'},'silent'],[{agent:android,sinks:'refused'},'output'],[{agent:android},'output'],
    [{agent:'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)',sinks:'work'},'output'],[{agent:'Mozilla/5.0 (Macintosh)',sinks:'work'},'output']]){
   const p=phone(options),open=by==='silent'?1:0;await p.open();assert.deepEqual([p.heardBy,p.silent],[by,open]);
   p.agent.plan([[2400,'say','The first answer is here.']]);p.agent.plan([[2400,'say','Second.']]);
   await p.talk('one');await p.until(()=>p.speaking);await p.over(false);await p.until(()=>p.heard.length===1);
   // The stop is given in the clock of the microphone, so its delay stays right.
   assert.ok(p.stops.length===1&&Math.abs(p.stops[0]-.1)<1e-6,String(p.stops));
   p.drop();assert.equal(p.silent,0);await p.pass(8000);assert.deepEqual([p.silent,p.microphones],[open,1]);
   await p.talk('two');await p.until(()=>p.heard.includes('Second.'));
   p.hide();await p.pass(500);assert.deepEqual([p.silent,p.microphones],[0,0]);p.show();await p.pass(8000);assert.equal(p.silent,open);
   p.click('End call');await p.pass(100);assert.deepEqual([p.silent,p.microphones],[0,0]);
  }
  // A microphone context that never runs is not shown as ready.
  const stuck=phone({agent:android,sinks:'stuck'});stuck.click('Dictation');await stuck.pass(3000);assert.ok(stuck.active);await stuck.pass(2000);
  assert.deepEqual([stuck.active,stuck.silent,stuck.microphones],[false,0,0]);
  // A phone that wants a touch first gets no half-open conversation.
  const p=phone({agent:android,sinks:'work'});await p.open();p.hide();p.blocked=true;await p.pass(1000);p.show();await p.pass(8000);
  assert.deepEqual([p.silent,p.microphones],[0,0]);p.blocked=false;p.click('Continue call');await p.pass(8000);assert.deepEqual([p.silent,p.microphones],[1,1]);
 },
 // Speech in another language than the chosen one: shown once until the next
 // words, never spoken, never switched by itself.
 async language(){
  const shown='日本語に聞こえます';
  const p=phone({language:'en',scientists:['Planck'],name:'VastPlanck'});await p.open();p.commands.length=0;
  p.agent.plan([[2400,'say','It is done.'],[3000,'say','One more.']]);p.agent.plan([[2400,'say','Again.']]);p.agent.plan([[2400,'say','Third.']]);
  await p.talk('one',1500,500,{sounds:'ja'});
  assert.ok(p.screen.includes(shown)&&p.screen.includes('JA'));
  await p.pass(40000);
  assert.deepEqual(p.heard,['It is done.','One more.']);assert.deepEqual(p.spoke,['Preston+Planck','Preston+Planck']);
  assert.ok(p.screen.includes(shown));assert.deepEqual(p.commands,[]);
  // The next words take it away, and it does not come back in this conversation.
  await p.talk('two',1500,500,{sounds:'ja'});assert.ok(!p.screen.includes(shown));await p.pass(40000);
  assert.deepEqual(p.heard.slice(2),['Again.']);

  // One tap switches the language.
  const q=phone({language:'en'});await q.open();q.commands.length=0;q.agent.plan([[2400,'say','It is done.']]);
  await q.talk('one',1500,500,{sounds:'ja'});q.click('Japanese');
  assert.deepEqual(q.commands,['language:ja']);assert.ok(!q.screen.includes(shown));
  await q.pass(30000);assert.deepEqual(q.heard,['It is done.']);

  // The chosen language, and dropped speech.
  const r=phone({language:'ja'});await r.open();r.agent.plan([[2400,'say','It is done.']]);
  await r.talk('one',1500,500,{sounds:'ja'});assert.ok(!r.screen.includes(shown));await r.pass(30000);
  assert.deepEqual(r.heard,['It is done.']);
  await r.talk('',1500,500);r.tell({text:'',unheard:true});
  assert.ok(r.screen.includes('Could not make that out. Please repeat.'));assert.equal(r.sent.length,1);
  assert.ok(r.log.some(x=>x[1]==='speech_unclear'));
  const e=phone({language:'ja'});await e.open();e.agent.plan([[2400,'say','It is done.']]);
  await e.talk('one',1500,500,{sounds:'en'});assert.ok(e.screen.includes('Sounds like English')&&e.screen.includes('EN'));
 },
 // A cockpit that follows marks says how long it needs for the words.
 async hearing(){
  const p=phone({marks:true});await p.open();assert.deepEqual(p.commands.filter(x=>x.startsWith('mark')),['mark:1']);
  p.agent.plan([[2400,'say','Checking now.'],[9000,'say','It is done.']]);
  await p.talk('one');await p.until(()=>p.heard.length===1);await p.pass(1000);
  const talk=p.sound(3000);await p.pass(200);p.tell({hearing:1});await talk;
  await p.sound(15000,0);assert.equal(p.started.length,1);
  p.tell({hearing:null});await p.pass(20000);assert.deepEqual(p.heard,['Checking now.','It is done.']);
 },
 async single(){
  const p=phone(),reading=p.startReading();
  assert.equal(reading.aborted,false);
  await p.open();assert.equal(reading.aborted,true);
  p.agent.plan([[2400,'say','It is done.']]);
  await p.talk('How is it?');await p.pass(30000);assert.deepEqual(p.heard,['It is done.']);assert.equal(p.play,null);
 },
 // The two replies of the report: 3 s apart, so both can be on one page.
 async together(){
  for(let offset=0;offset<5000;offset+=700){
   const p=phone();await p.open();await p.pass(offset);
   p.agent.plan([[2400,'say','Checking now.'],[1400,'tools',2],[1500,'say','It is done.']]);
   await p.talk('How is it?');await p.pass(40000);
   assert.deepEqual(p.heard,['Checking now.','It is done.'],'offset '+offset+' '+JSON.stringify(p.log));
   assert.equal(p.play,null);
  }
 },
 async apart(){
  for(const gap of [1000,2000,3000,7000,26000,240000]){
   const p=phone();await p.open();
   p.agent.plan([[2400,'say','Checking now.'],[500,'tools',2],[gap,'say','It is done.'],[gap,'say','One more.']]);
   await p.talk('How is it?');await p.pass(2*gap+40000);
   assert.deepEqual(p.heard,['Checking now.','It is done.','One more.'],'gap '+gap+' '+JSON.stringify(p.log));
  }
 },
 // More tool rows than a page holds push the prompt off it.
 async scrolled(){
  const p=phone({steps:true});await p.open();
  p.agent.plan([[2400,'say','Checking now.'],[6000,'tools',30],[6000,'tools',90],[6000,'say','It is done.']]);
  await p.talk('How is it?');await p.pass(60000);
  assert.deepEqual(p.heard,['Checking now.','It is done.'],JSON.stringify(p.log));
 },
 // More tool rows between two refreshes than a page holds.
 async burst(){
  for(const steps of [false,true]){
   const p=phone({steps});await p.open();
   p.agent.plan([[1000,'say','Checking now.'],[100,'tools',90],[1000,'say','Half done.'],[100,'tools',44],[100,'say','It is done.']]);
   await p.talk('How is it?');await p.pass(40000);
   assert.deepEqual(p.heard,['Checking now.','Half done.','It is done.'],JSON.stringify(p.log));
  }
  const p=phone();await p.open();p.older=false;
  p.agent.plan([[6000,'say','Checking now.'],[7000,'tools',90],[100,'say','It is done.']]);
  await p.talk('How is it?');await p.pass(40000);
  assert.deepEqual(p.heard,['Checking now.','It is done.']);assert.deepEqual(p.log.map(x=>x[1]),['history_gap']);
 },
 async notice(){
  const p=phone();await p.open();
  p.agent.plan([[2400,'say','Checking now.'],[500,'mail'],[3000,'say','It is done.']]);
  await p.talk('How is it?');await p.pass(40000);
  assert.deepEqual(p.heard,['Checking now.','It is done.']);
 },
 async offline(){
  const p=phone();await p.open();
  p.agent.plan([[2400,'say','Checking now.'],[4000,'say','It is done.']]);
  p.history=false;await p.talk('How is it?');await p.pass(25000);
  assert.deepEqual(p.heard,[]);p.history=true;await p.pass(30000);
  assert.deepEqual(p.heard,['Checking now.','It is done.'],JSON.stringify(p.log));
  p.agent.plan([[2400,'say','Looking again.'],[9000,'tools',60],[4000,'say','Still fine.'],[4000,'tools',60],[4000,'say','All good.']]);
  await p.talk('And now?');await p.until(()=>p.heard.length===3);p.history=false;await p.pass(30000);p.history=true;await p.pass(30000);
  assert.deepEqual(p.heard.slice(2),['Looking again.','Still fine.','All good.'],JSON.stringify(p.log));
 },
 // Noise that brings no words must not cost a reply, nor repeat it for ever.
 async noise(){
  const p=phone();await p.open();
  p.agent.plan([[2400,'say','The first of the replies.'],[3000,'say','It is done.']]);
  await p.talk('How is it?');await p.until(()=>p.speaking);await p.over();await p.sound(400);await p.sound(1000,0);
  await p.pass(40000);
  assert.deepEqual(p.heard,['The first of the replies.','It is done.']);
  assert.deepEqual(p.log.map(x=>x[1].split(':')[0]),['barge_in','reply_resumed']);
  p.agent.plan([[2400,'say','A reply that is always cut.'],[1000,'say','The next one.']]);
  await p.talk('Again?');
  for(let i=0;i<3;i++){await p.until(()=>p.speaking);await p.over();await p.sound(300)}
  await p.pass(40000);
  assert.deepEqual(p.heard.slice(2),['The next one.']);assert.equal(p.log.at(-1)[1],'reply_skipped');
 },
 // The whole of a reply longer than one request, and ▶ when none was found.
 async whole(){
  const p=phone();await p.open();
  const text=Array.from({length:150},(_,i)=>'Sentence number '+i+' of a very long reply.').join(' ');
  p.agent.plan([[2400,'say',text],[1000,'say','日本語の長い返事です。'.repeat(300)],[500,'say','x'.repeat(4000)],[100,'say','The end.']]);
  await p.talk('Everything?');await p.pass(1600000);
  assert.ok(p.started.every(x=>x.length<=1800));
  assert.equal(p.heard.join(' ').slice(0,text.length),text);
  assert.equal(p.heard.join('').replace(/ /g,''),(text+'日本語の長い返事です。'.repeat(300)+'x'.repeat(4000)+'The end.').replace(/ /g,''));
 },
 // A message sent by hand while Converse is on. Its replies are read after
 // the ones already in line, and every reply once.
 async by_hand(){
  for(const provider of ['Claude','Codex','Antigravity','dsh','Hermes'])for(const steps of [false,true]){
   const note=provider+(steps?' with steps':'');
   // Nothing else in line, with a pause before the reply.
   let p=phone({provider,steps,demo:steps&&'Atlas'});await p.open();
   p.agent.plan([[2400,'say','Looking.'],[40000,'tools',2],[2000,'say','A cat.']]);
   p.hand("Look [image: '/work/a.png']");assert.ok(p.screen.includes('Thinking'));await p.pass(90000);
   assert.deepEqual(p.heard,['Looking.','A cat.'],note);assert.ok(p.active);assert.equal(p.microphones,1);
   // Speech after it still gets its own reply.
   p.agent.plan([[2400,'say','Black.']]);await p.talk('Which colour?');await p.until(()=>p.heard.length===3);
   assert.deepEqual(p.sent,["Look [image: '/work/a.png']",'Which colour?']);
   // Sent while a reply is being read, with another one to come.
   p=phone({provider,steps});await p.open();
   p.agent.plan([[2400,'say','This first answer is a long one to read.'],[3000,'say','It is done.']]);
   p.agent.plan([[2400,'say','A cat.']]);p.agent.plan([[2400,'say','A dog.']]);
   await p.talk('How is it?');await p.until(()=>p.speaking);
   p.hand('Look at this');await p.pass(3000);p.hand('And at that');await p.pass(90000);
   assert.deepEqual(p.heard,['This first answer is a long one to read.','It is done.','A cat.','A dog.'],note);
   assert.deepEqual(p.started,p.heard,note);assert.ok(p.active);
  }
  // The agent takes it together with another message, as one.
  for(const [hand,taken] of [[['Look at this','And at that'],'Look at this\nAnd at that'],[['OK'],'OK\n\nA notice']]){
   const p=phone();await p.open();
   for(const text of hand)p.hand(text,true);
   await p.pass(1000);p.write('text','user','It is OK now');p.write('text','assistant','Not this.');
   await p.pass(6000);p.write('text','user',taken);p.write('text','assistant','A cat.');await p.pass(200000);
   assert.deepEqual(p.heard,['A cat.'],taken+JSON.stringify(p.log));assert.ok(!p.play);
  }
  {
   const p=phone();await p.open();
   p.agent.plan([]);await p.talk('How is it?');p.hand('Look at this',true);await p.pass(1000);
   p.record.at(-1).text+='\nLook at this';p.write('text','assistant','A cat.');await p.pass(200000);
   assert.deepEqual(p.heard,['A cat.'],JSON.stringify(p.log));assert.ok(!p.play);
  }
  // The page is hidden, and the connection is lost, before the reply.
  for(const part of ['hidden','network']){
   const p=phone();await p.open();
   p.agent.plan([[6000,'say','A cat.']]);p.hand('Look at this');await p.pass(1000);
   if(part==='hidden'){p.hide();await p.pass(20000);p.show()}else{p.online=false;p.drop();await p.pass(20000);p.online=true}
   await p.pass(60000);
   assert.deepEqual(p.heard,['A cat.'],part+JSON.stringify(p.log));assert.ok(p.active,part);
  }
  // The recipient changes: its reply is not read.
  const p=phone();await p.open();
  p.agent.plan([[6000,'say','A cat.']]);p.hand('Look at this');await p.pass(1000);p.recipient='other';await p.pass(30000);
  assert.deepEqual(p.heard,[]);
 },
 // Reading the record again, even a rewritten one, must not repeat a reply.
 async reread(){
  const p=phone();await p.open();
  p.agent.plan([[2400,'say','Checking now.'],[9000,'say','It is done.'],[9000,'say','And one more.']]);
  await p.talk('How is it?');await p.until(()=>p.heard.length===1);
  for(const e of p.record)e.id+='-rewritten';
  await p.until(()=>p.heard.length===2);p.page=2;await p.pass(6000);p.page=40;await p.pass(40000);
  assert.deepEqual(p.heard,['Checking now.','It is done.','And one more.'],JSON.stringify(p.log));
 },
 async echo(){
  const p=phone();await p.open();
  p.agent.plan([[2400,'say','Checking now.'],[3000,'say','It is done.']]);
  await p.talk('How is it?');await p.until(()=>p.speaking);await p.over(false);await p.pass(30000);
  assert.deepEqual(p.heard,['Checking now.','It is done.']);
 },
 // A sticker's answer, or typed words that join the turn, arrive before the reply.
 async joined(){
  for(const [text,extra,steps] of [['[Sticker] Yes',{},false],['[Sticker] Yes',{},true],['Also this',{joined:true},false],['Also this',{},true]]){
   for(const at of [1000,4000]){
    const p=phone({steps});await p.open();
    p.agent.plan([[2400,'say','Checking now.'],[500,'tools',2],[5000,'say','It is done.']]);
    await p.talk('How is it?');await p.pass(at);p.write('text','user',text,extra);await p.pass(40000);
    assert.deepEqual(p.heard,['Checking now.','It is done.'],JSON.stringify([text,extra,steps,at,p.log]));
   }
  }
  // Typed words that start their own turn, and speech from another device, take over.
  for(const [text,extra] of [['Something else',{}],['Other [Voice 0123abcd · Reply briefly.]',{joined:true}]]){
   const p=phone();await p.open();p.agent.plan([[6000,'say','Not for this phone.']]);
   await p.talk('How is it?');await p.pass(3000);p.write('text','user',text,extra);await p.pass(30000);
   assert.deepEqual(p.heard,[],text);
  }
  // dsh, Hermes and Antigravity put no mark on typed words. The place in the record tells.
  const typed=async(provider,at,before=()=>{})=>{
   const p=phone({provider});await p.open();
   p.agent.plan([[2400,'say','Checking now.'],[500,'tools',2],[9000,'say','It is done.'],[6000,'say','Reply to the typed words.']]);
   await p.talk('How is it?');await p.pass(at);before(p);p.write('text','user','Also this');await p.pass(40000);
   return p.heard;
  };
  const notice=p=>p.write('tool','assistant','Context compacted',{step_boundary:true});
  for(const provider of ['dsh','Hermes','Antigravity']){
   assert.deepEqual(await typed(provider,4000),['Checking now.','It is done.','Reply to the typed words.'],provider);
   assert.deepEqual(await typed(provider,4000,p=>p.write('text','user','And that')),['Checking now.','It is done.','Reply to the typed words.'],provider+' twice');
   // After the reply, they start another turn, also when a notice comes between.
   for(const before of [undefined,notice])assert.deepEqual(await typed(provider,13000,before),['Checking now.','It is done.'],provider);
  }
  // Claude marks them itself, so words without the mark still take over.
  assert.deepEqual(await typed('Claude',4000),['Checking now.']);
 },
 // A new question ends the replies to the earlier one.
 async question(){
  const p=phone();await p.open();
  p.agent.plan([[2400,'say','A long first answer to the question.'],[300,'say','More of it.']]);
  p.agent.plan([[2400,'say','The new answer.']]);
  await p.talk('First?');await p.until(()=>p.speaking);await p.pass(2000);await p.over();await p.talk('Second?',600);
  await p.pass(40000);
  assert.deepEqual(p.heard,['The new answer.']);assert.deepEqual(p.sent,['First?','Second?']);
 },
 // A later reply must not cut off the person's next words.
 async talking(){
  const p=phone();await p.open();p.steer=true;
  p.agent.plan([[2400,'say','Checking now.'],[9000,'say','It is done.'],[20000,'say','Late.']]);
  p.agent.plan([[2400,'say','The new answer.']]);
  await p.talk('First?');await p.until(()=>p.heard.length===1);
  await p.talk('And a much longer second question?',12000);
  assert.equal(p.started.length,1);await p.pass(20000);
  assert.deepEqual(p.sent,['First?','And a much longer second question?']);
  assert.ok(p.heard.includes('The new answer.'),JSON.stringify(p.heard));
 },
 // Slow recognition of the person's words must not lose them to an older reply.
 async recognition(){
  const p=phone();await p.open();
  p.agent.plan([[2400,'say','A long first answer to the question.'],[300,'say','More of it.']]);
  p.agent.plan([[2400,'say','The new answer.']]);
  await p.talk('First?');await p.until(()=>p.speaking);await p.pass(1500);await p.over();
  await p.talk('A second question that takes a while?',8000,3000);
  assert.equal(p.started.length,1);await p.pass(40000);
  assert.deepEqual(p.heard,['The new answer.']);assert.equal(p.sent.length,2);
 },
 async interrupt(){
  const p=phone();await p.open();
  p.agent.plan([[2400,'say','Checking now.'],[3000,'say','It is done.']]);
  await p.talk('How is it?');await p.until(()=>p.speaking);p.click('Interrupt playback');await p.pass(40000);
  assert.deepEqual(p.heard,[]);assert.equal(p.started.length,1);
 },
 // The screen goes off, or another app comes to the front, while a reply plays.
 async hidden(){
  for(const away of [2000,60000,115000,125000,1200000]){
   const p=phone();await p.open();assert.equal(p.locks,1);
   p.agent.plan([[2400,'say','Checking now.'],[3000,'say','The second of the replies.'],[3000,'tools',90],[1000,'say','It is done.']]);
   await p.talk('How is it?');await p.until(()=>p.started.length===2&&p.speaking);
   p.hide();await p.pass(100);
   assert.equal(p.microphones,0,'A hidden page must not keep the microphone');assert.equal(p.locks,0);assert.ok(!p.speaking);
   await p.pass(away);p.show();
   if(away>120000){
    // Neither the microphone nor the voice comes back by itself, even after another look.
    const connections=p.connections;
    await p.pass(30000);p.hide();await p.pass(3000);p.show();await p.pass(30000);
    assert.equal(p.connections,connections);assert.equal(p.microphones,0);assert.equal(p.started.length,2);
    p.click('Continue call');
   }
   await p.pass(60000);
   assert.deepEqual(p.heard,['Checking now.','The second of the replies.','It is done.'],away+JSON.stringify(p.log));
   assert.equal(p.microphones,1);assert.equal(p.locks,1);
   assert.deepEqual(p.log.map(x=>x[1]),['paused_hidden','resumed','reply_resumed']);
   p.agent.plan([[2400,'say','Still here.']]);await p.talk('And now?');await p.pass(20000);
   assert.equal(p.heard.at(-1),'Still here.');
  }
 },
 // Another look at the phone before the voice is back.
 async flicking(){
  const p=phone();await p.open();
  p.agent.plan([[2400,'say','Checking now.'],[3000,'say','It is done.']]);
  await p.talk('How is it?');await p.until(()=>p.speaking);
  for(const shown of [0,3,8,12,300,2]){p.hide();await p.pass(400);p.show();await p.pass(shown)}
  await p.pass(12000);
  assert.deepEqual(p.heard,['Checking now.','It is done.'],JSON.stringify(p.log));
  assert.equal(p.microphones,1);assert.equal(p.locks,1);
 },
 // Hidden before any reply came.
 async waiting(){
  const p=phone();await p.open();
  p.agent.plan([[9000,'say','Checking now.'],[3000,'say','It is done.']]);
  await p.talk('How is it?');await p.pass(1500);p.hide();await p.pass(100000);p.show();await p.pass(40000);
  assert.deepEqual(p.heard,['Checking now.','It is done.'],JSON.stringify(p.log));
 },
 async network(){
  for(const away of [1000,4000,30000,120000])for(const quiet of [false,true]){
   const p=phone();await p.open();
   p.agent.plan([[2400,'say','Checking now.'],[3000,'say','One part. Another part. The last part of it.'],[1000,'say','It is done.']]);
   await p.talk('How is it?');await p.until(()=>p.started.length===2&&p.speaking);
   p.online=false;if(!quiet)p.drop();              // A dead connection can also stay open.
   await p.pass(away);p.online=true;await p.pass(120000);
   assert.deepEqual(p.heard,['Checking now.','One part. Another part. The last part of it.','It is done.'],[away,quiet]+JSON.stringify(p.log));
   assert.equal(p.microphones,1);
   p.agent.plan([[2400,'say','Still here.']]);await p.talk('And now?');await p.pass(20000);
   assert.equal(p.heard.at(-1),'Still here.');
  }
 },
 // Words spoken just before the connection dropped are still sent.
 async unsent(){
  const p=phone();await p.open();
  p.agent.plan([[2400,'say','Working on it.'],[20000,'say','First is done.']]);p.agent.plan([[2400,'say','Second is done.']]);
  await p.talk('First?');await p.until(()=>p.heard.length===1);await p.talk('Second?');
  p.drop();await p.pass(60000);
  assert.deepEqual(p.sent,['First?','Second?']);assert.equal(p.heard.at(-1),'Second is done.',JSON.stringify([p.heard,p.log]));
 },
 // Some browsers need a touch before they play again. The replies wait for it.
 async blocked(){
  const p=phone();await p.open();
  p.agent.plan([[2400,'say','Checking now.'],[3000,'say','It is done.']]);
  await p.talk('How is it?');await p.until(()=>p.speaking);p.hide();p.blocked=true;await p.pass(20000);
  p.show();await p.pass(30000);assert.deepEqual(p.heard,[]);assert.equal(p.microphones,0);
  p.blocked=false;p.click('Continue call');await p.pass(40000);
  assert.deepEqual(p.heard,['Checking now.','It is done.'],JSON.stringify(p.log));
 },
 // The voice that the cockpit would use for the same agent.
 async voices(){
  const scientists=['Planck','Curie','Darwin','Hooke'],own=[['MistyPlanck','Curie'],['ProOpus','Darwin'],['DeftHooke','Euler']];
  for(const [options,voice] of [
   [{name:'MistyPlanck',scientists},'Preston+Planck'],[{name:'BoldDarwin',scientists},'Preston+Darwin'],
   [{name:'BriskCurie',scientists},'Preston+Curie'],[{name:'ProOpus',scientists},'Preston'],
   [{name:'MistyPlanck'},'Preston'],[{name:'MistyPlanck',scientists:[]},'Preston'],     // An older cockpit; no voices there.
   [{name:'MistyPlanck',scientists:['Curie']},'Preston'],
   [{name:'MistyPlanck',scientists,voices:{off:false,own}},'Preston+Curie'],[{name:'ProOpus',scientists,voices:{off:false,own}},'Preston+Darwin'],
   [{name:'DeftHooke',scientists,voices:{off:false,own}},'Preston'],                    // Chosen, but not installed.
   [{name:'MistyPlanck',scientists,voices:{off:true,own}},'Preston'],
   [{name:'MistyPlanck@studio',scientists,voices:{off:false,own}},'Preston+Planck'],
   [{name:'MistyPlanck',remote:true,scientists,voices:{off:false,own}},'Preston+Planck'],
   [{name:'MistyPlanck',scientists,demo:'MistyPlanck'},'Preston'],
   [{name:'MistyPlanck',scientists,demo:'MistyPlanck',voices:{own}},'Preston+Curie'],
   [{name:'MistyPlanck',scientists,demo:'MistyPlanck',voices:{own},remote:true},'Preston'],
   [{name:'MistyPlanck',scientists,demo:'MistyPlanck',voices:{own,off:true}},'Preston'],
  ]){
   // A hidden name cannot choose a voice automatically. A person still can.
   for(const demo of options.demo?[options.demo]:[false,true]){
    const p=phone({...options,demo});await p.open();p.agent.plan([[2400,'say','It is done.']]);
    await p.talk('How is it?');await p.pass(20000);
    assert.deepEqual(p.spoke,[voice],JSON.stringify({...options,demo}));
    if(options.demo)assert.ok(!p.screen.includes(options.name));
   }
  }
 },
 // Never continue with another agent, reopen an unused session, or resume Dictation.
 async stays_closed(){
  let p=phone();await p.open();p.hide();p.recipient='elsewhere';await p.pass(5000);p.show();await p.pass(20000);
  assert.ok(!p.active);assert.equal(p.microphones,0);
  p=phone();await p.open();await p.pass(1700000);p.drop();await p.pass(20000);assert.ok(!p.active);assert.equal(p.connections,1);
  p=phone();await p.open();p.click('Dictation');p.hide();await p.pass(5000);p.show();await p.pass(20000);
  assert.ok(!p.active);assert.equal(p.microphones,0);assert.equal(p.locks,0);
  p=phone();await p.open();p.hide();await p.pass(1000);p.show();await p.pass(5000);p.click('End call');await p.pass(20000);
  assert.ok(!p.active);assert.equal(p.microphones,0);assert.equal(p.locks,0);
  p=phone();await p.open();p.online=false;p.drop();await p.pass(3000);p.click('End call');p.online=true;await p.pass(60000);
  assert.ok(!p.active);assert.equal(p.microphones,0);
 },
 // Thirty-six exchanges without a touch: tools, long answers, notices, noise and interruptions.
 async long(){
  for(const steps of [false,true]){
   const p=phone({steps});await p.open();
   const want=[];let n=0;
   const long='This is the first part of a long answer. It goes on for a while. Then it says a third thing. And it ends here.';
   for(let i=0;i<36;i++){
    const a='Reply '+(++n)+' first.',b='Reply '+n+' second.',c='Reply '+n+'. '+long,kind=i%6;
    const gap=[900,3000,7000,26000,1300,5000][(i>>1)%6];
    if(kind===0)p.agent.plan([[2400,'say',a]]);
    if(kind===1)p.agent.plan([[2400,'say',a],[600,'tools',2],[gap,'say',b]]);
    if(kind===2)p.agent.plan([[1800,'say',c]]);
    if(kind===3)p.agent.plan([[2400,'say',a],[2000,'tools',44],[gap,'mail'],[500,'say',c]]);
    if(kind===4)p.agent.plan([[2400,'say',c]]);
    if(kind===5)p.agent.plan([[2400,'say',a],[600,'tools',3],[gap,'say',c]]);
    await p.talk('Question '+n+'?');
    if(kind===4){                                 // Cut off by the next question.
     await p.until(()=>p.started.at(-1)===c&&p.speaking);await p.pass(2000);await p.over();continue;
    }
    const replies=kind===0?[a]:kind===1?[a,b]:kind===2?[c]:[a,c];
    if(kind===5){await p.until(()=>p.started.at(-1)===c&&p.speaking);await p.over();await p.sound(300)}
    want.push(...replies);
    await p.until(()=>p.heard.length===want.length);await p.pass(i%4*2500);
   }
   assert.equal(p.sent.length,36);assert.deepEqual(p.heard,want);assert.equal(p.play,null);
   console.log('exchanges',p.sent.length,'replies read',p.heard.length,'minutes',Math.round(p.now/60000));
  }
 },
 // Steer right as a reply arrives (before playback starts): keep the earlier reply in order.
 async steer_before_reply(){
  const p=phone({steps:true});p.steer=true;await p.open();
  p.agent.plan([[3000,'say','First answer.'],[8000,'tools',1]]);
  p.agent.plan([[2000,'say','Second answer.']]);
  await p.talk('First question');
  // At 5100ms, the 5s history refresh just fetched 'First answer.' while the agent is still working.
  // Speak immediately before speak() starts playing (held by talking), then steer.
  await p.pass(4600);
  await p.sound(600);
  await p.sound(1000,0);
  p.tell({text:'Follow up'});
  await p.until(()=>p.sent.length===2);
  await p.until(()=>p.heard.length===2,90000);
  assert.deepEqual(p.heard,['First answer.','Second answer.']);
 },
 // Two unread replies are already waiting when the next utterance steers.
 async steer_two_waiting(){
  const p=phone({steps:true});p.steer=true;await p.open();
  p.agent.plan([[2600,'say','First part.'],[200,'say','Second part.'],[9000,'tools',1]]);
  p.agent.plan([[2000,'say','Third part.']]);
  await p.talk('First question');
  await p.pass(4600);
  await p.sound(600);
  await p.sound(1000,0);
  p.tell({text:'Follow up'});
  await p.until(()=>p.sent.length===2);
  await p.until(()=>p.heard.length===3,90000);
  assert.deepEqual(p.heard,['First part.','Second part.','Third part.']);
 },
 // Three utterances in a row: a finished-but-unheard first entry must still be read before two and three.
 async steer_three_in_a_row(){
  for(const gap of [600,3000,5400,7800]){
   const p=phone({steps:true});p.steer=true;await p.open();
   p.agent.plan([[2600,'say','First answer.'],[9000,'tools',1]]);
   p.agent.plan([[1000,'say','Second answer.'],[9000,'tools',1]]);
   p.agent.plan([[2000,'say','Third answer.']]);
   await p.talk('One');await p.pass(4600);
   await p.sound(600);await p.sound(1000,0);p.tell({text:'Two'});
   await p.sound(gap);await p.sound(1000,0);p.tell({text:'Three'});
   await p.until(()=>p.sent.length===3,60000);
   await p.until(()=>p.heard.length===3,90000);
   assert.deepEqual(p.heard,['First answer.','Second answer.','Third answer.'],'gap '+gap);
  }
 },
 // Two utterances merged into one user prompt: speak the shared reply once, not repeated.
 async steer_merged_prompt(){
  const p=phone({steps:false,poll:8000});p.steer=true;await p.open();
  p.agent.plan([[2400,'say','One reply to both.'],[3000,'say','Then done.']]);
  await p.talk('One');
  await p.pass(200);
  await p.sound(400);await p.sound(1000,0);p.tell({text:'Two'});
  await p.until(()=>p.record.filter(e=>e.kind==='text'&&e.role==='user').length===2,15000);
  const users=p.record.map((e,i)=>[e,i]).filter(([e])=>e.kind==='text'&&e.role==='user');
  users[0][0].text+='\n'+users[1][0].text;
  users[0][0].ts=users[1][0].ts;
  p.record.splice(users[1][1],1);
  await p.until(()=>p.heard.includes('Then done.'),90000);
  await p.pass(10000);
  assert.deepEqual(p.heard,['One reply to both.','Then done.']);
 },
 // First reply heard, second prompt gets no reply on a transcript with no turn markers: must time out at 180s.
 async steer_second_missing_times_out(){
  const p=phone({steps:false,provider:'dsh'});p.steer=true;await p.open();
  p.agent.plan([[2400,'say','First answer.'],[9000,'tools',1]]);
  p.agent.plan([]);
  await p.talk('One');
  await p.pass(4600);
  await p.sound(600);await p.sound(1000,0);p.tell({text:'Two'});
  await p.until(()=>p.sent.length===2,20000);
  await p.until(()=>p.heard.length===1,60000);
  assert.deepEqual(p.heard,['First answer.']);
  await p.pass(200000);
  assert.ok(p.screen.includes('Tap play on a reply.'),JSON.stringify(p.screen));
 },
 // Barge-in on First while Second is unheard and steer is off: First must not replay; Second and Third follow.
 async steer_cut_first_no_repeat(){
  const p=phone({steps:true});p.steer=true;await p.open();
  p.agent.plan([[2400,'say','First long interrupted answer.'],[9000,'tools',1]]);
  p.agent.plan([[1000,'say','Second answer.'],[9000,'tools',1]]);
  p.agent.plan([[1500,'say','Third answer.']]);
  await p.talk('One');await p.pass(4600);
  await p.sound(600);await p.sound(1000,0);p.tell({text:'Two'});
  await p.until(()=>p.speaking&&p.started.at(-1)?.startsWith('First long'),30000);
  p.steer=false;
  await p.over(true);p.tell({text:'Three'});
  await p.until(()=>p.sent.length===3,60000);
  await p.until(()=>p.heard.includes('Third answer.'),90000);
  await p.pass(5000);
  assert.deepEqual(p.heard,['Second answer.','Third answer.']);
 },
 // Merged prompt read once, then a third utterance: do not replay the shared reply.
 async steer_merged_then_third(){
  const p=phone({steps:false,poll:8000});p.steer=true;await p.open();
  p.agent.plan([[2400,'say','One reply to both.'],[9000,'tools',1]]);
  p.agent.plan([]);
  p.agent.plan([[1500,'say','Third answer.']]);
  await p.talk('One');await p.pass(200);
  await p.sound(400);await p.sound(1000,0);p.tell({text:'Two'});
  await p.until(()=>p.record.filter(e=>e.kind==='text'&&e.role==='user').length===2,15000);
  const users=p.record.map((e,i)=>[e,i]).filter(([e])=>e.kind==='text'&&e.role==='user');
  users[0][0].text+='\n'+users[1][0].text;
  users[0][0].ts=users[1][0].ts;
  p.record.splice(users[1][1],1);
  await p.until(()=>p.heard.length===1,60000);
  await p.talk('Three');
  await p.until(()=>p.heard.includes('Third answer.'),90000);
  await p.pass(5000);
  assert.deepEqual(p.heard,['One reply to both.','Third answer.']);
 },
 // First reply heard, second unheard while working, third spoken: keep second (do not drop it).
 async steer_heard_first_keeps_second(){
  for(const gap of [6000,9000]){
   const p=phone({steps:true});p.steer=true;await p.open();
   p.agent.plan([[2400,'say','First.'],[9000,'tools',1]]);
   p.agent.plan([[1000,'say','Second.'],[9000,'tools',1]]);
   p.agent.plan([[2000,'say','Third.']]);
   await p.talk('One');await p.pass(4600);
   await p.sound(600);await p.sound(1000,0);p.tell({text:'Two'});
   await p.until(()=>p.heard.length===1,30000);
   await p.sound(gap);await p.sound(1000,0);p.tell({text:'Three'});
   await p.until(()=>p.sent.length===3,30000);
   await p.until(()=>p.heard.length===3,90000);
   assert.deepEqual(p.heard,['First.','Second.','Third.'],'gap '+gap);
  }
 },
 // Unread reply in a normal (non-steer) send whose reply lands right after the 6.5s drain wait.
 async normal_before_reply(){
  const p=phone({steps:true,poll:8000});p.steer=false;await p.open();
  p.agent.plan([[7000,'say','First normal answer.']]);
  p.agent.plan([[1500,'say','Second normal answer.']]);
  await p.talk('First question');
  await p.pass(2500);
  await p.talk('Follow up');
  await p.until(()=>p.sent.length===2,30000);
  await p.until(()=>p.heard.length===2,90000);
  assert.deepEqual(p.heard,['First normal answer.','Second normal answer.']);
 },
 // Guards: barge-in on a started reply does not re-read it; recipient change drops waiting replies.
 async steer_guards(){
  const p=phone({steps:true});p.steer=true;await p.open();
  // Barge-in on a started reply must NOT re-read it when steering next.
  p.agent.plan([[1500,'say','Long interrupted reply that should stop immediately.'],[12000,'tools',1]]);
  p.agent.plan([[1500,'say','Fresh reply.']]);
  await p.talk('Interrupt me');
  await p.until(()=>p.speaking&&p.started.at(-1)?.startsWith('Long interrupted'),30000);
  await p.over(true);
  p.tell({text:'Stop that'});
  await p.until(()=>p.sent.length===2);
  await p.until(()=>p.heard.includes('Fresh reply.'),90000);
  assert.ok(!p.heard.some(x=>x.startsWith('Long interrupted')),'Interrupted reply must not be re-read');
  // Recipient change while a reply is waiting must switch/drop it with nothing more heard.
  const heardBefore=p.heard.length;
  p.agent.plan([[2000,'say','Never hear this.'],[8000,'tools',1]]);
  await p.talk('Last question');
  await p.pass(2500);
  p.recipient='other';
  await p.pass(15000);
  assert.ok(p.screen.includes('Recipient changed · Dictation'));
  assert.equal(p.heard.length,heardBefore);
 },
};
if(process.argv[1]===new URL(import.meta.url).pathname){
 const [,,name]=process.argv;
 for(const key of name?[name]:Object.keys(cases)){
  try{await cases[key]();console.log(key,'ok')}
  catch(error){console.log(key,'FAILED',error.message.split('\n').slice(0,14).join('\n'));process.exitCode=1}
 }
}
