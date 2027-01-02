/* View-only reader: bounded Activity previews, explicit full-message disclosure, no offline bodies. */
(function(){
'use strict';
// Keep IME candidate keys out of shortcuts in both the shell and Reader panes.
window.addEventListener('keydown',event=>{
 if(!event.isComposing||!['Escape','Enter','ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(event.key))return;
 event.stopPropagation();
 // Chromium clears search fields and cancels dialogs. Let Safari cancel its IME.
 if(event.key==='Escape'&&navigator.userAgent.includes('Chrome/'))event.preventDefault();
},true);
if(location.pathname==='/reader-pane'){
 const parentView=window.OrreryMobilePane?.parent;
 if(parentView){
  for(const key of ['AGENTSTACK_DEMO','OrreryMobileAgent','OrreryMobileIdentity','OrreryMobileProfile','OrreryMobileWindow'])window[key]=parentView[key];
 }
 return;
}
window.AGENTSTACK_DSH_ENABLED=true;
const $=s=>document.querySelector(s),node=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;};
const graphToolFocus=()=>($('#home-more').offsetWidth?$('#home-more'):$('.goo-trigger')||$('#graph-search-toggle')).focus({preventScroll:true});
function icon(name){
 const namespace='http://www.w3.org/2000/svg';
 const svg=document.createElementNS(namespace,'svg'),use=document.createElementNS(namespace,'use');
 svg.setAttribute('class','mobile-icon');svg.setAttribute('aria-hidden','true');use.setAttribute('href','#icon-'+name);svg.append(use);
 return svg;
}
const tabletView=matchMedia('(min-width: 740px) and (min-height: 540px)');
let readingView='graph',tabletLayout=tabletView.matches;
let snapshot=null,kind='all',agentFilter='',desiredWindow='day',timer=0,active=null,pending=false,receivedAt=0,lastNotices=[];
let lastRosterObserved=false,lastRosterFresh=false;
const UI_VER_RE=/^[0-9a-f]{12}$/,UI_GUARD_PREFIX='orrery-ui-guard:';
const initialUiVersion=(()=>{const v=document.querySelector?.('meta[name="orrery-ui-version"]')?.getAttribute('content')||'';return UI_VER_RE.test(v)?v:'';})();
let updateBar=null,updateBarObserver=null,dismissedUiVersion='';
function readUiGuard(){try{const r=window.name||'';return r.startsWith(UI_GUARD_PREFIX)?r.slice(UI_GUARD_PREFIX.length):'';}catch(_){return '';}}
function writeUiGuard(v){try{const r=window.name||'';if(r&&!r.startsWith(UI_GUARD_PREFIX))return false;const n=v?UI_GUARD_PREFIX+v:'';window.name=n;return window.name===n;}catch(_){return false;}}
function hasPendingWork(){return Boolean(window.OrreryStickers?.pending?.()||window.OrreryMobileTerminal?.switchPending?.());}
function hasUnsentLoss(){return Boolean(hasPendingWork()||document.querySelector('#terminal-text')?.value?.trim()||document.querySelector('#spawn-task')?.value?.trim()||window.OrreryMobileDocComments?.hasUnsentDraft?.());}
function computerState(){
 const states=[window.OrreryMobileTerminal?.computerState?.()];
 for(const frame of document.querySelectorAll('iframe[src^="/reader-pane"]')){
  const pane=frame.contentWindow;
  states.push(pane?.OrreryMobileTerminal?.computerState?.());
  if(pane?.OrreryMobileDocComments?.hasUnsentDraft?.())states.push('draft');
 }
 return states.every(s=>s==='clear')&&!hasUnsentLoss()&&!window.orreryLaunching?.()?'clear':'draft';
}
// Only the native app calls bind. The page never receives the other saved addresses.
const computerRequested=window.OrreryComputers?.requested;
window.OrreryComputers={state:computerState,bind(){
 const bar=$('.mobile-header-actions');
 if(!bar||$('#switch-computer'))return;
 const button=node('button','icon-button');button.id='switch-computer';button.type='button';
 button.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-launch-computer"/></svg>';
 button.onclick=()=>{
  const anchor=document.querySelector('[data-home=computer]');
  const r=(anchor?.offsetWidth?anchor:button).getBoundingClientRect();
  window.prompt('orrery:computers',JSON.stringify({right:(innerWidth-r.x-r.width/2)/innerWidth,
   top:r.bottom/innerHeight,theme:document.documentElement.dataset.colorTheme}));
 };
 bar.prepend(button);
 const html=document.documentElement;
 button.title='Switch computer · '+location.hostname.split('.')[0];
 button.setAttribute('aria-label',button.title);
 function label(){
  const mask=window.OrreryDemo?.on||html.dataset.demo==='on'||['pending','failed'].includes(html.dataset.demoSync);
  window.prompt('orrery:maskComputers',mask?'on':'off');
 }
 new MutationObserver(label).observe(html,{attributes:true,attributeFilter:['data-demo','data-demo-sync']});
 label();
}};
if(computerRequested)window.OrreryComputers.bind();
function isSafeAutoReload(){
 if(document.hidden||document.querySelector('dialog[open],.workspace-card')||hasPendingWork())return false;
 if(document.querySelector('#settings')?.hidden===false||document.activeElement?.matches?.('input,textarea,[contenteditable]')||document.querySelector('#spawn-task')?.value?.trim())return false;
 try{if(window.getSelection?.()?.isCollapsed===false)return false;}catch(_){}
 return true;
}
function placeUpdateBar(){
 if(!updateBar)return;
 // Modal order survives blur and can differ from DOM order.
 const host=window.OrreryMobileBack.topDialog()||document.body;
 if(updateBar.parentElement!==host)host.append(updateBar);
 try{
  if(updateBar.showPopover&&updateBar.matches(':popover-open'))updateBar.hidePopover();
  updateBar.showPopover?.();
 }catch(_){}
}
document.addEventListener('toggle',event=>{
 if(updateBar&&event.target!==updateBar&&event.newState==='open'&&event.target.hasAttribute('popover'))placeUpdateBar();
},true);
function reloadFromBar(version){
 if(document.querySelector('dialog.sticker-deck[open]'))history.replaceState(history.state,'',location.pathname+location.search+'#stickers');
 else if(document.querySelector('#terminal-sheet[open]')){
  const n=window.OrreryMobileTerminal?.current?.()||'';
  let writable=false;try{sessionStorage.setItem('orrery-p','1');writable=sessionStorage.getItem('orrery-p')==='1';sessionStorage.removeItem('orrery-p');}catch(_){}
  if(!writable&&/^[A-Za-z][A-Za-z0-9_-]{0,95}$/.test(n))history.replaceState(history.state,'',location.pathname+location.search+'#notify='+n);
 }
 writeUiGuard(version);window.location.reload();
}
function hideUpdateBar(){
 delete document.documentElement.dataset.uiUpdate;
 updateBarObserver?.disconnect();updateBarObserver=null;
 if(updateBar){try{if(updateBar.matches?.(':popover-open'))updateBar.hidePopover();}catch(_){}updateBar.remove();updateBar=null;}
}
function showUpdateBar(version){
 if(dismissedUiVersion===version)return;
 if(!updateBar){
  updateBar=node('div','ui-update-bar');updateBar.setAttribute('role','status');
  if(typeof updateBar.showPopover==='function')updateBar.setAttribute('popover','manual');
  const label=node('span','','ORRERY was updated'),btn=node('button','ui-update-reload','Reload'),close=node('button','ui-update-dismiss','×');
  btn.type=close.type='button';close.setAttribute('aria-label','Dismiss update notice');
  btn.onclick=()=>reloadFromBar(updateBar.dataset.version||'');
  close.onclick=()=>{dismissedUiVersion=updateBar?.dataset.version||'';hideUpdateBar();};
  updateBar.append(label,btn,close);
  updateBarObserver=new MutationObserver(rs=>{if(!updateBar.isConnected||rs.some(r=>r.attributeName==='open'&&r.target.tagName==='DIALOG'))placeUpdateBar();});
  updateBarObserver.observe(document.body,{subtree:true,childList:true,attributeFilter:['open']});
 }
 updateBar.dataset.version=version;document.documentElement.dataset.uiUpdate='1';
 const loss=hasUnsentLoss();
 updateBar.children[0].textContent=loss?'Unsent text will be lost':'ORRERY was updated';
 updateBar.children[1].textContent=loss?'Reload anyway':'Reload';
 placeUpdateBar();
}
function noteUiVersion(version){
 if(!initialUiVersion||!UI_VER_RE.test(version||'')){hideUpdateBar();return;}
 if(version===initialUiVersion){if(readUiGuard())writeUiGuard('');hideUpdateBar();return;}
 if(!readUiGuard()&&isSafeAutoReload()&&writeUiGuard(version)){window.location.reload();return;}
 showUpdateBar(version);
}
const mailRef=a=>a&&typeof a.mail_instance_id==='string'&&/^(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/.test(a.mail_instance_id)&&Number.isSafeInteger(a.mail_agent_id)&&a.mail_agent_id>0?{mail_instance_id:a.mail_instance_id.replaceAll('-',''),mail_agent_id:a.mail_agent_id}:null;
function markRef(element,value){if(typeof value?.name==='string')OrreryPeople.identify(element,value.name);const ref=mailRef(value);if(ref){element.dataset.mailInstanceId=ref.mail_instance_id;element.dataset.mailAgentId=String(ref.mail_agent_id);}}
let network=null;
function findRemotePeerAgent(name){
 if(!name)return null;
 const fromNet=(network?.agents||[]).find(a=>a&&a.isRemote===true&&a.name===name)||null;
 const snap=network?.peerSnap;
 const machines=Array.isArray(snap?.machines)?snap.machines:[];
 const agents=Array.isArray(snap?.agents)?snap.agents:[];
 const lower=String(name).toLowerCase();
 const snapAgent=agents.find(a=>a&&a.isLocal===false&&a.shareable!==false&&
  (String(a.qualified_name||'').toLowerCase()===lower||
   `${String(a.name||'')}@${String(a.machine_slug||a.peer_id||'')}`.toLowerCase()===lower))||null;
 const at=String(name).lastIndexOf('@');
 const suffixMachine=at>0?machines.find(m=>m&&!m.isLocal&&m.shareable!==false&&
  (String(m.slug||'').toLowerCase()===String(name).slice(at+1).toLowerCase()||
   String(m.name||'').toLowerCase()===String(name).slice(at+1).toLowerCase()))||null:null;
 const target=fromNet||snapAgent||(suffixMachine?((snapshot?.agents||[]).find(a=>a&&a.name===name)||{name:String(name).slice(0,at),qualified_name:String(name),running:false,act_state:'unknown',directory_stale:true}):null);
 if(!target)return null;
 const machine=machines.find(m=>m&&!m.isLocal&&(m.id===(target.machineId||target.machine_id)||
  String(m.slug||m.name||'').toLowerCase()===String(target.machine_slug||target.peer_id||'').toLowerCase()))||suffixMachine||null;
 const baseName=snapAgent?.name||target.baseName||target.displayName||(at>0?String(name).slice(0,at):String(name));
 const machineSlug=machine?.slug||target.machineSlug||target.machine_slug||target.peer_id||(at>0?String(name).slice(at+1):'');
 if(!baseName||!machineSlug)return null;
 const machineObj=machine||{
  id:target.machineId||target.machine_id||('peer-'+machineSlug),
  name:target.machineName||target.machine_name||machineSlug,
  slug:machineSlug,
  glyph:target.machineGlyph||target.machine_glyph,
  glyph_id:target.machineGlyphId||target.machine_glyph_id,
  emoji:target.machineEmoji??target.machine_emoji??null,
  color:target.machineColor||target.machine_color,
  tone_token:target.machineTone||target.machine_tone_token||'peer-a',
 };
 const merged=snapAgent?(fromNet?{...snapAgent,...fromNet}:{...snapAgent}):{...target};
 return {
  isRemote:true,
  name:String(name),
  baseName:String(baseName),
  machineSlug:String(machineSlug),
  machine:machineObj,
  relayPrefix:'/view/peer-relay/'+encodeURIComponent(machineSlug),
  agent:merged,
 };
}
function findAgentEntry(name){
 if(!name)return null;
 const remote=findRemotePeerAgent(name);
 if(remote)return remote;
 const localRows=(snapshot?.agents||[]).filter(a=>a.name===name&&a.isRemote!==true&&!String(a.name||'').includes('@'));
 if(localRows.length===1){
  return {isRemote:false,name,baseName:name,machineSlug:'',machine:null,relayPrefix:'',agent:localRows[0]};
 }
 return null;
}
function localPortraitURL(n){
 const at=String(n||'').lastIndexOf('@');
 const base=at>0?String(n).slice(0,at):String(n||'');
 return '/view/portrait?window='+desiredWindow+'&name='+encodeURIComponent(base);
}
window.AGENTSTACK_DEMO={
 assetURL:n=>'/assets/'+n+'.svg',
 portraitURL:n=>{
  const remote=findRemotePeerAgent(n);
  if(remote)return remote.relayPrefix+'/view/portrait?window='+desiredWindow+'&name='+encodeURIComponent(remote.baseName);
  return localPortraitURL(n);
 },
 portraitFallbackURL:n=>{
  const remote=findRemotePeerAgent(n);
  return remote?localPortraitURL(remote.baseName):null;
 },
 localPortraitURL
};
const faceKey='orrery.mobile.faces',portraits=new WeakMap();
let photos=false;
try{photos=localStorage.getItem(faceKey)==='photo';}catch(_){}
function preferFace(img,name){
 const key=window.OrreryNetworkNode?.scientistOf?.(name);
 if(!img||!key)return;
 const attr=img.localName==='image'?'href':'src';
 const original=img.getAttribute(attr),photo='/portraits/photo/'+key+'.png';
 function paint(){
  const next=photos?photo:original;
  if(img.getAttribute(attr)!==next)img.setAttribute(attr,next);
 }
 img.addEventListener('error',e=>{
  if(img.getAttribute(attr)!==photo)return;
  e.stopImmediatePropagation();img.setAttribute(attr,original);
 },true);
 portraits.set(img,paint);
 if(photos)paint();
}
window.AGENTSTACK_DEMO.preferFace=preferFace;
function attachPortraitFallback(img,agentName,onFinalError){
 preferFace(img,agentName);
 img.onerror=()=>{
  const fallback=img.dataset.portraitFallback!=='1'?window.AGENTSTACK_DEMO?.portraitFallbackURL?.(agentName):null;
  const current=img.getAttribute?.('src')||img.src||'';
  if(fallback&&current!==fallback){
   img.dataset.portraitFallback='1';
   img.src=fallback;
   return;
  }
  img.onerror=null;
  onFinalError?.();
 };
}
window.AGENTSTACK_DEMO.attachPortraitFallback=attachPortraitFallback;
window.OrreryMobileAgent={forName(name){
 const entry=findAgentEntry(name);
 if(!entry)return null;
 const a=entry.agent;
 const localStale=!snapshot||snapshot.sources.agents.status!=='available'||snapshot.sources.agents.age_seconds===null||
  snapshot.sources.agents.age_seconds+(performance.now()-receivedAt)/1000>30;
 const remoteStale=!network?.peerSnap||entry.machine?.state==='offline'||a.directory_stale===true||a.presence_observed===false;
 return {state:a.act_state,displayState:a.act_disp,running:a.running,harness:a.harness,workDisplay:typeof a.work_disp==='string'?a.work_disp:'',
  readerPhase:a.reader_phase,readerPhaseElapsed:a.reader_phase_elapsed,
  stale:entry.isRemote?remoteStale:localStale};
}};
window.OrreryMobileIdentity={forName(name){const rows=(snapshot?.agents||[]).filter(a=>a.name===name&&a.isRemote!==true&&!String(a.name||'').includes('@'));return rows.length===1?mailRef(rows[0]):null;},roster(){const source=snapshot?.sources.agents;return source?.status==='available'&&source.age_seconds!==null&&source.age_seconds+(performance.now()-receivedAt)/1000<=30?snapshot.agents:null;}};
let mailPage=null,mailPositions=[null],mailPosition=0,mailController=null,mailGeneration=0;
let pair=null,pairController=null,pairGeneration=0,detailController=null,detailGeneration=0;
const minutesAt=position=>Math.max(15,Math.min(43200,Math.round(Math.exp(Math.log(15)+position/1000*Math.log(43200/15))/15)*15));
const duration=seconds=>seconds===null?'All history':seconds<3600?'Last '+Math.round(seconds/60)+' min':seconds<=86400?'Last '+(seconds/3600).toLocaleString('en-GB',{maximumFractionDigits:2})+'h':'Last '+(seconds/86400).toLocaleString('en-GB',{maximumFractionDigits:2})+'d';
window.OrreryMobileWindow={duration};
/* One explicit roster re-read after a stop, so the send/stop button follows the
   turn instead of waiting up to a full snapshot interval. */
const refreshNow=()=>{fastRefresh=true;refreshCount=0;clearTimeout(timer);return poll();};
// After a switch made here the next model is known before the roster has read it.
const switched=new Map();
function applySwitched(agents){
 for(const [name,s] of switched){
  const a=agents.find(a=>a.name===name&&a.isRemote!==true);
  if(Date.now()>s.until||!a||a.model!==s.from.model||a.harness!==s.from.harness){switched.delete(name);continue;}
  for(const key of Object.keys(a))if(key.startsWith('effort')||key.startsWith('speed'))delete a[key];
  Object.assign(a,s.row);
 }
}
function showSwitched(name,from,row){
 if(snapshot&&(row.model!==from.model||row.harness!==from.harness)){
  switched.set(name,{from,row,until:Date.now()+60000});applySwitched(snapshot.agents);
  for(const box of document.querySelectorAll('.reader-summary[data-agent]'))paintRuntime(box);
  window.OrreryMobileConversation?.refreshProfiles?.();
 }
 return refreshNow();
}
window.OrreryMobileAgents={refresh:refreshNow,switched:showSwitched,
 historyRecovered(){if(retryCount&&!active&&!document.hidden)refreshNow();}};
let resources;
function syncModelHosts(){
 const hosts=[],stale=new Set();
 if(snapshot?.sources.agents.status!=='available'||snapshot.sources.agents.age_seconds>30)stale.add('');
 else if(snapshot.model_inventory===true)hosts.push({key:'',results:snapshot.model_results});
 for(const m of remoteMailMachines()){
  const key=remoteMailKey(m);
  if(!network.peerFetchedAt||!remoteMailConnected(m)||m.connection?.directory_stale||m.connection?.stale)stale.add(key);
  else if(m.model_inventory===true)hosts.push({key,results:m.model_results});
 }
 if(!hosts.length&&!resources)return;
 resources??=import('/machine-resources.js');
 resources.then(module=>module.observe(hosts,stale)).catch(()=>{resources=null;});
}
network=new window.OrreryMobileNetwork(null,(a,b)=>openPair(a,b),openGraphAgent,()=>{
 if(snapshot)renderGraphCounts(snapshot,lastRosterObserved,lastRosterFresh);
 window.OrreryMobileWorkspace?.refresh();
 syncModelHosts();
 window.OrreryStickers?.peers(remoteMailMachines().map(m=>({name:remoteMailKey(m),stats:m.stickers,online:remoteMailConnected(m)&&!m.connection?.directory_stale})));
 if(readingView==='activity'||tabletLayout)remoteMailLoad('latest');
 window.OrreryMobileTerminal?.refreshAgent?.();
 window.OrreryMobileTerminal?.restore?.();
 window.OrreryMobileConversation?.refreshProfiles?.();
 window.OrreryMobileConversation?.refreshActivity?.();
 for(const box of document.querySelectorAll('.reader-permissions[data-agent]'))paintPermissions(box);
 for(const box of document.querySelectorAll('.reader-summary[data-agent]'))paintRuntime(box);
});
function treePeer(name,machine,snap=network?.peerSnap){
 const rows=snap?.agents?.filter(a=>a.isLocal===false&&a.name===name&&
  (a.peer_id||a.machine_slug||'').toLowerCase()===machine.toLowerCase());
 if(rows?.length!==1)return;
 const a=rows[0],host=snap.machines?.find(m=>m.id===a.machine_id);
 if(!host||host.isLocal||host.shareable===false||host.slug!==a.machine_slug||host.connection?.stale||
    snap.machines.filter(m=>m.slug===a.machine_slug).length!==1||
    (host.connection?.state||host.state)!=='connected'||host.connection?.directory_stale||
    a.shareable===false||a.synthetic||!a.running||!a.presence_observed||
    a.directory_stale||a.stale||!a.machine_slug)return;
 return a;
}
function treeIdentity(name,machine,snap){
 const a=treePeer(name,machine,snap);
 if(!a)return;
 return JSON.stringify([a.machine_id,a.machine_slug,a.mail_instance_id,a.agent_id,a.created]);
}
function treeLocal(name){
 if(!OrreryMobileIdentity.roster())return;
 const entry=findAgentEntry(name);
 if(entry?.isRemote===false&&entry.agent.running===true)return entry.agent;
}
const treesView=window.OrreryWorktrees?.mount({
 host:$('#graph-panel'),toolbar:$('#graph-panel .graph-toolbar'),phone:true,
 portrait:(a,historical)=>{
  if(!historical)return face(a,2,localPortraitURL);
  // Retired names have no roster permission. Use only bundled scientist portraits.
  const key=window.OrreryNetworkNode.scientistOf(a.name);
  return key?face(a,2,()=>'/portraits/'+key+'.png'):node('span','face');
 },
 peerIdentity:treeIdentity,
 localLaunch:name=>treeLocal(name)?.launch_revision,
 rosterMatch:(name,machine)=>!!(machine?treePeer(name,machine):treeLocal(name)),
 async verifyPeer(name,machine,launch,signal,unchanged){
  const a=treePeer(name,machine);
  if(!a||!launch||treeIdentity(name,machine)!==launch)return false;
  // Some legacy directories substitute the name for a missing agent ID.
  if(!unchanged&&(!a.agent_id||a.agent_id===name)&&!a.created)return false;
  const response=await fetch('/view/peer-snapshot',{cache:'no-store',credentials:'same-origin',
   referrerPolicy:'no-referrer',signal});
  return response.ok&&treeIdentity(name,machine,await response.json())===launch&&
   treeIdentity(name,machine)===launch;
 },
 jump:(name,control,machine)=>{
  if(machine){
   // Worktrees uses the peer ID. The Reader routes by the public slug.
   const a=treePeer(name,machine);
   if(!a)return false;
   const qualified=name+'@'+a.machine_slug,peer=findRemotePeerAgent(qualified);
   const c=peer?.machine.connection;
   if(peer?.machineSlug!==a.machine_slug||peer.baseName!==name||
      peer.agent.machine_id!==a.machine_id||peer.agent.agent_id!==a.agent_id||
      peer.agent.created!==a.created||(c?.state||peer.machine.state)!=='connected'||c?.directory_stale)return false;
   name=qualified;
  }
  openGraphAgent(name,control);
 },
 visible:()=>!network.covered&&!document.body.matches('.tablet-layout.tablet-folded'),
 change:on=>{
  setGraphSearch(false);
  syncHome();
  if(network.worktrees)network.pause();else if(network.snapshot)network.update(network.snapshot);
 }
});
window.addEventListener('toggle',e=>{
 if(e.target.matches?.('#terminal-sheet,.sticker-deck'))treesView?.sync();
},true);
window.OrreryMobileGraph={
 agents:()=>[...(snapshot?.agents||[]),...(network?.agents||[]).filter(a=>a.isRemote)],
 show(){treesView?.orbit();graphFullscreen?.exit();setGraphSearch(false);if(!$('#settings').hidden)settings(false);showView('graph');},
 pickWith(callback){network.pickNode=callback;},
 resize(){if(network.svg.clientHeight&&network.svg.clientWidth){if(network.userView)network.applyView();else network.fit();}},
};
function mailOnly(agent){
 return agent?.terminal!==true&&(agent?.mail_only===true||['orrery-dot','orrery-muse','orrery-chatgpt'].includes(agent?.program));
}
function showAgentActivity(name,filter){
 if($('#message-sheet').open)clearDetail();
 if($('#pair-sheet').open)clearPair();
 window.OrreryMobileWorkspace?.showActivity?.();
 graphFullscreen?.exit();setGraphSearch(false);
 agentFilter=name;kind=filter;syncFilters();showView('activity');renderActivity();
 $('#activity').scrollTop=0;$('#agent-filter').focus({preventScroll:true});
}
function openGraphAgent(name,returnFocus){
 const identity=window.OrreryMobileIdentity?.forName(name);
 if(window.OrreryMobileTerminal?.keepGraphReader?.(name,identity))return;
 if(mailOnly(findAgentEntry(name)?.agent)){
  $('#graph-reader-status').hidden=true;
  showAgentActivity(name,'mail');return;
 }
 const terminal=window.OrreryMobileTerminal,status=$('#graph-reader-status');
 status.hidden=terminal?.available()===true;
 if(!status.hidden){status.textContent='Reader is unavailable. Check Phone access on the desktop.';return;}
 terminal.open(name,identity,null,closedName=>{
  network.focus(closedName);
  if(network.svg.contains(document.activeElement))document.activeElement.blur();
  returnFocus?.focus({preventScroll:true});
 });
}
let graphFullscreen=null;
const timeFormat=new Intl.DateTimeFormat('en-GB',{hour:'2-digit',minute:'2-digit'});
const time=ts=>typeof ts==='number'?timeFormat.format(new Date(ts*1000)):'Unknown';
function face(a,initialLength=2,url=window.AGENTSTACK_DEMO.portraitURL){
 const label=a.displayName||a.baseName||a.name;
 const targetName=a.qualified_name||a.name;
 const wrap=node('span','face'),img=node('img');img.loading='lazy';img.decoding='async';img.src=url(targetName);img.alt='';
 const missing=()=>{img.remove();wrap.prepend(node('span','initials',label.slice(0,initialLength)));};
 if((img.getAttribute('src')||img.src||'').startsWith('/portraits/')){img.onerror=missing;preferFace(img,targetName);}
 else attachPortraitFallback(img,targetName,missing);
 wrap.appendChild(img);
 const badge=window.OrreryNetworkNode.providerMark(a);if(badge)wrap.appendChild(badge);
 return wrap;
}
function readerProfile(name,recordedModel=''){
 const entry=findAgentEntry(name);if(!entry)return null;
 const a=entry.agent,profile={name:entry.name,displayName:entry.baseName,model:a.model||'',provider:a.provider||'',locality:a.locality};
 if(recordedModel){
  profile.model=recordedModel;
  if(profile.locality!=='local'&&profile.provider!=='local'&&profile.provider!=='opencode-go')
    profile.provider=/^deepseek[- /]/i.test(recordedModel)?'deepseek':'';
 }
 return profile;
}
const PERMISSION_MODES={off:'Off',view:'View',control:'Control'};
const PERMISSION_SOURCES={launch:'ORRERY launch selection',relay:'Current screen relay'};
const PERMISSION_UNVERIFIED='Current permission could not be verified.';
const offHelp='This status covers only tools provided by ORRERY. It excludes programs run directly from the shell.';
function accessMark(){
 const mark=document.createElement('span');
 mark.className='access-mark';
 mark.title='Full access · Kept on resume and Reboot';
 mark.setAttribute('role','img');
 mark.setAttribute('aria-label',mark.title);
 mark.innerHTML='<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="4" y="10" width="16" height="12" rx="3"/><path d="M7 10V7a5 5 0 0 1 10 0M12 14v4"/></svg>';
 return mark;
}
function paintPermissions(box){
 const actual=findAgentEntry(box.dataset.agent)?.agent||{};
 const a=window.OrreryMobileTerminal?.permissionRow?.(box.dataset.agent,actual)||actual;
 const marks=[];
 if(a.running===true){
  const computer=Object.hasOwn(PERMISSION_MODES,a.computer_use)?a.computer_use:null;
  const browser=typeof a.browser_use==='boolean'?a.browser_use?'on':'off':null;
  marks.push(['computer',computer||'unknown',PERMISSION_MODES[computer]||'Unknown',
    computer?PERMISSION_SOURCES[a.computer_use_source]:a.computer_use_reason||PERMISSION_UNVERIFIED]);
  marks.push(['browser',browser||'unknown',browser==='on'?'On':browser==='off'?'Off':'Unknown',
    browser?PERMISSION_SOURCES[a.browser_use_source]:a.browser_use_reason||PERMISSION_UNVERIFIED]);
 }
 if(a!==actual)for(const mark of marks)mark[3]='Checking roster…';
 const signature=JSON.stringify([marks,a.browser_mode,actual.access_mode]);if(box.dataset.signature===signature)return;box.dataset.signature=signature;
 box.refreshDetail?.();
 const full=actual.running===true&&actual.access_mode==='full';
 const labelFor=kind=>kind==='computer'?'Computer use':'Browser use';
 const hasOff=marks.some(mark=>mark[1]==='off');
 const describe=([kind,,value,reason])=>labelFor(kind)+': '+value+(reason?'. '+reason:'');
 const scope=hasOff?'. '+offHelp:'';
 const permissionMark=markData=>{
  const [kind,state]=markData;
  const label=describe(markData)+(state==='off'?scope:'');
  const mark=node('span','reader-permission');mark.dataset.kind=kind;mark.dataset.state=state==='control'?'on':state;
  mark.setAttribute('role','img');mark.title=label;mark.setAttribute('aria-label',label);
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg'),use=document.createElementNS('http://www.w3.org/2000/svg','use');
  svg.setAttribute('class','mobile-icon');svg.setAttribute('aria-hidden','true');use.setAttribute('href','#icon-launch-'+kind);svg.append(use);mark.append(svg);
  return mark;
 };
 const unresolved=marks.filter(mark=>mark[1]==='unknown');
 if(box.sessionControl){
  const entry=box.sessionControl;
  const icons=marks.length?marks.map(permissionMark):[permissionMark(['computer','unknown','Unknown',''])];
  for(const mark of icons)mark.setAttribute('aria-hidden','true');
  entry.title=marks.map(describe).join('. ')+scope;
  entry.setAttribute('aria-label',entry.dataset.label+(entry.title?'. '+entry.title:''));
  entry.replaceChildren(...icons);
  if(full)entry.append(accessMark());
  if(unresolved.length)entry.append(node('span','reader-permission-unknown','Unknown'));
  if(entry.parentNode!==box)box.replaceChildren(entry);
  box.hidden=false;
  return;
 }
 // Without session controls, the crossed-out icons open the same disclosure as Unknown.
 const disclosed=marks.filter(mark=>mark[1]==='unknown'||mark[1]==='off');
 const elements=marks.filter(mark=>!disclosed.includes(mark)).map(permissionMark);
 if(full)elements.push(accessMark());
 if(disclosed.length){
  const details=node('details','reader-permission-details'),summary=node('summary','reader-permission-summary');
  const icons=disclosed.map(permissionMark);
  summary.title=disclosed.map(describe).join('. ')+scope;
  summary.setAttribute('aria-label',summary.title);
  for(const icon of icons)icon.setAttribute('aria-hidden','true');
  summary.append(...icons);
  if(unresolved.length)summary.append(node('span','reader-permission-unknown','Unknown'));
  const reasons=node('div','reader-permission-reasons');
  if(unresolved.length===2&&unresolved[0][3]===unresolved[1][3]){
   reasons.textContent=unresolved[0][3];
  }else{
   for(const [kind,,,reason] of unresolved)reasons.append(node('div','',labelFor(kind)+': '+reason));
  }
  if(hasOff){
   for(const [kind,state] of disclosed)if(state==='off')reasons.append(node('div','',labelFor(kind)+': Off'));
   reasons.append(node('div','',offHelp));
  }
  details.append(summary,reasons);
  if(disclosed[0]===marks[0])elements.unshift(details);else elements.push(details);
 }
 box.replaceChildren(...elements);
 box.hidden=!marks.length;
}
// The words the desktop's agent card prints for Browser use.
const BROWSER_LABELS={off:'Off',temporary:'Temporary',personal:'My Browser',ego:'ego lite'};
// The same harness names the desktop card uses, so the phone adds no vocabulary.
const HARNESS_LABELS={claude:'Claude Code',codex:'Codex CLI',antigravity:'Antigravity',dsh:'dsh',hermes:'Hermes'};
// The bar's summary is one pressable line: model name, harness, effort steps.
// Everything else (role, raw id, context, permissions) lives behind the press.
function paintRuntime(box){
 const a=findAgentEntry(box.dataset.agent)?.agent||{};
 box.refreshDecode?.(a);
 box.refreshEffort?.();
 const display=typeof a.model_display==='string'&&a.model_display?a.model_display:(typeof a.model==='string'?a.model:'');
 const harness=HARNESS_LABELS[a.harness]||'';
 const step=Number.isInteger(a.effort_step)&&a.effort_step>=0&&a.effort_step<=5?a.effort_step:null;
 const effort=typeof a.effort==='string'?a.effort:'';
 const hasRole=Boolean(a.role||a.annot?.role);
 const signature=JSON.stringify([display,harness,step,effort,hasRole]);
 if(box.dataset.signature===signature)return;box.dataset.signature=signature;
 const parts=[];
 if(display)parts.push(node('span','reader-model',display));
 if(harness)parts.push(node('span','reader-harness',harness));
 if(step!==null){
  const ticks=node('span','reader-ticks');ticks.setAttribute('role','img');
  ticks.setAttribute('aria-label','Effort '+effort);
  for(let i=0;i<5;i++){const bar=node('i');if(i<step)bar.className='on';ticks.append(bar);}
  parts.push(ticks);
 }
 const hasSummary=parts.length>0;
 if(!hasSummary&&hasRole)parts.push(node('span','reader-model','Agent details'));
 const chev=node('span','reader-chev','⌄');chev.setAttribute('aria-hidden','true');
 box.replaceChildren(...parts,chev);
 box.refreshDetail?.(display+'\n'+harness);
 box.hidden=!parts.length;
 // The bar loses its second line entirely when there is nothing to say.
 const host=box.closest('dialog');if(host)host.toggleAttribute('data-runtime',Boolean(parts.length));
 if(hasSummary)box.setAttribute('aria-label','Agent details. '+[display,harness,effort].filter(Boolean).join('. '));
 else box.setAttribute('aria-label','Agent details');
}
function contextRemaining(agent){
 const used=agent.ctx_used;
 return agent.running&&OrreryMobileIdentity.roster()&&Number.isFinite(used)&&used>=0&&used<=100
  ? Math.round(100-used) : null;
}
function contextMeterValue(remaining){
 const meter=node('span','agent-context-meter');
 meter.setAttribute('role','meter');
 meter.setAttribute('aria-label','Context remaining');
 meter.setAttribute('aria-valuenow',remaining);
 meter.title='Context remaining: '+remaining+'%';
 const fill=node('span');
 fill.style.width=remaining+'%';
 if(remaining<20)meter.classList.add('is-low');
 else if(remaining<50)meter.classList.add('is-warm');
 meter.append(fill);
 return meter;
}
function contextMeter(agent){
 const remaining=contextRemaining(agent);
 return remaining===null?null:contextMeterValue(remaining);
}
window.OrreryMobileProfile={forName:readerProfile,offHelp,paintPermissions,paintRuntime,contextMeter,contextRemaining,
 harness:value=>HARNESS_LABELS[value]||'',browser:value=>BROWSER_LABELS[value]||'',
 agent:name=>findAgentEntry(name)?.agent||null,
 target:name=>findAgentEntry(name),
 mailOnly,showAgentActivity,graphToolFocus,
 closeReaderSources(){
  if($('#message-sheet').open)clearDetail();
  if($('#pair-sheet').open)clearPair();
  for(const id of ['period-sheet','usage-sheet','model-sheet']){
   const dialog=$('#'+id);
   if(dialog?.open)dialog.close();
  }
  closeGraphMenus();
  if(inline)endInline();
  closeHome(false);
  if(!$('#settings').hidden)settings(false);
  if(!$('#graph-search').hidden)setGraphSearch(false);
 },
 localMachine:()=>localPeerMachine(),
 machines:()=>remoteMailMachines().map(m=>({prefix:'/view/peer-relay/'+encodeURIComponent(m.slug||m.peer_id),machine:m.name||remoteMailKey(m),offline:String(m.connection?.state||'').toLowerCase()==='offline'})),
 snapshotRefreshing:()=>snapshot?.refreshing===true,
 rosterObservation:()=>snapshot?.sources?.agents,
 refreshPermissions:refreshNow,face(name,model){const e=face(readerProfile(name,model)||findAgentEntry(name)?.agent||{name},1);e.setAttribute('aria-hidden','true');return e;}};
function person(name,party){
 const agent=party&&findAgentEntry(party)?.agent;
 const e=node('div','person');
 e.append(face(agent||{name}),node('span','name',name));
 return e;
}
function syncView(){
 const graphPanel=$('#graph-panel'),wasHidden=graphPanel.hidden;
 const split=tabletView.matches,showGraph=split||readingView==='graph';
 tabletLayout=split;
 const activity=$('#activity'),controls=$('.activity-head'),controlsParent=split?$('.sidebar-head'):activity;
 $('#mobile-main').dataset.mobileView=readingView;
 activity.hidden=!split&&readingView==='graph';
 if(controls.parentElement!==controlsParent){
  const focus=document.activeElement;
  if(split)controlsParent.append(controls);
  else controlsParent.prepend(controls);
  if(controls.contains(focus)&&!activity.hidden)focus.focus({preventScroll:true});
 }
 graphPanel.hidden=!showGraph;
 const pausedForTrees=network.worktrees;
 syncHome();
 if(network.worktrees)network.pause();
 else if(pausedForTrees&&network.snapshot)network.update(network.snapshot);
 treesView?.sync();
 $('[data-view="activity"]').hidden=split||readingView==='activity';
 $('[data-view="graph"]').hidden=split||readingView==='graph';
 if(!showGraph){
  graphFullscreen?.exit();
  setGraphSearch(false);
  if(!$('#settings').hidden)settings(false);
  closeGraphMenus();
  network.pause();
 }else if(wasHidden){
  if(network.snapshot)network.update(network.snapshot);
  network.applyView();network.hot=Math.max(network.hot,120);network.run();
 }
}
function showView(view){
 clearDetail();clearPair();
 if(view==='activity'&&document.body.classList.contains('tablet-layout')){
  if(document.body.classList.contains('tablet-folded'))fold.click();
  treesView?.orbit();
 }
 readingView=view;syncView();
 if(view==='activity')remoteMailLoad('latest');
}
let searchOrigin='';
function dismissSearch(){
 const tab=searchOrigin;
 setGraphSearch(false);
 if(tab==='activity')showView('activity');
 if(tab==='trees')treesView.switchTo(true);
 graphToolFocus();
}
function setGraphSearch(open){
 if(!open)searchOrigin='';
 const search=$('#graph-search'),toggle=$('#graph-search-toggle');
 search.hidden=!open;toggle.setAttribute('aria-expanded',String(open));
 if(open)$('#agent-search').focus({preventScroll:true});
}
/* Other machines' Mail and observed status changes in the activity list. */
const remoteMail={active:false,events:[],states:[],statesTruncated:false,cursors:{},errors:{},history:[],sources:[],machinesKey:'',window:null,at:0,generation:0,controller:null,loading:false};
function remoteMailMachines(){
 const snap=network?.peerSnap;
 if(!snap||snap.configured!==true)return [];
 return (snap.machines||[]).filter(m=>m&&m.isLocal!==true&&m.shareable!==false);
}
function remoteMailKey(m){return String(m.slug||m.peer_id||m.name||'');}
function shortAgentName(name){return String(name).split('@')[0];}
function localPeerMachine(){return (network?.peerSnap?.machines||[]).find(m=>m&&m.isLocal===true)||null;}
function eventMachine(name,fallback){
 const named=machineForAgentName(name);
 if(named)return named;
 const raw=String(name),at=raw.lastIndexOf('@');
 if(at>0){
  const label=raw.slice(at+1).toLowerCase(),own=localPeerMachine();
  return own&&[own.slug,own.name,own.peer_id].some(x=>String(x||'').toLowerCase()===label)?own:null;
 }
 return fallback||localPeerMachine();
}
function mailParty(name,machine=eventMachine(name)){
 if(!machine)return name;
 return machine.isLocal?shortAgentName(name):shortAgentName(name)+'@'+remoteMailKey(machine);
}
function machineDisplayName(machine){return machine?String(machine.name||machine.slug||machine.peer_id||''):'';}
function machineForAgentName(name){
 const raw=String(name),at=raw.lastIndexOf('@');
 if(at<=0)return null;
 const label=raw.slice(at+1).toLowerCase();
 return (network?.peerSnap?.machines||[]).find(m=>m&&m.isLocal!==true&&
  [m.slug,m.name,m.peer_id].some(x=>String(x||'').toLowerCase()===label))||null;
}
function remoteMailConnected(machine){
 const state=machine?.connection?.state||machine?.state;
 return !state||state==='connected';
}
// A legacy reader rejects preview=1. Probe again after an upgrade or, for
// peers without a version, after a short negative cache expires.
const legacyMail=new Map();
function oldReader(prefix,machine){
 const old=legacyMail.get(prefix);
 return old&&old.version===machine?.version&&old.until>Date.now();
}
async function activityPage(prefix,query,signal,machine){
 const read=q=>fetch(prefix+'/view/mail?'+q,{signal,cache:'no-store',credentials:'same-origin'});
 if(oldReader(prefix,machine))return read(query);
 const response=await read(query+'&preview=1');
 if(response.status!==400)return response;
 legacyMail.set(prefix,{version:machine?.version,until:Date.now()+300000});
 return query.has('shadow')||query.has('cursor')?read(query):response;
}
let localPreview=null;
async function previewLatest(){
 if(mailPage||!snapshot.timeline.mail.length||oldReader(''))return;
 const {timeline,window:period}=snapshot;
 const key=JSON.stringify([period,timeline.scope,timeline.mail.map(e=>e.key)]);
 if(localPreview?.key===key&&Date.now()-localPreview.at<300000)return;
 localPreview?.controller.abort();
 const controller=new AbortController(),request={controller,key,at:Date.now(),events:localPreview?.events||new Map()};
 localPreview=request;
 const timeout=setTimeout(()=>controller.abort(),8000);
 try{
  const response=await activityPage('',new URLSearchParams({window:period}),controller.signal);
  if(!response.ok)throw Error('No previews');
  const data=await response.json();
  if(localPreview!==request)return;
  if(document.hidden){localPreview=null;return;}
  if(data.window!==period||data.scope!==timeline.scope||!Array.isArray(data.events))throw Error('Page changed');
  request.events=new Map(data.events.map(e=>[e.key,e]));
  refreshActivityRows();
 }catch(_){if(localPreview===request)localPreview=null;}
 finally{clearTimeout(timeout);}
}
async function remoteMailLoad(mode='latest'){
 if(!snapshot)return;
 const machines=remoteMailMachines();
 if(!machines.length){remoteMail.active=false;remoteMail.events=[];remoteMail.states=[];remoteMail.statesTruncated=false;remoteMail.cursors={};remoteMail.errors={};remoteMail.history=[];return previewLatest();}
 const sources=[{key:'local',prefix:'',machine:null},...machines.map(m=>({key:'m:'+remoteMailKey(m),prefix:'/view/peer-relay/'+encodeURIComponent(remoteMailKey(m)),machine:m}))];
 const machinesKey=sources.map(s=>s.key).join('|'),sameWindow=remoteMail.window===snapshot.window;
 if(remoteMail.loading&&mode!=='latest')return;
 if(mode==='latest'&&(remoteMail.loading||sameWindow&&remoteMail.active&&remoteMail.machinesKey===machinesKey&&(remoteMail.history.length||Date.now()-remoteMail.at<9000)))return;
 if(mode==='older'&&!Object.values(remoteMail.cursors).some(Boolean))return;
 if(mode==='newer'){
  if(!remoteMail.history.length)return;
  const prior=remoteMail.history.pop();remoteMail.events=prior.events;remoteMail.cursors=prior.cursors;renderActivity();return;
 }
 if(mode==='older')remoteMail.history.push({events:remoteMail.events,cursors:{...remoteMail.cursors}});
 const generation=++remoteMail.generation;remoteMail.controller?.abort();
 const controller=new AbortController();remoteMail.controller=controller;remoteMail.loading=true;
 // Publish a refresh atomically so other renders never see a transient empty list.
 const cursors=mode==='latest'?{}:{...remoteMail.cursors},fetched=[],fetchedStates=[],errors={},timeout=setTimeout(()=>controller.abort(),8000);
 let statesTruncated=false;
 try{
  await Promise.all(sources.map(async source=>{
   if(mode==='older'&&!cursors[source.key])return;
   if(source.machine&&!remoteMailConnected(source.machine)){errors[source.key]='unavailable';cursors[source.key]=null;return;}
   try{
    const query=new URLSearchParams({window:snapshot.window});
    if(mode==='older'&&cursors[source.key])query.set('cursor',cursors[source.key]);
    query.set('shadow','1');
    const response=await activityPage(source.prefix,query,controller.signal,source.machine);
    const data=await response.json();
    if(!response.ok||data.window!==snapshot.window||!Array.isArray(data.events))throw Error('unavailable');
    cursors[source.key]=data.next_cursor||null;
    for(const event of data.events){
     const fromMachine=eventMachine(event.source,source.machine);
     const toMachine=eventMachine(event.target,source.machine);
     fetched.push({...event,_relay:source.prefix,
      _parties:[mailParty(event.source,fromMachine),mailParty(event.target,toMachine)],
      _from:shortAgentName(event.source),_to:shortAgentName(event.target),
      _fromMachine:machineDisplayName(fromMachine),_toMachine:machineDisplayName(toMachine),
      _fromColor:fromMachine&&fromMachine.color?String(fromMachine.color):'',
      _toColor:toMachine&&toMachine.color?String(toMachine.color):''});
    }
    if(mode==='latest'&&source.machine&&Array.isArray(data.states)){
     if(data.states_truncated)statesTruncated=true;
     const m=source.machine,slug=remoteMailKey(m),mName=machineDisplayName(m),mColor=m&&m.color?String(m.color):'';
     for(const st of data.states){
      if(!st||typeof st.name!=='string'||typeof st.observed_at!=='number')continue;
      const short=shortAgentName(st.name);
      fetchedStates.push({...st,_source:source.key,_agentName:short,_targetName:short+'@'+slug,_machineName:mName,_machineColor:mColor});
     }
    }
   }catch(_){errors[source.key]='unavailable';cursors[source.key]=null;}
  }));
  if(generation!==remoteMail.generation||document.hidden)return;
  remoteMail.controller=null;
  remoteMail.sources=sources;remoteMail.active=true;remoteMail.window=snapshot.window;remoteMail.machinesKey=machinesKey;remoteMail.at=Date.now();
  remoteMail.cursors=cursors;remoteMail.errors=errors;
  remoteMail.events=[...(mode==='latest'?[]:remoteMail.events),...fetched].sort((x,y)=>y.event_at-x.event_at);
  if(mode==='latest'){remoteMail.states=fetchedStates;remoteMail.statesTruncated=statesTruncated;}
  $('#mail-page-error').textContent='';
  if(mode==='latest')refreshActivityRows();else renderActivity();
 }catch(_){
  if(generation===remoteMail.generation)$('#mail-page-error').textContent='Mail from other machines unavailable. Local Mail is retained.';
 }finally{
  clearTimeout(timeout);
  if(generation===remoteMail.generation){remoteMail.loading=false;remoteMail.controller=null;}
 }
}

function activityRow(e,merged,messages){
 const article=node('article','event'+(e.to==='ask'||e.to==='question'?' review':''));
 const stamp=node('time','',time(e.sort));
 stamp.title=e.type==='state'?'Observed at '+stamp.textContent:stamp.textContent;
 if(e.type==='mail'){
  article.appendChild(mailButton(e,merged?snapshot.window:mailPage?.window||snapshot.window,stamp,e._relay));
 }else{
  article.appendChild(stamp);
  const row=node('div','status-line'+(e.to==='ask'||e.to==='question'?' review':''));
  const displayName=e._agentName||shortAgentName(e.name);
  const targetName=e._targetName||e.name;
  markRef(row,targetName===e.name?e:{...e,name:targetName});
  const status=messages[e.to]||'Status changed',who=findAgentEntry(targetName)?.agent||snapshot.agents.find(a=>a.name===targetName)||{name:displayName,qualified_name:targetName};
  const review=e.changes&&Object.hasOwn(attentionReasons,e.to);
  const state=review?attentionFilter(targetName,status):node('span','event-state',status);
  state.title=status;
  const nameEl=node('span','name',displayName);
  if(e._machineColor)nameEl.style.setProperty('color',String(e._machineColor));
  if(e._machineName){
   row.title=displayName+' · '+e._machineName+' · '+status;
   nameEl.title=displayName+' · '+e._machineName;
   nameEl.setAttribute('aria-label',displayName+' ('+e._machineName+')');
  }
  const button=window.OrreryMobileTerminal.mail(targetName,e);
  button.append(face(who),nameEl);
  row.append(button,state);article.appendChild(row);
  if(e.changes){
   article.classList.add('summary-state');
   if(e.changes.length>1){
    const count=node('button','state-count','×'+e.changes.length);
    count.type='button';count.setAttribute('aria-label','Show '+e.changes.length+' changes');
    const history=node('div','state-history');history.hidden=true;
    const show=visible=>{
     history.hidden=!visible;count.setAttribute('aria-expanded',String(visible));
     if(visible&&!history.childElementCount)for(const change of e.changes){
      const line=node('div','change',messages[change.to]||'Status changed');
      line.append(node('time','',time(change.sort)));history.append(line);
     }
    };
    count.onclick=()=>show(history.hidden);show(false);
    row.append(count);article.append(history);
   }
  }
 }
 return article;
}
let activityRows=new Map(),allStatesExpanded=false;
// Coalesce background updates while moving the map. Filters, paging and
// privacy changes still render immediately, using the latest snapshot.
function refreshActivityRows(){
 if(network?.preview){network.afterPreview=refreshActivityRows;return;}
 renderActivity();
}
function renderActivity(keepPosition=true){
 if(!snapshot)return;
 const merged=remoteMail.active;
 const mail=merged?remoteMail.events:(mailPage?.events||snapshot.timeline.mail.map(e=>{
  const p=localPreview?.events.get(e.key);
  return p&&['source','target','event_at','kind'].every(k=>p[k]===e[k])?{...e,subject:p.subject,excerpt:p.excerpt}:e;
 }));
 const ownMachine=merged?localPeerMachine():null;
 const ownName=machineDisplayName(ownMachine),ownColor=ownMachine&&ownMachine.color?String(ownMachine.color):'';
 const localStates=(snapshot.timeline.states||[]).map(x=>ownMachine?{...x,_source:'local',_agentName:shortAgentName(x.name),_targetName:x.name,_machineName:ownName,_machineColor:ownColor}:x);
 const stateList=(merged?remoteMail.history.length:mailPage)?[]:(merged?[...localStates,...remoteMail.states]:localStates);
 let states=stateList.map(x=>({...x,type:'state',sort:x.observed_at})).sort((a,b)=>b.sort-a.sort);
 if(kind==='all'){
  const groups=new Map();
  for(const state of states){
   const id=JSON.stringify([state._source,state._targetName||state.name,state.mail_instance_id,state.mail_agent_id]);
   if(!groups.has(id))groups.set(id,[]);
   groups.get(id).push(state);
  }
  const priority=e=>Number(Object.hasOwn(attentionReasons,e.to));
  states=Array.from(groups.values(),changes=>({...changes[0],changes})).sort((a,b)=>priority(b)-priority(a));
 }
 const events=[...states,...mail.map(x=>({...x,type:'mail',sort:x.event_at})).sort((a,b)=>b.sort-a.sort)];
 const container=$('#events');
 const messages={work:'Started working',wait:'Now waiting',ask:'Awaiting review',question:'Needs an answer',finished:'Finished',gone:'Stopped',retired:'Retired',idle:'Idle'};
 const down=merged?remoteMail.sources.filter(s=>s.machine&&remoteMail.errors[s.key]).map(s=>String(s.machine.name||s.machine.slug||s.key)):[];
 const mergedNote=merged?[down.length?'Other machine unavailable: '+down.join(', '):'',remoteMail.errors.local?'This machine’s Mail unavailable':''].filter(Boolean).join(' · '):'';
 // Rows keep their element while their event and the agents it names stay
 // the same, so an unchanged poll touches no list DOM and a new Mail event
 // only builds one row.
 const visuals=new Map((network?.agents||snapshot.agents).map(a=>[a.name,
  [a.displayName||'',a.provider||'',a.model||'',a.isRemote?1:0,a.machineSlug||'',a.machineName||'',a.machineColor||'',a.qualified_name||''].join('\u0000')]));
 // The snapshot keeps the local machine colour; the merged peer roster leaves
 // it empty for local agents, so let the snapshot win for names it owns.
 for(const a of snapshot.agents)visuals.set(a.name,
  [a.displayName||'',a.provider||'',a.model||'',a.isRemote?1:0,a.machineSlug||'',a.machineName||'',a.machineColor||'',a.qualified_name||''].join('\u0000'));
 const visual=name=>visuals.get(name)||'';
 const base=JSON.stringify([snapshot.window,kind,agentFilter]);
 // The roster can drop a past agent while its Mail filter is still active.
 const exactMail=agentFilter&&mailParty(agentFilter);
 const rows=[],seenKeys=new Set(),shownReviews=new Map();
 let visibleStates=0,extraStates=0,expandAt=0;
 if(mergedNote)rows.push({key:'note',sig:mergedNote,build:()=>node('p','empty',mergedNote)});
 for(const e of events){
  if(kind!=='all'&&e.type!==kind)continue;
  if(exactMail&&e.type==='mail'){
   if(!(e._parties||[mailParty(e.source),mailParty(e.target)]).includes(exactMail))continue;
  }else if(agentFilter){
   const baseName=agentFilter.split('@')[0];
   if(![e._from,e._to,e.source,e.target,e._agentName,e._targetName,e.name].filter(Boolean).some(n=>n===agentFilter||n.split('@')[0]===baseName))continue;
  }
  // Count after filtering. Review requests are sorted first and never folded.
  if(kind==='all'&&e.type==='state'){
   const review=Object.hasOwn(attentionReasons,e.to);
   if(review&&(!e._source||e._source==='local'))shownReviews.set(e.name,e);
   visibleStates++;
   if(visibleStates>3&&!review){
    if(!extraStates)expandAt=rows.length;
    extraStates++;
    if(!allStatesExpanded)continue;
   }
  }
  const sig=base+'|'+(e.type==='mail'
   ?[e.key,e.sort,e.source,e.target,e.kind,e.subject,e.excerpt,e.mail_instance_id,e.source_agent_id,e.target_agent_id,e._from||'',e._to||'',e._fromMachine||'',e._toMachine||'',e._fromColor||'',e._toColor||'',visual(e._parties?.[0]||e.source),visual(e._parties?.[1]||e.target)].join('\u0000')
   :[e.sort,e.changes?.length,e.mail_instance_id,e.mail_agent_id,e._source||'',e._targetName||e.name||'',e.to||'',e._machineName||'',e._machineColor||'',visual(e._targetName||e.name)].join('\u0000'));
  let key=e.type==='mail'?'m:'+(e._relay||'')+':'+e.key:'s:'+[e._source||'local',e.name,e.observed_at,e.to].join(':');
  if(seenKeys.has(key)){let n=2;while(seenKeys.has(key+'#'+n))n++;key+='#'+n;}
  seenKeys.add(key);
  rows.push({key,sig,build:()=>activityRow(e,merged,messages)});
 }
 if(extraStates){
  rows.splice(expandAt,0,{key:'more-states',sig:[extraStates,allStatesExpanded].join(':'),build:()=>{
   const more=node('button','more-states',allStatesExpanded?'Show fewer':'+'+extraStates+' more');
   more.type='button';more.setAttribute('aria-expanded',String(allStatesExpanded));
   more.onclick=()=>{
    allStatesExpanded=!allStatesExpanded;
    renderActivity(false);
    activityRows.get('more-states')?.focus({preventScroll:true});
   };
   return more;
  }});
 }
 if(!rows.length&&!openRoute?.closest?.('#events'))rows.push({key:'empty',sig:base+snapshot.sources.mail.status,
  build:()=>node('p','empty',snapshot.sources.mail.status==='unavailable'?'Mail observations unavailable':'No matching events observed')});
 // Keep the open article mounted even if a refresh moves it beyond the first page.
 const reading=openRoute?.closest?.('#events .event');
 const anchor=reading?.getBoundingClientRect().top;
 if(reading&&!rows.some(row=>activityRows.get(row.key)===reading)){
  const key=reading._key;
  rows.splice(Math.min(rows.length,Array.from(container.children).indexOf(reading)),0,{key,sig:reading._sig});
 }
 const next=new Map();let index=0;
 for(const row of rows){
  let el=activityRows.get(row.key);
  if(!el||(el._sig!==row.sig&&el!==reading)){
   const expanded=el?.querySelector('.state-count')?.getAttribute('aria-expanded')==='true';
   el=row.build();el._key=row.key;el._sig=row.sig;
   if(expanded)el.querySelector('.state-count')?.click();
  }
  next.set(row.key,el);
  const current=container.children[index];
  if(current!==el)container.insertBefore(el,current||null);
  index++;
 }
 while(container.children.length>index)container.lastElementChild.remove();
 activityRows=next;
 // A current request can predate the selected period or be absent from the history.
 for(const row of $('#attention').querySelectorAll('.attention-row')){
  const event=shownReviews.get(row._agent.name);
  const current=mailRef(row._agent),recorded=mailRef(event);
  row.hidden=!!event&&event.to===row._agent.act_state&&(!current||!recorded||
   current.mail_instance_id===recorded.mail_instance_id&&current.mail_agent_id===recorded.mail_agent_id);
 }
 if(reading&&keepPosition)$('#activity').scrollTop+=reading.getBoundingClientRect().top-anchor;
 const notes=['Mail shows to/cc recipient events. Status changes were observed after this reader started.'];
 if(merged)notes.push('Mail from connected machines is sorted by time. Each machine shows up to 200 per page.');
 else if(snapshot.timeline.events_truncated||mailPage)notes.push('Up to 200 Mail recipient events per page. Older/Newer replaces this page.');
 if(snapshot.timeline.edges_truncated)notes.push('Graph is limited to 10,000 Mail links; period counts are incomplete.');
 else if(snapshot.timeline.events_truncated)notes.push('Graph counts cover the full selected period.');
 if(snapshot.timeline.states_truncated||(merged&&remoteMail.statesTruncated))notes.push('Only the latest 200 observed status changes per machine are retained.');
 if(snapshot.sources.mail.status==='stale')notes.push('Mail observations are stale.');
 $('#timeline-note').textContent=notes.join(' ');
 if(merged){
  $('#mail-older').disabled=!Object.values(remoteMail.cursors).some(Boolean)||!!remoteMail.controller;
  $('#mail-newer').disabled=!remoteMail.history.length;
  $('#mail-page-label').textContent=remoteMail.history.length?'Older Mail · all machines':'Latest activity · all machines';
 }else{
  $('#mail-older').disabled=!(mailPage?mailPage.next_cursor:snapshot.timeline.next_cursor)||!!mailController;
  $('#mail-newer').disabled=mailPosition===0||!!mailController;
  $('#mail-page-label').textContent=mailPage?'Older Mail · Status stays on latest page':'Latest Mail';
 }
 const cache=snapshot.mail_cache;
 const cacheNote=$('#mail-cache-note');
 cacheNote.hidden=!cache;
 cacheNote.textContent=cache?'Mac 24h cache: '+cache.status+' · '+cache.messages+' messages. Cache coverage does not limit older message viewing.':'';
 $('#agent-filter').hidden=!agentFilter;$('#agent-filter').textContent=agentFilter+' ×';
}
function showNotices(notices,data,label){
 lastNotices=notices;

 const sources=data?.sources,unknown=data?.period?.activity_unknown;
 if(!label){
  if(sources&&[sources.agents,sources.graph].some(s=>s.status==='unavailable'))label='Unavailable';
  else if(sources?.mail.status==='unavailable')label='Mail unavailable';
  else if(sources&&Object.values(sources).some(s=>s.status==='stale'))label='Stale';
  else if(unknown)label=unknown+(data.period.seconds===null?' unknown':' excluded');
  else label='Observation notes';
 }
 for(const [id,name] of [['observation-notice','Graph'],['activity-notes','Activity']]){
  const notice=$('#'+id),summary=notice.querySelector('summary');
  summary.title=name+' details'+(notices.length?': '+label:'');
  summary.setAttribute('aria-label',summary.title);
  notice.classList.toggle('has-warning',Boolean(notices.length));
  if(id==='activity-notes')notice.hidden=!notices.length;
 }
 const healthLabel=$('#health-label'),warning=notices.length?label:'';
 extras.classList.toggle('has-warning',!!notices.length);
 if(healthLabel.textContent!==warning)healthLabel.textContent=warning;
 for(const id of ['health','activity-health']){
  const health=$('#'+id);
  health.textContent=notices.join(' ');
  health.hidden=!notices.length;
 }
 $('#snapshot-period-note').textContent=data?.period?'Snapshot period: '+duration(data.period.seconds)+'.':'No snapshot has been observed yet.';
}
const attentionReasons={ask:'Awaiting review',question:'Needs an answer'};
const needsReview=a=>Object.hasOwn(attentionReasons,a.act_state);
const statusAgentMenus=[...document.querySelectorAll('[data-agent-status]')].map(details=>{
 const state=details.dataset.agentStatus;
 return {
  details, trigger:details.querySelector('summary'), menu:details.querySelector('.graph-status-agents'),
  count:details.querySelector('b'), state, signature:'',
  label:state==='work'?'Working':'Waiting',
 };
});
const graphStatusMenu=$('#graph-panel .graph-status'), observationMenu=$('#observation-notice');
const graphMenus=[...statusAgentMenus.map(group=>group.details),observationMenu];
function closeGraphMenus(keep=null){
 for(const details of graphMenus)if(details!==keep&&details.open)details.open=false;
}
for(const details of graphMenus)details.addEventListener('toggle',()=>{
 if(details.open)closeGraphMenus(details);
});
document.addEventListener('pointerdown',event=>{
 if(!graphStatusMenu.contains(event.target))closeGraphMenus();
});
graphStatusMenu.addEventListener('keydown',event=>{
 if(event.key!=='Escape')return;
 const open=graphMenus.find(details=>details.open);
 if(open){event.preventDefault();closeGraphMenus();open.querySelector('summary').focus({preventScroll:true});}
});
new ResizeObserver(()=>{
 const net=$('#net').getBoundingClientRect(),position=graphStatusMenu.getBoundingClientRect();
 graphStatusMenu.style.setProperty('--graph-agent-list-width',Math.max(0,net.right-position.left-10)+'px');
 graphStatusMenu.style.setProperty('--graph-agent-list-height',Math.max(0,net.bottom-position.bottom-10)+'px');
}).observe($('#net'));

function paintGroupMeters(group,remainingByName){
 for(const button of group.menu.querySelectorAll('.graph-status-agent')){
  const remaining=remainingByName.get(OrreryPeople.target(button));
  let meter=button.querySelector('.agent-context-meter');
  if(remaining===null||remaining===undefined){
   if(meter){meter.remove();button.removeAttribute('aria-description');}
   continue;
  }
  if(!meter){
   meter=contextMeterValue(remaining);
   button.insertBefore(meter,button.querySelector('.graph-status-flag')||null);
  }else{
   meter.setAttribute('aria-valuenow',remaining);
   meter.title='Context remaining: '+remaining+'%';
   meter.firstElementChild.style.width=remaining+'%';
   meter.classList.toggle('is-low',remaining<20);
   meter.classList.toggle('is-warm',remaining>=20&&remaining<50);
  }
  button.setAttribute('aria-description',meter.title);
 }
}
function renderGraphCounts(data,observed,fresh){
 lastRosterObserved=observed;lastRosterFresh=fresh;
 const summary=$('#summary'), labels=[];
 const core=window.OrreryNetworkCore;
 const counts=core?.summarizeAgentCounts
  ?core.summarizeAgentCounts(observed?data.agents:[],network?.peerSnap||null)
  :(()=>{
   const running=observed?data.agents.filter(a=>a.running):[], works=a=>(a.act_disp??a.act_state)==='work';
   const working=running.filter(works);
   const waiting=running.filter(a=>!works(a));
   return {
    multiMachine:false,
    totalWorking:working.length,
    totalWaiting:waiting.length,
    groups:[{machineId:'local',machineName:'local',slug:'local',glyph:'',emoji:null,color:'#f2b65a',tone_token:'local',isLocal:true,
     working:working.length,waiting:waiting.length,
     agents:running.map(a=>({...a,displayName:a.name,isRemote:false,working:works(a),waiting:!works(a)}))}],
   };
  })();
 const allLive=counts.groups.flatMap(mg=>mg.agents);
 const attention=allLive.filter(needsReview);
 const matchList=(list,state)=>{
  const matched=list.filter(a=>state==='work'?a.working:a.waiting);
  if(state==='wait'){
   const attn=matched.filter(needsReview),rest=matched.filter(a=>!needsReview(a));
   return [...attn,...rest];
  }
  return matched;
 };
 for(const group of statusAgentMenus){
  const {state,label}=group;
  const totalCount=state==='work'?counts.totalWorking:counts.totalWaiting;
  const labelWithCount=label+': '+totalCount;
  const note=state==='work'&&attention.length?', need attention: '+attention.length:'';
  labels.push(labelWithCount+note);
  group.count.textContent=observed?String(totalCount):'–';
  group.details.classList.toggle('has-attention',state==='work'&&attention.length>0);
  group.trigger.title=label+': '+(observed?(fresh?'':'last known ')+totalCount+note:'unavailable');
  group.trigger.setAttribute('aria-label',group.trigger.title);
  const groupedItems=counts.groups.map(mg=>({mg,agents:matchList(mg.agents,state)})).filter(entry=>entry.agents.length>0);
  const signature=JSON.stringify([
   observed,
   counts.multiMachine,
   groupedItems.map(({mg,agents})=>[
    mg.machineId,mg.machineName,mg.glyph,mg.emoji||'',mg.color,mg.tone_token,mg.isLocal?1:0,
    agents.map(a=>[OrreryPeople.describe(a),a.name,a.displayName||'',a.provider,a.model,a.locality,a.act_state,a.access_mode]),
   ]),
  ]);
  // Context remaining moves on almost every poll. Building the rows again for
  // a percentage would redraw the whole menu; repaint only the meters instead.
  const meters=new Map();
  for(const {agents} of groupedItems)for(const a of agents)meters.set(a.name,contextRemaining(a));
  const meterKey=JSON.stringify([...meters]);
  if(group.signature===signature){
   if(group.meterKey!==meterKey){group.meterKey=meterKey;paintGroupMeters(group,meters);}
   continue;
  }
  group.signature=signature;group.meterKey=meterKey;
  const focus=group.menu.contains(document.activeElement)?OrreryPeople.target(document.activeElement):'';
  group.menu.replaceChildren();
  const buildRow=a=>{
   const displayLabel=OrreryPeople.describe(a).label;
   const button=node('button','graph-status-agent');button.type='button';OrreryPeople.identify(button,a.name,'name');
   OrreryPeople.draw(button,a);
   if(a.running===true&&a.access_mode==='full')button.querySelector('.graph-status-name').append(accessMark());
   const meter=contextMeter(a);
   if(meter){
    button.setAttribute('aria-description',meter.title);
    button.append(meter);
   }
   if(needsReview(a)){
    button.title=attentionReasons[a.act_state];
    button.setAttribute('aria-label',displayLabel+' · '+button.title);
    const flag=node('span','graph-status-flag '+a.act_state,a.act_state==='ask'?'!':'?');
    flag.setAttribute('aria-hidden','true');
    button.append(flag);
   }
   button.onclick=()=>{closeGraphMenus();group.trigger.focus({preventScroll:true});openGraphAgent(a.name,group.trigger);};
   return button;
  };
  if(counts.multiMachine){
   for(const {mg,agents} of groupedItems){
    const header=node('div','graph-status-machine');
    if(core?.machineBadgeNode){
     header.append(core.machineBadgeNode(mg,mg.isLocal));
    }else{
     const badge=node('span','machine-badge',(mg.emoji?mg.emoji+' ':'')+mg.machineName);
     badge.title=mg.machineName;
     if(mg.color)badge.style.color=mg.color;
     header.append(badge);
    }
    header.append(node('span','graph-status-machine-count',String(agents.length)));
    group.menu.append(header);
    for(const a of agents)group.menu.append(buildRow(a));
   }
  }else{
   for(const {agents} of groupedItems)for(const a of agents)group.menu.append(buildRow(a));
  }
  if(!groupedItems.length)group.menu.append(node('p','',observed?'No '+label.toLowerCase()+' agents':'Agent observations unavailable'));
  if(focus)(Array.from(group.menu.querySelectorAll('.graph-status-agent')).find(item=>OrreryPeople.target(item)===focus)||group.trigger).focus({preventScroll:true});
 }
 const label=observed?(fresh?'':'Last known: ')+labels.join(', '):'Agent counts unavailable';
 const status=$('#graph-count-label');
 if(status.textContent!==label)status.textContent=label;
 summary.classList.toggle('is-stale',observed&&!fresh);
 updateWorkspaceOrbitSummary();
}
function render(data){
 settleLoading();
 if(snapshot?.timeline.scope&&snapshot.timeline.scope!==data.timeline.scope){clearDetail();clearPair();resetMail();}
 snapshot=data;receivedAt=performance.now();applySwitched(data.agents);
 syncModelHosts();
 window.OrreryStickers?.observe(data.stickers);
 window.OrreryMobileTerminal?.restore?.();
 window.OrreryMobileTerminal?.refreshAgent?.();
 // The displayed roster is the projection's graph.nodes + agents union.
 // Mail success cannot establish an empty roster or agent status counts.
 const rosterSources=[data.sources.agents,data.sources.graph],mail=data.sources.mail;
 const rosterObserved=rosterSources.some(s=>s.observed_at!==null&&s.status!=='unavailable');
 const rosterFresh=rosterSources.every(s=>s.status==='available');
 renderGraphCounts(data,rosterObserved,rosterFresh);
 $('#observed').textContent='Observed '+time(data.observed_at);
 const notices=[];
 if(!rosterObserved)notices.push('Agent observations unavailable.');
 else if(!rosterFresh)notices.push('Agent observations are stale or incomplete. Counts are last known.');
 if(mail.status==='unavailable')notices.push('Mail observations unavailable.');
 else if(mail.status==='stale')notices.push('Mail observations are stale.');
 else if(!rosterObserved)notices.push('Mail metadata is available.');
 if(data.timeline.edges_truncated)notices.push('Graph is limited to 10,000 Mail links. Period counts are incomplete.');
 else if(data.graph.degraded)notices.push('Some graph metadata could not be read.');
 if(rosterObserved&&data.graph.unrepresented_edges)notices.push('Some Mail endpoints are outside the current roster.');
 if(data.period?.activity_unknown){const n=data.period.activity_unknown;notices.push(n+(n===1?' agent has an unknown activity time':' agents have unknown activity times')+(data.period.seconds===null?'.':n===1?' and is excluded from this period.':' and are excluded from this period.'));}
 showNotices(notices,data);
 renderAttention(data,rosterObserved,rosterFresh);
 refreshActivityRows();network.update(data);
 if(readingView==='activity'||tabletLayout)remoteMailLoad('latest');
 window.OrreryMobileWorkspace?.refresh();
 window.OrreryMobileConversation?.refreshProfiles?.();
 window.OrreryMobileConversation?.refreshActivity?.();
 for(const box of document.querySelectorAll('.reader-permissions[data-agent]'))paintPermissions(box);
 for(const box of document.querySelectorAll('.reader-summary[data-agent]'))paintRuntime(box);
 $('#snapshot-note').textContent='Snapshot observed '+time(data.observed_at)+'. Graph arcs show agent context remaining.';
}
function attentionFilter(name,reason){
 const button=node('button','event-state',reason);button.type='button';
 button.setAttribute('aria-label',reason+' · Filter activity for '+name);
 button.onclick=()=>showAgentActivity(name,mailOnly(findAgentEntry(name)?.agent)?'mail':'all');
 return button;
}
function renderAttention(data,rosterObserved,rosterFresh){
 const attention=$('#attention');attention.replaceChildren();
 const needs=data.agents.filter(a=>needsReview(a)||a.state==='unknown');
 renderHomeNotice(needs);
 const attentionCount=$('#attention-count');
 attentionCount.querySelector('b').textContent=rosterObserved?String(needs.length):'–';
 attentionCount.title=rosterObserved?'Needs attention: '+(rosterFresh?'':'last known ')+needs.length:'Attention count unavailable';
 attentionCount.querySelector('.sr-only').textContent=attentionCount.title;
 for(const a of needs){
  const review=needsReview(a);
  const row=node('div','attention-row '+(review?'review':'unknown'));
  row._agent=a;
  const reason=review?attentionReasons[a.act_state]:a.last_active?'Unknown · last active '+time(a.last_active):'Observation unavailable';
  const person=window.OrreryMobileTerminal.mail(a.name,a);
  OrreryPeople.draw(person,a);
  row.append(person,attentionFilter(a.name,reason));
  attention.append(row);
 }
}
function syncFilters(){
 document.querySelectorAll('[data-kind]').forEach(b=>{
  const selected=b.dataset.kind===kind;
  b.classList.toggle('active',selected);b.setAttribute('aria-pressed',String(selected));
 });
}
function markStale(message){
 if(snapshot){
  const elapsed=(performance.now()-receivedAt)/1000;
  const retained=structuredClone(snapshot);
  for(const source of Object.values(retained.sources)){
   if(source.status!=='unavailable')source.status='stale';
   if(source.age_seconds!==null)source.age_seconds+=elapsed;
  }
  // The relay keeps measurement times private, so a retained snapshot cannot
  // establish whether its decode readings are still fresh.
  for(const agent of retained.agents){
   delete agent.decode_tps;
   delete agent.decode_avg_tps;
   delete agent.decode_active;
   delete agent.decode_estimated;
  }
  render(retained);
 }
 showNotices([message,...(snapshot?lastNotices:[])],snapshot,message.includes('unavailable')?'Unavailable':'Stale');
}
let loadingStartedAt=0,loadingTimer=0,loadingStage='connecting…',loadingSettled=false,loadingFailed=false;
function paintLoading(){
 if(loadingSettled||!loadingStartedAt)return;
 const secs=Math.max(0,Math.floor((Date.now()-loadingStartedAt)/1000));
 const text='ACQUIRING TELEMETRY — '+loadingStage+' '+secs+'s';
 const netLoading=$('#net-loading');
 if(netLoading&&!netLoading.hidden)netLoading.textContent=text;
 const eventsLoading=$('#events-loading');
 if(eventsLoading)eventsLoading.textContent=text;
 if(!snapshot){const info=$('#netinfo');if(info)info.textContent=text;}
}
function startLoading(stage){
 if(loadingSettled)return;
 if(!loadingStartedAt)loadingStartedAt=Date.now();
 if(stage)loadingStage=stage;
 const netLoading=$('#net-loading');
 if(netLoading)netLoading.hidden=false;
 paintLoading();
 if(!loadingTimer)loadingTimer=setInterval(paintLoading,1000);
}
function setLoadingStage(stage){
 if(loadingSettled)return;
 loadingStage=stage;
 if(loadingStartedAt)paintLoading();
}
function stopLoading(){
 if(loadingTimer){clearInterval(loadingTimer);loadingTimer=0;}
 loadingStartedAt=0;
}
function settleLoading(){
 loadingSettled=true;
 loadingFailed=false;
 stopLoading();
 const netLoading=$('#net-loading');
 if(netLoading)netLoading.hidden=true;
}
let retryCount=0,refreshCount=0,fastRefresh=true,followedObservation=null;
const RETRY_DELAYS=[500,1000,2000,4000,10000];
const REFRESH_DELAYS=[1000,1500,2000,3000,5000];
// Restart only the two read paths. Link quality changes are frequent even
// on a healthy connection, so ignore bandwidth/RTT-only notifications.
const link=navigator.connection;
let transport=link?.type,lastReconnect=-Infinity;
function reconnect(){
 if(document.hidden||performance.now()-lastReconnect<250)return;
 lastReconnect=performance.now();retryCount=0;
 active?.abort();refreshNow();
 window.dispatchEvent(new Event('reader-reconnect'));
}
window.addEventListener('online',reconnect);
link?.addEventListener('change',()=>{
 const previous=transport;transport=link.type;
 if(transport!==previous&&transport!=='none'&&navigator.onLine!==false)reconnect();
});
async function poll(){
 if(document.hidden)return;
 if(active){pending=true;return;}
 if(!loadingSettled&&!loadingFailed&&!loadingTimer)startLoading('loading snapshot…');
 const controller=new AbortController(),windowAtStart=desiredWindow;active=controller;
 const timeout=setTimeout(()=>controller.abort(),8000);
 let nextDelay=13000;
 try{
  const response=await fetch('/view/snapshot?window='+windowAtStart,{signal:controller.signal,cache:'no-store',credentials:'same-origin',referrerPolicy:'no-referrer'});
  if(response.status===503){
   nextDelay=RETRY_DELAYS[Math.min(retryCount++,RETRY_DELAYS.length-1)];
   if(!loadingSettled&&!loadingFailed)setLoadingStage('retrying after 503 busy…');
   return;
  }
  if(!response.ok)throw Error('unavailable');
  const data=await response.json();
  if(windowAtStart!==desiredWindow){pending=true;return;}
  if(data.schema!==1)throw Error('unavailable');
  if(retryCount){
   retryCount=0;
   window.dispatchEvent(new Event('reader-recovered'));
  }
  if(data.refreshing===true){
   if(fastRefresh)nextDelay=REFRESH_DELAYS[Math.min(refreshCount++,REFRESH_DELAYS.length-1)];
   // Collect the background refresh once per healthy observation. A stuck
   // or failed roster must not turn the regular poll into a retry loop.
   else if(data.sources.agents.status==='available'){
    if(data.sources.agents.observed_at!==followedObservation){
     followedObservation=data.sources.agents.observed_at;
     refreshCount=1;nextDelay=2000;
    }else if(refreshCount){
     // The early read was still pending. Keep the original 2 + 11s cycle.
     refreshCount=0;nextDelay=11000;
    }
   }
  }else{
   retryCount=0;refreshCount=0;fastRefresh=false;
  }
  noteUiVersion(data.ui_version);
  render(data);
  if(switched.size)nextDelay=2000;
 }catch(_){
  if(controller.signal.aborted&&(pending||document.hidden))return;
  if(windowAtStart===desiredWindow){
   nextDelay=RETRY_DELAYS[Math.min(retryCount++,RETRY_DELAYS.length-1)];
   if(!loadingSettled){
    loadingFailed=true;stopLoading();
    const msg='SIGNAL LOST — observations unavailable · retrying…';
    const netLoading=$('#net-loading');if(netLoading){netLoading.hidden=false;netLoading.textContent=msg;}
    const eventsLoading=$('#events-loading');if(eventsLoading)eventsLoading.textContent=msg;
    const info=$('#netinfo');if(info)info.textContent='SIGNAL LOST — observations unavailable';
   }
   markStale('Observations unavailable. The last snapshot is retained.');
  }
 }finally{
  clearTimeout(timeout);active=null;clearTimeout(timer);
  const checking=window.OrreryMobileTerminal?.checkingSettings?.();
  if(checking){
   nextDelay=2000;
   if(checking==='peer')network.pollPeerSnapshot(true);
  }
  if(!document.hidden){const soon=pending;pending=false;timer=setTimeout(poll,soon?0:nextDelay);}
 }
}
tabletView.addEventListener('change',syncView);
window.addEventListener('resize',()=>{if(tabletView.matches!==tabletLayout)syncView();});
document.querySelectorAll('[data-view]').forEach(b=>b.onclick=()=>{
 showView(b.dataset.view);
 $('[data-view]:not([hidden])')?.focus({preventScroll:true});
});
$('#graph-search-toggle').onclick=()=>setGraphSearch($('#graph-search').hidden);
$('#graph-search').addEventListener('keydown',event=>{
 if(event.key==='Escape'){
  dismissSearch();
 }
});
document.querySelectorAll('[data-kind]').forEach(b=>b.onclick=()=>{clearDetail();kind=b.dataset.kind;syncFilters();renderActivity();});
$('#agent-filter').onclick=()=>{clearDetail();agentFilter='';renderActivity();};
let previousFocus=null;
function graphDetailsText(){
 const content=$('#observation-notice .observation-content')||$('.observation-content');
 if(!content)return [];
 return [...content.children].filter(item=>!item.hidden).map(item=>
  item.id === 'peer-machines-legend' ? [...item.children].map(el=>el.textContent).join(' · ') : item.textContent);
}
function syncSettingsActions(){
 const select=$('[aria-label="Select agents on the graph"]');
 const selectButton=$('#settings-select-agents');
 if(selectButton)selectButton.hidden=!select||!!select.hidden;
 const details=$('#settings-details'),detailsButton=$('#settings-graph-details');
 if(details&&detailsButton)detailsButton.setAttribute('aria-expanded',String(!details.hidden));
}
function settings(open,returnFocus=null){
 const panel=$('#settings');
 if(!panel)return;
 panel.hidden=!open;panel.setAttribute('aria-hidden',String(!open));
 $('#settings-btn')?.setAttribute('aria-expanded',String(open));
 if(open){
  network?.syncControls?.();if(!network?.peerSnap)network?.pollPeerSnapshot?.(true);
  syncSettingsActions();previousFocus=returnFocus||document.activeElement;$('#settings-close')?.focus?.();
 }else{
  const details=$('#settings-details');
  if(details){details.hidden=true;details.replaceChildren?.();}
  syncSettingsActions();previousFocus?.focus?.();
 }
}
$('#settings-btn').onclick=()=>settings($('#settings')?.hidden);
$('#settings-close')?.addEventListener?.('click',()=>settings(false));
$('#settings-graph-details')?.addEventListener?.('click',()=>{
 const details=$('#settings-details');
 if(!details)return;
 if(details.hidden){
  details.replaceChildren?.(...graphDetailsText().map(text=>node('p','',text)));
  details.hidden=false;
 }else{
  details.hidden=true;details.replaceChildren?.();
 }
 syncSettingsActions();
});
$('#settings-select-agents')?.addEventListener?.('click',()=>{
 const select=$('[aria-label="Select agents on the graph"]');
 if(!select||select.hidden)return;
 settings(false);closeHome(false,true);select.click();
});
$('#settings-fullscreen')?.addEventListener?.('click',()=>{
 settings(false);closeHome(false,true);$('#graph-fullscreen')?.click?.();
});
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!$('#settings').hidden){settings(false);e.stopImmediatePropagation();}});
let periodTimer=0;
const range=$('#time-window');
const periodSheet=$('#period-sheet'),periodButtons=[...document.querySelectorAll('[data-period]')];
let periodFocus=null;
function openPeriod(){
 if(!$('#settings').hidden)settings(false);
 periodFocus=document.activeElement;
 periodSheet.showModal();document.documentElement.classList.add('period-open');
 periodButtons.forEach(b=>b.setAttribute('aria-expanded','true'));
 (range.disabled?$('#period-close'):range).focus({preventScroll:true});
}
periodButtons.forEach(b=>b.onclick=openPeriod);
$('#period-close').onclick=()=>periodSheet.close();
periodSheet.addEventListener('keydown',e=>{
 if(e.key!=='Tab')return;
 const stops=[...periodSheet.querySelectorAll('button,input')].filter(x=>!x.disabled),first=stops[0],last=stops[stops.length-1];
 if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus();}
 else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}
});
periodSheet.addEventListener('click',e=>{
 const r=periodSheet.getBoundingClientRect();
 if(e.target===periodSheet&&(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom))periodSheet.close();
});
periodSheet.addEventListener('close',()=>{
 document.documentElement.classList.remove('period-open');
 periodButtons.forEach(b=>b.setAttribute('aria-expanded','false'));
 if(periodFocus?.isConnected)periodFocus.focus({preventScroll:true});
});
function periodLabel(text){
 $('#period-label').textContent=text;
 periodButtons.forEach(b=>{
  b.querySelector('span').textContent=text==='All history'?'∞':text.replace('Last ','').replace(' min','m');
  const label='Change time range: '+text;
  b.title=label+'. Applies to Graph and Activity.';b.setAttribute('aria-label',label);
 });
}
range.value=Math.round(Math.log(1440/15)/Math.log(43200/15)*1000);
range.setAttribute('aria-valuetext',duration(86400));
window.OrrerySpawnControls?.mountScrubber(range, {
 stops:[0,Number(range.value),1000],
 stopLabels:['15 min','24h','30 days'],
 formatValue:value=>duration(minutesAt(value)*60),
});
function choosePeriod(all){
 clearDetail();clearPair();resetMail();
 const minutes=minutesAt(Number(range.value));
 const nextWindow=all?'all':minutes===1440?'day':'m'+minutes;
 if(nextWindow!==desiredWindow)network.comets.pause();
 desiredWindow=nextWindow;fastRefresh=true;refreshCount=0;
 range.disabled=all;$('#all-history').setAttribute('aria-pressed',String(all));
 periodLabel(duration(all?null:minutes*60));
 range.setAttribute('aria-valuetext',duration(minutes*60));
 clearTimeout(periodTimer);clearTimeout(timer);
 periodTimer=setTimeout(poll,200);
}
range.oninput=()=>choosePeriod(false);
$('#all-history').onclick=()=>choosePeriod(desiredWindow!=='all');
document.addEventListener('visibilitychange',()=>{
 clearTimeout(timer);if(document.hidden){clearDetail();clearPair();cancelMail();active?.abort();network.pause();stopLoading();}else{fastRefresh=true;refreshCount=0;retryCount=0;poll();network.run();}
});
window.addEventListener('pagehide',()=>{clearDetail();clearPair();cancelMail();active?.abort();network.pause();stopLoading();});

let openRoute=null;
function mailButton(event,period,stamp=null,relay=''){
 const route=node('div','mail-route'+(stamp?' activity-mail':''));
 route.dataset.event=event.key;
 const fromName=event._from||event.source,toName=event._to||event.target;
 const origin=relay?{slug:decodeURIComponent(relay.split('/').pop())}:null;
 const parties=event._parties||[event.source,event.target].map(n=>mailParty(n,eventMachine(n,origin)));
 if(event._from&&event._to&&!event._parties){parties[0]=event._from;parties[1]=event._to;}
 const from=person(fromName,parties[0]),to=person(toName,parties[1]);
 const recipient=event.kind==='cc'?'Cc':'To';
 const path=node('div','mail-parties');
 const labels=[];
 for(const [el,name,target,machine,color,id] of [
  [from,fromName,parties[0],event._fromMachine,event._fromColor,event.source_agent_id],
  [to,toName,parties[1],event._toMachine,event._toColor,event.target_agent_id]]){
  const label=machine?name+' · '+machine:name;
  labels.push(label);
  if(machine){
   el.title=label;el.setAttribute('aria-label',name+' ('+machine+')');
   if(target.includes('@'))el.append(node('small','mail-machine',machine));
  }
  const tint=color||machineForAgentName(target)?.color;
  if(tint)el.querySelector('.name').style.setProperty('color',String(tint));
  const button=window.OrreryMobileTerminal.mail(target,{mail_instance_id:event.mail_instance_id,mail_agent_id:id});
  button.append(el);
  if(el===to)path.append(recipient==='Cc'?node('span','mail-arrow mail-cc','Cc'):node('span','mail-arrow','→'));
  path.append(button);
 }
 const clock=stamp||node('time','',time(event.event_at));
 route.title=labels.join(' → ')+' · '+recipient;
 route.setAttribute('aria-label','Read Mail from '+labels[0]+' · '+recipient+' '+labels[1]+' · '+clock.textContent);
 const toggle=node('button','mail-toggle');toggle.type='button';
 toggle.setAttribute('aria-expanded','false');
 if(!event.subject)toggle.setAttribute('aria-label',route.getAttribute('aria-label'));
 if(typeof event.subject==='string'){
  path.append(clock);
  toggle.append(node('strong','mail-title',event.subject||'(No subject)'));
  if(event.excerpt)toggle.append(node('span','mail-excerpt',event.excerpt));
  route.append(path,toggle);
 }else{
  toggle.classList.add('mail-compact');
  toggle.append(icon('mail'),clock);path.append(toggle);route.append(path);
 }
 route.onclick=click=>{
  if(click?.target?.closest?.('.activity-person,#message-body'))return;
  if(openRoute===route){clearDetail();return;}
  openMessage(event,period,relay,route,toggle);
 };
 return route;
}
function clearDetail(close=true){
 detailGeneration++;detailController?.abort();detailController=null;
 const sheet=$('#message-sheet');
 const returnFocus=openRoute&&sheet.contains?.(document.activeElement);
 if(close&&sheet.open)sheet.close();
 if(openRoute){
  openRoute.querySelector('.mail-toggle').setAttribute('aria-expanded','false');
  openRoute.classList.remove('expanded');
  if(returnFocus)openRoute.querySelector('.mail-toggle').focus({preventScroll:true});
  openRoute=null;
  document.body.append(sheet);
 }
 for(const id of ['message-status','message-subject','message-body'])$('#'+id).textContent='';
}
async function openMessage(event,period,relay,route,toggle){
 const viewport=route.closest?.('.mail-sheet,#activity');
 const top=viewport&&route.getBoundingClientRect().top;
 clearDetail();
 const generation=detailGeneration,controller=new AbortController();detailController=controller;
 const sheet=$('#message-sheet');
 openRoute=route;route.classList.add('expanded');
 toggle.setAttribute('aria-expanded','true');
 route.append(sheet);sheet.open=true;
 if(document.activeElement===toggle)$('#message-close').focus({preventScroll:true});
 $('#message-subject').textContent=event.subject||'';
 $('#message-status').textContent='Loading…';
 if(viewport)viewport.scrollTop+=route.getBoundingClientRect().top-top;
 const timeout=setTimeout(()=>controller.abort(),8000);
 try{
  const response=await fetch(relay+'/view/message?'+new URLSearchParams({window:period,event:event.key}),{signal:controller.signal,cache:'no-store',credentials:'same-origin',referrerPolicy:'no-referrer'});
  const data=await response.json();
  if(generation!==detailGeneration||document.hidden||!sheet.open)return;
  if(!response.ok||!data.event||['key','source','target','kind','event_at'].some(k=>data.event[k]!==event[k])||typeof data.subject!=='string'||typeof data.body!=='string')throw Error('unavailable');
  $('#message-subject').textContent=data.subject||'(No subject)';
  const body=$('#message-body'),markdown=window.OrreryConversationMarkdown;
  if(markdown)markdown.renderDocument(data.body,body,{codeControls:true});
  else body.textContent=data.body;
  $('#message-status').textContent=[data.subject_truncated?'Subject shortened to 512 characters.':'',data.body_truncated?'Body shortened to 64 KiB.':''].filter(Boolean).join(' ');
 }catch(_){if(generation===detailGeneration&&sheet.open){$('#message-status').textContent='This event expired, changed or could not be read. Close and refresh its metadata.';}}
 finally{clearTimeout(timeout);if(generation===detailGeneration)detailController=null;}
}
$('#message-sheet').addEventListener('keydown',event=>{
 if(event.key==='Escape'){event.stopPropagation();clearDetail();}
});
$('#message-close').onclick=event=>{event?.stopPropagation?.();clearDetail();};
$('#message-sheet').addEventListener('close',()=>{if(!$('#message-sheet').open)clearDetail(false);});
function cancelMail(){mailGeneration++;mailController?.abort();mailController=null;}
function resetMail(){
 allStatesExpanded=false;
 localPreview?.controller.abort();localPreview=null;
 cancelMail();mailPage=null;mailPositions=[null];mailPosition=0;$('#mail-page-error').textContent='';
 remoteMail.generation++;remoteMail.controller?.abort();remoteMail.controller=null;remoteMail.loading=false;
 remoteMail.active=false;remoteMail.events=[];remoteMail.states=[];remoteMail.statesTruncated=false;remoteMail.cursors={};remoteMail.errors={};remoteMail.history=[];remoteMail.window=null;remoteMail.machinesKey='';
}
async function mailMove(older){
 if(!snapshot)return;
 clearDetail();
 if(remoteMail.active)return remoteMailLoad(older?'older':'newer');
 cancelMail();
 const positions=mailPositions.slice();let position=mailPosition;
 if(older){const next=mailPage?mailPage.next_cursor:snapshot.timeline.next_cursor;if(!next)return;positions.splice(position+1);positions.push(next);position++;if(positions.length>20){positions.shift();position--;}}
 else{if(!position)return;position--;}
 const cursor=positions[position];
 if(cursor===null){mailPage=null;mailPosition=position;mailPositions=positions;renderActivity();$('#activity').scrollIntoView({block:'start',behavior:'instant'});return;}
 const generation=mailGeneration,window=snapshot.window,controller=new AbortController();mailController=controller;renderActivity();
 const timeout=setTimeout(()=>controller.abort(),8000);
 try{
  const response=await activityPage('',new URLSearchParams({window,cursor}),controller.signal);const data=await response.json();
  if(generation!==mailGeneration||document.hidden)return;
  if(!response.ok||data.window!==window||!Array.isArray(data.events))throw Error('page unavailable');
  mailPage=data;mailPositions=positions;mailPosition=position;$('#mail-page-error').textContent='';renderActivity();$('#activity').scrollIntoView({block:'start',behavior:'instant'});
 }catch(_){if(generation===mailGeneration)$('#mail-page-error').textContent='Mail page unavailable or expired. Your current page is retained.';}
 finally{clearTimeout(timeout);if(generation===mailGeneration){mailController=null;renderActivity();}}
}
$('#mail-older').onclick=()=>mailMove(true);$('#mail-newer').onclick=()=>mailMove(false);
function resetPairEvents(){
 // A row can acquire the shared sheet while the next page is in flight.
 if(openRoute?.closest?.('#pair-events'))clearDetail();
 const container=$('#pair-events');container.replaceChildren();return container;
}
function clearPair(close=true){
 pairGeneration++;pairController?.abort();pairController=null;pair=null;
 resetPairEvents();$('#pair-status').textContent='';
 if(close&&$('#pair-sheet').open)$('#pair-sheet').close();
}
function openPair(a,b){
 if(!snapshot)return;
 clearDetail();clearPair(false);
 // Both ends on one other machine: ask that machine, with the unqualified
 // names its own Mail reader knows. The sheet keeps the qualified labels.
 const left=findRemotePeerAgent(a),right=findRemotePeerAgent(b);
 const remote=left&&right&&left.machineSlug===right.machineSlug?left:null;
 // One local and one remote end: each machine only stores the mail it
 // received, so ask both readers and merge their pages as one timeline.
 const one=!remote&&(left&&!right?left:right&&!left?right:null);
 const localMachine=one?(network?.peerSnap?.machines||[]).find(m=>m&&m.isLocal===true):null;
 const localName=left?b:a;
 const mixed=one&&localMachine?{
   localName,remoteBase:one.baseName,
   localShadow:localName+'@'+String(localMachine.name||localMachine.slug||''),
   remoteQualified:one.machineSlug?one.baseName+'@'+one.machineSlug:one.name,
   remotePrefix:one.relayPrefix,remoteFirst:Boolean(left),
 }:null;
 pair={a:remote?left.baseName:a,b:remote?right.baseName:b,relayPrefix:remote?remote.relayPrefix:'',direction:'both',window:snapshot.window,positions:[null],position:0,data:null,mixed,events:[],history:[],cursors:{local:null,remote:null}};
 $('#pair-title').textContent=a+' ↔ '+b;$('#pair-period').textContent=duration(snapshot.period.seconds)+' · To/Cc recipient events';
 const buttons=[...$('#pair-directions').querySelectorAll('button')];
 buttons[1].textContent=a+' → '+b;buttons[2].textContent=b+' → '+a;buttons[1].hidden=buttons[2].hidden=a===b;
 if(!$('#pair-sheet').open)$('#pair-sheet').showModal();
 pairLoad();
}
function pairLabels(context,name){
 const m=context.mixed;if(!m)return name;
 const lower=String(name).toLowerCase();
 if(lower===m.localShadow.toLowerCase())return m.localName;
 if(lower===m.remoteBase.toLowerCase())return m.remoteQualified;
 return name;
}
function mixedSources(context){
 const m=context.mixed,all=[
  {key:'local',prefix:'',a:m.remoteQualified,b:m.localName},
  {key:'remote',prefix:m.remotePrefix,a:m.localShadow,b:m.remoteBase},
 ];
 const forward=m.remoteFirst?all[0]:all[1],reverse=m.remoteFirst?all[1]:all[0];
 return context.direction==='forward'?[forward]:context.direction==='reverse'?[reverse]:all;
}
function renderMixedPair(context){
 const container=resetPairEvents();
 for(const event of context.events){const article=node('article','event');article.append(mailButton(event,context.window,null,event._relay));container.appendChild(article);}
 const more=context.activeSources.some(source=>context.cursors[source.key]);
 $('#pair-status').textContent=context.events.length?(more?'Up to 200 events per machine. More metadata is available.':'End of matching Mail metadata.'):'No matching Mail events observed.';
}
async function pairLoadMixed(move=0){
 if(!pair)return;clearDetail();pairGeneration++;pairController?.abort();
 const generation=pairGeneration,context=pair;
 if(move>0&&!mixedSources(context).some(source=>context.cursors[source.key]))return;
 if(move<0&&!context.history.length)return;
 if(move<0){
  const prior=context.history.pop();context.events=prior.events;context.cursors=prior.cursors;
  pairController=null;renderMixedPair(context);$('#pair-newer').disabled=!context.history.length;$('#pair-older').disabled=!context.activeSources.some(source=>context.cursors[source.key]);return;
 }
 if(move>0)context.history.push({events:context.events,cursors:{...context.cursors}});
 const controller=new AbortController();pairController=controller;context.activeSources=mixedSources(context);
 $('#pair-status').textContent='Loading metadata…';$('#pair-newer').disabled=$('#pair-older').disabled=true;
 for(const button of $('#pair-directions').querySelectorAll('button'))button.setAttribute('aria-pressed',String(button.dataset.direction===context.direction));
 const cursors={...context.cursors},fetched=[],timeout=setTimeout(()=>controller.abort(),8000);
 try{
  await Promise.all(context.activeSources.map(async source=>{
   if(move>0&&!cursors[source.key])return;
   const query=new URLSearchParams({window:context.window,a:source.a,b:source.b,direction:'forward'});
   if(cursors[source.key])query.set('cursor',cursors[source.key]);
   const response=await fetch(source.prefix+'/view/mail?'+query,{signal:controller.signal,cache:'no-store',credentials:'same-origin'});const data=await response.json();
   if(!response.ok||data.window!==context.window||data.direction!=='forward'||!Array.isArray(data.events))throw Error('unavailable');
   cursors[source.key]=data.next_cursor||null;
   for(const event of data.events)fetched.push({...event,_relay:source.prefix,_from:pairLabels(context,event.source),_to:pairLabels(context,event.target)});
  }));
  if(generation!==pairGeneration||pair!==context||document.hidden)return;
  context.cursors=cursors;context.events=[...context.events,...fetched].sort((x,y)=>y.event_at-x.event_at);
  $('#pair-sheet').scrollTop=0;renderMixedPair(context);
 }catch(_){if(generation===pairGeneration)$('#pair-status').textContent='Pair metadata unavailable or expired. Previous matching page is retained if present.';}
 finally{clearTimeout(timeout);if(generation===pairGeneration){pairController=null;$('#pair-newer').disabled=!context.history.length;$('#pair-older').disabled=!context.activeSources.some(source=>context.cursors[source.key]);$('#pair-page-label').textContent=context.history.length?'Older Mail':'Latest matching Mail';}}
}
async function pairLoad(move=0){
 if(!pair)return;
 if(pair.mixed)return pairLoadMixed(move);
 clearDetail();pairGeneration++;pairController?.abort();
 const generation=pairGeneration,context=pair,positions=context.positions.slice();let position=context.position;
 if(move>0){if(!context.data?.next_cursor)return;positions.splice(position+1);positions.push(context.data.next_cursor);position++;if(positions.length>20){positions.shift();position--;}}
 else if(move<0){if(!position)return;position--;}
 const controller=new AbortController();pairController=controller;$('#pair-status').textContent='Loading metadata…';
 $('#pair-newer').disabled=$('#pair-older').disabled=true;
 for(const button of $('#pair-directions').querySelectorAll('button'))button.setAttribute('aria-pressed',String(button.dataset.direction===context.direction));
 const query=new URLSearchParams({window:context.window,a:context.a,b:context.b,direction:context.direction});
 if(positions[position])query.set('cursor',positions[position]);
 const timeout=setTimeout(()=>controller.abort(),8000);
 try{
  const response=await fetch(context.relayPrefix+'/view/mail?'+query,{signal:controller.signal,cache:'no-store',credentials:'same-origin'});const data=await response.json();
  if(generation!==pairGeneration||pair!==context||document.hidden)return;
  if(!response.ok||data.window!==context.window||data.direction!==context.direction||!Array.isArray(data.events))throw Error('unavailable');
  context.data=data;context.positions=positions;context.position=position;$('#pair-sheet').scrollTop=0;
  const container=resetPairEvents();
  for(const event of data.events){const article=node('article','event');article.append(mailButton(event,context.window,null,context.relayPrefix));container.appendChild(article);}
  $('#pair-status').textContent=data.events.length?(data.next_cursor?'Up to 200 events. More metadata is available.':'End of matching Mail metadata.'):'No matching Mail events observed.';
 }catch(_){if(generation===pairGeneration)$('#pair-status').textContent='Pair metadata unavailable or expired. Previous matching page is retained if present.';}
 finally{clearTimeout(timeout);if(generation===pairGeneration){pairController=null;$('#pair-newer').disabled=!context.position;$('#pair-older').disabled=!context.data?.next_cursor;$('#pair-page-label').textContent=context.position?'Older Mail':'Latest matching Mail';}}
}
$('#pair-close').onclick=()=>{clearDetail();clearPair();};
$('#pair-sheet').addEventListener('close',()=>{if(!$('#pair-sheet').open){clearDetail();clearPair(false);}});
$('#pair-directions').querySelectorAll('button').forEach(button=>button.onclick=()=>{
 if(!pair||pair.direction===button.dataset.direction)return;clearDetail();pair.direction=button.dataset.direction;pair.positions=[null];pair.position=0;pair.data=null;pair.events=[];pair.history=[];pair.cursors={local:null,remote:null};resetPairEvents();pairLoad();
});
$('#pair-newer').onclick=()=>pairLoad(-1);$('#pair-older').onclick=()=>pairLoad(1);
// Browser clocks can differ from the host; age advances from the reported
// observation age plus local elapsed time, not by pretending clocks agree.
setInterval(()=>{
 if(!snapshot||document.hidden)return;
 const elapsed=(performance.now()-receivedAt)/1000;
 if(Object.values(snapshot.sources).some(s=>s.age_seconds!==null&&s.age_seconds+elapsed>30)){
  markStale('Observations are stale. Showing the last snapshot.');
 }
},5000);
/* How to close each open roster panel, front first. */
const openMenus=()=>[
 inline&&endInline,
 !$('#settings').hidden&&(()=>settings(false)),
 ...homeParents.map(()=>homeBack),
 (!controls.hidden||!more.hidden)&&(()=>closeHome()),
 graphMenus.some(details=>details.open)&&(()=>closeGraphMenus()),
 !$('#graph-search').hidden&&dismissSearch,
 (readingView==='activity'||searchOrigin==='activity')&&!tabletLayout&&!$('#mobile-main').matches('.workspace-active,.workspace-picking')&&(()=>showView('graph')),
].filter(Boolean);
window.OrreryMobileMenus=openMenus;
// Fullscreen the body, not the SVG/panel: modal sheets must remain descendants
// of the native fullscreen element. Unsupported/rejected API uses CSS only.
function initGraphFullscreen(){
 const root=document.documentElement,button=$('#graph-fullscreen');
 const notice=$('#observation-notice');
 const buttonIcon=button.querySelector('use');
 function setExpanded(expanded){
  const label=expanded?'Close expanded graph':'Expand graph';
  button.title=label;button.setAttribute('aria-label',label);button.setAttribute('aria-expanded',String(expanded));
  buttonIcon.setAttribute('href',expanded?'#icon-collapse':'#icon-expand');
 }
 let active=false,nativeOwned=false,generation=0,sequence=0,entry=0,backEntry=null,scroll=null;
 let oldRestoration=null,size=network.dimensions();
 const ownHistory=()=>entry&&history.state?.orreryGraphFullscreen===entry;
 const closeTop=(peel=false)=>{
  const dialogs=[...document.querySelectorAll('dialog[open]')],top=dialogs.at(-1);
  if(top){
   if(top.id==='terminal-sheet'){if(!peel||!window.OrreryMobileTerminal.dismissLayer?.())window.OrreryMobileTerminal.close();}
   else top.close();
   return true;
  }
  const [close]=openMenus();close?.();return Boolean(close);
 };
 const resize=()=>{
  if($('#graph-panel').hidden)return;
  const next=network.dimensions();
  if(next.w===size.w&&next.h===size.h)return;
  if(network.userView){
   const v=network.view,cx=v.vx+size.w/v.k/2,cy=v.vy+size.h/v.k/2;
   network.view={k:v.k,vx:cx-next.w/v.k/2,vy:cy-next.h/v.k/2};network.applyView();
  }else network.fit();
  size=next;
 };
 new ResizeObserver(resize).observe(network.net);
 function exit(pop=true){
  if(!active)return;
  const remove=pop&&ownHistory(),restore=scroll,restoration=oldRestoration,g=++generation;active=false;nativeOwned=false;
  root.classList.remove('graph-fullscreen');delete root.dataset.graphDisplay;
  notice.open=false;setExpanded(false);
  const finished=document.fullscreenElement===document.body?document.exitFullscreen().catch(()=>{}):Promise.resolve();
  if(restoration!==null)history.scrollRestoration=restoration;
  if(remove)window.OrreryMobileBack.leave(backEntry);
  // Native exit can reset scrolling after the first frame. Restore only once
  // it has settled, and never let an older exit move a newly expanded graph.
  finished.then(()=>requestAnimationFrame(()=>requestAnimationFrame(()=>{
   if(active||g!==generation)return;
   resize();if(restore)window.scrollTo({left:restore.x,top:restore.y,behavior:'instant'});
   button.focus({preventScroll:true});
  })));
 }
 function enter(){
  if(active)return;active=true;nativeOwned=false;const g=++generation;
  size=network.dimensions();scroll={x:scrollX,y:scrollY};
  oldRestoration=history.scrollRestoration;entry=++sequence;
  // Mode only: no agent, target proof, draft, preview or intent in history/URL.
  backEntry=window.OrreryMobileBack.enter({orreryGraphFullscreen:entry});
  history.scrollRestoration='manual';
  root.classList.add('graph-fullscreen');root.dataset.graphDisplay='css';
  setExpanded(true);
  requestAnimationFrame(resize);
  if(document.fullscreenEnabled&&typeof document.body.requestFullscreen==='function'){
   try{
    Promise.resolve(document.body.requestFullscreen()).then(()=>{
     if(!active){if(document.fullscreenElement===document.body)document.exitFullscreen().catch(()=>{});return;}
     if(g!==generation)return;
     nativeOwned=document.fullscreenElement===document.body;
     if(nativeOwned)root.dataset.graphDisplay='native';
    }).catch(()=>{});
   }catch(_){} // CSS expansion already works; never change permissions.
  }
 }
 button.onclick=()=>active?exit():enter();
 window.addEventListener('popstate',()=>{
  // Only when its own entry went; sheets and panels above it have theirs.
  if(active&&!ownHistory()&&!window.OrreryMobileTerminal?.handlesBack?.())exit(false);
 });
 document.addEventListener('keydown',e=>{
  if(!active||e.key!=='Escape')return;e.preventDefault();e.stopImmediatePropagation();
  if(!closeTop(true))exit();
 },true);
 document.addEventListener('fullscreenchange',()=>{
  if(document.fullscreenElement===document.body){if(active){nativeOwned=true;root.dataset.graphDisplay='native';}return;}
  if(active&&nativeOwned){while(closeTop()){}exit();}
 });
 window.addEventListener('pagehide',()=>{if(active){while(closeTop()){}exit(false);}});
 return {exit};
}
graphFullscreen=initGraphFullscreen();
// The dock mirrors the existing routes; the graph and Reader keep their own state.
const home=$('#phone-home'),controls=$('#orbit-controls'),more=$('#home-menu'),detail=$('#orbit-detail');
const orbit=$('#home-orbit'),extras=$('#home-more'),slider=$('#orbit-range');
const homeAction=name=>home.querySelector('[data-home="'+name+'"]');
let homeParents=[],activeRoster=null,rosterVersion='';
const entry=$('#orbit-entry'),direct=$('#orbit-inline'),axis=$('#entry-range'),sentence=$('#orbit-sentence');
let inline=false,origin=null,directRoster=false;
const reducedMotion=matchMedia('(prefers-reduced-motion: reduce)');
let workspaceSheetOpen=false,sheetAnimation=null,sheetClosing=false;
const workspaceActive=()=>$('#mobile-main')?.matches?.('.workspace-active,.workspace-picking')===true;
function updateWorkspaceOrbitSummary(){
 const summary=document.querySelector?.('.workspace-orbit-summary');
 if(!summary)return;
 const main=$('#mobile-main');
 const visible=main?.matches?.('.workspace-active,.workspace-picking')===true &&
  main.dataset?.terminalLayout === 'graph' && $('#graph-panel')?.hidden !== true &&
  !network?.worktrees && document.body?.classList?.contains('workspace-orbit-open') !== true;
 summary.hidden=!visible;
 if(!visible)return;
 const period=range.disabled ? 'All history' : ($('.graph-period span')?.textContent || '24h');
 const work=$('#working-count')?.textContent||'—',wait=$('#waiting-count')?.textContent||'—';
 const label=period+' · '+work+' working · '+wait+' waiting';
 const summaryButton=summary.querySelector?.('button');
 if(summaryButton){
  summaryButton.title=label+' · Orbit controls';
  summaryButton.setAttribute('aria-label',summaryButton.title);
  const text=summary.querySelector?.('.workspace-orbit-summary-text');
  if(text)text.textContent=label+' ›';
 }
}
try{localStorage.removeItem('orrery.mobile.orbitTrial');}catch{}
function updateEntry(){
 const on=orbit.getAttribute('aria-pressed')==='true';
 entry.hidden=!on||home.hidden;
 if(entry.hidden)inline=false;
 const period=range.disabled?'All history':$('.graph-period span').textContent;
 const work=$('#working-count').textContent||'—',wait=$('#waiting-count').textContent||'—';
 $('#entry-time').textContent=period;
 $('#entry-work b').textContent=work;
 $('#entry-wait b').textContent=wait;
 sentence.hidden=inline;
 direct.hidden=!sentence.hidden;
 axis.value=range.value;axis.disabled=range.disabled;
 axis.setAttribute('aria-valuetext',period);
 direct.querySelector('output').textContent=period;
 direct.style.setProperty('--at',axis.value/10+'%');
 updateWorkspaceOrbitSummary();
}
function endInline(){
 inline=false;updateEntry();window.OrreryMobileBack?.sync();
}
$('#entry-time').onclick=()=>{
 if(range.disabled){showOrbit();return;}
 inline=true;updateEntry();axis.focus({preventScroll:true});window.OrreryMobileBack?.sync();
};
$('#entry-done').onclick=endInline;
$('#entry-open').onclick=()=>showOrbit();
for(const key of ['work','wait'])$('#entry-'+key).onclick=()=>{
 showOrbit(key==='work');
};
let priorRange;
axis.onpointerdown=()=>{priorRange=axis.value;};
axis.onpointercancel=()=>{
 if(priorRange!=null){axis.value=priorRange;axis.oninput();priorRange=null;}
};
axis.oninput=()=>{slider.value=axis.value;slider.oninput();};
direct.querySelector('label').onclick=()=>{if(range.disabled)showOrbit();};
document.addEventListener('pointerdown',e=>{if(inline&&!entry.contains(e.target))endInline();},true);
swipe(sentence,-1,()=>showOrbit());
new ResizeObserver(()=>{
 home.style.setProperty('--entry-height',entry.offsetHeight+'px');
 if(!home.hidden&&more.hidden)fitPanel();
}).observe(entry);
new MutationObserver(updateEntry).observe($('#period-label'),{childList:true});

function homeBack(){
 if(inline){endInline();return;}
 const parent=homeParents.at(-1);
 if(parent)parent();else closeHome();
}
new MutationObserver(()=>{
 const items=[...$('#usage-readings').children];
 const low=items.filter(e=>e.textContent.includes('%')).sort((a,b)=>parseFloat(a.textContent)-parseFloat(b.textContent))[0];
 for(const e of items)e.classList.toggle('low',e===low);
}).observe($('#usage-readings'),{childList:true});
function fitPanel(){
 network.panelTop=controls.hidden?null:home.getBoundingClientRect().bottom-controls.offsetHeight-10;
 network.labelBottom=network.panelTop==null?null:network.panelTop-12;
 if(!network.userView&&!network.worktrees&&readingView==='graph'&&!home.hidden)network.fit();
 else network.placeFocusNames();
 syncLabelLimit();
}
function syncLabelLimit(){
 const notice=$('#home-notice');
 const bottom=network.panelTop!=null?network.panelTop-12:
  notice.offsetHeight?notice.getBoundingClientRect().top-8:!tabletLayout&&entry.offsetHeight?entry.getBoundingClientRect().top-8:null;
 if(bottom!==network.labelBottom){
  network.labelBottom=bottom;
  network.placeFocusNames();
 }
}
new ResizeObserver(()=>{
 if(!home.hidden&&more.hidden)fitPanel();else syncLabelLimit();
}).observe($('#home-notice'));
new ResizeObserver(()=>{if(!controls.hidden)fitPanel();}).observe(controls);
function renderHomeNotice(needs){
 const notice=$('#home-notice'),first=needs[0];
 for(const container of [more,controls]){
  let button=container.querySelector('.home-needs');
  if(!first){button?.remove();continue;}
  if(!button){
   button=node('button','home-needs');
   button.onclick=()=>{closeHome();showView('activity');};
   const anchor=container === more ? homeAction('new') : (container.querySelector('#orbit-main .ticks')||container.querySelector('#orbit-main')||container);
   anchor?.after?.(button);
  }
  button.textContent='Needs attention · '+needs.length;
 }
 notice.replaceChildren();
 $('#home-activity').classList.toggle('has-notice',!!first);
 notice.hidden=!first||readingView==='activity';
 if(!first)return;
 const row=node('button');
 OrreryPeople.draw(row,first,'',attentionReasons[first.act_state]||'Observation unavailable');
 row.onclick=()=>showAgentActivity(first.name,mailOnly(first)?'mail':'all');
 notice.append(row);
 if(needs.length>1){
  const count=node('button','','+'+(needs.length-1));
  count.onclick=()=>showView('activity');notice.append(count);
 }
}
const fold=$('#tablet-fold');
// A split Reader still owns its dialog, draft and scroll position. Move only the divider.
function tabletDivider(){
 const body=document.body,main=$('#mobile-main'),reader=$('#terminal-sheet');
 const stacked=matchMedia('(orientation:portrait),(max-width:915px)');
 const grip=node('button','tablet-grip'),restore=node('button','tablet-restore'),hint=node('span','tablet-snap');
 grip.type=restore.type='button';
 grip.setAttribute('role','separator');
 grip.setAttribute('aria-label','Resize Orbit and side panel');
 // Scripted focus can inherit :focus-visible from a text field after a tap.
 window.addEventListener('pointerdown',()=>grip.classList.remove('keyboard-focus'),true);
 window.addEventListener('keydown',e=>{
  if(e.key==='Tab'||e.target===grip||e.target===restore)grip.classList.add('keyboard-focus');
 },true);
 restore.setAttribute('aria-label','Restore split view');
 const ratios=new Map();
 let layout=null,drag=null,frame=0,edge=0,animation;
 function keyboard(){
  const v=window.visualViewport;
  return reader.open&&(reader.hasAttribute('data-reader-keyboard')||v&&v.height*v.scale<innerHeight-100);
 }
 function size(value){
  const {length,min,max,y,reading}=layout;
  const pane=Math.round(Math.max(min,Math.min(max,value)));
  body.style.setProperty('--split-pane',pane+'px');
  // Keep the Orbit controls together below the title and usage when space runs out.
  const room=edge===1?layout.width-112:y?layout.width:length-pane;
  body.classList.toggle('tablet-narrow',room<(reading&&!edge?564:712));
  body.classList.toggle('tablet-short-name',reading&&!y&&!edge&&pane<485);
  grip.setAttribute('aria-valuenow',Math.round(100*(length-pane)/length));
  return pane;
 }
 function paint(next,animate=false){
  edge=next;
  const orbit=edge===1;
  body.classList.toggle('tablet-folded',orbit);
  body.classList.toggle('tablet-panel-only',edge===-1);
  fold.setAttribute('aria-expanded',String(!orbit));
  fold.setAttribute('aria-label',orbit?'Expand panel':'Collapse panel');
  fold.textContent=orbit?'‹':'›';
  grip.hidden=!layout||!!edge||!!keyboard();
  restore.hidden=!layout||!edge||!!keyboard();
  hint.hidden=true;
  if(!layout){
   body.style.removeProperty('--split-pane');
   body.classList.remove('tablet-narrow','tablet-short-name');
   return;
  }
  if(animate){
   body.classList.add('tablet-snapping');
   clearTimeout(animation);
   animation=setTimeout(()=>body.classList.remove('tablet-snapping'),260);
  }
  size(layout.saved);
  treesView?.sync();
 }
 function commit(next){
  paint(next,true);
  (next?restore:grip).focus({preventScroll:true});
 }
 function cancel(){
  cancelAnimationFrame(frame);frame=0;
  const id=drag?.id;drag=null;
  grip.classList.remove('dragging');
  if(id!=null&&grip.hasPointerCapture(id))grip.releasePointerCapture(id);
  hint.hidden=true;
 }
 function sync(){
  const reading=reader.open&&reader.classList.contains('reader-fullscreen');
  const enabled=body.classList.contains('tablet-layout')&&(!reader.open||reading);
  const y=stacked.matches,host=reading?reader:body;
  const width=main.clientWidth,length=y?main.clientHeight:width;
  const key=(y?'y':'x')+(reading?'reader':'list');
  if(!enabled&&!layout)return;
  if(enabled&&layout?.key===key&&layout.length===length&&layout.width===width&&layout.keyboard===!!keyboard()&&grip.parentNode===host)return;
  cancel();
  body.classList.remove('tablet-snapping');
  if(!enabled){layout=null;paint(0);return;}
  // Native modal and non-modal Readers both keep the grip in their own focus tree.
  if(grip.parentNode!==host)host.append(grip,restore,hint);
  const initial=y?(reading?innerHeight*.6:Math.min(420,innerHeight*.36)):
   reading?Math.min(640,innerWidth*.52):Math.min(400,innerWidth*.3);
  const same=layout?.reading===reading;
  layout={key,y,reading,width,length,keyboard:!!keyboard(),min:y?270:354,max:length-(y?265:340),
   saved:ratios.has(key)?length*ratios.get(key):initial};
  grip.setAttribute('aria-orientation',y?'horizontal':'vertical');
  // A rebuilt Reader can detach the controls while keeping the same conversation.
  paint(same?edge:0);
 }
 function update(){
  frame=0;
  const {pos,end,limit}=drag;
  const next=pos<limit?-1:pos>end-limit?1:0;
  if(next!==drag.edge){
   hint.hidden=!next;
   const title=layout.reading?'Reader':$('#tablet-trees').getAttribute('aria-pressed')==='true'?'Worktrees':'Activity';
   hint.textContent=(next===1?'Orbit':title)+' · Full screen';
   drag.edge=next;
  }
  drag.pane=size(end-pos+drag.offset);
 }
 function save(value){
  layout.saved=size(value);
  ratios.set(layout.key,layout.saved/layout.length);
 }
 grip.onpointerdown=e=>{
  if(!layout||edge||!e.isPrimary||e.button!==0||drag||keyboard())return;
  e.preventDefault();
  body.classList.remove('tablet-snapping');
  const y=layout.y,end=y?innerHeight:innerWidth,pos=y?e.clientY:e.clientX;
  const rect=(layout.reading?reader:$('.mobile-sidebar')).getBoundingClientRect();
  drag={id:e.pointerId,pos,end,offset:(y?rect.height:rect.width)-(end-pos),limit:Math.min(100,end*.085),edge:0};
  grip.setPointerCapture(e.pointerId);
  grip.classList.add('dragging');
 };
 grip.onpointermove=e=>{
  if(drag?.id!==e.pointerId)return;
  drag.pos=layout.y?e.clientY:e.clientX;
  if(!frame)frame=requestAnimationFrame(update);
 };
 grip.onpointerup=e=>{
  if(drag?.id!==e.pointerId)return;
  cancelAnimationFrame(frame);
  drag.pos=layout.y?e.clientY:e.clientX;
  update();
  const {edge:next,pane}=drag;cancel();
  if(keyboard()){paint(0);return;}
  if(!next)save(pane);
  else commit(next);
 };
 grip.onpointercancel=grip.onlostpointercapture=e=>{
  if(drag?.id===e.pointerId){cancel();size(layout.saved);}
 };
 grip.onkeydown=e=>{
  if(!layout||drag||keyboard())return;
  const keys=layout.y?['ArrowUp','ArrowDown']:['ArrowLeft','ArrowRight'];
  if(e.key==='Home'||e.key==='End')commit(e.key==='Home'?-1:1);
  else if(keys.includes(e.key))save(size(layout.saved)+(e.key===keys[0]?24:-24));
  else return;
  e.preventDefault();
 };
 restore.onclick=()=>commit(0);
 fold.onclick=()=>commit(edge===1?0:1);
 const watcher=new MutationObserver(sync);
 watcher.observe(body,{attributes:true,attributeFilter:['class']});
 watcher.observe(reader,{attributes:true,attributeFilter:['open','class','data-reader-keyboard'],childList:true});
 window.addEventListener('resize',()=>{
  if(drag){cancel();size(layout.saved);}
  sync();
 });
 window.visualViewport?.addEventListener('resize',sync);
 new ResizeObserver(sync).observe(main);
 sync();
}
tabletDivider();
$('#tablet-activity').onclick=()=>treesView?.switchTo(false);
$('#tablet-trees').onclick=()=>treesView?.switchTo(true);
function syncHome(){
 document.body.toggleAttribute('data-phone-shell',!tabletView.matches);
 const workspace=workspaceActive();
 document.body.classList.toggle('workspace-mode',workspace);
 const enabled=!workspace
  &&!document.documentElement.matches('[data-reader-pane],.graph-fullscreen');
 const tablet=enabled&&tabletView.matches;
 document.body.classList.toggle('phone-layout',enabled&&!tablet);
 document.body.classList.toggle('tablet-layout',tablet);
 const pane=$('.wt-view'),parent=$(tablet?'.mobile-sidebar':'#graph-panel');
 if(pane&&pane.parentElement!==parent)parent.append(pane);
 const trees=!!pane&&!pane.hidden;
 network.worktrees=trees&&!tablet;
 $('#tablet-trees').setAttribute('aria-pressed',String(trees));
 $('#tablet-activity').setAttribute('aria-pressed',String(!trees));
 home.hidden=workspace ? !workspaceSheetOpen : !enabled;
 if(!enabled&&!(workspace&&workspaceSheetOpen))closeHome(false,true);
 const tab=tablet?'orbit':readingView==='activity'?'activity':network.worktrees?'trees':'orbit';
 for(const b of $('#home-tabs').children)b.setAttribute('aria-pressed',String(b.id==='home-'+tab));
 updateEntry();
 $('#home-notice').hidden=!$('#home-notice').childElementCount||tab==='activity';
 if(!controls.hidden&&tab!=='orbit'&&detail.hidden)closeHome(false,true);
}
function closeHome(restore=true,immediate=false){
 if(controls.hidden&&more.hidden)return null;
 if(sheetClosing)return null;
 const opener=origin||extras;
 const wasWorkspace=workspaceSheetOpen||controls.classList.contains('workspace-sheet');
 origin=null;directRoster=false;
 extras.setAttribute('aria-expanded','false');orbit.setAttribute('aria-expanded','false');
 homeParents=[];activeRoster=null;
 const finish=()=>{
  if(sheetAnimation){sheetAnimation.cancel?.();sheetAnimation=null;}
  controls.hidden=more.hidden=$('#home-shade').hidden=true;
  window.OrreryMobilePush?.closeInline();
  $('#home-actions').hidden=false;$('#home-settings').hidden=true;
  controls.classList.remove('workspace-sheet');
  if(wasWorkspace){
   workspaceSheetOpen=false;
   document.body?.classList?.remove('workspace-orbit-open');
   if(workspaceActive())home.hidden=true;
   updateWorkspaceOrbitSummary();
  }
  opener.setAttribute('aria-expanded','false');
  detail.replaceChildren();
  if(network.panelTop!=null)fitPanel();
  if(restore)opener.focus({preventScroll:true});
 };
 if(wasWorkspace&&!immediate&&!reducedMotion.matches&&typeof controls.animate==='function'){
  sheetClosing=true;
  if(sheetAnimation){sheetAnimation.cancel?.();sheetAnimation=null;}
  sheetAnimation=controls.animate([
   {opacity:1,transform:'none'},
   {opacity:0,transform:'translateY(14px) scale(.94)'}
  ],{duration:120,easing:'ease-in',fill:'forwards'});
  const done=()=>{if(!sheetClosing)return;sheetClosing=false;finish();};
  sheetAnimation.onfinish=done;
  sheetAnimation.oncancel=()=>{if(sheetClosing)done();};
  return opener;
 }
 finish();
 return opener;
}
function syncOrbit(){
 updateEntry();
 if(controls.hidden)return;
 slider.value=range.value;
 slider.disabled=range.disabled;
 slider.setAttribute('aria-valuetext',$('#period-label').textContent);
 $('#orbit-history').setAttribute('aria-pressed',String(range.disabled));
 $('#orbit-value').textContent=$('.graph-period span').textContent;
 $('#orbit-focus').setAttribute('aria-pressed',String(network.mode==='focus'));
 $('#orbit-all').setAttribute('aria-pressed',String(network.mode==='all'));
 $('#orbit-all').textContent=network.showPast?'All incl. exited':'All active';
 const isFocus=network.mode==='focus',depthRow=$('#orbit-depth');
 if(depthRow){
  depthRow.hidden=!isFocus;
  for(const b of depthRow.querySelectorAll('[data-depth]')){
   b.disabled=!isFocus;
   b.setAttribute('aria-pressed',String(Number(b.dataset.depth)===network.depth));
  }
 }
}
function panelPage(title='',parents=title?[()=>showOrbit()]:[]){
 controls.scrollTop=0;
 homeParents=parents;activeRoster=null;
 detail.replaceChildren();detail.hidden=!title;
 $('#orbit-main').hidden=!!title;
 const subscreen=!!(title||parents.length);
 $('#orbit-back').hidden=!subscreen;
 $('#orbit-back').textContent='‹ Back';
 if(title)detail.append(node('strong','',title));
 syncOrbit();
}
function showOrbit(list=null,opener=null){
 const workspace=workspaceActive();
 if(workspace){
  if(controls.hidden||!workspaceSheetOpen){
   workspaceSheetOpen=true;
   origin=opener||document.querySelector?.('.workspace-orbit-summary-button');
   home.hidden=false;
   document.body?.classList?.add('workspace-orbit-open');
   controls.classList.add('workspace-sheet');
  }
 }else if(controls.hidden)origin=entry.contains(document.activeElement)?document.activeElement:orbit;
 inline=false;more.hidden=$('#home-shade').hidden=true;
 controls.hidden=false;orbit.setAttribute('aria-expanded','true');
 directRoster=list!==null;
 if(directRoster)roster(list);
 else panelPage();
 fitPanel();$('#orbit-done').focus({preventScroll:true});
 updateWorkspaceOrbitSummary();
 if(workspace&&!reducedMotion.matches&&typeof controls.animate==='function'){
  sheetClosing=false;
  if(sheetAnimation){sheetAnimation.cancel?.();sheetAnimation=null;}
  sheetAnimation=controls.animate([
   {opacity:0,transform:'translateY(14px) scale(.94)'},
   {opacity:1,transform:'none'}
  ],{duration:200,easing:'cubic-bezier(.18,.82,.24,1)',fill:'none'});
  sheetAnimation.onfinish=()=>{sheetAnimation=null;};
 }
}
function homeTab(trees){
 setGraphSearch(false);
 if(readingView!=='graph')showView('graph');
 if(network.worktrees!==trees)treesView?.switchTo(trees);
}
orbit.onclick=()=>{
 if(orbit.getAttribute('aria-pressed')!=='true')homeTab(false);
 else if(controls.hidden)showOrbit();else closeHome();
};
$('#home-trees').onclick=()=>homeTab(true);
$('#home-activity').onclick=()=>{if(readingView!=='activity')showView('activity');};
$('#orbit-back').onclick=homeBack;
$('#orbit-done').onclick=$('#home-shade').onclick=()=>!$('#settings').hidden?settings(false):closeHome();
network.onEmptyTap=()=>{
 if(!$('#graph-search').hidden)dismissSearch();
 closeHome(false);
};
document.addEventListener('keydown',e=>{
 if(e.key==='Escape'&&!document.querySelector('dialog[open]'))homeBack();
});
function swipe(el,sign,action){
 let start;
 el.onpointerdown=e=>{
  if(!e.isPrimary||e.button!==0)return;
  start=e; e.target.setPointerCapture(e.pointerId);
 };
 el.onpointercancel=()=>{start=null;};
 el.onpointerup=e=>{
  if(start?.pointerId!==e.pointerId)return;
  const dy=sign*(e.clientY-start.clientY),dx=Math.abs(e.clientX-start.clientX);
  start=null;
  if(dy>=24&&dy>1.5*dx){
   // A captured touch may synthesize a click on the tab after pointerup.
   const suppress=ev=>{ev.preventDefault();ev.stopImmediatePropagation();};
   el.addEventListener('click',suppress,{once:true,capture:true});
   setTimeout(()=>el.removeEventListener('click',suppress,true),350);
   action();
  }
 };
}
swipe($('#home-tabs'),-1,()=>{if(orbit.getAttribute('aria-pressed')==='true')showOrbit();});
for(const handle of home.querySelectorAll('.home-handle')){
 handle.onclick=()=>closeHome();swipe(handle,1,()=>closeHome());
}
slider.oninput=()=>{
 range.value=slider.value;
 range.dispatchEvent(new Event('input',{bubbles:true}));syncOrbit();
};
$('#orbit-history').onclick=()=>{$('#all-history').click();syncOrbit();};
$('#orbit-focus').onclick=()=>{$('[data-mode=focus]').click();syncOrbit();fitPanel();};
$('#orbit-all').onclick=()=>{
 if(network.showPast)$('#graph-past').click();
 $('[data-mode=all]').click();syncOrbit();fitPanel();
};
for(const b of $('#orbit-depth')?.querySelectorAll('[data-depth]')||[])b.onclick=()=>{
 network.setDepth(b.dataset.depth);syncOrbit();
};
function homeButton(text,action){
 const b=node('button','',text);b.onclick=action;detail.append(b);return b;
}
function roster(working,refresh=false){
 const exited=network.showPast?network.agents.filter(window.OrreryMobileNetwork.isPast):[];
 const group=statusAgentMenus.find(g=>g.state===(working?'work':'wait'));
 const version=JSON.stringify([group.signature,$('#graph-past').title,exited.map(a=>[a.name,OrreryPeople.describe(a)])]);
 if(refresh&&version===rosterVersion)return;
 rosterVersion=version;
 const focused=detail.contains(document.activeElement)?OrreryPeople.target(document.activeElement):null;
 const scroll=controls.scrollTop;
 panelPage(working?'Working':'Waiting',directRoster?[]:undefined);
 activeRoster=working;
 for(const item of group.menu.children){
  if(!OrreryPeople.target(item)){detail.append(item.cloneNode(true));continue;}
  const b=homeButton('',()=>{
   closeHome();
   const name=OrreryPeople.target(item);
   if(tabletLayout||mailOnly(findAgentEntry(name)?.agent))openGraphAgent(name,tabletLayout?$('#entry-open'):orbit);
   else network.focus(name);
  });
  b.classList.add('person-row');
  b.append(...Array.from(item.children,e=>e.cloneNode(true)));
  OrreryPeople.fitNames.observe(b.querySelector('.graph-status-name'));
  OrreryPeople.identify(b,OrreryPeople.target(item),'name');
  b.setAttribute('aria-label',item.getAttribute('aria-label')||item.textContent);
 }
 homeButton($('#graph-past').title,()=>{$('#graph-past').click();roster(working);});
 if(exited.length)detail.append(node('strong','','Exited'));
 for(const a of exited){
  const b=homeButton('',()=>{closeHome();network.focus(a.name);});
  OrreryPeople.draw(b,a);
  OrreryPeople.identify(b,a.name,'name');
 }
 if(focused)([...detail.children].find(e=>OrreryPeople.target(e)===focused)||$('#orbit-back')).focus({preventScroll:true});
 controls.scrollTop=scroll;
}
// Membership changes need not change the totals. The source lists are
// rebuilt on identity changes; also track the exited-agents toggle.
const rosterChanges=new MutationObserver(()=>{
 if(activeRoster!==null)roster(activeRoster,true);
});
for(const group of statusAgentMenus)rosterChanges.observe(group.menu,{childList:true});
rosterChanges.observe($('#graph-past-count'),{childList:true});
$('#orbit-adjust').onclick=()=>{
 const returnFocus=closeHome(false,true);
 settings(true,returnFocus);
};
extras.onclick=()=>{
 origin=extras;updateEntry();more.scrollTop=0;
 more.hidden=$('#home-shade').hidden=false;extras.setAttribute('aria-expanded','true');
 syncComputer();
 for(const [key,selector] of Object.entries({new:'#mobile-new-agent',split:'.workspace-tools button',resources:'#model-open'})){
  const target=$(selector);homeAction(key).disabled=!target||target.hidden||target.disabled;
 }
 more.querySelector('.home-handle').focus({preventScroll:true});
};
function syncPenSound(toggle=false){
 const button=homeAction('sound');
 let on=false;
 try{
  on=localStorage.getItem('orrery.pen.sound')!=='0';
  button.disabled=false;
  if(toggle){
   const newValue=on?'0':'1';
   localStorage.setItem('orrery.pen.sound',newValue);
   on=!on;
   // The browser only notifies other documents. Notify this page's ink wheel too.
   window.dispatchEvent(new StorageEvent('storage',{key:'orrery.pen.sound',newValue}));
  }
 }catch{button.disabled=true;}
 button.setAttribute('aria-checked',String(on));
 button.querySelector('small').textContent=on?'On':'Off';
}
function syncComputer(){
 homeAction('computer').querySelector('small').textContent=location.hostname.replace(/\.tail[a-z0-9]+\.ts\.net$/i,'');
 const address=detail.querySelector('.home-address');
 if(address)address.textContent=location.host;
}
function returnToMore(){
 closeHome(false);extras.onclick();
}
function morePage(title,parents=[returnToMore]){
 more.hidden=true;controls.hidden=false;
 panelPage(title,parents);
 $('#orbit-back').focus({preventScroll:true});
}
const prefs=$('#preferences'),prefBack=$('#home-settings-back');
window.addEventListener('pointerdown',()=>prefBack.classList.remove('keyboard-focus'),true);
window.addEventListener('keydown',e=>{
 if(e.key==='Tab'||e.key==='Enter'||e.key===' '||e.key==='Escape')prefBack.classList.add('keyboard-focus');
},true);
const prefIcons={
 worktrees:'M6 3v12a4 4 0 0 0 8 0v-4M14 11a5 5 0 0 0 5-5V3M6 20v1',
 graph:'M3.5 9a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0M15.5 6a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0M13.5 18a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0M8.4 8.4l7.2-1.8M8 10.5l6 5.8M17.6 8.5l-1.2 7',
 demo:'M3 12Q12 -2 21 12Q12 26 3 12M5 19L19 5',
 display:'M12 4a8 8 0 1 0 .01 0M12 4v16',
 voice:'M9 6a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0ZM6 11a6 6 0 0 0 12 0M12 17v4',
 notifications:'M6 10a6 6 0 0 1 12 0v4l2 3H4l2-3ZM10 20h4',
 pen:'M5 19l1-5L16 4l4 4-10 10Z'
};
function prefButton(label,click){
 const b=node('button','',label);b.type='button';b.onclick=click;return b;
}
function prefLink(key,label,value=''){
 const b=prefButton(label,()=>menuSettings(key));
 b.dataset.page=key;
 if(prefIcons[key]){
  const icon=node('span','home-menu-plate');
  icon.innerHTML='<svg class="home-menu-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="'+prefIcons[key]+'"/></svg>';
  b.prepend(icon);
 }
 if(value)b.append(node('small','',value));
 prefs.append(b);return b;
}
function prefSwitch(label,on,set,parent=prefs){
 const b=prefButton(parent===prefs?label:'',()=>{
  const next=b.getAttribute('aria-checked')!=='true';
  set(next);b.setAttribute('aria-checked',String(next));
 });
 b.className='pref-toggle';b.setAttribute('role','switch');b.setAttribute('aria-label',label);
 b.setAttribute('aria-checked',String(on));parent.append(b);return b;
}
function prefChoices(label,options,value,set,host=prefs){
 const row=node('div','pref-row'),group=node('div','pref-options');
 row.append(node('span','',label),group);host.append(row);
 group.setAttribute('role','group');group.setAttribute('aria-label',label);
 for(const [key,text] of options){
  const b=prefButton(text,()=>{
   set(key);
   for(const el of group.children)el.setAttribute('aria-pressed',String(el===b));
  });
  b.dataset.choice=key;b.setAttribute('aria-pressed',String(key===value));group.append(b);
 }
}
const prefTitles={rings:'Usage rings',main:'Settings',demo:'Demo mode',display:'Display',voice:'Voice',notifications:'Notifications',pen:'Pen',worktrees:'Worktrees'};
let faceSample;
function menuSettings(page,from){
 const show=!!page;
 window.OrreryMobilePush?.closeInline();
 $('#home-actions').hidden=show;$('#home-settings').hidden=!show;
 prefs.replaceChildren();more.scrollTop=0;
 homeParents=show?[()=>menuSettings(false)]:[];
 if(!show){homeAction('settings').focus();return;}
 if(page!=='main')homeParents.push(()=>menuSettings('main',page));
 if(page==='rings')homeParents.push(()=>menuSettings('display','rings'));
 prefBack.nextElementSibling.textContent=prefTitles[page];
 homeAction('sound').hidden=page!=='pen';
 prefs.dataset.section=page;
 const demo=window.OrreryMobileDemo,state=demo?.state,voice=window.OrreryReaderVoice?.preferences;
 const theme=window.OrreryMobileTheme;
 if((page==='main'||page==='demo')&&state?.supported){
   let row=prefs;
   if(page==='main'){
    row=node('div','pref-demo');
    row.append(prefLink('demo','Demo mode'));prefs.append(row);
   }
   prefSwitch('Demo mode',state.computer||state.on===true,on=>demo.change({on}),row).disabled=state.computer;
   if(state.computer)prefs.append(node('small','pref-note','On from this computer'));
 }
 if(page==='main'){
  // Check one level early. Adding a row to an open bottom sheet moves the
  // theme and text size controls under the user's finger.
  if(!faceSample||faceSample.complete&&!faceSample.naturalWidth){
   faceSample=new Image();faceSample.hidden=true;
   faceSample.src='/portraits/photo/Curie.png';
  }
  const display=prefLink('display','Display',theme.mode[0].toUpperCase()+theme.mode.slice(1));
  display.append(faceSample);
  const graph=prefLink('graph','Agent graph');
  graph.onclick=()=>settings(true,graph);
  window.OrreryTitleSettings?.supported(true).then(ok=>{
   if(ok&&display.isConnected)display.after(prefLink('worktrees','Worktrees'));
  });
  if(voice&&window.OrreryMobileTerminal?.inputAvailable())prefLink('voice','Voice',({ja:'日本語',en:'English'})[voice.currentLanguage()]||'Auto');
  const notifications=prefLink('notifications','Notifications');
  window.OrreryMobilePush?.enabled().then(on=>{
   if(notifications.isConnected&&on!=null)notifications.append(node('small','',on?'On':'Off'));
  });
  syncPenSound();prefLink('pen','Pen',homeAction('sound').querySelector('small').textContent);
 }else if(page==='demo'){
  prefSwitch('Hide URLs and file paths',!!state.locations,locations=>demo.change({locations}));
  const label=node('label','pref-words','Also hide these words'),input=node('textarea');
  input.rows=3;input.maxLength=16384;input.autocomplete='off';input.spellcheck=false;input.placeholder='Separate with commas or new lines';
  input.value=(state.words||[]).join(', ');
  input.onchange=()=>demo.change({words:[...new Set(input.value.split(/[,\n]/).map(w=>w.trim()).filter(w=>w.length>=2))]});
  label.append(input);prefs.append(label);
 }else if(page==='worktrees'){
  window.OrreryTitleSettings.mount(prefs,true);
 }else if(page==='display'){
  prefChoices('Theme',[['dark','Dark'],['light','Light'],['auto','Auto']],theme.mode,theme.set);
  let size=theme.textSize();
  const row=node('div','pref-row'),label=node('span','','Text size'),steps=node('div','pref-options');
  label.append(node('small','','Conversations'));
  const less=prefButton('A−',()=>resize(size-10)),reset=prefButton('',()=>resize(100)),plus=prefButton('A+',()=>resize(size+10));
  less.setAttribute('aria-label','Decrease text size');plus.setAttribute('aria-label','Increase text size');
  reset.title='Reset text size';
  function resize(value){
   size=theme.textSize(value);reset.textContent=size+'%';less.disabled=size===90;plus.disabled=size===150;
  }
  steps.append(less,reset,plus);row.append(label,steps);prefs.append(row);resize();
  if(faceSample?.naturalWidth){
   const faces=node('div');prefs.append(faces);
   prefChoices('Agent faces',[['pixel','Pixel'],['photo','Photo']],photos?'photo':'pixel',choice=>{
    photos=choice==='photo';
    try{localStorage.setItem(faceKey,choice);}catch(_){}
    for(const img of document.querySelectorAll('img,image.pimg'))portraits.get(img)?.();
   },faces);
  }
  const rings=window.OrreryUsage?.rings();
  if(rings)prefLink('rings','Usage rings',rings.filter(r=>r[2]).length+' of '+rings.length);
 }else if(page==='rings'){
  for(const [key,name,on] of window.OrreryUsage.rings())prefSwitch(name,on,show=>window.OrreryUsage.showRing(key,show));
 }else if(page==='voice'){
  prefChoices('Language',[['auto','Auto'],['ja','日本語'],['en','English']],voice.currentLanguage()||'auto',voice.saveLanguage);
  prefChoices('Interruption sensitivity',[['low','Low'],['standard','Std'],['high','High']],voice.currentSensitivity(),voice.saveSensitivity);
  const slot=node('div');prefs.append(slot);
  fetch('/view/voice/voices',{cache:'no-store'}).then(r=>r.ok?r.json():null).then(v=>{
   if(slot.isConnected&&typeof v?.off==='boolean')prefSwitch('Scientist voices',voice.scientistVoices()??!v.off,voice.scientistVoices);
  }).catch(()=>{});
 }else if(page==='notifications'){
  const push=window.OrreryMobilePush;
  const agents=(snapshot?.agents||[]).filter(a=>!a.isRemote&&a.name&&!a.name.includes('@')&&!a.retired);
  if(!push?.supported()||!agents.length)prefs.append(node('p','pref-note',!push?.supported()?'Notifications unavailable in this browser.':'No local agents available.'));
  else{
   const select=node('select'),host=node('div');
   select.setAttribute('aria-label','Agent for work finished notifications');
   for(const a of agents)select.append(node('option','',a.name));
   select.onchange=()=>{if(!select.disabled)push.open(agents[select.selectedIndex].name,host,select);};
   prefs.append(host);select.onchange();
  }
 }else syncPenSound();
 (from&&prefs.querySelector('[data-page="'+from+'"]')||prefBack).focus({preventScroll:true});
}
new MutationObserver(()=>{
 if(!$('#home-settings').hidden&&['main','demo'].includes(prefs.dataset.section)&&document.documentElement.dataset.demoSync==='ready'){
  const b=prefs.querySelector('.pref-toggle'),state=window.OrreryMobileDemo.state;
  if(!!b!==state.supported||b&&b.disabled!==state.computer)menuSettings(prefs.dataset.section);
  else b?.setAttribute('aria-checked',String(state.computer||!!state.on));
 }
}).observe(document.documentElement,{attributes:true,attributeFilter:['data-demo-sync']});
let prefStart;
$('#home-settings').addEventListener('touchstart',e=>{
 const p=e.touches[0];
 prefStart=e.touches.length===1&&p.clientX-more.getBoundingClientRect().left<42?p:null;
},{passive:true});
$('#home-settings').addEventListener('touchend',e=>{
 const p=e.changedTouches[0];
 if(prefStart&&p.clientX-prefStart.clientX>55&&Math.abs(p.clientY-prefStart.clientY)<35)homeBack();
 prefStart=null;
},{passive:true});
$('#home-settings-back').onclick=homeBack;
more.onclick=e=>{
 const key=e.target.closest('button')?.dataset.home;
 if(!key)return;
 if(key==='settings'){menuSettings('main');return;}
 if(key==='sound'){syncPenSound(true);return;}
 if(key==='computer'&&$('#switch-computer')){$('#switch-computer').click();closeHome();return;}
 if(key==='computer'){
  morePage('Computer');detail.append(node('p','home-address'));syncComputer();return;
 }

 closeHome();
 if(key==='find'){
  const tab=readingView==='activity'?'activity':network.worktrees?'trees':'';
  homeTab(false);
  searchOrigin=tab;setGraphSearch(true);
 }
 else $(({new:'#mobile-new-agent',split:'.workspace-tools button',resources:'#model-open'})[key])?.click();
};
new MutationObserver(syncHome).observe($('#mobile-main'),{attributes:true,attributeFilter:['class']});
new MutationObserver(updateWorkspaceOrbitSummary).observe($('#mobile-main'),{attributes:true,attributeFilter:['data-terminal-layout']});
new MutationObserver(syncHome).observe(document.documentElement,{attributes:true,attributeFilter:['class','data-reader-pane']});
new MutationObserver(syncOrbit).observe($('#graph-count-label'),{childList:true});
window.OrreryMobileWorkspaceActions={
 openOrbit(opener){
  if(!workspaceActive())return;
  if(network.worktrees)homeTab(false);
  showOrbit(null,opener||document.querySelector?.('.workspace-orbit-summary-button'));
 },
 toggleWorktrees(on){
  if(!workspaceActive())return;
  homeTab(typeof on==='boolean' ? on : !network.worktrees);
 },
 worktreesOn(){return network?.worktrees===true;},
};
syncView();
poll();
})();

/* Phone Back closes only what is in front. Every sheet, panel and menu takes one
   history entry when it opens. Back never adds one: Chromium skips entries added
   without a touch, and the next Back would leave the app. */
(()=>{'use strict';
if(location.pathname==='/reader-pane')return;  // A Reader beside others has no entries and no roster.
const reader=document.querySelector('#terminal-sheet');
let dialogs=[],leaving=false,last=history.state;  // open dialogs, in the order they opened
const later=[];
const terminal=()=>window.OrreryMobileTerminal,depth=()=>history.state?.orreryLayer||0;
const open=()=>dialogs.filter(d=>d.open&&d.isConnected);
const menuLayers=new WeakMap();
const menusFor=dialog=>menuLayers.get(dialog)?.()||[];
const count=()=>open().reduce((n,d)=>n+Number(d!==reader)+menusFor(d).length,0)+window.OrreryMobileMenus().length+(reader.open?terminal().layers():0);
const graph=()=>document.documentElement.classList.contains('graph-fullscreen');
const linked=()=>/^#(stickers$|notify=)/.test(location.hash);
const put=(state,how='pushState')=>{history[how](state,'');last=state;};
function go(steps){leaving=true;history.go(steps);}
function sync(){
 if(leaving)return;
 const n=count();let at=depth();
 if(n<at&&history.state?.orreryTop&&!linked())go(-1);
 while(at<n)put({...(reader.open||graph())&&history.state,orreryLayer:++at,orreryTop:true});
}
/* The Reader and the expanded graph keep a marked entry of their own. An entry
   whose sheet just closed, or one left by a reload, is taken over. */
function enter(mark,entry={id:Date.now()+Math.random()}){
 const n=entry.below=count();
 if(leaving)later.push(()=>enter(mark,entry));
 else put({...mark,orreryLayer:n,orreryEntry:entry.id},history.state?.orreryTop&&n<depth()||Object.keys(mark).some(key=>history.state?.[key])?'replaceState':'pushState');
 return entry;
}
function leave(entry){if(leaving)later.push(()=>leave(entry));else go(entry.below-depth()-1);}
function dismiss(){
 const voices=document.querySelector(':is(.reading-menu:popover-open)');
 if(voices){voices.hidePopover();return;}
 const top=open().at(-1);
 const menu=menusFor(top)[0];
 if(menu){menu();return;}
 if(top&&top!==reader){if(top.dispatchEvent(new Event('cancel',{cancelable:true})))top.close();}
 else if(top)terminal().dismissLayer();
 else window.OrreryMobileMenus()[0]?.();
}
new MutationObserver(changes=>{
 for(const {target} of changes)if(target.matches('dialog:not(.mobile-demo-status)')){
  dialogs=dialogs.filter(d=>d!==target);if(target.open)dialogs.push(target);
 }
 sync();
}).observe(document,{subtree:true,attributes:true,attributeFilter:['open','hidden','data-open']});
window.addEventListener('popstate',event=>{
 if(leaving){
  leaving=false;event.stopImmediatePropagation();last=history.state;
  while(!leaving&&later.length)later.shift()();
  sync();return;
 }
 // A tapped notification adds an entry; it is not Back. What it opens takes it.
 if(linked()&&!history.state){event.stopImmediatePropagation();put({...last,orreryLayer:(last?.orreryLayer||0)+1,orreryTop:true},'replaceState');return;}
 last=history.state;setTimeout(sync);
 const own=reader.open&&terminal().handlesBack();
 if(reader.open?own&&last?.orreryEntry!==own.id:graph()&&!last?.orreryGraphFullscreen)return;
 if(count()>depth())event.stopImmediatePropagation();
 for(let n;(n=count())>depth();){dismiss();if(count()===n)break;}
},true);
window.OrreryMobileBack={enter,leave,registerMenus:(dialog,menus)=>menuLayers.set(dialog,menus),topDialog:()=>open().at(-1),sync:()=>queueMicrotask(sync)};
sync();
})();

/* Common, opt-in pane terminal. No preview/draft/intent enters storage or URLs.
   Storage contains the agent, tab, available Mail identity IDs and a roster freshness cutoff. */
(()=>{'use strict';
const pane=window.OrreryMobilePane;
if(window.location?.pathname==='/reader-pane'&&!pane)return;
const standaloneViewport=!pane&&window.navigator?.standalone===true&&window.visualViewport;
const READER_VIEWPORT_MAX_FRAMES=30;
const q=s=>document.querySelector(s),make=(t,c,txt)=>{const e=document.createElement(t);if(c)e.className=c;if(txt!==undefined)e.textContent=txt;return e;};
const sheet=q('#terminal-sheet'),contract='orrery-mobile-pane-v1';
// A split Reader draws in its own document, while the sticker belongs to the parent.
if(pane&&window.frameElement){
 const frame=window.frameElement;
 new MutationObserver(changes=>{
  if(changes.some(({target})=>target.matches?.('.conversation-preview,.conversation,#terminal-sheet')))
   frame.toggleAttribute('data-inking',!!sheet.querySelector('.conversation-preview.inking'));
 }).observe(sheet,{childList:true,subtree:true,attributes:true,attributeFilter:['class']});
}
const MAX_TERMINAL_LINES=200,MAX_TERMINAL_BYTES=16384,TERMINAL_ROW_BUFFER=24,MAX_TERMINAL_RESPONSE=65536;
const steerHeader='X-ORRERY-Mobile-Steer',steerHarnesses=new Set(['claude','codex','dsh','hermes','antigravity','agy']);
const nativeQueueHarnesses=new Set(['codex','dsh','antigravity','agy']);
let capability=null,localCapability=null,enabled=false,phase='loading',name='',baseName='',relayPrefix='',remoteMachine=null,choices=[],choice=null,target=null,text='',output='',preview=null,previewOK=false,message='';
let selector=null,history=false,tab='terminal',composer=false,backEntry=null,inputObserver=null;
let readerWidth=0,readerRestHeight=0;
let readerViewportFrame=0,readerViewportFramesLeft=0,readerBounds=null;
const conversation=()=>window.OrreryMobileConversation;
const readerMotion=window.OrreryReaderSendMotion;
const sendFeedback=readerMotion?.createSendFeedback();
const readerToast=make('div','reader-toast');readerToast.setAttribute('role','status');
readerToast.addEventListener('click',()=>{clearTimeout(readerToast._hide);readerToast.classList.remove('on');});
const sessionControls=window.OrreryMobileSessionControls?.create(request);
const busy=()=>['sending','preparing'].includes(phase);
const canSwitchModel=()=>identityVerified()&&enabled&&capability?.session_controls===true&&!!window.OrreryMobileModelPicker&&
 (window.OrreryMobileProfile?.agent?.(name)?.running===true||
  (!relayPrefix&&capability.session_resume===true&&window.OrreryMobileProfile?.agent?.(name)?.running===false));
const usageLimit=()=>window.OrreryMobileProfile?.agent?.(name)?.usage_limit===true;
const modelSwitch=window.OrreryMobileModelSwitch?.create({
 request,agentOf:key=>window.OrreryMobileProfile?.agent?.(key),
 current:()=>name&&capability?.epoch?{key:name,name:baseName||name,relay:relayPrefix,identity:mailIdentity(),viewIdentity:sessionIdentity(),pane:phase==='changed'?null:choice,epoch:capability.epoch,asking:!usageLimit()&&!!(preview?.question||preview?.approval)}:null,
 pick:()=>pickModel(),refresh:()=>{if(sheet.open)renderAround();},
 restore:value=>{text=[value,text].filter(Boolean).join('\n\n');render();},
 // The record follows within seconds. Until then an accepted message is still on its way.
 bubble:{begin:value=>conversation()?.beginPending(value),finish:(item,ok)=>{
  if(item&&ok)setTimeout(()=>conversation()?.finishPending(item,true),15000);
  else if(item)conversation()?.finishPending(item,false);
 }},
 leave:key=>{if(key===name){previewController?.abort();previewController=null;previewOK=false;failures=0;voice?.check();}},
 landed:({key,identity,relay},ok,{from,value,label,family})=>{
  if(ok&&!relay)void window.OrreryMobileAgents?.switched?.(key,from,{model:value.model,model_display:label,
   harness:({'claude-code':'claude','codex-cli':'codex'})[value.harness]||value.harness||from.harness,
   provider:({claude:'anthropic',codex:'openai',gemini:'google'})[family]||value.provider,locality:family==='local'?'local':null});
  else void window.OrreryMobileAgents?.refresh?.();
  if(key!==name||!sheet.open)return;
  conversation()?.refresh?.();
  moved={was:identity,ok,until:Date.now()+30000,wait:200};void follow();
 },
});
const limitSwitch=()=>usageLimit()&&modelSwitch?.holds()===true;
const approvalBlocked=()=>!!preview?.approval&&!limitSwitch();
// A model switch closes the pane and opens another one for the same agent. The Reader goes on there by itself.
let moved=null,movedTimer=0;
const switching=()=>modelSwitch?.switching(name)===true||!!moved;
const mailIdentity=()=>relayPrefix?ref(selector)||ref(window.OrreryMobileProfile?.agent?.(name)):ref(selector)||window.OrreryMobileIdentity?.forName(name)||null;
function sessionIdentity(){
 // The peer snapshot's generic agent_id can also come from a legacy row.
 return ref(selector)||ref(target)||mailIdentity()||ref(window.OrreryMobileProfile?.agent?.(name));
}
// Details that are open stay open while the switch redraws the Reader.
function renderAround(){
 const details=!!q('.reader-detail[data-open]');render();
 if(details)q('.reader-summary')?.click();
}
async function stillAgent(was,controller){
 const key=name,slug=remoteMachine?.slug,base=baseName,peer=!!relayPrefix;
 const path=peer?'/view/peer-snapshot':'/view/agent-identity?name='+encodeURIComponent(key);
 const response=await fetch(path,{
  credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:controller.signal});
 if(!response.ok)throw Error('unavailable');
 const value=await response.json();
 let now;
 if(peer){
  // A local namesake cannot prove continuity on another machine.
  const rows=value.agents?.filter(a=>a.isLocal===false&&a.machine_slug===slug&&a.name===base);
  if(!slug||rows?.length!==1||rows[0].shareable===false||rows[0].directory_stale||rows[0].presence_observed!==true)
   throw Error('unavailable');
  now=ref(rows[0]);
 }else if(value.ok===true&&value.found===true){
  if(value.name!==key)return false;
  now=ref(value);
 }
 if(!now)throw Error('unavailable');
 return now.mail_instance_id===was.mail_instance_id&&now.mail_agent_id===was.mail_agent_id;
}
async function follow(){
 clearTimeout(movedTimer);
 const to=moved,g=generation;if(!to||!sheet.open||document.hidden)return;
 const controller=new AbortController();let timer=0;
 const current=()=>g===generation&&moved===to&&previewController===controller&&sheet.open&&!document.hidden;
 if(!busy())try{
  clearTimeout(pollTimer);previewController?.abort();previewController=controller;
  const next=await readCapability(controller);if(!current())return;
  capability=next;
  const {targets}=await readTargets(controller);if(!current())return;
  const found=targets.length===1?targets:targets.filter(t=>t.pane_label===choice?.pane_label);
  if(found.length!==1)throw Error('unavailable');
  const data=await request('preview',{epoch:capability.epoch,choice:found[0].choice,lines:previewLineCount(),bytes:MAX_TERMINAL_BYTES},controller);
  if(!current())return;
  if(data.target?.choice!==found[0].choice||data.target.name!==(baseName||name)||typeof data.target.revision!=='string'||typeof data.text!=='string')throw Error('unavailable');
  // Asked only once there is a pane. A busy PC takes up to 12 s to read its roster.
  timer=setTimeout(()=>controller.abort(),15000);
  const same=to.was?await stillAgent(to.was,controller):to.ok;
  if(!current())return;
  // Without proof that this is the same agent, nothing that was written for it goes along.
  if(!same&&choice?.choice!==data.target.choice){  // The same choice proves the same pane and process.
   if(to.was||hasDraft()||voice?.active()){moved=null;invalidate('Pane changed. Refresh panes and try again.');}
   else void list();
   return;
  }
  const before=referenceTarget(),old=choice;
  moved=null;olderController?.abort();olderController=null;
  pagingSupported=typeof data.history==='boolean';historyPossible=data.history===true;historyView=false;historySnapshot=null;
  historyOffset=0;historyAtTop=true;historyClipped=false;historyText='';historyPreview=null;forceTail=false;
  choices=targets;choice=found[0];target=Object.freeze({...data.target,epoch:data.epoch});preview=data;output=data.text;
  previewOK=true;checkingView=false;failures=0;message='';attachmentAccess={image:false,file:false};attachmentProbe='';
  if(replyReference?.target===before)replyReference.target=referenceTarget();
  modelSwitch.moved(old,choice);providerMoves=voice?.conversing()?Date.now()+60000:0;
  if(phase==='review')cancelIntent();
  if(!['sending','accepted','refused','unknown'].includes(phase))phase='editing';
  renderAround();refreshOutput();
  probeAttachments().then(flushAttachmentSelection);
 }catch(_){}
 finally{clearTimeout(timer);if(previewController===controller)previewController=null;if(g===generation&&!moved)schedulePoll();}
 if(g!==generation||moved!==to||document.hidden)return;
 if(Date.now()<to.until)movedTimer=setTimeout(follow,to.wait=Math.min(2000,to.wait*1.6));
 else{moved=null;invalidate('Pane changed. Refresh panes and try again.');}
}
function pickModel(){
 const agent=window.OrreryMobileProfile?.agent?.(name);if(!modelSwitch||!canSwitchModel())return;
 if(modelSwitch.busy()){message='Clear the message above, or let the switch finish, before choosing again.';render();return;}
 const provider=String(agent.provider||'').trim().toLowerCase();
 const family=agent.locality==='local'||provider==='strata'?'local'
  :({anthropic:'claude',claude:'claude','claude-code':'claude',
     openai:'codex',codex:'codex','codex-cli':'codex',
     google:'gemini',gemini:'gemini',antigravity:'gemini',
     dsh:'deepseek','dsh-tui':'deepseek'})[provider]||provider;
 window.OrreryMobileModelPicker.open({machine:remoteMachine?.slug||'',anchor:q('.reader-summary')||sheet,
  permissions:()=>modelSwitch.permissions(),targetLabel:q('.reader-summary')?.innerText,stopped:agent.running===false,
  family,model:agent.model_raw||agent.model||'',effort:agent.effort,harness:agent.harness||agent.harness_kind,choose:value=>modelSwitch.choose(value)});
}
const identityVerified=()=>!pendingSavedIdentity&&!conversation()?.reading?.();
// A resident agent outside tmux has a conversation at most, never a pane.
const noTerminal=()=>window.OrreryMobileProfile?.agent?.(name)?.terminal===false;
const canSubmit=()=>phase==='editing'||phase==='refused';
const hasPanePicker=()=>choices.length>1;
const ref=value=>value&&typeof value.mail_instance_id==='string'&&/^(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/.test(value.mail_instance_id)&&Number.isSafeInteger(value.mail_agent_id)&&value.mail_agent_id>0?{mail_instance_id:value.mail_instance_id.replaceAll('-',''),mail_agent_id:value.mail_agent_id}:null;
let generation=0,previewController=null,operationController=null,pollTimer=0,expiryTimer=0,receiptTimer=0,failures=0,prepared=null,receipt=null,previousFocus=null,afterClose=null;
let historyView=false,historyPossible=false,olderController=null;
let pagingSupported=true,historySnapshot=null,historyOffset=0,historyAtTop=true,historyClipped=false,historyText='',historyPreview=null,forceTail=false;
let keyBusy='',keyOperation=0,stopBusy=false;
let sendOptions=null;
/* The same roster signal the cockpit uses: a verified, fresh observation of a
   running turn. A stale snapshot never turns the send button into a stop. */
function agentWorking(){
 const a=window.OrreryMobileAgent?.forName(name);
 return !!a&&a.running===true&&a.state==='work'&&!a.stale;
}
let replyReference=null,preparedReference=null;
const referenceTarget=()=>target?JSON.stringify([name,target.epoch,target.choice,target.revision,selector?.mail_instance_id,selector?.mail_agent_id]):'';
// Missing history and preview outages block submission, not capture.
const voiceReady=()=>previewOK&&!failures&&!!target&&target.choice===choice?.choice&&!answeringInTerminal()&&!!conversation()?.voiceRecord();
// Speech waits while a message sent by hand is on its way, or a photo is still being saved.
// Once only failed rows remain, sendVoice keeps speech in the draft via inputHeld.
const voiceIdle=()=>voiceReady()&&!attachmentController&&
 (!pendingAttachmentSelection||pendingAttachmentSelection.batch.jobs.every(job=>job.error))&&
 (['editing','accepted','refused'].includes(phase)||phase==='unknown'&&!!(receipt?.voiceSend||receipt?.converse));
let voiceProvider,providerNow,providerMoves=0,sendPlace='',heldUntil=0;
function voiceTarget(){
 if(commentDictation?.taskOpen)return commentDictation.taskOpen()?'spawn-task':'';
 const commentOpen=!!document.querySelector('.doc-comment-popover:not([hidden]):not(.video-comment:not([data-editing])),.doc-comment-sheet .doc-comment-pop-bar:not([hidden])');
 if(!identityVerified()||(!commentOpen&&(document.documentElement?.dataset?.workspaceComposer==='collapsed'||
    window.OrreryMobileComposer?.voiceVisible?.()===false)))return '';
 if(switching()||document.hidden||!sheet.open||tab!=='conversation'||!history||!enabled||!target||!choice||
    (phase==='unknown'&&!receipt?.voiceSend&&!receipt?.converse))return '';
 if(window.frameElement?.closest('[hidden]'))return '';
 // Compaction and reconnects can change the history version. Keep the
 // last verified provider in the key until Reader confirms a new one.
 const record=conversation()?.voiceRecord();
 // After a model switch the same agent goes on with another one, and so does the call.
 if(record&&record[1]!==providerNow){if(Date.now()>providerMoves)voiceProvider=record[1];providerNow=record[1];providerMoves=0;}
 return JSON.stringify([generation,relayPrefix,name,target.epoch,target.pane_label,
  target.mail_instance_id,target.mail_agent_id,voiceProvider]);
}
let commentDictation=null;
function stopCommentDictation(fromVoice=false,reason=''){
 if(!commentDictation)return;
 const prev=commentDictation;commentDictation=null;
 if(!fromVoice&&voice?.active?.()&&!voice?.conversing?.())voice.close('','reader');
 prev.onEnd?.(reason);
}
function startCommentDictation(write,onEnd,onStatus,taskOpen=null){
 if(!voice||voice.conversing?.())return false;
 if(commentDictation||voice.active?.()){
  onEnd?.('End dictation before starting another recording.');return false;
 }
 if(taskOpen ? !taskOpen() : !voiceTarget()||answeringInTerminal())return false;
 commentDictation={write,onEnd,onStatus,agent:name,taskOpen};
 onStatus?.('Starting');
 voice.startDictation?.();
 return Boolean(commentDictation);
}
let activePicker=null;
let pasteLoader,pasteSync;
function syncPastedImages(){
 if(!history||!enabled||pane?.sticker||!sheet.open){pasteSync?.stop();pasteSync=null;return;}
 if(!window.OrreryPastedImageSync){
  if(!pasteLoader&&typeof document.createElement==='function'){
   pasteLoader=import('/pasted_image_sync.js').then(()=>{
    if(sheet.open){syncPastedImages();if(attachments.some(a=>a.paste))refreshAttachments();}
   }).catch(()=>{});
  }
  return;
 }
 pasteSync??=window.OrreryPastedImageSync.create({
  list:()=>attachments,remote:()=>!!relayPrefix,
  identity(){
   const id=sessionIdentity();
   if(!id||relayPrefix||!enabled||!sheet.open||!target||!previewOK||!identityVerified()||!attachmentRecipient().matches||
      window.OrreryMobileAgent?.forName(name)?.running===false)return;
   // The room follows the registered agent and pane, not the short-lived choice.
   const paneKey=paneIdentity(target)||[target.epoch,target.choice,target.revision];
   return {name,target:{pasted:1,...ref(id)},binding:JSON.stringify([name,ref(id),ref(target),paneKey])};
  },
  refresh:refreshAttachments,warn(reason){message=reason;refreshAttachments();},
  close:()=>conversation()?.closePreview(),preview:(p,data)=>conversation()?.pastedPreview(p,data),
  remove(a){attachments=attachments.filter(x=>x!==a);if(a.url)URL.revokeObjectURL(a.url);}
 });
 pasteSync.sync();
 for(const a of attachments)if(a.pasteEligible&&!a.paste)pasteSync.add(a);
}
function attachmentRecipient(){
 // Legacy terminal previews omit Mail fields. Capture the Reader identity and live roster too.
 const live=relayPrefix?window.OrreryMobileProfile?.agent?.(name):window.OrreryMobileIdentity?.forName(name);
 const identity=sessionIdentity(),roster=ref(live);
 const matches=!roster||identity&&identity.mail_instance_id===roster.mail_instance_id&&identity.mail_agent_id===roster.mail_agent_id;
 return {name,epoch:capability.epoch,target,matches,identity:identity&&identity.mail_instance_id+':'+identity.mail_agent_id,
  record:JSON.stringify(conversation()?.voiceRecord?.())};
}
function paneIdentity(t){
 return /^[a-f0-9]{64}$/.test(t?.revision)?t.revision.slice(0,32):null;
}
function sameAttachmentRecipient(held,next=target){
 const old=held?.target;
 if(!old||!next||held.name!==name||held.epoch!==capability.epoch)return false;
 const now=attachmentRecipient();
 if(!held.matches||!now.matches||held.record!==now.record||held.identity!==now.identity||
    old.mail_instance_id!==next.mail_instance_id||old.mail_agent_id!==next.mail_agent_id)return false;
 // Cockpit hashes pane/process identity into the first half, geometry into the second.
 // Upload and send still use the entire fresh revision.
 return old.choice===next.choice||!!now.identity&&!!paneIdentity(old)&&paneIdentity(old)===paneIdentity(next);
}
function pickCommentAttachment(onAdded,onError,remaining=MAX_ATTACHMENTS,progress){
 if((checkingView||attachmentProbeController)&&(!previewOK||(!attachmentAccess.image&&!attachmentAccess.file))){
  onError('Checking attachments. Try again in a moment.');return;
 }
 if(!identityVerified()||!target||!previewOK||(!attachmentAccess.image&&!attachmentAccess.file)){
  onError?.('Attachments unavailable right now.');return;
 }
 if(attachmentController||pendingAttachmentSelection){onError?.('Another upload is in progress.');return;}
 if(remaining<=0){onError?.('Up to '+MAX_ATTACHMENTS+' attachments per batch.');return;}
 const input=document.createElement('input');
 input.type='file';input.multiple=true;
 input.accept=attachmentAccess.file?'*/*':'image/jpeg,image/png,image/webp';
 const held=attachmentRecipient();
 activePicker={input,held};
 input.oncancel=()=>{if(activePicker?.input===input)activePicker=null;};
 input.onchange=()=>{
  if(activePicker?.input!==input)return onError('Recipient changed.');
  activePicker=null;
  const files=Array.from(input.files||[]);
  if(!files.length)return;
  if(files.length>remaining){onError('Up to '+remaining+' more attachment(s) fit in this batch.');return;}
  if(!target||name!==held.name)return onError('Recipient changed.');
  if(pendingAttachmentSelection||attachmentController)return onError('Another upload is in progress.');
  uploadAttachments(files,'file',{onAdded,onError,progress},held);
 };
 input.click();
}
function dictate(value){
 if(commentDictation){
  if(commentDictation.agent!==name||!voiceTarget()){stopCommentDictation(false,'Recipient changed.');return false;}
  if(commentDictation.taskOpen)return commentDictation.write(value);
  return validText(value)?commentDictation.write(value):false;
 }
 const field=q('#terminal-text');
 if(!field||field.disabled||!voiceTarget()||answeringInTerminal()||!validText(value))return false;
 field.value+=(field.value&&!/\s$/.test(field.value)?' ':'')+value;
 field.oninput();
 return true;
}
function canSteerVoice(value){
 const candidate=currentSteerTarget(value);
 return !!candidate&&!candidate.reason&&candidate.draft===value;
}
// Speech that must not go by itself stays in the message field.
const inputHeld=()=>!!(choosing||attachmentController||pendingAttachmentSelection||text||replyReference);
const keepSpeech=value=>dictate(value)?{note:'Not sent · Added to your message'}:null;
async function sendVoice(value,current,wire,steer,followUp,ready){
 // Keep an uncertain receipt available for inspection until the next utterance.
 if(phase==='unknown'&&(receipt?.voiceSend||receipt?.converse)&&current()&&!operationController){
  receipt=null;phase='editing';sendFeedback?.reset();render();
 }
 if(!current()||!voiceReady()||!['editing','accepted','refused'].includes(phase))return null;
 // Attached images go with the words. If the last photo was not saved, the words may be about it.
 const images=attachments;
 wire=[wire,...images.map(image=>image.marker)].join(' ');
 if(attachmentLost||inputHeld()||!validText(wire)){attachmentLost=false;return keepSpeech(value);}
 if(!dictate(value))return null;
 const intent=await prepareInput(null,false,steer?'steer':null,current,wire);
 if(!current())return null;
 if(intent&&prepared===intent&&phase==='review'){
  if(prepared.question||prepared.text!==wire||text!==value||attachments!==images||replyReference){
   cancelIntent();phase='editing';render();return null;
  }
  if(!ready()||!voiceReady()||steer!==agentWorking()){
   cancelIntent();phase='editing';
  }else{
   await send(true);
   if(!current())return null;
   if(phase==='unknown'&&!receipt?.nativeQueue)await status();
   if(!current())return null;
   if(phase==='accepted')return receipt?.pending;
   if(phase==='unknown')return {note:'Delivery unconfirmed. Check the terminal.'};
   if(receipt?.nativeQueue||receipt?.error==='steer-draft-unconfirmed')return null;
   if(receipt?.error==='editor-not-empty')return {note:'Check terminal draft'};
   if(!steer&&!(followUp&&phase==='refused'&&['input_busy','busy','editor-not-ready'].includes(receipt?.error)))return null;
  }
 }else if(!steer)return null;
 // A refusal restores the draft. Only reclaim the original, untouched text.
 if(text!==value||!['editing','refused'].includes(phase))return null;
 cancelIntent();text='';phase='editing';message='';render();
 return {retry:true};
}
window.readerVoiceBusy=()=>!!voice?.active();
window.readerAudioBusy=()=>{
 const owner=window.OrreryMobilePane?.parent||window;
 // The playback bar stays open for replay even after the player is released.
 return owner.readerVoiceBusy?.()||owner.OrreryReading&&!owner.OrreryReading.state?.paused||
  [...owner.document.querySelectorAll('.workspace-reader-frame')].some(f=>f.contentWindow?.readerVoiceBusy?.());
};
const voice=window.OrreryReaderVoice?.create({target:voiceTarget,
 commenting:()=>!!commentDictation,
 speaker:()=>({name:baseName||name,remote:!!relayPrefix||!!remoteMachine}),ready:()=>commentDictation?.taskOpen?.()??voiceIdle(),
 // The same agent after the page was hidden, which starts a new generation.
 identity:()=>JSON.stringify([relayPrefix,name,target?.mail_instance_id,target?.mail_agent_id]),
 recipient:()=>name,face:()=>window.OrreryMobileProfile?.face(name),
 moving:switching,asking:()=>!commentDictation?.taskOpen&&answeringInTerminal(),draft:dictate,send:sendVoice,choosing:()=>choosing,keep:(value,always)=>always||attachments.length||inputHeld()?keepSpeech(value):null,working:agentWorking,canSteer:canSteerVoice,
 historyAt:()=>conversation()?.voiceHistoryAt?.(),reply:(item,expired)=>conversation()?.voiceRecord()?conversation().voiceReply(item,expired):null,
 playback:factory=>conversation()?.setVoicePlayback(factory),onDictationStatus:(state,note)=>commentDictation?.onStatus?.(state,note),
 onDictationEnd:reason=>stopCommentDictation(!voice.active(),reason||(commentDictation?.taskOpen?'':'Dictation stopped.'))});
const referenceCurrent=value=>!value||value.target===referenceTarget()&&value.value.isCurrent();
const referenceError=()=>replyReference&&!referenceCurrent(replyReference)?'Target or conversation changed. Remove this reference and select again.':'';
const documentDraft=()=>replyReference?.value.kind==='document'||replyReference?.value.kind==='document-notes';
function addReference(value,beforeFocus){
 if(conversation()?.reading?.())return false;
 if(!['editing','accepted','refused'].includes(phase)||!previewOK||!target||value.agent!==name||!value.isCurrent())return false;
 if(phase!=='editing'){cancelIntent();phase='editing';}
 const documents=window.OrreryConversationDocument;
 const quote=value.kind==='document'?documents.formatQuote(value,draftText()):null;
 if(value.kind==='document'&&!quote){value.onError?.('The file path, heading or reply leaves no room for a quote.');return false;}
 beforeFocus?.();
 const {onError,...reference}=value;
 replyReference={value:quote?{...reference,text:quote.text,shortened:quote.shortened}:reference,target:referenceTarget()};
 render({restoreFocus:false});window.OrreryReaderReplyMotion?.confirmReference?.(sheet.querySelector('.reader-reference-card'));
 const field=q('#terminal-text');
 field?.focus({preventScroll:true});field?.setSelectionRange(field.value.length,field.value.length);
 return true;
}
async function cropRegion({prefix='',body},note,signal,current,renewals=new Map()){
 const origin=note.source?.origin;
 const changed='Image changed since framing. Draft and ink kept.';
 const expired='Image link expired. Could not verify the original. Draft kept.';
 const offline='Cannot reach the agent. Check the connection and try again.';
 const failure=code=>({
  preview_changed:changed,preview_pixel_limit:'Preview exceeds the 8-megapixel limit.',
  preview_too_large:'Image too large. Try a smaller region.',image_animated:'Animated images cannot be framed.',
  preview_not_found:'Original image missing. Draft kept.',sticker_closed:'Sticker closed or changed. Draft kept.',
  denied:'Image access denied. Draft kept.',preview_permission_denied:'Image access denied. Draft kept.',
  preview_path_denied:'Image access denied. Draft kept.',history_slow:'Image request timed out. Draft kept.',
  peer_relay_unavailable:offline,unavailable:offline
 })[code]||'Could not verify or crop this image region. Nothing was sent.';
 if(origin&&(origin.owner&&!conversation()?.ownsImage(origin)||origin.prefix!==prefix||origin.name!==body.name))return {error:expired};
 const key=JSON.stringify([origin,note.imageVersion]);
 for(let attempt=0;attempt<2;attempt++){
  if(signal.aborted||!current())throw Error('cancelled');
  let response,value;
  try{
   response=await fetch(prefix+'/view/conversation/image-region',{
    method:'POST',credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal,
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({...body,image_version:note.imageVersion,box:note.box}),
   });
   value=await response.json();
  }catch(error){if(signal.aborted)throw error;return {error:offline};}
  if(signal.aborted||!current())throw Error('cancelled');
  if(response.ok&&value?.ok===true&&value.kind==='image-crop'&&typeof value.data==='string'){
   if(value.image_version!==note.imageVersion||origin&&
     (origin.width!==value.orig_width||origin.height!==value.orig_height))return {error:changed};
   return value;
  }
  const status=response.status,code=value?.error;
  if(prefix&&status===404&&code==='not_found')return {error:'Update ORRERY on the other computer to send image regions.'};
  if((status===400||status===410)&&value?.code==='reference_expired'){
   if(attempt||!origin||!(body.ref||body.document))return {error:expired};
   if(!renewals.has(key))renewals.set(key,conversation().renewImage(origin,signal));
   try{body=await renewals.get(key);}catch(err){return {error:failure(err.message)};}
   if(!body||body.name!==origin.name||!(body.ref||body.document)||body.path)return {error:expired};
   continue;
  }
  if(status===401||status===403)return {error:failure('denied')};
  if(status===408||status===504)return {error:failure('history_slow')};
  return {error:failure(code)};
 }
}
function positionNotes(notes){
 const numbers=new Map();
 return notes.map(n=>{
  const key=JSON.stringify([n.source?.origin||n.source||n.path,n.imageVersion]);
  if(!numbers.has(key))numbers.set(key,numbers.size+1);
  return {path:'Image '+numbers.get(key),text:'Original position (top left, 0–10000): '+n.box.join(', '),
   comment:n.comment};
 });
}
async function encodeNotes({body,markers},reply,save){
 let wire=[body,...markers].join(' '),bundleMarker='';
 const candidate=()=>[wire,reply].filter(Boolean).join(' ');
 if(inputError(candidate())){
  const file=new File([body],'orrery-document-notes.txt',{type:'text/plain;charset=utf-8'});
  bundleMarker=await save(file);
  wire=['Document notes:',bundleMarker,...markers].join(' ');
 }
 return {wire,bundleMarker,error:inputError(candidate())};
}
async function sendDocNotes(notes,{agent,path,storageKey,unchanged,isCurrent,imageRegionTarget,pngBytes,onError,pins,mode=null,withoutImages=false}){
 if(!Array.isArray(notes)||(!notes.length&&!pins))return false;
 if(pane?.sticker&&pinKey()!==pane.sticker){
  onError?.('Sender unavailable. Draft kept.');return false;
 }
 if(!pins&&replyReference){onError?.('Remove the existing reference in your draft first.');return false;}
 if(pins&&(preview?.question||preview?.approval||modelSwitch?.holds())){
  onError('Finish the current prompt or model switch first.');return false;
 }
 if(!identityVerified()||!['editing','accepted','refused'].includes(phase)||!previewOK||!target||agent!==name||(isCurrent&&!isCurrent())){
  onError?.('Target or conversation changed. Reopen and check recipient before sending.');
  return false;
 }
 if(attachmentController||pendingAttachmentSelection){onError?.('Another upload is in progress. Wait and try again.');return false;}
 const quoteApi=window.OrreryDocumentQuote;
 if(!quoteApi){onError?.('Note formatter unavailable.');return false;}
 const cropCount=withoutImages?0:notes.filter(n=>n.ink||n.visual||n.imageVersion&&Array.isArray(n.box)&&(n.region||imageRegionTarget)?.body).length;
 const held=draftText(),destination=replyDestination();
 if(pins){
  const stale=window.OrreryMobileDocComments.expiredAttachment({notes,attachments});
  if(stale){onError(stale);return false;}
 }
 const totalFiles=attachments.length+notes.reduce((sum,n)=>sum+(n.attachments?.length||0),0)+cropCount;
 if(!withoutImages&&totalFiles>MAX_ATTACHMENTS){onError?.('Up to '+MAX_ATTACHMENTS+' attachments per batch. Remove one first.');return false;}
 const g=generation,start=target,controller=new AbortController();
 const stillOk=()=>g===generation&&!controller.signal.aborted&&start.choice===target?.choice&&
  start.revision===target?.revision&&sheet.open&&!document.hidden&&identityVerified()&&previewOK&&
  agent===name&&destination===replyDestination()&&(!unchanged||unchanged())&&held===draftText()&&
  (!pins||!!pinCard())&&(!isCurrent||isCurrent());
 attachmentController=controller;
 const prepared=notes.map(n=>({...n,agent,path:n.path||path,attachments:Array.isArray(n.attachments)?n.attachments.map(({kind,marker,label})=>({kind,marker,label})):[]}));
 const cropPreviews=[];
 const sentIds=prepared.map(n=>n.id).filter(Boolean);
 const pdfCache={},renewals=new Map(),crops=[];
 let bytes=0;
 const imageNotes=notes.filter(n=>n.imageVersion&&Array.isArray(n.box)&&n.box.length===4&&
   n.box.every(v=>Number.isInteger(v)&&v>=0&&v<=10000)&&n.box[0]<n.box[2]&&n.box[1]<n.box[3]);
 const checkStickers=async signal=>{
  const seen=new Set();
  for(const n of imageNotes){
   const origin=n.source?.origin;
   if(origin?.owner&&!conversation()?.ownsImage(origin))return false;
   if(!origin?.sticker){if(n.source?.expand)return false;continue;}
   if(seen.has(origin.sticker.digest))continue;
   if(!await conversation().pendingImage(origin,signal))return false;
   seen.add(origin.sticker.digest);
  }
  return true;
 };
 const failed=reason=>{
  onError?.(reason,pins&&imageNotes.length&&stillOk()?()=>{
   if(!stillOk())return onError('Draft or recipient changed. Check again.');
   return sendDocNotes(notes,{agent,path,storageKey,unchanged,isCurrent,imageRegionTarget,pngBytes,onError,pins,mode,withoutImages:true});
  }:null);
  return false;
 };
 const where=()=>{
  if(!stillOk())throw Error('cancelled');
  return {epoch:capability.epoch,choice:target.choice,revision:target.revision};
 };
 try{
  if(pins){
   const same=await stillAgent(sessionIdentity(),controller).catch(()=>false);
   if(!same||!stillOk()){onError('Could not verify recipient. Reopen the conversation.');return false;}
  }
  if(withoutImages){
   if(!pins||!imageNotes.length||attachments.length||(!canSubmit()&&phase!=='accepted')){
    onError('Remove composer attachments and check the recipient first. Draft kept.');return false;
   }
   const {body}=quoteApi.formatPins({notes:positionNotes(imageNotes),summary:text});
   if(inputError(body)){onError(inputError(body));return false;}
   if(!await checkStickers(controller.signal)||!stillOk()){onError('Sticker or recipient changed. Draft kept.');return false;}
   const demo=window.OrreryDemo,flags=document.documentElement?.dataset;
   if(['pending','failed'].includes(flags?.demoSync)||flags?.demo==='on'&&!demo?.on)return false;
   const review='Send to '+agent+' without images? Ink and other pins stay in the draft.\n\n'+body;
   if(!window.confirm(demo?.on?demo.mask(review):review)||!stillOk())return false;
   attachmentController=null;
   if(phase==='accepted'){phase='editing';receipt=null;}
   await prepareInput(undefined,false,mode,null,body,{key:storageKey,batch:pins,isCurrent:stillOk,cropPreviews,
    positions:imageNotes.map(n=>n.id),checkStickers});
   return phase==='accepted';
  }
  // Finish all bounded reads before the first upload.
  for(const note of prepared){
   const region=note.region||imageRegionTarget;
   if(!note.ink&&!note.visual&&!note.imageVersion)continue;
   if(note.imageVersion&&(!region?.body||!imageNotes.some(n=>n.id===note.id)||note.ink?.shot))
    return failed('Could not verify the original image. Draft kept.');
   if(!stillOk()){onError?.('Target changed before sending.');return false;}
   let cropped;
   if(note.ink){
    await import('/view/visual/conversation_ink.js');
    if(typeof window.OrreryInk?.claim!=='function'&&note.ink.items?.some(item=>item.uid)){
     onError?.('Update Cockpit to send shared ink. Drafts kept.');return false;
    }
    if(note.ink.shot){
     cropped=await window.OrreryInk.compose(note.ink,note.ink.shot.png);
    }else if(note.visual){
     cropped=await window.OrreryMobileVisual.prepare({...note,region},controller.signal);
    }else if(!region?.body){onError?.('Reopen the annotated file.');return false;}
    else if(note.ink.media){
     const viewer=await import('/pdf_viewer.js');
     const base=(region.prefix||'')+'/view/conversation/',query='?name='+encodeURIComponent(region.body.name)+'&ref=';
     const ref=note.source?.expand&&note.source.ref;
     if(ref&&pdfCache.ref!==ref){
      const response=await fetch(base+'preview'+query+encodeURIComponent(ref),{cache:'no-store',signal:controller.signal});
      const file=await response.json();
      if(!file.ok||file.kind!=='pdf'||file.document_path!==note.path||!file.media_ref)throw Error('preview_expired');
      pdfCache.ref=ref;pdfCache.media=file.media_ref;
     }
     const url=base+'document-media'+query+encodeURIComponent(ref?pdfCache.media:note.ink.media);
     const page=await viewer.inkPage(url,note.ink,controller.signal,pdfCache);
     if(!page){onError?.('PDF changed. Check the notes before sending.');return false;}
     cropped=await window.OrreryInk.compose(note.ink,page);
    }else{
     const base=await cropRegion(region,note,controller.signal,stillOk,renewals);
     if(base.error)return failed(base.error);
     cropped=await window.OrreryInk.compose(note.ink,base.data);
    }
    note.comment=window.OrreryInk.instruction(note.ink,note.comment);
   }else cropped=note.visual?await window.OrreryMobileVisual.prepare({...note,region},controller.signal):await cropRegion(region,note,controller.signal,stillOk,renewals);
   if(!stillOk()){onError?.('Draft or recipient changed. Nothing sent.');return false;}
   if(cropped.error)return failed(cropped.error);
   const cropFile=new File([pngBytes(cropped.data)],note.visual?'frame.png':'crop.png',{type:'image/png'});
   bytes+=cropFile.size;
   if(cropFile.size>10*1024*1024||bytes>MAX_ATTACHMENTS*10*1024*1024)return failed('Image batch too large. Draft kept.');
   const {data,...geometry}=cropped;
   crops.push({note,cropFile,cropped:geometry});
  }
  for(const {note,cropFile,cropped} of crops){
   if(!stillOk()){onError?.('Draft or recipient changed. Nothing sent.');return false;}
   const marker=await storeAttachment(cropFile,{kind:'image'},where,controller);
   if(!stillOk()){onError?.('Target changed before sending.');return false;}
   const px=Array.isArray(cropped.pixels)&&cropped.pixels.length===4?cropped.pixels:null;
   if(px&&cropped.orig_width>0&&cropped.orig_height>0){
    const fmt=quoteApi.formatImageAreaNote({x0:px[0],y0:px[1],x1:px[2],y1:px[3],width:cropped.orig_width,height:cropped.orig_height,sha256:note.imageVersion,cropRef:marker,cropLabel:quoteApi.markerBase(marker)||'crop.png'});
    if(fmt){note.heading=fmt.heading;note.text=fmt.text;}
   }
   if(note.visual)note.text+=' Frame: '+quoteApi.markerBase(marker)+'.';
   else if(note.ink)note.text+=' · '+quoteApi.markerBase(marker);
   note.cropRef=marker;
   if(pins)cropPreviews.push({kind:'image',file:cropFile,label:'Crop'});
  }
  // Paste preparation must add its notes and resolve original markers before
  // deciding whether the entire message needs a text attachment.
  const bundle=pins&&attachments.some(a=>a.paste)?{notes:prepared,summary:text}:null;
  const {wire,bundleMarker,error}=bundle?{wire:''}:await encodeNotes(
   quoteApi.formatPins({notes:prepared,...(pins?{summary:text,attachments}:{})}),pins?'':draftText(),
   file=>storeAttachment(file,{kind:'file',format:'txt'},where,controller));
  if(error||!stillOk()){onError?.(error||'Draft changed. Try again.');return false;}
  let inkTicket;
  if(!attachments.some(a=>a.paste&&!a.paste.local)&&prepared.some(n=>n.ink)&&typeof window.OrreryInk?.claim==='function'){
   inkTicket=await window.OrreryInk.claim(prepared.map(n=>n.ink),agent);
   if(!stillOk()){onError?.('Draft or recipient changed. Nothing sent.');return false;}
  }
  if(pins){
   attachmentController=null;
   if(phase==='accepted'){phase='editing';receipt=null;}
   await prepareInput(undefined,false,mode,null,wire,{inkTicket,key:storageKey,batch:pins,isCurrent:stillOk,cropPreviews,checkStickers,bundle});
   return phase==='accepted';
  }
  const refValue={kind:'document-notes',agent,path,storageKey,sentIds,wire,inkTicket,bundleMarker,notes:prepared,isCurrent:isCurrent||(()=>true)};
  if(replyReference||unchanged&&!unchanged()){onError?.('Draft changed. Return to draft again.');return false;}
  const added=window.OrreryMobileTerminal.reference(refValue,()=>conversation()?.closePreview?.());
  if(!added){onError?.('Target changed before sending.');return false;}
  return true;
 }catch(error){
  if(g===generation)onError?.(attachmentReasons[error?.message]||'Could not prepare notes. Drafts kept.');
  return false;
 }finally{
  await pdfCache.task?.destroy().catch(()=>{});
  if(g===generation&&attachmentController===controller){attachmentController=null;q('.reader-input-bar')?.refreshPrimary?.();}
 }
}
function refreshReference(){
 if(replyReference&&phase==='review'&&!referenceCurrent(preparedReference)){cancelIntent();phase='editing';message='';render();return;}
 q('#terminal-input-error')?.refresh?.();
 const review=q('#terminal-review');if(review&&replyReference)review.disabled=!pendingAttachmentSelection&&(!canSubmit()||!previewOK||!!attachmentController||!inputValid()||approvalBlocked());
}
const MAX_ATTACHMENTS=10;
const imageTypes=['image/jpeg','image/png','image/webp'], imageExtensions=['jpg','jpeg','png','webp'];
const fileLimit=50;
let attachmentAccess={image:false,file:false},attachmentProbe='',attachmentController=null,attachmentProbeController=null,attachments=[],pendingAttachmentSelection=null;
// The system's picker is open, or the last photo was not saved.
let choosing=false,attachmentLost=false;
let paused=false,checkingView=false,reviewUntil=0,startupReady=false,pendingSavedIdentity=null,verifiedByLive=null,fastIdentityAttempted=null,fastIdentityController=null;
const viewKey='orrery-mobile-view-v1';
function savedView(raw){try{const v=JSON.parse(raw??window.sessionStorage.getItem(viewKey));return v&&(Object.keys(v).length===2||Object.keys(v).length===4&&ref(v))&&Object.keys(v).every(k=>['agent','tab','mail_instance_id','mail_agent_id'].includes(k))&&/^[A-Za-z][A-Za-z0-9_-]{0,95}(?:@[A-Za-z0-9][A-Za-z0-9._-]{0,63})?$/.test(v.agent)&&(!v.agent.includes('@')||ref(v))&&['conversation','terminal'].includes(v.tab)?{...v,...ref(v)}:null;}catch(_){return null;}}
let restoreView=pane?null:savedView();
// A reload loses the pending UI. Keep only a freshness boundary, never a permission value.
const cutoffKey='orrery-mobile-roster-cutoff';
let cutoff=null;
try{
 const saved=JSON.parse(sessionStorage.getItem(cutoffKey));
 if(saved&&saved.agent===restoreView?.agent&&Number.isFinite(saved.after)&&saved.until>Date.now())cutoff=saved;
}catch(_){}
let saveView,lastView='';
function bindView(save,previous){
 if(pane||saveView)return;
 saveView=save;
 if(sheet.open){rememberView();return;}
 const view=previous&&savedView(previous);
 if(ref(view)&&!restoreView&&!location.hash){restoreView=view;restoreSavedView();}
}
function mirrorView(raw){
 if(saveView&&raw!==lastView){try{saveView(raw);lastView=raw;}catch(_){}}
}
function rememberView(){if(pane||!sheet.open||!name)return;const identity=ref(pendingSavedIdentity)||ref(selector)||mailIdentity();const raw=JSON.stringify({agent:name,tab,...identity});mirrorView(identity?raw:'');if(relayPrefix&&!identity)return;try{window.sessionStorage.setItem(viewKey,raw);}catch(_){}}
function forgetView(){if(pane)return;mirrorView('');try{window.sessionStorage.removeItem(viewKey);}catch(_){}}
function acceptVerifiedIdentity(identity,fromLive=false){
 const saved=pendingSavedIdentity;if(!saved)return;
 fastIdentityController?.abort();fastIdentityController=null;
 pendingSavedIdentity=null;selector=identity;message='';conversation()?.refreshPins?.();
 verifiedByLive=fromLive?{agent:saved.agent,...identity}:null;
 if(q('.conversation-status')?.textContent==='This agent is not in the current record list.'){
  conversation()?.mount(name,{baseName,relayPrefix,machine:remoteMachine});
 }
 if(enabled)list();
 else{phase='history-only';render();}
}
function checkVerifiedAgainstRoster(){
 if(!verifiedByLive||!sheet.open)return;
 const roster=window.OrreryMobileIdentity?.roster();
 if(!roster||window.OrreryMobileProfile?.snapshotRefreshing?.())return;
 const full=window.OrreryMobileIdentity?.forName(verifiedByLive.agent);
 if(full){
  if(full.mail_instance_id===verifiedByLive.mail_instance_id&&full.mail_agent_id===verifiedByLive.mail_agent_id){
   verifiedByLive=null;return;
  }
  verifiedByLive=null;close();return;
 }
 const sameNamePresent=roster.some(a=>a.name===verifiedByLive.agent&&a.isRemote!==true&&!String(a.name||'').includes('@'));
 if(sameNamePresent){verifiedByLive=null;close();}
}
function verifyIdentityFast(saved){
 if(fastIdentityAttempted===saved||!saved||relayPrefix)return;
 fastIdentityAttempted=saved;
 const g=generation,controller=new AbortController();
 fastIdentityController=controller;
 const timer=setTimeout(()=>controller.abort(),6000);
 fetch('/view/agent-identity?name='+encodeURIComponent(saved.agent),{
  credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:controller.signal
 }).then(async res=>{
  if(!res.ok)return;
  const value=await res.json();
  if(g!==generation||!sheet.open||document.hidden||pendingSavedIdentity!==saved)return;
  if(value?.ok!==true||value.found!==true||value.name!==saved.agent)return;
  const liveId=ref(value);if(!liveId)return;
  if(liveId.mail_instance_id===saved.mail_instance_id&&liveId.mail_agent_id===saved.mail_agent_id){
   acceptVerifiedIdentity(liveId,true);return;
  }
  pendingSavedIdentity=null;close();
 }).catch(()=>{}).finally(()=>{
  clearTimeout(timer);
  if(fastIdentityController===controller)fastIdentityController=null;
 });
}
function verifyPendingIdentity(){
 if(!pendingSavedIdentity||!sheet.open)return;
 const saved=pendingSavedIdentity;
 const roster=window.OrreryMobileIdentity?.roster();
 const refreshing=Boolean(window.OrreryMobileProfile?.snapshotRefreshing?.());
 if(roster&&!refreshing){
  const identity=window.OrreryMobileIdentity?.forName(saved.agent);
  if(identity){
   if(identity.mail_instance_id===saved.mail_instance_id&&identity.mail_agent_id===saved.mail_agent_id){
    acceptVerifiedIdentity(identity,false);return;
   }
   pendingSavedIdentity=null;close();return;
  }
  // Same display name present without a matching I/A (e.g. legacy or reassigned): close immediately.
  const sameNamePresent=roster.some(a=>a.name===saved.agent&&a.isRemote!==true&&!String(a.name||'').includes('@'));
  if(sameNamePresent){pendingSavedIdentity=null;close();return;}
  // Agent exited outside the current time range (e.g. >24h ago): keep read-only conversation visible, never flash-close.
  message='Outside the current time range · read-only until identity is verified.';
  const note=q('.terminal-message');if(note)note.textContent=message;
  return;
 }
 verifyIdentityFast(saved);
}
function consumeNotification(){
 window.history.replaceState(window.history.state,'',window.location.pathname+window.location.search);
}
function restoreSavedView(){
 if(pane||document.hidden)return;
 if(pendingSavedIdentity){verifyPendingIdentity();return;}
 if(verifiedByLive&&sheet.open){checkVerifiedAgainstRoster();return;}
 if(!startupReady)return;
 const notification=/^#notify=([A-Za-z][A-Za-z0-9_-]{0,95}(?:@[A-Za-z0-9][A-Za-z0-9_.-]{0,63})?)$/.exec(window.location?.hash||'');
 // An agent on another computer. Its roster comes a moment after this computer's own.
 if(notification?.[1].includes('@')){if(window.OrreryMobileProfile?.target?.(notification[1])?.isRemote)open(notification[1]);return;}
 if(notification){
  const rows=window.OrreryMobileIdentity?.roster();if(!rows)return;
  const found=rows.filter(a=>a.name===notification[1]&&!a.retired);
  if(found.length!==1){const status=q('#graph-reader-status');status.hidden=false;status.textContent='That agent is no longer available.';return;}
  const identity=ref(found[0]);
  // Recheck the existing pane choice. Reopening would discard the call and draft.
  const current=ref(target)||selector;
  if(sheet.open&&voice?.conversing()&&!relayPrefix&&name===notification[1]&&found[0].isRemote!==true&&
     target&&target.choice===choice?.choice&&identity?.mail_instance_id===current?.mail_instance_id&&
     identity?.mail_agent_id===current?.mail_agent_id){
   consumeNotification();
   conversation()?.showLatest?.();
   void poll();return;
  }
  open(found[0].name,identity);return;
 }
 if(!(enabled||history)||!restoreView||sheet.open)return;
 if(restoreView.agent.includes('@')){
  const entry=window.OrreryMobileProfile?.target?.(restoreView.agent);
  if(!entry?.isRemote||entry.agent.directory_stale||entry.agent.presence_observed!==true)return;
  const view=restoreView,identity=ref(entry.agent);restoreView=null;
  if(!identity||identity.mail_instance_id!==view.mail_instance_id||identity.mail_agent_id!==view.mail_agent_id){forgetView();return;}
  open(view.agent,identity,view.tab);return;
 }
 const identity=window.OrreryMobileIdentity?.forName(restoreView.agent);
 const fresh=Boolean(window.OrreryMobileIdentity?.roster()&&!window.OrreryMobileProfile?.snapshotRefreshing?.());
 const saved=ref(restoreView);
 if(saved){
  // A display name can be reassigned. Never send to another Mail identity.
  if(!identity||!fresh){
   if((restoreView.tab==='conversation'&&history||restoreView.tab==='terminal'&&enabled)&&!fresh){
    // Show the saved view immediately (input locked) while identity is verified.
    const view=restoreView;restoreView=null;
    open(view.agent,null,view.tab,null,{agent:view.agent,tab:view.tab,...saved});
   }
   return;
  }
  if(identity.mail_instance_id!==saved.mail_instance_id||identity.mail_agent_id!==saved.mail_agent_id){restoreView=null;forgetView();return;}
 }
 const view=restoreView;restoreView=null;open(view.agent,identity,view.tab);
}
const action=(label,cls,fn)=>{const b=make('button','terminal-button '+cls,label);b.type='button';b.onclick=fn;return b;};
// Fetch has no upload progress events. Keep the response deadline separate
// from inactivity on the wire, including when the server replies early.
function postAttachment(url,body,signal,responseTimeout,progress){
 return new Promise((resolve,reject)=>{
  if(signal.aborted)return reject(signal.reason);
  const xhr=new XMLHttpRequest();
  xhr.open('POST',url);
  xhr.setRequestHeader('Content-Type','application/json');
  let timer,loaded=0;
  const abort=()=>xhr.abort();
  const arm=ms=>{clearTimeout(timer);timer=setTimeout(abort,ms);};
  const cleanup=()=>{clearTimeout(timer);signal.removeEventListener('abort',abort);};
  xhr.upload.onprogress=event=>{
   if(event.loaded>loaded){loaded=event.loaded;arm(30000);progress?.(event.lengthComputable&&event.total?loaded/event.total:null);}
  };
  xhr.upload.onload=()=>{arm(responseTimeout);progress?.(1);};
  xhr.onabort=xhr.onerror=xhr.ontimeout=()=>{cleanup();reject(Error('unavailable'));};
  xhr.onload=()=>{
   cleanup();
   resolve({ok:xhr.status>=200&&xhr.status<300,status:xhr.status,text:()=>xhr.responseText});
  };
  signal.addEventListener('abort',abort);
  arm(30000);
  try{xhr.send(body);}catch(error){cleanup();reject(error);}
 });
}
async function request(operation,payload,controller,timeout=8000,steer=false,relay=relayPrefix){
 const agent=name;
 const upload=(operation==='image'||operation==='file')&&payload[operation]!=null;
 const timer=upload?null:setTimeout(()=>controller.abort(),timeout);
 try{
  const body=operation?JSON.stringify(payload):undefined;
  if(operation==='session'&&new TextEncoder().encode(body).length>16384)
   throw Object.assign(Error('Request too large. Nothing was sent.'),{session:true});
  const url=relay+'/view/terminal'+(operation?'/'+operation:'');
  const response=upload?await postAttachment(url,body,controller.signal,timeout,controller.progress):await fetch(url,{method:operation?'POST':'GET',
   headers:{...(operation?{'Content-Type':'application/json'}:{}),...(steer?{[steerHeader]:steer===2?'2':'1'}:{})},body,
   credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',signal:controller.signal});
  const raw=await response.text();if(new TextEncoder().encode(raw).length>MAX_TERMINAL_RESPONSE)throw Error('unavailable');
  let value=null;
  try{value=JSON.parse(raw);}catch(_){value=null;}
  if(operation==='session'&&!response.ok){
   const refused=[400,403,404,405,413,415].includes(response.status);
   const reason=refused?'Request declined. No changes made.':
    response.status===502&&value?.error==='session_not_sent'?'Could not reach the session.':null;
   if(reason)throw Object.assign(Error(reason),{session:true});
  }
  if((response.status===502||response.status===503)&&relay){
   throw Object.assign(Error(value?.error==='peer_relay_unavailable'?'peer_relay_unavailable':'peer_relay_unavailable'),{status:response.status});
  }
  if(!response.ok||!value||value.contract!==contract||operation&&value.epoch!==payload.epoch){
   if(operation==='keys'&&value?.error==='input_command_mismatch')throw Error(value.error);
   const error=(operation==='image'&&/^image_[a-z_]+$/.test(value?.error)||operation==='file'&&/^file_[a-z_]+$/.test(value?.error))?value.error:'unavailable';
   throw Object.assign(Error(error),{status:response.status});
  }
  if(!relay&&!pane&&operation==='session'&&agent===name&&value.ok&&['restarted','resumed'].includes(value.result)){
   // The relay and its roster share a clock. HTTP Date only has second precision.
   const after=Date.parse(response.headers?.get?.('Date'))/1000+1;
   if(Number.isFinite(after))try{sessionStorage.setItem(cutoffKey,JSON.stringify({agent,after,until:rosterDeadline()}));}catch(_){}
  }
  return value;
 }catch(error){
  if(operation!=='session'||error.session)throw error;
  const check=payload.action==='view'||payload.value?.check_only===true;
  throw Object.assign(Error(check?'Could not check this session.':'Result unknown. Check the session before trying again.'),{session:true,unknown:!check});
 }finally{clearTimeout(timer);}
}
async function readCapability(controller,relay=relayPrefix){
 const value=await request('',null,controller,8000,true,relay);
 if(relay&&value.enabled===false)throw Object.assign(Error('peer_input_disabled'),{peerDisabled:true});
 if(value.api!==31||value.supported!=='legacy-managed-pane'||
    value.enabled!==true||value.ack!=='tmux-command-accepted'||typeof value.epoch!=='string'||!value.epoch)throw Error('unavailable');
 return Object.freeze({...value});
}
async function readTargets(controller){
 const targetName=baseName||name;
 const data=await request('targets',{epoch:capability.epoch,name:targetName},controller);
 if(!Array.isArray(data.targets)||data.targets.length>128)throw Error('unavailable');
 if(data.targets.some(t=>t.name!==targetName||typeof t.choice!=='string'||typeof t.pane_label!=='string'))throw Error('unavailable');
 return data;
}
function cancelIntent(){
 preparedReference=null;
 clearTimeout(receiptTimer);
 const old=prepared||receipt;prepared=null;receipt=null;reviewUntil=0;clearTimeout(expiryTimer);
 if(!old||!enabled)return;
 const controller=new AbortController();
 // Best effort cancellation never retries commit, and keeps no text or preview.
 request('cancel',{epoch:old.epoch,intent:old.intent},controller,2000,old.mode==='steer').catch(()=>{});
}
function stop(why='reader'){pasteSync?.stop();pasteSync=null;activePicker=null;stopCommentDictation();moved=null;clearTimeout(movedTimer);if(voice?.active())voice.close('Recipient changed',why);sendOptions?.close();keyOperation++;keyBusy='';clearTimeout(pollTimer);pollTimer=0;previewController?.abort();previewController=null;olderController?.abort();olderController=null;historyView=false;historyPossible=false;pagingSupported=true;historySnapshot=null;historyOffset=0;historyAtTop=true;historyClipped=false;historyText='';historyPreview=null;forceTail=false;operationController?.abort();operationController=null;attachmentController?.abort();attachmentController=null;attachmentProbeController?.abort();attachmentProbeController=null;attachmentAccess={image:false,file:false};attachmentProbe='';pendingAttachmentSelection?.batch.cancel();pendingAttachmentSelection?.comment?.progress(null);pendingAttachmentSelection?.comment?.onError('Recipient changed.');pendingAttachmentSelection=null;paused=false;checkingView=false;generation++;}
function clear(){
 checkedPinIntent=null;
 questionSelection={token:null,choices:new Set()};
 effortTurn=permissionTurn=null;stopCommentDictation();if(!voice?.active())voice?.close();keyOperation++;keyBusy='';sessionControls?.close(true);window.OrreryMobilePush?.close();sendFeedback?.reset();replyReference=preparedReference=null;inputObserver?.disconnect();inputObserver=null;readerSwipe=null;composer=false;fastIdentityController?.abort();fastIdentityController=null;fastIdentityAttempted=null;pendingSavedIdentity=null;verifiedByLive=null;stop();cancelIntent();conversation()?.unmount();tab='terminal';name='';baseName='';relayPrefix='';remoteMachine=null;capability=localCapability;selector=null;choices=[];choice=null;target=null;dropDraft();output='';preview=null;previewOK=false;message='';phase='loading';failures=0;closeDetailAtRest=null;closeAnyOpenDetail();clearTimeout(readerToast._hide);readerToast.classList.remove('on');readerToast.textContent='';sheet.replaceChildren();}
// Only the tablet's side-by-side Reader leaves Orbit interactive.
let alongside=false;
function presentReader(){
 const next=history&&!pane&&Boolean(document.body?.classList?.contains?.('tablet-layout'));
 if(sheet.open&&next===alongside)return;
 const focus=sheet.contains?.(document.activeElement)?document.activeElement:null;
 // Changing modality requires closing the native dialog, not the session.
 if(sheet.open){
  // The dialog forces layout before the viewport resize handler can run.
  // Apply the new height first so the old height cannot clamp scrollTop.
  resizeSheet();
  sheet.close();
 }
 alongside=next;
 if(alongside)sheet.show();else sheet.showModal();
 focus?.focus({preventScroll:true});
}
function syncReaderMode(){
 // A sticker or another modal above the Reader must stay on top during rotation.
 if(sheet.open&&!document.querySelector('dialog[open]:not(#terminal-sheet)'))presentReader();
}
new MutationObserver(syncReaderMode).observe(document.body,{attributes:true,attributeFilter:['class']});
document.addEventListener('close',syncReaderMode,true);
document.addEventListener('keydown',event=>{
 if(event.key!=='Escape'||event.defaultPrevented||!alongside||!sheet.open||
    sheet.contains(event.target)||document.querySelector('dialog[open]:not(#terminal-sheet)'))return;
 event.preventDefault();
 if(!dismissLayer())close();
});
function close(fromBack=false,keepView=false){
 if(pane&&fromBack!==true){
  if(pane.close()===false){
   settingsWarning(phase==='unknown'?'Check the send status before closing.':
    busy()?'Wait for sending to finish before closing.':'Finish or cancel the attachment before closing.');
   readerToast._hide=setTimeout(()=>readerToast.classList.remove('on'),3500);
  }
  return;
 }
 if(!keepView){restoreView=null;forgetView();}
 const entry=backEntry,remove=entry&&window.history.state?.orreryConversation===true,closedName=name,finished=afterClose,restore=previousFocus;
 backEntry=null;previousFocus=afterClose=null;clear();if(sheet.open)sheet.close();
 if(!document.hidden&&!keepView&&finished)finished(closedName);
 else if(!document.hidden&&restore){
  if(restore!==document.body&&restore.isConnected&&!restore.disabled&&typeof restore.getClientRects==='function'&&restore.getClientRects().length&&!restore.closest('dialog:not([open]),[inert]'))restore.focus({preventScroll:true});
  else if(!pane)window.OrreryMobileProfile?.graphToolFocus?.();
 }
 if(remove&&fromBack!==true)window.OrreryMobileBack?.leave(entry);
}
window.addEventListener('popstate',event=>{if(!sheet.open||!backEntry||window.history.state?.orreryEntry===backEntry.id)return;event.stopImmediatePropagation();backEntry=null;close(true);},true);
function updateEntry(b){
 const profile=window.OrreryMobileProfile;
 const target=OrreryPeople.target(b);
 if(!target)return;
 const agent=profile?.agent?.(target),onlyMail=profile?.mailOnly?.(agent);
 const label=onlyMail?'Mail':history?'History':'Terminal';
 const ended=agent?.running===false;
 b.disabled=!onlyMail&&!history&&(!enabled||(ended&&b.classList.contains('activity-person')));
 const actionLabel='Open '+label+' for '+target;
 b.title=b.disabled?'Reader unavailable':actionLabel;
 b.setAttribute('aria-label',actionLabel);
 if(b.classList.contains('activity-person')||b.dataset.entryKind===label)return;
 b.dataset.entryKind=label;
 const symbol=onlyMail?'mail':history?'history':'terminal';
 b.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-'+symbol+'"></use></svg>';
}
function entry(n,cls='',identity=null){
 const b=make('button','terminal-entry '+(cls||'icon-button'));b.type='button';OrreryPeople.identify(b,n);
 updateEntry(b);
 b.onclick=()=>open(n,identity);return b;
}
function entries(){
 if(pane)return;
 document.querySelectorAll('.terminal-entry:not(#terminal-graph-entry)').forEach(updateEntry);
 restoreSavedView();
}
new MutationObserver(entries).observe(q('#attention'),{childList:true});new MutationObserver(entries).observe(q('#events'),{childList:true});
function mail(target,identity){
 return entry(target,'activity-person',ref(identity));
}
let peerCallKey=null;
function livePeerKey(peer){
 const a=peer?.agent,c=peer?.machine?.connection;
 if(!peer?.isRemote||c?.state!=='connected'||c.directory_stale||!a?.running||!a.presence_observed||!a.created)return null;
 // Synthetic peer labels and names cannot prove a Mail identity.
 const id=ref({mail_instance_id:a.mail_instance_id,mail_agent_id:Number(a.agent_id)});
 return id&&JSON.stringify([id,a.created]);
}
// A terminal can be in use before the history check finishes.
let keepTerminal=false;
for(const type of ['pointerdown','wheel','keydown'])sheet.addEventListener(type,()=>{
 if(!history)keepTerminal=true;
},{passive:true});
function mountHistory(){
 if(!pane&&!backEntry)backEntry=window.OrreryMobileBack?.enter({orreryConversation:true})||{};
 tab=enabled&&!noTerminal()&&(keepTerminal||hasDraft()||busy()||historyView)?'terminal':'conversation';
 conversation().mount(name,{baseName,relayPrefix,machine:remoteMachine});
}
async function open(n,identity=null,initialTab=null,onClose=null,verifyIdentity=null){
 if(busy()||sheet.open&&phase==='unknown'||document.hidden)return;
 const profile=window.OrreryMobileProfile,resolved=profile?.target?.(n)||null;
 if(!verifyIdentity&&window.location?.hash!=='#notify='+n&&
    keepGraphReader(n,identity,()=>profile?.closeReaderSources?.()))return;
 if(profile?.mailOnly?.(resolved?.agent)){
  if(window.location?.hash==='#notify='+n)consumeNotification();
  if(!pane&&sheet.open)close();
  profile.showAgentActivity(n,'mail');return;
 }
 if(!(enabled||history))return;
 if(pane&&n!==pane.name){pane.openPeer(n,identity);return;}
 // Only the top-level Reader owns the roster. A split pane shares its parent's profile.
 if(!pane)profile?.closeReaderSources?.();
 const opening=!sheet.open;
 const key=livePeerKey(resolved);
 if(!opening&&key&&key===peerCallKey&&n===name&&relayPrefix===resolved.relayPrefix&&
    window.location?.hash==='#notify='+n&&voice?.conversing()&&target&&target.choice===choice?.choice){
  consumeNotification();conversation()?.showLatest?.();void poll();return;
 }
 revealFoldedReader();
 peerCallKey=key;
 // Keep the entry route while navigating to another agent within this sheet.
 if(opening){previousFocus=document.activeElement;afterClose=onClose;}
 clear();name=n;
 baseName=resolved?.isRemote?resolved.baseName:n;
 relayPrefix=resolved?.isRemote?resolved.relayPrefix:'';
 remoteMachine=resolved?.isRemote?resolved.machine:null;
 if(relayPrefix)capability=null;
 selector=remoteMachine?ref(resolved.agent):ref(identity);
 pendingSavedIdentity=verifyIdentity;
 window.scrollTo({top:0,behavior:'instant'});
 if(opening)readerViewportFramesLeft=READER_VIEWPORT_MAX_FRAMES;
 presentReader();
 // Consume only after the Reader accepts the target, before adding its Back
 // entry so Back cannot resurrect the same notification link.
 if(/^#notify=/.test(window.location?.hash||''))consumeNotification();
 keepTerminal=initialTab==='terminal';
 if(history)mountHistory();
 else historyChecked=historyChecked.then(()=>{if(!history&&sheet.open&&name===n)return checkHistory();});
 if(!enabled)terminalChecked=terminalChecked.then(retry=>retry&&sheet.open&&name===n?checkTerminal():retry);
 syncPastedImages();
 if(pendingSavedIdentity){phase='loading';message='Verifying agent identity…';render();verifyPendingIdentity();return;}
 if(!enabled){phase='history-only';render();return;}
 render();await list();
}
async function list(){
 if(busy()||phase==='unknown'||!identityVerified())return;
 if(noTerminal()){phase='history-only';render();return;}
 stop('pane');cancelIntent();dropDraft();if(phase==='changed')replyReference=null;choices=[];choice=null;target=null;output='';preview=null;previewOK=false;phase='loading';message='';render();
 const g=generation,controller=new AbortController();operationController=controller;
 try{
  const next=await readCapability(controller);
  if(g!==generation||document.hidden||!sheet.open)return;
  if(!relayPrefix)localCapability=next;
  capability=next;
  if(q('.pin-check'))conversation()?.refreshPins();
  const data=await readTargets(controller);
  if(g!==generation||document.hidden||!sheet.open)return;
  choices=data.targets;message=data.truncated?'Some panes are omitted. Refresh to see available choices.':'';
  if(choices.length===1){choose(choices[0]);return;}
  // While the agent is being switched it has no pane. landed() looks again.
  phase=choices.length?'choose':modelSwitch?.switching(name)?'loading':'unavailable';render();
 }catch(error){
  if(g===generation&&sheet.open&&modelSwitch?.switching(name))render();
  else if(g===generation&&sheet.open){
   phase='unavailable';
   if(error?.message==='peer_relay_unavailable'||error?.status===502||error?.status===503){
    message=(remoteMachine?.name||'Remote machine')+' is offline or unreachable.';
   }else if(error?.message==='peer_input_disabled'){
    message='Terminal input is disabled on '+(remoteMachine?.name||'remote machine')+'.';
   }else{
    message='No selectable cockpit pane could be verified. Refresh panes to try again.';
   }
   render();
  }
 }
 finally{if(g===generation)operationController=null;}
}
function switchTab(value){if(busy()||value===tab||!history||(!enabled||noTerminal())&&value==='terminal')return;stopCommentDictation();voice?.close();tab=value;render();}
// Tab swipes belong only to reading surfaces; native scroll and selection win.
let readerSwipe=null;
function swipeAvailable(){
 return sheet.open&&history&&enabled&&!composer&&!text&&!attachmentController&&!busy()&&phase!=='review'
  &&!q('.conversation-preview,.conversation-find.open')&&!window.getSelection?.()?.toString();
}
function swipeSurface(target){
 if(target.closest?.('button,a,input,textarea,select,summary,[role="button"],.reader-receipt'))return null;
 const surface=target.closest?.('.conversation-list,#terminal-output');
 if(!surface)return null;
 for(let node=target;node;node=node.parentElement){
  const overflow=window.getComputedStyle(node).overflowX;
  if(node.scrollWidth>node.clientWidth+1&&['auto','scroll'].includes(overflow))return null;
  if(node===surface)break;
 }
 return surface;
}
sheet.addEventListener('touchstart',event=>{
 readerSwipe=null;
 const touch=event.touches.length===1?event.touches[0]:null;
 if(!touch||!swipeAvailable()||touch.clientX<=24||touch.clientX>=innerWidth-24)return;
 const surface=swipeSurface(event.target);if(!surface)return;
 readerSwipe={id:touch.identifier,x:touch.clientX,y:touch.clientY,dx:0,dy:0,surface,generation,ready:false};
},{passive:true});
sheet.addEventListener('touchmove',event=>{
 const gesture=readerSwipe,touch=event.touches.length===1?event.touches[0]:null;
 if(!gesture)return;
 if(!touch||touch.identifier!==gesture.id||!swipeAvailable()||gesture.generation!==generation){readerSwipe=null;return;}
 gesture.dx=touch.clientX-gesture.x;gesture.dy=touch.clientY-gesture.y;
 const across=Math.abs(gesture.dx),down=Math.abs(gesture.dy);
 if(down>12&&down>=across){readerSwipe=null;return;}
 gesture.ready=across>=64&&across>=down*2;
 if(gesture.ready)event.preventDefault();
},{passive:false});
sheet.addEventListener('touchend',event=>{
 const gesture=readerSwipe;readerSwipe=null;
 if(!gesture?.ready||!swipeAvailable()||gesture.generation!==generation||!gesture.surface.isConnected)return;
 const touch=[...event.changedTouches].find(value=>value.identifier===gesture.id);
 if(!touch)return;
 const dx=touch.clientX-gesture.x,dy=touch.clientY-gesture.y;
 if(Math.abs(dx)<64||Math.abs(dx)<Math.abs(dy)*2)return;
 event.preventDefault();switchTab(dx<0?'terminal':'conversation');
},{passive:false});
sheet.addEventListener('touchcancel',()=>{readerSwipe=null;},{passive:true});
function terminalText(pre,value){
 if(!pre._wrapLines){pre.textContent=value;return;}
 const lines=value.split('\n');
 pre.replaceChildren(...lines.map((line,index)=>{
  const node=make('span','terminal-output-line');
  if(/^[\s─━═┄┅┈┉\-_=+|┌┐└┘├┤┬┴┼╔╗╚╝╠╣╦╩╬]{8,}$/.test(line))node.className+=' terminal-output-rule';
  else{
   let indent=0;for(const char of line.match(/^[ \t]*/)[0])indent+=char==='\t'?8-indent%8:1;
   node.style.setProperty('--terminal-indent',indent+'ch');
  }
  node.textContent=line+(index<lines.length-1?'\n':'');return node;
 }));
}
function choose(value){
 if(busy()||phase==='unknown')return;
 stop('pane');cancelIntent();dropDraft();choice=value;target=null;output='';preview=null;previewOK=false;phase='editing';message='';failures=0;historyView=false;historyPossible=false;pagingSupported=true;historySnapshot=null;historyOffset=0;historyAtTop=true;historyClipped=false;historyText='';historyPreview=null;forceTail=false;render();poll();
}
function terminalFollowing(pre){
 const width=pre.clientWidth,height=pre.clientHeight,old=pre._scrollView;
 // Keyboard/rotation reflow is not a reader scrolling away from the tail.
 const resized=old&&(old.width!==width||old.height!==height);
 const atBottom=pre.scrollHeight-height-pre.scrollTop<=2;
 // A resize can clamp a reader onto the new DOM bottom. Keep that pause
 // through later scroll events/polls until a downward gesture or away/back.
 const clamped=atBottom&&Boolean(resized?!old.following:old?.clamped);
 const following=clamped?false:resized?old.following:atBottom;
 pre._scrollView={width,height,following,clamped};
 return following;
}
function previewLineCount(){
 const pre=q('#terminal-output');if(!pre)return 40;
 const style=window.getComputedStyle?window.getComputedStyle(pre):null;
 const line=parseFloat(style?.lineHeight)||20;
 const padding=(parseFloat(style?.paddingTop)||0)+(parseFloat(style?.paddingBottom)||0);
 const rows=Math.ceil(Math.max(0,(pre.clientHeight||252)-padding)/line);
 return Math.max(1,Math.min(MAX_TERMINAL_LINES,rows+TERMINAL_ROW_BUFFER));
}
function terminalScrollGesture(pre,down){
 pre._towardBottom=Boolean(down);
 if(pre._inputFramePending)return;
 pre._inputFramePending=true;
 requestAnimationFrame(()=>{
  pre._inputFramePending=false;
  const latest=pre._towardBottom;pre._towardBottom=false;
  // Several inputs can precede one frame. Only their last direction and
  // the position after native scrolling may release a resize-clamped reader.
  if(q('#terminal-output')!==pre||!sheet.open||!latest||pre.scrollHeight-pre.clientHeight-pre.scrollTop>2)return;
  pre._scrollView=null;refreshOutput();
 });
}
function refreshOutput(){
 voice?.check();modelSwitch?.refresh();
 const pre=q('#terminal-output');
 if(historyView&&!historyPreview){historyView=false;historySnapshot=null;historyOffset=0;historyAtTop=true;historyClipped=false;}
 if(historyView&&historyPreview&&pre){
  if(pre.textContent!==historyText)terminalText(pre,historyText);
  pre._preview=historyPreview;
 }
 if(pre){
  // A preview is a moving tail, so keeping scrollTop alone still moves the
  // words being read. Hold the displayed tail until the reader reaches bottom.
  const top=pre.scrollTop,atBottom=terminalFollowing(pre);
  if(!historyView&&!checkingView&&(atBottom||!previewOK)){
   if(pre.textContent!==output)terminalText(pre,output);
   pre._preview=preview;
   pre.scrollTop=atBottom?pre.scrollHeight:top;
   if(!previewOK)pre._scrollView=null;
  }
 }
 const shown=pre?pre._preview:null,reading=historyView||pre&&pre._scrollView&&!pre._scrollView.following;
 const pending=!historyView&&previewOK&&shown&&shown.text!==output,delayed=failures>0&&!!preview;
 const stream=q('.terminal-stream');if(stream)stream.textContent=historyView?'Reading earlier output':delayed?'Preview delayed':previewOK?(pending?'New output · paused':reading?'Reading earlier output':'Updating every 3s'):'Waiting for preview';
 const age=q('.terminal-age');if(age)age.textContent=shown?'Shown '+new Date(shown.observed_at*1000).toLocaleTimeString('en-GB'):'';
 const limits=shown||preview;
 const note=q('.terminal-preview-note');if(note)note.textContent=[shown?.truncated?'Tail shortened to fit the snapshot limits.':'',shown?.controls_removed?'Control sequences removed.':'',pending?'Scroll to bottom to show the latest tail. Output between snapshots ('+(limits?.max_lines||MAX_TERMINAL_LINES)+' lines / '+((limits?.max_bytes||MAX_TERMINAL_BYTES)/1024)+' KiB) may be missing.':''].filter(Boolean).join(' ');
 const terminalState=q('.reader-terminal-state');if(terminalState)terminalState.textContent=historyView?'Reading earlier output':delayed?'Preview delayed':previewOK?(pending?'New output · paused':reading?'Reading earlier output':''):'';
 const terminalMeta=q('.reader-terminal-meta');if(terminalMeta)terminalMeta.textContent=limits?'Latest '+(limits.max_lines||MAX_TERMINAL_LINES)+' lines · up to '+((limits.max_bytes||MAX_TERMINAL_BYTES)/1024)+' KiB'+(delayed?'':' · every 3s')+(shown?' · '+age.textContent:''):'Waiting for a verified terminal snapshot.';
 const dot=q('.reader-state');if(tab==='terminal'&&dot){dot.dataset.state=previewOK&&!delayed?'work':'unknown';dot.title=delayed?'Terminal preview delayed':previewOK?'Terminal updating every 3s':'Waiting for terminal preview';dot.setAttribute('aria-label',dot.title);}
 const older=q('.terminal-older');if(older){const canPage=previewOK&&pagingSupported&&(historyView?!historyAtTop:historyPossible);older.hidden=!canPage;older.disabled=!!olderController;}
 const latest=q('.terminal-latest');if(latest){latest.hidden=!historyView;latest.disabled=false;}
 const nav=q('.terminal-history-nav');if(nav)nav.hidden=older.hidden&&latest.hidden;
 const clipped=q('.terminal-clipped');if(clipped)clipped.hidden=!(historyView&&historyClipped);
 const review=q('#terminal-review');if(review)review.disabled=!pendingAttachmentSelection&&(!canSubmit()||!previewOK||!!attachmentController||!inputValid()||approvalBlocked());
 refreshQuestion();
 const confirm=q('.terminal-confirm');if(confirm)confirm.disabled=!previewOK;
 refreshReference();
 refreshAttachmentControls();
 const status=q('.terminal-message');if(status)status.textContent=message||(!previewOK&&failures&&choice?'Preview unavailable. Reconnecting…':'');
 // Metadata below the terminal can reflow after following was sampled above.
 // Account for that layout without treating a later scroll as a resize clamp.
 if(pre?._scrollView){
  const view=pre._scrollView,width=pre.clientWidth,height=pre.clientHeight;
  if(view.width!==width||view.height!==height){
   if(view.following)pre.scrollTop=pre.scrollHeight;
   // A shorter footer can clamp paused reading onto the new bottom.
   const clamped=view.clamped||!view.following&&pre.scrollHeight-height-pre.scrollTop<=2;
   pre._scrollView={...view,width,height,clamped};
  }
 }
 refreshKeys();
 q('.reader-input-bar')?.refreshPrimary?.();
}
function schedulePoll(reconnect=false){
 clearTimeout(pollTimer);
 if(sheet.open&&!document.hidden&&choice)pollTimer=setTimeout(()=>poll(reconnect),3000*2**Math.min(3,Math.max(0,failures-2)));
}
async function poll(reconnect=false,keepMessage=false){
 if(!sheet.open||document.hidden||!choice||previewController||busy()||switching())return;
 if(reconnect&&attachmentController){schedulePoll(true);return;}
 const g=generation,controller=new AbortController();previewController=controller;
 const current=()=>g===generation&&previewController===controller&&sheet.open&&!document.hidden;
 let c=choice;
 try{
  const referenceProof=referenceTarget();
  if(reconnect){
   previewOK=false;checkingView=true;refreshOutput();
   const next=await readCapability(controller);
   if(!current())return;
   if(next.api!==capability.api){invalidate('Terminal connection changed. Refresh panes before sending.');return;}
   capability=next;
   // A relay restart can retire a choice even when Cockpit's epoch is stable.
   // A label only locates a candidate. Verify the pane below.
   const {targets}=await readTargets(controller);
   if(!current())return;
   const candidates=targets.filter(t=>t.pane_label===c.pane_label);
   if(candidates.length!==1){invalidate('Pane changed. Refresh panes and try again.');return;}
   const hadPicker=hasPanePicker(),changedChoice=c.choice!==candidates[0].choice;
   choices=targets;choice=c=candidates[0];
   if(changedChoice){
    olderController?.abort();olderController=null;forceTail=true;
    pagingSupported=true;historyView=false;historySnapshot=null;historyOffset=0;
    historyAtTop=true;historyClipped=false;historyText='';historyPreview=null;
   }
   if(hadPicker!==hasPanePicker()){
    if(history)q('.reader-input-bar')?.refreshDestination();
    else render();
   }
  }
  const lines=previewLineCount();
  const requestBody=pagingSupported?{epoch:capability.epoch,choice:c.choice,lines,bytes:MAX_TERMINAL_BYTES}
   :{epoch:capability.epoch,choice:c.choice};
  const data=await request('preview',requestBody,controller);
  if(!current())return;
  if(data.target?.choice!==c.choice||data.target?.name!==(baseName||name)||typeof data.target?.revision!=='string'||typeof data.text!=='string'||new TextEncoder().encode(data.text).length>(Number.isInteger(data.max_bytes)?data.max_bytes:MAX_TERMINAL_BYTES))throw Error('unavailable');
  if(typeof data.history==='boolean'){pagingSupported=true;historyPossible=data.history===true;}
  else{pagingSupported=false;historyPossible=false;}
  const resized=target&&data.target.revision!==target.revision;
  const pasted=target&&attachments.some(a=>a.paste);
  if(resized||pasted){
   // A picker may outlive both the choice and the original window size.
   const picking=activePicker?.held||pendingAttachmentSelection?.held;
   const samePicker=picking&&['editing','accepted','refused'].includes(phase)&&sameAttachmentRecipient(picking,data.target);
   const renewed=target.epoch!==data.epoch||target.choice!==data.target.choice;
   const changed=pasted
    ? (renewed||resized)&&(!paneIdentity(target)||paneIdentity(target)!==paneIdentity(data.target))
    : target.epoch!==data.epoch||renewed&&!samePicker;
   if(resized&&!voice?.active()&&receipt&&['sending','unknown'].includes(phase)||changed||
      target.mail_instance_id!==data.target.mail_instance_id||
      target.mail_agent_id!==data.target.mail_agent_id){
    invalidate('Pane changed. Refresh panes and try again.');return;
   }
  }
  let reviewLost=resized&&phase==='review';
  if(reconnect&&phase==='review'&&!reviewLost){
   const opened=prepared;
   let valid=false;
   // The relay can lose the intent's scope without changing Cockpit's epoch.
   // Only its read-only status can carry the old review across this recheck.
   if(opened.epoch===data.epoch){
    try{
     const result=await request('status',{epoch:opened.epoch,intent:opened.intent},controller,3000,opened.mode==='steer');
     valid=result.state==='prepared'&&result.mode===opened.mode&&result.intent===opened.intent&&result.target?.choice===opened.target.choice&&
       result.target?.revision===data.target.revision;
    }catch(_){}
    if(!current())return;
   }
   reviewLost=prepared===opened&&!valid;
  }
  target=Object.freeze({...data.target,epoch:data.epoch});preview=data;output=data.text;previewOK=true;checkingView=false;failures=0;
  if(forceTail){
   const fresh=q('#terminal-output');
   if(fresh){fresh._scrollView=null;fresh.scrollTop=fresh.scrollHeight;}
   forceTail=false;
  }
  if(replyReference?.target===referenceProof)replyReference.target=referenceTarget();
  if(reviewLost){
   cancelIntent();phase='editing';message='Terminal reconnected. Check the pane and try again.';render();
  }else if(!keepMessage&&!['preparing','review','sending','accepted','unknown'].includes(phase))message='';
  refreshOutput();
  probeAttachments().then(flushAttachmentSelection);
 }catch(_){
  if(!current())return;
  failures++;
  // Prepare and commit still verify the exact target on the server.
  // Keep the last verified pane and draft usable across one missed preview.
  if(failures>=2){previewOK=false;checkingView=true;}
  refreshOutput();
 }finally{
  if(g===generation&&previewController===controller){previewController=null;schedulePoll(failures>0&&(reconnect||failures>=2));}
 }
}
function showLatest(){
 if(!historyView)return;
 historyView=false;historySnapshot=null;historyOffset=0;historyAtTop=true;historyClipped=false;
 historyText='';historyPreview=null;forceTail=true;
 olderController?.abort();olderController=null;
 previewController?.abort();previewController=null;
 checkingView=true;
 message='';refreshOutput();
 poll();
}
async function loadEarlier(){
 if(olderController||!pagingSupported||!previewOK||!choice||!capability||busy()||!sheet.open||document.hidden)return;
 const pre=q('#terminal-output');if(!pre)return;
 const first=!historyView;
 if(!first&&(!historySnapshot||historyAtTop))return;
 const g=generation,c=choice,controller=new AbortController();
 const beforeSnapshot=historySnapshot,beforeOffset=historyOffset;
 olderController=controller;
 const lines=Math.max(1,Math.min(MAX_TERMINAL_LINES,previewLineCount()));
 const valid=data=>data.target?.choice===c.choice&&data.target?.name===(baseName||name)&&
  typeof data.target?.revision==='string'&&typeof data.text==='string'&&
  new TextEncoder().encode(data.text).length<=(Number.isInteger(data.max_bytes)?data.max_bytes:MAX_TERMINAL_BYTES);
 const unchanged=()=>g===generation&&olderController===controller&&sheet.open&&
  choice?.choice===c.choice&&q('#terminal-output')===pre&&(first?!historyView:
   historyView&&historySnapshot===beforeSnapshot&&historyOffset===beforeOffset);
 const fetchPage=size=>{
  const body={epoch:capability.epoch,choice:c.choice,offset:first?0:beforeOffset,lines:size,bytes:MAX_TERMINAL_BYTES};
  if(!first)body.snapshot=beforeSnapshot;
  return request('preview',body,controller,8000);
 };
 try{
  let data=await fetchPage(lines);
  if(!unchanged())return;
  if(!valid(data))throw Error('unavailable');
  if(typeof data.snapshot!=='string'||!Number.isInteger(data.offset)||
     typeof data.at_top!=='boolean'||typeof data.clipped!=='boolean'){
   // A bridge that predates snapshots answered with a plain tail.
   pagingSupported=false;historyPossible=false;historyView=false;historySnapshot=null;historyOffset=0;
   historyText='';historyPreview=null;
   preview=data;output=data.text;target=Object.freeze({...data.target,epoch:data.epoch});previewOK=true;
   terminalText(pre,data.text);pre._preview=data;pre.scrollTop=pre.scrollHeight;pre._scrollView=null;
   message='Earlier output is unavailable.';refreshOutput();return;
  }
  // A byte-limited page can leave no rows. Retry once with fewer rows and the
  // same snapshot position before keeping the current view unchanged.
  if(data.text===''&&data.at_top===false&&data.truncated===true&&lines>1){
   data=await fetchPage(Math.max(1,Math.floor(lines/2)));
   if(!unchanged())return;
   if(!valid(data))throw Error('unavailable');
  }
  if(target&&data.target.revision!==target.revision)throw Error('changed'); // The next poll checks the pane.
  const rebuilt=!first&&data.snapshot!==beforeSnapshot;
  if(first||rebuilt){
   terminalText(pre,data.text);pre.scrollTop=pre.scrollHeight;
  }else if(data.text){
   const top=pre.scrollTop,height=pre.scrollHeight,current=pre.textContent;
   const combined=current?data.text+'\n'+current:data.text;
   terminalText(pre,combined);
   pre.scrollTop=top+(pre.scrollHeight-height);
  }
  historyView=true;historySnapshot=data.snapshot;historyOffset=data.offset;
  historyAtTop=data.at_top;historyClipped=data.clipped;
  historyText=pre.textContent;historyPreview={...data,text:historyText};
  pre._preview=historyPreview;pre._scrollView=null;
  message='';refreshOutput();
 }catch(_){
  // A changed pane or a failed page leaves the rows already displayed.
 }finally{
  if(olderController===controller)olderController=null;
  schedulePoll();
  refreshOutput();
 }
}
function invalidate(reason){
 if(receipt&&['sending','unknown'].includes(phase)){previewOK=false;message='Pane could not be verified. Check receipt before writing again.';refreshOutput();return;}
 // A new pane can belong to another agent with the same name, so a draft can only be copied.
 stop('pane');cancelIntent();output='';preview=null;previewOK=false;target=null;phase='changed';message=hasDraft()?reason.split('.')[0]+'. Copy your draft before you discard it.':reason;render();
}
// CRLF, CR, NEL and the Unicode line/paragraph separators are one line break
// for the agent. The composer keeps the user's Enter keys as LF, while pasted
// text may carry any of these forms.
const lineEndings=value=>value.replace(/\r\n?|[\u0085\u2028\u2029]/gu,'\n');
// Question and approval answers are a single key sequence in the terminal;
// the server keeps that path one line. Claude's question editor and ordinary
// messages take several.
const answeringInTerminal=()=>!!(preview?.question||preview?.approval);
const singleLineInput=()=>answeringInTerminal()&&preview.question?.harness!=='claude';
function inputError(value,allowNewline=!singleLineInput()){
 const normalized=lineEndings(value);
 if(!allowNewline&&normalized.includes('\n'))return 'Line breaks cannot be sent. Use one line.';
 if(new TextEncoder().encode(normalized).length>4096)return 'Input exceeds 4096 bytes. Shorten the text or remove an image.';
 if(/[\p{Cc}\p{Cs}\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/u.test(normalized.replace(/\n/gu,'')))return 'Unsupported characters. Remove control characters before sending.';
 return '';
}
function validText(value,allowNewline=!singleLineInput()){return typeof value==='string'&&value.trim()&&!inputError(value,allowNewline);}
function clearAttachments(){for(const attachment of attachments)if(attachment.url)URL.revokeObjectURL(attachment.url);attachments=[];attachmentLost=choosing=false;}
const hasDraft=()=>!!(text||attachments.length||replyReference);
function dropDraft(){text='';clearAttachments();}
const draftText=()=>[lineEndings(text).replace(/\n+$/u,''),...attachments.map(attachment=>attachment.marker)].filter(Boolean).join(' ');
const inputText=(draft=draftText(),room=draft)=>{
 draft=lineEndings(draft);room=lineEndings(room);
 if(!replyReference)return draft;
 const r=replyReference.value;
 if(r.kind==='document-notes')return [r.wire,draft].filter(Boolean).join(' ');
 if(documentDraft()){
  const quote=window.OrreryConversationDocument.formatQuote(r,room);
  return quote?lineEndings(quote.prefix+draft):'';
 }
 const heading=r.agent+' · '+r.role+(r.ts?' · '+r.ts:'');
 return lineEndings('Reference: '+heading+' | Recorded message: '+r.eventId+' | Quote: '+JSON.stringify(r.text)+' | Reply: '+draft);
};
const otherChoice=question=>question?.mode==='other'?0:question?.choices.find(choice=>choice.other)?.id;
const isNotesDraft=()=>replyReference?.value?.kind==='document-notes';
function pinCard(){
 if(tab!=='conversation'||answeringInTerminal()||replyReference||modelSwitch?.holds()||voice?.conversing()||/^[\/!$>]/u.test(text.trimStart()))return null;
 const card=q('.pin-card');
 return card?.sendPins&&(card.hidden?!hasDraft():!card.draft.collapsed)?card:null;
}
const inputValid=()=>modelSwitch?.empty()&&!draftText()?true:limitSwitch()
 ?(isNotesDraft()||validText(draftText()))&&validText(inputText())&&referenceCurrent(replyReference)
 :preview?.question
 ?preview.question.draft_empty&&otherChoice(preview.question)!==undefined&&!attachments.length&&!replyReference&&validText(text)
 :!!pinCard()||(isNotesDraft()||validText(draftText()))&&validText(inputText())&&referenceCurrent(replyReference);

let questionSelection={token:null,choices:new Set()};
function refreshApproval(host,approval){
 const signature=JSON.stringify([approval.state,approval.token,approval.message,phase]);
 if(host.dataset.approval===signature)return;
 delete host.dataset.question;
 host.dataset.approval=signature;host.classList.add('reader-question-approval');host.replaceChildren();host.hidden=!canSubmit();
 if(host.hidden)return;
 host.append(make('strong','',approval.state==='terminal'?'Approval needs terminal review':'Approval needed'));
 if(approval.title)host.append(make('p','reader-question-prompt',approval.title));
 if(approval.reason)host.append(make('p','reader-approval-reason',approval.reason));
 if(approval.state==='terminal'){
  const detail=(approval.message||'').replace(/^Approval needs terminal review\s*[—-]?\s*/,'');
  if(detail)host.append(make('p','reader-approval-message',detail));
  if(tab!=='terminal'){
   const open=action('Open terminal','reader-approval-terminal',()=>{if(enabled)switchTab('terminal');});
   open.disabled=!enabled;host.append(open);
  }
  return;
 }
 if(approval.body)host.append(make('pre','reader-approval-command',approval.body));
 const blocked=!!replyReference||attachments.length;
 if(blocked)host.append(make('p','reader-approval-message','Remove the reference or attachments to answer here.'));
 const choices=make('div','reader-question-choices');
 for(const choice of approval.choices){
  const button=action(choice.label,'reader-question-choice',()=>{
   if(!canSubmit())return;
   if(preview?.approval?.token!==approval.token){message='The request changed. Nothing sent.';refreshOutput();return;}
   prepareInput(choice.id,choice);
  });
  button.dataset.choice=choice.id;button.disabled=blocked;choices.append(button);
 }
 host.append(choices);
}
function refreshQuestion(){
 const host=q('.reader-question');if(!host)return;
 const question=previewOK?preview?.question:null;
 const consent=!!question&&!preview.approval&&question.choices.some(c=>
  ['Yes, I accept','Yes, I trust this folder','Trust and continue','Yes, use my browser'].includes(c.label));
 if(consent)host.setAttribute('data-startup','');
 else host.removeAttribute?.('data-startup');
 if(previewOK&&question?.token!==questionSelection.token){
  questionSelection={token:question?.token,choices:new Set((question?.choices||[]).filter(item=>item.checked&&item.input!==true).map(item=>item.id))};
 }
 if(previewOK&&preview?.approval){refreshApproval(host,preview.approval);return;}
 const signature=JSON.stringify([question?.token,phase,[...questionSelection.choices]]);
 if(host.dataset.question===signature)return;
 host.dataset.approval='';host.classList.remove('reader-question-approval');
 host.dataset.question=signature;host.replaceChildren();host.hidden=!question||!canSubmit();
 if(host.hidden)return;
 host.classList.toggle('reader-question-approval',consent);
 host.append(make('strong','',consent?'Awaiting confirmation':'Waiting for your answer'),make('p','reader-question-prompt',question.body));
 if(question.mode==='other'){
  host.append(make('p','',question.draft_empty?'Write your answer in the message field.':'The terminal already contains an answer draft.'));
  return;
 }
 const choices=make('div','reader-question-choices');
 for(const choice of question.choices){
  if(choice.input===true){
   const label=choice.label+' · Use terminal';
   const button=make('button','terminal-button reader-question-choice reader-question-input',label);
   button.type='button';button.dataset.choice=choice.id;button.disabled=true;
   button.title=[choice.description,'Use the terminal to enter an answer.'].filter(Boolean).join(' · ');
   button.setAttribute('aria-label',label);
   choices.append(button);
   continue;
  }
  const select=()=>{
   if(preview?.question?.token!==question.token||!canSubmit())return;
   if(question.multiple){
    const checked=questionSelection.choices.delete(choice.id);
    if(!checked)questionSelection.choices.add(choice.id);
    refreshQuestion();
    if(!choice.other||checked)q('.reader-question-choice[data-choice="'+choice.id+'"]')?.focus({preventScroll:true});
    else q('#terminal-text')?.focus({preventScroll:true});
   }else if(choice.other)q('#terminal-text')?.focus({preventScroll:true});
   else prepareInput(choice.id);
  };
  const button=action(choice.label,'reader-question-choice',select);button.dataset.choice=choice.id;
  if(choice.description)button.title=choice.description;
  if(question.multiple)button.setAttribute('aria-pressed',String(questionSelection.choices.has(choice.id)));
  choices.append(button);
 }
 if(question.multiple){
  const confirm=action('Send choices','reader-question-submit',()=>preview?.question?.token===question.token&&prepareInput([...questionSelection.choices].sort((a,b)=>a-b)));
  confirm.disabled=!questionSelection.choices.size||questionSelection.choices.has(otherChoice(question));
  choices.append(confirm);
 }
 host.append(choices);
}
function inputErrorNote(){
 const note=make('p','terminal-input-error');note.id='terminal-input-error';note.setAttribute('role','status');
 note.refresh=()=>{
  const value=inputText();
  note.textContent=referenceError()||(documentDraft()&&!value?'The quote and input do not fit. Shorten or remove the quote.':inputError(value));
  note.hidden=!note.textContent;
 };note.refresh();return note;
}
function refreshAttachmentControls(){
 const add=q('#terminal-image-add'),panel=add?.closest('.reader-input-bar');
 if(!panel)return;
 panel.refreshAttachmentPicker?.();
 layoutInputBar(panel);
}
async function probeAttachments(){
 if(!target||attachmentProbeController)return;
 // A choice identifies the pane and process. Revisions alone do not change access.
 if(attachmentProbe?.choice===target.choice){
  if(attachmentProbe.done||attachmentProbe.attempt>=3||Date.now()<attachmentProbe.next)return;
 }else attachmentProbe={choice:target.choice,attempt:0,confirmed:new Set()};
 const g=generation,t=target,controller=new AbortController();attachmentProbeController=controller;
 const probe=attachmentProbe;
 probe.attempt++;

 await Promise.all(['image','file'].map(async kind=>{
  if(probe.confirmed.has(kind))return;
  try{
   const result=await request(kind,{epoch:capability.epoch,choice:t.choice,revision:t.revision,[kind]:null},controller,21000);
   if(g!==generation||controller.signal.aborted||!sheet.open||target?.choice!==t.choice||
    result.target?.choice!==t.choice||result.target?.revision!==t.revision)return;
   if(result.enabled)probe.confirmed.add(kind);
   if(result.enabled||probe.attempt===3)attachmentAccess[kind]=result.enabled===true;
   refreshAttachmentControls();
  }catch(_){
   if(g!==generation||controller.signal.aborted)return;
   // Keep verified access during transient failures. Uploads verify the pane again.
  }
 }));
 if(attachmentProbeController===controller){
  attachmentProbeController=null;
  probe.done=probe.confirmed.size===2;
  probe.next=Date.now()+1000*probe.attempt;
 }
}
function mountAttachments(panel){
 // The first verified preview and later reconnects refresh the same bar in place.
 const refresh=panel.refreshPrimary;
 if(refresh)panel.refreshPrimary=()=>{syncPastedImages();refresh();};
 syncPastedImages();
 const slot=make('div','reader-attachment-slot');
 if(slot.style)slot.style.display='contents';
 panel.append(slot);
 panel.refreshAttachments=()=>{
  slot.replaceChildren?.();
  renderAttachments(slot);
 };
 panel.refreshAttachments();
 panel.onpaste=event=>{
  const field=event.target,data=event.clipboardData;
  if(field.id!=='terminal-text'||event.defaultPrevented||!data)return;
  const files=Array.from(data.files||[]);
  if(!files.length)for(const item of Array.from(data.items||[])){
   const file=item.kind==='file'&&item.getAsFile();
   if(file)files.push(file);
  }
  const images=files.filter(f=>f.type.startsWith('image/')||!f.type&&/\.(png|jpe?g|webp)$/i.test(f.name));
  if(!images.length)return;
  event.preventDefault();
  if(!field.isConnected||field.disabled||field.readOnly)return;
  const picker=panel.querySelector('#terminal-image-file');
  const canAttach=picker&&!picker.disabled&&target&&previewOK&&!document.hidden&&
     !conversation()?.reading?.()&&pasteSync&&!pasteSync.sample?.();
  // Keep the caption even when image upload is unavailable.
  const plain=data.getData('text/plain').split(/\r\n?|\n/).filter(line=>!/^\s*file:\/\//i.test(line)).join('\n');
  if(plain){
   field.setRangeText(plain,field.selectionStart,field.selectionEnd,'end');
   field.dispatchEvent(new Event('input',{bubbles:true}));
  }
  if(canAttach)uploadAttachments(images,'photo');
 };
}
function renderAttachments(slot){
 pasteSync?.renderRecovery(slot,make,action);
 const batch=!pendingAttachmentSelection?.comment&&pendingAttachmentSelection?.batch;
 if(!attachments.length&&!batch)return;
 const list=make('div','reader-images');list.setAttribute('aria-label','Attachments');
 const imageTotal=attachments.filter(item=>item.kind==='image').length;
 let imageIndex=0;
 for(const attachment of attachments){
  const box=make('div','reader-image');
  const caption=attachment.kind==='image'?'Image '+(++imageIndex)+' of '+imageTotal:attachment.label;
  if(attachment.url&&!(attachment.paste&&pasteSync?.sample?.())){
   const image=make('img','reader-image-thumb');image.src=attachment.url;image.alt='Attached image '+imageIndex;box.append(image);
   if(attachment.paste)void pasteSync?.decorate(attachment,image);
  }else{
   const icon=make('span','reader-file-mark');icon.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-file"/></svg>';box.append(icon);
  }
  const label=make('span','reader-attachment-label',caption);label.title=caption;box.append(label);
  if(attachment.paste&&pasteSync&&!pasteSync.sample?.()){
   const notice=pasteSync.label(attachment.paste);
   if(notice){label.textContent+=' · '+notice;label.style.whiteSpace='normal';}
  }
  const remove=action('×','reader-image-remove',()=>{
   if(attachment.paste&&pasteSync)return void pasteSync.remove(attachment);
   attachments=attachments.filter(value=>value!==attachment);if(attachment.url)URL.revokeObjectURL(attachment.url);refreshAttachments();
  });
  remove.setAttribute('aria-label',attachment.kind==='image'?'Remove attached image '+imageIndex:'Remove '+caption);
  remove.disabled=!!attachmentController||!!attachment.paste?.removing||busy();box.append(remove);
  list.append(box);
 }
 if(batch)batch.rows(list);
 slot.append(list);
}
function attachmentType(file,source,access=attachmentAccess){
 const dot=file.name.lastIndexOf('.');
 const suffix=dot>0?file.name.slice(dot+1).toLowerCase():'';
 const extension=/^[a-z0-9]{1,32}$/.test(suffix)?suffix:'';
 if(access.image&&(imageTypes.includes(file.type)||!file.type&&imageExtensions.includes(extension)))return {kind:'image'};
 if(source==='file'&&access.file)return {kind:'file',format:extension};
 return null;
}
function flushAttachmentSelection(){
 const selection=pendingAttachmentSelection;
 if(!selection||selection.started||conversation()?.reading?.()||!previewOK||checkingView||document.hidden||attachmentProbeController||busy()||phase==='review')return;
 const {files,source,held,comment,batch}=selection;
 function reject(reason){
  batch.cancel();pendingAttachmentSelection=null;
  if(comment){comment.progress(null);comment.onError(reason);}
  else{message=reason;refreshAttachments();}
 }
 if(!identityVerified()||!sameAttachmentRecipient(held))return reject('Recipient changed. Choose the file again.');
 for(const file of files){
  const type=attachmentType(file,source);
  if(!type)return reject('Choose a JPEG, PNG or WebP image.');
  const limit=type.kind==='image'?10:fileLimit;
  if(!file.size||file.size>limit*1024*1024)return reject(file.name+(file.size?' exceeds '+limit+' MiB.':' is empty.'));
 }
 selection.started=true;
 return batch.start();
}
function readAttachment(file,signal){
 return new Promise((resolve,reject)=>{
  const reader=new FileReader(),cleanup=()=>signal.removeEventListener('abort',abort);
  const abort=()=>{reader.abort();cleanup();reject(Error('cancelled'));};
  reader.onload=()=>{cleanup();const url=reader.result;resolve(url.slice(url.indexOf(',')+1));};
  reader.onerror=()=>{cleanup();reject(Error('unavailable'));};
  signal.addEventListener('abort',abort,{once:true});reader.readAsDataURL(file);
 });
}
const attachmentReasons={
 image_folder_full:'This workspace already has 50 images. Remove older files before attaching another.',
 image_too_large:'Choose an image up to 10 MiB.',image_pixels_too_large:'Choose an image up to 24 megapixels.',
 image_format_unsupported:'Choose a static JPEG, PNG or WebP image.',
 image_text_too_large:'The image paths and text exceed 4096 bytes. Shorten the text or remove an image.',
 file_folder_full:'This workspace already has 50 files. Remove older files before attaching another.',
 file_too_large:'Choose a file up to '+fileLimit+' MiB.',file_empty:'Choose a file that is not empty.',
 file_format_unsupported:'This Cockpit version cannot save the file. Update Cockpit and try again.',
 file_text_too_large:'The attachment paths and text exceed 4096 bytes. Shorten the text or remove an attachment.',
};
// The Reader and the stickers name a stored file the same way.
async function storeAttachment(file,type,where,controller,prefix=relayPrefix){
 const {kind}=type,data=await readAttachment(file,controller.signal);
 const at=where();  // A resize while reading renews the revision.
 controller.progress?.(0);
 const result=await request(kind,{...at,...(file.name&&{label:file.name.slice(0,256)}),
  [kind]:kind==='image'?data:{format:type.format,data}},controller,kind==='image'?30000:90000,false,prefix).catch(error=>{
   if(!(error.status>=400&&error.status<500))throw Error('Save unconfirmed. No input sent.');
   throw Error(attachmentReasons[error.message]||'Could not save attachment. No input sent.');
  });
 if(result.enabled!==true||result.target?.choice!==at.choice||result.target?.revision!==at.revision||
  typeof result.path!=='string'||!result.path.startsWith('/'))throw Error('Save unconfirmed. No input sent.');
 return '['+kind+": '"+result.path.replaceAll("'","'\\''")+"']";
}
// A sticker has no open Reader to refresh its 30-second pane choice.
async function store(agent,prefix,controller,files,source,held,added,recipient={}){
 // A Reader polling this pane can temporarily occupy its preview. Repeat only
 // a read-only check on the same choice, never the upload or a new lookup.
 async function ask(operation,body,turn=controller){
  const read=()=>request(operation,body,turn,operation==='image'||operation==='file'?21000:10000,false,prefix);
  try{return await read();}
  catch(error){
   if(operation!=='preview'&&body?.[operation]!==null)throw error;
   if(turn!==controller||turn.signal.aborted||error.status!==503)throw error;
   await new Promise(resolve=>setTimeout(resolve,350));
   if(turn.signal.aborted)throw error;
   return read();
  }
 }
 const {epoch}=await ask('',null);
 const {targets}=await ask('targets',{epoch,name:agent});
 if(targets.length!==1)throw Error('Recipient changed.');
 const {target:{choice,revision}}=await ask('preview',{epoch,choice:targets[0].choice});
 const at={epoch,choice,revision},access={};
 if(recipient.epoch&&(recipient.epoch!==epoch||recipient.revision!==revision))throw Error('Recipient changed.');
 Object.assign(recipient,at);
 await Promise.all(['image','file'].map(async k=>{access[k]=(await ask(k,{...at,[k]:null})).enabled===true;}));
 if(!access.image&&!access.file)throw Error('Files cannot be attached to this agent now. Text still works.');
 if(!files.length)return;
 if(held+files.length>8)throw Error('Attach up to 8 items per reply.');
 const file=files[0],type=attachmentType(file,source,access);
 if(!type)throw Error('Choose a JPEG, PNG or WebP image.');
 const limit=type.kind==='image'?10:fileLimit;
 if(!file.size||file.size>limit*1024*1024)throw Error(file.size?'Limit '+limit+' MiB.':'Empty file.');
 const check=new AbortController();
 let timer,changed=false,finished=false;
 async function verify(){
  try{
   const {target}=await ask('preview',{epoch,choice},check);
   if(target.choice!==choice||target.revision!==revision)throw Error();
   if(!check.signal.aborted)timer=setTimeout(verify,10000);
  }catch{
   if(finished)return;
   changed=true;controller.abort();
  }
 }
 timer=setTimeout(verify,10000);
 try{
  const marker=await storeAttachment(file,type,()=>at,controller,prefix);
  added({marker,kind:type.kind});
 }finally{
  finished=true;clearTimeout(timer);check.abort();
  if(changed)throw Error('Recipient changed.');
 }
}
// One selection owns the original Files until each is saved or removed.
// Progress updates touch only the live row, never the composer or its caret.
function uploadBatch(files,save,added,paint){
 const jobs=files.map(file=>({file,label:file.name,progress:0,
  url:imageTypes.includes(file.type)||!file.type&&/\.(png|jpe?g|webp)$/i.test(file.name)?URL.createObjectURL(file):null}));
 let active=null,disposed=false;
 function release(job){
  clearTimeout(job.timeout);
  if(job.url)URL.revokeObjectURL(job.url);
  jobs.splice(jobs.indexOf(job),1);
 }
 function cancel(){
  disposed=true;active?.controller.abort();
  for(const job of jobs.slice())release(job);
 }
 function pause(){
  if(!active)return;
  active.controller.abort();
  for(const job of jobs){
   clearTimeout(job.timeout);
   job.error||=job===active?'Save unconfirmed. No input sent.':'Interrupted';
  }
  paint();
 }
 function update(job){
  if(!job.row)return;
  const track=job.row.querySelector('progress');
  if(track){
   if(job.progress==null)track.hidden=true;
   else{track.hidden=false;track.value=job.progress;}
  }
  const note=job.row.querySelector('.upload-note');
  note.textContent=job.error||job.note||'';
  note.hidden=!note.textContent;
 }
 function progress(job,value){
  if(disposed||job.controller.signal.aborted||active!==job)return;
  clearTimeout(job.timeout);
  job.progress=value;
  if(!(job.hintUntil>Date.now()))job.note=value==null?'Uploading':'';
  job.timeout=setTimeout(()=>{
   job.note=value===1?'Saving':'No progress';update(job);
  },value===1?1000:5000);
  update(job);
 }
 async function start(){
  if(disposed||active)return;
  const job=jobs.find(item=>!item.error);
  if(!job)return;
  active=job;job.row?.classList.remove('upload-queued');
  const controller=job.controller=new AbortController();
  controller.progress=value=>progress(job,value);
  try{
   const result=await save(job.file,controller);
   if(!controller.signal.aborted){
    added({...result,label:job.label,url:job.url});
    job.url=null;release(job);
   }
  }catch(error){
   if(!disposed&&jobs.includes(job)&&!job.error)job.error=attachmentReasons[error.message]||error.message||'Upload failed';
  }finally{
   clearTimeout(job.timeout);active=null;
   if(!disposed){paint();start();}
  }
 }
 function rows(list){
  for(const job of jobs){
   const row=job.row=make('div','reader-image upload-row');
   row.classList.toggle('upload-queued',job!==active&&!job.error);
   if(job.url){
    const image=make('img','upload-preview');image.alt='';image.src=job.url;row.append(image);
   }else{
    const icon=make('span','reader-file-mark');
    icon.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-file"/></svg>';row.append(icon);
   }
   const body=make('div','upload-body');
   body.append(make('span','upload-name',job.label));
   if(!job.error){
    const track=make('progress','upload-track');track.max=1;track.value=job.progress;
    track.setAttribute('aria-label','Upload progress');body.append(track);
   }
   const note=make('span','upload-note');note.setAttribute('role','status');body.append(note);row.append(body);
   if(job.error){
    const retry=action('Retry','upload-retry',()=>{
     if(disposed||!jobs.includes(job))return;
     job.error=job.note='';job.progress=0;paint();start();
    });
    retry.title='Retry upload';retry.setAttribute('aria-label',retry.title);row.append(retry);
   }
   const remove=action('×','reader-image-remove',()=>{
    if(disposed||!jobs.includes(job))return;
    if(active===job)job.controller.abort();
    release(job);paint();
   });
   remove.title='Remove attachment';remove.setAttribute('aria-label',remove.title);row.append(remove);
   list.append(row);update(job);
  }
 }
 function explain(){
  const job=jobs.find(item=>item.error)||jobs[0];
  if(!job)return false;
  if(!job.error&&!job.note){job.hintUntil=Date.now()+1500;job.note='Wait for upload';update(job);}
  job.row?.scrollIntoView({block:'nearest'});
  return true;
 }
 return {jobs,start,rows,cancel,explain,pause};
}
function refreshAttachments(){
 if(!sheet.open)return;
 const panel=sheet.querySelector?.('.reader-input-bar'),field=panel?.querySelector?.('#terminal-text');
 if(!field||field.disabled||field.readOnly||!panel.refreshAttachments||
    !['editing','accepted','refused'].includes(phase)){render();return;}
 panel.refreshAttachments();
 panel.refreshAttachmentPicker?.();
 panel.refreshInput();
 const status=sheet.querySelector?.('.terminal-message');if(status)status.textContent=message;
}
function uploadAttachments(files,source,comment=null,held=attachmentRecipient()){
 if(!files.length||pendingAttachmentSelection||attachmentController)return;
 if(!['editing','accepted','refused'].includes(phase)){
  comment?.onError('Attachments unavailable right now.');return;
 }
 if(!comment){
  attachmentLost=true;
  if(attachments.length+files.length>MAX_ATTACHMENTS){
   const anyFile=files.some(f=>attachmentType(f,source)?.kind==='file')||attachments.some(a=>a.kind==='file');
   message='Attach up to '+MAX_ATTACHMENTS+(anyFile?' items':' images')+' per input.';refreshAttachments();return;
  }
  if(phase!=='editing'){cancelIntent();sendFeedback?.reset();phase='editing';q('.reader-receipt')?.remove?.();}
  message='';
 }
 const selection={files,source,held,comment};
 const current=()=>pendingAttachmentSelection===selection;
 const batch=selection.batch=uploadBatch(files,async(file,controller)=>{
  const g=generation,type=attachmentType(file,source);
  const verified=()=>current()&&g===generation&&sheet.open&&!document.hidden&&target&&
   !controller.signal.aborted&&sameAttachmentRecipient(held);
  if(!type||!previewOK||!identityVerified()||!verified())throw Error('Check recipient before retrying.');
  const marker=await storeAttachment(file,type,()=>{
   if(!verified())throw Error('Recipient changed.');
   return {epoch:capability.epoch,choice:target.choice,revision:target.revision};
  },controller);
  if(!verified())throw Error('Recipient changed.');
  if(!comment){
   const draft=[draftText(),marker].filter(Boolean).join(' ');
   if(!validText(draft)||!validText(inputText(draft)))throw Error(type.kind+'_text_too_large');
  }
  return {kind:type.kind,marker,uploaded:Date.now(),...(comment?{}:{file})};
 },item=>{
  if(comment)comment.onAdded(item);
  else{
   attachments.push(item);
   if(item.kind==='image'&&item.file){item.pasteEligible=true;pasteSync?.add(item);}
  }
 },()=>{
  if(!current())return;
  if(!batch.jobs.length){pendingAttachmentSelection=null;if(!comment)attachmentLost=false;}
  if(comment)comment.progress(current()?batch:null);
  else refreshAttachments();
 });
 pendingAttachmentSelection=selection;
 if(comment){
  batch.dismiss=()=>{if(current()){batch.cancel();pendingAttachmentSelection=null;}};
  comment.progress(batch);
 }else refreshAttachments();
 return flushAttachmentSelection();
}
function currentSteerTarget(value=text){
 const agent=window.OrreryMobileAgent?.forName(name);
 if(capability?.steer!==true||!sheet.open||document.hidden||agent?.running!==true||
    agent.state!=='work'||!steerHarnesses.has(agent.harness))return null;
 const key=JSON.stringify([generation,capability.epoch,name,choice?.choice,target?.revision,selector]);
 const draft=value.replace(/\r\n/gu,'\n');
 let reason='';
 if(agent.stale)reason='Agent status is stale. Wait for a fresh update.';
 else if(!previewOK||failures||!choice||target?.choice!==choice.choice)reason='Wait for a verified terminal preview.';
 else if(preview?.question||preview?.approval)reason='Resolve the pending question or approval first.';
 else if(attachmentController||pendingAttachmentSelection||attachmentLost)reason='Wait for attachments to finish.';
 else if(!draft.trim()&&!attachments.length&&!replyReference&&!pinCard())reason='Type a message first.';
 else if(/^[\/!$>]/u.test(draft.trimStart()))reason='Send commands using Queue.';
 else if(/[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(draft.replace(/\n/gu,'')))reason='Remove unsupported control or formatting characters.';
 else if(new TextEncoder().encode(draft).length>4096)reason='Shorten the message to 4096 bytes or fewer.';
 return {key,draft,reason};
}
function makeSendOptions(primary){
 const host=make('div','terminal-send-options'),menu=make('div','terminal-send-menu');
 const toggle=action('','terminal-options-toggle',()=>{
  if(state.close(true))return;
  if(sendOptions!==state||!host.isConnected)return;
  const next=state.refresh();
  if(!next)return;
  pinned=next.key;
  menu.hidden=false;toggle.setAttribute('aria-expanded','true');
  host.closest('.reader-input-bar')?.classList.add('terminal-options-open');
  (queue.disabled?(current.disabled?toggle:current):queue).focus({preventScroll:true});
 });
 const glyph=make('span','terminal-options-chevron');glyph.setAttribute('aria-hidden','true');toggle.append(glyph);
 toggle.title='Send options';toggle.setAttribute('aria-label','Send options');toggle.setAttribute('aria-expanded','false');
 toggle.setAttribute('aria-controls','terminal-send-menu');
 menu.id='terminal-send-menu';menu.hidden=true;menu.setAttribute('role','group');menu.setAttribute('aria-label','Send options');
 let pinned='';
 const select=mode=>{
  const next=currentSteerTarget();
  const valid=sendOptions===state&&host.isConnected&&canSubmit()&&pinned&&pinned===next?.key&&
   (mode==='steer'?!next.reason:!primary.disabled);
  state.close();if(valid)prepareInput(undefined,false,mode);
 };
 const queue=action('Queue','',()=>select(null)),current=action('Current turn','',()=>select('steer'));
 const reason=make('p','terminal-steer-reason');
 reason.id='terminal-steer-reason';reason.hidden=true;
 current.setAttribute('aria-describedby',reason.id);
 toggle.setAttribute('aria-describedby',reason.id);
 menu.append(queue,current,reason);host.append(toggle,primary,menu);
 const state={
  host,
  close(restore=false){
   pinned='';if(menu.hidden)return false;
   menu.hidden=true;toggle.setAttribute('aria-expanded','false');
   host.closest('.reader-input-bar')?.classList.remove('terminal-options-open');
   if(restore&&!toggle.hidden)toggle.focus({preventScroll:true});
   return true;
  },
  refresh(){
   // A blank draft cannot pass inputValid or Current turn. Attachments
   // contribute markers to draftText and can still be queued on their own.
   const next=canSubmit()&&(draftText().trim()||pinCard())?currentSteerTarget():null;
   toggle.hidden=!next;host.hidden=toggle.hidden&&primary.hidden;
   if(pinned&&pinned!==next?.key)state.close();
   queue.disabled=primary.disabled;
   current.disabled=!next||!!next.reason;
   const explanation=next?.reason||'';
   reason.hidden=!explanation;
   if(reason.textContent!==explanation)reason.textContent=explanation;
   current.title=explanation;
   return next;
  },
 };
 host.onkeydown=event=>{
  if(event.key==='Escape'&&state.close(true)){event.preventDefault();event.stopPropagation();}
  else if(!menu.hidden&&['ArrowDown','ArrowUp'].includes(event.key)){
   const enabledOptions=[queue,current].filter(button=>!button.disabled);
   if(!enabledOptions.length)return;
   event.preventDefault();(enabledOptions.find(button=>button!==document.activeElement)||enabledOptions[0]).focus({preventScroll:true});
  }
 };
 sendOptions=state;state.refresh();return host;
}
// A touch means the picker has closed. Older browsers do not report that.
sheet.addEventListener('pointerdown',event=>{choosing=false;if(!sendOptions?.host.contains(event.target))sendOptions?.close();});
function canQueueNatively(draft){
 const harness=window.OrreryMobileAgent?.forName(name)?.harness;
 return agentWorking()&&nativeQueueHarnesses.has(harness)&&validText(draft)&&
  !/^[\/!$>]/u.test(draft.trimStart())&&!/[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(draft.replace(/\n/gu,''));
}
async function nativeQueueRequest(action,p,choice,controller){
 if(action!=='queue'&&!p.queueId)return 'refused';
 try{
  const result=await request('queue',{epoch:p.epoch,action,choice,revision:p.target.revision,text:p.text,queueId:p.queueId,inkTicket:action==='queue'?p.inkTicket:undefined},controller,6000,2);
  if(action==='queue')p.queueId=result.queueId;
  else if(result.state==='accepted'&&result.queueId!==p.queueId)return 'unknown';
  if(action==='queue'&&result.state==='refused')p.error=result.error;
  if(action==='queue')(p.pending??p).commitMs=result.commit_received_ms;
  return ['accepted','refused'].includes(result.state)?result.state:'unknown';
 }catch(error){return error.status===403?'refused':'unknown';}
}
function queuedPromptAction(p){
 const session=name,prefix=relayPrefix;
 return action=>{
  if(!sheet.open||document.hidden||name!==session||relayPrefix!==prefix||tab!=='conversation'||
     busy()||phase==='review'||phase==='unknown'||!previewOK||
     target?.epoch!==p.epoch||target.revision!==p.target.revision)return 'refused';
  return nativeQueueRequest(action,p,target.choice,new AbortController());
 };
}
function switchWith(value){
 if(modelSwitch.send(value)){
  // A call waits for the new pane and goes on there.
  if(!voice?.conversing())voice?.close();
  text='';replyReference=null;message='';
  if(['accepted','refused'].includes(phase)){cancelIntent();phase='editing';}  // That receipt was for an earlier message.
 }
 render();
}
const replyDestination=()=>JSON.stringify([generation,relayPrefix,referenceTarget(),target?.mail_instance_id,target?.mail_agent_id]);
function submitReply(event){
 if(event?.currentTarget&&event.currentTarget!==q('#terminal-review'))return;
 if(q('#terminal-text')?.value!==text)return;
 return prepareInput();
}
async function prepareInput(option,fromApproval=null,mode=null,voiceGuard=null,voiceWire=null,pins=null){
 let retry=false;
 if(pendingAttachmentSelection?.batch.explain())return;
 if(!identityVerified()||attachmentController)return;
 const card=!pins&&!fromApproval&&!voiceGuard&&option===undefined&&pinCard();
 if(card)return card.sendPins(mode);
 if(!canSubmit())return;
 if(!pins&&option===undefined&&!fromApproval&&(!preview?.question&&!preview?.approval||limitSwitch())&&mode!=='steer'&&!voiceGuard&&modelSwitch?.holds()&&(draftText()||isNotesDraft()||modelSwitch.empty())){
  if(attachments.length||isNotesDraft()){message=isNotesDraft()?'Document notes cannot go with a model switch. Send them after it.':'Files cannot go with a model switch. Send them after it.';render();return;}
  const value=inputText().trim()&&inputText();
  if(!modelSwitch.unsure(value)){switchWith(value);return;}
  retry=true; // This text may already have arrived.
 }
 // Converse goes on after a message or an answer sent by hand.
 if(!voiceGuard&&!voice?.conversing())voice?.close();
 const steer=mode==='steer';
 const steerTarget=steer?currentSteerTarget(voiceGuard?voiceWire:text):null;
 if(steer&&(!steerTarget||steerTarget.reason))return;
 if(preview?.approval&&!fromApproval)return;
 if(preview?.approval?.state==='terminal')return;
 const question=preview?.question||preview?.approval;
 const requested=Array.isArray(option)?option:[option];
 const selected=question?.choices.filter(item=>requested.includes(item.id)&&!item.other)||[];
 if(!target||!choice||!previewOK||(!pins&&!steer&&!selected.length&&!question?.choices?.some(item=>item.other)&&!inputValid()))return;
 if(question&&(attachments.length||replyReference))return;
 const other=otherChoice(question);
 let chosen=selected.length?(question.multiple?selected.map(item=>item.id):selected[0].id):other;
 if(question?.multiple&&other!==0&&!selected.length)chosen=[...new Set([...questionSelection.choices,other])].sort((a,b)=>a-b);
 const answer=question?{token:question.token,choice:chosen}:null;
 if(phase==='refused'){cancelIntent();sendFeedback?.reset();}
 composer=false;
 clearTimeout(pollTimer);previewController?.abort();previewController=null;
 let draft=question?(selected.length?selected.map(item=>item.label).join(' · '):preview?.approval?(question.choices.find(item=>item.id===option)?.label||''):text):voiceWire??inputText();
 const held=inputText(),typed=text,destination=replyDestination();
 const expanded=steer&&!!(pins||attachments.length||replyReference||draft!==draft.trim()||/[\r\n]/u.test(typed));
 if(steer){
  draft=voiceWire??inputText([steerTarget.draft,...attachments.map(a=>a.marker)].filter(Boolean).join(' '));
  draft=draft.replace(/\r\n/gu,'\n');
 }
 const g=generation,t=target,reference=pins?null:replyReference,controller=new AbortController();operationController=controller;phase='preparing';render();
 let reconnect=false;
 try{
  let pasted;
  if(attachments.some(a=>a.paste)){
   if(!pasteSync||pins?.positions)throw Error('changed');
   const notes=pins?.batch?.notes||reference?.value?.notes||[];
   const ids=notes.flatMap(n=>n.ink?.items?.map(a=>a.uid).filter(Boolean)||[]);
   const upload=(file,type={kind:'image'})=>storeAttachment(file,type,()=>{
    if(controller.signal.aborted||g!==generation||!identityVerified()||target!==t)throw Error('changed');
    return {epoch:capability.epoch,choice:t.choice,revision:t.revision};
   },controller);
   pasted=await pasteSync.prepare(draft,upload,ids,notes.reduce((count,n)=>count+
     (n.attachments?.length||0)+(n.ink||n.imageVersion||n.visual?1:0),0),pins?.bundle);
   if(pasted.formatted){
    const encoded=await encodeNotes(pasted.formatted,'',file=>upload(file,{kind:'file',format:'txt'}));
    if(encoded.error||!pasted.unchanged())throw Error('changed');
    pasted.wire=encoded.wire;
   }
   draft=pasted.wire;
   if(!validText(draft)||g!==generation||controller.signal.aborted)throw Error('changed');
  }
  // A paste bundle has no wire text until its notes and original markers are resolved.
  if(steer){
   if(expanded&&/^[/>]/u.test(draft.trimStart()))draft='Review:\n'+draft;
   if(!validText(draft)||/^[\/!$>]/u.test(draft.trimStart())||/[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(draft.replace(/\n/gu,''))){
    phase='editing';message='Current turn requires a safe message within 4096 bytes. Draft kept.';render();return;
   }
  }
  const data=await request('prepare',{epoch:capability.epoch,choice:t.choice,revision:t.revision,text:draft,
   ...(answer?{question:answer}:{}),...(steer?{mode}:{})},controller,8000,expanded?2:steer);
  if(g!==generation||!sheet.open||document.hidden)return;
  if(data.state!=='prepared'||data.text!==draft||data.mode!==(steer?mode:undefined)||data.expires_in!==30||data.target?.revision!==t.revision||data.target?.choice!==t.choice||data.target?.name!==(baseName||name))throw Error('unavailable');
  // Retain the ordinary receipt for notes on readers without Steer support.
  const queueCapability=!voiceGuard&&!steer&&!answer&&(!pins||capability?.steer===true)&&canQueueNatively(draft)&&
   await request('queue',{epoch:data.epoch,action:'capability'},controller,2500,2).catch(()=>null);
  if(g!==generation||!sheet.open||document.hidden)return;
  if(pins?.checkStickers&&!await pins.checkStickers(controller.signal))throw Error('changed');
  if(g!==generation||controller.signal.aborted||!sheet.open||document.hidden)return;
  const prompt=preview?.question||preview?.approval;
  if(!previewOK||!identityVerified()||destination!==replyDestination()||data.epoch!==t.epoch||
     reference!==replyReference||!referenceCurrent(reference)||pins&&!pins.isCurrent()||
     text!==typed||inputText()!==held||question?.token!==prompt?.token||
     choice?.choice!==t.choice||data.target.pane_label!==choice.pane_label||hasPanePicker()&&!choice.pane_label)
   throw Error('changed');
  const pasteTicket=pasted&&await pasted.claim();
  if(pasted&&(!pasted.unchanged()||g!==generation||controller.signal.aborted||!identityVerified()||
     destination!==replyDestination()||text!==typed||held!==inputText()||pins&&!pins.isCurrent()))throw Error('changed');
  preparedReference=reference;prepared=Object.freeze({...data,pasted,pasteTicket,pins,retry,expanded,typed,held,approvalTell:Boolean(fromApproval?.tell||fromApproval?.other),question:Boolean(answer),keepText:!!selected.length,nativeQueue:queueCapability?.native_queue===true,target:Object.freeze({...data.target})});
  reviewUntil=Date.now()+data.expires_in*1000;receipt=null;phase='review';message='';
  if(voiceGuard){
   if(voiceGuard())return prepared;
   cancelIntent();phase='editing';render();return;
  }
  if(!retry)return await send();
  render();
  const identity=prepared;expiryTimer=setTimeout(()=>{if(prepared!==identity||document.hidden)return;cancelIntent();phase='editing';message='Resend expired. Try again.';render();},data.expires_in*1000);
 }catch(error){if(g===generation&&sheet.open){
  prepared=null;phase='editing';message=expanded?'Could not verify expanded Steer. Check terminal support. Draft kept.':question?'The request could not be verified. Nothing sent.':error.message==='changed'?'Draft or recipient changed. Nothing sent.':'Could not verify the input or pane. Nothing sent.';
  reconnect=!(voiceGuard&&steer);render();
 }}
 finally{if(g===generation&&operationController===controller){operationController=null;if(reconnect)poll(true,true);else schedulePoll();}}
}
async function send(voiceSend=false){
 if(!identityVerified()||phase!=='review'||!prepared||!previewOK)return;
 const steer=prepared.mode==='steer',steerTarget=steer?currentSteerTarget(voiceSend===true?prepared.text:text):null;
 if(steer&&(!steerTarget||steerTarget.reason||text!==prepared.typed||inputText()!==prepared.held)){
  cancelIntent();phase='editing';message='Current turn is no longer available.';render();return;
 }
 if(prepared.pasted&&!prepared.pasted.unchanged()||!referenceCurrent(preparedReference)){cancelIntent();phase='editing';message='';render();return;}
 if(Date.now()>=reviewUntil||prepared.epoch!==target?.epoch||
    prepared.target.choice!==target.choice||prepared.target.revision!==target.revision){
  cancelIntent();phase='editing';message='Pane changed. Check the pane and try again.';render();return;
 }
 if(prepared.retry){
  const value=prepared.text,valid=modelSwitch?.holds()&&modelSwitch.unsure(value)&&inputText()===value;
  cancelIntent();phase='editing';
  if(valid)switchWith(value);else{message='Draft or recipient changed. Nothing sent.';render();}
  return;
 }
 const pins=prepared.pins;
 if(pins){
  const {key,batch}=pins;
  const api=window.OrreryMobileDocComments;
  const stale=api.expiredAttachment({notes:batch.notes,attachments});
  const pending={epoch:prepared.epoch,intent:prepared.intent,revision:prepared.target.revision,mode:prepared.mode,nativeQueue:prepared.nativeQueue,positions:pins.positions};
  const saved={...batch,pending};
  if(stale||!pins.isCurrent()||batch.pending||!api.writeDraft(key,saved,false)){
   cancelIntent();phase='editing';message=stale||'Draft changed or storage unavailable. Nothing sent.';render();conversation()?.refreshPins();return;
  }
  pins.savedVersion=saved.version;
 }
 sendFeedback?.begin(q('#terminal-review'));
 const box=q('#terminal-text')?.getBoundingClientRect();
 const origin=box&&{top:box.top,right:box.right,width:box.width};
 const plain=lineEndings(text).replace(/\n+$/u,'');
 const display=pins?{direct:true,text:prepared.text,attachments:[...attachments,...pins.cropPreviews]}:{choice:prepared.target.choice,direct:true,text:steer||voiceSend===true?attachments.reduceRight((all,{marker})=>all.slice(0,-marker.length-1),prepared.text):inputText(plain,isNotesDraft()?plain:draftText()),attachments:attachments.map(({kind,label,file,marker})=>({kind,label,file,marker}))};
 if(prepared.pasted?.previews.length){
  display.text=prepared.pasted.formatted?.body??prepared.text;
  display.attachments.push(...prepared.pasted.previews);
 }
 const draft={text,reference:replyReference,attachments:attachments.map(({url,...attachment})=>attachment)};
 const p={pins,expanded:prepared.expanded,pasted:prepared.pasted,inkTicket:prepared.pasteTicket||pins?.inkTicket||preparedReference?.value?.inkTicket,epoch:prepared.epoch,intent:prepared.intent,confirmation:prepared.confirmation,target:prepared.target,
  text:prepared.text,mode:prepared.mode,voiceSend:voiceSend===true,converse:voiceSend!==true&&!!voice?.conversing(),nativeQueue:prepared.nativeQueue,origin,at:Date.now(),display,draft,pending:null,question:prepared.question,
  approvalTell:prepared.approvalTell};
 prepared.pasted?.pending();
 if(!prepared.keepText)dropDraft();
 prepared=null;preparedReference=replyReference=null;receipt=p;
 clearTimeout(expiryTimer);clearTimeout(pollTimer);previewController?.abort();previewController=null;
 const g=generation,controller=new AbortController();operationController=controller;phase='sending';message='';
 let commitStarted=false;
 try{
  render();
  if(history&&tab==='conversation'&&!p.question)p.pending=conversation()?.beginPending(p.text,origin,p.display);
  commitStarted=true;
  if(p.nativeQueue){
   // Queue uses the same verified pane and text.
   // Retire the unused normal intent so it cannot be committed afterward.
   request('cancel',{epoch:p.epoch,intent:p.intent},new AbortController(),2000).catch(()=>{});
   const result=await nativeQueueRequest('queue',p,p.target.choice,controller);
   if(g!==generation||!sheet.open||document.hidden)return;
   phase=result;showSendReceipt(p);return;
  }
  const result=await request('commit',{epoch:p.epoch,intent:p.intent,confirmation:p.confirmation,inkTicket:p.inkTicket},controller,7000,p.expanded?2:p.mode==='steer');
  if(g!==generation||!sheet.open||document.hidden)return;
  if(result.intent!==p.intent||result.mode!==p.mode||result.target?.revision!==p.target.revision)throw Error('unavailable');
  // A status lookup must never dispatch. Only the original, pre-paste
  // refusal can switch the prepared text to the same verified pane.
  const harness=window.OrreryMobileAgent?.forName(name)?.harness;
  if(steer&&!p.expanded&&result.state==='refused'&&(result.error==='steer-turn-ended'||
     result.error==='steer-unavailable'&&steerHarnesses.has(harness)&&harness!=='hermes')&&
     result.target.choice===p.target.choice&&p.epoch===target?.epoch&&p.target.choice===target.choice&&
     p.target.revision===target.revision&&identityVerified()&&previewOK&&!preview?.question&&!preview?.approval){
   const support=await request('queue',{epoch:p.epoch,action:'capability'},controller,2500,2).catch(()=>null);
   if(g!==generation||!sheet.open||document.hidden)return;
   if(!support?.native_queue||support.epoch!==p.epoch||!identityVerified()||!previewOK||
      target?.epoch!==p.epoch||target.choice!==p.target.choice||target.revision!==p.target.revision||
      preview?.question||preview?.approval){
    p.error=result.error;phase='refused';showSendReceipt(p);return;
   }
   p.fallback=result.error!=='steer-turn-ended';
   if(p.fallback)p.queueNotice=harness==='claude'?"Couldn't interrupt · Queued":"Couldn't interrupt. Queued for after this turn.";
   p.nativeQueue=true;
   const queued=await nativeQueueRequest('queue',p,p.target.choice,controller);
   if(g!==generation||!sheet.open||document.hidden)return;
   phase=queued;showSendReceipt(p);return;
  }
  (p.pending??p).commitMs=result.commit_received_ms;
  p.error=result.error;
  phase=result.state==='accepted'?'accepted':result.state==='refused'||result.state==='cancelled'||result.state==='expired'?'refused':'unknown';
  showSendReceipt(p);
 }catch(_){if(g===generation&&sheet.open){phase=commitStarted?'unknown':'refused';showSendReceipt(p);}}
 finally{if(g===generation){operationController=null;if(!document.hidden&&sheet.open)poll();}}
}
function settlePins(key,intent,state,version){
 const api=window.OrreryMobileDocComments,batch=api.readDraft(key);
 if(batch.pending?.intent!==intent||version!==undefined&&batch.version!==version)return;
 if(state==='accepted'){
  const ids=batch.pending.positions;
  const notes=ids?batch.notes.flatMap(n=>!ids.includes(n.id)?[n]:
   n.ink||n.attachments?.length?[{...n,comment:''}]:[]):[];
  api.writeDraft(key,{...batch,notes,pending:undefined});
 }
 else if(['refused','cancelled','expired'].includes(state)){
  delete batch.pending;api.writeDraft(key,batch);
 }
 conversation()?.refreshPins();
}
const canCheckPins=pending=>!pending.nativeQueue&&pending.epoch===capability?.epoch;
function restorePins(key,pending){
 if(key!==pinKey())return;
 if(canCheckPins(pending))return conversation()?.refreshPins();
 if(phase==='unknown'&&receipt?.pins?.key===key&&receipt.intent===pending.intent){
  phase='editing';receipt=null;render();
 }
 settlePins(key,pending.intent,'cancelled');
}
let checkedPinIntent=null;
async function checkPins(key,pending,report,automatic=false){
 if(automatic){
  // One lookup per open, never race a send in this window.
  if(!pending.intent||!pending.revision||receipt?.intent===pending.intent||checkedPinIntent===pending.intent||
     !enabled||document.hidden||key!==pinKey()||!canCheckPins(pending))return;
  checkedPinIntent=pending.intent;
 }
 if(phase==='unknown'&&receipt?.pins?.key===key&&receipt.intent===pending.intent&&!pending.nativeQueue)return status();
 if(key!==pinKey()||pending.nativeQueue||pending.epoch!==capability?.epoch)return report('Check the terminal. Nothing was sent again.');
 try{
  const version=window.OrreryMobileDocComments.readDraft(key).version;
  if(automatic&&!version)return;
  const result=await request('status',{epoch:pending.epoch,intent:pending.intent},new AbortController(),8000,pending.mode==='steer');
  if(key!==pinKey()||result.intent!==pending.intent||result.target?.name!==(baseName||name)||
     result.target.revision!==pending.revision||result.mode!==pending.mode)throw Error();
  if(automatic&&result.state!=='accepted')return;
  if(!['accepted','refused','expired','cancelled'].includes(result.state))throw Error();
  settlePins(key,pending.intent,result.state,version);
 }catch(_){if(!automatic)report('Receipt unavailable. Check the terminal.');}
}
function showSendReceipt(p){
 p.pasted?.settle(phase);
 if(p.pins)settlePins(p.pins.key,p.intent,phase,p.pins.savedVersion);
 const accepted=phase==='accepted';
 if(accepted&&p.inkTicket)window.dispatchEvent(new CustomEvent('ink-taken',{detail:p.inkTicket}));
 const rv=p.draft?.reference?.value;
 if(accepted&&rv?.storageKey){
  window.OrreryMobileDocComments?.removeStoredIds?.(rv.storageKey,rv.sentIds);
 }
 if(accepted&&p.approvalTell){tab='terminal';composer=true;document.activeElement?.blur?.();}
 else if(accepted&&history){tab='conversation';composer=false;}
 if(phase==='refused'&&p.draft){
  text=p.draft.text;replyReference=p.draft.reference;
  attachments=p.draft.attachments.map(attachment=>({...attachment,url:attachment.file&&attachment.kind==='image'?URL.createObjectURL(attachment.file):null}));
 }
 render();
 if(accepted&&p.approvalTell)setTimeout(()=>q('#terminal-text')?.focus({preventScroll:true}),0);
 if(history){
  const reader=conversation();
  const queueable=nativeQueueHarnesses.has(window.OrreryMobileAgent?.forName(name)?.harness);
  const queueAction=accepted&&p.nativeQueue&&p.fallback!==false&&queueable?queuedPromptAction(p):null;
  if(accepted&&p.pending&&queueable&&!p.mode&&!p.question&&agentWorking()&&!queueAction&&
     (p.draft.reference||p.text.includes('\n')))p.pending.queueHint=true;
  // The verified record remains authoritative. The local copy only shows
  // this send while terminal confirmation and the matching record arrive.
  if(p.pending)reader?.finishPending(p.pending,accepted,queueAction);
  else if(accepted&&!p.question)reader?.addPending(p.text,p.origin,p.display,p.at,queueAction,p.commitMs);
  if(accepted&&p.converse&&p.pending){reader.voiceTyped(p.pending);voice.follow(p.pending);}
  if(accepted)window.OrreryReaderReplyMotion?.acknowledge(q('.reader-bar h2'));
 }
 if(phase!=='unknown'){p.display=null;p.draft=null;}
 if(accepted)scheduleReceiptDismissal();
}
function scheduleReceiptDismissal(){
 clearTimeout(receiptTimer);
 const shown=receipt;
 receiptTimer=setTimeout(()=>{
  if(!sheet.open||phase!=='accepted'||receipt!==shown)return;
  receipt=null;phase='editing';sendFeedback?.reset();render();
 },3000);
}
async function status(){
 if(!receipt||operationController)return;const g=generation,p=receipt,controller=new AbortController();operationController=controller;
 try{const result=await request('status',{epoch:p.epoch,intent:p.intent},controller,8000,p.mode==='steer');
  if(g!==generation||!sheet.open)return;
  if(result.intent!==p.intent||result.mode!==p.mode||result.target?.revision!==p.target.revision)throw Error('unavailable');
  p.error=result.error;
  phase=result.state==='accepted'?'accepted':result.state==='refused'||result.state==='cancelled'||result.state==='expired'?'refused':'unknown';
  showSendReceipt(p);
 }catch(_){if(g===generation&&sheet.open){message='Receipt unavailable. Input was not sent again.';render();}}
 finally{if(g===generation)operationController=null;}
}
function standaloneReaderBounds(){
 const v=standaloneViewport,layoutTop=window.scrollY+(v.offsetTop||0);
 const reportedTop=v.pageTop,pageTop=Number.isFinite(reportedTop)?reportedTop:layoutTop;
 // The two origins can update separately. The higher rectangle edge keeps
 // the dock above the keyboard while one reading is stale.
 return {height:v.height||innerHeight,scale:v.scale||1,top:Math.max(0,Math.min(pageTop,layoutTop)),
  disagrees:Math.abs(pageTop-layoutTop)>1};
}
function checkReaderViewport(){
 if(readerViewportFrame||readerViewportFramesLeft===0)return;
 readerViewportFrame=requestAnimationFrame(()=>{
  readerViewportFrame=0;
  if(!sheet.open||!history)return;
  readerViewportFramesLeft--;
  const next=standaloneReaderBounds();
  if(next.top!==readerBounds.top||next.height!==readerBounds.height||next.scale!==readerBounds.scale)resizeSheet();
  else if(next.disagrees)checkReaderViewport();
 });
}
function resizeSheet(){
 if(!sheet.open||document.documentElement.hasAttribute('data-workspace-compose-overlay'))return;
 const v=window.visualViewport,bounds=history&&standaloneViewport?standaloneReaderBounds():null;
 const h=bounds?.height||v?.height||innerHeight;
 sheet.style.height=(history?h:Math.min(1040,Math.max(120,h-(h<610?8:12))))+'px';sheet.style.maxHeight=(history?h:Math.max(120,h-8))+'px';
 if(bounds){
  const root=document.documentElement;
  if(root.clientWidth!==readerWidth){readerWidth=root.clientWidth;readerRestHeight=0;}
  const unzoomedHeight=h*bounds.scale;
  readerRestHeight=Math.max(readerRestHeight,root.clientHeight,unzoomedHeight);
  sheet.style.top=bounds.top+'px';
  sheet.style.removeProperty('bottom');
  sheet.setAttribute('data-reader-viewport','');
  sheet.toggleAttribute('data-reader-keyboard',unzoomedHeight+2<readerRestHeight);
  readerBounds=bounds;
  // Values may settle between frames without another viewport event.
  checkReaderViewport();
 }else{
  if(standaloneViewport){
   sheet.style.removeProperty('top');
   sheet.removeAttribute('data-reader-viewport');
   sheet.removeAttribute('data-reader-keyboard');
  }
  sheet.style.bottom=Math.max(0,innerHeight-h-(v?.offsetTop||0))+'px';
 }
 sheet.classList.toggle('terminal-keyboard',h<610);
 refreshOutput();
}
function resizeSheetFromViewport(){
 if(standaloneViewport)readerViewportFramesLeft=READER_VIEWPORT_MAX_FRAMES;
 resizeSheet();
}
window.visualViewport?.addEventListener('resize',resizeSheetFromViewport);
window.visualViewport?.addEventListener('scroll',resizeSheetFromViewport);
window.addEventListener('resize',resizeSheetFromViewport);
function dismissLayer(){
 const voices=q(':is(.reading-menu:popover-open,.reader-tools:popover-open)');
 if(voices){voices.hidePopover();return true;}
 const quote=q('.reader-reference-body[open]');
 if(quote){quote.open=false;return true;}
 if(sendOptions?.close(true))return true;
 if(closeDetailAtRest?.())return true;
 if(sessionControls?.close())return true;
 if(voice?.closeDetails?.())return true;
 if(q('.reader-attachment-sources:not([hidden])')){q('#terminal-image-add').click();return true;}
 if(conversation()?.dismissPreview?.())return true;
 const findClose=q('.conversation-find.open .conversation-find-close');
 if(findClose){findClose.click();return true;}
 if(composer){composer=false;sheet.focus({preventScroll:true});return true;}
 return false;
}
// Refresh panes keeps the reader on the view it was pressed in; only the pane
// picker moves to the terminal.
function refreshPanes(){if(busy()||phase==='unknown')return;window.OrreryMobileComposer?.fold();composer=false;return list();}
function changePane(){if(busy()||phase==='unknown')return;tab='terminal';return refreshPanes();}
const refreshLabel=()=>phase==='changed'&&hasDraft()?'Discard draft and refresh':'Refresh panes';
function paneButton(label,cls='',press=changePane){const b=action(label,'terminal-pane-button '+cls,press);b.disabled=busy()||phase==='unknown';return b;}
let closeDetailAtRest=null;
// What dismissLayer() can close, so Back has one entry for each.
function layers(){return sheet.querySelectorAll('.reader-reference-body[open],.conversation-find.open,.conversation-record-bar:not([hidden]),.reader-attachment-sources:not([hidden]),.terminal-send-menu:not([hidden]),.reader-detail[data-open],.voice-dock[data-open],.conversation-preview,.doc-comment-popover:not([hidden]):not(.video-comment:not([data-editing])),.doc-comment-sheet-backdrop,:is(.reading-menu:popover-open,.reader-tools:popover-open)').length;}
/* A scrubber the reader can drag or step with the keyboard. The value is sent
   once, on release (pointerup/Enter), never on every intermediate stop. */
function scrubberInput(track, {levels, index, onChange, onCommit}) {
 if (!Array.isArray(levels) || levels.length < 2) return null;
 const count = levels.length;
 let current = Number.isInteger(index) && index >= 0 && index < count ? index : null;
 const fill = track.querySelector('.reader-scrubber-fill');
 const thumb = track.querySelector('.reader-scrubber-thumb');
 const paint = () => {
  const position = current === null ? 0 : current / (count - 1) * 100;
  track.style.setProperty('--scrubber-pos', position + '%');
  if (fill) fill.style.width = (current === null ? 0 : position) + '%';
  if (thumb) thumb.classList.toggle('is-off', current === null);
  track.setAttribute('aria-valuemin', '1');
  track.setAttribute('aria-valuemax', String(count));
  track.setAttribute('aria-valuetext', current === null ? 'Not set' : levels[current]);
  if (current === null) track.removeAttribute('aria-valuenow');
  else track.setAttribute('aria-valuenow', String(current + 1));
  if (onChange) onChange(current === null ? null : levels[current]);
 };
 const choose = clientX => {
  const box = track.getBoundingClientRect();
  if (!box.width) return;
  const ratio = Math.min(1, Math.max(0, (clientX - box.left) / box.width));
  current = Math.round(ratio * (count - 1));
  paint();
 };
 const commit = () => { if (current !== null && onCommit) onCommit(levels[current]); };
 track.tabIndex = 0;
 track.removeAttribute('aria-disabled');
 track.addEventListener('pointerdown', event => {
  if (event.button !== 0) return;
  track.setPointerCapture?.(event.pointerId);
  track.scrubPointerId=event.pointerId;
  choose(event.clientX);
  event.preventDefault();
 });
 track.addEventListener('pointermove', event => {
  if (track.hasPointerCapture?.(event.pointerId)) choose(event.clientX);
 });
 track.addEventListener('pointerup', event => {
  if (track.hasPointerCapture?.(event.pointerId)) track.releasePointerCapture(event.pointerId);
  commit();
 });
 track.addEventListener('keydown', event => {
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
   event.preventDefault();
   const next = (current === null ? 0 : current) + (event.key === 'ArrowRight' ? 1 : -1);
   current = Math.min(count - 1, Math.max(0, next));
   paint();
  } else if (event.key === 'Enter' || event.key === ' ') {
   event.preventDefault();
   commit();
  }
 });
 paint();
 return {setValue:value => {current = levels.indexOf(value); paint();}};
}
// The sheet's outside tap is wired once, at load. The bar is rebuilt on every
// render, so a listener added per bar would stack up and the oldest would close
// a detail that is no longer on screen.
function closeAnyOpenDetail(){
 const open=sheet.querySelector('.reader-detail[data-open]');if(!open)return false;
 open.removeAttribute('data-open');
 for(const line of sheet.querySelectorAll('.reader-summary[aria-expanded=true]'))line.setAttribute('aria-expanded','false');
 return true;
}
sheet.addEventListener('click',event=>{
 const open=sheet.querySelector('.reader-detail[data-open]');if(!open)return;
 if(open.contains(event.target))return;
 const line=sheet.querySelector('.reader-summary');
 if(line&&line.contains(event.target))return;
 if(!closeDetailAtRest?.())closeAnyOpenDetail();
});
// A redraw can replace the bar while the Reader waits for a choice.
let effortTurn=null,permissionTurn=null;
const rosterDeadline=()=>Date.now()+45000;
const settingsOwner=a=>JSON.stringify([name,relayPrefix,capability?.epoch,currentIncarnation(),
 a?.mail_instance_id,a?.mail_agent_id,a?.agent_id,a?.model,a?.harness,a?.running]);
function settingsWarning(text){
 clearTimeout(readerToast._hide);readerToast.textContent=text;readerToast.classList.add('on');
}
function pendingPermissions(key,a){
 const turn=permissionTurn;
 if(!turn&&cutoff?.agent===key){
  const source=window.OrreryMobileProfile.rosterObservation();
  // A fresh roster can briefly omit the restarting agent.
  if(a.name===key&&source?.status==='available'&&source.observed_at>=cutoff.after){
   cutoff=null;
   try{sessionStorage.removeItem(cutoffKey);}catch(_){}
  }else return {...a,computer_use:null,browser_mode:null,browser_use:null,
   computer_use_reason:'Checking roster…',browser_use_reason:'Checking roster…'};
 }
 if(!turn||key!==name)return a;
 if(turn.owner!==settingsOwner(a)||Object.entries(turn.values).every(([k,v])=>a[k]===v)){
  permissionTurn=null;return a;
 }
 if(Date.now()>=turn.until){
  permissionTurn=null;settingsWarning('Permissions could not be confirmed. Showing the last roster.');return a;
 }
 const row={...a,...turn.values};
 if('computer_use' in turn.values)row.computer_use_reason='Checking roster…';
 if('browser_mode' in turn.values){
  row.browser_use=row.browser_mode!=='off';
  row.browser_use_reason='Checking roster…';
 }
 return row;
}
function checkingSettings(){
 if(cutoff&&(restoreView?.agent||name)===cutoff.agent&&Date.now()<cutoff.until)return 'local';
 if(!permissionTurn&&!effortTurn?.until)return;
 // Also expire on failed snapshot requests, when render() did not run.
 const badges=sheet.querySelector('.reader-permissions');
 if(permissionTurn&&badges)window.OrreryMobileProfile.paintPermissions(badges);
 sheet.querySelector('.reader-summary')?.refreshEffort?.();
 if(permissionTurn||effortTurn?.until)return relayPrefix?'peer':'local';
}
function wireRuntime(runtime,detail,toast,trigger){
 if(runtime.dataset.wired)return;
 runtime.dataset.wired='true';
 const profile=window.OrreryMobileProfile;
 const agent=()=>profile?.agent?.(name)||null;
 const value=text=>typeof text==='string'&&text?text:'';
 // The desktop card shows these rows as an icon and a value, with the name in
 // the tooltip; the phone follows it instead of printing a label column.
 const icon=id=>{
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  // The shared sprite draws with stroke only; without .mobile-icon the
  // shapes fill black and read as solid squares at 14px.
  svg.setAttribute('class','mobile-icon reader-detail-icon');svg.setAttribute('aria-hidden','true');
  const use=document.createElementNS('http://www.w3.org/2000/svg','use');
  use.setAttribute('href','#icon-'+id);svg.append(use);return svg;
 };
 const row=(id,label,body)=>{
  const r=make('div','reader-detail-row');r.setAttribute('role','group');
  r.setAttribute('aria-label',label);r.title=label;r.append(icon(id),body);return r;
 };
 const changing='Changing effort…';
 const finishEffort=()=>{
  effortTurn=null;
  if(toast.textContent===changing)toast.classList.remove('on');
 };
 runtime.refreshEffort=(force=false)=>{
  const recorded=agent()||{};
  if(effortTurn){
   // When undoing an in-flight choice the old snapshot already matches.
   // Wait for the intervening level, or reconcile at the deadline.
   if(recorded.effort!==effortTurn.value)effortTurn.undo=false;
   if(effortTurn.owner!==settingsOwner(recorded))finishEffort();
   else if(effortTurn.sent&&recorded.effort===effortTurn.value&&
           (effortTurn.undo?Date.now()>=effortTurn.until:effortTurn.until||recorded.effort!==effortTurn.before))finishEffort();
   else if(Date.now()>=effortTurn.until){
    finishEffort();settingsWarning('Effort could not be confirmed. Showing the last roster.');
   }else return;
  }
  const box=detail.querySelector('.reader-effort');
  if(!box||(!force&&box.querySelector('.reader-detail-word').textContent===value(recorded.effort)&&
            box.dataset.speed===speedMark(recorded)))return;
  const track=box.querySelector('.reader-scrubber');
  if(track.scrubPointerId!=null&&track.hasPointerCapture?.(track.scrubPointerId))return;
  const focused=box.contains(document.activeElement)&&document.activeElement;
  const next=effortRow(recorded);
  box.replaceWith(next);
  if(focused)next.querySelector(focused.matches('.reader-speed')?'.reader-speed':'.reader-scrubber')?.focus({preventScroll:true});
 };
 const speedKnown=a=>a?.speed==='fast'||a?.speed==='standard';
 const speedMark=a=>a?.speed_live===true?(speedKnown(a)?a.speed:'?'):'';
 let speedBusy=false;
 const applySpeed=async()=>{
  const who=name,relay=relayPrefix,epoch=capability?.epoch,owner=settingsOwner(agent());
  const redraw=()=>sheet.querySelector('.reader-summary')?.refreshEffort?.(true);
  speedBusy=true;redraw();
  try{
   if(!speedKnown(agent())){
    // Fast ?: wait for the next read of the roster before choosing; never send a guess.
    const read=()=>profile.rosterObservation()?.observed_at,seen=read(),until=Date.now()+8000;
    void profile.refreshPermissions();
    while(!speedKnown(agent())&&(relay||read()===seen)&&Date.now()<until)
     await new Promise(done=>setTimeout(done,200));
    if(!speedKnown(agent()))throw new Error('The current speed could not be read, so nothing was sent.');
   }
   if(!epoch||settingsOwner(agent())!==owner)throw new Error('The agent changed. Nothing was sent.');
   const speed=agent().speed==='fast'?'standard':'fast';
   const view=await request('session',{epoch,action:'view',name:baseName||who,...sessionIdentity()},new AbortController(),15000,false,relay);
   if(!view?.ticket)throw new Error(view?.error||'unavailable');
   const result=await request('session',{epoch,action:'speed',ticket:view.ticket,value:speed},new AbortController(),240000,false,relay);
   if(result?.ok!==true)throw new Error(result?.error||'unavailable');
   say((speed==='fast'?'Fast':'Standard speed')+' requested. Applies from the next reply.',4000);
   await profile.refreshPermissions();
  }catch(error){
   settingsWarning(error?.message||'Speed was not changed. Try again.');
  }finally{speedBusy=false;redraw();}
 };
 const speedButton=agentRow=>{
  const button=make('button','reader-speed');button.type='button';
  button.setAttribute('aria-pressed',speedKnown(agentRow)?String(agentRow.speed==='fast'):'mixed');
  button.title='Fast may use more of your usage limit.';
  button.innerHTML='<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2 4 14h7l-1 8 10-13h-7z"/></svg>';
  button.append(speedKnown(agentRow)?' Fast':' Fast ?');
  button.disabled=speedBusy;
  // The press redraws this row at once, so the sheet would take it for a tap outside the panel.
  button.onclick=event=>{event.stopPropagation();void applySpeed();};
  return button;
 };
 const applyEffort=async value=>{
  const turn={value,before:agent()?.effort,owner:settingsOwner(agent())},who=name,relay=relayPrefix,epoch=capability?.epoch;
  turn.undo=effortTurn?.sent&&value===turn.before;
  effortTurn=turn;
  detail.querySelector('.reader-effort .reader-detail-word').textContent=value;
  clearTimeout(toast._hide);toast.textContent=changing;toast.classList.add('on');
  try{
   if(!epoch)throw new Error('unavailable');
   // The Cockpit waits up to 12 s for a slow roster, then says so itself.
   const view=await request('session',{epoch,action:'view',name:baseName||who,...sessionIdentity()},new AbortController(),15000,false,relay);
   if(effortTurn!==turn)return;  // A later choice replaced this one before it was sent.
   if(!view?.ticket)throw new Error(view?.error||'unavailable');
   turn.sent=true;
   const result=await request('session',{epoch,action:'effort',
     ticket:view.ticket,value},new AbortController(),240000,false,relay);
   if(result?.ok!==true)throw new Error(result?.error||'unavailable');
   if(effortTurn!==turn)return;
   if(!result.pending&&result.value!=null&&result.value!==value)
    throw new Error('Effort was not applied. Check the current level.');
   turn.until=rosterDeadline();
   void profile.refreshPermissions();
  }catch(error){
   if(effortTurn!==turn)return;
   finishEffort();
   clearTimeout(toast._hide);toast.classList.add('on');toast.textContent=error?.message||'Effort was not changed. Try again.';
  }
  // Keep the choice labelled as changing until the roster confirms it.
  sheet.querySelector('.reader-summary')?.refreshEffort?.(true);
 };
 const effortRow=agentRow=>{
  if(effortTurn?.owner===settingsOwner(agentRow)&&agentRow.efforts?.includes(effortTurn.value))
   agentRow={...agentRow,effort:effortTurn.value,effort_index:agentRow.efforts.indexOf(effortTurn.value)};
  const effort=value(agentRow.effort);
  if(agentRow.effort_unavailable==='unsupported'||agentRow.effort_unavailable==='unreported')
   return make('span','reader-detail-word',agentRow.effort_unavailable==='unsupported'
    ?'This model has no selectable effort.':'Effort choices are unavailable for this model.');
  const count=Number.isInteger(agentRow.effort_count)&&agentRow.effort_count>1?agentRow.effort_count:null;
  const index=effort&&Number.isInteger(agentRow.effort_index)&&agentRow.effort_index>=0?agentRow.effort_index:null;
  const box=make('span','reader-effort');
  box.dataset.speed=speedMark(agentRow);
  // A scrubber, not a set of boxes: one stop per level the model offers, the
  // recorded level under the thumb. MIT: SmoothUI Scrubber (smoothui.dev) —
  // same track/fill/capsule shape, its 150ms cubic-bezier and 250ms spring.
  const track=make('span','reader-scrubber');
  track.setAttribute('role','slider');track.setAttribute('aria-label','Effort');
  // Claude / Codex publish only a count; draw their detents from it.
  const levels=Array.isArray(agentRow.efforts)&&agentRow.efforts.length?agentRow.efforts:
    (count?Array.from({length:count},(_,i)=>String(i)):[]);
  if(count&&levels.length>1){
   track.setAttribute('aria-valuemin','1');track.setAttribute('aria-valuemax',String(levels.length));
   const ticks=make('span','reader-scrubber-ticks');
   for(let i=1;i<levels.length;i++){const tick=make('i');tick.style.left=((i-0.5)/(levels.length-1)*100)+'%';ticks.append(tick);}
   const fill=make('span','reader-scrubber-fill');
   const thumb=make('span','reader-scrubber-thumb');
   track.append(fill,ticks,thumb);
   box.append(track,make('span','reader-detail-word',effort));
   const live=agentRow.effort_live===true&&enabled&&capability?.session_controls===true&&identityVerified();
   if(agentRow.speed_live===true&&agentRow.harness==='codex'&&enabled&&capability?.session_speed===true&&identityVerified())
    box.append(speedButton(agentRow));
   if(live&&(agentRow.harness==='claude'||agentRow.harness==='antigravity'))
    box.append(make('span','reader-effort-note','Also changes your default effort.'));
   if(live){
    scrubberInput(track,{levels,index,onCommit:applyEffort});
   }else{
    track.setAttribute('aria-disabled','true');
    track.title='This harness uses its launch effort only.';
    if(index!==null){
      track.setAttribute('aria-valuenow',String(index+1));
      track.setAttribute('aria-valuetext',effort);
    }
    const position=index===null?0:index/(levels.length-1)*100;
    track.style.setProperty('--scrubber-pos',position+'%');
    fill.style.width=position+'%';
    if(index===null)thumb.classList.add('is-off');
   }
  }else{
   track.classList.add('is-empty');
   box.append(track,make('span','reader-detail-word',effort));
   return box;
  }
  return box;
 };
 const contextRow=agentRow=>{
  const remaining=profile?.contextRemaining?.(agentRow);
  if(!Number.isFinite(remaining))return null;
  const used=100-remaining;
  const meter=make('span','reader-context-meter');meter.setAttribute('role','meter');
  meter.setAttribute('aria-valuemin','0');meter.setAttribute('aria-valuemax','100');
  meter.setAttribute('aria-valuenow',used);meter.setAttribute('aria-label','Context used');
  meter.title='Context used: '+used+'%';
  const fill=make('i');fill.style.width=used+'%';meter.append(fill);
  const box=make('span','reader-detail-context');box.append(meter,make('b','',used+'% used'));
  return box;
 };
 const decodeRow=agentRow=>{
  const tps=agentRow.running===true&&typeof agentRow.decode_tps==='number'&&Number.isFinite(agentRow.decode_tps)&&agentRow.decode_tps>0?agentRow.decode_tps:null;
  if(tps===null)return null;
  const average=typeof agentRow.decode_avg_tps==='number'&&Number.isFinite(agentRow.decode_avg_tps)&&agentRow.decode_avg_tps>0?Math.round(agentRow.decode_avg_tps):null;
  const body=make('span','reader-detail-value','~'+Math.round(tps)+' tok/s'+(average===null?'':' · avg '+average));
  if(agentRow.decode_active!==true)body.classList.add('dim');
  return row('working','Decode',body);
 };
 runtime.refreshDecode=agentRow=>{
  if(!detail.hasAttribute('data-open'))return;
  const rows=detail.querySelector('.reader-detail-rows');
  const current=rows.querySelector('[aria-label="Decode"]');
  const next=decodeRow(agentRow);
  if(current?.isEqualNode(next))return;
  current?.remove();
  if(next)rows.insertBefore(next,rows.querySelector('.reader-detail-permission')?.parentElement||null);
 };
 const permissionRow=(label,iconId,current,reason)=>{
  const waiting=busy()||phase==='review'||phase==='unknown';
  const changeable=identityVerified()&&enabled&&capability?.session_controls===true&&typeof sessionControls?.open==='function'&&!waiting;
  const body=make('span','reader-detail-permission');
  const scope=current==='Off'?'. '+profile.offHelp:'';
  const description=label+': '+current+scope;
  if(changeable){
   const button=make('button','reader-detail-change');button.type='button';
   button.setAttribute('aria-label',description+(scope?' ':'. ')+'Change in session controls.');
   button.title=description;
   button.append(make('span','reader-detail-value',current),make('span','reader-detail-chev','›'));
   // Closing first and then failing to open leaves the reader with nothing.
   button.onclick=()=>{if(sessionControls.open())closeDetail();};
   body.append(button);
  }else{
   const shown=make('span','reader-detail-value',current);shown.setAttribute('aria-disabled','true');
   // A row that cannot open anything is not drawn as a control.
   if(waiting)shown.title=label+' cannot change while this session waits for approval.';
   body.append(shown);
  }
  if(reason){const why=make('span','reader-detail-reason',reason);why.title=reason;body.append(why);}
  return row(iconId,scope&&!changeable?description:label,body);
 };
 const build=()=>{
  const agentRow=pendingPermissions(name,agent()||{});
  const display=value(agentRow.model_display)||value(agentRow.model);
  const raw=value(agentRow.model);
  const harness=profile?.harness?.(agentRow.harness)||'';
  const role=value(agentRow.role)||value(agentRow.annot?.role);
  detail.replaceChildren();
  const head=make('div','reader-detail-head');
  const closeButton=make('button','reader-detail-close','×');closeButton.type='button';
  closeButton.setAttribute('aria-label','Close agent details');closeButton.onclick=()=>closeDetail(true);
  head.append(make('strong','',name),closeButton);detail.append(head);
  const rows=make('div','reader-detail-rows');
  if(role)rows.append(row('agents','Role',make('span','reader-detail-value reader-detail-role',role)));
  if(display){
   const shown=make(modelSwitch&&canSwitchModel()?'button':'span','reader-detail-value',display);
   if(shown.localName==='button'){
    shown.type='button';shown.className='reader-detail-change';shown.title='Switch model';shown.append(make('span','reader-detail-chev','›'));
    shown.onclick=()=>{closeDetail();pickModel();};
   }
   rows.append(row('launch-model','Model',shown));
  }
  if(raw&&raw!==display){
   const id=make('span','reader-detail-value mono',raw);id.title=raw;
   rows.append(row('file','Model id',id));
  }
  if(harness)rows.append(row('terminal','Harness',make('span','reader-detail-value',harness)));
  if(value(agentRow.effort)||Number.isInteger(agentRow.effort_count)||agentRow.effort_unavailable)
   rows.append(row('tune','Effort',effortRow(agentRow)));
  const context=contextRow(agentRow);if(context)rows.append(row('activity','Context',context));
  const decode=decodeRow(agentRow);if(decode)rows.append(decode);
  if(agentRow.running===true||agentRow.computer_use_reason||agentRow.browser_use_reason){
   const computer=Object.hasOwn({off:1,view:1,control:1},agentRow.computer_use)?agentRow.computer_use:null;
   rows.append(permissionRow('Computer use','launch-computer',
    {off:'Off',view:'View',control:'Control'}[computer]||'Unknown',value(agentRow.computer_use_reason)));
   const browser=profile?.browser?.(agentRow.browser_mode)||(typeof agentRow.browser_use==='boolean'?(agentRow.browser_use?'On':'Off'):'Unknown');
   rows.append(permissionRow('Browser use','launch-browser',browser,value(agentRow.browser_use_reason)));
   if(computer==='off'||browser==='Off')rows.append(make('p','reader-detail-note',profile.offHelp));
  }
  detail.append(rows);
 };
 let shownModel=null;
 runtime.refreshDetail=(model=shownModel,permissionsChanged=false)=>{
  const changed=permissionsChanged||shownModel!==null&&shownModel!==model;shownModel=model;
  if(!changed||!detail.hasAttribute('data-open'))return;
  const held=detail.contains(document.activeElement);build();
  if(held)detail.focus({preventScroll:true});
 };
 const closeDetail=(focus=false)=>{
  if(!detail.hasAttribute('data-open'))return false;
  detail.removeAttribute('data-open');runtime.setAttribute('aria-expanded','false');
  clearTimeout(toast._hide);toast.classList.remove('on');
  // Let the fade finish before the panel leaves the accessibility tree.
  clearTimeout(detail._hide);detail._hide=setTimeout(()=>{
   if(!detail.hasAttribute('data-open'))detail.hidden=true;},220);
  if(focus&&trigger.isConnected)trigger.focus({preventScroll:true});
  return true;
 };
 const openDetail=()=>{
  build();clearTimeout(detail._hide);detail.hidden=false;
  // A forced reflow starts the transition from its hidden state; rAF is
  // throttled to zero in a headless window, so it cannot be the trigger.
  void detail.offsetWidth;detail.setAttribute('data-open','');
  runtime.setAttribute('aria-expanded','true');
  // Focus the panel, not the ×: a programmatic focus on a button draws its
  // ring on open, and the ring belongs to keyboard navigation.
  detail.focus({preventScroll:true});
 };
 closeDetailAtRest=closeDetail;
 // A hold copies the id the panel shows. The chip carries only the outcome:
 // printing the id again would duplicate the row and cut off on narrow phones.
 const say=(text,ms=1600)=>{
  toast.textContent=text;toast.classList.add('on');
  clearTimeout(toast._hide);toast._hide=setTimeout(()=>toast.classList.remove('on'),ms);
 };
 const copyRaw=async()=>{
  const raw=value((agent()||{}).model);
  if(!raw)return;
  try{
   await navigator.clipboard.writeText(raw);say('Copied');
  }catch(_error){
   // Older iOS webviews only allow the selection-based copy.
   const area=document.createElement('textarea');area.value=raw;area.setAttribute('readonly','');
   area.style.cssText='position:fixed;top:-1000px;opacity:0';
   document.body.append(area);area.select();
   const ok=document.execCommand&&document.execCommand('copy');area.remove();
   say(ok?'Copied':'Copy failed');
  }
 };
 let pressed=false,pressTimer=0;
 trigger.addEventListener('pointerdown',()=>{
  pressed=false;clearTimeout(pressTimer);
  pressTimer=setTimeout(()=>{pressed=true;},450);
 });
 for(const type of ['pointerup','pointerleave','pointercancel'])trigger.addEventListener(type,()=>clearTimeout(pressTimer));
 runtime.addEventListener('click',()=>{
  // The release after a hold is the gesture the clipboard needs.
  if(pressed){pressed=false;void copyRaw();return;}
  detail.hasAttribute('data-open')?closeDetail():openDetail();
 });
 runtime.addEventListener('keydown',event=>{
  if(event.key==='Enter'||event.key===' '){
   if(event.target!==runtime)return;
   event.preventDefault();detail.hasAttribute('data-open')?closeDetail():openDetail();return;
  }
  if(event.key!=='Escape'||!detail.hasAttribute('data-open'))return;
  event.preventDefault();event.stopPropagation();closeDetail(true);
 });
 detail.addEventListener('keydown',event=>{
  if(event.key!=='Escape'||!detail.hasAttribute('data-open'))return;
  event.preventDefault();event.stopPropagation();closeDetail(true);
 });
}
function readerBar(){
 const bar=make('div','reader-bar'),who=make('div','reader-person'),portrait=make('img');portrait.src=window.AGENTSTACK_DEMO.portraitURL(name);portrait.alt='';window.AGENTSTACK_DEMO.attachPortraitFallback?.(portrait,name,()=>{portrait.remove();});
 const shortName=baseName||name;
 const initials=make('span','reader-initials',shortName.slice(0,2)),title=make('h2','',shortName);title.id='terminal-title';title.title=name;
 // Permission marks sit under the name so they never take its width.
 const label=make('div','reader-name'),permissions=make('div','reader-permissions');permissions.dataset.agent=name;permissions.hidden=true;
 if(remoteMachine&&window.OrreryNetworkCore?.machineBadgeNode){
  const badge=window.OrreryNetworkCore.machineBadgeNode(remoteMachine,false);
  badge.classList.add('reader-machine-badge');
  const meta=make('div','reader-title-row');meta.append(badge,permissions);
  label.append(title,meta);
 }else if(remoteMachine){
  const badge=node('span','machine-badge reader-machine-badge',(remoteMachine.emoji?remoteMachine.emoji+' ':'')+(remoteMachine.name||remoteMachine.slug));
  badge.title=remoteMachine.name||remoteMachine.slug;
  if(remoteMachine.color)badge.style.color=remoteMachine.color;
  const meta=make('div','reader-title-row');meta.append(badge,permissions);
  label.append(title,meta);
 }else{
  label.append(title,permissions);
 }
 who.append(initials,portrait,label,make('span','reader-state'));bar.append(who);
 // A row, not a button: the bar's icon targets keep their own 44px contract,
 // while this full-width line is a 44px-tall press target of its own.
 const runtime=make('div','reader-summary');runtime.dataset.agent=name;runtime.hidden=true;
 runtime.setAttribute('role','button');runtime.tabIndex=0;
 runtime.setAttribute('aria-expanded','false');runtime.setAttribute('aria-controls','reader-detail');
 runtime.setAttribute('aria-haspopup','dialog');
 runtime.title='Agent details. Hold to copy the model id.';
 const detail=make('div','reader-detail');detail.id='reader-detail';detail.hidden=true;
 detail.setAttribute('role','dialog');detail.setAttribute('aria-label','Agent details');detail.tabIndex=-1;
 const toast=readerToast;
 const profile=window.OrreryMobileProfile;
 permissions.refreshDetail=()=>runtime.refreshDetail?.(undefined,true);
 profile?.paintPermissions?.(permissions);
 if(identityVerified()&&enabled&&capability?.session_controls===true&&profile){
  sessionControls?.enhance(permissions,profile.paintPermissions,{
   settingsOwner:()=>settingsOwner(profile.agent(name)),
   name:baseName||name, identity:sessionIdentity(), epoch:capability?.epoch,
   resume:capability.session_resume===true,
   inputBusy:busy()||phase==='review'||phase==='unknown',
   refresh:(action,change,owner)=>{
    if(change?.value!==undefined&&owner===settingsOwner(profile.agent(name))){
     const values=change.action==='permissions'?{...change.value}:{[change.action]:change.value};
     permissionTurn={values,owner,until:rosterDeadline()};
     profile.paintPermissions(sheet.querySelector('.reader-permissions')||permissions);
    }
    void profile.refreshPermissions();conversation()?.refreshActivity?.();
    if(action==='resume'){if(hasDraft())invalidate('Session resumed.');else void list();}
   },
  });
 }
 const icons={conversation:['Conversation','M3 4h6l3 2 3-2h6v15h-6l-3 2-3-2H3z M12 6v15'],terminal:['Terminal','m5 7 5 5-5 5 M13 17h6'],close:['Close Conversation','m6 6 12 12 M18 6 6 18']};
 const tools=make('div','reader-tools');
 const owner=pane?.parent||window;
 const phone=owner.document.body.matches('[data-phone-shell],.tablet-layout')&&!pane?.sticker&&!!tools.showPopover;
 bar.toggleAttribute('data-compact',phone);
 if(phone){
  if(!pane){
   title.setAttribute('aria-label',shortName);
   window.OrreryPeople.fitNames.observe(title);
  }
  title.tabIndex=0;title.title=runtime.title;title.setAttribute('role','button');
  title.onclick=e=>{e.stopPropagation();runtime.click();};
  title.onkeydown=e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();title.click();}};
 }
 for(const value of ['conversation','terminal','close']){
  if(value==='terminal'&&(!enabled||noTerminal()))continue;
  const finds=value==='conversation'&&tab===value&&conversation()?.findBox?.();
  const [label,path]=finds?['Find in conversation','m21 21-4.3-4.3M19 11a8 8 0 1 1-16 0 8 8 0 0 1 16 0']:icons[value],b=action('','reader-icon '+(value==='close'?'terminal-close':''),()=>value==='close'?(tab==='conversation'&&conversation()?.dismissPreview?.()?undefined:close()):value===tab&&finds?conversation().find():switchTab(value));b.setAttribute('aria-label',label);b.title=label;
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg'),line=document.createElementNS('http://www.w3.org/2000/svg','path');svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');line.setAttribute('d',path);svg.append(line);b.append(svg);
  if(value==='close'&&pane&&!pane.sticker){
   b.id='close-pane';b.title='Close pane';b.setAttribute('aria-label','Close pane for');
   b.setAttribute('aria-labelledby','close-pane terminal-title');
   const cross=document.createElementNS(svg.namespaceURI,'use');
   cross.setAttribute('href','#icon-close');svg.append(cross);
  }
  if(['conversation','terminal'].includes(value)){b.dataset.tab=value;b.setAttribute('aria-pressed',String(tab===value));b.disabled=busy();}
  if(phone&&value==='close'){
   line.setAttribute('d','M15 5l-7 7 7 7');bar.prepend(b);
  }else if(phone||value==='terminal'&&tab==='conversation'&&tools.showPopover)tools.append(b);
  else bar.append(b);
  if(finds)bar.append(finds);
 }
 const bell=window.OrreryMobilePush?.button(name);
 if(bell){
  const row=profile?.agent?.(name);
  const unavailable=remoteMachine&&(!row?.presence_observed||row.directory_stale||!row.act_state||!ref(row));
  bell.disabled=busy()||!!unavailable;
  if(unavailable)bell.title='Notifications unavailable. Check connection and sharing.';
  tools.append(bell);
 }
 if(!pane){
  const add=window.OrreryMobileWorkspace?.readerEntry(name,selector);
  if(add)(phone?bar:tools).append(add);
 }else if(phone&&pane.add){
  const add=action('＋','reader-icon reader-add',pane.add);
  add.setAttribute('aria-label','Add agents');bar.append(add);
 }
 if(!tools.showPopover){
  for(const tool of Array.from(tools.children))bar.insertBefore(tool,bar.lastElementChild);
 }else if(tools.childElementCount||tab==='conversation'){
  const more=action('•••','reader-icon reader-more',null);
  more.title='More actions';more.setAttribute('aria-label',more.title);
  tools.id='reader-tools';tools.setAttribute('popover','auto');
  more.setAttribute('popovertarget',tools.id);
  for(const tool of tools.children){
   const label=tool===bell?'Notifications':tool.dataset.tab?tool.title:'Workspace';
   tool.append(make('span','',label));
   if(!tool.title)tool.title=label;
  }
  const tablet=phone&&owner.document.body.classList.contains('tablet-layout');
  if(tablet){
   const usage=action('Usage','reader-icon usage-card',()=>owner.OrreryUsage.open(more));
   usage.append(make('span','provider-grid'));
   tools.append(usage);
   for(const [id,text] of [['model-open','Machine resources'],['mobile-theme','Theme']]){
    const target=owner.document.getElementById(id);
    if(target)tools.append(action(text,'reader-icon',()=>target.click()));
   }
  }
  if(phone&&pane?.alongside)tools.append(action('Graph and agent panes','reader-icon',pane.alongside));
  let sound;
  if(tab==='conversation'&&(!phone||tablet||pane)){
   const label=make('label','reader-icon');
   sound=make('input');
   sound.type='checkbox';sound.id='penWheelSound';
   sound.onchange=()=>{try{localStorage.setItem('orrery.pen.sound',sound.checked?'1':'0');}catch{sound.checked=false;}};
   label.append(sound,make('span','','Pen wheel sound'));tools.append(label);
  }
  tools.ontoggle=()=>{
   if(tablet&&tools.matches(':popover-open')){
    owner.OrreryUsage?.summary(tools.querySelector('.provider-grid'));
   }
   if(sound)try{sound.checked=localStorage.getItem('orrery.pen.sound')!=='0';}catch{}
   window.OrreryMobileBack?.sync();
  };
  tools.addEventListener('click',e=>{if(e.target.closest('button')&&tools.matches(':popover-open'))tools.hidePopover();},true);
  if(phone)bar.append(more);else bar.insertBefore(more,bar.lastElementChild);bar.append(tools);
 }
 // The summary is a pressable line under the name; its detail hangs from it.
 bar.append(runtime);sheet.prepend(bar,detail,toast);wireRuntime(runtime,detail,toast,phone?title:runtime);
 // Paint after the bar is in the dialog so the sheet learns it has a second line.
 window.OrreryMobileProfile?.paintRuntime?.(runtime);
 queueMicrotask(()=>{conversation()?.refreshActivity?.();refreshOutput();});
}
window.addEventListener('storage',e=>{
 if(e.key&&e.key!=='orrery.pen.sound')return;
 const sound=document.getElementById('penWheelSound');
 if(sound)sound.checked=e.newValue!=='0';
});
function fitInput(field,animate=false){
 if(readerMotion){readerMotion.fit(field,animate);return;}
 field.style.height='44px';field.style.height=Math.min(120,Math.max(44,field.scrollHeight))+'px';
}
function layoutInputBar(panel){
 if(!panel.isConnected)return;
 const field=panel.querySelector('#terminal-text');
 if(field&&field._inputWidth!==field.clientWidth){field._inputWidth=field.clientWidth;fitInput(field);}
 const space=Math.ceil(panel.getBoundingClientRect().height)+12+'px';
 if(sheet.style.getPropertyValue('--reader-input-space')!==space){sheet.style.setProperty('--reader-input-space',space);refreshOutput();}
}
function attachmentPicker(panel,row,available){
 const sources=make('div','reader-attachment-sources');sources.id='reader-attachment-sources';sources.hidden=true;
 sources.setAttribute('role','group');sources.setAttribute('aria-label','Choose an attachment source');
 const add=action('','reader-image-add',()=>show(sources.hidden,true));add.id='terminal-image-add';
 add.title='Attach';add.setAttribute('aria-label','Attach');add.setAttribute('aria-controls',sources.id);
 add.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-attachment"/></svg>';
 function show(open,focus=false){
  sources.hidden=!open;add.setAttribute('aria-expanded',String(open));
  if(focus)(open?sources.querySelector('label:not([hidden]) input:enabled'):add)?.focus({preventScroll:true});
  layoutInputBar(panel);
 }
 const choices={};
 for(const [kind,id] of [['photo','terminal-image-file'],['file','terminal-file-image']]){
  const label=make('label','icon-button');
  label.htmlFor=id;
  label.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-'+kind+'"/></svg>';
  // Keep the native chooser's original input through Reader redraws.
  const input=activePicker?.input.id===id?activePicker.input:make('input');
  input.type='file';input.id=id;input.multiple=true;
  input.onclick=()=>{
   if(conversation()?.reading?.())return false;
   choosing=true;activePicker={input,held:attachmentRecipient()};
  };
  input.onchange=()=>{
   if(activePicker&&activePicker.input!==input)return;
   const held=activePicker?.held;
   activePicker=null;choosing=false;
   const files=Array.from(input.files);
   input.value='';
   if(!input.isConnected&&!held)return;
   if(input.isConnected)show(false,document.activeElement!==q('#terminal-text'));
   if(!files.length||!target||!held&&conversation()?.reading?.())return;
   // A native picker can deliver its selection while the pane is being reverified.
   uploadAttachments(files,kind,null,held||attachmentRecipient());
  };
  input.oncancel=()=>{if(activePicker?.input===input)activePicker=null;choosing=false;show(false,true);};
  choices[kind]={input,label};label.append(input);sources.append(label);
 }
 let mic,call;
 panel.placeCall=()=>{
  // Dictation stays beside Send. Only Call yields its spot to a draft.
  const move=!!call&&!!draftText().trim()&&!add.hidden&&!add.disabled;
  if(call&&move===(call.parentNode===sources))return;
  add.title=move?'Attach or start call':'Attach';
  add.setAttribute('aria-label',add.title);
  sources.setAttribute('aria-label',move?'Attachments and call':'Choose an attachment source');
  if(call){
   (move?sources:mic).append(call);
   call.hidden=!move; // Only refreshPrimary may offer Call in the send slot.
  }
 };
 panel.voiceControl=(node,active)=>{
  sources.querySelector('.voice-call')?.remove();
  mic=node;call=mic.querySelector('.voice-call');
  if(active&&!sources.hidden)show(false);
  panel.placeCall();if(panel.isConnected)panel.refreshPrimary?.();
 };
 panel.refreshAttachmentPicker=()=>{
  const {image,file}=attachmentAccess;
  add.hidden=!image&&!file;
  add.disabled=!available||!previewOK||!!attachmentController||!!pendingAttachmentSelection||attachments.length>=MAX_ATTACHMENTS;
  panel.placeCall();
  if(add.hidden||add.disabled){sources.hidden=true;add.setAttribute('aria-expanded','false');}
  choices.photo.label.hidden=!image;choices.photo.input.accept=imageTypes.join(',');
  if(file)choices.file.input.removeAttribute('accept');
  else choices.file.input.accept=imageExtensions.map(format=>'.'+format).join(',');
  for(const [choice,description] of [[choices.photo,'Choose a photo'],[choices.file,file?'Choose a file':'Choose an image from files']]){
   choice.input.disabled=add.disabled||choice.label.hidden;
   choice.label.title=description;choice.input.setAttribute('aria-label',description);
  }
 };
 panel.addEventListener('keydown',event=>{
  if(event.key==='Escape'&&!sources.hidden){event.preventDefault();show(false,true);}
 });
 panel.addEventListener('focusout',event=>{
  if(!sources.hidden&&!sources.contains(event.target)&&event.relatedTarget&&!panel.contains(event.relatedTarget))show(false);
 });
 add.setAttribute('aria-expanded','false');panel.refreshAttachmentPicker();panel.append(sources);row.append(add);
}
const KEY_BUTTONS=[['up','Move up'],['down','Move down'],['left','Move left'],['right','Move right'],
 ['enter','Enter'],['esc','Escape']];
const KEY_PATHS={up:'M12 19V5M6 11l6-6 6 6',down:'M12 5v14M6 13l6 6 6-6',
 left:'M19 12H5M11 6l-6 6 6 6',right:'M5 12h14M13 6l6 6-6 6',
 enter:'M20 5v7a4 4 0 0 1-4 4H5M9 12l-4 4 4 4'};
function keyIcon(name){
 const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
 svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');svg.setAttribute('focusable','false');
 path.setAttribute('d',KEY_PATHS[name]);path.setAttribute('fill','none');path.setAttribute('stroke','currentColor');
 path.setAttribute('stroke-width','2');path.setAttribute('stroke-linecap','round');path.setAttribute('stroke-linejoin','round');
 svg.append(path);return svg;
}
const keysUsable=()=>previewOK&&!!target&&!!preview?.target?.revision&&!!choice&&!busy()&&!keyBusy&&['editing','accepted','refused'].includes(phase);
function refreshKeys(){for(const button of sheet.querySelectorAll('.terminal-key'))button.disabled=!keysUsable();}
function terminalKeys(){
 if(!enabled)return null;
 const row=make('div','terminal-keys');row.setAttribute('role','group');row.setAttribute('aria-label','Terminal keys');
 const usable=keysUsable();
 for(const [key,label] of KEY_BUTTONS){
  const text=key==='esc';
  const button=make('button','terminal-key'+(text?' is-text':''));button.type='button';button.dataset.key=key;
  if(text)button.textContent='Esc';else button.append(keyIcon(key));
  button.title=label;button.setAttribute('aria-label',label);button.disabled=!usable;
  button.onclick=()=>sendKey(key);row.append(button);
 }
 return row;
}
async function sendKey(key){
 if(!identityVerified()||!enabled||!previewOK||!target||!choice||busy()||keyBusy)return;
 const controller=new AbortController(),g=generation,revision=preview.target.revision,chosen=target.choice,operation=++keyOperation;
 keyBusy=key;render();
 try{
  const value=await request('keys',{epoch:capability.epoch,choice:chosen,revision,key},controller,7000);
  if(g!==generation||!sheet.open||document.hidden)return;
  if(value.target?.choice!==chosen||value.target?.revision!==revision||value.key!==key)throw Error('unavailable');
  message=value.state==='accepted'?'':value.state==='unknown'?'Key result unknown. Check the terminal.':'Key was not sent.';
 }catch(error){if(g===generation)message=error.message==='input_command_mismatch'?
  'Enter blocked. Check the selected command and the text in the terminal.':'Key was not sent.';}
 finally{if(keyOperation===operation)keyBusy='';if(g===generation){render();previewController?.abort();previewController=null;clearTimeout(pollTimer);poll(true);}}
}
async function interrupt(){
 // One press is one interrupt. The button is disabled before the request so a
 // double tap cannot send the Escape twice; the backend verifies the same
 // pane revision the keys use, never a raw Escape.
 const chosen=choice;
 if(!identityVerified()||!enabled||!previewOK||!target||!chosen||busy()||keyBusy||stopBusy||phase==='review'||!agentWorking())return;
 const controller=new AbortController(),g=generation,revision=target.revision;
 stopBusy=true;message='';refreshOutput();
 try{
  const value=await request('interrupt',{epoch:capability.epoch,choice:chosen.choice,revision},controller,7000);
  if(g!==generation||!sheet.open||document.hidden)return;
  if(value.target?.choice!==chosen.choice||value.target?.revision!==revision)throw Error('unavailable');
  message=value.state==='accepted'?'Interrupted':value.state==='unknown'?'Could not confirm interruption. Check the terminal.':'Interrupt was not sent.';
  if(value.state==='accepted')window.OrreryMobileAgents?.refresh?.();
 }catch(_){if(g===generation)message='Interrupt was not sent.';}
 finally{stopBusy=false;if(g===generation){render();schedulePoll(true);}}
}
function readerInputBar(){
 const panel=make('div','reader-composer reader-input-bar'+(phase==='review'?' reader-review':''));panel.setAttribute('role','region');panel.setAttribute('aria-label',phase==='review'?'Check resend':'Write input');
 let receiptBox=null;
 panel.classList.toggle('has-reference',!!replyReference);
 const destination=make('div','reader-input-destination');
 panel.refreshDestination=()=>{
  destination.replaceChildren();
  const shown=phase==='review'?prepared.target:choice;
  if(phase==='changed'||!shown&&phase!=='loading'){
   destination.append(paneButton(refreshLabel(),'reader-pane-recovery',refreshPanes));
  }else if(shown&&hasPanePicker()){
   const label=shown.pane_label;
   const picker=paneButton(label+' ⌄','reader-input-target');
   picker.setAttribute('aria-label','Change pane for '+name+' · '+label);
   destination.append(picker);
  }
  layoutInputBar(panel);
 };
 panel.refreshDestination();
 panel.append(destination);
 const keys=tab==='terminal'?terminalKeys():null;if(keys)panel.append(keys);
 const questionHost=make('section','reader-question');questionHost.hidden=true;questionHost.setAttribute('aria-label','Question');panel.append(questionHost);
 if(replyReference&&phase!=='review'){
  const r=replyReference.value,card=make('section','reader-reference-card');card.setAttribute('aria-label','Reply reference');
  const at=new Date(r.ts),clock=Number.isFinite(at.getTime())?at.toLocaleTimeString('en-GB',{hour:'2-digit',minute:'2-digit'}):'';
  const isNotes=r.kind==='document-notes';
  const detail=isNotes?r.path+' · '+r.notes.length+' note'+(r.notes.length===1?'':'s')+(r.bundleMarker?' (file)':''):
   documentDraft()?[r.path,r.heading,r.shortened?'Quote shortened':''].filter(Boolean).join(' · '):
   r.agent+' · Selected text'+(clock?' · '+clock:'');
  const label=make('div','reader-reference-label',detail);label.title=detail;
  const remove=action('×','reader-reference-remove',()=>{
   replyReference=null;render();q('#terminal-text')?.focus({preventScroll:true});
  });remove.setAttribute('aria-label',isNotes?'Remove document notes':'Remove reference');remove.disabled=busy();
  const body=isNotes?card:make('details','reader-reference-body');
  if(!isNotes){
   const summary=make('summary','reader-reference-summary',documentDraft()?r.path.split('/').pop():r.text);
   summary.title='Reply reference';
   body.append(summary);card.append(body);
   body.ontoggle=()=>window.OrreryMobileBack?.sync();
  }
  body.append(label);
  if(!isNotes&&documentDraft()){
   const edit=make('textarea','reader-reference-edit');edit.rows=3;edit.value=r.text;edit.disabled=busy();
   edit.setAttribute('aria-label','Document quote');
   edit.oninput=()=>{
    replyReference={...replyReference,value:{...replyReference.value,text:edit.value}};
    panel.refreshInput?.();
   };
   body.append(edit);
  }else if(!isNotes){
   body.append(make('blockquote','reader-reference-quote',r.text));
  }
  card.append(remove);panel.append(card);
 }
 if(phase==='review'){
  panel.append(make('h3','','This message may already have arrived. Send again?'),make('pre','terminal-exact',prepared.text));
  const actions=make('div','terminal-actions');
  actions.append(action('Edit','',()=>{cancelIntent();phase='editing';render();}),action('Send again','terminal-primary terminal-confirm',send));panel.append(actions);
 }else{
  if(['sending','accepted','unknown','refused'].includes(phase))receiptBox=readerReceipt(panel);
  const available=!!choice&&['editing','accepted','refused'].includes(phase),label=make('label','reader-input-label','Your input');label.htmlFor='terminal-text';
  if(modelSwitch)panel.append(modelSwitch.line());
  const pendingReply=phase==='unknown'&&receipt?.draft;
  const row=make('div','reader-input-row'),field=make('textarea','terminal-text');field.id='terminal-text';field.rows=1;field.value=pendingReply?receipt.draft.text:text;field.placeholder=choice?(modelSwitch?.empty()?'Continue':singleLineInput()?'Write one line…':'Write a message…'):'Waiting for a verified pane';field.autocomplete='off';field.spellcheck=false;field.readOnly=!!pendingReply||phase==='changed'&&!!text;field.disabled=!available&&!field.readOnly;
  const review=action(phase==='preparing'?'…':'↑','terminal-primary reader-input-send',submitReply);review.id='terminal-review';
  // The same 44px primary action becomes Stop while a verified turn runs and
  // the input is empty. Icon only; the name lives in title and aria-label.
  const stop=action('','terminal-primary reader-input-send reader-stop',interrupt);stop.id='terminal-stop';stop.title='Stop';stop.setAttribute('aria-label','Stop');stop.hidden=true;
  const stopSquare=make('span','reader-stop-square');stopSquare.setAttribute('aria-hidden','true');stop.append(stopSquare);
  const stopping=()=>!pendingAttachmentSelection&&phase!=='review'&&previewOK&&available&&!busy()&&!stopBusy&&!attachmentController&&
    !preview?.question&&!preview?.approval&&!inputText().trim()&&!attachments.length&&agentWorking();
  panel.refreshPrimary=()=>{
   const card=pinCard();
   if(card&&available&&previewOK&&!hasDraft()){
    const legacy=card.takeLegacy();
    if(legacy){
     text=legacy.summary;attachments=legacy.attachments;
     queueMicrotask(()=>{if(panel.isConnected)render();});
    }
   }
   if(card)review.dataset.pins=card.draft.notes.length||'•';else if(review.dataset.pins)delete review.dataset.pins;
   review.title=card?'Send with draft':'Send';review.setAttribute('aria-label',review.title);
   review.disabled=!pendingAttachmentSelection&&(!available||!previewOK||!!attachmentController||!inputValid()||approvalBlocked());
   review.classList.toggle('upload-held',!!pendingAttachmentSelection);
   const value=!card&&stopping(),call=panel.querySelector('.voice-call');
   // An empty message leaves its place to the phone. A finger on its way there must not
   // call after a send, nor stop the work that has just begun: what comes waits a moment.
   const empty=!card&&!value&&!!call&&previewOK&&review.disabled&&!modelSwitch?.holds()&&!busy()&&!inputText().trim()&&!attachments.length;
   const next=value?'stop':empty?'call':previewOK||busy()?'send':sendPlace;  // Unverified: nothing to aim at.
   if(next!==sendPlace){
    const guardStop=value&&(sendPlace==='call'||phase==='accepted');
    heldUntil=(sendPlace&&empty)||guardStop?Date.now()+700:0;sendPlace=next;
    if(heldUntil)setTimeout(()=>q('.reader-input-bar')?.refreshPrimary?.(),720);
   }
   const held=Date.now()<heldUntil;
   if(call){call.hidden=!empty&&!call.closest('.reader-attachment-sources');call.disabled=empty&&held;}
   review.hidden=value||empty;stop.hidden=!value;
   stop.disabled=!value||stopBusy||held;
   sendOptions?.refresh();  // Its empty box would keep a gap beside Call.
  };
  const count=make('span','reader-input-count',new TextEncoder().encode(inputText()).length+' / 4096 bytes');count.hidden=!inputText();
  const error=inputErrorNote();field.setAttribute('aria-describedby','terminal-input-error');
  panel.refreshInput=()=>{
   const value=inputText();count.textContent=new TextEncoder().encode(value).length+' / 4096 bytes';count.hidden=!value;
   refreshReference();
   panel.placeCall();panel.refreshPrimary();layoutInputBar(panel);
  };
  field.onfocus=()=>{composer=true;};field.onblur=()=>{composer=false;};
  field.oninput=()=>{
   if(!['editing','accepted','refused'].includes(phase))return;
   if(['accepted','refused'].includes(phase)){cancelIntent();sendFeedback?.reset();phase='editing';panel.querySelector('.reader-receipt')?.remove();}
   text=field.value;
   panel.refreshInput();fitInput(field,!!inputObserver);
  };
  field.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing&&singleLineInput())e.preventDefault();};
  mountAttachments(panel);attachmentPicker(panel,row,available);row.append(field);
  if(tab==='conversation'&&choice)voice?.mount(panel,row);
  row.append(makeSendOptions(review),stop);panel.append(label,row,count,error);
  panel.refreshPrimary();
 }
 sheet.append(panel);
 refreshQuestion();
 if(receiptBox)sendFeedback?.show(receiptBox,phase);
 layoutInputBar(panel);
 if(typeof ResizeObserver!=='undefined'){inputObserver=new ResizeObserver(()=>layoutInputBar(panel));inputObserver.observe(panel);}
}
function queueRefusal(fallback){
 if(receipt?.error==='unsafe-slash-prefix')return 'Incomplete command. Check the skill name or type the full command.';
 if(receipt?.error==='steer-reopen')return 'Reopen this agent to enable Steer.';
 if(!receipt?.nativeQueue)return fallback;
 switch(receipt.error){
  case 'editor-not-empty':return 'The terminal message box already contains a draft.';
  case 'editor-not-ready':case 'pane-locked':case 'input_busy':return 'The terminal is busy.';
  case 'editor-changed':case 'pane-changed':case 'input_target_changed':return 'The terminal changed. Check it before sending again.';
  case 'input-not-found':return 'The message box is unavailable.';
  case 'editor-shell-mode':return 'The terminal is in shell mode.';
  case 'terminal-timed-out':return 'Terminal input timed out.';
  case 'terminal-unavailable':return 'The terminal connection stopped responding.';
  case 'paste-unavailable':return 'The terminal could not safely paste this input.';
  case 'antigravity-mcp-preparing':return 'Antigravity is still preparing its MCP servers.';
  default:return fallback;
 }
}
function receiptTitle(){
 return phase==='accepted'?(receipt?.nativeQueue?'Queued':'Sent to terminal'):phase==='unknown'?'Delivery unknown':phase==='sending'?'Sending…':'Not sent';
}
function unknownReceipt(fallback){
 return ['completion-mismatch','completion-unverified'].includes(receipt?.error)?
  'The command may still be in the terminal. Check it before pressing Enter.':fallback;
}
function readerReceipt(host){
 const unknown=phase==='unknown',box=make('div','reader-receipt '+phase);box.setAttribute('role','status');
 box.append(make('strong','',receiptTitle()),make('small','',unknown?unknownReceipt('Check the terminal before sending again.'):phase==='refused'?queueRefusal(receipt?.question?'Check that the request is still current.':'Check the terminal.'):receipt?.queueNotice||''));
 if(unknown&&!receipt?.nativeQueue)box.append(action('Check receipt','',status));
 host.append(box);return box;
}
function render({restoreFocus=true}={}){
 // A late terminal response can rebuild the bar after More was opened.
 // Restore the new menu, whose actions reflect the current capabilities.
 const tools=q('#reader-tools'),moreOpen=tools?.showPopover&&tools.matches(':popover-open');
 sendOptions?.close();sendOptions=null;
 conversation()?.dismissReferenceSelection?.();
 rememberView();
 inputObserver?.disconnect();inputObserver=null;
 const active=conversation()?.element();
 const kept=history&&tab==='conversation'&&sheet.contains(active)&&active?.querySelector('.conversation-preview')&&active.parentElement;
 const focus=document.activeElement,hadFocus=restoreFocus&&focus&&sheet.contains?.(focus)&&!(kept&&active.contains(focus));if(hadFocus){sheet.tabIndex=-1;sheet.focus({preventScroll:true});}
 const previous=q('#terminal-output');
 // Sending and editing rebuild the sheet for the same pane. Choosing a pane and
 // reopening clear output first, so their new preview still opens at its tail.
 const keepReading=historyView||previous&&!terminalFollowing(previous);
 const readTop=(previewOK||checkingView)&&previous&&keepReading?previous.scrollTop:null;
 const readOutput=readTop!==null?previous.textContent:'',readPreview=readTop!==null?previous._preview:null,readView=readTop!==null?previous._scrollView:null;
 // Rechecking the pane on resume must not detach a live document. Even
 // a synchronous detach loses nested scroll offsets and pointer capture.
 resizeSheet();
 if(kept){
  for(const child of [...sheet.children])if(child!==kept)child.remove();
  for(const child of [...kept.children])if(child!==active)child.remove();
 }else sheet.replaceChildren();
 if(hadFocus)queueMicrotask(()=>{if(focus.isConnected)focus.focus({preventScroll:true});else if(focus.id)q('#'+focus.id)?.focus({preventScroll:true});});
 const reading=tab==='conversation';
 sheet.classList.toggle('reader-fullscreen',history);
 if(history){
  readerBar();
  if(moreOpen)q('#reader-tools')?.showPopover({source:q('.reader-more')});
 }else{
 const header=make('div','terminal-header'),title=make('h2','',phase==='review'?'Check resend':reading?'Conversation':'Terminal');title.id='terminal-title';
 const dismiss=make('button','terminal-close icon-button');
 dismiss.type='button';dismiss.onclick=close;dismiss.title='Close';dismiss.setAttribute('aria-label','Close');
 dismiss.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-close"/></svg>';
 header.append(title,dismiss);sheet.append(header);
 const who=make('div','terminal-identity'),copy=make('div'),portrait=make('img');portrait.src=window.AGENTSTACK_DEMO.portraitURL(name);portrait.alt='';window.AGENTSTACK_DEMO.attachPortraitFallback?.(portrait,name,()=>portrait.remove());copy.append(make('strong','',baseName||name),make('small','',reading?'Conversation record · read-only':'Cockpit session'));
 if(remoteMachine&&window.OrreryNetworkCore?.machineBadgeNode){const badge=window.OrreryNetworkCore.machineBadgeNode(remoteMachine,false);badge.classList.add('reader-machine-badge');copy.append(badge);}
 who.append(portrait,copy);
 if(choice&&hasPanePicker())who.append(paneButton(choice.pane_label+' ⌄'));
 sheet.append(who);
 if(history&&enabled){
  const tabs=make('div','conversation-tabs');tabs.setAttribute('role','tablist');
  for(const [value,label]of[['conversation','Conversation'],['terminal','Terminal']]){const b=make('button','',label);b.type='button';b.setAttribute('role','tab');b.setAttribute('aria-selected',String(tab===value));b.disabled=busy();b.onclick=()=>switchTab(value);tabs.append(b);}
  sheet.append(tabs);
 }
 }
 const scroll=kept||make('div','terminal-scroll'+(reading?' conversation-mode':history?' reader-terminal':''));
 if(!kept)sheet.append(scroll);
 if(!reading&&pane?.ready&&!pane.sticker){
  // Terminal states render synchronously below, including the initial pane search.
  const ready=pane.ready;pane.ready=null;
  queueMicrotask(ready);
 }
 if(reading){
  const view=active||conversation()?.mount(name,{baseName,relayPrefix,machine:remoteMachine});if(view){if(!kept)scroll.append(view);queueMicrotask(()=>{conversation()?.restore();if(focus?.isConnected&&hadFocus)focus.focus({preventScroll:true});});}
  if(view&&pane&&!pane.sticker&&pane.ready){
   const ready=pane.ready;pane.ready=null;
   ready();
  }
  if(pane?.sticker&&pane.ready){
   const ready=pane.ready;pane.ready=null;
   queueMicrotask(()=>ready(conversation(),baseName,relayPrefix));
  }
  const warning=make('p','terminal-message',message);warning.setAttribute('role','status');sheet.append(warning);
  if(phase==='history-only')return;
 }
 if(phase==='loading'){if(!reading)scroll.append(make('p','terminal-help','Finding selectable panes…'));if(history)readerInputBar();return;}
 if(phase==='choose'){
  scroll.append(make('p','terminal-help','Choose the pane you want to view and send input to.'));
  const paneList=make('div','terminal-choices');for(const c of choices){const b=action('','',()=>choose(c));b.append(make('strong','',c.pane_label),make('small','',c.name));paneList.append(b);}scroll.append(paneList);
  if(message)scroll.append(make('p','terminal-help',message));scroll.append(action('Refresh panes','',list));if(history)readerInputBar();return;
 }
 if(['unavailable','changed'].includes(phase)){
  if(!reading)scroll.append(make('p','terminal-result',phase==='changed'?'Pane changed':'Terminal unavailable'),make('p','terminal-help',message));
  if(history){if(!reading)scroll.append(action(refreshLabel(),'',list));readerInputBar();return;}
  if(text){const kept=make('textarea','terminal-text');kept.value=text;kept.readOnly=true;kept.setAttribute('aria-label','Your draft');scroll.append(kept);}
  sheet.append(action(refreshLabel(),'terminal-button',list));return;
 }
 let pre=null,actionsHost=sheet;
 if(!reading){
 const terminal=make('div','terminal-preview'),bar=make('div','terminal-preview-head');bar.append(make('span','terminal-stream',''),make('span','','Terminal tail'));
 const nav=make('div','terminal-history-nav');
 const older=make('button','terminal-older');older.type='button';older.title='Load earlier';older.setAttribute('aria-label','Load earlier');older.hidden=true;
 older.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-chevron-up"></use></svg>';older.onclick=loadEarlier;
 const latest=make('button','terminal-latest');latest.type='button';latest.title='Latest';latest.setAttribute('aria-label','Latest');latest.hidden=true;
 latest.innerHTML='<svg class="mobile-icon" aria-hidden="true"><use href="#icon-latest"></use></svg>';latest.onclick=showLatest;
 nav.append(older,latest);
 const clipped=make('p','terminal-clipped','Older output omitted');clipped.hidden=true;
 pre=make('pre','terminal-output');pre.id='terminal-output';pre._wrapLines=history;
 if(historyView&&historyPreview){terminalText(pre,historyText);pre._preview=historyPreview;}
 terminal.append(bar,nav,clipped,pre);scroll.append(terminal);
 pre.addEventListener('scroll',refreshOutput,{passive:true});
 pre.addEventListener('wheel',event=>{
  terminalScrollGesture(pre,event.deltaY>0&&!event.ctrlKey&&!event.metaKey&&!event.shiftKey);
 },{passive:true});
 let touchPoint=null;
 pre.addEventListener('touchstart',event=>{
  const t=event.touches.length===1?event.touches[0]:null;
  touchPoint=t?{id:t.identifier,x:t.clientX,y:t.clientY}:null;
  terminalScrollGesture(pre,false);
 },{passive:true});
 pre.addEventListener('touchmove',event=>{
  const t=event.touches.length===1?event.touches[0]:null;
  if(!t||!touchPoint||t.identifier!==touchPoint.id){touchPoint=null;terminalScrollGesture(pre,false);return;}
  // Finger moving up scrolls toward the tail; horizontal/pinch/upward
  // scrolling must not release a view that only reached bottom by clamping.
  const down=touchPoint.y-t.clientY,across=Math.abs(t.clientX-touchPoint.x);
  touchPoint={id:t.identifier,x:t.clientX,y:t.clientY};
  terminalScrollGesture(pre,down>across);
 },{passive:true});
 pre.addEventListener('touchend',()=>{touchPoint=null;},{passive:true});
 pre.addEventListener('touchcancel',()=>{touchPoint=null;terminalScrollGesture(pre,false);},{passive:true});
 pre.addEventListener('keydown',event=>{
  terminalScrollGesture(pre,!event.defaultPrevented&&(['ArrowDown','PageDown','End'].includes(event.key)||event.key===' '&&!event.shiftKey));
 });
 const observed=make('div','terminal-observed');observed.append(make('span','','Latest '+(preview?.max_lines||MAX_TERMINAL_LINES)+' lines · up to '+((preview?.max_bytes||MAX_TERMINAL_BYTES)/1024)+' KiB'),make('span','terminal-age',''));scroll.append(observed,make('p','terminal-preview-note',''));
 if(history){scroll.append(make('p','reader-terminal-meta'));const state=make('p','reader-terminal-state');state.setAttribute('role','status');scroll.append(state);}
 }
 if(history){
  if(readTop!==null&&pre){terminalText(pre,historyView?historyText:readOutput);pre._preview=historyView?historyPreview:readPreview;pre._scrollView=readView;pre.scrollTop=readTop;}
  readerInputBar();if(!reading)scroll.append(make('p','terminal-message',message));refreshOutput();return;
 }
 const questionHost=make('section','reader-question');questionHost.hidden=true;questionHost.setAttribute('aria-label','Question');scroll.append(questionHost);
 if(['editing','preparing'].includes(phase)){
  const keys=terminalKeys();if(keys)scroll.append(keys);
  const label=make('label','terminal-compose-label','Your input');label.htmlFor='terminal-text';const field=make('textarea','terminal-text');field.id='terminal-text';field.rows=2;field.value=text;field.placeholder=singleLineInput()?'Write one line…':'Write a message…';field.autocomplete='off';field.spellcheck=false;field.disabled=phase==='preparing';
  const count=make('span','',new TextEncoder().encode(inputText()).length+' / 4096 bytes'),meta=make('div','terminal-input-meta');meta.append(make('span','',singleLineInput()?'One line + Enter':'Message + Enter'),count);
  const error=inputErrorNote();field.setAttribute('aria-describedby','terminal-input-error');
  scroll.append(label,field,meta,error,make('p','terminal-help','Check the terminal above before sending.'));
  const actions=make('div','terminal-actions'),review=action(phase==='preparing'?'Sending…':'Send','terminal-primary',submitReply);review.id='terminal-review';review.disabled=phase==='preparing'||!previewOK||!inputValid()||approvalBlocked();
  field.oninput=()=>{text=field.value;count.textContent=new TextEncoder().encode(inputText()).length+' / 4096 bytes';review.disabled=!previewOK||!inputValid()||approvalBlocked();error.refresh();sendOptions?.refresh();};field.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing&&singleLineInput())e.preventDefault();};actions.append(action('Cancel','',close),makeSendOptions(review));actionsHost.append(actions);
 }else if(phase==='review'){
  scroll.append(make('p','terminal-compose-label','This message may already have arrived. Send again?'),make('pre','terminal-exact',prepared.text));
  const actions=make('div','terminal-actions');actions.append(action('Edit','',()=>{cancelIntent();phase='editing';render();}),action('Send again','terminal-primary terminal-confirm',send));actionsHost.append(actions);
 }else{
  const accepted=phase==='accepted',unknown=phase==='unknown';scroll.append(make('p','terminal-result',receiptTitle()),make('p','terminal-receipt',accepted?(receipt?.queueNotice||(receipt?.nativeQueue?'The terminal accepted the input.':'Input and Enter received. This does not confirm the task is complete.')):unknown?unknownReceipt('Some input may have arrived. No automatic retry. Check the pane before writing again.'):phase==='sending'?'Waiting for the terminal receipt.':queueRefusal('Check the request and pane before trying again.')));
  if(accepted)scroll.append(make('p','terminal-result-note','The pane keeps updating while this sheet is open.'));
  const actions=make('div','terminal-actions');actions.append(action('Close','',close));if(unknown){if(!receipt?.nativeQueue)actions.append(action('Check receipt','terminal-primary',status));}else if(phase!=='sending')actions.append(action(accepted?'Write again':'Edit draft','terminal-primary',()=>{cancelIntent();phase='editing';render();}));sheet.append(actions);
 }
 if(!reading)scroll.append(make('p','terminal-message',message));
 if(readTop!==null&&pre){terminalText(pre,historyView?historyText:readOutput);pre._preview=historyView?historyPreview:readPreview;pre._scrollView=readView;pre.scrollTop=readTop;}
 refreshOutput();
}
sheet.addEventListener('beforeinput',event=>{
 if(event.target.id==='terminal-text'&&event.inputType==='insertLineBreak'&&singleLineInput())event.preventDefault();
});
sheet.addEventListener('keydown',e=>{if(e.key==='Escape'&&!e.defaultPrevented){e.preventDefault();if(!dismissLayer())close();}});
sheet.addEventListener('cancel',e=>{if(e.target!==sheet)return;e.preventDefault();if(!dismissLayer())close();});sheet.addEventListener('close',()=>{if(name&&!sheet.open)close();});
function pauseView(){
 if(!sheet.open)return;pendingAttachmentSelection?.batch.pause();stopCommentDictation();paused=true;checkingView=true;rememberView();clearTimeout(pollTimer);pollTimer=0;
 fastIdentityController?.abort();fastIdentityController=null;
 previewController?.abort();previewController=null;olderController?.abort();olderController=null;
 attachmentProbeController?.abort();attachmentProbeController=null;attachmentProbe='';
 attachmentController?.abort();attachmentController=null;operationController?.abort();operationController=null;generation++;
 // Settle the visible phase even if an already resolved response reaches its
 // hidden-page guard without rejecting the aborted request.
 if(phase==='sending'){phase='unknown';showSendReceipt(receipt);}
 else if(phase==='preparing'){phase='editing';message='Input was not sent. Try again.';render();}
 previewOK=false;
 sendOptions?.refresh();
 const review=q('#terminal-review');if(review)review.disabled=true;
 const stop=q('#terminal-stop');if(stop)stop.disabled=true;
 const confirm=q('.terminal-confirm');if(confirm)confirm.disabled=true;
}
function resumeView(){
 if(!sheet.open||document.hidden||!enabled)return;
 if(moved){moved.until=Date.now()+30000;void follow();return;}
 if(phase==='changed')return;
 if(pendingSavedIdentity){verifyPendingIdentity();return;}
 if(verifiedByLive)checkVerifiedAgainstRoster();
 if(phase==='review'&&prepared&&Date.now()>=reviewUntil){cancelIntent();phase='editing';message='Resend expired. Try again.';render();}
 if(!choice){if(!busy()&&phase!=='unknown')list();return;}
 poll(true);
}
function startPane(){if(startupReady&&!sheet.open&&!document.hidden&&(enabled||history))open(pane.name,pane.identity,'conversation');}
document.addEventListener('visibilitychange',()=>{if(document.hidden)pauseView();else if(paused){paused=false;resumeView();}else if(pane)startPane();else restoreSavedView();});
// A tapped notification only changes the hash when this page is already open.
// Read the roster now: the Reader opens from a fresh one, never from the last.
window.addEventListener('hashchange',()=>{if(/^#notify=/.test(window.location.hash))window.OrreryMobileAgents?.refresh();});
window.addEventListener('pagehide',()=>{rememberView();close(true,true);},true);
function invalidateDocNotes(storageKey){
 if(!storageKey||replyReference?.value?.storageKey!==storageKey)return;
 const keepPreview=phase==='editing'&&!!sheet.querySelector('.conversation-preview');
 cancelIntent();replyReference=null;
 if(phase==='review')phase='editing';
 message='Notes updated. Choose Return to draft in the document to use the latest version.';
 // Avoid tearing down an open preview (preserves scroll position and active IME composition).
 if(keepPreview){
  q('.reader-reference-card')?.remove();
  const note=q('.terminal-message');if(note)note.textContent=message;
  refreshReference();
  q('.reader-input-bar')?.refreshInput?.();
  return;
 }
 render();
}
function hasPins(key){
 if(!key||key!==pinKey())return false;
 if(window.OrreryMobileDocComments?.hasUnsavedPins?.(key))return true;
 try{
  if(localStorage.getItem(key))return true;
  // Drafts saved before instance IDs were normalized may use a dashed UUID.
  const old=key.replace(/:([a-f0-9]{8})([a-f0-9]{4})([a-f0-9]{4})([a-f0-9]{4})([a-f0-9]{12}):/,':$1-$2-$3-$4-$5:');
  const saved=localStorage.getItem(old);
  if(!saved)return false;
  localStorage.setItem(key,saved);localStorage.removeItem(old);
  return true;
 }catch(_){return false;}
}
function pinKey(){
 if(!identityVerified()||!name)return '';
 const id=sessionIdentity();
 if(!id)return '';
 const live=ref(relayPrefix?window.OrreryMobileProfile?.agent?.(name):window.OrreryMobileIdentity?.forName(name));
 if(live&&(live.mail_instance_id!==id.mail_instance_id||live.mail_agent_id!==id.mail_agent_id))return '';
 return 'orrery.mobile.pins.v1:'+id.mail_instance_id+':'+id.mail_agent_id;
}
function currentIncarnation(){
 const inst=selector?.mail_instance_id||target?.mail_instance_id;
 const id=selector?.mail_agent_id||target?.mail_agent_id;
 if(inst&&id)return inst+':'+id;
 return (relayPrefix||remoteMachine?.slug||'')+':'+(target?.epoch||'');
}
// Orbit stays interactive alongside the tablet Reader. Resolve before any
// activity routing or Reader teardown, including a tap on a mail-only node.
function revealFoldedReader(){
 if(alongside&&sheet.open&&!pane&&document.body.classList.contains('tablet-folded'))
  sheet.querySelector('.tablet-restore')?.click();
}
function keepGraphReader(next,identity,onSameTarget){
 if(!alongside||!sheet.open||pane)return false;
 revealFoldedReader();
 const resolved=window.OrreryMobileProfile?.target?.(next);
 const wanted=ref(resolved?.isRemote?resolved.agent:identity);
 if(next===name&&relayPrefix===(resolved?.isRemote ? resolved.relayPrefix : '')&&
    wanted?.mail_instance_id===selector?.mail_instance_id&&wanted?.mail_agent_id===selector?.mail_agent_id){
  onSameTarget?.();
  return true;
 }
 if(window.OrreryMobileTerminal.computerState()==='clear'&&!hasPins(pinKey())&&
    !window.OrreryMobileDocComments?.hasUnsentDraft?.()&&
    !sheet.querySelector('.doc-comment-popover:not([hidden]):not(.video-comment:not([data-editing])),.conversation-ink-layer canvas,.pin-group'))return false;
 settingsWarning('Finish or clear the current draft before switching agents.');
 readerToast._hide=setTimeout(()=>readerToast.classList.remove('on'),3500);
 return true;
}
window.OrreryMobileTerminal={keepGraphReader,bindView,restoringPeer:()=>!document.hidden&&restoreView?.agent.includes('@'),checkingSettings,permissionRow:pendingPermissions,open,close,store,uploadBatch,dismissLayer,handlesBack:()=>sheet.open&&backEntry,layers,current:()=>name,currentIncarnation,pinKey,hasPins,canCheckPins,restorePins,checkPins,composerAttachmentCount:()=>attachments.length,invalidateDocNotes,switchingModel:key=>modelSwitch?.switching(key)===true,switchPending:()=>modelSwitch?.pending?.()===true,mail,restore:restoreSavedView,available:()=>enabled||history,inputAvailable:()=>enabled,reference:addReference,sendDocNotes,isInCall:()=>!!voice?.conversing?.(),startCommentDictation,stopCommentDictation,pickCommentAttachment,refreshReference,refreshAgent:()=>{conversation()?.syncPinOwner?.();q('.reader-input-bar')?.refreshPrimary?.();sendOptions?.refresh();modelSwitch?.refresh();},canReference:()=>['editing','accepted','refused'].includes(phase)&&tab==='conversation'&&previewOK&&!!target&&!conversation()?.reading?.(),
 computerState:()=>['preparing','sending'].includes(phase)||modelSwitch?.pending?.()?'sending':
  voice?.active()||window.OrreryReading?.state?'voice':hasDraft()||attachmentController||pendingAttachmentSelection||phase==='unknown'?'draft':'clear',
 finishTaskDictation:()=>{if(commentDictation?.taskOpen)voice.finishDictation();},
 keepStickerDraft(){
  const state=this.computerState();
  // Saved pins survive closing Reader. Memory-only pins belong to this iframe.
  const preview=q('.conversation-preview-close');
  const unsaved=window.OrreryMobileDocComments?.hasUnsavedPins?.(pane?.sticker);
  if(!unsaved&&this.canLeave()&&state!=='draft'&&state!=='sending'&&!(preview&&hasPins(pinKey())))return false;
  if(!pendingAttachmentSelection?.comment&&preview)conversation().closePreview(false);
  else if(!pendingAttachmentSelection?.batch.explain()){
   settingsWarning(unsaved?'Draft not saved. Keep this window open and check device storage.':
    state==='sending'?'Sending…':state==='draft'?'Send or clear your draft before closing.':'Please wait before closing.');
   readerToast._hide=setTimeout(()=>readerToast.classList.remove('on'),3500);
  }
  return true;
 },
 attachmentBusy:()=>!!(attachmentController||pendingAttachmentSelection),
 finishCommentDictation(){
  if(!commentDictation||commentDictation.taskOpen)return false;
  voice.finishDictation();return true;
 },
 flushAttachmentSelection,stopVoice:()=>voice?.close(),canLeave:()=>!busy()&&phase!=='unknown'&&!attachmentController&&!pendingAttachmentSelection};entries();
async function checkHistory(){
 if(await conversation()?.enabled()!==true||history)return;
 history=true;
 if(sheet.open&&name){presentReader();mountHistory();render();}
 const mode=document.querySelector('body>header>span');if(mode)mode.textContent=enabled?'History · Terminal':'History enabled';
 entries();
}
async function checkTerminal(){
 let value;
 try{value=await readCapability(new AbortController(),'');}
 catch(error){
  // Retry transport failures, malformed responses and temporary server errors on open.
  return error instanceof TypeError||error.name==='AbortError'||error.status===200||error.status>=500;
 }
 localCapability=value;if(!relayPrefix)capability=value;enabled=true;
 if(sheet.open&&phase==='history-only'&&!noTerminal())void list();
 const mode=document.querySelector('body>header>span');if(mode)mode.textContent=history?'History · Terminal':'Terminal enabled';
 entries();
}
let historyChecked=checkHistory(),terminalChecked=checkTerminal();
Promise.all([historyChecked,terminalChecked]).then(async ([,retryTerminal])=>{
 // Without either entry, opening a Reader cannot trigger the usual retry.
 if(!history&&!enabled){
  historyChecked=checkHistory(); // Definitive answers are cached.
  if(retryTerminal)terminalChecked=checkTerminal();
  await Promise.all([historyChecked,terminalChecked]);
 }
 startupReady=true;document.dispatchEvent?.(new Event('orrery-mobile-input-ready'));
 if(pane){if(enabled||history)startPane();else pane.unavailable();}
 else restoreSavedView();
});
})();
