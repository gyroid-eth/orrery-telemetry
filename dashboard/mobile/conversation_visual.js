/* Phone bindings for the cockpit's frame capture and projection tools. */
(function(root){
 'use strict';
 const scripts=new Map(),contexts=new WeakMap();
 function load(name){
  if(!scripts.has(name))scripts.set(name,new Promise((resolve,reject)=>{
   const s=document.createElement('script');
   s.src='/view/visual/conversation_'+name+'.js';s.onload=()=>resolve();
   s.onerror=()=>{scripts.delete(name);s.remove();reject(Error('Viewer unavailable.'));};
   document.head.append(s);
  }));
  return scripts.get(name);
 }
 // Store only marked stills, never the source document. Keep large PNGs out
 // of the synchronous draft rewrite on each keystroke.
 const pending=new Map();
 function store(operation){
  return new Promise((resolve,reject)=>{
   const request=indexedDB.open('orrery.mobile.stills',1);
   request.onupgradeneeded=()=>request.result.createObjectStore('frames');
   request.onerror=()=>reject(request.error);
   request.onsuccess=()=>{
    const db=request.result,t=db.transaction('frames','readwrite');
    const result=operation(t.objectStore('frames'));
    t.oncomplete=()=>resolve(result?.result);t.onabort=()=>reject(t.error);
    db.close();
   };
  });
 }
 async function read(id){
  if(pending.has(id))return pending.get(id);
  return store(s=>s.get(id));
 }
 function prune(previous,notes){
  for(const {id} of previous?.map(n=>n.visual).filter(Boolean)||[]){
   if(!notes.some(n=>n.visual?.id===id)){
    pending.delete(id);store(s=>s.delete(id)).catch(()=>{});
   }
  }
 }
 function thumbnail(button,note){
  read(note.visual.id).then(frame=>{
   if(!frame||!button.isConnected)return;
   const img=new Image();img.alt='';img.src=frame.thumbnail;button.prepend(img);
  }).catch(()=>{});
 }
 const verified=new WeakMap();
 async function verifyModel(note,signal){
  const {prefix,body}=note.region;
  const url=prefix+'/view/conversation/preview?'+new URLSearchParams({name:body.name,ref:body.ref});
  const key=JSON.stringify([url,note.path,note.visual.version]);
  // All pins of one model share one check for this send only.
  if(!verified.has(signal))verified.set(signal,new Set());
  if(verified.get(signal).has(key))return;
  const source={reference:async()=>{
   const response=await fetch(url,{signal,credentials:'same-origin',cache:'no-store'});
   if(!response.ok)throw Error('Model unavailable.');
   return response.json();
  }};
  await root.OrreryMesh.verify(source,{ref:body.ref,version:note.visual.version,path:note.path},signal);
  verified.get(signal).add(key);
 }
 async function prepare(note,signal){
  try{
   await load(note.visual.mesh?'mesh':'video_region');
   const frame=await read(note.visual.id);
   if(note.visual.mesh){
    const scope={request:()=>verifyModel(note,signal)};
    return await root.OrreryMesh.prepare({...note,scope,frame},signal);
   }
   return await root.OrreryVideoRegion.prepare({...note,...note.visual,frame},signal);
  }catch(_){return {error:note.visual.mesh?'Model changed or unavailable. Reopen it. Draft kept.':'Frame unavailable. Draft kept.'};}
 }
 function pixelsOf(box,w,h){
  const [x,y,r,b]=box.map((p,i)=>Math.round(p*(i%2?h:w)/10000));
  return [x,y,Math.max(x+1,r),Math.max(y+1,b)];
 }
 function picker({body,image,video,mesh,onToggle,isCurrent}){
  const {session,state}=contexts.get(body);
  const layer=document.createElement('div'),marks=document.createElement('div'),wrap=document.createElement('div');
  wrap.style.cssText='position:relative;width:fit-content;margin:auto;max-width:100%';
  if(video)image.style.cssText='display:block;max-width:100%;max-height:55vh';
  if(video){image.before(wrap);wrap.append(image,marks,layer);wrap.hidden=true;}
  marks.className='doc-comment-marks';layer.className='doc-region-layer';
  let active=false,api,ticket=0;
  function redraw(list,batch){
   const entries=[];
   list.forEach(n=>{
    const index=batch.indexOf(n);
    if(n.visual&&(video?!n.visual.mesh:n.visual.version===mesh.version))entries.push({index,note:{imageRegionProof:n.id},item:{frame:n.visual}});
   });
   (video||mesh).pins(entries,id=>api.jump(id));
  }
  function toggle(next=!active){
   ++ticket;active=next;wrap.hidden=!active;layer.classList.toggle('is-active',active);
   onToggle(active);api?.paintMarks();
  }
  async function jump(n){
   const id=++ticket;
   const saved=await read(n.visual?.id).catch(()=>null);
   if(!isCurrent()||id!==ticket)return;
   if(!saved){state.textContent='Frame unavailable. Draft kept.';return;}
   if(mesh&&n.visual.version!==mesh.version){state.textContent='Model changed. Reopen it.';return;}
   (video||mesh).show(saved);toggle(true);
  }
  session({getDocEl:()=>wrap,getMarksHost:()=>marks,onChange:redraw,onJump:jump,
   visible:n=>active&&video?.matches(n.visual)}).then(s=>{api=s;if(s)s.paintMarks();});
  if(video)root.OrreryMobileDocComments.bindRegionDraw(layer,{isActive:()=>active&&!!api,onCommit:select});
  function select(box,rect){
    if(!api)return;
    const frame=(video||mesh).frame(),id=crypto.randomUUID();
    const {pos,area,width,height,camera}=frame;
    const visual=mesh?{id,mesh:true,version:mesh.version,pos,area,width,height,camera}:
     {id,seconds:frame.seconds,origWidth:image.naturalWidth,origHeight:image.naturalHeight};
    pending.set(id,frame);
    store(s=>s.put(frame,id)).then(()=>pending.delete(id),()=>{
     if(isCurrent())state.textContent='Frame kept in this tab only.';
    });
    api.openForArea({box,rect,visual,...(video||mesh).describe(box)});
  }
  const canResume=()=>!root.OrreryMobileTerminal.attachmentBusy()&&(!api||api.canResume());
  return {toggle,select,canResume,dismiss(){api?.dismissLayer();return true;},isActive:()=>active,dispose(){++ticket;wrap.remove();},releaseVoice(){}};
 }
 function mount({viewer,box,head,close,view,state,x,v,label,agent,current,recipient,region,pngBytes,editable,loadDocComments,previewButton,openDocCommentSession}){
  const path=v.document_path||x.path||v.label||label;
  let tool,closed=false;
  const isCurrent=()=>!closed&&current();
  const session=options=>openDocCommentSession({agent,source:x,path,storagePath:v.document_path||x.path||(x.ref?'ref:'+x.ref:label),
   host:box,head,getScrollHost:()=>view,isCurrent:recipient,meshVersion:v.mesh_version,pngBytesFn:pngBytes,imageRegionTarget:region,...options});
  contexts.set(view,{session,state});
  function iconButton(cls,icon,title,fn){
   const b=previewButton(cls,icon==='edit'?'pencil':icon==='network'?'graph':icon,title);b.onclick=fn;return b;
  }
  function dispose(){closed=true;tool?.dispose();contexts.delete(view);}
  Promise.all([load(viewer?'video_region':'mesh'),viewer||editable?loadDocComments():null]).then(()=>{
   if(!isCurrent())return;
   if(!root.showToast)root.showToast=message=>{
    const output=document.querySelector('.conversation-preview-status');
    if(output)output.textContent=message;
   };
   if(!viewer){
    const source={reference:async()=>pngBytes(v.data).buffer};
    tool=root.OrreryMesh.mount({body:view,source,ref:{id:x.ref},data:v,host:box,actions:head,closeButton:close,
     iconButton,owner:agent,isCurrent,editable});
    return;
   }
   viewer.addEventListener('error',dispose,{once:true});
   tool=root.OrreryVideoRegion.mount({viewer,body:view,host:box,ref:x,data:v,mediaRef:{media:v.media_ref},
    actions:head,closeButton:close,iconButton,owner:agent,isCurrent});
  }).catch(()=>{if(isCurrent())state.textContent='Comments unavailable right now.';});
  return {dispose};
 }
 root.OrreryPdfRegionNote={
  point:(r,x,y)=>[Math.round(10000*(x-r.left)/r.width),Math.round(10000*(y-r.top)/r.height)],
  area:([x,y],[a,b])=>x===a||y===b?null:[Math.min(x,a),Math.min(y,b),Math.max(x,a),Math.max(y,b)]
 };
 root.OrreryImageRegionNote={mount:picker,pixelsOf};
 root.OrreryMobileVisual={mount,prepare,prune,thumbnail};
})(window);
