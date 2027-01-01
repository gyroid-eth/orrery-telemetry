/* Notification delivery only: deliberately no fetch handler or offline cache. */
'use strict';
// Match demo_name's boundaries without persisting host names or mask words.
async function maskedAgent(name,rules){
 const chars=[...name],groups=new Map();
 for(const [length,kind,hash] of rules){
  if(!Number.isInteger(length)||length<2||length>96)throw Error('Invalid Demo rule');
  const key=length+kind;
  if(!groups.has(key))groups.set(key,{length,kind,hashes:new Set()});
  groups.get(key).hashes.add(hash);
 }
 for(const {length,kind,hashes} of groups.values()){
  const boundary=kind==='host'?/[A-Za-z0-9-]/:kind==='word'?/[A-Za-z0-9_]/:null;
  for(let i=0;i+length<=name.length;i++){
   if(boundary&&(boundary.test(name[i-1]||'')||boundary.test(name[i+length]||'')))continue;
   const part=name.slice(i,i+length).toLowerCase();
   const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(part));
   if(hashes.has(btoa(String.fromCharCode(...new Uint8Array(bytes)))))chars.fill('*',i,i+length);
  }
 }
 return chars.join('');
}
async function display(value,machine,sticker,model){
 const key='orrery.mobile.demo-on';
 if(model||!await self.caches.has(key))return value;
 if(sticker)return {title:'ORRERY',body:'Reply needed'};
 const rules=await self.caches.match('/demo-push-rules',{cacheName:key});
 const reply=value.title.endsWith(' — Reply needed');
 const approval=value.approval??(value.body==='Approval requested');
 const body=reply?(approval?'Approval requested':'Question'):machine?'Work finished':'';
 // Preserve the server's existing mask; never rebuild a title from a raw route.
 const name=value.title.split(' — ')[0].split('@')[0];
 const local=rules?await maskedAgent(value.agent,await rules.json()):null;
 const label=local&&local.length===name.length?[...name].map((c,i)=>local[i]==='*'?'*':c).join(''):'Agent';
 return {title:label+(machine?'@'+'*'.repeat(machine.length):'')+(reply?' — Reply needed':' — Work finished'),body};
}
self.addEventListener('push',event=>{
 let value;try{value=event.data.json();}catch(_){return;}
 const clean=(s,n)=>typeof s==='string'&&Array.from(s).length<=n&&!/[\p{Cc}\p{Cs}]/u.test(s);
 const sticker=value?.kind==='sticker'&&!value.machine;
 const model=value?.kind==='model'&&!value.machine&&!value.agent;
 if(!value||!clean(value.title,192)||!clean(value.body,600)||typeof value.tag!=='string'||!/^[a-f0-9]{32}$/.test(value.tag))return;
 if(!sticker&&!model&&(typeof value.agent!=='string'||!/^[A-Za-z][A-Za-z0-9_-]{0,95}$/.test(value.agent)))return;
 const machine=value.machine??'';if(typeof machine!=='string'||machine&&!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(machine))return;
 const show=({title,body})=>self.registration.showNotification(title,{body,tag:value.tag,renotify:false,icon:'/icons/orbit-192.png',badge:'/icons/orbit-badge-96.png',data:model?{kind:'model'}:sticker?{kind:'sticker'}:{agent:value.agent+(machine&&'@'+machine)}});
 event.waitUntil(self.caches?display(value,machine,sticker,model).catch(()=>({title:'ORRERY',body:'New notification'})).then(show):show(value));
});
self.addEventListener('notificationclick',event=>{
 event.notification.close();const agent=event.notification.data?.agent;
 if(event.notification.data?.kind==='model'){
  event.waitUntil((async()=>{
   const windows=await self.clients.matchAll({type:'window',includeUncontrolled:true});
   const app=windows.find(client=>new URL(client.url).origin===self.location.origin&&new URL(client.url).pathname==='/');
   if(app)await app.focus();  // Do not reload a reader with an unsent draft.
   else await self.clients.openWindow(new URL('/',self.location.origin).href);
  })());
  return;
 }
 const sticker=event.notification.data?.kind==='sticker';
 if(!sticker&&(typeof agent!=='string'||!/^[A-Za-z][A-Za-z0-9_-]{0,95}(@[A-Za-z0-9][A-Za-z0-9_.-]{0,63})?$/.test(agent)))return;
 const destination=new URL('/',self.location.origin);destination.hash=sticker?'stickers':'notify='+agent;
 event.waitUntil((async()=>{
  const windows=await self.clients.matchAll({type:'window',includeUncontrolled:true});
  const existing=windows.find(c=>{const u=new URL(c.url);return u.origin===destination.origin&&u.pathname==='/';});
  if(existing){await existing.navigate(destination.href);await existing.focus();}
  else await self.clients.openWindow(destination.href);
 })());
});
