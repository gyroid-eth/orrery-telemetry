"""Opt-in paired-worktree test with private HOME=TMUX_TMPDIR, no inherited TMUX.

Set ORRERY_TEST_CONSENT=1 and ORRERY_CDP_URL. Include the paired Cockpit
bridge, bridge/tests and browser dependencies on PYTHONPATH. Only the CLI
and Mail service are fixtures on the launch path.
"""
import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
import json
import shutil
import os
from pathlib import Path
import subprocess
import sys
import sqlite3
import tempfile
import time
from urllib.error import HTTPError

import pytest

from test_agents_perf_cache import (enable_instance_scope, http, named_rows,
                                    roster_world, server, _clear_roster_caches)

ROOT = Path(__file__).resolve().parents[1]
WARNING = """WARNING: Claude Code running in Bypass Permissions mode
In Bypass Permissions mode, Claude Code will not ask for your approval before running potentially dangerous commands.
This mode should only be used in a sandboxed container/VM that has restricted internet access and can easily be restored if damaged.
By proceeding, you accept all responsibility for actions taken while running in Bypass Permissions mode.
 ❯ No, exit
   Yes, I accept
 Enter to confirm · Esc to cancel"""


@pytest.mark.skipif(not os.getenv("ORRERY_TEST_CONSENT"), reason="isolated tmux only")
@pytest.mark.parametrize("decision", ["no", "yes", "close"])
def test_pending_flow(tmp_path, monkeypatch, roster_world, http, decision):
    base = Path(os.environ["TMUX_TMPDIR"])
    assert base.is_absolute() and base == Path(os.environ["HOME"]) and "TMUX" not in os.environ
    isolated = Path(tempfile.mkdtemp(dir=base, prefix="p"))
    monkeypatch.setenv("TMUX_TMPDIR", str(isolated))
    socket = isolated / f"tmux-{os.getuid()}" / "default"
    assert not socket.exists()
    clock = time.time
    read = server._display_tmux_state
    activity = server._roster_runtime
    tree = server._process_tree_snapshot
    observations = server._roster_tmux_observations
    db, runtime, _, _ = roster_world(0, running=1)
    enable_instance_scope(db, monkeypatch, "a"*32)
    monkeypatch.setattr(time, "time", clock)
    monkeypatch.setattr(server, "_display_tmux_state", read)
    monkeypatch.setattr(server, "_roster_runtime", activity)
    monkeypatch.setattr(server, "_process_tree_snapshot", tree)
    monkeypatch.setattr(server, "_roster_tmux_observations", observations)
    name = "ApprovalFixture"
    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM agents")
    receipt = runtime / "session_index/1.json"
    stamp = json.loads(receipt.read_text())
    stamp.update(agent_name=name, registered_by=name)
    receipt.unlink()
    binary = tmp_path / ".local/bin"
    binary.mkdir(parents=True)
    cli = binary / "claude"
    cli.write_text(f"""#!{sys.executable}
import json, os, sys, tty, datetime
from pathlib import Path
tty.setraw(0)
screen = {WARNING!r}
while True:
    print('\\033[2J\\033[H' + screen.replace('\\n','\\r\\n'), flush=True)
    key = os.read(0, 1)
    if key == b'\\x1b' and os.read(0, 2) == b'[B':
        screen = screen.replace('❯ No','  No').replace('  Yes','❯ Yes')
    if key == b'\\r':
        if '❯ No' in screen:
            Path({str(tmp_path / 'declined')!r}).touch()
            sys.exit()
        stamp = {stamp!r}
        stamp['ts'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        generation = os.environ['AGENTSTACK_ACCESS_GENERATION']
        proof = Path({str(runtime / 'child-agents')!r}) / ('full-access-' + generation + '.sid')
        proof.write_text(stamp['session_id'])
        proof.chmod(0o600)
        Path({str(receipt)!r}).write_text(json.dumps(stamp))
        Path({str(tmp_path / 'started')!r}).open('a').write(json.dumps(sys.argv)+'\\n')
        print('\\033[2J\\033[HStarted', flush=True)
        os.read(0, 1)
        break
""")
    cli.chmod(0o700)
    for key, value in dict(HOME=tmp_path, PATH=f"{binary}:{os.environ['PATH']}",
                           AGENTSTACK_RUNTIME_DIR=runtime, AGENTSTACK_HOOKS_DIR=ROOT / "hooks",
                           AGENTSTACK_REGISTER_LIB=ROOT / "bin/lib/agentstack-register.sh",
                           AGENTSTACK_TERMINAL="none", AGENTSTACK_MCP_URL="http://127.0.0.1:1").items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(ROOT / "hooks/spawn_child.sh"))
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    task = "Count the blue triangles"

    def mail(method, args, **kwargs):
        if method == "register_agent":
            with sqlite3.connect(db) as conn:
                conn.execute("INSERT INTO agents VALUES (1, 1, ?, 'claude-code', 'sonnet', ?, ?, ?, NULL)",
                             (name, task, stamp["ts"], stamp["ts"]))
            return {"ok": True, "data": {"name": name, "id": 1, "registration_token": "fixture"}}
        return {"ok": True, "data": {}}

    monkeypatch.setattr(server, "_mcp_call", mail)
    try:
        try:
            result = http("/api/spawn", body=dict(standalone=True, name=name, task=task,
                                                   dir=str(tmp_path), access_mode="full"))
        except HTTPError as exc:
            pytest.fail(exc.read().decode())
        assert result["ok"], result
        _clear_roster_caches()
        full = named_rows(http())[name]
        live = named_rows(http("/api/agents?scope=live"))
        assert name in live, (full, read())
        assert live[name]["history_binding"] == "unbound"
        assert live[name]["running"] and live[name]["mail_linked"]
        assert live[name]["observation"]["state"] == "observed"
        assert live[name].get("access_mode") != "full"
        assert live[name]["act_state"] == "ask"
        assert (live[name]["category"], live[name]["provider"], live[name]["program"]) == (
            "agent", "anthropic", "claude-code")
        assert http(f"/api/agents/{name}/history-binding")["agent"]["history_binding"] == "unbound"
        if decision == "close":
            # A server-global variable is visible in tmux formats, but cannot
            # prove which session received the marker from the launcher.
            prefix = ["tmux", "-S", str(socket)]
            key = "AGENTSTACK_PANE_LAUNCH_ID"
            marker = subprocess.check_output([*prefix, "show-environment", "-t", name, key],
                                             text=True).strip().split("=", 1)[1]
            subprocess.run([*prefix, "set-environment", "-g", key, marker], check=True)
            subprocess.run([*prefix, "set-environment", "-ut", name, key], check=True)
            _clear_roster_caches()
            assert name not in named_rows(http("/api/agents?scope=live"))
            subprocess.run([*prefix, "set-environment", "-t", name, key, marker], check=True)
            _clear_roster_caches()
            assert name in named_rows(http("/api/agents?scope=live"))
        answer(tmp_path, monkeypatch, http, live[name], decision, task, result, socket)
        accept = decision == "yes"
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            _clear_roster_caches()
            rows = named_rows(http("/api/agents?scope=live"))
            if accept and rows.get(name, {}).get("history_binding") == "bound":
                break
            if not accept and name not in rows:
                break
            time.sleep(.1)
        else:
            pytest.fail(f"Unexpected live roster after {decision}: {list(rows)}")
        started = tmp_path / "started"
        if accept:
            assert started.read_text().count(task) == 1
            assert rows[name]["access_mode"] == "full"
        else:
            assert not started.exists()
    finally:
        if socket.exists():
            subprocess.run(["tmux", "-S", str(socket), "kill-server"])
            socket.unlink(missing_ok=True)
        shutil.rmtree(isolated)


