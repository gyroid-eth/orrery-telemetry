"""Notification lifecycle with an isolated Mail home and private tmux socket."""
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import subprocess
import tempfile
import sys
import time

import pytest
from _installed_client_payload import copy_client_library
from _tmux_prompt_editor import editor_command

ROOT=Path(__file__).resolve().parents[1]
SOURCE=(ROOT/'hooks/watch_agent_mail_signals.sh').read_text()


def function(name):
    match=re.search(rf'^{name}\(\) \{{\n.*?^\}}\n',SOURCE,re.M|re.S)
    assert match,name
    return match.group()


@pytest.fixture
def watcher(tmp_path):
    tmux=shutil.which('tmux')
    if tmux is None:pytest.skip('tmux is required')
    home=tmp_path/'home';install=home/'.agentstack';runtime=install/'runtime'
    agents=install/'mail/signals/projects/fixture/agents';agents.mkdir(parents=True)
    copy_client_library(install)
    runner=install/'hooks/watch-once.sh'
    runner.write_text(SOURCE[:SOURCE.index('watch_backend=""')]
                      +'\nprocess_existing_signals\nwait\n')
    commands=tmp_path/'bin';commands.mkdir();failure=tmp_path/'failure'
    wrapper=commands/'tmux'
    wrapper.write_text('#!'+shutil.which('python3')+'\n'+f'''
import os,subprocess,sys,time
from pathlib import Path
failure=Path({str(failure)!r})
try:
    scenario = failure.read_text()
except FileNotFoundError:
    scenario = ""
if 'list-sessions' in sys.argv and scenario in ("permission", "timeout"):
    if scenario == "timeout":time.sleep(7)
    print('permission denied',file=sys.stderr);sys.exit(1)
phase, _, pane = scenario.partition(":")
if ((phase == "capture" and sys.argv[-2:] == ["-S", "-5"])
        or (phase in ("paste-buffer", "send-keys")
            and any(arg == phase or arg.startswith(phase + " ") for arg in sys.argv[3:]))):
    subprocess.run([{tmux!r}, *sys.argv[1:3], "join-pane", "-d", "-s", pane, "-t", "=Control:"],
                   check=True, timeout=5)
    failure.unlink()
os.execv({tmux!r},[{tmux!r},*sys.argv[1:]])
''');wrapper.chmod(0o755)
    with tempfile.TemporaryDirectory(prefix='orws-',dir='/private/tmp' if Path('/private/tmp').is_dir() else None) as socket_root:
        env={**os.environ,'HOME':str(home),'PATH':str(commands)+':'+os.environ['PATH'],
             'TMUX_TMPDIR':str(Path(socket_root).resolve()),'AGENTSTACK_HOME':str(install),
             'AGENTSTACK_LABEL_PREFIX':'org.agentstack.test.watcher-stale',
             'AGENTSTACK_MAIL_HOME':str(install/'mail'),'AGENTSTACK_SIGNALS_DIR':str(agents.parents[2]),
             'AGENTSTACK_RUNTIME_DIR':str(runtime),'AGENTSTACK_RUNTIME_MODE':'legacy',
             'AGENTSTACK_PERSISTENT_DELIVER':str(tmp_path/'no-headless-helper'),'TMUX_TIMEOUT':'5'}
        env.pop('TMUX',None);env.pop('TMUX_PANE',None)
        def call(*args):return subprocess.run([tmux,*args],env=env,capture_output=True,text=True,timeout=10,check=True)
        def signal(agent,number,legacy=False):
            path=agents/(agent+'.signal') if legacy else agents/agent/(str(number)+'.signal')
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps({'message':{'id':number,'from':'FixtureSender','subject':'fixture'}}))
            return path
        def run():
            run_env = {**env}
            for key in ("AGENTSTACK_CODEX_APP_RUNTIME_DIR", "AGENTSTACK_PROJECT_SLUG"):
                if key in os.environ:
                    run_env[key] = os.environ[key]
            result=subprocess.run(['/bin/bash',str(runner)],env=run_env,capture_output=True,text=True,timeout=60)
            assert result.returncode==0,result.stdout+result.stderr
            return result
        try:
            call('new-session','-d','-s','Control','sleep 300')
            call('new-session','-d','-s','AbsentLonger','sleep 300')
            yield signal,run,runtime,failure,call
        finally:
            subprocess.run([tmux,'kill-server'],env=env,capture_output=True,timeout=10)


