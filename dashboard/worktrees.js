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
  function mount({host, toolbar, phone = false, visible = () => true, change, jump}) {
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
    const order = new Map(), limits = new Map(), aliases = new Map();
    const alias = (kind, key) => {
      if (!aliases.has(key)) aliases.set(key, kind + ' ' + (aliases.size + 1));
      return aliases.get(key);
    };
    function demo() {
      const root = document.documentElement;
      // Mobile also supplies AGENTSTACK_DEMO portrait helpers in normal mode.
      return Boolean((!phone && window.AGENTSTACK_DEMO) || window.AGENTSTACK_DEMO_FORCE ||
        new URLSearchParams(location.search).get('demo') === '1' ||
        window.OrreryDemo?.on || root.dataset.demo === 'on' ||
        ['pending','failed'].includes(root.dataset.demoSync) ||
        (parent !== window && parentRoot?.hasAttribute('data-demo')) ||
        (parent !== window && !parentRoot));
    }
    let parentRoot;
    try { parentRoot = parent.document.documentElement; } catch {}
    function mask() {
      if (masked === demo()) return;
      masked = demo();
      search.value = '';
      render();
    }
    const observer = new MutationObserver(mask);
    for (const root of new Set([document.documentElement, parentRoot])) {
      if (root) observer.observe(root, {attributes:true, attributeFilter:['data-demo','data-demo-sync']});
    }
    const agentName = a => masked ? alias('Agent', 'a:' + a.name) : a.name;
    const branch = t => masked ? alias('Branch', t.id) : t.branch || 'Detached · ' + t.head;
    async function read(suffix, signal) {
      const res = await fetch(url + suffix, {signal, cache:'no-store', headers:{'X-Orrery-Worktrees':'1'}});
      if (!res.ok) throw Error();
      return res.json();
    }
    async function openAgent(t, a, control) {
      const {signal} = session;
      try {
        const fresh = await read('', signal);
        if (signal.aborted || !control.isConnected) return;
        if (fresh.repos.some(r => r.trees.some(tree => tree.id === t.id &&
          tree.agents.some(x => x.name === a.name && x.created === a.created)))) {
          jump(a.name, control);
          return;
        }
      } catch {
        if (signal.aborted) return;
      }
      message.textContent = 'Agent unavailable';
    }
    function expand(row, t) {
      const box = node('div', 'wt-detail');
      const facts = node('div', 'wt-facts', 'Checking…');
      box.append(node('strong', '', branch(t)), facts);
      if (!masked) box.append(node('div','wt-folder', t.folder + ' · ' + t.head));
      if (jump) for (const a of t.agents) {
        box.append(button('wt-agent', agentName(a) + ' ↗', e => openAgent(t, a, e.currentTarget)));
      }
      row.append(box);
      detail = new AbortController();
      const {signal} = detail;
      const result = t.details ? Promise.resolve(t.details) : read('/detail?id=' + t.id, signal);
      result.then(d => {
        t.details = d;
        const info = [d.ahead == null ? 'Base unknown' : d.ahead + ' ahead · ' + d.behind + ' behind',
          d.dirty == null ? 'Changes unknown' : d.dirty ? 'Local changes' : 'Clean',
          d.unpushed == null ? 'Push status unknown' : d.unpushed + ' unpushed'];
        if (d.equivalent != null) info.push(d.equivalent + (d.equivalent === 1 ? ' patch match' : ' patch matches'), d.distinct + ' without a match');
        else if (d.ahead && d.behind) info.push('Patch matches unknown');
        facts.textContent = info.join('  ·  ');
      }).catch(() => { if (!signal.aborted) facts.textContent = 'Details unavailable'; });
    }
    function render() {
      detail?.abort();
      const focus = document.activeElement?.dataset.wt;
      const scroll = pane.scrollTop;
      list.replaceChildren();
      if (!data || !session) return;
      const query = search.value.trim().toLowerCase();
      const count = host.clientWidth < 520 ? 3 : 6;
      for (const repo of data.repos) {
        const rows = repo.trees.filter(t => !query || [branch(t), ...t.agents.map(agentName)]
          .some(label => label.toLowerCase().includes(query)));
        if (!rows.length) continue;
        const group = node('section','wt-repo');
        const title = node('h3','', masked ? alias('Repo', repo.id) : repo.name);
        const base = masked ? 'Base' : repo.base || 'Base unknown';
        title.append(node('span','',base + '  ·  ' + rows.length));
        group.append(title);
        const top = rows.slice(0, count + (limits.get(repo.id) || 0));
        const chosen = rows.find(t => t.id === selected);
        if (chosen && !top.includes(chosen)) top.splice(count, 0, chosen);
        for (const t of top) {
          const row = node('div','wt-row');
          const active = selected === t.id;
          const pick = button('wt-pick', '', () => {
            selected = active ? null : t.id;
            render();
          });
          pick.dataset.wt = t.id;
          pick.setAttribute('aria-expanded', String(active));
          const tags = t.agents.map(a => (a.state === 'ask' ? '● Needs input · ' : '● ') + agentName(a));
          if (t.not_on_base) tags.push('Not on ' + base);
          if (t.not_on_base == null) tags.push('Unknown');
          pick.append(node('span','wt-branch',branch(t)),node('span','wt-tags',tags.join('  ·  ')));
          pick.classList.toggle('wt-ask', t.agents.some(a => a.state === 'ask'));
          row.append(pick);
          if (active) expand(row, t);
          group.append(row);
        }
        if (top.length < rows.length) {
          const more = button('wt-more', '+ ' + (rows.length - top.length) + ' more', () => {
            limits.set(repo.id, (limits.get(repo.id) || 0) + 20);
            render();
          });
          more.dataset.wt = repo.id;
          group.append(more);
        }
        list.append(group);
      }
      message.textContent = data.partial ? 'Some repositories unavailable' :
        list.childElementCount ? '' : query ? 'No matches' : 'No active repositories';
      if (focus) list.querySelector('[data-wt="' + focus + '"]')?.focus({preventScroll:true});
      pane.scrollTop = scroll;
    }
    async function refresh(signal) {
      try {
        const next = await read('', signal);
        if (signal.aborted) return;
        // Freeze the first ranking for this visit so a refresh cannot swap tap targets.
        for (const repo of next.repos) {
          for (const t of repo.trees) if (!order.has(t.id)) order.set(t.id, order.size);
          repo.trees.sort((a,b) => order.get(a.id) - order.get(b.id));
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
    return {sync, orbit:() => switchTo(false), get open() { return !pane.hidden; }};
  }
  return {mount};
})();
