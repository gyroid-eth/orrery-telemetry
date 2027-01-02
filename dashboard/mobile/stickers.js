/* The deck follows Reader and peer snapshots, retrying failed reads while open.
   Demo hides words over the whole page (demo_mode.js), so nothing here depends on it. */
(()=>{
'use strict';
if(location.pathname!=='/')return;
const make=(tag,cls,text)=>{const e=document.createElement(tag);e.className=cls;if(text!=null)e.textContent=text;return e;};
const icons={mic:'M9 6a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 11a7 7 0 0 0 14 0M12 18v4',expand:'M4 10V4h6M14 4h6v6M20 14v6h-6M10 20H4v-6',note:'M4 4h16v11l-5 5H4zM15 20v-5h5M8 9h8M8 13h3',down:'M5 9l7 7 7-7',
 close:'M6 6l12 12M6 18L18 6',send:'M12 20V4M5 11l7-7 7 7',back:'M15 5l-7 7 7 7',
 check:'M5 12.5l4.5 4.5L19 7.5',next:'M9 5l7 7-7 7',file:'M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6',copy:'M9 9h11v11H9zM5 15H4V4h11v1',reader:'M3 5h7l2 2 2-2h7v14h-7l-2 2-2-2H3zM12 7v14',list:'M4 6h16M4 12h16M4 18h16',clip:'M9 13.8l6.3-6.3a2.1 2.1 0 0 1 3 3l-8 8a4 4 0 1 1-5.7-5.7l8.2-8.2a2.8 2.8 0 0 1 4 0'};
function drawn(icon){
 const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
 svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');path.setAttribute('d',icons[icon]);
 svg.append(path);return svg;
}
function button(icon,label,fn){
 const el=make('button','sticker-action');el.type='button';el.title=label;el.setAttribute('aria-label',label);
 el.append(drawn(icon));el.onclick=fn;return el;
}
/* A detail that ends with "Pick one: A | B" or "Pick any: A | B" offers 2 to 6 answers. Anything else stays text.
   No space is needed after a sentence, but "Toothpick one:" and a quoted form stay text.
   The cockpit's Windows and Mac stickers read it the same way: tests/fixtures/sticker_choices.json. */
function choices(detail){
 const m=/^(.*[^A-Za-z0-9_*\/`"'“‘「『（(\[\-])?Pick (one|any)[:：]\s*(\S.*)$/i.exec(detail||''),list=m?m[3].split(/[|｜]/).map(x=>x.trim()):[];
 if(list.length<2||list.length>6||/…$/.test(detail)||list.includes('')||new Set(list).size<list.length)return null;
 return {many:m[2].toLowerCase()==='any',list,before:(m[1]||'').trim()};
}
const pill=make('div','sticker-pill'),deck=make('dialog','sticker-deck'),reader=document.getElementById('terminal-sheet');
deck.setAttribute('aria-label','Stickers');pill.hidden=true;document.body.append(pill,deck);
const sources=new Map(),drafts=new Map(),picked=new Map(),operations=new Map(),files=new Map(),results=new Map();
/* How a swipe feels, all in one place. Distances in px, speeds in px/ms, times in ms. */
const FEEL={
 start:10,edge:24,          // Movement before a finger swipes; screen edge left to the system's Back.
 far:.3,least:20,fling:.35, // Let go past this share of the width, or flick at least this far this fast.
 under:.94,tilt:.012,       // Size of the sticker beneath; degrees turned per px.
 stretch:48,                // The most the first or last sticker gives.
 settle:240,out:[130,260],  // Coming to rest; the leaving sticker's shortest and longest time.
 press:450,                 // OK and choices ignore a finger put down sooner after their sticker appears.
 tap:[500,60],              // Longest tap, and how long its click may take, just after a swipe.
 click:1000,                // A click this long after the last finger left is not that finger's.
 lip:10};                   // The bottom of the last choice belongs to the field below it.
const SETTLE='cubic-bezier(.2,.9,.3,1)';
let face=null,under=null,swipe=null,swiped=false,press=null,swept=-1e4,edge=null,shown={uid:null,at:0};
const sending=new Set();
let fresh=null,selected=null,listing=false,previous='',loading=false,notice='';
const total=()=>Array.from(sources.values()).reduce((n,s)=>n+s.count+s.rows.filter(r=>r.closed).length,0);
// Closed drafts stay reachable for copying, but aren't unanswered stickers.
const pendingCount=()=>Array.from(sources.values()).reduce((n,s)=>n+s.count,0);
const stale=()=>Array.from(sources.values()).some(s=>s.stale&&s.count);
const title=()=>String(pendingCount())+(stale()?' · Stale':'');
function mount(){
 const head=reader.open&&!pill.hidden?reader.querySelector('.conversation-preview-head'):null;
 if(head!==preview){
  if(preview)resized?.unobserve(preview);
  preview=head;
  spot=preview?previewSpot:readerSpot;
  if(preview)resized?.observe(preview);
 }
 const bar=reader.open?reader.querySelector('.reader-bar'):
  document.querySelector('.workspace-active:not(.workspace-picking)')&&document.querySelector('.workspace-toolbar:not([hidden])');
 const activity=!reader.open&&!bar&&document.querySelector('.activity-head');
 const tabs=document.querySelector('.tablet-layout #tablet-tabs');
 const dock=head||bar||tabs||(activity?.offsetWidth?activity:null);
 const host=head||(!spot&&!draftCard&&dock)||(reader.open?reader:document.body);
 if(pill.parentNode!==host){
  if(head)head.insertBefore(pill,head.querySelector('.conversation-preview-close'));
  else if(host===tabs)tabs.insertBefore(pill,tabs.lastElementChild);
  else if(host===bar)bar.insertBefore(pill,bar.querySelector('.workspace-add-agent,.reader-add,.reader-more')||bar.lastElementChild);
  else if(host===activity&&document.body.matches('.phone-layout'))host.prepend(pill);
  else host.append(pill);
  place();
 }
 if(!reader.open&&previous){previous='';badge();}
 watch();
}
new MutationObserver(mount).observe(reader,{attributes:true,attributeFilter:['open'],childList:true});
new MutationObserver(mount).observe(document.getElementById('mobile-main'),{attributes:true,attributeFilter:['class','data-mobile-view']});
new MutationObserver(mount).observe(document.body,{attributes:true,attributeFilter:['class']});
if(document.documentElement)new MutationObserver(mount).observe(document.documentElement,{attributes:true,attributeFilter:['class']});
window.addEventListener('resize',mount);
/* A dock can borrow space from the saved position without changing it. */
const SPOT='orrery.mobile.sticker-spot';
function savedSpot(key){
 try{
  const s=JSON.parse(localStorage.getItem(key));
  if(['left','right'].includes(s?.side)&&Number.isFinite(s.gap)&&Number.isFinite(s.top))return s;
 }catch{}
 return null;
}
let readerSpot=savedSpot(SPOT),previewSpot=savedSpot(SPOT+'.preview'),preview=null;
let spot=readerSpot,drag=null,dragged=false,composer=null,comment=null;
const clamp=(value,low,high)=>Math.max(low,Math.min(value,high));
function room(){
 const v=window.visualViewport,root=document.documentElement,css=getComputedStyle(pill);
 const inset=side=>parseFloat(css['scrollMargin'+side])||0;  // The safe areas, resolved by CSS.
 const above=v?.scale===1?v.offsetTop:0,height=v?.scale===1?v.height:root.clientHeight;
 const left=inset('Left'),top=above+inset('Top');
 return {left,top,right:Math.max(left,root.clientWidth-inset('Right')-pill.offsetWidth),
  bottom:Math.max(top,above+height-inset('Bottom')-pill.offsetHeight)};
}
// Keep the usual badge in the draft's left gutter. For a deliberate drop,
// observe only the saved rectangle. Scrolling needs no JS layout reads.
let draftCard=null,overlap=null;
function avoidDraft(card){
 if(card===draftCard)return;
 draftCard=card;
 pill.classList.toggle('beside-pins',!!card);
 mount();
 place();
}
function watchDrop(left,top,width,height){
 overlap?.disconnect();overlap=null;
 pill.classList.remove('clear-pins');
 if(!draftCard||!spot||drag||comment||!width)return;
 const margin=[-top,left+width-innerWidth,top+height-innerHeight,-left].map(n=>n+'px').join(' ');
 const hits=new Set();
 overlap=new IntersectionObserver((entries,observer)=>{
  if(observer!==overlap)return;
  for(const e of entries)if(e.isIntersecting)hits.add(e.target);else hits.delete(e.target);
  pill.classList.toggle('clear-pins',hits.size>0);
 },{rootMargin:margin});
 for(const el of draftCard.querySelectorAll('button,textarea'))overlap.observe(el);
}
function place(){
 pill.classList.toggle('auto-slot',!spot&&!preview&&!draftCard);
 if(pill.classList.contains('auto-slot')){
  pill.style.left=pill.style.right=pill.style.top=pill.style.bottom=pill.style.visibility='';
  pill.classList.remove('floating');
  return;
 }
 // Stay in the toolbar until the first drag. Keep the touch target mounted.
 pill.classList.toggle('floating',!!spot);
 if(preview&&!spot){
  overlap?.disconnect();overlap=null;pill.classList.remove('clear-pins');
  pill.style.left=pill.style.right=pill.style.top=pill.style.bottom=pill.style.visibility='';return;
 }
 if(!pill.offsetWidth){overlap?.disconnect();overlap=null;return;}
 const area=room(),s=pill.style;
 if(preview)area.top=Math.max(area.top,preview.getBoundingClientRect().bottom+6);
 // In ordinary conversation an intentional drop on the composer wins.
 const dock=(!spot||draftCard)&&composer?.isConnected?composer:null;
 const menu=dock?.querySelector('.terminal-send-menu:not([hidden])');
 const width=pill.offsetWidth;
 const left=spot?clamp(spot.side==='left'?spot.gap:document.documentElement.clientWidth-width-spot.gap,
  area.left,area.right):draftCard?area.left:pill.getBoundingClientRect().left;
 s.visibility=preview&&area.top>area.bottom?'hidden':'';
 let bottom=area.bottom;
 for(const el of [dock,menu,comment]){
  if(!el?.offsetWidth)continue;
  const rect=el.getBoundingClientRect();
  if(left>=rect.right||left+width<=rect.left)continue;
  // With a shallow keyboard viewport, give the comment controls priority.
  if(el===comment&&rect.top<area.top+pill.offsetHeight)s.visibility='hidden';
  const top=el===menu?Math.min(rect.top,dock.getBoundingClientRect().top-8-menu.offsetHeight):rect.top;
  bottom=Math.min(bottom,top-12-pill.offsetHeight);
 }
 bottom=Math.max(area.top,bottom);
 const top=spot?clamp(spot.top,area.top,bottom):bottom;
 watchDrop(left,top,width,pill.offsetHeight);
 if(spot){
  s.left=left+'px';s.top=top+'px';s.right=s.bottom='auto';
  return;
 }
 s.left=draftCard?left+'px':'';
 s.right=draftCard?'auto':'';s.top=s.bottom='';
 s.setProperty('--clear',innerHeight-bottom-pill.offsetHeight+'px');
}
const resized=window.ResizeObserver&&new ResizeObserver(place);
const menuObserver=window.MutationObserver&&new MutationObserver(place);
function avoidComment(pop){
 if(comment===pop)return;
 if(comment)resized?.unobserve(comment);
 comment=pop;
 if(comment)resized?.observe(comment);
 place();
}
function watch(){
 const next=reader.open?reader.querySelector('.reader-composer'):null;
 if(!resized||next===composer)return;
 resized.disconnect();menuObserver?.disconnect();composer=next;
 if(comment?.isConnected)resized.observe(comment);
 if(preview)resized.observe(preview);
 if(next){
  resized.observe(next);resized.observe(reader);
  menuObserver?.observe(next,{attributes:true,attributeFilter:['class']});
 }else place();
}
pill.addEventListener('pointerdown',event=>{
 if(!event.isPrimary||event.button)return;  // A second finger does not end the drag.
 dragged=false;drag=null;
 const box=pill.getBoundingClientRect();
 drag={id:event.pointerId,x:event.clientX-box.left,y:event.clientY-box.top,fromX:event.clientX,fromY:event.clientY,before:spot};
});
// A Reader redraw may move the pill in the page, so follow the finger from the window.
function drop(cancelled,event){
 if(dragged&&cancelled)spot=drag.before;
 else if(dragged){
  // Measure the current slot, including a Reader rebuilt during the gesture.
  const saved=spot;
  spot=null;mount();place();
  const box=pill.getBoundingClientRect();
  if(!event||event.clientX<box.left||event.clientX>=box.right||
     event.clientY<box.top||event.clientY>=box.bottom)spot=saved;
  if(preview)previewSpot=spot;else readerSpot=spot;
  const key=preview?SPOT+'.preview':SPOT;
  try{if(spot)localStorage.setItem(key,JSON.stringify(spot));else localStorage.removeItem(key);}catch{}
 }
 drag=null;
 if(dragged){mount();place();}
}
window.addEventListener('pointermove',event=>{
 if(event.pointerId!==drag?.id)return;
 if(!event.buttons)return drop(false,event);
 if(!dragged&&Math.hypot(event.clientX-drag.fromX,event.clientY-drag.fromY)<10)return;
 if(!dragged&&pill.classList.contains('auto-slot')){
  pill.classList.remove('auto-slot');
  (reader.open?reader:document.body).append(pill);
 }
 dragged=true;
 pill.classList.add('floating');
 const area=room(),left=clamp(event.clientX-drag.x,area.left,area.right),top=clamp(event.clientY-drag.y,area.top,area.bottom);
 const right=document.documentElement.clientWidth-pill.offsetWidth-left;
 // Hold the nearer side as the text grows and shrinks. A pill as wide as the screen keeps the right, as at first.
 spot=left+40<right?{side:'left',gap:left,top}:{side:'right',gap:right,top};
 place();
});
window.addEventListener('pointerup',event=>{if(event.pointerId===drag?.id)drop(false,event);});
window.addEventListener('pointercancel',event=>{if(event.pointerId===drag?.id)drop(true);});
// Otherwise Chrome takes the drag for a scroll and swallows a tap made just after it.
pill.addEventListener('touchmove',event=>{if(dragged&&event.cancelable)event.preventDefault();},{passive:false});
// A screen reader clicks without a finger. An earlier drag, swipe or slip must not hold that back.
const fingerless=event=>event.timeStamp-press?.up>FEEL.click;
// A mouse clicks after a drag. A keyboard clicks without a pointer (detail 0).
pill.addEventListener('click',event=>{
 if(fingerless(event))dragged=false;
 if(dragged&&event.detail){event.preventDefault();event.stopPropagation();}
},true);
function source(name){
 if(!sources.has(name))sources.set(name,{name,count:0,rev:-1,rows:[],prefix:name?'/view/peer-relay/'+encodeURIComponent(name):''});
 return sources.get(name);
}
function forget(s){
 sources.delete(s.name);
 if(fresh?.source===s)fresh=null;
 const prefix=JSON.stringify([s.name,s.origin_instance])+':';
 for(const map of [drafts,picked,operations,results])for(const id of map.keys())if(id.startsWith(prefix))map.delete(id);
 for(const [id,file] of files)if(file.source===s)closeFile(id);
 for(const id of parcels.keys())if(id.startsWith(prefix))unpack(id);
 if(selected?.startsWith(prefix))selected=null;
}
/* A relay from another release may send another shape. Drop the file, never the sticker. */
const validFile=f=>typeof f?.label==='string'&&f.label.length<=320&&(f.ref==null||/^[A-Za-z0-9_-]{32}$/.test(f.ref));
function bind(s,r){
 return {...r,file:validFile(r.file)?r.file:null,source:s,uid:JSON.stringify([s.name,s.origin_instance])+':'+r.key};
}
function rows(){
 const all=Array.from(sources.values()).flatMap(s=>s.rows);
 return Array.from(new Map(all.map(r=>[r.uid,r])).values()).sort((a,b)=>(b.created??0)-(a.created??0)||b.revision-a.revision);
}
let retryTimer,recording;
function stopReplyVoice(){
 if(recording)window.OrreryMobileTerminal.stopCommentDictation();
}
function replyMic(input){
 const terminal=window.OrreryMobileTerminal,warning=make('small','sticker-notice');
 warning.setAttribute('role','status');
 const active=()=>deck.open&&face?.contains(input)&&!document.hidden&&!input.disabled&&!input.readOnly;
 const mic=button('mic','Dictate reply',()=>{
  if(recording===mic){
   mic.disabled=true;mic.title=mic.ariaLabel='Transcribing…';
   return terminal.finishTaskDictation();
  }
  const write=text=>{
   if(!active())return false;
   const at=input.selectionStart,words=(at&&!/\s/.test(input.value[at-1])?' ':'')+text;
   if(input.value.length+words.length>input.maxLength){
    report('Too long · Shorten the text');return false;
   }
   input.setRangeText(words,at,at,'end');
   input.dispatchEvent(new Event('input',{bubbles:true}));return true;
  };
  const end=reason=>{
   if(recording!==mic)return;
   recording=null;mic.disabled=false;mic.ariaPressed='false';mic.title=mic.ariaLabel='Dictate reply';
   if(reason&&mic.isConnected)report(reason);
  };
  warning.remove();warning.textContent='';
  const report=msg=>{warning.textContent=msg;input.closest('.sticker-answer').before(warning);};
  recording=mic;mic.ariaPressed='true';mic.title=mic.ariaLabel='Finish dictation';
  if(!terminal?.startCommentDictation(write,end,()=>{},active))end('Voice input unavailable.');
 });
 mic.disabled=input.disabled;mic.ariaPressed='false';
 return mic;
}
function refreshDeck(){
 const r=rows().find(item=>item.uid===selected);
 if(!r||r.closed||face?.row?.uid!==r.uid||face.row.revision!==r.revision||
    !recording&&face.querySelector('.sticker-field input:focus:enabled')===null)return render();
 // Keep the keyboard, caret and composition on an unchanged question.
 face.querySelector('.sticker-stale').textContent=r.source.stale?' · Stale':'';
}
function retryStale(){
 if(!deck.open||document.hidden)return;
 for(const s of sources.values())if(s.stale&&!s.pending)read(s).then(()=>{
  badge();
  if(!s.stale&&deck.open)refreshDeck();
 });
}
window.addEventListener('online',retryStale);
document.addEventListener('visibilitychange',retryStale);
let taskVersion;
function badge(){
 const version=JSON.stringify([...sources.values()].map(s=>[s.name,s.rev,s.count,s.stale,s.rows[0]?.uid]));
 if(taskVersion!==version){
  taskVersion=version;
  window.dispatchEvent?.(new Event('orrery-sticker-count'));
 }
 if(deck.open&&!document.hidden&&!retryTimer&&Array.from(sources.values()).some(s=>s.stale))
  retryTimer=setTimeout(()=>{retryTimer=null;retryStale();},3000);
 pill.hidden=deck.open||(!total()&&!previous);mount();
 const back=button('back','Previous Reader',()=>{const name=previous;previous='';visit(name);});
 const launch=button('note','Open stickers',()=>open());
 const pending=pendingCount();
 const countLabel=make('b','sticker-count',pending>99?'99+':pending?String(pending):'↩');
 launch.setAttribute('aria-label',(pending?'Open stickers, '+pending:'Open unsent replies')+(stale()?' · Stale':''));
 launch.append(countLabel);
 if(fresh)launch.append(make('span','sticker-summary',fresh.question));
 if(stale())launch.append(make('span','sticker-stale','· Stale'));
 pill.classList.toggle('expanded',Boolean(fresh||previous));
 pill.replaceChildren();
 if(previous)pill.append(back);
 if(total())pill.append(launch);
 if(fresh)pill.append(button('down','Collapse',()=>{fresh=null;badge();}));
 const count=deck.querySelector('.sticker-count');if(count)count.textContent=title();
 const more=deck.querySelector('.sticker-new');if(more)more.hidden=!fresh;
 place();
}
function visit(name){
 const terminal=window.OrreryMobileTerminal;
 if(!name||!terminal?.available()||!terminal.canLeave())return;
 if(deck.open&&terminal.current()!==name)previous=terminal.current()||'';
 deck.close();terminal.open(name,window.OrreryMobileIdentity?.forName(name));badge();
}
function valid(row){return row&&/^[a-f0-9]{32}$/.test(row.key)&&Number.isSafeInteger(row.revision)
 &&(row.created==null||Number.isSafeInteger(row.created))&&typeof row.name==='string'&&/^[A-Za-z0-9_-]{0,32}$/.test(row.name)
 &&typeof row.question==='string'&&row.question.length<=240&&(!row.detail||typeof row.detail==='string'&&row.detail.length<=480);}
/* A written reply outlives its sticker, which its sender may close first. A row past the page read is only unlisted. */
function keep(s,listed,before){
 return listed.concat(s.rows.filter(old=>written(old.uid)&&!listed.some(r=>r.uid===old.uid))
  .map(r=>({...r,closed:r.closed||before==null||r.revision>=before})));
}
async function read(s,more=false){
 if(s.pending)return s.pending;
 const before=more?s.before:null;
 const pending=s.pending=Promise.resolve().then(async()=>{
  try{
   const response=await fetch(s.prefix+'/view/stickers'+(before?'?before='+before:''),
    {cache:'no-store',signal:AbortSignal.timeout(12000)});
   if(!response.ok)throw Error();
   const page=await response.json();
   if(!Array.isArray(page.items)||page.items.length>50||!page.items.every(valid)||!Number.isSafeInteger(page.count)
      ||!Number.isSafeInteger(page.revision)||page.before!=null&&!Number.isSafeInteger(page.before))throw Error();
   if(s.pending!==pending||sources.get(s.name)!==s)return;
   if(page.count||page.items.length||page.origin_instance||s.verify){
    if(!/^[a-f0-9]{32}$/.test(page.origin_instance)||page.items.some(r=>r.origin_instance!==page.origin_instance))throw Error();
    if(s.origin_instance&&s.origin_instance!==page.origin_instance)throw Error();
    s.origin_instance=page.origin_instance;
   }
   if(page.revision<s.rev){s.stale=true;return;}
   const incoming=page.items.map(r=>bind(s,r));
   s.rows=more?s.rows.concat(incoming):keep(s,incoming,page.before);s.rev=page.revision;s.count=page.count;
   for(const [id,file] of files)if(file.source===s&&!s.rows.some(r=>r.uid===id))closeFile(id);
   if(fresh?.source===s&&!s.rows.some(r=>r.uid===fresh.uid))fresh=null;
   s.before=page.before;s.writable=page.writable===true;s.stale=false;s.verify=false;
  }catch{if(s.pending===pending)s.stale=true;}
 }).finally(()=>{if(s.pending===pending)s.pending=null;});
 return s.pending;
}
function observe(stats,name=''){
 let s=source(name);
 if(!stats||!Number.isSafeInteger(stats.revision)||!Number.isSafeInteger(stats.count)){
  if(!s.stale){s.stale=true;badge();if(deck.open&&s.count)refreshDeck();}
  return;
 }
 if(stats.origin_instance&&/^[a-f0-9]{32}$/.test(stats.origin_instance)){
  if(s.origin_instance&&s.origin_instance!==stats.origin_instance){
   forget(s);s=source(name);if(deck.open)refreshDeck();
  }
  s.origin_instance=stats.origin_instance;
 }
 if(stats.revision<s.rev)return;
 const changed=stats.revision>s.rev,arrival=s.rev>=0&&changed&&stats.count>0;
 if(!changed&&s.count===stats.count&&!s.stale)return;
 const prior=s.rev,wasStale=s.stale;
 s.rev=stats.revision;s.count=stats.count;s.stale=wasStale&&s.rows.length>0;
 if(!s.count){s.rows=keep(s,[]);s.before=null;if(fresh?.source===s)fresh=null;}
 if(fresh?.source===s&&changed)fresh=null;
 badge();
 if((deck.open||arrival)&&!loading)read(s).then(()=>{
  if(sources.get(name)!==s)return;
  if(arrival&&s.rows[0]?.revision>prior)fresh=s.rows[0];
  badge();
  if(deck.open&&(wasStale||listing||!selected||!rows().some(r=>r.uid===selected&&!r.closed)||s.stale))refreshDeck();
 });
}
function disconnected(s){
 s.pending=null;s.verify=true; // Only a newer list can confirm the destination.
 for(const r of s.rows){
  const p=parcels.get(r.uid);
  p?.turn?.abort();p?.busy?.pause();
 }
}
async function confirmSource(s){
 if(s.verify||!s.writable)await read(s);
 if(s.verify||sources.get(s.name)!==s)throw Error('Offline · Retry');
 if(!s.writable)throw Error('Read only · Retry');
}
function peers(machines){
 const active=new Set(['']);let removed=false;
 for(const m of machines){
  if(!/^[a-z0-9][a-z0-9._-]{0,63}$/i.test(m.name)||m.name.includes('..'))continue;
  active.add(m.name);if(!m.online)disconnected(source(m.name));
  observe(m.online?m.stats:null,m.name);
 }
 for(const [name,s] of sources)if(!active.has(name)){
  if(s.rows.length){disconnected(s);observe(null,name);}
  else{forget(s);removed=true;}
 }
 badge();if(removed&&deck.open)refreshDeck();
}
async function open(uid,showList=false){
 selected=typeof uid==='string'?uid:fresh?.uid;fresh=null;listing=showList;notice='';loading=!rows().length;
 if(!deck.open)deck.showModal();
 badge();render();source('');
 await Promise.all(Array.from(sources.values(),async s=>{
  await read(s);
  if(s.rows.length)loading=false;
  badge();if(deck.open&&!loading)refreshDeck();
 }));
 if(loading){loading=false;render();badge();}
}
function remove(r){
 const all=rows(),at=all.findIndex(x=>x.uid===r.uid);
 drafts.delete(r.uid);picked.delete(r.uid);results.delete(r.uid);unpack(r.uid);operations.delete(r.uid+'reply');closeFile(r.uid);
 if(!selected||selected===r.uid)selected=(all[at+1]||all[at-1])?.uid;
 r.source.rows=r.source.rows.filter(x=>x.uid!==r.uid);
}
function discard(r){
 if(sending.has(r.uid))return;
 remove(r);notice='';badge();render();
 if(!total()&&deck.open)deck.close();
}
/* Files chosen for a reply. They are stored beside the sender first, and the reply then names them,
   so words and files travel as one message and a retry never stores them twice. */
const parcels=new Map();
const wire=(uid,words=drafts.get(uid))=>{  // Chosen words keep their own lines.
 const marks=(parcels.get(uid)?.items||[]).map(item=>item.marker).join(' ');
 return [words,marks].filter(Boolean).join(picked.get(uid)?.size?'\n\n':' ');
};
const written=uid=>Boolean(drafts.get(uid)?.trim()||parcels.get(uid)?.items.length||parcels.get(uid)?.busy);
function unpack(uid,only){
 const p=parcels.get(uid);if(!p)return;
 for(const item of p.items)if(item.url&&(!only||only===item))URL.revokeObjectURL(item.url);
 if(only){p.items=p.items.filter(item=>item!==only);return;}
 p.turn?.abort();p.busy?.cancel();parcels.delete(uid);
}
/* Without files this only asks whether the sender can take any. A choice made meanwhile goes ahead. */
document.addEventListener('visibilitychange',()=>{
 if(document.hidden){stopReplyVoice();for(const p of parcels.values())p.busy?.pause();}
 else files.get(selected)?.view.resumeBook?.();
});
async function pack(r,chosen,source){
 const p=parcels.get(r.uid);if(!p||p.busy)return;
 p.turn?.abort();p.open=!chosen;p.note='';
 const api=window.OrreryMobileTerminal;
 if(!chosen){
  const turn=p.turn=new AbortController();p.paint();
  try{await api.store(r.name,r.source.prefix,turn,[]);}
  catch(error){
   if(!turn.signal.aborted){p.note=error.message;p.open=false;p.paint();}
  }
  return;
 }
 if(p.items.length+chosen.length>8){p.note='Attach up to 8 items per reply.';p.paint();return;}
 const recipient={};
 const batch=p.busy=api.uploadBatch(chosen,async(file,controller)=>{
  await confirmSource(r.source);
  const current=r.source.rows.find(row=>row.uid===r.uid);
  if(controller.signal.aborted||parcels.get(r.uid)!==p||!current||current.closed||current.name!==r.name)throw Error('Recipient changed.');
  let item;
  await api.store(r.name,r.source.prefix,controller,[file],source,p.items.length,result=>{item=result;},recipient);
  if(!item||sources.get(r.source.name)!==r.source||parcels.get(r.uid)!==p)throw Error('Recipient changed.');
  return item;
 },item=>p.items.push(item),()=>{
  if(p.busy!==batch)return;
  if(!batch.jobs.length)p.busy=null;
  p.paint();
 });
 p.paint();batch.start();
}
function parcel(r,frozen,changed){
 if(!parcels.has(r.uid))parcels.set(r.uid,{items:[],open:false,busy:null,note:''});
 const p=parcels.get(r.uid),box=make('div','sticker-parcel');
 const add=button('clip','Attach',()=>{if(p.open){p.open=false;p.paint();}else pack(r);});
 p.paint=()=>{
  add.disabled=frozen||Boolean(p.busy)||p.items.length>=8;add.setAttribute('aria-expanded',String(p.open));
  box.replaceChildren();
  if(p.items.length||p.busy){
   const list=make('div','reader-images');list.setAttribute('aria-label','Attachments');box.append(list);
   for(const item of p.items){
    const line=make('div','reader-image'),mark=make(item.url?'img':'span',item.url?'reader-image-thumb':'reader-file-mark');
    if(item.url){mark.src=item.url;mark.alt='';}else mark.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-file"/></svg>';
    const label=make('span','reader-attachment-label',item.label),drop=button('close','Remove '+item.label,()=>{unpack(r.uid,item);p.paint();});
    label.title=item.label;drop.classList.add('reader-image-remove');drop.disabled=frozen;
    line.append(mark,label,drop);list.append(line);
   }
   p.busy?.rows(list);
   if(p.busy?.jobs.some(job=>job.error))box.append(make('p','sticker-notice','Retry or tap × on the failed item to reply without it.'));
  }
  if(p.open&&!frozen){
   const from=make('div','reader-attachment-sources');from.setAttribute('role','group');from.setAttribute('aria-label','Choose an attachment source');
   for(const [kind,title] of [['photo','Choose a photo'],['file','Choose a file']]){
    const label=make('label','icon-button'),input=make('input','');label.title=title;
    label.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-'+kind+'"/></svg>';
    input.type='file';input.multiple=true;input.setAttribute('aria-label',title);if(kind==='photo')input.accept='image/jpeg,image/png,image/webp';
    input.onchange=()=>{if(input.files.length)pack(r,Array.from(input.files),kind);};
    label.append(input);from.append(label);
   }
   box.append(from);
  }
  if(p.note)box.append(make('p','sticker-notice',p.note));
  changed();
 };
 return {p,add,box};
}
async function act(r,action,words){
 if(sending.has(r.uid)||sources.get(r.source.name)!==r.source)return;
 const text=wire(r.uid,words||undefined);
 if(parcels.get(r.uid)?.busy?.explain())return;
 if(text.length>2000){results.set(r.uid,'Too long · Shorten the text');render();return;}
 if(action==='reply'&&!text.trim())return;
 const id=r.uid+action;
 const retry=operations.has(id),draft=drafts.get(r.uid);
 if(words)drafts.set(r.uid,words);
 if(!retry)operations.set(id,crypto.randomUUID());
 const payload={key:r.key,origin_instance:r.source.origin_instance,revision:r.revision,operation_id:operations.get(id)};
 if(action==='reply')payload.text=text;
 let answered=false,posted=false;
 sending.add(r.uid);notice='';results.set(r.uid,'Sending…');render();
 try{
  // Recheck the destination before sending any words to a returning peer.
  await confirmSource(r.source);
  posted=true;
  const result=await fetch(r.source.prefix+'/view/stickers/'+action,{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify(payload),signal:AbortSignal.timeout(18000)});
  const receipt=await result.json();
  if(sources.get(r.source.name)!==r.source)throw Error();
  if(result.status!==receipt.status||![200,409].includes(result.status))throw Error();
  const s=r.source,unsent=!result.ok&&action==='reply';
  if(shown.uid===r.uid)notice=result.ok?(action==='reply'?'Reply sent':'Dismissed'):unsent?'':'Updated elsewhere';
  results.delete(r.uid);
  operations.delete(id);answered=result.ok&&action==='reply'&&shown.uid===r.uid;
  if(unsent)r.closed=true;
  else{
   remove(r);
   if(result.ok&&!r.closed)s.count=Math.max(0,s.count-1);
  }
  s.pending=null; // A pre-reply list must not bring the answered sticker back.
  if(unsent){await read(s);results.set(r.uid,'Not sent');}
  else read(s).then(()=>{badge();if(deck.open)refreshDeck();});
 }catch(error){
  if(!posted&&!retry&&sources.get(r.source.name)===r.source){
   operations.delete(id); // Keep the chosen words separate until a POST is attempted.
   if(words)drafts.set(r.uid,draft||'');
   if(!choices(r.detail)?.many)picked.delete(r.uid);
  }
  if(sources.get(r.source.name)===r.source)results.set(r.uid,posted||retry?'Unconfirmed · Retry':error.message);
 }
 sending.delete(r.uid);badge();
 if(!deck.open)return;
 if(answered&&shown.uid===r.uid&&total())swap(0);
 else{if(answered&&shown.uid===r.uid)await leave(face,0);refreshDeck();}
 if(!total()&&deck.open)deck.close();
}
function stickerCreatedLabel(seconds) {
  if (!Number.isSafeInteger(seconds) || seconds <= 0 || seconds > 253402300799) return '';
  return new Intl.DateTimeFormat('ja-JP', {
    month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).format(seconds * 1000);
}
/* The sticker's one file, read above the same reply field. The node outlives a redraw. */
async function load(r,view,signal){
 const {label,ref}=r.file,tools=window.OrreryMobileConversation;
 const read=async cancel=>{
  const response=await fetch(r.source.prefix+'/view/conversation/preview?name='+encodeURIComponent(r.name)+'&ref='+ref,
   {cache:'no-store',referrerPolicy:'no-referrer',signal:AbortSignal.any([cancel,AbortSignal.timeout(18000)])});
  return response.json();
 };
 let value;
 try{
  if(!ref)throw Error();
  const until=performance.now()+100000;
  value=await read(signal);
  while(value.error==='office_pending'&&!signal.aborted&&performance.now()<until){
   view.textContent=tools.previewError(value.error);
   await new Promise(resolve=>setTimeout(resolve,400));
   value=await read(signal);
  }
  if(value.error==='office_pending')value.error='office_timeout';
 }catch{value={};}
 if(signal.aborted)return;
 if(value.ok&&/^[a-f0-9]{32}$/.test(value.expand)){
  view.preview=value;
  const expand=view.previousElementSibling?.querySelector('.sticker-expand');
  if(expand)expand.hidden=false;
 }
 const unavailable=()=>view.replaceChildren(make('p','sticker-notice',tools.previewError('preview_unavailable')));
 if(value.ok&&value.kind==='workbook'){
  try{
   const book=await import('/view/conversation/workbook.js');
   if(signal.aborted)return;
   view.replaceChildren();
   const live=()=>view.isConnected&&!document.hidden;
   const workbook=book.mount({body:view,data:value,live,read:async cancel=>{
    const next=await read(cancel);
    if(live()&&!next.pending)view.resumeBook=null;
    return next;
   }});
   if(value.pending)view.resumeBook=workbook.look;
   signal.addEventListener('abort',workbook.stop,{once:true});
  }catch{unavailable();}
  return;
 }
 if(value.ok&&value.kind==='mesh'){
  const state=make('p','sticker-notice','Loading…');view.replaceChildren(state);
  const mesh=window.OrreryMobileVisual.mount({view,state,box:view,x:r.file,v:value,label,agent:r.name,
   current:()=>!signal.aborted,editable:false,pngBytes:tools.pngBytes});
  signal.addEventListener('abort',mesh.dispose,{once:true});
  return;
 }
 if(value.ok&&value.kind==='html'&&typeof value.text==='string'){
  try{
   const viewer=await import('/html_view.js');
   if(signal.aborted)return;
   const state=make('span','sticker-notice'),body=make('div','');
   body.style.height='100%';view.replaceChildren(state,body);
   const stop=viewer.mount({view:body,state,data:value,live:()=>!signal.aborted&&view.isConnected});
   signal.addEventListener('abort',stop,{once:true});
  }catch{unavailable();}
  return;
 }
 if(/\.(?:html?|docx|pptx|xlsx|stl|obj)$/i.test(label)&&
    (value.kind==='text'||['preview_type_denied','preview_not_text','preview_text_too_large'].includes(value.error)))
  return view.replaceChildren(make('p','sticker-notice','Open this file in the conversation view.'));
 const png=value.ok&&tools.pngSource(value);
 if(!png&&tools.pixelLimit?.(value))value.error='preview_pixel_limit';
 if(png){
  const image=make('img','conversation-preview-image');image.alt=label;image.src=png;view.replaceChildren(image);
  tools.zoomImage(image,signal,document.body);
 }else if(value.ok&&value.kind==='text'){
  const markdown=/\.(?:md|markdown)$/i.test(label);
  const text=make(markdown?'div':'pre',markdown?'conversation-text conversation-preview-markdown':'conversation-preview-text');
  if(markdown)window.OrreryConversationMarkdown.renderDocument(value.text,text,{obsidian:true,codeControls:true});else text.textContent=value.text;
  view.replaceChildren(text);
  if(value.truncated)view.prepend(make('p','sticker-notice','Showing the start of the file.'));
 }else if(value.ok&&['pdf','video'].includes(value.kind)){
  const native=tools.nativeDocumentMedia?.(value,label,undefined,{prefix:r.source.prefix,targetName:r.name,signal,host:document.body});
  if(native)view.replaceChildren(native);
  else view.replaceChildren(make('p','sticker-notice','Preview unavailable right now.'));
 }else view.replaceChildren(make('p','sticker-notice',value.error==='preview_expired'?'No longer available. Reopen the stickers.':tools.previewError(value.error)));
}
const resume=uid=>{const view=files.get(uid)?.view;if(view?.isConnected){view.scrollTop=view.readTo||0;view.resumeBook?.();}};
function closeFile(uid){
 const entry=files.get(uid);
 if(entry){
  entry.reading.abort();
  for(const media of entry.view.querySelectorAll('iframe,video')){
   media.removeAttribute('src');if(media.tagName==='VIDEO')media.load();
  }
  files.delete(uid);
 }
}
// Keep both the deck and the original Reader mounted, including unsent uploads.
function expandFile(r,view){
 const data=view.preview,workspace=window.OrreryMobileWorkspace;
 if(!data||!workspace?.bindSticker){
  view.append(make('p','sticker-notice','Reopen the file to expand it.'));return;
 }
 const sheet=make('dialog','sticker-preview'),frame=make('iframe','');
 const status=make('p','sticker-notice','Opening preview…');
 const bounds=view.getBoundingClientRect();
 const small={transform:'translate('+bounds.left+'px,'+bounds.top+'px) scale('+bounds.width/innerWidth+','+bounds.height/innerHeight+')'};
 const move=reverse=>!matchMedia('(prefers-reduced-motion: reduce)').matches&&
  sheet.animate([small,{transform:'none'}],{duration:220,easing:'ease-out',direction:reverse?'reverse':'normal'});
 let closing=false;
 const close=async()=>{
  const terminal=frame.contentWindow?.OrreryMobileTerminal;
  if(closing||terminal?.keepStickerDraft())return;
  closing=true;
  await move(true)?.finished;
  sheet.close();
 };
 const fail=()=>{status.textContent='Sticker or sender unavailable. Check for updates.';};
 const grant=async()=>{
  try{
   const response=await fetch(r.source.prefix+'/view/conversation/preview?name='+encodeURIComponent(r.name)+'&ref='+data.expand,
    {cache:'no-store',referrerPolicy:'no-referrer',signal:AbortSignal.timeout(10000)});
   const value=await response.json();
   if(value.ok&&value.document_path&&value.mail_agent_id&&value.mail_instance_id&&/^[a-f0-9]{32}$/.test(value.ref))return value;
  }catch{}
 };
 const exit=button('close','Close preview',close);
 sheet.setAttribute('aria-label','File preview');
 sheet.append(status,exit);document.body.append(sheet);
 sheet.oncancel=e=>{e.preventDefault();close();};
 const timer=setTimeout(fail,20000);
 sheet.onclose=()=>{clearTimeout(timer);sheet.remove();};
 sheet.showModal();fit();move(false);
 view.querySelector('video')?.pause();
 void grant().then(identity=>{
  if(!sheet.open||closing)return;
  if(!identity)return fail();
  const {mail_instance_id,mail_agent_id,document_path}=identity;
  const name=r.name+(r.source.name?'@'+r.source.name:'');
  const key='orrery.mobile.pins.v1:'+mail_instance_id.replaceAll('-','')+':'+mail_agent_id;
  workspace.bindSticker(frame,{name,identity,close,unavailable:fail,
   sticker:key,
   ready:(reader,agent,prefix)=>{
    if(agent!==r.name||prefix!==r.source.prefix)return fail();
    const sticker={key:r.key,revision:r.revision,instance:r.origin_instance,
     digest:identity.image_origin===r.image_origin?identity.image_origin:null};
    const file={...r.file,ref:identity.ref,expand:true,sticker,format:data.kind==='html'?'html':undefined};
    if(!reader.stickerPreview(file,{...data,document_path}))return fail();
    clearTimeout(timer);status.remove();exit.remove();frame.style.visibility='visible';
   }
  });
  frame.title='File preview';frame.src='/reader-pane';frame.allow='clipboard-write';
  sheet.append(frame);
 });
}
function attachment(r,box){
 let view=files.get(r.uid)?.view;
 const toggle=button(view?'down':'file',(view?'Close ':'Read ')+r.file.label,()=>{
  if(view)closeFile(r.uid);
  else{
   const reading=new AbortController();
   view=make('div','sticker-file');view.append(make('p','sticker-notice','Loading…'));
   files.set(r.uid,{view,reading,source:r.source});load(r,view,reading.signal);
  }
  render();
 });
 toggle.classList.add('sticker-file-toggle');toggle.setAttribute('aria-expanded',String(Boolean(view)));
 toggle.append(make('span','sticker-summary',r.file.label));
 if(!view){box.append(toggle);return;}
 const row=make('div','sticker-file-row'),expand=button('expand','Expand preview',()=>expandFile(r,view));
 expand.classList.add('sticker-expand');expand.hidden=!view.preview;
 row.append(toggle,expand);box.classList.add('is-reading');box.append(row,view);
}
function card(r,compact){
 const s=r.source;
 const box=make(compact?'button':'section','sticker-card');
 if(['gold','blue','coral','mint'].includes(r.color))box.dataset.color=r.color;
 const line=make('div','sticker-line'),label=make('div','sticker-grow');
 if(r.name){  // An earlier relay in Demo sends no name, only dots.
  const target=r.name+(s.name?'@'+s.name:'');
  const img=make('img','sticker-face');img.alt='';img.src=window.AGENTSTACK_DEMO?.portraitURL?.(target)||'';
  window.AGENTSTACK_DEMO?.attachPortraitFallback?.(img,target,()=>img.remove());
  line.append(img);
 }
 label.append(make('b','',r.name||'••••'),make('small','',' · '+(s.name||'Local')));
 label.append(make('small','sticker-stale',s.stale?' · Stale':''));
 const stamp=stickerCreatedLabel(r.created);
 if(stamp)label.append(make('time','sticker-created',stamp));
 line.append(label);box.append(line);
 if(compact){
  if(!r.closed&&results.has(r.uid))label.append(make('small','',' · '+results.get(r.uid).split(' · ')[0]));
  if(r.closed)label.append(make('small','',operations.has(r.uid+'reply')?' · Unconfirmed':' · Not sent'));
  label.append(make('span','sticker-summary',r.question));
  box.onclick=()=>{listing=false;selected=r.uid;render();};return box;
 }
 if(r.name&&!s.stale&&window.OrreryMobileTerminal?.available())line.append(button('reader','Open sender Reader',()=>visit(r.name+(s.name?'@'+s.name:''))));
 const locked=sending.has(r.uid);
 // Without a receipt the same operation can be sent again: the server tells whether it arrived.
 const closed=Boolean(r.closed),unsent=closed&&!operations.has(r.uid+'reply');
 const dismiss=closed?button('close','Discard reply',()=>discard(r)):button('close','Dismiss without replying',()=>act(r,'dismiss'));
 dismiss.disabled=locked;line.append(dismiss);
 box.append(make('h3','',r.question));
 const pick=closed?null:choices(r.detail),said=pick?pick.before:r.detail;
 if(said)box.append(make('p','',said));
 if(r.file)attachment(r,box);
 const field=make('div','sticker-field'),input=make(unsent?'output':'input','');  // An output shows every word.
 if(!unsent)input.type='text';  // Read only on an output.
 input.placeholder='Reply…';input.disabled=locked;input.readOnly=closed||operations.has(r.uid+'reply');
 input.setAttribute('aria-label','Reply');input.autocomplete='off';input.maxLength=2000-(pick?r.detail.length:0);
 // Chosen words go first, one to a line, then what was written. Once sent they are one reply, repeated as it is.
 const sent=operations.has(r.uid+'reply'),on=picked.get(r.uid)||new Set(),options=[],draft=drafts.get(r.uid)||'';
 input.value=unsent?draft:(pick&&sent&&on.size?draft.split('\n\n').slice(1).join('\n\n'):draft).replace(/\n+/g,' · ');
 let composing=false;
 const note=make('p','sticker-unsent',unsent?'Closed · Not sent':'Unconfirmed · Retry');if(closed)box.append(note);
 const {p,add,box:pocket}=parcel(r,locked||closed||!s.writable||operations.has(r.uid+'reply'),()=>sync());
 const ok=make('button','sticker-action sticker-ok','OK');ok.type='button';ok.title='Reply OK';ok.setAttribute('aria-label','Reply OK');
 // A finger must go down on this very button while it can be pressed, and stay there. A key must not act in mid-swipe.
  const meant=e=>{
   const at=(e.detail||press?.lent)&&press?press.on===e.currentTarget?press.at:0:swipe?.on?0:performance.now();
   if(e.detail)press=null;
   return at-shown.at>=FEEL.press;
 };
 ok.onclick=e=>{if(meant(e))act(r,'reply',written(r.uid)?'':'OK');};
 if(draft==='OK'&&sent)ok.classList.add('is-chosen');
 const send=unsent?button('copy','Copy reply',async()=>{
  try{await navigator.clipboard.writeText(wire(r.uid));note.textContent='Not sent · Copied';}catch{getSelection().selectAllChildren(input);}
 }):button('send','Send reply',()=>{if(!composing)act(r,'reply',on.size&&answered());});
 const answered=word=>sent?'':[pick.list.filter(x=>pick.many?on.has(x):x===word).join('\n'),input.value.trim()].filter(Boolean).join('\n\n');
 const count=make('b','sticker-picks'),also=make('p','sticker-also','Sends with your note');
 function sync(){
  send.disabled=!unsent&&locked||composing||!p.busy&&!input.value.trim()&&!on.size&&!p.items.length;
  send.classList.toggle('upload-held',!!p.busy);
  ok.disabled=locked||composing||Boolean(input.value)||written(r.uid);
  if(!pick)return;
  for(const [word,el] of options){
   el.disabled=locked||composing||sent||Boolean(p.busy);el.classList.toggle('is-chosen',on.has(word));
   if(pick.many)el.setAttribute('aria-checked',String(on.has(word)));
  }
  also.hidden=pick.many||sent||!input.value.trim()&&!p.items.length;
  count.textContent=pick.many&&on.size||'';count.hidden=!count.textContent;
  send.title=on.size&&pick.many?`Send ${on.size} choice${on.size>1?'s':''}`:'Send reply';send.setAttribute('aria-label',send.title);
 }
 function choose(word,e){
  const y=e.detail?e.clientY:press?.lent?press.y:0;  // A key and a screen reader mean the button itself.
  if(!meant(e))return;
  if(word===pick.list.at(-1)&&y>e.currentTarget.getBoundingClientRect().bottom-FEEL.lip)return input.focus();
  if(pick.many){if(!on.delete(word))on.add(word);picked.set(r.uid,on);return sync();}
  const words=answered(word);picked.set(r.uid,new Set([word]));act(r,'reply',words);
  if(!operations.has(r.uid+'reply')){picked.delete(r.uid);render();}  // Nothing was sent.
 }
 input.oncompositionstart=()=>{composing=true;sync();};input.oncompositionend=()=>{composing=false;sync();};
 input.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing)e.preventDefault();};
 input.oninput=()=>{drafts.set(r.uid,input.value);operations.delete(r.uid+'reply');sync();};
 p.paint();field.append(...(closed?[]:[add]),input,...(input.readOnly?[]:[replyMic(input)]),send);box.append(pocket);
 const answer=make('div','sticker-answer');
 if(pick){
  const list=make('div','sticker-choices');list.setAttribute('role','group');list.setAttribute('aria-label',pick.many?'Pick any':'Pick one');
  for(const word of pick.list){
   const el=make('button','sticker-choice'),mark=make('i','');el.type='button';if(pick.many)el.setAttribute('role','checkbox');
   mark.append(drawn(pick.many||sent&&on.has(word)?'check':'send'));el.append(make('span','',word),mark);
   el.onclick=e=>choose(word,e);options.push([word,el]);list.append(el);
  }
  list.classList.toggle('is-many',pick.many);list.classList.toggle('is-sent',sent);send.prepend(count);
  answer.classList.add('is-sheet');answer.append(list,also);sync();
 }else if(!closed&&!r.human_wait)answer.append(ok);  // OK would not allow what the agent waits for.
 answer.append(field);box.append(answer);return box;
}
function render(){
 if(!deck.open)return;
 stopReplyVoice();
 const line=make('div','sticker-line'),next=button('note','New sticker',open);next.classList.add('sticker-new');next.hidden=!fresh;
 line.append(make('strong','','Stickers'),make('b','sticker-count',title()),make('span','sticker-grow'),next,
  button('down','Back to Reader',()=>deck.close()));
 const leaving=deck.querySelectorAll('.is-leaving');
 const held=swipe?.on&&swipe,ready=under;edge?.cancel();edge=face=under=swipe=null;
 for(const view of deck.querySelectorAll('.sticker-file'))view.readTo=view.scrollTop;
 deck.replaceChildren(line);
 const all=rows(),pos=Math.max(0,all.findIndex(r=>r.uid===selected));
 const said=notice||!listing&&all[pos]&&!all[pos].closed&&results.get(all[pos].uid);  // A closed card says it itself.
 if(listing||loading||!all.length)shown={uid:null,at:0};
 if(said||loading||!all.length)deck.append(make('p','sticker-notice',loading?'Loading…':said||(stale()?'Offline':'No stickers')));
 if(loading||!all.length)return;
 selected=all[pos].uid;
 const rail=make('div','sticker-line sticker-rail');
 const step=delta=>{selected=all[(pos+delta+all.length)%all.length].uid;notice='';swap(-delta);};
 if(listing){
  for(const row of all)deck.append(card(row,true));
  if(Array.from(sources.values()).some(s=>s.before)){
   const more=button('down','Load more',async()=>{more.disabled=true;await Promise.all(Array.from(sources.values(),s=>s.before&&read(s,true)));render();});
   more.append('More');rail.append(more);
  }
 }else{
  if(ready?.row===all[pos]){  // Already drawn beneath the last one.
   face=ready;face.classList.remove('sticker-loose');face.removeAttribute('style');face.inert=false;
  }else{face=card(all[pos],false);face.row=all[pos];}
  deck.append(face);
  if(shown.uid!==selected)shown={uid:selected,at:performance.now()};
  rail.append(button('back','Previous',()=>step(-1)),make('small','',(pos+1)+' / '+all.length),
   button('next','Next',()=>step(1)),button('list','All stickers',()=>{listing=true;notice='';render();}));
 }
 deck.append(rail);fit();deck.append(...leaving);
 resume(selected);
 if(held&&face&&held.uid===selected){swipe=held;drawSwipe();}  // News must not take the sticker from the finger.
}
/* The next sticker is ready the moment the finger lifts. The old one only finishes leaving on top of it:
   sideways when swiped (way is -1 or 1), upwards when answered (0). Nothing here is laid out again while it moves. */
const still=()=>!deck.animate||matchMedia('(prefers-reduced-motion:reduce)').matches;
const spotOf=card=>({left:card.offsetLeft,width:card.offsetWidth,height:card.offsetHeight,
 bottom:deck.clientHeight-card.offsetTop-card.offsetHeight});
function pin(card,spot){
 card.classList.add('sticker-loose');card.inert=true;
 for(const side in spot)card.style[side]=spot[side]+'px';
 deck.append(card);return card;
}
function swap(way,x=0,speed=0){
 if(still()||!face){render();face?.animate?.([{opacity:.3},{opacity:1}],120);return;}
 const old=face,spot=spotOf(old),before=deck.offsetHeight-(parseFloat(deck.firstChild.style.marginTop)||0);
 spot.bottom+=deck.scrollTop;  // The new sticker starts from its top.
 const size=under?.style.scale||FEEL.under,timing={duration:FEEL.settle,easing:SETTLE};
 render();
 if(face){
  deck.scrollTop=0;face.animate([{scale:size},{scale:1}],timing);
  // Its height may differ. The top edge glides there and the buttons below stay put.
  const by=deck.offsetHeight-before,spare=Math.max(0,-by),head=deck.firstChild,cut=px=>({clipPath:`inset(${px}px 0 0 round 24px 24px 0 0)`});
  if(by){
   head.style.marginTop=spare+'px';head.animate([{transform:`translateY(${by}px)`},{transform:'none'}],timing);
   face.animate([{transform:`translateY(${by}px)`,clipPath:`inset(-30px -30px ${Math.max(-30,by)}px)`},{transform:'none',clipPath:'inset(-30px)'}],timing);
   edge=deck.animate([cut(Math.max(0,by)),cut(spare)],{...timing,fill:'forwards'});edge.onfinish=rest;
  }
 }
 leave(pin(old,spot),way,x,speed).then(()=>old.remove());
}
function rest(){edge?.cancel();edge=null;if(deck.firstChild)deck.firstChild.style.marginTop='';}
function leave(card,way,x=0,speed=0){
 if(still()||!card)return Promise.resolve();
 card.classList.add('is-leaving');card.inert=true;
 const far=parseFloat(card.style.width)+60,turned=px=>({translate:px+'px',rotate:px*FEEL.tilt+'deg'});
 // The curve starts 1.5 times as fast as its average, so this duration carries on at the finger's speed.
 const duration=way?clamp(1.5*(far-Math.abs(x))/Math.abs(speed||.01),...FEEL.out):FEEL.out[1];
 return card.animate(way?[turned(x),turned(way*far)]:[{translate:'0 0',opacity:1},{translate:'0 -60%',opacity:0}],
  {duration,easing:'cubic-bezier(.3,.45,.6,1)',fill:'forwards'}).finished.catch(()=>{});
}
function drawSwipe(){
 const s=swipe,all=rows(),next=all[all.findIndex(r=>r.uid===s.uid)+(s.dx<0?1:-1)];
 if(under?.row!==next){
  under?.remove();under=null;
  if(next){under=pin(card(next,false),spotOf(face));under.row=next;resume(next.uid);}
 }
 const way=Math.sign(s.dx),x=next?s.dx:way*FEEL.stretch*(1-Math.exp(-Math.abs(s.dx)/120));
 s.at=x;face.style.translate=x+'px';face.style.rotate=x*FEEL.tilt+'deg';
 if(under)under.style.scale=FEEL.under+(1-FEEL.under)*Math.min(1,Math.abs(x)/s.width);
}
window.addEventListener('pointerdown',event=>{
 const button=event.target.closest('button');
 press={on:button?.disabled?null:button,id:event.pointerId,x:event.clientX,y:event.clientY,at:event.timeStamp};
},true);
deck.addEventListener('pointerdown',event=>{
 if(swipe)return letGo(true);  // A second finger.
 swiped=false;
 if(!face||event.pointerType==='mouse'||!event.isPrimary||event.clientY<deck.getBoundingClientRect().top||event.target.closest('input,output,.sticker-file')
  ||event.clientX<FEEL.edge||event.clientX>innerWidth-FEEL.edge||window.visualViewport?.scale>1.01||!getSelection().isCollapsed)return;
 swipe={id:event.pointerId,x:event.clientX,y:event.clientY,uid:selected,trail:[[event.timeStamp,0]]};
},true);
// Chrome holds back the first moves of a touch, so the place it lifts from counts too.
const strayed=event=>{
 if(event.pointerId!==press?.id)return;
 if(Math.hypot(event.clientX-press.x,event.clientY-press.y)>=FEEL.start)press.on=null;
 if(event.type!=='pointermove')press.up=event.timeStamp;
};
for(const type of ['pointermove','pointerup','pointercancel'])window.addEventListener(type,strayed,true);
/* Chrome drops the click of a tap made within half a second after a swipe, so press the button for it.
   Keeping the swipe from Chrome (touchmove, preventDefault) would help too, but the sticker then trails the finger. */
window.addEventListener('pointerup',event=>{
 const p=press,on=p?.on;
 if(event.pointerType!=='touch'||!event.isPrimary||p?.id!==event.pointerId||!on||!deck.contains(on)||p.at-swept>FEEL.click||p.up-p.at>FEEL.tap[0])return;
 setTimeout(()=>{
  if(press!==p||p.clicked||!on.isConnected||on.disabled)return;
  p.clicked=p.lent=true;on.click();p.lent=false;
 },FEEL.tap[1]);
});
window.addEventListener('pointermove',event=>{
 const s=swipe;if(event.pointerId!==s?.id)return;
 const dx=event.clientX-s.x,dy=event.clientY-s.y;
 if(!s.on){
  if(Math.hypot(dx,dy)<FEEL.start)return;
  if(Math.abs(dx)<Math.abs(dy)*1.2||!getSelection().isCollapsed){swipe=null;return;}
  // Start from where the sticker is, also when it is caught on its way back.
  const from=parseFloat(getComputedStyle(face).translate)||0;
  rest();for(const a of face.getAnimations())a.cancel();
  s.on=swiped=true;s.x+=Math.sign(dx)*FEEL.start-from;s.trail[0][1]=from;s.width=face.offsetWidth;
 }
 s.dx=event.clientX-s.x;s.trail.push([event.timeStamp,s.dx]);
 while(s.trail.length>2&&event.timeStamp-s.trail[0][0]>80)s.trail.shift();  // A busy phone may report a whole flick as one move.
 drawSwipe();
});
function letGo(cancelled,now=0){
 const s=swipe;if(s?.on){swept=performance.now();drawSwipe();}  // The next one may have been answered elsewhere.
 swipe=null;
 if(!s?.on)return;
 const [t0,x0]=s.trail[0],[t1,x1]=s.trail.at(-1),way=Math.sign(s.dx),far=Math.abs(s.dx);
 const speed=t1>t0&&now-t1<60?(x1-x0)/(t1-t0):0,along=speed*way;
 if(!cancelled&&under&&(far>=FEEL.least&&along>=FEEL.fling||far>=s.width*FEEL.far&&along>-.1)){
  selected=under.row.uid;notice='';swap(way,s.at,speed);return;
 }
 const old=under;under=null;
 face.style.translate=face.style.rotate='';
 if(still()){old?.remove();return;}
 face.animate([{translate:s.at+'px',rotate:s.at*FEEL.tilt+'deg'},{translate:'0px',rotate:'0deg'}],{duration:FEEL.settle,easing:SETTLE})
  .finished.catch(()=>{}).then(()=>old?.remove());
}
window.addEventListener('pointerup',event=>{if(event.pointerId===swipe?.id)letGo(false,event.timeStamp);});
window.addEventListener('pointercancel',event=>{if(event.pointerId===swipe?.id)letGo(true);});
deck.addEventListener('click',event=>{
 if(fingerless(event)){press=null;swiped=false;}
 if(event.detail&&(swiped||press?.clicked)){event.preventDefault();event.stopPropagation();}
 else if(event.detail&&press)press.clicked=true;
},true);
/* A keyboard covers the fixed deck without resizing it. While reading, stay in what is left. */
function fit(){
 const v=window.visualViewport;
 if(!v)return;
 // Inside the expanded iframe visualViewport still includes the keyboard.
 const preview=document.querySelector('dialog.sticker-preview[open]');
 if(preview){
  preview.style.top=v.scale===1?v.offsetTop+'px':'';
  preview.style.height=v.scale===1?v.height+'px':'';
 }
 const reading=deck.querySelector('.sticker-file')&&v.scale===1,covered=reading?Math.max(0,innerHeight-v.height-v.offsetTop):0;
 deck.style.bottom=covered?covered+'px':'';
 deck.style.height=covered||reading&&v.offsetTop?v.height*.94+'px':'';
}
for(const type of ['resize','scroll'])window.visualViewport?.addEventListener(type,()=>{fit();requestAnimationFrame(place);});
deck.addEventListener('close',()=>{if(deck.open)return;stopReplyVoice();swipe=face=under=null;shown={uid:null,at:0};rest();deck.replaceChildren();badge();pill.querySelector('button')?.focus({preventScroll:true});});
function fromPush(){
 if(location.hash==='#stickers'){history.replaceState(history.state,'',location.pathname);open();}
}
window.addEventListener('hashchange',fromPush);
window.OrreryStickers={observe,peers,avoidComment,avoidDraft,mount,
 tasks(){
  const r=rows().find(r=>!r.closed&&!r.source.stale&&r.source.count);
  return {count:pendingCount(),stale:stale(),name:r?.name,machine:r?.source.name,
   question:r?.question,open:()=>open(r?.uid),list:()=>open(null,true)};
 }
};
window.OrreryStickers.previewing=()=>!!document.querySelector('dialog.sticker-preview[open]');
window.OrreryStickers.pending=()=>sending.size>0||[...drafts.values()].some(v=>v?.trim())||[...picked.values()].some(s=>s?.size)||[...parcels.values()].some(p=>p?.items?.length||p?.busy)||operations.size>0;
fromPush();
})();