def test_absent_signals_are_discarded_once_and_live_delivery_continues(watcher):
    signal,run,runtime,failure,tmux=watcher
    paths=[signal('Absent',number) for number in range(1,25)]
    worker=runtime.parent/'synthetic-notification-editor.py'
    worker.write_text(r"""
import os,tty
tty.setraw(0)
os.write(1,b'\x1b[?2004h'+'Claude\r\n❯ '.encode())
raw=b''
while not raw.endswith(b'\x1b[201~'):
    raw+=os.read(0,1)
draft=raw.removeprefix(b'\x1b[200~').removesuffix(b'\x1b[201~')
os.write(1,draft.replace(b'\n',b'\r\n'))
assert os.read(0,1)==b'\r'
os.write(1,'\r\n❯ '.encode())
import time;time.sleep(30)
""")
    tmux('new-session','-d','-x','150','-s','Living',shlex.join([sys.executable,str(worker)]))
    live=signal('Living',100)
    first=run();state=json.loads((runtime/'notify-state.json').read_text())
    assert all(not path.exists() for path in paths)
    assert not live.exists(),(state.get('Living:100'),first.stdout,first.stderr)
    assert all(state[f'Absent:{number}']['terminal'] is True for number in range(1,25))
    assert state['Living:100']['last_result']=='success'
    assert first.stdout.count('Signal:')==25
    # Even an old saved result without the terminal marker is consumed once.
    old=signal('Absent',200);state['Absent:200']={'last_result':'session_not_found','last_attempt_epoch':0}
    (runtime/'notify-state.json').write_text(json.dumps(state))
    assert run().stdout.count('Signal:')==1 and not old.exists()
    assert 'Signal:' not in run().stdout
    assert not list((runtime/'notify-locks').glob('*.lock'))


@pytest.mark.parametrize("phase", ["capture", "paste-buffer", "send-keys"])
def test_moving_the_recipient_pane_to_another_session_defers_delivery(watcher, phase):
    signal, run, runtime, failure, tmux = watcher
    agent = "FixtureRecipient"
    received = runtime.parent / "received"
    pane = tmux("new-session", "-d", "-P", "-F", "#{pane_id}", "-x", "150", "-s", agent,
                editor_command(received, glyph="›")).stdout.strip()
    # Keep the original session alive after its editor pane moves.
    spare = tmux("split-window", "-d", "-P", "-F", "#{pane_id}", "-t", pane, "sleep 300").stdout.strip()
    deadline = time.monotonic() + 10
    while not tmux("capture-pane", "-p", "-t", pane).stdout.rstrip().endswith("›"):
        assert time.monotonic() < deadline
        time.sleep(.03)
    failure.write_text(f"{phase}:{pane}")
    pending = signal(agent, 100)

    result = run()
    assert not failure.exists(), result.stdout
    assert tmux("display-message", "-p", "-t", pane, "#{session_name}").stdout.strip() == "Control"
    state = json.loads((runtime / "notify-state.json").read_text())
    assert pending.exists() and not received.exists(), (state, result.stdout)
    assert state[f"{agent}:100"]["wait_reason"] == "pane_changed", (state, result.stdout)
    if phase != "send-keys":
        assert "ORRERY Mail notification" not in tmux("capture-pane", "-p", "-t", pane).stdout

    tmux("join-pane", "-s", pane, "-t", f"={agent}:")
    tmux("kill-pane", "-t", spare)
    state[f"{agent}:100"]["last_attempt_epoch"] = 0
    (runtime / "notify-state.json").write_text(json.dumps(state))
    result = run()
    assert not pending.exists(), result.stdout
    assert len(received.read_text().splitlines()) == 1


