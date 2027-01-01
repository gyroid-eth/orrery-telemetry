(() => {
  'use strict';
  if (location.pathname === '/reader-pane') return;
  const $ = id => document.getElementById(id);
  const entry = $('mobile-new-agent'), sheet = $('spawn-sheet'), title = $('spawn-title');
  const editor = $('spawn-editor'), review = $('spawn-review'), result = $('spawn-result'), notice = $('spawn-notice');
  const task = $('spawn-task'), role = $('spawn-role'), harness = $('spawn-harness');
  const providerTabs = $('spawn-provider-tabs'), modelSearch = $('spawn-model-search'), modelList = $('spawn-model-list');
  const modelNotice = $('spawn-model-notice'), modelEmpty = $('spawn-model-empty');
  const directory = $('spawn-directory'), effort = $('spawn-effort'), reviewButton = $('spawn-review-button');
  const folderChip = $('spawn-folder-chip'), folderName = $('spawn-folder-name'), folderQuick = $('spawn-folder-quick');
  const folderPicker = $('spawn-folder-picker'), folderSearch = $('spawn-folder-search');
  const folderRoots = $('spawn-folder-roots'), folderCrumbs = $('spawn-folder-crumbs'), folderList = $('spawn-folder-list');
  const folderStatus = $('spawn-folder-status'), folderUse = $('spawn-folder-use'), folderRetry = $('spawn-folder-retry');
  const folderLocations = $('spawn-folder-locations'), folderTrail = $('spawn-folder-trail');
  const folderSearchField = $('spawn-folder-search-field');
  const worktreeToggle = $('spawn-worktree-toggle');
  const worktreeNew = $('spawn-worktree-new'), worktreeJoin = $('spawn-worktree-join');
  const worktreeNote = $('spawn-worktree-note');
  const worktreeCreateReason = $('spawn-worktree-create-reason');
  const worktreePanel = $('spawn-worktree-panel');
  const switchFoot = $('spawn-switch'), switchUse = $('spawn-switch-use');
  const settings = $('spawn-settings'), modelChip = $('spawn-model-chip');
  const modelName = $('spawn-model-name'), effortMark = $('spawn-model-effort');
  const computer = $('spawn-computer'), browser = $('spawn-browser');
  const computerTool = computer.closest('.spawn-tool');
  const browserTool = browser.closest('.spawn-tool');
  const computerMenu = $('spawn-computer-menu');
  const browserMenu = $('spawn-browser-menu');
  const egoReason = $('spawn-ego-reason');
  const machineRow = $('spawn-machines');
  const computerLabels = {off:'Off', view:'View', control:'Control'};
  const browserLabels = {off:'Off', temporary:'Temporary Chrome', personal:'My Browser', ego:'ego lite'};
  const personalBrowserNames = {chrome:'Google Chrome', brave:'Brave Browser', edge:'Microsoft Edge'};
  let computerMode = 'off';
  let browserMode = 'off';
  let browserAuth = '';
  let browserChosen = false;
  function modeChoices(menu, control, labels, select) {
    return Object.entries(labels).map(([mode, label]) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = label;
      button.onclick = () => {
        select(mode);
        menu.hidePopover();
        control.focus({preventScroll:true});
      };
      menu.append(button);
      return [mode, button];
    });
  }
  const computerChoices = modeChoices(computerMenu, computer, computerLabels, mode => {
    computerMode = mode;
    syncComputer(chosenRoute());
  });
  const browserChoices = Object.entries(browserLabels).map(([mode, label]) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    button.onclick = () => {
      browserMode = mode;
      browserChosen = true;
      if (mode === 'ego') {
        if (!browserAuth && selectedModel()?.provider === 'opencode-go' && egoAuthAvailable('public')) {
          browserAuth = 'public';
        }
        syncBrowser(chosenRoute());
        canReview();
        return;
      }
      browserAuth = '';
      browserMenu.hidePopover();
      browser.focus({preventScroll:true});
      syncBrowser(chosenRoute());
      canReview();
    };
    browserMenu.append(button);
    return [mode, button];
  });
  const egoAuth = $('spawn-ego-auth');
  if (egoAuth) browserMenu.append(egoAuth);
  for (const button of egoAuth?.querySelectorAll('[data-ego-auth]') || []) {
    button.onclick = () => {
      if (!egoAuthAvailable(button.dataset.egoAuth)) return;
      browserAuth = button.dataset.egoAuth;
      paintEgoAuth();
      canReview();
    };
  }
  function egoAuthAvailable(auth) {
    const profiles = catalog?.browser_ego_profiles;
    return Boolean(auth) && (!profiles || profiles[auth] === true);
  }
  function paintEgoAuth() {
    if (!egoAuth) return;
    if (!egoAuthAvailable(browserAuth)) browserAuth = '';
    egoAuth.hidden = browserMode !== 'ego';
    for (const button of egoAuth.querySelectorAll('[data-ego-auth]')) {
      const auth = button.dataset.egoAuth;
      const selected = auth === browserAuth;
      button.disabled = !egoAuthAvailable(auth);
      button.setAttribute('aria-pressed', String(selected));
      button.style.background = selected ? 'var(--control-active)' : '';
      button.style.boxShadow = selected ? 'inset 0 0 0 1px var(--amber)' : '';
      const label = button.querySelector('b');
      if (label) {
        if (button.dataset.label === undefined) button.dataset.label = label.textContent;
        label.textContent = button.dataset.label + (selected ? ' ✓' : '');
      }
      const hint = button.querySelector('small');
      if (hint) {
        if (hint.dataset.defaultText === undefined) hint.dataset.defaultText = hint.textContent;
        hint.textContent = !button.disabled ? hint.dataset.defaultText
          : auth === 'public' ? 'Set public profile in Settings'
          : catalog.browser_ego_profiles.login_count > 1 ? 'Multiple profiles — use Desktop'
          : 'Configure a login profile in Settings';
      }
    }
  }
  const mobileControls = window.OrrerySpawnControls;
  const selects = new Map([
    [harness, mobileControls?.mountDropdown(harness, {inline:true})],
  ]);
  const effortRange = $('spawn-effort-range'), effortControl = $('spawn-effort-control');
  const tools = $('spawn-tools');
  const scrubber = mobileControls?.mountScrubber(effortRange, {
    output: $('spawn-effort-value'),
    formatValue: index => effort.options[index]?.label,
  });
  if (scrubber) {
    effort.hidden = true;
    effortControl.hidden = false;
    effortRange.addEventListener('input', () => {
      effort.selectedIndex = effortRange.valueAsNumber;
      canReview();
    });
  }
  const toggleMotion = [computer, browser].map(button => mobileControls?.mountToggle(button));

  function syncEffort() {
    if (!scrubber) return;
    effortRange.max = Math.max(0, effort.length - 1);
    effortRange.value = Math.max(0, effort.selectedIndex);
    effortRange.disabled = effort.length < 2;
    scrubber.sync();
  }

  function dismissToolHelp() {
    for (const tool of tools.children) delete tool.dataset.hint;
  }

  const receiptKey = 'orrery-mobile-launch-receipt';
  const receiptMachineKey = 'orrery-mobile-launch-machine';
  const providerIcons = new Map([['claude', 'anthropic'], ['codex', 'openai'], ['gemini', 'google'],
    ['opencode-go', 'opencode-go-dark'], ['deepseek', 'deepseek']]);
  const harnessLogos = new Map([['claude-code','anthropic.svg'], ['codex','openai.svg'],
    ['antigravity','google.svg'], ['dsh','dsh.svg'], ['hermes','hermes.png']]);
  const providerOrder = [...providerIcons.keys()];
  const failureReasons = new Map([
    ['unsupported_tools', 'Turn off optional tools or choose another harness.'],
    ['browser_setup', 'Check Browser settings on your computer or turn off Browser.'],
    ['model_unavailable', 'Choose another model or harness.'],
    ['launch_directory', 'Choose another launch folder.'],
    ['workspace_not_allowed', 'This connection cannot launch in that folder. Choose an allowed workspace.'],
    ['check_graph', 'Check the graph before trying again.'],
  ]);
  const failureStages = new Map([
    ['settings', 'Launch settings'],
    ['registration', 'Registration'],
    ['checkout', 'Worktree checkout'],
    ['workspace', 'Working folder'],
    ['startup', 'Agent start'],
    ['launcher', 'Launcher'],
  ]);
  const modelGroups = new Map();
  const folderChoices = new Map();
  let modelIndex = -1;
  let catalog, route, selection, receipt = '', submitting = false, timer = 0, catalogRequest;
  window.orreryLaunching = () => submitting;
  let folderBrowse, folderMatches, folderRequest, folderTimer, folderRetryAction;
  let folderRootsOpen = false;
  let picking = null;
  let pickerProvider = '';
  let machines = [], machineSlug = '', launchMachine = '', lastResult = null;
  let treeReselect = false;

  try {
    const saved = sessionStorage.getItem(receiptKey);
    if (/^[a-f0-9]{32}$/.test(saved || '')) {
      receipt = saved;
      launchMachine = sessionStorage.getItem(receiptMachineKey) || '';
    }
  } catch (_) {}

  function saveReceipt(value, machine = machineSlug) {
    receipt = value;
    launchMachine = value ? machine : '';
    try {
      if (value) {
        sessionStorage.setItem(receiptKey, value);
        if (machine) sessionStorage.setItem(receiptMachineKey, machine);
        else sessionStorage.removeItem(receiptMachineKey);
      } else {
        sessionStorage.removeItem(receiptKey);
        sessionStorage.removeItem(receiptMachineKey);
      }
    } catch (_) {}
  }

  function machinePrefix(slug) {
    return slug ? '/view/peer-relay/' + encodeURIComponent(slug) + '/view/spawn' : '/view/spawn';
  }

  function machineEntry(slug) {
    return slug ? machines.find(item => item.slug === slug) : machines.find(item => item.isLocal);
  }

  function machineName(slug) {
    return machineEntry(slug)?.name || '';
  }

  // Machine colour carries the identity; shape glyphs are not shown here.
  // A machine that declares a chosen emoji still shows that emoji.
  function machineText(item) {
    const badge = document.createElement('span');
    badge.className = 'machine-badge';
    if (item?.color) {
      badge.style.setProperty('--machine-color', item.color);
      badge.style.color = item.color;
    }
    const emoji = item?.emoji || (item?.glyph_id === 'emoji' ? item.glyph : '');
    if (emoji) {
      const mark = document.createElement('span');
      mark.className = 'machine-badge-emoji';
      mark.textContent = emoji;
      badge.append(mark);
    }
    const name = document.createElement('span');
    name.className = 'machine-badge-name';
    name.textContent = item?.name || '';
    badge.append(name);
    return badge;
  }

  function readMachines() {
    return fetch('/view/peer-snapshot', {credentials:'same-origin', cache:'no-store', referrerPolicy:'no-referrer'})
      .then(response => response.ok ? response.json() : null)
      .then(snapshot => {
        const list = snapshot?.configured === true && Array.isArray(snapshot.machines) ? snapshot.machines : [];
        machines = list.filter(item => item && typeof item.slug === 'string' && item.slug
          && item.shareable !== false).map(item => ({
            ...item, name:item.name || item.slug, isLocal:item.isLocal === true,
            usable:item.connection?.state !== 'offline',
            reason:item.connection?.label || '',
          }));
        paintMachines();
      })
      .catch(() => { machines = []; paintMachines(); });
  }

  function paintMachines() {
    const trigger = $('rail-machine');
    trigger.hidden = machines.length < 2;
    const current = machines.find(item => item.isLocal ? !machineSlug : item.slug === machineSlug);
    trigger.textContent = current?.name || 'Machine';
    trigger.title = 'Machine · ' + trigger.textContent;
    machineRow.replaceChildren(...machines.map(item => {
      const slug = item.isLocal ? '' : item.slug;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'spawn-machine';
      button.dataset.machineSlug = slug;
      button.title = item.usable ? item.name : item.name + ' — ' + (item.reason || 'Unavailable');
      button.setAttribute('role', 'radio');
      button.setAttribute('aria-label', button.title);
      button.setAttribute('aria-checked', String(slug === machineSlug));
      button.setAttribute('aria-disabled', String(!item.usable));
      if (item.usable) button.onclick = () => {
        machineRow.hidePopover();
        chooseMachine(slug);
      };
      button.append(machineText(item));
      return button;
    }));
    if (machineSlug && !machineEntry(machineSlug)) machineSlug = '';
    if (!result.hidden && lastResult && !['launching', 'submitting'].includes(lastResult.state)) paintResult(lastResult, true);
  }

  function positionMachineRow() {
    const trigger = $('rail-machine');
    if (!trigger || !machineRow || typeof machineRow.matches !== 'function' ||
        typeof machineRow.getBoundingClientRect !== 'function' ||
        typeof machineRow.style?.setProperty !== 'function' ||
        !machineRow.matches(':popover-open')) return;
    const anchor = trigger.getBoundingClientRect?.();
    if (!anchor) return;
    const viewport = window.visualViewport;
    const edgeLeft = viewport?.offsetLeft ?? 0;
    const edgeTop = viewport?.offsetTop ?? 0;
    const viewportWidth = viewport?.width ?? window.innerWidth;
    const viewportHeight = viewport?.height ?? window.innerHeight;
    const edgeRight = edgeLeft + viewportWidth;
    const edgeBottom = edgeTop + viewportHeight;
    const margin = 8, gap = 6;
    const maxWidth = Math.max(0, viewportWidth - margin * 2);
    const maxHeight = Math.max(0, viewportHeight - margin * 2);
    const style = machineRow.style;
    style.setProperty('max-width', maxWidth + 'px');
    style.setProperty('max-height', maxHeight + 'px');
    let menu = machineRow.getBoundingClientRect();
    const aboveRoom = Math.max(0, anchor.top - gap - (edgeTop + margin));
    if (menu.height > aboveRoom) {
      style.setProperty('max-height', Math.min(maxHeight, aboveRoom) + 'px');
      menu = machineRow.getBoundingClientRect();
    }
    const width = Math.min(menu.width, maxWidth);
    const left = Math.max(edgeLeft + margin, Math.min(
      anchor.left + (anchor.width - width) / 2, edgeRight - margin - width));
    const top = Math.max(edgeTop + margin, Math.min(
      anchor.top - menu.height - gap, edgeBottom - margin - menu.height));
    style.setProperty('left', left + 'px');
    style.setProperty('top', top + 'px');
    style.setProperty('right', 'auto');
    style.setProperty('bottom', 'auto');
  }

  function chooseMachine(slug) {
    if (slug === machineSlug) return;
    machineSlug = slug;
    catalog = undefined;
    modelIndex = -1;
    selection = null;
    resetTrees();
    launchTree = null;
    treeReselect = false;
    paintWorktreeNote();
    folderChoices.clear();
    folderBrowse = folderMatches = null;
    closeFolderPicker();
    paintMachines();
    loadCatalog();
  }

  function show(view, message = '') {
    if (view !== 'editor') stopTaskVoice();
    editor.hidden = view !== 'editor';
    review.hidden = view !== 'review';
    result.hidden = view !== 'result';
    notice.hidden = !message;
    notice.textContent = message;
    title.textContent = view === 'review' ? 'Review launch' : 'New agent';
    if (view === 'editor') {
      canReview();
    } else {
      closeFolderPicker();
      if (computerMenu.matches(':popover-open')) computerMenu.hidePopover();
      if (browserMenu.matches(':popover-open')) browserMenu.hidePopover();
      if (machineRow?.matches?.(':popover-open')) machineRow.hidePopover?.();
      if (settings.open && !picking) settings.close();
      for (const control of selects.values()) control?.close();
      dismissToolHelp();
    }
  }

  async function request(path, options = {}) {
    const response = await fetch(path, {
      credentials:'same-origin', cache:'no-store', referrerPolicy:'no-referrer', ...options,
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'launch_unavailable');
    return data;
  }

  function fill(select, choices) {
    const options = choices.map(([value, label]) => new Option(label, value));
    select.replaceChildren(...options);
  }

  function effortLabel(value) {
    return value ? value.charAt(0).toUpperCase() + value.slice(1) : 'Default';
  }

  const selectedModel = () => catalog?.models[modelIndex];
  const providerFor = item => item.locality === 'local' ? 'local' : item.provider;
  const modelLabel = item => (item.label || item.model) + (Number.isInteger(item.url_index) ? ' (URL ' + (item.url_index + 1) + ')' : '');
  const modelSource = item => providerFor(item) === 'local' && item.provider !== 'local' ? item.provider_label : '';

  function modelGeneration(id) {
    const gpt = id.match(/^gpt-(\d+(?:\.\d+)*)-([a-z][a-z0-9-]*)$/);
    if (gpt) return ['gpt-' + gpt[2], gpt[1].split('.').map(Number)];
    // Claude supports both ID layouts. A dated snapshot shares its generation.
    const familyFirst = id.match(/^claude-([a-z][a-z0-9]*)-(\d+(?:[.-]\d+)*?)(?:-\d{8})?$/);
    if (familyFirst) return ['claude-' + familyFirst[1], familyFirst[2].split(/[.-]/).map(Number)];
    const versionFirst = id.match(/^claude-(\d+(?:[.-]\d+)*)-([a-z][a-z0-9]*)(?:-\d{8})?$/);
    if (versionFirst) return ['claude-' + versionFirst[2], versionFirst[1].split(/[.-]/).map(Number)];
    return [];
  }

  function compareGenerations(left, right) {
    for (let i = 0; i < Math.max(left.length, right.length); i++) {
      const difference = (left[i] ?? 0) - (right[i] ?? 0);
      if (difference) return difference;
    }
    return 0;
  }

  function buildModelGroups() {
    modelGroups.clear();
    for (const [index, item] of catalog.models.entries()) {
      const key = providerFor(item);
      if (!modelGroups.has(key)) modelGroups.set(key, {
        label:key === 'local' ? 'Local' : item.provider_label, entries:[], current:[], older:[],
      });
      const group = modelGroups.get(key);
      if (key === 'local' || key === 'opencode-go') {
        group.current.push(index);
        continue;
      }
      const [family, version] = modelGeneration(item.model);
      group.entries.push({index, family, version});
    }
    for (const group of modelGroups.values()) {
      const newest = new Map();
      for (const {family, version} of group.entries) {
        if (family && (!newest.has(family) || compareGenerations(version, newest.get(family)) > 0)) {
          newest.set(family, version);
        }
      }
      for (const {index, family, version} of group.entries) {
        const older = catalog.models[index].overflow === true
          || (family && compareGenerations(version, newest.get(family)) < 0);
        (older ? group.older : group.current).push(index);
      }
    }
  }

  function defaultModelFor(group) {
    const choices = group.current.length ? group.current : group.older;
    const preferred = choices.find(index => catalog.models[index].default);
    if (preferred !== undefined) return preferred;
    const family = group.entries.find(({index}) => catalog.models[index].default)?.family;
    const replacement = family && group.entries.find(entry =>
      entry.family === family && group.current.includes(entry.index));
    return replacement?.index ?? choices[0];
  }

  function matchCurrentModel(group) {
    const raw = typeof picking?.model === 'string' ? picking.model.trim() : '';
    const wanted = raw.toLowerCase();
    if (!wanted || !modelGroups.has(picking?.family)) return undefined;
    const indices = [...group.current, ...group.older];
    const exact = indices.find(index => catalog.models[index].model === raw)
      ?? indices.find(index => {
        const item = catalog.models[index];
        return item.model.toLowerCase() === wanted || item.label?.toLowerCase() === wanted;
      });
    if (exact !== undefined) return exact;
    return indices.find(index => {
      const item = catalog.models[index];
      const base = item.label?.replace(/ \(per-effort\)$/, '').toLowerCase();
      const prefix = base + '-';
      return base && wanted.startsWith(prefix)
        && item.harnesses.some(route => route.efforts?.some(level => level.toLowerCase() === wanted.slice(prefix.length)));
    });
  }

  const modelLoads = window.OrreryModelLoad?.list(modelList, () => request('/view/model-load'));
  function renderModels() {
    const selected = selectedModel();
    const group = modelGroups.get(selected ? providerFor(selected) : pickerProvider);
    if (!group) {
      modelList.replaceChildren();
      modelList.setAttribute('aria-label', 'Models');
      modelEmpty.hidden = false;
      return;
    }
    const query = modelSearch.value.trim().toLowerCase();
    const list = document.createDocumentFragment();
    const overflow = !query && group.older.length ? document.createElement('details') : null;
    if (overflow) {
      overflow.className = 'spawn-model-overflow';
      overflow.open = group.older.includes(modelIndex);
      if (picking) overflow.addEventListener('toggle', () => paintSwitchChoice(chosenRoute(), selectedModel()));
      const summary = document.createElement('summary');
      summary.textContent = `More models (${group.older.length})`;
      overflow.append(summary);
    }
    for (const [position, index] of [...group.current, ...group.older].entries()) {
      const item = catalog.models[index], name = modelLabel(item), source = modelSource(item);
      if (query && !`${name} ${item.model} ${source}`.toLowerCase().includes(query)) continue;
      const row = document.createElement('label');
      row.className = 'spawn-model-choice';
      row.title = source ? `${name} — ${source}` : name;
      const input = document.createElement('input');
      input.type = 'radio';
      input.name = 'spawn-model-choice';
      input.value = String(index);
      input.checked = index === modelIndex;
      input.addEventListener('change', () => {
        modelIndex = index;
        updateModel();
      });
      const label = document.createElement('span');
      label.className = 'spawn-model-label';
      label.textContent = name;
      row.append(input, label);
      if (source) {
        const detail = document.createElement('span');
        detail.className = 'spawn-model-source';
        detail.textContent = source;
        row.append(detail);
      }
      if (item.locality === 'local' && !catalog.machine && Number.isInteger(item.url_index)) {
        row.dataset.load = JSON.stringify([item.provider, item.url_index, item.model]);
        row.dataset.unloaded = item.unloaded ? '1' : '';
      }
      const target = overflow && position >= group.current.length ? overflow : list;
      target.append(row);
    }
    if (overflow) list.append(overflow);
    modelList.setAttribute('aria-label', group.label + ' models');
    modelEmpty.hidden = list.childElementCount !== 0;
    modelList.replaceChildren(list);
    modelList.scrollTop = 0;
    modelLoads?.paint();
  }

  function renderProviders() {
    const order = [...providerOrder.filter(key => modelGroups.has(key)),
      ...[...modelGroups.keys()].filter(key => key !== 'local' && !providerOrder.includes(key))];
    if (modelGroups.has('local')) order.push('local');
    const current = selectedModel() ? providerFor(selectedModel()) : pickerProvider;
    const fragment = document.createDocumentFragment();
    for (const key of order) {
      const group = modelGroups.get(key);
      const tab = document.createElement('button');
      tab.className = 'spawn-provider-tab';
      tab.type = 'button';
      tab.title = group.label;
      tab.setAttribute('aria-label', group.label);
      tab.setAttribute('aria-controls', modelList.id);
      tab.setAttribute('aria-pressed', String(key === current));
      if (providerIcons.has(key)) {
        const img = document.createElement('img');
        img.alt = '';
        img.src = '/assets/' + providerIcons.get(key) + '.svg';
        if (key === 'opencode-go') img.classList.add('opencode-brand');
        tab.append(img);
      } else if (key === 'local') {
        tab.append(spawnIcon('launch-local'));
      } else {
        tab.textContent = group.label;
      }
      tab.onclick = () => {
        if (key === (selectedModel() ? providerFor(selectedModel()) : pickerProvider)) return;
        pickerProvider = key;
        providerTabs.querySelector('[aria-pressed=true]')?.setAttribute('aria-pressed', 'false');
        tab.setAttribute('aria-pressed', 'true');
        modelIndex = defaultModelFor(group);
        modelSearch.value = '';
        effort.value = '';
        renderModels();
        updateModel();
      };
      fragment.append(tab);
    }
    providerTabs.replaceChildren(fragment);
    modelSearch.value = '';
    renderModels();
  }

  function chosenRoute() {
    return selectedModel()?.harnesses.find(item => item.id === harness.value);
  }

  function browserAvailable(next = chosenRoute()) {
    return catalog?.configurable && next && next.key !== 'antigravity' &&
      (!['dsh', 'hermes'].includes(next.key) || chosenFolder()?.native_browser === true);
  }

  function computerModes(next = chosenRoute()) {
    return catalog?.configurable && Array.isArray(next?.computer_modes)
      ? next.computer_modes : null;
  }

  function syncComputer(next, reset = false) {
    const modes = computerModes(next);
    computerTool.hidden = next?.key === 'antigravity' && !modes;
    if (!modes) {
      if (computerMenu.matches(':popover-open')) computerMenu.hidePopover();
      if ('computerMode' in computer.dataset) {
        delete computer.dataset.computerMode;
        computer.setAttribute('role', 'switch');
        computer.setAttribute('aria-label', 'Computer use');
        computer.setAttribute('aria-describedby', 'spawn-computer-help');
        for (const attr of ['aria-expanded', 'aria-controls', 'aria-disabled', 'title']) computer.removeAttribute(attr);
        reset = true;
      }
      if (reset) {
        computer.setAttribute('aria-checked', String(!tools.hidden && next.key !== 'dsh' && !selectedModel()?.relayed));
        toggleMotion[0]?.sync(false);
      }
      return;
    }
    if (reset) {
      const defaultOff = selectedModel()?.relayed || next.key === 'dsh' || next.key === 'antigravity'
        || next.computer_use_transport === 'orrery-screen';
      computerMode = defaultOff ? 'off' : 'control';
      if (computerMenu.matches(':popover-open')) computerMenu.hidePopover();
    }
    if (computerMode !== 'off' && !modes.includes(computerMode)) computerMode = modes[0] || 'off';
    computer.dataset.computerMode = computerMode;
    for (const attr of ['role', 'aria-checked', 'aria-describedby']) computer.removeAttribute(attr);
    computer.setAttribute('aria-controls', computerMenu.id);
    computer.setAttribute('aria-expanded', String(computerMenu.matches(':popover-open')));
    computer.setAttribute('aria-disabled', String(!modes.length || Boolean(next.computer_use_reason)));
    computer.title = next.computer_use_reason || 'Computer use: ' + (modes.length ? computerLabels[computerMode] : 'Unavailable');
    computer.setAttribute('aria-label', computer.title);
    for (const [mode, button] of computerChoices) {
      button.hidden = !modes.includes(mode);
      button.setAttribute('aria-pressed', String(mode === computerMode));
    }
  }

  function browserModes(next = chosenRoute()) {
    return catalog?.configurable && Array.isArray(next?.browser_modes)
      ? next.browser_modes : null;
  }

  function paintEgoReason(next) {
    if (!egoReason) return;
    const profiles = catalog?.browser_ego_profiles;
    const profilesMissing = browserModes(next)?.includes('ego') && profiles && !profiles.public && !profiles.login;
    const reason = next?.browser_ego_reason ||
      (profilesMissing ? 'Configure an ego lite profile in Settings.' : catalog?.browser_ego_reason || '');
    egoReason.hidden = !reason;
    egoReason.textContent = reason;
  }

  function personalBrowserStatus(next) {
    return next?.personal_browser ?? next?.personal_browser_status;
  }

  function browserLabel(mode, next) {
    const name = personalBrowserNames[next?.personal_browser?.id];
    const temporary = next?.temporary_browser_name;
    if (mode === 'temporary' && typeof temporary === 'string' && temporary.trim()) return 'Temporary ' + temporary;
    return mode === 'personal' && name ? browserLabels.personal + ' · ' + name : browserLabels[mode];
  }

  function personalBrowserNotice(next) {
    const why = browserMode === 'personal' && browserModes(next)?.includes('personal') && personalBrowserStatus(next)?.reason;
    return why ? browserLabel('personal', next) + ': ' + why : '';
  }

  function syncBrowser(next, reset = false) {
    paintEgoReason(next);
    if (reset) { browserChosen = false; browserAuth = ''; }
    const modes = browserModes(next);
    if (modes) {
      const status = personalBrowserStatus(next);
      const unavailable = status?.unavailable === true;
      if (!browserChosen) {
        browserMode = selectedModel()?.relayed ? 'off'
          : (status?.reason || unavailable) ? (modes.includes('temporary') ? 'temporary' : 'off')
          : modes.includes('personal') ? 'personal' : 'off';
      }
      if (!modes.includes(browserMode)) browserMode = 'off';
      browserTool.hidden = false;
      browser.dataset.browserMode = browserMode;
      browser.removeAttribute('role');
      browser.removeAttribute('aria-checked');
      browser.removeAttribute('aria-describedby');
      browser.setAttribute('aria-controls', browserMenu.id);
      browser.setAttribute('aria-expanded', String(browserMenu.matches(':popover-open')));
      browser.setAttribute('aria-disabled', String(!modes.length));
      const extra = next.launch_blocked ? 'Antigravity needs a parent agent and declared resources.'
        : !modes.length ? 'Browser modes are unavailable for this harness.' : '';
      const limited = next.computer_use_transport === 'orrery-screen' && !modes.includes('temporary')
        ? '. Install a Chromium-based browser and Node.js inside WSL to use Temporary mode.'
        : '. Other modes need a compatible Chrome setup.';
      browser.title = extra || 'Browser: ' + browserLabel(browserMode, next)
        + (modes.length < browserChoices.length ? limited : '')
        + (next.browser_temporary_override_reason ? ' · ' + next.browser_temporary_override_reason : '');
      browser.setAttribute('aria-label', browser.title);
      for (const [mode, button] of browserChoices) {
        button.hidden = !modes.includes(mode);
        button.disabled = mode === 'personal' && unavailable;
        if (mode === 'personal' || mode === 'temporary') button.textContent = browserLabel(mode, next);
        button.title = mode === 'personal' ? status?.reason || ''
          : mode === 'temporary' ? next.browser_temporary_override_reason || '' : '';
        button.setAttribute('aria-pressed', String(mode === browserMode));
      }
      paintEgoAuth();
      if (!modes.length && browserMenu.matches(':popover-open')) browserMenu.hidePopover();
      return;
    }
    if ('browserMode' in browser.dataset) {
      browserMode = 'off';
      browserAuth = '';
      delete browser.dataset.browserMode;
      browser.setAttribute('role', 'switch');
      browser.setAttribute('aria-label', 'Browser');
      browser.setAttribute('aria-describedby', 'spawn-browser-help');
      for (const attr of ['aria-expanded', 'aria-controls', 'aria-disabled', 'title']) browser.removeAttribute(attr);
      if (browserMenu.matches(':popover-open')) browserMenu.hidePopover();
      reset = true;
    }
    const available = Boolean(browserAvailable(next));
    if (reset || browserTool.hidden === available) {
      browser.setAttribute('aria-checked', String(available && next.key !== 'dsh' && !selectedModel()?.relayed));
      toggleMotion[1]?.sync(false);
    }
    browserTool.hidden = !available;
  }

  function enabled() {
    const available = window.OrreryMobileTerminal?.inputAvailable?.() === true;
    entry.hidden = !available;
    return available;
  }

  let previousTask = null, pendingTask = null;
  const restoreTask = $('launch-restore');
  restoreTask.onclick = () => {
    if (!previousTask || previousTask.machine !== machineSlug || task.value || picking) return;
    $('launch-menu').hidePopover();
    task.value = previousTask.text;
    previousTask = null;
    task.dispatchEvent(new Event('input'));
    task.focus();
  };
  function canReview() {
    restoreTask.hidden = !previousTask || previousTask.machine !== machineSlug || !!task.value || !!picking;
    const next = chosenRoute();
    const item = selectedModel();
    const name = item ? modelLabel(item) : 'Model';
    modelName.textContent = name;
    const logo = $('rail-logo');
    const asset = harnessLogos.get(next?.key);
    logo.hidden = !asset;
    if (asset && logo.getAttribute('src') !== '/assets/' + asset) logo.src = '/assets/' + asset;
    $('rail-harness').textContent = next?.label || '';
    effortMark.hidden = !next?.efforts.length;
    const value = next && (effort.value || next.default_effort);
    const level = next?.efforts.indexOf(value) ?? -1;
    const filled = level < 0 ? 0 : 1 + Math.round(4 * level / Math.max(1, next.efforts.length - 1));
    [...effortMark.children].forEach((mark, index) => mark.classList.toggle('active', index < filled));
    modelChip.title = level < 0 ? name : name + ' · ' + effortLabel(value);
    modelChip.setAttribute('aria-label', 'Model settings: ' + modelChip.title);
    if (!editor.hidden) {
      const message = next?.launch_blocked ? 'Antigravity needs a parent agent and declared resources. Set these in the Telemetry dashboard.'
        : item?.workspace_restricted ? 'This connection requires an allowed workspace.' : '';
      const note = $('spawn-browser-note');
      const reason = personalBrowserNotice(next);
      if (note.textContent !== reason) note.textContent = reason;
      note.hidden = !reason;
      for (const destination of [notice, modelNotice]) {
        if (destination.textContent !== message) destination.textContent = message;
        destination.hidden = !message;
      }
    }
    if (picking) paintSwitchChoice(next, item);
    reviewButton.disabled = !task.value.trim() || !next || next.launch_blocked || !chosenFolder()
      || treeReselect
      || (next.effort_required && !effort.value)
      || (browserMode === 'personal' && personalBrowserStatus(next)?.unavailable === true)
      || (browserMode === 'ego' && !egoAuthAvailable(browserAuth));
  }

  const access = $('launch-access'), speed = $('launch-speed');
  function setAccess(on) {
    access.setAttribute('aria-pressed', String(on));
    $('launch-consent').hidden = !on;
  }
  access.onclick = () => setAccess(access.getAttribute('aria-pressed') !== 'true');
  speed.onclick = () => speed.setAttribute('aria-pressed', String(speed.getAttribute('aria-pressed') !== 'true'));
  $('launch-review').onclick = () => {
    $('launch-menu').hidePopover();
    editor.requestSubmit();
  };
  $('launch-discard').onclick = () => {
    $('launch-menu').hidePopover();
    task.value = '';
    task.dispatchEvent(new Event('input'));
  };
  $('launch-reset').onclick = () => {
    $('launch-menu').hidePopover();
    catalog = null;
    route = '';
    role.value = effort.value = harness.value = '';
    loadCatalog();
  };

  function updateRoute() {
    const next = chosenRoute();
    if (!next) return;
    const provider = selectedModel().provider;
    const key = provider + '/' + next.key + (selectedModel()?.relayed ? '/relayed' : '');
    tools.hidden = !catalog.configurable ||
      (next.key === 'antigravity' && !computerModes(next)?.length && !browserModes(next)?.length);
    const changed = route !== key;
    if (changed) dismissToolHelp();
    if (!picking) {
      if (changed) setAccess(false);
      access.disabled = catalog.full_access !== true;
      access.title = access.disabled ? 'This machine does not support Full access.' : 'Full access';
      const initial = selectedModel().fast_default;
      speed.disabled = !catalog.configurable || next.key !== 'codex' || initial == null;
      speed.title = speed.disabled ? 'Fast is unavailable for this harness or model.' : 'Fast may use more of your usage limit.';
      speed.setAttribute('aria-pressed', String(!speed.disabled && initial === 'fast'));
    }
    syncComputer(next, changed);
    syncBrowser(next, changed);
    route = key;
    let previous = effort.value;
    if (picking && picking.effortIndex !== modelIndex) {
      // The agent's own model starts on the effort it has now, any other model on that model's default.
      previous = modelIndex === picking.currentIndex ? picking.effort : '';
      picking.effortIndex = modelIndex;
    }
    const entries = next.efforts.map(value => [value, effortLabel(value)]);
    const first = next.effort_required ? 'Choose effort' : 'Default';
    fill(effort, [['', first], ...entries]);
    if (next.efforts.includes(previous)) effort.value = previous;
    else if (next.effort_required === true && next.efforts.includes(next.default_effort)) effort.value = next.default_effort;
    $('spawn-effort-field').hidden = !entries.length;
    syncEffort();
    canReview();
    if (settings.open) positionModelSheet();
  }

  function updateModel() {
    const item = selectedModel();
    if (!item) {
      harness.replaceChildren();
      $('spawn-harness-field').hidden = true;
      $('spawn-effort-field').hidden = true;
      canReview();
      if (settings.open) positionModelSheet();
      return;
    }
    const choices = item.harnesses;
    const previous = picking?.harness || harness.value;
    fill(harness, choices.map(item => [item.id, item.label]));
    const selected = choices.find(item => item.id === previous) || choices.find(item => item.default) || choices[0];
    harness.value = selected.id;
    $('spawn-harness-field').hidden = choices.length < 2;
    selects.get(harness)?.refresh(false);
    updateRoute();
  }

  function dismissResult() {
    saveReceipt('');
    lastResult = null;
    task.value = '';
    voiceWarning.hidden = true;
    role.value = '';
    sheet.close();
  }

  function resultButton(label, handler) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'spawn-secondary';
    button.textContent = label;
    button.onclick = handler;
    result.append(button);
  }

  function paintResult(data, redraw = false) {
    if (pendingTask && pendingTask.id === receipt && ['ready', 'failed'].includes(data.state)) {
      if (data.state === 'ready') previousTask = pendingTask.task;
      pendingTask = null;
    }
    lastResult = data;
    const {state, name} = data;
    result.replaceChildren();
    if (state === 'ready') {
      if (!redraw) {
        launchTree = null;
        treeReselect = false;
        paintWorktreeNote();
      }
      const remote = Boolean(launchMachine);
      const onMachine = machineName(launchMachine);
      show('result', name + ' is ready' + (onMachine ? ' on ' + onMachine : '') + '.');
      const open = tab => {
        const qualified = remote ? name + '@' + launchMachine : name;
        dismissResult();
        window.OrreryMobileTerminal.open(qualified, window.OrreryMobileIdentity?.forName(qualified), tab);
      };
      resultButton('Open conversation', () => open('conversation'));
      resultButton('Open terminal', () => open('terminal'));
      resultButton('Done', dismissResult);
    } else if (state === 'failed') {
      saveReceipt('');
      show('result', 'Launch failed.');
      const stage = failureStages.get(data.failure_stage);
      const text = typeof data.failure_text === 'string' ? data.failure_text : '';
      const cause = text ? (stage ? stage + ': ' : '') + text
        : (stage ? stage + ': no cause was recorded.' : 'No cause was recorded.')
          + ' See dashboard/logs/spawn.log on the computer.';
      const why = document.createElement('span');
      why.className = 'spawn-failure-cause';
      why.textContent = treeDemo() && launchTree ? 'Review the worktree selection.' : cause;
      notice.append(document.createElement('br'), why, document.createElement('br'),
        failureReasons.get(data.failure_reason) || 'Check the launch settings and try again.');
      resultButton('Edit', () => catalog ? show('editor') : loadCatalog());
    } else if (state === 'submitting' || state === 'launching') {
      show('result', state === 'launching' ? 'Starting ' + name + '…' : 'Submitting launch…');
      if (sheet.open && !document.hidden && !submitting) timer = setTimeout(checkReceipt, 2000);
    } else {
      show('result', 'Launch outcome unknown. Check the graph before trying again.');
      resultButton('Check launch', checkReceipt);
      resultButton('Done', dismissResult);
    }
  }

  async function checkReceipt() {
    clearTimeout(timer);
    if (!receipt || !sheet.open) return;
    const id = receipt;
    try {
      const state = await request(machinePrefix(launchMachine) + '/status?receipt=' + id);
      if (receipt === id && sheet.open) paintResult(state);
    } catch (_) {
      if (receipt === id && sheet.open) paintResult({state:'unknown'});
    }
  }

  let treeView, treeSelectedRequest, treeDraftRequest, pendingTree, launchTree, treeData, treeDraftData;
  let treeInitialChoice = null;
  let worktreeIntent = 'direct';
  const treeCache = new Map();
  const treeRepoNames = new Map();
  const treeDemo = () => window.OrreryDemo?.on || document.documentElement.dataset.demo === 'on';
  function treeDataReady(data) {
    return Boolean(data?.choices?.length);
  }
  function activeTreeData() {
    if (folderOpen() && treeDataReady(treeDraftData)) return treeDraftData;
    return treeDataReady(treeData) ? treeData : null;
  }
  function treeRepoName(data) {
    const repo = data?.repo;
    const source = data?.source || '';
    const leaf = source.replace(/\/+$/,'').split('/').filter(Boolean).at(-1);
    if (repo && leaf && !treeRepoNames.has(repo)) treeRepoNames.set(repo, leaf);
    if (repo && treeRepoNames.has(repo)) return treeRepoNames.get(repo);
    if (leaf) return leaf;
    const current = chosenFolder();
    return current ? folderLabel(current, true) : 'Repo';
  }
  function treeModeFor(choice) {
    return !choice ? 'direct' : choice.checkout.mode === 'create' ? 'create' : 'join';
  }
  function treeLabel() {
    if (treeDemo()) return 'Workspace';
    if (!launchTree) return '';
    const repo = treeRepoName(activeTreeData() || treeDraftData);
    const branch = launchTree.checkout.branch || 'Detached';
    const mode = launchTree.checkout.mode === 'create' ? 'New worktree'
      : launchTree.checkout.owners?.length ? 'Join' : 'Worktree';
    return repo + ' · ' + branch + ' · ' + mode;
  }
  function paintWorktreeNote() {
    if (!worktreeNote) return;
    const show = treeReselect;
    worktreeNote.hidden = !show;
    worktreeNote.textContent = show ? 'Choose the worktree again to launch.' : '';
  }
  function loseTreeSelection() {
    launchTree = null;
    pendingTree = null;
    treeInitialChoice = null;
    treeReselect = true;
    paintWorktreeNote();
    canReview();
  }
  function setFolderUseLabel() {
    const label = !pendingTree
      ? (folderOpen() && worktreeIntent === 'join' ? 'Choose a worktree'
        : folderOpen() && worktreeIntent === 'create'
          ? (activeTreeData()?.create === true ? 'Create worktree' : 'Choose a worktree')
          : activeTreeData() && treeDraftData ? 'Use this directory' : 'Use this folder')
      : pendingTree.checkout.mode === 'create' ? 'Create worktree'
        : pendingTree.checkout.owners?.length ? 'Join' : 'Use worktree';
    if (folderUse?.lastChild?.nodeType === 3) folderUse.lastChild.nodeValue = label;
  }
  function folderUseBlocked() {
    return folderOpen() && catalog?.worktree_picker === true
      && !pendingTree && worktreeIntent !== 'direct';
  }
  function updateFolderUseButton() {
    if (!folderUse) return;
    const crumbs = folderBrowse?.breadcrumbs || [];
    folderUse.disabled = !crumbs.length || folderRootsOpen || Boolean(folderRequest) || folderUseBlocked();
    setFolderUseLabel();
  }
  function paintWorktreeCreateReason(git, data = activeTreeData()) {
    if (!worktreeCreateReason) return;
    const allowed = Boolean(data && data.create === true);
    const reason = git && !allowed
      ? (data?.create_reason || 'New worktrees are unavailable on this machine.') : '';
    worktreeCreateReason.hidden = !reason;
    worktreeCreateReason.textContent = reason;
  }
  function paintWorktreeToggle() {
    if (!worktreeToggle) return;
    const data = activeTreeData();
    const git = Boolean(data && catalog?.worktree_picker);
    const allowed = git && data?.create === true;
    worktreeToggle.hidden = !git;
    paintWorktreeCreateReason(git, data);
    if (worktreeNew) {
      worktreeNew.disabled = git && !allowed;
      worktreeNew.setAttribute('aria-disabled', String(git && !allowed));
    }
    if (!git) return;
    const mode = folderOpen() ? (pendingTree ? treeModeFor(pendingTree) : worktreeIntent)
      : treeModeFor(launchTree);
    const pressed = mode === 'create' && !allowed ? '' : mode;
    worktreeNew?.setAttribute('aria-pressed', String(pressed === 'create'));
    worktreeJoin?.setAttribute('aria-pressed', String(pressed === 'join'));
  }
  function clearDraftTrees() {
    treeDraftRequest?.abort();
    treeDraftRequest = null;
    treeView?.remove();
    treeView = null;
    treeDraftData = null;
    if (worktreePanel) worktreePanel.hidden = true;
  }
  function resetTreeView({clearInitial = true} = {}) {
    clearDraftTrees();
    pendingTree = null;
    if (clearInitial) {
      treeInitialChoice = null;
      worktreeIntent = 'direct';
    }
    setFolderUseLabel();
    paintWorktreeToggle();
  }
  function resetTrees() {
    treeSelectedRequest?.abort();
    treeSelectedRequest = null;
    resetTreeView();
    treeData = null;
    treeCache.clear();
    treeRepoNames.clear();
    worktreeIntent = 'direct';
    paintWorktreeToggle();
  }
  async function fetchTreeData(folder, {force = false, signal} = {}) {
    if (!folder || !catalog?.worktree_picker) return null;
    const key = folder.path || String(folder.index);
    if (!force && treeCache.has(key)) return treeCache.get(key);
    const params = new URLSearchParams({catalog:catalog.catalog,directory:folder.index,worktrees:1});
    const data = await request(machinePrefix(machineSlug)+'/dirs?'+params, signal ? {signal} : {});
    const value = treeDataReady(data) ? data : null;
    if (value) treeRepoName(value);
    treeCache.set(key, value);
    return value;
  }
  async function loadSelectedTrees(force = false) {
    const folder = chosenFolder();
    if (!folder || !catalog?.worktree_picker) {
      treeSelectedRequest?.abort();
      treeSelectedRequest = null;
      treeData = null;
      paintWorktreeToggle();
      paintFolderSelection();
      return;
    }
    const key = folder.path || String(folder.index);
    if (!force && treeCache.has(key)) {
      treeData = treeCache.get(key);
      if (treeData) treeRepoName(treeData);
      paintWorktreeToggle();
      paintFolderSelection();
      return;
    }
    treeSelectedRequest?.abort();
    const controller = treeSelectedRequest = new AbortController();
    const target = machineSlug, catalogId = catalog.catalog;
    try {
      const value = await fetchTreeData(folder, {force, signal:controller.signal});
      if (controller.signal.aborted) return;
      if (treeSelectedRequest === controller) treeSelectedRequest = null;
      if (machineSlug !== target || catalog?.catalog !== catalogId) return;
      const current = chosenFolder();
      if (!current || (current.path || String(current.index)) !== key) return;
      treeData = value;
    } catch (_) {
      if (controller.signal.aborted) return;
      if (treeSelectedRequest === controller) treeSelectedRequest = null;
      if (machineSlug !== target || catalog?.catalog !== catalogId) return;
      const current = chosenFolder();
      if (!current || (current.path || String(current.index)) !== key) return;
      if (!launchTree) treeData = null;
    }
    paintWorktreeToggle();
    paintFolderSelection();
  }
  async function paintWorktreePanel() {
    if (!worktreePanel) return;
    if (!folderOpen() || !catalog?.worktree_picker || !treeDataReady(treeDraftData)) {
      treeView?.remove();
      treeView = null;
      worktreePanel.hidden = true;
      if (folderOpen()) {
        pendingTree = null;
        treeInitialChoice = null;
        worktreeIntent = 'direct';
      }
      updateFolderUseButton();
      paintWorktreeToggle();
      return;
    }
    worktreePanel.hidden = false;
    try {
      if (!window.OrrerySpawnWorktrees?.mountCompact) await import('/spawn_worktrees.js');
    } catch (_) {
      worktreePanel.hidden = true;
      updateFolderUseButton();
      paintWorktreeToggle();
      return;
    }
    if (!folderOpen() || !treeDataReady(treeDraftData) || !window.OrrerySpawnWorktrees?.mountCompact) return;
    treeRepoName(treeDraftData);
    treeView?.remove();
    const initialChoice = pendingTree || treeInitialChoice;
    const initialMode = worktreeIntent;
    treeInitialChoice = null;
    treeView = window.OrrerySpawnWorktrees.mountCompact(worktreePanel, treeDraftData, {
      machine: machineName(machineSlug)||machineSlug||'This PC', demo: treeDemo,
      portrait: name=>machinePrefix(machineSlug).replace(/spawn$/, 'portrait?window=24&name=')+encodeURIComponent(name),
      initialChoice, initialMode,
      select: choice => {
        pendingTree = choice;
        worktreeIntent = treeModeFor(choice);
        updateFolderUseButton();
        paintWorktreeToggle();
      },
    });
    if (worktreeIntent === 'create' || worktreeIntent === 'join') treeView?.focusMode?.(worktreeIntent);
    updateFolderUseButton();
    paintWorktreeToggle();
  }
  async function loadPickerTrees(folder) {
    if (!folder || !catalog?.worktree_picker) {
      clearDraftTrees();
      if (folderOpen()) {
        pendingTree = null;
        treeInitialChoice = null;
        worktreeIntent = 'direct';
      }
      updateFolderUseButton();
      paintWorktreeToggle();
      return;
    }
    clearDraftTrees();
    const controller = treeDraftRequest = new AbortController();
    const target = machineSlug, catalogId = catalog.catalog;
    try {
      const value = await fetchTreeData(folder, {force:true, signal:controller.signal});
      if (controller.signal.aborted || treeDraftRequest !== controller) return;
      treeDraftRequest = null;
      if (machineSlug !== target || catalog?.catalog !== catalogId || !folderOpen()) return;
      const current = folderBrowse?.breadcrumbs?.at(-1);
      if (!current || (current.path || current.index) !== (folder.path || folder.index)) return;
      treeDraftData = value;
      if (value && value.create !== true) {
        if (pendingTree?.checkout?.mode === 'create') pendingTree = null;
        if (treeInitialChoice?.checkout?.mode === 'create') treeInitialChoice = null;
        if (launchTree?.checkout?.mode === 'create') {
          loseTreeSelection();
          paintFolderSelection();
        }
      }
      if (value) {
        const current = folderBrowse?.breadcrumbs?.at(-1);
        const chosen = chosenFolder();
        const sameFolder = current && chosen
          && (current.path || current.index) === (chosen.path || chosen.index);
        if (sameFolder || (treeDataReady(treeData) && value.repo && treeData.repo === value.repo)) {
          treeData = value;
        }
      }
      paintWorktreePanel();
    } catch (_) {
      if (treeDraftRequest !== controller) return;
      treeDraftRequest = null;
      if (machineSlug !== target || catalog?.catalog !== catalogId || !folderOpen()) return;
      treeDraftData = null;
      paintWorktreePanel();
    }
  }
  if (window.MutationObserver) new MutationObserver(()=>{
    treeView?.refresh();
    if (catalog && chosenFolder()) {
      paintFolderSelection();
      const summary = review.querySelector('.spawn-summary-folder');
      if (summary) summary.replaceWith(directorySummary(chosenFolder()));
    }
  }).observe(document.documentElement,{attributes:true,attributeFilter:['data-demo','data-demo-sync']});

  function chosenFolder() {
    return folderChoices.get(directory.selectedIndex === -1 ? -1 : Number(directory.value));
  }

  function folderOpen() {
    return folderChip.getAttribute('aria-expanded') === 'true';
  }

  function homeFolder(item) {
    return item.home === true;
  }

  function folderLabel(item, leaf = false) {
    if (homeFolder(item)) return '~';
    if (!item.path) return item.label;
    const name = item.path.split('/').filter(Boolean).at(-1) || item.path;
    return leaf ? name : item.label || name;
  }

  function folderPath(item) {
    return homeFolder(item) ? '~' : item.path || item.label;
  }

  function folderParent(item) {
    if (homeFolder(item) || !item.path?.includes('/')) return '';
    const path = item.path.replace(/\/+$/, '');
    return path ? path.slice(0, path.lastIndexOf('/')) || '/' : '';
  }

  function folderButton(className, label, action) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = className;
    button.title = label;
    button.setAttribute('aria-label', label);
    button.onclick = action;
    return button;
  }

  function folderText(tag, value) {
    const node = document.createElement(tag);
    node.textContent = value;
    return node;
  }

  function paintFolderSelection() {
    const current = chosenFolder();
    if (!current) return;
    paintWorktreeToggle();
    paintWorktreeNote();
    const git = Boolean(activeTreeData() && catalog?.worktree_picker);
    const masked = treeDemo();
    let label = folderLabel(current, true), detail = '';
    if (masked && (git || launchTree)) label = 'Workspace';
    else if (launchTree) {
      label = treeRepoName(activeTreeData() || treeDraftData);
      detail = (launchTree.checkout.branch || 'Detached') + ' · ' +
        (launchTree.checkout.mode === 'create' ? 'New worktree'
          : launchTree.checkout.owners?.length ? 'Join' : 'Worktree');
    } else if (git) {
      label = folderLabel(current, true);
      detail = 'direct';
    }
    folderName.style.whiteSpace = detail ? '' : launchTree ? 'normal' : '';
    folderName.style.overflowWrap = detail ? '' : launchTree ? 'anywhere' : '';
    if (detail) {
      const name = folderText('span', label), mode = folderText('span', detail);
      name.className = 'spawn-destination-name';
      mode.className = 'spawn-destination-mode';
      folderName.replaceChildren(name, mode);
    } else folderName.textContent = label;
    folderChip.title = launchTree ? treeLabel()
      : git ? (masked ? 'Workspace' : label + ' · ' + detail)
        : folderPath(current);
    folderChip.setAttribute('aria-label', 'Launch folder: ' + folderChip.title);
    for (const option of directory.options) option.textContent = masked ? 'Workspace' :
      folderLabel(folderChoices.get(Number(option.value)));

    const quick = [];
    const last = catalog.last_directory;
    const first = folderChoices.get(0);
    if (last) quick.push([last, last.index === first?.index ? 'Last used and default' : 'Last used', 'waiting']);
    if (first && first.index !== last?.index) quick.push([first, 'Default', 'launch-home']);
    folderQuick.replaceChildren(...quick.map(([item, shortcut, icon]) => {
      const button = folderButton('spawn-folder-quick-choice', masked ? shortcut : shortcut + ': ' + folderPath(item),
        () => chooseFolder(item));
      button.dataset.folderIndex = item.index;
      button.setAttribute('aria-pressed', String(current.index === item.index));
      button.append(spawnIcon(icon), folderText('span', masked ? shortcut : folderLabel(item)));
      return button;
    }));
    folderQuick.hidden = folderRootsOpen || !quick.length;
  }

  function chooseFolder(item, choice = null) {
    const draft = treeDataReady(treeDraftData) ? treeDraftData : null;
    launchTree = choice;
    treeReselect = false;
    paintWorktreeNote();
    worktreeIntent = treeModeFor(choice);
    const sameDraft = draft && (choice
      ? draft.choices.some(row => row.path === choice.path)
      : draft.source === (item.path || '') || folderBrowse?.breadcrumbs?.at(-1)?.path === item.path);
    if (sameDraft) treeData = draft;
    else if (item.path !== chosenFolder()?.path) treeData = null;
    const wasBrowsing = folderOpen();
    closeFolderPicker();
    if (!folderChoices.has(item.index)) directory.add(new Option('', item.index));
    folderChoices.set(item.index, item);
    directory.value = String(item.index);
    directory.onchange();
    if (wasBrowsing) folderChip.focus({preventScroll:true});
  }

  function folderRow(item, action, {current, showParent = false, select = false} = {}) {
    const button = folderButton('spawn-folder-row', (select ? 'Use ' : 'Browse ') + folderPath(item), action);
    button.dataset.folderIndex = item.index;
    if (current !== undefined) button.setAttribute('aria-pressed', String(current));
    const name = folderText('span', folderLabel(item));
    name.className = 'spawn-folder-row-label';
    const parent = showParent && folderParent(item);
    if (parent) name.append(folderText('small', parent));
    button.append(spawnIcon('launch-folder'), name, spawnIcon(current || select ? 'finished' : 'chevron'));
    return button;
  }

  function paintFolderBrowser() {
    const crumbs = folderBrowse?.breadcrumbs || [];
    const roots = folderBrowse?.roots || [];
    const hasQuery = Boolean(folderSearch.value.trim());
    const rows = hasQuery ? folderMatches?.directories : folderBrowse?.directories;
    folderRoots.replaceChildren(...(folderRootsOpen ? roots : []).map(item =>
      folderRow(item, () => browseFolders(item.index), {current:crumbs[0]?.index === item.index})));
    folderCrumbs.replaceChildren();
    for (const [index, item] of crumbs.entries()) {
      folderCrumbs.append(spawnIcon('chevron'));
      const label = folderLabel(item, true);
      if (index === crumbs.length - 1) {
        const current = folderText('span', label);
        current.setAttribute('aria-current', 'location');
        current.tabIndex = -1;
        folderCrumbs.append(current);
      } else {
        const crumb = folderButton('spawn-folder-crumb', 'Browse ' + folderPath(item), () => browseFolders(item.index));
        crumb.textContent = label;
        folderCrumbs.append(crumb);
      }
    }
    const legacyPreset = item => folderRow(item, () => chooseFolder(item), {select:true});
    const browseRow = item => folderRow(item, () => browseFolders(item.index), {showParent:hasQuery});
    const choices = catalog.folder_picker ? [...(rows || [])].map(browseRow)
      : [...folderChoices.values()].filter(item => item.index !== 0 && item.index !== catalog.last_directory?.index)
        .map(legacyPreset);
    folderList.replaceChildren(...choices);
    folderTrail.hidden = !catalog.folder_picker;
    folderLocations.disabled = !roots.length;
    folderLocations.setAttribute('aria-expanded', String(folderRootsOpen));
    folderRoots.hidden = !folderRootsOpen;
    folderQuick.hidden = folderRootsOpen || !folderQuick.childElementCount;
    folderCrumbs.scrollLeft = folderCrumbs.scrollWidth;
    folderSearchField.hidden = !catalog.folder_picker || folderRootsOpen;
    folderList.hidden = folderRootsOpen || !folderList.childElementCount;
    folderSearch.disabled = !crumbs.length;
    updateFolderUseButton();
  }

  function folderStatusMessage(message, retry = null) {
    folderStatus.textContent = message;
    folderRetryAction = retry;
    folderRetry.textContent = message === 'Folder choices expired.' ? 'Reload folders' : 'Retry';
    folderRetry.hidden = !retry;
  }

  function stopFolderRequest() {
    clearTimeout(folderTimer);
    folderRequest?.abort();
    folderRequest = null;
  }

  function setFolderOpen(open) {
    folderPicker.toggleAttribute('inert', !open);
    folderChip.setAttribute('aria-expanded', String(open));
    folderUse.hidden = !open || !catalog?.folder_picker;
    reviewButton.hidden = open;
    $('launch-modes').hidden = open;
  }

  function closeFolderPicker() {
    resetTreeView();
    stopFolderRequest();
    setFolderOpen(false);
    worktreeIntent = treeModeFor(launchTree);
    paintWorktreeToggle();
  }

  async function readFolders(index, query, focusTrail = false) {
    const searching = query !== undefined;
    const params = new URLSearchParams({catalog:catalog.catalog});
    if (index !== undefined) params.set('directory', index);
    if (searching) params.set('q', query);
    const controller = new AbortController();
    folderRequest = controller;
    folderUse.disabled = true;
    try {
      const data = await request(machinePrefix(machineSlug) + '/' + (searching ? 'dir-search?' : 'dirs?') + params,
        {signal:controller.signal});
      if (folderRequest !== controller) return;
      folderRequest = null;
      if (searching) folderMatches = data;
      else {
        folderBrowse = data;
        resetTreeView({clearInitial: false});
        if (data.breadcrumbs?.length) loadPickerTrees(data.breadcrumbs.at(-1));
      }
      paintFolderBrowser();
      updateFolderUseButton();
      const empty = searching ? 'No matching folders.' : data.breadcrumbs.length
        ? 'No subfolders.' : data.roots.length ? 'Choose a root folder.' : 'No launch roots available.';
      folderStatusMessage(data.truncated ? 'Only some folders are shown. Try narrowing the folder or search.'
        : data.directories.length ? '' : empty);
      if (focusTrail) folderCrumbs.lastElementChild?.focus({preventScroll:true});
    } catch (error) {
      if (folderRequest !== controller) return;
      folderRequest = null;
      paintFolderBrowser();
      if (error.message === 'catalog_expired') {
        folderStatusMessage('Folder choices expired.', async () => {
          await loadCatalog();
          if (sheet.open && !editor.hidden) openFolderPicker();
        });
      } else {
        const message = error.message === 'folder_unavailable' ? 'That folder is unavailable.'
          : error.message === 'invalid_folder_query' ? 'Enter a folder name.' : 'Could not load folders.';
        const retry = error.message === 'invalid_folder_query' ? null
          : error.message === 'folder_unavailable' ? () => browseFolders() : () => searching ? searchFolders() : browseFolders(index);
        folderStatusMessage(message, retry);
      }
    }
  }

  function browseFolders(index, {preserveInitial = false} = {}) {
    resetTreeView({clearInitial: !preserveInitial});
    const focusTrail = folderPicker.contains(document.activeElement);
    stopFolderRequest();
    folderSearch.value = '';
    folderMatches = null;
    folderRootsOpen = false;
    if (folderBrowse) folderBrowse = {...folderBrowse, breadcrumbs:[], directories:[]};
    paintFolderBrowser();
    folderStatusMessage('Loading folders…');
    readFolders(index, undefined, focusTrail);
  }

  function searchFolders() {
    stopFolderRequest();
    const query = folderSearch.value.trim(), folder = folderBrowse?.breadcrumbs.at(-1);
    folderMatches = null;
    paintFolderBrowser();
    if (!query) {
      folderStatusMessage(folderBrowse?.truncated ? 'Only some folders are shown.'
        : folderBrowse?.directories.length ? '' : folder ? 'No subfolders.' : 'Choose a root folder.');
    } else if (!folder) {
      folderStatusMessage('Choose a root folder to search.');
    } else {
      folderStatusMessage('Searching folders…');
      folderTimer = setTimeout(() => readFolders(folder.index, query), 220);
    }
  }

  function openFolderPicker(mode = null) {
    dismissToolHelp();
    folderBrowse = null;
    folderRootsOpen = false;
    const launchMode = treeModeFor(launchTree);
    if (mode === 'create' && activeTreeData()?.create !== true) mode = 'direct';
    if (mode === 'create') {
      worktreeIntent = 'create';
      treeInitialChoice = launchMode === 'create' ? launchTree : null;
    } else if (mode === 'join') {
      worktreeIntent = 'join';
      treeInitialChoice = launchMode === 'join' ? launchTree : null;
    } else {
      worktreeIntent = launchMode;
      treeInitialChoice = launchTree || null;
    }
    pendingTree = treeInitialChoice;
    setFolderUseLabel();
    setFolderOpen(true);
    paintWorktreeToggle();
    if (catalog.folder_picker) {
      browseFolders(chosenFolder()?.index, {preserveInitial:true});
    } else {
      folderSearch.value = '';
      folderStatusMessage('');
      paintFolderBrowser();
      if (chosenFolder()) loadPickerTrees(chosenFolder());
    }
  }

  async function loadCatalog() {
    const lostTree = Boolean(launchTree);
    lastResult = null;
    resetTrees();
    launchTree = null;
    if (lostTree) loseTreeSelection();
    paintWorktreeNote();
    setAccess(false);
    catalogRequest?.abort();
    const controller = new AbortController();
    catalogRequest = controller;
    result.replaceChildren();
    show('result', 'Loading launch options…');
    const targetMachine = machineSlug;
    try {
      const next = await request(machinePrefix(targetMachine), {signal:controller.signal});
      if (catalogRequest !== controller || !(sheet.open || picking) || targetMachine !== machineSlug) return;
      if (!next.models?.length || !next.directories?.length) {
        show('result', 'No available models or launch directories.');
        resultButton('Retry', loadCatalog);
        return;
      }
      const previousModel = catalog && !picking ? selectedModel() : undefined;
      const previousDir = catalog ? chosenFolder()?.path : undefined;
      catalog = {...next, machine:targetMachine};
      modelLoads?.forget();
      paintEgoReason();
      folderChoices.clear();
      for (const [index, item] of catalog.directories.entries()) folderChoices.set(index, {...item, index});
      if (catalog.last_directory) folderChoices.set(catalog.last_directory.index, catalog.last_directory);
      fill(directory, [...folderChoices.keys()].map(index => [index, '']));
      const restoreModel = catalog.models.findIndex(item => item.provider === previousModel?.provider
        && item.model === previousModel.model && item.url_index === previousModel.url_index);
      const restoreDir = previousDir && [...folderChoices.values()].find(item => item.path === previousDir);
      buildModelGroups();
      const currentProvider = modelGroups.has(picking?.family) ? picking.family : '';
      pickerProvider = currentProvider;
      if (picking) {
        modelIndex = currentProvider ? matchCurrentModel(modelGroups.get(currentProvider)) ?? -1 : -1;
        picking.currentIndex = modelIndex;
      } else {
        const defaultProvider = providerFor(catalog.models.find(item => item.default) ?? catalog.models[0]);
        modelIndex = restoreModel >= 0 ? restoreModel : defaultModelFor(modelGroups.get(defaultProvider));
      }
      if (restoreDir) directory.value = String(restoreDir.index);
      renderProviders();
      paintFolderSelection();
      $('spawn-tools').hidden = !catalog.configurable;
      $('spawn-role-field').hidden = !catalog.configurable;
      updateModel();
      show('editor');
      if (!picking) loadSelectedTrees();
    } catch (error) {
      if (picking && catalogRequest === controller) {
        modelNotice.textContent = 'Models are unavailable right now.';
        modelNotice.hidden = false;
      }
      if (catalogRequest !== controller || !sheet.open) return;
      const disabled = error.message === 'launch_disabled';
      if (disabled) entry.hidden = true;
      show('result', disabled ? 'Launch is unavailable while Send from phone is off.' : 'Launch options unavailable.');
      if (!disabled) resultButton('Retry', loadCatalog);
    }
  }

  function spawnIcon(icon) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    const use = document.createElementNS(svg.namespaceURI, 'use');
    svg.setAttribute('class', 'mobile-icon');
    svg.setAttribute('aria-hidden', 'true');
    use.setAttribute('href', '#icon-' + icon);
    svg.append(use);
    return svg;
  }

  function summaryValue(label, icon, value) {
    const chip = document.createElement('div');
    chip.className = 'spawn-value';
    chip.setAttribute('aria-label', label + ': ' + value);
    chip.title = label + ': ' + value;
    chip.append(spawnIcon(icon), document.createTextNode(value));
    return chip;
  }

  function machineSummary() {
    const item = machineEntry(machineSlug);
    const name = item?.name || 'This machine';
    const chip = document.createElement('div');
    chip.className = 'spawn-value spawn-summary-machine';
    chip.title = 'Machine: ' + name;
    chip.setAttribute('aria-label', chip.title);
    chip.append(machineText(item || {name, isLocal:true}));
    return chip;
  }

  function directorySummary(item) {
    if (launchTree) {
      const chip = summaryValue('Launch directory','launch-folder',treeLabel());
      chip.classList.add('spawn-summary-folder');
      return chip;
    }
    const chip = summaryValue('Launch directory', 'launch-folder', folderPath(item));
    chip.classList.add('spawn-summary-folder');
    const name = folderText('span', folderLabel(item, true));
    const parent = folderParent(item);
    if (parent) name.append(folderText('small', parent));
    chip.replaceChildren(spawnIcon('launch-folder'), name);
    return chip;
  }

  function reviewSelection(event) {
    event.preventDefault();
    if (mic.getAttribute('aria-pressed') === 'true') return finishTaskVoice();
    if (reviewButton.disabled || folderOpen() || submitting || receipt || picking || treeReselect) return;
    const full = !access.disabled && access.getAttribute('aria-pressed') === 'true';
    const tier = speed.getAttribute('aria-pressed') === 'true' ? 'fast' : 'standard';
    const route = chosenRoute();
    const selectedDirectory = chosenFolder();
    const checked = control => control.getAttribute('aria-checked') === 'true';
    const canUseBrowser = browserAvailable(route);
    const modes = browserModes(route);
    const screens = computerModes(route);
    selection = {
      ...(full ? {access_mode:'full'} : {}),
      ...(!speed.disabled && (tier === 'fast' || selectedModel().fast_default === 'fast')
        && tier !== selectedModel().fast_default ? {speed:tier} : {}),
      catalog:catalog.catalog, model:modelIndex, harness:harness.value, directory:selectedDirectory.index,
      ...(launchTree ? {checkout:launchTree.checkout} : {}),
      task:task.value.trim(), role:catalog.configurable ? role.value.trim() : '',
      effort:effort.value || null,
      computer:!tools.hidden && (screens?.includes(computerMode) ? computerMode : !screens && checked(computer)),
      ...(modes ? (modes.includes(browserMode) ? {browser_mode:browserMode,
          ...(browserMode === 'ego' && browserAuth ? {browser_auth:browserAuth} : {})} : {})
        : canUseBrowser || (!catalog.configurable && route.key !== 'antigravity')
          ? {browser:Boolean(canUseBrowser) && checked(browser)} : {}),
    };
    if (event.submitter === reviewButton) return launch();
    const item = selectedModel(), source = modelSource(item);
    const name = modelLabel(item) + (source ? ' on ' + source : '');
    const labels = [
      summaryValue('Model and harness', 'launch-model', name + ' with ' + route.label),
      directorySummary(selectedDirectory),
    ];
    if (machines.length > 1) labels.unshift(machineSummary());
    if (route.efforts.length) labels.push(summaryValue('Effort', 'working', effortLabel(selection.effort || route.default_effort)));
    if (selection.role) labels.push(summaryValue('Role', 'agents', selection.role));
    if (!tools.hidden) {
      if (!computerTool.hidden) labels.push(summaryValue('Computer use', 'launch-computer',
        screens ? computerLabels[selection.computer] || 'Unavailable' : selection.computer ? 'On' : 'Off'));
      if (selection.browser_mode) labels.push(summaryValue('Browser', 'launch-browser', browserLabel(selection.browser_mode, route)));
      else if (!modes && canUseBrowser) labels.push(summaryValue('Browser', 'launch-browser', selection.browser ? 'On' : 'Off'));
    }
    if (!speed.disabled && tier === 'fast') labels.push(summaryValue('Speed', 'working', 'Fast'));
    const browserNote = personalBrowserNotice(route);
    if (browserNote) labels.push(folderText('small', browserNote));
    if (full) labels.push(summaryValue('Permissions', 'agents', 'Full access'));
    $('spawn-summary').replaceChildren(...labels);
    $('spawn-task-copy').textContent = selection.task;
    show('review');
    $('spawn-edit').focus({preventScroll:true});
  }

  async function launch() {
    if (!selection || submitting || receipt || treeReselect) return;
    submitting = true;
    setAccess(false);
    const targetMachine = machineSlug;
    const id = [...crypto.getRandomValues(new Uint8Array(16))].map(byte => byte.toString(16).padStart(2, '0')).join('');
    pendingTask = {id, task:selection.access_mode === 'full' ? {machine:targetMachine, text:task.value} : null};
    saveReceipt(id, targetMachine);
    paintResult({state:'submitting'});
    let state;
    try {
      state = await request(machinePrefix(targetMachine), {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({...selection, receipt:id,
          ...(catalog.folder_picker ? {remember_directory:true} : {}),
        }),
      });
    } catch (error) {
      if (error.message === 'catalog_expired' || error.message === 'invalid_task' || error.message === 'invalid_launch') {
        saveReceipt('');
        show('result', 'Review the launch options again.');
        resultButton('Edit', loadCatalog);
        return;
      }
      state = {state:'unknown'};
    } finally {
      submitting = false;
      selection = null;
    }
    if (sheet.open) paintResult(state);
  }

  entry.onclick = () => {
    if (!enabled()) return;
    if (!task.value) voiceWarning.hidden = true;
    if (picking) finishPicking();
    sheet.showModal();
    resizeLaunch();
    if (!machines.length) readMachines();
    if (receipt) checkReceipt();
    else loadCatalog();
  };
  $('spawn-close').onclick = () => sheet.close();
  function dismissFolderPicker(event) {
    if (!folderOpen() || event.defaultPrevented) return;
    event.preventDefault();
    closeFolderPicker();
    folderChip.focus({preventScroll:true});
  }
  // Popovers do not mutate the dialog's open attribute. Keep the existing
  // Back stack in sync even when the browser dismisses one by tapping outside.
  const launchMenus = [browserMenu, computerMenu, machineRow, $('launch-menu')];
  for (const menu of launchMenus) {
    if (menu === machineRow) menu.addEventListener('beforetoggle', event => {
      if (event.newState === 'open' && machineRow.style) machineRow.style.visibility = 'hidden';
    });
    menu.addEventListener('toggle', () => {
      if (menu === machineRow) {
        if (typeof machineRow.matches === 'function' && machineRow.matches(':popover-open')) {
          positionMachineRow();
          if (machineRow.style) machineRow.style.visibility = '';
          if (typeof requestAnimationFrame === 'function') requestAnimationFrame(() => {
            positionMachineRow();
            if (machineRow.style) machineRow.style.visibility = '';
          });
        } else if (machineRow.style) {
          machineRow.style.visibility = '';
        }
      }
      window.OrreryMobileBack?.sync();
    });
  }
  window.OrreryMobileBack?.registerMenus(sheet, () => [
    ...launchMenus.filter(menu => menu.matches(':popover-open')).map(menu => () => menu.hidePopover()),
    ...(folderOpen() ? [() => { closeFolderPicker(); folderChip.focus({preventScroll:true}); }] : []),
  ]);
  window.OrreryMobileBack?.registerMenus(settings, () =>
    settings.querySelector('.om-select-trigger[aria-expanded=true]') ? [() => selects.get(harness).close()] : []);
  sheet.addEventListener('cancel', dismissFolderPicker);
  sheet.addEventListener('keydown', event => {
    if (event.key === 'Escape') dismissFolderPicker(event);
  });
  sheet.addEventListener('close', () => {
    if (!sheet.open) stopTaskVoice();
    if (sheet.open || picking) return; // A queued close can arrive after another catalog has opened.
    closeFolderPicker();
    if (computerMenu.matches(':popover-open')) computerMenu.hidePopover();
    if (browserMenu.matches(':popover-open')) browserMenu.hidePopover();
    if (machineRow?.matches?.(':popover-open')) machineRow.hidePopover?.();
    if (settings.open) settings.close();
    catalogRequest?.abort();
    clearTimeout(timer);
    for (const control of selects.values()) control?.close();
    dismissToolHelp();
  });
  sheet.addEventListener('pointerdown', event => {
    if (!tools.contains(event.target)) dismissToolHelp();
  });
  tools.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    const tool = event.target.closest('.spawn-tool');
    if (!tool || getComputedStyle(tool.querySelector('.spawn-tool-help')).display === 'none') return;
    event.preventDefault();
    dismissToolHelp();
    tool.dataset.hint = 'dismissed';
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) clearTimeout(timer);
    else if (!submitting) checkReceipt();
  });
  function positionModelSheet() {
    if (!settings.open) return;
    const anchor = (picking?.anchor || modelChip).getBoundingClientRect();
    const {width, height} = settings.getBoundingClientRect();
    const viewport = window.visualViewport;
    const visibleLeft = viewport?.offsetLeft ?? 0;
    const visibleRight = visibleLeft + (viewport?.width ?? innerWidth);
    const visibleTop = viewport?.offsetTop ?? 0;
    const visibleBottom = visibleTop + (viewport?.height ?? innerHeight);
    const left = Math.max(visibleLeft + 12, Math.min(anchor.left, visibleRight - width - 12));
    const top = Math.max(visibleTop + 12, Math.min(anchor.bottom + 8, visibleBottom - height - 12));
    settings.style.setProperty('--spawn-model-left', left + 'px');
    settings.style.setProperty('--spawn-model-top', top + 'px');
    return anchor;
  }
  new ResizeObserver(positionModelSheet).observe(settings);

  modelChip.onclick = () => {
    dismissToolHelp();
    modelSearch.value = '';
    renderModels();
    settings.showModal();
    modelLoads?.open();
    modelChip.setAttribute('aria-expanded', 'true');
    const anchor = positionModelSheet();
    if (matchMedia('(max-width: 720px), (prefers-reduced-motion: reduce)').matches || !settings.animate) return;
    const {left, right, top, bottom} = settings.getBoundingClientRect();
    const collapsed = `inset(${anchor.top - top}px ${right - anchor.right}px ${bottom - anchor.bottom}px ${anchor.left - left}px round 99px)`;
    const easing = getComputedStyle(settings).getPropertyValue('--spawn-spring').trim();
    settings.animate([{clipPath:collapsed}, {clipPath:'inset(0 round 16px)'}], {duration:520, easing});
  };
  $('spawn-settings-close').onclick = () => settings.close();
  settings.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    event.preventDefault();
    settings.close();
  });
  settings.addEventListener('cancel', event => {
    event.preventDefault();
    settings.close();
  });
  settings.addEventListener('click', event => {
    if (event.target !== settings) return;
    const {left, right, top, bottom} = settings.getBoundingClientRect();
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) settings.close();
  });
  /* The same model sheet, opened for an agent that is already running. Only Use keeps the choice. */
  function switchChoiceShown() {
    const checked = modelList.querySelector('input[name="spawn-model-choice"]:checked');
    return Boolean(checked && checked.value === String(modelIndex) && !checked.closest('details:not([open])'));
  }
  function paintSwitchChoice(next, item) {
    if (picking && next && picking.initialEffort===undefined) picking.initialEffort=effort.value;
    const key = item && providerFor(item);
    const left = machineSlug ? null : window.OrreryMobileUsage?.remaining({gemini:'antigravity', deepseek:'dsh'}[key] || key);
    switchFoot.firstElementChild.textContent = Number.isFinite(left) ? Math.round(left) + '% left' : '';
    const collapsed = modelList.querySelector('details:not([open]) input[name="spawn-model-choice"]:checked');
    const hint = 'Open More models to confirm your selection.';
    if (collapsed || modelNotice.textContent===hint) {
      modelNotice.hidden=!collapsed;
      modelNotice.textContent=collapsed ? hint : '';
    }
    switchUse.disabled = !next || !switchChoiceShown() || next.launch_blocked || next.effort_required && !effort.value
      || picking?.stopped && (!picking.cap || !Object.keys(restartChanges(picking,item)).length)
      || picking?.changes?.browser_mode==='ego'&&!picking.changes.browser_auth;
  }
  const restartNames = {access:'Access',browser_mode:'Browser',computer_use:'Computer use',model:'Model',effort:'Effort'};
  const restartLabels = {normal:'Standard',full:'Full access','auto-review':'Auto review',off:'Off',
    temporary:'Temporary',personal:'Personal',ego:'Ego',view:'View',control:'Control'};
  function restartButton(text, click) {
    const b = document.createElement('button');
    b.type = 'button'; b.textContent = text; b.onclick = click;
    return b;
  }
  async function loadPermissions(context) {
    if (!context.permissions) return;
    const cap = await context.permissions().catch(()=>null);
    if (!cap || picking !== context || !settings.open) return;
    const box = context.box = document.createElement('section');
    box.className = 'restart-options';
    switchFoot.before(box);
    if (!cap.enabled) {
      const why = cap.reason || 'Unavailable';
      box.textContent = (context.stopped ? 'Resume with new settings: ' : 'Permissions here: ') + why;
      return;
    }
    context.cap = cap;
    context.changes = {};
    if (context.stopped) {
      switchUse.textContent='Resume';
      paintSwitchChoice(chosenRoute(),selectedModel());
    }
    const rows = document.createElement('div');
    rows.hidden = true;
    const fold = restartButton('', () => {
      rows.hidden = !rows.hidden;
      fold.setAttribute('aria-expanded', String(!rows.hidden));
      fold.querySelector('svg').setAttribute('viewBox',rows.hidden?'0 0 110 24':'90 0 20 24');
    });
    fold.setAttribute('aria-label','Permissions');
    fold.setAttribute('aria-expanded','false');
    fold.innerHTML = '<svg viewBox="0 0 110 24" aria-hidden="true"><path d="M12 3 4 6v5q0 6 8 10 8-4 8-10V6Z M32 12h18M41 3a9 9 0 1 0 .01 0M41 3q-8 9 0 18 8-9 0-18 M61 4h18v13H61ZM70 17v3m-5 0h10 M95 9l6 6 6-6"/></svg>';
    box.append(fold, rows);
    for (const key of ['access','browser_mode','computer_use']) {
      const item = cap.controls[key], choices = document.createElement('div');
      choices.hidden = true;
      const row = restartButton(restartNames[key], () => {
        choices.hidden = !choices.hidden;
        row.setAttribute('aria-expanded',String(!choices.hidden));
      });
      const value = document.createElement('span');
      const icon=fold.querySelector('svg').cloneNode(true);
      icon.setAttribute('viewBox', String(rows.childElementCount/2*29)+' 0 24 24');
      icon.style.width='18px';
      row.prepend(icon);
      value.textContent = restartLabels[item.value] || 'Unavailable';
      row.append(value); rows.append(row,choices);
      if (!item.can_change) {row.disabled=true; choices.hidden=false; choices.textContent=item.change_reason; continue;}
      for (const option of item.options) {
        const b = restartButton(restartLabels[option], () => {
          if (key==='browser_mode') {
            delete context.changes.browser_auth;
            delete context.changes.personal_browser;
            rows.querySelector('.restart-auth')?.remove();
            if (option==='ego' && option!==item.value) {
              const auth=document.createElement('div');
              auth.className='restart-auth';
              choices.after(auth);
              for (const mode of ['public','login']) {
                const button=restartButton(mode==='public'?'No sign-in':'Sign in',()=>{
                  context.changes.browser_auth=mode;
                  for (const other of auth.children) other.setAttribute('aria-pressed',String(other===button));
                  paintSwitchChoice(chosenRoute(), selectedModel());
                });
                button.disabled=!egoAuthAvailable(mode) || mode==='login' && catalog?.browser_ego_profiles?.login_count>1;
                auth.append(button);
              }
              if ([...auth.children].every(b=>b.disabled)) auth.textContent='Choose a profile on Desktop.';
            } else if (option==='personal' && option!==item.value && chosenRoute()?.personal_browser?.id) {
              context.changes.personal_browser=chosenRoute().personal_browser.id;
            }
          }
          if (option === item.value) delete context.changes[key];
          else context.changes[key] = option;
          value.textContent = restartLabels[option];
          for (const other of choices.children) other.setAttribute('aria-pressed',String(other===b));
          row.classList.toggle('changed',option!==item.value);
          const risk=Object.entries(context.changes).some(([field,v])=>field==='browser_mode'?v!=='off':
            ['normal','auto-review','full','off','view','control'].indexOf(v)>
            ['normal','auto-review','full','off','view','control'].indexOf(cap.controls[field].value));
          switchUse.textContent = risk?'Review changes':context.stopped?'Resume':Object.keys(context.changes).length?'Restart once':'Use';
          paintSwitchChoice(chosenRoute(), selectedModel());
        });
        b.setAttribute('aria-pressed',String(option===item.value));
        choices.append(b);
      }
    }
    positionModelSheet();
  }
  function restartChanges(context, item) {
    const changes = {...context.changes};
    if (item.model!==context.model) changes.model=item.model;
    if (effort.value && effort.value!==context.initialEffort) changes.effort=effort.value;
    return changes;
  }
  async function applyRestart(context, item, next) {
    if (context.busy || !item || !next || !switchChoiceShown() || switchUse.disabled) return;
    const changes = restartChanges(context,item);
    if (!Object.keys(changes).length) return;
    const harness = ({claude:'claude-code',codex:'codex-cli',antigravity:'gemini'})[context.harness] || context.harness;
    if (providerFor(item)!==context.family || harness && harness!==next.id) {
      modelNotice.hidden=false; modelNotice.textContent='Keep the current provider and harness.'; return;
    }
    context.busy=true;
    const body = settings.querySelector('.spawn-body');
    body.inert=true;
    try {
      const plan = await context.cap.run({reconfigure:changes,check_only:true});
      if (picking!==context || !settings.open) return;
      if (plan.expands.length) {
        const review = document.createElement('dialog');
        review.className='restart-review';
        const title=document.createElement('h2');
        title.textContent='Review changes';
        review.append(title);
        const who=document.createElement('p');
        who.textContent=context.targetLabel || 'Current conversation';
        review.append(who);
        const summary=document.createElement('p');
        summary.textContent=plan.action==='restart'?'Restart once on this computer':'Resume on this computer';
        review.append(summary);
        for (const [key,label] of Object.entries(restartNames)) {
          const a=plan.before[key], b=plan.after[key];
          if (a===b) continue;
          const line=document.createElement('p');
          line.textContent=label+'   '+(restartLabels[a]||a||'Default')+' → '+(restartLabels[b]||b||'Default');
          review.append(line);
        }
        const note=document.createElement('p');
        note.textContent=(changes.access==='full'?'Full access bypasses approvals and may remove sandbox limits. ':'')+
          (changes.browser_auth==='login'||changes.browser_mode==='personal'?'Uses a signed-in browser. ':'')+
          (changes.computer_use==='control'?'Allows screen control. ':'')+'Draft kept. Nothing will be sent.';
        review.append(note);
        const cancel=restartButton('Cancel',()=>review.close());
        const approve=restartButton('Apply changes',()=>review.close('yes'));
        review.onkeydown=e=>{if(e.key==='Enter')e.preventDefault();};
        review.append(cancel,approve); settings.append(review);
        const confirmed = new Promise(resolve=>review.onclose=()=>resolve(review.returnValue==='yes'));
        review.showModal(); cancel.focus();
        const accepted=await confirmed;
        review.remove();
        if (!accepted || picking!==context || !settings.open) return;
      }
      await context.cap.run({reconfigure:changes,check_only:false,review:plan.review});
      if (picking===context) settings.close();
    } catch (error) {
      if (picking===context) {
        modelNotice.hidden=false;
        modelNotice.textContent=error?.unknown ? 'Restart not confirmed. Check the agent before retrying.'
          : 'Check the agent and review settings again.';
      }
    } finally {
      body.inert=false; context.busy=false;
    }
  }
  function pickModel(options) {
    if (sheet.open || settings.open) return;
    if (picking) finishPicking();
    picking = {...options, saved:[catalog, modelIndex, machineSlug], savedEffort:effort.value, savedHarness:harness.value};
    machineSlug = options.machine || '';
    catalog = undefined;
    providerTabs.replaceChildren();
    modelList.replaceChildren();
    modelNotice.hidden = true;
    switchUse.disabled = true;
    switchFoot.hidden = false;
    void loadPermissions(picking);
    settings.classList.add('is-switching');
    settings.showModal();
    resizeLaunch();
    positionModelSheet();
    loadCatalog();
  }
  switchUse.onclick = () => {
    const item = selectedModel(), next = chosenRoute(), {choose} = picking;
    if (picking.stopped || Object.keys(picking.changes || {}).length) {
      if (picking.cap) return applyRestart(picking,item,next);
      return;
    }
    if (!item || !next || !switchChoiceShown()) return;
    settings.close();
    choose({label:modelLabel(item), family:providerFor(item), value:{provider:item.provider, model:item.model, harness:next.id,
      ...(effort.value ? {effort:effort.value} : {}), ...(Number.isInteger(item.url_index) ? {url_index:item.url_index} : {})}});
  };
  window.OrreryMobileModelPicker = Object.freeze({open:pickModel});
  function finishPicking() {
    if (settings.open) return;
    if (picking) {
      catalogRequest?.abort();
      [catalog, modelIndex, machineSlug] = picking.saved;
      fill(effort, [[picking.savedEffort, '']]);
      fill(harness, [[picking.savedHarness, '']]);
      picking.box?.remove();
      switchUse.textContent='Use';
      picking = null;
      pickerProvider = '';
      switchFoot.hidden = true;
      settings.classList.remove('is-switching');
    }
    selects.get(harness)?.close();
    modelChip.setAttribute('aria-expanded', 'false');
    if (sheet.open && !editor.hidden) modelChip.focus({preventScroll:true});
  }
  settings.addEventListener('close', finishPicking);
  let lastLaunchVisibleHeight = null;
  function resizeLaunch() {
    if (!sheet.open && !settings.open) return;
    const viewport = window.visualViewport;
    const height = viewport?.height ?? innerHeight;
    const previousHeight = lastLaunchVisibleHeight;
    lastLaunchVisibleHeight = height;
    const heightChanged = previousHeight !== null && Math.abs(height - previousHeight) > .5;
    const bottom = Math.max(0, innerHeight - height - (viewport?.offsetTop ?? 0));
    for (const dialog of [sheet, settings]) {
      dialog.style.setProperty('--spawn-visible-height', height + 'px');
      dialog.style.setProperty('--spawn-visible-bottom', bottom + 'px');
    }
    sheet.toggleAttribute('data-picker-compact', height <= 540);
    if (heightChanged) treeView?.revealView?.();
    if (settings.open) positionModelSheet();
    positionMachineRow();
  }
  window.addEventListener('resize', resizeLaunch);
  window.visualViewport?.addEventListener('resize', resizeLaunch);
  window.visualViewport?.addEventListener('scroll', resizeLaunch);
  sheet.addEventListener('scroll', positionMachineRow, {passive:true});
  for (const [control, menu, available] of [
    [computer, computerMenu, computerModes], [browser, browserMenu, browserModes],
  ]) {
    const tool = control.closest('.spawn-tool');
    control.addEventListener('blur', () => {delete tool.dataset.hint;});
    tool.addEventListener('pointerleave', event => {
      if (event.pointerType === 'mouse') delete tool.dataset.hint;
    });
    control.onclick = event => {
      if (available()) {
        if (menu.matches(':popover-open')) menu.hidePopover();
        else if (control.getAttribute('aria-disabled') !== 'true') {
          menu.showPopover({source:control});
          const anchor = control.getBoundingClientRect(), bounds = menu.getBoundingClientRect();
          menu.style.left = Math.max(12, Math.min(anchor.left, innerWidth - bounds.width - 12)) + 'px';
          menu.style.top = Math.max(12, anchor.top - bounds.height - 6) + 'px';
          menu.querySelector('[aria-pressed=true]:not([hidden])')?.focus({preventScroll:true});
        }
        return;
      }
      control.setAttribute('aria-checked', String(control.getAttribute('aria-checked') !== 'true'));
      dismissToolHelp();
      if (event.pointerType === 'touch' || matchMedia('(hover: none)').matches) tool.dataset.hint = 'shown';
    };
    menu.addEventListener('toggle', () => {
      if (available()) control.setAttribute('aria-expanded', String(menu.matches(':popover-open')));
    });
  }
  modelSearch.oninput = () => {
    renderModels();
    if (picking) paintSwitchChoice(chosenRoute(), selectedModel());
  };
  harness.onchange = () => {
    if (picking) picking.harness = harness.value;
    updateRoute();
  };
  directory.onchange = () => {
    paintFolderSelection();
    syncBrowser(chosenRoute());
    canReview();
    loadSelectedTrees();
  };
  function toggleWorktreeMode(mode) {
    if (!activeTreeData()) return;
    if (mode === 'create' && activeTreeData().create !== true) return;
    if (!folderOpen()) {
      openFolderPicker(mode);
      return;
    }
    if (mode === 'create') {
      worktreeIntent = 'create';
      treeInitialChoice = null;
      if (pendingTree?.checkout?.mode === 'create') {
        treeView?.enterCreateMode?.();
        worktreeIntent = 'create';
        setFolderUseLabel();
        paintWorktreeToggle();
        updateFolderUseButton();
        treeView?.focusMode?.('create');
        return;
      }
      pendingTree = null;
      setFolderUseLabel();
      paintWorktreeToggle();
      updateFolderUseButton();
      if (treeView?.enterCreateMode) treeView.enterCreateMode();
      worktreeIntent = 'create';
      treeView?.focusMode?.('create');
      return;
    }
    worktreeIntent = 'join';
    treeInitialChoice = null;
    if (pendingTree?.checkout?.mode === 'use') {
      treeView?.enterJoinMode?.();
      worktreeIntent = 'join';
      setFolderUseLabel();
      paintWorktreeToggle();
      updateFolderUseButton();
      treeView?.focusMode?.('join');
      return;
    }
    pendingTree = null;
    if (treeView?.enterJoinMode) treeView.enterJoinMode();
    worktreeIntent = 'join';
    pendingTree = null;
    setFolderUseLabel();
    paintWorktreeToggle();
    updateFolderUseButton();
    treeView?.focusMode?.('join');
  }
  worktreeNew.onclick = () => toggleWorktreeMode('create');
  worktreeJoin.onclick = () => toggleWorktreeMode('join');
  folderChip.onclick = () => folderOpen() ? closeFolderPicker() : openFolderPicker();
  folderLocations.onclick = () => {
    folderRootsOpen = !folderRootsOpen;
    if (folderRootsOpen) resetTreeView();
    else loadPickerTrees(folderBrowse?.breadcrumbs.at(-1));
    if (folderRootsOpen) {
      stopFolderRequest();
      folderSearch.value = '';
      folderMatches = null;
    }
    paintFolderBrowser();
    folderStatusMessage(folderRootsOpen || folderBrowse?.directories.length ? '' : 'No subfolders.');
  };
  folderSearch.oninput = searchFolders;
  folderSearch.onkeydown = event => {
    if (event.isComposing || !['ArrowDown', 'Enter'].includes(event.key)) return;
    event.preventDefault();
    const first = folderList.firstElementChild;
    if (event.key === 'Enter') first?.click();
    else first?.focus();
  };
  folderUse.onclick = () => {
    if (pendingTree) {
      chooseFolder(folderChoices.get(pendingTree.index) || {path:pendingTree.path,index:pendingTree.index}, pendingTree);
      return;
    }
    const target = folderBrowse?.breadcrumbs?.at(-1);
    if (target) chooseFolder(target);
  };
  folderRetry.onclick = () => folderRetryAction?.();
  effort.onchange = () => {syncEffort();canReview();};
  task.oninput = canReview;
  const mic = $('spawn-mic');
  const voiceWarning = $('spawn-voice-warning');
  task.addEventListener('beforeinput', () => {voiceWarning.hidden = true;});
  const taskOpen = () => sheet.open && !editor.hidden && !document.hidden;
  function stopTaskVoice() {
    if (mic.getAttribute('aria-pressed') === 'true') window.OrreryMobileTerminal.stopCommentDictation();
  }
  function voiceNotice(message) {
    voiceWarning.textContent = message;
    voiceWarning.hidden = false;
  }
  function writeTask(text) {
    const at = task.selectionStart;
    const part = text.slice(0, task.maxLength - task.value.length).replace(/[\uD800-\uDBFF]$/, '');
    task.setRangeText(part, at, at, 'end');
    task.dispatchEvent(new Event('input', {bubbles:true}));
    if (part !== text) voiceNotice('Task limit reached. Some words did not fit.');
    return true;
  }
  function finishTaskVoice() {
    mic.setAttribute('aria-busy', 'true');
    mic.title = mic.ariaLabel = 'Transcribing…';
    window.OrreryMobileTerminal.finishTaskDictation();
  }
  mic.onclick = () => {
    if (mic.getAttribute('aria-pressed') === 'true') return finishTaskVoice();
    if (window.readerVoiceBusy?.() || [...document.querySelectorAll('.workspace-reader-frame')].some(frame => frame.contentWindow?.readerVoiceBusy?.())) {
      return voiceNotice('End the call or dictation first.');
    }
    mic.setAttribute('aria-pressed', 'true');
    let complete = false;
    const status = state => {
      if (state === 'Starting') {voiceWarning.hidden = true;canReview();}
      if (state === 'Finished') complete = true;
    };
    const end = reason => {
      mic.setAttribute('aria-pressed', 'false');
      mic.removeAttribute('aria-busy');
      mic.title = mic.ariaLabel = 'Dictate task';
      if (!complete && voiceWarning.hidden) voiceNotice(reason || 'Dictation interrupted. Check the last words.');
    };
    const started = window.OrreryMobileTerminal?.startCommentDictation(writeTask, end, status, taskOpen);
    if (!started && mic.getAttribute('aria-pressed') === 'true') end('Voice input unavailable.');
  };
  editor.onsubmit = reviewSelection;
  $('spawn-edit').onclick = () => {show('editor');reviewButton.focus({preventScroll:true});};
  $('spawn-confirm').onclick = launch;
  document.addEventListener('orrery-mobile-input-ready', enabled);
  enabled();
})();
