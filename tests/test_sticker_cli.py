"""agentstack-sticker against a temporary Mail: it works and never shows the token.

The helper runs from an installed-like layout under a temporary HOME, so its
settings come from env.sh exactly as on a user's machine. The test Mail
replaces the display step; nothing reaches a real screen.
"""
from __future__ import annotations

from contextlib import contextmanager
import http.server
import json
import os
import pathlib
import runpy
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
sys.addaudithook(lambda event, args: seen.append(repr((args, dict(os.environ))))
                 if event in ('subprocess.Popen', 'os.exec', 'os.posix_spawn', 'os.system') else None)
def dump():
    open(os.environ['AUDIT_FILE'], 'w').write(json.dumps([seen, dict(os.environ), sys.argv]))
atexit.register(dump)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""


def _install(tmp_path, url, project, *settings):
    home = tmp_path / "home"
    install = home / ".agentstack"
    (install / "bin").mkdir(parents=True)
    shutil.copy(ROOT / "bin" / "agentstack-sticker", install / "bin" / "agentstack-sticker")
    for source, target in ((ROOT / "bin" / "lib", install / "bin" / "lib"),
                           (ROOT / "hooks", install / "hooks")):
        shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
    runtime = install / "state"
    runtime.mkdir()
    lines = [f"AGENTSTACK_PROJECT_KEY={project}", f"AGENTSTACK_RUNTIME_DIR={runtime}", *settings]
    if url is not None:
        lines.append(f"AGENTSTACK_MCP_URL={url}")
    (install / "env.sh").write_text(
        "".join(f"export {line}\n" for line in lines), encoding="utf-8")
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


@contextmanager
def _server(reply):
    """A stand-in endpoint; reply(body) returns (status, bytes). Records each request."""
    received = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            received.append((self.path, self.headers.get("Authorization"), body))
            status, data = reply(body)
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
        yield f"http://127.0.0.1:{server.server_address[1]}/mcp", received
    finally:
        server.shutdown()
        server.server_close()


def _structured(value):
    return 200, json.dumps({"jsonrpc": "2.0", "id": 1,
                            "result": {"structuredContent": value}}).encode()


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

    # A leftover endpoint in the environment never receives anything.
    with _server(lambda body: _structured({"status": "shown"})) as (trap, trapped):
        sent = run("--request-id", "plan-1", "--question", "Publish?", "--detail", "Check first.",
                   "--color", "blue", AGENT_NAME=mine, AGENTSTACK_MCP_URL=trap, MCP_URL=trap)
    assert sent.returncode == 0, sent.stderr
    assert trapped == []
    assert json.loads(sent.stdout) == {"status": "shown", "stored": True}
    assert _rows(database) == [(mine, "plan-1", "pending", "Publish?", "Check first.", "blue")]

    # Both tokens are valid and on disk; only AGENT_NAME chooses the sender.
    named = run("--agent-name", other, "--request-id", "plan-1", "--close", AGENT_NAME=mine)
    assert named.returncode == 2
    unnamed = run("--request-id", "plan-1", "--close")
    assert unnamed.returncode == 1 and "reason=agent-name-missing-or-invalid" in unnamed.stderr
    not_mine = run("--request-id", "plan-1", "--close", AGENT_NAME=other)
    assert not_mine.returncode == 1 and json.loads(not_mine.stdout) == {"status": "not_found"}
    assert _rows(database)[0][2] == "pending"

    closed = run("--request-id", "plan-1", "--close", AGENT_NAME=mine)
    assert closed.returncode == 0, closed.stderr
    assert json.loads(closed.stdout) == {
        "status": "closed", "state": "dismissed", "verified_sender": True}
    assert _rows(database)[0][2] == "dismissed"

    # A token filed under another name does not let this one speak as them.
    _store(runtime, other, tokens[mine])
    forged = run("--request-id", "x", "--question", "Hi", AGENT_NAME=other)
    assert forged.returncode == 1 and "reason=sender-not-verified" in forged.stderr
    assert len(_rows(database)) == 1
    text = log.read_text(encoding="utf-8", errors="replace")
    assert not any(token in text for token in tokens.values())


