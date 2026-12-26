"""Tests for loading full Mail bodies from mobile Reader Mail cards (#4396)."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import http.client
import json
from pathlib import Path
import re
import shutil
import subprocess
import threading

import pytest

from dashboard import mobile_history as history
from dashboard import mobile_projection as projection
from dashboard import mobile_relay as relay

ROOT = Path(__file__).resolve().parents[1]


def _node(code: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    res = subprocess.run(
        [node, "-e", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    if res.returncode:
        raise AssertionError(res.stderr[-3000:])
    return json.loads(res.stdout)


@contextmanager
def _serving(server):
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        worker.join(3)
        assert not worker.is_alive()


def _mobile_req(port: int, path: str):
    con = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        con.request(
            "GET",
            path,
            headers={
                "Host": "viewer.example.ts.net:9443",
                "Tailscale-User-Login": "owner@example.test",
            },
        )
        resp = con.getresponse()
        return resp.status, resp.read()
    finally:
        con.close()


def test_project_mail_detects_preview_and_fetch_only_shapes() -> None:
    base = {
        "direction": "received",
        "sender": "SenderAlpha",
        "recipients": ["ReaderBeta"],
        "subject": "Status report",
        "importance": "normal",
        "truncated": False,
    }

    with_prefix_and_trailer = history.project_mail(
        {
            **base,
            "coverage": "complete",
            "body": "Body preview: Changed file ⏎ - `ui/panel.html ... Call the ORRERY Mail fetch_inbox tool to read the rest.",
        }
    )
    assert with_prefix_and_trailer["coverage"] == "preview"
    assert with_prefix_and_trailer["body"] == "Changed file ⏎ - `ui/panel.html"

    without_ellipsis = history.project_mail(
        {
            **base,
            "coverage": "complete",
            "body": "Partial snippet Call the ORRERY Mail fetch_inbox tool to read the rest.",
        }
    )
    assert without_ellipsis["coverage"] == "preview"
    assert without_ellipsis["body"] == "Partial snippet"

    legacy_trailer = history.project_mail(
        {
            **base,
            "coverage": "complete",
            "body": "Legacy snippet ... Fetch inbox to read the rest.",
        }
    )
    assert legacy_trailer["coverage"] == "preview"
    assert legacy_trailer["body"] == "Legacy snippet"

    fetch_only = history.project_mail(
        {
            **base,
            "coverage": "complete",
            "body": "Please call the ORRERY Mail fetch_inbox tool to read it.",
        }
    )
    assert fetch_only["coverage"] == "unavailable"
    assert fetch_only["body"] == ""

    flagged_truncated = history.project_mail(
        {
            **base,
            "coverage": "complete",
            "body": "Clipped body text",
            "body_truncated": True,
        }
    )
    assert flagged_truncated["coverage"] == "preview"
    assert flagged_truncated["truncated"] is True

    complete = history.project_mail(
        {
            **base,
            "coverage": "complete",
            "body": "All 12 tests passed.",
        }
    )
    assert complete["coverage"] == "complete"
    assert complete["truncated"] is False
    assert complete["body"] == "All 12 tests passed."
    assert "message_id" not in complete

    with_id = history.project_mail({**base, "coverage": "preview", "body": "Shared preview", "message_id": 41})
    assert with_id["message_id"] == 41
    for bad in (0, -41, "41", 41.0, True, 2**53, None):
        projected = history.project_mail({**base, "coverage": "preview", "body": "Shared preview", "message_id": bad})
        assert "message_id" not in projected, bad


def test_mobile_reader_mail_full_body_flow_errors_and_cross_machine() -> None:
    got = _node(
        r"""
const fs = require('node:fs');
const vm = require('node:vm');

class ClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  _sync() { this.el.className = [...this.set].join(' '); }
  add(...xs) { xs.forEach(x => x && this.set.add(x)); this._sync(); }
  remove(...xs) { xs.forEach(x => this.set.delete(x)); this._sync(); }
  toggle(x, f) { const on = f === undefined ? !this.set.has(x) : Boolean(f); if (on) this.set.add(x); else this.set.delete(x); this._sync(); return on; }
  contains(x) { return this.set.has(x); }
}

