from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from dashboard import server as dashboard_server
from dashboard.server import _render_dashboard_index


ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "dashboard" / "index.html"


def _route_cases() -> list[dict]:
    html = INDEX.read_text(encoding="utf-8")
    match = re.search(
        r"(function initialDashboardRoute\(search,serverDefaults=\{\},browserLanguages=\[\]\)\{.*?\n\})\nconst INITIAL_ROUTE=",
        html,
        re.DOTALL,
    )
    assert match, "initial route parser must remain a standalone testable function"
    cases = [
        ["", {}, ["ja-JP", "en-US"]],
        ["?view=net&window=all&lang=en", {"language": "ja"}, ["ja-JP"]],
        ["?view=deck&showAll=1&embed=1", {}, ["ja"]],
        ["?view=invalid&showAll=true&embed=0", {"language": "ja"}, ["en-US"]],
        ["?view=NET&showAll=0", {}, ["en-US"]],
        ["?lang=ja&murmur=off", {"language": "en"}, ["en-US"]],
        ["", {"murmur": "off"}, ["ja-JP"]],
        ["?murmur=on", {"murmur": "off"}, ["en-US"]],
        ["?murmur=invalid", {"murmur": "off"}, ["en-US"]],
        ["?history=all", {}, ["en-US"]],
        ["?history=7d&showAll=1", {}, ["en-US"]],   # explicit range beats the legacy switch
        ["?history=90d", {}, ["en-US"]],            # unknown range → live
    ]
    script = (
        match.group(1)
        + "\nconst cases="
        + json.dumps(cases)
        + "; process.stdout.write(JSON.stringify(cases.map(args=>initialDashboardRoute(...args))));"
    )
    result = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return json.loads(result.stdout)


def test_dashboard_route_parameters_are_allowlisted_and_composable():
    cases = _route_cases()
    # NETWORK is the only view now. Legacy ?view=deck bookmarks still load the
    # page without error and land on NETWORK.
    assert {case["view"] for case in cases} == {"net"}
    assert [case["history"] for case in cases] == [
        "live", "live", "30d", "live", "live", "live",
        "live", "live", "live", "all", "7d", "live",
    ]
    assert [case["networkWindow"] for case in cases] == [
        "1", "all", "1", "1", "1", "1", "1", "1", "1", "1", "1", "1",
    ]
    assert [case["language"] for case in cases] == [
        "ja", "en", "ja", "ja", "en", "ja", "ja", "en", "en", "en", "en", "en",
    ]
    assert [case["embed"] for case in cases] == [
        False, False, True, False, False, False, False, False, False, False, False, False,
    ]
    assert [case["murmurEnabled"] for case in cases] == [
        True, True, True, True, True, False, False, True, False, True, True, True,
    ]


def test_dashboard_applies_route_without_changing_default_initialization():
    html = INDEX.read_text(encoding="utf-8")
    assert "INITIAL_ROUTE.embed ||\n  window.parent!==window" in html
    assert "b.setAttribute('aria-checked',String(b.dataset.history===INITIAL_ROUTE.history));" in html
    assert "let historyRange=INITIAL_ROUTE.history;" in html
    assert 'let gWin=INITIAL_ROUTE.networkWindow' in html
    assert "if(gWin==='all'){\n    gWinLabel='ALL';lbl.textContent='ALL';btn.classList.add('on');" in html
    # The deck-startup tick is gone; NETWORK boots directly and there is no
    # view toggle left to send a user back to the card grid.
    assert "setView('net');\n" in html
    assert '<body data-view="net">' in html
    assert 'id="v-deck"' not in html
    assert 'id="v-net"' not in html
    assert 'class="viewtog"' not in html
    assert "onclick=\"setView('deck')\"" not in html


def _server_defaults(language, murmur):
    config = {"language": language, "murmur": murmur}
    if dashboard_server._dsh_enabled():
        config["dshEnabled"] = True
    if not dashboard_server.GLOBAL_MODE and dashboard_server._is_wsl():
        config["mobileServe"] = True
    return ("const AGENTSTACK_SERVER_DEFAULTS="
            + json.dumps(config, ensure_ascii=True, separators=(",", ":")) + ";").encode()


def test_dashboard_server_injects_only_allowlisted_murmur_defaults():
    source = INDEX.read_bytes()
    rendered = _render_dashboard_index(source, "en", "off")
    assert _server_defaults("en", "off") in rendered
    ignored = _render_dashboard_index(source, "javascript:alert(1)", "on")
    assert _server_defaults(None, None) in ignored