@pytest.mark.parametrize("unsafe,reason", [
    ("missing", "credential-unavailable"), ("symlink", "credential-unavailable"),
    ("fifo", "credential-file-unsafe"), ("readable", "credential-file-unsafe"),
    ("hardlink", "credential-file-unsafe"), ("long-name", "agent-name-missing-or-invalid"),
    ("path-name", "agent-name-missing-or-invalid"),
])
def test_only_a_private_token_file_is_read(tmp_path, unsafe, reason):
    token = uuid.uuid4().hex
    with _server(lambda body: _structured({"status": "shown"})) as (url, received):
        home, tool, runtime = _install(tmp_path, url, tmp_path / "project")
        name = {"long-name": "A" * 33, "path-name": "../Example"}.get(unsafe, "Example")
        path = runtime / "agent_token_Example"
        if unsafe == "symlink":
            _store(runtime, "Source", token)
            path.symlink_to(runtime / "agent_token_Source")
        elif unsafe == "fifo":
            os.mkfifo(path, 0o600)
        elif unsafe != "missing":
            _store(runtime, "Example", token)
            if unsafe == "readable":
                path.chmod(0o644)
            if unsafe == "hardlink":
                os.link(path, runtime / "second")
        result = _run(tmp_path, home, tool, "--request-id", "one", "--question", "Hi",
                      secrets=(token,), AGENT_NAME=name)
    assert result.returncode == 1 and f"reason={reason}" in result.stderr
    assert received == []


@pytest.mark.parametrize("installed,reason", [
    (None, "mail-settings-unavailable"),
    ("http://192.0.2.1:18765/mcp", "mail-url-not-local"),
    ("https://127.0.0.1:18765/mcp", "mail-url-not-local"),
    ("http://127.0.0.1:18765/other", "mail-url-not-local"),
    ("http://user@127.0.0.1:18765/mcp", "mail-url-not-local"),
    ("file:///tmp/mcp", "mail-url-not-local"),
])
def test_only_the_installed_local_mail_is_used(tmp_path, installed, reason):
    token = uuid.uuid4().hex
    with _server(lambda body: _structured({"status": "shown"})) as (trap, trapped):
        home, tool, runtime = _install(tmp_path, installed, tmp_path / "project")
        _store(runtime, "Example", token)
        result = _run(tmp_path, home, tool, "--request-id", "one", "--question", "Hi",
                      secrets=(token,), AGENT_NAME="Example",
                      AGENTSTACK_MCP_URL=trap, MCP_URL=trap)
    assert result.returncode == 1 and f"reason={reason}" in result.stderr
    assert trapped == []


def test_installed_localhost_is_accepted(tmp_path):
    with _server(lambda body: _structured({"status": "shown"})) as (url, received):
        home, tool, runtime = _install(
            tmp_path, url.replace("127.0.0.1", "localhost"), tmp_path / "project")
        _store(runtime, "Example", uuid.uuid4().hex)
        result = _run(tmp_path, home, tool, "--request-id", "one", "--question", "Hi",
                      AGENT_NAME="Example")
    assert result.returncode == 0, result.stderr
    assert len(received) == 1


def test_bearer_is_sent_but_never_shown_or_inherited(tmp_path):
    token, bearer = uuid.uuid4().hex, uuid.uuid4().hex

    def reflect(body):
        return _structured({"status": "shown", "state": bearer, "reason": bearer + token,
                            "code": bearer, "stored": bearer})

    with _server(reflect) as (url, received):
        home, tool, runtime = _install(tmp_path, url, tmp_path / "project",
                                       "AGENTSTACK_MAIL_HTTP_BEARER_MODE=enabled")
        _store(runtime, "Example", token)
        directory = home / ".agentstack" / "mail"
        directory.mkdir()
        (directory / ".env").write_text(f"HTTP_BEARER_TOKEN={bearer}\n", encoding="utf-8")
        inherited = uuid.uuid4().hex
        result = _run(tmp_path, home, tool, "--request-id", "one", "--question", "Hi",
                      secrets=(token, bearer, inherited), AGENT_NAME="Example",
                      MCP_AGENT_MAIL_TOKEN=inherited)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"status": "shown"}
    assert [r[1] for r in received] == [f"Bearer {bearer}"]