class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.tag = this.tagName.toLowerCase();
    this.attrs = {};
    this.children = [];
    this.parent = null;
    this.dataset = {};
    this.listeners = {};
    this._text = '';
    this._id = '';
    this._hidden = false;
    this.disabled = false;
    this.title = '';
    this.tabIndex = 0;
    this.clientWidth = 360;
    this.clientHeight = 500;
    this.scrollHeight = 500;
    this.scrollTop = 0;
    this._className = '';
    this.classList = new ClassList(this);
    this.style = {
      map: {},
      setProperty: (k, v) => { this.style.map[k] = String(v); },
      getPropertyValue: k => this.style.map[k] || '',
    };
  }
  set className(v) { this._className = String(v || ''); this.classList.set = new Set(this._className.split(/\s+/).filter(Boolean)); }
  get className() { return this._className; }
  set id(v) { this._id = String(v); this.attrs.id = this._id; }
  get id() { return this._id; }
  set hidden(v) { this._hidden = Boolean(v); if (this._hidden) this.attrs.hidden = ''; else delete this.attrs.hidden; }
  get hidden() { return this._hidden; }
  set textContent(v) { this._text = String(v == null ? '' : v); if (this.children.length) this.children = []; }
  get textContent() { return this.children.length ? this.children.map(c => c.textContent).join('') : this._text; }
  get isConnected() { return this.parent !== null || this.tag === 'body'; }
  get parentNode() { return this.parent; }
  get parentElement() { return this.parent; }
  hasChildNodes() { return this.children.length > 0; }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === 'id') this._id = String(v); if (k === 'class') this.className = v; }
  getAttribute(k) { return Object.hasOwn(this.attrs, k) ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  appendChild(e) { if (e.parent) e.parent.children = e.parent.children.filter(x => x !== e); this.children.push(e); e.parent = this; return e; }
  append(...xs) { xs.forEach(x => { if (typeof x === 'string') { const s = new El('span'); s.textContent = x; this.appendChild(s); } else if (x) this.appendChild(x); }); }
  prepend(...xs) { xs.slice().reverse().forEach(x => { if (x) this.insertBefore(x, this.children[0] || null); }); }
  insertBefore(e, ref) {
    if (e.parent) e.parent.children = e.parent.children.filter(x => x !== e);
    const i = ref ? this.children.indexOf(ref) : -1;
    if (i < 0) this.children.push(e); else this.children.splice(i, 0, e);
    e.parent = this;
    return e;
  }
  replaceChild(next, prev) {
    const i = this.children.indexOf(prev);
    if (i < 0) return this.appendChild(next);
    if (next.parent) next.parent.children = next.parent.children.filter(x => x !== next);
    prev.parent = null;
    this.children[i] = next;
    next.parent = this;
    return prev;
  }
  replaceChildren(...xs) { this.children.forEach(c => { c.parent = null; }); this.children = []; this.append(...xs); }
  remove() { if (this.parent) { this.parent.children = this.parent.children.filter(x => x !== this); this.parent = null; } }
  contains(node) { let cur = node; while (cur) { if (cur === this) return true; cur = cur.parent; } return false; }
  addEventListener(t, fn) { (this.listeners[t] ||= []).push(fn); }
  getBoundingClientRect() { return {left: 0, top: 0, right: 360, bottom: 20, width: 360, height: 20}; }
  focus() {}
  click() {
    if (this.disabled) return;
    let stopped = false;
    const ev = {target: this, currentTarget: this, preventDefault: () => {}, stopPropagation: () => { stopped = true; }};
    let cur = this;
    while (cur && !stopped) {
      ev.currentTarget = cur;
      if (typeof cur.onclick === 'function') cur.onclick(ev);
      for (const fn of (cur.listeners.click || [])) fn(ev);
      cur = cur.parent;
    }
  }
  _matchOne(sel) {
    if (sel.startsWith('.')) return this.classList.contains(sel.slice(1));
    if (sel.startsWith('#')) return this._id === sel.slice(1);
    const m = /^\[data-id="([^"]+)"\]$/.exec(sel);
    if (m) return this.dataset.id === m[1];
    return this.tag === sel.toLowerCase();
  }
  _match(sel) {
    if (sel.startsWith(':scope > ')) return false;
    const parts = sel.trim().split(/\s+/);
    if (!this._matchOne(parts.at(-1))) return false;
    let cur = this.parent;
    for (let i = parts.length - 2; i >= 0; i--) {
      while (cur && !cur._matchOne(parts[i])) cur = cur.parent;
      if (!cur) return false;
      cur = cur.parent;
    }
    return true;
  }
  querySelectorAll(sel) {
    if (sel.startsWith(':scope > ')) {
      const target = sel.slice(9).trim();
      return this.children.filter(c => c._matchOne(target));
    }
    const parts = sel.split(',').map(s => s.trim()), out = [];
    const walk = el => { for (const c of el.children) { if (parts.some(p => c._match(p))) out.push(c); walk(c); } };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  closest(sel) { let cur = this; while (cur) { if (cur._match(sel)) return cur; cur = cur.parent; } return null; }
}

const bodyEl = new El('body');
const docListeners = {};
const fetched = [];
let mailFail = false;
let holdMailResolve = null;
const nowSec = Math.floor(Date.now() / 1000);
const iso = sec => new Date(sec * 1000).toISOString();

const kLocalPreview = '1'.repeat(32);
const kLocalTrailer = '2'.repeat(32);
const kRemoteRecv = '3'.repeat(32);
const kRemoteSent = '4'.repeat(32);
const kRemoteReaderRecv = '5'.repeat(32);

