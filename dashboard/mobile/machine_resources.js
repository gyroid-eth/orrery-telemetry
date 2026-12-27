/* Loaded only after a configured server is advertised by the ordinary roster. */
const entry=document.querySelector('#model-open');
const sheet=document.querySelector('#model-sheet');
const list=document.querySelector('#model-list');
const notice=document.querySelector('#model-result');
const caution=sheet.querySelector('.model-note').textContent;
const hosts=new Map();
const unknown='Controller unavailable. Result unknown.';
const mask=value=>window.OrreryDemo?.mask?.(String(value))??String(value);
const join=parts=>parts.filter(Boolean).join(' · ');
const names=model=>model.users.map(user=>join([mask(user.name),user.state]));
const viewing=()=>sheet.open&&!document.hidden;
let review=null,hideNotice,shownReceipt;

function element(tag,cls,text){
 const node=document.createElement(tag);
 if(cls)node.className=cls;
 if(text!=null)node.textContent=text;
 return node;
}
function button(text,action){
 const control=element('button','',text);
 control.type='button';
 control.addEventListener('click',action);
 return control;
}
function showResult(host,message){
 host.receipt={...host.pending,message};
 host.pending=null;
 if(host.stale)render(host);
 shownReceipt=host.receipt;
 notice.textContent=join([host.key&&mask(host.key),mask(host.receipt.model),mask(message)]);
 notice.showPopover();
 clearTimeout(hideNotice);
 hideNotice=setTimeout(()=>notice.hidePopover(),8000);
}
function gpuReading(gpu,index){
 const line=element('div','model-gpu');
 const device=element('span','','GPU '+index);
 device.title=mask(gpu?.label||device.textContent);
 const meter=element('i');
 meter.setAttribute('aria-hidden','true');
 let memory='—';
 if(Number.isFinite(gpu?.used)&&gpu.total>0){
  memory=(gpu.used/1024).toFixed(1)+' / '+(gpu.total/1024).toFixed(1)+' GiB';
  const bar=element('em');
  bar.style.width=Math.min(100,100*gpu.used/gpu.total)+'%';
  meter.append(bar);
 }
 const ram=element('span','',memory);
 ram.title='VRAM';
 ram.setAttribute('aria-label','VRAM '+memory);
 const util=element('span','',Number.isFinite(gpu?.util)?gpu.util+'%':'—');
 util.title='GPU utilization';
 line.append(device,meter,ram,util);
 return line;
}
function endpoint(host,action){
 return (host.key?'/view/peer-relay/'+encodeURIComponent(host.key)+'/api/':'/view/')+'model-'+action;
}
function invalidate(host){
 host.read?.abort();
 host.read=null;
 host.next=0;
}
async function submit(host,model){
 if(host.pending||review?.model!==model||!viewing()||!host.node.isConnected)return;
 review=null;
 invalidate(host);
 host.pending={started:Date.now(),model:model.id};
 if(shownReceipt===host.receipt)notice.hidePopover();
 host.receipt=null;
 render(host);
 // Keep this one request alive across dismissals. Never retry an ambiguous write.
 try{
  const response=await fetch(endpoint(host,'control'),{
   method:'POST',credentials:'same-origin',redirect:'error',cache:'no-store',
   signal:AbortSignal.timeout(16000),headers:{'Content-Type':'application/json'},
   body:JSON.stringify({token:model.review.token})
  });
  const result=await response.json();
  if(response.status===202&&/^[a-f0-9]{32}$/.test(result.ticket)){
   host.pending.ticket=result.ticket;
  }else{
   showResult(host,[403,409].includes(response.status)&&result.message?result.message:unknown);
  }
 }catch{
  showResult(host,unknown);
 }
 invalidate(host);
 if(viewing())refresh(host);
}
function showReview(host,server,model,row,trigger,place){
 if(host.pending||!model.review.token)return;
 invalidate(host);
 review?.panel.remove();
 const panel=element('div','model-review');
 const plan=model.review;
 review=null;
 const where=' on '+place;
 panel.append(element('strong','',(plan.operation==='load'?'Load ':'Unload ')+mask(model.id)+where+'?'));
 const line=text=>panel.append(element('div','',text));
 if(plan.drops){
  if(!plan.drops.length)line('No models removed.');
  for(const id of plan.drops){
   const target=server.models.find(item=>item.id===id);
   if(!target)return;
   line(join(['Unload '+mask(id),target.slots.length&&'GPU '+target.slots.join(', ')]));
   names(target).forEach(line);
  }
 }else if(plan.drops_unknown){
  line('Affected models unknown. Any loaded model on this server may be unloaded.');
  for(const user of plan.waiting||[])line(mask(user)+' · waiting');
 }else line('Affected models unknown.');
 if(plan.previous>0)line('Last time · '+plan.previous+'s');
 if(plan.drops?.length)line(plan.restore?'Restore by loading again.':'No confirmed restore path.');
 if(plan.inflight_unknown)line('This server does not report active requests. External activity cannot be checked.');
 line(caution);
 if(server.users_unknown)panel.append(element('strong','','Users unknown'));
 if(plan.drops?.length||plan.drops_unknown||server.users_unknown)line('Waiting agents may reload a model.');
 const actions=element('div','model-actions');
 const back=button('Back',()=>{
  panel.remove();
  review=null;
  trigger.focus();
 });
 actions.append(back,button('Confirm',()=>submit(host,model)));
 panel.append(actions);
 row.after(panel);
 review={panel,model,host};
 back.focus({preventScroll:true});
 panel.scrollIntoView({block:'nearest'});
}
function render(host){
 if(!viewing()||review?.host===host)return;
 const data=host.data;
 const job=data?.job;
 const running=job&&!['done','error'].includes(job.phase);
 const busy=running||host.pending;
 const content=document.createDocumentFragment();
 const label=host.key&&mask(host.key);
 const status=element('div');
 status.setAttribute('role','status');
 const own=host.pending||host.receipt;
 const same=job?.ticket&&job.ticket===own?.ticket;
 const ownText=own&&join([mask(own.model),mask(own.message||'Checking activity')]);
 // An unacknowledged write cannot be identified from the current job.
 if(ownText&&job&&!same&&(!own.ticket||host.pending||own.message===unknown))
  content.append(element('div','model-note',join([label,ownText])));
 const targetModel=job?.model||(same&&own.model);
 const message=job?join([targetModel&&mask(targetModel),mask(job.message),running&&job.elapsed+'s']):ownText;
 if(message){
  if(busy)status.append(element('i','model-orbit'));
  status.append(join([label,message]));
  if(!busy)for(const d of job?.differences||[])status.append(element('div','',join([d.model&&mask(d.model),mask(d.reason)])));
  content.append(status);
 }
 const servers=data?.inventory||[];
 if(data?.failed||!servers.length&&!message){
  content.append(element('p','model-note',join([label,data?'Local models unknown':'Checking activity'])));
 }
 for(const [i,server] of servers.entries()){
  const section=element('section');
  const head=element('div','model-host');
  const name=server.label||server.provider;
  const siblings=servers.filter(s=>(s.label||s.provider)===name);
  const index=new Set(siblings.map(s=>s.url_index)).size===siblings.length?server.url_index:siblings.indexOf(server);
  const suffix=siblings.length>1?' · '+(index+1):'';
  const place=join([mask(name)+suffix,label&&'via '+label]);
  const title=element('b');
  const icon=entry.querySelector('svg').cloneNode(true);
  title.append(icon,place);
  title.title='Local model server · '+title.textContent;
  const note=join([server.unavailable?'Status unavailable':Number.isFinite(server.inflight)&&server.inflight+' in flight',
   (data.users_unknown||server.users_unknown)&&'Users unknown']);
  head.append(title,element('span','',note));
  section.append(head);
  const assigned=new Set(),idle=[],other=[];
  for(const model of server.models){
   const item=element('div','model-item'),row=element('div','model-row'),info=element('div');
   const plan=model.review;
   const target=running&&job.server?.[0]===server.provider&&job.server?.[1]===server.url_index&&job.model===model.id;
   let phase={ready:'Ready',idle:'Not loaded',loading:'Loading'}[model.phase]||'Unknown';
   if(!busy&&model.phase==='idle'&&!plan)phase=model.no_action_reason==='manual_load_unsupported'?
    'Manual load unsupported':'No Load · reason unknown';
   if(target)phase=job.message;
   const elapsed=target?job.elapsed:model.elapsed;
   const loading=target||model.phase==='loading';
   if(loading&&Number.isFinite(elapsed))phase+=' '+elapsed+'s';
   const duplicate=plan?.blocked==='Agent working or activity unknown.'&&model.users.some(u=>u.state==='working');
   const reason=!duplicate&&plan?.blocked;
   const state=element('div',model.users.length?'model-ready':'',join([phase,...names(model),reason]));
   if(loading)state.prepend(element('i','model-orbit'));
   info.append(element('strong','',mask(model.id)),state);
   row.append(info);
   if(!busy&&plan?.token&&!plan.blocked){
    const action=button(plan.operation==='load'?'Load':'Unload',()=>showReview(host,server,model,item,action,place));
    row.append(action);
   }
   item.append(row);
   if(model.phase==='idle'){idle.push(item);continue;}
   for(const n of new Set(model.slots)){
    assigned.add(n);
    item.append(gpuReading(server.gpus[n],n));
   }
   if(model.phase==='unknown'&&!target)other.push(item);
   else section.append(item);
  }
  section.append(...other);
  if(!server.models.length&&!server.gpus.length)section.append(element('p','model-note','Unknown'));
  server.gpus.forEach((gpu,n)=>{
   if(!assigned.has(n))section.append(element('div','',mask(gpu.label||'')),gpuReading(gpu,n));
  });
  if(idle.length){
   const more=element('details');
   const key=JSON.stringify([server.provider,server.url_index,i]);
   more.open=host.expanded.has(key);
   more.ontoggle=()=>{if(more.isConnected)more.open?host.expanded.add(key):host.expanded.delete(key);};
   more.append(element('summary','','Not loaded · '+idle.length),...idle);
   section.append(more);
  }
  content.append(section);
 }
 // Keep keyboard focus and tap targets in place across unchanged reads.
 const revision=JSON.stringify([data,host.receipt,host.pending,document.documentElement.dataset.demo]);
 if(host.revision!==revision){
  host.node.replaceChildren(content);
  host.revision=revision;
 }
}
async function refresh(host){
 if(!viewing()||!host.node.isConnected||host.read||Date.now()<host.next||review?.host===host||hosts.get(host.key)!==host)return;
 const read=host.read=new AbortController();
 host.next=Date.now()+5000;
 try{
  const response=await fetch(endpoint(host,'inventory'),{credentials:'same-origin',cache:'no-store',redirect:'error',
   signal:AbortSignal.any([read.signal,AbortSignal.timeout(16000)])});
  if(!response.ok)throw Error();
  const data=await response.json();
  if(read.signal.aborted)return;
  if(host.pending?.ticket&&host.pending.ticket===data.job?.ticket&&['done','error'].includes(data.job.phase)){
   showResult(host,data.job.message);
  }else if(host.pending?.ticket&&!data.job&&!data.failed&&Date.now()-host.pending.started>15000){
   showResult(host,unknown);
  }
  const prior=host.receipt;
  if(prior?.ticket&&prior.message!==unknown&&data.job?.ticket&&prior.ticket!==data.job.ticket){
   if(shownReceipt===prior)notice.hidePopover();
   host.receipt=null;
  }
  host.data=data;
  render(host);
 }catch{
  if(read.signal.aborted)return;
  host.data={failed:true};
  render(host);
 }finally{
  if(host.read===read)host.read=null;
 }
}
export function observe(announced,stale){
 // Only a fresh roster can withdraw a previously advertised server.
 for(const key of stale)if(hosts.get(key)?.node.isConnected)announced.push({key});
 const keys=new Set(announced.map(item=>item.key));
 entry.hidden=!keys.size;
 if(entry.hidden&&sheet.open)sheet.close();
 for(const [key,host] of hosts){
  if(keys.has(key))continue;
  invalidate(host);
  if(review?.host===host)review=null;
  host.node.remove();
  if(host.pending&&Date.now()-host.pending.started>390000){
   showResult(host,unknown);
  }
  if(!host.pending)hosts.delete(key);
 }
 for(const {key,results} of announced){
  if(!hosts.has(key))hosts.set(key,{key,node:element('div'),expanded:new Set(),next:0});
  const host=hosts.get(key);
  if(!host.node.isConnected)list.append(host.node);
  host.stale=stale.has(key);
  host.node.classList.toggle('model-stale',host.stale);
  if(host.pending?.ticket){
   const result=results?.find(row=>row.ticket===host.pending.ticket);
   if(result||Date.now()-host.pending.started>390000){
    showResult(host,result?.message||unknown);
    invalidate(host);
   }
  }
  refresh(host);
 }
}
function resume(){
 for(const host of hosts.values()){
  if(!viewing())invalidate(host);
  else if(host.node.isConnected)refresh(host);
 }
}
entry.onclick=()=>{
 // A new visit must not inherit an unconfirmed action, even on a quick reopen.
 review?.panel.remove();
 review=null;
 sheet.showModal();
 for(const host of hosts.values())render(host);
 resume();
};
document.querySelector('#model-close').onclick=()=>sheet.close();
sheet.addEventListener('click',event=>{
 const box=sheet.getBoundingClientRect();
 if(event.target===sheet&&(event.clientY<box.top||event.clientX<box.left||event.clientX>box.right))sheet.close();
});
sheet.addEventListener('close',()=>{
 // The previous close event can arrive after showModal() has run again.
 if(sheet.open)return;
 review=null;
 for(const host of hosts.values()){
  invalidate(host);
  host.data=null;
  host.revision=null;
  if(host.receipt?.message!==unknown)host.receipt=null;
  host.node.replaceChildren();
 }
});
document.addEventListener('visibilitychange',resume);
