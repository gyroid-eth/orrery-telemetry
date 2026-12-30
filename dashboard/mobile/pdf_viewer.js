/* Lazy-loaded in-app PDF.js viewer for Android, iPhone, and iPad Reader.
   Desktop browsers keep their native iframe PDF viewer.
   Security relies on strict CSP (script-src 'self', worker-src 'self', no
   unsafe-eval/wasm-unsafe-eval/blob: workers) and excluding pdf.sandbox*,
   quickjs-eval.*, and *.wasm from the vendored bundle, plus enableXfa: false,
   useWasm: false, AnnotationMode.DISABLE, and http:/https:-only link overlays.
   Only pages near the viewport are rendered to bound phone memory. */

const MAX_PDF_BYTES = 16 * 1024 * 1024;
const MAX_CANVAS_PIXELS = 12_000_000;
const MAX_TOTAL_PIXELS = 36_000_000;
const MAX_RENDERED_PAGES = 12;
const MIN_ZOOM = 1;
const MAX_ZOOM = 4;
const ZOOM_STEPS = [1, 1.25, 1.5, 2, 2.5, 3, 4];
const SAFE_MEDIA_URL = /^(?:\/view\/peer-relay\/[A-Za-z0-9][A-Za-z0-9._-]{0,63})?\/view\/conversation\/document-media\?name=[A-Za-z][A-Za-z0-9_-]{0,95}&ref=[a-f0-9]{32}$/;

const PDF_MESSAGES = {
  expired: 'This PDF has expired. Reopen it to try again.',
  denied: 'This PDF cannot be opened here.',
  too_large: 'Too large to preview on the phone. Open it on the computer.',
  password: 'This PDF is password-protected.',
  damaged: 'This PDF is damaged or invalid.',
  interrupted: 'Connection was interrupted. Reopen to try again.',
  unsupported: 'This device is too old to show PDFs here. Open it on the computer.',
  unavailable: 'PDF unavailable right now.',
};

