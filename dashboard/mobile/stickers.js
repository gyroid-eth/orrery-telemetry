/* The deck follows the existing Reader and peer snapshots. No independent clock. */
(()=>{
'use strict';
if(location.pathname!=='/')return;
const make=(tag,cls,text)=>{const e=document.createElement(tag);e.className=cls;if(text!=null)e.textContent=text;return e;};
const icons={note:'M4 4h16v11l-5 5H4zM15 20v-5h5M8 9h8M8 13h3',down:'M5 9l7 7 7-7',
 close:'M6 6l12 12M6 18L18 6',send:'M12 20V4M5 11l7-7 7 7',back:'M15 5l-7 7 7 7',
 next:'M9 5l7 7-7 7',file:'M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6',reader:'M3 5h7l2 2 2-2h7v14h-7l-2 2-2-2H3zM12 7v14',list:'M4 6h16M4 12h16M4 18h16'};
function button(icon,label,fn){
 const el=make('button','sticker-action');el.type='button';el.title=label;el.setAttribute('aria-label',label);
 const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
 svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');path.setAttribute('d',icons[icon]);
 svg.append(path);el.append(svg);el.onclick=fn;return el;
}
const pill=make('div','sticker-pill'),deck=make('dialog','sticker-deck'),reader=document.getElementById('terminal-sheet');
deck.setAttribute('aria-label','Stickers');pill.hidden=true;document.body.append(pill,deck);
const sources=new Map(),drafts=new Map(),operations=new Map(),files=new Map();
let fresh=null,selected=null,listing=false,busy=false,previous='',loading=false,notice='';
const syncReady=()=>document.documentElement?.dataset?.demoSync==='ready';
const masked=()=>document.documentElement?.dataset?.demo==='on';
const maskReady=()=>Boolean(window.OrreryDemo?.on&&typeof window.OrreryDemo.maskContent==='function');
const canPartialMask=()=>syncReady()&&masked()&&maskReady();
const demoBlocked=()=>!syncReady()||(masked()&&!maskReady());
const demoKey=()=>`${syncReady()}:${masked()}:${maskReady()}`;
let demoState=demoKey();
function applyMask(el){
 const demo=window.OrreryDemo;
 if(demo?.on&&typeof demo.maskContent==='function'&&el)demo.maskContent(el);
}
const total=()=>Array.from(sources.values()).reduce((n,s)=>n+s.count,0);
const stale=()=>Array.from(sources.values()).some(s=>s.stale&&s.count);
const title=()=>String(total())+(stale()?' · Stale':'');
function mount(){
 const host=reader.open?reader:document.body;
 if(pill.parentNode!==host)host.append(pill);
 if(!reader.open&&previous){previous='';badge();}
}
new MutationObserver(mount).observe(reader,{attributes:true,attributeFilter:['open'],childList:true});
function source(name){
 if(!sources.has(name))sources.set(name,{name,count:0,rev:-1,rows:[],prefix:name?'/view/peer-relay/'+encodeURIComponent(name):''});
 return sources.get(name);
}
function forget(s){
 s.offline=true;sources.delete(s.name);
 if(fresh?.source===s)fresh=null;
 const prefix=JSON.stringify([s.name,s.origin_instance])+':';
 for(const map of [drafts,operations])for(const id of map.keys())if(id.startsWith(prefix))map.delete(id);
 for(const [id,file] of files)if(file.source===s)closeFile(id);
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
function badge(){
 mount();pill.hidden=deck.open||(!total()&&!previous);
 const back=button('back','Previous Reader',()=>{const name=previous;previous='';visit(name);});
 const launch=button('note','Open stickers',()=>open());
 if(fresh)launch.append(make('span','sticker-summary',!fresh.name||demoBlocked()?'••••':fresh.question));
 launch.append(make('b','sticker-count',title()));
 pill.replaceChildren();
 if(previous)pill.append(back);
 if(total())pill.append(launch);
 if(fresh)pill.append(button('down','Collapse',()=>{fresh=null;badge();}));
 applyMask(pill);
 const count=deck.querySelector('.sticker-count');if(count)count.textContent=title();
 const more=deck.querySelector('.sticker-new');if(more)more.hidden=!fresh;
}
function visit(name){
 const terminal=window.OrreryMobileTerminal;
 if(!name||!terminal?.available()||!terminal.canLeave()||busy)return;
 if(deck.open&&terminal.current()!==name)previous=terminal.current()||'';
 deck.close();terminal.open(name,window.OrreryMobileIdentity?.forName(name));badge();
}
function valid(row){return row&&/^[a-f0-9]{32}$/.test(row.key)&&Number.isSafeInteger(row.revision)
 &&(row.created==null||Number.isSafeInteger(row.created))&&typeof row.name==='string'&&/^[A-Za-z0-9_-]{0,32}$/.test(row.name)
 &&typeof row.question==='string'&&row.question.length<=240&&(!row.detail||typeof row.detail==='string'&&row.detail.length<=480);}
async function read(s,more=false){
 if(s.offline)return;
 if(s.pending)return s.pending;
 const before=more?s.before:null;
 s.pending=(async()=>{
  try{
   const headers=canPartialMask()?{'X-ORRERY-Mobile-Demo-Mask':'1'}:undefined;
   const response=await fetch(s.prefix+'/view/stickers'+(before?'?before='+before:''),
    {cache:'no-store',...(headers?{headers}:{}),signal:AbortSignal.timeout(12000)});
   if(!response.ok)throw Error();
   const page=await response.json();
   if(!Array.isArray(page.items)||page.items.length>50||!page.items.every(valid)||!Number.isSafeInteger(page.count)
      ||!Number.isSafeInteger(page.revision)||page.before!=null&&!Number.isSafeInteger(page.before))throw Error();
   if(s.offline||sources.get(s.name)!==s)return;
   if(page.count||page.origin_instance){
    if(!/^[a-f0-9]{32}$/.test(page.origin_instance)||page.items.some(r=>r.origin_instance!==page.origin_instance))throw Error();
    if(s.origin_instance&&s.origin_instance!==page.origin_instance)throw Error();
    s.origin_instance=page.origin_instance;
   }
   if(page.revision<s.rev){s.stale=true;return;}
   const incoming=page.items.map(r=>bind(s,r));
   s.rows=more?s.rows.concat(incoming):incoming;s.rev=page.revision;s.count=page.count;
   for(const [id,file] of files)if(file.source===s&&!s.rows.some(r=>r.uid===id))closeFile(id);
   if(fresh?.source===s&&!s.rows.some(r=>r.uid===fresh.uid))fresh=null;
   s.before=page.before;s.writable=page.writable===true;s.demo=Boolean(headers);s.stale=false;
  }catch{s.stale=true;}
 })().finally(()=>{s.pending=null;});
 return s.pending;
}
function observe(stats,name=''){
 let s=source(name);
 if(!stats||!Number.isSafeInteger(stats.revision)||!Number.isSafeInteger(stats.count)){
  if(!s.stale){s.stale=true;badge();if(deck.open&&s.count)render();}
  return;
 }
 if(stats.origin_instance&&/^[a-f0-9]{32}$/.test(stats.origin_instance)){
  if(s.origin_instance&&s.origin_instance!==stats.origin_instance){
   forget(s);s=source(name);if(deck.open)render();
  }
  s.origin_instance=stats.origin_instance;
 }
 if(stats.revision<s.rev)return;
 const changed=stats.revision>s.rev,arrival=s.rev>=0&&changed&&stats.count>0;
 if(!changed&&s.count===stats.count&&!s.stale)return;
 const prior=s.rev,wasStale=s.stale;
 s.rev=stats.revision;s.count=stats.count;s.stale=wasStale&&s.rows.length>0;
 if(!s.count){s.rows=[];s.before=null;if(fresh?.source===s)fresh=null;}
 const latest=stats.items?.[0];
 if(fresh?.source===s&&changed)fresh=null;
 if(arrival&&valid(latest)&&latest.revision>prior)fresh=bind(s,latest);
 badge();
 if((deck.open||arrival)&&!loading&&!busy)read(s).then(()=>{
  if(sources.get(name)!==s)return;
  if(arrival&&s.rows[0]?.revision>prior)fresh=s.rows[0];
  badge();
  if(deck.open&&!busy&&(wasStale||listing||!selected||!rows().some(r=>r.uid===selected)||s.stale))render();
 });
}
function peers(machines){
 const active=new Set(['']);let removed=false;
 for(const m of machines){
  if(!/^[a-z0-9][a-z0-9._-]{0,63}$/i.test(m.name)||m.name.includes('..'))continue;
  active.add(m.name);const s=source(m.name);s.offline=!m.online;
  observe(m.online?m.stats:null,m.name);
 }
 for(const [name,s] of sources)if(!active.has(name)){forget(s);removed=true;}
 badge();if(removed&&deck.open)render();
}
async function open(){
 if(loading||busy)return;
 selected=fresh?.uid;fresh=null;listing=false;notice='';loading=true;
 if(!deck.open)deck.showModal();
 badge();render();source('');
 await Promise.all(Array.from(sources.values(),s=>read(s)));
 loading=false;render();badge();
}
async function act(r,action){
 if(busy||r.source.stale||r.source.offline||!r.source.writable||sources.get(r.source.name)!==r.source)return;
 const text=drafts.get(r.uid)||'';
 if(action==='reply'&&!text.trim())return;
 const id=r.uid+action;
 if(!operations.has(id))operations.set(id,crypto.randomUUID());
 const payload={key:r.key,origin_instance:r.source.origin_instance,revision:r.revision,operation_id:operations.get(id)};
 if(action==='reply')payload.text=text;
 busy=true;notice='';render();
 try{
  const result=await fetch(r.source.prefix+'/view/stickers/'+action,{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify(payload),signal:AbortSignal.timeout(18000)});
  const receipt=await result.json();
  if(sources.get(r.source.name)!==r.source)throw Error();
  if(result.status!==receipt.status||![200,409].includes(result.status))throw Error();
  notice=result.ok?(action==='reply'?'Reply sent':'Dismissed'):'Updated elsewhere';
  drafts.delete(r.uid);operations.delete(id);closeFile(r.uid);selected=null;
  const s=r.source;s.rows=s.rows.filter(x=>x.uid!==r.uid);
  if(result.ok)s.count=Math.max(0,s.count-1);
  await read(s);
 }catch{notice='Unconfirmed · Retry';}
 busy=false;badge();render();
 if(!total()&&deck.open)deck.close();
}
function stickerCreatedLabel(seconds) {
  if (!Number.isSafeInteger(seconds) || seconds <= 0 || seconds > 253402300799) return '';
  return new Intl.DateTimeFormat('ja-JP', {
    timeZone: 'Asia/Tokyo', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).format(seconds * 1000);
}
/* The sticker's one file, read above the same reply field. The node outlives a redraw. */
async function load(r,view,signal){
 const {label,ref}=r.file,tools=window.OrreryMobileConversation;
 let value;
 try{
  if(!ref)throw Error();
  const response=await fetch(r.source.prefix+'/view/conversation/preview?name='+encodeURIComponent(r.name)+'&ref='+ref,
   {cache:'no-store',referrerPolicy:'no-referrer',signal:AbortSignal.timeout(18000)});
  value=await response.json();
 }catch{value={};}
 if(signal.aborted)return;
 const png=value.ok&&tools.pngSource(value);
 if(png){
  const image=make('img','conversation-preview-image');image.alt=label;image.src=png;view.replaceChildren(image);
  tools.zoomImage(image,signal,document.body);
 }else if(value.ok&&value.kind==='text'){
  const markdown=/\.(?:md|markdown)$/i.test(label);
  const text=make(markdown?'div':'pre',markdown?'conversation-text conversation-preview-markdown':'conversation-preview-text');
  if(markdown)window.OrreryConversationMarkdown.renderDocument(value.text,text,{codeControls:true});else text.textContent=value.text;
  view.replaceChildren(text);
  if(value.truncated)view.prepend(make('p','sticker-notice','Showing the start of the file.'));
 }else view.replaceChildren(make('p','sticker-notice',value.error==='preview_expired'?'No longer available. Reopen the stickers.':tools.previewError(value.error)));
}
function closeFile(uid){files.get(uid)?.reading.abort();files.delete(uid);}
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
 toggle.append(make('span','sticker-summary',r.file.label));box.append(toggle);
 if(view){box.classList.add('is-reading');box.append(view);}
}
function card(r,compact){
 const s=r.source,hide=!r.name||demoBlocked(),who=hide?'••••':r.name,question=hide?'••••':r.question;
 const box=make(compact?'button':'section','sticker-card');
 if(['gold','blue','coral','mint'].includes(r.color))box.dataset.color=r.color;
 const line=make('div','sticker-line'),label=make('div','sticker-grow');
 if(!hide){
  const target=r.name+(s.name?'@'+s.name:'');
  const img=make('img','sticker-face');img.alt='';img.src=window.AGENTSTACK_DEMO?.portraitURL?.(target)||'';
  window.AGENTSTACK_DEMO?.attachPortraitFallback?.(img,target,()=>img.remove());
  line.append(img);
 }
 label.append(make('b','',who),make('small','',hide?'':(' · '+(s.name||'Local'))));
 if(s.stale)label.append(make('small','',' · Stale'));
 const stamp=stickerCreatedLabel(r.created);
 if(stamp)label.append(make('time','sticker-created',stamp));
 line.append(label);box.append(line);
 if(compact){
  label.append(make('span','sticker-summary',question));
  box.onclick=()=>{listing=false;selected=r.uid;render();};return box;
 }
 if(!hide&&!s.stale&&window.OrreryMobileTerminal?.available())line.append(button('reader','Open sender Reader',()=>visit(r.name+(s.name?'@'+s.name:''))));
 const locked=busy||s.stale||s.offline||!s.writable;
 const dismiss=button('close','Dismiss without replying',()=>act(r,'dismiss'));dismiss.disabled=locked;line.append(dismiss);
 box.append(make('h3','',question));
 if(r.detail)box.append(make('p','',hide?'••••':r.detail));
 if(r.file&&!hide&&!masked())attachment(r,box);
 const field=make('div','sticker-field'),input=make('input','');
 input.type=hide?'password':'text';input.placeholder=locked&&!busy?'Read only':'Reply…';input.disabled=locked;
 input.setAttribute('aria-label','Reply');input.autocomplete='off';input.maxLength=2000;input.value=drafts.get(r.uid)||'';
 let composing=false;
 const send=button('send','Send reply',()=>{if(!composing)act(r,'reply');});
 function sync(){send.disabled=locked||composing||!input.value.trim();}
 input.oncompositionstart=()=>{composing=true;sync();};input.oncompositionend=()=>{composing=false;sync();};
 input.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing)e.preventDefault();};
 input.oninput=()=>{drafts.set(r.uid,input.value);operations.delete(r.uid+'reply');sync();};
 sync();field.append(input,send);box.append(field);return box;
}
function render(){
 if(!deck.open)return;
 const line=make('div','sticker-line'),next=button('note','New sticker',open);next.classList.add('sticker-new');next.hidden=!fresh;
 line.append(make('strong','','Stickers'),make('b','sticker-count',title()),make('span','sticker-grow'),next,
  button('down','Back to Reader',()=>deck.close()));
 const reading=deck.querySelector('.sticker-file'),top=reading?.scrollTop;
 deck.replaceChildren(line);
 const all=rows();
 if(notice||loading||!all.length)deck.append(make('p','sticker-notice',loading?'Loading…':notice||(stale()?'Offline':'No stickers')));
 if(loading||!all.length)return;
 const pos=Math.max(0,all.findIndex(r=>r.uid===selected));selected=all[pos].uid;
 const rail=make('div','sticker-line sticker-rail');
 const step=delta=>{selected=all[(pos+delta+all.length)%all.length].uid;notice='';render();};
 if(listing){
  for(const row of all)deck.append(card(row,true));
  if(Array.from(sources.values()).some(s=>s.before)){
   const more=button('down','Load more',async()=>{more.disabled=true;await Promise.all(Array.from(sources.values(),s=>s.before&&read(s,true)));render();});
   more.append('More');rail.append(more);
  }
 }else{
  deck.append(card(all[pos],false));
  rail.append(button('back','Previous',()=>step(-1)),make('small','',(pos+1)+' / '+all.length),
   button('next','Next',()=>step(1)),button('list','All stickers',()=>{listing=true;notice='';render();}));
 }
 deck.append(rail);fit();
 if(reading?.isConnected)reading.scrollTop=top;
 applyMask(deck);
}
/* A keyboard covers the fixed deck without resizing it. While reading, stay in what is left. */
function fit(){
 const v=window.visualViewport;
 if(!v)return;
 const reading=deck.querySelector('.sticker-file')&&v.scale===1,covered=reading?Math.max(0,innerHeight-v.height-v.offsetTop):0;
 deck.style.bottom=covered?covered+'px':'';
 deck.style.height=covered||reading&&v.offsetTop?v.height*.94+'px':'';
}
window.visualViewport?.addEventListener('resize',fit);window.visualViewport?.addEventListener('scroll',fit);
deck.addEventListener('close',()=>{deck.replaceChildren();badge();});
new MutationObserver(()=>{
 const next=demoKey();
 if(next===demoState)return;
 demoState=next;
 if(masked()||!syncReady())for(const id of files.keys())closeFile(id);
 badge();render();
 if(!demoBlocked()){
  const hasMasked=s=>s.demo&&!masked()||s.rows.some(r=>!r.name)||(fresh?.source===s&&!fresh.name);
  const targets=Array.from(sources.values()).filter(s=>s.pending||hasMasked(s));
  if(targets.length)Promise.all(targets.map(async s=>{
   if(s.pending)await s.pending;
   if(sources.get(s.name)===s&&!demoBlocked()&&hasMasked(s))await read(s);
   if(sources.get(s.name)===s&&fresh?.source===s&&s.rows[0]&&s.rows[0].revision>=fresh.revision)fresh=s.rows[0];
  })).then(()=>{badge();render();});
 }
}).observe(document.documentElement,{attributes:true,attributeFilter:['data-demo','data-demo-sync']});
function fromPush(){
 if(location.hash==='#stickers'){history.replaceState(history.state,'',location.pathname);open();}
}
window.addEventListener('hashchange',fromPush);
window.OrreryStickers={observe,peers};
fromPush();
})();
