/* Mobile viewport/selection adapter. Drawing, forces and tuning use PC core. */
(function(){
'use strict';
const core=window.OrreryNetworkCore;
const compare=(a,b)=>a<b?-1:a>b?1:0;
const edgeKey=({source,target,kind,source_agent_id,target_agent_id})=>
 JSON.stringify([source,target,kind,source_agent_id,target_agent_id]);
const ringAgentKey=agent=>agent.mail_agent_id?`${agent.mail_instance_id}:${agent.mail_agent_id}`:agent.name;
const NAME_WIDTH=154,NAME_HEIGHT=22;
class NetworkView{
 constructor(onSelect,onMailPair,onOpen,onPeerUpdate){
  this.svg=document.getElementById('gsvg');this.net=document.getElementById('net');
  this.map=new Map();this.elements={node:new Map(),edge:[],badge:[]};this.edges=[];this.spawn=[];
  this.params={...core.defaults};this.mode='focus';this.selected='';this.agents=[];
  this.view={vx:0,vy:0,k:1};this.raf=0;this.hot=0;this.userView=false;this.onSelect=onSelect;this.onMailPair=onMailPair;this.pointerEnded=-Infinity;
  this.reduced=matchMedia('(prefers-reduced-motion:reduce)').matches;
  this.highlighted='';this.dragged='';
  this.peerSnap=null;this.peerFetchedAt=0;this.peerPending=false;this.graphSpawn=[];
  this.onOpen=onOpen;this.onPeerUpdate=onPeerUpdate;
  this.nameLayer=core.svgEl('g',{'aria-hidden':'true','pointer-events':'none',class:'focus-name-badges'});
  this.focusNames=new Map();
  try{
   const saved=JSON.parse(localStorage.getItem('orrery.mobile.network')||'{}');
   for(const[k,p]of Object.entries(core.parameters))if(typeof saved[k]==='number'&&Number.isFinite(saved[k]))this.params[k]=Math.max(p.min,Math.min(p.max,saved[k]));
  }catch(_){}
  core.createDefs(this.svg);this.initControls();this.initPointers();
  this.comets=new window.OrreryMobileComets.MailComets(this);
 }
 dimensions(){const r=this.svg.getBoundingClientRect();return {w:r.width||354,h:r.height||350};}
 world(size=this.map.size){
  if(this.mode==='all')return {w:1050,h:850};
  const scale=Math.max(1,Math.sqrt(size/18));
  return {w:600*scale,h:480*scale};
 }
 pollPeerSnapshot(force=false){
  if(this.peerPending||(!force&&Date.now()-this.peerFetchedAt<5000)||typeof fetch!=='function')return;
  this.peerPending=true;this.peerFetchedAt=Date.now();
  fetch('/view/peer-snapshot',{cache:'no-store',credentials:'same-origin',referrerPolicy:'no-referrer'}).then(r=>r.ok?r.json():undefined).catch(()=>undefined).then(snap=>{
   this.peerPending=false;
   if(snap===undefined){this.peerFetchedAt=0;return;}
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
  this.snapshot=snapshot;this.pollPeerSnapshot();
  const merged=core.mergePeerSnapshot(snapshot.agents,snapshot.graph.edges,snapshot.graph.spawn,this.peerSnap);
  this.agents=merged.nodes;this.graphSpawn=merged.spawn;
  if(!this.agents.some(a=>a.name===this.selected)){
   this.selected=this.agents.find(a=>a.running)?.name||this.agents[0]?.name||'';this.userView=false;
  }
  const roster=[...this.agents].sort((a,b)=>compare(a.name,b.name));
  const searchKey=JSON.stringify(roster.map(a=>[a.name,a.role]));
  if(searchKey!==this.searchKey){this.searchKey=searchKey;this.search();}
  // Upstream sorts Mail edges by count. Use a stable topology order so even
  // a change that moves a row to the top can keep the existing SVG elements.
  const mail=merged.edges.map(edge=>[edgeKey(edge),edge]).sort(([a],[b])=>compare(a,b));
  this.mail=mail.map(([,edge])=>edge);
  const layoutKey=JSON.stringify([this.mode,this.mode==='focus'?this.selected:'',roster.map(a=>a.name),
   roster.map(a=>a.machineId||''),mail.map(([key])=>key),this.graphSpawn]);
  const renderKey=JSON.stringify(roster.map(a=>[a.name,a.displayName||'',a.machineId||'',a.machineName||'',a.machineGlyph||'',a.machineGlyphId||'',a.machineEmoji||'',a.machineColor||'',a.machineTone||'',a.isRemote?1:0,
   a.role,a.provider,a.model,a.program||'',a.locality,a.running,a.retired,a.state,a.act_state,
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
  this.comets.update(snapshot);
  this.selection();
  const mailStatus=this.snapshot.sources.mail.status;
  const rosterSources=[this.snapshot.sources.agents,this.snapshot.sources.graph];
  const rosterObserved=rosterSources.some(s=>s.observed_at!==null&&s.status!=='unavailable');
  const rosterFresh=rosterSources.every(s=>s.status==='available');
  const prefix=mailStatus==='unavailable'?'Mail unavailable · ':!rosterFresh||mailStatus==='stale'?'Last known · ':'';
  document.getElementById('netinfo').textContent=!rosterObserved?'Agent roster unavailable':prefix+this.map.size+' / '+this.agents.length+' agents · '+this.edges.length+' Mail links'+(this.snapshot.timeline.edges_truncated?' · truncated':'');
 }
 visibleMail(){return this.mail.filter(({source,target})=>this.map.has(source)&&this.map.has(target));}
 metadata(a){
  return {provider:a.provider,model:a.model,model_raw:a.model_raw||'',program:a.program||'',locality:a.locality,running:a.running===true,retired:a.retired,
   state:a.state,present:a.retired!==true&&!['gone','unknown','finished','retired'].includes(a.state),actState:a.act_state,ctxUsed:a.ctx_used,roleLabel:a.role||'',
   displayName:a.displayName||'',machineId:a.machineId||'',machineName:a.machineName||'',machineGlyph:a.machineGlyph||'',machineGlyphId:a.machineGlyphId||'',machineEmoji:a.machineEmoji||null,machineColor:a.machineColor||'',machineTone:a.machineTone||'',isRemote:a.isRemote===true,
   decodeTps:Number.isFinite(a.decode_tps)?a.decode_tps:null,ringAgentKey:ringAgentKey(a)};
 }
 // Match the desktop 4–256 tok/s log curve for spin and glow.
 paintDecodeRing(node,g){
  const measured=g.actState==='work'&&Number.isFinite(g.decodeTps)&&g.decodeTps>0;
  const u=measured?Math.min(1,Math.max(0,Math.log2(g.decodeTps/4)/6)):0;
  const spin=measured?(4.60-4.10*u).toFixed(2)+'s':'';
  const ring=spin!==node.style.getPropertyValue('--decode-spin')?node.querySelector('.motion-ring'):null;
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

  if(!Number.isFinite(time)||!Number.isFinite(oldDuration)||oldDuration<=0)return;
  // Flush the new CSS timing and keep the same fraction of the rotation.
  if(!ring.getAnimations().includes(animation))return;
  const newDuration=animation.effect.getTiming().duration;
  if(Number.isFinite(newDuration)&&newDuration>0&&newDuration!==oldDuration){
   animation.currentTime=time*newDuration/oldDuration;
  }
 }
 refreshMetadata(){
  const agents=new Map(this.agents.map(a=>[a.name,a]));let restack=false,workingRedrawn=false,cloudChanged=false;
  const priorPhases=this.captureWorkingRingPhases();
  for(const[name,g]of this.map){
   const meta=this.metadata(agents.get(name));
   if(!Object.keys(meta).some(key=>g[key]!==meta[key]))continue;
   const decodeOnly=Object.keys(meta).every(key=>g[key]===meta[key]||key==='decodeTps');
   restack=restack||['running','retired','state','actState'].some(key=>g[key]!==meta[key]);
   cloudChanged=cloudChanged||['machineName','machineGlyph','machineGlyphId','machineEmoji','machineColor','machineTone'].some(key=>g[key]!==meta[key]);
   Object.assign(g,meta);
   if(cloudChanged)continue;
   const entry=this.elements.node.get(name);
   // A decode-speed tick must not replace the <g>: replacing it would reset
   // the layout phase and restart the ring animation from zero.
   if(decodeOnly){this.paintDecodeRing(entry.grp,g);continue;}
   const node=this.renderNode(name,g);
   workingRedrawn=workingRedrawn||node.classList.contains('act-work');
   const focused=entry.grp===document.activeElement;
   entry.grp.replaceWith(node);entry.grp=node;if(focused)node.focus({preventScroll:true});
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
  core.paint(this.map,this.elements,this.params.NSIZE);
  if(restack||workingRedrawn)this.syncWorkingRings(priorPhases);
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
  return this.mode==='focus'&&(this.view.k<.75||
   this.crowdedFocus()&&this.portraitSpacing()*this.view.k<60);
 }
 syncFocusNames(){
  const compact=this.compactFocus();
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
  const {k,vx}=this.view,radius=this.portraitRadius()*k;
  for(const [name,label] of this.focusNames){
   const node=this.map.get(name);
   if(!node)continue;
   const screenX=(node.x-vx)*k;
   const width=this.viewport?.w??this.dimensions().w;
   const left=Math.max(4,Math.min(width-NAME_WIDTH-4,screenX-NAME_WIDTH/2));
   label.setAttribute('x',left-screenX);
   label.setAttribute('y',name===this.selected?-radius-NAME_HEIGHT-4:radius+4);
   label.setAttribute('transform',`translate(${node.x} ${node.y}) scale(${1/k})`);
  }
 }
 captureWorkingRingPhases(){
  const phases=new Map();
  for(const animation of this.svg.getAnimations?.({subtree:true})||[]){
   if(animation.animationName!=='motion-spin')continue;
   const effect=animation.effect;
   const agent=effect?.target?.parentElement?.dataset.ringAgentKey;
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
   const node=effect?.target?.parentElement;
   const agent=node?.dataset.ringAgentKey;
   if(!agent)continue;
   const prior=priorPhases.get(agent);
   if(prior){
    // In-place speed changes have already been handled by paintDecodeRing.
    if(prior.animation===animation)continue;
    const duration=effect.getTiming().duration;
    if(Number.isFinite(duration)&&duration>0)animation.currentTime=prior.phase*duration;
   }else if(!node.style.getPropertyValue('--decode-spin')&&animation.startTime!==0){
    animation.startTime=0;
   }
  }
 }
 rebuild(){
  if(!this.snapshot)return;
  const agents=new Map(this.agents.map(a=>[a.name,a]));
  let names=[...agents.keys()];
  if(this.mode==='focus'){
   // Desktop Network defaults to two undirected Mail/lineage hops.
   const neighbors=new Map(names.map(name=>[name,new Set()]));
   for(const {source,target} of [...this.mail,...this.graphSpawn]){
    if(!agents.has(source)||!agents.has(target))continue;
    neighbors.get(source).add(target);neighbors.get(target).add(source);
   }
   const direct=neighbors.get(this.selected)||[];
   const focus=new Set([this.selected,...direct].filter(Boolean));
   for(const peer of direct)for(const name of neighbors.get(peer))focus.add(name);
   names=[...focus];
  }
  const keep=new Set(names),old=this.map,world=this.world(names.length);
  this.map=new Map();
  names.forEach((n,i)=>{
   const a=agents.get(n);if(!a)return;
   const prev=old.get(n),theta=i*2.3999632297,rad=35+Math.sqrt(i)*17;
   const baseX=a.machineId?(a.isRemote?world.w*0.70:world.w*0.30):world.w/2;
   this.map.set(n,{x:prev?.x??baseX+Math.cos(theta)*rad,y:prev?.y??world.h/2+Math.sin(theta)*rad,vx:0,vy:0,fixed:n===this.dragged,
    ...this.metadata(a),deg:0});
  });
  if(this.dragged&&!this.map.has(this.dragged))this.releaseNode();
  this.edges=this.visibleMail();
  this.spawn=this.graphSpawn.filter(e=>keep.has(e.source)&&keep.has(e.target));
  for(const e of this.edges){this.map.get(e.source).deg++;this.map.get(e.target).deg++;}
  this.net.classList.toggle('all-scope',this.mode==='all');this.net.classList.toggle('dense',this.map.size>300);
  this.drawElements();this.hot=150;this.run();
  if(!this.map.size)this.fit();
 }
 renderNode(name,g){
    const node=window.OrreryNetworkNode.render(name,{...g,annot:g.roleLabel?{role:g.roleLabel}:null},{selected:name===this.selected,avatar:n=>n});
    const hit=document.createElementNS('http://www.w3.org/2000/svg','circle');hit.setAttribute('class','mobile-node-hit');hit.setAttribute('r','24');node.prepend(hit);
    const label=g.displayName||name;
    node.setAttribute('tabindex','0');node.setAttribute('role','button');
    node.setAttribute('aria-label',(this.mode==='focus'&&name!==this.selected?'Focus on ':'Open Reader for ')+label+(g.roleLabel?' · '+g.roleLabel:''));
    node.addEventListener('keydown',event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();this.activateNode(name,{keyboard:true});}});
    // The mobile PNG endpoint already resolves custom/science fallback. Use
    // initials on decode failure instead of retrying the PC hi-resolution URL.
    const original=node.querySelector('.pimg');
    if(original){const img=original.cloneNode(true);original.replaceWith(img);img.addEventListener('error',()=>{
     img.remove();const text=document.createElementNS('http://www.w3.org/2000/svg','text');text.setAttribute('text-anchor','middle');text.setAttribute('dominant-baseline','central');text.setAttribute('class','portrait-initials');text.textContent=label.slice(0,2);node.appendChild(text);
    });}
    node.dataset.name=name;node.dataset.ringAgentKey=g.ringAgentKey;
    this.paintDecodeRing(node,g);return node;
 }
 drawElements(){
  const priorPhases=this.captureWorkingRingPhases();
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
  for(const [node,{grp}] of this.elements.node){
   grp.classList.toggle('hl',adjacent.has(node));
  }
  for(const {tx,s,t} of this.elements.badge)tx.classList.toggle('hl',Boolean(selected&&(s===selected||t===selected)));
  this.net.classList.toggle('focus',Boolean(selected));
  this.syncFocusNames();
 }
 releaseNode(){
  const grabbed=this.map.get(this.dragged);if(grabbed){grabbed.fixed=false;this.hot=Math.max(this.hot,40);}
  this.dragged='';
  this.net.classList.remove('node-dragging');
 }
 run(){
  if(this.raf||document.hidden||document.getElementById('graph-panel').hidden)return;
  let settled=0,first=true;
  const frame=()=>{
   const dragging=Boolean(this.dragged),cool=dragging?1:this.hot<30?.70:this.hot<60?.90:1;let move=0;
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
   if(!this.userView&&(this.hot%6===0||settled>=5))this.fit();
   if(dragging||this.hot>0&&settled<5)this.raf=requestAnimationFrame(frame);
   else{this.raf=0;if(!this.userView)this.fit();}
  };
  this.raf=requestAnimationFrame(frame);
 }
 pause(){this.cancelPointers();if(this.raf)cancelAnimationFrame(this.raf);this.raf=0;this.comets.pause();}
 fit(){
  const options=this.mode==='focus'
   ?{pad:this.portraitRadius(),insetX:this.crowdedFocus()?14:28,insetY:64}:undefined;
  const view=core.fit(this.map,this.dimensions(),options);
  if(view)this.view=view;
  this.applyView();
 }
 applyView(){
  const {w,h}=this.dimensions(),v=this.view;
  this.viewport={w,h};
  this.svg.setAttribute('viewBox',`${v.vx.toFixed(2)} ${v.vy.toFixed(2)} ${(w/v.k).toFixed(2)} ${(h/v.k).toFixed(2)}`);
  this.comets.placeCaptions();
  this.syncFocusNames();
  document.getElementById('zoom-label').textContent=Math.round(v.k*100)+'%';
  this.net.classList.toggle('overview',v.k<.75);
 }
 zoom(factor){
  const d=this.dimensions(),v=this.view,cx=v.vx+d.w/v.k/2,cy=v.vy+d.h/v.k/2;
  v.k=Math.max(.3,Math.min(4,v.k*factor));v.vx=cx-d.w/v.k/2;v.vy=cy-d.h/v.k/2;
  this.userView=true;this.applyView();
 }
 activateNode(name,{keyboard=false}={}){
  if(this.pickNode){this.pickNode(name);return;}
  if(this.mode==='focus'&&name!==this.selected){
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
  const input=document.getElementById('agent-search'),results=document.getElementById('agent-results');
  const query=input.value.trim().toLocaleLowerCase();
  document.getElementById('search-clear').hidden=!query;
  results.hidden=!query;results.replaceChildren();if(!query)return;
  const matches=this.agents.filter(a=>(a.name+' '+(a.role||'')).toLocaleLowerCase().includes(query));
  for(const a of matches.slice(0,12)){
   const row=document.createElement('div');row.className='agent-result';
   const open=document.createElement('button');open.type='button';open.className='agent-result-open';
   const name=document.createElement('strong');name.textContent=a.name;
   open.append(name);
   if(a.role){
    const role=document.createElement('span');role.textContent=a.role;open.append(role);
   }
   if(a.isRemote&&a.machineName&&core.machineBadgeNode){
    open.append(core.machineBadgeNode({name:a.machineName,glyph:a.machineGlyph,glyph_id:a.machineGlyphId,emoji:a.machineEmoji,color:a.machineColor,tone_token:a.machineTone},false));
   }
   open.onclick=()=>this.onOpen?.(a.name);
   const focus=document.createElement('button');focus.type='button';focus.className='agent-result-focus icon-button';
   focus.title='Focus on '+a.name;focus.setAttribute('aria-label',focus.title);
   focus.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-focus"></use></svg>';
   focus.onclick=()=>{this.focus(a.name);document.querySelector('[data-mode=focus]').focus();};
   row.append(open,focus);results.append(row);
  }
  const note=document.createElement('p');note.className='agent-search-note';note.setAttribute('role','status');
  note.textContent=!matches.length?'No matching agents':matches.length>12?'Showing 12 of '+matches.length+' · keep typing to narrow your search':matches.length+' matching '+(matches.length===1?'agent':'agents');results.append(note);
 }
 initControls(){
  const rows=document.getElementById('nctl-rows');
  const bindings=Object.fromEntries(Object.keys(core.defaults).map(k=>[k,{get:()=>this.params[k],set:v=>this.params[k]=v}]));
  const tuning=core.tuning(bindings),scrubbers=new Map();
  const save=()=>{try{localStorage.setItem('orrery.mobile.network',JSON.stringify(this.params));}catch(_){}};
  this.syncControls=()=>{
   const multi=this.isMultiMachine();
   for(const row of rows.children){
    const k=row.dataset.p,v=this.params[k];
    if(!k||!tuning[k])continue;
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
  this.syncControls();
  document.getElementById('nc-reset').onclick=()=>{this.params={...core.defaults};this.syncControls();save();this.drawElements();this.hot=150;this.run();};
  document.getElementById('agent-search').addEventListener('input',()=>this.search());
  document.getElementById('agent-search').addEventListener('keydown',event=>{if(event.key==='Escape'){event.target.value='';this.search();}else if(event.key==='ArrowDown'){event.preventDefault();document.querySelector('.agent-result-open')?.focus();}});
  document.getElementById('search-clear').onclick=()=>{const input=document.getElementById('agent-search');input.value='';this.search();input.focus();};
  document.querySelectorAll('[data-mode]').forEach(b=>b.onclick=()=>{
   if(!this.snapshot)return;
   this.cancelPointers();this.mode=b.dataset.mode;this.map.clear();this.layoutKey='';this.renderKey='';this.userView=false;
   this.syncMode();this.update(this.snapshot);
  });
 }
 initPointers(){
  const points=new Map();let pan=null,pinch=null;
  const geometry=()=>{const[a,b]=[...points.values()];return{d:Math.hypot(a.x-b.x,a.y-b.y),x:(a.x+b.x)/2,y:(a.y+b.y)/2};};
  const highlight=name=>{if(name!==this.highlighted)this.highlightLinks(name);};
  this.cancelPointers=()=>{
   if(pan?.grab&&!pan.moved)this.userView=pan.camera;
   points.clear();pan=pinch=null;
   this.releaseNode();highlight('');
  };
  this.svg.addEventListener('pointerdown',e=>{
   if(e.button!==0)return;
   const target=e.target.closest('.node'),node=target?.dataset.name;
   // A touch's compatibility mousedown can hit a different node after rebuild.
   if(this.mode==='focus'&&node&&node!==this.selected)e.preventDefault();
   points.set(e.pointerId,{x:e.clientX,y:e.clientY});this.svg.setPointerCapture(e.pointerId);
   if(points.size===2){
    const g=geometry(),r=this.svg.getBoundingClientRect();
    pinch={d:g.d,k:this.view.k,wx:this.view.vx+(g.x-r.left)/this.view.k,wy:this.view.vy+(g.y-r.top)/this.view.k};
    pan=null;this.userView=true;this.releaseNode();highlight('');return;
   }
   if(points.size!==1)return;
   const hit=e.target.closest('.edge-hit'),grabbed=node&&!this.pickNode?this.map.get(node):null;
   pan={id:e.pointerId,x:e.clientX,y:e.clientY,vx:this.view.vx,vy:this.view.vy,node,camera:this.userView,
    grab:grabbed?{x:grabbed.x,y:grabbed.y}:null,edge:hit?.dataset.kind==='comm'?[hit.dataset.s,hit.dataset.t]:null,moved:false};
   if(grabbed)this.userView=true;
   highlight(node||'');
  });
  this.svg.addEventListener('pointermove',e=>{
   if(!points.has(e.pointerId)){
    if(!points.size&&e.pointerType==='mouse')highlight(e.target.closest('.node')?.dataset.name||'');
    return;
   }
   points.set(e.pointerId,{x:e.clientX,y:e.clientY});
   if(pinch&&points.size===2){
    const g=geometry(),r=this.svg.getBoundingClientRect(),k=Math.max(.3,Math.min(4,pinch.k*g.d/(pinch.d||1)));
    this.view={k,vx:pinch.wx-(g.x-r.left)/k,vy:pinch.wy-(g.y-r.top)/k};this.userView=true;this.applyView();return;
   }
   if(!pan||e.pointerId!==pan.id)return;
   const dx=e.clientX-pan.x,dy=e.clientY-pan.y;
   if(!pan.moved&&Math.hypot(dx,dy)<=5)return;
   pan.moved=true;this.userView=true;
   if(pan.grab){
    const grabbed=this.map.get(pan.node);if(!grabbed)return;
    if(this.dragged!==pan.node){
     this.dragged=pan.node;this.net.classList.add('node-dragging');highlight(pan.node);
    }
    grabbed.fixed=true;
    grabbed.x=pan.grab.x+dx/this.view.k;grabbed.y=pan.grab.y+dy/this.view.k;grabbed.vx=grabbed.vy=0;
    this.separateFocusNodes();
    core.paint(this.map,this.elements,this.params.NSIZE);
    this.placeFocusNames();
    this.hot=Math.max(this.hot,40);this.run();
   }else{
    this.view.vx=pan.vx-dx/this.view.k;this.view.vy=pan.vy-dy/this.view.k;this.applyView();
   }
  });
  const end=e=>{
   if(!points.has(e.pointerId))return;
   this.pointerEnded=performance.now();points.delete(e.pointerId);
   if(pinch){if(points.size<2){pinch=null;pan=null;}return;}
   if(!pan||pan.id!==e.pointerId)return;
   const old=pan;pan=null;
   if(old.grab&&!old.moved)this.userView=old.camera;
   this.releaseNode();
   const hovered=e.pointerType==='mouse'&&e.type==='pointerup'?
    document.elementFromPoint(e.clientX,e.clientY)?.closest('#gsvg .node')?.dataset.name:'';
   highlight(hovered||'');
   if(old.moved||e.type!=='pointerup')return;
   if(old.node)this.activateNode(old.node);
   else if(old.edge)this.onMailPair?.(...old.edge);
  };
  for(const type of ['pointerup','pointercancel','lostpointercapture'])this.svg.addEventListener(type,end);
  this.svg.addEventListener('pointerleave',()=>{if(!points.size)highlight('');});
  this.svg.addEventListener('wheel',e=>{e.preventDefault();this.zoom(e.deltaY<0?1.15:1/1.15);},{passive:false});
  window.addEventListener('resize',()=>this.applyView());
 }

}
window.OrreryMobileNetwork=NetworkView;
})();
