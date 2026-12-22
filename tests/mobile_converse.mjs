// A whole spoken conversation on a virtual clock: the real voice controller and
// the real reply selection, with a scripted agent, history page, gateway and phone.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const source=name=>readFileSync(new URL('../dashboard/mobile/'+name,import.meta.url),'utf8');
const voice=source('reader_voice.js'),conversation=source('conversation.js');
const START=Date.parse('2030-01-01T10:00:00Z');

export function phone({page=40,poll=5000,steps=false}={}){
 let now=START,serial=0;
 const timers=new Map(),log=[],heard=[],started=[],sent=[],record=[];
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
 const root={},reader={latestPage:[],recordConfirmed:true,root,markdown:()=>null,Date:Clock,spoken:null,spokenAt:0,
  // A token is the number of events before the page it opens.
  request:async token=>older?{ok:true,events:record.slice(Math.max(0,token-page),token),older:Math.max(0,token-page)||null}:{ok:false}};
 vm.createContext(reader);
 vm.runInContext(conversation.slice(conversation.indexOf('function voiceReply('),conversation.indexOf('function finishPending(')),reader);
 let historyAt=now,online=true,older=true,cut=0;
 const refresh=async()=>{
  if(online){
   const at=now,start=Math.max(0,record.length-page);
   reader.latestPage=await reader.joinedPage({events:record.slice(start),older:start||null});historyAt=at;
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
 const listen=data=>socket.onmessage({data});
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
  constructor(){socket=this;setTimeout(()=>{this.onopen?.();event({ready:'fixture'})},5)}
  close(){this.readyState=3}
  send(data){
   if(typeof data!=='string')return;
   if(data.startsWith('diag:'))log.push([Math.round((now-START)/1000),data.slice(5)]);
   else if(data==='tts:on')event({tts:'ready'});
   else if(['playback','barge_in','playback_end'].includes(data)){generation++;clips=[]}
   else if(data.startsWith('tts:say:')){
    text=data.split(':').slice(3).join(':');started.push(text);
    clips=text.match(/[^.]+\.?/g).map(x=>x.trim()).filter(Boolean);clip();
   }else if(data==='tts:next'){if(!clips.length)heard.push(text);clip()}
  }
 }
 const track={getSettings:()=>({echoCancellation:true}),stop(){}};
 const stream={getTracks:()=>[track],getAudioTracks:()=>[track]};
 const page_={document:{hidden:false,createElement:()=>new Element(),addEventListener(){}},
  navigator:{mediaDevices:{getUserMedia:async()=>stream},languages:['ja']},location:{host:'reader',protocol:'https:'},
  isSecureContext:true,addEventListener(){},crypto:globalThis.crypto,setTimeout,clearTimeout,Date:Clock,WebSocket,
  ArrayBuffer,DataView,Uint8Array,console,
  AudioContext:class{
   state='running';audioWorklet={addModule:async()=>{}};constructor(){context=this}
   get currentTime(){return (now-START)/1000}
   async resume(){}async close(){}createMediaStreamSource(){return {connect(){}}}
   async decodeAudioData(data){return {data}}
   createBufferSource(){
    let done;
    return {connect(){},stop(){clearTimeout(done);source=null},playbackRate:{value:1},
     start(_,offset){
      source=this;const seconds=Math.max(1,this.buffer.data.sentence.length/10);
      done=setTimeout(()=>{source=null;this.onended?.()},(seconds-offset)*1000);
     }};
   }
  },
  AudioWorkletNode:class{constructor(){port=this.port={postMessage:data=>{capture=data}}}connect(){}disconnect(){}}};
 // slice() on the clip must keep its sentence.
 ArrayBuffer.prototype.slice=new Proxy(ArrayBuffer.prototype.slice,{apply(f,self,args){
  const copy=Reflect.apply(f,self,args);copy.sentence=self.sentence;return copy}});
 page_.window=page_;vm.createContext(page_);vm.runInContext(voice,page_);
 let play=null,recipient='here';
 const ui=page_.OrreryReaderVoice.create({
  target:()=>recipient,ready:()=>true,recipient:()=>'Atlas',draft:()=>true,working:()=>working,canSteer:()=>steer,
  historyAt:()=>historyAt,reply:(item,late)=>reader.voiceReply(item,late),
  playback:factory=>{play=factory},
  async send(body,current,wire,steered){
   const item={text:wire,owner:root,before:new Set(reader.latestPage.map(e=>e.id)),tailId:reader.latestPage.at(-1)?.id,
    commitMs:now};
   sent.push(body);
   const wait=()=>working&&!steered?setTimeout(wait,500):take(wire);
   setTimeout(wait,400);
   return item;
  }});
 let steer=false;
 const dock=new Element(),row=new Element();ui.mount(dock,row);
 const find=(node,title)=>node.title===title?node:node.children?.map(x=>find(x,title)).find(Boolean);
 const click=title=>(find(dock,title)||find(row,title)).onclick();
 const frame=voiced=>{const data=new Uint8Array(641);data[0]=voiced;return data.buffer};
 // The microphone delivers 20 ms frames all the time.
 let voiced=0;
 (function hear(){
  if(capture.mode==='listen')port.onmessage({data:{pcm:frame(voiced),level:voiced?.1:0,generation:capture.generation}});
  setTimeout(hear,20);
 })();
 const sound=async(ms,on=1)=>{voiced=on;await pass(ms);voiced=0};
 return {
  pass,agent,log,heard,started,sent,record,sound,write,click,
  get play(){return play},get now(){return now-START},get speaking(){return !!source},get active(){return ui.active()},
  set online(v){online=v},set steer(v){steer=v},set page(v){page=v},set older(v){older=v},
  async open(){click('Start voice');await pass(100);click('Converse');await pass(100)},
  // Talk for a moment. The gateway answers with the words, or with nothing for noise.
  async talk(words,ms=1000,recognition=500){
   await sound(ms);await sound(1000+recognition,0);
   if(words){listen(JSON.stringify({generation:capture.generation,text:words}));await pass(10)}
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
 async single(){
  const p=phone();await p.open();p.agent.plan([[2400,'say','It is done.']]);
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
  p.online=false;await p.talk('How is it?');await p.pass(25000);
  assert.deepEqual(p.heard,[]);p.online=true;await p.pass(30000);
  assert.deepEqual(p.heard,['Checking now.','It is done.'],JSON.stringify(p.log));
  p.agent.plan([[2400,'say','Looking again.'],[9000,'tools',60],[4000,'say','Still fine.'],[4000,'tools',60],[4000,'say','All good.']]);
  await p.talk('And now?');await p.until(()=>p.heard.length===3);p.online=false;await p.pass(30000);p.online=true;await p.pass(30000);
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
};
if(process.argv[1]===new URL(import.meta.url).pathname){
 const [,,name]=process.argv;
 for(const key of name?[name]:Object.keys(cases)){
  try{await cases[key]();console.log(key,'ok')}
  catch(error){console.log(key,'FAILED',error.message.split('\n').slice(0,14).join('\n'));process.exitCode=1}
 }
}
