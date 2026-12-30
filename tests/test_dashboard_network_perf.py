"""NETWORK-only dashboard: incremental polls and a real net-pause.

The cockpit embeds dashboard/index.html and sends `net-pause` when Telemetry is
closed. These are source-contract tests: they pin the paths that keep a 600
node / 4,000 Mail graph from rebuilding every poll and that stop the animation,
not only the fetches, when the pane is hidden.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "dashboard" / "index.html"


def _html() -> str:
    return INDEX.read_text(encoding="utf-8")


def _between(text: str, start: str, end: str) -> str:
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


def test_the_page_has_no_deck_entry_point():
    html = _html()
    assert '<body data-view="net">' in html
    assert 'id="v-deck"' not in html
    assert 'id="v-net"' not in html
    assert 'class="viewtog"' not in html
    assert "onclick=\"setView('deck')\"" not in html
    # History/range controls for the card grid are no longer fetched at boot.
    assert "if(view==='deck') tick(); },3000);" not in html
    assert "setView('net');\ntick();" not in html
    assert "view:'net'," in html


def test_network_poll_updates_only_changed_nodes():
    html = _html()
    body = _between(html, "async function netTick(){", "const {assetURL,providerKeyFor")
    # A metadata-only poll must not rebuild all 600 node groups and 4,000 lines.
    assert "const fullRebuild=mapWasCleared||nodeSetChanged||edgesChanged||spawnChanged||" in body
    assert "netPatchNode(name)" in body
    assert "netRebuildNode(name)" in body
    assert "window.OrreryNetworkCore.paintMailCounts(gEls,previousEdges,gedges,LWMUL)" in body
    # The old per-poll full rebuild and the JSON.stringify comparator are gone.
    assert "buildEls(); netRenderKey=nextRenderKey;" not in body
    assert "JSON.stringify([nodeKey,edgeKey,spawnKey])" not in body
    assert "nodeKey" not in body
    # Context changes are patched through the arc attributes, not a rebuild.
    patch = _between(html, "function netPatchNode(name){", "function netPairKey(")
    assert "stroke-dasharray" in patch and "ctx-low" in patch
    assert "netNodeShapeKey" in html and "netNodePaintKey" in html


def test_net_pause_stops_polling_and_animation_then_resume_restores_it():
    html = _html()
    pause = _between(html, "function netPause(){", "function netResume(){")
    assert "netSuspended=true" in pause
    assert "netStopSim()" in pause
    assert "mailPulseStop()" in pause
    assert "disposeMailAnimations()" in pause
    assert "net-paused" in pause
    # In-flight graph responses must not apply after the pause.
    tick = _between(html, "async function netTick(){", "const {assetURL,providerKeyFor")
    assert tick.count("if(netSuspended)return;") >= 2
    # The simulation loop itself stops scheduling frames.
    sim = _between(html, "function runSim(){", "/* ════════════════ F1 NET-CONTROLS")
    assert "if(netSuspended||simRAF)return;" in sim
    assert "if(netSuspended){simRAF=0;return;}" in sim
    # CSS animations (motion rings, mail card transitions) freeze too.
    assert "body.net-paused #net *" in html
    assert "animation-play-state:paused!important" in html
    # Comet rAF ids are cancelled rather than merely hidden.
    assert "mailRafIds" in html and "cancelAnimationFrame(id)" in html
    handler = _between(html, "if(d.type==='net-pause'){", "if(d.type==='net-resume'){")
    assert "netPause();return;}" in "".join(handler.split())
    assert all(token not in html for token in ("treesView", "worktrees.js", "worktrees.css", "OrreryWorktrees"))
    resume = _between(html, "function netResume(){", "const netLegend=")
    assert "mailPulseStart()" in resume and "netTick()" in resume

def test_full_screen_atmosphere_does_not_reblend_every_frame():
    html = _html()
    scan = _between(html, "  .fx.scan{", "  .fx.vignette{")
    assert "mix-blend-mode" not in scan
    # The mail card follows the comet at 60 fps; it must not read layout each
    # frame (offsetWidth/offsetHeight/getBoundingClientRect on the SVG).
    frame = _between(html, "  function frame(now){", "  function arrive(){")
    assert "offsetWidth" not in frame and "offsetHeight" not in frame
    assert "getBoundingClientRect" not in frame
    assert "netSvgRect()" in html
