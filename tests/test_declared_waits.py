"""A declared wait belongs to one running session, and the feature is off by default."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from dashboard import server
from test_dashboard_help_map import demo_page  # noqa: F401


NAME = "FixtureWaiter"
WAIT = {"reason": "  Fixture CI run  ", "ttl_seconds": 600}
PANE = dict(name=NAME, session_id="$4", server_pid="52", created=1200, pane_pid=82,
            cmd="codex", title="", attached=False)
TREE = ({82: "zsh", 95: "codex", 96: "codex"}, {82: [95]})


@pytest.fixture
def store(monkeypatch, tmp_path):
    path = tmp_path / "declared-waits.json"
    monkeypatch.setattr(server, "DECLARED_WAITS_PATH", str(path))
    monkeypatch.setattr(server, "ANNOT_PATH", str(tmp_path / "annotations.json"))
    monkeypatch.setattr(server, "LEGACY_ANNOT_PATH", str(tmp_path / "legacy.json"))
    monkeypatch.setattr(server, "_ANNOT_CACHE", {"path": "", "version": None, "data": {}})
    monkeypatch.setattr(server, "_display_tmux_identity", lambda: None)  # never reuse a tmux read
    return path


@pytest.fixture
def host(store, monkeypatch):
    """One running agent whose terminal, process and registration a test can replace."""
    state = SimpleNamespace(sessions={NAME: PANE}, tree=TREE, mail={"program": "codex"},
                            births={82: "pane start", 95: "provider start", 96: "next start"})
    monkeypatch.setattr(server, "tmux_state", lambda: state.sessions)
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda **_: state.tree)
    monkeypatch.setattr(server, "_action_process_births", lambda pids, **_: {pid: state.births[pid] for pid in pids})
    monkeypatch.setattr(server, "_mail_agent_for", lambda name: state.mail)
    return state


@pytest.fixture
def graph(host, monkeypatch):
    """The sample agent's row in /api/graph. `host.act_state` is what its terminal shows."""
    host.act_state = "wait"
    node = {"name": NAME, "program": "codex", "last_active": 0}
    monkeypatch.setattr(server, "_raw_graph", lambda **_: {"nodes": [node]})
    monkeypatch.setattr(server, "_graph_keep", lambda *_: ({NAME}, 0, host.sessions, {}, host.tree))
    monkeypatch.setattr(server, "_roster_runtime", lambda *_: {"act_state": host.act_state})
    for index in ("_deliverables_index", "_name_substitutions", "_persistent_profiles"):
        monkeypatch.setattr(server, index, lambda: {})
    monkeypatch.setattr(server, "_resume_registration", lambda *_: None)
    monkeypatch.setattr(server, "_resume_capability_for_row", lambda *_, **__: "fixture")
    monkeypatch.setattr(server, "_claude_row_mail_fields", lambda *_, **__: {})
    return lambda **options: server.graph_payload(4, True, **options)["nodes"][0]


