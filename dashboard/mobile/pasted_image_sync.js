// The Reader owns the files. A subscription only owns a snapshot and a cursor.
// No composer text, file names or upload markers belong on this transport.
(()=>{
'use strict';
const hex=bytes=>Array.from(new Uint8Array(bytes),v=>v.toString(16).padStart(2,'0')).join('');
const secret=()=>hex(crypto.getRandomValues(new Uint8Array(24)));
const version=p=>({id:p.id,rev:p.rev});
const limit=10*1024*1024;
const mimeOf=file=>file.type||(/\.png$/i.test(file.name)?'image/png':/\.webp$/i.test(file.name)?'image/webp':'image/jpeg');
const dataOf=async file=>new Promise((resolve,reject)=>{
 const reader=new FileReader();
 reader.onload=()=>resolve(reader.result.split(',')[1]);
 reader.onerror=()=>reject(Error('image_invalid'));reader.readAsDataURL(file);
});
const hash=async file=>hex(await crypto.subtle.digest('SHA-256',await file.arrayBuffer()));
const demo=()=>window.OrreryDemo?.on||document.documentElement.dataset.demo==='on'||
 ['pending','failed'].includes(document.documentElement.dataset.demoSync)||new URLSearchParams(location.search).get('demo')==='1';
function deviceId(){
 const key='orrery.ink.device.phone',fresh=secret();
 try{
  const old=localStorage.getItem(key);
  if(/^[a-f0-9]{48}$/.test(old))return old;
  localStorage.setItem(key,fresh);
 }catch{}
 return fresh;
}
const device=deviceId();
async function imageOf(file){
 const img=new Image(),url=URL.createObjectURL(file);
 try{
  img.src=url;await img.decode();
  if(!img.width||!img.height||img.width*img.height>24000000)throw Error('image_limit');
  return img;
 }finally{URL.revokeObjectURL(url);}
}
// Match desktop rounding. A one-unit box is a pin, not a one-pixel crop.
function region(box,{width:w,height:h}){
 const x=Math.min(w-1,Math.round(box[0]*w/10000)),y=Math.min(h-1,Math.round(box[1]*h/10000));
 if(box[2]-box[0]===1&&box[3]-box[1]===1){
  const left=Math.max(0,Math.min(w-128,x-64)),top=Math.max(0,Math.min(h-128,y-64));
  return {point:[x,y],pixels:[left,top,Math.min(w,left+128),Math.min(h,top+128)]};
 }
 return {pixels:[x,y,Math.max(x+1,Math.round(box[2]*w/10000)),Math.max(y+1,Math.round(box[3]*h/10000))]};
}
function raster(img,[x,y,r,b]=[0,0,img.width,img.height],max=8000000){
 const w=r-x,h=b-y,scale=Math.min(1,8192/w,8192/h,Math.sqrt(max/(w*h)));
 const canvas=document.createElement('canvas');
 canvas.width=Math.max(1,Math.floor(w*scale));canvas.height=Math.max(1,Math.floor(h*scale));
 canvas.getContext('2d').drawImage(img,x,y,w,h,0,0,canvas.width,canvas.height);
 return canvas;
}
function unpack(notes,sha){
 return notes.map(({id,box,comment,lines})=>{
  const note={id,box,comment,imageVersion:sha,attachments:[],kind:'area',heading:'Image area',text:box.join(', ')};
  if(lines.length){
   note.kind='ink';note.heading='Ink · 1';note.text='Annotated image';
   note.ink={version:sha,page:1,items:lines.map(([uid,page,pen,raw])=>{
    const xy=new DataView(Uint8Array.from(atob(raw),c=>c.charCodeAt(0)).buffer),line=[];
    for(let i=0;i<xy.byteLength;i+=8)line.push([xy.getFloat32(i,true),xy.getFloat32(i+4,true)]);
    return {uid,page,pen,line,note:''};
   })};
  }
  return note;
 });
}
function pack(notes,height){
 const result=[];
 for(const n of notes){
  if(!/^[0-9a-f]{48}$/.test(n.id))n.id=secret();
  const lines=[];
  for(const a of n.ink?.items||[]){
   a.uid ||= secret();
   if(a.point){
    const x=Math.min(9999,Math.max(0,Math.round(a.point[0]*10000/760)));
    const y=Math.min(9999,Math.max(0,Math.round(a.point[1]*10000/height)));
    result.push({id:a.uid,box:[x,y,x+1,y+1],comment:a.note||'',lines:[]});
   }
   if(!a.line?.length)continue;
   const uid=a.point?(a.pasteLineId??=secret()):a.uid;
   const bytes=new DataView(new ArrayBuffer(a.line.length*8));
   a.line.forEach(([x,y],i)=>{bytes.setFloat32(i*8,x,true);bytes.setFloat32(i*8+4,y,true);});
   const {type,w,color,alpha,dark}=a.pen;
   let raw='';
   for(const v of new Uint8Array(bytes.buffer))raw+=String.fromCharCode(v);
   lines.push([uid,1,{type,w,color,alpha,dark:!!dark},btoa(raw)]);
  }
  if(!n.ink||lines.length||n.comment)result.push({id:n.id,box:n.box,comment:n.comment||'',lines});
 }
 return result;
}

function create(ui){
 let live=null,viewer=null,retry,closed=false,masked=demo();
 const pending=new Set();
 // Detached text never participates in image uploads, claims or sends.
 const recovery=new Set();
 function renderRecovery(panel,make,action){
  if(!recovery.size||demo())return;
  const binding=ui.identity()?.binding;
  for(const draft of recovery){
   if(draft.binding!==binding)continue;
   const row=make('div','paste-recovery'),text=make('textarea');
   text.readOnly=true;text.value=draft.value;
   text.setAttribute('aria-label','Local draft from a closed image');
   row.append(text,action('Copy','',async()=>{
    if(!row.isConnected||demo()||!recovery.has(draft))return;
    try{await navigator.clipboard.writeText(draft.value);}
    catch{text.focus();text.select();}
   }),action('Discard','',()=>{recovery.delete(draft);ui.refresh();}));
   panel.append(row);
  }
 }
 const entries=()=>ui.list().filter(a=>a.paste);
 const find=id=>entries().find(a=>a.paste.id===id);
 const valid=s=>!!s&&s===live&&!document.hidden&&!demo()&&ui.identity()?.binding===s.binding;
 const reason=code=>({'unsupported':'update Cockpit','room_limit':'room limit','store_limit':'storage limit',
  'image_limit':'image limit','image_invalid':'unsupported image','forbidden':'sharing unavailable'}[code]);
 function label(p){
  if(p.conflicts?.size)return 'Resolve drafts in Notes';
  if(ui.remote())return 'This device only · remote conversation';
  if(p.local)return 'This device only · '+p.local;
  if(p.error)return 'Sharing paused · '+p.error;
  if(p.state&&p.state!=='ready')return 'Send pending';
  return '';
 }
 async function request(s,action,extra={}){
  const leaving=action==='leave',image=['put','get','remove'].includes(action);
  if(!leaving&&!valid(s))throw Error('inactive');
  const body={action,name:s.name,key:s.key,device,room:s.room,...extra};
  const controller=new AbortController();
  const abort=()=>controller.abort(),timer=setTimeout(abort,leaving?4000:image?35000:18000);
  if(!leaving)s.controller.signal.addEventListener('abort',abort,{once:true});
  try{
   const response=await fetch('/view/conversation/'+(image?'pasted-image':'ink'),{
    method:'POST',credentials:'same-origin',cache:'no-store',referrerPolicy:'no-referrer',redirect:'error',
    headers:{'Content-Type':'application/json',Accept:'application/json'},body:JSON.stringify(body),
    signal:controller.signal,keepalive:leaving});
   if(!leaving&&!valid(s))throw Error('inactive');
   if([404,405].includes(response.status))throw Error('unsupported');
   const value=await response.json();
   if(!leaving&&!valid(s))throw Error('inactive');
   if(!response.ok||value.ok!==true)throw Error(value.error||(action==='join'&&response.status===400?'unsupported':'unavailable'));
   return value;
  }finally{
   clearTimeout(timer);s.controller.signal.removeEventListener('abort',abort);
  }
 }
 function detach(){
  clearTimeout(retry);
  const s=live;live=null;
  if(!s)return;
  for(const a of entries())if(a.paste.attempted&&!a.paste.rev)a.paste.uncertain=true;
  s.ready();s.controller.abort();
  if(s.room)void request(s,'leave').catch(()=>{});
 }
 function drop(a){
  if(viewer?.id===a.paste.id)ui.close();
  a.paste.removed=true;
  ui.remove(a);
 }
 function update(p,m){
  if(p.rev>m.rev)return;
  if(p.sha&&m.sha256!==p.sha)throw Error('version_conflict');
  if(p.dirty&&p.rev&&m.rev>p.rev){
   if(JSON.stringify(m.notes)!==JSON.stringify(p.sending)){p.error='version conflict';return;}
   // A reconnect can observe our completed push before its reply arrives.
   p.syncedNotes=p.sending;
   if(p.notes===p.sending)p.dirty=false;
  }
  p.rev=m.rev;p.sha=m.sha256;p.state=m.state;p.error='';
  if(!p.dirty&&JSON.stringify(p.notes)!==JSON.stringify(m.notes)){
   p.notes=m.notes;
   if(viewer?.id===p.id)viewer.refresh?.(unpack(p.notes,p.sha));
  }
 }
 async function receive(s,m){
  if(!valid(s))return;
  const a=find(m.id);
  if(a){
   if(a.paste.binding!==s.binding)throw Error('version_conflict');
   if(!a.paste.removing)update(a.paste,m);
   return;
  }
  if(s.skip.has(m.id)||ui.list().length>=10)return;
  const {data,item}=await request(s,'get',version(m));
  const file=new File([Uint8Array.from(atob(data),c=>c.charCodeAt(0))],'image.'+item.mime.split('/')[1],{type:item.mime});
  const img=await imageOf(file);
  if(await hash(file)!==m.sha256||item.sha256!==m.sha256||item.rev!==m.rev||
     file.size!==m.bytes||img.width!==m.width||img.height!==m.height)throw Error('image_invalid');
  if(!valid(s)||find(m.id)||s.skip.has(m.id)||ui.list().length>=10)return;
  const paste={id:m.id,rev:0,binding:s.binding,received:true};update(paste,item);
  ui.list().push({kind:'image',file,label:'Image',url:URL.createObjectURL(file),paste,marker:'[Shared image '+m.id+']'});
 }
 async function listen(s){
  const result=await request(s,'join',{client:secret(),target:s.target});
  if(result.pasted!==1||!result.room)throw Error('unsupported');
  s.room=result.room;
  let seq=result.seq;
  for(const m of result.items)await receive(s,m);
  if(!valid(s))return;
  for(const a of entries()){
   const p=a.paste;
   if((p.rev||p.uncertain)&&!result.items.some(m=>m.id===p.id))p.error='not in current snapshot';
   else start(a,s);
  }
  s.ready();if(entries().length)ui.refresh();
  while(valid(s)){
   const {events}=await request(s,'wait');
   for(const raw of events){
    const [,number,op,m]=JSON.parse(raw);
    if(!valid(s))return;
    if(number<=seq)continue;
    if(number!==++seq)throw Error('gap');
    if(op==='set')await receive(s,m);
    else{
     const a=find(m.id);
     if(a&&m.rev>=a.paste.rev){
      if(a.paste.conflicts?.size){
       const p=a.paste;
       for(const {value} of p.conflicts)recovery.add({binding:s.binding,value});
       if(p.dirty){
        for(const {id,comment} of p.notes){
         if(comment&&p.syncedNotes?.find(n=>n.id===id)?.comment!==comment){
          recovery.add({binding:s.binding,value:comment});
         }
        }
       }
       drop(a);
      }else if(a.paste.dirty&&!a.paste.removing)a.paste.error='removed remotely';
      else drop(a);
     }
    }
   }
   if(events.length&&valid(s))ui.refresh();
  }
 }
 function sync(){
  const identity=ui.remote()?null:ui.identity();
  if(closed||document.hidden||demo()||!identity){
   detach();
   if(viewer&&demo())ui.close();
   return;
  }
  if(live?.binding!==identity.binding){
   detach();
   const s=live={...identity,controller:new AbortController(),key:secret(),skip:pending};
   s.join=new Promise(resolve=>{s.ready=resolve;});
   listen(s).catch(error=>{
    s.ready();
    if(s!==live)return;
    const local=reason(error.message);
    if(!s.room&&local){
     s.local=local;
     for(const a of entries())start(a,s);
     if(entries().length)ui.refresh();
     return;
    }
    detach();
    retry=setTimeout(sync,1500);
   });
  }
  for(const a of entries())start(a,live);
 }
 function start(a,s){
  const p=a.paste;
  if(p.local||p.removed||p.removing||p.error||p.task||!s)return;
  if(p.binding&&p.binding!==s.binding){p.error='recipient changed';return;}
  p.binding=s.binding;
  if(s.local){
   if(p.rev||p.attempted)p.error='check registration';
   else p.local=s.local;
   return;
  }
  if(!s.room||p.rev&&(!p.dirty||p.state!=='ready'))return;
  p.task=(async()=>{
   if(!p.rev){
    p.sha=await hash(a.file);
    const data=await dataOf(a.file);
    if(p.removing||p.removed||!valid(s))return;
    p.attempted=true;
    const {item}=await request(s,'put',{id:p.id,rev:0,sha256:p.sha,mime:mimeOf(a.file),data});
    if(!p.removing&&!p.removed)update(p,item);
   }
   while(valid(s)&&p.dirty&&!p.removing&&!p.removed&&!p.error){
    const notes=p.sending=p.notes;
    const {item}=await request(s,'push',{delta:{...version(p),notes}});
    if(p.removed||p.rev>item.rev)return;
    p.syncedNotes=notes;
    if(p.notes===notes)p.dirty=false;
    p.rev=item.rev;p.state=item.state;
   }
  })().catch(error=>{
   if(s!==live||p.removed||p.removing)return;
   if(error.message==='notes_limit'){
    p.error='annotation limit';return;
   }
   // A post-put permission recheck can fail after the server stored the image.
   if(!p.rev&&error.message!=='forbidden'&&reason(error.message)&&!p.uncertain)p.local=reason(error.message);
   else{
    p.uncertain=true;p.error=error.message==='version_conflict'?'version conflict':'check registration';
    detach();retry=setTimeout(sync,1500);
   }
  }).finally(()=>{
   p.task=null;
   if(valid(s)&&!p.removed)ui.refresh();
   if(s!==live&&live)start(a,live);
  });
 }
 function add(a){
  const p=a.paste={id:secret(),rev:0,notes:[]};
  if(ui.remote())p.local='remote conversation';
  else if(a.file.size>limit)p.local='image limit';
  else if(!ui.identity())p.local='identity unavailable';
  else start(a,live);
 }
 async function remove(a){
  const p=a.paste,expected=version(p),confirmed=p.notes.length>0||!!p.conflicts?.size;
  if(p.removing||p.removed||p.state&&p.state!=='ready')return;
  if(confirmed&&!window.confirm('Remove image and annotations?'))return;
  p.removing=true;
  try{
   if(!p.local&&(p.attempted||p.rev)){
    if(live?.binding===p.binding)await live.join;
    if(!live?.room||live.binding!==p.binding)throw Error();
    await request(live,'remove',{...expected,confirmed});
   }
   if(!p.removed)drop(a);
  }catch{
   if(!p.removed&&!closed&&window.confirm('Could not remove the shared image. Remove from this draft only?')){
    pending.add(p.id);drop(a);
   }
  }
  finally{p.removing=false;ui.refresh();}
 }
 async function open(a){
  const p=a.paste;
  const current=()=>find(p.id)===a&&!closed&&!demo()&&!document.hidden;
  if(!current()||p.state&&p.state!=='ready')return;
  try{
   const img=await imageOf(a.file),sha=await hash(a.file);
   let canvas=raster(img),data=canvas.toDataURL().split(',')[1];
   while(data.length>6*1024*1024){
    canvas=raster(img,undefined,canvas.width*canvas.height*.6);
    data=canvas.toDataURL().split(',')[1];
   }
   if(!current())return;
   // Device-only drafts skip the shared upload that normally sets the digest.
   if(p.sha&&p.sha!==sha)throw Error('version_conflict');
   p.sha=sha;
   const paste={id:p.id,current,conflicts:p.conflicts??=new Set(),refreshLabel:ui.refresh,notes:unpack(p.notes,sha),
    detach(){if(viewer===paste)viewer=null;},
    save(notes){
     if(!current()||p.state&&p.state!=='ready')return false;
     if(p.error==='annotation limit')p.error='';
     if(!p.dirty)p.syncedNotes=p.notes;
     p.notes=pack(notes,760*img.height/img.width);p.dirty=true;
     start(a,live);ui.refresh();return true;
    }};
   viewer=paste;
   await ui.preview(paste,{ok:true,kind:'image',mime:'image/png',data,image_version:sha,
    width:canvas.width,height:canvas.height,orig_width:img.width,orig_height:img.height});
  }catch{ui.warn('Image preview unavailable.');}
 }
 async function decorate(a,img){
  const p=a.paste;
  img.tabIndex=0;img.setAttribute('role','button');
  img.setAttribute('aria-label',['Open image for notes',label(p)].filter(Boolean).join(' · '));
  img.onclick=()=>open(a);
  img.onkeydown=e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();open(a);}};
  if(!p.notes.length)return;
  try{
   await import('/view/visual/conversation_ink.js');
   const notes=unpack(p.notes,p.sha);
   let url;
   if(window.OrreryInk.pasteThumbnail)url=await dataURL(await window.OrreryInk.pasteThumbnail(a.url,notes));
   else{
    const canvas=raster(await imageOf(a.file),undefined,320*320),g=canvas.getContext('2d');
    for(const n of notes){
     if(n.ink)continue;
     const [x,y,r,b]=n.box.map((v,i)=>v*(i%2?canvas.height:canvas.width)/10000);
     g.strokeStyle='#ffc565';g.lineWidth=6;g.strokeRect(x,y,r-x,b-y);
    }
    const items=notes.flatMap(n=>n.ink?.items||[]);
    url='data:image/png;base64,'+(await window.OrreryInk.compose({items},canvas,true)).data;
   }
   if(img.isConnected&&!demo())img.src=url;
  }catch{if(img.isConnected)img.alt='Annotated image';}
 }
 async function dataURL(blob){return 'data:image/png;base64,'+await dataOf(blob);}


 // Freeze the exact versions used for rendering. Recheck before claim and commit.
 async function prepare(wire,upload,ids,otherCount=0,bundle=null){
  const all=[...ui.list()],held=entries(),versions=[],notes=[...(bundle?.notes||[])],previews=[],quote=window.OrreryDocumentQuote;
  const attachments=all.map(({marker,label,kind},i)=>({marker,label:label||'Image '+(i+1),kind}));
  const unchanged=()=>held.length===entries().length&&held.every((a,i)=>
   entries()[i]===a&&a.paste.notes===versions[i].notes&&a.paste.rev===versions[i].rev&&!a.paste.removing&&!a.paste.conflicts?.size);
  if(demo())throw Error('changed');
  for(const a of held){
   const p=a.paste;
   if(p.uncertain&&!p.rev)throw Error('changed');
   if(!p.local&&live)await live.join;
   start(a,live);
   if(p.task)await p.task;
   if(p.conflicts?.size||p.removing||p.removed||p.error||(!p.local&&(!live?.room||!valid(live)||p.binding!==live.binding||
       !p.rev||p.dirty||p.state!=='ready')))throw Error('changed');
   versions.push({...version(p),notes:p.notes});
  }
  if(ui.list().length+otherCount+versions.reduce((n,p)=>n+p.notes.length,0)>10)throw Error('changed');
  const annotated=versions.some(p=>p.notes.length);
  if(annotated&&!bundle){
   // Only strip the generated trailer. A user's own marker-like text is content.
   const tail=attachments.map(a=>a.marker).join(' ');
   if(wire!==tail&&!wire.endsWith(' '+tail))throw Error('changed');
   wire=wire.slice(0,-tail.length).trimEnd();
  }
  for(const [i,a] of held.entries()){
   const p=a.paste;
   const index=all.indexOf(a),original=attachments[index];
   if(p.received){
    const stored=await upload(a.file);
    if(annotated||bundle)original.marker=stored;
    else{
     if(!wire.includes(a.marker))throw Error('changed');
     wire=wire.replace(a.marker,()=>stored);
    }
   }
   if(!versions[i].notes.length)continue;
   const img=await imageOf(a.file);
   const unpacked=unpack(versions[i].notes,p.sha);
   for(const n of unpacked){
    if(!unchanged())throw Error('changed');
    let data,area;
    if(n.ink){
     await import('/view/visual/conversation_ink.js');
     // Shared pins travel separately from the strokes. Restore the numbered
     // badges only in this render copy, never in the synchronized draft.
     for(const pin of unpacked){
      if(pin.ink||!pin.comment?.trim()||!region(pin.box,img).point)continue;
      const [x,y]=pin.box;
      n.ink.items.push({point:[x*760/10000,y*760*img.height/(10000*img.width)],note:pin.comment,pen:{type:0}});
     }
     data=(await window.OrreryInk.compose({...n.ink,blob:a.file})).data;
    }else{
     area=region(n.box,img);
     data=raster(img,area.pixels).toDataURL().split(',')[1];
    }
    const bytes=Uint8Array.from(atob(data),c=>c.charCodeAt(0));
    if(bytes.length>limit)throw Error('changed');
    const file=new File([bytes],'annotation.png',{type:'image/png'});
    const cropRef=await upload(file);
    previews.push({kind:'image',file,label:'Crop'});
    const receipt=quote.markerBase(cropRef);
    const note={path:'Image '+(index+1),cropRef,comment:n.comment};
    if(n.ink){
     note.heading='Ink · 1';
     note.text='Annotated page 1 · '+receipt;
     note.comment=window.OrreryInk.instruction(n.ink,n.comment);
    }else{
     const [x0,y0,x1,y1]=area.pixels;
     const fmt=quote.formatImageAreaNote({x0,y0,x1,y1,width:img.width,height:img.height,sha256:p.sha,cropRef,cropLabel:receipt});
     if(!fmt)throw Error('changed');
     Object.assign(note,fmt);
     if(area.point){
      note.heading='Image point · '+area.point.join(',')+' px';
      note.text=note.text.replace('; oriented','; point x,y='+area.point.join(',')+'; oriented');
     }
    }
    notes.push(note);
   }
  }
  if(!unchanged())throw Error('changed');
  const pastes=held.filter(a=>!a.paste.local).map(a=>version(a.paste));
  const formatted=annotated||bundle?quote.formatPins({summary:bundle?bundle.summary:wire,attachments,notes}):null;
  return {wire,formatted,previews,unchanged,async claim(){
   if(!unchanged()||demo()||closed||document.hidden)throw Error('changed');
   if(!pastes.length)return;
   const {taken}=await request(live,'claim',{pastes,ids});
   if(!/^[a-f0-9]{48}$/.test(taken)||!unchanged())throw Error('changed');
   window.dispatchEvent(new CustomEvent('ink-ready',{detail:{ticket:taken,ids}}));
   return taken;
  },pending(){for(const p of pastes)pending.add(p.id);},
  settle(state){if(state==='refused')for(const p of pastes)pending.delete(p.id);}};
 }
 const life=new AbortController();
 document.addEventListener('visibilitychange',sync,{signal:life.signal});
 window.addEventListener('pagehide',detach,{signal:life.signal});
 window.addEventListener('pageshow',sync,{signal:life.signal});
 const observer=new MutationObserver(()=>{
  if(masked===demo())return;
  masked=demo();sync();if(entries().length||recovery.size)ui.refresh();
 });
 observer.observe(document.documentElement,{attributes:true,attributeFilter:['data-demo','data-demo-sync']});
 return {add,remove,prepare,label,decorate,demo,sync,renderRecovery,stop(){
  closed=true;observer.disconnect();life.abort();detach();
 }};
}
window.OrreryPastedImageSync={create};
})();
