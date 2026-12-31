(() => {
  'use strict';
  if (location.pathname === '/reader-pane') {
    document.documentElement.dataset.readerPane = '';
    if (window.parent !== window) {
      try { window.OrreryMobilePane = window.parent.OrreryMobileWorkspace?.viewFor(window.frameElement); }
      catch (_) { /* Only an admitted workspace can bind the Reader. */ }
    }
    if (window.OrreryMobilePane) document.addEventListener('orrery-mobile-input-ready', () => initComposer(), {once:true});
    return;
  }

  const $ = selector => document.querySelector(selector);
  const svgNS = 'http://www.w3.org/2000/svg';
  const main = $('#mobile-main'), graph = $('#graph-panel'), graphSvg = $('#gsvg');
  const theme = $('#mobile-theme'), sidebar = $('.mobile-sidebar');
  const landscape = matchMedia('(orientation: landscape)');
  const cards = new Map(), weightByLayout = new Map();
  const graphRatios = {x: .62, y: .49};
  const bindings = new WeakMap(), identities = new Map();
  const graphView = () => window.OrreryMobileGraph;
  let opened = [], draft = new Set(), layout = 'graph', active = false, picking = false;
  let returnLayout = null, graphOnly = false, readerReady = false, readerSelection = null;

  function node(tag, cls, text) {
    const result = document.createElement(tag);
    if (cls) result.className = cls;
    if (text) result.textContent = text;
    return result;
  }
  function button(label, symbol) {
    const result = node('button', 'icon-button');
    result.type = 'button';
    result.title = label;
    result.setAttribute('aria-label', label);
    result.innerHTML = '<svg class="mobile-icon" aria-hidden="true"><use href="#icon-' + symbol + '"></use></svg>';
    return result;
  }
  const tools = node('div', 'workspace-tools');
  const open = button('Open agent workspace', 'agent-panes');
  const workspaceControls = node('div', 'workspace-toolbar workspace-controls');
  const layoutControls = node('nav', 'icon-group');
  layoutControls.setAttribute('aria-label', 'Workspace layout');
  const alongside = button('Graph and agent panes', 'graph');
  const full = button('Agent panes only', 'agent-panes');
  const add = button('Add agents', 'plus');
  const back = button('Back to graph', 'close');
  layoutControls.append(alongside, full);
  const options = node('button','icon-button workspace-options','⋯');
  options.title = 'Workspace actions';
  options.setAttribute('aria-label','Workspace actions');
  const menu = node('dialog','reader-tools workspace-menu');
  menu.setAttribute('aria-label','Workspace actions');
  const worktreesItem = node('button','reader-icon workspace-menu-worktrees','Worktrees');
  worktreesItem.type = 'button';
  worktreesItem.dataset.workspaceAction = 'worktrees';
  worktreesItem.setAttribute('aria-pressed','false');
  worktreesItem.onclick = () => {
    menu.close();
    const actions = window.OrreryMobileWorkspaceActions;
    const active = actions?.worktreesOn?.() === true;
    if (!active && layout === 'full') {layout = 'graph';render();}
    actions?.toggleWorktrees?.(!active);
  };
  const orbitItem = node('button','reader-icon workspace-menu-orbit','Orbit controls');
  orbitItem.type = 'button';
  orbitItem.dataset.workspaceAction = 'orbit';
  orbitItem.onclick = () => {menu.close();window.OrreryMobileWorkspaceActions?.openOrbit?.(options);};
  const usage = node('button','reader-icon usage-card','Usage');
  usage.append(node('span','provider-grid'));
  usage.onclick = () => {menu.close();window.OrreryUsage.open(options);};
  menu.append(worktreesItem, orbitItem, usage);
  for(const [id,label] of [['model-open','Machine resources'],['mobile-theme','Theme']]){
    const item=node('button','reader-icon',label);
    item.onclick=()=>{menu.close();$('#'+id).click();};
    menu.append(item);
  }
  const done=node('button','reader-icon','Done');
  done.onclick=()=>menu.close();
  menu.append(done);
  document.body.append(menu);
  options.onclick=()=>{
    window.OrreryUsage.summary(usage.lastChild);
    const active = window.OrreryMobileWorkspaceActions?.worktreesOn?.() === true;
    worktreesItem.setAttribute('aria-pressed', String(active));
    worktreesItem.title = active ? 'Hide Worktrees' : 'Show Worktrees';
    worktreesItem.setAttribute('aria-label', worktreesItem.title);
    menu.showModal();
  };
  workspaceControls.append(back, layoutControls, add, options);
  const graphTools = node('div', 'workspace-toolbar workspace-graph-tools');
  const graphCommit = node('button', 'workspace-commit', 'Open agents');
  graphCommit.type = 'button';
  const graphCancel = button('Cancel graph selection', 'close');
  const graphSearch = button('Search the agent list', 'search');
  graphTools.append(graphSearch, graphCommit, graphCancel);
  theme.before(tools);
  tools.append(open, workspaceControls, graphTools, theme);

  const pickIcon = document.createElementNS(svgNS, 'symbol');
  pickIcon.id = 'icon-terminal-pick';
  pickIcon.setAttribute('viewBox', '0 0 24 24');
  pickIcon.innerHTML = '<path d="M9 4H5a1 1 0 0 0-1 1v4m11-5h4a1 1 0 0 1 1 1v4M4 15v4a1 1 0 0 0 1 1h4m11-5v4a1 1 0 0 1-1 1h-4m-7-8 2.5 2.5 5-5"></path>';
  $('.icon-library').append(pickIcon);
  const panesIcon = document.createElementNS(svgNS, 'symbol');
  panesIcon.id = 'icon-agent-panes';
  panesIcon.setAttribute('viewBox', '0 0 24 24');
  panesIcon.innerHTML = '<rect x="3" y="5" width="18" height="14" rx="2"></rect><path d="M12 5v14"></path>';
  $('.icon-library').append(panesIcon);
  const chooseFromGraph = button('Select agents on the graph', 'terminal-pick');
  $('.graph-toolbar-actions').prepend(chooseFromGraph);
  const picker = node('dialog', 'workspace-picker');
  picker.setAttribute('aria-label', 'Open agents');
  const pickerHead = node('div', 'workspace-picker-head');
  const pickerGraph = button('Select from the graph', 'graph');
  const dismissPicker = button('Close agent picker', 'close');
  dismissPicker.autofocus = true;
  pickerHead.append(node('h2', '', 'Open agents'), pickerGraph, dismissPicker);
  const search = node('input', 'workspace-picker-search');
  search.type = 'search';
  search.placeholder = 'Find an agent';
  search.setAttribute('aria-label', 'Find an agent');
  const scopes = node('div', 'workspace-scopes');
  const live = button('Live agents', 'working'), past = button('Past agents', 'past-agents');
  const liveCount = node('span'), pastCount = node('span');
  live.append(liveCount);
  past.append(pastCount);
  scopes.append(live, past);
  const periods = node('div', 'workspace-periods');
  const roster = node('div', 'workspace-roster');
  let showPast = false, days = 30, pendingRoster = null, historyRows = [], historyError = false;
  const selectedRefs = new Map();
  function switchScope(value) {
    showPast = value;
    roster.scrollTop = 0;
    populatePicker();
  }
  live.onclick = () => switchScope(false);
  past.onclick = () => switchScope(true);
  for (const period of [7, 30, 0]) {
    const label = period ? 'Last ' + period + ' days' : 'All history';
    const option = node('button', '', period ? period + 'd' : '∞');
    option.type = 'button';
    option.title = label;
    option.setAttribute('aria-label', label);
    option.dataset.days = period;
    option.onclick = () => {days = period; switchScope(true);};
    periods.append(option);
  }
  const pickerActions = node('div', 'workspace-picker-actions');
  const apply = node('button', 'workspace-commit', 'Open agents');
  apply.type = 'button';
  pickerActions.append(apply);
  picker.append(pickerHead, scopes, search, periods, roster, pickerActions);
  document.body.append(picker);

  const orbitSummary = node('div', 'workspace-orbit-summary');
  orbitSummary.hidden = true;
  const orbitSummaryButton = node('button', 'workspace-orbit-summary-button');
  orbitSummaryButton.type = 'button';
  orbitSummaryButton.title = 'Orbit controls';
  orbitSummaryButton.setAttribute('aria-label', 'Orbit controls');
  const orbitSummaryText = node('span', 'workspace-orbit-summary-text', '24h · — working · — waiting ›');
  orbitSummaryButton.append(orbitSummaryText);
  orbitSummaryButton.onclick = () => window.OrreryMobileWorkspaceActions?.openOrbit?.(orbitSummaryButton);
  orbitSummary.append(orbitSummaryButton);
  graph.append(orbitSummary);

  const panes = node('section', 'workspace-panes');
  panes.setAttribute('aria-label', 'Agent workspace');
  main.append(panes);

  function setCount() {
    for (const control of [apply, graphCommit]) {
      const label = draft.size ? (opened.length ? 'Show ' : 'Open ') + draft.size : 'Open agents';
      control.textContent = label;
      control.title = label;
      control.setAttribute('aria-label', label);
      control.disabled = draft.size === 0;
    }
  }
  // The graph may cover just the last few minutes. Load the other periods
  // once per opening, independently of the graph and its existing refresh.
  async function loadRoster() {
    pendingRoster?.abort();
    const request = new AbortController();
    pendingRoster = request;
    try {
      const response = await fetch('/view/snapshot?window=all', {
        signal:request.signal, cache:'no-store', credentials:'same-origin', referrerPolicy:'no-referrer',
      });
      if (!response.ok) throw Error();
      const data = await response.json();
      if (data.schema !== 1 || !Array.isArray(data.agents)) throw Error();
      if (pendingRoster === request) historyRows = data.agents;
    } catch {
      if (pendingRoster === request) historyError = true;
    } finally {
      if (pendingRoster === request) {
        pendingRoster = null;
        if (picker.open) refreshPicker();
      }
    }
  }
  picker.onclose = () => {
    if (picker.open) return;
    pendingRoster?.abort();
    pendingRoster = null;
    historyRows = [];
  };
  function refreshPicker() {
    const scroll = roster.scrollTop;
    const focused = OrreryPeople.target(document.activeElement);
    populatePicker();
    roster.scrollTop = scroll;
    if (focused) [...roster.querySelectorAll('input')].find(input=>OrreryPeople.target(input)===focused)?.focus({preventScroll:true});
  }
  function populatePicker() {
    if (composing()) {
      const allowed = new Set(graphView().agents().map(agent => agent.name));
      for (const row of roster.querySelectorAll('.workspace-agent-choice[data-peer]')) {
        if (!allowed.has(OrreryPeople.target(row.querySelector('input')))) row.remove();
      }
      return;
    }
    const term = search.value.trim().toLocaleLowerCase();
    // A resumed agent may already be back in the graph. Keep one row per
    // name, with the current observation taking precedence over history.
    const agents = new Map(historyRows.map(agent => [agent.name, agent]));
    for (const agent of graphView().agents()) agents.set(agent.name, agent);
    const cutoff = Date.now() / 1000 - days * 86400;
    const current = [], previous = [];
    for (const agent of agents.values()) {
      if (OrreryMobileProfile.mailOnly(agent)) continue;
      if (!window.OrreryMobileNetwork.isPast(agent)) current.push(agent);
      else if (!days || agent.last_active >= cutoff) previous.push(agent);
    }
    liveCount.textContent = current.length;
    pastCount.textContent = pendingRoster ? '…' : historyError ? '–' : previous.length;
    live.setAttribute('aria-label', 'Live agents: ' + liveCount.textContent);
    past.setAttribute('aria-label', 'Past agents: ' + pastCount.textContent);
    live.setAttribute('aria-pressed', String(!showPast));
    past.setAttribute('aria-pressed', String(showPast));
    periods.hidden = !showPast;
    for (const option of periods.children) option.setAttribute('aria-pressed', String(Number(option.dataset.days) === days));
    roster.replaceChildren();
    if (showPast && historyError) {
      const retry = node('button', 'workspace-retry', 'History unavailable · Retry');
      retry.type = 'button';
      retry.onclick = () => {historyError = false; loadRoster(); populatePicker();};
      roster.append(retry);
    }
    const rows = showPast ? previous.sort((a,b) => b.last_active - a.last_active) : current;
    for (const agent of rows) {
      if (!OrreryPeople.matches(agent, term)) continue;
      const row = node('label', 'workspace-agent-choice');
      if (agent.isRemote) row.dataset.peer = '';
      const mark = node('input');
      mark.type = 'checkbox';
      mark.checked = draft.has(agent.name);
      OrreryPeople.identify(mark,agent.name,'agent');
      mark.onchange = () => {
        if (mark.checked) {
          draft.add(agent.name);
          if (agent.mail_instance_id && agent.mail_agent_id) {
            selectedRefs.set(agent.name, {mail_instance_id:agent.mail_instance_id, mail_agent_id:agent.mail_agent_id});
          }
        } else {
          draft.delete(agent.name);
          selectedRefs.delete(agent.name);
        }
        setCount();
      };
      OrreryPeople.draw(row, agent, term);
      const meter = OrreryMobileProfile.contextMeter(agent);
      if (meter) {
        mark.setAttribute('aria-description', meter.title);
        row.append(meter);
      }
      row.append(mark);
      roster.append(row);
    }
    if (term) {
      const count = roster.querySelectorAll('.workspace-agent-choice').length;
      if (count) roster.prepend(node('p', 'agent-search-note', count + (count === 1 ? ' match' : ' matches')));
    }
    if (!roster.children.length) roster.append(node('p', 'empty', pendingRoster ? 'Loading…' :
      term ? 'No matching agents' : showPast ? 'No past agents' : 'No live agents'));
    setCount();
  }
  function openPicker(selection = opened, origin = null) {
    if (!readerReady) return;
    readerSelection = origin;
    if (selection !== draft) selectedRefs.clear();
    draft = new Set(selection);
    search.value = '';
    days = 30;
    historyError = false;
    historyRows = [];
    loadRoster();
    switchScope(false);
    if (!picker.open) picker.showModal();
  }
  function paintGraphChecks() {
    for (const item of graphSvg.querySelectorAll('.node[data-name]')) {
      const selected = picking && draft.has(item.dataset.name);
      item.classList.toggle('workspace-picked', selected);
      if (picking) item.setAttribute('aria-pressed', String(selected));
      else item.removeAttribute('aria-pressed');
      const old = item.querySelector('.workspace-check');
      if (selected && !old) {
        const mark = document.createElementNS(svgNS, 'g');
        mark.setAttribute('class', 'workspace-check');
        mark.setAttribute('aria-hidden', 'true');
        mark.setAttribute('pointer-events', 'none');
        mark.innerHTML = '<circle class="workspace-check-disc" cx="19" cy="-20" r="8"></circle><path class="workspace-check-mark" d="M15.5 -20l2.5 2.5 4.5-5"></path>';
        item.append(mark);
      } else if (!selected && old) old.remove();
    }
  }
  function toggleAgent(name) {
    if (OrreryMobileProfile.mailOnly(OrreryMobileProfile.agent(name))) {
      OrreryMobileProfile.showAgentActivity(name, 'mail');
      return;
    }
    if (draft.has(name)) {draft.delete(name); selectedRefs.delete(name);}
    else draft.add(name);
    paintGraphChecks();
    setCount();
  }
  new MutationObserver(paintGraphChecks).observe(graphSvg, {childList:true});

  function startGraphPick(selection = opened) {
    if (!readerReady) return;
    if (selection !== draft) selectedRefs.clear();
    draft = new Set(selection);
    if (picker.open) picker.close();
    if (readerSelection) window.OrreryMobileTerminal.close();
    returnLayout = layout;
    if (active && layout === 'full') layout = 'graph';
    graphView().show();
    picking = true;
    graphView().pickWith(toggleAgent);
    render();
    graphCommit.focus({preventScroll:true});
  }
  function stopGraphPick(restore) {
    picking = false;
    graphView().pickWith(null);
    if (restore && returnLayout) layout = returnLayout;
    returnLayout = null;
    paintGraphChecks();
  }
  function openSelection() {
    if (!draft.size) return;
    if (opened.some(name => !draft.has(name) && !canRemove(name))) {
      (picking ? graphCommit : apply).title = 'Check the pending input before closing its pane';
      return;
    }
    for (const name of opened) if (!draft.has(name)) removeCard(name);
    for (const name of draft) if (!identities.has(name)) {
      identities.set(name, readerSelection?.name === name ? readerSelection.identity : selectedRefs.get(name) || window.OrreryMobileIdentity.forName(name));
    }
    opened = [...draft];
    if (picker.open) picker.close();
    if (readerSelection && $('#terminal-sheet').open) window.OrreryMobileTerminal.close();
    readerSelection = null;
    stopGraphPick(true);
    graphView().show();
    if (opened.length===1 && document.body.hasAttribute('data-phone-shell')) layout='full';
    active = true;
    render();
    add.focus({preventScroll:true});
  }
  function paintHeader() {
    open.hidden = !readerReady || active || picking;
    workspaceControls.hidden = !active || picking;
    graphTools.hidden = !picking;
    chooseFromGraph.hidden = !readerReady || picking;
    for (const [control, selected] of [[alongside,layout === 'graph'], [full,layout === 'full']]) {
      control.classList.toggle('active', selected);
      control.setAttribute('aria-pressed', String(selected));
    }
  }

  function canRemove(name) {
    return cards.get(name)?.firstElementChild?.contentWindow?.OrreryMobileTerminal?.canLeave() !== false;
  }

  function removeCard(name) {
    const card = cards.get(name), frame = card?.firstElementChild;
    if (frame) {
      leaveComposer(frame);
      frame.contentWindow?.OrreryMobileTerminal?.close(true,true);
    }
    card?.remove();
    cards.delete(name);
    identities.delete(name);
    for (const weights of weightByLayout.values()) weights.delete(name);
  }

  function loadingName(name) {
    const {demoSync, demo} = document.documentElement.dataset;
    if (demoSync !== 'ready' || demo === 'on' || window.OrreryDemo?.on) return 'Agent';
    const agent = graphView().agents().find(a => a.name === name);
    return agent?.displayName || agent?.name || 'Agent';
  }

  function cardFor(name) {
    if (cards.has(name)) return cards.get(name);
    const card = node('section', 'workspace-card');
    OrreryPeople.identify(card,name);
    const loading = node('div', 'workspace-loading');
    const label = node('strong');
    const status = node('span', '', 'Loading conversation…');
    status.setAttribute('role','status');
    loading.append(label,status);
    card.setAttribute('aria-busy','true');
    const frame = node('iframe', 'workspace-reader-frame');
    function title() {
      if (OrreryPeople.masked()) delete card.dataset.name;
      else card.dataset.name = name;
      label.textContent = loadingName(name);
      frame.title = 'Reading View for ' + label.textContent;
      card.setAttribute('aria-label', label.textContent);
    }
    title();
    const current = () => cards.get(name) === card && card.firstElementChild === frame;
    const delay = setTimeout(() => {status.textContent='Still loading conversation…';}, 8000);
    function complete() {
      clearTimeout(delay);
      card.removeAttribute('aria-busy');
      loading.remove();
      frame.inert = false;
    }
    frame.inert = true;
    frame.src = '/reader-pane';
    frame.allow = 'clipboard-write';
    bindings.set(frame, {
      name, identity:identities.get(name), parent:window,
      compact: () => opened.length > 1,
      add: () => add.click(),
      alongside: () => alongside.click(),
      expand: () => activateComposer(frame),
      fold: () => leaveComposer(frame),
      close: () => closePane(frame),
      openPeer: (agent, identity) => {
        if (!opened.includes(agent)) {
          identities.set(agent, identity);
          opened.push(agent);
          render();
        }
        cardFor(agent).firstElementChild.focus({preventScroll:true});
      },
      title,
      ready: () => requestAnimationFrame(() => {
        if (current() && loading.isConnected) {complete();paneHeaders();}
      }),
      unavailable: () => {
        if (!current() || !loading.isConnected) return;
        complete();
        const note = node('p', 'workspace-unavailable', 'Reader unavailable');
        note.setAttribute('role', 'status');
        const retry = node('button', '', 'Retry');
        retry.onclick = () => {
          if (!current()) return;
          bindings.delete(frame);
          cards.delete(name);
          card.remove();
          render();
        };
        const close = node('button', '', 'Close');
        close.onclick = () => closePane(frame);
        note.append(retry,close);
        card.append(note);
      },
    });
    frame.addEventListener('load', () => {
      paneHeaders();
      if (!frame.contentDocument?.defaultView?.OrreryMobilePane) bindings.get(frame)?.unavailable();
    });
    card.append(frame,loading);
    cards.set(name, card);
    panes.append(card);
    return card;
  }

  function labelPin(pin) {
    const agent = OrreryPeople.masked() ? 'Agent' : OrreryPeople.target(pin);
    pin.title = 'Add ' + agent + ' to the workspace';
    pin.setAttribute('aria-label',pin.title);
  }

  OrreryPeople.onDemoChange(() => {
    document.querySelectorAll('.workspace-add-agent').forEach(labelPin);
    for (const card of cards.values()) {
      const frame = card.firstElementChild;
      bindings.get(frame)?.title();
      frame.contentWindow?.OrreryMobileComposer?.updateLabels();
    }
  });

  const composeBackdrop = node('div', 'workspace-compose-backdrop');
  composeBackdrop.hidden = true;
  document.body.append(composeBackdrop);
  let composeFrame, inertWorkspace = [];

  let viewportFrame;
  function resizeWorkspaceViewport() {
    const v = window.visualViewport;
    const {width, height, offsetTop:y, offsetLeft:x} = v || {
      width:innerWidth, height:innerHeight, offsetLeft:0, offsetTop:0,
    };
    if (!height || !width) return;
    const style = document.body.style;
    style.setProperty('--workspace-visible-height', height + 'px');
    style.setProperty('--workspace-y', y + 'px');
    style.setProperty('--workspace-x', x + 'px');
    style.setProperty('--workspace-right', Math.max(0,innerWidth-x-width) + 'px');
    style.setProperty('--workspace-bottom', Math.max(0,innerHeight-y-height) + 'px');
  }
  function queueViewport() {
    if (!viewportFrame) viewportFrame = requestAnimationFrame(() => {
      viewportFrame = 0;
      resizeWorkspaceViewport();
      if (main.dataset.splitAxis !== outerAxis()) render();
    });
  }

  function leaveComposer(frame) {
    if (!frame || composeFrame !== frame) return;
    delete frame.dataset.composerOverlay;
    frame.style.removeProperty('--workspace-compose-height');
    composeFrame = null;
    composeBackdrop.hidden = true;
    for (const item of inertWorkspace) item.inert = false;
    inertWorkspace = [];
  }

  composeBackdrop.onclick = () => composeFrame?.contentWindow?.OrreryMobileComposer?.fold(true);

  function activateComposer(frame) {
    if (frame === composeFrame) return true;
    if (composeFrame) {
      composeFrame.contentWindow?.OrreryMobileComposer?.fold();
      if (composeFrame) return false;
    }
    composeFrame = frame;
    frame.dataset.composerOverlay = 'true';
    composeBackdrop.hidden = false;
    const card = frame.closest('.workspace-card');
    inertWorkspace = [$('body>header'), graph, sidebar, workspaceDivider,
      ...Array.from(panes.children).filter(item => item !== card)].filter(item => item && !item.inert);
    for (const item of inertWorkspace) item.inert = true;
    resizeWorkspaceViewport();
    return true;
  }

  function closePane(frame) {
    const card = frame.closest('.workspace-card');
    const name = OrreryPeople.target(card);
    if (!card || cards.get(name) !== card || !canRemove(name)) return;
    removeCard(name);
    opened = opened.filter(item => item !== name);
    active = opened.length > 0;
    if (opened.length===1 && document.body.hasAttribute('data-phone-shell')) layout='full';
    render();
    focusOrigin();
  }

  const length = (element, axis) => element.getBoundingClientRect()[axis === 'x' ? 'width' : 'height'];
  const clamp = (value, low, high) => Math.max(low, Math.min(high, value));

  function divider(title, axis, measure, applySize, finishSize) {
    const handle = node('div', 'workspace-divider');
    handle.tabIndex = 0;
    handle.dataset.axis = axis;
    handle.setAttribute('role', 'separator');
    handle.setAttribute('aria-orientation', axis === 'x' ? 'vertical' : 'horizontal');
    handle.setAttribute('aria-label', title);
    let gesture;
    const point = event => axis === 'x' ? event.clientX : event.clientY;
    function apply(value, state) {
      const {min, max, total} = state;
      if (min > max || total <= 0) return;
      const next = clamp(value, min, max);
      applySize(next, state);
      handle.setAttribute('aria-valuenow', Math.round(100 * next / total));
      return next;
    }
    handle.onpointerdown = event => {
      if (event.button !== 0 || gesture) return;
      handle.setPointerCapture(event.pointerId);
      gesture = {id:event.pointerId, start:point(event), state:measure()};
      handle.classList.add('workspace-dragging');
    };
    handle.onpointermove = event => {
      if (gesture?.id !== event.pointerId) return;
      gesture.next = apply(gesture.state.current + point(event) - gesture.start, gesture.state);
    };
    function finish(event, cancelled) {
      if (gesture?.id !== event.pointerId) return;
      const {state, next} = gesture;
      gesture = null;
      handle.classList.remove('workspace-dragging');
      if (next !== undefined) finishSize?.(cancelled ? null : next, state);
    }
    handle.onpointerup = event => finish(event, false);
    handle.onpointercancel = event => finish(event, true);
    handle.onlostpointercapture = event => finish(event, true);
    handle.onkeydown = event => {
      const steps = axis === 'x' ? {ArrowLeft:-24, ArrowRight:24} : {ArrowUp:-24, ArrowDown:24};
      const state = measure();
      let next;
      if (steps[event.key] !== undefined) next = apply(state.current + steps[event.key], state);
      else if (event.key === 'Home') next = apply(state.min, state);
      else if (event.key === 'End') next = apply(state.max, state);
      else return;
      event.preventDefault();
      if (next !== undefined) finishSize?.(next, state);
    };
    requestAnimationFrame(() => {
      if (!handle.isConnected) return;
      const state = measure();
      if (state.total > 0) {
        handle.setAttribute('aria-valuemin', Math.round(100 * state.min / state.total));
        handle.setAttribute('aria-valuemax', Math.round(100 * Math.max(state.min,state.max) / state.total));
        handle.setAttribute('aria-valuenow', Math.round(100 * state.current / state.total));
      }
    });
    return handle;
  }

  const outerAxis = () => landscape.matches ? 'x' : 'y';
  const paneAxis = () => layout === 'graph' ? (landscape.matches ? 'y' : 'x') : outerAxis();
  let workspaceDivider;
  function paintOuter(ratio) {
    main.style.setProperty('--workspace-graph', ratio + 'fr');
    main.style.setProperty('--workspace-pane', 1 - ratio + 'fr');
  }
  function makeOuterDivider(axis) {
    function endpoint(pixels, total) {
      const edge = Math.min(56, total / 8);
      if (pixels <= edge) return 'reader';
      if (total - pixels <= edge) return 'graph';
      return '';
    }
    const handle = divider('Resize graph and Reading View', axis, () => {
      const current = length(graph, axis), total = current + length(panes, axis);
      return {current, total, min:0, max:total};
    }, (pixels, {total}) => {
      paintOuter(pixels / total);
      const end = endpoint(pixels, total);
      handle.classList.toggle('workspace-at-edge', !!end);
      handle.setAttribute('aria-valuetext', end === 'reader' ? 'Reading View only'
        : end === 'graph' ? 'Graph only' : Math.round(100 * pixels / total) + '% Graph');
    }, (pixels, {total}) => {
      handle.classList.remove('workspace-at-edge');
      if (pixels === null) {
        paintOuter(graphRatios[axis]);
      } else {
        const end = endpoint(pixels, total);
        if (end) {
          if (picking) stopGraphPick(false);
          layout = end === 'reader' ? 'full' : 'graph';
          active = end === 'reader';
          graphOnly = !active;
          render();
          (active ? alongside : open).focus({preventScroll:true});
          return;
        }
        const graphMin = Math.min(axis === 'x' ? 340 : 215, total / 2);
        const readerMin = Math.min(axis === 'x' ? 270 : 215, total / 2);
        graphRatios[axis] = clamp(pixels, graphMin, total - readerMin) / total;
        paintOuter(graphRatios[axis]);
      }
      const percent = Math.round(100 * graphRatios[axis]);
      handle.setAttribute('aria-valuenow', percent);
      handle.setAttribute('aria-valuetext', percent + '% Graph');
    });
    return handle;
  }
  function fillPanes(axis) {
    const setKey = layout + '/' + axis;
    if (!weightByLayout.has(setKey)) weightByLayout.set(setKey, new Map());
    const weights = weightByLayout.get(setKey);
    function paintWeights() {
      for (const name of opened) cardFor(name).style.flexGrow = weights.get(name) ?? 1;
    }
    panes.dataset.axis = axis;
    for (const handle of panes.querySelectorAll(':scope > .workspace-divider')) handle.remove();
    for (const [index, name] of opened.entries()) {
      const current = cardFor(name);
      current.firstElementChild.contentWindow?.OrreryMobileComposer?.setCompact(opened.length > 1);
      current.style.order = 2 * index;
      if (index > 0) {
        const previous = opened[index-1], before = cardFor(previous);
        const minimum = axis === 'x' ? 212 : 164;
        const handle = divider('Resize panes', axis, () => {
          const size = length(before, axis), total = size + length(current, axis);
          return {current:size, total, min:minimum, max:total-minimum};
        }, (pixels, state) => {
          const totalWeight = (weights.get(previous) ?? 1) + (weights.get(name) ?? 1);
          weights.set(previous, totalWeight * pixels / state.total);
          weights.set(name, totalWeight * (1-pixels/state.total));
          paintWeights();
        });
        handle.style.order = 2 * index - 1;
        panes.append(handle);
      }
    }
    paintWeights();
  }
  function paneHeaders(){
    const slot = !!workspaceControls.querySelector('.auto-slot:not([hidden])');
    // Only hand off the toolbar when the sole Reader actually supplies its replacements.
    const single = opened.length===1 && layout==='full' && cards.get(opened[0])?.firstElementChild;
    const bar = single && !single.inert && single.contentDocument?.querySelector('.reader-bar[data-compact]');
    const delegated = !!(bar && bar.querySelector('.reader-add') && bar.querySelector('.reader-more') && bar.querySelector('.usage-card'));
    main.toggleAttribute('data-single',delegated);
    for (const frame of panes.querySelectorAll('iframe')) {
      const root = frame.contentDocument?.documentElement;
      root?.toggleAttribute('data-single-sticker',slot && delegated);
      root?.toggleAttribute('data-split-reader',opened.length>1);
    }
  }
  new MutationObserver(paneHeaders).observe(workspaceControls,{childList:true,subtree:true,attributes:true,attributeFilter:['hidden','class']});
  function render() {
    if (active) graphOnly = false;
    main.classList.toggle('workspace-graph-only', graphOnly);
    main.classList.toggle('workspace-active', active);
    main.classList.toggle('workspace-picking', picking);
    main.dataset.terminalLayout = layout;
    const axis = outerAxis();
    main.dataset.splitAxis = axis;
    paintHeader();
    paintGraphChecks();
    setCount();
    workspaceDivider?.remove();
    panes.hidden = !active;
    if (!active) return;
    if (layout === 'graph') {
      paintOuter(graphRatios[axis]);
      workspaceDivider = makeOuterDivider(axis);
      graph.after(workspaceDivider);
    }
    fillPanes(paneAxis());
    paneHeaders();
  }

  open.onclick = () => {
    if (!opened.length) {openPicker();return;}
    graphView().show();
    active = true;
    render();
    add.focus({preventScroll:true});
  };
  add.onclick = () => openPicker();
  back.onclick = () => {active = false;render();open.focus({preventScroll:true});};
  alongside.onclick = () => {layout = 'graph';render();};
  full.onclick = () => {layout = 'full';render();};
  dismissPicker.onclick = () => {readerSelection=null;picker.close();};
  picker.addEventListener('cancel', () => {readerSelection=null;});
  apply.onclick = graphCommit.onclick = openSelection;
  chooseFromGraph.onclick = () => {readerSelection=null;startGraphPick();};
  pickerGraph.onclick = () => startGraphPick(draft);
  graphSearch.onclick = () => {stopGraphPick(true);render();openPicker(draft,readerSelection);};
  graphCancel.onclick = () => {readerSelection=null;stopGraphPick(true);render();focusOrigin();};
  const composing = OrreryPeople.bindSearch(search, () => { if (picker.open) populatePicker(); else roster.replaceChildren(); });
  landscape.addEventListener('change', render);
  window.visualViewport?.addEventListener('resize', queueViewport);
  window.visualViewport?.addEventListener('scroll', queueViewport);
  window.addEventListener('resize', queueViewport);
  picker.addEventListener('close', () => {
    if (picking || readerSelection || $('#terminal-sheet').open) return;
    focusOrigin();
  });
  function focusOrigin() {
    const origin = active ? add : $('#home-more');
    (origin?.offsetWidth ? origin : open).focus({preventScroll:true});
  }
  window.OrreryMobileWorkspace = Object.freeze({
    viewFor(frame){return bindings.get(frame);},
    bindSticker(frame,pane){
      bindings.set(frame,{...pane,parent:window,compact:()=>false,expand(){},fold(){},openPeer:pane.unavailable});
    },
    showActivity(){
      if (picker.open) picker.close();
      if (readerSelection && $('#terminal-sheet').open) window.OrreryMobileTerminal.close();
      readerSelection = null;
      if (!active && !picking && !graphOnly) return;
      if (picking) stopGraphPick(true);
      active = graphOnly = false;
      render();
    },
    refresh(){
      if (picker.open) refreshPicker();
      for (const card of cards.values()) {
        const conversation = card.firstElementChild.contentWindow?.OrreryMobileConversation;
        conversation?.refreshProfiles();
        conversation?.refreshActivity();
      }
    },
    readerEntry(name,identity){
      const pin = button('Add Agent to the workspace', 'plus');
      OrreryPeople.identify(pin,name);
      pin.classList.add('workspace-add-agent');
      labelPin(pin);
      pin.classList.add('reader-icon');
      pin.onclick = () => {
        if (!window.OrreryMobileTerminal.canLeave()) return;
        openPicker([...opened,name],{name,identity});
      };
      return pin;
    },
  });
  document.addEventListener('orrery-mobile-input-ready', () => {
    readerReady = window.OrreryMobileTerminal.available();
    render();
  });
  new ResizeObserver(() => graphView()?.resize()).observe(graphSvg);
  resizeWorkspaceViewport();
  render();

  function initComposer() {
    const workspace = window.OrreryMobilePane;
    const sheet = document.getElementById('terminal-sheet'), root = document.documentElement;
    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    const command = document.createElement('button');
    const collapse = document.createElement('button');
    command.type = collapse.type = 'button';
    command.className = 'reader-icon workspace-compose-button';
    collapse.className = 'reader-icon workspace-collapse-button';
    command.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m15.5 5.5 3 3M4 20l4.5-1 11-11a2.1 2.1 0 0 0-3-3l-11 11L4 20z"/></svg><span aria-hidden="true"></span>';
    collapse.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg>';
    collapse.title = 'Close input';
    function updateLabels() {
      const agent = OrreryPeople.masked() || workspace.parent.OrreryPeople.masked() ? 'Agent' : workspace.name;
      collapse.setAttribute('aria-label', 'Close input for ' + agent);
      command.setAttribute('aria-label', command.title + ' for ' + agent);
    }
    OrreryPeople.onDemoChange(updateLabels);
    command.setAttribute('aria-controls', 'workspace-compose-panel');

    let compact = workspace.compact(), expanded = false;
    let pressMotion, observedPanel, observedBar;
    const frame = window.frameElement;
    const overlay = () => frame.dataset.composerOverlay === 'true';
    const measure = () => {
      if (overlay() && observedPanel && observedBar) {
        // Restore the preferred text height even after the keyboard compressed it.
        const text = field();
        const extra = text?.offsetHeight ? Math.max(0,116-text.offsetHeight) : 0;
        const height = observedBar.offsetHeight + observedPanel.scrollHeight + extra;
        if (height && height !== parseFloat(frame.style.getPropertyValue('--workspace-compose-height')))
          frame.style.setProperty('--workspace-compose-height', height + 'px');
      }
    };
    const metrics = new ResizeObserver(measure);
    const panel = () => sheet.querySelector('.reader-input-bar');
    const field = () => sheet.querySelector('#terminal-text');
    const hasDraft = () => Boolean(field()?.value.trim() || panel()?.classList.contains('has-reference') || panel()?.querySelector('.reader-images'));
    const locked = () => (!window.OrreryMobileTerminal.canLeave() || !!panel()?.matches('.reader-review'));

    // Command button physics, adapted to expand the existing Reader composer.
    function springFrames(duration, stiffness, damping, mass, start, end, shape) {
      const decay = damping / (2 * mass);
      const frequency = Math.sqrt(stiffness / mass - decay * decay);
      return Array.from({length:31}, (_,index) => {
        const t = index * duration / 30000;
        const displacement = Math.exp(-decay*t) * (Math.cos(frequency*t) + decay/frequency*Math.sin(frequency*t));
        return shape(index === 30 ? end : end + (start-end)*displacement);
      });
    }

    function press(down) {
      const current = command.getBoundingClientRect().width / (command.offsetWidth || 44);
      pressMotion?.cancel();
      if (command.hidden || reduced.matches || !command.animate) return;
      pressMotion = command.animate(springFrames(280,520,34,.6,current,down ? .97 : 1,
        scale => ({transform:`scale(${scale})`})), {duration:280,fill:'forwards'});
    }
    command.addEventListener('pointerdown', () => press(true));
    for (const event of ['pointerup','pointerleave','pointercancel']) command.addEventListener(event, () => press(false));

    function sync() {
      const input = panel();
      root.toggleAttribute('data-workspace-compose-overlay', overlay());
      if (!input) {root.dataset.workspaceComposer='standard';command.hidden=true;collapse.hidden=true;return;}
      input.id = 'workspace-compose-panel';
      const open = expanded || locked();
      const draft = hasDraft();

      root.dataset.workspaceComposer = compact ? (open ? 'expanded' : 'collapsed') : 'standard';
      command.hidden = !compact || open;
      collapse.hidden = !compact || !open || locked();
      command.dataset.draft = String(draft);
      command.title = draft ? 'Open draft' : 'Write a message';
      updateLabels();
      command.setAttribute('aria-expanded', String(open));
      if (!command.isConnected) sheet.append(command);
      const bar = sheet.querySelector('.reader-bar');
      if (bar && collapse.parentNode !== bar) bar.append(collapse);
      if (observedPanel !== input || observedBar !== bar) {
        metrics.disconnect();
        observedPanel = input;
        observedBar = bar;
        if (bar) metrics.observe(bar);
        metrics.observe(input);
        for (const child of input.children) metrics.observe(child);
      }
      measure();
    }

    function open(focus) {
      const input = panel();
      if (!compact || !input) return;
      if (!workspace.expand()) return;
      expanded = true;
      sync();
      if (focus) {
        const text = field();
        (text?.disabled ? input.querySelector('.reader-input-target,.reader-pane-recovery') : text)?.focus({preventScroll:true});
      }
    }

    function fold(restoreFocus = false) {
      if (!compact || !expanded || locked()) return;
      window.OrreryMobileTerminal.stopVoice?.();
      const input = panel();
      if (input?.contains(document.activeElement)) document.activeElement.blur();
      expanded = false;
      workspace.fold();
      sync();
      if (restoreFocus && !command.hidden) command.focus({preventScroll:true});
    }

    command.onclick = () => open(true);
    collapse.onclick = () => fold(true);
    sheet.addEventListener('input', event => {if (event.target === field()) sync();});
    sheet.addEventListener('pointerdown', event => {
      if (expanded && !overlay() && !panel()?.contains(event.target) && !command.contains(event.target) && !hasDraft()) fold();
    });
    sheet.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || !expanded || !compact || locked() || sheet.querySelector('.reader-attachment-sources:not([hidden])')) return;
      event.preventDefault();
      fold(true);
    }, true);
    sheet.addEventListener('cancel', event => {
      if (event.target !== sheet || !overlay()) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      fold(true);
    }, true);
    const reference = OrreryMobileTerminal.reference;
    OrreryMobileTerminal.reference = (value, beforeFocus) => {
      const accepted = reference(value, beforeFocus);
      if (accepted && compact) open(true);
      return accepted;
    };
    window.OrreryMobileComposer = {
      updateLabels,
      voiceVisible: () => !compact || expanded,
      setCompact(value) {
        if (compact === value) return;
        if (value) window.OrreryMobileTerminal.stopVoice?.();
        compact = value;
        expanded = false;
        workspace.fold();
        sync();
      },
      fold,
    };
    new MutationObserver(sync).observe(sheet,{childList:true,subtree:true});
    sync();
  }

})();
