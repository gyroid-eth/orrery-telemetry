// Shared by the host settings rail, the phone/tablet sheet and the graph.
(() => {
  const changes = 'orrery-title-preference';
  const endpoint = phone => (phone ? '/view' : '/api') + '/worktrees';
  async function post(url, fields) {
    const r = await fetch(url+'/translate', {method:'POST', signal:AbortSignal.timeout(58000),
      headers:{'Content-Type':'application/json','X-Orrery-Worktrees':'1'},
      body:JSON.stringify(fields)});
    const result = await r.json();
    if (!r.ok) throw Error(result.error || 'Unavailable');
    return result;
  }
  const tag = (name, cls, text='') => {
    const el=document.createElement(name);
    el.className=cls;
    el.textContent=text;
    return el;
  };
  function notify() {
    window.dispatchEvent(new Event(changes));
    if (window.BroadcastChannel) {
      const channel=new BroadcastChannel(changes);
      channel.postMessage('update');
      channel.close();
    }
  }
  async function mount(host,phone) {
    const url=endpoint(phone), root=tag('div','wt-translation-setting');
    host.replaceChildren(root);
    const line=tag('div',phone?'pref-row':'settings-toggle-row');
    const toggle=tag(phone?'button':'input',phone?'pref-toggle':'');
    toggle.setAttribute('aria-label','Translate titles');
    toggle.setAttribute('role','switch');
    const wrap=tag('label',phone?'':'settings-switch');
    if(phone)toggle.type='button';else toggle.type='checkbox';
    wrap.append(toggle);
    line.append(tag('span','settings-row-name','Translate titles'),wrap);
    const picker=tag('div',phone?'spawn-model-picker':'title-picker');
    const tabs=tag('div',phone?'spawn-provider-tabs':'spawn-segment');
    const list=tag('div',phone?'spawn-model-list':'model-choices');
    const note=tag('p',phone?'pref-note':'settings-help');
    const apply=tag('button',phone?'':'oc-btn oc-btn--standard oc-btn--s','Use model');
    apply.type='button';
    picker.append(tabs,list,apply);
    root.append(line,picker,note);
    let groups=[],selected='',pending='',enabled=false;
    let paused=false;
    function draw(group,model){
      toggle.checked=enabled;
      toggle.setAttribute('aria-checked',String(enabled));
      picker.hidden=!enabled || !groups.length;
      tabs.replaceChildren();
      list.replaceChildren();
      pending=model?.id||'';
      apply.hidden=!pending || (pending===selected && !paused);
      note.textContent='';
      if(!enabled)return;
      for(const g of groups){
        const b=tag('button',phone?'spawn-provider-tab':'',g.provider);
        b.type='button';
        b.setAttribute('aria-pressed',String(group===g));
        b.onclick=()=>draw(g,g.models.find(m=>m.id===selected)||g.models.find(m=>m.default)||
          (g.models.length===1?g.models[0]:null));
        tabs.append(b);
      }
      if(!group){
        note.textContent=selected?'Selected model unavailable. Showing original titles. Reconnect or choose another model.':
          groups.length?'Choose a provider':'Showing original titles. Connect a provider or start a local model, then reopen Settings.';
        return;
      }
      const path=group.provider==='Local'?(model?.remote?'Sends titles to another model server':'Stays on this PC'):'Sends titles to '+group.provider;
      note.textContent=path;
      if(selected && selected===pending && paused){
        const reason={permission:'Check credentials or workspace access.',catalog:'Check the model list.',
          inference:'Model request failed.',format:'Invalid translation received.'};
        note.textContent+=paused==='workspace'?' · This connection is unavailable for these workspaces.':
          ' · '+reason[paused]+(paused==='permission'?' Paused for 10 minutes.':' Paused for 1 minute.');
      }
      for(const m of group.models){
        const row=tag('label',phone?'spawn-model-choice':'model-choice');
        const input=tag('input','');
        input.type='radio';input.name='title-model';input.checked=m.id===pending;
        input.onchange=()=>{draw(group,m);list.querySelector('input:checked')?.focus({preventScroll:true});};
        row.append(input,tag('span',phone?'spawn-model-label':'model-choice-name',m.name));
        if(m.default)row.append(tag('span',phone?'spawn-model-source':'model-choice-note','Default'));
        list.append(row);
      }
      const checked=list.querySelector('input:checked')?.parentElement;
      if(checked)list.scrollTop+=checked.getBoundingClientRect().top-list.getBoundingClientRect().top-list.clientHeight/2;
    }
    async function save(id){
      toggle.disabled=apply.disabled=true;
      try {
        const result=await post(url,{op:'select',id});
        selected=result.selected;
        enabled=!!selected;
        paused=false;
        notify();
        const g=groups.find(g=>g.models.some(m=>m.id===selected));
        draw(g,g?.models.find(m=>m.id===selected));
      } catch {
        toggle.checked=enabled;
        note.textContent='Could not save. Check model availability.';
      } finally { toggle.disabled=apply.disabled=false; }
    }
    async function load(){
      toggle.disabled=true;
      note.textContent='Checking models…';
      try {
        const catalog=await post(url,{op:'choices'});
        groups=catalog.groups;
        paused=catalog.paused;
        selected=catalog.selected;
        const g=groups.find(g=>g.models.some(m=>m.id===selected));
        draw(g,g?.models.find(m=>m.id===selected));
      } catch { note.textContent='Could not check models.'; }
      finally { toggle.disabled=false; }
    }
    apply.onclick=()=>save(pending);
    toggle.onclick=()=>{
      if(enabled && selected)return save('');
      enabled=!enabled;
      if(enabled)load();else draw();
    };
    picker.hidden=true;
    toggle.disabled=true;
    try{
      const state=await post(url,{op:'state'});
      enabled=!!state.selected;
      selected=state.selected;
      if(enabled)await load();else { draw(); toggle.disabled=false; }
    }catch{ root.remove(); }
  }
  window.OrreryTitleSettings={mount,async supported(phone){
    try{return (await post(endpoint(phone),{op:'state'})).version===1;}catch{return false;}
  }};

  window.worktreeTranslation=(url,redraw,active)=>{
    const lang=navigator.language.split('-')[0];
    if(!['ja','en'].includes(lang))return;
    const ja=lang==='ja';
    let selected='',retry=0,sequence=0,disposed=false,opened;
    const channel=window.BroadcastChannel?new BroadcastChannel(changes):null;
    async function sync(event){
      if(event)retry=0;
      if(disposed || !active())return;
      const current=++sequence;
      let id='';
      try { id=(await post(url,{op:'state'})).selected||''; } catch {}
      if(disposed||sequence!==current||id===selected)return;
      selected=id;
      retry=0;
      saved.clear();
      redraw();
    }
    window.addEventListener(changes,sync);
    if(channel)channel.onmessage=sync;
    const saved = new Map(), visible = new Map(), labels = new WeakMap();
    let busy = false, timer, detail;
    const identity=n=>JSON.stringify([n.group.key,n.oid,n.label]);
    function display(el,{key,select}){
      const value=saved.get(key);
      if(!value || !el.isConnected)return;
      el.textContent=value;
      el.classList.toggle('wd-latin',/[a-z]/i.test(value)&&!/[^\x20-\x7e]/.test(value));
      select.setAttribute('aria-label',value);
    }
    const observer = new IntersectionObserver(entries => {
      for (const {target,isIntersecting,intersectionRatio} of entries) {
        if (isIntersecting && intersectionRatio>0 && target.isConnected) {
          const info=labels.get(target);
          visible.set(target,info);
          display(target,info);
        }
        else visible.delete(target);
      }
      clearTimeout(timer);
      timer = setTimeout(batch,120);
    },{threshold:0.001});

    async function batch() {
      if (!active() || busy || !selected || retry > Date.now()) return;
      const id=selected;
      const titles = new Map();
      for (const [el,{key,n}] of visible) {
        if (!el.isConnected || saved.has(key)) continue;
        titles.set(key,n);
        if (titles.size === 40) break;
      }
      if (!titles.size) return;
      const nodes=[...titles.values()];
      const rows=nodes.map(n=>[n.oid,n.label]);
      const sources=nodes.map(n=>n.batches.map(b=>b.localSource).filter(Boolean));
      busy = true;
      try {
        // Paint cached titles immediately before waiting for uncached LLM requests.
        const cached=await post(url,{op:'batch',translate:lang,rows,id,sources,cache_only:true});
        if(id!==selected || disposed)return;
        if (!Array.isArray(cached) || cached.length !== rows.length) throw Error();
        const missIdx=[];
        cached.forEach((value,i)=>{
          if(value)saved.set(identity(nodes[i]),value);
          else missIdx.push(i);
        });
        if(active())detail?.();
        if(active())for(const [el,info] of visible)display(el,info);
        if(!missIdx.length)return;
        const missRows=missIdx.map(i=>rows[i]),missSources=missIdx.map(i=>sources[i]);
        const out=await post(url,{op:'batch',translate:lang,rows:missRows,id,sources:missSources});
        if(id!==selected || disposed)return;
        if (!Array.isArray(out) || out.length !== missRows.length) throw Error();
        missIdx.forEach((idx,j)=>saved.set(identity(nodes[idx]),out[j]||''));
        if(active())detail?.();
        if(active())for(const [el,info] of visible)display(el,info);
      } catch {
        if(id!==selected)return;
        retry = Date.now()+60000;
      } finally {
        busy = false;
        if(id!==selected && !disposed)redraw();
      }
    }
    return {
      open(session){
        if(opened===session)return;
        opened=session;
        sync();
      },
      dispose(){ disposed=true; channel?.close(); window.removeEventListener(changes,sync); },
      reset() { observer.disconnect(); visible.clear(); clearTimeout(timer); detail=null; },
      detail(n,drawer) {
        if(!selected)return;
        const heading=drawer.querySelector(':scope > strong,:scope > .wt-title');
        const origins=[...drawer.querySelectorAll(':scope > button.wd-origin')].map(link=>{
          const text=link.textContent;
          const start=text.indexOf(' · ')+3;
          link.style.cssText='white-space:nowrap;overflow:hidden;text-overflow:ellipsis';
          const parent=n.parents.map(oid=>n.group.points.get(oid)).find(p=>p?.label===text.slice(start,-2));
          return ()=>{const value=parent&&saved.get(identity(parent));if(value)link.textContent=text.slice(0,start)+value+' ›';};
        });
        detail=()=>origins.forEach(update=>update());
        detail();
        if(!heading || this.text(n)===undefined)return;
        const current=tag('span','wd-label',n.label);
        const original=tag('small','wd-meta',n.label);
        original.style.cssText='display:block;font-size:12px;visibility:hidden';
        heading.replaceChildren(current,original);
        detail=()=>{
          origins.forEach(update=>update());
          const value=saved.get(identity(n));
          if(!value)return;
          current.textContent=value;
          current.title=value;
          original.style.visibility='visible';
        };
        detail();
      },
      text(n,label,select) {
        const s = n.label;
        if (!selected || !s || s.length > 240 || s === n.branch || n.refs.has(s) ||
            /[\r\n\t]|^[^\s]+\.[a-z0-9]+$|^[^\s]+\/[^\s]+$/i.test(s) ||
            n.boxes.some(t=>t.manual || (t.remote && t.title === s)) ||
            (ja ? /[ぁ-んァ-ン一-龯]/.test(s) || !/[a-z]+ [a-z]+/i.test(s)
                : !/[ぁ-んァ-ン一-龯]/.test(s))) return;
        const key=identity(n);
        if (label && !saved.has(key)) {
          labels.set(label,{key,n,select});
          observer.observe(label);
        }
        return saved.get(key)||'';
      }
    };
  };
})();
