"""Telemetry entrypoints used by ORRERY Cockpit, checked against the installer's payload."""
import json
import os
from pathlib import Path
import subprocess
import sys
from textwrap import dedent

import pytest

from _installed_client_payload import ROOT, run_install_payload

COMMANDS = ("agentstack-mobile", "agentstack-protected-roots", "agentstack-scope-migrate",
            "agentstack-doctor", "agentstack-selftest", "agentstack-mailctl")


@pytest.fixture(scope="module")
def payload(tmp_path_factory):
    target = tmp_path_factory.mktemp("cockpit")
    (target / "bin").mkdir(parents=True)
    # cp preserves existing modes, so a missing installer chmod must fail.
    for name in COMMANDS:
        (target / "bin" / name).touch(mode=0o600)
    result = run_install_payload(target, tier="tier0", env={"HOME": str(target), "PATH": os.environ["PATH"]})
    assert result.returncode == 0, result.stderr
    return target


def _run(home, *command):
    return subprocess.check_output(command, cwd=home, env={"HOME": str(home), "PATH": os.environ["PATH"]},
                                   text=True, timeout=15)


def _probe(payload, code, *args):
    # Keep the checkout and editable installs off sys.path. Catch early exits too.
    script = dedent(code) + '\nprint("ok")'
    assert _run(payload, sys.executable, "-I", "-S", "-B", "-c", script, *args) == "ok\n"


def test_installed_runtime_matches_cockpit(payload):
    root = os.environ.get("ORRERY_COCKPIT_CONTRACT_ROOT")
    if not root:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("CI must set ORRERY_COCKPIT_CONTRACT_ROOT")
        pytest.skip("Set ORRERY_COCKPIT_CONTRACT_ROOT to a Cockpit checkout")
    _probe(payload, r"""
        import re, runpy, sys
        from pathlib import Path
        bridge = Path(sys.argv[1]) / "bridge"
        # Only these consumers use shared for the tmux API. Never execute Cockpit code.
        sources = "\n".join((bridge / name).read_text(encoding="utf-8")
                            for name in ("runtime_target.py", "mobile_input.py"))
        runtime_tmux_keys = set(re.findall(r"\bshared\['(\w+)'\]", sources))
        runtime_tmux_keys.update(re.findall(r"\bshared\.get\('(\w+)'", sources))
        schema_keys = set(re.findall(r"\bvalidator\['(\w+)'\]", sources))
        tmux = runpy.run_path("bin/lib/runtime_tmux.py")
        validator = runpy.run_path("bin/lib/schema_contract.py")
        assert runtime_tmux_keys and runtime_tmux_keys <= set(tmux), runtime_tmux_keys - set(tmux)
        assert schema_keys and schema_keys <= set(validator), schema_keys - set(validator)
        assert tmux["CONTRACT"] == "orrery-tmux-target-v1"
        required = {"legacy-transport", "legacy-target-admission", "legacy-window-target-admission"}
        assert required <= set(tmux["CAPABILITIES"]), tmux["CAPABILITIES"]
        validator["validate_schema"]({
            "contract": tmux["CONTRACT"], "ok": True, "transport": "legacy-default",
            "socket_path": "/fixture/socket", "argv": ["tmux", "-S", "/fixture/socket"],
            "environment_unset": ["TMUX", "TMUX_PANE"], "server_pid": 123,
        }, tmux["result_schema"]("legacy-transport"))
    """, Path(root).resolve())


def test_cockpit_static_assets(payload):
    _probe(payload, """
        import os, sys
        from pathlib import Path
        root = Path.cwd()
        os.environ["AGENTSTACK_MAIL_DB"] = str(root / "unused.sqlite3")
        sys.path.insert(0, str(root))
        from dashboard import server
        for name in ("network_core.js", "network_node.js", "local_model_makers.js", "network_graph.css"):
            asset = root / "dashboard" / name
            mime = "text/javascript" if name.endswith(".js") else "text/css"
            assert server.THEME_ASSETS["/" + name] == (str(asset), mime + "; charset=utf-8"), name
            assert server.is_public_static("/" + name), name
            assert asset.stat().st_size and asset.read_bytes() == (Path(sys.argv[1]) / name).read_bytes(), name
    """, ROOT / "dashboard")


def test_cockpit_commands(payload, tmp_path):
    commands = payload / "bin"
    scripts = {"agentstack-doctor": "scripts/doctor.sh", "agentstack-selftest": "scripts/selftest.py"}
    for name in COMMANDS:
        command = commands / name
        source = ROOT / scripts.get(name, f"bin/{name}")
        assert command.stat().st_size and command.read_bytes() == source.read_bytes(), name
        assert os.access(command, os.X_OK), name
    assert "--core-only" in _run(tmp_path, commands / "agentstack-doctor", "--help").split()
    status = json.loads(_run(tmp_path, commands / "agentstack-protected-roots", "status", "--json"))
    assert status["ok"] is True and status["state"] == "unmigrated" and status["roots"] == [], status.get("error")
    assert "plan" in _run(tmp_path, commands / "agentstack-scope-migrate", "plan", "--help").split()
