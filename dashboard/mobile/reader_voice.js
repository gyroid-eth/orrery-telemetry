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
 const LANGUAGE_KEY='orrery.mobile.voice-language';
 const LANGUAGES=[
  ['auto','Auto','Auto language'],
  ['ja','JA','Japanese'],
  ['en','EN','English']
 ];
 const SENSITIVITY_KEY='oc-voice-sensitivity';
 const SENSITIVITIES=[
  ['low','Low','Low sensitivity'],
  ['standard','Standard','Standard sensitivity'],
  ['high','High','High sensitivity']
 ];
 function validSensitivity(value){
  return value==='low'||value==='standard'||value==='high'?value:'';
 }
 // Written for the person who used the language, so in that language.
 const SOUNDS={ja:'日本語に聞こえます',en:'Sounds like English'};
 const MARK='<svg aria-hidden="true" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6.6"/><path d="M8 4.4v4.4M8 11.4v.01"/></svg>';
 function validLanguage(value){
  return value==='auto'||value==='ja'||value==='en'?value:'';
 }
 function browserDefaultLanguage(){
  try{
   const first=navigator.languages?.[0]||navigator.language||'';
   return /^ja(?:$|[-_])/i.test(String(first))?'ja':'';
  }catch(_){return ''}
 }
 const VOICE_BASE='Reply briefly in spoken language.';
 const VOICE_GUIDANCE='Converse mode: reply in 1-3 spoken sentences of plain text with no markdown, lists, symbols, or code, using natural spoken phrasing such as katakana for English terms in Japanese. Before searching or running tools, say a short phrase like "Let me check." in the user\'s language first so the user does not wait in silence.';
 const VOICE_INTERRUPTED='Previous spoken reply was interrupted; treat any unplayed part as unheard.';
 function voiceTagSuffix(s,marker){
  const parts=[VOICE_BASE];
  if(!s.guided)parts.push(VOICE_GUIDANCE);
  if(s.interrupted)parts.push(VOICE_INTERRUPTED);
  return ' '+marker+' · '+parts.join(' ')+']';
 }
 function create(reader){
  let session=null,dock,mic,placeMic,notice='',details=false,rate=10,memory='',sensMemory='',unsent=[];
  function currentSensitivity(){
   try{return validSensitivity(localStorage.getItem(SENSITIVITY_KEY))||sensMemory||'standard'}catch(_){return sensMemory||'standard'}
  }
  function saveSensitivity(value){
   try{localStorage.setItem(SENSITIVITY_KEY,value);sensMemory=''}catch(_){sensMemory=value}
  }
  function currentLanguage(){
   try{return validLanguage(localStorage.getItem(LANGUAGE_KEY))||memory||browserDefaultLanguage()}catch(_){return memory||browserDefaultLanguage()}
  }
  function saveLanguage(value){
   try{localStorage.setItem(LANGUAGE_KEY,value);memory=''}catch(_){memory=value}
  }
  function chooseLanguage(s,code){
   if(!valid(s)||!validLanguage(code))return;
   const changed=currentLanguage()!==code;
   saveLanguage(code);s.sounds='';
   if(changed&&s.ws?.readyState===WebSocket.OPEN)s.ws.send('language:'+code);
   paint();
  }
  // Show it once in a conversation, until the person's next words. Only the
  // person switches the language.
  function noteLanguage(s,code){
   if(!SOUNDS[code]||s.languageNoted||currentLanguage()===code)return;
   s.languageNoted=true;s.sounds=code;diagnostic(s,'language_noted');
   paint();
  }
  function languageButton(s,code){
   const [,label,title]=LANGUAGES.find(row=>row[0]===code),b=element('button','voice-lang',label);
   b.type='button';b.title=title;b.setAttribute('aria-label',title);
   b.onclick=()=>chooseLanguage(s,code);
   return b;
  }
  function paint(){
   if(!dock)return;
   const s=session;
   dock.replaceChildren();mic.replaceChildren();
   dock.hidden=!s&&!notice;
   const action=s?.speech?'Interrupt playback':s?.down?.tap?'Continue voice':s?'End voice':'Start voice';
   mic.append(button(s&&!s.speech&&!s.down?.tap?'stop':'mic',action,()=>{
    if(!session)void start();
    else if(session.down?.tap)void recover(session,true);
    else if(session.speech)interrupt(session,false);
    else close();
   }));
   placeMic?.(mic,!!s);
   dock.dataset.state=mic.dataset.state=s?.status||'Ready';
   if(!s){
    if(notice)dock.append(element('span','voice-note',notice),button('close','Dismiss',()=>close()));
    return;
   }
   const line=element('div','voice-row'),summary=element('div','voice-summary');
   const stateLabel=element('strong','voice-status',s.status);
   stateLabel.setAttribute('role','status');
   const noted=s.sounds&&!details,under=element('span',noted?'voice-mode voice-sounds':'voice-mode',noted?undefined:s.chat?'Converse':'Dictation');
   if(noted){
    const mark=element('span',''),words=element('span','',SOUNDS[s.sounds]);
    mark.innerHTML=MARK;words.lang=s.sounds;
    under.setAttribute('role','status');under.append(mark,words);
   }
   summary.append(stateLabel,under);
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
   const settingsButton=button('settings','Voice details',()=>{details=!details;paint()});
   settingsButton.setAttribute('aria-expanded',String(details));
   line.append(summary,noted?languageButton(s,s.sounds):meter,modes,settingsButton);
   dock.append(line);
   if(s.optionalInstall){
    const prompt=element('div','voice-install');
    prompt.append(element('div','voice-note','Install Kanaria (JA) · ~'+s.optionalInstall));
    const actions=element('div','voice-install-actions');
    function respond(command,note,timeoutMs){
     if(!valid(s)||!s.optionalInstall||s.ws?.readyState!==WebSocket.OPEN)return;
     s.optionalInstall='';
     clearTimeout(s.timeout);
     s.timeout=setTimeout(()=>{if(session===s)close('Voice startup timed out.')},timeoutMs);
     s.ws.send(command);
     status(s,'Starting',note);
     paint();
    }
    const skip=element('button','voice-install-btn','Skip & use Whisper');
    skip.type='button';skip.onclick=()=>respond('skip_install','Loading models',300000);
    const install=element('button','voice-install-btn voice-install-primary','Install & Start');
    install.type='button';install.onclick=()=>respond('install','Preparing voice setup',1800000);
    actions.append(skip,install);
    prompt.append(actions);
    dock.append(prompt);
   }else if(details){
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
    const langRow=element('div','voice-row');
    const langGroup=element('div','voice-languages');
    langGroup.setAttribute('role','group');
    langGroup.setAttribute('aria-label','Language');
    const language=currentLanguage();
    for(const [code] of LANGUAGES){
     const b=languageButton(s,code);
     b.setAttribute('aria-pressed',String(language===code));
     langGroup.append(b);
    }
    langRow.append(element('span','voice-note','Language'),langGroup);
    const rows=[langRow,element('div','voice-note',s.aec?'Echo cancellation on':'Tap the mic to interrupt playback.'),options];
    if(s.aec){
     const sensRow=element('div','voice-row'),sensGroup=element('div','voice-languages');
     sensGroup.setAttribute('role','group');
     sensGroup.setAttribute('aria-label','Interruption sensitivity');
     const sensitivity=currentSensitivity();
     for(const [code,label,title] of SENSITIVITIES){
      const b=element('button','voice-lang',label);
      b.type='button';b.title=title;b.setAttribute('aria-label',title);
      b.setAttribute('aria-pressed',String(sensitivity===code));
      b.onclick=()=>{if(valid(s)){saveSensitivity(code);paint()}};
      sensGroup.append(b);
     }
     sensRow.append(element('span','voice-note','Interruption'),sensGroup);
     rows.push(sensRow);
    }
    dock.append(...rows);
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
   else if(unsent.length<16)unsent.push(reason);  // For the next connection.
  }
  // Sound that may still become words. Playback would make the gateway drop it.
  // It hears speech in three voiced frames, ends it after a second of quiet and
  // then recognizes it, which takes longer for longer speech. Count frames: a
  // busy phone can deliver them late.
  // A cockpit that follows marks says itself when it is done with the words.
  function talking(s){
   return s.voiced>=3&&s.quiet<(s.marks?50:150+s.voiced*.3)||!!s.marks&&s.hearing;
  }
  function sound(s,voiced){
   if(!voiced){s.quiet++;return}
   // Words spoken while the photo picker is open never go by themselves.
   if(!talking(s))s.aside=false;
   s.aside||=!!reader.choosing?.();
   s.voiced=(s.quiet<50?s.voiced:0)+1;s.quiet=0;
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
  // An end with a reason also leaves `why`, one fixed word, in the record. `target`:
  // speech has nowhere to go right now. `recipient`: it is another agent.
  function close(reason='',why=reason&&'startup'){
   const s=session;
   session=null;notice=reason;details=false;
   if(s){
    if(s.speech)diagnostic(s,reason?'session_error':'session_closed');
    if(why)diagnostic(s,'closed_'+why);
    if(s.reply&&(!s.reply.heard||s.reply.next<s.reply.known))diagnostic(s,document.hidden?'unread_hidden':'unread_closed');
    reader.playback(null);
    clearTimeout(s.poll);clearTimeout(s.retry);
    release(s);
    s.ctx?.close().catch(()=>{});
   }
   paint();
  }
  // Give back the microphone and the connection.
  function release(s){
   clearTimeout(s.timeout);
   navigator.mediaDevices.removeEventListener?.('devicechange',s.changed);
   stopSource(s);s.node?.disconnect();s.input?.disconnect();
   s.stream?.getTracks().forEach(t=>{t.onended=t.onmute=null;t.stop()});
   s.ear?.close().catch(()=>{});s.ear=null;
   const {ws,lock}=s;s.lock=null;
   if(ws){ws.onclose=ws.onerror=ws.onmessage=null;ws.close()}
   lock?.release().catch(()=>{});
  }
  // A hidden page or a lost connection pauses Converse. The replies stay in
  // line and go on from the unfinished one as soon as the page can play again.
  function pause(s,reason,note=''){
   if(session!==s||s.down)return;
   // The cockpit ends a session that nobody uses. Do not reopen the microphone.
   if(!s.chat||!s.ready||Date.now()-s.used>1500000)return close(note,note&&(s.chat&&s.ready?'idle':'connection'));
   diagnostic(s,reason);
   s.manual=s.manual===s.generation?0:null;
   s.down={at:Date.now(),tries:0,tap:false};
   s.speech=false;s.caption='';s.pendingClip=null;s.voiced=0;
   release(s);
   status(s,'Paused',note);paint();
   if(!document.hidden)s.retry=setTimeout(()=>recover(s),500);
  }
  async function recover(s,tapped=false){
   clearTimeout(s.retry);
   if(session!==s||!s.down||s.down.busy||document.hidden||s.down.tap&&!tapped)return;
   if(Date.now()-s.down.at>1800000)return close('Voice paused too long. Start it again.','idle');
   const later=()=>{
    if(!document.hidden)s.retry=setTimeout(()=>recover(s),Math.min(10000,500*2**s.down.tries++));
   };
   const target=reader.target();
   if(!target||!reader.ready())return later();
   if(reader.identity()!==s.identity)return close('Recipient changed','recipient');
   s.target=target;
   // Each attempt has its own object. A later one ends it.
   const down=s.down={...s.down,busy:true,tap:false};
   s.ready=s.preparing=false;s.generation=0;
   const failed=await Promise.race([connect(s,tapped).then(()=>'',error=>error?.name||'Error'),
    new Promise(resolve=>setTimeout(()=>resolve('timeout'),15000))]);
   if(session!==s||s.down!==down||!failed)return;   // settled() goes on.
   s.down={...down,busy:false};release(s);
   if(failed==='NotAllowedError'||failed==='suspended'){
    diagnostic(s,'resume_blocked');askTap(s);
   }else later();
  }
  function askTap(s){
   s.down.tap=true;status(s,'Paused','Tap the mic to continue.');paint();
  }
  function settled(s){
   s.preparing=false;capture(s,'listen');status(s,'Ready');
   const down=s.down;s.down=null;
   if(!s.lock)void awake(s);
   if(!down)return;
   s.settled?.();diagnostic(s,'resumed');paint();
   s.reply?.resume();
  }
  // Keep the screen on: a phone that locks itself stops the microphone.
  async function awake(s){
   try{
    const lock=await navigator.wakeLock?.request('screen');
    if(session!==s||!s.chat||s.down||s.lock)await lock?.release();
    else s.lock=lock;
   }catch(_){}
  }
  function valid(s){
   if(session!==s||s.down)return false;
   if(document.hidden){pause(s,'paused_hidden');return false}
   const target=reader.target();
   if(!target){close('Recipient changed','target');return false}
   if(s.target!==target){
    s.target=target;
    if(s.chat)mode(s,false);
    else if(s.ready)boundary(s,'barge_in','listen');
    status(s,s.ready?'Ready':'Starting','Recipient changed · Dictation');
    // A pending startup still has to acquire its stream and handle ready.
    return !s.ready;
   }
   return true;
  }
  function check(){if(session&&!session.down)valid(session)}
  function capture(s,mode,generation=s.generation){
   s.node.port.postMessage({mode,generation,clip:s.clip,sensitivity:currentSensitivity(),
    stoppedAt:mode==='confirm'?s.node.context.currentTime+(s.ctx.outputLatency||0):undefined});
  }
  function boundary(s,command,mode){
   s.generation++;s.hearing=false;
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
    s.watch=setTimeout(()=>{
     if(!valid(s)||!s.pendingClip)return;
     diagnostic(s,'confirmation_timeout');
     const {buffer,offset}=s.pendingClip;s.pendingClip=null;
     startClip(s,buffer,offset);
    },3000);
    return;
   }
   if(s.chat)s.interrupted=true;
   stopSource(s);s.speech=false;s.caption='';s.reply=null;
   boundary(s,'barge_in','listen');
   status(s,'Ready');
  }
  function mode(s,chat){
   if(!valid(s))return;
   details=false;
   if(s.chat===chat){paint();return}
   if(s.speech)diagnostic(s,'mode_change');
   s.chat=chat;s.caption='';s.reply=null;s.outbox=null;s.guided=false;s.interrupted=false;
   reader.playback(null);clearTimeout(s.poll);
   stopSource(s);s.speech=false;
   if(s.ready){
    boundary(s,'barge_in','pause');
    if(chat)prepareSpeech(s);
    else{s.lock?.release().catch(()=>{});s.lock=null;s.ws.send('tts:off');s.preparing=false;capture(s,'listen');status(s,'Ready')}
   }
   paint();
  }
  function prepareSpeech(s){
   s.preparing=true;s.epoch=s.generation;
   void loadVoices(s);
   capture(s,'pause');status(s,'Starting');s.ws.send('tts:on');
  }
  async function deliver(s,value){
   if(!s.chat){
    if(!reader.draft(value))status(s,'Ready','Check the draft and try again.');
    else status(s,'Ready');
    return;
   }
   // New words end the reading of earlier replies. While the agent still works,
   // only what it said so far is over.
   const aside=s.aside||!!reader.choosing?.();s.aside=false;
   if(!aside&&s.reply?.heard){
    const {entries}=s.reply;
    if(reader.working()||entries.some(e=>!e.heard))
     s.reply.next=entries.slice(0,entries.findLastIndex(e=>e.heard)+1).flatMap(e=>e.replies).length;
    else s.reply=null;
   }
   s.used=Date.now();
   if(s.outbox){
    s.outbox.text+=(s.outbox.text?' ':'')+value;
    s.outbox.aside||=aside;
    return;
   }
   // A playback boundary advances the audio generation. It must not discard
   // held speech. Mode changes explicitly invalidate the outbox instead.
   const box=s.outbox={text:value,aside};
   // A paused session keeps the words and sends them when it returns.
   const current=()=>s.outbox===box&&(valid(s)||session===s&&!!s.down)&&s.chat;
   const failed=note=>{
    if(!current())return;
    diagnostic(s,'send_unconfirmed');
    if(!s.speech&&!s.down){s.caption='';status(s,'Ready',note||'Not sent · Check terminal')}
   };
   try{
    while(current()&&box.text){
     // Keep one marker through a refused steer and its deferred retry.
     const marker='[Voice '+crypto.randomUUID().slice(0,8);
     const deadline=Date.now()+120000;
     let followUp=!!s.reply||reader.working(),attempted=false,retries=0,draining=null;
     while(current()){
      if(Date.now()>=deadline||box.aside&&!s.down&&reader.ready())return failed(reader.keep?.(box.text,box.aside)?.note);
      const working=reader.working();
      const wire=box.text+voiceTagSuffix(s,marker);
      const steer=working&&!attempted&&reader.canSteer(wire);
      followUp||=working||!!s.reply;
      if(working)draining=null;
      else if(s.reply&&s.reply!==draining){
       // The 350 ms reply check reads a local page. Give Reader one real
       // history refresh after work ends before retiring the earlier reply.
       draining=s.reply;
       draining.after=Date.now();
       draining.checked=false;
      }
      if(s.down||!reader.ready()||s.speech||!steer&&(working||s.reply&&!s.reply.checked)){
       if(!s.speech&&!s.down)status(s,'Thinking','Waiting to send follow-up');
       await new Promise(resolve=>setTimeout(resolve,350));
       continue;
      }
      const body=box.text;
      box.text='';s.caption=body;status(s,'Thinking');
      const pending=await reader.send(body,current,wire,steer,followUp,()=>!s.speech&&Date.now()<deadline);
      if(!current())return;
      if(!pending||pending.note)return failed(pending?.note);
      if(!pending.retry){
       s.guided=true;s.interrupted=false;
       watchReply(s,pending,followUp);
       break;
      }
      if(!steer&&++retries>2)return failed();
      box.text=body+(box.text?' '+box.text:'');
      attempted=true;followUp=true;
      if(!steer)await new Promise(resolve=>setTimeout(resolve,1000));
     }
    }
   }finally{
    if(s.outbox===box)s.outbox=null;
   }
  }
  // The gateway takes 1800 UTF-16 units at a time. Split longer replies after a
  // sentence, or at least between words.
  function parts(text){
   const found=[];
   for(text=text.trim();text.length>1800;text=text.slice(found.at(-1).length).trimStart()){
    const head=text.slice(0,1800);
    const at=[/^[^]*(?:[。！？\n]|[.!?](?=\s))/,/^[^]*\s/].map(rule=>head.match(rule)?.[0].trimEnd().length||0).find(n=>n>=600);
    found.push(at?head.slice(0,at):head.replace(/[\uD800-\uDBFF]$/,''));
   }
   if(text)found.push(text);
   return found;
  }
  // The same voice as in the cockpit: the one a person chose, the one in the
  // agent's name, or Preston. Only voices that this session's cockpit listed
  // count. An older cockpit lists none and refuses the longer key.
  function speaker(s){
   const {name,remote}=reader.speaker(),{off,own}=s.voices||{},demo=window.OrreryDemo;
   const base=name.split('@',1)[0];
   // Demo hides a name only when the person added it to the hidden words.
   if(demo?.on&&demo.mask?.(base)!==base||off===true||!s.scientists?.length)return 'Preston';
   // A choice is for an agent on this machine. Another may have the same name.
   const chosen=remote||name!==base||!Array.isArray(own)?null:own.find(row=>row?.[0]===base)?.[1];
   const wanted=chosen??s.scientists.filter(x=>base.endsWith(x)).sort((a,b)=>b.length-a.length)[0];
   return wanted&&s.scientists.includes(wanted)?'Preston+'+wanted:'Preston';
  }
  async function loadVoices(s){
   try{
    const response=await fetch('/view/voice/voices',{credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer'});
    if(response.ok)s.voices=await response.json();
   }catch(_){}                                      // The name still gives a voice.
  }
  function speak(s,text){
   reader.playback(null);
   s.speech=true;s.caption=text;s.used=Date.now();
   s.ws.send('reply');boundary(s,'playback','pause');
   s.ws.send('tts:say:'+speaker(s)+':'+s.caption);watchClip(s);
  }
  // Reads every reply to one prompt in order, until the next question or the
  // end of the agent's turn. A reply counts as read when its playback ends.
  function watchReply(s,pending,followUp){
   read(s,expired=>reader.reply(pending,expired),followUp);
  }
  // A message sent by hand. Its replies come after the ones already in line.
  function follow(pending){
   const s=session,source=expired=>reader.reply(pending,expired);
   // Without a time from the terminal, a reply cannot be told from an earlier one.
   if(!s?.chat||s.reply&&!pending.commitMs)return;
   s.used=Date.now();
   if(s.reply)s.reply.add(source);
   else{if(!s.down)status(s,'Thinking');read(s,source,true,true)}
  }
  function read(s,source,followUp=false,typed=false){
   const prev=s.reply;
   const entries=followUp&&prev?.entries?prev.entries.filter(e=>!e.heard):[];
   entries.push({source,replies:[],done:false,prompt:null,heard:false});
   clearTimeout(s.poll);reader.playback(null);
   const watch=s.reply={next:0,known:0,starts:0,heard:false,typed,entries};
   let started=Date.now(),active=started,held=0;
   // Time that passed while paused says nothing about the agent.
   watch.resume=()=>{started=active=Date.now();held=0;reply()};
   watch.add=source=>{
    entries.push({source,replies:[],done:false,prompt:null,heard:false});
    Object.assign(watch,{typed:true,after:Date.now(),checked:false});
    followUp=true;watch.resume();
   };
   function lose(reason){
    diagnostic(s,reason);
    // Discard queued speech on both ends before accepting another turn.
    boundary(s,'barge_in','listen');
    s.reply=null;s.caption='';
    s.manual=s.generation;
    reader.playback(value=>button('play','Play reply',()=>{
     if(!valid(s)||!s.chat||s.manual!==s.generation||s.reply||s.outbox)return;
     read(s,()=>({replies:[value],ended:true}));
    }));
    status(s,'Ready','Tap play on a reply.');
   }
   function reply(){
    if(s.reply!==watch||!valid(s)||!s.chat)return;
    clearTimeout(s.poll);s.poll=setTimeout(reply,350);
    const now=Date.now(),historyAt=reader.historyAt();
    // A phone that changes networks can keep a dead connection open.
    if(s.speech&&s.waiting&&now-s.waiting>10000&&historyAt!=null&&now-historyAt>12000)return pause(s,'paused_connection','Reconnecting');
    if(s.speech||reader.working())active=now;
    if(watch.typed&&reader.working())started=now;   // It can wait in the agent's own queue.
    watch.checked=!watch.after||historyAt==null||historyAt>=watch.after||now-watch.after>=6500;
    // A slow or lost connection shows nothing new. That is not a missing prompt.
    let found=null;
    const seen=new Set(),last=watch.entries.at(-1);
    for(const e of watch.entries){
     const isLast=e===last;
     if(isLast||!e.done){
      const f=e.source(isLast?(historyAt??now)-started>=(followUp?180000:15000):false);
      if(f?.prompt)e.prompt=f.prompt;
      if(f?.replies)e.replies=f.prompt&&seen.has(f.prompt)?[]:f.replies.flatMap(parts);
      if(f?.ended||f?.lost)e.done=true;
      if(isLast)found=f;
     }
     if(e.prompt)seen.add(e.prompt);
    }
    const replies=watch.entries.flatMap(e=>e.replies);
    const lastLen=last.replies.length;
    const lastHas=lastLen>0||Boolean(last.prompt&&watch.entries.some(e=>e!==last&&e.prompt===last.prompt&&e.replies.length));
    watch.known=replies.length;
    if(found?.gap&&!watch.gap){watch.gap=true;diagnostic(s,'history_gap')}
    if(s.speech||s.preparing)return;
    if(found?.lost)return lose(found.lost);
    if(watch.next>=watch.known){
     if(found?.ended||lastLen>0&&watch.heard&&now-active>=15000&&(historyAt==null||historyAt>=active)){
      s.reply=null;clearTimeout(s.poll);
      if(!watch.heard)status(s,'Ready');
     }else if(!lastHas&&now-active>=180000)lose('reply_timeout');
     return;
    }
    if(talking(s)){
     held||=now;
     if(now-held<60000)return;
     diagnostic(s,'talk_limit');
    }
    held=0;
    if(watch.starts===3){
     // Something keeps breaking this reply off. Go on with the next one.
     diagnostic(s,'reply_skipped');
     watch.next++;watch.starts=0;return;
    }
    if(watch.starts++){diagnostic(s,'reply_resumed');s.interrupted=false}
    watch.heard=true;
    let at=watch.next;
    for(const e of watch.entries){
     if(at<e.replies.length){for(const o of watch.entries)if(o===e||e.prompt&&o.prompt===e.prompt)o.heard=true;break;}
     at-=e.replies.length;
    }
    speak(s,replies[watch.next]);
   }
   reply();
  }
  function watchClip(s){
   clearTimeout(s.watch);s.waiting=Date.now();
   s.watch=setTimeout(()=>{
    if(!valid(s)||!s.speech)return;
    diagnostic(s,'clip_timeout');
    s.speech=false;s.caption='';boundary(s,'barge_in','listen');status(s,'Ready');
   },95000);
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
   clearTimeout(s.watch);s.waiting=0;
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
   // While paused, only the replacement connection's own start-up arrives here.
   if(s.down?session!==s||document.hidden:!valid(s))return;
   if(data instanceof ArrayBuffer){
    try{await play(s,data)}catch(error){if(session===s)diagnostic(s,'playback_failed');throw error}
    return;
   }
   const event=JSON.parse(data);
   if(event.error||event.restart_cpu){close('Voice unavailable. Check cockpit.','cockpit');return}
   if(event.install){
    if(event.optional===true&&typeof event.install==='string'){
     s.optionalInstall=event.install;
     clearTimeout(s.timeout);
     s.timeout=setTimeout(()=>{if(session===s)close('Voice startup timed out.')},300000);
     status(s,'Starting');
     paint();
     return;
    }
    close('Set up voice in cockpit first.');
    return;
   }
   if(event.progress){
    clearTimeout(s.timeout);
    s.timeout=setTimeout(()=>{if(session===s)close('Voice startup timed out.')},1800000);
    status(s,'Starting',String(event.progress));
    return;
   }
   if(event.ready&&!s.ready){
    s.optionalInstall='';
    s.ready=true;clearTimeout(s.timeout);
    for(const reason of unsent.splice(0))diagnostic(s,reason);
    if(s.chat)prepareSpeech(s);
    else{capture(s,'listen');status(s,'Ready')}
    const ear=s.node.context;
    s.input=ear.createMediaStreamSource(s.stream);s.input.connect(s.node);s.node.connect(ear.destination);
    return;
   }
   if(event.tts){
    if(!s.chat||event.epoch!==undefined&&event.epoch!==s.epoch)return;
    if(event.tts==='ready'){
     s.scientists=Array.isArray(event.scientists)?event.scientists.filter(x=>/^[A-Za-z]{2,32}$/.test(x)):[];
     s.marks=event.marks===true;s.hearing=false;
     if(s.marks)s.ws.send('mark:1');
     settled(s);
    }
    if(event.tts==='install'||event.tts==='failed'){
     if(s.down)return close('Voice unavailable. Check cockpit.','cockpit');
     if(s.speech)diagnostic(s,'tts_failed');
     mode(s,false);status(s,'Ready','Set up playback in cockpit. Dictation only.');
    }
    if(event.tts==='end'&&event.generation===s.generation&&s.speech){
     clearTimeout(s.watch);s.speech=false;s.caption='';
     if(s.reply){s.reply.next++;s.reply.starts=0}
     boundary(s,'playback_end','listen');status(s,'Ready');
    }
    return;
   }
   if(!s.ready||s.preparing||s.speech||event.generation!==s.generation)return;
   if(event.hearing!==undefined){s.hearing=event.hearing!==null;return}
   if(event.unheard){diagnostic(s,'speech_unclear');status(s,'Ready','Could not make that out. Please repeat.');return}
   if(s.sounds&&event.text?.trim()){s.sounds='';paint()}
   if(event.sounds)noteLanguage(s,event.sounds);
   if(event.too_long)status(s,'Ready','Try a shorter phrase.');
   else if(event.text?.trim()){s.voiced=0;await deliver(s,event.text.trim())}
  }
  function audio(s,data){
   if(!valid(s)||!s.ready||s.ws.readyState!==WebSocket.OPEN||s.preparing)return;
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
    if(s.chat)s.interrupted=true;
    // Noise brings no words. The watch then reads this reply again.
    s.generation++;s.hearing=false;s.speech=false;s.caption='';s.voiced=3;s.quiet=0;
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
   if(s.ws.bufferedAmount>64000){pause(s,'paused_connection','Reconnecting');return}
   if(data.pcm){
    s.ws.send(data.pcm);
    sound(s,new Uint8Array(data.pcm)[0]);
    if(s.reply&&!s.reply.heard||s.outbox)return;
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
   if(!target||!reader.ready())return close('Wait for a verified conversation.');
   const s=session={target,identity:reader.identity(),generation:0,clip:0,chat:false,guided:false,interrupted:false,
    lastVoice:0,voiced:0,quiet:0,used:Date.now(),levels:Array(9).fill(3)};
   status(s,'Starting');
   try{await connect(s,true)}
   catch(error){
    if(session===s)close(error.name==='NotAllowedError'?'Allow microphone access in browser settings.':s.problem);
   }
  }
  async function connect(s,touched){
   const down=s.down,current=()=>session===s&&s.down===down&&(down?!document.hidden:valid(s));
   const microphone=async()=>{
    s.problem='Microphone unavailable. Check permissions.';
    const stream=await navigator.mediaDevices.getUserMedia({audio:{
     echoCancellation:true,noiseSuppression:true,autoGainControl:true}});
    if(!current()){stream.getTracks().forEach(track=>track.stop());return null}
    return s.stream=stream;
   };
   // Android gives sound the volume for media, or for calls while a microphone is open.
   // It decides when the output opens. Open it second there, or a later reopening changes the loudness.
   const second=/Android/.test(navigator.userAgent);
   if(second){
    if(!await microphone())return;
    s.ctx?.close().catch(()=>{});s.ctx=null;s.worklet=false;
   }
   s.problem='Audio unavailable in this browser.';
   if(s.ctx?.state==='closed')s.ctx=null;
   const ctx=s.ctx??=new (window.AudioContext||window.webkitAudioContext)();
   if(touched)await ctx.resume();
   if(!current())return;
   // An output that asks for much sound at once leaves gaps in a microphone read at
   // its pace. On Android, read the microphone in a context without an output.
   let ear=ctx;
   if(second&&'setSinkId' in AudioContext.prototype)try{
    ear=s.ear=new AudioContext({sinkId:{type:'none'}});ear.resume().catch(()=>{});
    ear.onstatechange=()=>{if(session===s&&s.ear===ear&&ear.state!=='running'&&!document.hidden)ear.resume().catch(()=>{})};
   }catch(_){}
   if(!s.worklet){
    s.problem='Voice unavailable. Update cockpit or check access.';
    await ear.audioWorklet.addModule('/view/voice/worklet.js');
    if(!current())return;
    s.worklet=true;
   }
   if(!second&&!await microphone())return;
   // A microphone context that does not run would look ready and hear nothing.
   if((!touched||ear!==ctx)&&(ctx.state!=='running'||ear.state!=='running')){
    // An open microphone lets Safari play again without a touch.
    await Promise.race([Promise.all([ctx.resume(),ear.resume()]),new Promise(resolve=>setTimeout(resolve,4000))]);
    if(!current())return;
    if(ctx.state!=='running'||ear.state!=='running')throw Object.assign(Error('Playback blocked'),{name:'suspended'});
   }
   const track=s.stream.getAudioTracks()[0];
   try{s.aec=track.getSettings?.()?.echoCancellation===true}catch(_){s.aec=false}
   s.changed=event=>{if(session===s)close('Audio device changed. Restart voice.',event.type)};
   track.onended=s.changed;track.onmute=s.changed;
   navigator.mediaDevices.addEventListener?.('devicechange',s.changed);
   s.problem='Voice connection failed.';
   const node=s.node=new AudioWorkletNode(ear,'voice-capture');
   node.port.onmessage=({data})=>{
    if(s.node!==node)return;
    try{audio(s,data)}catch(_){if(session===s){diagnostic(s,'playback_failed');close('Voice interrupted. Check Reader.','receive')}}
   };
   const lang=currentLanguage();
   const ws=s.ws=new WebSocket('wss://'+location.host+'/view/voice/ws'+(lang?'?language='+lang:''));
   ws.binaryType='arraybuffer';
   ws.onopen=()=>{
    const value=currentLanguage();
    if(session===s&&s.ws===ws&&value)ws.send('language:'+value);
   };
   ctx.onstatechange=()=>{
    if(session!==s||s.down||ctx.state==='running')return;
    if(s.speech)diagnostic(s,'context_interrupted');
    if(!document.hidden)ctx.resume().catch(()=>{});   // After a call, for example.
   };
   if(!down)s.timeout=setTimeout(()=>{if(session===s)close('Voice startup timed out.')},300000);
   ws.onmessage=({data})=>receive(s,data).catch(()=>{if(session===s)close('Voice interrupted. Check Reader.','receive')});
   if(!down)ws.onclose=ws.onerror=()=>pause(s,'paused_connection','Reconnecting');
   else await new Promise((resolve,reject)=>{
    // Another attempt follows until the voice is ready.
    ws.onclose=ws.onerror=()=>{if(s.down===down)reject(Error('Connection lost'));else pause(s,'paused_connection','Reconnecting')};
    s.settled=resolve;
   });
  }
  document.addEventListener('visibilitychange',()=>{
   const s=session;
   if(!s)return;
   if(document.hidden){
    s.hiddenAt=Date.now();
    if(!s.down)pause(s,'paused_hidden');
    else{s.down={...s.down,busy:false};clearTimeout(s.retry);release(s)}
   }else if(s.down){
    // After a longer time the phone can be anywhere. Its owner decides when it
    // listens and speaks again.
    if(Date.now()-s.hiddenAt>120000)askTap(s);
    void recover(s);
   }
  });
  window.addEventListener('online',()=>{if(session?.down)void recover(session)});
  window.addEventListener('offline',()=>{if(session&&!session.down)pause(session,'paused_connection','Reconnecting')});
  window.addEventListener('pagehide',()=>close());
  return {mount,close,check,follow,active:()=>!!session,conversing:()=>!!session?.chat};
 }
 window.OrreryReaderVoice={create};
})();
