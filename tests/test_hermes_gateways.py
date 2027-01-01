"""A Hermes gateway outside tmux is one resident agent on the roster and graph."""
from datetime import datetime, timezone
import json
import os
import sqlite3
import threading
import time

import pytest

import dashboard.server as server
from dashboard import hermes_gateways, mobile_projection
from mobile_reader_browser import phone  # noqa: F401
from test_dot_dashboard import dot_runtime  # noqa: F401

PROGRAMS = {"Gateway": "hermes", "HermesChild": "hermes", "ClaudeChild": "claude-code",
            "CodexChild": "codex-cli", "GeminiChild": "antigravity", "DshChild": "dsh"}


def stamp(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


@pytest.fixture
def gateway(dot_runtime, tmp_path, monkeypatch):
    _, database = dot_runtime
    with sqlite3.connect(database) as con:
        con.executemany("INSERT INTO agents VALUES (?, 1, ?, 'fixture-model', ?, '', datetime('now'), datetime('now'), NULL)",
                        [(n, name, program) for n, (name, program) in enumerate(PROGRAMS.items(), 2)])
    home = tmp_path / "hermes-home"
    home.mkdir()
    settings = tmp_path / "gateways.json"
    clock = [time.time()]
    monkeypatch.setattr(server, "_HERMES_GATEWAYS", hermes_gateways.Gateways(str(settings), lambda: clock[0]))
    monkeypatch.setattr(server, "_raw_graph", lambda **_kw: {"nodes": [
        {"name": name, "program": program, "model": "fixture-model", "last_active": 1, "_mail_agent_id": n, "retired": False}
        for n, (name, program) in enumerate(PROGRAMS.items(), 2)], "edges": [], "spawn": []})

    class Fixture:
        path = home / "gateway_state.json"

        def write(self, state="running", *, at=None, active=0, telegram="connected"):
            self.path.write_text(json.dumps({
                "gateway_state": state, "active_agents": active, "updated_at": stamp(clock[0] if at is None else at),
                "platforms": {"telegram": {"state": telegram}}}))

        def configure(self, name="Gateway", **wake):
            settings.write_text(json.dumps({name: {"home": str(home), **wake} if wake else str(home)}))
            server._HERMES_GATEWAYS.scan()

        def rows(self, name="Gateway"):
            deck = next(row for row in server.build_agents(history_days=None) if row["name"] == name)
            net = next((row for row in server.graph_payload(1, False)["nodes"] if row["name"] == name), None)
            return deck, net
    result = Fixture()
    result.clock, result.settings = clock, settings
    return result


@pytest.mark.parametrize("written, running, act, state", [
    (dict(), True, "wait", "run"),
    (dict(active=2), True, "work", "run"),
    (dict(state="starting"), True, "wait", "run"),
    (dict(state="stopped"), False, None, "gone"),
    (dict(state="startup_failed"), False, None, "gone"),
    # A killed gateway cannot write "stopped"; only the age of its file tells.
    (dict(at=time.time() - 400), False, None, "gone"),
])
def test_roster_graph_and_phone_agree(gateway, written, running, act, state):
    gateway.write(**written)
    gateway.configure()
    deck, net = gateway.rows()
    for row in (deck, net):
        assert (row["running"], row["act_state"]) == (running, act)
        assert row["terminal"] is False
        assert (row["lifecycle"], row["interaction"]) == ("persistent", "headless")
    assert (deck["category"], net["state"]) == ("agent", state)
    phone = mobile_projection.project_agent(net)
    assert (phone["state"], phone["terminal"]) == (state, False)
    looked_up = server.lookup_agent("Gateway")
    assert (looked_up["running"], looked_up["terminal"]) == (running, False)


def test_wake_settings_do_not_change_the_roster(gateway):
    gateway.write()
    gateway.configure(wake_url="http://127.0.0.1:1/webhooks/mail", key_file="/nowhere")
    assert gateway.rows()[0]["running"] is True


def test_a_lost_platform_is_named_with_the_existing_stalled_mark(gateway):
    gateway.write(telegram="retrying")
    gateway.configure()
    for row in gateway.rows():
        assert (row["running"], row["act_state"], row["stall_reason"]) == (True, "stalled", "telegram: retrying")


@pytest.mark.parametrize("content", [None, "{", "[]", '{"updated_at": 5}'])
def test_an_unreadable_file_is_unknown_not_running_or_stopped(gateway, content):
    if content is not None:
        gateway.path.write_text(content)
    gateway.configure()
    deck, net = gateway.rows()
    assert (deck["running"], net["running"], net["state"]) == (None, None, "unknown")
    assert mobile_projection.project_agent(net)["state"] == "unknown"


def test_a_hung_disk_never_holds_the_roster_and_becomes_unknown(gateway):
    gateway.write()
    gateway.configure()
    gateway.path.unlink()
    os.mkfifo(gateway.path)  # open() blocks until a writer appears
    reader = threading.Thread(target=server._HERMES_GATEWAYS.scan, daemon=True)
    reader.start()
    try:
        started = time.monotonic()
        assert gateway.rows()[0]["running"] is True
        gateway.clock[0] += hermes_gateways.STALE_SECONDS + 1
        assert gateway.rows()[0]["running"] is None
        assert time.monotonic() - started < 5
        assert reader.is_alive()
    finally:
        with open(gateway.path, "w") as stream:
            stream.write("{}")
        reader.join(5)
    assert not reader.is_alive()


def test_other_agents_look_the_same_with_and_without_a_gateway(gateway):
    volatile = {"last_active_rel", "observed_active"}

    def others():
        return {name: [{k: v for k, v in row.items() if k not in volatile} for row in
                       (next(r for r in server.build_agents(history_days=None) if r["name"] == name),
                        next(r for r in server.graph_payload(1, True)["nodes"] if r["name"] == name))]
                for name in PROGRAMS if name != "Gateway"}
    before = others()
    gateway.write()
    gateway.configure()
    assert others() == before
    # A name set by mistake for another harness, or one with a terminal, is left alone.
    gateway.configure("ClaudeChild")
    assert others() == before


def test_removing_the_setting_removes_the_resident_and_half_written_settings_do_not(gateway):
    gateway.write()
    gateway.configure()
    gateway.settings.write_text('{"Gate')
    server._HERMES_GATEWAYS.scan()
    assert gateway.rows()[0]["running"] is True
    gateway.settings.unlink()
    server._HERMES_GATEWAYS.scan()
    deck, _ = gateway.rows()
    assert (deck["category"], deck["running"], "terminal" in deck) == ("gone", False, False)


@pytest.mark.parametrize("written", [dict(), dict(state="stopped"), None])
def test_exit_and_retire_refuse_without_touching_tmux(gateway, monkeypatch, written):
    if written is not None:
        gateway.write(**written)
    gateway.configure()

    def unexpected(*_args, **_kwargs):
        raise AssertionError("tmux touched")
    monkeypatch.setattr(server, "_has_session", lambda _name: False)
    monkeypatch.setattr(server, "_tmux", unexpected)
    monkeypatch.setattr(server, "_tmux_run", unexpected)
    assert server.do_exit("Gateway")["ok"] is False
    assert server.do_kill("Gateway")["ok"] is False


def test_nothing_is_written_to_the_hermes_home(gateway):
    gateway.write()
    home = gateway.path.parent
    os.chmod(home, 0o500)
    try:
        before = {p.name: p.stat().st_mtime_ns for p in home.iterdir()}
        gateway.configure()
        gateway.rows()
        assert {p.name: p.stat().st_mtime_ns for p in home.iterdir()} == before
    finally:
        os.chmod(home, 0o700)


def test_the_phone_opens_a_resident_as_conversation_only(phone):
    _, js, wait, state = phone
    for terminal in (False, None):
        row = dict(state["snapshot"]["agents"][0], **({} if terminal is None else {"terminal": terminal}))
        js("OrreryMobileTerminal.close();OrreryMobileProfile.agent=()=>(" + json.dumps(row) + ");"
           "OrreryMobileTerminal.open('SampleAgent',null,'terminal')")
        shown = "Boolean(document.querySelector('#terminal-sheet [aria-label=\"Terminal\"]')?.getClientRects().length)"
        if terminal is False:
            wait("document.querySelector('[data-id=question]')!==null")
            js("document.querySelector('#terminal-sheet .reader-more').click()")
            wait("!!document.querySelector('#reader-tools:popover-open')")
            assert js(shown) is False
            assert js("document.querySelector('#terminal-sheet #terminal-text')") is None
            assert "Refresh panes" not in js("document.querySelector('#terminal-sheet').innerText")
        else:
            wait("!!document.querySelector('#terminal-text')")
            js("document.querySelector('#terminal-sheet .reader-more').click()")
            wait(shown + "&&document.querySelector('#terminal-text')!==null")
            assert js("document.querySelector('#terminal-sheet [data-tab=terminal]').ariaPressed==='true'")