@pytest.mark.parametrize(("initial_footer", "final_footer", "transcript"), [
    pytest.param("Gemini 4 Neon (Low) · low", "Gemini 4 Neon (Low) · low", "", id="model-only"),
    pytest.param("auto · Gemini 4 Neon (Low) · low", "Gemini 4 Neon (Low) · low", "",
                 id="mode-then-model-only"),
    pytest.param("accept-edits · Gemini 4 Neon (High) · high", "Gemini 4 Neon (High) · high",
                 "Progress 100%\r\nPrice in $\r\n",
                 id="shell-like-transcript"),
    pytest.param("plan", "plan", "Progress 100%\r\nPrice in $\r\n", id="plan-only"),
    pytest.param("? for shortcuts  plan", "plan", "Progress 100%\r\nPrice in $\r\n", id="plan-with-hint"),
])
def test_interactive_antigravity_notification_with_footer(watcher, initial_footer, final_footer, transcript):
    signal, run, runtime, _, tmux = watcher
    hooks = runtime.parent / "hooks"
    for name in ("gemini_interactive.py", "child_resume.py", "child_tools.py"):
        shutil.copy2(ROOT / "hooks" / name, hooks / name)
    worker = runtime.parent / "antigravity-editor.py"
    received = runtime.parent / "submitted.jsonl"
    worker.write_text(r"""
import json, os, sys, textwrap, tty
from pathlib import Path

received, initial_footer, final_footer, transcript = sys.argv[1:]
border = "─" * 80
hint = "Auto mode: edits & safe commands auto-approved (shift+tab to cycle)"
begin, end = b"\x1b[200~", b"\x1b[201~"
tty.setraw(0)
os.write(1, b"\x1b[?2004h")

def draw(text, footer, *, draft=False):
    lines = textwrap.wrap(text, width=76)
    screen = [border, "> " + lines[0], *["  " + line for line in lines[1:]], border, footer]
    column = 2 + len(lines[-1]) if draft else 2
    os.write(1, ("\x1b[2J\x1b[H" + transcript + "\r\n".join(screen) + f"\x1b[2A\r\x1b[{column}C").encode())

draw(hint, initial_footer)
while True:
    raw = bytearray()
    while end not in raw:
        raw.extend(os.read(0, 4096))
    pasted, _, early = raw.partition(end)
    assert pasted.startswith(begin) and not early, "Enter must wait for the visible draft"
    text = pasted[len(begin):].decode()
    draw(text, initial_footer, draft=True)
    assert os.read(0, 1) == b"\r"
    with Path(received).open("a", encoding="utf-8") as output:
        output.write(json.dumps(text) + "\n")
    draw(hint, final_footer)
""", encoding="utf-8")
    agent = "FixtureAgy"
    tmux("new-session", "-d", "-x", "100", "-y", "28", "-s", agent,
         shlex.join([sys.executable, str(worker), str(received), initial_footer, final_footer, transcript]))
    tmux("set-environment", "-t", agent, "AGENTSTACK_GEMINI_INTERACTIVE", "1")
    target = f"={agent}:"
    deadline = time.monotonic() + 10
    while True:
        screen = tmux("capture-pane", "-p", "-t", target).stdout
        if initial_footer in screen.splitlines():
            break
        assert time.monotonic() < deadline, screen
        time.sleep(.03)
    tmux_identity = tmux("display-message", "-p", "-t", target,
                         "#{session_name}|#{session_id}|#{session_created}|#{pid}").stdout.strip()
    child_state = runtime / "child-agents"
    child_state.mkdir(parents=True)
    status = child_state / f"{agent}.agy-status.json"
    status.write_text(json.dumps({"tmux": tmux_identity, "activity": "wait"}))
    status.chmod(0o600)

    pending = signal(agent, 100)
    result = run()
    state = json.loads((runtime / "notify-state.json").read_text())
    assert state[f"{agent}:100"]["last_result"] == "success", (state, result.stdout)
    assert not pending.exists()
    signal(agent, 100)
    assert "Signal:" not in run().stdout
    assert [json.loads(line) for line in received.read_text().splitlines()] == [
        "ORRERY Mail notification: message #100 from FixtureSender [normal]: fixture. "
        "Please call the ORRERY Mail fetch_inbox tool to read it."
    ]