def answer(tmp_path, monkeypatch, http, row, decision, task, result, socket):
    import mobile_input
    for module in ("runtime_tmux.py", "schema_contract.py", "runtime_tmux_contract.json",
                   "terminal_state.py", "legacy_consumer.py", "process_observation.py"):
        dest = tmp_path / "bin/lib" / module
        dest.parent.mkdir(parents=True, exist_ok=True)
        source = {"schema_contract.py": "packages/agentstack_mail/src/agentstack_mail",
                  "terminal_state.py": "dashboard"}.get(module, "bin/lib")
        shutil.copyfile(ROOT / source / module, dest)
    import orrery_backend as backend
    from test_reader_approval_browser import approval_browser
    from mobile_reader_browser import serve_reader, cdp_reader

    pane = SimpleNamespace(wrapper=shutil.which("tmux"), dashboard=f"http://127.0.0.1:{http.port}",
                           keys=tmp_path / "keys", capture=lambda: server._tmux(["capture-pane", "-p"]))
    pc = contextmanager(approval_browser.__wrapped__)
    with pc(pane, tmp_path, monkeypatch, None) as (js, wait, _, _, state):
        wait("document.querySelectorAll('.reader-approval-choice:enabled').length===2")
        assert 'all responsibility' in js("document.querySelector('.reader-approval-lead').textContent")
        loop = state["loop"]

        async def connect():
            captured = []
            install = mobile_input.install_routes
            def routes(app, coordinator):
                captured.append(coordinator)
                return install(app, coordinator)
            monkeypatch.setattr(mobile_input, "install_routes", routes)
            app = backend.create_app(pane.wrapper, mobile_input_enabled=True)
            app[backend.BRIDGE_MANAGER_KEY] = state["manager"]
            app[backend.HTTP_SESSION_KEY] = state["runner"].app[backend.HTTP_SESSION_KEY]
            return captured[0]

        phone = asyncio.run_coroutine_threadsafe(connect(), loop).result(5)
        ref = {k: row[k] for k in ("mail_instance_id", "mail_agent_id")}
        def request(operation, body):
            payload = dict(body, contract=mobile_input.CONTRACT, owner="fixture@example.invalid",
                           epoch=phone.epoch, reader_epoch="b"*32)
            if operation == "targets":
                payload.update(ref)
            call = phone.request(operation, payload, instance_identity_capability=True)
            return asyncio.run_coroutine_threadsafe(call, loop).result(8)

        with serve_reader(dict(live_row=row, terminal_request=request, terminal_epoch=phone.epoch,
                               error="history_unconfirmed", error_status=409)) as (url, data):
            with contextmanager(cdp_reader)(os.environ["ORRERY_CDP_URL"], url, (390, 844), data) as mobile:
                _, run, until, _ = mobile
                until("document.querySelectorAll('.reader-question-choice').length===2", timeout=10)
                assert 'all responsibility' in run("document.querySelector('.reader-question').textContent")
                assert state.get("history_error") == "history_unconfirmed"
                if decision == "yes":
                    run("document.querySelectorAll('.reader-question-choice')[1].click()")
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline and not (tmp_path / 'started').exists():
                        time.sleep(.05)
                    assert (tmp_path / 'started').exists(), (pane.capture(), data['calls'][-5:])
                elif decision == "close":
                    subprocess.run(["tmux", "-S", str(socket), "kill-session", "-t", "=" + row["name"]], check=True)
                    check_recovery(js, mobile, task, result)
                else:
                    js("document.querySelector('.reader-approval-choice').click()")
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline and not (tmp_path / 'declined').exists():
                        time.sleep(.05)
                    assert (tmp_path / 'declined').exists(), pane.capture()
                    check_recovery(js, mobile, task, result)


