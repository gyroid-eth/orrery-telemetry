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
const matchReply=conversation.slice(conversation.indexOf('function voiceReply('),conversation.indexOf('function finishPending('));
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
 querySelector(){return null}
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
 const root={},events=[{kind:'text',role:'assistant',text:'Earlier answer'}];
 const voiceReply=vm.runInNewContext(matchReply+';voiceReply',{root,events});
 const history={enabled:async()=>true,mount(){},element:()=>new Element(),unmount(){},restore(){},voiceRecord:()=>[1,harness],
  beginPending(text){return {text,owner:root}},finishPending(item,ok){
   assert.ok(ok);
   assert.equal(voiceReply(item),null);
   item.recorded=true;item.recordId='request'+events.length;
   events.push({id:item.recordId,role:'user',kind:'text',text:item.text},
    {kind:'text',role:'assistant',variant:'update',text:'Working'});
   assert.equal(voiceReply(item),null);
   events.push({kind:'text',role:'user',text:'Unrelated question'});
   assert.equal(voiceReply(item),false);
   events.pop();
   events.push({kind:'text',role:'assistant',text:'Offline mode works.'});
  },voiceReply};
 const context={console,node:()=>new Element(),document:doc,TextEncoder,AbortController,MutationObserver:class{observe(){}},
  innerHeight:844,queueMicrotask,setTimeout,clearTimeout,ArrayBuffer,Uint8Array,DataView,
  addEventListener(){},scrollTo(){},history:{pushState(){}},location:{host:'reader.example.ts.net',protocol:'https:'},isSecureContext:true,
  navigator:{mediaDevices:{addEventListener(){},removeEventListener(){},async getUserMedia(){state.streams++;return stream}}},
  AudioContext:class{
   state='running';audioWorklet={addModule:async path=>assert.equal(path,'/view/voice/worklet.js')};
   async resume(){}async close(){}createMediaStreamSource(){return {connect(){},disconnect(){}}}
   async decodeAudioData(data){assert.equal(Buffer.from(data).toString('ascii',0,4),'RIFF');return {}}
   createBufferSource(){return {connect(){},start(){state.plays++},stop(){state.stops++}}}
  },
  AudioWorkletNode:class{constructor(){state.port=this.port={postMessage(data){state.mode=data}}}connect(){}disconnect(){}},
  WebSocket:class extends WebSocket{constructor(url){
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
   if(op==='prepare')Object.assign(value,{intent:'i',confirmation:'x',text:body.text,state:'prepared',expires_in:30});
   if(op==='commit')Object.assign(value,{intent:'i',state:'accepted'});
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
 assert.ok(find('Allow auto-send'));
 find('Allow auto-send').onclick();
 await wait(()=>state.mode.mode==='listen'&&state.mode.generation>0);
 pcm();
 await wait(()=>state.plays===1);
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
try{
 for(const harness of ['claude','codex','dsh','hermes','antigravity'])for(const peer of [false,true])await run(harness,peer);
}finally{server.close()}
process.exit(0);
