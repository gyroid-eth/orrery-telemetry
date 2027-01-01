// Both launchers import this module only after a destination offers checkouts.
(() => {
  const node = (tag, text = '') => {
    const el = document.createElement(tag);
    el.textContent = text;
    return el;
  };
  const button = (text, click) => {
    const el = node('button',text);
    el.type = 'button';
    el.onclick = click;
    return el;
  };
  const styles = node('style', `
    .launch-trees {font:14px/1.35 system-ui;color:var(--ink);container-type:inline-size}
    .launch-trees :is(button,input,select) {min-height:44px;width:100%;box-sizing:border-box;
      border:0;background:none;color:inherit;font:inherit;text-align:left;padding:0 8px;cursor:pointer}
    .launch-trees :is(input,select) {border:1px solid var(--hair);border-radius:8px;font-size:16px}
    .launch-trees button:is(:hover,[aria-pressed=true]) {background:var(--hair);border-radius:8px}
    .launch-trees button[aria-expanded] {height:44px;font-weight:600}
    .launch-trees .tree-list {max-height:min(31vh,290px);overflow:auto;overscroll-behavior:contain}
    .launch-trees .tree-row {display:flex;align-items:center;gap:10px;padding:7px 8px}
    .tree-row .tree-title {flex:1;min-width:0;display:flex;gap:6px;overflow-wrap:anywhere}
    .tree-row small,.launch-trees p {font-size:12px;color:var(--ink-dim,inherit)}
    .tree-row .tree-face {position:relative;flex:none;width:28px;height:28px}
    .tree-face img {width:28px;height:28px;border-radius:50%;object-fit:cover}
    .tree-face .tree-brand {position:absolute;right:-4px;bottom:-3px;width:14px;height:14px;background:white}
    @container (max-width:480px) {.tree-row .tree-title {flex-direction:column;gap:2px}}
    .launch-trees.compact {display:grid;gap:7px;min-width:0}
    .launch-trees.compact [hidden] {display:none!important}
    .launch-trees.compact .tree-head {display:flex;align-items:baseline;justify-content:space-between;gap:8px}
    .launch-trees.compact .tree-head strong {font-size:13px;font-weight:600}
    .launch-trees.compact .tree-head small {flex:none}
    .launch-trees.compact .tree-search {display:flex;align-items:center;gap:7px;min-width:0;padding:0 9px;
      border-radius:9px;background:color-mix(in srgb,var(--ink) 6%,var(--panel))}
    .launch-trees.compact .tree-search input {min-height:44px;padding:0;border:0;background:none;font-size:16px}
    .launch-trees.compact .tree-search :is(svg,.mobile-icon) {width:16px;height:16px;flex:none;color:var(--ink-dim)}
    .launch-trees.compact .tree-list {display:grid;grid-auto-rows:max-content;gap:2px;
      max-height:min(30dvh,238px);overflow:auto;overscroll-behavior:contain;scrollbar-width:thin}
    .launch-trees.compact .tree-row {width:100%;min-height:48px;border:0;border-radius:10px;
      background:transparent;text-align:left;cursor:pointer}
    .launch-trees.compact .tree-row[aria-pressed=true] {background:var(--control-active,var(--hair));
      box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--amber) 45%,var(--hair))}
    .launch-trees.compact .tree-row .tree-title {font-weight:600}
    .launch-trees.compact .tree-row .tree-title small {font-weight:400}
    .launch-trees.compact .tree-action {flex:none;color:var(--amber);font-size:13px;font-weight:600}
    .launch-trees.compact .tree-occupants {display:flex;flex-direction:column;align-items:flex-end;gap:1px;
      flex:none;max-width:34%;overflow-wrap:anywhere;text-align:right}
    .launch-trees.compact .tree-occupants small {font-size:11px;line-height:1.2}
    .launch-trees.compact .tree-direct {display:flex;align-items:center;gap:10px;min-height:48px;width:100%;
      padding:7px 9px;border:1px solid var(--hair);border-radius:10px;background:transparent;text-align:left;cursor:pointer}
    .launch-trees.compact .tree-direct[aria-pressed=true] {border-color:var(--amber);background:var(--control-active)}
    .launch-trees.compact .tree-direct-icon {display:grid;place-items:center;flex:none;width:30px;height:30px;
      border-radius:8px;background:color-mix(in srgb,var(--ink) 7%,var(--panel));font-size:15px}
    .launch-trees.compact .tree-direct-text {display:flex;flex-direction:column;min-width:0;gap:1px}
    .launch-trees.compact .tree-direct-text strong {font-size:13px;font-weight:600}
    .launch-trees.compact .tree-create {display:grid;gap:5px;padding-top:8px;border-top:1px solid var(--hair)}
    .launch-trees.compact .tree-create label {font-size:12px;color:var(--ink-dim)}
    .launch-trees.compact .tree-create select {min-height:44px;font-size:16px}
    .launch-trees.compact .tree-create-button {min-height:44px;padding:0 10px;border:1px solid var(--hair);
      border-radius:9px;font-weight:600;text-align:center;cursor:pointer}
    .launch-trees.compact .tree-create-button[aria-pressed=true] {border-color:var(--amber);background:var(--control-active)}
  `);
  const brands = new Map(Object.entries({claude:'anthropic.svg','claude-code':'anthropic.svg',
    codex:'openai.svg',gemini:'google.svg',antigravity:'google.svg',dsh:'dsh.svg',hermes:'hermes.png'}));
  function face(a, portrait) {
    const wrap = node('span'), img = node('img');
    wrap.className = 'tree-face';
    img.alt = a.name;
    img.onerror = () => img.replaceWith?.(node('small',a.name.slice(0,2)));
    if (typeof portrait === 'function') img.src = portrait(a.name);
    wrap.append(img);
    const asset = brands.get(a.provider) || brands.get(a.harness_kind) || brands.get(a.program);
    if (asset) {
      const mark = node('img');
      mark.className = 'tree-brand';
      mark.alt = a.provider || '';
      mark.src = '/assets/' + asset;
      wrap.append(mark);
    }
    return wrap;
  }

  function mount(after, data, {machine, portrait, select, resize, demo}) {
    if (!styles.isConnected) document.head.append(styles);
    const host = node('div'), panel = node('div'), list = node('div'), search = node('input');
    host.className = 'launch-trees';
    list.className = 'tree-list';
    search.type = 'search';
    search.placeholder = 'Search all worktrees';
    search.setAttribute('aria-label',search.placeholder);
    search.onkeydown = e => { if (e.key === 'Enter') e.preventDefault(); };
    const rows = data.choices.slice().sort((a,b) => Number(b.people.length>0)-Number(a.people.length>0)
      || b.updated-a.updated);
    const initial = rows.filter(r => r.people.length || (!r.merged && r.updated >= data.now-72*3600));
    const aliases = new Map(rows.map((row,i)=>[row,'Workspace '+(i+1)]));
    let lastDemo = Boolean(demo());
    let picked = null;
    function pick(row, create = false) {
      picked = row;
      const checkout = row && {repo:data.repo, mode:create?'create':'use', sha:row.sha, branch:row.branch,
        owners:create?[]:row.people.map(a => a.name+':'+a.revision)};
      select(row && {path:row.path,index:row.index,checkout,
        label:machine+' · '+(create?'Create':'Use')+' · '+(row.branch||'Detached')+' · '+row.sha.slice(0,8)});
      for (const b of panel.querySelectorAll('[aria-pressed]')) b.setAttribute('aria-pressed',String(b.row===picked));
    }
    function option(row, label, create) {
      const b = button(label, () => pick(row,create));
      b.row = row;
      b.setAttribute('aria-pressed',String(picked===row));
      return b;
    }
    function paint() {
      const masked = demo(), q = search.value.trim().toLowerCase();
      const matches = q ? rows.filter(r => (masked ? [aliases.get(r)] : [r.title,r.branch,...r.people.map(a=>a.name)])
        .some(s=>s.toLowerCase().includes(q))).sort((a,b)=>Number(a.merged)-Number(b.merged)) : initial;
      list.replaceChildren();
      for (const r of matches) {
        const b = option(r,''), title = node('span');
        b.className = 'tree-row';
        title.className = 'tree-title';
        title.append(node('span',masked?aliases.get(r):r.title),
          node('small',masked?'Branch':(r.branch||r.sha.slice(0,8))+' · '+machine+(r.merged?' · Merged':'')));
        b.append(title);
        if (!masked) for (const a of r.people.slice(0,2)) b.append(face(a,portrait));
        if (r.people.length) {
          const people = node('small','In use');
          if (!masked) people.append(node('br'),document.createTextNode(r.people.map(a=>a.name).join(', ')));
          people.style.cssText='max-width:25%;overflow-wrap:anywhere';
          b.append(people);
        }
        b.append(node('span',r.people.length?'Join':'Use'));
        list.append(b);
      }
      resize?.();
    }
    const toggle = button('', () => {
      panel.hidden = !panel.hidden;
      toggle.setAttribute('aria-expanded',String(!panel.hidden));
      toggle.textContent = 'Worktrees · '+initial.length+(panel.hidden?' ›':' ⌄');
      if (!panel.hidden) paint();
      resize?.();
    });
    panel.hidden = true;
    toggle.textContent = 'Worktrees · '+initial.length+' ›';
    toggle.setAttribute('aria-expanded','false');
    const reset = option(null,'This folder');
    panel.append(reset,search,list);
    search.oninput = paint;
    const source = rows.find(r=>r.path===data.source);
    const bases = rows.map(r=>({...r}));
    if (source && data.tip) bases.unshift({...source,branch:data.base,sha:data.tip});
    const change = node('select');
    change.setAttribute('aria-label','Change base');
    let create;
    function paintBase() {
      if (!data.create || !bases.length) return;
      const index = Math.max(0,change.selectedIndex);
      change.replaceChildren(...bases.map((r,i)=>new Option(demo()?'Base '+(i+1):
        (r.branch||'Detached')+' · '+r.sha.slice(0,8),i)));
      change.selectedIndex = index;
      const next = option(bases[index],'New from '+change.selectedOptions[0].textContent,true);
      next.style.overflowWrap = 'anywhere';
      if (create) create.replaceWith(next);
      else {
        change.hidden = true;
        panel.append(next,button('Change base',()=>{change.hidden=!change.hidden;resize?.();}),change,
          node('p','Only committed changes are included.'));
      }
      create = next;
    }
    change.onchange = () => {paintBase();pick(bases[change.selectedIndex],true);};
    paintBase();
    host.append(toggle,panel);
    after.after(host);
    resize?.();
    return {remove:()=>host.remove(), refresh:()=>{
      if (lastDemo !== Boolean(demo())) {
        lastDemo = Boolean(demo());
        search.value = '';
        list.replaceChildren();
      }
      paintBase();
      if (!panel.hidden) paint();
    }};
  }
  function mountCompact(host, data, {machine, portrait, select, resize, demo, initialChoice, initialMode}) {
    if (!styles.isConnected && typeof document.head?.append === 'function') document.head.append(styles);
    host?.replaceChildren?.();
    const root = node('section');
    root.className = 'launch-trees compact';
    root.setAttribute('aria-label','Branches and worktrees');
    const rows = (data.choices || []).slice().sort((a,b) => Number((b.people||[]).length>0)-Number((a.people||[]).length>0)
      || b.updated-a.updated);
    const initial = rows.filter(r => (r.people||[]).length || (!r.merged && r.updated >= data.now-72*3600));
    const aliases = new Map(rows.map((row,i)=>[row,'Workspace '+(i+1)]));
    const sourcePath = String(data.source || '').replace(/\/+$/,'');
    const viewedRow = rows.find(r => String(r.path || '').replace(/\/+$/,'') === sourcePath);
    let lastDemo = Boolean(demo());
    let mode = initialMode === 'create' || initialMode === 'join' ? initialMode : 'direct';
    let viewMode = initialMode === 'create' ? 'create' : initialMode === 'join' ? 'join' : 'all';
    let picked = null, pickedCreate = false;
    let userScrolled = false, ownScrollTop = null, scroller = null;
    const head = node('div'), title = node('strong','Switch worktree');
    const count = node('small', rows.length + (rows.length === 1 ? ' worktree' : ' worktrees'));
    head.className = 'tree-head';
    head.append(title, count);
    const direct = node('button');
    direct.type = 'button';
    direct.className = 'tree-direct';
    const directIcon = node('span','⌂'), directText = node('span');
    directIcon.className = 'tree-direct-icon';
    directText.className = 'tree-direct-text';
    direct.append(directIcon, directText);
    const searchLabel = node('label'), search = node('input');
    searchLabel.className = 'tree-search';
    search.type = 'search';
    search.placeholder = 'Search branches or worktrees';
    search.setAttribute('aria-label',search.placeholder);
    search.onkeydown = e => { if (e.key === 'Enter') e.preventDefault(); };
    searchLabel.append(node('span','⌕'),search);
    const list = node('div');
    list.className = 'tree-list';
    let creating = node('button');
    creating.type = 'button';
    creating.className = 'tree-create-button';
    let baseSelect = null, bases = [], createSection = null;
    function paintBase() {
      if (!data.create || !bases.length) {
        creating.hidden = true;
        return;
      }
      creating.hidden = false;
      const index = Math.max(0, baseSelect ? baseSelect.selectedIndex : 0);
      baseSelect.replaceChildren(...bases.map((r,i)=>new Option(demo() ? 'Base '+(i+1) :
        (r.branch || 'Detached')+' · '+r.sha.slice(0,8), i)));
      baseSelect.selectedIndex = index;
      const selected = baseSelect.selectedOptions?.[0]?.textContent
        ?? baseSelect.options?.[index]?.textContent ?? '';
      creating.textContent = 'New from '+selected;
    }
    if (data.create) {
      bases = (data.choices || []).map(r=>({...r}));
      const source = rows.find(r=>r.path===data.source);
      if (source && data.tip) bases.unshift({...source,branch:data.base,sha:data.tip});
      if (bases.length) {
        const section = createSection = node('div'), label = node('label','Base branch');
        section.className = 'tree-create';
        baseSelect = node('select');
        baseSelect.setAttribute('aria-label','Base branch');
        label.htmlFor = 'spawn-tree-base';
        baseSelect.id = 'spawn-tree-base';
        baseSelect.onchange = () => {
          paintBase();
          if (pickedCreate) pick(bases[Math.max(0, baseSelect.selectedIndex)], true);
        };
        creating.onclick = () => pick(bases[Math.max(0,baseSelect.selectedIndex)], true);
        section.append(label, baseSelect, creating, node('p','Only committed changes are included.'));
        root.append(head, direct, searchLabel, list, section);
      } else root.append(head, direct, searchLabel, list);
    } else root.append(head, direct, searchLabel, list);
    function pick(row, create = false) {
      picked = row;
      pickedCreate = Boolean(row && create);
      mode = !row ? 'direct' : create ? 'create' : 'join';
      const checkout = row && {repo:data.repo, mode:create?'create':'use', sha:row.sha, branch:row.branch,
        owners:create?[]:(row.people||[]).map(a => a.name+':'+a.revision)};
      select(row && {path:row.path,index:row.index,checkout,
        label:machine+' · '+(create?'Create':'Use')+' · '+(row.branch||'Detached')+' · '+row.sha.slice(0,8)});
      paint();
    }
    direct.onclick = () => pick(null);
    function paintDirect() {
      const masked = demo();
      const occupants = !masked && viewedRow ? (viewedRow.people || []).map(a => a.name).filter(Boolean) : [];
      direct.setAttribute('aria-pressed', String(picked === null && mode === 'direct'));
      directText.replaceChildren(node('strong', masked ? 'Workspace' : 'Use this directory'),
        node('small', masked ? 'Direct'
          : occupants.length ? 'Direct · In use by ' + occupants.join(', ')
            : 'Direct · launch in this repo folder'));
    }
    function applyViewMode() {
      const canCreate = Boolean(data.create && bases.length);
      const hideBrowse = viewMode === 'create' && canCreate;
      const hideCreate = viewMode === 'join' || !canCreate;
      if (hideBrowse && search.value) search.value = '';
      searchLabel.hidden = hideBrowse;
      list.hidden = hideBrowse;
      if (createSection) createSection.hidden = hideCreate;
      if (typeof document !== 'undefined') {
        const active = document.activeElement;
        if (hideBrowse && active === search) {
          search.blur?.();
          (baseSelect || creating || direct)?.focus?.({preventScroll:true});
        }
        if (hideCreate && (active === baseSelect || active === creating)) {
          active.blur?.();
          (search && !hideBrowse ? search : direct)?.focus?.({preventScroll:true});
        }
      }
    }
    function setScrollerTop(top) {
      if (!scroller) return;
      const before = scroller.scrollTop;
      scroller.scrollTop = top;
      if (scroller.scrollTop !== before) ownScrollTop = scroller.scrollTop;
    }
    function handleScrollerScroll() {
      if (!scroller) return;
      if (ownScrollTop !== null && Math.abs(scroller.scrollTop - ownScrollTop) <= .5) return;
      userScrolled = true;
    }
    function revealView() {
      if (viewMode === 'all' || userScrolled) return;
      const inner = scroller;
      if (!inner || typeof inner.getBoundingClientRect !== 'function') return;
      const bounds = inner.getBoundingClientRect();
      const createView = viewMode === 'create' && Boolean(data.create && bases.length);
      let target = createView ? direct : searchLabel;
      if (!createView && typeof direct.getBoundingClientRect === 'function'
          && typeof list.querySelector === 'function') {
        const firstRow = list.querySelector('.tree-row');
        if (firstRow && typeof firstRow.getBoundingClientRect === 'function') {
          const needed = firstRow.getBoundingClientRect().bottom
            - direct.getBoundingClientRect().top;
          if (needed <= bounds.height - 4) target = direct;
        }
      }
      if (typeof target.getBoundingClientRect !== 'function') return;
      const top = target.getBoundingClientRect().top - bounds.top - 2;
      if (Math.abs(top) > .5) setScrollerTop(inner.scrollTop + top);
    }
    function paint() {
      applyViewMode();
      const masked = demo(), q = search.value.trim().toLowerCase();
      const matches = q ? rows.filter(r => (masked ? [aliases.get(r)] : [r.title,r.branch,...(r.people||[]).map(a=>a.name)])
        .some(s=>String(s||'').toLowerCase().includes(q))).sort((a,b)=>Number(a.merged)-Number(b.merged)) : initial;
      paintDirect();
      paintBase();
      creating.setAttribute('aria-pressed', String(pickedCreate));
      list.replaceChildren();
      for (const r of matches) {
        const b = node('button'), main = node('span'), action = node('span');
        b.type = 'button';
        b.className = 'tree-row';
        b.setAttribute('aria-pressed', String(picked === r && !pickedCreate));
        main.className = 'tree-title';
        main.append(node('span',masked?aliases.get(r):r.title),
          node('small',masked?'Branch':(r.branch||r.sha.slice(0,8))+' · '+machine+(r.merged?' · Merged':'')));
        b.append(main);
        if (!masked) for (const a of (r.people||[]).slice(0,2)) b.append(face(a,portrait));
        if ((r.people||[]).length) {
          const people = node('span');
          people.className = 'tree-occupants';
          people.append(node('span','In use' + (masked ? '' : ' · '+r.people.length)));
          if (!masked) people.append(node('small',r.people.map(a=>a.name).join(', ')));
          b.append(people);
        }
        action.className = 'tree-action';
        action.textContent = (r.people||[]).length ? 'Join' : 'Use';
        b.append(action);
        b.onclick = () => pick(r);
        list.append(b);
      }
      if (!list.childElementCount) list.append(node('p', q ? 'No matching worktrees.' : 'No worktrees shown.'));
      resize?.();
    }
    search.oninput = () => {
      paint();
      const inner = scroller;
      if (!inner || typeof inner.getBoundingClientRect !== 'function'
          || typeof searchLabel.getBoundingClientRect !== 'function') return;
      const bounds = inner.getBoundingClientRect();
      const label = searchLabel.getBoundingClientRect();
      const delta = label.top - bounds.top;
      if (Math.abs(delta) > .5) setScrollerTop(inner.scrollTop + delta);
    };
    host?.append?.(root);
    scroller = root.closest?.('.spawn-folder-inner') || null;
    scroller?.addEventListener?.('scroll', handleScrollerScroll, {passive:true});
    const picker = root.closest?.('.spawn-folder-picker');
    let revealTimer = null;
    const scheduleReveal = () => {
      if (revealTimer) clearTimeout(revealTimer);
      revealTimer = setTimeout(() => { revealTimer = null; revealView(); }, 320);
    };
    const settleReveal = event => {
      if (event.propertyName && event.propertyName !== 'grid-template-rows') return;
      if (revealTimer) { clearTimeout(revealTimer); revealTimer = null; }
      revealView();
    };
    picker?.addEventListener?.('transitionend', settleReveal);
    paintBase();
    if (initialChoice) {
      let matched = false;
      const checkout = initialChoice.checkout || {};
      if (checkout.mode === 'create') {
        const index = bases.findIndex(row => row.branch === checkout.branch && row.sha === checkout.sha);
        if (index >= 0 && baseSelect) {
          baseSelect.selectedIndex = index;
          picked = bases[index];
          pickedCreate = true;
          mode = 'create';
          viewMode = 'create';
          matched = true;
        }
      } else if (checkout.mode === 'use') {
        const row = rows.find(item => item.path === initialChoice.path)
          || rows.find(item => item.branch === checkout.branch && item.sha === checkout.sha);
        if (row) {
          picked = row;
          pickedCreate = false;
          mode = 'join';
          viewMode = 'join';
          matched = true;
        }
      }
      if (matched) pick(picked, pickedCreate);
      else if (checkout.mode === 'create' && !data.create) {
        picked = null;
        pickedCreate = false;
        mode = 'create';
        paint();
      } else pick(null);
    } else if (mode === 'create' && data.create && bases.length && baseSelect) {
      baseSelect.selectedIndex = 0;
      pick(bases[0], true);
    } else paint();
    resize?.();
    revealView();
    scheduleReveal();
    return {
      remove: () => {
        if (revealTimer) clearTimeout(revealTimer);
        picker?.removeEventListener?.('transitionend', settleReveal);
        scroller?.removeEventListener?.('scroll', handleScrollerScroll);
        host?.replaceChildren?.();
        root.remove?.();
      },
      refresh: () => {
        if (lastDemo !== Boolean(demo())) {
          lastDemo = Boolean(demo());
          search.value = '';
        }
        paint();
      },
      focusMode: target => {
        if (target === 'create') (baseSelect || creating)?.focus?.({preventScroll:true});
        else if (target === 'join') search.focus?.({preventScroll:true});
        else direct.focus?.({preventScroll:true});
      },
      revealView,
      enterCreateMode: () => {
        if (!data.create || !bases.length) return false;
        viewMode = 'create';
        userScrolled = false;
        ownScrollTop = null;
        if (picked && pickedCreate) {
          mode = 'create';
          paint();
          revealView();
          return true;
        }
        if (baseSelect) baseSelect.selectedIndex = 0;
        pick(bases[0], true);
        revealView();
        return true;
      },
      enterJoinMode: () => {
        viewMode = 'join';
        userScrolled = false;
        ownScrollTop = null;
        if (picked && !pickedCreate) {
          mode = 'join';
          paint();
          revealView();
          return true;
        }
        picked = null;
        pickedCreate = false;
        mode = 'join';
        select(null);
        paint();
        revealView();
        return true;
      },
      search,
    };
  }
  window.OrrerySpawnWorktrees = {mount, mountCompact};
})();
