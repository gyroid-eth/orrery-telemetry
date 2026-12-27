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
 const missing=()=>{if(live())state.textContent='Image unavailable';};
 if(edit){
  edit.disabled=true;
  edit.setAttribute('aria-pressed','false');
  edit.onclick=()=>{
   noting=!noting;
   edit.setAttribute('aria-pressed',String(noting));
   edit.classList.toggle('is-active',noting);
   transport?.postMessage({type:'notes',on:noting});
  };
  head.insertBefore(edit,close);
 }
 function show(){
  if(!live())return;
  life?.abort();life=new AbortController();
  transport=null;
  const {signal}=life,requested=new Set();
  let resume=scene,remaining=24*1024*1024,queue=Promise.resolve();
  function image(name,port){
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
    port.postMessage({type:'notes',on:noting});
    state.textContent='';
    if(edit){
     const ready=await session;
     if(signal.aborted)return;
     if(ready)edit.disabled=false;
     else state.textContent='Comments unavailable right now.';
    }
   }
   if(msg.type==='image')return image(msg.name,port);
   if(msg.type==='missing')return missing();
   if(msg.type==='moved'){state.textContent='View changed. Select the area again.';return;}
   const {page,step,heading,text,box}=msg;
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
   const htmlScene={page:Number.isSafeInteger(page)?page:0,step:scene?.step||0};
   (await session)?.openForHtml({text,heading:title,htmlScene,rect:new DOMRect(r.left+x,r.top+y,w,h)});
  },signal,edit,()=>view.parentElement?.querySelector('.doc-comment-popover:not([hidden]),.doc-comment-sheet'));
 }
 const demo=new MutationObserver(show);
 host.addEventListener('load',()=>{
  if(!live())return;
  if(host.contentDocument?.body?.id!=='html-host'){state.textContent='Could not load HTML preview.';return;}
  demo.observe(document.documentElement,{attributes:true,attributeFilter:['data-demo']});
  show();
 },{once:true});
 view.replaceChildren(host);
 return ()=>{demo.disconnect();life?.abort();};
}
