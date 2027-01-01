"""The header pill must not show a partial reading as a complete one.

A fallback answer carries fewer windows and is as old as the source it came
from. The popover says so; the closed header is what most people look at, so
it has to say so too — this is the regression that shipped once already.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "dashboard" / "index.html"

HARNESS = r"""
const elements={'usage-pill-list':{innerHTML:''},'usage-pill':{hidden:true,title:''}};
elements['usage-provider-rows']={innerHTML:'',querySelectorAll:()=>[]};
const document={getElementById:id=>elements[id]||null};
const esc=s=>String(s);
const assetURL=name=>`assets/${name}.svg`;
const usageHidden=new Set();
console.log(JSON.stringify(run()));
"""


def _render(providers: list[dict]) -> dict:
    html = INDEX.read_text(encoding="utf-8")

    def block(pattern: str) -> str:
        match = re.search(pattern, html, re.DOTALL)
        assert match, f"missing block: {pattern}"
        return match.group(0)

    parts = [
        block(r"const USAGE_WARN=.*?\n"),
        block(r"const USAGE_LOGO=.*?\n"),
        block(r"const USAGE_NAME=.*?\n"),
        block(r"const USAGE_REASON=\{.*?\n\};\n"),
        block(r"function usageReason\(code\)\{.*?\n\}\n"),
        block(r"function usageTier\(p\).*?\n"),
        block(r"function usageLogo\(provider,cls\)\{.*?\n\}\n"),
        block(r"function usageName\(provider\)\{.*?\n\}\n"),
        block(r"const USAGE_HM=.*?\n"),
        block(r"function usageClock\(ts\)\{.*?\n\}\n"),
        block(r"function usageGroups\(provider,buckets\)\{.*?\n\}\n"),
        block(r"function usageBinding\(provider,buckets\)\{.*?\n\}\n"),
        block(r"function usageShown\(pv\).*?\n"),
        block(r"function renderUsageSettings\(providers\)\{.*?\n\}\n"),
        block(r"function renderUsagePill\(providers\)\{.*?\n\}\n"),
    ]
    script = "\n".join([
        f"function run(){{ const providers={json.dumps(providers)};",
        "  renderUsagePill(providers); renderUsageSettings(providers);",
        "  return {html: elements['usage-pill-list'].innerHTML,",
        "          settings: elements['usage-provider-rows'].innerHTML,",
        "          title: elements['usage-pill'].title,",
        "          hidden: elements['usage-pill'].hidden}; }",
        *parts,
        HARNESS,
    ])
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _render_popover(providers: list[dict]) -> dict:
    html = INDEX.read_text(encoding="utf-8")

    def block(pattern: str) -> str:
        match = re.search(pattern, html, re.DOTALL)
        assert match, f"missing block: {pattern}"
        return match.group(0)

    parts = [
        block(r"const USAGE_WARN=.*?\n"),
        block(r"const USAGE_LOGO=.*?\n"),
        block(r"const USAGE_NAME=.*?\n"),
        block(r"const USAGE_REASON=\{.*?\n\};\n"),
        block(r"function usageReason\(code\)\{.*?\n\}\n"),
        block(r"function usageTier\(p\).*?\n"),
        block(r"function usageLogo\(provider,cls\)\{.*?\n\}\n"),
        block(r"function usageName\(provider\)\{.*?\n\}\n"),
        block(r"const USAGE_HM=.*?\n"),
        block(r"const USAGE_SOURCE=\{.*?\n\};\n"),
        block(r"function usageSource\(source\)\{.*?\n\}\n"),
        block(r"function usageClock\(ts\)\{.*?\n\}\n"),
        block(r"function usageReset\(ts,compact\)\{.*?\n\}\n"),
        block(r"function usageGroups\(provider,buckets\)\{.*?\n\}\n"),
        block(r"function usageBinding\(provider,buckets\)\{.*?\n\}\n"),
        block(r"function usageState\(b,stale\)\{.*?\n\}\n"),
        block(r"function usageUnknown\(b,stale\)\{.*?\n\}\n"),
        block(r"function usageNotable\(b,stale\)\{.*?\n\}\n"),
        block(r"function usageProvenance\(b,stale\)\{.*?\n\}\n"),
        block(r"function usageDial\(b,stale,echo\)\{.*?\n\}\n"),
        block(r"function usageEcho\(buckets,stale\)\{.*?\n\}\n"),
        block(r"function renderUsagePopover\(data\)\{.*?\n\}\n"),
    ]
    harness = r"""
