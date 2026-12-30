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
      search.value = '';
      render();
    }
    const observer = new MutationObserver(mask);
    for (const root of new Set([document.documentElement, parentRoot])) {
      if (root) observer.observe(root, {attributes:true, attributeFilter:['data-demo','data-demo-sync']});
    }
    const agentName = a => masked(a.name);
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
    function expand(row, t) {
      const box = node('div', 'wt-detail');
      const facts = node('div', 'wt-facts', 'Checking…');
      box.append(node('strong', '', branch(t)), facts);
      box.append(node('div','wt-folder', masked(t.folder) + ' · ' + masked(t.head)));
      row.append(box);
      detail = new AbortController();
      const {signal} = detail;
      read('/detail?id=' + t.id, signal).then(d => {
        if (signal.aborted) return;
        if (jump && !fictional) for (const a of t.agents) {
          if (matches(d, a)) box.append(button('wt-agent', agentName(a) + ' ↗', e => openAgent(t, a, e.currentTarget)));
        }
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
        const title = node('h3','', masked(repo.name));
        const base = masked(repo.base || 'Base unknown');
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
          const needsInput = a => a.state === 'ask' || a.state === 'question';
          const tags = t.agents.map(a => (needsInput(a) ? '● Needs input · ' : '● ') + agentName(a));
          if (t.not_on_base) tags.push('Not on ' + base);
          if (t.not_on_base == null) tags.push('Unknown');
          pick.append(node('span','wt-branch',branch(t)),node('span','wt-tags',tags.join('  ·  ')));
          pick.classList.toggle('wt-ask', t.agents.some(needsInput));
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
