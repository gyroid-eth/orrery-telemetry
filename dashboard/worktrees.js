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
      edit = null;
      search.disabled = false;
      search.value = '';
      render();
    }
    const observer = new MutationObserver(mask);
    for (const root of new Set([document.documentElement, parentRoot])) {
      if (root) observer.observe(root, {attributes:true, attributeFilter:['data-demo','data-demo-sync']});
    }
    const agentName = a => masked(a.name);
    function face(a) {
      const wrap = portrait ? portrait({...a,displayName:agentName(a)}) : node('span','');
      wrap.classList.add('wt-face',stateClass(a));
      wrap.setAttribute('aria-hidden','true');
      if (!portrait) {
        const {portURL, portraitFallback, providerMark} = window.OrreryNetworkNode;
        const key = avatarKey(a.name);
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
        return suffix ? fixture.detail(new URLSearchParams(suffix.split('?')[1])) : fixture.list();
      }
      const res = await fetch(url + suffix, {signal, cache:'no-store', headers:{'X-Orrery-Worktrees':'1'}});
      if (!res.ok) throw Error();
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
    function cancelEdit(e) {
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
      if (chosen && !result.includes(chosen)) result[count-1] = chosen;
      return result;
    }
    function graph(group, rows, repo, cap) {
      const candidates = rows.filter(t => !t.is_base && !t.base_branch &&
        !['Merged','Closed'].includes(t.merge) && (t.branch || t.related === true));
      const visible = candidates.slice(0,cap);
      const focus = candidates.find(t => t.id === selected);
      if (!visible.length) return;
      if (focus && !visible.includes(focus)) visible[cap-1] = focus;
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
      visible.forEach((t,i) => {
        const y = lanes[i], a = t.agents[0], active = selected === t.id;
        const count = Math.max(2,4-i), first = (small ? 112 : 342)*scale;
        const step = small ? Math.min(26,(w-first-121)/3) : 38;
        const x = first + (count-1)*step + 28;
        const g = svg(drawing,'g',{class:active?'wt-active-line':''});
        const path = small ? [80,88,108] : [222,232,328];
        svg(g,'path',{d:'M'+trunk*scale+' '+y0+' C'+path[0]*scale+' '+y0+' '+path[1]*scale+' '+y+' '+path[2]*scale+' '+y+' H'+x});
        for (let j=0;j<count;j++) dot(g,first+j*step,y);
        const pick = button('wt-lane','',() => choose(t));
        const stack = node('span','wt-stack');
        const people = t.agents.slice(0,small?2:3);
        for (const person of people) stack.append(face(person));
        if (t.agents.length > people.length)
          stack.append(node('span','wt-extra','+'+(t.agents.length-people.length)));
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
    function evidence(t, repo) {
      const base = masked(repo.comparison_base || repo.base?.replace(/^origin\//,'') || 'base');
      const {equivalent:n,distinct:d,ahead,behind} = t;
      const parts = [];
      if (n != null && d != null && n+d) {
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
        node('div','wt-meta',[branch(d),d.merge || 'Merge unknown'].filter(Boolean).join(' · ')));
      box.append(left);
      if (t.agents.length) {
        const people = node('div','wt-people');
        for (const a of t.agents) {
          const link = jump && !fictional;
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
      area.append(node('h4','',name+' · '+rows.length));
      if (focus) area.append(card(focus,repo));
      for (const t of visibleRows(rows,count,all)) {
        if (t === focus) continue;
        const pick = button('wt-pick','',() => choose(t));
        pick.dataset.wt = t.id;
        const a = t.agents[0];
        if (a) pick.append(face(a));
        const info = node('span','wt-info');
        if (a) info.append(activity(a),' · ');
        info.append(t.merge === 'Merged' ? node('span','wt-merged','✓ Merged') : t.merge || 'Merge unknown');
        pick.append(node('span','wt-job',masked(titleOf(t))),info);
        area.append(pick);
      }
      if (rows.length > count && (count || !search.value.trim()))
        area.querySelector('h4').after(button('wt-more wt-expand',all?'Show less':'Show all '+rows.length,toggleRows));
    }
    let width;
    function render() {
      if (!data || edit) return;
      const scroll = pane.scrollTop;
      width = list.clientWidth;
      small = width < 730;
      list.classList.toggle('wt-small',small);
      const cap = small ? 3 : 4;
      const query = search.value.trim().toLowerCase();
      const groups = data.repos.map(repo => {
        const active=[], merged=[], other=[];
        for (const t of repo.trees) {
          if (query && ![masked(titleOf(t)),branch(t),...t.agents.map(agentName)]
              .some(value => value.toLowerCase().includes(query))) continue;
          (t.agents.length ? active : t.merge==='Merged' ? merged : other).push(t);
        }
        const rank = t => ({Open:0,Closed:1})[t.merge] ?? 2;
        other.sort((a,b) => rank(a)-rank(b));
        return {repo,active,merged,other,total:active.length+merged.length+other.length};
      }).filter(g => g.total);
      const choices = groups.flatMap(g => [...g.active,...g.merged,...(query || opened.has(g.repo.id+'Other worktrees')?g.other:[])]);
      const current = choices.find(t => t.id === selected) || groups.find(g => g.active.length)?.active[0] || choices[0];
      selected = current?.id;
      list.replaceChildren();
      for (const {repo,active,merged,other,total} of groups) {
        const group = node('div','wt-repo');
        list.append(group);
        const name = node('h3','',masked(repo.name));
        name.append(node('small','',String(total)));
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
      if (current && (loaded?.id !== selected || loaded.revision !== current.revision)) {
        detail?.abort();
        detail = new AbortController();
        const {signal} = detail;
        loaded = {id:selected,revision:current.revision};
        read('/detail?id='+selected,signal).then(d => {
          if (signal.aborted || edit || selected !== current.id || d.revision !== current.revision) return;
          loaded = {...d,id:selected,agents:current.agents};
          const repo = groups.find(g => g.repo.trees.includes(current)).repo;
          list.querySelector('.wt-detail')?.replaceWith(card(current,repo));
        }).catch(() => { if (!signal.aborted) message.textContent = 'Details unavailable'; });
      }
    }
    new ResizeObserver(() => {
      if (session && data && width !== list.clientWidth) render();
    }).observe(list);
    async function refresh(signal) {
      const version = epoch;
      try {
        if (edit) return;
        const next = await read('',signal);
        if (signal.aborted || version !== epoch) return;
        data = next;
        loaded = null;
        render();
      } catch {
        if (!signal.aborted && version === epoch) message.textContent = 'Worktrees unavailable';
      } finally {
        if (!signal.aborted) timer = setTimeout(() => refresh(signal),16000);
      }
    }
    function sync() {
      if (pane.hidden || host.hidden || document.hidden || away || !visible()) {
        clearTimeout(timer);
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
    search.oninput = () => { opened.clear(); render(); };
    document.addEventListener('visibilitychange', sync);
    window.addEventListener('pagehide', () => { away = true; sync(); });
    window.addEventListener('pageshow', () => { away = false; sync(); });
    return {sync, cancelEdit, switchTo, orbit:() => switchTo(false), get open() { return !pane.hidden; }};
  }
  return {mount};
})();