@pytest.fixture
def call():
    http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
    thread.start()

    def request(path, **body):
        message = urllib.request.Request(
            f"http://127.0.0.1:{http.server_port}{path}", data=json.dumps(body).encode() if body else None,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(message) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    yield request
    http.shutdown()
    http.server_close()
    thread.join(timeout=2)


def labels(annot):
    """The saved role and group. Other fields may join them, but never a wait."""
    assert "wait" not in annot and "Fixture CI run" not in json.dumps(annot)
    return annot["role"], annot["group"]


def test_off_by_default_changes_nothing(store, call, monkeypatch):
    monkeypatch.setattr(server, "_running_session_revisions", lambda *_, **__: pytest.fail("observed a session"))
    for wait in (WAIT, None):
        assert call("/api/annotate", name=NAME, wait=wait) == (400, {"ok": False, "error": "declared waits are off"})
    assert not store.exists()
    assert labels(call("/api/annotate", name=NAME, role="builder")[1]["annot"]) == ("builder", "")
    status, listed = call("/api/annotations")
    assert status == 200 and set(listed) == {"ok", "annotations"}
    assert labels(listed["annotations"][NAME]) == ("builder", "")


def test_declare_list_and_close(store, host, call):
    store.write_text("{}")
    assert call("/api/annotations") == (200, {"ok": True, "annotations": {}, "waits": {}})
    before = int(time.time())
    status, declared = call("/api/annotate", name=NAME, wait=WAIT)
    until = declared["wait"]["until"]
    assert status == 200 and before + 600 <= until <= time.time() + 600
    assert declared == {"ok": True, "wait": {"name": NAME, "reason": "Fixture CI run", "until": until}}
    assert call("/api/annotations")[1]["waits"] == {
        NAME: {"reason": "Fixture CI run", "until": until, "overdue": False}}
    assert call("/api/annotate", session=NAME, wait=None) == (200, {"ok": True, "removed": NAME})
    assert call("/api/annotations")[1]["waits"] == {}


def test_the_list_shares_the_roster_reads_and_a_registration_reads_again(store, host, call, monkeypatch):
    reads = []
    monkeypatch.setattr(server, "_display_tmux_identity", lambda: reads.append("shared tmux"))
    monkeypatch.setattr(server, "_action_process_births", lambda pids, display=False: (
        reads.append("roster ps" if display else "own ps") or {pid: host.births[pid] for pid in pids}))
    store.write_text("{}")
    call("/api/annotate", name=NAME, wait=WAIT)
    assert reads == ["own ps"]
    assert NAME in call("/api/annotations")[1]["waits"]
    assert reads == ["own ps", "shared tmux", "roster ps"]


@pytest.mark.parametrize("change", ["new_terminal", "restarted", "reused_pid", "exited", "gone", "retired"])
def test_another_session_of_the_same_name_does_not_show_the_wait(store, host, call, change):
    store.write_text("{}")
    assert call("/api/annotate", name=NAME, wait=WAIT)[0] == 200
    assert NAME in call("/api/annotations")[1]["waits"]
    if change == "new_terminal":
        host.sessions = {NAME: dict(PANE, session_id="$5")}
    elif change == "restarted":
        host.tree = (TREE[0], {82: [96]})
    elif change == "reused_pid":
        host.births[95] = "later start"
    elif change == "exited":
        host.tree = ({82: "zsh"}, {})
    elif change == "gone":
        host.sessions = {}
    else:
        host.mail = None
    assert call("/api/annotations")[1]["waits"] == {}


def test_a_wait_stays_while_another_pane_of_its_session_is_selected(store, host, call):
    """Only the selected pane is read, so the agent cannot be seen for a while. It still waits."""
    other = "FixtureOther"
    host.sessions = {NAME: PANE, other: dict(PANE, name=other, session_id="$5")}
    host.tree = ({**TREE[0], 83: "zsh"}, TREE[1])
    store.write_text("{}")
    assert call("/api/annotate", name=NAME, wait=WAIT)[0] == 200
    listed = call("/api/annotations")[1]["waits"]
    host.sessions[NAME] = dict(PANE, pane_pid=83, cmd="zsh")
    assert call("/api/annotations")[1]["waits"] == {}
    for wait in (WAIT, None):  # meanwhile another agent registers and closes
        assert call("/api/annotate", name=other, wait=wait)[0] == 200
    host.sessions[NAME] = PANE
    assert call("/api/annotations")[1]["waits"] == listed


def test_a_file_that_is_removed_while_the_terminal_is_read_stays_removed(store, host, call, monkeypatch):
    """The operator turns the feature off while an agent registers."""
    store.write_text("{}")
    revisions = server._running_session_revisions
    monkeypatch.setattr(server, "_running_session_revisions", lambda names, **how: (revisions(names, **how), store.unlink())[0])
    assert call("/api/annotate", name=NAME, wait=WAIT) == (400, {"ok": False, "error": "declared waits are off"})
    assert not store.exists()


@pytest.mark.parametrize("wait", [WAIT, None])
def test_a_save_that_breaks_off_leaves_the_record_as_it_was(store, host, call, monkeypatch, wait):
    store.write_text("{}")
    assert call("/api/annotate", name=NAME, wait=WAIT)[0] == 200
    listed, saved = call("/api/annotations"), store.read_text()

    def break_off(value, handle):
        handle.write(json.dumps(value)[:9])
        raise OSError("fixture disk is full")

    monkeypatch.setattr(server.json, "dump", break_off)
    with pytest.raises(OSError, match="fixture disk is full"):
        server._declare_wait(NAME, {"wait": wait})
    assert store.read_text() == saved and call("/api/annotations") == listed


def test_two_agents_that_register_at_once_are_both_kept(store, host, call, monkeypatch):
    other, second, save = "FixtureOther", [], server._write_private_json
    host.sessions = {NAME: PANE, other: dict(PANE, name=other, session_id="$5")}
    store.write_text("{}")

    def save_while_another_registers(path, waits):
        if not second:
            second.append(threading.Thread(target=call, args=("/api/annotate",), kwargs={"name": other, "wait": WAIT}))
            second[0].start()
            second[0].join(.5)
        save(path, waits)

    monkeypatch.setattr(server, "_write_private_json", save_while_another_registers)
    assert call("/api/annotate", name=NAME, wait=WAIT)[0] == 200
    second[0].join()
    assert set(call("/api/annotations")[1]["waits"]) == {NAME, other}


@pytest.mark.parametrize("wait", [
    {}, [], "CI", 600, {"reason": "CI"}, {"ttl_seconds": 600}, {"reason": " \n", "ttl_seconds": 600},
    {"reason": 7, "ttl_seconds": 600}, *({"reason": "CI", "ttl_seconds": seconds} for seconds in (0, -1, 86401, 1.5, True, "600", None)),
])
def test_refuses_a_wait_without_a_reason_or_a_deadline_within_a_day(store, host, call, wait):
    store.write_text("{}")
    assert call("/api/annotate", name=NAME, wait=wait)[0] == 400
    assert store.read_text() == "{}"


@pytest.mark.parametrize("body", [{"name": NAME, "role": "builder"}, {"name": "../fixture"}, {"name": [NAME]}, {}])
def test_refuses_a_wait_mixed_with_labels_or_without_a_valid_name(store, host, call, body):
    store.write_text("{}")
    assert call("/api/annotate", **body, wait=WAIT)[0] == 400
    assert store.read_text() == "{}" and server._annotations() == {}


def test_refuses_an_agent_that_is_not_running(store, host, call):
    store.write_text("{}")
    host.tree = ({82: "zsh"}, {})
    assert call("/api/annotate", name=NAME, wait=WAIT)[0] == 400
    assert store.read_text() == "{}"


@pytest.mark.parametrize("record", [
    "{", "[]", "null", json.dumps({NAME: "CI"}), json.dumps({NAME: {"reason": "CI", "until": 9e12}}),
    '{"%s": {"reason": "CI", "until": NaN, "session": "x"}}' % NAME,
])
def test_a_broken_record_is_not_shown_and_can_be_replaced(store, host, call, record):
    store.write_text(record)
    assert call("/api/annotations")[1]["waits"] == {}
    assert call("/api/annotate", name=NAME, wait=WAIT)[0] == 200
    assert NAME in call("/api/annotations")[1]["waits"]


def test_a_wait_past_its_deadline_stays_listed_as_overdue(store, host, call):
    store.write_text("{}")
    call("/api/annotate", name=NAME, wait=WAIT)
    saved = json.loads(store.read_text())
    saved[NAME]["until"] = int(time.time()) - 1
    store.write_text(json.dumps(saved))
    assert call("/api/annotations")[1]["waits"][NAME]["overdue"] is True


def test_labels_and_the_roster_never_carry_a_wait(store, host, call, monkeypatch):
    from test_dashboard_identity_link import _build
    store.write_text("{}")
    call("/api/annotate", name=NAME, wait=WAIT)
    assert labels(call("/api/annotate", name=NAME, role="builder")[1]["annot"]) == ("builder", "")
    assert NAME in call("/api/annotations")[1]["waits"]
    # Phones, ChatGPT and paired computers read this roster.
    row = _build(monkeypatch, NAME, NAME, attached=False)
    assert labels(row["annot"]) == ("builder", "")
    assert "Fixture CI run" not in json.dumps(row)


def test_the_graph_has_the_deadline_only_while_the_agent_waits(store, host, call, graph, monkeypatch):
    with monkeypatch.context() as off:
        off.setattr(server, "_running_session_revisions", lambda *_, **__: pytest.fail("observed a session"))
        before = graph()
        phone = graph(reader=True)
    store.write_text("{}")
    assert graph() == before
    until = call("/api/annotate", name=NAME, wait=WAIT)[1]["wait"]["until"]
    with monkeypatch.context() as polled:
        polled.setattr(server, "tmux_state", lambda: pytest.fail("read tmux twice for one graph"))
        assert graph() == {**before, "declared_wait": {
            "reason": "Fixture CI run", "until": until, "overdue": False}}
    assert graph(reader=True) == phone
    host.act_state = "work"
    assert "declared_wait" not in graph()
    host.act_state = "wait"
    call("/api/annotate", name=NAME, wait=None)
    assert graph() == before


def test_the_network_shows_a_short_label_and_the_panel_the_reason(demo_page):  # noqa: F811
    _, evaluate, _, open_page = demo_page
    open_page()
    evaluate("""(() => {
      const real = window.fetch;
      window.fetch = async (url, options) => {
        const answer = await real(url, options);
        if (!String(url).startsWith('/api/graph')) return answer;
        const graph = await answer.json();
        Object.assign(graph.nodes[0], {running: true, act_state: 'wait', ctx_used: 40, last_disp: '3m',
                                       ...window.fixtureRow});
        return new Response(JSON.stringify(graph));
      };
    })()""")

    def shown(**row):
        return evaluate("""(async () => {
          window.fixtureRow = %s;
          const {nodes} = await (await fetch('/api/graph?all=1')).json();
          await netTick();
          openPanelInner(nodes[0].name);
          const row = [...document.querySelectorAll('#tm-summary .ts-row')]
            .find(row => row.querySelector('b').textContent === 'state');
          return [[...document.querySelectorAll('#net text')].map(text => text.firstChild?.data || '')
                    .filter(text => /WAIT |MAIL U|Fixture/.test(text)), row.querySelector('span').innerText];
        })()""" % json.dumps(row))

    plain = shown()
    assert plain == [[], "Zz waiting · last 3m"]
    wait = {"reason": "Fixture <b>CI</b> run", "until": 1800000000, "overdue": False}
    clock = evaluate("new Date(1800000000 * 1000).toTimeString().slice(0, 5)")
    until = f"Zz waiting · until {clock} · last 3m\nFixture <b>CI</b> run"
    assert shown(declared_wait=wait) == [[f"WAIT UNTIL {clock}"], until]
    assert shown(declared_wait={**wait, "overdue": True}) == [
        [f"WAIT OVERDUE {clock}"], f"Zz waiting · overdue since {clock} · last 3m\nFixture <b>CI</b> run"]
    assert shown(declared_wait=wait, ctx_used=None) == [[f"WAIT UNTIL {clock}"], until]
    # A person has to act on this one, so it takes the place of the wait.
    assert shown(declared_wait=wait, mail_status="unavailable") == [["MAIL UNAVAILABLE"], until]
    assert shown() == plain


def test_a_replaced_process_in_a_real_terminal_drops_the_wait(store, call, monkeypatch):
    tmux, sleep = shutil.which("tmux"), shutil.which("sleep")
    if not tmux or not sleep:
        pytest.skip("tmux and sleep are required for the isolated pane")
    monkeypatch.setattr(server, "_mail_agent_for", lambda name: {"program": "claude-code"})
    monkeypatch.setattr(server, "_is_agent_process_name", lambda name, _program: name == "sleep")
    monkeypatch.setattr(server, "_PROCESS_TREE_TTL", 0)
    env = {key: value for key, value in os.environ.items() if key not in ("TMUX", "TMUX_PANE")}
    with tempfile.TemporaryDirectory(prefix="dw-") as directory:
        def command(args, **kwargs):
            return subprocess.run([tmux, "-S", str(Path(directory) / "s"), "-f", os.devnull, *args], env=env, **kwargs)

        def wait_until_running():
            deadline = time.monotonic() + 5
            while not server._running_session_revisions([NAME]).get(NAME):
                assert time.monotonic() < deadline, "the isolated pane did not start"
                time.sleep(.02)

        monkeypatch.setattr(server, "_tmux_run", command)
        store.write_text("{}")
        try:
            command(["new-session", "-d", "-s", NAME, "--", sleep, "60"], check=True, timeout=5)
            wait_until_running()
            assert call("/api/annotate", name=NAME, wait=WAIT)[0] == 200
            assert NAME in call("/api/annotations")[1]["waits"]
            command(["respawn-pane", "-k", "-t", NAME, "--", sleep, "60"], check=True, timeout=5)
            wait_until_running()
            assert call("/api/annotations")[1]["waits"] == {}
        finally:
            command(["kill-server"], capture_output=True, timeout=5)