let conversationEvents = [
  {
    id: 'ev-preview', kind: 'mail', role: 'user', text: '', ts: iso(nowSec - 120), truncated: false,
    mail: [{
      direction: 'received', sender: 'SenderAlpha', recipients: ['LocalReader'],
      subject: 'UI review summary', importance: 'normal', coverage: 'preview', truncated: false,
      body: 'Changed files ⏎ - `ui/panel.html', message_id: 101,
    }],
  },
  {
    id: 'ev-trailer', kind: 'mail', role: 'user', text: '', ts: iso(nowSec - 110), truncated: false,
    mail: [{
      direction: 'received', sender: 'SenderAlpha', recipients: ['LocalReader'],
      subject: 'Trailer preview case', importance: 'normal', coverage: 'complete', truncated: false,
      body: 'Body preview: Half cut report ... Call the ORRERY Mail fetch_inbox tool to read the rest.',
      message_id: 102,
    }],
  },
  {
    id: 'ev-complete', kind: 'mail', role: 'user', text: '', ts: iso(nowSec - 100), truncated: false,
    mail: [{
      direction: 'received', sender: 'SenderAlpha', recipients: ['LocalReader'],
      subject: 'Short complete note', importance: 'normal', coverage: 'complete', truncated: false,
      body: 'All checks passed cleanly.',
    }],
  },
  {
    id: 'ev-unavailable', kind: 'mail', role: 'user', text: '', ts: iso(nowSec - 95), truncated: false,
    mail: [{
      direction: 'received', sender: 'SenderAlpha', recipients: ['LocalReader'],
      subject: 'Fetch only note', importance: 'normal', coverage: 'unavailable', truncated: false,
      body: 'Please call the ORRERY Mail fetch_inbox tool to read it.',
    }],
  },
  {
    id: 'ev-cross-recv', kind: 'mail', role: 'user', text: '', ts: iso(nowSec - 90), truncated: false,
    mail: [{
      direction: 'received', sender: 'RemoteSender@host-b', recipients: ['LocalReader'],
      subject: 'Cross-machine report', importance: 'high', coverage: 'preview', truncated: false,
      body: 'Benchmarks ⏎ - cold: 120 ms', message_id: 103,
    }],
  },
  {
    id: 'ev-cross-sent', kind: 'mail', role: 'assistant', text: '', ts: iso(nowSec - 80), truncated: false,
    mail: [{
      direction: 'sent', sender: 'LocalReader', recipients: ['RemoteTarget@host-b'],
      subject: 'Follow-up instructions', importance: 'normal', coverage: 'request', truncated: true,
      body: 'Please run the verification step',
    }],
  },
];

const sandbox = {
  window: null,
  globalThis: null,
  document: {
    hidden: false,
    body: bodyEl,
    createElement: t => new El(t),
    createElementNS: (_, t) => new El(t),
    addEventListener: (t, fn) => { (docListeners[t] ||= []).push(fn); },
    querySelector: s => bodyEl.querySelector(s),
    querySelectorAll: s => bodyEl.querySelectorAll(s),
  },
  innerWidth: 390,
  innerHeight: 844,
  URLSearchParams,
  AbortController,
  TextEncoder,
  Date,
  setTimeout: () => 0,
  clearTimeout: () => {},
  addEventListener: () => {},
  getComputedStyle: () => ({columnGap: '6px', scrollPaddingTop: '0px'}),
  CSS: {escape: s => String(s)},
  fetch: async (url, opts) => {
    fetched.push(url);
    const ok = (obj, status = 200) => ({ok: status >= 200 && status < 300, status, json: async () => obj, text: async () => JSON.stringify(obj)});
    if (holdMailResolve && url.includes('/view/mail?')) {
      return await new Promise((resolve, reject) => {
        const onAbort = () => reject(Object.assign(new Error('Aborted'), {name: 'AbortError'}));
        opts?.signal?.addEventListener('abort', onAbort, {once: true});
        holdMailResolve = resolve;
      });
    }
    if (url.startsWith('/view/conversation?')) {
      return ok({ok: true, agent: 'LocalReader', provider: 'claude', events: conversationEvents, older: null, omitted: false, limited: false, tail_only: false});
    }
    if (url.startsWith('/view/peer-relay/host-b/view/conversation?')) {
      return ok({
        ok: true, agent: 'RemoteReader', provider: 'codex',
        events: [{
          id: 'ev-remote-reader', kind: 'mail', role: 'user', text: '', ts: iso(nowSec - 60), truncated: false,
          mail: [{
            direction: 'received', sender: 'LocalSender@host-a', recipients: ['RemoteReader'],
            subject: 'Remote reader mail', importance: 'normal', coverage: 'preview', truncated: false,
            body: 'Remote preview start', message_id: 105,
          }],
        }],
        older: null, omitted: false, limited: false, tail_only: false,
      });
    }
    if (mailFail) {
      return ok({error: url.startsWith('/view/peer-relay/') ? 'peer_relay_unavailable' : 'mail_unavailable'}, 503);
    }
    if (url.startsWith('/view/mail?')) {
      const q = new URL(url, 'https://x').searchParams;
      if (q.get('a') === 'SenderAlpha' && q.get('b') === 'LocalReader') {
        return ok({
          window: q.get('window'),
          events: [
            {key: kLocalTrailer, source: 'SenderAlpha', target: 'LocalReader', kind: 'to', event_at: nowSec - 112},
            {key: kLocalPreview, source: 'SenderAlpha', target: 'LocalReader', kind: 'to', event_at: nowSec - 122},
          ],
        });
      }
      if (q.get('a') === 'RemoteSender@host-b' && q.get('b') === 'LocalReader') {
        return ok({
          window: q.get('window'),
          events: [{key: kRemoteRecv, source: 'RemoteSender@host-b', target: 'LocalReader', kind: 'to', event_at: nowSec - 92}],
        });
      }
      return ok({window: q.get('window'), events: []});
    }
    const mailIds = {[kLocalPreview]: 101, [kLocalTrailer]: 102, [kRemoteRecv]: 103, [kRemoteReaderRecv]: 105};
    if (url.includes('/view/message?')) {
      const q = new URL(url, 'https://x').searchParams;
      if (q.has('message') && q.get('message') !== String(mailIds[q.get('event')])) {
        return ok({error: 'mail_message_mismatch'}, 404);
      }
    }
    if (url.startsWith('/view/message?')) {
      const q = new URL(url, 'https://x').searchParams;
      const ev = q.get('event');
      if (ev === kLocalPreview) {
        return ok({event: {key: kLocalPreview}, subject: 'UI review summary', body: 'Changed files\n- `ui/panel.html`\n- `ui/panel.css`\nAll layout checks passed.', body_truncated: false});
      }
      if (ev === kLocalTrailer) {
        return ok({event: {key: kLocalTrailer}, subject: 'Trailer preview case', body: 'Half cut report with full second paragraph included.', body_truncated: false});
      }
      if (ev === kRemoteRecv) {
        return ok({event: {key: kRemoteRecv}, subject: 'Cross-machine report', body: 'Benchmarks\n- cold: 120 ms\n- warm: 18 ms\nReady for review.', body_truncated: false});
      }
      return ok({error: 'mail_event_or_cursor_expired'}, 410);
    }
    if (url.startsWith('/view/peer-relay/host-b/view/mail?')) {
      const q = new URL(url, 'https://x').searchParams;
      if (q.get('a') === 'LocalReader@host-a' && q.get('b') === 'RemoteTarget') {
        return ok({
          window: q.get('window'),
          events: [{key: kRemoteSent, source: 'LocalReader@host-a', target: 'RemoteTarget', kind: 'to', event_at: nowSec - 82}],
        });
      }
      if (q.get('a') === 'LocalSender@host-a' && q.get('b') === 'RemoteReader') {
        return ok({
          window: q.get('window'),
          events: [{key: kRemoteReaderRecv, source: 'LocalSender@host-a', target: 'RemoteReader', kind: 'to', event_at: nowSec - 62}],
        });
      }
      return ok({window: q.get('window'), events: []});
    }
    if (url.startsWith('/view/peer-relay/host-b/view/message?')) {
      const q = new URL(url, 'https://x').searchParams;
      const ev = q.get('event');
      if (ev === kRemoteSent) {
        return ok({event: {key: kRemoteSent}, subject: 'Follow-up instructions', body: 'Please run the verification step and report the final counts.', body_truncated: false});
      }
      if (ev === kRemoteReaderRecv) {
        return ok({event: {key: kRemoteReaderRecv}, subject: 'Remote reader mail', body: 'Remote preview start and full body delivered across machines.', body_truncated: false});
      }
      return ok({error: 'mail_event_or_cursor_expired'}, 410);
    }
    return ok({error: 'not_found'}, 404);
  },
  console,
  Object, Array, Map, Set, String, Number, Boolean, Math, JSON, Error, RegExp, Promise, WeakMap,
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
sandbox.window.OrreryMobileProfile = {
  forName: () => null,
  localMachine: () => ({slug: 'host-a', name: 'host-a'}),
  target: n => n.endsWith('@host-b') ? {isRemote: true, name: n, baseName: n.split('@')[0], machineSlug: 'host-b', relayPrefix: '/view/peer-relay/host-b'} : null,
};
sandbox.window.OrreryMobileSteps = {
  mount: () => ({sync: () => new Set(), activity: () => false, needsSync: () => false, closeDetails: () => {}, reset: () => {}}),
};

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync('dashboard/mobile/conversation_steps.js', 'utf8'), sandbox, {filename: 'conversation_steps.js'});
vm.runInContext(fs.readFileSync('dashboard/mobile/conversation.js', 'utf8'), sandbox, {filename: 'conversation.js'});

