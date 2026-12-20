// The Reader owns destinations, drafts, delivery and history. This controller
// owns one foreground capture session and never auto-sends in Dictation.
(()=>{
 'use strict';
 const paths={
  play:'M7 4v16l13-8Z',
  mic:'M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0ZM5 10v2a7 7 0 0 0 14 0v-2M12 19v3',
  draft:'M4 16 16 4l4 4L8 20H4ZM13 7l4 4M12 20h8',
  chat:'M3 10v4m4-8v12m5-15v18m5-14v10m4-7v4',
  settings:'M3 7h5m4 0h9M3 17h10m4 0h4M8 5h4v4H8zM13 15h4v4h-4z',
  stop:'M6 6h12v12H6Z',close:'M5 5l14 14M19 5 5 19',check:'M4 12l5 5L20 6',
  minus:'M5 12h14',plus:'M5 12h14M12 5v14'
 };
 function element(tag,cls,text){
  const node=document.createElement(tag);
  node.className=cls;
  if(text!==undefined)node.textContent=text;
  return node;
 }
 function button(icon,title,click){
  const b=element('button','voice-button');
  b.type='button';b.title=title;b.setAttribute('aria-label',title);
  b.innerHTML='<svg aria-hidden="true" viewBox="0 0 24 24"><path d="'+paths[icon]+'"/></svg>';
  b.onclick=click;
  return b;
 }
 function create(reader){
  let session=null,dock,mic,placeMic,notice='',details=false,rate=10;
  const sensitivityKey='oc-voice-sensitivity';
  let sensitivity='standard';
  try{
   const saved=localStorage.getItem(sensitivityKey);
   if(saved==='low'||saved==='high')sensitivity=saved;
  }catch{}
  const machineKey='oc-voice-machine';
  const validMachine=name=>typeof name==='string'&&/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(name)&&!name.includes('..');
  // Empty means explicitly local. A removed peer must never silently become local.
  const chooseMachine='?';
  let destination='',peers=[],loading=null,unavailable=false;
  function saveMachine(value){
   destination=value;
   try{localStorage.setItem(machineKey,value)}catch{}
  }
  try{
   const saved=localStorage.getItem(machineKey);
   if(saved)destination=validMachine(saved)?saved:chooseMachine;
  }catch{}
  function refreshMachines(){
   if(!loading)loading=readMachines().finally(()=>{loading=null;if(details)paint()});
   return loading;
  }
  async function readMachines(){
   try{
    const response=await fetch('/view/peer-snapshot',{cache:'no-store',credentials:'same-origin',referrerPolicy:'no-referrer'});
    if(!response.ok)throw Error();
    const snapshot=await response.json();
    peers=snapshot.configured===true&&!snapshot.synthetic?snapshot.machines
     .filter(m=>m?.isLocal===false&&validMachine(m.peer_id)).map(m=>m.peer_id):[];
    unavailable=false;
   }catch{peers=[];unavailable=true}
   if(!unavailable&&destination&&destination!==chooseMachine&&!peers.includes(destination)){
    saveMachine(chooseMachine);
    if(session||details)requestMachine();
   }
  }
  function requestMachine(){
   close('Choose a voice machine to continue.');
   details=true;
   paint();
  }
  function machinePicker(){
   const box=element('label','voice-machine'),copy=element('span','','Voice machine');
   copy.append(element('span','voice-hint',unavailable?'Peer list unavailable':'Receives mic audio and replies'));
   const select=element('select','');
   select.setAttribute('aria-label','Voice machine');
   function add(name,label){
    const item=element('option','',label);
    item.value=name;
    select.append(item);
    return item;
   }
   add('','Local cockpit');
   for(const peer of peers)add(peer,peer);
   if(destination===chooseMachine)add(chooseMachine,'Choose machine').disabled=true;
   else if(destination&&!peers.includes(destination))add(destination,destination+(loading?'':' · unavailable'));
   select.value=destination;
   select.onchange=()=>{
    if(select.value===destination||select.value&&!peers.includes(select.value))return;
    saveMachine(select.value);
    close('Voice machine changed. Tap mic to start.');
   };
   box.append(copy,select);
   return box;
  }
  function toggleDetails(){
   details=!details;
   if(details)void refreshMachines();
   paint();
  }
  function voiceSettings(s){
   const box=element('div','voice-settings');
   box.append(element('strong','voice-heading','Voice'));
   if(!s.aec){
    const note=element('div','voice-note','Voice interruption unavailable · Tap mic to stop');
    note.title='Echo cancellation could not be verified on this device. Tap the microphone to interrupt playback.';
    note.setAttribute('aria-label',note.title);
    box.append(note,machinePicker());
    return box;
   }
   const choices=element('div','voice-choices');
   choices.setAttribute('role','group');
   choices.setAttribute('aria-label','Interruption sensitivity');
   for(const label of ['Low','Standard','High']){
    const value=label.toLowerCase(),option=element('button','voice-choice',label);
    option.type='button';
    option.setAttribute('aria-pressed',String(sensitivity===value));
    option.onclick=()=>{
     if(sensitivity===value)return;
     sensitivity=value;
     try{localStorage.setItem(sensitivityKey,value)}catch{}
     // Apply on the next clip. Restarting monitor can erase a pending detection.
     for(const item of choices.children)item.setAttribute('aria-pressed',String(item===option));
    };
    choices.append(option);
   }
   box.append(element('div','','Interruption sensitivity'),
    element('div','voice-hint','Choose High to interrupt with a softer voice.'),choices,machinePicker());
   return box;
  }
  function paint(){
   if(!dock)return;
   const s=session;
   dock.replaceChildren();mic.replaceChildren();
   dock.hidden=!s&&!notice;
   const action=s?.speech?'Interrupt playback':s?'End voice':'Start voice';
   mic.append(button(s&&!s.speech?'stop':'mic',action,()=>{
    if(!session)void start();
    else if(session.speech)interrupt(session,false);
    else close();
   }));
   placeMic?.(mic,!!s);
   dock.dataset.state=mic.dataset.state=s?.status||'Ready';
   if(!s){
    if(notice){
     const row=element('div','voice-row');
     row.append(element('span','voice-note',notice),button('settings','Voice details',toggleDetails),
      button('close','Dismiss',()=>close()));
     dock.append(row);
     if(details)dock.append(machinePicker());
    }
    return;
   }
   const line=element('div','voice-row'),summary=element('div','voice-summary');
   const status=element('strong','voice-status',s.status);
   status.setAttribute('role','status');
   summary.append(status,element('span','voice-mode',s.chat?'Converse':'Dictation'));
   const meter=element('div','voice-meter');
   s.bars=[5,11,18,10,24,16,8,14,5].map(height=>{
    const bar=element('i','');bar.style.height=(s.speech?height:3)+'px';meter.append(bar);return bar;
   });
   const modes=element('div','voice-modes');
   const pencil=button('draft','Dictation',()=>mode(s,false));
   const chat=button('chat','Converse',()=>{
    if(!valid(s)||s.chat)return;
    mode(s,true);
   });
   pencil.setAttribute('aria-pressed',String(!s.chat));
   chat.setAttribute('aria-pressed',String(s.chat));
   modes.append(pencil,chat);
   line.append(summary,meter,modes,button('settings','Voice details',toggleDetails));
   dock.append(line);
   if(details){
    const options=element('div','voice-row');
    function speed(delta){
     rate=Math.max(5,Math.min(20,rate+delta));
     if(s.source){
      s.offset=position(s);s.started=s.ctx.currentTime;
      s.source.playbackRate.value=rate/10;
     }
     paint();
    }
    options.append(element('span','voice-note','Reply speed · '+(rate/10).toFixed(1)+'×'),
     button('minus','Slower',()=>speed(-1)),button('plus','Faster',()=>speed(1)));
    dock.append(voiceSettings(s),options);
   }else if(notice)dock.append(element('div','voice-note',notice));
   else if(s.caption)dock.append(element('div','voice-caption',s.caption));
  }
  function mount(panel,row){
   dock=element('div','voice-dock');mic=element('div','voice-mic');
   placeMic=panel.voiceControl;
   panel.append(dock);row.append(mic);paint();
  }
  function status(s,value,note=''){
   if(session!==s)return;
   if(s.status===value&&notice===note)return;
   s.status=value;notice=note;paint();
  }
  function diagnostic(s,reason){
   if(s.ws?.readyState===WebSocket.OPEN)s.ws.send('diag:'+reason);
  }
  function position(s){
   return s.offset+(s.ctx.currentTime-s.started)*(s.source.playbackRate?.value??1);
  }
  function stopSource(s){
   clearTimeout(s.watch);
   s.pendingClip=null;
   const source=s.source;s.source=null;
   if(source){source.onended=null;source.stop()}
  }
  function close(reason=''){
   const s=session;
   session=null;notice=reason;details=false;
   if(s){
    if(s.speech)diagnostic(s,reason?'session_error':'session_closed');
    reader.playback(null);
    clearTimeout(s.timeout);clearTimeout(s.poll);
    navigator.mediaDevices.removeEventListener?.('devicechange',s.changed);
    stopSource(s);s.node?.disconnect();
    s.stream?.getTracks().forEach(t=>t.stop());
    s.ws?.close();s.ctx?.close().catch(()=>{});
   }
   paint();
  }
  function valid(s){
   if(session!==s)return false;
   if(document.hidden||s.target!==reader.target()){close();return false}
   return true;
  }
  function check(){if(session)valid(session)}
  function capture(s,mode,generation=s.generation){
   s.node.port.postMessage({mode,generation,clip:s.clip,sensitivity,
    stoppedAt:mode==='confirm'?s.ctx.currentTime+(s.ctx.outputLatency||0):undefined});
  }
  function boundary(s,command,mode){
   s.generation++;
   capture(s,mode);s.ws.send(command);
  }
  function interrupt(s,detected){
   if(!valid(s)||!s.speech)return;
   if(detected){
    // Keep the gateway paused on this sentence until speech survives
    // the worklet's speaker-decay check.
    const buffer=s.source.buffer,offset=position(s);
    stopSource(s);s.pendingClip={buffer,offset};s.peak=null;
    // On confirmation the worklet continues directly into listen. Reserve
    // its next generation now to avoid resetting the buffered onset.
    capture(s,'confirm',s.generation+1);
    s.watch=setTimeout(()=>{if(valid(s)&&s.pendingClip)diagnostic(s,'confirmation_timeout')},3000);
    return;
   }
   stopSource(s);s.speech=false;s.caption='';
   boundary(s,'barge_in','listen');
   status(s,'Ready');
  }
  function mode(s,chat){
   if(!valid(s))return;
   details=false;
   if(s.chat===chat){paint();return}
   if(s.speech)diagnostic(s,'mode_change');
   s.chat=chat;s.caption='';s.waiting=false;
   reader.playback(null);clearTimeout(s.poll);
   stopSource(s);s.speech=false;
   if(s.ready){
    boundary(s,'barge_in','pause');
    if(chat)prepareSpeech(s);
    else{s.ws.send('tts:off');s.preparing=false;capture(s,'listen');status(s,'Ready')}
   }
   paint();
  }
  function prepareSpeech(s){
   s.preparing=true;s.epoch=s.generation;
   capture(s,'pause');status(s,'Starting');s.ws.send('tts:on');
  }
  async function deliver(s,value){
   if(!s.chat){
    if(!reader.draft(value))close('Check the draft and try again.');
    else status(s,'Ready');
    return;
   }
   let generation=s.generation;
   const current=()=>valid(s)&&s.chat&&generation===s.generation;
   reader.playback(null);
   s.waiting=true;s.caption=value;capture(s,'pause');status(s,'Thinking');
   const pending=await reader.send(value,current);
   if(!current())return;
   if(!pending){close('Auto-send stopped. Check the draft or receipt.');return}
   // Allow three history polls for a recorded prompt. A confirmed turn
   // may take longer to finish.
   const started=Date.now();
   function speak(text){
    if(!current()||s.speech)return;
    reader.playback(null);
    s.waiting=false;s.speech=true;s.caption=text.slice(0,1800).replace(/[\uD800-\uDBFF]$/u,'');
    s.ws.send('reply');boundary(s,'playback','pause');
    s.ws.send('tts:say:Preston:'+s.caption);watchClip(s);
   }
   function reply(){
    if(!current())return;
    const elapsed=Date.now()-started;
    const text=reader.reply(pending,elapsed>=15000);
    if(text===false||elapsed>=180000){
     // Discard queued speech on both ends before accepting another turn.
     boundary(s,'barge_in','listen');
     generation=s.generation;
     s.waiting=false;s.caption='';
     reader.playback(value=>button('play','Play reply',()=>speak(value)));
     status(s,'Ready','Tap play on a reply.');
     return;
    }
    if(!text){s.poll=setTimeout(reply,350);return}
    speak(text);
   }
   reply();
  }
  function watchClip(s){
   clearTimeout(s.watch);
   s.watch=setTimeout(()=>{if(valid(s)&&s.speech)diagnostic(s,'clip_timeout')},95000);
  }
  async function play(s,data){
   const generation=s.generation;
   if(!s.speech||s.pendingClip||s.source)return;
   if(data.byteLength<5||new DataView(data).getUint32(0)!==generation){
    diagnostic(s,'generation_mismatch');return;
   }
   const buffer=await s.ctx.decodeAudioData(data.slice(4));
   if(!valid(s)||generation!==s.generation||!s.speech)return;
   startClip(s,buffer,0);
  }
  function startClip(s,buffer,offset){
   clearTimeout(s.watch);
   const src=s.source=s.ctx.createBufferSource();
   src.buffer=buffer;
   if(src.playbackRate)src.playbackRate.value=rate/10;
   src.connect(s.ctx.destination);
   src.onended=()=>{
    if(!valid(s)||s.source!==src)return;
    s.source=null;capture(s,'pause');s.ws.send('tts:next');watchClip(s);
   };
   s.started=s.ctx.currentTime;s.offset=offset;
   src.start(0,offset);s.clip++;capture(s,s.aec?'monitor':'peak');status(s,'Speaking');
  }
  async function receive(s,data){
   if(!valid(s))return;
   if(data instanceof ArrayBuffer){
    try{await play(s,data)}catch(error){if(session===s)diagnostic(s,'playback_failed');throw error}
    return;
   }
   const event=JSON.parse(data);
   if(event.error||event.restart_cpu){close('Voice unavailable. Check cockpit.');return}
   if(event.install){close('Set up voice in cockpit first.');return}
   if(event.ready&&!s.ready){
    s.ready=true;clearTimeout(s.timeout);
    if(s.chat)prepareSpeech(s);
    else{capture(s,'listen');status(s,'Ready')}
    s.input=s.ctx.createMediaStreamSource(s.stream);s.input.connect(s.node);s.node.connect(s.ctx.destination);
    return;
   }
   if(event.tts){
    if(!s.chat||event.epoch!==undefined&&event.epoch!==s.epoch)return;
    if(event.tts==='ready'){s.preparing=false;capture(s,'listen');status(s,'Ready')}
    if(event.tts==='install'||event.tts==='failed'){
     if(s.speech)diagnostic(s,'tts_failed');
     mode(s,false);status(s,'Ready','Set up playback in cockpit. Dictation only.');
    }
    if(event.tts==='end'&&event.generation===s.generation&&s.speech){
     clearTimeout(s.watch);s.speech=false;s.caption='';boundary(s,'playback_end','listen');status(s,'Ready');
    }
    return;
   }
   if(!s.ready||s.preparing||s.waiting||s.speech||event.generation!==s.generation)return;
   if(event.too_long)status(s,'Ready','Try a shorter phrase.');
   else if(event.text?.trim())await deliver(s,event.text.trim());
  }
  function audio(s,data){
   if(!valid(s)||!s.ready||s.ws.readyState!==WebSocket.OPEN||s.preparing||s.waiting)return;
   if(s.pendingClip&&data.latency!==undefined&&Number.isFinite(data.peak)){
    s.peak=Math.max(0,Math.min(1,data.peak)).toFixed(4);return;
   }
   if(data.preRoll&&s.pendingClip&&data.generation===s.generation+1){
    clearTimeout(s.watch);
    const {buffer,offset}=s.pendingClip;s.pendingClip=null;
    const confirmed=data.preRoll.length>0;
    diagnostic(s,(confirmed?'barge_in':'echo_resume')+(s.peak===null?'':':'+s.peak));
    if(!confirmed){
     startClip(s,buffer,offset);
     return;
    }
    s.generation++;s.speech=false;s.caption='';
    s.ws.send('barge_in');status(s,'Ready');
    for(const frame of data.preRoll)s.ws.send(frame);
    return;
   }
   if(data.generation!==s.generation)return;
   if(data.detected){
    if(s.aec&&s.source&&s.clip===data.clip)interrupt(s,true);
    return;
   }
   if(s.speech)return;
   if(s.ws.bufferedAmount>64000){close('Audio connection stalled.');return}
   if(data.pcm){
    s.ws.send(data.pcm);
    if(data.level>.018)s.lastVoice=Date.now();
    if(Date.now()-s.lastVoice<450)status(s,'Listening');
    else if(s.status==='Listening')status(s,'Ready');
    s.levels.push(Math.min(30,3+Math.round(data.level*180)));s.levels.shift();
    s.bars.forEach((bar,i)=>bar.style.height=s.levels[i]+'px');
   }
  }
  async function start(){
   if(!window.isSecureContext||location.protocol!=='https:')return close('Microphone requires HTTPS.');
   if(!navigator.mediaDevices?.getUserMedia)return close('Microphone access unavailable.');
   const target=reader.target();
   if(!target)return close('Wait for a verified conversation.');
   const s=session={target,generation:0,clip:0,chat:false,lastVoice:0,levels:Array(9).fill(3)};
   status(s,'Starting');
   let problem='Audio unavailable in this browser.';
   try{
    const ctx=s.ctx=new (window.AudioContext||window.webkitAudioContext)();
    await ctx.resume();
    if(!valid(s))return;
    if(destination){
     await refreshMachines();
     if(!valid(s))return;
     if(destination===chooseMachine||unavailable||!peers.includes(destination))return requestMachine();
    }
    problem='Voice unavailable. Update cockpit or check access.';
    await ctx.audioWorklet.addModule('/view/voice/worklet.js');
    if(!valid(s))return;
    problem='Microphone unavailable. Check permissions.';
    const stream=await navigator.mediaDevices.getUserMedia({audio:{
     echoCancellation:true,noiseSuppression:true,autoGainControl:true}});
    if(!valid(s)){stream.getTracks().forEach(track=>track.stop());return}
    s.stream=stream;
    const track=stream.getAudioTracks()[0];
    try{s.aec=track.getSettings?.()?.echoCancellation===true}catch{s.aec=false}
    s.changed=()=>{if(session===s)close('Audio device changed. Restart voice.')};
    track.onended=s.changed;track.onmute=s.changed;
    navigator.mediaDevices.addEventListener?.('devicechange',s.changed);
    problem='Voice connection failed.';
    const node=s.node=new AudioWorkletNode(ctx,'voice-capture');
    node.port.onmessage=({data})=>{
     try{audio(s,data)}catch(_){if(session===s){diagnostic(s,'playback_failed');close('Voice interrupted. Check Reader.')}}
    };
    const route='/view/voice/ws'+(destination?'?machine='+destination:'');
    const ws=s.ws=new WebSocket('wss://'+location.host+route);
    ws.binaryType='arraybuffer';
    ctx.onstatechange=()=>{
     if(session===s&&s.speech&&ctx.state!=='running')diagnostic(s,'context_interrupted');
    };
    s.timeout=setTimeout(()=>{if(session===s)close('Voice startup timed out.')},300000);
    ws.onmessage=({data})=>receive(s,data).catch(()=>{if(session===s)close('Voice interrupted. Check Reader.')});
    ws.onclose=ws.onerror=()=>{if(session===s)close('Voice connection closed.')};
   }catch(error){
    if(session===s)close(error.name==='NotAllowedError'?'Allow microphone access in browser settings.':problem);
   }
  }
  window.addEventListener('storage',event=>{
   if(event.key!==machineKey&&event.key!==null)return;
   const next=event.newValue||'';
   if(next===destination)return;
   if(next===chooseMachine){
    destination=next;
    if(session||details)requestMachine();
    return;
   }
   if(next&&!validMachine(next))return;
   destination=next;
   if(session)close('Voice machine changed. Tap mic to start.');
   else paint();
  });
  document.addEventListener('visibilitychange',()=>{if(document.hidden)close()});
  window.addEventListener('pagehide',()=>close());
  return {mount,close,check};
 }
 window.OrreryReaderVoice={create};
})();
