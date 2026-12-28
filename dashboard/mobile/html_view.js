// Only the local cockpit supplies code. A peer supplies document data, never a viewer.
import '/view/conversation/html.js';

export function mount({view,head,close,state,edit,session,data,ref,target,scene,live,fetch}){
 // Inline frames inherit script-src. Keep the phone's strict policy and mount the PC
 // frame in a fixed empty document with its own policy, never in the shell.
 const host=document.createElement('iframe');
 host.title='HTML preview';
 host.style.cssText='display:block;width:100%;height:100%;border:0';
 host.src='/view/conversation/html-host';
 let life,transport,noting=false;
 const pencil=edit?.cloneNode(true);
 const notes=()=>transport?.postMessage({type:'notes',on:noting,ranges:true});
 const missing=()=>{if(live())state.textContent='Image unavailable';};
 if(edit){
  pencil.className='icon-button doc-comment-trigger';
  pencil.title='Add comment';pencil.setAttribute('aria-label','Add comment on selection');
  pencil.onpointerdown=pencil.onmousedown=e=>e.preventDefault();
  pencil.onclick=()=>transport?.postMessage({type:'quoteRange'});
  edit.disabled=true;
  edit.setAttribute('aria-pressed','false');
  edit.onclick=()=>{
   noting=!noting;
   edit.setAttribute('aria-pressed',String(noting));
   edit.classList.toggle('is-active',noting);
   pencil.remove();notes();session.then(s=>s?.showInk(noting));
  };
  head.insertBefore(edit,close);
 }
 function show(){
  if(!live())return;
  life?.abort();life=new AbortController();
  transport=null;
  const {signal}=life,requested=new Set();
  signal.addEventListener('abort',()=>pencil?.remove(),{once:true});
  let resume=scene,remaining=24*1024*1024,queue=Promise.resolve();
  function image(name,port){
   if(!target)return missing(); // A sticker grants only its HTML, never a second path.
   if(typeof name!=='string'||!name||name.length>400||requested.has(name)||requested.size>=80)return;
   requested.add(name);
   queue=queue.then(async()=>{
    if(signal.aborted)return;
    if(remaining<=0)return missing();
    const image=Array.from(new TextEncoder().encode(name),b=>b.toString(16).padStart(2,'0')).join('');
    const query=new URLSearchParams({name:target.key,ref,html:'1',image});
    const r=await fetch(target.prefix+'/view/conversation/preview?'+query,{signal,cache:'no-store',referrerPolicy:'no-referrer'});
    const {png}=await r.json();
    if(signal.aborted)return;
    if(typeof png!=='string'||(remaining-=png.length)<0)return missing();
    port.postMessage({type:'image',name,png});
   }).catch(()=>{if(!signal.aborted)missing();});
  }
  window.OrreryHtml.frame(host.contentDocument.body,data.text,async(msg,port,shell)=>{
   if(!live()||signal.aborted)return;
   if(!transport){
    transport=port;
    notes();
    state.textContent='';
    if(edit){
     const ready=await session;
     if(signal.aborted)return;
     if(ready){
      edit.disabled=false;
      ready.enablePaper(view,()=>window.OrreryHtml.capture(transport),t=>{state.textContent=t;},live,edit)
       .catch(()=>ready.penUnavailable(edit));
     }
     else state.textContent='Comments unavailable right now.';
    }
   }
   if(msg.type==='image')return image(msg.name,port);
   if(msg.type==='missing')return missing();
   if(msg.type==='moved'){state.textContent='View changed. Select the area again.';return;}
   const {page,step,heading,text,box}=msg;
   if(msg.type==='range'&&noting){
    if(!Array.isArray(box)||box.length!==4||!box.every(Number.isFinite))return pencil.remove();
    const r=host.getBoundingClientRect(),[x,y,,h]=box;
    if(y+h<0||y>r.height)return pencil.remove();
    pencil.style.left=Math.max(r.left+8,Math.min(r.left+x,r.right-52))+'px';
    const top=y+h+70<=r.height?y+h+22:y-66;
    pencil.style.top=Math.max(r.top,Math.min(r.top+top,r.bottom-48))+'px';
    if(!pencil.isConnected)view.parentElement.append(pencil);
    return;
   }
   if(msg.type==='read'&&Number.isSafeInteger(page)&&Number.isSafeInteger(step)){
    if(resume){port.postMessage({type:'restore',page:resume.page,step:resume.step});resume=null;return;}
    scene={page,step};
   }
   if(msg.type!=='selection'||!noting||typeof text!=='string'||!text.trim()||typeof heading!=='string'||
      !Array.isArray(box)||box.length!==4||!box.every(Number.isFinite))return;
   if(text.length>512){state.textContent='Select up to 512 characters.';return;}
   const [x,y,w,h]=box,r=host.getBoundingClientRect();
   if(x<0||y<0||x>=shell.clientWidth||y>=shell.clientHeight||w<0||h<0||w>shell.clientWidth||h>shell.clientHeight)return;
   const title=[Number.isSafeInteger(page)&&page>0?'Slide '+page:'',heading.slice(0,160)].filter(Boolean).join(' · ');
   state.textContent='';
   pencil.remove();
   const htmlScene={page:Number.isSafeInteger(page)?page:0,step:scene?.step||0};
   (await session)?.openForHtml({text,heading:title,htmlScene,rect:new DOMRect(r.left+x,r.top+y,w,h)});
  },signal,edit,()=>view.parentElement?.querySelector('.doc-comment-popover:not([hidden]),.doc-comment-sheet'));
 }
 const demo=new MutationObserver(show);
 // Reattaching a sticker recreates the iframe's browsing context.
 host.onload=async()=>{
  if(!live())return;
  if(host.contentDocument?.body?.id!=='html-host'){state.textContent='Could not load HTML preview.';return;}
  if(edit)await import('/view/visual/conversation_ink.js').catch(()=>{});
  if(!live())return;
  demo.observe(document.documentElement,{attributes:true,attributeFilter:['data-demo']});
  show();
 };
 view.replaceChildren(host);
 return ()=>{host.onload=null;demo.disconnect();life?.abort();};
}
