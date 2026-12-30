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
  const pollInterval = 60_000;
  let snapshot, receivedAt, request, retryTimer, nextRead = 0;

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function svgElement(tag, attrs) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      node.setAttribute(key, String(value));
    }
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
        node.dataset.usageTier = paceTier(percent, pacePct);
        node.dataset.paceKnown = '1';
      } else {
        node.dataset.usageTier = percent <= 20 ? 'low' : percent <= 50 ? 'warn' : 'good';
        delete node.dataset.paceKnown;
      }
    }
  }

  function renderDial(binding, now, provider) {
    const dial = element('div', 'usage-dial');
    const pct = clampPercent(binding.remaining_percent);
    const pacePct = windowPacePct(binding, now, provider);
    applyState(dial, binding, pct, pacePct);
    const r = 24;
    const c = 2 * Math.PI * r;
    const svg = svgElement('svg', {
      class: 'usage-dial-svg',
      width: '56',
      height: '56',
      viewBox: '0 0 56 56',
      'aria-hidden': 'true',
    });
    svg.appendChild(svgElement('circle', {class: 'usage-dial-track', cx: '28', cy: '28', r: String(r)}));
    if (pct > 0) {
      svg.appendChild(svgElement('circle', {
        class: 'usage-dial-arc',
        cx: '28',
        cy: '28',
        r: String(r),
        'stroke-dasharray': ((c * pct) / 100).toFixed(2) + ' ' + c.toFixed(2),
      }));
    }
    if (pacePct !== null) {
      const a = (pacePct / 100) * 2 * Math.PI;
      const ro = r + 6.2;
      const x = 28 + ro * Math.cos(a);
      const y = 28 + ro * Math.sin(a);
      const deg = (a * 180) / Math.PI + 90;
      const caret = svgElement('g', {
        class: 'usage-dial-pace',
        transform: `translate(${x.toFixed(2)} ${y.toFixed(2)}) rotate(${deg.toFixed(2)})`,
      });
      caret.appendChild(svgElement('path', {
        d: 'M-2.4 -1.6 H2.4 L0 1.6 Z',
        fill: 'currentColor',
        stroke: 'currentColor',
        'stroke-width': '.9',
        'stroke-linejoin': 'round',
      }));
      svg.appendChild(caret);
    }
    const num = element('span', 'usage-dial-num');
    num.append(String(Math.round(pct)), element('i', '', '%'));
    dial.append(svg, num);
    return dial;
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
      mark.style.left = 'calc(' + Number(pacePct.toFixed(2)) + '% - 3px)';
      const caretSvg = svgElement('svg', {width: '6', height: '4', viewBox: '0 0 6 4', 'aria-hidden': 'true'});
      caretSvg.appendChild(svgElement('path', {
        d: 'M.9 .9 H5.1 L3 3.4 Z',
        fill: 'currentColor',
        stroke: 'currentColor',
        'stroke-width': '1.1',
        'stroke-linejoin': 'round',
      }));
      mark.appendChild(caretSvg);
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
      balance.append(element('b', '', usd.format(entry.balance_usd)), ' balance');
      if (!entry.balance_available) balance.append(element('small', '', 'Account unavailable'));
      section.append(balance);
    } else if (windows.some(window => window.state !== 'unavailable')) {
      const body = element('div', 'usage-provider-body');
      const grid = element('div', 'usage-windows');
      grid.append(...windows.map(window => renderWindow(window, now, mainReading, entry.provider, window === binding)));
      body.append(renderDial(binding, now, entry.provider), grid);
      section.append(body);
    }
    return section;
  }

  const previousTier = new Map();
  let origin = strip;
  const info = document.querySelector('[data-home=info]');
  function acknowledge() { info?.removeAttribute('data-low'); }
  function summary(grid) {
    if (!grid) return;
    grid.replaceChildren(...Array.from(readings.childNodes, item => {
      const cell = item.cloneNode(true);
      if (cell.title) {
        cell.classList.replace('usage-compact','provider-reading');
        cell.setAttribute('aria-label', cell.title);
        const value = cell.querySelector('b');
        if (value.textContent === 'Unavailable') value.textContent = '—';
        if (value.textContent === 'Updating') value.textContent = '…';
      }
      return cell;
    }));
  }
  function cards() {
    for (const grid of document.querySelectorAll('.provider-grid')) {
      summary(grid);
      if (grid.offsetWidth) acknowledge();
    }
    for(const frame of document.querySelectorAll('.workspace-reader-frame')){
      const grid = frame.contentDocument?.querySelector('.reader-tools .provider-grid');
      if (grid?.offsetWidth) { summary(grid); acknowledge(); }
    }
    const time = document.querySelector('#orbit-usage small');
    if (time) time.textContent = readTime.hidden ? '' : readTime.textContent;
  }
  function render() {
    if (!snapshot?.providers.length) {
      const message = snapshot === undefined ? 'Loading usage…' : 'Usage unavailable';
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
      const label = name + ' ' + value + (percent === null ? '' : ' remaining');
      item.title = main.state === 'unavailable' ? label
        : label + '. ' + observationLabel(main.state, main.observed_at, now);
      if (entry.balance_available === false) item.title += '. Account unavailable';
      item.append(logo(asset), element('b', '', value));
      applyState(item, main, entry.balance_available === false ? 0 : percent);
      if (percent !== null && !entry.updating) {
        item.style.setProperty('--remaining', percent + '%');
        if (main.state === 'available') {
          const low = item.dataset.usageTier === 'low';
          if (low && previousTier.get(entry.provider) === false && !sheet.open)
            info?.setAttribute('data-low','');
          previousTier.set(entry.provider, low);
        }
      }
      items.push(item);
      labels.push(item.title);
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
    readings.replaceChildren(...items);
    cards();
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

  window.OrreryUsage = {summary, acknowledge, open};
  strip.addEventListener('click', () => open(strip));
  function open(button) {
    origin = button;
    render();
    acknowledge();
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
    renderDial,
    renderWindow,
    renderProvider,
  });
  refresh();
})();