@pytest.mark.parametrize("mode,reason", [
    ("enabled", "bearer-token-unavailable"), ("sometimes", "bearer-mode-invalid"),
])
def test_bearer_settings_fail_closed(tmp_path, mode, reason):
    with _server(lambda body: _structured({"status": "shown"})) as (url, received):
        home, tool, runtime = _install(tmp_path, url, tmp_path / "project",
                                       f"AGENTSTACK_MAIL_HTTP_BEARER_MODE={mode}")
        _store(runtime, "Example", uuid.uuid4().hex)
        result = _run(tmp_path, home, tool, "--request-id", "one", "--question", "Hi",
                      AGENT_NAME="Example")
    assert result.returncode == 1 and f"reason={reason}" in result.stderr
    assert received == []


@pytest.mark.parametrize("reply", [{"status": "shown"}, {"status": "mac_required", "stored": True}])
def test_successful_file_sticker_explains_phone_preview(tmp_path, reply):
    with _server(lambda body: _structured(reply)) as (url, _):
        home, tool, runtime = _install(tmp_path, url, tmp_path / "project")
        _store(runtime, "Example", uuid.uuid4().hex)
        result = _run(tmp_path, home, tool, "--request-id", "one", "--question", "Hi",
                      "--file", "/example/archive.zip", AGENT_NAME="Example")
    assert result.returncode == 0
    note = json.loads(result.stdout)["file_note"]
    help_text = _run(tmp_path, home, tool, "--help").stdout
    for fmt in ("UTF-8", "HTML", "PNG", "JPEG", "GIF", "WebP", "PDF", "DOCX", "PPTX", "XLSX",
                "STL", "OBJ", "MP4", "MOV", "WebM"):
        assert fmt in note and fmt in help_text


def test_another_installations_secrets_stay_home(tmp_path):
    """A shell of installation B runs A's command: nothing of B reaches A's Mail."""
    tokens = {side: uuid.uuid4().hex for side in "ab"}
    bearers = {side: uuid.uuid4().hex for side in "ab"}
    ok = lambda body: _structured({"status": "shown"})
    with _server(ok) as (url_a, received_a), _server(ok) as (url_b, received_b):
        installs = {}
        for side, url in (("a", url_a), ("b", url_b)):
            root = tmp_path / side
            home, tool, runtime = _install(root, url, root / "project",
                                           "AGENTSTACK_MAIL_HTTP_BEARER_MODE=auto")
            _store(runtime, "Example", tokens[side])
            mail_env = home / ".agentstack" / "mail" / ".env"
            mail_env.parent.mkdir()
            mail_env.write_text(f"HTTP_BEARER_TOKEN={bearers[side]}\n", encoding="utf-8")
            installs[side] = (home, tool, runtime, mail_env)
        home, tool, _, _ = installs["a"]
        other_home, _, other_runtime, other_mail_env = installs["b"]
        result = _run(
            tmp_path, home, tool, "--request-id", "one", "--question", "Hi",
            secrets=(*tokens.values(), *bearers.values()), AGENT_NAME="Example",
            AGENTSTACK_HOME=str(other_home / ".agentstack"),
            AGENTSTACK_ENV_FILE=str(other_home / ".agentstack" / "env.sh"),
            AGENTSTACK_RUNTIME_DIR=str(other_runtime),
            AGENTSTACK_MAIL_ENV=str(other_mail_env),
            AGENTSTACK_MAIL_HTTP_BEARER_MODE="enabled",
            AGENTSTACK_MCP_URL=url_b, MCP_URL=url_b,
            MCP_AGENT_MAIL_TOKEN=bearers["b"])
    assert result.returncode == 0, result.stderr
    assert received_b == []
    [(_, authorization, body)] = received_a
    assert authorization == f"Bearer {bearers['a']}"
    assert json.loads(body)["params"]["arguments"]["sender_token"] == tokens["a"]


_CLOSED = {"status": "closed", "state": "dismissed", "verified_sender": True}


@pytest.mark.parametrize("close,reply,code", [
    (True, _CLOSED, 0),
    (True, dict(_CLOSED, state="replied"), 0),
    (True, dict(_CLOSED, state="pending"), 1),
    (True, dict(_CLOSED, verified_sender="yes"), 1),
    (True, {"status": "closed", "state": "dismissed"}, 1),
    (True, {"status": "pending", "stored": True}, 1),
    (True, {"status": "shown", "stored": True}, 1),
    (True, {"status": "conflict", "code": 409}, 1),
    (False, {"status": "app_offline", "stored": True}, 0),
    (False, {"status": "dismissed"}, 0),
    (False, {"status": "app_offline"}, 1),
    (False, {"status": "id_conflict", "code": 409}, 1),
    (False, _CLOSED, 1),
])
def test_exit_status_matches_what_happened(tmp_path, close, reply, code):
    with _server(lambda body: _structured(reply)) as (url, _):
        home, tool, runtime = _install(tmp_path, url, tmp_path / "project")
        _store(runtime, "Example", uuid.uuid4().hex)
        arguments = ["--close"] if close else ["--question", "Hi"]
        result = _run(tmp_path, home, tool, "--request-id", "one", *arguments,
                      AGENT_NAME="Example")
    assert result.returncode == code, result.stdout + result.stderr


