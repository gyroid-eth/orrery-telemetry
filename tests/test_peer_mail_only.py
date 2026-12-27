"""A computer joined as Mail only: Mail works both ways, everything else is refused here."""

from __future__ import annotations

import http.client
import json
import ssl
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

from agentstack_mail import peer_mail, peer_mail_cli, peer_mail_pair as pm, voice_relay
from agentstack_mail.peer_mail import MAIL_ONLY_NOTE, PeerMailRuntime
from test_mail_watcher_recovery_scan import WATCHER, _function
from test_peer_mail import _peer_client, _start_pair, peer_dashboards  # noqa: F401
from test_peer_mail_pair import _free_port, _join, _pair, nodes  # noqa: F401

# Every path a joined computer can reach past Mail. A new one fails here until
# someone decides what a Mail only computer gets from it.
REFUSED_GET = {
    "/api/model-inventory",
    "/api/machine-resources", "/api/edge-messages", "/view/history", "/view/mail", "/view/stickers",
    "/view/message", "/view/conversation", "/view/conversation/preview", "/view/conversation/diff",
    "/view/conversation/detail", "/view/conversation/document-media", "/view/terminal", "/view/portrait",
    "/reader-pane", "/view/spawn", "/view/spawn/dirs", "/view/spawn/dir-search", "/view/spawn/status",
}
REFUSED_POST = {
    "/api/agent-role", "/api/machine-resources/browsers/close", "/api/model-control", "/view/conversation/document",
    "/view/conversation/image-region",
    "/view/conversation/path", "/view/conversation/find", "/view/find", "/view/terminal/targets", "/view/terminal/preview", "/view/terminal/prepare",
    "/view/terminal/commit", "/view/terminal/cancel", "/view/terminal/status", "/view/terminal/image",
    "/view/terminal/file", "/view/terminal/keys", "/view/terminal/interrupt", "/view/terminal/steer",
    "/view/terminal/queue", "/view/terminal/approve", "/view/terminal/answer", "/view/terminal/escape",
    "/view/terminal/session", "/view/stickers/reply", "/view/stickers/dismiss", "/view/spawn",
}
REFUSED_VOICE = {"/voice/ws", "/voice/status"}
PRIVATE_ROW = {
    "id": 7, "name": "Worker", "program": "codex", "running": True, "presence_observed": True,
    "model": "secret-model", "role": "secret-role", "task": "secret-task", "cwd": "/secret/cwd",
    "transcript_path": "/secret/log", "annot": {"role": "secret-annot"}, "history_session_id": "secret-session",
    "field_added_later": "secret-later",
}


def test_every_relay_path_has_a_decided_level():
    from dashboard import mobile_relay, server
    assert server._PEER_RELAY_ALLOWED_GET_PATHS == REFUSED_GET
    assert server._PEER_RELAY_ALLOWED_POST_PATHS == REFUSED_POST
    assert mobile_relay.PEER_RELAY_ALLOWED_GET_PATHS <= REFUSED_GET
    assert mobile_relay.PEER_RELAY_ALLOWED_POST_PATHS <= REFUSED_POST
    assert "/api/model-control" in mobile_relay.PEER_RELAY_ALLOWED_POST_PATHS
    assert "/api/model-inventory" in mobile_relay.PEER_RELAY_ALLOWED_GET_PATHS
    assert peer_mail.RELAY_ALLOWED_GET_PATHS == REFUSED_GET
    assert peer_mail.RELAY_ALLOWED_POST_PATHS == REFUSED_POST
    assert set(voice_relay.PATHS) == REFUSED_VOICE


def _set(node, value, label="peer-a"):
    path = node.root / "peer-mail.json"
    data = json.loads(path.read_text())
    data["peers"][label].pop("access", None)
    if value is not ...:
        data["peers"][label]["access"] = value
    pm._write_atomic(path, pm._config_bytes(data))


def _request(src, dst, method, path, body=None, headers=None):
    ctx = ssl.create_default_context(cafile=str(dst.cert_path))
    ctx.load_cert_chain(src.cert_path, src.key_path)
    conn = http.client.HTTPSConnection("127.0.0.1", dst.https_port, context=ctx, timeout=20)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        raw = response.read()
        return response.status, json.loads(raw) if raw else {}
    finally:
        conn.close()