const flush = async () => { for (let i = 0; i < 25; i++) await Promise.resolve(); };

(async () => {
  const root = sandbox.window.OrreryMobileConversation.mount('LocalReader');
  bodyEl.append(root);
  await flush();

  // Collapsed cards create zero hidden full-body buttons.
  const buttonsBeforeOpen = root.querySelectorAll('.conversation-mail-full').length;

  // 1. Complete Mail: expanding renders body with NO full-body button.
  const completeRow = root.querySelector('[data-id="ev-complete"]');
  completeRow.querySelector('.conversation-mail-toggle').click();
  const completeResult = {
    body: completeRow.querySelector('.conversation-text').textContent,
    hasButton: completeRow.querySelector('.conversation-mail-full') !== null,
    hasActions: completeRow.querySelector('.conversation-mail-actions') !== null,
    note: completeRow.querySelector('.conversation-mail-note').textContent,
  };

  // 2. A card without a Mail id (an older notification): no full-Mail button,
  // because nothing identifies which Mail it was.
  const unavailableRow = root.querySelector('[data-id="ev-unavailable"]');
  unavailableRow.querySelector('.conversation-mail-toggle').click();
  const unavailableResult = {
    body: unavailableRow.querySelector('.conversation-text').textContent,
    hasButton: unavailableRow.querySelector('.conversation-mail-full') !== null,
    hasActions: unavailableRow.querySelector('.conversation-mail-actions') !== null,
    note: unavailableRow.querySelector('.conversation-mail-note').textContent,
  };

  // 2. Preview Mail: background abort restores button -> fail -> retry -> succeed -> cached across collapse/reopen.
  const previewRow = root.querySelector('[data-id="ev-preview"]');
  const previewClosedNote = previewRow.querySelector('.conversation-mail-note').textContent;
  previewRow.querySelector('.conversation-mail-toggle').click();
  const btn = previewRow.querySelector('.conversation-mail-full');
  const previewButtonMeta = {
    text: btn.textContent,
    title: btn.title,
    ariaLabel: btn.getAttribute('aria-label'),
    hasSvg: btn.querySelector('svg') !== null,
    openNoteBefore: previewRow.querySelector('.conversation-mail-note').textContent,
  };
  holdMailResolve = () => {};
  btn.click();
  sandbox.document.hidden = true;
  for (const fn of (docListeners.visibilitychange || [])) fn();
  await flush();
  sandbox.document.hidden = false;
  holdMailResolve = null;
  const previewAfterBgAbort = {
    disabled: btn.disabled,
    ariaBusy: btn.getAttribute('aria-busy'),
    title: btn.title,
    ariaLabel: btn.getAttribute('aria-label'),
  };
  mailFail = true;
  btn.click();
  await flush();
  const previewErrorState = {
    bodyStillPreview: previewRow.querySelector('.conversation-text').textContent,
    statusText: previewRow.querySelector('.conversation-mail-full-status').textContent,
    statusVisible: !previewRow.querySelector('.conversation-mail-full-status').hidden,
    retryEnabled: !btn.disabled,
    retryTitle: btn.title,
  };
  mailFail = false;
  const fetchesBeforeSuccess = fetched.length;
  btn.click();
  await flush();
  const fetchesAfterSuccess = fetched.length;
  const previewSuccessState = {
    body: previewRow.querySelector('.conversation-text').textContent,
    buttonRemoved: previewRow.querySelector('.conversation-mail-full') === null,
    note: previewRow.querySelector('.conversation-mail-note').textContent,
    fetchesUsed: fetched.slice(fetchesBeforeSuccess, fetchesAfterSuccess),
  };
  // Collapse and reopen reuses cached full body with 0 extra fetches.
  previewRow.querySelector('.conversation-mail-toggle').click();
  const previewReclosedNote = previewRow.querySelector('.conversation-mail-note').textContent;
  previewRow.querySelector('.conversation-mail-toggle').click();
  const previewReopened = {
    body: previewRow.querySelector('.conversation-text').textContent,
    buttonStillAbsent: previewRow.querySelector('.conversation-mail-full') === null,
    extraFetches: fetched.length - fetchesAfterSuccess,
    reclosedNote: previewReclosedNote,
  };

  // 3. Misclassified trailer preview (coverage='complete' in payload, trailer in body) -> detected as preview and loads full body.
  const trailerRow = root.querySelector('[data-id="ev-trailer"]');
  const trailerClosedNote = trailerRow.querySelector('.conversation-mail-note').textContent;
  trailerRow.querySelector('.conversation-mail-toggle').click();
  const trailerPreviewBody = trailerRow.querySelector('.conversation-text').textContent;
  trailerRow.querySelector('.conversation-mail-full').click();
  await flush();
  const trailerResult = {
    closedNote: trailerClosedNote,
    previewBody: trailerPreviewBody,
    fullBody: trailerRow.querySelector('.conversation-text').textContent,
  };

  // 4. Cross-machine received Mail (RemoteSender@host-b -> LocalReader)
  const crossRecvRow = root.querySelector('[data-id="ev-cross-recv"]');
  crossRecvRow.querySelector('.conversation-mail-toggle').click();
  const fBeforeCrossRecv = fetched.length;
  crossRecvRow.querySelector('.conversation-mail-full').click();
  await flush();
  const crossRecvResult = {
    body: crossRecvRow.querySelector('.conversation-text').textContent,
    urls: fetched.slice(fBeforeCrossRecv),
  };

  // 5. Cross-machine sent Mail (LocalReader -> RemoteTarget@host-b, routed via peer-relay/host-b)
  const crossSentRow = root.querySelector('[data-id="ev-cross-sent"]');
  crossSentRow.querySelector('.conversation-mail-toggle').click();
  const crossSentResult = {
    hasButton: crossSentRow.querySelector('.conversation-mail-full') !== null,
  };

  // 6. Remote Reader (RemoteReader@host-b) receiving Mail from LocalSender@host-a
  const remoteRoot = sandbox.window.OrreryMobileConversation.mount('RemoteReader@host-b');
  bodyEl.append(remoteRoot);
  await flush();
  const remoteRow = remoteRoot.querySelector('[data-id="ev-remote-reader"]');
  remoteRow.querySelector('.conversation-mail-toggle').click();
  const fBeforeRemoteReader = fetched.length;
  remoteRow.querySelector('.conversation-mail-full').click();
  await flush();
  const remoteReaderResult = {
    body: remoteRow.querySelector('.conversation-text').textContent,
    urls: fetched.slice(fBeforeRemoteReader),
  };

  console.log(JSON.stringify({
    buttonsBeforeOpen,
    completeResult,
    unavailableResult,
    previewClosedNote,
    previewButtonMeta,
    previewAfterBgAbort,
    previewErrorState,
    previewSuccessState,
    previewReopened,
    trailerResult,
    crossRecvResult,
    crossSentResult,
    remoteReaderResult,
  }));
})();
"""
    )

    assert got["buttonsBeforeOpen"] == 0
    assert got["completeResult"] == {
        "body": "All checks passed cleanly.",
        "hasButton": False,
        "hasActions": False,
        "note": "Recorded body · tap to hide",
    }
    assert got["unavailableResult"] == {
        "body": "",
        "hasButton": False,
        "hasActions": False,
        "note": "Body not in the record · tap to hide",
    }
    assert got["previewClosedNote"] == "Recorded preview only"
    assert got["previewButtonMeta"] == {
        "text": "",
        "title": "Show full Mail",
        "ariaLabel": "Show full Mail",
        "hasSvg": True,
        "openNoteBefore": "Recorded preview · tap to hide",
    }
    assert got["previewAfterBgAbort"] == {
        "disabled": False,
        "ariaBusy": None,
        "title": "Show full Mail",
        "ariaLabel": "Show full Mail",
    }
    assert got["previewErrorState"] == {
        "bodyStillPreview": "Changed files ⏎ - `ui/panel.html",
        "statusText": "Full Mail unavailable.",
        "statusVisible": True,
        "retryEnabled": True,
        "retryTitle": "Retry loading full Mail",
    }
    assert "All layout checks passed." in got["previewSuccessState"]["body"]
    assert got["previewSuccessState"]["buttonRemoved"] is True
    assert got["previewSuccessState"]["note"] == "Full Mail · tap to hide"
    assert got["previewSuccessState"]["fetchesUsed"] == [
        "/view/mail?window=day&a=SenderAlpha&b=LocalReader&direction=forward",
        f"/view/message?window=day&event={'1' * 32}&message=101",
    ]
    assert got["previewReopened"]["extraFetches"] == 0
    assert got["previewReopened"]["buttonStillAbsent"] is True
    assert got["previewReopened"]["reclosedNote"] == "Tap to show the full Mail"
    assert "All layout checks passed." in got["previewReopened"]["body"]

    assert got["trailerResult"] == {
        "closedNote": "Recorded preview only",
        "previewBody": "Half cut report",
        "fullBody": "Half cut report with full second paragraph included.",
    }

    assert "warm: 18 ms" in got["crossRecvResult"]["body"]
    assert got["crossRecvResult"]["urls"] == [
        "/view/mail?window=day&a=RemoteSender%40host-b&b=LocalReader&direction=forward",
        f"/view/message?window=day&event={'3' * 32}&message=103",
    ]

    # A send request records no Mail id, so it offers no full-Mail button.
    assert got["crossSentResult"] == {"hasButton": False}

    assert "full body delivered across machines." in got["remoteReaderResult"]["body"]
    assert got["remoteReaderResult"]["urls"] == [
        "/view/peer-relay/host-b/view/mail?window=day&a=LocalSender%40host-a&b=RemoteReader&direction=forward",
        f"/view/peer-relay/host-b/view/message?window=day&event={'5' * 32}&message=105",
    ]


def test_mobile_relay_pair_lookup_warms_unpolled_window_for_full_mail() -> None:
    scope = "a" * 32
    event_key = hashlib.sha256(b"fixture:1:2").hexdigest()[:32]
    event = {
        "key": event_key,
        "source": "RemoteSender@host-b",
        "target": "LocalReader",
        "kind": "to",
        "event_at": 1700000100,
        "count": 1,
    }

    class _Upstream:
        def __call__(self, key: str):
            if key == "agents":
                return {"agents": [{"name": "LocalReader", "running": True, "act_state": "work", "state": "run", "last_active": 1700000150}]}
            if key == "graph":
                return {"nodes": [], "edges": [], "spawn": []}
            if key.startswith("mail:"):
                return {"status": "available", "window": key[5:], "scope": scope, "events": [], "edges": [], "next_cursor": None}
            raise AssertionError(f"unexpected upstream key {key}")

        def mail_page(self, window, cursor=None, *, pair=None, direction="both", include_shadow=False):
            return {
                "status": "available",
                "scope": scope,
                "window": window,
                "events": [event],
                "next_cursor": None,
                "pair": list(pair) if pair else None,
                "direction": direction,
            }

        def message(self, window, key, mode, shadow=None):
            assert key == event_key and shadow == "RemoteSender@host-b"
            base = {"scope": scope, "event": event, "fingerprint": "b" * 32, "revision": "c" * 32}
            if mode == "revision":
                return base
            return {
                **base,
                "subject": "Cross-machine report",
                "body": "Full cross-machine body retrieved via unwarmed relay.",
                "subject_truncated": False,
                "body_truncated": False,
            }

    upstream = _Upstream()
    store = projection.SnapshotStore(upstream, refresh_seconds=10, clock=lambda: 1700000200.0)
    mail_store = projection.MobileMailStore(upstream, clock=lambda: 1700000200.0)
    cfg = relay.Config("owner@example.test", "https://viewer.example.ts.net:9443")

    with _serving(relay.make_server(cfg, store=store, mail_store=mail_store, test_port=0)) as port:
        # Never polled /view/snapshot yet: pair lookup warms the window automatically.
        status, raw = _mobile_req(port, "/view/mail?window=day&a=RemoteSender%40host-b&b=LocalReader&direction=forward")
        assert status == 200
        listed = json.loads(raw)
        assert [ev["key"] for ev in listed["events"]] == [event_key]

        status, raw = _mobile_req(port, f"/view/message?window=day&event={event_key}")
        assert status == 200
        msg = json.loads(raw)
        assert msg["body"] == "Full cross-machine body retrieved via unwarmed relay."


def test_full_mail_lookup_uses_only_the_card_mail_id() -> None:
    """#949: the notification's Mail id, not a nearby similar body, picks the Mail."""
    got = _node(
        r"""
const fs = require('node:fs');
const vm = require('node:vm');

let page = {events: [], next_cursor: null};
const messages = {};
const requests = [];
const served = [];
const nowSec = Math.floor(Date.now() / 1000);
const iso = sec => new Date(sec * 1000).toISOString();
const kWrong = 'a'.repeat(32), kReal = 'b'.repeat(32), kGone = 'c'.repeat(32);

const window = {
  addEventListener: () => {},
  OrreryMobileProfile: {
    forName: () => null,
    localMachine: () => ({slug: 'host-a', name: 'host-a'}),
    target: () => null,
  },
};
const sandbox = {
  window, globalThis: null,
  document: {hidden: false, addEventListener: () => {}},
  URLSearchParams, AbortController, Date, Math, JSON, Error, RegExp, Promise,
  Object, Array, Map, Set, String, Number, Boolean, WeakMap,
  setTimeout: () => 0, clearTimeout: () => {},
  fetch: async url => {
    requests.push(url);
    // The remote route is the same relay API behind the peer-relay prefix.
    const path = url.replace(/^\/view\/peer-relay\/host-b/, '');
    const query = new URL(path, 'https://x').searchParams;
    const reply = (status, data) => ({ok: status === 200, status, json: async () => data});
    if (path.startsWith('/view/mail?')) {
      return reply(200, {window: query.get('window'), events: page.events, next_cursor: page.next_cursor});
    }
    if (path.startsWith('/view/message?')) {
      const message = messages[query.get('event')];
      if (!message) return reply(410, {error: 'mail_event_or_cursor_expired'});
      // The relay compares the claimed id with the event's own Mail.
      if (query.has('message') && query.get('message') !== String(message.id)) {
        return reply(404, {error: 'mail_message_mismatch'});
      }
      served.push(query.get('event'));
      return reply(200, {event: {key: query.get('event')}, subject: message.subject || 'Status',
        body: message.body, body_truncated: false});
    }
    return reply(404, {error: 'not_found'});
  },
};
sandbox.globalThis = sandbox;
sandbox.window.fetch = sandbox.fetch;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync('dashboard/mobile/conversation_steps.js', 'utf8'), sandbox, {filename: 'conversation_steps.js'});
let source = fs.readFileSync('dashboard/mobile/conversation.js', 'utf8');
source = source.replace(
  'window.OrreryMobileConversation={',
  'window.__fullMailTest={fetchFullMail,setRoute:r=>{baseName=r.base;name=r.base;relayPrefix=r.prefix||"";machineSlug=r.slug||"";}};window.OrreryMobileConversation={'
);
vm.runInContext(source, sandbox, {filename: 'conversation.js'});
const api = sandbox.window.__fullMailTest;
api.setRoute({base: 'LocalReader'});

const card = fields => {
  const value = {direction: 'received', sender: 'Sender', recipients: ['LocalReader'], subject: 'Status',
    importance: 'normal', coverage: 'preview', body: 'Shared preview', truncated: false, message_id: 41, ...fields};
  if (value.message_id === 'omit') delete value.message_id;
  return value;
};
const attempt = async (fields, ts = iso(nowSec)) => {
  requests.length = 0;
  served.length = 0;
  try {
    const value = await api.fetchFullMail(card(fields), ts, new AbortController().signal);
    return {ok: true, body: value.body, served: served.slice(), requests: requests.slice()};
  } catch (error) {
    return {ok: false, error: error.message, requests: requests.length};
  }
};

(async () => {
  // (1) The issue: the card's Mail (#41) is not in the listing. The only event
  // in range has the same pair, subject and preview prefix, but is Mail #42.
  page = {events: [{key: kWrong, event_at: nowSec}], next_cursor: null};
  messages[kWrong] = {id: 42, body: 'Shared preview WRONG'};
  const missingOriginal = await attempt({});

  // (2) Both are listed and both start with the preview: the id decides.
  page = {events: [{key: kWrong, event_at: nowSec}, {key: kReal, event_at: nowSec - 5}], next_cursor: null};
  messages[kReal] = {id: 41, body: 'Shared preview INTENDED'};
  const samePrefix = await attempt({});

  // (3) An identical resend is a separate Mail; the card's own one is read.
  messages[kWrong] = {id: 42, body: 'Identical resend body.'};
  messages[kReal] = {id: 41, body: 'Identical resend body.'};
  const identicalResend = await attempt({body: 'Identical resend body.'});

  // (4) A fetch-only notification has no preview, but its id still finds the Mail.
  const emptyPreview = await attempt({coverage: 'unavailable', body: ''});

  // (5) Without an id (older cards, send requests) nothing is asked at all.
  messages[kReal] = {id: 41, body: 'Shared preview INTENDED'};
  const missingId = await attempt({message_id: 'omit'});

  // (6) Ids that are not exact positive safe integers are refused locally.
  const invalidIds = [];
  for (const bad of ['41', 0, -41, 41.5, 2 ** 53, true, null]) invalidIds.push(await attempt({message_id: bad}));

  // (7) Remote route: the id travels through the peer-relay prefix.
  api.setRoute({base: 'RemoteReader', prefix: '/view/peer-relay/host-b', slug: 'host-b'});
  const remote = await attempt({sender: 'LocalSender@host-a', recipients: ['RemoteReader']});
  api.setRoute({base: 'LocalReader'});

  // (8) The id matches but the subject does not (an id from a replaced Mail store).
  messages[kReal] = {id: 41, subject: 'Another topic', body: 'Shared preview INTENDED'};
  const subjectDiffers = await attempt({});
  messages[kReal] = {id: 41, body: 'Shared preview INTENDED'};

  // (9) A read failure is not skipped over to a later candidate.
  page = {events: [{key: kGone, event_at: nowSec}, {key: kReal, event_at: nowSec - 5}], next_cursor: null};
  const readFailure = await attempt({});

  console.log(JSON.stringify({missingOriginal, samePrefix, identicalResend, emptyPreview, missingId,
    invalidIds, remote, subjectDiffers, readFailure}));
})();
"""
    )

    unavailable = {"ok": False, "error": "Full Mail unavailable."}
    assert got["missingOriginal"] == {**unavailable, "requests": 2}
    assert got["samePrefix"]["ok"] is True
    assert got["samePrefix"]["body"] == "Shared preview INTENDED"
    assert got["identicalResend"]["ok"] is True
    assert got["identicalResend"]["served"] == ["b" * 32]
    assert got["identicalResend"]["requests"] == [
        "/view/mail?window=day&a=Sender&b=LocalReader&direction=forward",
        f"/view/message?window=day&event={'a' * 32}&message=41",
        f"/view/message?window=day&event={'b' * 32}&message=41",
    ]
    assert got["emptyPreview"]["ok"] is True
    assert got["emptyPreview"]["served"] == ["b" * 32]
    assert got["missingId"] == {**unavailable, "requests": 0}
    assert got["invalidIds"] == [{**unavailable, "requests": 0}] * 7
    assert got["remote"]["ok"] is True
    assert got["remote"]["requests"] == [
        "/view/peer-relay/host-b/view/mail?window=day&a=LocalSender%40host-a&b=RemoteReader&direction=forward",
        f"/view/peer-relay/host-b/view/message?window=day&event={'a' * 32}&message=41",
        f"/view/peer-relay/host-b/view/message?window=day&event={'b' * 32}&message=41",
    ]
    assert got["subjectDiffers"]["ok"] is False
    assert got["readFailure"] == {**unavailable, "requests": 2}


