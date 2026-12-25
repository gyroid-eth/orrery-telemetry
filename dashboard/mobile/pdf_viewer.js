/* Lazy-loaded in-app PDF.js viewer for Phone Access (phone, tablet, and PC Reader).
   Fetches strictly same-origin document-media bytes within 16 MiB, disables scripting,
   forms, XFA, eval, and WASM, and renders only pages near the viewport. */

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

function supportsPdfViewer() {
  return (
    typeof Worker === 'function'
    && typeof Promise === 'function'
    && typeof URL === 'function'
    && typeof Math.hypot === 'function'
    && typeof Uint8Array === 'function'
    && typeof fetch === 'function'
  );
}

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

async function fetchPdfBytes(url, signal, onProgress) {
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

export function mountPdfViewer(container, options = {}) {
  const { url, page: initialPageRaw, signal: externalSignal, onStatus } = options;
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
  zoomGroup.append(zoomOut, zoomFit, zoomIn);
  bar.append(pageInfo, zoomGroup);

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
  let zoom = 1;
  let fitWidth = 0;
  let defaultRatio = 1.414;
  let currentPage = 1;
  let initialPage = /^[1-9]\d{0,8}$/.test(String(initialPageRaw ?? '')) ? Number(initialPageRaw) : 1;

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
    if (onStatus) onStatus(msg, isError);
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
  };

  const updateRenderedCount = () => {
    let count = 0;
    for (const entry of entries) if (entry.renderedZoom > 0) count++;
    root.dataset.renderedCount = String(count);
  };

  const computeFitWidth = () => {
    const pad = window.innerWidth >= 700 ? 40 : 20;
    const avail = scroller.clientWidth - pad;
    return Math.max(180, Math.min(avail > 0 ? avail : 360, 1100));
  };

  const applyEntrySize = entry => {
    const w = Math.max(120, Math.round(fitWidth * zoom));
    const h = Math.max(120, Math.round(w * entry.ratio));
    entry.cssWidth = w;
    entry.cssHeight = h;
    entry.el.style.width = `${w}px`;
    entry.el.style.height = `${h}px`;
  };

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
    entry.renderedZoom = 0;
    entry.renderedPixels = 0;
    entry.el.classList.remove('is-rendered');
  };

  const evictDistantPages = (keepPage = null) => {
    const rendered = entries.filter(e => e.renderedZoom > 0);
    let totalPixels = rendered.reduce((sum, e) => sum + e.renderedPixels, 0);
    if (rendered.length <= MAX_RENDERED_PAGES && totalPixels <= MAX_TOTAL_PIXELS) {
      updateRenderedCount();
      return;
    }
    rendered.sort((a, b) => Math.abs(b.num - currentPage) - Math.abs(a.num - currentPage));
    for (const entry of rendered) {
      if (rendered.filter(e => e.renderedZoom > 0).length <= MAX_RENDERED_PAGES
          && totalPixels <= MAX_TOTAL_PIXELS) break;
      if (entry.num === keepPage || entry.num === currentPage) continue;
      if (nearPages.has(entry.num) && rendered.filter(e => e.renderedZoom > 0).length <= 4) continue;
      totalPixels -= entry.renderedPixels;
      clearEntryCanvas(entry);
    }
    updateRenderedCount();
  };

  const updateCurrentPage = () => {
    if (!entries.length) return;
    const viewMid = scroller.scrollTop + scroller.clientHeight * 0.35;
    let best = entries[0];
    let bestDist = Infinity;
    for (const entry of entries) {
      const top = entry.el.offsetTop;
      const bottom = top + entry.el.offsetHeight;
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
    if (best && best.num !== currentPage) {
      currentPage = best.num;
      updateToolbar();
    }
  };

  const enqueuePage = entry => {
    if (destroyed || !pdfDoc) return;
    if (Math.abs(entry.renderedZoom - zoom) < 0.001 && entry.canvas) return;
    if (entry.rendering && Math.abs(entry.renderingZoom - zoom) < 0.001) return;
    if (!renderQueue.includes(entry)) renderQueue.push(entry);
    pumpQueue();
  };

  const pumpQueue = () => {
    if (destroyed || !pdfDoc) return;
    while (activeRenders < 2 && renderQueue.length) {
      renderQueue.sort((a, b) => Math.abs(a.num - currentPage) - Math.abs(b.num - currentPage));
      const entry = renderQueue.shift();
      if (!nearPages.has(entry.num) && entry.num !== currentPage) continue;
      if (Math.abs(entry.renderedZoom - zoom) < 0.001 && entry.canvas) continue;
      void renderEntry(entry);
    }
  };

  const renderLinkLayer = async (entry, pageObj, displayViewport, renderZoom) => {
    if (destroyed || !entry.linkLayer || Math.abs(zoom - renderZoom) >= 0.001) return;
    let annotations;
    try {
      annotations = await pageObj.getAnnotations({ intent: 'display' });
    } catch {
      return;
    }
    if (destroyed || !entry.linkLayer || Math.abs(zoom - renderZoom) >= 0.001) return;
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

  const renderEntry = async entry => {
    const targetZoom = zoom;
    const targetWidth = entry.cssWidth;
    if (entry.renderTask) {
      try { entry.renderTask.cancel(); } catch { /* ignore */ }
      entry.renderTask = null;
    }
    activeRenders++;
    entry.rendering = true;
    entry.renderingZoom = targetZoom;
    try {
      const pageObj = entry.pageObj || await pdfDoc.getPage(entry.num);
      entry.pageObj = pageObj;
      if (destroyed || !nearPages.has(entry.num) && entry.num !== currentPage) return;
      const baseViewport = pageObj.getViewport({ scale: 1 });
      const actualRatio = baseViewport.height / Math.max(1, baseViewport.width);
      if (Math.abs(entry.ratio - actualRatio) > 0.005) {
        entry.ratio = clamp(actualRatio, 0.2, 5);
        applyEntrySize(entry);
      }
      if (Math.abs(zoom - targetZoom) >= 0.001) return;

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
      if (destroyed || Math.abs(zoom - targetZoom) >= 0.001 || Math.abs(entry.cssWidth - targetWidth) > 2) {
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
      entry.el.insertBefore(canvas, entry.linkLayer);
      entry.el.classList.add('is-rendered');
      entry.renderedZoom = targetZoom;
      entry.renderedPixels = cw * ch;
      evictDistantPages(entry.num);
      const displayViewport = pageObj.getViewport({ scale: cssScale });
      void renderLinkLayer(entry, pageObj, displayViewport, targetZoom);
    } catch (err) {
      if (err?.name !== 'RenderingCancelledException' && !destroyed && root.dataset.state === 'ready') {
        // Keep the rest of the PDF readable if a single page fails to render.
      }
    } finally {
      entry.rendering = false;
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
    if (!numPages) return;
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
    if (!pinch || e.touches.length !== 2) return;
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

  const onResize = () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (destroyed || !numPages) return;
      const nextFit = computeFitWidth();
      if (Math.abs(nextFit - fitWidth) < 4) return;
      fitWidth = nextFit;
      for (const entry of entries) applyEntrySize(entry);
      rerenderNear();
    }, 120);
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

  const destroy = () => {
    if (destroyed) return;
    destroyed = true;
    abortController.abort();
    clearTimeout(resizeTimer);
    if (scrollFrame) cancelAnimationFrame(scrollFrame);
    intersection?.disconnect();
    resizeObserver?.disconnect();
    zoomOut.removeEventListener('click', onZoomOut);
    zoomIn.removeEventListener('click', onZoomIn);
    zoomFit.removeEventListener('click', onZoomFit);
    scroller.removeEventListener('scroll', onScroll);
    scroller.removeEventListener('touchstart', onTouchStart);
    scroller.removeEventListener('touchmove', onTouchMove);
    scroller.removeEventListener('touchend', finishPinch);
    scroller.removeEventListener('touchcancel', finishPinch);
    scroller.removeEventListener('wheel', onWheel);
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
      return { destroy, getState: () => ({ state: 'closed', zoom, page: currentPage, pages: numPages }) };
    }
    externalSignal.addEventListener('abort', destroy, { once: true });
  }

  (async () => {
    if (!SAFE_MEDIA_URL.test(url || '')) {
      setError('denied');
      return;
    }
    if (!supportsPdfViewer()) {
      setError('unsupported');
      return;
    }
    try {
      const [bytes, mod] = await Promise.all([
        fetchPdfBytes(url, abortController.signal, (received, total, pct) => {
          if (total) setStatus(`Loading PDF… ${formatBytes(received)} / ${formatBytes(total)} (${pct}%)`);
          else setStatus(`Loading PDF… ${formatBytes(received)}`);
        }),
        loadPdfJs(),
      ]);
      if (destroyed) return;
      pdfjsLib = mod;
      setStatus('Opening PDF…');

      loadingTask = pdfjsLib.getDocument({
        data: bytes,
        cMapUrl: '/vendor/pdfjs/cmaps/',
        cMapPacked: true,
        standardFontDataUrl: '/vendor/pdfjs/standard_fonts/',
        wasmUrl: '/vendor/pdfjs/wasm/',
        useWasm: false,
        useSystemFonts: true,
        isEvalSupported: false,
        enableScripting: false,
        enableXfa: false,
        disableWorkerRendering: true,
        stopAtErrors: false,
      });

      let passwordBlocked = false;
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
        const linkLayer = make('div', 'pdf-link-layer');
        // Future text-selection and highlight overlay layers can mount between <canvas> and .pdf-link-layer (position: absolute; inset: 0) with zero cost today.
        el.append(badge, linkLayer);
        const entry = {
          num: i,
          el,
          linkLayer,
          canvas: null,
          pageObj: null,
          ratio: defaultRatio,
          cssWidth: fitWidth,
          cssHeight: Math.round(fitWidth * defaultRatio),
          renderedZoom: 0,
          renderedPixels: 0,
          renderTask: null,
          rendering: false,
          renderingZoom: 0,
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

      if (initialPage > 1) {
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
      if (destroyed || err?.message === 'aborted') return;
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

  return {
    destroy,
    setZoom,
    getState: () => ({
      state: root.dataset.state,
      error: root.dataset.error || '',
      zoom,
      page: currentPage,
      pages: numPages,
      renderedCount: Number(root.dataset.renderedCount || 0),
    }),
  };
}