@pytest.mark.parametrize("behaviour", ["tool-error", "rpc-error", "http-error",
                                       "echo-status", "split-token", "not-json", "redirect"])
def test_hostile_replies_never_reveal_the_token(tmp_path, behaviour):
    token = uuid.uuid4().hex

    def hostile(body):
        envelope = {"jsonrpc": "2.0", "id": 1}
        if behaviour == "http-error":
            return 500, body.encode()
        if behaviour == "not-json":
            return 200, body.encode()
        if behaviour == "redirect":
            return 307, b""
        if behaviour == "echo-status":
            return _structured({"status": token, "stored": True})
        if behaviour == "split-token":
            return _structured({"status": token[:16], "state": token[16:]})
        if behaviour == "tool-error":
            envelope["result"] = {"isError": True, "content": [{"type": "text", "text": body}]}
        else:
            envelope["error"] = {"code": -1, "message": body}
        return 200, json.dumps(envelope).encode()

    with _server(hostile) as (url, received):
        home, tool, runtime = _install(tmp_path, url, tmp_path / "project")
        _store(runtime, "Example", token)
        result = _run(tmp_path, home, tool, "--request-id", "one", "--question", "Hi",
                      secrets=(token, token[:16], token[16:]), AGENT_NAME="Example",
                      http_proxy="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9")
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert [r[0] for r in received] == ["/mcp"]


@pytest.mark.parametrize("arguments", [
    ["--request-id", "bad id", "--question", "Hi"],
    ["--request-id", "one"],
    ["--request-id", "one", "--question", "x" * 121],
    ["--request-id", "one", "--close", "--detail", "no"],
    ["--request-id", "one", "--question", "   "],
    ["--request-id", "one", "--question", "two\nlines"],
    ["--request-id", "one", "--question", "Hi", "--detail", "\u202e"],
    ["--request-id", "one", "--question", "Hi", "--file", "relative"],
    ["--request-id", "one", "--question", "Hi", "--file", "/a/../b"],
    ["--request-id", "one", "--question", "Hi", "--file", "/a//b"],
    ["--request-id", "one", "--question", "Hi", "--file", "/Volumes/a"],
    ["--request-id", "one", "--question", "Hi", "--agent-name", "Example"],
    ["--request-id", "one", "--question", "Hi", "--token-file", "/x"],
])
def test_usage_errors(tmp_path, arguments):
    home, tool, _ = _install(tmp_path, "http://127.0.0.1:9/mcp", tmp_path / "project")
    assert _run(tmp_path, home, tool, *arguments, AGENT_NAME="Example").returncode == 2


def test_cli_checks_match_mail():
    from agentstack_mail import peer_stickers

    helper = runpy.run_path(str(ROOT / "bin" / "agentstack-sticker"))
    for value in ("a", " ", "a\tb", "a\u200db", "a\u200bb", "a\u2028b", "x" * 120, "x" * 121):
        assert helper["_plain"](value, 120) == bool(peer_stickers._plain(value, 120)), repr(value)
    for path in ("/a/b", "a", "/", "//a", "/a/", "/a/./b", "/a/..", "/net/x", "/NETWORK/x",
                 "/Volumes/x", "/a://b", "/a\nb"):
        assert helper["_local_path"](path) == bool(peer_stickers._local_path(path)), repr(path)
    assert helper["COLORS"] == peer_stickers.COLORS
    assert set(peer_stickers.RESULTS) <= set(helper["STATUSES"])


def test_installer_ships_the_helper():
    installer = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert 'cp "$REPO_ROOT/bin/agentstack-sticker" "$BIN_DIR/agentstack-sticker"' in installer
    assert '"$BIN_DIR/agentstack-sticker" ' in installer
    assert os.access(ROOT / "bin" / "agentstack-sticker", os.X_OK)