const elements={'usage-body':{innerHTML:''},'usage-kick':{textContent:''}};
const document={getElementById:id=>elements[id]||null};
const esc=s=>String(s);
const assetURL=name=>`assets/${name}.svg`;
console.log(JSON.stringify(run()));
"""
    script = "\n".join([
        f"function run(){{ renderUsagePopover({json.dumps({'providers': providers})});",
        "  return {html: elements['usage-body'].innerHTML,",
        "          kick: elements['usage-kick'].textContent}; }",
        *parts,
        harness,
    ])
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _provider(status: str, reason: str = "", observed_at: int = 1_789_380_000) -> dict:
    return {
        "provider": "claude",
        "status": status,
        "reason": reason,
        "observed_at": observed_at,
        "buckets": [{"id": "five_hour", "label": "5h", "remaining_percent": 57.0,
                     "resets_at": observed_at + 3600, "window_seconds": 18000}],
    }


def test_non_ascii_codex_names_have_separate_switches():
    names = ["codex", "codex:仕事", "codex:自宅"]
    settings = _render([dict(_provider("ok"), provider=name) for name in names])["settings"]
    labels = re.findall(r'<label [^>]*for="([^"]+)"', settings)
    switches = re.findall(r'<input [^>]*id="([^"]+)" data-provider="([^"]+)"', settings)
    assert len(set(labels)) == len(names)
    assert switches == list(zip(labels, names))


def test_named_codex_uses_the_ordinary_limit_and_lists_the_extra_separately():
    row = dict(_provider("ok"), provider="codex:仕事", buckets=[
        {"label": "Codex · 5h", "remaining_percent": 79},
        {"label": "Extra · 5h", "remaining_percent": 2},
    ])
    pill = _render([row])
    assert "Codex:仕事 5h 79% left" in pill["title"]
    details = _render_popover([row])["html"]
    assert "additional limit · Extra" in details
    assert "additional limit · Codex" not in details


def test_updating_only_replaces_one_row_and_retries_once():
    pending = dict(provider='codex:仕事', status='unavailable', reason='refresh_in_progress', buckets=[])
    rows = [_provider('ok'), pending]
    pill = _render(rows)['html']
    assert 'Updating' in pill and '%' in pill
    assert 'Updating' in _render_popover(rows)['html']
    html = INDEX.read_text()
    script = html[html.index('let usageSeen='):html.index('\nusageTick();')]
    script += """
      const timers=[], document={hidden:false};
      let count=0;
      global.setTimeout=(fn,ms)=>timers.push({fn,ms});
      usageDraw=renderUsageSettings=()=>{};
      global.fetch=async()=>{count++;return {ok:true,json:async()=>({providers:[PENDING]})}};
      (async()=>{
        await Promise.all([usageTick(),usageTick()]);
        await timers[0].fn();
        console.log(JSON.stringify([count,timers.map(t=>t.ms)]));
      })();
    """.replace('PENDING', json.dumps(pending))
    assert json.loads(subprocess.check_output(['node', '-e', script])) == [2, [2000]]


def test_a_complete_reading_carries_no_partial_marks():
    rendered = _render([_provider("ok")])

    assert "partial" not in rendered["html"]
    assert "up-flag" not in rendered["html"]
    assert "partial" not in rendered["title"]


def test_claude_fable_appears_only_in_expanded_usage():
    provider = _provider("ok")
    provider["buckets"].append({
        "id": "model-fable", "label": "Fable", "remaining_percent": 4.0,
        "window_seconds": 604800,
    })

    compact = _render([provider])
    assert "<b>57%</b>" in compact["html"] and "<b>4%</b>" not in compact["html"]
    assert "Fable" not in compact["title"]

    detail = _render_popover([provider])
    assert 'title="Fable · 4% left"' in detail["html"]


def test_a_partial_reading_is_marked_dated_and_explained():
    rendered = _render([_provider("degraded", "fallback_rate_limited")])

    assert "up-p partial" in rendered["html"] or "partial" in rendered["html"]
    assert "up-flag" in rendered["html"], "the closed header needs a visible mark"
    assert "partial" in rendered["title"]
    assert "last read" in rendered["title"], "a fallback number is as old as its source"
    assert "rate limited" in rendered["title"], "and it must say why the full source failed"


def test_an_unmapped_reason_is_never_shown_raw():
    rendered = _render([_provider("degraded", "fallback_something_new")])

    assert "something_new" not in rendered["title"]
    assert "something new" in rendered["title"]


def test_an_unknown_window_keeps_its_name_and_time_without_a_number_or_ring():
    provider = _provider("stale", "fallback_rate_limited")
    provider["degraded"] = True
    provider["partial"] = False
    provider["buckets"] = [{
        "id": "model-fable",
        "label": "Fable",
        "resets_at": provider["observed_at"] + 3600,
        "observed_at": provider["observed_at"],
        "source": "claude-account-usage",
        "value_status": "unknown",
    }]

    rendered = _render_popover([provider])

    assert "Fable" in rendered["html"]
    assert "current value unknown" in rendered["html"]
    assert "last read" in rendered["html"]
    assert "account" in rendered["html"]
    assert "<circle" not in rendered["html"]
    assert "% left" not in rendered["html"]


def test_retained_full_window_list_is_degraded_without_claiming_windows_are_missing():
    provider = _provider("ok", "fallback_rate_limited")
    provider["degraded"] = True
    provider["partial"] = False
    provider["buckets"].append({
        "id": "model-fable",
        "label": "Fable",
        "remaining_percent": 23,
        "resets_at": provider["observed_at"] + 3600,
        "observed_at": provider["observed_at"] - 600,
        "source": "claude-account-usage",
        "value_status": "previous",
    })

    rendered = _render_popover([provider])

    assert "DEGRADED" in rendered["html"]
    assert "PARTIAL" not in rendered["html"]
    assert "some windows are missing" not in rendered["html"]
    assert "previous value" in rendered["html"]
    assert "account" in rendered["html"]


def test_stale_and_degraded_are_rendered_as_two_independent_axes():
    provider = _provider("stale", "fallback_rate_limited")
    provider["degraded"] = True
    provider["partial"] = False

    rendered = _render_popover([provider])

    assert "stale" in rendered["html"]
    assert "degraded" in rendered["html"]


def test_all_unknown_windows_keep_the_closed_pill_visible_without_a_percentage():
    provider = _provider("stale", "fallback_rate_limited")
    provider["degraded"] = True
    provider["partial"] = False
    provider["buckets"] = [{
        "id": "model-fable",
        "label": "Fable",
        "observed_at": provider["observed_at"],
        "source": "claude-account-usage",
        "value_status": "unknown",
    }]

    rendered = _render([provider])

    assert rendered["hidden"] is False
    assert "—" in rendered["html"]
    assert "%" not in rendered["html"]
    assert "current value unknown" in rendered["title"]


def test_a_previous_binding_is_visibly_marked_in_the_closed_pill():
    provider = _provider("ok")
    provider["buckets"][0]["value_status"] = "previous"
    provider["buckets"][0]["observed_at"] = provider["observed_at"] - 600

    rendered = _render([provider])

    assert "PREV" in rendered["html"]
    assert "stale" in rendered["title"]


def _stale_account_provider(observed_at: int = 1_789_380_000) -> dict:
    """One account read fills every window, so every dial carries the same
    source and the same timestamp."""
    provider = _provider("stale", observed_at=observed_at)
    provider["buckets"] = [
        {"id": bucket, "label": label, "remaining_percent": pct,
         "resets_at": observed_at + 3600, "window_seconds": seconds,
         "observed_at": observed_at, "source": "claude-account-usage",
         "value_status": "previous"}
        for bucket, label, pct, seconds in (
            ("five_hour", "5h", 82.0, 18_000),
            ("seven_day", "7d", 52.0, 604_800),
            ("weekly_fable", "Fable", 22.0, 604_800),
        )
    ]
    return provider


def test_a_fact_every_dial_shares_is_printed_once():
    """Three windows read in one account call repeated "account · seen HH:MM"
    under each dial, beneath a header already carrying the same time."""
    rendered = _render_popover([_stale_account_provider()])

    # `rs seen` is the visible under-dial line. Hover titles still carry the
    # detail per dial; it is the printed repetition that had to go.
    assert rendered["html"].count('class="rs seen"') == 0, rendered["html"]
    header = rendered["html"].split("</div>", 1)[0]
    assert "last read" in header, header
    # The usual source is not worth naming; seeing one named is the signal.
    assert "account" not in header, header


def test_a_dial_that_differs_still_says_so():
    """Folding is about repetition, not about hiding. A window read at another
    time, or from another source, keeps its own line."""
    provider = _stale_account_provider()
    provider["buckets"][2]["observed_at"] = 1_789_300_000
    provider["buckets"][2]["source"] = "claude-statusline"

    rendered = _render_popover([provider])

    assert rendered["html"].count('class="rs seen"') == 3, rendered["html"]
    assert "statusLine" in rendered["html"], rendered["html"]


def test_every_provider_header_says_when_it_was_last_read():
    """One shape for all three. Before this, a healthy provider showed its next
    reset (already printed under its own dial) and an unread one said nothing
    but "not observed"."""
    healthy = _provider("ok")
    healthy["buckets"][0]["observed_at"] = 1_789_380_000
    silent = {"provider": "antigravity", "status": "unavailable",
              "reason": "opt_in_required", "buckets": [],
              "last_observed_at": 1_789_379_000}

    rendered = _render_popover([healthy, silent])

    headers = re.findall(r'<div class="up-h">.*?</div>', rendered["html"])
    assert len(headers) == 2, headers
    assert all("last read" in header for header in headers), headers
    assert "next reset" not in rendered["html"], rendered["html"]


def test_a_source_is_named_only_when_the_reading_took_another_route():
    provider = _stale_account_provider()
    provider["degraded"] = True
    provider["partial"] = False
    for bucket in provider["buckets"]:
        bucket["source"] = "claude-statusline"

    rendered = _render_popover([provider])

    assert "statusLine" in rendered["html"], rendered["html"]


def test_claude_auth_rejection_remains_visible_without_any_quota_windows():
    provider = _provider("unavailable", "account_auth_rejected")
    provider["buckets"] = []
    rendered = _render([provider])
    assert not rendered["hidden"]
    assert "Claude" in rendered["title"]
    assert "usage credentials rejected" in rendered["title"]
    assert "%" not in rendered["html"]
    popover = _render_popover([provider])
    assert "does not mean you are signed out" in popover["html"]
    assert "claude auth status" in popover["html"]
    assert "run Claude Code normally" in popover["html"]
    assert "sign in only if" in popover["html"]


def test_claude_missing_credentials_also_keeps_recovery_guidance_reachable():
    provider = _provider("unavailable", "sign_in_required")
    provider["buckets"] = []
    assert not _render([provider])["hidden"]
    popover = _render_popover([provider])
    assert "claude auth status" in popover["html"]
    assert "sign in only if" in popover["html"]


def test_usage_tick_skips_dom_rewrite_when_rendered_values_are_unchanged():
    html = INDEX.read_text(encoding="utf-8")
    start = html.index("const USAGE_WARN=")
    end = html.index("\nusageTick();", start)
    block = html[start:end]
    initial = [_provider("ok")]
    updated = [dict(_provider("ok"), buckets=[dict(_provider("ok")["buckets"][0], remaining_percent=42.0)])]
    script = f"""
      const writes={{pill:0,popover:0,kick:0,settings:0}};
      const boxCb={{checked:true,dataset:{{provider:'claude'}},setAttribute(){{}},addEventListener(_,fn){{this.onChange=fn;}}}};
      const makeEl=key=>{{
        let h='', t='';
        return {{
          get innerHTML(){{return h;}},
          set innerHTML(v){{writes[key]++;h=v;}},
          get textContent(){{return t;}},
          set textContent(v){{writes[key]++;t=v;}},
          querySelectorAll:()=>[boxCb],
        }};
      }};
      const elements={{'usage-pill-list':makeEl('pill'),'usage-pill':{{hidden:true,title:''}},
        'usage-body':makeEl('popover'),'usage-kick':makeEl('kick'),'usage-provider-rows':makeEl('settings')}};
      const document={{hidden:false,getElementById:id=>elements[id]||null}};
      const localStorage={{getItem:()=>null,setItem(){{}}}};
      const window={{AGENTSTACK_DSH_ENABLED:false}};
      const esc=s=>String(s);
      const assetURL=name=>`assets/${{name}}.svg`;
      {block}
      const answers=[{json.dumps({'providers': initial})},{json.dumps({'providers': initial})},{json.dumps({'providers': initial})},{json.dumps({'providers': updated})}];
      global.fetch=async()=>({{ok:true,json:async()=>answers.shift()}});
      (async()=>{{
        await usageTick();
        const after1={{...writes}};
        await usageTick();
        const after2={{...writes}};
        boxCb.checked=false; boxCb.onChange();
        await usageTick();
        const after3={{...writes}};
        boxCb.checked=true; boxCb.onChange();
        await usageTick();
        const after4={{...writes}};
        console.log(JSON.stringify({{after1,after2,after3,after4}}));
      }})();
    """
    result = json.loads(subprocess.check_output(["node", "-e", script], text=True))
    assert result["after1"] == {"pill": 1, "popover": 1, "kick": 1, "settings": 1}
    assert result["after2"] == result["after1"]
    assert result["after3"]["settings"] == 1 and result["after3"]["pill"] == 2
    assert result["after4"]["settings"] == 1 and result["after4"]["pill"] == 4 and result["after4"]["popover"] == 4
