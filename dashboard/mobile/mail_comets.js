/* Phone access observes live Mail delivery metadata and uses the cockpit renderer. */
(function(root){
'use strict';
class Deliveries{
 constructor(){this.reset();}
 reset(){this.scope=null;this.keys=new Set();this.observed=null;}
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

class MailComets{
 constructor(network){
  this.network=network;
  this.effects=root.OrreryMailGraphEffects;
  this.deliveries=new Deliveries();
  this.inFlight=new Set();
  this.ripples=new Map();
  this.captions=new Map();
  this.arrivals=this.effects?.createArrivals((name,arrival)=>{
   const caption=this.captions.get(name);
   if(!arrival){
    this.network.elements.node.get(name)?.grp.classList.remove('has-mail-arrival');
    caption.button.remove();this.captions.delete(name);return;
   }
   this.effects.paintCaption(caption.button,arrival);
   caption.button.setAttribute('aria-label',`${arrival.subject}. Open Mail from ${caption.source} to ${name}`);
   this.placeCaption(name,caption.button);
  });
  this.graphics=document.createElementNS('http://www.w3.org/2000/svg','g');
  this.graphics.setAttribute('aria-hidden','true');
  this.layer=document.createElement('div');this.layer.className='mail-comets';network.net.appendChild(this.layer);
  this.motion=matchMedia('(prefers-reduced-motion:reduce)');
 }
 visible=()=>!document.hidden&&!document.getElementById('graph-panel').hidden;
 node=name=>this.network.map.get(name);
 raise(){this.network.svg.appendChild(this.graphics);}
 update(snapshot){
  if(!this.effects)return;
  const scope=this.deliveries.scope;
  const incoming=this.deliveries.observe(snapshot,this.visible());
  if(scope!==this.deliveries.scope)this.clear();
  const pairs=new Map();
  for(const event of incoming){
   if(!this.node(event.source)||!this.node(event.target))continue;
   const key=JSON.stringify([event.source,event.target]);
   const delivery=pairs.get(key)||{...event,count:0};
   delivery.count++;
   pairs.set(key,delivery);
  }
  const slots=this.effects.MAX_COMETS-this.inFlight.size;
  for(const event of [...pairs.values()].slice(0,slots))this.play(snapshot.window,event);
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
  const controller=new AbortController();
  const {source,target}=event;
  this.inFlight.add(controller);
  try{
   const message=await this.message(period,event,controller);
   if(!this.inFlight.has(controller)||!this.visible()||!this.node(source)||!this.node(target))return;
   if(this.motion.matches){this.arrive(event,message);return;}
   const button=this.button('mail-comet',source,target);
   button.hidden=true;
   this.layer.appendChild(button);
   let delivered=false;
   try{
    await this.effects.animateComet({
     target:this.graphics,node:this.node,fromName:source,toName:target,message,
     path:(from,to)=>({point:t=>({x:from.x+(to.x-from.x)*t,y:from.y+(to.y-from.y)*t})}),
     visible:this.visible,reduced:()=>this.motion.matches,
     onFrame:point=>this.place(button,point),
     onArrival:()=>{
      delivered=true;
      this.ripples.get(target)?.remove();
      const ring=this.effects.playRipple({
       target:this.graphics,node:()=>this.node(target),scale:()=>this.network.params.NSIZE/11,
       visible:this.visible,reduced:()=>this.motion.matches,
       onEnd:()=>{
        if(this.ripples.get(target)===ring)this.ripples.delete(target);
       },
      });
      this.ripples.set(target,ring);
      this.arrive(event,message);
     },
    });
    if(!delivered&&this.motion.matches&&this.inFlight.has(controller)&&this.visible()&&this.node(source)&&this.node(target)){
     this.arrive(event,message);
    }
   }finally{button.remove();}
  }finally{this.inFlight.delete(controller);}
 }
 button(className,source,target){
  const button=document.createElement('button');button.type='button';button.className=className;
  button.setAttribute('aria-label',`Open Mail: ${source} to ${target}`);
  button.onclick=()=>{
   this.network.onMailPair?.(source,target);
   this.clear();
  };
  return button;
 }
 arrive({source,target,count},message){
  const caption=this.captions.get(target);
  if(caption?.source!==source){
   caption?.button.remove();
   const button=this.button('mail-arrival orrery-caption-arrival',source,target);
   this.layer.appendChild(button);
   this.captions.set(target,{source,button});
  }
  this.arrivals.show(target,message.subject,count);
 }
 place(button,point){
  const {vx,vy,k}=this.network.view;
  const x=(point.x-vx)*k,y=(point.y-vy)*k;
  button.hidden=x<0||x>this.layer.clientWidth||y<0||y>this.layer.clientHeight;
  button.style.left=x+'px';button.style.top=y+'px';
 }
 placeCaption(name,button){
  const node=this.network.elements.node.get(name)?.grp;
  const transform=node?.getScreenCTM();
  if(!transform){button.hidden=true;return;}
  const {left,top,width,height}=this.layer.getBoundingClientRect();
  const x=transform.e-left,y=transform.f-top;
  button.hidden=x<0||x>width||y<0||y>height;
  node.classList.toggle('has-mail-arrival',!button.hidden);
  if(button.hidden)return;
  const offset=39*transform.d;
  const margin=button.offsetWidth/2+4;
  button.style.left=Math.max(margin,Math.min(width-margin,x))+'px';
  button.style.top=(y+offset+22>height?Math.max(22,y-offset):y+offset)+'px';
 }
 placeCaptions(){
  for(const [name,{button}] of this.captions)this.placeCaption(name,button);
 }
 clear(){
  for(const controller of this.inFlight)controller.abort();
  this.inFlight.clear();this.arrivals?.clear();this.ripples.clear();
  this.graphics.replaceChildren();this.layer.replaceChildren();
 }
 pause(){this.clear();this.deliveries.reset();}
}
const api={Deliveries,MailComets};
if(typeof module==='object'&&module.exports)module.exports=api;
else root.OrreryMobileComets=api;
})(typeof window==='object'?window:globalThis);