@pytest.fixture(scope="module")
def pair(tmp_path_factory, peer_dashboards):  # noqa: F811
    with contextmanager(_start_pair)(tmp_path_factory, peer_dashboards) as (a, b):
        b.roster[:] = [dict(PRIVATE_ROW)]
        yield a, b


@pytest.fixture(scope="module", autouse=True)
def _allow_stickers():
    """Start peer-b with peer-a allowed to show stickers, so only the level can refuse them."""
    import test_peer_mail

    start = test_peer_mail._start_mail_node

    def allowed(root, **kwargs):
        if kwargs["label"] == "peer-b":
            path = root / "peer-mail.json"
            path.write_text(json.dumps({**json.loads(path.read_text()), "sticker_sources": ["peer-a"]}))
        return start(root, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(test_peer_mail, "_start_mail_node", allowed)
        yield


def _all_requests():
    for path in sorted(REFUSED_GET):
        yield "GET", "/v1/relay" + path, None, {}
        yield "HEAD", "/v1/relay" + path, None, {}
    for path in sorted(REFUSED_POST):
        yield "POST", "/v1/relay" + path, b"{}", {"Content-Type": "application/json"}
    for path in sorted(REFUSED_VOICE):
        yield "GET", "/v1/relay" + path, None, {
            "Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Key": "A" * 21 + "A==",
            "Sec-WebSocket-Version": "13", "Sec-WebSocket-Protocol": voice_relay.PROTOCOL, "X-Orrery-Voice": "1"}
    yield "POST", "/v1/spawn-child", b"{}", {"Content-Type": "application/json"}


@pytest.mark.parametrize("value", ["mail", "operate", None, True])
def test_mail_only_refuses_every_operation(pair, value):
    a, b = pair
    _set(b, value)
    for method, path, body, headers in _all_requests():
        status, answer = _request(a, b, method, path, body, headers)
        assert status == 403, (method, path)
        if method != "HEAD":
            assert answer["error"] == "mail_only" and answer["reason"], (method, path)


@pytest.mark.parametrize("value", [..., "full"])
def test_full_access_is_unchanged(pair, value):
    a, b = pair
    _set(b, value)
    for method, path, body, headers in _all_requests():
        assert _request(a, b, method, path, body, headers)[1].get("error") != "mail_only", (method, path)
    status, roster = _request(a, b, "GET", "/v1/agents")
    assert status == 200 and roster["agents"][0]["cwd"] == "/secret/cwd"


def test_a_large_refused_body_still_gets_the_reason(pair):
    a, b = pair
    _set(b, "mail")
    status, answer = _request(a, b, "POST", "/v1/relay/view/terminal/image", b"x" * 3_000_000)
    assert (status, answer["error"]) == (403, "mail_only")


def test_mail_only_roster_names_agents_and_nothing_else(pair):
    a, b = pair
    _set(b, "mail")
    status, roster = _request(a, b, "GET", "/v1/agents")
    assert status == 200
    assert "secret" not in json.dumps(roster)
    assert roster["agents"] == [
        {"id": "7", "name": "Worker", "program": "codex", "running": True, "presence_observed": True}]
    assert roster["peer_edges"] == roster["local_edges"] == [] and roster["roster_observed"] is True
    assert not {key for key in roster if "sticker" in key}


def test_the_other_dashboard_reads_the_short_row():
    from dashboard import server

    row = peer_mail._mail_only_roster({"agents": [PRIVATE_ROW]})["agents"][0]
    machine = dict(id="m", name="peer-b", slug="peer-b", glyph="", glyph_id="", pattern_id="", peer_id="peer-b",
                   mail_instance_id="0" * 32, connection={})
    entry = server._format_peer_snapshot_agent(row, machine, is_local=False, directory_stale=False)
    assert (entry["name"], entry["agent_id"], entry["running"], entry["program"]) == ("Worker", "7", True, "codex")
    assert entry["role"] == "" and entry["allowed_actions"] == ["mail_open", "mail_send"]


def test_mail_only_still_exchanges_mail_with_a_note(pair):
    a, b = pair
    _set(b, "mail")
    alice = a.register("Alice")
    b.register("Bob", program="codex-cli")
    status, found = _request(a, b, "GET", "/v1/recipient?name=Bob")
    assert status == 200, found

    def send(subject):
        sent = a.call("send_message", {
            "project_key": a.project_key, "sender_name": "Alice", "sender_token": alice["registration_token"],
            "to": ["Bob@peer-b"], "subject": subject, "body_md": f"{MAIL_ONLY_NOTE} my own words"})
        assert "Delivered" in json.dumps(sent)
        inbox = b.call("fetch_inbox", {"project_key": b.project_key, "agent_name": "Bob", "include_bodies": True})
        return next(item for item in inbox if item["subject"] == subject)

    before = set(b.signals_for("Bob"))
    client = _peer_client(a, b)
    client.deliver("peer-b", {"delivery_id": str(uuid.uuid4()), "sender_name": "Alice", "recipient_name": "Bob",
                              "subject": "hello", "body_md": "hi"})
    deadline = time.monotonic() + 10
    while not (new := set(b.signals_for("Bob")) - before) and time.monotonic() < deadline:
        time.sleep(0.05)
    message = json.loads(new.pop().read_text())["message"]
    assert message["peer_note"] == MAIL_ONLY_NOTE and message["subject"] == "hello"

    item = send("limited")
    assert item["peer_note"] == MAIL_ONLY_NOTE and item["from"] == "Alice@peer-a"
    b.call("reply_message", {"project_key": b.project_key, "message_id": item["id"], "sender_name": "Bob",
                             "body_md": "answer"})
    replies = a.call("fetch_inbox", {"project_key": a.project_key, "agent_name": "Alice", "include_bodies": True})
    reply = next(item for item in replies if item["body_md"] == "answer")
    assert reply["from"] == "Bob@peer-b" and "peer_note" not in reply  # A gave B full access

    _set(b, ...)
    assert "peer_note" not in send("full")


def _runtime(path):
    runtime = object.__new__(PeerMailRuntime)
    runtime._config_path = path
    return runtime


@pytest.mark.parametrize("text", ["", "{", "[]", "{}", '{"peers":[]}', '{"peers":{"x":"full"}}',
                                  '{"peers":{"y":{}}}', '{"peers":{"x":{"access":null}}}', "[" * 100_000])
def test_an_unclear_setting_is_mail_only(tmp_path, text):
    path = tmp_path / "peer-mail.json"
    assert _runtime(path).peer_access("x") == "mail"
    path.write_text(text)
    assert _runtime(path).peer_access("x") == "mail"


@pytest.mark.parametrize("snippet,truncated,marker", [
    ("text", False, f". Body (complete; no inbox fetch needed): {MAIL_ONLY_NOTE} text "),
    ("text", True, f". Body preview: {MAIL_ONLY_NOTE} text ... Call the ORRERY Mail fetch_inbox tool to read the rest."),
    ("", False, ". Please call the ORRERY Mail fetch_inbox tool to read it."),
])
def test_the_note_opens_the_body_and_leaves_the_subject_alone(tmp_path, snippet, truncated, marker):
    source = WATCHER.read_text(encoding="utf-8")
    signal = tmp_path / "7.signal"
    signal.write_text(json.dumps({"message": {
        "id": 7, "from": "Alice@peer-a", "subject": "s" * 100, "importance": "normal",
        "body_snippet": snippet, "body_truncated": truncated, "peer_note": MAIL_ONLY_NOTE}}))
    script = _function(source, "read_signal_meta") + _function(source, "deliver_worker") + r'''
set -euo pipefail
STATE_FILE="$1/state.json"; STATE_DIR="$1"; TMPDIR="$1"; PROBE="$1"
NOTIFICATION_KEY_HELPER="$2"; PERSISTENT_DELIVER="$1/none"; TMUX_TIMEOUT=5
run_to() { shift; "$@"; }
release_delivery_lease() { :; }
state_mark_result() { :; }
log() { :; }
tmux() {
    case "$1" in
        list-sessions) echo ProbeAgent ;;
        capture-pane) echo 'Claude Code' ;;
        display-message) printf '300|$1|ProbeAgent|1700000000|%%1|400\n' ;;
        submit-input) cp "$3" "$PROBE/notice.txt" ;;
    esac
}
{ read -r _; read -r id; read -r from; IFS= read -r subject; read -r importance; read -r _
  IFS= read -r body; read -r cut; } < <(read_signal_meta "$1/7.signal")
deliver_worker "$1/7.signal" ProbeAgent "$id" "$from" "$subject" "$importance" 0 "$body" "$cut"
'''
    helper = next(WATCHER.parents[1].rglob("notification_key.py"))
    subprocess.run(["/bin/bash", "-c", script, "fixture", str(tmp_path), str(helper)], check=True, timeout=15)
    assert (tmp_path / "notice.txt").read_text() == (
        "ORRERY Mail notification: message #7 from Alice@peer-a [normal]: " + "s" * 80 + marker)


def test_a_narrow_composer_never_cuts_the_note():
    from bin.lib import pane_submission

    text = ("ORRERY Mail notification: message #7 from Alice@peer-a [normal]: hello"
            f". Body (complete; no inbox fetch needed): {MAIL_ONLY_NOTE} " + "b" * 900)
    shapes = pane_submission._claude_notice_variants(text)
    assert len(shapes) > 4
    for shape in shapes:
        # A shape without the body leaves only fetch_inbox, which carries peer_note.
        assert f": {MAIL_ONLY_NOTE} b" in shape or shape.endswith("Please call the ORRERY Mail fetch_inbox tool to read it.")


def test_mail_only_refuses_stickers_even_from_an_allowed_source(pair):
    from agentstack_mail import peer_stickers, sticker_sync

    a, b = pair
    client = _peer_client(a, b)
    check = {"kind": sticker_sync.KIND, "action": "check"}
    _set(b, "mail")
    # `disabled` alone also means "not in sticker_sources", so open that first.
    assert client.deliver("peer-b", peer_stickers.PROBE) == {"status": "disabled"}
    assert client.deliver("peer-b", check) == {"code": 403}
    _set(b, ...)
    assert client.deliver("peer-b", peer_stickers.PROBE) != {"status": "disabled"}
    assert client.deliver("peer-b", check) != {"code": 403}


def test_the_level_belongs_to_this_computer_and_survives_joining_again(nodes, capsys):  # noqa: F811
    a, b, use = nodes
    _pair(a, use, label="mac", port=_free_port())
    code = _pair(b, use, label="wsl", port=_free_port())["code"]
    assert _join(a, use, code, restart=False)["access"] == "full"
    assert "access" not in a.data()["peers"]["wsl"]

    def cli(*argv):
        code = peer_mail_cli.main([*argv, "--config", a.config])
        return code, capsys.readouterr()

    restarts = a.restarts()
    status, out = cli("access", "WSL", "mail")
    assert status == 0 and "wsl now has Mail only to this computer." in out.out
    assert a.data()["peers"]["wsl"]["access"] == "mail" and a.restarts() == restarts
    assert "Mail only" in cli("status", "--no-check")[1].out
    assert _join(a, use, code, restart=False)["changed"] is False

    renewed = _pair(b, use, renew=True, restart=False)["code"]
    assert _join(a, use, renewed, restart=False)["access"] == "mail"
    renamed = _pair(b, use, label="win", restart=False)["code"]
    assert _join(a, use, renamed, restart=False)["access"] == "mail"
    assert a.data()["peers"]["win"]["access"] == "mail"

    assert _join(a, use, renamed, restart=False, access="full")["access"] == "full"
    status, out = cli("join", renamed, "--access", "mail", "--yes", "--no-restart", "--wait", "0")
    assert "win has Mail only to this computer. For Full access:" in out.out
    assert a.data()["peers"]["win"]["access"] == "mail"
    assert cli("access", "win", "full")[0] == 0 and "access" not in a.data()["peers"]["win"]
    assert "Full access" in cli("status", "--no-check")[1].out

    status, out = cli("access", "other", "mail")
    assert status == 1 and "Joined computers: win" in out.err


def test_an_unknown_level_is_not_raised_by_joining_again(nodes):  # noqa: F811
    a, b, use = nodes
    _pair(a, use, label="mac", port=_free_port())
    code = _pair(b, use, label="wsl", port=_free_port())["code"]
    _join(a, use, code, restart=False)
    data = a.data()
    data["peers"]["wsl"]["access"] = "from-a-newer-version"
    Path(a.config).write_text(json.dumps(data))
    assert _join(a, use, code, restart=False)["access"] == "mail"
