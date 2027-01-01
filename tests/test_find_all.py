"""Searching every conversation for the Reader, over made-up records of the five harnesses."""
import http.client
import json
import os
from pathlib import Path
import socket
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

from dashboard import find_all, server
from test_orrery_find import at, claude, codex, five, home, write  # noqa: F401

PLACES = {"ClaudeOne": ".claude/projects/-work/one.jsonl", "CodexOne": ".codex/sessions/2026/12/01/rollout-a.jsonl",
          "AgyOne": ".gemini/antigravity-cli/brain/x/.system_generated/logs/transcript_full.jsonl"}


@pytest.fixture
def machine(home, monkeypatch):  # noqa: F811
    five(home)
    session = json.dumps({"type": "session", "version": 4, "id": "dsh-session"}) + "\n"
    write(home / ".agentstack/runtime/native/dsh/DshTwo/sessions/w/s/session.v4.jsonl.zstd", [session.encode(), {
        "type": "user/message", "time": 1796119200000, "data": {"content": "付箋を頼む"}}])
    for name, path in PLACES.items():
        folder = home / ".agentstack/runtime/session_index"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.json").write_text(json.dumps({"agent_name": name, "transcript_path": str(home / path)}))
    for key in list(os.environ):
        if key.startswith(("AGENTSTACK_", "CLAUDE_", "CODEX_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(find_all, "COMMAND", home / ".agentstack/bin/orrery-find")
    find_all._rows.clear()
    return home


@pytest.fixture
def ask(machine, monkeypatch):
    live = {"ClaudeOne": {os.path.realpath(machine / PLACES["ClaudeOne"])}}
    monkeypatch.setattr(server, "_held_transcripts", lambda name: live.get(name, set()))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def request(method, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=20)
        connection.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    request.port = httpd.server_port
    yield request
    httpd.shutdown()
    httpd.server_close()


def test_search_all_keeps_bounded_context_for_masking(ask, machine):
    middle = '/home/mira/reports Orchid Flower 余白'
    write(machine / PLACES['ClaudeOne'], [claude('文' * 900 + middle + '本' * 900)])
    status, found = ask('POST', '/api/find', {'words': '余白'})
    assert status == 200
    hit = next(h for h in found['hits'] if h['agent'] == 'ClaudeOne')
    assert len(hit['excerpt']) == 754 and hit['excerpt'].index('余白') == 283
    assert middle in hit['excerpt']


def test_every_harness_is_searched_and_each_hit_opens_its_record(ask, machine):
    status, found = ask("POST", "/api/find", {"words": "付箋"})
    assert status == 200 and found["next"] is None and found["unread"] == 0
    said = {hit["agent"]: hit for hit in found["hits"]}
    assert set(said) == {"ClaudeOne", "CodexOne", "AgyOne", "DshOne", "DshTwo", "HermesOne"}
    assert [name for name, hit in said.items() if hit["live"]] == ["ClaudeOne"]
    assert found["unnamed"] == 1  # The compressed Codex record has no agent.
    assert str(machine) not in json.dumps(found)
    for name, program in dict(ClaudeOne="claude", CodexOne="codex", AgyOne="antigravity", DshTwo="dsh", HermesOne="hermes").items():
        key = said[name]["record"]
        status, body = ask("GET", f"/api/agents/{key}/history-binding")
        row = body["agent"]
        assert (status, row["name"], row["record_agent"], row["program"], row["history_binding"]) == (200, key, name, program, "bound")
        assert Path(row["transcript_path"]).is_file()
        assert row["history_session_id"] == dict(ClaudeOne="one", CodexOne="rollout-a", AgyOne="x", DshTwo="dsh-session", HermesOne="s1")[name]


def test_only_words_said_come_back_and_keys_stay_hidden(ask, machine):
    write(machine / PLACES["ClaudeOne"], [claude("付箋 token=abcdef123456 です"), claude("<task-notification>付箋</task-notification>")])
    found = ask("POST", "/api/find", {"words": "付箋"})[1]
    own = [hit for hit in found["hits"] if hit["agent"] == "ClaudeOne"]
    assert len(own) == 1 and "[hidden]" in own[0]["excerpt"] and "abcdef123456" not in json.dumps(found)
    assert not any("tool output" in hit["excerpt"] for hit in found["hits"])
    assert ask("POST", "/api/find", {"words": "付箋を hermes に"})[1]["hits"][0]["agent"] == "HermesOne"  # A phrase, as in the Reader.


@pytest.mark.parametrize("body", [{}, {"words": " "}, {"words": "x" * 201}, {"words": 3}, {"words": "x", "path": "/etc"},
                                  {"words": "x", "next": "--since"}])
def test_other_requests_are_refused(ask, body):
    assert ask("POST", "/api/find", body) == (400, {"ok": False, "error": "invalid_query"})


@pytest.mark.parametrize("key", ["record-c00000000", "record-c0000000", "record-..", "record-z12345678"])
def test_an_unknown_record_is_not_there(ask, key):
    assert ask("GET", f"/api/agents/{key}/history-binding")[0] == 404


def test_words_are_in_no_process_list_and_closing_the_request_stops_the_search(ask, machine, monkeypatch, tmp_path):
    slow = tmp_path / "slow.py"
    # Have the search inspect its own kernel argv while alive. Publish the
    # complete observation at once, before the client closes the request.
    slow.write_text("""import json, os, sys, time
from pathlib import Path
request = json.load(sys.stdin)
argv = os.fsdecode(Path('/proc/self/cmdline').read_bytes())
report = Path(__file__).with_suffix('.json')
pending = report.with_suffix('.tmp')
pending.write_text(json.dumps([os.getpid(), request, argv]))
pending.replace(report)
time.sleep(30)
""")
    monkeypatch.setattr(find_all, "COMMAND", slow)
    body = json.dumps({"words": "secretword"}).encode()
    with socket.create_connection(("127.0.0.1", ask.port)) as asker:
        asker.sendall(b"POST /api/find HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % (ask.port, len(body)) + body)
        deadline = time.monotonic() + 5
        report = slow.with_suffix(".json")
        while not report.exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)
        pid, request, argv = json.loads(report.read_text())
        assert request == json.loads(body)
        assert str(slow) in argv.split("\0")
        assert "secretword" not in argv
        assert Path(f"/proc/{pid}").exists()
    while Path(f"/proc/{pid}").exists():
        assert time.monotonic() < deadline + 5
        time.sleep(0.02)


def test_a_search_may_take_longer_than_one_look_at_the_asker(monkeypatch, tmp_path):
    slow = tmp_path / "slow-find"
    slow.write_text("import json, sys, time\nasked = json.load(sys.stdin)\ntime.sleep(.5)\nprint(json.dumps({'ok': True, 'said': asked['words']}))\n")
    monkeypatch.setattr(find_all, "COMMAND", slow)
    looks = []
    assert find_all._ask({"words": "余白" * 60000}, lambda: looks.append(1)) == {"ok": True, "said": "余白" * 60000}
    assert len(looks) > 1
