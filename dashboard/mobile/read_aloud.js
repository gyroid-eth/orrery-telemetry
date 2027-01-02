// Keep the transport controls in cockpit order with its 16-unit glyphs.
const ICONS={
  zoom:'<circle cx="6.5" cy="6.5" r="5"/><path d="m10 10 4.5 4.5M4 6.5h5m-2.5-2.5v5"/>',
  more:'<path d="M2 8h.2m5.7 0h.2m5.7 0h.2" stroke-width="2.4"/>',

  stop:'<rect x="3" y="3" width="10" height="10" rx="1" fill="currentColor"/>',
  close:'<path d="m3.5 3.5 9 9"/><path d="m12.5 3.5-9 9"/>',
  speechPlay:'<path d="M4.5 3v10l8.5-5z" fill="currentColor"/>',
  speechPause:'<path d="M5 3v10M11 3v10"/>',
  speechBack:'<path d="M3.6 5.2A5.5 5.5 0 1 1 2.5 8.5M3.2 2v3.5h3.5"/><text x="8.2" y="10.8" font-size="6.5" text-anchor="middle" stroke="none" fill="currentColor">10</text>',
  speechForward:'<path d="M12.4 5.2A5.5 5.5 0 1 0 13.5 8.5M12.8 2v3.5H9.3"/><text x="7.8" y="10.8" font-size="6.5" text-anchor="middle" stroke="none" fill="currentColor">10</text>',
  speechPrevious:'<path d="M3.5 3v10M12.5 3 6 8l6.5 5z"/>',
  speechNext:'<path d="M12.5 3v10M3.5 3 10 8l-6.5 5z"/>',
};
const svgIcon=icon=>{
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 16 16');svg.setAttribute('width','16');svg.setAttribute('height','16');svg.setAttribute('fill','none');
  svg.setAttribute('stroke','currentColor');svg.setAttribute('stroke-width','1.5');svg.setAttribute('stroke-linecap','round');svg.setAttribute('stroke-linejoin','round');
  svg.setAttribute('aria-hidden','true');svg.innerHTML=ICONS[icon];return svg;
};
function button(label,icon,action){
 const b=document.createElement('button');b.type='button';b.className='icon-button';b.append(svgIcon(icon));
 b.title=label;b.setAttribute('aria-label',label);b.onclick=action;return b;
}
function sheet(menu,label,above=false){
 menu.setAttribute('role','group');menu.setAttribute('aria-label',label);
 menu.onbeforetoggle=e=>{
  if(e.newState!=='open')return;
  const bar=menu.parentElement.getBoundingClientRect();
  menu.style.setProperty('--read-bottom',Math.max(0,innerHeight-(above?bar.top-8:bar.bottom))+'px');
 };
 menu.addEventListener('toggle',()=>{
  if(!menu.matches(':popover-open'))return;
  const marked=menu.closest('.conversation-preview,.conversation-pdf-viewer')?.querySelectorAll('.conversation-reading-block');
  marked?.[marked.length-1]?.scrollIntoView({block:'nearest'});
 });
}
function voiceMenu({menu}){
 sheet(menu,'Reading voice');
}
// Reuse the viewer's own controls so zoom and framing keep their state.
function compactPdf(host,signal){
 const tools=host.querySelector('.pdf-viewer-bar'),head=host.querySelector('.conversation-preview-head,.pdf-viewer-head');
 if(!tools||!head||head.contains(tools))return;
 const zoom=tools.querySelector('.pdf-viewer-zoom'),toggle=button('PDF zoom','zoom');
 const viewer=tools.parentElement;
 zoom.popover='auto';zoom.classList.add('reading-menu');toggle.popoverTargetElement=zoom;
 zoom.ontoggle=()=>window.OrreryMobileBack?.sync();
 zoom.before(toggle);head.querySelector('strong').after(tools);
 signal.addEventListener('abort',()=>{
  toggle.remove();zoom.classList.remove('reading-menu');zoom.removeAttribute('popover');
  zoom.ontoggle=null;viewer.prepend(tools);window.OrreryMobileBack?.sync();
 },{once:true});
}
// Load the connected computer's own player only after a reading gesture.
export async function play({bar,note,exit,signal,getViewer,selection=false,agent,reply=false}){
 if(!window.OrreryPdfSpeech)await import('/view/voice/player.js');
 if(signal.aborted)return;
 const api=window.OrreryPdfSpeech,viewer=await getViewer(api,signal);
 if(signal.aborted)return;
 if(!viewer){note.textContent='Full reply unavailable.';return;}
 if(!selection)compactPdf(bar.parentElement,signal);
 // Join already prepared sentences to reduce background source changes.
 const player=api.makePlayer({joined:30});
 player.newRun();
 const book=selection?null:api.bookmark?.();
 let run=new AbortController(),offline=false,start={page:viewer.page?.()||1};
 const owner=window.OrreryMobilePane?.parent||window;
 const session=owner.navigator.mediaSession,controls=new AbortController();
 const action=(name,handler)=>{try{session?.setActionHandler(name,handler);}catch{}};
 const actions={
  play:()=>setPaused(false),pause:()=>setPaused(true),stop:()=>exit.click(),
  previoustrack:()=>player.step(-1),nexttrack:()=>player.step(1),
  seekbackward:()=>{if(!player.seekBy(-10))player.seekBy(-player.state().time);},
  seekforward:()=>player.seekBy(10)
 };
 const reading={actions},html=document.documentElement;
 const demo=new MutationObserver(()=>publish(player.state()));
 const label=bar.parentElement.querySelector(':scope > .conversation-preview-head strong,:scope > .pdf-viewer-head .pdf-viewer-title');
 const face=agent&&window.OrreryMobileProfile?.face?.(agent);
 const fallback=face?.querySelector('img'),logo=face?.querySelector('.provider-logo');
 const local=!!face?.querySelector('.provider-local');
 if(fallback)fallback.loading='eager';
 let portrait='',art='',badge='';
 function bitmap(image,size,done){
  const ready=()=>{
   if(controls.signal.aborted||!image.naturalWidth)return;
   const canvas=document.createElement('canvas');canvas.width=canvas.height=size;
   try{
    canvas.getContext('2d').drawImage(image,0,0,size,size);
    done(canvas.toDataURL().split(',')[1]);
   }catch{} // An unavailable portrait must never interrupt playback.
  };
  if(image.complete)ready();
  else image.addEventListener('load',ready,{once:true,signal:controls.signal});
 }
 // Android may still seek using the duration shown before a metadata update.
 // Fix the slider scale for this reading. Refine only the remaining time.
 const timeline=!selection&&!viewer.edition&&!!player.seekPage;
 let preparing=null,seconds=0,letters=0,ink=0,duration=0,anchor;
 const measured=new WeakSet(),known=new Set();
 function position({clip,time=0,rate=1,paused,waiting},pages){
  if(!pages||!clip?.part)return '';
  const {begin,end,ink:size}=clip.part;
  if(!measured.has(clip)){
   measured.add(clip);seconds+=clip.duration;letters+=(end-begin)*size;
   if(!known.has(clip.page)){known.add(clip.page);ink+=size;}
  }
  if(!letters)return '';
  const perPage=ink/known.size*seconds/letters;
  duration||=Math.max(1000,Math.round(perPage*pages*1000));
  const at=(clip.page-1+begin+(end-begin)*time/clip.duration)/pages;
  const now=performance.now(),ms=Math.round(at*duration);
  const speed=paused||waiting?0:duration/1000/pages*(end-begin)*rate/clip.duration;
  // Android extrapolates between updates. Correct drift on sentence boundaries.
  if(!anchor||anchor.paused!==paused||anchor.rate!==rate||anchor.waiting!==waiting||
     anchor.page!==clip.page||Math.abs(anchor.ms+(now-anchor.now)*anchor.speed-ms)>750){
   reading.motion={ms,speed,waiting};
   anchor={now,ms,speed,paused,waiting,rate,page:clip.page};
  }
  const minutes=Math.ceil((1-at)*perPage*pages/60/rate);
  return seconds>=15&&minutes>0?'≈'+minutes+' min left':'';
 }
 reading.seek=fraction=>{
  const pages=viewer.pageCount?.();
  if(!timeline||!pages||!Number.isFinite(fraction)||controls.signal.aborted)return;
  const at=Math.max(0,Math.min(1,fraction))*pages,page=Math.min(pages,1+Math.floor(at));
  const target={page,fraction:at-(page-1)};
  anchor=null;
  if(player.seekPage(page,target.fraction))return;
  const {clip,paused}=player.state();
  // A second drag can arrive before the first has produced a sentence.
  target.back=preparing?.back||(clip&&{page:clip.page,at:clip.from});
  reading.motion={ms:Math.round(duration*at/pages),speed:0,waiting:true};
  preparing=target;
  restart(target,paused);
 };
 function publish(state){
  if(controls.signal.aborted)return;
  const {clip,paused}=state;
  if(clip)preparing=null;
  const display=text=>window.OrreryDemo?.mask?.(text)??text;
  const name=keys?.scientist??voice;
  const scientist=/^[a-z]{2,32}$/i.test(name||'')?name:'';
  const pages=!selection&&!viewer.edition&&viewer.pageCount?.();
  const file=label?.textContent.trim().split(/[\\/]/).pop();
  const title=display(file||'ORRERY');
  const page=preparing?'Preparing p. '+preparing.page:pages>1&&clip?.page?clip.page+' / '+pages:'';
  const left=position(state,pages);
  const artist=display([scientist,page,left].filter(Boolean).join(' · '));
  const src=scientist?'/portraits/'+scientist+'.png':fallback?.src||'';
  if(src!==portrait){
   portrait=src;art='';
   const image=scientist?keys?.portrait:fallback;
   if(src&&image&&!session)bitmap(image,64,value=>{
    if(portrait===src){art=value;publish(player.state());}
   });
  }
  const old=reading.state;
  if(session&&window.MediaMetadata&&(old?.title!==title||old?.artist!==artist))
   session.metadata=new MediaMetadata({title,artist,artwork:src?[{src,type:'image/png',sizes:'64x64'}]:[]});
  if((clip||preparing)&&(old?.title!==title||old?.artist!==artist||old?.paused!==paused||
     old?.art!==art||old?.badge!==badge||old?.duration!==duration))
   reading.state={title,artist,paused:!!paused,art,badge,local,duration};
 }
 function release(){
  if(controls.signal.aborted)return;
  controls.abort();run.abort();keys?.close();book?.update(player.state());player.stop();delete bar.dataset.reading;
  bar.parentElement?.querySelector('.reading-menu:popover-open')?.hidePopover();
  window.OrreryMobileBack?.sync();
  signal.removeEventListener('abort',release);
  demo.disconnect();
  if(owner.OrreryReading===reading)delete owner.OrreryReading;
  for(const name of Object.keys(actions))action(name,null);
  if(session){session.playbackState='none';session.metadata=null;}
  viewer.mark?.(null,false);CSS.highlights?.delete('reader-passage');
 }
 signal.addEventListener('abort',release);
 const menu=document.createElement('div'),more=button('More playback controls','more');
 menu.popover='auto';menu.className='reading-menu reading-actions';more.popoverTargetElement=menu;
 more.classList.add('reading-more');
 exit.replaceChildren(svgIcon('stop'));
 menu.append(button('Previous sentence','speechPrevious',actions.previoustrack),
  button('Back 10 seconds','speechBack',actions.seekbackward),
  button('Forward 10 seconds','speechForward',actions.seekforward),
  button('Next sentence','speechNext',actions.nexttrack));
 // A rejected autoplay leaves the loaded clip paused. Resume calls play()
 // synchronously in the new gesture, including on a first, cold import.
 const setPaused=(paused,reason='')=>{message=reason;player.setPaused(paused);};
 const pause=button('Pause','speechPause',()=>setPaused(!player.state().paused));
 pause.classList.add('reading-play');
 // While expanded, pause is also an invoker so tapping it won't light-dismiss the popover.
 pause.popoverTargetAction='show';
 menu.addEventListener('beforetoggle',e=>{pause.popoverTargetElement=e.newState==='open'?menu:null;});
 menu.ontoggle=()=>window.OrreryMobileBack?.sync();
 const speed=document.createElement('select');
 speed.title='Playback speed';speed.setAttribute('aria-label',speed.title);
 for(const value of api.SPEEDS)speed.add(new Option(value+'×',value));
 speed.value='1';speed.onchange=()=>player.setRate(Number(speed.value));
 let last=null,message='',finished=false,away=null;
 const keys=api.controls?.(bar,{mobile:true,voiceMenu,restart:()=>restart({page:1,at:0}),change:name=>{
  voice=name;
  const {clip,paused}=player.state();
  restart(clip?{page:clip.page,at:clip.from}:start,paused);
 }});
 if(keys){bar.append(keys.voice);menu.append(keys.first);}
 // Keep the legacy WebView's Stop reading selector inside .read-bar even when collapsed.
 sheet(menu,'Playback controls',true);
 menu.append(speed,exit);
 if(!selection&&!viewer.edition)api.marginSwitch?.(menu);
 bar.append(pause,more,menu);
 let voice=keys?.open();
 function restart(place,hold=false){
  run.abort();run=new AbortController();
  finished=offline=false;message='';last=null;start=place;away=null;
  player.newRun({fresh:true,hold});
  void produce(run);
 }
 function update(){
  const state=player.state(),{clip,time,paused,ended,waiting}=state;
  book?.update(state);keys?.update(clip);
  if(pause.title!==(paused?'Resume':'Pause')){
   pause.replaceChildren(svgIcon(paused?'speechPlay':'speechPause'));
   pause.title=paused?'Resume':'Pause';pause.setAttribute('aria-label',pause.title);
  }
  if(finished&&ended){
   if(reply&&!message){exit.click();return;}
   release();
   note.textContent=message||'Reading finished.';bar.replaceChildren(note,pause,exit);
   pause.onclick=()=>{
    bar.replaceChildren(note,exit);note.textContent='Preparing…';
    play({bar,note,exit,signal,getViewer,selection,agent}).catch(()=>{
     if(!signal.aborted){note.textContent='Reading unavailable.';bar.replaceChildren(note,exit);}
    });
   };
   return;
  }
  if(document.hidden){
   if(paused||waiting)away=null;
   else if(!away||clip!==away.clip||time!==away.time)away={clip,time,at:Date.now()};
   if(paused&&!message)message='Playback paused in the background. Press play to resume.';
  }
  const playback=paused?'paused':'playing';
  publish(state);
  if(session&&clip&&session.playbackState!==playback)session.playbackState=playback;
  bar.toggleAttribute('data-reading',Boolean(clip&&!paused));
  if(!document.hidden&&clip&&clip!==last){
   last=clip;viewer.mark?.(clip,true);
  }
  if(offline&&waiting&&!paused)note.textContent='Waiting for connection…';
  else if(clip)note.textContent=ended?'':message;
 }
 player.listen(update);
 owner.OrreryReading=reading;
 if(!session&&logo?.getAttribute('href')){
  const image=new Image(36,36);image.src=logo.getAttribute('href');
  bitmap(image,36,value=>{badge=value;publish(player.state());});
 }
 demo.observe(html,{attributes:true,attributeFilter:['data-demo','data-demo-sync']});
 publish({});
 for(const [name,handler] of Object.entries(actions))action(name,handler);
 const events={signal:controls.signal};
 document.addEventListener('visibilitychange',()=>{
  const {clip,time,paused,waiting}=player.state();
  if(document.hidden){away=paused||waiting?null:{clip,time,at:Date.now()};return;}
  last=null;
  // Some systems suspend the element without telling the shared player.
  if(away&&clip&&!paused&&!waiting&&clip===away.clip&&time===away.time&&Date.now()-away.at>2000)
   setPaused(true,'Background playback was interrupted. Press play to resume.');
  else update();
  away=null;
 },events);
 window.addEventListener('pagehide',()=>setPaused(true,'Reading paused when the page closed.'),events);
 navigator.mediaDevices?.addEventListener?.('devicechange',()=>setPaused(true,'Paused because the audio output changed.'),events);
 return produce(run);
 async function produce(current){
  const {signal}=current;
  let result;
  try{
   result=await api.read({viewer,version:viewer.version,start,signal,player,voice,book,timeline,
    onNetwork:value=>{if(!signal.aborted){offline=value;update();}},
    onPreparing:({page})=>{if(!signal.aborted&&!player.state().clip)note.textContent='Preparing '+page;}});
  }catch{result={status:'failed'};}
  if(signal.aborted)return;
  if(result.status==='done'){
   if(result.missed&&!message)message='Some passages could not be read.';
   finished=true;player.complete();
  }else if(preparing?.back&&start===preparing&&['empty','failed','speech_failed'].includes(result.status)){
   const back=preparing.back;
   preparing=null;
   restart(back,player.state().paused);
  }else{
   release();
   note.textContent=result.status==='conversation_active'?'Reading stopped. Finish Converse on the computer first.':
    result.status==='changed'?'Document changed. Reopen to read.':
    result.status==='empty'?'No readable text or voice for this language.':'Reading stopped. Check the connection and the computer’s voice setup.';
   bar.replaceChildren(note,exit);
  }
 }
}
