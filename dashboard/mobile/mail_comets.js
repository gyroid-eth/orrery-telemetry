/* Phone access observes live Mail delivery metadata and uses the cockpit renderer. */
(function(root){
'use strict';
class Deliveries{
 constructor(){this.reset();}
 reset(){this.scope=null;this.keys=new Set();this.observed=null;this.peerScope=null;this.peerKeys=new Set();}
 static base(name){return String(name||'').split('@')[0];}
 peerKey(message){
  if(typeof message?.id==='string'&&message.id)return message.id;
  const sender=message?.sender_party||{},recipient=(message?.recipients||[])[0]||{};
  return JSON.stringify([sender.machine_id,sender.name,recipient.machine_id,recipient.name,
   message?.subject||'',message?.created_ts||message?.delivered_at||0]);
 }
 peerNodeKey(agents,machines,party){
  if(!party||typeof party.name!=='string'||!party.name)return null;
  const isLocal=party.isLocal===true;
  const match=agents.find(agent=>agent&&agent.name===party.name&&
   (isLocal?agent.isLocal!==false:agent.isLocal===false&&
    String(agent.machine_id)===String(party.machine_id)));
  if(match)return isLocal?match.name:(match.qualified_name||null);
  if(isLocal)return party.name;
  const machine=machines.find(item=>String(item?.id)===String(party.machine_id));
  if(!machine)return null;
  const slug=machine.slug||machine.peer_id||machine.name;
  return slug?party.name+'@'+slug:null;
 }
 /* Peer messages carry the same delivered Mail as the other machine's
    graph, including Mail between two agents that live there. They are the
    only source for that second kind, so they feed the same comet queue.
    The first observation is a baseline: it must not replay old deliveries. */
 observePeers(peerSnap,active,localEvents){
  const messages=Array.isArray(peerSnap?.messages)?peerSnap.messages:[];
  if(!active||peerSnap?.configured!==true||!messages.length){
   this.peerScope=null;this.peerKeys=new Set();return [];
  }
  const machines=Array.isArray(peerSnap.machines)?peerSnap.machines:[];
  const agents=Array.isArray(peerSnap.agents)?peerSnap.agents:[];
  const scope=JSON.stringify(machines.map(machine=>[machine?.id,machine?.slug]).sort());
  const delivered=messages.filter(message=>message&&message.delivery_state==='delivered'&&message.shareable!==false);
  const keys=new Set(delivered.map(message=>this.peerKey(message)));
  if(scope!==this.peerScope){
   this.peerScope=scope;this.peerKeys=keys;return [];
  }
  const local=new Map();
  for(const event of (localEvents||[])){
   const pair=Deliveries.base(event?.source)+'\0'+Deliveries.base(event?.target);
   if(!local.has(pair))local.set(pair,new Set());
   local.get(pair).add(Number(event?.event_at)||0);
  }
  const outgoing=[];
  for(const message of delivered){
   const key=this.peerKey(message);
   if(this.peerKeys.has(key))continue;
   const source=this.peerNodeKey(agents,machines,message.sender_party);
   const target=(message.recipients||[]).map(recipient=>this.peerNodeKey(agents,machines,recipient)).find(Boolean);
   const at=Number(message.created_ts)||Number(message.delivered_at)||0;
   if(!source||!target||source===target)continue;
   // A local delivery that already played from this machine's own timeline
   // must not play twice. The same Mail is present in both sources.
   const times=local.get(Deliveries.base(source)+'\0'+Deliveries.base(target));
   if(times&&[...times].some(stamp=>Math.abs(stamp-at)<=2))continue;
   outgoing.push({key:'peer:'+key,source,target,kind:'to',event_at:at,count:1,
    subject:typeof message.subject==='string'?message.subject:'',importance:message.importance,_peer:true});
  }
  this.peerKeys=keys;
  return outgoing.sort((a,b)=>a.event_at-b.event_at);
 }
 observe(snapshot,active){
  const {timeline,window:period}=snapshot,mail=snapshot.sources.mail;
  if(!active||mail.status!=='available'||!timeline.scope||!Number.isFinite(mail.observed_at)){
   this.reset();return [];
  }
  const scope=JSON.stringify([period,timeline.scope]);
  if(scope===this.scope&&mail.observed_at<this.observed)return [];
  const events=timeline.mail||[];
  const incoming=scope===this.scope
   ?events.filter(event=>event.source!==event.target&&event.event_at>=Math.floor(this.observed)&&!this.keys.has(event.key))
   :[];
  this.scope=scope;
  this.observed=mail.observed_at;
  this.keys=new Set(events.map(event=>event.key));
  return incoming;
 }
}

const SVG='http://www.w3.org/2000/svg';
const MAX_QUEUED_COMETS=40;
const CAPTION_WIDTH=200,CAPTION_HEIGHT=20,CAPTION_INSET=4;
let sharedEffects;
function loadEffects(){
 if(!sharedEffects){
  const style=document.createElement('link');
  style.rel='stylesheet';style.href='/mail_graph_effects.css';
  const script=document.createElement('script');
  script.src='/mail_graph_effects.js';script.async=true;
  const load=element=>new Promise((resolve,reject)=>{
   element.onload=resolve;element.onerror=reject;
   document.head.appendChild(element);
  });
  // Start after the first Graph snapshot. A slow or older cockpit only
  // affects these optional effects, including when the shell opens off-graph.
  sharedEffects=Promise.all([load(style),load(script)]).then(()=>root.OrreryMailGraphEffects,()=>null);
 }
 return sharedEffects;
}
class MailComets{
 constructor(network){
  this.network=network;
  this.deliveries=new Deliveries();
  this.queue=[];
  this.inFlight=new Set();
  this.ripples=new Map();
  this.captions=new Map();
  this.graphics=document.createElementNS(SVG,'g');
  this.graphics.setAttribute('aria-hidden','true');
  this.graphics.setAttribute('pointer-events','none');
  this.motion=matchMedia('(prefers-reduced-motion:reduce)');
 }
 visible=()=>!document.hidden&&!document.getElementById('graph-panel').hidden;
 reduced=()=>this.motion.matches;
 node=name=>this.network.map.get(name);
 raise(){this.network.svg.appendChild(this.graphics);}
 update(snapshot){
  const visible=this.visible(),scope=this.deliveries.scope;
  const incoming=this.deliveries.observe(snapshot,visible);
  if(scope!==this.deliveries.scope)this.clear();
  if(!visible)return;
  this.loading??=loadEffects().then(effects=>{
   if(!effects)return;
   this.effects=effects;
   this.arrivals=effects.createArrivals((name,arrival)=>this.paintCaption(name,arrival));
   this.drain();
  });
  const pairs=new Map();
  for(const event of incoming){
   if(!this.node(event.source)||!this.node(event.target))continue;
   const key=JSON.stringify([event.source,event.target]);
   const delivery=pairs.get(key)||{...event,count:0};
   delivery.count++;
   pairs.set(key,delivery);
  }
  // Mail metadata is newest first. Queue older deliveries ahead of newer ones.
  for(const event of [...pairs.values()].reverse())this.queue.push({period:snapshot.window,event});
  for(const event of this.deliveries.observePeers(this.network.peerSnap,visible,snapshot.timeline.mail))this.queue.push({period:snapshot.window,event});
  if(this.queue.length>MAX_QUEUED_COMETS)this.queue.splice(0,this.queue.length-MAX_QUEUED_COMETS);
  this.drain();
 }
 drain(){
  if(!this.effects||!this.visible())return;
  while(this.queue.length&&this.inFlight.size<this.effects.MAX_COMETS){
   const {period,event}=this.queue.shift();
   if(this.node(event.source)&&this.node(event.target))this.play(period,event);
  }
 }
 async message(period,event,controller){
  const timeout=setTimeout(()=>controller.abort('subject_timeout'),1200);
  try{
   const params=new URLSearchParams({window:period,event:event.key,mode:'subject'});
   const response=await fetch('/view/message?'+params,{signal:controller.signal,cache:'no-store',credentials:'same-origin',referrerPolicy:'no-referrer'});
   if(response.ok){
    const data=await response.json();
    if(typeof data.subject==='string')return {subject:data.subject,importance:data.importance};
   }
  }catch(_){}
  finally{clearTimeout(timeout);}
  return {subject:'Mail arrived'};
 }
 async play(period,event){
  const {source,target,count}=event;
  const controller=new AbortController();
  this.inFlight.add(controller);
  const current=()=>this.inFlight.has(controller)&&this.visible()&&this.node(source)&&this.node(target);
  try{
   const message=event._peer?{subject:event.subject||'Mail arrived',importance:event.importance}:await this.message(period,event,controller);
   if(!current())return;
   if(this.reduced()){this.arrivals.show(target,message.subject,count);return;}
   let delivered=false;
   await this.effects.animateComet({
    target:this.graphics,node:this.node,fromName:source,toName:target,message,
    path:(from,to)=>({point:t=>({x:from.x+(to.x-from.x)*t,y:from.y+(to.y-from.y)*t})}),
    visible:this.visible,reduced:this.reduced,
    onArrival:()=>{
     delivered=true;
     this.ripples.get(target)?.remove();
     const ring=this.effects.playRipple({
      target:this.graphics,node:()=>this.node(target),scale:()=>this.network.params.NSIZE/11,
      visible:this.visible,reduced:this.reduced,
      onEnd:()=>{
       if(this.ripples.get(target)===ring)this.ripples.delete(target);
      },
     });
     this.ripples.set(target,ring);
     this.arrivals.show(target,message.subject,count);
    },
   });
   if(!delivered&&this.reduced()&&current())this.arrivals.show(target,message.subject,count);
  }finally{
   this.inFlight.delete(controller);
   this.drain();
  }
 }
 setArrival(name,visible){
  const entry=this.network.elements.node.get(name);
  if(!entry)return;
  // Captions can start and finish while the graph's paint loop is idle.
  for(const layer of [entry.grp,entry.role,entry.lbl])
   layer?.classList.toggle('has-mail-arrival',visible);
 }
 paintCaption(name,arrival){
  let caption=this.captions.get(name);
  if(!arrival){
   this.setArrival(name,false);
   caption?.shape.remove();
   this.captions.delete(name);
   return;
  }
  if(!caption){
   const shape=document.createElementNS(SVG,'foreignObject');
   shape.setAttribute('width',CAPTION_WIDTH);shape.setAttribute('height',CAPTION_HEIGHT);
   const label=document.createElement('div');label.className='mail-arrival orrery-caption-arrival';
   shape.appendChild(label);this.graphics.appendChild(shape);
   caption={shape,label};this.captions.set(name,caption);
  }
  this.effects.paintCaption(caption.label,arrival);
  this.placeCaption(name,caption.shape);
 }
 placeCaption(name,shape){
  const node=this.node(name);
  if(!node){this.setArrival(name,false);shape.setAttribute('visibility','hidden');return;}
  const {vx,vy,k:zoom}=this.network.view;
  const {w,h}=this.network.viewport??this.network.dimensions();
  const x=(node.x-vx)*zoom,y=(node.y-vy)*zoom;
  const inView=x>=0&&x<=w&&y>=0&&y<=h;
  this.setArrival(name,inView);
  if(!inView){shape.setAttribute('visibility','hidden');return;}
  const offset=39*this.network.params.NSIZE/13*zoom;
  const left=Math.max(CAPTION_INSET,Math.min(w-CAPTION_WIDTH-CAPTION_INSET,x-CAPTION_WIDTH/2));
  const bottomLimit=h-CAPTION_HEIGHT-CAPTION_INSET;
  const below=y+offset-CAPTION_HEIGHT/2;
  const top=below<=bottomLimit?below:y-offset-CAPTION_HEIGHT/2;
  shape.setAttribute('x',left-x);
  shape.setAttribute('y',Math.max(CAPTION_INSET,Math.min(bottomLimit,top))-y);
  shape.removeAttribute('visibility');
  shape.setAttribute('transform',`translate(${node.x} ${node.y}) scale(${1/zoom})`);
 }
 placeCaptions(){
  for(const [name,{shape}] of this.captions)this.placeCaption(name,shape);
 }
 clear(){
  this.queue.length=0;
  for(const controller of this.inFlight)controller.abort();
  this.inFlight.clear();this.arrivals?.clear();this.ripples.clear();
  this.graphics.replaceChildren();
 }
 pause(){this.clear();this.deliveries.reset();}
}
const api={Deliveries,MailComets};
if(typeof module==='object'&&module.exports)module.exports=api;
else root.OrreryMobileComets=api;
})(typeof window==='object'?window:globalThis);
