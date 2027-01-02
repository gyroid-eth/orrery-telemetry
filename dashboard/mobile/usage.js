/* Header account usage and the corresponding read-only phone sheet. */
(() => {
  'use strict';
  if (document.documentElement.hasAttribute('data-reader-pane')) return;

  const strip = document.getElementById('usage-strip');
  const readings = document.getElementById('usage-readings');
  const readTime = document.getElementById('usage-read-time');
  const sheet = document.getElementById('usage-sheet');
  const details = document.getElementById('usage-details');
  const providers = {
    claude: ['Claude', 'anthropic'],
    codex: ['Codex', 'openai'],
    antigravity: ['Antigravity', 'google'],
    dsh: ['DeepSeek', 'deepseek'],
    'opencode-go': ['OpenCode Go', 'opencode-go-dark'],
  };
  const clock = new Intl.DateTimeFormat([], {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
  const date = new Intl.DateTimeFormat([], {month: 'short', day: 'numeric'});
  const usd = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
  function dialBalance(amount) {
    if (amount < 0) return '<$0';
    if (amount > 0 && amount < 1) return '<$1';
    // Older WebViews ignore Intl roundingMode. Never round a balance up.
    let unit = 0;
    while (amount >= 1000 && unit < 3) { amount /= 1000; unit++; }
    return '$' + Math.floor(amount) + ['', 'k', 'm', 'b'][unit];
  }
  const pollInterval = 60_000;
  let snapshot, receivedAt, request, retryTimer, nextRead = 0;

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function clampPercent(value) {
    return Math.max(0, Math.min(100, value));
  }

  function windowSpanSeconds(window, provider) {
    if (Number.isFinite(window?.window_seconds) && window.window_seconds > 0) {
      return window.window_seconds;
    }
    const hint = String(window?.label || window?.id || window?.limit || '').toLowerCase();
    if (/\b5h\b|five_hour/.test(hint)) return 18000;
    if (/\b7d\b|seven_day|weekly|fable/.test(hint)) return 604800;
    if (/monthly/.test(hint) || provider === 'opencode-go') return 2592000;
    return null;
  }

  function windowPacePct(window, now, provider) {
    if (!window || window.state === 'unavailable') return null;
    if (!Number.isFinite(window.remaining_percent) || !Number.isFinite(window.resets_at) || window.resets_at <= now) {
      return null;
    }
    const span = windowSpanSeconds(window, provider);
    if (!Number.isFinite(span) || span <= 0) return null;
    return clampPercent(((window.resets_at - now) / span) * 100);
  }

  function paceTier(remainingPct, pacePct) {
    const delta = clampPercent(remainingPct) - pacePct;
    if (delta > -5) return 'good';
    if (delta > -15) return 'warn';
    return 'low';
  }

  function logo(asset) {
    const image = element('img', 'usage-logo');
    image.src = '/assets/' + asset + '.svg';
    if (asset === 'opencode-go-dark') image.classList.add('opencode-brand');
    image.alt = '';
    return image;
  }

  const SVG_NS = 'http://www.w3.org/2000/svg';
  function ring(left, tailEnd) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('class', 'usage-ring');
    svg.setAttribute('viewBox', '0 0 28 28');
    svg.setAttribute('aria-hidden', 'true');
    for (const [name, fill] of [['usage-ring-track', false], ['usage-ring-fill', true]]) {
      const circle = document.createElementNS(SVG_NS, 'circle');
      circle.setAttribute('class', name);
      if (fill) {
        circle.setAttribute('pathLength', '100');
        circle.setAttribute('transform', 'rotate(-90 14 14)');
      }
      circle.setAttribute('cx', '14');
      circle.setAttribute('cy', '14');
      circle.setAttribute('r', '11.5');
      svg.append(circle);
    }
    if (tailEnd !== null) {
      const arc = document.createElementNS(SVG_NS, 'circle');
      arc.setAttribute('class', 'usage-pace-tail');
      arc.setAttribute('cx', '14');
      arc.setAttribute('cy', '14');
      arc.setAttribute('r', '11.5');
      arc.setAttribute('pathLength', '100');
      arc.setAttribute('transform', 'rotate(' + (left * 3.6 - 90) + ' 14 14)');
      arc.setAttribute('stroke-dasharray', (tailEnd - left) + ' 100');
      const dot = document.createElementNS(SVG_NS, 'circle');
      dot.setAttribute('class', 'usage-pace-dot');
      dot.setAttribute('cx', '14');
      dot.setAttribute('cy', '2.5');
      dot.setAttribute('r', '2.05');
      dot.setAttribute('transform', 'rotate(' + tailEnd * 3.6 + ' 14 14)');
      svg.append(arc, dot);
    }
    return svg;
  }

  function observationTime(stamp, now) {
    const value = new Date(stamp * 1000);
    const time = clock.format(value);
    return value.toDateString() === new Date(now * 1000).toDateString()
      ? time : date.format(value) + ' ' + time;
  }

  function duration(seconds) {
    if (seconds % 86400 === 0) return seconds / 86400 + 'd';
    if (seconds % 3600 === 0) return seconds / 3600 + 'h';
    return seconds % 60 === 0 ? seconds / 60 + 'm' : seconds + 's';
  }

  function resetLabel(at, now) {
    if (!at) return '';
    if (at <= now) return 'Reset passed';
    const minutes = Math.ceil((at - now) / 60);
    const hours = Math.floor(minutes / 60);
    const remaining = hours >= 24
      ? Math.floor(hours / 24) + 'd ' + hours % 24 + 'h'
      : hours ? hours + 'h ' + minutes % 60 + 'm' : minutes + 'm';
    return 'Resets in ' + remaining;
  }

  function state(reading, now) {
    if (reading.status === 'unavailable') return 'unavailable';
    return reading.status === 'stale' || now - reading.observed_at >= snapshot.fresh_seconds
      || reading.resets_at && reading.resets_at <= now ? 'stale' : 'available';
  }

  function observationLabel(state, stamp, now) {
    if (state === 'unavailable') return 'Unavailable';
    return (state === 'stale' ? 'Stale ' : 'Read ') + observationTime(stamp, now);
  }

  function applyState(node, reading, percent, pacePct = null) {
    node.dataset.state = reading.state;
    if (percent !== null) {
      if (pacePct !== null) {
        node.dataset.usageTier = percent <= 20 ? 'low' : paceTier(percent, pacePct);
        node.dataset.paceKnown = '1';
      } else {
        node.dataset.usageTier = percent <= 20 ? 'low' : percent <= 50 ? 'warn' : 'good';
        delete node.dataset.paceKnown;
      }
    }
  }

  function renderWindow(window, now, providerReading, provider, isBinding = false) {
    const row = element('div', 'usage-window');
    const {remaining_percent: percent, window_seconds: seconds, observed_at: observed} = window;
    const label = seconds ? duration(seconds) + ' window' : (window.label || (provider === 'opencode-go' ? 'Monthly' : 'Limit'));
    if (window.state === 'unavailable') {
      applyState(row, window, null);
      row.append(element('span', 'usage-window-label', label), element('b', 'usage-window-pct', 'Unavailable'));
      return row;
    }

    const pct = clampPercent(percent);
    const pacePct = windowPacePct(window, now, provider);
    applyState(row, window, pct, pacePct);
    if (isBinding) row.classList.add('is-binding');
    row.append(element('span', 'usage-window-label', label),
      element('b', 'usage-window-pct', Math.round(pct) + '%'));

    const meter = element('div', 'usage-bar-meter');
    meter.setAttribute('aria-hidden', 'true');
    const fill = element('b', 'usage-bar-fill');
    fill.style.width = Number(pct.toFixed(2)) + '%';
    meter.append(fill);
    if (pacePct !== null) {
      const mark = element('i', 'usage-pace-mark');
      mark.style.left = Number(pacePct.toFixed(2)) + '%';
      row.setAttribute('aria-label', label + ', ' + Math.round(pct) + '% remaining, pace ' +
        Math.round(pacePct) + '%, ' + resetLabel(window.resets_at, now));
      meter.append(mark);
    }
    row.append(meter);
    const reset = resetLabel(window.resets_at, now);
    if (reset) row.append(element('small', '', reset));
    if (observed !== providerReading.observed_at || window.state !== providerReading.state) {
      row.append(element('small', '', observationLabel(window.state, observed, now)));
    }
    return row;
  }

  const left = new Map();

  function renderProvider(entry, now, name, asset, mainReading, windows, binding) {
    const section = element('section', 'usage-provider');
    const header = element('div', 'usage-provider-head');
    const heading = element('h3');
    heading.append(logo(asset), name);
    header.append(heading, element('span', '', entry.updating ? 'Updating' : observationLabel(mainReading.state, mainReading.observed_at, now)));
    section.append(header);
    if (entry.balance_usd !== undefined) {
      const balance = element('p', 'usage-balance');
      applyState(balance, mainReading, null);
      balance.append('Balance', element('b', '', usd.format(entry.balance_usd)));
      if (!entry.balance_available) balance.append(element('small', '', 'Account unavailable'));
      section.append(balance);
    } else if (windows.some(window => window.state !== 'unavailable')) {
      const body = element('div', 'usage-provider-body');
      const grid = element('div', 'usage-windows');
      grid.append(...windows.map(window => renderWindow(window, now, mainReading, entry.provider, window === binding)));
      body.append(grid);
      section.append(body);
    }
    return section;
  }

  let origin = strip;
  function summary(grid) {
    if (!grid) return;
    if (!readings.children.length) {
      grid.classList.remove('two-rows');
      grid.style.removeProperty('--columns');
      grid.textContent = readings.textContent;
      return;
    }
    const available = new Map(Array.from(readings.children, item => [item.dataset.provider, item]));
    const order = ['claude','codex','antigravity','opencode-go','dsh'];
    grid.replaceChildren(...order.filter(key => available.has(key)).map(key => {
      const item = available.get(key);
      const cell = item.cloneNode(true);
      if (cell.title) {
        cell.append(element('span', 'usage-name', providers[key][0]));
        cell.classList.replace('usage-compact','provider-reading');
        cell.setAttribute('aria-label', cell.title);
        const value = cell.querySelector('b');
        if (value.textContent === 'Unavailable') value.textContent = '—';
        if (value.textContent === 'Updating') value.textContent = '…';
      }
      return cell;
    }));
    sizes?.observe(grid);
    fitSummary(grid);
  }
  let measure;
  function fitSummary(grid) {
    if (!grid.clientWidth) return;
    const values = Array.from(grid.querySelectorAll('b'));
    if (!values.length) return;
    measure ??= document.createElement('canvas').getContext('2d');
    const style = grid.ownerDocument.defaultView.getComputedStyle(values[0]);
    measure.font = style.fontWeight + ' ' + style.fontSize + ' ' + style.fontFamily;
    const width = Math.max(...values.map(b => measure.measureText(b.textContent).width));
    const count = values.length;
    const fits = n => width*n+12*(n-1) <= grid.clientWidth+1;
    const columns = fits(count) ? count : count===5 && fits(3) ? 3 : count===4 && fits(2) ? 2 : 1;
    grid.style.setProperty('--columns', columns);
    grid.classList.toggle('two-rows', count===5 && columns===3);
    if (Number(grid.dataset.columns)!==columns) grid.dataset.columns=columns;
  }
  const sizes = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(entries => {
    for (const {target} of entries) fitSummary(target);
  });
  function cards() {
    for (const grid of document.querySelectorAll('.provider-grid')) {
      summary(grid);
    }
  }
  document.fonts?.addEventListener('loadingdone', () => {
    for (const grid of document.querySelectorAll('.provider-grid')) fitSummary(grid);
  });
  let layout;
  function render() {
    if (!snapshot?.providers.length) {
      const message = snapshot === undefined ? 'Loading usage…' : 'Usage unavailable';
      if (readings.textContent === message) return;
      readings.textContent = message;
      readTime.hidden = true;
      details.replaceChildren(element('p', '', message));
      strip.setAttribute('aria-label', 'Provider usage. ' + message);
      cards();
      return;
    }

    // Age readings from the relay's clock even if the phone has a clock offset.
    // Wall time also accounts for browsers where the monotonic clock sleeps.
    const elapsed = Math.max(Date.now() - receivedAt.wall, performance.now() - receivedAt.mono);
    const now = snapshot.server_time + elapsed / 1000;
    const html = document.documentElement;
    const layoutKey = [html.lang, html.dataset?.colorTheme, window.navigator?.language];
    const items = [], sections = [], labels = [];
    left.clear();
    let oldest = Infinity, stale = false;
    for (const entry of snapshot.providers) {
      const [name, asset] = providers[entry.provider];
      const windows = entry.windows.map(window => ({...window, state: state(window, now)}));
      const available = windows.filter(window => window.state !== 'unavailable');
      const binding = available.reduce((lowest, window) =>
        !lowest || window.remaining_percent < lowest.remaining_percent ? window : lowest, null);
      const main = binding || {...entry, state: state(entry, now)};
      const percent = binding?.remaining_percent ?? null;
      left.set(entry.provider, percent);
      const value = entry.updating ? 'Updating' : main.state === 'unavailable' ? 'Unavailable'
        : percent !== null ? Math.round(percent) + '%' : usd.format(entry.balance_usd);
      const item = element('span', 'usage-compact');
      item.dataset.provider = entry.provider;
      item.classList.toggle('dial-hidden',hidden.has(entry.provider));
      const label = name + ' ' + value + (percent === null ? '' : ' remaining');
      item.title = main.state === 'unavailable' ? label
        : label + '. ' + observationLabel(main.state, main.observed_at, now);
      if (entry.balance_available === false) item.title += '. Account unavailable';
      const mark = element('span', 'usage-mark');
      // Only the tablet dial is abbreviated. Keep the exact value for speech and details.
      mark.dataset.dial = entry.updating ? '…' : main.state === 'unavailable' ? '–'
        : percent !== null ? String(Math.round(percent)) : dialBalance(Number(entry.balance_usd));
      mark.style.setProperty('--digits', String(mark.dataset.dial.length));
      const pace = windowPacePct(binding, now, entry.provider);
      const tailEnd = !entry.updating && main.state === 'available' && pace !== null
        && pace - percent >= 3 ? pace : null;
      if (tailEnd !== null) item.title += ', ' + Math.round(percent - pace) + '% vs pace';
      mark.append(ring(percent, tailEnd), logo(asset));
      item.append(mark, element('b', '', value));
      item.style.setProperty('--usage-left', String(Number(clampPercent(percent ?? 0).toFixed(2))));
      applyState(item, main, percent, pace);
      layoutKey.push(entry.provider, hidden.has(entry.provider), value, mark.dataset.dial, main.state, item.dataset.usageTier,
        item.dataset.paceKnown, tailEnd?.toFixed(2), item.style.getPropertyValue('--usage-left'));
      items.push(item);
      if(!hidden.has(entry.provider))labels.push(item.title);
      if (main.state !== 'unavailable') {
        oldest = Math.min(oldest, main.observed_at);
        stale ||= main.state === 'stale';
      }
      const providerReading = available.length ? {
        observed_at: Math.min(...available.map(window => window.observed_at)),
        state: available.some(window => window.state === 'stale') ? 'stale' : 'available',
      } : main;
      sections.push(renderProvider(entry, now, name, asset, providerReading, windows, binding));
    }
    readTime.hidden = oldest === Infinity;
    if (!readTime.hidden) {
      readTime.dataset.state = stale ? 'stale' : 'available';
      readTime.textContent = observationLabel(readTime.dataset.state, oldest, now);
    }
    const next = JSON.stringify(layoutKey);
    // Age changes the tooltip and accessible name, but never the dial's width.
    if (next === layout && items.length === readings.children.length) {
      items.forEach((item, i) => {
        if (readings.children[i].title === item.title) return;
        readings.children[i].title = item.title;
        for (const cell of document.querySelectorAll('.provider-grid .provider-reading')) {
          if (cell.dataset.provider !== item.dataset.provider) continue;
          cell.title = item.title;
          cell.setAttribute('aria-label', item.title);
        }
      });
    } else {
      layout = next;
      readings.replaceChildren(...items);
      cards();
    }
    details.replaceChildren(...sections);
    strip.setAttribute('aria-label', 'Provider usage. ' + labels.join('. '));
  }

  async function refresh(retry = true) {
    if (document.hidden || request) return;
    clearTimeout(retryTimer);
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 35_000);
    request = controller;
    nextRead = performance.now() + pollInterval;
    try {
      const response = await fetch('/view/quotas', {cache: 'no-store', signal: controller.signal});
      if (!response.ok) throw new Error('Usage unavailable');
      const data = await response.json();
      if (!Array.isArray(data.providers) || !Number.isFinite(data.server_time)
          || !Number.isFinite(data.fresh_seconds) || data.fresh_seconds <= 0) {
        throw new Error('Usage unavailable');
      }
      if (request !== controller) return;
      snapshot = {...data, providers: data.providers.filter(entry =>
        entry && Object.hasOwn(providers, entry.provider) && Array.isArray(entry.windows))};
      receivedAt = {wall: Date.now(), mono: performance.now()};
      if (retry && snapshot.providers.some(entry => entry.updating)) {
        retryTimer = setTimeout(() => refresh(false), 2000);
      }
    } catch (_) {
      if (request !== controller) return;
      snapshot = null;
    } finally {
      clearTimeout(timeout);
      if (request === controller) {
        request = null;
        render();
      }
    }
  }

  function pause() {
    clearTimeout(retryTimer);
    request?.abort();
    request = null;
  }

  const ringsKey='orrery.mobile.hidden-rings';
  let hidden=new Set();
  try { hidden=new Set(JSON.parse(localStorage.getItem(ringsKey)||'[]')); } catch (_) {}
  function showRing(key,show){
    if(show)hidden.delete(key);else hidden.add(key);
    try { localStorage.setItem(ringsKey,JSON.stringify([...hidden])); } catch (_) {}
    render();
  }
  window.OrreryUsage = {summary, open, showRing,
    rings:()=>Object.entries(providers).map(([key,[name]])=>[key,name,!hidden.has(key)])};
  strip.addEventListener('click', () => open(strip));
  function open(button) {
    origin = button;
    render();
    sheet.showModal();
    strip.setAttribute('aria-expanded', 'true');
  }
  document.getElementById('usage-close').addEventListener('click', () => sheet.close());
  sheet.addEventListener('click', event => {
    if (event.target !== sheet) return;
    const box = sheet.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right
        || event.clientY < box.top || event.clientY > box.bottom) sheet.close();
  });
  sheet.addEventListener('close', () => {
    strip.setAttribute('aria-expanded', 'false');
    if (origin?.isConnected && origin.offsetWidth) origin.focus({preventScroll:true});
    origin = strip;
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) pause();
    else {
      render();
      refresh();
    }
  });
  window.addEventListener('pagehide', pause);
  window.addEventListener('pageshow', event => {
    if (event.persisted) {
      render();
      refresh();
    }
  });
  setInterval(() => {
    if (document.hidden) return;
    render();
    if (performance.now() >= nextRead) refresh();
  }, 15_000);
  window.OrreryMobileUsage = Object.freeze({
    remaining: provider => left.get(provider) ?? null,
    windowSpanSeconds,
    windowPacePct,
    paceTier,
    renderWindow,
    renderProvider,
  });
  refresh();
})();
