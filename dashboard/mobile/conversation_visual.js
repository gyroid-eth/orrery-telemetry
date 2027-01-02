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
  read(note.visual.id).then(async frame=>{
   if(!frame||!button.isConnected)return;
   const img=new Image();img.alt='';button.prepend(img);
   if(!note.ink){img.src=frame.thumbnail;return;}
   await import('/view/visual/conversation_ink.js');
   await root.OrreryInk.thumbnail(img,note.ink,frame.thumbnail);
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
   if(note.ink&&(!frame||frame.id!==note.ink.version))throw Error('Snapshot changed.');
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
  const {session,state,notify}=contexts.get(body);
  const still=video||mesh;
  const layer=document.createElement('div'),marks=document.createElement('div'),wrap=document.createElement('div');
  wrap.style.cssText='position:relative;width:fit-content;margin:auto;max-width:100%';
  if(video){
   wrap.style.width=video.displayWidth||'fit-content';
   image.style.cssText='display:block;width:100%;max-height:55vh';
  }
  if(video){image.before(wrap);wrap.append(image,marks,layer);wrap.hidden=true;}
  marks.className='doc-comment-marks';layer.className='doc-region-layer';
  let active=false,api,ticket=0,controls;
  // Keep the rim vertices in IndexedDB, outside the synchronous draft.
  const projection=new Map();
  let repaint;
  function remember(id,{start,distance,bore,section,span}){
   projection.set(id,{start,distance,bore,section,span});
  }
  function projected(visual){
   if(!visual.measured)return visual;
   const id=visual.id;
   if(!projection.has(id)){
    projection.set(id,null);
    read(id).then(frame=>{
     if(!frame||!isCurrent())return;
     remember(id,frame);repaint?.();
    }).catch(()=>{});
   }
   return {...visual,...projection.get(id)};
  }
  function redraw(list,batch){
   repaint=()=>redraw(list,batch);
   const entries=[];
   list.forEach(n=>{
    const index=batch.indexOf(n);
    if(video?.showRange&&n.videoRange)entries.push({index,note:{imageRegionProof:n.id},item:{range:n.videoRange}});
    if(n.visual&&(video?!n.visual.mesh:!n.ink&&n.visual.version===mesh.version))entries.push({index,note:{imageRegionProof:n.id},item:{frame:projected(n.visual),ink:n.ink}});
   });
   (video||mesh).pins(entries,id=>api.jump(id));
  }
  function toggle(next=!active,draw=false){
   ++ticket;active=next;wrap.hidden=!active;layer.classList.toggle('is-active',active);
   onToggle(active);api?.showInk(active);api?.paintMarks();
   if(draw)api?.drawInk();
  }
  async function jump(n){
   const id=++ticket;
   if(n.videoRange&&video?.showRange){toggle(false);video.showRange(n.videoRange);return;}
   const saved=await read(n.visual?.id).catch(()=>null);
   if(!isCurrent()||id!==ticket)return;
   if(!saved){state.textContent='Frame unavailable. Draft kept.';return;}
   if(mesh&&n.visual.version!==mesh.version){state.textContent='Model changed. Reopen it.';return;}
   api?.showInk(false);
   still.show(saved);toggle(true);
   if(n.ink)api?.drawInk();
  }
  session({getDocEl:()=>wrap,getMarksHost:()=>marks,onChange:redraw,onJump:jump,
   visible:n=>active&&video?.matches(n.visual)}).then(s=>{
    if(!isCurrent())return;
    if(!s){state.textContent='Comments unavailable. Reopen the preview.';return;}
    api=s;s.paintMarks();
    if(controls)s.dockVideo(controls,video.note);
    if(mesh&&!mesh.inkMode)return;
    s.enableInk({active,current:isCurrent,notify,scene:()=>still.frame()?.id,zoom:()=>{},
     onMode(enabled,bind){
      if(mesh)mesh.inkMode(enabled,bind);
      else if(enabled){
       const f=video.frame();
       bind(wrap,760*(f.height||image.naturalHeight)/(f.width||image.naturalWidth));
      }
     },
     capture:()=>capture([0,0,10000,10000]),
    }).catch(()=>{if(isCurrent())s.penUnavailable();});
   });
  if(video)root.OrreryMobileDocComments.bindRegionDraw(layer,{isActive:()=>active,onCommit:select,onSmall:()=>notify('Drag across the frame to draw a box.')});
  function capture(box){
    const frame=still.frame(),id=crypto.randomUUID();
    const {pos,area,width,height,camera}=frame;
    const visual=mesh?{id,mesh:true,version:mesh.version,pos,area,width,height,camera}:
     {id,seconds:frame.seconds,...(frame.range?{range:frame.range}:{}),origWidth:width||image.naturalWidth,origHeight:height||image.naturalHeight};
    if(mesh&&(frame.start||frame.bore||frame.section)){
     visual.measured=true;remember(id,frame);
    }
    pending.set(id,frame);
    store(s=>s.put(frame,id)).then(()=>pending.delete(id),()=>{
     if(isCurrent())state.textContent='Frame kept in this tab only.';
    });
    return {box,visual,...still.describe(box)};
  }
  function select(box,rect){
    if(!api)return notify('Comments not ready. Try again.');
    if(video&&!canResume())return notify('Finish the open note, voice input or upload first.');
    api.openForArea({rect,...capture(box)});
  }
  const canResume=()=>!root.OrreryMobileTerminal.attachmentBusy()&&(!api||api.canResume());
  function selectRange(videoRange,description,rect){
   if(!api)return notify('Comments not ready. Try again.');
   if(api.openForSelection({...description,videoRange,rect})===false)notify('Finish the open note first.');
  }
  return {toggle,select,selectRange,canResume,
   dockVideo(value){controls=value;api?.dockVideo(controls,video.note);},
   exitInk(){api?.showInk(false);api?.showInk(active);},
   dismiss(){
    if(video&&!canResume()){notify('Finish the open note, voice input or upload first.');return false;}
    api?.dismissLayer();return true;
   },
   isActive:()=>active,dispose(){++ticket;wrap.remove();},releaseVoice(){}};
 }
 function mount({viewer,box,head,close,view,state,x,v,label,agent,current,recipient,region,pngBytes,editable,loadDocComments,previewButton,openDocCommentSession}){
  const path=v.document_path||x.path||v.label||label;
  let tool,closed=false;
  const isCurrent=()=>{
   if(closed||!box.isConnected)return false;
   if(current())return true;
   state.textContent='Preview changed. Reopen it to add notes.';
   state.style.visibility='visible';
   return false;
  };
  const session=options=>openDocCommentSession({agent,source:x,path,storagePath:v.document_path||x.path||(x.ref?'ref:'+x.ref:label),
   host:box,head,getScrollHost:()=>view,isCurrent:recipient,meshVersion:v.mesh_version,pngBytesFn:pngBytes,imageRegionTarget:region,...options});
  // Keep feedback in this preview, above the ink and outside the layout.
  // Inserting a status row moves the timeline under the user's finger.
  const notice=document.createElement('div');
  notice.className='doc-comment-status pin-warning';
  notice.style.pointerEvents='none';
  notice.setAttribute('role','status');
  let timer;
  function notify(message){
   if(!isCurrent())return;
   clearTimeout(timer);
   notice.textContent=message;box.append(notice);
   const clear=()=>{if(notice.textContent===message)notice.remove();};
   timer=setTimeout(clear,3000);
   return clear;
  }
  contexts.set(view,{session,state,notify});
  function iconButton(cls,icon,title,fn){
   const b=previewButton(cls,icon==='edit'?'pencil':icon==='network'?'graph':icon,title);b.onclick=fn;return b;
  }
  function dispose(){closed=true;clearTimeout(timer);notice.remove();tool?.dispose();contexts.delete(view);}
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
   function unavailable(){
    if(!isCurrent())return;
    dispose();state.textContent='Video unavailable. Reopen the preview.';
   }
   if(viewer.error)return unavailable();
   viewer.addEventListener('error',unavailable,{once:true});
   tool=root.OrreryVideoRegion.mount({viewer,body:view,host:box,ref:x,data:v,mediaRef:{media:v.media_ref},
    actions:head,closeButton:close,iconButton,owner:agent,isCurrent,notify});
   if(!tool)state.textContent='Video notes unavailable. Reopen the preview.';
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
