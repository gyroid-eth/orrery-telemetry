/* Follow the desktop's shared Demo display state without reloading drafts. */
(function(){
  'use strict';
  const html=document.documentElement;
  const POLL_MS=4000;
  function setSync(value){
    if(html.dataset.demoSync!==value)html.dataset.demoSync=value;
  }
  setSync('pending');
  let running=null,last='',loaded=false;
  let wasOn=false,confirmedSupport=false,graceTimer=null;
  try{wasOn=localStorage.getItem('orrery.mobile.demo-active.v1')==='1';}catch(_){}
  const prefKey='orrery.mobile.demo.v1';
  let desktop,local={},identity,revision=0;
  function readLocal(){
    try{local=JSON.parse(localStorage.getItem(prefKey)||'{}')||{};}catch(_){local={};}
  }
  // Push can arrive with no window open. Share only match lengths and
  // fingerprints of terms that can occur in an ASCII agent name.
  let retryWorker=false,writing=Promise.resolve();
  function notifyWorker(){
    if(!window.caches)return;
    const key='orrery.mobile.demo-on';
    retryWorker=false;
    writing=writing.then(async()=>{
      if(!local.on){await caches.delete(key);return;}
      const cache=await caches.open(key),rules=[];
      if(!desktop?.identity&&!identity)return;
      for(const [list,kind] of [[desktop?.identity?.hosts||identity?.hosts||[],'host'],[local.words||[],'word']]){
        for(const term of list){
          const word=term.trim().toLowerCase();
          if(!/^[a-z0-9_-]{2,96}$/.test(word))continue;
          const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(word));
          rules.push([word.length,kind==='word'&&word.startsWith('-')?'any':kind,btoa(String.fromCharCode(...new Uint8Array(bytes)))]);
        }
      }
      await cache.put('/demo-push-rules',new Response(JSON.stringify(rules)));
    }).catch(()=>{retryWorker=true;});
  }
  readLocal();
  if(local.on)notifyWorker();
  function change(patch){
    const next={...local,...patch};
    setSync('pending');
    try{localStorage.setItem(prefKey,JSON.stringify(next));}catch(_){
      // Still protect this document if storage is full.
      if(!next.on)next.on=local.on;
    }
    local=next;revision++;notifyWorker();
    return refresh();
  }
  window.addEventListener('storage',e=>{
    if(e.key!==prefKey)return;
    readLocal();revision++;notifyWorker();setSync('pending');refresh();
  });
  function panel(error){
    setSync('failed');
    let box=document.querySelector('.mobile-demo-status');
    if(!box){
      box=document.createElement('dialog');box.className='mobile-demo-status';box.setAttribute('role','alertdialog');box.setAttribute('aria-label','Checking Demo mode');
      box.innerHTML='<div><strong>Checking Demo mode</strong><p>The desktop display settings could not be loaded. Your screen stays hidden.</p><button type="button">Retry</button></div>';
      box.querySelector('button').onclick=refresh;
      box.addEventListener('cancel',event=>event.preventDefault());
      (document.body||html).append(box);
      box.showModal();
    }
    box.dataset.reason=error?.name||'unavailable';
  }
  function script(path){
    return new Promise((resolve,reject)=>{
      const element=document.createElement('script');element.src=path;
      const timer=setTimeout(()=>{element.remove();reject(new Error('Demo script timeout'));},5000);
      element.onload=()=>{clearTimeout(timer);resolve();};
      element.onerror=()=>{clearTimeout(timer);element.remove();reject(new Error('Demo script unavailable'));};
      document.head.append(element);
    });
  }
  function validate(state){
    if(!state||state.version!==1||typeof state.supported!=='boolean'||typeof state.on!=='boolean'||!Array.isArray(state.words))throw new Error('Demo state unavailable');
    if(!state.supported&&(confirmedSupport||wasOn))throw new Error('Waiting for the desktop Demo state');
    return state;
  }
  function readFailed(error){
    if(!last||html.dataset.demoSync!=='ready'){panel(error);return;}
    // A known-on mask already protects the page. For known-off, allow three
    // regular polling intervals before hiding in case desktop enabled masking.
    if(!wasOn&&!local.on&&graceTimer===null)graceTimer=setTimeout(()=>{
      graceTimer=null;
      panel(error);
    },3*POLL_MS);
  }
  async function apply(pc,version,signal){
    if(version!==revision)return;
    desktop=pc;
    if(local.on&&!pc.on&&!identity){
      const r=await fetch('/view/demo-identity',{cache:'no-store',signal});
      if(!r.ok)throw new Error('Demo identity unavailable');
      identity=await r.json();
    }
    if(version!==revision)return;
    const on=pc.on||!!local.on;
    const state={...pc,on,identity:pc.identity||identity,
      words:on?[...new Set([...pc.words,...(local.words||[])])]:[],hideLocations:!!local.locations,computer:pc.on};
    if(on&&(!state.identity||!['users','hosts'].some(k=>state.identity[k]?.length)))throw new Error('Demo identity unavailable');
    clearTimeout(graceTimer);graceTimer=null;
    const key=JSON.stringify(state);
    if(retryWorker||local.on&&key!==last)notifyWorker();
    if(key===last){setSync('ready');document.querySelector('.mobile-demo-status')?.remove();return;}
    setSync('pending');
    // A paired desktop may still serve the older per-text-node masker.
    if(state.on&&!window.OrreryDemo?.on){
      for(const run of document.querySelectorAll('.conversation-wrap'))run.replaceWith(run.textContent);
    }
    if(state.on&&!loaded){
      window.OrreryDemoBootstrap=state;
      if(!window.OrreryDemoMask)await script('/demo-mask.js');
      // The shared desktop bootstrap ignores browser preferences. Supply
      // this device's location flag to the same masker on every refresh.
      const mask=window.OrreryDemoMask;
      if(!mask.mobile)window.OrreryDemoMask={...mask,mobile:true,
        create:options=>mask.create({...options,hideLocations:!!local.locations})};
      if(!window.OrreryDemo?.refresh)await script('/demo-mode.js');
      await Promise.race([window.OrreryDemo.ready,new Promise((_,reject)=>setTimeout(()=>reject(new Error('Demo mask timeout')),5500))]);
      loaded=true;
    }
    if(version!==revision)return;
    if(loaded)window.OrreryDemo.refresh(state);
    if(pc.supported){
      confirmedSupport=true;wasOn=pc.on;
      try{if(wasOn)localStorage.setItem('orrery.mobile.demo-active.v1','1');else localStorage.removeItem('orrery.mobile.demo-active.v1');}catch(_){}
    }
    last=key;setSync('ready');document.querySelector('.mobile-demo-status')?.remove();
  }
  function refresh(){
    if(running)return running;
    const version=revision;
    const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),3500);
    running=fetch('/view/demo',{cache:'no-store',signal:abort.signal}).then(response=>{
      if(!response.ok)throw new Error('Demo state unavailable');return response.json();
    }).then(validate).then(state=>apply(state,version,abort.signal).catch(panel),readFailed)
      .finally(()=>{clearTimeout(timer);running=null;if(version!==revision)return refresh();});
    return running;
  }
  window.OrreryMobileDemo=Object.freeze({refresh,change,get state(){return {...local,computer:!!desktop?.on,supported:!!desktop?.supported};}});
  refresh();setInterval(()=>{if(!document.hidden)refresh();},POLL_MS);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
})();