function formatBytes(bytes) {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${bytes} B`;
}

let pdfjsPromise = null;

function loadPdfJs() {
  if (!pdfjsPromise) {
    pdfjsPromise = import('/vendor/pdfjs/pdf.min.mjs').then(mod => {
      mod.GlobalWorkerOptions.workerSrc = '/vendor/pdfjs/pdf.worker.min.mjs';
      return mod;
    }).catch(err => {
      pdfjsPromise = null;
      throw err;
    });
  }
  return pdfjsPromise;
}

function make(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text !== undefined) el.textContent = text;
  return el;
}

function clamp(v, min, max) {
  return Math.max(min, Math.min(max, v));
}

function safeExternalUrl(raw) {
  if (typeof raw !== 'string' || !raw) return null;
  try {
    const parsed = new URL(raw);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') return parsed.href;
  } catch { /* ignore invalid URL */ }
  return null;
}

function errorKeyFromPayload(text) {
  try {
    const data = JSON.parse(text);
    if (data?.error === 'preview_expired') return 'expired';
    if (data?.error === 'preview_too_large') return 'too_large';
    if (data?.error === 'request_denied') return 'denied';
  } catch { /* non-JSON body */ }
  return null;
}

export async function fetchPdfBytes(url, signal, onProgress, fetch) {
  let response;
  try {
    response = await fetch(url, {
      credentials: 'same-origin',
      cache: 'no-store',
      referrerPolicy: 'no-referrer',
      signal,
    });
  } catch {
    throw new Error(signal.aborted ? 'aborted' : 'interrupted');
  }
  if (!response.ok) {
    if (response.status === 410) throw new Error('expired');
    if (response.status === 403) throw new Error('denied');
    if (response.status === 404) throw new Error('unavailable');
    let key = null;
    try {
      const text = await response.text();
      if (text.length <= 4096) key = errorKeyFromPayload(text);
    } catch { /* ignore */ }
    throw new Error(key || 'unavailable');
  }
  const mime = (response.headers.get('Content-Type') || '').split(';', 1)[0].trim().toLowerCase();
  if (mime !== 'application/pdf') throw new Error('damaged');

  const rawLen = response.headers.get('Content-Length');
  let expectedLength = null;
  if (rawLen !== null && /^[0-9]{1,12}$/.test(rawLen.trim())) {
    expectedLength = Number(rawLen.trim());
    if (expectedLength > MAX_PDF_BYTES) {
      response.body?.cancel?.().catch(() => {});
      throw new Error('too_large');
    }
  }

  if (!response.body || typeof response.body.getReader !== 'function') {
    let buffer;
    try {
      buffer = await response.arrayBuffer();
    } catch {
      throw new Error(signal.aborted ? 'aborted' : 'interrupted');
    }
    if (buffer.byteLength > MAX_PDF_BYTES) throw new Error('too_large');
    if (expectedLength !== null && buffer.byteLength !== expectedLength) throw new Error('interrupted');
    if (buffer.byteLength === 0) throw new Error('damaged');
    return new Uint8Array(buffer);
  }

  const reader = response.body.getReader();
  const chunks = [];
  let received = 0;
  let lastReportBytes = 0;
  let lastPercent = -1;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value || !value.byteLength) continue;
      received += value.byteLength;
      if (received > MAX_PDF_BYTES) {
        reader.cancel().catch(() => {});
        throw new Error('too_large');
      }
      chunks.push(value);
      if (onProgress) {
        if (expectedLength) {
          const pct = Math.min(100, Math.floor((received / expectedLength) * 100));
          if (pct - lastPercent >= 5 || received - lastReportBytes >= 256 * 1024 || received === expectedLength) {
            lastPercent = pct;
            lastReportBytes = received;
            onProgress(received, expectedLength, pct);
          }
        } else if (received - lastReportBytes >= 256 * 1024) {
          lastReportBytes = received;
          onProgress(received, null, null);
        }
      }
    }
  } catch (err) {
    if (err?.message === 'too_large') throw err;
    throw new Error(signal.aborted ? 'aborted' : 'interrupted');
  }
  if (signal.aborted) throw new Error('aborted');
  if (expectedLength !== null && received !== expectedLength) throw new Error('interrupted');
  if (received === 0) throw new Error('damaged');

  const combined = new Uint8Array(received);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return combined;
}

// Drafts keep vectors only. Verify the granted bytes before rasterizing the annotated page.
export async function inkPage(url, ink, signal, cache) {
  if (cache.url !== url || cache.version !== ink.version) {
    await cache.task?.destroy();
    cache.task = null;
    const bytes = await fetchPdfBytes(url, signal, null, window.fetch.bind(window));
    const digest = await crypto.subtle.digest('SHA-256', bytes);
    if ([...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('') !== ink.version)
      return null;
    const lib = await loadPdfJs();
    cache.task = lib.getDocument(pdfOptions(bytes));
    cache.url = url;
    cache.version = ink.version;
  }
  const doc = await cache.task.promise;
  const page = await doc.getPage(ink.page);
  const base = page.getViewport({ scale: 1 });
  const viewport = page.getViewport({ scale: 1600 / Math.max(base.width, base.height) });
  const canvas = make('canvas');
  canvas.width = Math.round(viewport.width);
  canvas.height = Math.round(viewport.height);
  signal.throwIfAborted();
  await page.render({ canvasContext: canvas.getContext('2d'), viewport }).promise;
  return canvas;
}

function pdfOptions(data) {
  return {
    data, cMapUrl: '/vendor/pdfjs/cmaps/', cMapPacked: true,
    standardFontDataUrl: '/vendor/pdfjs/standard_fonts/', wasmUrl: '/vendor/pdfjs/wasm/',
    useWasm: false, useSystemFonts: true, enableXfa: false,
    disableWorkerRendering: true, stopAtErrors: false,
  };
}

export function mountPdfViewer(container, options = {}) {
  const fetch = options.fetch || window.fetch.bind(window);
  const { url, page: initialPageRaw, signal: externalSignal, onRegion, onTextSelect, onQuote, bindRegionDraw, onPageRendered } = options;
  const root = make('div', 'pdf-viewer');
  root.dataset.zoom = '1';
  root.dataset.page = '0';
  root.dataset.pages = '0';
  root.dataset.renderedCount = '0';
  root.dataset.state = 'loading';

  const bar = make('div', 'pdf-viewer-bar');
  const pageInfo = make('span', 'pdf-viewer-page-info', 'Loading…');
  pageInfo.setAttribute('aria-live', 'polite');

  const zoomGroup = make('div', 'pdf-viewer-zoom');
  zoomGroup.setAttribute('role', 'group');
  zoomGroup.setAttribute('aria-label', 'PDF zoom');

  function tool(button,icon){
    button.classList.add('icon-button');
    button.title=button.getAttribute('aria-label');
    if(!icon)return;
    const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg'),use=document.createElementNS(ns,'use');
    svg.setAttribute('class','mobile-icon');svg.setAttribute('aria-hidden','true');
    use.setAttribute('href','#icon-'+icon);svg.append(use);button.replaceChildren(svg);
  }
  const zoomOut = make('button', 'pdf-viewer-btn', '−');
  zoomOut.type = 'button';
  zoomOut.setAttribute('aria-label', 'Zoom out');
  const zoomFit = make('button', 'pdf-viewer-btn pdf-viewer-fit', '100%');
  zoomFit.type = 'button';
  zoomFit.setAttribute('aria-label', 'Reset zoom to fit width');
  const zoomIn = make('button', 'pdf-viewer-btn', '+');
  zoomIn.type = 'button';
  zoomIn.setAttribute('aria-label', 'Zoom in');
  zoomOut.disabled = true;
  zoomFit.disabled = true;
  zoomIn.disabled = true;
  tool(zoomOut,'minus');tool(zoomIn,'plus');tool(zoomFit);
  zoomGroup.append(zoomOut, zoomFit, zoomIn);
  let frameBtn = null;
  if (typeof onRegion === 'function') {
    frameBtn = make('button', 'pdf-viewer-btn pdf-viewer-frame');
    frameBtn.type = 'button';
    frameBtn.disabled = true;
    frameBtn.setAttribute('aria-pressed', 'false');
    frameBtn.setAttribute('aria-label', 'Frame PDF region');
    tool(frameBtn,'pencil');
  }
  bar.append(pageInfo, zoomGroup, ...(frameBtn ? [frameBtn] : []));

  const status = make('p', 'pdf-viewer-status', 'Loading PDF…');
  status.setAttribute('role', 'status');

  const scroller = make('div', 'pdf-viewer-scroll');
  scroller.tabIndex = 0;
  scroller.setAttribute('aria-label', 'PDF pages');
  const pagesHost = make('div', 'pdf-viewer-pages');
  scroller.append(pagesHost);

  root.append(bar, status, scroller);
  container.append(root);

  const abortController = new AbortController();
  let destroyed = false;
  let pdfjsLib = null;
  let loadingTask = null;
  let pdfDoc = null;
  let numPages = 0;
  const resume = options.resume;
  let zoom = resume?.zoom ?? 1;
  let fitWidth = 0;
  let place = null;
  let defaultRatio = 1.414;
  let currentPage = 1;
  let initialPage = /^[1-9]\d{0,8}$/.test(String(initialPageRaw ?? '')) ? Number(initialPageRaw) : 1;
  let passwordBlocked = false;
  let pdfSha256 = '';
  let framing = false;

  const entries = [];
  const nearPages = new Set();
  const renderQueue = [];
  let activeRenders = 0;
  let intersection = null;
  let resizeObserver = null;
  let resizeTimer = 0;
  let scrollFrame = 0;
  let pinch = null;
  let lastTap = { time: 0, x: 0, y: 0 };

  const setStatus = (msg, isError = false) => {
    if (destroyed) return;
    status.textContent = msg;
    status.classList.toggle('is-error', isError);
  };

  const setError = key => {
    if (destroyed) return;
    const text = PDF_MESSAGES[key] || PDF_MESSAGES.unavailable;
    root.dataset.state = 'error';
    root.dataset.error = key;
    pageInfo.textContent = 'Unavailable';
    zoomOut.disabled = true;
    zoomFit.disabled = true;
    zoomIn.disabled = true;
    scroller.hidden = true;
    setStatus(text, true);
  };

  const updateToolbar = () => {
    if (!numPages) return;
    pageInfo.textContent = `${currentPage} / ${numPages}`;
    root.dataset.page = String(currentPage);
    root.dataset.zoom = String(Number(zoom.toFixed(2)));
    zoomFit.textContent = `${Math.round(zoom * 100)}%`;
    zoomOut.disabled = zoom <= MIN_ZOOM + 0.001;
    zoomIn.disabled = zoom >= MAX_ZOOM - 0.001;
    zoomFit.disabled = false;
    if (frameBtn) {
      frameBtn.disabled = false;
      frameBtn.setAttribute('aria-pressed', String(framing));
      frameBtn.classList.toggle('is-active', framing);
    }
  };

  const updateRenderedCount = () => {
    let count = 0;
    for (const entry of entries) if (entry.renderedWidth > 0) count++;
    root.dataset.renderedCount = String(count);
  };

  const availableWidth = () => scroller.clientWidth - (window.innerWidth >= 700 ? 40 : 20);
  const computeFitWidth = () => {
    const avail = availableWidth();
    return Math.max(180, Math.min(avail > 0 ? avail : 360, 1100));
  };

  // Keep horizontal scrolling possible until ResizeObserver sizes the zoomed pages for a wider screen.
  const keepScrollRange = () => {
    const extra = Math.max(0, Math.round(fitWidth * zoom) - availableWidth());
    pagesHost.style.minWidth = `calc(100% + ${extra}px)`;
  };

  const applyEntrySize = entry => {
    const w = Math.max(120, Math.round(fitWidth * zoom));
    const h = Math.max(120, Math.round(w * entry.ratio));
    entry.cssWidth = w;
    entry.cssHeight = h;
    entry.el.style.width = `${w}px`;
    entry.el.style.height = `${h}px`;
    // Until the page is drawn again, its old drawing keeps to the new size, as its links do.
    if (entry.canvas) {
      entry.canvas.style.width = `${w}px`;
      entry.canvas.style.height = `${h}px`;
    }
  };

  // Only retain text already drawn by PDF.js. Never fetch extra pages for a comparison.
  const before = resume?.words ?? new Map();
  function snapshot() {
    updateCurrentPage();
    const here = entries[currentPage - 1];
    if (!here) return;
    const words = new Map();
    for (const entry of entries) {
      if (!entry.textLayer.childElementCount) continue;
      const text = before.get(entry.num) ?? entry.textLayer.textContent;
      if (text.length <= 24000) words.set(entry.num, text);
    }
    return {page:currentPage, zoom, left:scroller.scrollLeft, top:scroller.scrollTop - here.el.offsetTop, words};
  }
  const marks = before.size && CSS.highlights && new Highlight();
  function clearChanges() {
    before.clear();
    if (marks && CSS.highlights.get('pdf-changed') === marks) CSS.highlights.delete('pdf-changed');
    if (marks) marks.clear();
  }
  let pressed;
  scroller.addEventListener('pointerdown', e => { pressed = e; }, true);
  scroller.addEventListener('click', e => {
    if (pressed && Math.hypot(e.clientX-pressed.clientX, e.clientY-pressed.clientY)<4) clearChanges();
    pressed = null;
  }, true);
  function highlight(entry) {
    const old = before.get(entry.num), layer = entry.textLayer;
    if (!marks || old === undefined) return;
    const text = layer.textContent;
    if (text === old || text.length > 24000) return;
    const pairs = window.OrreryDocumentChanges?.common(old, text, 500);
    if (!pairs) return;
    const changed = new Uint8Array(text.length).fill(1);
    for (const [,i] of pairs) changed[i] = 0;
    let at = 0;
    for (const {firstChild:node} of layer.children) {
      for (let i=0; i<node.length;) {
        if (!changed[at+i]) { i++; continue; }
        const start=i;
        while (i<node.length && changed[at+i]) i++;
        const range = new Range();
        range.setStart(node,start); range.setEnd(node,i);
        marks.add(range);
        (entry.changes ??= []).push(range);
      }
      at += node.length;
    }
    if (marks.size) CSS.highlights.set('pdf-changed',marks);
  }
  function clearRanges(entry) {
    for (const range of entry.changes || []) marks.delete(range);
    entry.changes = null;
  }
  const clearEntryCanvas = entry => {
    if (entry.renderTask) {
      try { entry.renderTask.cancel(); } catch { /* already finished */ }
      entry.renderTask = null;
    }
    if (entry.canvas) {
      entry.canvas.width = 0;
      entry.canvas.height = 0;
      entry.canvas.remove();
      entry.canvas = null;
    }
    if (entry.linkLayer) {
      entry.linkLayer.replaceChildren();
    }
    if (entry.textLayer) {
      clearRanges(entry);
      entry.textLayer.replaceChildren();
    }
    entry.renderedWidth = 0;
    entry.renderedPixels = 0;
    entry.el.classList.remove('is-rendered');
  };

  const evictDistantPages = (keepPage = null) => {
    const rendered = entries.filter(e => e.renderedWidth > 0);
    let totalPixels = rendered.reduce((sum, e) => sum + e.renderedPixels, 0);
    if (rendered.length <= MAX_RENDERED_PAGES && totalPixels <= MAX_TOTAL_PIXELS) {
      updateRenderedCount();
      return;
    }
    rendered.sort((a, b) => Math.abs(b.num - currentPage) - Math.abs(a.num - currentPage));
    for (const entry of rendered) {
      if (rendered.filter(e => e.renderedWidth > 0).length <= MAX_RENDERED_PAGES
          && totalPixels <= MAX_TOTAL_PIXELS) break;
      if (entry.num === keepPage || entry.num === currentPage) continue;
      if (nearPages.has(entry.num) && rendered.filter(e => e.renderedWidth > 0).length <= 4) continue;
      totalPixels -= entry.renderedPixels;
      clearEntryCanvas(entry);
    }
    updateRenderedCount();
  };

  const updateCurrentPage = () => {
    if (!entries.length) return;
    const viewMid = scroller.scrollTop + scroller.clientHeight * 0.35;
    let first;
    let best = entries[0];
    let bestDist = Infinity;
    for (const entry of entries) {
      const top = entry.el.offsetTop;
      const bottom = top + entry.el.offsetHeight;
      if (!first && bottom > scroller.scrollTop) first = entry.el;
      if (viewMid >= top && viewMid <= bottom) {
        best = entry;
        break;
      }
      const dist = Math.min(Math.abs(viewMid - top), Math.abs(viewMid - bottom));
      if (dist < bestDist) {
        bestDist = dist;
        best = entry;
      }
    }
    // Remember the top left of the view on the first visible page, independent of the toolbar's page.
    const { scrollTop: top, scrollLeft: left } = scroller;
    if (first && Math.abs(computeFitWidth() - fitWidth) < 4 && (top !== place?.top || left !== place?.left)) {
      const view = scroller.getBoundingClientRect(), box = first.getBoundingClientRect();
      place = { el: first, top, left, x: (view.left - box.left) / box.width, y: (view.top - box.top) / box.height };
    }
    if (best && best.num !== currentPage) {
      currentPage = best.num;
      updateToolbar();
    }
  };

  const enqueuePage = entry => {
    if (destroyed || !pdfDoc) return;
    // Zooming and turning the phone both change the width a page has to be drawn for.
    if (entry.renderedWidth === entry.cssWidth && entry.canvas) return;
    if (entry.rendering && entry.renderingWidth === entry.cssWidth) return;
    if (!renderQueue.includes(entry)) renderQueue.push(entry);
    pumpQueue();
  };

  const pumpQueue = () => {
    if (destroyed || !pdfDoc) return;
    while (activeRenders < 2 && renderQueue.length) {
      renderQueue.sort((a, b) => Math.abs(a.num - currentPage) - Math.abs(b.num - currentPage));
      const entry = renderQueue.shift();
      if (!nearPages.has(entry.num) && entry.num !== currentPage) continue;
      if (entry.renderedWidth === entry.cssWidth && entry.canvas) continue;
      void renderEntry(entry);
    }
  };

  const renderLinkLayer = async (entry, pageObj, displayViewport, renderWidth) => {
    if (destroyed || !entry.linkLayer || entry.cssWidth !== renderWidth) return;
    let annotations;
    try {
      annotations = await pageObj.getAnnotations({ intent: 'display' });
    } catch {
      return;
    }
    if (destroyed || !entry.linkLayer || entry.cssWidth !== renderWidth) return;
    const frag = document.createDocumentFragment();
    for (const ann of annotations) {
      if (ann?.subtype !== 'Link' || ann.dest || !Array.isArray(ann.rect) || ann.rect.length !== 4) continue;
      const href = safeExternalUrl(ann.url);
      if (!href) continue;
      const [x1, y1] = displayViewport.convertToViewportPoint(ann.rect[0], ann.rect[1]);
      const [x2, y2] = displayViewport.convertToViewportPoint(ann.rect[2], ann.rect[3]);
      const rect = [Math.min(x1, x2), Math.min(y1, y2), Math.max(x1, x2), Math.max(y1, y2)];
      const left = clamp((rect[0] / displayViewport.width) * 100, 0, 100);
      const top = clamp((rect[1] / displayViewport.height) * 100, 0, 100);
      const width = clamp(((rect[2] - rect[0]) / displayViewport.width) * 100, 0, 100 - left);
      const height = clamp(((rect[3] - rect[1]) / displayViewport.height) * 100, 0, 100 - top);
      if (width <= 0 || height <= 0) continue;
      const a = make('a', 'pdf-link-hit');
      a.href = href;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.title = href;
      a.setAttribute('aria-label', `Open link: ${href}`);
      a.style.left = `${left}%`;
      a.style.top = `${top}%`;
      a.style.width = `${width}%`;
      a.style.height = `${height}%`;
      frag.append(a);
    }
    entry.linkLayer.replaceChildren(frag);
  };

  const measure = document.createElement('canvas').getContext('2d');
  const renderTextLayer = async (entry, pageObj, displayViewport, renderWidth) => {
    if (destroyed || !entry.textLayer || entry.renderedWidth !== renderWidth || entry.cssWidth !== renderWidth) return;
    let content;
    try { content = await pageObj.getTextContent(); } catch { return; }
    if (destroyed || !entry.textLayer || entry.renderedWidth !== renderWidth || entry.cssWidth !== renderWidth) return;
    const frag = document.createDocumentFragment();
    const util = pdfjsLib?.Util;
    for (const item of content?.items || []) {
      if (!item?.str || !Array.isArray(item.transform) || item.transform.length < 6) continue;
      const tx = util?.transform ? util.transform(displayViewport.transform, item.transform) : item.transform;
      const fontH = Math.max(4, Math.hypot(tx[2], tx[3]));
      const span = make('span', 'pdf-text-span', item.str);
      // Keep the PDF run's extent, not the browser's substitute font width.
      // The viewport includes CropBox rotation. Never infer a partial run.
      const advance = Math.hypot(item.transform[0], item.transform[1]);
      if (onRegion && item.str.trim() && advance && item.width > 0 && item.dir !== 'ttb') {
        const k = item.width / advance;
        const bounds = (origin, along, up, size) => {
          const ends = [origin, origin + along * k];
          return [Math.min(...ends) + Math.min(up, -up / 4),
                  Math.max(...ends) + Math.max(up, -up / 4)].map(v => v * 10000 / size);
        };
        const [left, right] = bounds(tx[4], tx[0], tx[2], displayViewport.width);
        const [top, bottom] = bounds(tx[5], tx[1], tx[3], displayViewport.height);
        span.pdfRun = {left, top, right, bottom, text: item.str.trim()};
      }
      span.style.left = `${tx[4]}px`;
      span.style.top = `${tx[5] - fontH}px`;
      span.style.fontSize = `${fontH}px`;
      // Fit the selectable glyphs, not just their enclosing box. No DOM layout reads.
      const fallback = content.styles?.[item.fontName]?.fontFamily || 'sans-serif';
      const font = pageObj.commonObjs?.has(item.fontName) && pageObj.commonObjs.get(item.fontName);
      const family = font?.loadedName ? '"' + font.loadedName + '", ' + fallback : fallback;
      span.style.fontFamily = family;
      let scaleX = Math.hypot(tx[0], tx[1]) / fontH;
      if (measure && item.width > 0 && item.dir !== 'ttb') {
        measure.font = fontH + 'px ' + family;
        const width = measure.measureText(item.str).width;
        if (width) scaleX = item.width * displayViewport.scale / width;
      }
      const angle = Math.atan2(tx[1], tx[0]);
      span.style.transform = `rotate(${angle}rad) scaleX(${scaleX})`;
      frag.append(span);
    }
    clearRanges(entry);
    entry.textLayer.replaceChildren(frag);
    highlight(entry);
    onPageRendered?.(entry.num);
  };

  const renderEntry = async entry => {
    const targetWidth = entry.cssWidth;
    if (entry.renderTask) {
      try { entry.renderTask.cancel(); } catch { /* ignore */ }
      entry.renderTask = null;
    }
    activeRenders++;
    const drawing = {};
    entry.rendering = drawing;
    entry.renderingWidth = targetWidth;
    try {
      const pageObj = entry.pageObj || await pdfDoc.getPage(entry.num);
      entry.pageObj = pageObj;
      if (destroyed || !nearPages.has(entry.num) && entry.num !== currentPage) return;
      const baseViewport = pageObj.getViewport({ scale: 1 });
      const actualRatio = baseViewport.height / Math.max(1, baseViewport.width);
      if (Math.abs(entry.ratio - actualRatio) > 0.005) {
        // The last scroll may not be recorded yet. If the width has changed again, onResize takes it in and shows the place.
        const turned = place?.turned && Math.abs(computeFitWidth() - fitWidth) < 4;
        if (turned) updateCurrentPage();
        entry.ratio = clamp(actualRatio, 0.2, 5);
        applyEntrySize(entry);
        if (turned) showPlace(); // A newly drawn page can move the pages below it.
      }
      if (entry.cssWidth !== targetWidth) return;

      const cssWidth = entry.cssWidth;
      const cssHeight = entry.cssHeight;
      const cssScale = cssWidth / Math.max(1, baseViewport.width);
      const dpr = Math.min(window.devicePixelRatio || 1, 3);
      const rawW = cssWidth * dpr;
      const rawH = cssHeight * dpr;
      const pixelFactor = rawW * rawH > MAX_CANVAS_PIXELS
        ? Math.sqrt(MAX_CANVAS_PIXELS / (rawW * rawH))
        : 1;
      const renderScale = cssScale * dpr * pixelFactor;
      const viewport = pageObj.getViewport({ scale: renderScale });

      const canvas = make('canvas');
      const cw = Math.max(1, Math.floor(viewport.width));
      const ch = Math.max(1, Math.floor(viewport.height));
      canvas.width = cw;
      canvas.height = ch;
      canvas.style.width = `${cssWidth}px`;
      canvas.style.height = `${cssHeight}px`;
      const ctx = canvas.getContext('2d', { alpha: false });
      if (!ctx) return;
      ctx.fillStyle = '#ffffff';
      ctx.fillRect(0, 0, cw, ch);

      const renderTask = pageObj.render({
        canvasContext: ctx,
        viewport,
        annotationMode: pdfjsLib.AnnotationMode.DISABLE,
      });
      entry.renderTask = renderTask;
      await renderTask.promise;
      if (entry.renderTask === renderTask) entry.renderTask = null;
      if (destroyed || entry.cssWidth !== targetWidth) {
        canvas.width = 0;
        canvas.height = 0;
        return;
      }

      if (entry.canvas) {
        entry.canvas.width = 0;
        entry.canvas.height = 0;
        entry.canvas.remove();
      }
      entry.canvas = canvas;
      entry.el.insertBefore(canvas, entry.textLayer || entry.linkLayer);
      entry.el.classList.add('is-rendered');
      entry.renderedWidth = targetWidth;
      entry.renderedPixels = cw * ch;
      evictDistantPages(entry.num);
      const displayViewport = pageObj.getViewport({ scale: cssScale });
      void renderTextLayer(entry, pageObj, displayViewport, targetWidth);
      void renderLinkLayer(entry, pageObj, displayViewport, targetWidth);
      onPageRendered?.(entry.num);
    } catch {
      // Keep the rest of the PDF readable if a single page fails or is cancelled.
    } finally {
      // A newer drawing of this page keeps its own state.
      if (entry.rendering === drawing) entry.rendering = null;
      activeRenders--;
      pumpQueue();
    }
  };

  const rerenderNear = () => {
    for (const num of nearPages) {
      const entry = entries[num - 1];
      if (entry) enqueuePage(entry);
    }
    const cur = entries[currentPage - 1];
    if (cur) enqueuePage(cur);
  };

  const setZoom = (nextZoom, anchorX = null, anchorY = null) => {
    if (!numPages || destroyed) return;
    const clamped = clamp(Number(nextZoom.toFixed(3)), MIN_ZOOM, MAX_ZOOM);
    if (Math.abs(clamped - zoom) < 0.001) return;

    const rect = scroller.getBoundingClientRect();
    const localX = anchorX !== null ? clamp(anchorX - rect.left, 0, rect.width) : rect.width / 2;
    const localY = anchorY !== null ? clamp(anchorY - rect.top, 0, rect.height) : rect.height / 2;
    const contentX = scroller.scrollLeft + localX;
    const contentY = scroller.scrollTop + localY;
    const oldWidth = Math.max(1, pagesHost.scrollWidth);
    const oldHeight = Math.max(1, pagesHost.scrollHeight);
    const fracX = contentX / oldWidth;
    const fracY = contentY / oldHeight;

    zoom = clamped;
    for (const entry of entries) applyEntrySize(entry);
    keepScrollRange();
    pagesHost.style.transform = '';
    pagesHost.style.transformOrigin = '';

    const newWidth = pagesHost.scrollWidth;
    const newHeight = pagesHost.scrollHeight;
    scroller.scrollLeft = Math.max(0, fracX * newWidth - localX);
    scroller.scrollTop = Math.max(0, fracY * newHeight - localY);

    updateToolbar();
    rerenderNear();
  };

  const stepZoom = direction => {
    if (direction > 0) {
      const next = ZOOM_STEPS.find(z => z > zoom + 0.01) ?? MAX_ZOOM;
      setZoom(next);
    } else {
      const next = [...ZOOM_STEPS].reverse().find(z => z < zoom - 0.01) ?? MIN_ZOOM;
      setZoom(next);
    }
  };

  const onZoomOut = () => stepZoom(-1);
  const onZoomIn = () => stepZoom(1);
  const onZoomFit = () => setZoom(MIN_ZOOM);

  const onScroll = () => {
    if (scrollFrame) return;
    scrollFrame = requestAnimationFrame(() => {
      scrollFrame = 0;
      updateCurrentPage();
    });
  };

  const touchDistance = touches => {
    const dx = touches[0].clientX - touches[1].clientX;
    const dy = touches[0].clientY - touches[1].clientY;
    return Math.hypot(dx, dy);
  };

  const onTouchStart = e => {
    if (!numPages || framing) return;
    if (e.touches.length === 2) {
      const rect = scroller.getBoundingClientRect();
      const midX = (e.touches[0].clientX + e.touches[1].clientX) / 2;
      const midY = (e.touches[0].clientY + e.touches[1].clientY) / 2;
      pinch = {
        startDist: Math.max(10, touchDistance(e.touches)),
        startZoom: zoom,
        midX,
        midY,
        originX: scroller.scrollLeft + (midX - rect.left),
        originY: scroller.scrollTop + (midY - rect.top),
        targetZoom: zoom,
      };
      pagesHost.style.transformOrigin = `${pinch.originX}px ${pinch.originY}px`;
      return;
    }
    if (e.touches.length === 1 && !e.target.closest('a,button')) {
      const now = Date.now();
      const t = e.touches[0];
      if (now - lastTap.time < 300 && Math.hypot(t.clientX - lastTap.x, t.clientY - lastTap.y) < 32) {
        lastTap = { time: 0, x: 0, y: 0 };
        setZoom(zoom > 1.05 ? MIN_ZOOM : 2, t.clientX, t.clientY);
      } else {
        lastTap = { time: now, x: t.clientX, y: t.clientY };
      }
    }
  };

  const onTouchMove = e => {
    if (framing || !pinch || e.touches.length !== 2) return;
    e.preventDefault();
    const dist = Math.max(10, touchDistance(e.touches));
    const targetZoom = clamp(pinch.startZoom * (dist / pinch.startDist), MIN_ZOOM, MAX_ZOOM);
    pinch.targetZoom = targetZoom;
    pinch.midX = (e.touches[0].clientX + e.touches[1].clientX) / 2;
    pinch.midY = (e.touches[0].clientY + e.touches[1].clientY) / 2;
    const factor = targetZoom / pinch.startZoom;
    pagesHost.style.transform = `scale(${factor})`;
  };

  const finishPinch = () => {
    if (!pinch) return;
    const { targetZoom, midX, midY } = pinch;
    pinch = null;
    pagesHost.style.transform = '';
    pagesHost.style.transformOrigin = '';
    setZoom(targetZoom, midX, midY);
  };

  const onWheel = e => {
    if (!numPages || !(e.ctrlKey || e.metaKey)) return;
    e.preventDefault();
    const factor = Math.exp(-e.deltaY * 0.005);
    setZoom(zoom * factor, e.clientX, e.clientY);
  };

  const showPlace = () => {
    // Height can settle later. Keep the requested point even if the view is temporarily too tall.
    const view = scroller.getBoundingClientRect(), box = place.el.getBoundingClientRect();
    scroller.scrollBy(box.left - view.left + place.x * box.width, box.top - view.top + place.y * box.height);
    place.top = scroller.scrollTop;
    place.left = scroller.scrollLeft;
    place.turned = true;
  };

  const onResize = () => {
    if (destroyed || !numPages || !scroller.clientWidth) return;
    const nextFit = computeFitWidth();
    const turned = Math.abs(nextFit - fitWidth) >= 4;
    if (!turned && !place?.turned) return;
    if (place) {
      // Include a last scroll in this frame, except when a taller view made the browser move back from the end.
      place.x += (scroller.scrollLeft - place.left) / place.el.offsetWidth;
      if (place.top <= scroller.scrollHeight - scroller.clientHeight) {
        place.y += (scroller.scrollTop - place.top) / place.el.offsetHeight;
      }
    }
    if (turned) {
      fitWidth = nextFit;
      for (const entry of entries) applyEntrySize(entry);
      keepScrollRange();
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(rerenderNear, 120);
    }
    if (place) showPlace();
  };

  zoomOut.addEventListener('click', onZoomOut);
  zoomIn.addEventListener('click', onZoomIn);
  zoomFit.addEventListener('click', onZoomFit);
  scroller.addEventListener('scroll', onScroll, { passive: true });
  scroller.addEventListener('touchstart', onTouchStart, { passive: true });
  scroller.addEventListener('touchmove', onTouchMove, { passive: false });
  scroller.addEventListener('touchend', finishPinch, { passive: true });
  scroller.addEventListener('touchcancel', finishPinch, { passive: true });
  scroller.addEventListener('wheel', onWheel, { passive: false });

  const setFraming = next => {
    framing = Boolean(next);
    options.onFrame?.(framing);
    root.classList.toggle('is-framing', framing);
    scroller.classList.toggle('is-framing', framing);
    for (const entry of entries) entry.regionLayer?.classList.toggle('is-active', framing);
    updateToolbar();
  };
  const onFrameToggle = () => setFraming(!framing);
  frameBtn?.addEventListener('click', onFrameToggle);

  let selFrame = 0, selInfo = null, selCommentBtn = null, selQuoteBtn = null;
  const hideSelBtns = () => { selInfo = null; if (selCommentBtn) selCommentBtn.hidden = true; if (selQuoteBtn) selQuoteBtn.hidden = true; };
  if (typeof onTextSelect === 'function' || typeof onQuote === 'function') {
    const mk = (cls, label, aria) => {
      const b = make('button', cls, label);
      b.type = 'button'; b.hidden = true; b.setAttribute('aria-label', aria);
      tool(b,label==='Quote'?'reply':'pencil');
      for (const t of ['pointerdown', 'mousedown']) b.addEventListener(t, ev => ev.preventDefault());
      root.append(b); return b;
    };
    if (typeof onTextSelect === 'function') {
      selCommentBtn = mk('doc-comment-trigger', 'Comment', 'Add comment on selection');
      selCommentBtn.addEventListener('click', ev => {
        ev.stopPropagation();
        if (!selInfo) return;
        const chosen = selInfo; window.getSelection?.()?.removeAllRanges(); hideSelBtns();
        onTextSelect(chosen);
      });
    }
    if (typeof onQuote === 'function') {
      selQuoteBtn = mk('doc-comment-trigger', 'Quote', 'Reply with quote');
      selQuoteBtn.addEventListener('click', ev => {
        ev.stopPropagation();
        if (!selInfo) return;
        const chosen = selInfo; window.getSelection?.()?.removeAllRanges(); hideSelBtns();
        onQuote(chosen);
      });
    }
  }
  const readSelection = () => {
    selFrame = 0;
    if (framing || destroyed) return hideSelBtns();
    const sel = window.getSelection?.();
    if (!sel || sel.isCollapsed || sel.rangeCount !== 1) return hideSelBtns();
    const range = sel.getRangeAt(0);
    const el = range.startContainer.nodeType === 1 ? range.startContainer : range.startContainer.parentElement;
    const pageEl = el?.closest?.('.pdf-page');
    const text = sel.toString().trim();
    if (!pageEl || !root.contains(pageEl) || !text) return hideSelBtns();
    const from = Number(pageEl.dataset.page) || currentPage;
    const endEl = range.endContainer.nodeType === 1 ? range.endContainer : range.endContainer.parentElement;
    const to = Number(endEl?.closest?.('.pdf-page')?.dataset.page) || from;
    const heading = `PDF text · page ${from}${to > from ? '–' + to : ''} · TeX location unverified`;
    selInfo = { page: from, to, range: range.cloneRange(), heading, text, sha256: pdfSha256 };
    const bounds = range.getBoundingClientRect();
    const area = scroller.getBoundingClientRect();
    const top = Math.max(area.top + 8, Math.min(bounds.bottom + 20, area.bottom - 52));
    const speaker=root.closest('.conversation-preview,.conversation-pdf-viewer')?.querySelector('.read-selection');
    let left = Math.max(area.left + 8, Math.min(bounds.left, area.right - (speaker?148:100)));
    if (selCommentBtn) { selCommentBtn.hidden = false; selCommentBtn.style.top = `${Math.round(top)}px`; selCommentBtn.style.left = `${Math.round(left)}px`; left += selCommentBtn.offsetWidth + 4; }
    if (selQuoteBtn) { selQuoteBtn.hidden = false; selQuoteBtn.style.top = `${Math.round(top)}px`; selQuoteBtn.style.left = `${Math.round(Math.min(left, area.right - 52))}px`; }
    if(speaker){
      speaker.style.left=Math.round(left+(selQuoteBtn?selQuoteBtn.offsetWidth+4:0))+'px';
      speaker.style.top=Math.round(top)+'px';
    }
  };
  const onSelectionChange = () => { if ((selCommentBtn || selQuoteBtn) && !selFrame) selFrame = requestAnimationFrame(readSelection); };
  document.addEventListener('selectionchange', onSelectionChange);
  scroller.addEventListener('scroll', onSelectionChange, { passive: true });

  const destroy = () => {
    if (destroyed) return;
    destroyed = true;
    clearChanges();
    abortController.abort();
    clearTimeout(resizeTimer);
    if (selFrame) cancelAnimationFrame(selFrame);
    document.removeEventListener('selectionchange', onSelectionChange);
    scroller.removeEventListener('scroll', onSelectionChange);
    selCommentBtn?.remove(); selQuoteBtn?.remove();
    frameBtn?.removeEventListener('click', onFrameToggle);
    if (scrollFrame) cancelAnimationFrame(scrollFrame);
    intersection?.disconnect();
    resizeObserver?.disconnect();
    for (const entry of entries) clearEntryCanvas(entry);
    entries.length = 0;
    nearPages.clear();
    renderQueue.length = 0;
    try { loadingTask?.destroy?.(); } catch { /* ignore */ }
    try { pdfDoc?.destroy?.(); } catch { /* ignore */ }
    loadingTask = null;
    pdfDoc = null;
    if (externalSignal) externalSignal.removeEventListener('abort', destroy);
  };

  if (externalSignal) {
    if (externalSignal.aborted) {
      destroy();
      return { destroy };
    }
    externalSignal.addEventListener('abort', destroy, { once: true });
  }

  (async () => {
    if (!SAFE_MEDIA_URL.test(url || '')) {
      setError('denied');
      return;
    }
    try {
      const [bytes, mod] = await Promise.all([
        options.cache?.bytes?.slice() || fetchPdfBytes(url, abortController.signal, (received, total, pct) => {
          if (total) setStatus(`Loading PDF… ${formatBytes(received)} / ${formatBytes(total)} (${pct}%)`);
          else setStatus(`Loading PDF… ${formatBytes(received)}`);
        }, fetch),
        loadPdfJs(),
      ]);
      if (destroyed) return;
      pdfjsLib = mod;
      // PDF.js transfers its input to a worker. Retain just the source,
      // never the canvases, page objects or the viewer after closing.
      if (options.cache && !options.cache.bytes) options.cache.bytes = bytes.slice();
      try {
        if (crypto?.subtle?.digest) {
          const digest = await crypto.subtle.digest('SHA-256', bytes);
          pdfSha256 = [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('');
        }
      } catch { /* SHA-256 optional if subtle unavailable */ }
      setStatus('Opening PDF…');

      if (destroyed) return;
      // A fresh worker would have to fetch its module again while offline.
      if (options.cache) options.cache.worker ??= new pdfjsLib.PDFWorker();
      loadingTask = pdfjsLib.getDocument({
        worker: options.cache?.worker,
        ...pdfOptions(bytes),
      });

      loadingTask.onPassword = () => {
        passwordBlocked = true;
        try { loadingTask.destroy(); } catch { /* ignore */ }
        setError('password');
      };

      const doc = await loadingTask.promise;
      if (destroyed || passwordBlocked) {
        try { doc.destroy(); } catch { /* ignore */ }
        return;
      }
      pdfDoc = doc;
      numPages = doc.numPages;
      if (!numPages) {
        setError('damaged');
        return;
      }
      initialPage = clamp(initialPage, 1, numPages);
      currentPage = initialPage;
      fitWidth = computeFitWidth();

      try {
        const firstPage = await doc.getPage(initialPage);
        const vp = firstPage.getViewport({ scale: 1 });
        defaultRatio = clamp(vp.height / Math.max(1, vp.width), 0.25, 4);
      } catch { /* use default A4 ratio */ }
      if (destroyed) return;

      const frag = document.createDocumentFragment();
      for (let i = 1; i <= numPages; i++) {
        const el = make('div', 'pdf-page');
        el.dataset.page = String(i);
        const badge = make('span', 'pdf-page-num', `${i} / ${numPages}`);
        const textLayer = make('div', 'pdf-text-layer');
        const marksLayer = make('div', 'doc-comment-marks');
        const regionLayer = make('div', 'doc-region-layer');
        const linkLayer = make('div', 'pdf-link-layer');
        if (typeof onRegion === 'function' && typeof bindRegionDraw === 'function') {
          bindRegionDraw(regionLayer, {
            isActive: () => framing,
            onCommit: (box, rect) => {
              const sha = pdfSha256 || 'unavailable';
              const [x0, y0, x1, y1] = box;
              const position = `left ${x0/100}–${x1/100}%, top ${y0/100}–${y1/100}%.`;
              let excerpt = '';
              for (const {pdfRun: run} of textLayer.children) {
                if (!run || !(run.left >= x0 && run.right <= x1 && run.top >= y0 && run.bottom <= y1)) continue;
                excerpt += (excerpt ? ' ' : '') + run.text;
                if (excerpt.length > 300) {
                  const chars = Array.from(excerpt);
                  if (chars.length <= 300) continue;
                  excerpt = chars.slice(0, 300).join('') + '…';
                  break;
                }
              }
              onRegion({
                page: i, box, sha256: sha, rect,
                heading: `PDF area · page ${i} · TeX location unverified`,
                text: `PDF area: physical page ${i}; rotated CropBox top-left; scale 10000; x0,y0,x1,y1=${box.join(',')}; saved PDF SHA-256 ${sha}. ${position}` +
                  (excerpt ? ' PDF text wholly inside: ' + excerpt : ''),
              });
            },
          });
        }
        el.append(badge, textLayer, marksLayer, regionLayer, linkLayer);
        const entry = {
          num: i,
          el,
          textLayer,
          regionLayer,
          linkLayer,
          canvas: null,
          pageObj: null,
          ratio: defaultRatio,
          cssWidth: fitWidth,
          cssHeight: Math.round(fitWidth * defaultRatio),
          renderedWidth: 0,
          renderedPixels: 0,
          renderTask: null,
          rendering: null,
          renderingWidth: 0,
        };
        applyEntrySize(entry);
        entries.push(entry);
        frag.append(el);
      }
      pagesHost.replaceChildren(frag);

      root.dataset.pages = String(numPages);
      root.dataset.state = 'ready';
      setStatus('');
      updateToolbar();

      if (resume?.page === initialPage) {
        scroller.scrollTo(resume.left, entries[initialPage - 1].el.offsetTop + resume.top);
      } else if (initialPage > 1) {
        const target = entries[initialPage - 1];
        if (target) scroller.scrollTop = Math.max(0, target.el.offsetTop - 8);
      }

      nearPages.add(initialPage);
      enqueuePage(entries[initialPage - 1]);

      if (typeof IntersectionObserver === 'function') {
        intersection = new IntersectionObserver(items => {
          if (destroyed) return;
          for (const item of items) {
            const num = Number(item.target.dataset.page);
            const entry = entries[num - 1];
            if (!entry) continue;
            if (item.isIntersecting) {
              nearPages.add(num);
              enqueuePage(entry);
            } else {
              nearPages.delete(num);
            }
          }
          evictDistantPages();
        }, { root: scroller, rootMargin: '600px 0px' });
        for (const entry of entries) intersection.observe(entry.el);
      }

      if (typeof ResizeObserver === 'function') {
        resizeObserver = new ResizeObserver(onResize);
        resizeObserver.observe(scroller);
      }
    } catch (err) {
      if (destroyed || passwordBlocked || err?.message === 'aborted') return;
      if (err?.message && Object.hasOwn(PDF_MESSAGES, err.message)) {
        setError(err.message);
      } else if (err?.name === 'SyntaxError') {
        setError('unsupported');
      } else if (err?.name === 'PasswordException') {
        setError('password');
      } else if (err?.name === 'InvalidPDFException' || err?.name === 'FormatError' || err?.name === 'MissingPDFException') {
        setError('damaged');
      } else {
        setError('unavailable');
      }
    }
  })();

  const jumpToPage = num => {
    const entry = entries[clamp(Number(num) || 1, 1, Math.max(1, numPages)) - 1];
    if (entry) scroller.scrollTop = Math.max(0, entry.el.offsetTop - 8);
  };
  // Feed PDF.js runs to the same column and sentence ordering as the PC.
  // Offscreen pages need text only, never a canvas.
  function speechViewer(signal) {
    if (!pdfDoc || destroyed) throw Error('pdf_text_unavailable');
    const positions = new Map();
    let marked = [], observer;
    function mark(clip, follow) {
      observer?.disconnect();
      for (const el of marked) el.classList.remove('conversation-reading-block');
      marked = [];
      if (!clip) return;
      const layer = entries[clip.page - 1]?.textLayer;
      if (!layer) return;
      const pieces = positions.get(clip.page) || [];
      const paint = () => {
        marked = pieces.filter(p => clip.spans.some(([a,b]) => a < p.end && b > p.start))
          .map(p => layer.children[p.index]).filter(Boolean);
        for (const el of marked) el.classList.add('conversation-reading-block');
        if (follow && !framing && marked.length) marked.at(-1).scrollIntoView({block:'nearest'});
        follow = false;
      };
      if (!layer.childElementCount && follow) jumpToPage(clip.page);
      observer = new MutationObserver(paint);
      observer.observe(layer, {childList:true});
      paint();
    }
    return {
      mark,
      version: () => pdfSha256, pageCount: () => numPages, page: () => currentPage,
      async same() {
        if (destroyed) return false;
        const response = await fetch(url, {method:'HEAD', cache:'no-store', signal});
        if ([502,503,504].includes(response.status)) throw Error('offline');
        return response.ok;
      },
      async lines(n) {
        const page = await pdfDoc.getPage(n), v = page.getViewport({scale:1});
        const {items,styles} = await page.getTextContent();
        const lines = [], axes = [];
        const units = n => Math.round(Math.max(0,Math.min(1,n))*10000);
        let index = -1;
        for (const item of items) {
          if (!item.str || !Array.isArray(item.transform) || item.transform.length < 6) continue;
          index++;
          if (!item.str.trim()) continue;
          const [a,b,c,d,x,y] = pdfjsLib.Util.transform(v.transform,item.transform);
          // As on the PC, skip a vertical plot label only when its column has
          // a nearby caption below it and no intervening body text.
          if (!v.rotation && item.dir==='ltr' && !styles[item.fontName]?.vertical && Math.abs(a)+Math.abs(d)<0.01 && b*c>0) {
            const end=y+Math.sign(b)*item.width;
            axes.push([units(x/v.width),units(Math.min(y,end)/v.height),units(Math.max(y,end)/v.height)]);
            continue;
          }
          if (item.dir === 'ttb' || Math.abs(b)>0.01 || a<=0 || d>=0) {
            lines.incomplete = true;
            continue;
          }
          const box = [x/v.width,(y+d)/v.height,(x+item.width)/v.width,y/v.height];
          lines.push({index,chars:Array.from(item.str.trim()),box:box.map(value=>Math.round(value*10000))});
        }
        if (axes.length>100 || axes.some(([x,t,b])=>{
          const caption=lines.find(({chars,box:[l,y,r]})=>/^(図|Fig\.|Figure) ?[0-9]/u.test(chars.join('')) &&
            y>=b && y-b<3500 && (x<5000?l<5000:r>5000));
          return !caption || lines.some(({box:[l,y,r,h]})=>l-100<=x && x<=r+100 && h>=t && y<caption.box[1]);
        })) lines.incomplete=true;
        const order = window.OrreryPdfSpeech.indexPage?.(lines);
        if (order) {
          lines.reading = order;
          positions.set(n, order.map(p=>({index:lines[p.index].index,start:p.start,end:p.start+p.ink})));
        }
        return lines;
      },
    };
  }
  return { destroy, jumpToPage, speechViewer, snapshot, version: () => pdfSha256,
    zoomBy: ratio => setZoom(zoom * ratio) };
}