@pytest.mark.parametrize(("banner", "prompt"), [
    ("", "user@host ~ %"),
    ("", "$"),
    ("accept-edits · Gemini 4 Neon (High) · high", "$"),
    ("Progress 100%\nplan", "$"),
])
def test_bare_shell_retains_the_signal_without_pasting(watcher, banner, prompt):
    signal, run, runtime, _, tmux = watcher
    agent = "FixtureShell"
    launcher = shlex.join(["env", f"PS1={prompt} ", "/bin/bash", "--noprofile", "--norc", "-i"])
    tmux("new-session", "-d", "-s", agent, f"printf '%s\\n' {shlex.quote(banner)}; exec {launcher}")
    deadline = time.monotonic() + 10
    while True:
        before = tmux("capture-pane", "-p", "-t", f"={agent}:").stdout
        if before.rstrip().endswith(prompt):
            break
        assert time.monotonic() < deadline, before
        time.sleep(.03)

    pending = signal(agent, 100)
    result = run()
    state = json.loads((runtime / "notify-state.json").read_text())
    assert state[f"{agent}:100"]["last_result"] == "bare_shell", (state, result.stdout)
    assert pending.exists()
    assert tmux("capture-pane", "-p", "-t", f"={agent}:").stdout == before


@pytest.mark.parametrize('mode',['permission','timeout'])
def test_uncertain_session_lookup_retains_signal_and_can_retry(watcher,mode):
    signal,run,runtime,failure,tmux=watcher
    path=signal('Absent',1);failure.write_text(mode)
    run();state=json.loads((runtime/'notify-state.json').read_text())
    assert path.exists() and state['Absent:1']['last_result']=='session_lookup_failed'
    assert not state['Absent:1'].get('terminal')
    state['Absent:1']['last_attempt_epoch']=0
    (runtime/'notify-state.json').write_text(json.dumps(state));failure.unlink()
    run();assert not path.exists()


def test_new_legacy_message_is_not_blocked_by_a_previous_absent_result(watcher):
    signal,run,runtime,failure,tmux=watcher
    path=signal('Absent',1,legacy=True);run();assert not path.exists()
    path=signal('Absent',2,legacy=True);run();assert not path.exists()
    state=json.loads((runtime/'notify-state.json').read_text())
    assert state['Absent:1']['terminal'] and state['Absent:2']['terminal']


def test_headless_manifest_is_retained_when_its_helper_is_missing(watcher):
    signal,run,runtime,failure,tmux=watcher
    manifest=runtime/'persistent/Absent.json';manifest.parent.mkdir(parents=True)
    manifest.write_text('{}');path=signal('Absent',1)
    run();state=json.loads((runtime/'notify-state.json').read_text())
    assert path.exists() and state['Absent:1']['last_result']=='headless_reply_failed'
    assert not state['Absent:1'].get('terminal')


