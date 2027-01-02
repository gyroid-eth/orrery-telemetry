"""Tests for Mobile Usage Pace Caret Option 1a in dashboard/mobile/usage.js and mobile.css."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
USAGE_JS = ROOT / "dashboard" / "mobile" / "usage.js"
MOBILE_CSS = ROOT / "dashboard" / "mobile" / "mobile.css"


def _run_usage_node(payload_js: str, check_js: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    usage_src = USAGE_JS.read_text(encoding="utf-8")
    harness = f"""
const vm = require('node:vm');
class StyleMap {{
  constructor() {{ this.map = {{}}; }}
  setProperty(k, v) {{ this.map[k] = String(v); }}
  getPropertyValue(k) {{ return this.map[k] || ''; }}
  get width() {{ return this.map.width || ''; }}
  set width(v) {{ this.map.width = String(v); }}
  get left() {{ return this.map.left || ''; }}
  set left(v) {{ this.map.left = String(v); }}
}}
class ClassList {{
  constructor(el) {{ this.el = el; }}
  add(...xs) {{
    const set = new Set(String(this.el.className || '').split(/\\s+/).filter(Boolean));
    for (const x of xs) set.add(x);
    this.el.className = [...set].join(' ');
  }}
  contains(x) {{
    return String(this.el.className || '').split(/\\s+/).filter(Boolean).includes(x);
  }}
  toggle(x, on = !this.contains(x)) {{
    const rest = String(this.el.className || '').split(/\\s+/).filter(c => c && c !== x);
    this.el.className = (on ? [...rest, x] : rest).join(' ');
    return on;
  }}
}}
class El {{
  constructor(tag, ns = null) {{
    this.tagName = tag.toLowerCase();
    this.ns = ns;
    this.attrs = {{}};
    this.children = [];
    this.dataset = {{}};
    this.style = new StyleMap();
    this.classList = new ClassList(this);
    this._text = '';
    this.hidden = false;
  }}
  get className() {{ return this.attrs.class || ''; }}
  set className(v) {{ this.attrs.class = String(v); }}
  get title() {{ return this.attrs.title || ''; }}
  set title(v) {{ this.attrs.title = String(v); }}
  get textContent() {{
    if (this.children.length) return this.children.map(c => c.textContent).join('');
    return this._text;
  }}
  set textContent(v) {{ this._text = String(v); this.children = []; }}
  setAttribute(k, v) {{ this.attrs[k] = String(v); }}
  getAttribute(k) {{ return Object.hasOwn(this.attrs, k) ? this.attrs[k] : null; }}
  appendChild(c) {{
    const node = typeof c === 'string' ? new TextNode(c) : c;
    this.children.push(node);
    return node;
  }}
  append(...nodes) {{ for (const n of nodes) this.appendChild(n); }}
  replaceChildren(...nodes) {{ this.children = []; this.append(...nodes); }}
  addEventListener() {{}}
  querySelectorAll(sel) {{
    const out = [];
    const match = el => {{
      if (sel.startsWith('.')) return el.classList && el.classList.contains(sel.slice(1));
      return el.tagName === sel.toLowerCase();
    }};
    (function walk(el) {{
      for (const c of el.children || []) {{
        if (match(c)) out.push(c);
        walk(c);
      }}
    }})(this);
    return out;
  }}
  querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }}
}}
class TextNode {{
  constructor(t) {{ this.textContent = String(t); this.children = []; }}
}}
const byId = new Map();
for (const id of ['usage-strip', 'usage-readings', 'usage-read-time', 'usage-sheet', 'usage-details', 'usage-close']) {{
  const el = new El('div');
  el.attrs.id = id;
  byId.set(id, el);
}}
const payload = {payload_js};
const sandbox = {{
  addEventListener() {{}},
  document: {{
    documentElement: {{ hasAttribute: () => false }},
    hidden: false,
    querySelector: () => null, querySelectorAll: () => [],
    getElementById: id => byId.get(id) || null,
    createElement: tag => new El(tag),
    createElementNS: (ns, tag) => new El(tag, ns),
    addEventListener() {{}},
  }},
  fetch: async () => ({{ ok: true, json: async () => payload }}),
  AbortController: class {{ constructor() {{ this.signal = {{}}; }} abort() {{}} }},
  Intl,
  Date: class extends Date {{ static now() {{ return 1000000; }} }},
  Math,
  Number,
  String,
  Array,
  Object,
  RegExp,
  Error,
  performance: {{ now: () => 1000 }},
  setTimeout: () => 1,
  clearTimeout: () => {{}},
  setInterval: () => 1,
}};
sandbox.window = sandbox;
vm.runInNewContext({json.dumps(usage_src)}, sandbox);
setImmediate(() => {{
  try {{
    const api = sandbox.OrreryMobileUsage;
    const details = byId.get('usage-details');
    const result = (() => {{ {check_js} }})();
    process.stdout.write(JSON.stringify(result));
  }} catch (err) {{
    console.error(err);
    process.exit(1);
  }}
}});
"""
    proc = subprocess.run([node, "-"], input=harness, text=True, capture_output=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_mobile_usage_js_passes_node_syntax_check() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    subprocess.run([node, "--check", str(USAGE_JS)], check=True, capture_output=True, text=True, timeout=15)


def test_pace_span_lookup_and_three_tier_thresholds() -> None:
    got = _run_usage_node(
        "{ server_time: 1000000, fresh_seconds: 300, providers: [] }",
        """
        const spans = {
          explicit: api.windowSpanSeconds({ window_seconds: 7200 }, 'claude'),
          label5h: api.windowSpanSeconds({ label: '5h' }, 'claude'),
          label7d: api.windowSpanSeconds({ label: '7d' }, 'claude'),
          weekly: api.windowSpanSeconds({ label: 'Weekly' }, 'opencode-go'),
          fable: api.windowSpanSeconds({ label: 'Fable' }, 'claude'),
          monthly: api.windowSpanSeconds({ label: 'Monthly' }, 'opencode-go'),
          opencodeFallback: api.windowSpanSeconds({}, 'opencode-go'),
          unknown: api.windowSpanSeconds({ label: 'Limit' }, 'codex'),
        };
        const tiers = {
          onTrack: api.paceTier(55, 50),
          justAboveWarn: api.paceTier(45.1, 50),
          exactWarnBoundary: api.paceTier(45, 50),
          midWarn: api.paceTier(40, 50),
          justAboveLow: api.paceTier(35.1, 50),
          exactLowBoundary: api.paceTier(35, 50),
          deepLow: api.paceTier(10, 50),
        };
        const paceClamped = {
          over100: api.windowPacePct({ window_seconds: 18000, remaining_percent: 80, resets_at: 1030000, state: 'available' }, 1000000, 'claude'),
          expired: api.windowPacePct({ window_seconds: 18000, remaining_percent: 80, resets_at: 1000000, state: 'stale' }, 1000000, 'claude'),
          missingReset: api.windowPacePct({ window_seconds: 18000, remaining_percent: 80, state: 'available' }, 1000000, 'claude'),
          halfway: api.windowPacePct({ window_seconds: 18000, remaining_percent: 50, resets_at: 1009000, state: 'available' }, 1000000, 'claude'),
        };
        return { spans, tiers, paceClamped };
        """,
    )
    assert got["spans"] == {
        "explicit": 7200,
        "label5h": 18000,
        "label7d": 604800,
        "weekly": 604800,
        "fable": 604800,
        "monthly": 2592000,
        "opencodeFallback": 2592000,
        "unknown": None,
    }
    assert got["tiers"] == {
        "onTrack": "good",
        "justAboveWarn": "good",
        "exactWarnBoundary": "warn",
        "midWarn": "warn",
        "justAboveLow": "warn",
        "exactLowBoundary": "low",
        "deepLow": "low",
    }
    assert got["paceClamped"] == {
        "over100": 100,
        "expired": None,
        "missingReset": None,
        "halfway": 50,
    }


@pytest.mark.parametrize("left, gap", [(50, 0), (48, 0), (47, 3), (42, 8), (30, 20)])
def test_topbar_pace_tail(left, gap):
    now = 1_700_000_000
    payload = {"server_time": now, "fresh_seconds": 300, "providers": [{
        "provider": "claude", "status": "available", "windows": [{
            "window_seconds": 18000, "remaining_percent": left, "observed_at": now,
            "resets_at": now + 9000, "status": "available",
        }],
    }]}
    arc, dot, title, label = _run_usage_node(json.dumps(payload), """
        const item = byId.get('usage-readings').children[0];
        return [item.querySelector('.usage-pace-tail')?.attrs,
                item.querySelector('.usage-pace-dot')?.attrs, item.title,
                byId.get('usage-strip').attrs['aria-label']];
    """)
    if gap:
        assert arc["stroke-dasharray"] == f"{gap} 100"
        assert dot["transform"] == "rotate(180 14 14)"
        assert f"-{gap}% vs pace" in title and title in label
    else:
        assert arc is dot is None
        assert "vs pace" not in label


def test_topbar_keeps_pace_color_and_skips_old_or_balance_only_readings():
    now = 1_700_000_000
    window = dict(window_seconds=18000, remaining_percent=56, observed_at=now,
                  resets_at=now + 15480, status="available")
    payload = dict(server_time=now, fresh_seconds=300, providers=[
        dict(provider="codex", status="available", windows=[window]),
        dict(provider="claude", status="available", windows=[dict(window, observed_at=now - 301)]),
        dict(provider="antigravity", status="available", windows=[dict(window, resets_at=now)]),
        dict(provider="dsh", status="available", windows=[], balance_usd="12.40", observed_at=now),
    ])
    got = _run_usage_node(json.dumps(payload), """
        return byId.get('usage-readings').children.map(item => [
          item.dataset.provider, item.dataset.usageTier,
          !!item.querySelector('.usage-pace-tail'), !!item.querySelector('.usage-pace-dot')
        ]);
    """)
    assert got == [["codex", "low", True, True], ["claude", "low", False, False],
                   ["antigravity", "good", False, False], ["dsh", None, False, False]]


def test_bar_markers_and_percent_coloring_only_when_over_pace() -> None:
    now = 1_700_000_000
    payload = {
        "server_time": now,
        "fresh_seconds": 300,
        "providers": [
            {
                "provider": "claude",
                "status": "available",
                "windows": [
                    # pace = 50% (9000/18000), remaining = 70% -> delta = +20 -> good
                    {
                        "window_seconds": 18000,
                        "remaining_percent": 70,
                        "observed_at": now - 10,
                        "resets_at": now + 9000,
                        "status": "available",
                    },
                    # pace = 50% (302400/604800), remaining = 42% -> delta = -8 -> warn (binding)
                    {
                        "window_seconds": 604800,
                        "remaining_percent": 42,
                        "observed_at": now - 10,
                        "resets_at": now + 302400,
                        "status": "available",
                    },
                ],
            },
            {
                "provider": "codex",
                "status": "available",
                "windows": [
                    # pace = 75% (453600/604800), remaining = 40% -> delta = -35 -> low (<= -15)
                    {
                        "window_seconds": 604800,
                        "remaining_percent": 40,
                        "observed_at": now - 10,
                        "resets_at": now + 453600,
                        "status": "available",
                    },
                ],
            },
            {
                "provider": "antigravity",
                "status": "available",
                "windows": [
                    # Unknown reset time -> omit carets, keep fallback tier (good for 65%)
                    {
                        "window_seconds": 18000,
                        "remaining_percent": 65,
                        "observed_at": now - 10,
                        "resets_at": None,
                        "status": "available",
                    },
                ],
            },
        ],
    }
    got = _run_usage_node(
        json.dumps(payload),
        """
        const sections = details.querySelectorAll('.usage-provider');
        const out = sections.map(sec => {
          if (sec.querySelector('.usage-dial')) throw Error('duplicate gauge');
          const wins = sec.querySelectorAll('.usage-window').map(w => {
            const mark = w.querySelector('.usage-pace-mark');
            const fill = w.querySelector('.usage-bar-fill');
            return {
              tier: w.dataset.usageTier || null,
              paceKnown: w.dataset.paceKnown || null,
              binding: w.classList.contains('is-binding'),
              title: w.title || '',
              text: w.textContent,
              fillWidth: fill ? fill.style.map.width || null : null,
              markLeft: mark ? mark.style.map.left || null : null,
            };
          });
          return {
            windows: wins,
          };
        });
        return out;
        """,
    )
    claude, codex, antigravity = got

    # Claude: 5h good (70% vs 50% pace), 7d warn (42% vs 50% pace, binding)
    assert len(claude["windows"]) == 2
    assert claude["windows"][0]["tier"] == "good"
    assert claude["windows"][0]["paceKnown"] == "1"
    assert claude["windows"][0]["markLeft"] == "50%"
    assert claude["windows"][1]["tier"] == "warn"
    assert claude["windows"][1]["binding"] is True
    assert claude["windows"][1]["markLeft"] == "50%"

    # Codex: low (40% vs 75% pace -> delta = -35 <= -15)
    assert codex["windows"][0]["tier"] == "low"
    assert codex["windows"][0]["markLeft"] == "75%"

    # Antigravity: unknown reset time -> carets omitted, fallback tier kept, no paceKnown
    assert antigravity["windows"][0]["paceKnown"] is None
    assert antigravity["windows"][0]["markLeft"] is None

    # No hover delta text anywhere in title or rendered text
    for prov in got:
        for w in prov["windows"]:
            assert w["title"] == ""
            assert "pace" not in w["text"].lower()
            assert re.search(r"[+-]\d+%", w["text"]) is None


def test_mobile_css_shared_usage_palette() -> None:
    css = MOBILE_CSS.read_text(encoding="utf-8")
    assert ".usage-bar-meter" in css
    assert "overflow:visible" in css
    assert ".usage-dial-svg" not in css
    for tier in ('good', 'warn', 'low'):
        assert f':is(.provider-reading,.usage-window)[data-usage-tier={tier}]' in css
    assert "--theme-ink-rgb" in css
