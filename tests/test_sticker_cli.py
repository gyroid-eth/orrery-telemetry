"""agentstack-sticker against a temporary Mail: it works and never shows the token.

The helper runs from an installed-like layout under a temporary HOME, so its
settings come from env.sh exactly as on a user's machine. The test Mail
replaces the display step; nothing reaches a real screen.
"""
from __future__ import annotations

import http.server
import json
import os
import pathlib
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import uuid

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIL_SRC = ROOT / "packages" / "agentstack_mail" / "src"

# Record every child process of the helper, and its environment at exit.
AUDIT = """
import atexit, json, os, runpy, sys
seen = []
sys.addaudithook(lambda event, args: seen.append(repr(args))
                 if event in ('subprocess.Popen', 'os.exec', 'os.posix_spawn', 'os.system') else None)
def dump():
    open(os.environ['AUDIT_FILE'], 'w').write(json.dumps([seen, dict(os.environ), sys.argv]))
atexit.register(dump)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""


def _install(tmp_path, url, project):
    home = tmp_path / "home"
    install = home / ".agentstack"
    (install / "bin").mkdir(parents=True)
    shutil.copy(ROOT / "bin" / "agentstack-sticker", install / "bin" / "agentstack-sticker")
    for source, target in ((ROOT / "bin" / "lib", install / "bin" / "lib"),
                           (ROOT / "hooks", install / "hooks")):
        shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
    runtime = install / "state"
    runtime.mkdir()
    (install / "env.sh").write_text(
        f"export AGENTSTACK_MCP_URL={url}\n"
        f"export AGENTSTACK_PROJECT_KEY={project}\n"
        f"export AGENTSTACK_RUNTIME_DIR={runtime}\n", encoding="utf-8")
    return home, install / "bin" / "agentstack-sticker", runtime


def _store(runtime, name, token):
    path = runtime / f"agent_token_{name}"
    path.write_text(token, encoding="utf-8")
    path.chmod(0o600)


def _run(tmp_path, home, tool, *arguments, secrets=(), **extra):
    audit = tmp_path / "audit.json"
    env = {"HOME": str(home), "PATH": os.pathsep.join(
        [os.path.dirname(sys.executable), "/usr/bin", "/bin"]),
        "AUDIT_FILE": str(audit), "PYTHONDONTWRITEBYTECODE": "1", **extra}
    result = subprocess.run(
        [sys.executable, "-c", AUDIT, str(tool), *arguments],
        env=env, cwd=tmp_path, text=True, capture_output=True, timeout=60)
    everything = result.stdout + result.stderr + audit.read_text(encoding="utf-8")
    for secret in secrets:
        assert secret not in everything
    return result


def _rpc(url, tool, **arguments):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": tool, "arguments": arguments}}).encode()
    request = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "Accept": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=20) as response:
        result = json.loads(response.read())["result"]
    assert not result.get("isError"), result
    return result.get("structuredContent")


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def mail(tmp_path):
    root = tmp_path / "mail"
    root.mkdir()
    port = _free_port()
    log = root / "server.log"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(root),
        "TMPDIR": str(root), "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": f"{ROOT}{os.pathsep}{MAIL_SRC}",
        "AGENTSTACK_MAIL_ENV_FILE": str(root / "missing.env"),
        "AGENTSTACK_MAIL_DATABASE_URL": f"sqlite+aiosqlite:///{root / 'mail.db'}",
        "AGENTSTACK_MAIL_STORAGE_ROOT": str(root / "archive"),
        "AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED": "false",
        "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE": "passthrough",
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.stickercli",
    }
    launcher = ("from agentstack_mail import peer_stickers as s\n"
                "s._display_routes = lambda *a: {'status': 'shown'}\n"
                "from agentstack_mail.cli import main\nraise SystemExit(main())\n")
    with open(log, "w", encoding="utf-8") as output:
        process = subprocess.Popen(
            [sys.executable, "-c", launcher, "--host", "127.0.0.1", "--port", str(port)],
            env=env, cwd=root, stdout=output, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        project = str(tmp_path / "project")
        deadline = time.monotonic() + 60
        while True:
            try:
                _rpc(url, "ensure_project", human_key=project)
                break
            except OSError:
                assert process.poll() is None and time.monotonic() < deadline, log.read_text()
                time.sleep(0.2)
        yield url, project, root / "mail.db", log
    finally:
        process.terminate()
        process.wait(timeout=20)


def _rows(database):
    with sqlite3.connect(database) as connection:
        return connection.execute(
            "SELECT sender_name,request_id,state,question,detail,color FROM sticker_requests "
            "ORDER BY rowid").fetchall()


def test_send_close_and_no_borrowed_names(tmp_path, mail):
    url, project, database, log = mail
    home, tool, runtime = _install(tmp_path, url, project)
    tokens = {}
    for _ in range(2):
        token = uuid.uuid4().hex
        name = _rpc(url, "register_agent", project_key=project, program="claude-code",
                    model="fixture", registration_token=token)["name"]
        tokens[name] = token
        _store(runtime, name, token)
    mine, other = tokens

    def run(*arguments, **extra):
        return _run(tmp_path, home, tool, *arguments, secrets=tokens.values(), **extra)

    sent = run("--request-id", "plan-1", "--question", "Publish?", "--detail", "Check first.",
               "--color", "blue", AGENT_NAME=mine)
    assert sent.returncode == 0, sent.stderr
    assert json.loads(sent.stdout) == {"status": "shown", "stored": True}
    assert _rows(database) == [(mine, "plan-1", "pending", "Publish?", "Check first.", "blue")]

    # The session's own name wins: another agent's name is refused before Mail.
    refused = run("--agent-name", other, "--request-id", "x", "--question", "Hi", AGENT_NAME=mine)
    assert refused.returncode == 1 and "reason=identity-mismatch" in refused.stderr
    # A token filed under another name does not let this one speak as them.
    _store(runtime, other, tokens[mine])
    forged = run("--agent-name", other, "--request-id", "x", "--question", "Hi")
    assert forged.returncode == 1 and "reason=sender-not-verified" in forged.stderr
    missing = run("--agent-name", "Nobody", "--request-id", "x", "--question", "Hi")
    assert missing.returncode == 1 and "reason=credential-unavailable" in missing.stderr
    escape = run("--agent-name", "../" + mine, "--request-id", "x", "--question", "Hi")
    assert escape.returncode == 1 and "reason=agent-name-missing-or-invalid" in escape.stderr
    assert len(_rows(database)) == 1

    # Without AGENT_NAME the name is explicit; close is limited to its own sticker.
    closed = run("--agent-name", mine, "--request-id", "plan-1", "--close")
    assert closed.returncode == 0, closed.stderr
    assert json.loads(closed.stdout) == {
        "status": "closed", "state": "dismissed", "verified_sender": True}
    assert _rows(database)[0][2] == "dismissed"
    unknown = run("--request-id", "plan-2", "--close", AGENT_NAME=mine)
    assert unknown.returncode == 1 and json.loads(unknown.stdout) == {"status": "not_found"}
    text = log.read_text(encoding="utf-8", errors="replace")
    assert not any(token in text for token in tokens.values())


@pytest.mark.parametrize("behaviour", ["tool-error", "rpc-error", "http-error",
                                       "echo-fields", "not-json", "redirect"])
def test_hostile_replies_never_reveal_the_token(tmp_path, behaviour):
    token = uuid.uuid4().hex
    received = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            received.append(self.path)
            status, reply = 200, {"jsonrpc": "2.0", "id": 1}
            if behaviour == "tool-error":
                reply["result"] = {"isError": True,
                                   "content": [{"type": "text", "text": body}]}
            elif behaviour == "rpc-error":
                reply["error"] = {"code": -1, "message": body}
            elif behaviour == "echo-fields":
                reply["result"] = {"structuredContent": {
                    "status": token, "sender_token": token, "stored": True}}
            elif behaviour == "http-error":
                status = 500
            elif behaviour == "redirect":
                status = 307
            data = body.encode() if behaviour in ("http-error", "not-json") else \
                json.dumps(reply).encode()
            self.send_response(status)
            if status == 307:
                self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
        home, tool, runtime = _install(tmp_path, url, tmp_path / "project")
        _store(runtime, "Example", token)
        result = _run(tmp_path, home, tool, "--request-id", "one", "--question", "Hi",
                      secrets=(token,), AGENT_NAME="Example",
                      http_proxy="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9")
    finally:
        server.shutdown()
        server.server_close()
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert received == ["/mcp"]


@pytest.mark.parametrize("arguments", [
    ["--request-id", "bad id", "--question", "Hi"],
    ["--request-id", "one"],
    ["--request-id", "one", "--question", "x" * 121],
    ["--request-id", "one", "--close", "--detail", "no"],
    ["--request-id", "one", "--question", "Hi", "--file", "relative"],
    ["--request-id", "one", "--question", "Hi", "--token-file", "/x"],
])
def test_usage_errors(tmp_path, arguments):
    home, tool, _ = _install(tmp_path, "http://127.0.0.1:9/mcp", tmp_path / "project")
    assert _run(tmp_path, home, tool, *arguments, AGENT_NAME="Example").returncode == 2


def test_installer_ships_the_helper():
    installer = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert 'cp "$REPO_ROOT/bin/agentstack-sticker" "$BIN_DIR/agentstack-sticker"' in installer
    assert '"$BIN_DIR/agentstack-sticker" ' in installer
    assert os.access(ROOT / "bin" / "agentstack-sticker", os.X_OK)
