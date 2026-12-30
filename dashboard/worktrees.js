// Shared by the dashboard graph and the authenticated phone reader.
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
  function mount({host, toolbar, phone = false, visible = () => true, change, jump, portrait, avatarKey}) {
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
    const find = node('label','wt-find');
    find.append(search);
    message.setAttribute('role', 'status');
    pane.append(find, message, list);
    host.append(pane);
    let session, detail, timer, selected, data, masked, away = false;
    const fictional = !phone && (window.AGENTSTACK_DEMO_FORCE ||
      new URLSearchParams(location.search).get('demo') === '1');
    const plain = text => text, withheld = () => '…';
    let parentRoot;
    try { parentRoot = parent.document.documentElement; } catch {}
    function masker() {
      if (fictional) return plain;
      if (!parentRoot) return withheld;
      const demo = parent.OrreryDemo;
      const {demo:mode, demoSync} = parentRoot.dataset;
      if ([mode,demoSync].some(value => ['pending','failed'].includes(value))) return withheld;
      if (['off','false','0'].includes(mode)) return plain;
      return mode === 'on' || demo?.on ? demo?.mask || withheld : plain;
    }
    function mask() {
      const next = masker();
      if (masked === next) return;
      masked = next;
      pane.classList.toggle('wt-masked', masked !== plain);
      if (historyView) historyView.resetMask();
      edit = null;
      search.disabled = false;
      search.value = '';
      render();
    }
    const observer = new MutationObserver(mask);
    for (const root of new Set([document.documentElement, parentRoot])) {
      if (root) observer.observe(root, {attributes:true, attributeFilter:['data-demo','data-demo-sync']});
    }
    const agentName = a => masked(a.name)+(a.machine?' · '+masked(a.machine):'');
    function face(a, historical=false) {
      const wrap = portrait ? portrait({...a,displayName:agentName(a)}, historical || !!a.machine) : node('span','');
      wrap.classList.add('wt-face',stateClass(a));
      wrap.setAttribute('aria-hidden','true');
      if (!portrait) {
        const {portURL, portraitFallback, providerMark} = window.OrreryNetworkNode;
        const key = a.machine ? window.OrreryNetworkNode.scientistOf(a.name) : avatarKey(a.name);
        if (key) {
          const img = node('img','');
          img.alt = '';
          img.onerror = () => portraitFallback(img);
          img.src = portURL(key,true);
          wrap.append(img);
        }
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
    const branch = t => masked(t.branch && !t.branch.startsWith('exp/') ? t.branch : '');
    async function read(suffix, signal) {
      if (fictional) {
        const fixture = window.OrreryDemoWorktrees;
        if (suffix.startsWith('/history?')) return fixture.history(new URLSearchParams(suffix.split('?')[1]));
        return suffix ? fixture.detail(new URLSearchParams(suffix.split('?')[1])) : fixture.list();
      }
      const res = await fetch(url + suffix, {signal, cache:'no-store', headers:{'X-Orrery-Worktrees':'1'}});
      if (!res.ok) throw Object.assign(Error(),{status:res.status});
      return res.json();
    }
    function matches(d, a) {
      return a.revision && d.agents?.some(x => x.name === a.name && x.revision === a.revision);
    }
    async function openAgent(t, a, control) {
      if (edit) return;
      const {signal} = session;
      try {
        const fresh = await read('/detail?id=' + t.id, signal);
        if (signal.aborted || edit || !control.isConnected) return;
        if (!fictional && matches(fresh, a)) {
          jump(a.name, control);
          return;
        }
      } catch {
        if (signal.aborted) return;
      }
      message.textContent = 'Agent unavailable';
    }
    let small, edit, epoch = 0, loaded, moving;
    const titleOf = t => t.title || (t.branch && !t.branch.startsWith('exp/') ? t.branch : 'Untitled');
    const opened = new Set();
    const segmenter = Intl.Segmenter && new Intl.Segmenter();
    function label(t) {
      const full = masked(titleOf(t));
      const hideIndex = t.branch && masked(t.branch) !== t.branch;
      const text = t.source === 'manual' || hideIndex || full !== t.title ? full : masked(t.short || full);
      const chars = segmenter ? Array.from(segmenter.segment(text), c => c.segment) : Array.from(text);
      const limit = /^[\x00-\x7f]+$/.test(text) ? 20 : 8;
      return chars.length > limit ? chars.slice(0,limit-1).join('') + '…' : text;
    }
    let historyView;
    function historyLink(repo) {
      const link = button('wt-history-link','History ↗',() => {
        if (edit || historyView) return;
        ++epoch;
        clearTimeout(timer);
        detail?.abort();
        // Keep the in-flight peer catalog alive when entering History.
        loaded = null;
        const saved = {query:search.value, scroll:pane.scrollTop, repo:repo.id};
        historyView = historyPanel(repo.historySource ? {...repo,remote:true,id:repo.historySource} : repo, saved);
      });
      link.dataset.repo = repo.id;
      return link;
    }
    function historyPanel(repo, saved) {
      const {signal} = session;
      const box = node('section','wt-repo wt-history');
      const count = repo.trees.filter(t => t.agents.length).length;
      const header = node('div','wh-header');
      const heading = node('h3','');
      const back = button('wh-back',count ? count+' with agents ↑' : 'Back to Focus ↑',leave);
      const body = node('div','wh-body');
      const tail = node('div','wh-tail');
      const lines = svg(body,'svg',{'class':'wh-lines','aria-hidden':'true'});
      const events = [], items = new Map(), automatic = [], attempted = new Set();
      let next, busy, active, zone='', frame, enriching=false, stale=false;
      search.value = '';
      pane.classList.add('wh-open');
      search.placeholder = 'Search loaded history';
      search.setAttribute('aria-label', search.placeholder);
      message.textContent = '';
      header.append(heading,back);
      box.append(header,body,tail);
      list.replaceChildren(box);
      pane.scrollTop = 0;
      back.focus({preventScroll:true});

      function leave(reset=false) {
        if (signal.aborted) return;
        dispose();
        session = new AbortController();
        if (reset === true) {
          data = null;
          list.replaceChildren();
          refresh(session.signal);
          return;
        }
        render();
        pane.scrollTop = saved.scroll;
        [...list.querySelectorAll('.wt-history-link')].find(el => el.dataset.repo === saved.repo)?.focus({preventScroll:true});
        timer = setTimeout(() => refresh(session.signal),16000);
      }
      function dispose() {
        session.abort();
        cancelAnimationFrame(frame);
        sizes.disconnect();
        more.disconnect();
        incomplete.disconnect();
        pane.classList.remove('wh-open');
        search.value = saved.query;
        search.placeholder = 'Search worktrees';
        search.setAttribute('aria-label',search.placeholder);
        historyView = null;
      }
      function escape(e) {
        if (e.isComposing || e.keyCode === 229 || (e.key !== 'Escape' && e.keyCode !== 27)) return false;
        if (search.value) { search.value = ''; draw(); }
        else if (childOpen) { childOpen=null; draw(); }
        else if (active) { active = null; draw(); }
        else return false;
        e.preventDefault();
        e.stopImmediatePropagation();
        return true;
      }
      window.addEventListener('keydown',escape,{capture:true,signal});
      function schedule() {
        if (!signal.aborted && !frame) frame = requestAnimationFrame(plot);
      }
      function plot() {
        frame = 0;
        const narrow = list.clientWidth < 730;
        const b = narrow?20:104, shoulders = narrow?[32,44,56,4]:[126,146,166,68];
        const top = body.getBoundingClientRect().top, points = new Map();
        for (const [id,el] of items) {
          const r = el.querySelector('.wh-anchor').getBoundingClientRect();
          points.set(id,r.top+r.height/2-top);
        }
        const height = body.clientHeight;
        lines.replaceChildren();
        if (!points.size) return;
        lines.setAttribute('height',height);
        const stroke = (d,w,o) => svg(lines,'path',{d,fill:'none',stroke:'currentColor','stroke-linecap':'round','stroke-width':w,opacity:o});
        const arcs = [], lanes = shoulders.map(()=>[]), hot = new Set();
        if (!search.value.trim()) {
          stroke('M'+b+' '+points.values().next().value+' V'+points.get([...points.keys()].at(-1)),1.5,.42);
          for (const ev of events) {
            const s=points.get(ev.base_event), t=points.get(ev.id);
            if (s>t) arcs.push({s,t,on:active===ev.id});
          }
        }
        arcs.sort((a,c)=>a.s-a.t-(c.s-c.t));
        for (const arc of arcs) {
          const {s,t,on}=arc;
          const crossing = arcs.some(a=>a.s>s && a.t<s && a.t>t);
          const order = crossing?[3,0,1,2]:[0,1,2,3];
          let i=order.find(j=>lanes[j].every(a=>a.s<=t || a.t>=s));
          if (i==null && on) i=order[0];
          if (i==null) continue;
          if (on) { hot.add(s); hot.add(t); }
          lanes[i]=lanes[i].filter(a=>a.s<=t || a.t>=s);
          lanes[i].push(arc);
        }
        lanes.forEach((lane,i)=>lane.forEach(({s,t,on})=>{
          const q=shoulders[i], w=Math.min(34,.4*(s-t)), k=[.55,.32,.12,.46][i];
          stroke('M'+b+' '+s+' C'+b+' '+(s-k*w)+' '+q+' '+(s-.42*w)+' '+q+' '+(s-w)+
            ' V'+(t+w)+' C'+q+' '+(t+.42*w)+' '+b+' '+(t+.46*w)+' '+b+' '+t,on?2.2:1.55,on?1:.55);
        }));
        for (const [id,y] of points) {
          const lit=hot.has(y)||id===active;
          svg(lines,'circle',{cx:b,cy:y,r:lit?4.5:3.5,fill:'currentColor',opacity:lit?1:.68});
        }
      }
      const sizes = new ResizeObserver(schedule);
      sizes.observe(body);
      document.fonts?.ready.then(schedule);
      const more = new IntersectionObserver(entries=>{
        if (entries.some(e=>e.isIntersecting) && next && !busy && !search.value.trim()) load();
      },{root:pane});
      const incomplete = new IntersectionObserver(entries=>{
        for (const entry of entries) {
          const ev = entry.target.eventRow;
          if (entry.isIntersecting && !attempted.has(ev.id)) {
            attempted.add(ev.id);
            automatic.push(ev);
          }
        }
        pump();
      },{root:pane});
      async function pump() {
        if (enriching) return;
        enriching=true;
        while (automatic.length && !signal.aborted && !stale) {
          const ev=automatic.shift(), r=items.get(ev.id)?.getBoundingClientRect(), p=pane.getBoundingClientRect();
          if (r && r.top<p.bottom && r.bottom>p.top) await expand(ev);
          else attempted.delete(ev.id);
        }
        enriching=false;
      }
      function explain(a) {
        return agentName(a)+' · '+(a.kind==='reserved'?'Planned to edit files here':'Seen here');
      }
      function row(ev,child=false) {
        const open=(child?childOpen:active)===ev.id;
        const el=button('wh-row'+(child?' wh-child':''),'',()=>chooseEvent(ev,child));
        el.setAttribute('aria-expanded',String(open));
        const meta=node('span','wh-meta'), text=node('span','wh-copy');
        const anchor=node('span','wh-anchor');
        const stack=node('span','wh-stack');
        const actors=ev.actors||[], cap=actors.length>12?2:3;
        const absent=[];
        if (ev.bundle_count || actors.length>1) stack.classList.add('wh-group');
        if (masked===plain) {
          for (const a of actors.slice(0,cap)) {
            const head=face(a,true);
            head.classList.remove('wt-idle','wt-work','wt-ask');
            if (!head.querySelector('img:not(.badge)')) { absent.push(agentName(a)); continue; }
            const img=head.querySelector('img:not(.badge)');
            img.addEventListener('error',()=>queueMicrotask(()=>{
              if (!head.isConnected || (!img.hidden && img.isConnected)) return;
              head.remove();
              if (!open) text.append(node('small','',agentName(a)));
            }));
            head.title=explain(a);
            if (a.kind==='visited') head.classList.add('wh-seen');
            stack.append(head);
          }
          if (actors.length>cap) stack.append(node('span','wh-rest','+'+(actors.length-cap)));
        } else absent.push(...actors.map(agentName));
        meta.append(anchor,stack,node('span','wh-time',ev.clock));
        const title=node('span','wh-title',masked(ev.title));
        title.title=title.textContent;
        text.append(title);
        if (ev.external) {
          const ext=node('span','wh-external',masked(ev.external));
          ext.title=ext.textContent+' · Name in Git history';
          (small?meta:text).append(ext);
          if (open) text.append(node('small','',small?ext.title:'Name in Git history'));
        }
        if (!open && absent.length) text.append(node('small','',absent.join(' · ')));
        if (ev.bundle_count) text.append(node('small','wh-count',ev.bundle_count+' changes '+(open?'⌄':'›')));
        if (open) {
          const when=node('small','wh-when');
          text.append(when);
          if (ev.kind==='merge') {
            const dates=ev.fork_day && ev.fork_day!==ev.day;
            if (ev.fork_at!=null) {
              const fork=node('span','','Forked '+(dates?ev.fork_day+' ':'')+ev.fork_clock);
              fork.title='Time of the last shared version, not branch creation.';
              when.append(fork,' · ');
              if (phone || small) text.append(node('small','',fork.title));
            }
            when.append(node('span','wt-merged','✓ Merged '+(dates?ev.day+' ':'')+ev.clock));
          } else when.textContent='On '+masked(base)+' · '+ev.clock;
          for (const a of actors) text.append(node('small','',explain(a)));
          if (ev.error) text.append(node('small','','Details unavailable. Select again to retry.'));
        }
        if (actors.length) {
          el.title=actors.map(explain).join('\n');
          el.setAttribute('aria-description',el.title);
        }
        el.append(meta,text);
        el.eventRow=ev;
        if (!child) {
          items.set(ev.id,el);
          if (ev.summary_complete===false && !attempted.has(ev.id)) incomplete.observe(el);
        }
        return el;
      }
      let base=repo.base?.replace(/^origin\//,'')||'master', childOpen;
      function chooseEvent(ev,child) {
        search.value='';
        if (child) childOpen=childOpen===ev.id?null:ev.id;
        else { active=active===ev.id && !ev.error?null:ev.id; childOpen=null; }
        draw();
        const chosen=child?[...body.querySelectorAll('.wh-child')].find(el=>el.eventRow===ev):items.get(ev.id);
        chosen?.focus({preventScroll:true});
        chosen?.scrollIntoView({block:'nearest'});
        if (!child && active && (ev.error || ev.summary_complete===false || ev.bundle_count && !ev.children)) expand(ev);
      }
      function draw() {
        if (signal.aborted) return;
        const query=search.value.trim().toLowerCase();
        const focused=document.activeElement?.eventRow;
        const oldTop=pane.scrollTop;
        const anchor=oldTop && [...items.values()].find(el=>el.getBoundingClientRect().bottom>pane.getBoundingClientRect().top);
        const anchorY=anchor && anchor.getBoundingClientRect().top;
        for (const {link,track} of separate.values())
          link.textContent='Separate history · '+masked(track.machine)+' ↗';
        heading.textContent=masked(repo.name)+' / History';
        header.querySelector('small')?.remove();
        heading.after(node('small','',zone));
        const fragment=document.createDocumentFragment();
        items.clear();
        incomplete.disconnect();
        let day;
        for (const ev of events) {
          if (query && ![ev,...(ev.children||[])].some(r=>
              [r.title,r.external||'',r.day,r.clock,...(r.actors||[]).map(a=>a.name)]
                .some(x=>masked(x).toLowerCase().includes(query)))) continue;
          if (day!==ev.day) {
            day=ev.day;
            const date=new Date(day+'T12:00:00').toLocaleDateString('en-US',{year:'numeric',month:'short',day:'numeric'});
            fragment.append(node('h4','wh-day',date+' · '+ev.zone));
          }
          const group=node('div','wh-event');
          group.classList.toggle('wh-active',active===ev.id);
          group.append(row(ev));
          if (active===ev.id) for (const child of ev.children||[]) group.append(row(child,true));
          fragment.append(group);
        }
        body.replaceChildren(lines,fragment);
        if (focused) [...body.querySelectorAll('.wh-row')].find(e=>e.eventRow===focused)?.focus({preventScroll:true});
        const replacement=anchor && items.get(anchor.eventRow.id);
        pane.scrollTop=replacement && !query ? oldTop+replacement.getBoundingClientRect().top-anchorY : oldTop;
        if (query || stale) more.disconnect();
        else if (next && !busy) more.observe(tail);
        schedule();
      }
      function problem(err) {
        if (signal.aborted) return;
        if ([404,409].includes(err.status)) {
          stale=true;
          more.disconnect();
          tail.replaceChildren(button('','History changed · Refresh worktrees',()=>leave(true)));
        }
      }
      const get=part=>read((repo.remote?'/peers':'/history')+'?repo='+repo.id+part,signal);
      const catalog=data.peerCatalog;
      let source=repo.peer;
      const separate=new Map();
      function alternate(track) {
        if (separate.has(track.repo)) return;
        const link=button('wt-history-link','',()=>{
          dispose();
          session=new AbortController();
          historyView=historyPanel({...repo,remote:true,id:track.repo,peer:null},saved);
        });
        separate.set(track.repo,{link,track});
        header.after(link);
      }
      const peerEvidence=new Map(), seenCursors=new Set();
      const peerRead=part=>read('/peers?repo='+source.id+part,signal);
      let peerNext='', pendingPeer=Promise.resolve();
      function mergePeople(ev, extra) {
        if (!extra || ev.eventKey!==extra.eventKey) return;
        const people=new Map((ev.actors||[]).map(a=>[a.id,a]));
        for (const person of extra.actors||[]) {
          if (!people.has(person.id) || person.kind==='reserved') people.set(person.id,person);
        }
        ev.actors=Array.from(people.values());
      }
      function supplement(ev) {
        const peer=peerEvidence.get(ev.eventKey);
        if (!peer || ev.fromPeer) return;
        mergePeople(ev,peer);
        if ((!ev.children && peer.summary_complete!==false) || ev.peerEntry===peer.id) return;
        ev.peerEntry=peer.id;
        peerRead('&entry='+peer.id).then(remote=>{
          if (signal.aborted || remote.eventKey!==ev.eventKey) return;
          mergePeople(peer,remote);
          mergePeople(ev,remote);
          if (ev.children) for (const child of ev.children)
            mergePeople(child,remote.children?.find(r=>r.eventKey===child.eventKey));
          draw();
        }).catch(()=>{ ev.peerEntry=null; });
      }
      async function peerPage() {
        if (!source && repo.repoKey && repo.tracking)
          source=(await catalog)?.repos?.find(r=>r.repoKey===repo.repoKey && r.tracking===repo.tracking);
        if (!source?.history_available || peerNext==null || signal.aborted) return;
        const first=!peerNext;
        if (!first && seenCursors.has(peerNext)) return;
        const page=await peerRead(peerNext?'&before='+peerNext:'');
        if (signal.aborted || page.repo!==source.id) return;
        seenCursors.add(peerNext);
        peerNext=page.next;
        const byKey=new Map(page.events.map(e=>[e.eventKey,e]));
        const added=[];
        if (first) for (const track of page.tracks||[]) {
          if (eventIds.has(track.keys[0])) continue;
          const prefix=[];
          let key=track.keys[0];
          for (const k of track.keys) {
            if (k!==key || eventIds.has(k) || !byKey.has(k)) break;
            const ev=byKey.get(k);
            prefix.push(ev);
            key=ev.parentKey;
          }
          if (!prefix.length || key!==events[0]?.eventKey) { alternate(track); continue; }
          for (const ev of prefix) {
            ev.fromPeer=true;
            eventIds.set(ev.eventKey,ev.id);
            added.push(ev);
          }
          prefix.forEach(localize);
          events.unshift(...prefix);
        }
        draw();
        const extra=await peerRead('&page='+page.page);
        if (signal.aborted || extra.page!==page.page) return;
        for (const row of extra.events) peerEvidence.set(row.eventKey,row);
        for (const ev of added) {
          Object.assign(ev,peerEvidence.get(ev.eventKey),{id:ev.id});
          localize(ev);
          if (ev.id===active && ev.bundle_count) expand(ev);
        }
        events.forEach(supplement);
        draw();
        // A newer peer can fill its page before the last visible local row.
        if (peerNext && page.events.some(e=>eventIds.has(e.parentKey) &&
            !byKey.has(e.parentKey) && !peerEvidence.has(e.parentKey))) await peerPage();
      }
      const viewerZone=Intl.DateTimeFormat().resolvedOptions().timeZone, eventIds=new Map();
      const localDay = ts => {
        const d=new Date(ts*1000), pad=n=>String(n).padStart(2,'0');
        return {day:[d.getFullYear(),pad(d.getMonth()+1),pad(d.getDate())].join('-'),
          clock:pad(d.getHours())+':'+pad(d.getMinutes()),zone:viewerZone};
      };
      function localize(ev) {
        if (Number.isFinite(ev.at)) Object.assign(ev,localDay(ev.at));
        if (Number.isFinite(ev.at) && Number.isFinite(ev.fork_at)) {
          const fork=localDay(ev.fork_at);
          ev.fork_day=fork.day;
          ev.fork_clock=fork.clock;
        }
        if (ev.baseKey) ev.base_event=eventIds.get(ev.baseKey) || ev.base_event;
        ev.children?.forEach(localize);
      }
      async function expand(ev) {
        if (signal.aborted || ev.loading || ev.children || stale) return;
        ev.loading=true;
        try {
          const result=await (ev.fromPeer?peerRead:get)('&entry='+ev.id);
          if (!signal.aborted && result.id===ev.id) {
            localize(Object.assign(ev,result,{error:!result.summary_complete}));
            supplement(ev);
          }
        } catch(err) { problem(err); ev.error=true; }
        finally { ev.loading=false; draw(); }
      }
      async function load() {
        if (signal.aborted || stale || busy || search.value.trim()) return;
        more.disconnect();
        busy=true;
        tail.textContent='Reading history…';
        try {
          const page=await get(next?'&before='+next:'');
          if (signal.aborted || page.repo!==repo.id) return;
          base=page.base || repo.tracking; zone=page.zone; next=page.next;
          if (repo.remote && page.tracks?.length) {
            const track=page.tracks.find(t=>t.keys[0]===events.at(-1)?.parentKey) || (!events.length && page.tracks[0]);
            for (const other of page.tracks) if (other!==track) alternate(other);
            if (!track) { next=null; tail.textContent=''; draw(); return; }
            const rows=new Map(page.events.map(e=>[e.eventKey,e]));
            page.events=track.keys.map(k=>rows.get(k));
          }
          for (const ev of page.events) if (ev.eventKey) eventIds.set(ev.eventKey,ev.id);
          page.events.forEach(localize);
          zone=page.events[0]?.zone || zone;
          events.push(...page.events);
          draw();
          if (!repo.remote && (source || catalog)) pendingPeer=pendingPeer.then(peerPage).catch(()=>{});
          tail.textContent='';
          try {
            const extra=await get('&page='+page.page);
            if (signal.aborted || extra.page!==page.page) return;
            const byId=new Map(extra.events.map(e=>[e.eventKey||e.id,e]));
            for (const ev of page.events) {
              const more=byId.get(ev.eventKey||ev.id);
              if (more) Object.assign(ev,more,{id:ev.id});
              supplement(ev);
            }
            page.events.forEach(localize);
            for (const ev of events) if (ev.baseKey) ev.base_event=eventIds.get(ev.baseKey) || ev.base_event;
            const chosen=page.events.find(ev=>ev.id===active);
            if (chosen?.bundle_count) expand(chosen);
          } catch(err) {
            problem(err);
            for (const ev of page.events) ev.error=true;
          }
          draw();
          if (!stale && next && !search.value.trim()) more.observe(tail);
        } catch(err) {
          problem(err);
          if (!stale && !signal.aborted) tail.replaceChildren(button('','History unavailable · Retry',load));
        } finally { busy=false; }
      }
      load();
      function resetMask() {
        saved.query='';
        active=childOpen=null;
      }
      return {draw,dispose,escape,resetMask};
    }
    function cancelEdit(e) {
      if (historyView && e) return historyView.escape(e);
      if (!edit || (e && (e.isComposing || e.keyCode === 229 || (e.key !== 'Escape' && e.keyCode !== 27)))) return false;
      e?.preventDefault();
      e?.stopImmediatePropagation();
      edit = null;
      search.disabled = false;
      render();
      return true;
    }
    function startEdit(t, control, original) {
      if (edit) return;
      detail?.abort();
      ++epoch;
      search.disabled = true;
      const current = edit = {id:t.id,revision:t.revision};
      const input = node('input','wt-input');
      input.placeholder = 'Use automatic title';
      input.setAttribute('aria-label','Worktree title');
      const hidden = masked(original) !== original;
      if (!hidden) input.value = original;
      else input.placeholder = 'Replace title';
      const hint = node('div','wt-hint');
      hint.setAttribute('role','status');
      const save = button('', 'Save', () => write(false));
      const reset = button('', 'Use automatic title', () => write(true));
      reset.hidden = !hidden;
      control.replaceWith(input, save, button('', 'Cancel', () => cancelEdit()), reset, hint);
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
        if ((!title && hidden && !clear) || Array.from(title).length > 160 || masked(title) !== title) {
          hint.textContent = 'Enter a replacement title up to 160 characters.';
          return;
        }
        input.readOnly = save.disabled = reset.disabled = true;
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
          input.readOnly = save.disabled = reset.disabled = true;
          hint.textContent = 'Save not confirmed. Check the title and try again.';
          try {
            const next = await read('',signal);
            if (signal.aborted || edit !== current) return;
            current.check = null;
            const row = next.repos.flatMap(r => r.trees).find(r => r.id === current.id);
            if (!row?.revision || !next.can_edit) {
              hint.textContent = 'Worktree unavailable. Copy your title before closing.';
              return;
            }
            data = next;
            loaded = null;
            if (row.source === 'manual' ? title === row.title : !title) return cancelEdit();
            const changed = row.head !== t.head;
            t = row;
            current.revision = row.revision;
            hint.textContent = (changed ? 'Version changed. ' : '') + 'Current title: ' + masked(row.title) + '. Review before saving again.';
          } catch {
            // Keep the unconfirmed request for the next resume.
          } finally {
            if (!signal.aborted) input.readOnly = save.disabled = reset.disabled = false;
          }
        }
      }
    }
    function activity(a) {
      return node('span','wt-state '+stateClass(a),status.get(a.state) || 'Idle');
    }
    function visibleRows(rows, count, all) {
      if (!count || all || rows.length <= count) return rows;
      const result = rows.slice(0,count);
      const chosen = rows.find(t => t.id === selected);
      if (chosen && !result.includes(chosen)) {
        if (result[count-1].agents.some(a=>stateClass(a)!=='wt-idle')) result.push(chosen);
        else result[count-1] = chosen;
      }
      return result;
    }
    function graph(group, rows, repo, cap) {
      const candidates = rows.filter(t => !t.unplaced && (t.is_base || t.base_branch ||
        (!['Merged','Closed'].includes(t.merge) && (t.branch || t.related === true))));
      const visible = candidates.slice(0,cap);
      const focus = candidates.find(t => t.id === selected);
      if (!visible.length) return;
      if (focus && !visible.includes(focus) && stateClass(visible[cap-1].agents[0])==='wt-idle')
        visible[cap-1] = focus;
      const chart = node('div','wt-graph');
      group.append(chart);
      const w = width, scale = w / (small ? 358 : 1128);
      const y0 = small ? 92 : visible.length === 4 ? 143 : 96;
      const lanes = small ? [40,150,208] : visible.length === 4 ? [36,93,201,258] : [36,154,211];
      const h = Math.max(y0+38, lanes[visible.length-1]+24);
      chart.style.height = h+'px';
      const drawing = svg(chart,'svg',{width:w,height:h,'aria-hidden':true});
      const trunk = small ? 48 : 144;
      const dot = (g,x,y) => svg(g,'circle',{cx:x,cy:y,r:4.2,fill:'currentColor'});
      svg(drawing,'path',{class:'wt-trunk',d:'M0 '+y0+' H'+trunk*scale});
      svg(drawing,'path',{class:'wt-extension',d:'M'+trunk*scale+' '+y0+' H'+w});
      for (let i=0;i<4;i++) dot(drawing,(trunk-(3-i)*(small?13:40))*scale,y0);
      const base = node('span','wt-base',masked(repo.base?.replace(/^origin\//,'') || ''));
      base.style.top = (y0+10)+'px';
      chart.append(base);
      let baseIndex=0;
      visible.forEach((t,i) => {
        const onBase = t.is_base || t.base_branch;
        if (onBase && baseIndex++) return; // A single trunk point represents this shared tip.
        const y = onBase ? y0 : lanes[i], a = t.agents[0], active = selected === t.id;
        const count = Math.max(2,4-i), first = (small ? 112 : 342)*scale;
        const step = small ? Math.min(26,(w-first-121)/3) : 38;
        const x = first + (count-1)*step + 28;
        const g = svg(drawing,'g',{class:active?'wt-active-line':''});
        const path = small ? [80,88,108] : [222,232,328];
        if (!onBase) {
          svg(g,'path',{d:'M'+trunk*scale+' '+y0+' C'+path[0]*scale+' '+y0+' '+path[1]*scale+' '+y+' '+path[2]*scale+' '+y+' H'+x});
          for (let j=0;j<count;j++) dot(g,first+j*step,y);
        } else dot(g,x-28,y);
        const pick = button('wt-lane','',() => choose(t));
        const stack = node('span','wt-stack');
        const agents = onBase ? visible.filter(v=>v.is_base || v.base_branch).flatMap(v=>v.agents) : t.agents;
        const people = agents.slice(0,small?2:3);
        for (const person of people) stack.append(face(person));
        if (agents.length > people.length)
          stack.append(node('span','wt-extra','+'+(agents.length-people.length)));
        Object.assign(pick.style,{left:first+'px',top:(y-34)+'px'});
        stack.style.marginLeft = (x-first)+'px';
        pick.setAttribute('aria-pressed',String(active));
        pick.title = masked(titleOf(t));
        pick.append(node('span','wt-short',label(t)),stack);
        if (active && !small) pick.append(activity(a));
        chart.append(pick);
        if (moving && active && !matchMedia('(prefers-reduced-motion: reduce)').matches)
          stack.animate([{opacity:.65},{opacity:1}],{duration:180,easing:'ease-out'});
      });
    }
    function checkoutState(t) {
      if (t.dirty) return 'Local edits';
      if (t.merge==='Merged' && t.dirty===null) return 'Edits unknown';
      return t.merge || 'Merge unknown';
    }
    function evidence(t, repo) {
      const base = masked(repo.comparison_base || repo.base?.replace(/^origin\//,'') || 'base');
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
    function card(t, repo) {
      const box = node('div','wt-detail');
      const left = node('div','wt-text');
      const d = loaded?.id === t.id && loaded.revision === t.revision ? {...t,...loaded} : t;
      const title = data.can_edit && d.revision ?
        button('wt-title',masked(titleOf(d)),() => startEdit(t,title,d.title)) : node('strong','wt-title',masked(titleOf(d)));
      if (d.title_changed) title.title = 'Version changed since this title was saved.';
      else if (d.auto_title) title.title = masked(d.auto_title);
      left.append(title,node('div','wt-proof',evidence(d,repo)),
        node('div','wt-meta',[branch(d),checkoutState(d)].filter(Boolean).join(' · ')));
      box.append(left);
      if (t.agents.length) {
        const people = node('div','wt-people');
        for (const a of t.agents) {
          const link = jump && !fictional && !t.unplaced;
          const person = link ? button('wt-agent','',() => openAgent(t,a,person)) : node('div','wt-agent');
          const name = node('span','',agentName(a)+(link?' ↗':''));
          if (!d.has_pr && a.role) name.append(node('small','',masked(a.role)));
          person.append(face(a),name,activity(a));
          people.append(person);
        }
        box.append(people);
      }
      return box;
    }
    function choose(t) {
      if (edit) return;
      if (selected === t.id) return;
      moving = selected;
      selected = t.id;
      render();
      moving = null;
      list.querySelector('.wt-detail')?.scrollIntoView({block:'nearest'});
    }
    function section(group,repo,name,rows,count) {
      if (!rows.length) return;
      const key = repo.id+name, all = opened.has(key);
      const area = node('section','wt-section');
      group.append(area);
      const focus = rows.find(t => t.id === selected);
      function toggleRows() {
        if (edit) return;
        if (all) {
          opened.delete(key);
          if (!count && focus) selected = null;
        } else opened.add(key);
        render();
      }
      if (!count && !search.value.trim() && !all) {
        area.append(button('wt-more',name+' · '+rows.length+'  ›',toggleRows));
        return;
      }
      const label=node('h4','',name+' · '+rows.length);
      if (name==='Merged' && rows.some(t=>t.dirty===null)) label.textContent='In history · '+rows.length;
      if (name==='Merged' && repo.history_available) label.append(historyLink(repo));
      area.append(label);
      if (focus) area.append(card(focus,repo));
      for (const t of visibleRows(rows,count,all)) {
        if (t === focus) continue;
        const pick = button('wt-pick','',() => choose(t));
        pick.dataset.wt = t.id;
        if (search.value.trim() && t.dirty===null && !t.checked) {
          pick.checkout=t;
          visibleChecks.observe(pick);
        }
        const a = t.agents[0];
        if (a) pick.append(face(a));
        const info = node('span','wt-info');
        if (a) info.append(activity(a),' · ');
        info.append(checkoutState(t)==='Merged' ? node('span','wt-merged','✓ Merged') : checkoutState(t));
        pick.append(node('span','wt-job',masked(titleOf(t))),info);
        area.append(pick);
      }
      if (rows.length > count && (count || !search.value.trim()))
        area.querySelector('h4').after(button('wt-more wt-expand',all?'Show less':'Show all '+rows.length,toggleRows));
    }
    // Only inspect visible search hits, serially, against the current list revision.
    const visibleChecks=new IntersectionObserver(entries=>{
      for (const e of entries) {
        if (!e.isIntersecting) continue;
        const pick=e.target, t=pick.checkout, generation=data;
        visibleChecks.unobserve(pick);
        checks=checks.then(async()=>{
          if (!session || generation!==data || historyView || edit || !pick.isConnected || t.checked) return;
          const bounds=pick.getBoundingClientRect(), view=pane.getBoundingClientRect();
          if (bounds.bottom<view.top || bounds.top>view.bottom) return visibleChecks.observe(pick);
          t.checked=true;
          const d=await read('/detail?id='+t.id,session.signal);
          if (generation!==data || d.revision!==t.revision || !pick.isConnected || edit) return;
          t.dirty=d.dirty ?? null;
          if (t.dirty!==null) render();
        }).catch(()=>{});
      }
    },{root:pane});
    let width, checks=Promise.resolve();
    function render() {
      if (!data || edit) return;
      visibleChecks.disconnect();
      const scroll = pane.scrollTop;
      width = list.clientWidth;
      small = width < 730;
      list.classList.toggle('wt-small',small);
      if (historyView) return historyView.draw();
      const returnRepo=document.activeElement?.closest('.wt-history-link')?.dataset.repo;
      const cap = small ? 3 : 4;
      const query = search.value.trim().toLowerCase();
      const groups = data.repos.map(repo => {
        const active=[], merged=[], other=[];
        for (const t of repo.trees) {
          if (query && ![masked(titleOf(t)),branch(t),...t.agents.map(agentName)]
              .some(value => value.toLowerCase().includes(query))) continue;
          (t.agents.length ? active : t.merge==='Merged' && !t.dirty &&
            (!query || t.dirty===false) ? merged : other).push(t);
        }
        const rank = t => ({Open:0,Closed:1})[t.merge] ?? 2;
        other.sort((a,b) => rank(a)-rank(b));
        return {repo,active,merged,other,total:active.length+merged.length+other.length};
      }).filter(g => g.total || (!query && g.repo.history_available));
      const choices = groups.flatMap(g => [...g.active,...g.merged,...(query || opened.has(g.repo.id+'Other worktrees')?g.other:[])]);
      const current = choices.find(t => t.id === selected) || groups.find(g => g.active.length)?.active[0] || choices[0];
      selected = current?.id;
      list.replaceChildren();
      for (const {repo,active,merged,other,total} of groups) {
        const group = node('div','wt-repo');
        list.append(group);
        const name = node('h3','',masked(repo.name));
        name.append(node('small','',String(total)));
        if (!merged.length && repo.history_available) name.append(historyLink(repo));
        group.append(name);
        graph(group,visibleRows(active,cap,opened.has(repo.id+'With agents')),repo,cap);
        if (!group.querySelector('.wt-graph') && repo.base)
          name.append(node('small','',masked(repo.base.replace(/^origin\//,''))));
        section(group,repo,'With agents',active,cap);
        section(group,repo,'Merged',merged,1);
        section(group,repo,'Other worktrees',other,0);
      }
      message.textContent = !groups.length ? (query?'No matches':'No worktrees') :
        data.partial ? 'Some repositories unavailable' : data.titles_unavailable ? 'Title editing unavailable' : '';
      pane.scrollTop = scroll;
      if (returnRepo) list.querySelectorAll('.wt-history-link').forEach(link=>{
        if (link.dataset.repo===returnRepo) link.focus({preventScroll:true});
      });
      if (current && !current.unplaced && (loaded?.id !== selected || loaded.revision !== current.revision)) {
        detail?.abort();
        detail = new AbortController();
        const {signal} = detail;
        loaded = {id:selected,revision:current.revision};
        read('/detail?id='+selected,signal).then(d => {
          if (signal.aborted || edit || selected !== current.id || d.revision !== current.revision) return;
          loaded = {...d,id:selected,agents:current.agents};
          if ('dirty' in d) current.dirty = d.dirty;
          if (current.dirty && current.merge==='Merged' && !current.agents.length) {
            opened.add(groups.find(g=>g.repo.trees.includes(current)).repo.id+'Other worktrees');
            render();
            return;
          }
          const repo = groups.find(g => g.repo.trees.includes(current)).repo;
          list.querySelector('.wt-detail')?.replaceWith(card(current,repo));
        }).catch(() => { if (!signal.aborted) message.textContent = 'Details unavailable'; });
      }
    }
    new ResizeObserver(() => {
      if (session && data && width !== list.clientWidth) render();
    }).observe(list);
    function addPeers(next, peers) {
      if (peers?.v!==1) return;
      const mapping=new Map();
      for (const peer of peers.repos) {
        let group=peer.repoKey && peer.tracking && next.repos.find(r=>
          r.repoKey===peer.repoKey && r.tracking===peer.tracking);
        if (!group) {
          group={...peer,trees:[],remote:true};
          next.repos.push(group);
        } else if (!group.history_available && peer.history_available) {
          group.history_available=true;
          group.historySource=peer.id;
        } else group.peer=peer;
        mapping.set(peer.id,group);
      }
      for (const row of peers.activities) {
        let group=mapping.get(row.repo);
        if (!group) {
          group={id:'elsewhere',name:'Location unknown',trees:[]};
          mapping.set(null,group);
          next.repos.push(group);
        }
        group.trees.push({...row,unplaced:true,agents:row.agents.map(a=>({...a,machine:row.machine}))});
      }
      const rank=t=>({ask:0,question:0,work:1,wait:2})[t.agents[0]?.state] ?? 3;
      for (const repo of mapping.values()) repo.trees.sort((a,b)=>rank(a)-rank(b));
      next.peerStatus=peers.status;
    }
    async function refresh(signal) {
      const version = epoch;
      try {
        if (edit) return;
        const local = read('',signal);
        const remote = fictional ? null : read('/peers',signal).catch(()=>null);
        const next = await local;
        if (signal.aborted || version !== epoch) return;
        if (next.unassigned?.length) next.repos.push({id:'unplaced',name:next.machine || 'Local',
          trees:next.unassigned.map(a=>({id:'unplaced-'+a.name,unplaced:true,agents:[a],
            title:a.role || a.name, merge:'Location unknown'}))});
        next.peerCatalog=remote;
        data = next;
        loaded = null;
        render();
        if (remote) remote.then(peers=>{
          if (signal.aborted || version!==epoch || edit || next!==data || peers?.v!==1) return;
          addPeers(next,peers);
          if (peers.repos.length || peers.activities.length) render();
        });
      } catch {
        if (!signal.aborted && version === epoch) message.textContent = 'Worktrees unavailable';
      } finally {
        if (!signal.aborted && version===epoch) timer = setTimeout(() => refresh(signal),16000);
      }
    }
    function sync() {
      if (pane.hidden || host.hidden || document.hidden || away || !visible()) {
        visibleChecks.disconnect();
        clearTimeout(timer);
        historyView?.dispose();
        session?.abort();
        detail?.abort();
        session = null;
        // Retain the original input and revision through backgrounding or BFCache.
        if (!pane.hidden && (document.hidden || away) && edit) return;
        data = null;
        list.replaceChildren();
        opened.clear();
        loaded = edit = null;
        search.disabled = false;
      } else if (!session) {
        mask();
        session = new AbortController();
        if (edit) edit.check?.(session.signal);
        else message.textContent = 'Reading worktrees…';
        refresh(session.signal);
      }
    }
    function switchTo(on) {
      orbit.setAttribute('aria-pressed', String(!on));
      trees.setAttribute('aria-pressed', String(on));
      if (pane.hidden === on) {
        pane.hidden = !on;
        host.classList.toggle('wt-active', on);
        change(on);
        sync();
      }
    }
    switchTo(false);
    search.oninput = () => { if (!historyView) opened.clear(); render(); };
    document.addEventListener('visibilitychange', sync);
    window.addEventListener('pagehide', () => { away = true; sync(); });
    window.addEventListener('pageshow', () => { away = false; sync(); });
    return {sync, cancelEdit, switchTo, orbit:() => switchTo(false), get open() { return !pane.hidden; }};
  }
  return {mount};
})();
