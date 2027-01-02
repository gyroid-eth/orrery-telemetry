// Shared by the dashboard graph and the authenticated phone reader.
// Demo hides words over the whole page (demo_mode.js), so nothing here depends on it.
window.OrreryWorktrees = (() => {
  function node(tag, cls, text) {
    const el = document.createElement(tag);
    el.className = cls;
    if (text != null) el.textContent = text;
    return el;
  }
  function button(cls, text, action) {
    const el = node('button', cls, text);
    el.type = 'button';
    el.onclick = action;
    return el;
  }
  const logos = new Map([['claude','anthropic.svg'],['claude-code','anthropic.svg'],['codex','openai.svg'],['codex-cli','openai.svg'],
    ['antigravity','google.svg'],['agy','google.svg'],['dsh','dsh.svg'],['hermes','hermes.png']]);
  const status = new Map([['work','Working'],['ask','Needs you'],['question','Needs you'],['wait','Idle']]);
  function svg(parent, type, attrs) {
    const el = document.createElementNS('http://www.w3.org/2000/svg', type);
    for (const [name,value] of Object.entries(attrs)) el.setAttribute(name, value);
    parent.append(el);
    return el;
  }
  let searchUid = 0;
  function mount({host, toolbar, phone = false, rail = false, visible = () => true, change, jump, portrait, avatarKey, peerIdentity, verifyPeer, rosterMatch, localLaunch}) {
    const url = phone ? '/view/worktrees' : '/api/worktrees';
    const toggle = node('div', 'wt-switch');
    const pane = node('section', 'wt-view');
    const search = node('input', 'wt-search');
    const message = node('div', 'wt-note');
    const list = node('div', 'wt-list');
    const orbit = button('', 'Orbit', () => switchTo(false));
    const trees = button('', 'Worktrees', () => switchTo(true));
    toggle.append(orbit, trees);
    toolbar.prepend(toggle);
    pane.hidden = true;
    search.type = 'search';
    search.placeholder = 'Search worktrees';
    search.setAttribute('aria-label', search.placeholder);
    search.autocomplete = 'off';
    search.spellcheck = false;
    const searchId = 'wt-search-' + (++searchUid);
    search.id = searchId + '-input';
    const searchToggle = button('wt-search-toggle', '', () => openSearch());
    searchToggle.setAttribute('aria-label', 'Search worktrees');
    searchToggle.setAttribute('aria-expanded', 'false');
    searchToggle.setAttribute('aria-controls', searchId);
    const searchIcon = svg(searchToggle, 'svg', {viewBox:'0 0 24 24', 'aria-hidden':'true', focusable:'false',
      fill:'none', stroke:'currentColor', 'stroke-width':'1.7', 'stroke-linecap':'round'});
    svg(searchIcon, 'circle', {cx:'11', cy:'11', r:'6.75'});
    svg(searchIcon, 'path', {d:'m16.2 16.2 4.3 4.3'});
    const find = node('div','wt-find');
    find.id = searchId;
    find.setAttribute('role', 'search');
    find.hidden = true;
    const searchField = node('span','wt-search-field');
    const clearSearch = button('wt-search-clear', '×', () => closeSearch());
    clearSearch.setAttribute('aria-label', 'Clear search');
    searchField.append(search);
    find.append(searchField, clearSearch);
    const translation = window.worktreeTranslation?.(url, redraw, ()=>!!session && !document.hidden && visible());
    const headSlot = node('div','wt-head');
    const headerSlot = node('div','wt-head-header');
    const turnSlot=node('div','wt-turns');
    headSlot.append(headerSlot);
    if(phone)headSlot.append(turnSlot);
    headSlot.append(find);
    message.setAttribute('role', 'status');
    pane.append(message, list);
    host.append(pane);
    let session, detail, timer, selected, data, away = false, searching = false;
    let localStale = false, remoteStale = false, retryStep = 0, pendingStep = 0;
    const permanentError = e => [400,401,403,404,409,410].includes(e?.status);
    const transientError = e => !permanentError(e) && (e instanceof TypeError || e?.name==='TimeoutError' || [408,502,503,504].includes(e?.status));
    const isFictional = () => !phone && (!!window.AGENTSTACK_DEMO_FORCE ||
      new URLSearchParams(location.search).get('demo') === '1');
    let fictional=isFictional(), validUntil=0;
    const agentName = a => a.name+(a.machine?' · '+a.machine:'');
    function face(a, historical=false) {
      if(historical && typeof a.remote==='boolean' && (!a.remote||a.machine)){
        const machine=a.remote?a.machine:'';
        if(roster?.has(keyOf({name:a.name,machine}))||rosterMatch?.(a.name,machine)){
          a={...a,machine};
          historical=false;
        }
      }
      const {portURL, portraitFallback, providerMark, peerPortraitURL, scientistOf} = window.OrreryNetworkNode;
      const peer = a.machine && !historical && !fictional;
      const local = portrait && !a.machine && !historical;
      const wrap = local ? portrait({...a,displayName:agentName(a)}, false) : node('span','');
      wrap.classList.add('wt-face',stateClass(a));
      wrap.setAttribute('aria-hidden','true');
      if (!local) {
        const key = historical || a.machine ? scientistOf(a.name) : avatarKey?.(a.name);
        const fallback = key ? (phone ? '/portraits/'+key+'.png' : portURL(key,true)) : '';
        const prefix = phone ? '/view/peer-relay/' :
          location.pathname.startsWith('/network/') ? '/telemetry/peer-relay/' : '/api/peer-relay/';
        const initials = () => wrap.prepend(node('span','initials',a.name.slice(0,2)));
        if (peer || fallback) {
          const img = node('img','');
          img.alt = '';
          if (peer && fallback) img.dataset.portraitFallbackUrl = fallback;
          img.onerror = () => { if (portraitFallback(img)) { img.remove(); initials(); } };
          img.src = peer ? peerPortraitURL(a.machine,a.name,prefix) : fallback;
          wrap.append(img);
        } else initials();
        const mark = providerMark(a);
        if (mark) wrap.append(mark);
      }
      const logo = logos.get(a.harness_kind);
      if (logo && !wrap.querySelector('.badge')) {
        const mark = node('img','badge');
        mark.alt = '';
        mark.src = (phone ? '/' : '') + 'assets/' + logo;
        wrap.append(mark);
      }
      if (stateClass(a) === 'wt-ask') wrap.append(node('b','', '?'));
      return wrap;
    }
    function stateClass(a) {
      const label = status.get(a?.state);
      return label === 'Needs you' ? 'wt-ask' : label === 'Working' ? 'wt-work' : 'wt-idle';
    }
    const nonExp = s => s && !String(s).startsWith('exp/') ? s : '';
    const expBranch = b => {
      const m = /^exp\/([A-Za-z][A-Za-z0-9_-]{0,63})$/.exec(b || '');
      return m ? m[1] : '';
    };
    const isOrreryName = s => /^[A-Z][a-z]+[A-Z][A-Za-z0-9]*$/.test(s || '');
    const branch = t => nonExp(t.branch);
    let loading=0;
    async function read(suffix, signal) {
      const tracked=signal===session?.signal && (suffix===''||suffix==='/peers'||
        suffix.startsWith('/history?')||suffix.startsWith('/peers?'));
      if(tracked&&!loading++)redraw();
      try{return await request(suffix,signal);}
      finally{if(tracked&&signal===session?.signal&&!--loading)redraw();}
    }
    async function request(suffix, signal) {
      if (fictional) {
        const fixture = window.OrreryDemoWorktrees;
        if (suffix.startsWith('/history?')) return fixture.history(new URLSearchParams(suffix.split('?')[1]));
        return suffix.startsWith('/detail') ? fixture.detail(new URLSearchParams(suffix.split('?')[1])) : fixture.list();
      }
      if(AbortSignal.any&&['','/peers','/revision','/peers/revision'].includes(suffix))
        signal=AbortSignal.any([signal,AbortSignal.timeout(16000)]);
      const res = await fetch(url + suffix, {signal, cache:'no-store', headers:{'X-Orrery-Worktrees':'1'}});
      if (!res.ok) throw Object.assign(Error(),{status:res.status});
      return res.json();
    }
    // Bind at receipt, never on redraw (a cached row may outlive a launch).
    function bindPeer(t,machine){
      for(const a of t.agents){
        a.launch=peerIdentity?.(a.name,machine);
        if(roster?.has(keyOf({name:a.name,machine})))a.rosterVersion=generation;
      }
    }
    function liveTarget(a,row=false){
      if(!jump||fictional||!a.name)return false;
      if(a.fromHistory){
        if(!rosterMatch(a.name,a.remote?a.machine:''))return false;
        if(a.remote)return !!a.launch&&peerIdentity(a.name,a.machine)===a.launch;
      }
      if(!status.has(a.state)&&!(a.rosterOnly&&a.state==='live'&&!phone))return false;
      const machine=a.remote?a.machine:'';
      if(roster&&!roster.has(keyOf({name:a.name,machine})))return false;
      if(a.rosterOnly)return !!roster&&generation===a.version;
      return a.remote?!!(machine&&a.peerRevision):!!(a.revision&&(a.checkout||a.unassigned));
    }
    async function openAgent(a,control,note=message){
      const row=!!control.closest('.wd-desktop .wd-person');
      if(!session||edit||!liveTarget(a,row)||control.disabled||!control.isConnected)return;
      const {signal}=session, version=generation;
      const current=()=>!signal.aborted&&!edit&&control.isConnected&&
        generation===version&&liveTarget(a,row);
      if(a.rosterOnly){
        if(current())jump(a.name,control,a.machine,version);
        return;
      }
      const launch=phone&&!a.remote&&localLaunch?.(a.name);
      if(launch){
        if(launch===a.revision&&current()&&jump(a.name,control,'',version)!==false)return;
        note.textContent='Agent unavailable';
        return;
      }
      control.disabled=true;
      try{
        // A peer outside a checkout must still match the same live launch.
        if(a.fromHistory&&a.remote){
          const valid=await verifyPeer(a.name,a.machine,a.launch,signal,false);
          if(!current())return;
          if(valid&&jump(a.name,control,a.machine,version)!==false)return;
          note.textContent='Agent unavailable';
          return;
        }
        const path=a.remote?'/peers':a.unassigned?'':'/detail?id='+encodeURIComponent(a.checkout);
        const fresh=await request(path,signal);
        if(!current())return;
        // The catalog revision also changes for unrelated peers. Require a
        // live checkout and independent roster evidence across revisions.
        let valid;
        if(a.remote){
          valid=!!fresh.revision&&fresh.activities?.some(t=>t.machine===a.machine&&
            t.agents.some(x=>x.name===a.name&&status.has(x.state)));
          if(valid&&verifyPeer){
            valid=await verifyPeer(a.name,a.machine,a.launch,signal,fresh.revision===a.peerRevision);
            if(!current())return;
          }else if(roster)valid=valid&&version!=null&&a.rosterVersion===version;
          else valid=valid&&fresh.revision===a.peerRevision;
        }else valid=(a.unassigned?fresh.unassigned:fresh.agents)?.some(x=>
            x.name===a.name&&status.has(x.state)&&x.revision===a.revision);
        if(valid&&jump(a.name,control,a.remote?a.machine:'',version)!==false)return;
      }catch{
        if(!current())return;
      }finally{control.disabled=false;}
      note.textContent='Agent unavailable';
    }
    function readerFace(a,historical,note){
      const pic=face(a,historical);
      if(phone&&historical)a=currentPerson(a);
      if(!liveTarget(a))return pic;
      const control=button('wt-reader','',e=>{
        e.stopPropagation();
        openAgent(a,control,note);
      });
      control.setAttribute('aria-label','Open Reader · '+agentName(a));
      control.append(pic);
      return control;
    }
    let small, edit, loaded;
    const titleOf = t => nonExp(t.title) || nonExp(t.branch) || 'Untitled';
    function cancelEdit(e) {
      if (!edit || (e && (e.isComposing || e.keyCode === 229 || (e.key !== 'Escape' && e.keyCode !== 27)))) return false;
      e?.preventDefault();
      e?.stopImmediatePropagation();
      edit = null;
      search.disabled = false;
      searchToggle.disabled = false;
      render();
      return true;
    }
    function startEdit(t, control, original) {
      if (edit) return;
      detail?.abort();
      search.disabled = true;
      searchToggle.disabled = true;
      const current = edit = {id:t.id,revision:t.revision};
      const input = node('input','wt-input');
      input.placeholder = 'Use automatic title';
      input.setAttribute('aria-label','Worktree title');
      input.value = original;
      const hint = node('div','wt-hint');
      hint.setAttribute('role','status');
      const save = button('', 'Save', () => write(false));
      control.replaceWith(input, save, button('', 'Cancel', () => cancelEdit()), hint);
      input.focus();
      input.select();
      input.oninput = () => { current.check = null; };
      input.onkeydown = e => {
        if (e.isComposing || e.keyCode === 229) return;
        if (e.key === 'Enter') { e.preventDefault(); write(false); }
        else cancelEdit(e);
      };
      async function write(clear) {
        if (!session || input.readOnly || edit !== current) return;
        const title = clear ? '' : input.value.trim();
        if (Array.from(title).length > 160) {
          hint.textContent = 'Enter a replacement title up to 160 characters.';
          return;
        }
        input.readOnly = save.disabled = true;
        const {signal} = session;
        const body = {id:current.id,revision:current.revision,title};
        current.check = check;
        try {
          let result;
          if (fictional) result = window.OrreryDemoWorktrees.save(body);
          else {
            const response = await fetch(url+'/title',{method:'POST',signal,cache:'no-store',
              headers:{'Content-Type':'application/json','X-Orrery-Worktrees':'1'},body:JSON.stringify(body)});
            if (!response.ok) throw Error();
            result = await response.json();
          }
          if (edit !== current || signal.aborted) return;
          if (result.id !== t.id || !result.revision) throw Error();
          Object.assign(t,result);
          loaded = null;
          cancelEdit();
        } catch {
          if (edit === current && !signal.aborted) await check(signal);
        }
        async function check(signal) {
          if (edit !== current) return;
          input.readOnly = save.disabled = true;
          hint.textContent = 'Save not confirmed. Check the title and try again.';
          try {
            const next = await read(t.inventory?'/inventory':'',signal);
            if (signal.aborted || edit !== current) return;
            current.check = null;
            const row = next.repos.flatMap(r => r.trees).find(r => r.id === current.id);
            if (!row?.revision || !next.can_edit) {
              hint.textContent = 'Worktree unavailable. Copy your title before closing.';
              return;
            }
            if(t.inventory)inventory=next;else data=next;
            loaded = null;
            if (row.source === 'manual' ? title === row.title : !title) return cancelEdit();
            const changed = row.head !== t.head;
            t = row;
            current.revision = row.revision;
            hint.textContent = (changed ? 'Version changed. ' : '') + 'Current title: ' + row.title + '. Review before saving again.';
          } catch {
            // Keep the unconfirmed request for the next resume.
          } finally {
            if (!signal.aborted) input.readOnly = save.disabled = false;
          }
        }
      }
    }
    function activity(a) {
      return node('span','wt-state '+stateClass(a),status.get(a.state) || 'Idle');
    }
    function checkoutState(t) {
      if (t.dirty) return 'Local edits';
      if (t.merge==='Merged' && t.dirty===null) return 'Edits unknown';
      return t.merge || 'Merge unknown';
    }
    function evidence(t, repo) {
      const base = repo.comparison_base || repo.base?.replace(/^origin\//,'') || 'base';
      const {equivalent:n,distinct:d,ahead,behind} = t;
      const parts = [];
      if (t.merge==='Merged' && t.dirty) parts.push('Earlier version merged.');
      else if (t.merge!=='Merged' && n != null && d != null && n+d) {
        parts.push(n+' of '+(n+d)+(n+d===1?' change matches ':' changes match ')+base+'.');
        if (n+d<ahead) parts.push('Checked '+(n+d)+' of '+ahead+' commits.');
      } else if (ahead === 0 && behind === 0) parts.push('Same version as '+base+'.');
      if (t.merge === 'Merge unknown' && t.no_pr) parts.push('No PR found.');
      if (t.dirty) parts.push('Local edits.');
      if (t.title_changed) parts.push('Version changed since this title was saved.');
      return parts.join(' ');
    }
    const personal = t => ['mail','role','name'].includes(t.source);
    const workRank=a=>({ask:0,question:0,work:1})[a.state]??2;
    const workStates=['Needs you','Working','Idle','Uncommitted'];
    function workTitle(t,a,subject){
      return ((t.manual||t.source==='manual')&&nonExp(t.title))||nonExp(a.task)||nonExp(subject)||nonExp(a.role?.trim())||
        ((t.sourceTree||t.source==='pr')&&t.title!==t.branch&&nonExp(t.title))||nonExp(a.subject)||'Untitled work';
    }
    const activityTitle = (t, a) => personal(t) ? nonExp(a.subject) || nonExp(a.role) || a.name :
      (t.branch?.startsWith('exp/')||t.source==='commit')?workTitle(t,a):
      a.prefer_role && a.role && t.source!=='manual' ? nonExp(a.role) || titleOf(t) : titleOf(t);
    function card(t, repo, person) {
      const box = node('div','wt-detail');
      const left = node('div','wt-text');
      const d = loaded?.id === t.id && loaded.revision === t.revision ? {...t,...loaded} : {...t};
      const label = person ? activityTitle(d, person) : titleOf(d);
      const title = data?.can_edit && d.revision && !personal(d) ?
        button('wt-title',label,() => startEdit(t,title,d.title)) : node('strong','wt-title',label);
      if (d.title_changed) title.title = 'Version changed since this title was saved.';
      else if (d.auto_title) title.title = d.auto_title;
      left.append(title,node('div','wt-proof',evidence(d,repo)),
        node('div','wt-meta',[branch(d),checkoutState(d)].filter(Boolean).join(' · ')));
      box.append(left);
      if (t.agents.length) {
        const people = node('div','wt-people');
        for (const a of t.agents) {
          const link = !t.unplaced && !roster && liveTarget({...a,checkout:t.id});
          const person = link ? button('wt-agent','',() => openAgent({...a,checkout:t.id},person)) : node('div','wt-agent');
          const name = node('span','',agentName(a)+(link?' ↗':''));
          if (!d.has_pr && a.role) name.append(node('small','',a.role));
          person.append(face(a),name,activity(a));
          people.append(person);
        }
        box.append(people);
      }
      return box;
    }
    const life=new AbortController(), channels=new Map(), expanded=new Set();
    const keyOf=a=>JSON.stringify([a.machine||'',a.name]);
    const localDay=date=>[date.getFullYear(),String(date.getMonth()+1).padStart(2,'0'),String(date.getDate()).padStart(2,'0')].join('-');
    const formatDay=d=>new Date(d+'T12:00').toLocaleDateString('en-US',{month:'short',day:'numeric'});
    let peers, roster, generation, inventory, inventoryJob, debounce, filter='', frame, days=7, today=fictional?'2026-12-30':localDay(new Date());
    let retry=false, composing=false, disposed=false;
    const history=node('section','wt-history'), active=node('section','wt-repo');
    list.append(active,history);
    history.append(headSlot);
    function clearHistory(keep){
      for(const el of [...history.children])if(el!==headSlot&&el!==keep)el.remove();
      headerSlot.replaceChildren();
      turnSlot.replaceChildren();
    }
    function clearAll(keep){active.replaceChildren();clearHistory(keep);}
    function redraw(){
      if(!disposed && session && !frame) frame=requestAnimationFrame(()=>{frame=0;render();});
    }
    function choose(t,key=t.id){
      if(edit)return;
      detail?.abort();
      selected=selected===key?null:key;
      loaded=null;
      render();
      if(!selected||t.unplaced)return;
      const {signal}=detail=new AbortController();
      read('/detail?id='+t.id,signal).then(d=>{
        if(signal.aborted||edit||selected!==key||d.id!==t.id)return;
        loaded=d;
        render();
      }).catch(()=>{if(!signal.aborted)message.textContent='Details unavailable';});
    }
    function currentRows(scope){
      const rows=[], seen=new Set();
      const add=(t,repo,machine='')=>{
        if(scope&&!(machine?scope.peer:scope.local).has(repo.id))return;
        for(const person of t.agents){
          const k=keyOf({...person,machine}), current=roster?.get(k);
          const a={...person,...current,machine,remote:!!machine,checkout:t.id,unassigned:t.unplaced,peerRevision:peers?.revision};
          if(roster&&!current) continue;
          seen.add(k);
          rows.push({a,t,repo});
        }
      };
      for(const r of data?.repos||[])for(const t of r.trees)add(t,r);
      for(const a of data?.unassigned||[])add({id:'local-'+a.name,source:'role',agents:[a],unplaced:true},{});
      for(const t of peers?.activities||[])add({...t,unplaced:true,agents:t.agents.map(a=>({...a,machine:t.machine}))},peers.repos.find(r=>r.id===t.repo)||{},t.machine);
      if(roster&&!scope)for(const [k,a] of roster)if(!seen.has(k))
        rows.push({a:{...a,rosterOnly:true,remote:!!a.machine,version:generation},t:{id:k,title:a.role||a.name,agents:[a],unplaced:true},repo:{}});
      return rows;
    }
    function activities(query,supplement){
      const target=supplement?.target||active;
      const scope=supplement?.scope;
      const rows=currentRows(scope);
      const rank=workRank;
      const priority=({a,repo})=>rank(a)===2?4:(repo.id?0:2)+rank(a);
      rows.sort((x,y)=>priority(x)-priority(y));
      const head=node('h3','','Active now');
      const state=Object.entries(peers?.status||{}).map(([pc,s])=>pc+' '+
        (s==='unsupported'?'needs update':s)).join(' · ');
      head.append(node('small','',state));
      if(!supplement)target.replaceChildren(head);
      const matches=rows.filter(({t,a,repo})=>
        (!supplement||(!supplement.people.has(keyOf(a))&&(a.machine||rank(a)<2)))&&
        (repo.id||rank(a)<2)&&[activityTitle(t,a),branch(t),agentName(a),a.role,repo.name,data?.machine]
        .some(v=>(v||'').toLowerCase().includes(query)));
      const cap=Math.max(small?3:4,matches.filter(({a})=>rank(a)<2).length);
      const all=query||expanded.has('agents');
      for(const {a,t,repo} of matches.slice(0,all?matches.length:cap)){
        const direct=roster&&liveTarget(a);
        const key=JSON.stringify([t.id,keyOf(a)]);
        const pick=button('wt-pick','',()=>choose(t,key));
        const who=direct?button('wt-who',a.name,()=>openAgent(a,who)):
          node('span','wt-who',a.name);
        const line=node('div','wt-current');
        if(phone&&a.waiting)line.turn=keyOf(a);
        pick.textContent=activityTitle(t,a);
        line.append(readerFace(a,false),who,pick,node('small','wt-place',[repo.name,a.machine||data?.machine].filter(Boolean).join(' · ')),activity(a));
        target.append(line);
        if(key===selected)target.append(card(t,repo,a));
      }
      if(!query&&matches.length>cap)target.append(button('wt-more',all?'Show less':'Show all',()=>{
        if(all)expanded.delete('agents');else expanded.add('agents');render();
      }));
      inventoryRows(query,supplement);
    }
    function inventoryRows(query,supplement){
      const target=supplement?.target||active,scope=supplement?.scope;
      if(query&&inventory)for(const r of inventory.repos){
        if(scope&&!scope.local.has(r.id))continue;
        for(const t of r.trees){
          if(supplement?.ids.has(t.id))continue;
          t.inventory=true;
          if((phone&&t.agents.length)||![titleOf(t),branch(t),r.name].some(v=>v.toLowerCase().includes(query)))continue;
          target.append(button('wt-pick',titleOf(t)+' · '+r.name,()=>choose(t)));
          if(t.id===selected)target.append(card(t,r));
        }
      }
    }
    function cutoff(){
      const d=new Date(today+'T12:00');d.setDate(d.getDate()-days+1);return localDay(d);
    }
    function stamp(e){
      if(Number.isFinite(e.at)){
        const d=new Date(e.at*1000);
        e.day=localDay(d);e.clock=d.toTimeString().slice(0,5);
      }
      if(Number.isFinite(e.fork_at)&&e.at){
        const d=new Date(e.fork_at*1000);
        e.fork_day=localDay(d);e.fork_clock=d.toTimeString().slice(0,5);
      }
      return e;
    }
    function current(c){return !c.signal.aborted && channels.get(c.id)===c;}
    // A single peer history worker serves all repos. Keep local requests independent.
    const remoteQueue=[];
    let running;
    function drain(){
      while(!running&&remoteQueue.length){
        const job=remoteQueue.shift();
        if(!current(job.c)){job.resolve(null);continue;}
        running=job;
        read('/peers'+job.query,job.c.signal).then(job.resolve,job.reject).finally(()=>{
          if(running===job){running=null;drain();}
        });
      }
    }
    function get(c,part){
      const query='?repo='+c.repo.id+part;
      if(!c.remote)return read('/history'+query,c.signal);
      return new Promise((resolve,reject)=>{
        remoteQueue.push({c,query,resolve,reject});
        drain();
      });
    }
    function problem(c,err){
      if(!current(c))return;
      c.error=true;
      if(err.status===409&&!retry){
        retry=true;
        channels.delete(c.id);
        update(c.remote,session.signal,true);
      }
      redraw();
    }
    async function expand(c,e){
      if(e.loading||e.children||e.attempted||!current(c))return;
      e.attempted=true;
      e.loading=true;
      try{
        const d=await get(c,'&entry='+e.id);
        if(current(c)&&d.id===e.id){
          Object.assign(e,d);e.children?.forEach(stamp);stamp(e);
          redraw();
        }
      }catch(err){problem(c,err);}
      finally{e.loading=false;}
    }
    async function enrich(c,page){
      try{
        const extra=await get(c,'&page='+page.page);
        if(!current(c)||extra.page!==page.page)return;
        const byKey=new Map(extra.events.map(e=>[e.eventKey||e.id,e]));
        for(const e of page.events){
          const d=byKey.get(e.eventKey||e.id);
          if(d)stamp(Object.assign(e,d,{id:e.id}));
          if(expanded.has(eventId(c,e))&&e.bundle_count)expand(c,e);
        }
        redraw();
      }catch(err){problem(c,err);}
    }
    const eventId=(c,e)=>JSON.stringify([c.group,e.eventKey||e.id]);
    async function load(c){
      if(c.busy||!current(c)||c.next===null)return;
      c.busy=true;c.error=false;
      try{
        do{
          const page=await get(c,c.next?'&before='+c.next:'');
          if(!current(c)||page.repo!==c.repo.id)return;
          if(!page.events.length||page.next&&c.seen.has(page.next))throw Error();
          c.seen.add(page.next);
          c.next=page.next||null;
          for(const alt of page.alternates||[])c.other.set(alt.repo,alt.machine);
          if(page.tracks?.length){
            const rows=new Map(page.events.map(e=>[e.eventKey,e]));
            const track=c.rows.length?page.tracks.find(t=>t.keys[0]===c.rows.at(-1).parentKey):page.tracks[0];
            for(const t of page.tracks)if(t!==track)c.other.set(t.repo,t.machine);
            if(!track){c.next=null;break;}
            page.events=track.keys.map(k=>rows.get(k));
          }
          c.rows.push(...page.events.map(stamp));
          c.pages.push(page);
          c.partial ||= page.partial;
          redraw();
          c.pending=c.pending.then(()=>current(c)&&enrich(c,page));
        }while(c.next&&c.rows.at(-1).day>=cutoff()&&current(c));
      }catch(err){problem(c,err);}
      finally{c.busy=false;redraw();}
    }
    function source(repo,remote,signal,group){
      const id=(remote?'peer':'local')+repo.id;
      const old=channels.get(id);
      const tip=JSON.stringify(repo.tips||repo.tip);
      if(old&&old.tip===tip&&current(old)){
        old.pending=old.pending.then(async()=>{for(const p of old.pages)if(current(old))await enrich(old,p);});
        return;
      }
      const c={id,repo,remote,signal,tip,group:group||JSON.stringify([repo.repoKey||id,repo.tracking]),
        next:'',rows:[],pages:[],other:new Map(),seen:new Set(),pending:Promise.resolve()};
      channels.set(id,c);
      load(c);
    }
    function histories(){
      const groups=new Map(), others=new Map();
      for(const c of channels.values()){
        if(!groups.has(c.group))groups.set(c.group,[]);
        groups.get(c.group).push(c);
        for(const [id,machine] of c.other)others.set(id,{id,machine,repo:c.repo});
      }
      const tracks=[];
      for(const [group,cs] of groups){
        const local=cs.find(c=>!c.remote), remote=cs.find(c=>c.remote);
        const a=local?.rows||[], b=remote?.rows||[];
        let rows=a.length?a:b;
        if(a.length&&b.length){
          const overlap=b.findIndex(e=>e.eventKey===a[0].eventKey);
          if(overlap>=0)rows=[...b.slice(0,overlap),...a];
          else if(b.at(-1).parentKey===a[0].eventKey)rows=[...b,...a];
          else if(!a.some(e=>e.eventKey===b[0].eventKey)&&a.at(-1).parentKey!==b[0].eventKey)
            tracks.push({id:remote.id,repo:remote.repo,rows:b,cs:[remote],alternate:true});
        }
        tracks.push({id:group,repo:(local||remote).repo,rows,cs,alternate:cs[0].alternate});
      }
      return {tracks,others};
    }
    function actors(rows){
      const unique=new Map();
      for(const r of rows)for(const a of r.actors||[])
        if(!unique.has(a.id)||a.kind==='reserved')unique.set(a.id,a);
      return [...unique.values()];
    }
    function stack(people){
      const el=node('span','wh-stack');
      for(const a of people.slice(0,3)){
        const pic=face(a,true);
        pic.classList.remove('wt-work','wt-ask');
        pic.title=agentName(a)+' · '+(a.kind==='reserved'?'Planned to edit files here':'Seen here');
        el.append(pic);
      }
      if(people.length>3)el.append(node('small','wh-rest','+'+(people.length-3)));
      return el;
    }
    function jobs(tracks,query){
      const days=new Map(), seen=new Set(), singles=new Map();
      for(const track of tracks){
        const copies=new Map();
        for(const c of track.cs)for(const e of c.rows){
          const id=eventId(c,e);
          if(!copies.has(id))copies.set(id,[]);
          copies.get(id).push([c,e]);
        }
        for(const e of track.rows){
          if(!fictional&&e.day<cutoff())continue;
          const key=eventId(track.cs[0],e);
          const id=e.pr?track.id+'#'+e.pr:key;
          if(seen.has(id))continue;
          seen.add(id);
          const sources=copies.get(key);
          const values=sources.map(([,row])=>row);
          const people=actors(values);
          if(query&&![e.title,e.external,e.clock,e.day,track.repo.name,...people.map(agentName)]
            .some(v=>(v||'').toLowerCase().includes(query)))continue;
          const single=e.kind!=='merge'&&!e.pr;
          const bucket=track.id+'@'+e.day;
          if(single&&singles.has(bucket)){
            const job=singles.get(bucket);
            job.commits.push(e);job.people=actors([{actors:job.people},{actors:people}]);continue;
          }
          const job={e,key,track,sources,people,commits:single?[e]:null};
          if(single)singles.set(bucket,job);
          if(!days.has(e.day))days.set(e.day,[]);
          days.get(e.day).push(job);
        }
      }
      return [...days].sort(([a],[b])=>b.localeCompare(a)).map(([day,rows])=>
        [day,rows.sort((a,b)=>(b.e.at-a.e.at)||b.e.clock.localeCompare(a.e.clock))]);
    }
    let traced;
    function showJob(job,container,anchors){
      const {e,key,track,sources,people,commits}=job, open=expanded.has(key);
      const el=button('wh-row','',()=>{
        if(open)expanded.delete(key);else expanded.add(key);
        traced=open?null:key;
        render(traced);
      });
      el.setAttribute('aria-expanded',String(open));
      el.anchorKey=key;
      const time=node('span','wh-time',e.clock), repo=node('span','wh-name',track.repo.name);
      const lane=node('span','wh-lanes '+track.lane);
      const dot=node('i','wh-dot');
      lane.append(dot);
      if(track.lane)anchors.push({job,dot,el});
      const copy=node('span','wh-copy'), title=node('span','wh-title',
        commits?commits.length+(commits.length===1?' commit':' commits'):e.title);
      title.title=title.textContent;
      copy.append(title);
      if(e.bundle_count)copy.append(node('small','wh-count',e.bundle_count+' changes '+(open?'⌄':'›')));
      if(e.external)copy.append(node('small','wh-external',e.external));
      const number=node('small','wh-pr',e.pr?'#'+e.pr:'');
      el.append(time,lane,stack(people),copy,repo,number);
      container.append(el);
      if(!open)return;
      el.classList.add('wh-active');
      if(!commits){
        const fork=e.fork_clock?'Forked '+(e.fork_day!==e.day?e.fork_day+' ':'')+e.fork_clock+' · ':'';
        const when=node('small','wh-when',fork+'✓ Merged '+e.clock);
        if(fork)when.title='Time of the last shared version, not branch creation.';
        copy.append(when);
        for(const a of people)copy.append(node('small','',agentName(a)+(a.kind==='reserved'?' · Planned to edit files here':' · Seen here')));
        for(const [c,r] of sources)if(r.bundle_count||r.summary_complete===false)expand(c,r);
      }
      const children=new Map();
      for(const r of commits||sources.flatMap(([,row])=>row.children||[])){
        const id=r.eventKey||r.id;
        if(!children.has(id))children.set(id,[]);
        children.get(id).push(r);
      }
      for(const rows of children.values()){
        const child=node('div','wh-child');
        child.append(stack(actors(rows)),node('span','',[(rows[0].clock||''),rows[0].title].join(' · ')));
        container.append(child);
      }
    }
    const axis=lane=>lane==='silver'?(small?12:120):(small?36:209);
    function plot(group,anchors,pulse){
      const height=group.offsetHeight, top=group.getBoundingClientRect().top;
      const lines=svg(group,'svg',{height,'class':'wh-lines','aria-hidden':true});
      for(const lane of ['silver','gold']){
        const x=axis(lane);
        const dots=anchors.filter(a=>a.job.track.lane===lane);
        if(!dots.length)continue;
        const ys=new Map();
        const path=d=>svg(lines,'path',{d,'class':lane,fill:'none',stroke:'currentColor','stroke-width':1.4});
        for(const {job:{e},dot} of dots){
          const y=dot.getBoundingClientRect().top-top+4;
          ys.set(e.eventKey||e.id,y);
        }
        path('M'+x+' 0 V'+height);
        // Work upward so nested arcs use the inside slots first. Reuse a slot
        // only when the next interval ends at or above the previous start.
        const starts=[], arcs=[];
        for(const {job:{e,key},el} of dots.reverse()){
          const y=ys.get(e.eventKey||e.id), end=ys.get(e.baseKey||e.base_event);
          if(!(end>y))continue;
          let slot=starts.findIndex(start=>end<=start);
          if(slot<0)slot=starts.length;
          starts[slot]=y;
          arcs.push({y,end,slot,el,key});
        }
        if(!arcs.length)continue;
        const step=(lane==='silver'?-1:1)*(small?10:32)/starts.length;
        for(const {y,end,slot,el,key} of arcs){
          const outer=x+step*(slot+1), bend=Math.min((end-y)/2,small?14:24);
          const arc=path(`M${x} ${y} Q${outer} ${y} ${outer} ${y+bend} V${end-bend} Q${outer} ${end} ${x} ${end}`);
          arc.classList.add('wh-arc');
          if(traced===key&&el.classList.contains('wh-active')){
            arc.classList.add('wh-traced');
            if(pulse===key)arc.classList.add('wh-pulse');
          }
          const highlight=()=>arc.classList.toggle('wh-hover',el.matches(':hover,:focus-visible'));
          el.onpointerenter=el.onpointerleave=el.onfocus=el.onblur=highlight;
          highlight();
        }
      }
    }
    let lastScroll=0;
    const more=new IntersectionObserver(entries=>{
      if(entries.some(e=>e.isIntersecting&&e.target.isConnected)&&pane.scrollTop>lastScroll){lastScroll=pane.scrollTop;older();}
    },{root:pane});
    function older(){
      if(!session||edit)return;
      days+=7;
      for(const c of channels.values())if(!c.rows.length||c.rows.at(-1).day>=cutoff())load(c);
      render();
    }
    function fitFilter(select){
      const option=select.options[select.selectedIndex];
      const ctx=fitFilter.ctx||(fitFilter.ctx=document.createElement('canvas').getContext('2d'));
      if(!ctx){select.style.width='';return;}
      ctx.font='500 14px system-ui';
      const width=ctx.measureText(option?option.textContent:'').width;
      select.style.width=(Math.ceil(width)+14)+'px';
    }
    let picker;
    function pickRepos(anchor){
      if(picker||!session||edit)return;
      const {signal}=session, rect=anchor.getBoundingClientRect(), bounds=pane.getBoundingClientRect();
      const dialog=picker=node('dialog','wr-menu'), machines=[''], shown=new Map();
      const hostName=pc=>pc||data?.machine||'Local';
      let machine='', path=[], adding=false, seq=0, delay, undo, writing=false;
      const close=()=>{
        clearTimeout(delay);
        dialog.close();dialog.remove();picker=null;
        pane.querySelector('.wh-filter')?.focus({preventScroll:true});
      };
      function back(){
        if(path.length){path.pop();browse();}
        else if(adding)menu();
        else close();
      }
      dialog.back=back;
      const mobileBack=phone&&window.OrreryMobileBack;
      mobileBack?.registerMenus?.(dialog,()=>adding?Array(path.length+1).fill(back):[]);
      dialog.oncancel=e=>{e.preventDefault();back();};
      dialog.onclose=()=>{if(picker===dialog)close();};
      dialog.onclick=e=>{
        const r=dialog.getBoundingClientRect();
        if(e.target===dialog&&(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom))close();
      };
      dialog.setAttribute('aria-label','Repositories');
      pane.append(dialog);
      const width=Math.min(354,bounds.width-24);
      dialog.style.width=width+'px';
      dialog.style.left=(small?bounds.left+(bounds.width-width)/2:
        Math.max(bounds.left+12,Math.min(bounds.right-width-12,rect.left)))+'px';
      const top=Math.max(8,rect.bottom+6);
      dialog.style.top=top+'px';
      const noticeTop=document.querySelector('.phone-layout #home-notice:not([hidden])')?.getBoundingClientRect().top;
      const bottom=Math.min(bounds.bottom,noticeTop||innerHeight);
      dialog.style.maxHeight='min(610px,calc(100dvh - '+(top+Math.max(12,innerHeight-bottom+8))+'px))';
      dialog.onpointerdown=()=>dialog.classList.remove('wr-keyboard');
      dialog.onkeydown=()=>dialog.classList.add('wr-keyboard');
      dialog.classList.toggle('wr-keyboard',anchor.matches(':focus-visible'));
      dialog.showModal();
      const icon=(label,shape,run)=>{
        const b=button('wr-icon','',run);
        b.title=label;b.setAttribute('aria-label',label);
        const pic=svg(b,'svg',{viewBox:'0 0 24 24',width:18,height:18,fill:'none',stroke:'currentColor',
          'stroke-width':1.6,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':true});
        svg(pic,'path',{d:shape});
        return b;
      };
      const stale=n=>signal.aborted||picker!==dialog||seq!==n;
      async function api(repos,pc,params={}){
        const response=await fetch(url+'/title',{method:'POST',signal,cache:'no-store',
          headers:{'Content-Type':'application/json','X-Orrery-Worktrees':'1'},
          body:JSON.stringify({repos,machine:pc,...params})});
        const result=await response.json();
        if(!response.ok)throw Error(result.error||'Unavailable');
        return result;
      }
      const notice=node('div','wr-notice');
      notice.setAttribute('role','status');
      async function save(action,pc,r){
        if(writing)return;
        writing=true;
        try{
          const result=await api(action,pc,{key:r.key,folder:r.folder});
          if(signal.aborted)return;
          inventory=null;inventoryJob?.abort();inventoryJob=null;
          graphFilter=filter=picked='';
          await refresh(signal,true);
          if(signal.aborted||picker!==dialog)return;
          if(action==='add'){
            chooseRepo(pc,{...r,id:result.id});
          }else{
            undo=action==='hide'?()=>save('restore',pc,r):null;
            menu();
          }
        }catch(e){if(signal.aborted||picker!==dialog)return;notice.textContent=e.message;}
        finally{writing=false;}
      }
      function chooseRepo(pc,r){
        const sources=graphSources().filter(s=>pc?s.remote&&s.machine===pc:!s.remote);
        const s=sources.find(t=>t.repo.id===r.id||pc&&t.repo.choices?.[pc]===r.id);
        if(r.name&&!s){notice.textContent='Unavailable';return;}
        close();graphFilter=s?.group||'';filter=picked='';graphLimit=100;render();
      }
      function row(parent,title,sub,run,action,prefix){
        const line=node('div','wr-row'), label=button('wr-label','',run);
        const words=node('span','',title);
        if(sub)words.append(node('small','',sub));
        const symbol=svg(label,'svg',{viewBox:'0 0 24 24',width:18,height:18,fill:'none',stroke:'currentColor',
          class:'wr-symbol','stroke-width':1.5,'stroke-linejoin':'round','aria-hidden':true});
        svg(symbol,'path',{d:prefix==='□'?'M2 6H10L12 8H22V20H2Z':prefix==='◌'?
          'M3 3L21 21M3 9L2 12Q9 22 16 17M8 6Q16 3 22 12L19 15':
          'M4 18V4H20V20H4V18ZM4 16H20M9 7V12'});
        label.append(words);
        if(!run)label.disabled=true;
        line.append(label);
        if(action)line.append(action);
        line.style.animationDelay=Math.min(6,parent.childElementCount)*16+'ms';
        parent.append(line);
      }
      async function menu(){
        clearTimeout(delay);adding=false;path=[];
        mobileBack?.sync?.();
        const n=++seq, visible=node('div',''), hidden=node('div','');
        const all=button('wr-all',(graphFilter?'':'✓   ')+'All repos',()=>chooseRepo('',{}));
        const add=button('wr-add','＋   Add repo',()=>{machine='';browse();});
        notice.replaceChildren();
        if(undo)notice.append(button('','Undo',undo));
        add.disabled=true;
        dialog.replaceChildren(all,visible,hidden,notice,add);
        all.focus();
        const fetchList=pc=>api('list',pc).catch(e=>({error:e.message}));
        const local=await fetchList('');
        if(stale(n))return;
        machines.splice(1,Infinity,...(local.machines||[]));
        add.disabled=false;
        machines.forEach(async pc=>{
          const list=pc?fetchList(pc):Promise.resolve(local);
          shown.set(pc,list);
          const {rows,error}=await list;
          if(stale(n))return;
          const host=hostName(pc);
          if(error){
            visible.append(node('small','',host+' · '+error));
            for(const r of peers?.repos||[])if(pc&&r.machines?.includes(pc))
              row(visible,r.name,host,()=>chooseRepo(pc,r),null,'▣');
            return;
          }
          for(const r of rows){
            const name=r.name, hide=!r.hidden;
            if(!hide&&!hidden.childElementCount)hidden.append(node('small','','Hidden'));
            const duplicate=rows.filter(other=>other.name===r.name).length>1;
            const sub=host+(duplicate?' · '+r.key.slice(0,6):'')+(r.count?' · '+r.count+' working':r.manual||!hide?'':' · Auto');
            const action=icon((hide?'Hide ':'Restore ')+name+' · '+host,
              hide?'M2 12Q12 -4 22 12Q12 28 2 12ZM15 12a3 3 0 1 1-6 0a3 3 0 1 1 6 0':
                'M4 10L9 5M4 10L9 15M4 10H15A5 5 0 0 1 15 20H11',
              ()=>save(hide?'hide':'restore',pc,r));
            row(hide?visible:hidden,name,sub,hide?()=>chooseRepo(pc,r):null,action,hide?'▣':'◌');
          }
        });
      }
      function browse(){
        clearTimeout(delay);adding=true;
        mobileBack?.sync?.();
        const head=node('div','wr-head'),tabs=node('div','wr-tabs'),input=node('input','');
        const items=node('div','wr-items');
        head.append(icon('Back','M19 12H5M11 6L5 12L11 18',back),node('strong','','Add repo'),
          icon('Close','M6 6L18 18M6 18L18 6',close));
        for(const pc of machines){
          const tab=button('',hostName(pc),()=>{machine=pc;path=[];browse();});
          tab.setAttribute('aria-pressed',String(pc===machine));tabs.append(tab);
        }
        input.type='search';input.placeholder='Find folder';input.autocomplete='off';
        input.setAttribute('aria-label',input.placeholder);
        notice.replaceChildren();
        const search=node('div','wr-search');
        const lens=svg(search,'svg',{viewBox:'0 0 24 24',width:18,height:18,fill:'none',stroke:'currentColor','stroke-width':1.7,'aria-hidden':true});
        svg(lens,'circle',{cx:10,cy:10,r:7});svg(lens,'path',{d:'M15 15L21 21'});
        search.append(input);
        dialog.replaceChildren(head,...(machines.length>1?[tabs]:[]),search,notice,items);
        head.querySelector('button').focus();
        async function load(offset=0){
          const n=++seq,query=input.value.trim();
          notice.replaceChildren();
          try{
            const {rows,error}=await shown.get(machine);
            if(stale(n))return;
            if(error)throw Error(error);
            const result=await api('folders',machine,{folder:path.at(-1)||'',query,offset});
            if(stale(n))return;
            if(!offset)items.replaceChildren();
            for(const f of result.folders){
              const name=f.name;
              const enter=()=>{path.push(f.folder);browse();};
              if(f.reason==='folder'){
                row(items,name,'',enter,icon('Open '+name,'M9 5L16 12L9 19',enter),'□');
                continue;
              }
              const present=rows.some(r=>!r.hidden&&r.key===f.key);
              const action=icon((present?'Already shown ':f.key?'Add ':'Unavailable ')+name,present?'M4 12L10 18L21 6':f.key?'M4 12H20M12 4V20':
                'M6 11H18V21H6ZM8 11V7A4 4 0 0 1 16 7V11',()=>save('add',machine,f));
              action.disabled=present||!f.key;
              row(items,name,f.key?'':'Outside allowed folders',enter,action,f.key?'▣':'□');
            }
            if(result.more){
              const more=button('wr-more','…',e=>{e.currentTarget.remove();load(offset+48);});
              more.setAttribute('aria-label','More folders');items.append(more);
            }
          }catch(e){if(!stale(n))notice.textContent=e.message;}
        }
        input.oninput=()=>{
          clearTimeout(delay);seq++;items.replaceChildren();
          delay=setTimeout(load,250);
        };
        load();
      }
      menu();
    }
    function makeFilter(){
      const select=node('select','wh-filter');
      select.setAttribute('aria-label','Repository');
      select.append(new Option('All repos',''));
      const wrap=node('span','wh-filter-wrap');
      if(!fictional&&data?.can_edit){
        select.setAttribute('aria-haspopup','dialog');
        select.style.pointerEvents='none';
        wrap.onclick=e=>{if(e.target===wrap)pickRepos(select);};
        select.onmousedown=e=>e.preventDefault();
        select.onclick=e=>{e.preventDefault();pickRepos(select);};
        select.onkeydown=e=>{
          if(['Enter',' ','ArrowDown'].includes(e.key)){e.preventDefault();pickRepos(select);}
        };
      }
      wrap.append(select,node('span','wh-chevron'));
      return {select,wrap};
    }
    function timeline(query,pulse){
      const restoreToggle=document.activeElement===searchToggle;
      const {tracks,others}=histories();
      const {select:filterBox,wrap:filterWrap}=makeFilter();
      const order=t=>/telemetry/i.test(t.repo.name)?0:t.repo.name==='orrery'?1:2;
      tracks.sort((a,b)=>order(a)-order(b));
      let index=0;
      for(const t of tracks){
        filterBox.append(new Option(t.repo.name+(t.alternate?' · Separate history':''),String(filterBox.options.length)));
        if(!t.alternate){
          if(t.repo.name==='orrery'&&index===0)index=1;
          t.lane=['silver','gold'][index++]||'';
        }
      }
      if(!tracks.some(t=>t.id===filter))filter='';
      filterBox.selectedIndex=tracks.findIndex(t=>t.id===filter)+1;
      fitFilter(filterBox);
      filterBox.onchange=()=>{filter=tracks[filterBox.selectedIndex-1]?.id||'';fitFilter(filterBox);render();};
      const chosen=tracks.filter(t=>filter?t.id===filter:!t.alternate);
      if(filter&&chosen.length)chosen[0].lane ||= 'silver';
      const groups=jobs(chosen,query);
      const sources=chosen.flatMap(t=>t.cs);
      const partial=data?.partial||peers?.partial||sources.some(c=>c.busy||c.error||c.partial);
      const header=node('div','wh-header');
      const period=formatDay(cutoff())+' – '+(cutoff().slice(0,7)===today.slice(0,7)?Number(today.slice(-2)):formatDay(today));
      const heading=node('h3','','History');
      if(loading)heading.append(node('span','wh-sync','Syncing…'));
      const actions=node('span','wh-actions');
      actions.append(node('small','',period+(partial?'':' · '+groups.reduce((n,[,r])=>n+r.length,0))),searchToggle);
      header.append(heading,node('span','wh-sep','·'),filterWrap,actions);
      searchToggle.setAttribute('aria-expanded',String(searching));
      clearHistory();
      headerSlot.replaceChildren(header);
      showTurns();
      if(restoreToggle)searchToggle.focus();
      for(const t of tracks.filter(t=>t.alternate))
        history.append(button('wt-history-link','Separate history · '+t.repo.name,()=>{filter=t.id;render();}));
      for(const {repo,machine,id} of others.values())if(!channels.has('peer'+id)){
        history.append(button('wt-history-link','Separate history · '+machine,()=>{
          filter='alternate'+id;
          source({...repo,id,name:repo.name+' · '+machine},true,session.signal,filter);
          channels.get('peer'+id).alternate=true;
        }));
      }
      const legend=node('div','wh-legend');
      for(const {lane,repo} of chosen)if(lane){
        const name=repo.name;
        const label=node('span',lane,name==='orrery-telemetry'?'telemetry':name);
        label.style.left=axis(lane)+'px';
        label.title=name;
        legend.append(label);
      }
      if(legend.childElementCount)history.append(legend);
      const plots=[], yesterday=new Date(today+'T12:00');
      yesterday.setDate(yesterday.getDate()-1);
      for(const [day,rows] of groups){
        const name=formatDay(day)+(partial?'':' · '+rows.length);
        const folded=!query&&day!==today&&(small||localDay(yesterday)!==day);
        const dayKey='day'+day;
        if(folded&&!expanded.has(dayKey)){
          const line=button('wh-fold','',()=>{expanded.add(dayKey);render();});
          const ranked=[...rows].sort((a,b)=>!!b.e.pr-!!a.e.pr);
          const sample=ranked.filter((r,i,all)=>all.findIndex(v=>v.track.id===r.track.id)===i);
          if(sample.length===1&&ranked.length>1)sample.push(ranked[1]);
          line.append(node('strong','',name),stack(actors(rows.map(j=>({actors:j.people})))),
            node('span','',sample.slice(0,small?1:2).map(j=>j.e.title).join(' · ')+(small&&!partial&&rows.length>1?' +'+(rows.length-1):'')),node('b','','›'));
          history.append(line);continue;
        }
        const heading=button('wh-day',name+(folded?' ⌄':''),()=>{expanded.delete(dayKey);render();});
        if(!folded)heading.disabled=true;
        const body=node('div','wh-body'), anchors=[];
        history.append(heading,body);
        const cap=query||expanded.has(day)?rows.length:day===today?(small?4:6):2;
        for(const job of rows.slice(0,cap))showJob(job,body,anchors);
        if(!query)plots.push([body,anchors,pulse]);
        if(rows.length>cap)history.append(button('wt-more',partial?'Show more ›':'Show '+(rows.length-cap)+' more ›',()=>{expanded.add(day);render();}));
      }
      for(const args of plots)plot(...args);
      more.disconnect();
      if(!query&&sources.some(c=>c.next||c.rows.at(-1)?.day<cutoff())){
        const tail=button('wt-more wh-tail','Load older',older);
        history.append(tail);
        if(!sources.some(c=>c.busy||c.error))more.observe(tail);
      }
      if(sources.some(c=>c.error))history.append(button('wt-more','History unavailable · Retry',()=>{
        for(const c of sources)if(c.error)channels.delete(c.id);
        refresh(session.signal,true);
      }));
    }
    // A graph page uses the existing scoped history transport. Page handles
    // are opaque; neither a revision expression nor a path leaves the viewer.
    const graphs=new Map();
    let graphFilter='', picked='', popover, graphLimit=100, railTop=null;
    function graphSources(){
      const result=[];
      for(const remote of [false,true]){
        const catalog=remote?peers:data;
        for(const repo of catalog?.repos||[]){
          const grants=remote?repo.graphs:{local:repo.dag};
          for(const [host,token] of Object.entries(grants||{})){
            if(!token)continue;
            const machine=remote?host:catalog.machine||'Local';
            const key=JSON.stringify([remote,repo.id,host]);
            result.push({remote,repo,key,machine,token,group:repo.repoKey||key});
          }
        }
      }
      return result;
    }
    async function graphPage(source,token,signal,append=false){
      const {key,repo,remote,machine}=source;
      const prior=graphs.get(key);
      if(prior?.busy||signal.aborted)return;
      if(append && (!prior?.points || prior.token!==source.token))return;
      const peerRevision=remote?peers?.revision:null;
      const entry={...prior,busy:true,failed:false,remote,token:source.token};
      graphs.set(key,entry);
      try{
        const path=remote?'/peers':'/history';
        const page=await request(path+'?repo='+repo.id+'&page='+token,signal);
        if(signal.aborted||graphs.get(key)!==entry)return;
        if(edit){
          if(prior)graphs.set(key,prior);else graphs.delete(key);
          return;
        }
        if(page.page!==token||!Array.isArray(page.dag))throw Error();
        const points=append?entry.points:new Map();
        if(!append){entry.extended=false;entry.consumed=new Set();}
        else if(token!==source.token)entry.consumed.add(token);
        // Keep each date-ordered response distinct, including Load earlier.
        const batch=new Map(page.dag.map((n,i)=>[n.oid,i]));
        batch.localSource=remote?null:[source.repo.id,token];
        batch.shallow=page.shallow;
        for(const n of page.dag){
          if(remote)for(const t of n.checkouts||[])bindPeer(t,machine);
          points.set(n.oid,{...n,batch,peerRevision});
        }
        // Reuse only ancestors still linked from the new page. Never carry
        // checkout controls, branch tips or pagination grants across tokens.
        if(!append&&prior?.extended&&prior.points&&pane.scrollTop>0){
          for(const n of points.values())for(const oid of n.parents){
            if(points.has(oid))continue;
            const old=prior.points.get(oid);
            if(!old)continue;
            points.set(oid,{...old,refs:[],checkouts:[],moreCheckouts:0});
            entry.extended=true;
          }
        }
        const cursors=new Set(append?entry.cursors:[]);
        cursors.delete(token);
        for(const next of [page.more,page.older])if(next&&next!==token&&!entry.consumed.has(next))cursors.add(next);
        Object.assign(entry,{points,cursors,base:page.base,root:page.root,machine,
          defaultBranch:page.defaultBranch||page.base,placeHost:page.placeHost||'github',placeCheckedAt:page.placeCheckedAt||0,
          placePending:page.placePending===true});
      }catch(error){
        if(!signal.aborted){
          entry.failed=true;
          entry.permanent=permanentError(error);
          if(!append&&entry.permanent)delete entry.points;
          else if(!append&&prior?.points)entry.token=prior.token;
        }
      }finally{
        entry.busy=false;
        if(!signal.aborted)redraw();
      }
    }
    async function refreshGraphs(signal,remote){
      const sources=graphSources().filter(s=>s.remote===remote);
      for(const [key,g] of graphs)if(g.remote===remote&&!sources.some(s=>s.key===key))graphs.delete(key);
      // One pool per visible session. A late completion cannot take a
      // slot from the next session or write its token into a new graph.
      const pool=graphPool;
      await Promise.all(sources.map(s=>new Promise(done=>{
        pool.queue.push(async()=>{
          try{
            if(signal.aborted||edit)return;
            const prior=graphs.get(s.key);
            const changed=prior?.token!==s.token;
            if(changed&&prior)graphs.set(s.key,{...prior,busy:false});
            await graphPage(s,s.token,signal,!changed&&prior?.extended);
          }finally{done();}
        });
        drainGraphs(pool);
      })));
    }
    let graphPool;
    function drainGraphs(pool){
      while(pool.active<3&&pool.queue.length){
        pool.active++;
        pool.queue.shift()().finally(()=>{pool.active--;drainGraphs(pool);});
      }
    }
    function graphGroups(sources){
      const groups=new Map();
      for(const s of sources){
        const page=graphs.get(s.key);
        if(!groups.has(s.group))groups.set(s.group,{key:s.group,repo:s.repo,points:new Map(),sources:[]});
        const g=groups.get(s.group);
        g.sources.push(s);
        if(!page?.points||(page.token!==s.token&&!pane.scrollTop))continue;
        g.root ||= page.root;
        if(page.defaultBranch)g.defaultBranch ||= page.defaultBranch;
        if(page.placeHost)g.placeHost=page.placeHost;
        if(page.placeCheckedAt>0)g.placeCheckedAt=Math.max(g.placeCheckedAt||0,page.placeCheckedAt);
        const base={name:page.base||'HEAD',machine:s.machine,root:page.root,seen:new Set(),gap:false};
        const todo=[base.root];
        while(todo.length){
          const oid=todo.pop();
          if(base.seen.has(oid))continue;
          const point=page.points.get(oid);
          if(!point){base.gap=true;continue;}
          base.seen.add(oid);
          todo.push(...point.parents);
        }
        for(const raw of page.points.values()){
          let n=g.points.get(raw.oid);
          if(!n){
            n={...raw,group:g,refs:new Set(),children:[],boxes:[],inspections:[],people:new Map(),evidence:new Map(),batches:[],machines:new Set(),
              bases:[],moreCheckouts:0};
            g.points.set(n.oid,n);
          }
          if(raw.batch){
            n.batches.push(raw.batch);
            if(JSON.stringify(raw.parents)!==JSON.stringify(n.parents))n.conflictingParents=true;
          }
          n.title ||= raw.title;
          if(raw.task)(n.goals??=new Set()).add(raw.task);
          n.bases.push(base);
          n.moreCheckouts+=raw.moreCheckouts||0;
          if(raw.state==='OPEN'){n.state=raw.state;n.pr=raw.pr;}
          else if(raw.state==='MERGED'&&n.state!=='MERGED'){n.state=raw.state;n.pr=raw.pr;}
          else if(raw.pr&&!n.pr)n.pr=raw.pr;
          if(raw.place){
            const pr={unknown:0,pending:1,local:2,pushed:3,default:4};
            if(!n.placeMachine||pr[raw.place]>pr[n.place]){n.place=raw.place;n.placeMachine=s.machine;n.placeCheckedAt=page.placeCheckedAt||0;}
          }
          if(page.root===raw.oid)n.refs.add(page.base);
          for(const ref of raw.refs||[])n.refs.add(ref);
          for(const t of raw.checkouts||[]){
            const agents=t.agents.map(a=>{
              const live=roster?.get(keyOf({name:a.name,machine:s.remote?s.machine:''}));
              return {...a,role:live?.role||a.role,state:live&&status.has(live.state)?live.state:a.state,
                checkout:t.id,peerRevision:raw.peerRevision,repo:s.repo.id,machine:s.machine,remote:s.remote};
            });
            n.boxes.push({...t,sourceTree:t,agents,remote:s.remote,machine:s.machine});
            for(const a of agents)n.people.set(s.machine+'/'+(a.actorId||'live:'+a.name),{...a,repo:s.repo.id});
          }
          if(raw.inspect)n.inspections.push({source:s,token:raw.inspect});
          for(const a of raw.actors||[]){
            const k=s.machine+'/'+a.id,live=n.people.get(k);
            // Never derive historical attribution from the current checkout.
            const {id,name,kind,observed,observations,role,reader,provider,program,harness_kind,locality}=a;
            if(Number.isFinite(observed))n.evidence.set(k,{id,name,kind,observed,observations,
              role,reader,provider,program,harness_kind,locality,repo:s.repo.id,machine:s.machine,remote:s.remote});
            const separate=!live&&n.boxes.some(t=>t.machine===s.machine&&t.agents.some(p=>p.name===a.name));
            n.people.set(k,{...live,...a,separate,role:live?.role||a.role,repo:s.repo.id,machine:s.machine,remote:s.remote});
          }
          n.machines.add(s.machine);
        }
      }
      return [...groups.values()].sort((a,b)=>Number(/telemetry/i.test(b.repo.name))-Number(/telemetry/i.test(a.repo.name)));
    }
    function graphJobs(g,query){
      const points=g.points;
      for(const n of points.values()){
        for(const oid of n.parents)points.get(oid)?.children.push(n);
        n.key=g.key+':'+n.oid;
      }
      // Parent disagreement invalidates both source pages, regardless of
      // arrival order. A shallow root is not proof of complete ancestry.
      const conflicts=new Set();
      for(const n of points.values())if(n.conflictingParents)
        for(const batch of n.batches)conflicts.add(batch);
      // Peer pages omit shallow. Only a declared full history proves a
      // parentless node is a real root rather than a truncated boundary.
      const uncertain=[...points.values()].filter(n=>n.batches.some(b=>
        b.shallow===true||conflicts.has(b)||(b.shallow!==false&&!n.parents.length)));
      while(uncertain.length){
        const n=uncertain.pop();
        if(n.uncertain)continue;
        n.uncertain=true;
        for(const child of n.children)uncertain.push(child);
      }
      // Colour the first-parent spine separately from reachability. A
      // second-parent commit already reachable from base isn't an open tip.
      const spine=[];
      for(let n=points.get(g.root);n&&!n.spine;n=points.get(n.parents[0])){
        n.spine=true;spine.push(n);
      }
      function include(target,source){
        for(const [key,a] of source.evidence){
          if(!Number.isFinite(target.at)||a.observed>target.at)continue;
          const prior=target.people.get(key);
          if(!prior||(prior.included&&prior.kind==='visited'&&a.kind!=='visited'))
            target.people.set(key,{...a,included:true,folded:target.parents.length===1,
              observations:a.observations?.filter(r=>Number.isFinite(r.at)&&r.at<=target.at)});
        }
      }
      // Collect before publishing: a missing first-parent ancestor may
      // already contain any apparent contributor from another page.
      function walk(stack,seen){
        const added=[];
        let complete=true;
        while(stack.length){
          const p=points.get(stack.pop());
          if(!p){complete=false;continue;}
          if(seen.has(p))continue;
          seen.add(p);added.push(p);
          for(const oid of p.parents)stack.push(oid);
        }
        return {added,complete};
      }
      function closesInPage(n,branch,batch){
        // A page is a single date-ordered response, not a union of
        // machines or cursors. Every visible edge must go forward in it.
        const later=(p,id)=>batch.get(id)>batch.get(p.oid);
        if(!n.parents.every(id=>later(n,id)))return false;
        const side=new Set(branch.map(p=>p.oid)),joins=new Set();
        for(const p of branch){
          if(!p.batches.includes(batch)||!p.parents.length)return false;
          for(const id of p.parents){
            if(!later(p,id))return false;
            if(!side.has(id))joins.add(id);
          }
        }
        // Prove each boundary from F using this very page. An edge from
        // another source must not close a gap in the first-parent proof.
        const todo=[n.parents[0]],visited=new Set();
        while(todo.length&&joins.size){
          const id=todo.pop(),p=points.get(id);
          if(visited.has(id)||!p?.batches.includes(batch))continue;
          visited.add(id);joins.delete(id);
          for(const parent of p.parents)if(later(p,parent))todo.push(parent);
        }
        return !joins.size;
      }
      function mergePeople(n,seen,firstComplete){
        if(n.uncertain)return false;
        const branch=walk(n.parents.slice(1).reverse(),seen);
        const safe=firstComplete||(branch.complete&&n.batches.some(batch=>closesInPage(n,branch.added,batch)));
        if(safe)for(const p of branch.added)if(!p.spine)include(n,p);
        return firstComplete&&branch.complete;
      }
      // Extend the first-parent closure oldest first, including gaps in
      // previously merged branches. Visit each mainline ancestor once.
      const reachedMain=new Set();
      let complete=true;
      for(const n of spine.reverse()){
        if(n.parents.length&&!reachedMain.has(points.get(n.parents[0])))complete=false;
        reachedMain.add(n);
        if(n.parents.length>1)complete=mergePeople(n,reachedMain,complete);
      }
      const jobs=[];
      for(const n of points.values()){
        const merge=n.parents.length>1, unborn=/^0+$/.test(n.oid);
        const reached=n.bases.filter(b=>b.seen.has(n.oid));
        const gap=n.bases.some(b=>b.gap&&!b.seen.has(n.oid));
        const tip=!reached.length&&!gap&&!n.children.length;
        const stage=n.refs.size||n.boxes.length||n.children.length!==1||n.spine||merge||tip;
        if(!stage&&!query&&n.key!==picked)continue;
        n.tip=tip;n.merge=merge;
        if(merge&&!n.spine){
          // A side merge has its own first parent, independent of main.
          const seen=new Set([n]);
          const first=walk([n.parents[0]],seen);
          mergePeople(n,seen,first.complete);
        }
        const segment=merge?points.get(n.parents[1]):n;
        let first=segment,folded=!merge&&stage;
        n.count=first?1:0;
        while(first?.parents.length===1&&n.count<points.size){
          const p=points.get(first.parents[0]);
          if(!p||p.spine||p.children.length>1||p.parents.length>1||p.refs.size)break;
          if(p.boxes.length)folded=false;
          if(folded&&!n.uncertain)include(n,p);
          first=p;n.count++;
        }
        n.fork=points.get(first?.parents[0]);
        const owner=n.boxes.find(t=>t.manual)||n.boxes.find(t=>t.title);
        const goal=n.goals;
        n.branch=owner?.branch||n.branch||n.boxes.find(t=>t.branch)?.branch||[...n.refs][0]||'';
        const distinct=displayPeople(n.people);
        const sole=new Set(distinct.map(a=>keyOf(a))).size===1?distinct.find(a=>a.task||a.role?.trim())||distinct[0]:null;
        const statusWord=merge?'Merged commit':n.children.length>1?'Branch point':n.boxes.length?'Branch head':tip?'Branch tip':'Commit';
        n.label=(owner?.manual&&nonExp(owner.title))||(goal?.size===1&&nonExp([...goal][0]))||nonExp(owner?.title)||(n.pr&&n.title!==n.branch?nonExp(n.title):null)||
          (merge&&n.branch?nonExp(first?.title):null)||
          (n.tip&&folded&&!query&&first?.key!==picked?nonExp(first?.title):null)||nonExp(n.title)||nonExp(n.branch)||
          nonExp(sole?.task)||nonExp(sole?.role?.trim())||statusWord;
        n.status=n.state==='OPEN'?'PR #'+n.pr+' open':n.state==='MERGED'?'#'+n.pr+' merged':
          reached.length&&reached.length<n.bases.length?'On '+reached[0].machine:
          gap?'Incomplete history':!reached.length?'Off '+n.bases[0].name:
          merge?'Merged'+(n.pr&&!n.state?' · #'+n.pr:''):
          n.children.length>1?'Branch point':'Commit';
        for(const t of n.boxes)if(t.dirty||unborn){
          const agents=[...t.agents].sort((a,b)=>workRank(a)-workRank(b));
          const lead=agents[0];
          const fromExp=expBranch(t.branch);
          const soleHere=n.boxes.filter(b=>b.machine===t.machine).length===1;
          const reservedHere=[...n.people.values()].filter(a=>a.machine===t.machine&&!a.checkout&&a.kind==='reserved'&&
            (t.branch?a.observations?.some(o=>o.kind==='reserved'&&o.branch===t.branch):soleHere));
          const uniqueReserved=new Set(reservedHere.map(a=>a.id||a.name)).size===1?reservedHere[0]:null;
          const matched=fromExp&&!lead&&!uniqueReserved?[...n.people.values()].find(a=>a.name===fromExp&&a.machine===t.machine):null;
          const knownRoster=fromExp&&!lead&&!uniqueReserved&&!matched&&(
            roster?.has(keyOf({name:fromExp,machine:t.remote?t.machine:''}))||rosterMatch?.(fromExp,t.remote?t.machine:''));
          const ownerActor=lead||uniqueReserved||(!fromExp?null:matched?(matched.kind==='visited'?{...matched,kind:'branch'}:matched):
            (knownRoster||isOrreryName(fromExp))?{id:'exp:'+t.machine+':'+fromExp,name:fromExp,machine:t.machine,remote:t.remote,kind:'branch'}:null);
          // Only this checkout's own tip can describe its work. A shared
          // ancestor's first subject would label every branch the same.
          const subject=tip&&!n.uncertain&&!merge&&!n.pr&&n.parents.length===1&&
            n.boxes.length===1&&!n.moreCheckouts&&t.branch&&[...n.refs].every(ref=>ref===t.branch)&&nonExp(n.title);
          const label=lead?workTitle(t,agents.find(a=>a.task)||lead,subject):
            (unborn?'First changes':
              ((t.manual||t.source==='manual')&&nonExp(t.title))||nonExp(ownerActor?.task)||nonExp(t.title)||
              nonExp(ownerActor?.role?.trim())||nonExp(t.branch)||nonExp(n.title)||'Uncommitted changes');
          const rowPeople=lead?new Map(agents.map(a=>[a.name,a])):
            ownerActor?new Map([[ownerActor.machine+'/'+(ownerActor.id||ownerActor.name),ownerActor]]):new Map();
          if(!unborn&&!nonExp(n.title)&&sole&&ownerActor&&keyOf(sole)===keyOf(ownerActor)&&n.label===label)
            n.label=statusWord;
          jobs.push({...n,key:n.key+':'+t.machine+t.id,dirty:true,merge:false,tip:false,
            branch:t.branch||'',label,rank:lead?workRank(lead):3,status:unborn?'First changes':'Uncommitted',
            place:'local',placeMachine:t.machine,placeCheckedAt:0,pr:null,state:null,
            boxes:[t],people:rowPeople,machines:new Set([t.machine]),
            parents:unborn?[]:[n.oid],at:Math.floor(Date.now()/1000),count:0,fork:unborn?null:n});
        }
        if(!unborn)jobs.push(n);
      }
      return jobs.filter(n=>!query||[n.label,translation?.text(n),n.branch,n.title,n.status,g.repo.name,...n.refs,
        ...displayPeople(n.people).map(a=>a.name)].some(s=>String(s||'').toLowerCase().includes(query)));
    }
    function graphOrder(jobs){
      const available=new Set(jobs);
      for(const n of jobs){n.edges=[];n.parentSlots=[];n.arcs=[];n.incoming=0;}
      for(const n of jobs){
        for(const [slot,oid] of n.parents.entries()){
          let p=n.group.points.get(oid),steps=0;
          while(p&&!available.has(p)&&p.parents.length===1&&p.children.length===1&&
                !p.refs.size&&!p.spine&&++steps<n.group.points.size)p=n.group.points.get(p.parents[0]);
          if(p&&available.has(p)){n.edges.push(p);n.parentSlots.push(slot);p.incoming++;}
        }
      }
      // Kahn order keeps children above their parents even with clock skew.
      const pool=jobs.filter(n=>!n.incoming),order=[];
      const compare=(a,b)=>(b.rank??4)-(a.rank??4)||a.at-b.at||b.key.localeCompare(a.key);
      pool.sort(compare);
      while(pool.length){
        const n=pool.pop();n.index=order.length;order.push(n);
        for(const p of n.edges)if(!--p.incoming){pool.push(p);pool.sort(compare);}
      }
      return order;
    }
    let drawerJob, opening;
    let closePoint;
    function closeDrawer(event){
      if(edit)return;
      closePoint=event?.detail?[event.clientX,event.clientY]:null;
      hideGraphCard();
      const drawer=history.querySelector('.wd-drawer');
      drawerJob?.abort();
      if(!picked)return;
      picked='';
      let done=false,timer;
      const finish=()=>{
        if(done)return;
        done=true;clearTimeout(timer);
        if(!picked&&drawer?.isConnected){drawer.remove();render();}
      };
      if(!drawer||matchMedia('(prefers-reduced-motion: reduce)').matches)return finish();
      drawer.classList.add('wd-out');
      drawer.addEventListener('animationend',e=>{
        if(e.target===drawer&&e.animationName==='wd-out')finish();
      });
      timer=setTimeout(finish,260);
    }
    let mobileTargets;
    // A past actor can link to today's roster, never supply its launch credentials.
    function currentPerson(a){
      if(fictional||a.separate||a.checkout||a.unassigned||a.fromHistory)return a;
      const machine=a.remote?a.machine:'';
      if(a.remote&&!machine)return a;
      if(phone){
        if(!rosterMatch?.(a.name,machine))return a;
        if(a.remote)return verifyPeer?{...a,fromHistory:true,launch:peerIdentity?.(a.name,machine)}:a;
        const live=mobileTargets?.get(a.name);
        if(!live)return a;
        const {state,revision,checkout,unassigned}=live;
        return {...a,state,revision,checkout,unassigned,fromHistory:true};
      }
      if(!roster)return a;
      const agent=roster.get(keyOf({name:a.name,machine}));
      return agent?{...a,state:agent.state,role:a.role||agent.role,rosterOnly:true,version:generation}:a;
    }
    function personCard(record,signal,git){
      const a=currentPerson(record);
      const card=node('section','wd-record'),note=node('div','wd-meta');
      if(git)card.bindingChanged=()=>{
        const now=currentPerson(record);
        if(phone)return a.launch!==now.launch||a.revision!==now.revision||a.checkout!==now.checkout;
        return a.rosterOnly!==now.rosterOnly||a.version!==now.version||a.state!==now.state||a.role!==now.role;
      };
      const canOpen=!phone&&liveTarget(a,true);
      const archived=!phone&&!canOpen&&!fictional&&!a.remote&&a.reader;
      const target=a.rosterOnly&&!a.remote?{...a,machine:''}:a;
      const line=canOpen||archived?button('wd-person','',e=>canOpen?openAgent(target,line,note):read(e)):node('div','wd-person');
      if(canOpen)line.title=line.ariaLabel='Open Reader · '+agentName(a);
      if(archived){
        line.title=line.ariaLabel='Read conversation · '+agentName(a);
        line.setAttribute('aria-expanded','false');
      }
      const info=node('div','wd-identity');
      if(!phone&&a.role)info.title=a.role;
      info.append(node('strong','',a.name));
      if(archived)info.append(node('span','wd-meta','Read only'));
      if(a.state&&!(a.rosterOnly&&a.state==='live'))info.append(activity(a));
      info.append(node('div','wd-meta',[a.role,a.machine].filter(Boolean).join(' · ')));
      note.setAttribute('role','status');
      if(!phone)line.append(face(a,true));
      else line.append(readerFace(a,true,note));
      line.append(info);
      let historyLog;
      async function read({currentTarget:go}){
          if(signal.aborted||go.disabled)return;
          if(historyLog){
            historyLog.open=!historyLog.open;
            return;
          }
          go.disabled=true;
          try{
            const d=await request('/history?repo='+a.repo+'&page='+a.reader,signal);
            if(signal.aborted||!card.isConnected)return;
            if(!d.messages?.length)throw Error();
            const log=node('details','wd-log');log.open=true;
            log.append(node('summary','',phone?'Conversation · Read only':agentName(a)+' · Read only'));
            for(const m of d.messages)log.append(node('strong','',m.role),node('p','',m.text));
            if(phone)note.replaceChildren(log);
            else{
              note.replaceChildren();
              historyLog=log;
              log.ontoggle=()=>go.setAttribute('aria-expanded',String(log.open));
              card.parentElement.append(log);
            }
          }catch{
            if(!signal.aborted)note.textContent='History unavailable or permission expired';
          }finally{go.disabled=false;}
      }
      const live=phone&&liveTarget(a);
      if(phone&&!fictional&&(live||(!a.remote&&a.reader))){
        const go=button('wd-talk','',live?()=>openAgent(a,go,note):read);
        go.setAttribute('aria-label',live?'Open Reader':'Read conversation');
        svg(svg(go,'svg',{width:20,height:20,viewBox:'0 0 24 24',fill:'none',stroke:'currentColor'}),
          'path',{d:'M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-8l-6 4v-4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM9 9h6M9 13h4'});
        line.append(go);
      }
      if(!git){card.append(line,note);return card;}
      const operations={committed:'Committed',merged:'Merged',picked:'Cherry-picked',
        applied:'Applied patch',rebased:'Rebased',reverted:'Reverted',branch:'Branch name'};
      const kind=operations[a.kind]||(a.reservation?'Reserved now':a.kind==='reserved'?'Reservation recorded':'Present in checkout');
      card.append(line);
      if(a.kind!=='reserved'||a.reservation){
        if(phone)card.append(node('div','wd-fact',kind));
        else git.append(node('div','wd-meta',agentName(a)+' · '+kind));
      }
      const facts=new Set();
      for(const record of a.observations||[]){
        const label=operations[record.kind]||(record.kind==='visited'?'Visited':'Reservation recorded');
        facts.add([label,record.branch,new Date(record.at*1000).toLocaleString()].filter(Boolean).join(' · '));
      }
      if(!facts.size&&a.observed)facts.add(kind+' · '+new Date(a.observed*1000).toLocaleString());
      if(a.included)facts.add(a.folded?'Observed on folded branch':'Observed on merged branch');
      if(facts.size)git.append(node('div','wd-meta',[agentName(a),...facts].join(' · ')));
      card.append(note);
      return card;
    }
    // Legacy exports omit checkout actor IDs. Only pair their reservation facts.
    function displayPeople(people){
      const groups=new Map(),out=[];
      for(const a of people.values()){
        if(a.kind==='visited'&&!a.checkout&&!a.reservation)continue;
        if(!a.remote||a.included||!a.name){out.push(a);continue;}
        const key=keyOf(a);
        if(!groups.has(key))groups.set(key,[]);
        groups.get(key).push(a);
      }
      for(const group of groups.values()){
        const live=group.find(a=>a.checkout&&a.reservation&&!a.actorId);
        const past=group.find(a=>!a.checkout&&a.kind==='reserved'&&a.observed);
        if(group.length===2&&live&&past){
          out.push({...live,observations:past.observations?.length?past.observations:
            [{kind:'reserved',at:past.observed}]});
        }else out.push(...group);
      }
      return out;
    }
    function showPeople(n,records,git){
      const signal=(drawerJob=new AbortController()).signal;
      const people=new Map(n.people);
      records.removeAttribute('aria-busy');
      records.replaceChildren();
      const shown=new Set();
      records.bindings=[];
      function appendPerson(a){
        // Always emit Git facts. Only collapse controls for the same live roster target.
        const card=personCard(a,signal,git);
        if(card.bindingChanged)records.bindings.push(card.bindingChanged);
        if(!phone&&roster&&liveTarget(currentPerson(a),true)){
          const key=keyOf({name:a.name,machine:a.remote?a.machine:''});
          if(shown.has(key))return;
          shown.add(key);
        }
        records.append(card);
      }
      const initial=displayPeople(people);
      const renderedKeys=new Set(initial.map(a=>a.machine+'/'+(a.id||'live:'+a.name)));
      for(const a of initial)appendPerson(a);
      if(!initial.length)records.append(node('p','wd-meta','No agent record'));
      if(!n.merge||fictional)return;
      records.setAttribute('aria-busy','true');
      let pending=n.inspections.length;
      if(!pending)records.removeAttribute('aria-busy');
      for(const {source,token} of n.inspections){
        request((source.remote?'/peers':'/history')+'?repo='+source.repo.id+'&page='+token,signal).then(page=>{
          if(signal.aborted||!records.isConnected)return;
          const match=page.dag?.[0];
          if(page.page!==token||match?.oid!==n.oid||String(match.parents)!==String(n.parents))throw Error();
          for(const a of match.actors||[]){
            const key=source.machine+'/'+a.id;
            const current=people.get(key);
            people.set(key,{...a,...current,included:true,machine:source.machine,remote:source.remote,repo:source.repo.id});
          }
          if(match.limitation)git.append(node('p','','Parent history · '+match.limitation));
        }).catch(()=>{if(!signal.aborted)git.append(node('p','','Parent history unavailable'));})
          .finally(()=>{if(!--pending&&!signal.aborted){
            records.removeAttribute('aria-busy');
            const next=displayPeople(people);
            if(next.length)records.querySelector('p.wd-meta')?.remove();
            for(const a of next){
              const key=a.machine+'/'+(a.id||'live:'+a.name);
              if(!renderedKeys.has(key)){renderedKeys.add(key);appendPerson(a);}
            }
          }});
      }
    }
    // Keep the mounted controls (including focus) but bind them to the latest
    // checkout revision and parent links. The records and disclosure follow.
    function updateLines(parent,lines,end=null){
      let old=parent.firstElementChild;
      for(const line of [...lines.children]){
        if(old===end)parent.insertBefore(line,end);
        else{
          const next=old.nextElementSibling;
          if(old.tagName===line.tagName&&old.className===line.className){
            if(old.textContent!==line.textContent)old.textContent=line.textContent;
            old.onclick=line.onclick;
          }else old.replaceWith(line);
          old=next;
        }
      }
      while(old!==end){
        const next=old.nextElementSibling;
        old.remove();old=next;
      }
    }
    function graphDetails(n,interactive,drawer){
      const el=node('div','wd-card');
      const title=node('strong','',n.label);
      el.append(title);
      if(interactive){
        const close=button('wd-close','×',closeDrawer);
        close.setAttribute('aria-label','Close details');
        el.prepend(close);
      }
      const labels=new Set();
      for(const t of n.boxes){
        const multi=n.boxes.length>1||n.moreCheckouts;
        const label=multi?[t.machine,nonExp(t.branch)||(isOrreryName(expBranch(t.branch))?expBranch(t.branch):'')||'Detached',nonExp(t.title)].filter(Boolean).join(' · '):n.label;
        const editable=interactive&&!t.remote&&t.revision&&data?.can_edit&&
          data.repos.some(r=>r.trees.some(b=>b.id===t.id&&b.revision===t.revision));
        if(!editable&&labels.has(label))continue;
        labels.add(label);
        const control=editable?button('wt-title',label,e=>startEdit(t.sourceTree,e.currentTarget,
          nonExp(t.title)||(multi?nonExp(t.branch)||'':n.label))):node('div','wd-meta',label);
        if(multi)el.append(control);
        else if(editable)title.replaceWith(control);
      }
      if(n.moreCheckouts)el.append(node('div','wd-meta','+'+n.moreCheckouts+' more checkouts'));
      if(fictional)el.append(node('div','wd-meta','Reader unavailable in Demo'));
      el.append(node('div','wd-meta',[n.status,nonExp(n.branch)].filter(Boolean).join(' · ')));
      if(interactive){
        const heading=el.children[1];
        const origin=(label,p,oid)=>{
          const name=p?.label||nonExp(p?.title)||nonExp(p?.branch)||oid.slice(0,8);
          const text=label+' · '+name;
          if(!p||edit){
            el.insertBefore(node('div',phone?'wd-meta':'wd-meta wd-source',p?text:text+' · Not in this view'),phone?null:heading);
            return;
          }
          el.insertBefore(button(phone?'wd-origin':'wd-origin wd-source',text+' ›',()=>{
            if(edit)return;
            expanded.delete('fold:'+localDay(new Date(p.at*1000)));
            opening=picked=p.key;
            if(p.index===undefined&&search.value.trim()){
              if(!graphFilter)graphFilter=p.group.key;
              closeSearch();
            }else render();
            const target=history.querySelector('.wd-select[aria-expanded=true]');
            target?.scrollIntoView({block:'center'});
            target?.focus({preventScroll:true});
          }),phone?null:heading);
        };
        if(n.conflictingParents)el.append(node('div','wd-meta','Parent history differs across machines'));
        else if(!n.parents.length&&n.uncertain)el.append(node('div','wd-meta','Earlier history unavailable'));
        else n.parents.forEach((oid,i)=>{
          const parent=n.group.points.get(oid);
          origin(i?'Merged in':n.dirty?'Based on':'From',parent,oid);
          const via=n.links[i];
          if(via&&!n.parents.includes(via.oid)&&n.links.indexOf(via)===i)origin('Earlier',via,via.oid);
        });
      }
      if(interactive){
        if(!drawer){
          drawer=node('div','wd-card wd-drawer');
          if(!phone)drawer.classList.add('wd-desktop');
          drawer.drawerKey=n.key;
          if(opening===n.key)drawer.classList.add('wd-opening');
          drawer.onkeydown=e=>{if(e.key==='Escape'&&!edit)closeDrawer();};
        }
      }
      const git=node('details','wd-git');
      git.append(node('summary','','Git details'));
      if(n.title&&n.title!==n.label)el.append(node('p','',n.title));
      for(const b of n.bases){
        const state=b.seen.has(n.oid)?'On ':b.gap?'Incomplete history · ':'Off ';
        git.append(node('div','wd-meta',b.machine+' · '+state+b.name));
      }
      const facts=[n.group.repo.name,n.status,n.branch,n.dirty?'':n.oid,
        n.count?n.count+(n.count===1?' commit':' commits'):'',
        n.fork?'from '+(nonExp(n.fork.branch)||n.fork.oid.slice(0,8)):'',
        ...n.machines];
      if(n.boxes.some(b=>b.dirty===null))facts.push('Changes not checked');
      git.append(node('div','wd-meta',facts.filter(Boolean).join(' · ')));
      if(n.parents.length)git.append(node('div','wd-meta',(n.dirty?'HEAD ':'Parents ')+n.parents.join(' · ')));

      if(interactive){
        if(n.merge)git.append(node('p','','Merge operator not recorded. Visits and reservations do not establish authorship.'));
        if(!drawer.records){
          drawer.records=node('div','wd-records');
          drawer.facts=node('div','wd-facts');
          drawer.git=node('details','wd-git');
          drawer.git.append(drawer.facts);
          drawer.append(drawer.records,drawer.git);
        }
        updateLines(drawer,el,drawer.records);
        translation?.detail(n,drawer);
        updateLines(drawer.git,git,drawer.facts);
        const peopleKey=JSON.stringify([Array.from(n.people,([key,a])=>[key,a,liveTarget(a,true)]),
          n.inspections.map(({source,token})=>[source.key,token])]);
        if(drawer.peopleKey!==peopleKey||drawer.records.bindings.some(changed=>changed())){
          drawerJob?.abort();
          drawer.peopleKey=peopleKey;
          drawer.facts.replaceChildren();
          showPeople(n,drawer.records,drawer.facts);
        }
        return drawer;
      }else for(const a of displayPeople(n.people))el.append(node('div','wd-meta',agentName(a)));
      return el;
    }
    function graphLanes(g,order,single){
      const narrow=small&&document.documentElement.classList.contains('wt-rail');
      const center=(single?(small?32:86):g.gold?(small?36:100):(small?28:72))/(narrow?2:1);
      const sign=g.gold?1:-1,step=narrow?4:small?8:18;
      const lanes=single?(small?[-1,1,-2,2]:[-1,1,-2,2,-3,3]):[sign,2*sign,3*sign];
      const occupied=lanes.map(()=>[]);
      const chains=[];
      for(const n of order){
        if(n.group!==g)continue;
        if(n.spine){n.x=center;continue;}
        if(n.dirty||n.chain)continue;
        const chain={nodes:[],start:n.index,end:n.index};
        chains.push(chain);
        for(let p=n;p&&!p.spine&&!p.chain;p=p.parentSlots[0]===0?p.edges[0]:null){
          chain.nodes.push(p);p.chain=chain;chain.end=p.index;
          if(p.parentSlots[0]===0)chain.end=p.edges[0].index;
        }
      }
      for(const n of order)if(n.group===g)n.edges.forEach((p,i)=>{
        if(n.dirty||!n.parentSlots[i])return;
        // A deleted ref may leave only a compressed second-parent arm.
        // Reserve its own lane even if both ends are on the trunk.
        if(p.spine||p.chain===n.chain){
          const arc={nodes:[],start:n.index,end:p.index,owner:n};
          chains.push(arc);n.arcs[i]=arc;
        }else if(p.chain)p.chain.start=Math.min(p.chain.start,n.index);
      });
      for(const c of chains)c.priority=c.nodes.some(n=>n.key===picked)?0:
        c.nodes.some(n=>n.boxes.some(t=>t.agents.length))?1:
        c.nodes.some(n=>n.boxes.some(t=>t.dirty))?2:3;
      chains.sort((a,b)=>a.priority-b.priority||(a.end-a.start)-(b.end-b.start)||a.start-b.start);
      for(const c of chains){
        const slot=occupied.findIndex(entries=>entries.every(e=>e.end<=c.start||c.end<=e.start));
        if(slot!==-1){occupied[slot].push(c);c.x=center+lanes[slot]*step;}
        for(const n of c.nodes){
          // Keep staffed checkouts visible even when every lane is occupied.
          n.crowded=slot===-1&&!n.boxes.some(t=>t.agents.length);
          n.x=c.x??center+lanes.at(-1)*step;
        }
      }
      for(const n of order)if(n.group===g&&n.dirty)n.x=n.edges[0]?.x??center;
    }
    // Resolve each merge arm separately. Never cross an unknown parent,
    // switch repositories or take a hidden merge's side branch.
    function visibleLinks(nodes){
      const visible=new Set(nodes),cache=new Map();
      function nearest(p){
        const path=new Set();
        while(p&&!visible.has(p)&&!cache.has(p)){
          if(p.conflictingParents||path.has(p))return;
          path.add(p);
          p=p.group.points.get(p.parents[0]);
        }
        const target=cache.has(p)?cache.get(p):p;
        for(const step of path)cache.set(step,target);
        return target;
      }
      for(const n of nodes)n.links=n.parents.map(oid=>{
        if(n.conflictingParents)return;
        const p=nearest(n.group.points.get(oid));
        return p?.index>n.index?p:undefined;
      });
    }
    let hoverTimer;
    function hideGraphCard(){clearTimeout(hoverTimer);popover?.remove();popover=null;}
    // Reuse the authenticated sticker deck, or the host's existing Reader.
    function showTurns(shown=[]){
      if(!phone)return;
      const deck=window.OrreryStickers?.tasks?.();
      turnSlot.replaceChildren();
      if(deck&&!deck.count)return;
      const waiting=new Map();
      if(!deck||deck.name)for(const {a} of currentRows())if(a.waiting>0)waiting.set(keyOf(a),a);
      for(const a of deck?[waiting.get(keyOf(deck))]:waiting.values()){
        const who=deck?.name||a?.name;
        const sender=who;
        const total=deck?deck.count:a.waiting;
        const card=node('div','wt-turn'),copy=node('div','wt-task');
        if(who)card.append(face({...a,name:who,machine:deck?.machine||a?.machine},!a));
        copy.append(node('small','','● Your turn'+(deck?.stale?' · Stale':'')),
          node('strong','',deck?.question?deck.question:sender||'Open stickers'),
          node('span','',[deck?.question&&sender,total+' request'+(total===1?'':'s')].filter(Boolean).join(' · ')));
        if(deck&&total>1){
          const list=button('wt-requests',copy.lastChild.textContent+' ›',deck.list);
          copy.lastChild.replaceWith(list);
        }
        card.append(copy);
        if(deck)card.append(button('',deck.stale?'Open ›':'Reply ›',deck.open));
        else if(liveTarget(a)){
          const go=button('','Open ›',()=>openAgent(a,go));
          card.append(go);
        }else{
          const target=[...list.querySelectorAll('.wt-current')].find(el=>el.turn===keyOf(a));
          const job=shown.find(n=>n.boxes.some(t=>(!t.remote&&!a.remote&&t.id===a.checkout)||t.agents.some(p=>keyOf({...p,machine:p.remote?p.machine:''})===keyOf(a))));
          if(job)card.append(button('','Open ›',()=>job.row.querySelector('.wd-select').click()));
          else if(target)card.append(button('','Open ›',()=>target.querySelector('.wt-pick').click()));
        }
        turnSlot.append(card);
      }
    }
    if(phone)window.addEventListener('orrery-sticker-count',()=>{
      if(!session||fictional||!headerSlot.firstChild)return;
      const top=pane.scrollTop, height=turnSlot.offsetHeight;
      showTurns();
      if(top>0)pane.scrollTop=top+turnSlot.offsetHeight-height;
    },{signal:life.signal});
    function graphView(query,sources,lastKey){
      if(phone&&rosterMatch)mobileTargets=new Map(currentRows().filter(({a})=>!a.remote).map(({a})=>[a.name,a]));
      const restoreToggle=document.activeElement===searchToggle;
      const drawer=history.querySelector('.wd-drawer');
      const keep=drawer&&(drawer.classList.contains('wd-out')?!picked:drawer.drawerKey===picked)?drawer:null;
      const scroll=keep?.scrollTop;
      const priorFaces=new Map([...history.querySelectorAll('.wd-others')].map(el=>[el.closest('.wd-row').anchorKey,el]));
      if(!keep)drawerJob?.abort();
      hideGraphCard();
      clearAll(keep);
      const groups=graphGroups(sources);
      if(!groups.some(g=>g.key===graphFilter))graphFilter='';
      const {select:selector,wrap:filterWrap}=makeFilter();
      groups.forEach((g,i)=>selector.append(new Option(g.repo.name,String(i))));
      selector.value=String(groups.findIndex(g=>g.key===graphFilter)).replace('-1','');
      fitFilter(selector);
      const switchRepo=g=>{graphFilter=g?.key||'';graphLimit=100;picked='';render();};
      selector.onchange=()=>switchRepo(groups[selector.value]);
      const head=node('div',graphFilter?'wh-header wh-selected':'wh-header');
      head.append(node('h3','','Timeline'),node('span','wh-sep','·'),filterWrap);
      const states=Object.entries(peers?.status||{}).map(([name,s])=>name+' '+(s==='unsupported'?'needs update':s));
      if(localStale)states.push((data?.machine||'Local')+' unavailable');
      if(remoteStale&&!Object.values(peers?.status||{}).includes('unavailable'))states.push('Peers unavailable');
      for(const s of sources){
        const g=graphs.get(s.key);
        if(g?.failed&&!g.permanent)states.push((s.machine||data?.machine||'Local')+' unavailable');
      }
      for(const r of peers?.repos||[])for(const m of r.machines||[])
        if(!r.graphs?.[m])states.push(m+' needs update');
      if(loading||sources.some(s=>!graphs.has(s.key)||graphs.get(s.key).busy))states.push('Syncing…');
      const box=node('div','wd-body');
      const showMachine=new Set(sources.map(s=>s.machine)).size>1;
      history.classList.toggle('wd-single',!showMachine);
      history.insertBefore(box,keep);
      for(const g of groups)g.jobs=graphJobs(g,query);
      const selected=graphFilter?groups.filter(g=>g.key===graphFilter):groups.filter(g=>g.jobs.length).slice(0,2);
      const single=selected.length===1;
      const order=graphOrder(selected.flatMap(g=>g.jobs));
      const loose=order.filter(n=>n.rank===3);
      if(loose.length)graphLimit=Math.max(graphLimit,loose[loose.length-1].index+1,loose.length+100);
      if(lastKey)graphLimit=Math.max(graphLimit,order.findIndex(n=>n.key===lastKey)+1);
      const selectedRow=order.find(n=>n.key===picked);
      if(selectedRow)graphLimit=Math.max(graphLimit,selectedRow.index+1);
      selected.forEach((g,i)=>{
        g.gold=i===1;
        graphLanes(g,order,single);
        const pill=node('span',(g.gold?'gold':'silver')+' wh-pill');
        pill.append(node('span','wh-pill-dot','●'));
        if(!graphFilter||!small)pill.append(' '+g.repo.name);
        head.append(pill);
      });
      const actions=node('span','wh-actions');
      actions.append(node('small','',[...new Set(states)].join(' · ')),searchToggle);
      head.append(actions);
      searchToggle.setAttribute('aria-expanded',String(searching));
      headerSlot.replaceChildren(head);
      if(restoreToggle)searchToggle.focus();
      const overflow=new Map(),shown=[],daily=new Map();
      const page=order.slice(0,graphLimit);
      for(const n of page){
        n.day=localDay(new Date(n.at*1000));
        if(!daily.has(n.day))daily.set(n.day,[]);
        if(!query&&(n.rank===3||n.crowded)){
          overflow.set(n.day,(overflow.get(n.day)||0)+1);
          if(!expanded.has('more:'+n.day)){n.hidden=true;continue;}
        }
        daily.get(n.day).push(n);
      }
      const visibleRows=[...daily].flatMap(([day,rows])=>expanded.has('fold:'+day)?[]:rows);
      visibleLinks(visibleRows);
      const subjects=new Map();
      for(const n of visibleRows)if(!n.dirty&&n.label===n.title){
        const key=n.group.key+':'+n.title, prior=subjects.get(key);
        if(prior&&prior.oid!==n.oid)prior.showSha=n.showSha=true;
        subjects.set(key,n);
      }
      const extra=node('div','wd-extra');
      if(phone||(query&&inventory)){
        const people=new Set(),ids=new Set();
        for(const nodes of daily.values())for(const n of nodes)for(const t of n.boxes){
          if(!t.remote)ids.add(t.id);
          if(phone)for(const a of t.agents)people.add(keyOf({...a,machine:t.remote?t.machine:''}));
        }
        const scope=graphFilter?{local:new Set(),peer:new Set()}:null;
        if(scope)for(const s of selected[0].sources)(s.remote?scope.peer:scope.local).add(s.repo.id);
        (phone?activities:inventoryRows)(query,{target:extra,people,ids,scope});
        if(extra.childElementCount)box.before(extra);
      }
      const byDay=new Map();
      for(const g of groups)if(!selected.includes(g)&&!graphFilter&&g.jobs.length){
        const day=localDay(new Date(Math.max(...g.jobs.map(n=>n.at))*1000));
        if(!byDay.has(day))byDay.set(day,[]);
        byDay.get(day).push(g);
      }
      const dateRow=day=>{
        const bar=node('div','wd-date'),key='fold:'+day,folded=expanded.has(key);
        const fold=button('wd-fold',formatDay(day)+(folded?' ›':' ⌄'),()=>{
          if(folded)expanded.delete(key);else expanded.add(key);
          render();
        });
        fold.setAttribute('aria-expanded',String(!folded));bar.append(fold);
        if(overflow.has(day)){
          const moreKey='more:'+day,reveal=expanded.has(moreKey);
          const more=button('wt-more wd-unassigned',reveal?'Show fewer branches':overflow.get(day)+' more branches',()=>{
            expanded.delete(key);
            if(reveal)expanded.delete(moreKey);else expanded.add(moreKey);
            render();
          });
          more.setAttribute('aria-expanded',String(reveal));
          bar.append(more);
        }
        for(const g of byDay.get(day)||[])bar.append(button('wt-more',g.repo.name+' · '+g.jobs.length,()=>switchRepo(g)));
        byDay.delete(day);
        overflow.delete(day);box.append(bar);
      };
      const paths=[];
      function trace(n){
        const family=new Set();
        for(let p=n;p&&!family.has(p);p=p.links[p.merge&&p===n?1:0]){
          family.add(p);
          if(p!==n&&(p.spine||p.children.length>1))break;
        }
        for(const p of shown){
          p.row.classList.toggle('wd-on',p===n);
          p.row.classList.toggle('wd-ancestor',family.has(p));
        }
        for(const [e,a,b] of paths)e.classList.toggle('wd-lit',family.has(a)&&(!b||family.has(b)));
      }
      function preview(n,ev){
        // Closing the drawer can expose a row under a stationary mouse.
        if(closePoint&&ev.type==='pointerenter'&&
           Math.hypot(ev.clientX-closePoint[0],ev.clientY-closePoint[1])<2)return;
        closePoint=null;
        hideGraphCard();trace(n);
        if(ev.pointerType==='touch'||ev.type==='focus'&&!ev.target.matches(':focus-visible'))return;
        const show=()=>{
          if(!n.row?.isConnected)return;
          const tip=popover=graphDetails(n,false);
          tip.classList.add('wd-hover');tip.setAttribute('role','tooltip');
          history.append(tip);
          const rect=n.row.getBoundingClientRect(),w=tip.offsetWidth,h=tip.offsetHeight;
          const left=ev.clientX??rect.left+rect.width/2,top=ev.clientY??rect.top;
          tip.style.left=Math.max(8,Math.min(innerWidth-w-8,left+14))+'px';
          tip.style.top=Math.max(8,Math.min(innerHeight-h-8,top+h+24>innerHeight?top-h-14:top+14))+'px';
        };
        if(ev.type==='pointerenter')hoverTimer=setTimeout(show,320);
        else show();
      }
      const reset=()=>{hideGraphCard();trace(shown.find(n=>n.key===picked));};
      const toggle=n=>{
        if(picked===n.key)return closeDrawer();
        if(n.rank===3||n.crowded)expanded.add('more:'+n.day);
        opening=picked=n.key;
        render();
      };
      function bind(el,n,focus=el){
        el.onpointerenter=e=>preview(n,e);el.onpointerleave=reset;
        focus.onfocus=e=>preview(n,e);focus.onblur=reset;
        el.onkeydown=e=>{if(e.key==='Escape')reset();};
      }
      let previousDay,previousRank;
      for(const n of page){
        if(previousDay!==n.day){dateRow(n.day);previousDay=n.day;}
        if(n.hidden||expanded.has('fold:'+n.day))continue;
        if(n.dirty&&previousRank!==n.rank){
          box.append(node('div','wd-date wd-group'+(n.rank<2?' wd-active':''),workStates[n.rank]));
          previousRank=n.rank;
        }
        shown.push(n);
        const row=n.row=node('div','wd-row'),open=n.key===picked;
        row.anchorKey=n.key;
        const select=button('wd-select','');
        select.setAttribute('aria-label',n.label);
        select.setAttribute('aria-expanded',String(open));
        row.onclick=()=>toggle(n);
        row.append(select);
        bind(row,n,select);
        const when=n.dirty?'':new Date(n.at*1000).toTimeString().slice(0,5);
        if(!small)row.append(node('span','wd-when',when));
        const faces=node('span','wd-faces'),copy=node('span','wd-copy'),meta=node('span','wd-meta');
        const all=displayPeople(n.people),seen=new Set();
        const people=all.sort((a,b)=>workRank(a)-workRank(b))
          .filter(a=>!seen.has(keyOf(a))&&seen.add(keyOf(a)));
        if(!people.length)faces.append(node('span','wd-unknown'));
        for(const a of people.slice(0,small?1:2))faces.append(readerFace(a,true));
        const label=node('span','wd-label',n.label);
        const translated=translation?.text(n,label,select);
        if(translated){
          label.textContent=translated;
          select.setAttribute('aria-label',translated);
        }
        if(phone&&/[a-z]/i.test(label.textContent)&&!/[^\x20-\x7e]/.test(label.textContent))label.classList.add('wd-latin');
        if(small&&when)meta.append(node('span','wd-when',when));
        if(n.showSha)meta.append(node('span','wd-sha',n.oid.slice(0,8)));
        const lead=small?1:2;
        if(people.length>1){
          const extra=people.slice(lead,rail||renderedWidth<340?3:small?5:4);
          const names=people.map(agentName).join(', ');
          const signature=JSON.stringify([names,extra.map(a=>[a.name,a.state,a.harness_kind,a.provider,a.model,a.locality])]);
          let group=priorFaces.get(n.key);
          if(group?.signature!==signature){
            group=extra.length?node('span','wd-who wd-others'):node('span','wd-who',people[0].name);
            group.signature=signature;
            group.setAttribute('role','img');
            group.setAttribute('aria-label',names);
            for(const a of extra)group.append(face(a,true));
            const rest=people.length-lead-extra.length;
            if(rest)group.append(node('span','','+'+rest));
          }
          row.title=names;
          meta.append(group);
        }else if(people.length)meta.append(node('span','wd-who',people[0].name));
        if(!small&&nonExp(n.branch)&&n.branch!==n.label)
          meta.append(node('span','wd-ref',n.branch));
        if(n.moreCheckouts&&!n.dirty)meta.append(node('span','wd-more-checkouts','+'+n.moreCheckouts));
        if(!n.dirty&&['ask','question'].includes(people[0]?.state)&&!small)meta.append(activity(people[0]));
        const placeKind=n.dirty?'local':n.place||'unknown';
        const branchName=n.group.defaultBranch||n.group.sources.map(s=>graphs.get(s.key)?.base).find(b=>b&&b!=='HEAD')||'master';
        const defaultLabel=branchName.slice(0,1).toUpperCase()+branchName.slice(1);
        const placeLabel=placeKind==='local'?'Local':placeKind==='pushed'?'Pushed':placeKind==='default'?defaultLabel:'Unknown';
        const checkedTime=n.placeCheckedAt||n.group.placeCheckedAt||0;
        const checkedText=checkedTime?' · Checked '+new Date(checkedTime*1000).toTimeString().slice(0,5):'';
        const hostWord=n.group.placeHost==='remote'?'remote':'GitHub';
        const placeTip=(placeKind==='local'?(n.placeMachine&&n.placeMachine!=='Local'?'Only on '+n.placeMachine:'Only on this PC'):
          placeKind==='pushed'?'On '+hostWord+' branch':
          placeKind==='default'?'In '+hostWord+' '+branchName:
          (hostWord==='remote'?'Remote':'GitHub')+' state unavailable')+checkedText;
        const st=node('span','wd-status wd-place wd-place-'+placeKind+(n.dirty?' wd-dirty':''));
        const workWord=n.boxes.some(t=>t.agents.some(a=>['ask','question'].includes(a.state)))?'Needs you':
          n.boxes.some(t=>t.agents.some(a=>a.state==='work'))?'Working':'';
        if(workWord)st.append(node('em','wd-place-extra',workWord));
        if(n.pr&&!n.dirty)st.append(node('em','wd-place-extra',n.state==='OPEN'?'#'+n.pr+' open':'#'+n.pr));
        if(placeKind!=='pending'){
          st.title=placeTip;
          st.setAttribute('aria-label',[n.pr?(n.state==='OPEN'?'#'+n.pr+' open':'#'+n.pr):'',placeTip].filter(Boolean).join(' · '));
          const icon=svg(st,'svg',{width:14,height:14,viewBox:'0 0 20 20','aria-hidden':'true',class:'wd-place-icon'});
          if(placeKind==='local'){svg(icon,'rect',{x:3,y:4,width:14,height:9,rx:1.5});svg(icon,'path',{d:'M7.5 16.5h5M10 13v3.5'});}
          else if(placeKind==='pushed'){svg(icon,'path',{d:'M6 15.5a3.6 3.6 0 0 1-.3-7.1 4.6 4.6 0 0 1 8.8.9 3.1 3.1 0 0 1 .2 6.2'});svg(icon,'path',{d:'M10 16.5V10M7.6 12.2 10 9.8l2.4 2.4'});}
          else if(placeKind==='default'){svg(icon,'path',{d:'m4.5 10.5 3.8 3.8L15.8 6'});}
          else{svg(icon,'circle',{cx:10,cy:10,r:6,'stroke-dasharray':'2.5 2.5'});}
          st.append(node('span','wd-place-text',placeLabel));
        }
        if(small)meta.append(st);
        copy.append(label,meta);
        row.append(node('span','wd-slot'),faces,copy);
        if(!small){
          row.append(st);
          if(showMachine)row.append(node('span','wd-machine',[...n.machines].join(', ')));
        }
        box.append(row);
        if(open){
          const card=graphDetails(n,true,keep);
          if(!keep)history.append(card);
          if(small)box.style.paddingBottom='54dvh';
        }
      }
      for(const d of new Set([...byDay.keys(),...overflow.keys()]))dateRow(d);
      opening=null;
      if(keep&&picked&&!shown.some(n=>n.key===picked)&&!sources.some(s=>graphs.get(s.key)?.busy)){
        drawerJob?.abort();keep.remove();
      }
      showTurns(shown);
      const plot=svg(box,'svg',{class:'wd-plot',height:box.offsetHeight,width:small?64:172,fill:'none'});
      for(const n of shown)n.y=n.row.offsetTop+n.row.offsetHeight/2;
      function line(n,b,d){
        const ink=n.group.gold?'gold':'silver';
        if(!n.dirty)svg(plot,'path',{d,class:'wd-cut'});
        const el=svg(plot,'path',{d,class:'wd-edge '+ink,'stroke-dasharray':n.dirty?'3 3':'none'});
        paths.push([el,n,b]);
        const hit=svg(plot,'path',{d,class:'wd-hit'});
        bind(hit,n);hit.onclick=()=>toggle(n);
      }
      for(const n of shown){
        const {x,y}=n;
        const connected=new Set();
        for(const [slot,p] of n.links.entries()){
          if(!p)continue;
          const i=n.parentSlots.indexOf(slot);
          const b=n.arcs[i]?.x;
          if(connected.has(p)&&b===undefined)continue;
          connected.add(p);
          const u=p.x,h=p.y;
          if(b!==undefined){
            line(n,p,`M${u} ${h} C${u} ${h-12} ${b} ${h-8} ${b} ${h-20} V${y+20} C${b} ${y+8} ${x} ${y+12} ${x} ${y}`);
          }else if(x===u)line(n,p,'M'+x+' '+y+' V'+h);
          else if(!slot)line(n,p,'M'+u+' '+h+' C'+u+' '+(h-12)+' '+x+' '+(h-8)+' '+x+' '+(h-20)+' V'+y);
          else line(n,p,'M'+x+' '+y+' C'+x+' '+(y+12)+' '+u+' '+(y+8)+' '+u+' '+(y+20)+' V'+h);
        }
      }
      for(const n of shown){
        const {x,y}=n;
        const dot=svg(plot,'g',{class:'wd-point '+(n.dirty?'wd-dirty':n.group.gold?'gold':'silver')});
        if(n.dirty)svg(dot,'circle',{cx:x,cy:y,r:5.5});
        else{
          if(n.merge||n.tip)svg(dot,'circle',{cx:x,cy:y,r:n.merge?5:4});
          if(n.merge||!n.tip)svg(dot,'circle',{cx:x,cy:y,r:n.merge?2.3:3,style:'fill:currentColor;stroke:none'});
        }
        bind(dot,n);dot.onclick=()=>toggle(n);paths.push([dot,n,null]);
      }
      reset();
      if(!order.length&&!extra.childElementCount&&!sources.some(s=>!graphs.has(s.key)||graphs.get(s.key).busy))
        history.append(node('div','wt-proof',query?'No matching changes':'No changes to show'));
      if(order.length>page.length)history.append(button('wt-more','Show more',()=>{graphLimit+=100;render();}));
      const earlier=[];
      for(const s of sources){
        const entry=graphs.get(s.key);
        if(!entry||entry.busy||entry.token!==s.token||graphFilter&&s.group!==graphFilter)continue;
        if(entry.failed)history.append(button('wt-more','Retry · '+s.repo.name,()=>graphPage(s,s.token,session.signal)));
        else if(entry.cursors.size)earlier.push(()=>{entry.extended=true;
          return graphPage(s,entry.cursors.values().next().value,session.signal,true);});
      }
      if(keep?.isConnected)keep.scrollTop=scroll;
      if(earlier.length)history.append(button('wt-more','Load earlier',async e=>{
        e.currentTarget.disabled=true;
        const signal=session.signal;
        for(const next of earlier)if(!signal.aborted)await next();
      }));
      return shown;
    }
    let renderedWidth,pressed,pendingRender;
    function render(pulse){
      if(!session||disposed||edit)return;
      if(pressed){pendingRender=true;return;}
      translation?.reset();
      pendingRender=false;
      const old=pane.scrollTop;
      const anchor=old>0&&[...history.querySelectorAll(".wh-row")].find(r=>r.getBoundingClientRect().bottom>=pane.getBoundingClientRect().top);
      const y=anchor&&anchor.getBoundingClientRect().top;
      renderedWidth=list.clientWidth;
      small=renderedWidth<730;
      pane.classList.toggle('wt-small',small);
      const query=search.value.trim().toLowerCase();
      const sources=graphSources();
      list.classList.toggle('wd-enabled',!!sources.length);
      if(sources.length){
        translation?.open(session);
        const rows=old>0?[...history.querySelectorAll('.wd-row')]:[];
        const middle=old>0&&pane.getBoundingClientRect().top+pane.clientHeight/2;
        const row=(phone&&picked&&rows.find(r=>r.anchorKey===picked))||
          rows.find(r=>r.getBoundingClientRect().bottom>=middle);
        const top=row?.getBoundingClientRect().top;
        const shown=graphView(query,sources,rows.at(-1)?.anchorKey);
        if(railTop!==null&&pane.clientHeight&&shown.length){
          pane.scrollTop=railTop;
          railTop=null;
        }else if(row){
          const match=shown.find(n=>n.key===row.anchorKey)?.row;
          if(match)pane.scrollTop+=match.getBoundingClientRect().top-top;
        }
        return;
      }
      if(phone)activities(query);
      else {active.replaceChildren();inventoryRows(query);}
      timeline(query,pulse);
      const restore=anchor&&[...history.querySelectorAll('.wh-row')].find(r=>r.anchorKey===anchor.anchorKey);
      pane.scrollTop=restore?old+restore.getBoundingClientRect().top-y:old;
    }
    const sizes=new ResizeObserver(()=>{
      // Both roster changes and Reader feedback can change the list height.
      // Rebuilding the open drawer for that change erases its own response.
      if(list.clientWidth===renderedWidth&&railTop===null)return;
      redraw();
    });
    sizes.observe(list);
    async function update(remote,signal,force,retried=false){
      const endpoint=remote?'/peers':'', previous=remote?peers:data;
      try{
        if(!force&&previous?.unsupported)return;
        const staleSide=remote?remoteStale:localStale;
        if(!force&&!staleSide&&previous?.revision){
          const version=await read(endpoint+'/revision',signal);
          if(signal.aborted||version.revision===previous.revision)return false;
        }
        const next=await read(endpoint,signal);
        if(signal.aborted||edit)return;
        if(next.v!==2){
          if(remote)peers={unsupported:true,repos:[],activities:[],status:{Peers:'unsupported'}};
          else {data={unsupported:true,repos:[]};message.textContent='Worktrees needs update';}
          for(const c of channels.values())if(c.remote===remote)channels.delete(c.id);
          redraw();return;
        }
        if(!next.revision&&!fictional)next.unsupported=true;
        if(remote&&!fictional&&Object.values(next.status||{}).includes('unavailable')){
          if(!retried){
            await new Promise(resolve=>setTimeout(resolve,2000));
            if(!signal.aborted&&!edit)return update(remote,signal,true,true);
            return false;
          }
          remoteStale=true;
        }
        validUntil=Date.now()+300000;
        if(remote){
          if(phone)for(const t of next.activities||[])bindPeer(t,t.machine);
          const down=new Set(Object.entries(next.status||{}).filter(([,s])=>s==='unavailable').map(([m])=>m));
          if(down.size&&peers?.repos?.length){
            const repos=new Map((next.repos||[]).map(r=>[r.id,r]));
            for(const old of peers.repos){
              const kept=Object.entries(old.graphs||{}).filter(([m])=>down.has(m));
              const keptMachines=(old.machines||[]).filter(m=>down.has(m));
              if(!kept.length&&!keptMachines.length)continue;
              if(!repos.has(old.id))repos.set(old.id,{...old,graphs:Object.fromEntries(kept),machines:keptMachines});
              else{
                const cur=repos.get(old.id);
                const graphs={...cur.graphs};
                for(const [m,t] of kept)if(!graphs[m])graphs[m]=t;
                cur.graphs=graphs;
                cur.machines=[...new Set([...(cur.machines||[]),...keptMachines])];
              }
            }
            const activities=[...(next.activities||[]),...(peers.activities||[]).filter(a=>down.has(a.machine))];
            peers={...next,repos:[...repos.values()],activities};
          }else peers=next;
          if(!down.size)remoteStale=false;
        }
        else {data=next;localStale=false;message.textContent=next.unsupported?'Worktrees needs update':'';}
        const available=next.repos.filter(r=>r.history_available&&!r.dag&&!r.graphs);
        for(const c of channels.values())if(c.remote===remote&&!available.some(r=>r.id===c.repo.id))
          channels.delete(c.id);
        for(const r of available)source(r,remote,signal);
        redraw();
        return remote&&remoteStale;
      }catch(error){
        if(signal.aborted)return false;
        const transient=transientError(error);
        if(!retried&&!fictional&&transient){
          await new Promise(resolve=>setTimeout(resolve,2000));
          if(!signal.aborted&&!edit)return update(remote,signal,true,true);
          return false;
        }
        if(transient&&!fictional){
          if(remote)remoteStale=true;
          else {
            localStale=true;
            if(!data)message.textContent='Worktrees unavailable';
          }
          redraw();
          return true;
        }
        if(remote){peers={repos:[],activities:[],status:{Peers:'unavailable'}};remoteStale=false;}
        else {data=null;localStale=false;message.textContent='Worktrees unavailable';}
        for(const c of channels.values())if(c.remote===remote)channels.delete(c.id);
        redraw();
        return false;
      }
    }
    async function refresh(signal,force=false){
      if(signal.aborted)return;
      clearTimeout(timer);
      let hadTransient=false;
      if(!edit){
        retry=false;
        const now=fictional?today:localDay(new Date());
        if(now!==today){stop();forget();sync();return;}
        const refreshSide=async remote=>{
          const failed=await update(remote,signal,force);
          if(!signal.aborted&&!edit)await refreshGraphs(signal,remote);
          return !!failed;
        };
        const [localFail,remoteFail]=await Promise.all([refreshSide(false),!fictional&&refreshSide(true)]);
        hadTransient=!!(localFail||remoteFail||[...graphs.values()].some(g=>g.failed&&!g.permanent));
      }
      if(!signal.aborted&&!fictional){
        const hasPending=data?.partial===true||peers?.partial===true||[...graphs.values()].some(g=>g.placePending&&!g.failed);
        if(!hasPending)pendingStep=0;
        const waitPending=hasPending&&pendingStep<4;
        if(hadTransient||waitPending){
          const step=hadTransient?retryStep++:pendingStep++;
          const base=[2000,4000,8000,16000,30000][Math.min(step,4)];
          timer=setTimeout(()=>refresh(signal),Math.round(base*(0.8+Math.random()*0.4)));
        }else{
          retryStep=0;
          timer=setTimeout(()=>refresh(signal),30000);
        }
      }
    }
    function openSearch(){
      if(edit)return;
      searching=true;
      find.hidden=false;
      searchToggle.setAttribute('aria-expanded','true');
      search.disabled=false;
      search.focus();
    }
    function closeSearch(){
      if(edit)return;
      searching=false;
      search.value='';
      find.hidden=true;
      searchToggle.setAttribute('aria-expanded','false');
      findRows();
      searchToggle.focus();
    }
    function cancelSearch(e){
      if(picker&&(!e||e.key==='Escape')){
        e?.preventDefault();e?.stopImmediatePropagation();picker.back();return true;
      }
      if(!searching||edit)return false;
      if(e&&(e.isComposing||e.keyCode===229||(e.key!=='Escape'&&e.keyCode!==27)))return false;
      e?.preventDefault();e?.stopImmediatePropagation();
      closeSearch();
      return true;
    }
    function findRows(){
      clearTimeout(debounce);
      graphLimit=100;
      if(search.value.trim()&&!searching){
        searching=true;find.hidden=false;searchToggle.setAttribute('aria-expanded','true');
      }
      if(!search.value.trim()){
        inventoryJob?.abort();inventoryJob=null;inventory=null;
      }else if(!inventoryJob&&!composing){
        debounce=setTimeout(async()=>{
          const {signal}=inventoryJob=new AbortController();
          try{
            const result=await read('/inventory',signal);
            if(!signal.aborted){inventory=result;redraw();}
          }catch{if(!signal.aborted)message.textContent='Inventory unavailable';}
        },300);
      }
      render();
    }
    function forget(){
      validUntil=0;data=peers=loaded=null;selected=null;
      localStale=remoteStale=false;retryStep=pendingStep=0;
      railTop=null;graphFilter='';graphLimit=100;
      graphs.clear();expanded.clear();
      message.textContent='';
      clearAll();
    }
    function stop(paused=false){
      translation?.reset();
      pressed=pendingRender=false;
      if(picker){picker.close();picker.remove();picker=null;}
      drawerJob?.abort();hideGraphCard();
      if(!phone||!paused)picked='';
      if(paused){
        if(session&&railTop===null)railTop=pane.scrollTop;
      }else{railTop=null;graphLimit=100;graphFilter='';}
      clearTimeout(timer);clearTimeout(debounce);cancelAnimationFrame(frame);frame=0;
      more.disconnect();session?.abort();session=null;loading=0;
      // Never retain in-flight objects: even their finally blocks can run late.
      for(const [key,g] of graphs){
        if(!g.points)graphs.delete(key);
        else graphs.set(key,{...g,busy:false,extended:false});
      }
      running=null;
      for(const job of remoteQueue.splice(0))job.resolve(null);
      inventoryJob?.abort();inventoryJob=null;inventory=null;
      detail?.abort();channels.clear();
    }
    function sync(){
      if(disposed)return;
      fictional=isFictional();
      if(pane.hidden||host.hidden||document.hidden||away||!visible()){
        const paused=(rail||phone)&&!pane.hidden&&!host.hidden&&!visible();
        stop(paused);
        if(!pane.hidden&&(document.hidden||away||paused)&&edit)return;
        loaded=edit=selected=null;
        if(Date.now()>=validUntil)forget();
        search.disabled=false;
        searchToggle.disabled=false;
        clearAll();
      }else if(!session){
        const day=fictional?'2026-12-30':localDay(new Date());
        if(!edit&&(today!==day||Date.now()>=validUntil))forget();
        today=day;
        graphPool={active:0,queue:[]};
        session=new AbortController();
        if(!edit&&(data||peers))render();
        if(edit)edit.check?.(session.signal);
        refresh(session.signal,true);
        if(search.value)findRows();
      }
    }
    function switchTo(on){
      orbit.setAttribute('aria-pressed',String(!on));
      trees.setAttribute('aria-pressed',String(on));
      if(pane.hidden===on){pane.hidden=!on;host.classList.toggle('wt-active',on);change(on);sync();}
    }
    function dispose(){
      translation?.dispose();
      disposed=true;stop();forget();life.abort();sizes.disconnect();pane.remove();toggle.remove();
    }
    const opts={signal:life.signal};
    // Replacing a row between pointerdown and click would lose the tap.
    pane.addEventListener('pointerdown',e=>{
      if(e.isPrimary&&e.target.closest('.wd-body'))pressed=true;
    },opts);
    function releasePress(){
      pressed=false;
      if(pendingRender)redraw();
    }
    for(const type of ['pointerup','pointercancel','blur'])window.addEventListener(type,releasePress,opts);
    pane.addEventListener('scroll',hideGraphCard,opts);
    switchTo(false);
    search.oninput=findRows;
    search.addEventListener('keydown',cancelSearch);
    clearSearch.addEventListener('keydown',cancelSearch);
    search.oncompositionstart=()=>{composing=true;clearTimeout(debounce);};
    search.oncompositionend=()=>{composing=false;findRows();};
    document.addEventListener('visibilitychange',sync,opts);
    window.addEventListener('pagehide',()=>{away=true;sync();},opts);
    window.addEventListener('pageshow',()=>{away=false;sync();},opts);
    return {sync,cancelEdit,cancelSearch,switchTo,dispose,render,orbit:()=>switchTo(false),get editing(){return !!edit;},get open(){return !pane.hidden;},
      roster(agents,version){
        // Cockpit repeats snapshots even when neither the launch nor the displayed fields changed.
        if(roster&&version===generation&&agents.length===roster.size&&agents.every(a=>{
          const old=roster.get(keyOf(a));
          return old&&old.state===a.state&&old.role===a.role;
        }))return;
        generation=version;
        roster=new Map(agents.map(a=>[keyOf(a),a]));
        render();
      }};
  }
  return {mount};
})();

// The standalone document never boots Orbit.
if(document.body.classList.contains('wt-page')) (async()=>{
  const params=new URLSearchParams(location.search);
  const embedded=parent!==window&&params.get('embed')==='1';
  const rail=embedded&&params.get('rail')==='1';
  if(rail)document.documentElement.classList.add('wt-rail');
  const demo=!!window.AGENTSTACK_DEMO_FORCE||params.get('demo')==='1';
  const controller=new AbortController(), {signal}=controller;
  const send=(type,fields)=>parent.postMessage({type,...fields},location.origin);
  const os=matchMedia('(prefers-color-scheme: light)');
  let frame, covered=false, custom={}, linked=false, root;
  try{if(embedded)root=parent.document.documentElement;}catch{return;}
  function theme(){
    let pref=root?(root.dataset.colorTheme||'dark'):null;
    try{pref ||= localStorage.getItem('agentdash.colorTheme');}catch{}
    document.documentElement.dataset.colorTheme=['light','dark'].includes(pref)?pref:os.matches?'light':'dark';
  }
  const observer=new MutationObserver(theme);
  if(root)observer.observe(root,{attributes:true,attributeFilter:['data-color-theme']});
  os.addEventListener('change',theme,{signal});
  theme();
  window.disposeWorktrees=()=>{controller.abort();observer.disconnect();frame?.dispose();};
  if(demo&&!window.OrreryDemoWorktrees){
    for(const name of ['story_bugreport','story_research','demo_api']){
      if(signal.aborted)return;
      await new Promise(resolve=>{
        const tag=document.createElement('script');
        tag.src='demo/'+name+'.js';tag.onload=tag.onerror=resolve;document.head.append(tag);
      });
    }
  }
  if(signal.aborted)return;
  function orbit(){
    if(embedded&&!demo)send('orrery-worktrees-orbit');
    if(!embedded||!linked)location.replace('./?view=net'+(embedded?'&embed=1':'')+(demo?'&demo=1':''));
  }
  frame=OrreryWorktrees.mount({rail,host:document.querySelector('#net'),toolbar:document.querySelector('.nettool'),
    visible:()=>!covered,change:on=>{if(!on)orbit();},
    avatarKey:name=>custom[name.toLowerCase()]||OrreryNetworkNode.scientistOf(name),
    jump:embedded&&!demo?(name,_,machine,generation)=>send('orrery-jump',{name,machine,generation}):null});
  if(rail){
    window.worktreesEditing=()=>!!frame.editing;
    // postMessage can arrive after hiding the iframe has reset its scroll position.
    window.pauseWorktrees=()=>{covered=true;frame.sync();};
  }
  if(!demo)fetch('/api/custom-portraits',{signal,cache:'no-store'}).then(r=>r.ok?r.json():{}).then(d=>{
    if(!signal.aborted&&d){custom=d;frame.render();}
  }).catch(()=>{});
  window.addEventListener('keydown',e=>{
    if(covered||e.isComposing||e.keyCode===229||(e.key!=='Escape'&&e.keyCode!==27))return;
    if(frame.cancelEdit(e)||frame.cancelSearch(e)||!embedded)return;
    e.preventDefault();e.stopImmediatePropagation();send('orrery-network-close');
  },{capture:true,signal});
  if(embedded){
    window.addEventListener('message',e=>{
      if(e.source!==parent||e.origin!==location.origin)return;
      const d=e.data;
      if(d?.type==='orrery-worktrees-roster'&&!demo&&Number.isSafeInteger(d.generation)&&Array.isArray(d.agents)){
        linked=true;
        frame.roster(d.agents.filter(a=>a&&['machine','name','state','role'].every(k=>typeof a[k]==='string')),d.generation);
      }
      if(d?.type==='net-pause'||d?.type==='net-resume'){
        covered=d.type==='net-pause';
        if(!covered&&d.view==='net')return orbit();
        frame.sync();
      }
    },{signal});
    send('orrery-worktrees-ready',{version:2});
  }
  frame.switchTo(true);
})();
