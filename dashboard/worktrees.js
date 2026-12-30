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
  function verdict(d, base) {
    const {ahead:n, behind, equivalent, distinct} = d;
    if (n === 0 && behind === 0) return 'Same commit';
    if (n === 0 && behind > 0) return 'Already in ' + base;
    if (n > 0 && behind === 0) return n + (n === 1 ? ' new commit' : ' new commits');
    if (n > 0 && equivalent != null && distinct != null) {
      const checked = equivalent + distinct;
      if (checked < n) return 'Only ' + checked + ' of ' + n + ' commits checked';
      if (equivalent === n) return 'All ' + n + ' changes have matches in ' + base;
      if (distinct > 0) return distinct + (distinct === 1 ? ' change has' : ' changes have') + ' no match in ' + base;
    }
    return "Couldn't verify changes";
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
  function lane(drawing, y, center, small, ahead, state, active, faces) {
    const x = small ? 6 : 10, end = (small ? 96 : 196) - Math.max(0, faces-1) * (small ? 23 : 26);
    const step = small ? 11 : 16, limit = small ? 3 : 5;
    const g = svg(drawing, 'g', {class:state});
    const turn = small ? 28 : 48;
    svg(g, 'path', {d:'M'+x+' '+center+' C'+turn+' '+center+' '+x+' '+y+' '+turn+' '+y+' H'+end,
      fill:'none', stroke:'currentColor', 'stroke-width':active ? 2.5 : 1.5,
      'stroke-dasharray':ahead == null ? '4 4' : 'none'});
    for (let i = 0; i < Math.min(ahead,limit); i++) {
      const cx = turn + i * step, extra = i === limit - 1 && ahead > limit;
      svg(g, 'circle', {cx, cy:y, r:extra ? 5 : 3.5, fill:'currentColor'});
      if (extra) svg(g, 'path', {d:'M'+cx+' '+y+' m-3 0h6m-3 -3v6', stroke:'var(--bg)'});
    }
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
    search.placeholder = 'Find branch or agent';
    search.setAttribute('aria-label', search.placeholder);
    message.setAttribute('role', 'status');
    pane.append(search, message, list);
    host.append(pane);
    let session, detail, timer, selected, data, masked, away = false;
    const order = new Map(), limits = new Map();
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
    const branch = t => masked(t.branch || 'Detached · ' + t.head);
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
      const {signal} = session;
      try {
        const fresh = await read('/detail?id=' + t.id, signal);
        if (signal.aborted || !control.isConnected) return;
        if (!fictional && matches(fresh, a)) {
          jump(a.name, control);
          return;
        }
      } catch {
        if (signal.aborted) return;
      }
      message.textContent = 'Agent unavailable';
    }
    function expand(group, t, base) {
      const box = node('div', 'wt-detail');
      const conclusion = node('strong','', 'Checking…');
      const facts = node('div', 'wt-facts');
      box.append(conclusion, node('div','wt-full',branch(t)), facts,
        node('div','wt-folder', masked(t.folder) + ' · ' + masked(t.head)));
      group.append(box);
      // Keep one request across filter changes, never across roster updates.
      if (detail?.tree !== t) {
        detail?.abort();
        detail = new AbortController();
        detail.tree = t;
        detail.result = read('/detail?id=' + t.id, detail.signal);
      }
      const {signal, result} = detail;
      result.then(d => {
        if (signal.aborted || !box.isConnected) return;
        conclusion.textContent = verdict(d, base);
        if (d.dirty) conclusion.append(node('span','wt-dirty','Local edits'));
        const info = [];
        if (d.ahead != null) info.push(d.ahead + ' ahead', d.behind + ' behind');
        if (!d.dirty) info.push(d.dirty == null ? 'Changes unknown' : 'Clean');
        info.push(d.unpushed == null ? 'Push status unknown' : d.unpushed + ' unpushed');
        facts.textContent = info.join(' · ');
        if (jump && !fictional) for (const a of t.agents) {
          if (!matches(d, a)) continue;
          const link = button('wt-agent', '', e => openAgent(t, a, e.currentTarget));
          link.append(face(a),node('span','',agentName(a) + ' ↗'));
          box.append(link);
        }
      }).catch(() => { if (!signal.aborted) conclusion.textContent = "Couldn't verify changes"; });
    }
    function pickRow(t, state, label, active, faces) {
      const pick = button('wt-pick ' + state, '', () => {
        selected = active ? null : t.id;
        detail?.abort();
        detail = null;
        render();
        const target = list.querySelector('[data-wt="' + t.id + '"]');
        if (target && !active) target.scrollIntoView({block:'nearest'});
      });
      pick.dataset.wt = t.id;
      pick.setAttribute('aria-expanded', String(active));
      const icon = node('span','wt-faces');
      for (const a of faces) {
        const item = face(a);
        item.title = agentName(a);
        icon.append(item);
      }
      if (!faces.length) icon.append(node('span','wt-empty'));
      const count = t.ahead == null ? '—' : '+' + t.ahead + ' −' + t.behind;
      const owners = node('span','wt-owner');
      if (faces.length) owners.append(node('span','',faces.map(agentName).join(', ')));
      if (t.agents.length > faces.length) owners.append(node('span','wt-extra','+' + (t.agents.length - faces.length)));
      pick.append(icon, node('span','wt-branch',branch(t)), node('span','wt-count',count),
        owners, node('span','wt-state',label));
      return pick;
    }
    let small;
    function render() {
      const focus = document.activeElement?.dataset.wt;
      const scroll = pane.scrollTop;
      list.replaceChildren();
      if (!data || !session) return;
      const query = search.value.trim().toLowerCase();
      small = list.clientWidth < 730;
      const height = small ? 56 : 52;
      list.classList.toggle('wt-small', small);
      for (const repo of data.repos) {
        const rows = query ? repo.trees.filter(t => [branch(t), ...t.agents.map(agentName)]
          .some(label => label.toLowerCase().includes(query))) : repo.trees;
        if (!rows.length) continue;
        const group = node('section','wt-repo');
        const title = node('h3','', masked(repo.name));
        const base = masked(repo.base || 'Base unknown');
        title.append(node('span','',String(rows.length)));
        const graph = node('div','wt-graph');
        group.append(title, graph);
        let shown = small ? 3 : 6;
        while (shown < (small ? 8 : 12) && rows[shown]?.agents.length) shown++;
        const top = rows.slice(0, shown);
        const chosen = rows.find(t => t.id === selected);
        if (chosen && !top.includes(chosen)) top.push(chosen);
        const above = Math.ceil(top.length / 2);
        const center = height * above + 16;
        const drawing = svg(graph,'svg',{'aria-hidden':'true',width:small ? 116 : 220,height:height * top.length + 32});
        const trunk = node('div','wt-base');
        trunk.append(node('span','',base));
        function pick(t, i) {
          const label = status.get(t.agents[0]?.state) || '';
          const state = stateClass(t.agents[0]), faces = t.agents.slice(0,small ? 2 : 3);
          const active = t.id === selected;
          if (i != null) lane(drawing, (i + .5) * height + (i >= above ? 32 : 0), center, small, t.ahead, state, active, faces.length);
          return pickRow(t, state, label, active, faces);
        }
        top.forEach((t,i) => {
          graph.append(pick(t,i));
          if (i + 1 === above) graph.append(trunk);
        });
        if (chosen) expand(group, chosen, base);
        const limit = limits.get(repo.id) || 0;
        const rest = rows.slice(shown).filter(t => t !== chosen);
        for (const t of rest.slice(0,limit)) group.append(pick(t));
        if (rest.length > limit) {
          const more = button('wt-more', '+ ' + (rest.length - limit) + ' more', () => {
            limits.set(repo.id, limit + 20);
            render();
          });
          more.dataset.wt = repo.id;
          group.append(more);
        }
        if (limit) group.append(button('wt-more', 'Show less', () => { limits.delete(repo.id); render(); }));
        list.append(group);
      }
      message.textContent = data.partial ? 'Some repositories unavailable' :
        list.childElementCount ? '' : query ? 'No matches' : 'No active repositories';
      if (focus) list.querySelector('[data-wt="' + focus + '"]')?.focus({preventScroll:true});
      pane.scrollTop = scroll;
    }
    new ResizeObserver(() => {
      if (session && data && small !== (list.clientWidth < 730)) render();
    }).observe(list);
    async function refresh(signal) {
      try {
        const next = await read('', signal);
        if (signal.aborted) return;
        // Keep the server's priority order for occupied rows. Freeze the rest for this visit.
        for (const repo of next.repos) {
          for (const t of repo.trees) if (!order.has(t.id)) order.set(t.id, order.size);
          const position = t => t.agents.length ? -1 : order.get(t.id);
          repo.trees.sort((a,b) => position(a) - position(b));
        }
        data = next;
        render();
      } catch {
        if (!signal.aborted) {
          detail?.abort();
          data = null;
          list.replaceChildren();
          message.textContent = 'Worktrees unavailable';
        }
      }
      if (!signal.aborted) timer = setTimeout(() => refresh(signal), 16000);
    }
    function sync() {
      if (pane.hidden || host.hidden || document.hidden || away || !visible()) {
        clearTimeout(timer);
        session?.abort();
        detail?.abort();
        session = data = null;
        list.replaceChildren();
        order.clear();
      } else if (!session) {
        mask();
        session = new AbortController();
        message.textContent = 'Reading worktrees…';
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
    search.oninput = () => { limits.clear(); render(); };
    document.addEventListener('visibilitychange', sync);
    window.addEventListener('pagehide', () => { away = true; sync(); });
    window.addEventListener('pageshow', () => { away = false; sync(); });
    return {sync, switchTo, orbit:() => switchTo(false), get open() { return !pane.hidden; }};
  }
  return {mount};
})();
