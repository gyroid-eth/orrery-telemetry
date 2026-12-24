"""New Mail wakes a Hermes gateway through its signed webhook, and nobody else's delivery changes."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

HELPER = Path(__file__).resolve().parents[1] / "bin/agentstack-persistent-deliver"
KEY = "made-up-key"


class Wake:
    def __init__(self, root):
        self.root, self.requests, self.status, self.hold = root, [], 202, threading.Event()
        self.hold.set()
        wake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                wake.requests.append((self.path, self.headers, self.rfile.read(int(self.headers["Content-Length"]))))
                wake.hold.wait(30)
                self.send_response(wake.status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_args):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.key = root / "key"
        self.key.write_text(KEY + "\n")
        self.key.chmod(0o600)
        self.configure()

    def configure(self, **changes):
        entry = {"home": "/nowhere", "key_file": str(self.key),
                 "wake_url": f"http://127.0.0.1:{self.server.server_port}/webhooks/mail", **changes}
        (self.root / "gateways.json").write_text(json.dumps({"Gateway": entry, "RosterOnly": "/nowhere"}))

    def deliver(self, name="Gateway", mid=7, path="/usr/bin:/bin", **message):
        signal = self.root / f"{name}-{mid}.signal"
        signal.write_text(json.dumps({"message": {"id": mid, "from": "Sender", "subject": "fixture", **message}}))
        return subprocess.run([sys.executable, HELPER, "--runtime-dir", self.root, "--agent-name", name, "--signal-file", signal],
                              env={"PATH": path, "HOME": str(self.root), "AGENTSTACK_HERMES_GATEWAYS": str(self.root / "gateways.json")},
                              timeout=40).returncode


@pytest.fixture
def wake(tmp_path):
    result = Wake(tmp_path)
    yield result
    result.hold.set()
    result.server.shutdown()
    result.server.server_close()


def verify(headers, body, key=KEY):
    """The Standard Webhooks rule, written from its specification."""
    signed = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body
    expected = "v1," + base64.b64encode(hmac.new(key.encode(), signed, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(headers["webhook-signature"], expected) and abs(time.time() - int(headers["webhook-timestamp"])) < 60


def test_only_the_id_sender_and_subject_are_sent_and_signed(wake):
    assert wake.deliver(subject='題 "x" \\ $HOME\nnext', body_snippet="PRIVATE BODY") == 0
    (path, headers, body), = wake.requests
    assert path == "/webhooks/mail" and verify(headers, body) and not verify(headers, body, "another-key")
    assert headers["webhook-id"] == "orrery-msg-7"
    assert json.loads(body) == {"message_id": "7", "sender": "Sender", "subject": '題 "x" \\ $HOME\nnext'}


@pytest.mark.parametrize("status", [401, 429, 500])
def test_a_refusal_keeps_the_notice(wake, status):
    wake.status = status
    assert wake.deliver() == 20


def test_every_mail_in_a_burst_gets_its_own_signal(wake):
    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(lambda mid: wake.deliver(mid=mid), (1, 2, 3))) == [0, 0, 0]
    assert {headers["webhook-id"] for _, headers, _ in wake.requests} == {f"orrery-msg-{n}" for n in (1, 2, 3)}


@pytest.mark.parametrize("via", ["direct", "windows"])
def test_a_hung_gateway_is_given_up_and_nobody_else_waits(wake, via):
    wake.hold.clear()
    path = "/usr/bin:/bin"
    if via == "windows":
        curl = wake.root / "curl.exe"
        curl.write_text("#!/bin/sh\nexec sleep 30\n")
        curl.chmod(0o755)
        wake.configure(wake_via="windows")
        path = f"{wake.root}:{path}"
    with ThreadPoolExecutor(2) as pool:
        started = time.monotonic()
        hung = pool.submit(wake.deliver, path=path)
        assert pool.submit(wake.deliver, "ClaudeChild").result() == 10
        assert time.monotonic() - started < 3 and not hung.done()
        assert hung.result() == 20
        assert time.monotonic() - started < 10


@pytest.mark.parametrize("name", ["ClaudeChild", "CodexChild", "GeminiChild", "DshChild", "HermesChild", "RosterOnly"])
@pytest.mark.parametrize("settings", ["present", "absent", "half-written"])
def test_every_other_agent_goes_on_to_its_terminal(wake, name, settings):
    path = wake.root / "gateways.json"
    if settings == "absent":
        path.unlink()
    elif settings == "half-written":
        path.write_text('{"Gate')
    assert wake.deliver(name) == 10
    assert not wake.requests


@pytest.mark.parametrize("changes", [
    dict(wake_url="http://192.0.2.1/webhooks/mail"), dict(wake_url="http://127.0.0.1:1/"), dict(key_file="/nowhere/key")])
def test_bad_settings_keep_the_notice_and_send_nothing(wake, changes):
    wake.configure(**changes)
    assert wake.deliver() == 20 and not wake.requests


def test_a_key_that_others_can_read_is_refused(wake):
    wake.key.chmod(0o644)
    assert wake.deliver() == 20 and not wake.requests


CURL = """#!{python}
import json, os, sys, time, urllib.request
mode = {mode!r}
if mode == 'fail': sys.exit(22)
values = [line.split(' = ', 1) for line in sys.stdin.read().splitlines()]
values = [(k, v[1:-1].replace('\\\\"', '"').replace('\\\\\\\\', '\\\\')) for k, v in values]
open({log!r}, 'w').write(json.dumps(sys.argv))
one = dict(values)
request = urllib.request.Request(one['url'], one['data-raw'].encode(), dict(v.split(': ', 1) for k, v in values if k == 'header'))
urllib.request.urlopen(request, timeout=5)
"""


@pytest.mark.parametrize("mode, code", [("work", 0), ("fail", 20)])
def test_windows_curl_gets_everything_on_its_standard_input(wake, mode, code):
    tools = wake.root / "tools"
    tools.mkdir()
    curl = tools / "curl.exe"
    curl.write_text(CURL.format(python=sys.executable, mode=mode, log=str(wake.root / "argv")))
    curl.chmod(0o755)
    wake.configure(wake_via="windows")
    assert wake.deliver(path=f"{tools}:/usr/bin:/bin", subject='題 "x" \\ end') == code
    if mode == "work":
        (_, headers, body), = wake.requests
        assert verify(headers, body) and json.loads(body)["subject"] == '題 "x" \\ end'
        argv = (wake.root / "argv").read_text()
        assert KEY not in argv and headers["webhook-signature"] not in argv and "webhooks/mail" not in argv


def test_a_missing_curl_keeps_the_notice(wake):
    if Path("/mnt/c/Windows/System32/curl.exe").exists():
        pytest.skip("this computer has the real one")
    wake.configure(wake_via="windows")
    assert wake.deliver() == 20


@pytest.mark.skipif(not Path("/mnt/c/Windows/System32/curl.exe").exists(), reason="needs WSL")
def test_the_real_windows_curl(wake):
    wake.configure(wake_via="windows")
    end = time.monotonic() + 15  # Windows sees a new port of WSL only after a moment.
    while (code := wake.deliver(subject='題 "x" \\ $HOME\nnext')) and time.monotonic() < end:
        time.sleep(.3)
    assert code == 0
    (_, headers, body), = wake.requests
    assert verify(headers, body) and json.loads(body)["subject"] == '題 "x" \\ $HOME\nnext'
