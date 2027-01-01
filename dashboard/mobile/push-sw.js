/* Notification delivery only: deliberately no fetch handler or offline cache. */
'use strict';
self.addEventListener('push',event=>{
 let value;try{value=event.data.json();}catch(_){return;}
 const clean=(s,n)=>typeof s==='string'&&Array.from(s).length<=n&&!/[\p{Cc}\p{Cs}]/u.test(s);
 const sticker=value?.kind==='sticker'&&!value.machine;
 const model=value?.kind==='model'&&!value.machine&&!value.agent;
 if(!value||!clean(value.title,192)||!clean(value.body,600)||typeof value.tag!=='string'||!/^[a-f0-9]{32}$/.test(value.tag))return;
 if(!sticker&&!model&&(typeof value.agent!=='string'||!/^[A-Za-z][A-Za-z0-9_-]{0,95}$/.test(value.agent)))return;
 const machine=value.machine??'';if(typeof machine!=='string'||machine&&!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(machine))return;
 const show=masked=>self.registration.showNotification(masked?'ORRERY':value.title,{body:masked?'New notification':value.body,tag:value.tag,renotify:false,icon:'/icons/orbit-192.png',badge:'/icons/orbit-badge-96.png',data:model?{kind:'model'}:sticker?{kind:'sticker'}:{agent:value.agent+(machine&&'@'+machine)}});
 event.waitUntil(self.caches?self.caches.has('orrery.mobile.demo-on').then(show,()=>show(true)):show(true));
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
