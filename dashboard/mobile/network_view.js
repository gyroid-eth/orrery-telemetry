/* Mobile viewport/selection adapter. Drawing, forces and tuning use PC core. */
(function(){
'use strict';
const core=window.OrreryNetworkCore;
// Both pickers use only fields already visible to the mobile client.
const folded=value=>String(value??'').trim().toLocaleLowerCase();
function describe(a){
 const local=a.isRemote?null:window.OrreryMobileProfile?.localMachine?.();
 const slug=a.machineSlug||a.machine_slug||local?.slug||'';
 const pc=slug==='local'?'':slug||a.machineName||a.machine_name||'';
 const name=a.displayName||a.baseName||a.name;
 const role=String(a.role||'').trim()||String(a.annot?.role||'').trim();
 const models=[a.model_display,a.model,a.model_id,a.model_raw].filter(Boolean);
 const company=[a.program,a.provider,a.harness,a.harness_kind,window.OrreryMobileProfile?.harness?.(a.harness||a.program)];
 const machine=[a.machineName,a.machine_name,local?.name,slug];
 const fields=[name,role,...models,...company,...machine].filter(Boolean);
 const terms=[a.name,a.baseName,a.qualified_name,pc&&name+'@'+pc,...fields,
  (a.isRemote?[name,role,a.model,a.program,a.provider,a.machineName,slug]:[name,role]).filter(Boolean).join(' ')].filter(Boolean).map(folded);
 return {name,role,pc,models,terms,label:[name,pc,role].filter(Boolean).join(' · ')};
}
function matches(a,term){return describe(a).terms.some(value=>value.includes(term));}
// Use the actual text width, keeping both ends of long names.
const fitNames=new ResizeObserver(entries=>{
 for(const {target} of entries){
  const text=target.getAttribute('aria-label');
  if(!target.clientWidth||!text)continue;
  const label=target.firstChild;
  label.data=text;
  if(target.scrollWidth<=target.clientWidth)continue;
  const parts=roleSegmenter?Array.from(roleSegmenter.segment(text),p=>p.segment):Array.from(text);
  let lo=1,hi=Math.ceil(parts.length/2);
  const shorten=n=>parts.slice(0,n).join('')+'…'+parts.slice(-n).join('');
  while(lo<hi){
   const n=Math.ceil((lo+hi)/2);label.data=shorten(n);
   if(target.scrollWidth>target.clientWidth)hi=n-1;else lo=n;
  }
  label.data=shorten(lo);
 }
});
function draw(row,a,term='',reason=''){
 const {name,role,pc,models,label}=describe(a);
 row.classList.add('person-row');
 const face=window.OrreryMobileProfile.face(a.name);
 const copy=document.createElement('span');copy.className='person-copy';
 const line=document.createElement('span');line.className='person-line';
 const title=document.createElement('strong');title.className='graph-status-name name';
 title.textContent=name;title.title=label;title.setAttribute('aria-label',name);line.append(title);fitNames.observe(title);
 const model=term&&models.find(value=>folded(value).includes(term));
 if(model){const hint=document.createElement('small');hint.textContent=model;line.append(hint);}
 if(pc){const tag=document.createElement('small');tag.className='person-pc';tag.textContent=pc;line.append(tag);}
 if(reason){const why=document.createElement('small');why.className='person-reason';why.textContent=reason;line.append(why);}
 copy.append(line);
 if(role){const sub=document.createElement('span');sub.className='person-role';sub.textContent=role;copy.append(sub);}
 row.append(face,copy);
}
// Keep navigation independent of the displayed label.
const targets=new WeakMap();
function identify(element,name,attribute){
 targets.set(element,name);
 if(attribute)element.dataset[attribute]=name;
}
function bindSearch(input,update){
 input.placeholder='Search by name, role, or model…';
 input.setAttribute('aria-label',input.placeholder);
 input.setAttribute('aria-description','Also searches provider and computer');
 let composing=false,committed;
 input.addEventListener('blur',()=>{composing=false;});
 input.addEventListener('compositionstart',()=>{composing=true;});
 input.addEventListener('compositionend',()=>{composing=false;committed=input.value;if(input.offsetWidth)update();queueMicrotask(()=>{committed=undefined;});});
 input.addEventListener('input',e=>{
  if(e.isComposing)composing=true;
  if(!composing&&committed!==input.value)update();
 });
 input.addEventListener('keydown',e=>{
  if((composing||e.isComposing||e.keyCode===229)&&['Escape','Enter','ArrowDown','ArrowUp','ArrowLeft','ArrowRight'].includes(e.key)){
   if(e.key==='Escape'&&navigator.userAgent.includes('Chrome/'))e.preventDefault();
   e.stopImmediatePropagation();
  }
 },true);
 return ()=>composing;
}
window.OrreryPeople={describe,matches,draw,bindSearch,fitNames,identify,target:element=>targets.get(element)};
const compare=(a,b)=>a<b?-1:a>b?1:0;
const edgeKey=({source,target,kind,source_agent_id,target_agent_id})=>
 JSON.stringify([source,target,kind,source_agent_id,target_agent_id]);
// Spawn rows carry no drawing weight. Compare only their topology so a new
// count, a reordered result row, or a refreshed connection timestamp keeps the
// existing SVG elements.
const spawnKey=({source,target,kind,source_agent_id,target_agent_id})=>
 JSON.stringify([source,target,kind||'',source_agent_id??null,target_agent_id??null]);
const ringAgentKey=agent=>agent.mail_agent_id?`${agent.mail_instance_id}:${agent.mail_agent_id}`:agent.name;
const NAME_WIDTH=154,NAME_HEIGHT=22;
// At 9px this leaves room for ten full-width characters and an ellipsis.
const ROLE_PILL_WIDTH=110,ROLE_PILL_PAD=5;
const roleSegmenter=typeof Intl.Segmenter==='function'?new Intl.Segmenter(undefined,{granularity:'grapheme'}):null;
function shortenRole(ctx,full){
 const fits=text=>ctx.measureText(text).width<=ROLE_PILL_WIDTH-2*ROLE_PILL_PAD;
 if(fits(full))return full;
 const letters=roleSegmenter?Array.from(roleSegmenter.segment(full),part=>part.segment):Array.from(full);
 let lo=0,hi=letters.length-1,shown='…';
 while(lo<=hi){
  const mid=Math.floor((lo+hi)/2);
  const candidate=letters.slice(0,mid).join('').trimEnd()+'…';
  if(fits(candidate)){shown=candidate;lo=mid+1;}
  else hi=mid-1;
 }
 return shown;
}
const DRAG_PARAMS=Object.freeze({
 DRAG_NAMES:{label:'Drag names',min:1,max:30,step:1},
 DRAG_ROLES:{label:'Drag roles',min:0,max:30,step:1}
});
const mobileDefaults=()=>{
 const out={...core.defaults,LWMUL:.6,DRAG_ROLES:30};
 for(const[k,p]of Object.entries(core.parameters)){
  if(typeof p.mobileDefault==='number'&&Number.isFinite(p.mobileDefault))out[k]=p.mobileDefault;
 }
 return out;
};
class NetworkView{
 static isPast(agent){
  return agent.retired===true||agent.running===false||['finished','gone','retired'].includes(agent.state);
 }
 constructor(onSelect,onMailPair,onOpen,onPeerUpdate){
  this.svg=document.getElementById('gsvg');this.net=document.getElementById('net');
  this.showPast=false;
  this.pastButton=document.getElementById('graph-past');
  if(this.pastButton)this.pastButton.onclick=()=>{
   if(!this.snapshot)return;
   this.net.querySelectorAll('.graph-status details[open]').forEach(menu=>{menu.open=false;});
   this.cancelPointers();this.userView=false;
   this.showPast=!this.showPast;
   this.update(this.snapshot);
  };
  this.map=new Map();this.elements={node:new Map(),edge:[],badge:[]};this.edges=[];this.spawn=[];
  this.params=mobileDefaults();this.mode='focus';this.depth=2;this.selected='';this.agents=[];
  try{
   const savedDepth=Number(localStorage.getItem('orrery.mobile.networkDepth'));
   if([1,2,3].includes(savedDepth))this.depth=savedDepth;
  }catch(_){}
  this.view={vx:0,vy:0,k:1};this.raf=0;this.hot=0;this.userView=false;this.onSelect=onSelect;this.onMailPair=onMailPair;this.pointerEnded=-Infinity;
  this.reduced=matchMedia('(prefers-reduced-motion:reduce)').matches;
  this.highlighted='';this.dragged='';this.draggedNodes=new Map();this.bgPointers=new Map();
  this.peerSnap=null;this.peerFetchedAt=0;this.peerPending=false;this.peerRefreshRequested=false;this.graphSpawn=[];
  this.onOpen=onOpen;this.onPeerUpdate=onPeerUpdate;
  // The SVG's box is stable while the graph animates. Reading it per frame
  // forces layout; invalidate only when it can actually change.
  this.rect=null;
  if(typeof ResizeObserver!=='undefined')new ResizeObserver(()=>{this.rect=null;}).observe(this.svg);
  this.nameLayer=core.svgEl('g',{'aria-hidden':'true','pointer-events':'none',class:'focus-name-badges'});
  this.focusNames=new Map();this.dragNeighborCount=0;this.dragActiveSet=null;
  this.rolePillText=new WeakMap();this.rolePillFrame=0;this.rolePillFonts=0;this.rolePillsFitted=false;
  const refitRoles=()=>{this.rolePillFonts++;this.scheduleRolePills();};
  document.fonts?.ready.then(refitRoles);
  document.fonts?.addEventListener('loadingdone',refitRoles);
  try{
   const saved=JSON.parse(localStorage.getItem('orrery.mobile.network')||'{}');
   for(const[k,p]of Object.entries(core.parameters))if(typeof saved[k]==='number'&&Number.isFinite(saved[k]))this.params[k]=Math.max(p.min,Math.min(p.max,saved[k]));
   for(const[k,p]of Object.entries(DRAG_PARAMS))if(typeof saved[k]==='number'&&Number.isFinite(saved[k]))this.params[k]=Math.max(p.min,Math.min(p.max,Math.round(saved[k])));
  }catch(_){}
  core.createDefs(this.svg);
  this.ios=window.CSS?.supports('-webkit-touch-callout','none');
  if(this.ios){
   const marker=this.svg.querySelector('#mk-c').cloneNode(true);
   marker.id='mk-c-soft';this.svg.querySelector('defs').appendChild(marker);
   this.net.classList.add('ios-graph');
  }
  this.initControls();this.initPointers();
  this.comets=new window.OrreryMobileComets.MailComets(this);
  window.addEventListener('toggle',e=>{
   if(!e.target.matches?.('#terminal-sheet,.sticker-deck'))return;
   this.covered=!!document.querySelector('#terminal-sheet[open],.sticker-deck[open]');
   if(this.covered){this.pause();this.cacheClouds();}
   else if(this.hot)this.run();
  },true);
 }
 measure(){
  let rect=this.rect;
  if(!rect){
   const r=this.svg.getBoundingClientRect();
   // The tablet canvas extends behind the header. Reserve that overlap
   // only for layout and fitting, never for drawing or pointer coordinates.
   const top=document.body.classList.contains('tablet-layout')
    ?Math.max(0,-parseFloat(getComputedStyle(this.net).marginTop)):0;
   rect={w:r.width,h:r.height,top};
   // A hidden panel measures 0×0. Remembering that would make the first
   // synchronous fit after it is shown use the 354×350 fallback.
   if(rect.w>0&&rect.h>0)this.rect=rect;
  }
  return rect;
 }
 dimensions(){const r=this.measure();return {w:r.w||354,h:r.h||350};}
 world(size=this.map.size){
  const scale=this.mode==='all'?1:Math.max(1,Math.sqrt(size/18));
  const baseW=this.mode==='all'?1050:600*scale;
  const baseH=this.mode==='all'?850:480*scale;
  const r=this.measure();
  if(r.w>0&&r.h>0){
   const ratio=Math.max(0.45,Math.min(2.2,(r.h-r.top)/r.w));
   // A desktop-sized simulation leaves small phone rosters far apart.
   // Grow the field with the roster rather than shrinking every portrait.
   const phone=document.body.classList.contains('phone-layout');
   const area=phone&&this.mode==='all'?Math.min(baseW*baseH,Math.max(18,size)*10000):baseW*baseH;
   return {w:Math.round(Math.sqrt(area/ratio)),h:Math.round(Math.sqrt(area*ratio))};
  }
  return {w:baseW,h:baseH};
 }
 pollPeerSnapshot(force=false){
  if(this.peerPending){
   // Reopening settings only needs another request if this one fails.
   if(force)this.peerRefreshRequested=true;
   return;
  }
  if((!force&&Date.now()-this.peerFetchedAt<5000)||typeof fetch!=='function')return;
  // A busy relay during remote restore can use the next ordinary poll now, once.
  if(!force&&this.restoreRetry==='advanced'){this.restoreRetry='spent';return;}
  this.peerPending=true;this.peerFetchedAt=Date.now();
  let busy=false;
  // A peer answer can stall without ever rejecting (one machine's roster is
  // slow while the page is busy). Without a deadline the pending flag would
  // stop every later poll, so the other machines never appear again.
  const controller=typeof AbortController==='function'?new AbortController():null;
  const timer=controller?setTimeout(()=>controller.abort(),9000):null;
  const settle=()=>{if(timer)clearTimeout(timer);this.peerPending=false;this.peerFetchedAt=Date.now();};
  fetch('/view/peer-snapshot',{cache:'no-store',credentials:'same-origin',referrerPolicy:'no-referrer',
   signal:controller?controller.signal:undefined}).then(r=>{busy=r.status===503;return r.ok?r.json():undefined;}).catch(()=>undefined).then(snap=>{
   settle();
   const refresh=this.peerRefreshRequested;
   this.peerRefreshRequested=false;
   if(snap===undefined){
    this.peerFetchedAt=0;
    if(refresh)this.pollPeerSnapshot(true);
    else if(busy&&!force&&!this.restoreRetry&&window.OrreryMobileTerminal?.restoringPeer?.()){
     this.restoreRetry='advanced';
     this.pollPeerSnapshot(true);
    }
    return;
   }
   const next=snap&&snap.configured===true?snap:null, prev=this.peerSnap;
   this.peerSnap=next;
   if(this.snapshot&&(next||prev)){
    this.update(this.snapshot);
    this.onPeerUpdate?.(next);
   }else{
    this.syncControls?.();
   }
  });
 }
 update(snapshot){
  this.snapshot=snapshot;
  if(this.worktrees)return;
  this.pollPeerSnapshot();
  const merged=core.mergePeerSnapshot(snapshot.agents,snapshot.graph.edges,snapshot.graph.spawn,this.peerSnap);
  // Peer snapshots arrive in whatever order the remote roster was built.
  // Sort once here so both the layout key and the physics see a stable list.
  const spawn=[...merged.spawn].sort((a,b)=>compare(spawnKey(a),spawnKey(b)));
  // Filter before laying out the graph so hidden nodes cannot influence
  // spacing or connect two visible agents through an invisible parent.
  const live=merged.nodes.filter(a=>!NetworkView.isPast(a));
  const count=merged.nodes.length-live.length;
  this.agents=this.showPast?merged.nodes:live;
  this.graphSpawn=spawn;
  if(this.pastButton){
   const label=(this.showPast?'Hide':'Show')+' exited agents: '+count;
   this.pastButton.title=label;
   this.pastButton.setAttribute('aria-label',label);
   this.pastButton.setAttribute('aria-pressed',String(this.showPast));
   document.getElementById('graph-past-count').textContent=String(count);
  }
  if(!this.agents.some(a=>a.name===this.selected)){
   this.selected=this.agents.find(a=>a.running)?.name||this.agents[0]?.name||'';this.userView=false;
  }
  // Maintain the roster for the Reader while the Graph tab is hidden, but
  // defer its layout and SVG work until the user opens it.
  if(document.getElementById('graph-panel').hidden){
   if(!this.covered)this.comets.update(snapshot);
   return;
  }
  const roster=[...this.agents].sort((a,b)=>compare(a.name,b.name));
  const searchKey=JSON.stringify(roster.map(a=>[a.name,describe(a)]));
  if(searchKey!==this.searchKey){this.searchKey=searchKey;this.search();}
  // Upstream sorts Mail edges by count. Use a stable topology order so even
  // a change that moves a row to the top can keep the existing SVG elements.
  const mail=merged.edges.map(edge=>[edgeKey(edge),edge]).sort(([a],[b])=>compare(a,b));
  this.mail=mail.map(([,edge])=>edge);
  const layoutKey=JSON.stringify([this.mode,this.mode==='focus'?this.selected:'',this.mode==='focus'?this.depth:'',roster.map(a=>a.name),
   roster.map(a=>a.machineId||''),mail.map(([key])=>key),this.graphSpawn.map(spawnKey)]);
  const renderKey=JSON.stringify(roster.map(a=>[a.name,a.displayName||'',a.machineId||'',a.machineName||'',a.machineSlug||'',a.machineGlyph||'',a.machineGlyphId||'',a.machineEmoji||'',a.machineColor||'',a.machineTone||'',a.isRemote?1:0,
   a.role,a.provider,a.model,a.program||'',a.locality,a.running,a.retired,a.state,a.act_disp??a.act_state,
   typeof a.ctx_used==='number'?Math.round(a.ctx_used):null,
   Number.isFinite(a.decode_tps)?a.decode_tps:null,ringAgentKey(a)]));
  const countKey=JSON.stringify(this.mail.map(edge=>edge.count));
  if(layoutKey!==this.layoutKey){
   this.layoutKey=layoutKey;this.rebuild();
  }else{
   if(renderKey!==this.renderKey)this.refreshMetadata();
   if(countKey!==this.countKey){
    const edges=this.visibleMail();
    core.paintMailCounts(this.elements,this.edges,edges,this.params.LWMUL);
    this.edges=edges;
   }
  }
  this.renderKey=renderKey;this.countKey=countKey;
  this.syncControls?.();
  if(!this.covered)this.comets.update(snapshot);
  this.selection();
  const mailStatus=this.snapshot.sources.mail.status;
  const rosterSources=[this.snapshot.sources.agents,this.snapshot.sources.graph];
  const rosterObserved=rosterSources.some(s=>s.observed_at!==null&&s.status!=='unavailable');
  const rosterFresh=rosterSources.every(s=>s.status==='available');
  const prefix=mailStatus==='unavailable'?'Mail unavailable · ':!rosterFresh||mailStatus==='stale'?'Last known · ':'';
  const loadingEl=document.getElementById('net-loading');
  if(loadingEl)loadingEl.hidden=true;
  document.getElementById('netinfo').textContent=!rosterObserved?'Agent roster unavailable':prefix+this.map.size+' / '+this.agents.length+' agents · '+this.edges.length+' Mail links'+(this.snapshot.timeline.edges_truncated?' · truncated':'');
 }
 visibleMail(){return this.mail.filter(({source,target})=>this.map.has(source)&&this.map.has(target));}
  metadata(a){
   return {provider:a.provider,model:a.model,model_raw:a.model_raw||'',program:a.program||'',locality:a.locality,running:a.running===true,retired:a.retired,
    state:a.state,present:a.retired!==true&&!['gone','unknown','finished','retired'].includes(a.state),actState:a.act_disp??a.act_state,ctxUsed:a.ctx_used,roleLabel:a.role||'',
    displayName:a.displayName||'',machineId:a.machineId||'',machineName:a.machineName||'',machineSlug:a.machineSlug||'',machineGlyph:a.machineGlyph||'',machineGlyphId:a.machineGlyphId||'',machineEmoji:a.machineEmoji||null,machineColor:a.machineColor||'',machineTone:a.machineTone||'',isRemote:a.isRemote===true,
    decodeTps:Number.isFinite(a.decode_tps)?a.decode_tps:null,ringAgentKey:ringAgentKey(a)};
  }
 // Match the desktop 4–256 tok/s log curve for spin and glow.
 paintDecodeRing(node,g){
  const measured=g.actState==='work'&&Number.isFinite(g.decodeTps)&&g.decodeTps>0;
  const u=measured?Math.min(1,Math.max(0,Math.log2(g.decodeTps/4)/6)):0;
  const spin=measured?(4.60-4.10*u).toFixed(2)+'s':'';
  const source=spin!==node.style.getPropertyValue('--decode-spin')?node.querySelector('.motion-ring'):null;
  const ring=source?.workMotion||source;
  const defaultSpin='2.8s';
  const animation=ring?.getAnimations?.().find(animation=>animation.animationName==='motion-spin');
  const oldDuration=animation?.effect?.getTiming().duration;
  const time=animation?.currentTime;

  if(measured){
   node.dataset.decodeActive='1';
   node.style.setProperty('--decode-spin',spin);
   node.style.setProperty('--decode-ring-glow',(0.04+0.30*u).toFixed(3));
  }else{
   delete node.dataset.decodeActive;
   node.style.removeProperty('--decode-spin');
   node.style.removeProperty('--decode-ring-glow');
  }

  if(source?.workMotion)ring.style.animationDuration=spin||defaultSpin;
  if(!Number.isFinite(time)||!Number.isFinite(oldDuration)||oldDuration<=0)return;
  // Flush the new CSS timing and keep the same fraction of the rotation.
  if(!ring.getAnimations().includes(animation))return;
  const newDuration=animation.effect.getTiming().duration;
  if(Number.isFinite(newDuration)&&newDuration>0&&newDuration!==oldDuration){
   animation.currentTime=time*newDuration/oldDuration;
  }
 }
 paintContext(node,g){
  const present=typeof g.ctxUsed==='number';
  let track=node.querySelector('.ctx-track'),glow=node.querySelector('.ctx-arc-glow'),arc=node.querySelector('.ctx-arc');
  if(!present){
   track?.remove();glow?.remove();arc?.remove();return;
  }
  const CTXR=18,C=2*Math.PI*CTXR,maxArc=C*.75,rem=Math.max(0,Math.min(1,(100-g.ctxUsed)/100)),gap=C-maxArc;
  const trackDash=`${maxArc.toFixed(2)} ${gap.toFixed(2)}`;
  const arcDash=`${(maxArc*rem).toFixed(2)} ${(C-maxArc*rem).toFixed(2)}`;
  if(!track||!glow||!arc){
   const ring=node.querySelector('.spin-slot,.motion-ring');
   if(!track){track=core.svgEl('circle',{class:'ctx-track',r:CTXR});node.insertBefore(track,ring);}
   if(!glow){glow=core.svgEl('circle',{class:'ctx-arc-glow',r:CTXR});node.insertBefore(glow,ring);}
   if(!arc){arc=core.svgEl('circle',{class:'ctx-arc',r:CTXR});node.insertBefore(arc,ring);}
  }
  const low=rem<.2;
  track.setAttribute('stroke-dasharray',trackDash);
  for(const el of [glow,arc]){
   el.setAttribute('stroke-dasharray',arcDash);
   el.setAttribute('class',(el===arc?'ctx-arc':'ctx-arc-glow')+(low?' ctx-low':''));
   el.dataset.remaining=String(Math.round(rem*100));
  }
 }
 // Rebuild one node's contents inside the existing <g>. Used for metadata
 // changes (role, state, provider, size) so unchanged names never lose their
 // element identity; the portrait children are moved as-is, never recreated.
 updateNode(name,g,prev){
  const entry=this.elements.node.get(name);if(!entry)return;
  const old=entry.grp,fresh=this.renderNode(name,g);
  const portraitSelector='.dot,.pimg,.portrait-shade,.prole';
  const keepPortrait=(prev.displayName||'')===(g.displayName||'')&&
   (prev.isRemote===true)===(g.isRemote===true)&&
   (prev.machineSlug||'')===(g.machineSlug||'');
  const portraits=keepPortrait?Array.from(old.children).filter(el=>el.matches?.(portraitSelector)):[];
  if(portraits.length)for(const el of Array.from(fresh.children))if(el.matches?.(portraitSelector))el.remove();
  for(const attr of Array.from(old.attributes))old.removeAttribute(attr.name);
  for(const attr of Array.from(fresh.attributes))old.setAttribute(attr.name,attr.value);
  delete old.__orreryLabelsDetached;
  old.__orreryAttention=g.actState==='ask'||g.actState==='question';
  if(portraits.length){
   const first=portraits[0];
   const children=Array.from(fresh.children);
   const afterStart=children.findIndex(el=>{
    const cls=el.getAttribute?.('class')||'',tag=el.tagName.toLowerCase();
    return tag==='text'||tag==='title'||/(^|\s)(provider-badge|askbub|qbub)(\s|$)/.test(cls);
   });
   const before=afterStart<0?children:children.slice(0,afterStart);
   const after=afterStart<0?[]:children.slice(afterStart);
   for(const el of Array.from(old.children))if(!portraits.includes(el))el.remove();
   for(const el of before)old.insertBefore(el,first);
   // Keep the fresh paint order. Inserting at the portrait's next sibling
   // on every iteration put the opaque role pill on top of its own text.
   old.append(...after);
  }else{
   old.replaceChildren(...fresh.children);
  }
  const dot=old.querySelector('.dot');
  if(dot)dot.setAttribute('r',g.running?8:g.deg>3?7:6);
  entry.grp=old;
 }
 refreshMetadata(){
  const agents=new Map(this.agents.map(a=>[a.name,a]));let restack=false,workingRedrawn=false,cloudChanged=false,labels=false,painted=false;
  // Reading every ring animation is only needed once a node is actually
  // rebuilt. Context-only polls must not pay for it.
  let priorPhases=null;
  const capturePhases=()=>priorPhases??=this.captureWorkingRingPhases();
  for(const[name,g]of this.map){
   const meta=this.metadata(agents.get(name));
   if(!Object.keys(meta).some(key=>g[key]!==meta[key]))continue;
   const prev={...g};
   const decodeOnly=Object.keys(meta).every(key=>g[key]===meta[key]||key==='decodeTps');
   const contextOnly=Object.keys(meta).every(key=>g[key]===meta[key]||key==='ctxUsed');
   restack=restack||['running','retired','state','actState'].some(key=>g[key]!==meta[key]);
   cloudChanged=cloudChanged||['machineName','machineGlyph','machineGlyphId','machineEmoji','machineColor','machineTone'].some(key=>g[key]!==meta[key]);
   labels=labels||prev.displayName!==meta.displayName;
   Object.assign(g,meta);
   if(decodeOnly){this.paintDecodeRing(this.elements.node.get(name).grp,g);continue;}
   // Context remaining changes on almost every poll. Two dash lengths are
   // cheaper than a fresh medallion and keep the portrait untouched.
   if(contextOnly){this.paintContext(this.elements.node.get(name).grp,g);continue;}
   if(cloudChanged)continue;
   capturePhases();
   this.updateNode(name,g,prev);painted=true;
   workingRedrawn=workingRedrawn||this.elements.node.get(name).grp.classList.contains('act-work');
  }
  if(cloudChanged){this.drawElements();return;}
  if(restack){
   const running=[],attention=[];
   for(const [name,g] of this.map){
    if(g.retired||!(g.state==='run'||(!g.state&&g.running)))continue;
    const {grp}=this.elements.node.get(name);
    (g.actState==='ask'||g.actState==='question'?attention:running).push(grp);
   }
   this.svg.append(...running,...attention);
  }
  if(painted||restack||labels)core.paint(this.map,this.elements,this.params.NSIZE);
  if(painted)this.scheduleRolePills();
  if(restack||workingRedrawn)this.syncWorkingRings(priorPhases);
  if(labels){this.nameKey='';this.syncFocusNames();}
  if(this.highlighted)this.highlightLinks(this.highlighted);
  this.comets.raise();
  this.svg.appendChild(this.nameLayer);
  this.comets.placeCaptions();
 }
 portraitRadius(){return this.params.NSIZE*1.55;}
 portraitSpacing(){return 2*this.portraitRadius()+15;}
 separateFocusNodes(){
  return this.mode==='focus'?core.separateNodes(this.map,this.portraitSpacing()):0;
 }
 crowdedFocus(){return this.edges.length>this.map.size*2;}
 compactFocus(){
  if(this.phoneBounds&&!this.userView)return true;
  return this.mode==='focus'&&(this.view.k<.75||
   this.crowdedFocus()&&this.portraitSpacing()*this.view.k<60);
 }
 scheduleRolePills(){
  if(this.rolePillFrame)return;
  this.rolePillFrame=requestAnimationFrame(()=>{
   this.rolePillFrame=0;
   this.fitRolePills();
  });
 }
 fitRolePills(){
  if(document.getElementById('graph-panel').hidden||this.net.classList.contains('overview')||this.net.classList.contains('compact-focus')){
   this.rolePillsFitted=false;
   return;
  }
  const entering=!this.rolePillsFitted;
  this.rolePillsFitted=true;
  const pending=[];
  for(const {grp} of this.elements.node.values()){
   const label=grp.querySelector('.annot-lab'),pill=grp.querySelector('.annot-pill');
   if(!label||!pill)continue;
   const current=label.textContent,prior=this.rolePillText.get(label);
   if(prior?.shown===current&&prior.fonts===this.rolePillFonts)continue;
   const full=prior?.shown===current?prior.full:current;
   const ctx=this.roleMeasure??=document.createElement('canvas').getContext('2d');
   const style=getComputedStyle(label);
   ctx.font=style.font||style.fontWeight+' '+style.fontSize+' '+style.fontFamily;
   pending.push({label,pill,full,shown:shortenRole(ctx,full)});
  }
  // Keep the SVG text nodes intact. Replacing children invalidates styles across the graph.
  for(const {label,shown} of pending)if(label.textContent!==shown)label.firstChild.data=shown;
  // Read exact SVG bounds together before changing any rectangles.
  for(const item of pending)item.box=item.label.getBBox();
  for(const {label,pill,full,shown,box} of pending){
   this.rolePillText.set(label,{full,shown,fonts:box.width>0?this.rolePillFonts:-1});
   if(box.width<=0)continue;
   const x=String(box.x-ROLE_PILL_PAD),width=String(box.width+2*ROLE_PILL_PAD);
   if(pill.getAttribute('x')!==x)pill.setAttribute('x',x);
   if(pill.getAttribute('width')!==width)pill.setAttribute('width',width);
  }
  // A settled graph has no physics ticks during a pinch. Resolve once on
  // entering the labelled view, never on pan or subsequent zoom frames.
  if(entering&&this.userView&&[...this.map.values()].some(g=>g.roleLabel)){
   const origins=Array.from(this.map.values(),g=>[g,g.x,g.y]);
   core.separateNodes(this.map,this.portraitSpacing(),this.map.size<=64?18:6);
   for(const [g,x,y] of origins)g._roleShift={x:g.x-x,y:g.y-y};
   core.paint(this.map,this.elements,this.params.NSIZE);
  }
 }
 syncFocusNames(){
  const drag=this.dragged&&this.map.has(this.dragged)?this.dragged:'';
  this.net.classList.toggle('drag-names',Boolean(drag));
  if(drag){
   const neighbors=[],seen=new Set([drag]);
   for(const {s,t} of this.elements.edge){
    if(s===drag&&!seen.has(t)&&this.map.has(t)){seen.add(t);neighbors.push(t);}
    else if(t===drag&&!seen.has(s)&&this.map.has(s)){seen.add(s);neighbors.push(s);}
   }
   const rank=name=>{
    if(name===this.selected)return -1;
    const st=this.map.get(name)?.actState;
    return st==='ask'||st==='question'?0:st==='work'?1:st==='wait'?2:3;
   };
   neighbors.sort((a,b)=>(rank(a)-rank(b))||((this.map.get(b)?.deg||0)-(this.map.get(a)?.deg||0))||compare(a,b));
   const width=this.viewport?.w??this.dimensions().w;
   const showRoles=neighbors.length<=this.dragRoleLimit();
   const crowded=neighbors.length>8;
   const names=[drag,...neighbors];
   this.dragNeighborCount=neighbors.length;
   this.dragActiveSet=new Set(names);
   const key=JSON.stringify(['drag',drag,showRoles,crowded,names.map(n=>{const g=this.map.get(n);return [n,g?.displayName||n,(n===drag||showRoles)?g?.roleLabel||'':''];})]);
   if(key!==this.nameKey){
    this.nameKey=key;
    this.dragLastGx=null;this.dragLastGy=null;this.dragLastMoveAt=null;
    if(this.dragSettleTimer){clearTimeout(this.dragSettleTimer);this.dragSettleTimer=0;}
    this.nameLayer.replaceChildren();this.focusNames.clear();
    const measured=[];
    for(const name of names){
     const g=this.map.get(name),role=(name===drag||showRoles)?String(g?.roleLabel||'').trim():'';
     const badgeH=role?36:22;
     const container=core.svgEl('foreignObject',{width:NAME_WIDTH,height:badgeH,'data-name':name});
     const wrap=document.createElement('div');wrap.className='drag-badge-wrap';wrap.style.height=badgeH+'px';
     const pill=document.createElement('div');
     pill.className='drag-badge'+(name===drag?' is-grabbed':'')+(crowded&&name!==drag?' is-crowded':'');
     const nameRow=document.createElement('div');nameRow.className='drag-badge-name';
     const text=document.createElement('span');text.textContent=g?.displayName||name;
     nameRow.appendChild(text);
     let moreEl=null;
     if(name===drag&&neighbors.length){
      moreEl=document.createElement('em');moreEl.className='drag-badge-more';moreEl.hidden=true;
      nameRow.appendChild(moreEl);
     }
     pill.appendChild(nameRow);
     if(role){
      const sub=document.createElement('small');sub.className='drag-badge-role';sub.textContent=role;
      pill.appendChild(sub);
     }
     wrap.appendChild(pill);container.appendChild(wrap);this.nameLayer.appendChild(container);
     this.focusNames.set(name,container);
     measured.push([name,container,pill,moreEl,badgeH,Boolean(role)]);
    }
    // Single batched read on drag start; zero layout reads during drag frames.
    const withRole=[];
    for(const item of measured){
     const [name,container,pill,moreEl,badgeH,hasRole]=item;
     container.pillEl=pill;
     container.boxW=Math.min(NAME_WIDTH,Math.max(24,pill.offsetWidth));
     container.boxH=Math.max(badgeH,pill.offsetHeight);
     container.nameW=container.boxW;container.nameH=container.boxH;
     container.wrapH=badgeH;container.hasRole=hasRole;
     container.lastChoice=name===drag?0:-1;container.lastCompact=false;
     container.lastOx=null;container.lastOy=null;container.droppedAt=-Infinity;
     container.moreEl=moreEl;container.lastOmitted=-1;
     if(hasRole&&name!==drag)withRole.push(container);
    }
    if(withRole.length){
     for(const c of withRole)c.pillEl.classList.add('is-compact');
     for(const c of withRole){
      c.nameW=Math.min(NAME_WIDTH,Math.max(24,c.pillEl.offsetWidth));
      c.nameH=Math.max(20,c.pillEl.offsetHeight);
     }
     for(const c of withRole)c.pillEl.classList.remove('is-compact');
    }
   }
   this.placeFocusNames();
   return;
  }
  this.dragNeighborCount=0;this.dragActiveSet=null;
  if(this.dragSettleTimer){clearTimeout(this.dragSettleTimer);this.dragSettleTimer=0;}
  const compact=this.compactFocus();
  if(this.net.classList.contains('compact-focus')!==compact)this.scheduleRolePills();
  this.net.classList.toggle('compact-focus',compact);
  const names=compact
   ?[...new Set([this.selected,this.highlighted])].filter(name=>this.map.has(name)):[];
  const key=JSON.stringify(names);
  if(key!==this.nameKey){
   this.nameKey=key;
   this.nameLayer.replaceChildren();this.focusNames.clear();
   for(const name of names){
    const container=core.svgEl('foreignObject',{width:NAME_WIDTH,height:NAME_HEIGHT,'data-name':name});
    const label=document.createElement('div');
    const text=document.createElement('span');text.textContent=this.map.get(name)?.displayName||name;
    label.appendChild(text);container.appendChild(label);this.nameLayer.appendChild(container);
    this.focusNames.set(name,container);
   }
  }
  this.placeFocusNames();
 }
 placeFocusNames(){
  const {k,vx,vy}=this.view,radius=this.portraitRadius()*k;
  const dims=this.viewport??this.dimensions(),width=dims.w,height=dims.h;
  if(this.dragActiveSet&&this.dragged&&this.focusNames.has(this.dragged)){
   const top=this.phoneBounds?.top??12;
   const bottom=this.labelBottom??this.phoneBounds?.bottom??(height-12);
   const r=radius,cap=this.dragNameLimit(width);
   const occupied=[];
   const portraits=[];
   const portraitIdx=new Map();
   for(const active of this.dragActiveSet){
    const p=this.map.get(active);
    if(p){portraitIdx.set(active,portraits.length);portraits.push([(p.x-vx)*k,(p.y-vy)*k,r,r]);}
   }
   const hits=(x,y,hw,hh,ax,ay,aw,ah,pad=1)=>Math.abs(ax-x)<hw+aw+pad&&Math.abs(ay-y)<hh+ah+pad;
   const free=(x,y,hw,hh,ownIdx,sx,sy,occPad=1,vorMul=1)=>{
    if(x-hw<4||x+hw>width-4||y-hh<top||y+hh>bottom)return false;
    const ownD2=(x-sx)*(x-sx)+(y-sy)*(y-sy);
    for(let i=0;i<portraits.length;i++){
     const q=portraits[i];
     if(hits(x,y,hw,hh,q[0],q[1],q[2],q[3]))return false;
     // New badges are strict (vorMul=1). While moving, visible badges allow Voronoi hysteresis.
     if(ownIdx>=0&&i!==ownIdx){
      const dx=x-q[0],dy=y-q[1];
      if(dx*dx+dy*dy<=ownD2*vorMul)return false;
     }
    }
    for(let i=0;i<occupied.length;i++){const q=occupied[i];if(hits(x,y,hw,hh,q[0],q[1],q[2],q[3],occPad))return false;}
    return true;
   };
   const grabbed=this.dragged;
   const gNode=this.map.get(grabbed);
   const gx=gNode?(gNode.x-vx)*k:width/2,gy=gNode?(gNode.y-vy)*k:height/2;
   const now=typeof performance!=='undefined'?performance.now():Date.now();
   const settleMs=300;
   if(this.dragLastGx!=null&&Math.hypot(gx-this.dragLastGx,gy-this.dragLastGy)>0.5)this.dragLastMoveAt=now;
   this.dragLastGx=gx;this.dragLastGy=gy;
   const moving=this.dragLastMoveAt!=null&&now-this.dragLastMoveAt<settleMs;
   if(moving&&!this.dragSettleTimer){
    const delay=Math.max(40,settleMs-(now-this.dragLastMoveAt));
    this.dragSettleTimer=setTimeout(()=>{this.dragSettleTimer=0;if(this.dragged)this.placeFocusNames();},delay);
   }
   const cand=[[0,0],[0,0],[0,0],[0,0],[0,0],[0,0],[0,0],[0,0],[0,0],[0,0],[0,0],[0,0],[0,0],[0,0],[0,0],[0,0]];
   const fillCandidates=(sx,sy,hw,hh,isGrabbed)=>{
    let n=0;
    if(isGrabbed){
     const gap=10;
     cand[n][0]=sx;cand[n++][1]=sy-r-hh-gap;
     cand[n][0]=sx;cand[n++][1]=sy+r+hh+gap;
     cand[n][0]=sx+r+hw+gap;cand[n++][1]=sy;
     cand[n][0]=sx-r-hw-gap;cand[n++][1]=sy;
     return n;
    }
    const dx=sx-gx,dy=sy-gy,dist=Math.hypot(dx,dy);
    const ux=dist>1?dx/dist:0,uy=dist>1?dy/dist:-1;
    const px=-uy,py=ux;
    const clear=Math.abs(ux)*(r+hw+4)+Math.abs(uy)*(r+hh+4);
    const step=hh*2+6;
    for(let e=0;e<2;e++){
     const d=clear+(e===0?0:14);
     const bx=sx+ux*d,by=sy+uy*d;
     cand[n][0]=bx;cand[n++][1]=by;
     cand[n][0]=bx+px*step;cand[n++][1]=by+py*step;
     cand[n][0]=bx-px*step;cand[n++][1]=by-py*step;
    }
    const gap=4;
    cand[n][0]=sx;cand[n++][1]=sy-r-hh-gap;
    cand[n][0]=sx;cand[n++][1]=sy+r+hh+gap;
    cand[n][0]=sx+r+hw+gap;cand[n++][1]=sy;
    cand[n][0]=sx-r-hw-gap;cand[n++][1]=sy;
    cand[n][0]=sx+r+hw+gap;cand[n++][1]=sy-r-hh-gap;
    cand[n][0]=sx-r-hw-gap;cand[n++][1]=sy-r-hh-gap;
    cand[n][0]=sx+r+hw+gap;cand[n++][1]=sy+r+hh+gap;
    cand[n][0]=sx-r-hw-gap;cand[n++][1]=sy+r+hh+gap;
    return n;
   };
   let px=0,py=0;
   const dropCooldown=2000;
   const keepVorMul=0.64; // While moving, another face must be <=80% as close as own face to dislodge a visible badge.
   const tryPlace=(label,sx,sy,hw,hh,isGrabbed,compact,ownIdx)=>{
    const keep=label.lastVis===true&&label.lastOx!=null;
    const vorMul=(keep&&moving)?keepVorMul:1;
    const occPad=keep?0:1;
    if(keep&&label.lastCompact===compact){
     const lx=sx+label.lastOx,ly=sy+label.lastOy;
     if(free(lx,ly,hw,hh,ownIdx,sx,sy,occPad,vorMul)){px=lx;py=ly;return label.lastChoice>=0?label.lastChoice:0;}
    }
    const count=fillCandidates(sx,sy,hw,hh,isGrabbed);
    if(label.lastCompact===compact&&label.lastChoice>=0&&label.lastChoice<count){
     const lx=cand[label.lastChoice][0],ly=cand[label.lastChoice][1];
     if(free(lx,ly,hw,hh,ownIdx,sx,sy,occPad,vorMul)){px=lx;py=ly;return label.lastChoice;}
    }
    if(keep){
     const tx=sx+label.lastOx,ty=sy+label.lastOy;
     let best=-1,bestD2=Infinity;
     for(let i=0;i<count;i++){
      const cx=cand[i][0],cy=cand[i][1];
      if(!free(cx,cy,hw,hh,ownIdx,sx,sy,occPad,vorMul))continue;
      const d2=(cx-tx)*(cx-tx)+(cy-ty)*(cy-ty);
      if(d2<bestD2){bestD2=d2;best=i;px=cx;py=cy;}
     }
     return best;
    }
    for(let i=0;i<count;i++){
     const cx=cand[i][0],cy=cand[i][1];
     if(free(cx,cy,hw,hh,ownIdx,sx,sy,1,1)){px=cx;py=cy;return i;}
    }
    return -1;
   };
   let placedNeighbors=0;
   const hideLabel=label=>{
    if(label.lastVis===true)label.droppedAt=now;
    if(label.lastVis!==false){label.style.visibility='hidden';label.lastVis=false;}
   };
   const placeEntry=(name,label,isGrabbed)=>{
    const node=this.map.get(name);
    if(!node){hideLabel(label);return;}
    if(!isGrabbed&&placedNeighbors>=cap){hideLabel(label);return;}
    const screenX=(node.x-vx)*k,screenY=(node.y-vy)*k;
    if(!isGrabbed&&(screenX<-r||screenX>width+r||screenY<top-r||screenY>bottom+r)){
     hideLabel(label);return;
    }
    const ownIdx=isGrabbed?-1:(portraitIdx.get(name)??-1);
    const hw=(label.boxW||60)/2+(isGrabbed&&label.lastOmitted>0?12:0),hh=(label.boxH||24)/2;
    const stayCompact=!isGrabbed&&label.lastVis===true&&label.lastCompact===true&&label.hasRole;
    let compact=stayCompact;
    let chosen=-1,x=0,y=0;
    if(stayCompact){
     const chw=(label.nameW||44)/2,chh=(label.nameH||20)/2;
     chosen=tryPlace(label,screenX,screenY,chw,chh,false,true,ownIdx);
     if(chosen>=0){x=px;y=py;occupied.push([x,y,chw,chh]);}
    }else{
     chosen=tryPlace(label,screenX,screenY,hw,hh,isGrabbed,false,ownIdx);
     x=px;y=py;
     // Keep more people visible on narrow screens by dropping role before dropping the person.
     if(chosen<0&&!isGrabbed&&label.hasRole){
      const chw=(label.nameW||44)/2,chh=(label.nameH||20)/2;
      chosen=tryPlace(label,screenX,screenY,chw,chh,false,true,ownIdx);
      if(chosen>=0){compact=true;x=px;y=py;occupied.push([x,y,chw,chh]);}
     }else if(chosen>=0){
      occupied.push([x,y,hw,hh]);
     }
    }
    if(chosen<0&&isGrabbed){
     const y0=screenY-r-hh-10;
     const pyFallback=y0>=top+hh?y0:screenY+r+hh+10;
     x=Math.max(8+hw,Math.min(width-8-hw,screenX));
     y=Math.max(top+hh,Math.min(bottom-hh,pyFallback));
     chosen=y0>=top+hh?0:1;
     occupied.push([x,y,hw,hh]);
    }
    if(chosen<0){hideLabel(label);return;}
    if(label.lastCompact!==compact&&label.pillEl){
     label.pillEl.classList.toggle('is-compact',compact);
     label.lastCompact=compact;
    }
    label.lastChoice=chosen;
    label.lastOx=x-screenX;label.lastOy=y-screenY;
    if(label.lastVis!==true){label.style.visibility='';label.lastVis=true;}
    if(!isGrabbed)placedNeighbors++;
    const ax=x-screenX-NAME_WIDTH/2,ay=y-screenY-(label.wrapH||label.boxH||24)/2;
    if(label.lastAx!==ax||label.lastAy!==ay){
     label.setAttribute('x',ax);label.setAttribute('y',ay);
     label.lastAx=ax;label.lastAy=ay;
    }
    const tx=node.x,ty=node.y;
    if(label.lastTx!==tx||label.lastTy!==ty||label.lastK!==k){
     label.setAttribute('transform',`translate(${tx} ${ty}) scale(${1/k})`);
     label.lastTx=tx;label.lastTy=ty;label.lastK=k;
    }
   };
   // Place grabbed node, keep already-visible neighbors steady, and backfill open slots without blinking dropped labels back in.
   const grabbedEntry=this.focusNames.get(grabbed);
   placeEntry(grabbed,grabbedEntry,true);
   for(const [name,label] of this.focusNames){
    if(name!==grabbed&&label.lastVis===true)placeEntry(name,label,false);
   }
   for(const [name,label] of this.focusNames){
    if(name!==grabbed&&label.lastVis!==true){
     if(now-label.droppedAt<dropCooldown)continue;
     placeEntry(name,label,false);
    }
   }
   const grabbedLabel=this.focusNames.get(grabbed);
   if(grabbedLabel?.moreEl){
    const omitted=Math.max(0,this.dragNeighborCount-placedNeighbors);
    if(omitted!==grabbedLabel.lastOmitted){
     grabbedLabel.lastOmitted=omitted;
     grabbedLabel.moreEl.hidden=!omitted;
     if(omitted)grabbedLabel.moreEl.textContent='+'+omitted;
    }
   }
   return;
  }
  const occupied=[];
  for(const [name,label] of this.focusNames){
   const node=this.map.get(name);
   if(!node)continue;
   const screenX=(node.x-vx)*k;
   if(this.phoneBounds){
    const {top,labels}=this.phoneBounds,screenY=(node.y-vy)*k;
    const bottom=this.labelBottom??this.phoneBounds.bottom;
    const half=(label.textWidth??=label.querySelector('span').offsetWidth)/2;
    const r=radius+4,h=NAME_HEIGHT/2;
    const free=([x,y])=>{
     if(x-half<12||x+half>width-12||y-h<top||y+h>bottom)return false;
     const hits=(a,b,w,l)=>Math.abs(a-x)<half+w+4&&Math.abs(b-y)<h+l+4;
     for(const p of this.map.values())if(hits((p.x-vx)*k,(p.y-this.view.vy)*k,r,r))return false;
     return !occupied.some(box=>hits(...box))&&!labels.some(([a,b,w,l])=>hits((a-vx)*k,(b-this.view.vy)*k,w*k,l*k));
    };
    const choices=[[screenX,screenY-r-h-8],[screenX,screenY+r+h+8],[screenX+r+half+8,screenY],[screenX-r-half-8,screenY]];
    // In a crowd, keep the selected badge by its portrait even if it overlaps a neighbour.
    const spot=choices.find(free)||(name===this.selected&&[
     Math.max(4+half,Math.min(width-4-half,screenX)),
     Math.max(top+h,Math.min(bottom-h,choices[0][1]>=top+h?choices[0][1]:choices[1][1]))]);
    label.style.visibility=spot?'':'hidden';
    if(!spot)continue;
    const [x,y]=spot;occupied.push([x,y,half,h]);
    label.setAttribute('x',x-screenX-NAME_WIDTH/2);
    label.setAttribute('y',y-screenY-h);
    label.setAttribute('transform',`translate(${node.x} ${node.y}) scale(${1/k})`);
    continue;
   }
   label.style.visibility='';
   const left=Math.max(4,Math.min(width-NAME_WIDTH-4,screenX-NAME_WIDTH/2));
   label.setAttribute('x',left-screenX);
   label.setAttribute('y',name===this.selected?-radius-NAME_HEIGHT-4:radius+4);
   label.setAttribute('transform',`translate(${node.x} ${node.y}) scale(${1/k})`);
  }
 }
 captureWorkingRingPhases(){
  const phases=new Map();
  for(const animation of this.net.getAnimations?.({subtree:true})||[]){
   if(animation.animationName!=='motion-spin')continue;
   const effect=animation.effect;
   const agent=effect?.target?.closest('[data-ring-agent-key]')?.dataset.ringAgentKey;
   const duration=effect?.getTiming().duration;
   const time=animation.currentTime;
   if(agent&&Number.isFinite(time)&&Number.isFinite(duration)&&duration>0){
    const phase=((time%duration)+duration)%duration/duration;
    phases.set(agent,{animation,phase});
   }
  }
  return phases;
 }
 syncWorkingRings(priorPhases){
  if(!priorPhases)return;
  for(const animation of this.svg.getAnimations?.({subtree:true})||[]){
   if(animation.animationName!=='motion-spin')continue;
   const effect=animation.effect;
   const node=effect?.target?.closest('.node');
   const agent=node?.dataset.ringAgentKey;
   if(!agent)continue;
   const prior=priorPhases.get(agent);
   if(prior){
    // In-place speed changes have already been handled by paintDecodeRing.
    if(prior.animation===animation)continue;
    const duration=effect.getTiming().duration;
    if(Number.isFinite(duration)&&duration>0)animation.currentTime=prior.phase*duration;
   }else if(animation.playState!=='paused'&&!node.style.getPropertyValue('--decode-spin')&&animation.startTime!==0){
    animation.startTime=0;
   }
  }
 }
 setDepth(value){
  const next=Math.max(1,Math.min(3,Math.round(Number(value)||2)));
  if(next===this.depth)return false;
  this.depth=next;
  try{localStorage.setItem('orrery.mobile.networkDepth',String(next));}catch(_){}
  if(this.mode==='focus'&&this.snapshot){
   this.layoutKey='';
   this.update(this.snapshot);
  }
  return true;
 }
 rebuild(){
  if(!this.snapshot)return;
  if(this.preview)this.applyView();
  const agents=new Map(this.agents.map(a=>[a.name,a]));
  let names=[...agents.keys()];
  if(this.mode==='focus'){
   // Match PC Focus hop counting: undirected Mail/lineage BFS up to this.depth (1–3, default 2).
   const neighbors=new Map(names.map(name=>[name,new Set()]));
   for(const {source,target} of [...this.mail,...this.graphSpawn]){
    if(!agents.has(source)||!agents.has(target))continue;
    neighbors.get(source).add(target);neighbors.get(target).add(source);
   }
   const focus=new Set(this.selected&&agents.has(this.selected)?[this.selected]:[]);
   let frontier=[...focus];
   for(let hop=0;hop<this.depth&&frontier.length;hop++){
    const next=[];
    for(const name of frontier)for(const other of neighbors.get(name)||[]){
     if(focus.has(other))continue;
     focus.add(other);next.push(other);
    }
    frontier=next;
   }
   names=[...focus];
  }
  const keep=new Set(names),old=this.map,world=this.world(names.length);
  this.map=new Map();
  names.forEach((n,i)=>{
   const a=agents.get(n);if(!a)return;
   const prev=old.get(n),theta=i*2.3999632297,rad=35+Math.sqrt(i)*17;
   const baseX=a.machineId?(a.isRemote?world.w*0.70:world.w*0.30):world.w/2;
   this.map.set(n,{x:prev?.x??baseX+Math.cos(theta)*rad,y:prev?.y??world.h/2+Math.sin(theta)*rad,vx:0,vy:0,fixed:this.isNodeDragged(n),
    ...this.metadata(a),deg:0});
  });
  for(const[pid,d]of this.draggedNodes){
   const node=this.map.get(d.name);
   if(node){node.fixed=true;d.node=node;}
   else this.draggedNodes.delete(pid);
  }
  if(this.dragged&&!this.map.has(this.dragged))this.syncDragState();
  this.edges=this.visibleMail();
  this.spawn=this.graphSpawn.filter(e=>keep.has(e.source)&&keep.has(e.target));
  for(const e of this.edges){this.map.get(e.source).deg++;this.map.get(e.target).deg++;}
  this.net.classList.toggle('all-scope',this.mode==='all');this.net.classList.toggle('dense',this.map.size>300);
  this.drawElements();this.hot=150;this.run();
  if(!this.map.size||(!this.userView&&!this.worktrees&&!document.getElementById('graph-panel').hidden))this.fit();
 }
 renderNode(name,g){
    const label=g.displayName||name;
    const node=window.OrreryNetworkNode.render(name,{...g,annot:g.roleLabel?{role:g.roleLabel}:null},{
      selected:name===this.selected,
      avatar:n=>n,
      peerPortraitPrefix:'/view/peer-relay/',
      localPortraitURL:key=>window.AGENTSTACK_DEMO?.localPortraitURL?.(key)||'/view/portrait?name='+encodeURIComponent(key),
      onPortraitExhausted:(img,_grp,dot)=>{
        img.remove();
        if(dot)dot.remove();
        const text=document.createElementNS('http://www.w3.org/2000/svg','text');
        text.setAttribute('text-anchor','middle');
        text.setAttribute('dominant-baseline','central');
        text.setAttribute('class','portrait-initials');
        text.textContent=label.slice(0,2);
        node.appendChild(text);
      },
    });
    window.AGENTSTACK_DEMO?.preferFace?.(node.querySelector('image.pimg'),name);
    const hit=document.createElementNS('http://www.w3.org/2000/svg','circle');hit.setAttribute('class','mobile-node-hit');hit.setAttribute('r','24');node.prepend(hit);
    node.setAttribute('tabindex','0');node.setAttribute('role','button');
    node.setAttribute('aria-label',(this.mode==='focus'&&name!==this.selected?'Focus on ':'Open Reader for ')+label+(g.roleLabel?' · '+g.roleLabel:''));
    node.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();this.activateNode(name,{keyboard:true});}});
    node.dataset.name=name;node.dataset.ringAgentKey=g.ringAgentKey;
    // Keep the SVG transform on iOS, where composited foreignObjects can paint at the origin.
    if(node.classList.contains('act-work')&&!CSS.supports('-webkit-touch-callout','none')){
     // Rotate an HTML box so each frame can reuse the painted SVG arc.
     const arc=node.querySelector('.motion-ring');
     const slot=core.svgEl('foreignObject',{class:'spin-slot',x:-40,y:-40,width:80,height:80,'pointer-events':'none'});
     const rotor=document.createElement('div'),dial=core.svgEl('svg',{viewBox:'-40 -40 80 80'});
     rotor.className='motion-ring';
     arc.removeAttribute('class');
     arc.style.cssText='stroke:inherit;stroke-width:inherit';
     arc.replaceWith(slot);slot.append(rotor);rotor.append(dial);dial.append(arc);
    }
    this.paintDecodeRing(node,g);return node;
 }
 drawElements(){
  const priorPhases=this.captureWorkingRingPhases();
  for(const g of this.map.values())g._rolesVisible=this.rolesVisible===true;
  this.elements=core.buildElements(this.svg,this.map,this.edges,this.spawn,{
   widthMultiplier:this.params.LWMUL,
   render:(name,g)=>this.renderNode(name,g),
   onEdgeClick:e=>{
    // Pointer capture retargets touch clicks to the SVG. Pointerup below owns
    // those gestures; retain this listener only for non-pointer activation.
    if(performance.now()-this.pointerEnded<700)return;
    const a=e.currentTarget.dataset.s,b=e.currentTarget.dataset.t;
    if(e.currentTarget.dataset.kind==='spawn')return;
    this.onMailPair?.(a,b);
   },events:{}
  });
  core.paint(this.map,this.elements,this.params.NSIZE);
  this.syncMachineLegend();
  this.syncWorkingRings(priorPhases);
  if(this.highlighted)this.highlightLinks(this.highlighted);
  this.comets.raise();
  this.svg.appendChild(this.nameLayer);
  this.comets.placeCaptions();
  this.syncFocusNames();
  this.scheduleRolePills();
  if(this.ios)requestAnimationFrame(()=>this.cacheClouds());
 }
 // Reuse the desktop blur textures once physics or a zoom has settled.
 // The split Reader can pause physics before its final frame.
 cacheClouds(){
  if(this.ios&&!this.raf&&!this.preview&&!this.viewTimer)
   core.rasterizeClouds(this.elements,this.view.k);
 }
 syncMachineLegend(){
  const el=document.getElementById('peer-machines-legend');
  if(!el)return;
  const machines=core.collectMachines?core.collectMachines(this.map):[];
  if(!machines.length||!core.machineBadgeNode){el.hidden=true;el.replaceChildren();return;}
  el.hidden=false;
  el.replaceChildren(...machines.map(m=>core.machineBadgeNode(m,m.isLocal)));
 }
 isMultiMachine(){
  if(core.collectMachines&&core.collectMachines(this.map).length>=2)return true;
  if(this.peerSnap&&this.peerSnap.configured===true&&Array.isArray(this.peerSnap.machines)){
   const shareableCount=this.peerSnap.machines.filter(m=>m&&m.shareable!==false).length;
   if(shareableCount>=2)return true;
  }
  return false;
 }
 highlightLinks(name){
  this.highlighted=this.map.has(name)?name:'';
  const selected=this.highlighted;
  const adjacent=new Set(selected?[selected]:[]);
  for(const {ln,s,t} of this.elements.edge){
   const connected=Boolean(selected&&(s===selected||t===selected));
   ln.classList.toggle('hl',connected);
   if(connected)adjacent.add(s===selected?t:s);
  }
  for(const [node,{grp,role}] of this.elements.node){
   grp.classList.toggle('hl',adjacent.has(node));
   role?.classList.toggle('hl',adjacent.has(node));
  }
  for(const {tx,s,t} of this.elements.badge)tx.classList.toggle('hl',Boolean(selected&&(s===selected||t===selected)));
  this.net.classList.toggle('focus',Boolean(selected));
  this.syncFocusNames();
 }
 isNodeDragged(name){
  if(this.dragged===name)return true;
  for(const d of this.draggedNodes.values())if(d.name===name)return true;
  return false;
 }
 syncDragState(){
  let lastMoved='';
  for(const d of this.draggedNodes.values())if(d.moved)lastMoved=d.name;
  const changed=this.dragged!==lastMoved;
  this.dragged=lastMoved;
  this.net.classList.toggle('node-dragging',Boolean(lastMoved));
  if(changed)this.syncFocusNames();
 }
 screenToWorld(clientX,clientY){
  const r=this.svg.getBoundingClientRect();
  return {x:this.view.vx+(clientX-r.left)/this.view.k,y:this.view.vy+(clientY-r.top)/this.view.k};
 }
 releaseNode(name){
  if(name!==undefined){
   for(const[pid,d]of this.draggedNodes){
    if(d.name!==name)continue;
    const node=this.map.get(name)||d.node;
    if(node)node.fixed=false;
    this.draggedNodes.delete(pid);
    if(d.moved)this.hot=Math.max(this.hot,40);
   }
   this.syncDragState();
   return;
  }
  let woke=false;
  for(const d of this.draggedNodes.values()){
   const node=this.map.get(d.name)||d.node;
   if(node)node.fixed=false;
   if(d.moved)woke=true;
  }
  this.draggedNodes.clear();
  const grabbed=this.map.get(this.dragged);if(grabbed){grabbed.fixed=false;woke=true;}
  if(woke)this.hot=Math.max(this.hot,40);
  const changed=Boolean(this.dragged);
  this.dragged='';
  this.net.classList.remove('node-dragging');
  if(changed)this.syncFocusNames();
 }
 run(){
  if(this.worktrees||this.raf||this.covered||document.hidden||document.getElementById('graph-panel').hidden)return;
  let settled=0,first=true;
  const frame=()=>{
   const dragging=this.draggedNodes.size>0||Boolean(this.dragged),cool=dragging?1:this.hot<30?.70:this.hot<60?.90:1;let move=0;
   for(let i=0;i<(this.reduced?6:1);i++){
    move=Math.max(move,core.step(this.map,this.edges,this.spawn,this.world(),this.params,cool));
    move=Math.max(move,this.separateFocusNodes());
   }
   if(first||dragging||move>=.01){
    core.paint(this.map,this.elements,this.params.NSIZE);
    this.comets.placeCaptions();
    this.placeFocusNames();
   }
   first=false;settled=!dragging&&move<.45?settled+1:0;this.hot--;
   if(!this.userView&&!dragging&&(this.hot%6===0||settled>=5))this.fit();
   if(dragging||this.hot>0&&settled<5)this.raf=requestAnimationFrame(frame);
   else{this.raf=0;if(!this.userView&&!dragging)this.fit();this.cacheClouds();}
  };
  this.raf=requestAnimationFrame(frame);
 }
 pause(){this.cancelPointers();if(this.raf)cancelAnimationFrame(this.raf);this.raf=0;this.comets.pause();}
 // Fit visible geometry in graph coordinates. Passing machineId to core.fit
 // would reserve a second margin for the diffuse cloud around each group.
 fitPhone(){
  const size=this.dimensions(),points=new Map(),labels=[];
  const box=(x,y,w,h)=>{
   points.set(points.size,{x:x-w,y:y-h});points.set(points.size,{x:x+w,y:y+h});
  };
  const radius=this.params.NSIZE*1.12;
  for(const p of this.map.values())box(p.x,p.y,radius,radius);
  for(const cloud of this.elements.clouds||[]){
   const t=cloud.labelGrp.transform.baseVal;
   if(!t.numberOfItems)continue;
   const {e,f}=t.getItem(0).matrix;
   const label=[e,f,Number(cloud.pill.getAttribute('width'))/2,Number(cloud.pill.getAttribute('height'))/2];
   labels.push(label);box(...label);
  }
  const home=document.getElementById('phone-home').getBoundingClientRect();
  const top=Math.max(home.top+60,...Array.from(document.querySelectorAll('.phone-saturn,.sticker-pill.auto-slot'),e=>e.getBoundingClientRect().bottom+10));
  const bottom=Math.min(home.bottom,...['home-tabs','orbit-entry','home-notice'].map(id=>document.getElementById(id).getBoundingClientRect().top-8).filter(y=>y>0));
  const fitBottom=this.panelTop!=null?this.panelTop-12:bottom;
  if(!size.w||fitBottom<=top)return;
  this.phoneBounds={top,bottom,labels};
  return core.fit(points,size,{pad:0,insetX:8,insetTop:top,insetBottom:size.h-fitBottom,minK:.01,maxK:33/(2*this.params.NSIZE)});
 }
 fit(){
  this.phoneBounds=null;
  const options=this.mode==='focus'
   ?{pad:this.portraitRadius(),insetX:this.crowdedFocus()?14:28,insetY:64,nsize:this.params.NSIZE,clouds:this.elements?.clouds}
   :{nsize:this.params.NSIZE,clouds:this.elements?.clouds};
  const phone=document.body.classList.contains('phone-layout');
  const top=this.measure().top;
  if(top){options.insetTop=top+(options.insetY||0);options.minK=.01;}
  const view=(phone&&this.fitPhone())||core.fit(this.map,this.dimensions(),options);
  if(view)this.view=view;
  this.applyView();
 }
 // Transform the map and rings together on iOS. On Android, the expanded
 // preview layer caused tile blanking and long stalls during pinch and pan.
 moveView(next,touch){
  let base=this.preview||this.view;
  this.view=next;this.userView=true;
  if(!this.ios||!touch||this.draggedNodes.size)return this.applyView();
  const {w,h}=this.dimensions(),wide=w<=innerWidth*.7,mx=wide?.5:.2;
  let scale=next.k/base.k,x=(base.vx-next.vx)*next.k,y=(base.vy-next.vy)*next.k;
  if(scale>2||x>w*mx*scale||y>h*.2*scale||x+w*(1+mx)*scale<w||y+h*1.2*scale<h){
   // Keep the preview layers alive across a rebase instead of painting twice.
   this.applyView(true);base=next;scale=1;x=y=0;
  }
  if(!this.preview&&wide)this.net.classList.add('wide-preview');
  this.preview=this.svg.previewView=base;
  this.net.classList.add('graph-preview');
  const transform=`translate3d(${x}px,${y}px,0) scale(${scale})`;
  this.svg.style.transform=transform;
  for(const layer of this.net.querySelectorAll('.state-layer'))layer.style.transform=transform;
 }
 applyView(rebase=false){
  if(this.preview&&!rebase){
   this.preview=this.svg.previewView=null;this.net.classList.remove('graph-preview','wide-preview');
   this.svg.style.transform='';
   for(const layer of this.net.querySelectorAll('.state-layer'))layer.style.removeProperty('transform');
   if(this.afterPreview){requestAnimationFrame(this.afterPreview);this.afterPreview=null;}
  }
  const {w,h}=this.dimensions(),v=this.view;
  this.viewport={w,h};
  const box=`${v.vx.toFixed(2)} ${v.vy.toFixed(2)} ${(w/v.k).toFixed(2)} ${(h/v.k).toFixed(2)}`;
  if(this.svg.getAttribute('viewBox')!==box){
   if(this.userView){
    if(!this.viewTimer)this.net.classList.add('view-moving');
    clearTimeout(this.viewTimer);
    this.viewTimer=setTimeout(()=>{this.viewTimer=0;this.net.classList.remove('view-moving');this.cacheClouds();},180);
   }
   this.svg.setAttribute('viewBox',box);
  }
  this.comets.placeCaptions();
  this.syncFocusNames();
  const zoom=Math.round(v.k*100)+'%';
  const label=document.getElementById('zoom-label');
  if(label.textContent!==zoom)label.textContent=zoom;
  const overview=v.k<.75;
  this.net.classList.toggle('overview',overview);
  const roles=!overview&&!this.compactFocus();
  if(this.rolesVisible!==roles){
   this.rolesVisible=roles;
   for(const g of this.map.values()){
    g._rolesVisible=roles;
    if(!roles&&g._roleShift){
     if(!g.fixed){g.x-=g._roleShift.x;g.y-=g._roleShift.y;}
     delete g._roleShift;
    }
   }
   core.paint(this.map,this.elements,this.params.NSIZE);
  }
  // Labels have a width only while shown. Zoom scales text and pill together,
  // so measuring again for each zoom would force layout throughout a pinch.
  if(!roles)this.rolePillsFitted=false;
  else if(!this.rolePillsFitted)this.scheduleRolePills();
 }
 zoom(factor){
  const d=this.dimensions(),v=this.view,cx=v.vx+d.w/v.k/2,cy=v.vy+d.h/v.k/2;
  v.k=Math.max(.3,Math.min(4,v.k*factor));v.vx=cx-d.w/v.k/2;v.vy=cy-d.h/v.k/2;
  this.userView=true;this.applyView();
 }
 activateNode(name,{keyboard=false}={}){
  if(this.pickNode){this.pickNode(name);return;}
  if(this.mode==='focus'&&name!==this.selected&&!document.body.classList.contains('tablet-layout')){
   this.select(name);this.fit();
   if(keyboard)this.elements.node.get(name)?.grp.focus({preventScroll:true});
   else if(this.svg.contains(document.activeElement))document.activeElement.blur();
  }else this.onOpen?.(name);
 }
 select(n,{center=false}={}){
  if(!this.agents.some(a=>a.name===n))return;
  this.selected=n;
  if(this.mode==='focus'){this.userView=false;this.renderKey='';this.update(this.snapshot);}
  else{
   for(const[nm,o]of this.elements.node)o.grp.classList.toggle('selnode',nm===n);
   // Labels live in the shared layer and mirror the node group's classes.
   // Selection can happen with the simulation paused, so do not wait for the
   // next tick to move `.selnode` onto the label wrapper.
   core.paint(this.map,this.elements,this.params.NSIZE);
   if(center){const g=this.map.get(n),d=this.dimensions();this.view={k:1.25,vx:g.x-d.w/2.5,vy:g.y-d.h/2.5};this.userView=true;this.applyView();}
  }
  this.selection();if(this.onSelect)this.onSelect(n);
 }
 syncMode(){
  document.querySelectorAll('[data-mode]').forEach(button=>{
   const selected=button.dataset.mode===this.mode;
   button.classList.toggle('active',selected);button.setAttribute('aria-pressed',String(selected));
  });
 }
 selection(){
  const focus=document.querySelector('[data-mode=focus]');
  focus.title=this.selected?'Focus on '+this.selected:'Focus';
  focus.setAttribute('aria-label',focus.title);
 }
 focus(name){
  if(!this.agents.some(a=>a.name===name))return;
  this.mode='focus';this.syncMode();
  this.select(name);this.fit();
  document.getElementById('agent-search').value='';this.search();
 }
 search(){
  if(this.composing?.()){
   // Removed peers must stop being selectable even during composition.
   const available=new Set(this.agents.map(a=>a.name));
   for(const row of document.querySelectorAll('#agent-results .agent-result')){
    if(!available.has(targets.get(row)))row.remove();
   }
   return;
  }
  const input=document.getElementById('agent-search'),results=document.getElementById('agent-results');
  const query=folded(input.value);
  const scroll=results.scrollTop;
  const focus=results.contains(document.activeElement)?document.activeElement:null;
  const selected=targets.get(focus?.closest('.agent-result'));
  document.getElementById('search-clear').hidden=!query;
  results.hidden=!query;results.replaceChildren();if(!query)return;
  const matches=this.agents.filter(a=>OrreryPeople.matches(a,query));
  for(const a of matches){
   const row=document.createElement('div');row.className='agent-result';
   const open=document.createElement('button');open.type='button';open.className='agent-result-open';
   draw(open,a,query);
   open.onclick=()=>this.onOpen?.(a.name);
   const focus=document.createElement('button');focus.type='button';focus.className='agent-result-focus icon-button';
   focus.title='Focus on '+describe(a).label;focus.setAttribute('aria-label',focus.title);
   focus.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-focus"></use></svg>';
   focus.onclick=()=>{this.focus(a.name);document.querySelector('[data-mode=focus]').focus();};
   identify(row,a.name);row.append(open,focus);results.append(row);
  }
  const note=document.createElement('p');note.className='agent-search-note';note.setAttribute('role','status');
  if(selected){
   const row=Array.from(results.children).find(e=>targets.get(e)===selected);
   row?.querySelector(focus.matches('.agent-result-focus')?'.agent-result-focus':'.agent-result-open').focus({preventScroll:true});
  }
  results.scrollTop=scroll;
  note.textContent=!matches.length?(this.snapshot?.sources?.agents?.status==='unavailable'?'Agent roster unavailable':'No matching agents'):matches.length+' matching '+(matches.length===1?'agent':'agents');results.append(note);
 }
 dragNameLimit(width=this.viewport?.w??((typeof window!=='undefined'?window.innerWidth:0)||354)){
  const saved=this.params.DRAG_NAMES;
  if(typeof saved==='number'&&Number.isFinite(saved))return Math.max(DRAG_PARAMS.DRAG_NAMES.min,Math.min(DRAG_PARAMS.DRAG_NAMES.max,Math.round(saved)));
  return width<600?18:24;
 }
 dragRoleLimit(){
  const saved=this.params.DRAG_ROLES;
  if(typeof saved==='number'&&Number.isFinite(saved))return Math.max(DRAG_PARAMS.DRAG_ROLES.min,Math.min(DRAG_PARAMS.DRAG_ROLES.max,Math.round(saved)));
  return 30;
 }
 initControls(){
  const rows=document.getElementById('nctl-rows');
  const bindings=Object.fromEntries(Object.keys(core.defaults).map(k=>[k,{get:()=>this.params[k],set:v=>this.params[k]=v}]));
  const tuning=core.tuning(bindings),scrubbers=new Map();
  const dragFormat=v=>String(Math.round(v));
  const save=()=>{try{localStorage.setItem('orrery.mobile.network',JSON.stringify(this.params));}catch(_){}};
  this.syncControls=()=>{
   const multi=this.isMultiMachine();
   for(const row of rows.children){
    const k=row.dataset.p;
    if(!k)continue;
    if(DRAG_PARAMS[k]){
     const v=k==='DRAG_NAMES'?this.dragNameLimit():this.dragRoleLimit();
     row.querySelector('input').value=v;row.querySelector('.val').textContent=dragFormat(v);scrubbers.get(k)?.sync();
     continue;
    }
    const v=this.params[k];
    if(!tuning[k])continue;
    if(row.dataset.multimachine==='1')row.hidden=!multi;
    row.querySelector('input').value=v;row.querySelector('.val').textContent=tuning[k].fmt(v);scrubbers.get(k)?.sync();
   }
  };
  for(const[k,p]of Object.entries(core.parameters)){
   const row=document.createElement('div');row.className='st-row';row.dataset.p=k;
   if(p.multiMachine){row.dataset.multimachine='1';row.hidden=true;}
   const label=document.createElement('label');label.className='lab';label.htmlFor='net-'+k;label.textContent=p.label;
   const val=document.createElement('span');val.className='val';
   const input=document.createElement('input');input.type='range';input.id='net-'+k;input.min=p.min;input.max=p.max;input.step=p.step;input.setAttribute('aria-label',p.label);
   input.addEventListener('input',()=>{
    tuning[k].set(Number(input.value));this.syncControls();save();
    if(p.apply==='repaint'){
     this.separateFocusNodes();
     core.paint(this.map,this.elements,this.params.NSIZE);
     this.comets.placeCaptions();this.syncFocusNames();
     if(this.mode==='all')return;
    }
    if(p.apply==='rebuild')this.drawElements();
    this.hot=Math.max(this.hot,80);this.run();
   });
   const track=document.createElement('div');track.className='mobile-scrubber';track.append(input);
   row.append(label,val,track);rows.appendChild(row);
   scrubbers.set(k,window.OrrerySpawnControls?.mountScrubber(input,{formatValue:tuning[k].fmt,stops:[]}));
  }
  for(const[k,p]of Object.entries(DRAG_PARAMS)){
   const row=document.createElement('div');row.className='st-row';row.dataset.p=k;
   const label=document.createElement('label');label.className='lab';label.htmlFor='net-'+k;label.textContent=p.label;
   const val=document.createElement('span');val.className='val';
   const input=document.createElement('input');input.type='range';input.id='net-'+k;input.min=p.min;input.max=p.max;input.step=p.step;input.setAttribute('aria-label',p.label);
   input.addEventListener('input',()=>{
    this.params[k]=Math.max(p.min,Math.min(p.max,Math.round(Number(input.value))));
    for(const l of this.focusNames.values())l.droppedAt=-Infinity;
    this.syncControls();save();this.syncFocusNames();
   });
   const track=document.createElement('div');track.className='mobile-scrubber';track.append(input);
   row.append(label,val,track);rows.appendChild(row);
   scrubbers.set(k,window.OrrerySpawnControls?.mountScrubber(input,{formatValue:dragFormat,stops:[]}));
  }
  this.syncControls();
  document.getElementById('nc-reset').onclick=()=>{this.params=mobileDefaults();this.syncControls();save();this.drawElements();this.hot=150;this.run();};
  this.composing=bindSearch(document.getElementById('agent-search'),()=>this.search());
  document.getElementById('agent-search').addEventListener('keydown',event=>{if(event.key==='Escape'){event.target.value='';this.search();}else if(event.key==='ArrowDown'){event.preventDefault();document.querySelector('.agent-result-open')?.focus();}});
  document.getElementById('search-clear').onclick=()=>{const input=document.getElementById('agent-search');input.value='';this.search();input.focus();};
  document.querySelectorAll('[data-mode]').forEach(b=>b.onclick=()=>{
   if(!this.snapshot)return;
   this.cancelPointers();this.mode=b.dataset.mode;this.map.clear();this.layoutKey='';this.renderKey='';this.userView=false;
   this.syncMode();this.update(this.snapshot);
  });
 }
 initPointers(){
  const draggedNodes=this.draggedNodes,bgPointers=this.bgPointers;
  let bgPan=null,pinch=null,firstTouch=null;
  const panel=document.getElementById('graph-panel')||this.svg;
  const overlays='#orbit-sentence,#home-tabs,#home-more,#home-notice,body > header';
  const roots=[panel,...document.querySelectorAll(overlays)];
  const onGraph=target=>panel.contains(target)||(!panel.hidden&&target.closest?.(overlays));
  const listen=(type,fn,options=true)=>{
   for(const root of roots)root.addEventListener(type,fn,options);
  };
  // Include controls over the map, but leave single-finger scrolling and taps alone.
  const blockZoom=e=>{
   if(e.touches.length===2&&[...e.touches].every(t=>onGraph(t.target))&&!panel.classList.contains('wt-active'))e.preventDefault();
  };
  for(const type of ['touchstart','touchmove'])listen(type,blockZoom,{capture:true,passive:false});
  for(const type of ['pointerup','pointercancel'])listen(type,e=>{
   if(firstTouch?.id===e.pointerId)firstTouch=null;
  },true);
  const bgGeometry=()=>{const[a,b]=[...bgPointers.values()];return{d:Math.hypot(a.x-b.x,a.y-b.y),x:(a.x+b.x)/2,y:(a.y+b.y)/2};};
  const highlight=name=>{if(name!==this.highlighted)this.highlightLinks(name);};
  const capture=id=>{try{this.svg.setPointerCapture(id);}catch(_){}};
  this.cancelPointers=()=>{
   if(this.preview)this.applyView();
   bgPointers.clear();bgPan=pinch=firstTouch=null;
   this.releaseNode();highlight('');
  };
  listen('pointerdown',e=>{
   if(e.button!==0||!onGraph(e.target))return;
   if(this.preview)this.applyView();
   const inside=this.svg.contains(e.target);
   let joining=false;
   if(e.pointerType==='touch'&&!panel.classList.contains('wt-active')){
    // A removed control may never receive pointerup.
    if(e.isPrimary||!firstTouch)firstTouch={id:e.pointerId,x:e.clientX,y:e.clientY};
    else if(!pinch){
     const {id,x,y}=firstTouch;
     firstTouch=null;
     // A drag already underway keeps its independent second grab.
     if(!draggedNodes.get(id)?.moved){
      if(draggedNodes.has(id))this.releaseNode();
      if(!bgPointers.has(id))bgPointers.set(id,{x,y});
      capture(id);joining=true;
     }
    }
   }
   if(!inside&&!joining)return;
   const target=e.target.closest('.node'),nodeName=target?.dataset.name;
   // A touch's compatibility mousedown can hit a different node after rebuild.
   if(this.mode==='focus'&&nodeName&&nodeName!==this.selected)e.preventDefault();
   const grabbed=!joining&&nodeName&&!this.pickNode?this.map.get(nodeName):null;
   if(grabbed){
    if(this.isNodeDragged(nodeName))return;
    const wp=this.screenToWorld(e.clientX,e.clientY);
    grabbed.fixed=true;grabbed.vx=grabbed.vy=0;
    draggedNodes.set(e.pointerId,{
     name:nodeName,node:grabbed,
     startX:e.clientX,startY:e.clientY,moved:false,
     offsetX:grabbed.x-wp.x,offsetY:grabbed.y-wp.y,
    });
    capture(e.pointerId);
    if(draggedNodes.size===1&&bgPointers.size===0)highlight(nodeName);
    return;
   }
   const hit=e.target.closest('.edge-hit');
   const edge=hit?.dataset.kind==='comm'?[hit.dataset.s,hit.dataset.t]:null;
   bgPointers.set(e.pointerId,{x:e.clientX,y:e.clientY,startX:e.clientX,startY:e.clientY,node:nodeName||'',edge,moved:false});
   capture(e.pointerId);
   if(bgPointers.size===2){
    const g=bgGeometry(),r=this.svg.getBoundingClientRect();
    pinch={r,d:g.d,k:this.view.k,wx:this.view.vx+(g.x-r.left)/this.view.k,wy:this.view.vy+(g.y-r.top)/this.view.k};
    bgPan=null;this.userView=true;
    if(!draggedNodes.size)highlight('');
    return;
   }
   if(bgPointers.size!==1)return;
   bgPan={id:e.pointerId,x:e.clientX,y:e.clientY,vx:this.view.vx,vy:this.view.vy,node:nodeName||'',edge,moved:false};
   if(!draggedNodes.size)highlight(nodeName||'');
  },true);
  this.svg.addEventListener('pointermove',e=>{
   const held=draggedNodes.get(e.pointerId);
   if(held){
    const dx=e.clientX-held.startX,dy=e.clientY-held.startY;
    if(!held.moved&&Math.hypot(dx,dy)<=5)return;
    held.moved=true;this.userView=true;
    const node=this.map.get(held.name)||held.node;
    if(!node||!this.map.has(held.name))return;
    held.node=node;
    this.syncDragState();
    if(draggedNodes.size===1&&bgPointers.size===0)highlight(held.name);
    const wp=this.screenToWorld(e.clientX,e.clientY);
    delete node._roleShift;
    node.fixed=true;node.x=wp.x+held.offsetX;node.y=wp.y+held.offsetY;node.vx=node.vy=0;
    this.separateFocusNodes();
    core.paint(this.map,this.elements,this.params.NSIZE);
    this.placeFocusNames();
    this.hot=Math.max(this.hot,40);this.run();
    return;
   }
   const bg=bgPointers.get(e.pointerId);
   if(!bg){
    if(!draggedNodes.size&&!bgPointers.size&&e.pointerType==='mouse')highlight(e.target.closest('.node')?.dataset.name||'');
    return;
   }
   bg.x=e.clientX;bg.y=e.clientY;
   if(pinch&&bgPointers.size===2){
    const g=bgGeometry(),r=pinch.r,k=Math.max(.3,Math.min(4,pinch.k*g.d/(pinch.d||1)));
    this.moveView({k,vx:pinch.wx-(g.x-r.left)/k,vy:pinch.wy-(g.y-r.top)/k},e.pointerType==='touch');return;
   }
   if(!bgPan||e.pointerId!==bgPan.id)return;
   const dx=e.clientX-bgPan.x,dy=e.clientY-bgPan.y;
   if(!bgPan.moved&&Math.hypot(dx,dy)<=5)return;
   bgPan.moved=true;this.userView=true;
   const k=this.view.k;
   this.moveView({k,vx:bgPan.vx-dx/k,vy:bgPan.vy-dy/k},e.pointerType==='touch');
  });
  const end=e=>{
   const held=draggedNodes.get(e.pointerId);
   if(held){
    this.pointerEnded=performance.now();
    draggedNodes.delete(e.pointerId);
    const node=this.map.get(held.name)||held.node;
    if(node)node.fixed=false;
    this.syncDragState();
    if(held.moved){this.hot=Math.max(this.hot,40);this.run();}
    if(!draggedNodes.size&&!bgPointers.size){
     const hovered=e.pointerType==='mouse'&&e.type==='pointerup'?
      document.elementFromPoint(e.clientX,e.clientY)?.closest('#gsvg .node')?.dataset.name:'';
     highlight(hovered||'');
    }
    if(!held.moved&&e.type==='pointerup')this.activateNode(held.name);
    return;
   }
   if(!bgPointers.has(e.pointerId))return;
   if(this.preview)this.applyView();
   this.pointerEnded=performance.now();bgPointers.delete(e.pointerId);
   if(pinch){if(bgPointers.size<2){pinch=null;bgPan=null;}return;}
   if(!bgPan||bgPan.id!==e.pointerId)return;
   const old=bgPan;bgPan=null;
   if(!draggedNodes.size&&!bgPointers.size){
    const hovered=e.pointerType==='mouse'&&e.type==='pointerup'?
     document.elementFromPoint(e.clientX,e.clientY)?.closest('#gsvg .node')?.dataset.name:'';
    highlight(hovered||'');
   }
   if(old.moved||e.type!=='pointerup')return;
   if(old.node)this.activateNode(old.node);
   else if(old.edge)this.onMailPair?.(...old.edge);
   else this.onEmptyTap?.();
  };
  for(const type of ['pointerup','pointercancel','lostpointercapture'])this.svg.addEventListener(type,end);
  this.svg.addEventListener('pointerleave',()=>{if(!draggedNodes.size&&!bgPointers.size)highlight('');});
  this.svg.addEventListener('wheel',e=>{e.preventDefault();this.zoom(e.deltaY<0?1.15:1/1.15);},{passive:false});
  window.addEventListener('resize',()=>{
   // The browser fires this before the ResizeObserver callback, so drop the
   // cached box here or applyView() reads the pre-rotation size.
   this.rect=null;
   const prev=this.viewport;
   this.applyView();
   if(this.snapshot&&prev&&(prev.w!==this.viewport.w||prev.h!==this.viewport.h)){
    this.hot=Math.max(this.hot,60);this.run();
   }
  });
 }

}
window.OrreryMobileNetwork=NetworkView;
})();