def test_mobile_relay_answers_only_for_the_notification_mail_id() -> None:
    """The relay checks a claimed Mail id against the real store's event, without returning ids."""
    import sqlite3
    import time

    from dashboard import graph_data

    now = int(time.time())
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.executescript(
        """
        CREATE TABLE agents(id INTEGER PRIMARY KEY,project_id INTEGER,name TEXT);
        CREATE TABLE messages(id INTEGER PRIMARY KEY,project_id INTEGER,sender_id INTEGER,created_ts,
                              subject TEXT,body_md TEXT,importance TEXT);
        CREATE TABLE message_recipients(message_id INTEGER,agent_id INTEGER,kind TEXT,
                                        PRIMARY KEY(message_id,agent_id));
        INSERT INTO agents VALUES(1,1,'SenderAlpha'),(2,1,'LocalReader');
        """
    )
    con.executemany(
        "INSERT INTO messages VALUES(?,1,1,?,'Status',?,'normal')",
        [(41, (now - 5) * 1_000_000, "Shared preview INTENDED"), (42, (now - 1) * 1_000_000, "Shared preview WRONG")],
    )
    con.executemany("INSERT INTO message_recipients VALUES(?,2,'to')", [(41,), (42,)])
    con.commit()
    lock = threading.Lock()

    class _Upstream:
        def __call__(self, key: str):
            if key == "agents":
                return {"agents": [{"name": n, "running": True, "act_state": "work", "state": "run", "last_active": now}
                                   for n in ("SenderAlpha", "LocalReader")]}
            if key == "graph":
                return {"nodes": [], "edges": [], "spawn": []}
            if key.startswith("mail:"):
                with lock:
                    return graph_data.mobile_mail_metadata(con, 1, key[5:])
            raise AssertionError(f"unexpected upstream key {key}")

        def mail_page(self, window, cursor=None, *, pair=None, direction="both", include_shadow=False):
            with lock:
                return graph_data.mobile_mail_page(con, 1, window, cursor, pair=pair, direction=direction,
                                                   include_shadow=include_shadow)

        def message(self, window, key, mode, shadow=None):
            with lock:
                return graph_data.mobile_mail_detail(con, 1, window, key, mode=mode, shadow=shadow)

    upstream = _Upstream()
    store = projection.SnapshotStore(upstream, refresh_seconds=10)
    mail_store = projection.MobileMailStore(upstream)
    cfg = relay.Config("owner@example.test", "https://viewer.example.ts.net:9443")
    try:
        with _serving(relay.make_server(cfg, store=store, mail_store=mail_store, test_port=0)) as port:
            status, raw = _mobile_req(port, "/view/mail?window=day&a=SenderAlpha&b=LocalReader&direction=forward")
            assert status == 200
            listed = json.loads(raw)
            wrong, intended = [ev["key"] for ev in listed["events"]]
            # A time or a hash may contain the digits 41, so look for the id on its own.
            assert not re.search(r"(?<![0-9a-f.])41(?![0-9a-f])", raw.decode()) and "message_id" not in raw.decode()

            # Mail #41 asked for at #42's event: no body, and the reader cache stays usable.
            status, raw = _mobile_req(port, f"/view/message?window=day&event={wrong}&message=41")
            assert (status, json.loads(raw)) == (404, {"error": "mail_message_mismatch"})
            assert mail_store.progress()["status"] != "unavailable"

            status, raw = _mobile_req(port, f"/view/message?window=day&event={intended}&message=41")
            assert status == 200
            assert json.loads(raw)["body"] == "Shared preview INTENDED"
            assert "message_id" not in json.loads(raw)

            for bad in ("0", "041", "-41", "abc", "1" * 19, "41&message=41", "41&mode=subject"):
                status, _ = _mobile_req(port, f"/view/message?window=day&event={intended}&message={bad}")
                assert status == 400, bad
    finally:
        mail_store.close()
        con.close()
