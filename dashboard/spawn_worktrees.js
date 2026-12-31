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
  `);
  const brands = new Map(Object.entries({claude:'anthropic.svg','claude-code':'anthropic.svg',
    codex:'openai.svg',gemini:'google.svg',antigravity:'google.svg',dsh:'dsh.svg',hermes:'hermes.png'}));
  function face(a, portrait) {
    const wrap = node('span'), img = node('img');
    wrap.className = 'tree-face';
    img.alt = a.name;
    img.onerror = () => img.replaceWith(node('small',a.name.slice(0,2)));
    img.src = portrait(a.name);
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
  window.OrrerySpawnWorktrees = {mount};
})();
