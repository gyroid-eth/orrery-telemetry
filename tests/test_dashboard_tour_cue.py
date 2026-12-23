"""The cockpit tour's cue inside Telemetry (dashboard/tour_cue.js).

The cockpit's Full tour rings the control to press next, but its later steps
happen inside this page, embedded in the cockpit, which the cockpit cannot
reach into. It sends the step; this page rings its own control.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard"
CUE = DASHBOARD / "tour_cue.js"


def node(script: str):
    if not shutil.which("node"):
        pytest.skip("node not installed")
    result = subprocess.run(["node", "-e", script], text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_page_server_and_demo_bundle_carry_the_cue():
    index = (DASHBOARD / "index.html").read_text()
    assert '<link rel="stylesheet" href="tour_cue.css">' in index
    assert '<script src="tour_cue.js" defer></script>' in index
    server = (DASHBOARD / "server.py").read_text()
    assert '"/tour_cue.js"' in server and '"/tour_cue.css"' in server
    assert '"$DASH/tour_cue.js" "$DASH/tour_cue.css"' in (DASHBOARD / "demo" / "build.sh").read_text()


def test_every_telemetry_step_of_the_full_tour_has_controls():
    # The cockpit's Full tour steps that point at the Telemetry overlay.
    steps = node(f"const c=require({json.dumps(str(CUE))});console.log(JSON.stringify(c.STEPS));")
    assert sorted(steps) == sorted(['full-exit', 'full-edge', 'full-select', 'full-replay',
                                    'full-resume', 'full-network-settings', 'full-return'])
    # A selector, [selector, label text] for a control whose label decides its
    # action, or [selector, null, 'pair'] for the edge of the cue's pair.
    for sels in steps.values():
        for entry in sels:
            assert (isinstance(entry, str) and entry) or (
                isinstance(entry, list) and len(entry) == 2 and all(isinstance(x, str) and x for x in entry)) or (
                isinstance(entry, list) and len(entry) == 3 and isinstance(entry[0], str) and entry[0]
                and entry[1] is None and entry[2] == 'pair'), entry
    assert steps['full-edge'][0] == ['#net .edge-count', None, 'pair']
    # The DECK entry points are gone; no step may point at a card or the old
    # view toggle any more.
    flat = json.dumps(steps)
    assert '.bay' not in flat and '.viewtog' not in flat
    assert steps['full-exit'] == []


def test_here_tag_placement_matches_the_cockpit_rule():
    assert node(f"""const t=require({json.dumps(str(CUE))});
      const size={{w:60,h:20}},view={{w:1000,h:600}},r=(l,tp,rr,b)=>({{l,t:tp,r:rr,b}});
      console.log(JSON.stringify([
        t.placeHereTag(r(100,100,200,140),size,view),
        t.placeHereTag(r(100,560,200,590),size,view),
        t.placeHereTag(r(100,100,200,140),size,view,[r(80,140,300,600),r(80,0,300,100)]),
        t.placeHereTag(r(0,0,1000,600),size,view)]));""") == [
        {'x': 120, 'y': 148, 'side': 'below'}, {'x': 120, 'y': 532, 'side': 'above'},
        {'x': 208, 'y': 110, 'side': 'right'}, None]