def check_recovery(js, mobile, task, result):
    """Replay the accepted launch response through each editor without a second spawn."""
    from test_spawn_fast import PICKER
    from test_mobile_spawn_browser import open_local_editor

    script = PICKER.replace("Review the fixture", task)
    assert js("(async()=>{const accepted=" + json.dumps(result) + ";\n" + script + """
        await show(); dismissSpawnSheet();
        launch=()=>reply(accepted);
        railAccess.click(); await submit();
        openSpawnModal(); await loadSpawnCatalog(); await settle();
        spawnTask.value='new'; spawnRestoreTask.click();
        if(spawnTask.value!=='new')return false;
        spawnTask.value=''; spawnTask.dispatchEvent(new Event('input'));
        if(spawnRestoreTask.hidden)return false;
        spawnRestoreTask.click();
        return spawnTask.value===posts[0].task && !railFull;
    })()""")
    _, run, until, data = mobile
    open_local_editor(mobile)
    data["spawn_receipt"] = dict(state="ready", name=result["child_name"])
    run("task.value=" + json.dumps(task) + """;task.dispatchEvent(new Event('input'));
        document.querySelector('#launch-access').click();
        document.querySelector('#spawn-review-button').click()""")
    until("document.querySelector('#spawn-result button:last-child')?.textContent==='Done'")
    run("""document.querySelector('#spawn-result button:last-child').click();
        document.querySelector('#mobile-new-agent').click()""")
    until("!document.querySelector('#spawn-editor').hidden")
    assert run("""const restore=document.querySelector('#launch-restore');
        task.value='new';restore.click();task.value==='new'""")
    run("task.value='';task.dispatchEvent(new Event('input'))")
    assert run("!restore.hidden")
    run("restore.click()")
    assert run("task.value") == task