def test_refreshed_legacy_signal_is_preserved(tmp_path):
    path=tmp_path/'legacy.signal';path.write_text('first')
    st=path.stat();identity=f'{st.st_dev}:{st.st_ino}:{st.st_mtime_ns}:{st.st_size}'
    path.write_text('a new notification')
    script=function('discard_absent_signal')+'\ndiscard_absent_signal "$1" "$2"\n'
    result=subprocess.run(['/bin/bash','-c',script,'fixture',str(path),identity],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stderr
    assert path.read_text()=='a new notification'


def test_guard_file_count_is_bounded_and_leases_are_released(tmp_path):
    script='set -euo pipefail\n'+function('acquire_delivery_lease')+function('release_delivery_lease')+'''
LEASE_DIR="$1";LEASE_TTL=330;mkdir -p "$LEASE_DIR"
for number in $(seq 1 270); do
 owner=$(acquire_delivery_lease FixtureAgent "$number")
 release_delivery_lease FixtureAgent "$number" "$owner"
done
'''
    result=subprocess.run(['/bin/bash','-c',script,'fixture',str(tmp_path/'leases')],
                          capture_output=True,text=True,timeout=180)
    assert result.returncode==0,result.stderr
    files=list((tmp_path/'leases').iterdir())
    assert 0<len(files)<=256
    assert all(re.fullmatch(r'bucket-[0-9a-f]{2}\.guard',p.name) for p in files)


@pytest.mark.parametrize('append',[False,True])
def test_log_copy_truncate_keeps_service_descriptors_and_bounds_backup(tmp_path,append):
    logfile=tmp_path/'mail-watcher.log';logfile.write_bytes(b'x'*(6*1024*1024))
    script='STATE_DIR="$1"\n'+function('bound_watcher_log')+'''\n
bound_watcher_log
printf 'stdout after rotation\n'
printf 'stderr after rotation\n' >&2
'''
    with logfile.open('ab' if append else 'r+b') as output:
        output.seek(0,os.SEEK_END)
        result=subprocess.run(['/bin/bash','-c',script,'fixture',str(tmp_path)],
                              stdout=output,stderr=output,timeout=10)
    assert result.returncode==0
    assert logfile.read_text()=='stdout after rotation\nstderr after rotation\n'
    assert logfile.with_suffix('.log.1').stat().st_size==5*1024*1024


def test_only_the_first_notice_after_a_resume_says_that_reservations_ended(watcher):
    signal, run, runtime, _failure, tmux = watcher
    received = runtime.parent / "received"
    worker = runtime.parent / "notification-editor.py"
    worker.write_text(rf"""
import os,tty
tty.setraw(0)
os.write(1,b'\x1b[?2004h'+'Claude\r\n❯ '.encode())
while True:
    raw=b''
    while not raw.endswith(b'\x1b[201~'):
        raw+=os.read(0,1)
    draft=raw.removeprefix(b'\x1b[200~').removesuffix(b'\x1b[201~')
    os.write(1,draft.replace(b'\n',b'\r\n'))
    assert os.read(0,1)==b'\r'
    open({str(received)!r},'ab').write(draft+b'\n')
    os.write(1,b'\x1b[2J\x1b[H'+'Claude\r\n❯ '.encode())
""")
    tmux("new-session", "-d", "-x", "150", "-s", "Living", shlex.join([sys.executable, str(worker)]))
    tmux("set-option", "-t", "=Living:", "@orrery-resumed", "1")
    for number in (100, 101):
        pending = signal("Living", number)
        output = run().stdout
        assert not pending.exists(), output
    first, second = received.read_text().splitlines()
    assert first.endswith("reserve files again before you edit.]") and "reserv" not in second


@pytest.mark.parametrize('subject', ['first\nsecond', 'first\r\nsecond'])
def test_a_line_break_in_the_subject_does_not_stop_delivery(watcher, subject):
    signal, run, runtime, _failure, tmux = watcher
    received = runtime.parent / 'received'
    tmux('new-session', '-d', '-x', '150', '-s', 'Living', editor_command(received))
    pending = signal('Living', 100)
    pending.write_text(json.dumps({'message': {'id': 100, 'from': 'FixtureSender', 'subject': subject,
                                               'importance': 'high', 'body_snippet': 'whole body'}}))
    output = run().stdout
    assert not pending.exists(), output
    text = json.loads(received.read_text())
    assert 'first' in text and 'second' in text and 'whole body' in text


def _write_codex_app_binding(app_runtime, agent_name="AppAgent", project_key="/fixture"):
    sys.path.insert(0, str(ROOT / "integrations" / "codex_app" / "src"))
    from agentstack_codex_app.identity_store import IdentityStore, build_binding

    identities = IdentityStore(app_runtime / "identity")
    binding = identities.save(
        build_binding(
            session_id=f"session-{agent_name}",
            agent_id=None,
            agent_name=agent_name,
            project_key=project_key,
            now="2026-12-25T00:00:00Z",
        )
    )
    identities.store_owner_token(binding["external_id"], "owner-token")
    return next(identities.bindings_dir.glob("*.json"))


def _start_fake_bridge_socket(app_runtime):
    import socket, threading
    app_runtime.mkdir(parents=True, exist_ok=True)
    sock_path = app_runtime / "bridge.sock"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(os.fspath(sock_path))
    srv.listen(4)
    srv.settimeout(0.2)
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    def close():
        stop.set()
        srv.close()
        thread.join(timeout=2)

    return close


@pytest.mark.parametrize("bridge_up", [True, False])
def test_codex_app_signal_survives_watcher_before_bridge(watcher, bridge_up, monkeypatch):
    signal, run, runtime, _failure, _tmux = watcher
    with tempfile.TemporaryDirectory(prefix="ocab-", dir="/tmp") as app_dir:
        app_runtime = Path(app_dir)
        monkeypatch.setenv("AGENTSTACK_CODEX_APP_RUNTIME_DIR", str(app_runtime))
        binding_path = _write_codex_app_binding(app_runtime, "AppAgent", "/fixture")
        close_sock = _start_fake_bridge_socket(app_runtime) if bridge_up else (lambda: None)
        try:
            pending = signal("AppAgent", 42)
            pending.write_text(json.dumps({
                "project": "fixture",
                "agent": "AppAgent",
                "message": {"id": 42, "from": "FixtureSender", "subject": "wake"},
            }))
            output = run().stdout
            assert pending.exists(), output
            state = json.loads((runtime / "notify-state.json").read_text())
            entry = state["AppAgent:42"]
            if bridge_up:
                assert entry["last_result"] == "codex_app_bridge"
                assert entry.get("terminal") is True
                # Watcher hands off once and does not re-process the kept signal.
                second_output = run().stdout
                assert "AppAgent" not in second_output
                sys.path.insert(0, str(ROOT / "integrations" / "codex_app" / "src"))
                from agentstack_codex_app.wake import read_signal_messages
                msgs = read_signal_messages(pending.parents[4], "fixture", "AppAgent")
                assert [m.message_id for m in msgs] == [42]
            else:
                assert entry["last_result"] == "codex_app_bridge_stopped"
                assert entry.get("terminal") is not True
                assert "Codex App Bridge is not running" in output
                # When the Bridge returns, the retained signal is readable.
                close_sock = _start_fake_bridge_socket(app_runtime)
                sys.path.insert(0, str(ROOT / "integrations" / "codex_app" / "src"))
                from agentstack_codex_app.wake import read_signal_messages
                msgs = read_signal_messages(pending.parents[4], "fixture", "AppAgent")
                assert [m.message_id for m in msgs] == [42]
        finally:
            close_sock()
        # Once the binding is retired/removed, the watcher discards the signal normally.
        binding_path.unlink()
        if bridge_up:
            pending = signal("AppAgent", 43)
            run()
            assert not pending.exists()
            state = json.loads((runtime / "notify-state.json").read_text())
            assert state["AppAgent:43"]["last_result"] == "session_not_found"


def test_codex_app_signal_honors_project_slug_override(watcher, monkeypatch):
    signal, run, runtime, _failure, _tmux = watcher
    with tempfile.TemporaryDirectory(prefix="ocab-", dir="/tmp") as app_dir:
        app_runtime = Path(app_dir)
        monkeypatch.setenv("AGENTSTACK_CODEX_APP_RUNTIME_DIR", str(app_runtime))
        monkeypatch.setenv("AGENTSTACK_PROJECT_SLUG", "fixture")
        # binding.project_key slugifies to "other-workspace", not "fixture".
        _write_codex_app_binding(app_runtime, "AppAgent", "/other/workspace")
        close_sock = _start_fake_bridge_socket(app_runtime)
        try:
            pending = signal("AppAgent", 44)
            output = run().stdout
            assert pending.exists(), output
            state = json.loads((runtime / "notify-state.json").read_text())
            assert state["AppAgent:44"]["last_result"] == "codex_app_bridge"
            assert state["AppAgent:44"].get("terminal") is True
        finally:
            close_sock()


def test_codex_app_other_project_binding_does_not_keep_signal(watcher, monkeypatch):
    signal, run, runtime, _failure, _tmux = watcher
    with tempfile.TemporaryDirectory(prefix="ocab-", dir="/tmp") as app_dir:
        app_runtime = Path(app_dir)
        monkeypatch.setenv("AGENTSTACK_CODEX_APP_RUNTIME_DIR", str(app_runtime))
        _write_codex_app_binding(app_runtime, "AppAgent", "/other-project")
        pending = signal("AppAgent", 50)
        run()
        assert not pending.exists()
        state = json.loads((runtime / "notify-state.json").read_text())
        assert state["AppAgent:50"]["last_result"] == "session_not_found"
        assert state["AppAgent:50"]["terminal"] is True


def test_codex_app_mail_wake_end_to_end(watcher, monkeypatch):
    """Real IdentityStore + emit_notification_signal -> watcher -> WakeCoordinator -> 1 wake & removed."""
    import asyncio
    from datetime import datetime, timezone
    from types import SimpleNamespace

    sys.path.insert(0, str(ROOT / "integrations" / "codex_app" / "src"))
    sys.path.insert(0, str(ROOT / "packages" / "agentstack_mail" / "src"))
    from agentstack_codex_app.daemon import _project_slug
    from agentstack_codex_app.delivery import DeliveryManager
    from agentstack_codex_app.identity_store import IdentityStore, build_binding
    from agentstack_codex_app.snapshot import SnapshotStore, runtime_record
    from agentstack_codex_app.wake import WakeCoordinator, WakePolicy
    from agentstack_mail.storage import emit_notification_signal
    from agentstack_mail.utils import slugify

    _signal, run, runtime, _failure, _tmux = watcher
    signals_dir = runtime.parent / "mail" / "signals"
    with tempfile.TemporaryDirectory(prefix="ocab-", dir="/tmp") as app_dir:
        app_runtime = Path(app_dir)
        monkeypatch.setenv("AGENTSTACK_CODEX_APP_RUNTIME_DIR", str(app_runtime))
        identities = IdentityStore(app_runtime / "identity")
        binding = identities.save(
            build_binding(
                session_id="session-AppAgent",
                agent_id=None,
                agent_name="AppAgent",
                project_key="/fixture",
                now="2026-12-25T00:00:00Z",
            )
        )
        identities.store_owner_token(binding["external_id"], "owner-token")
        snapshots = SnapshotStore(app_runtime / "snapshot.json")
        snapshots.upsert(
            runtime_record(
                binding,
                {"cwd": "/fixture", "model": "gpt-example"},
                state="waiting",
                last_seen_at="2026-12-25T00:00:00Z",
            )
        )
        close_sock = _start_fake_bridge_socket(app_runtime)
        try:
            proj_slug = slugify("/fixture")
            mail_settings = SimpleNamespace(
                notifications=SimpleNamespace(
                    enabled=True,
                    debounce_ms=0,
                    signals_dir=str(signals_dir),
                    include_metadata=True,
                )
            )
            emitted = asyncio.run(
                emit_notification_signal(
                    mail_settings,
                    proj_slug,
                    "AppAgent",
                    {"id": 45, "from": "FixtureSender", "subject": "wake", "importance": "normal"},
                )
            )
            assert emitted is True
            pending = signals_dir / "projects" / proj_slug / "agents" / "AppAgent" / "45.signal"
            assert pending.exists()
            output = run().stdout
            assert pending.exists(), output
            state = json.loads((runtime / "notify-state.json").read_text())
            assert state["AppAgent:45"]["last_result"] == "codex_app_bridge"
            assert state["AppAgent:45"].get("terminal") is True

            wake_calls = []

            class FakeProcess:
                def poll(self):
                    return 0

                def wait(self, timeout=None):
                    return 0

                def terminate(self):
                    pass

                def diagnostic_tail(self):
                    return ""

            class FakeAdapter:
                def start(self, session_id, messages, *, cwd=None):
                    wake_calls.append((session_id, [m.message_id for m in messages], cwd))
                    return FakeProcess()

            delivery = DeliveryManager(
                app_runtime / "delivery.sqlite3",
                clock=lambda: datetime(2026, 12, 25, 0, 1, tzinfo=timezone.utc),
            )
            coordinator = WakeCoordinator(
                delivery,
                identities,
                snapshots,
                FakeAdapter(),
                signals_dir=signals_dir,
                project_slug=_project_slug,
                policy=WakePolicy(coalesce_seconds=0),
                monotonic=lambda: 10.0,
            )
            coordinator.tick(identities.list_bindings())
            assert wake_calls == [("session-AppAgent", [45], "/fixture")]
            coordinator.tick(identities.list_bindings())
            assert not pending.exists()
            assert wake_calls == [("session-AppAgent", [45], "/fixture")]
        finally:
            close_sock()


def test_codex_app_instance_scope_matches_canonical_slug_for_legacy_binding(watcher, monkeypatch):
    """Cutover leaves env.sh AGENTSTACK_PROJECT_KEY on a legacy alias while Mail signals use canonical."""
    signal, run, runtime, _failure, _tmux = watcher
    install = runtime.parent
    conn = install / "connections"
    conn.mkdir(mode=0o700, exist_ok=True)
    (conn / "local.json").write_text(json.dumps({
        "kind": "orrery-mail-connection-v1",
        "scope_mode": "instance",
        "canonical_project_key": "/fixture",
        "legacy_project_keys": ["/legacy/workspace"],
        "expected_server_instance_id": "inst-1",
    }), encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="ocab-", dir="/tmp") as app_dir:
        app_runtime = Path(app_dir)
        monkeypatch.setenv("AGENTSTACK_CODEX_APP_RUNTIME_DIR", str(app_runtime))
        legacy_binding = _write_codex_app_binding(app_runtime, "LegacyApp", "/legacy/workspace")
        _write_codex_app_binding(app_runtime, "ForeignApp", "/unrelated/workspace")
        close_sock = _start_fake_bridge_socket(app_runtime)
        try:
            kept = signal("LegacyApp", 46)
            dropped = signal("ForeignApp", 47)
            output = run().stdout
            assert kept.exists(), output
            assert not dropped.exists(), output
            state = json.loads((runtime / "notify-state.json").read_text())
            assert state["LegacyApp:46"]["last_result"] == "codex_app_bridge"
            assert state["LegacyApp:46"].get("terminal") is True
            assert state["ForeignApp:47"]["last_result"] == "session_not_found"
        finally:
            close_sock()
            legacy_binding.unlink(missing_ok=True)
