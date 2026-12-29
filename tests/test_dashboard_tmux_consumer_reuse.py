"""The dashboard keeps one tmux consumer per endpoint (2026-10-16).

_tmux_run built a new legacy consumer for every tmux command, and building one
resolves and verifies the endpoint with a display-message process: about a
fifth of a /api/agents computation in a profile. The consumer is now kept while
the endpoint's socket is the same file (same device and inode). Every command
is still admitted by the consumer; a restarted tmux server makes a new socket
file, so the next command builds a new consumer.

These run a real tmux server in a private TMUX_TMPDIR, with the installed
client library under a temporary AGENTSTACK_HOME.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from dashboard import server
from _installed_client_payload import copy_client_library

TMUX = shutil.which("tmux")
pytestmark = pytest.mark.skipif(TMUX is None, reason="tmux is not installed")


@pytest.fixture
def endpoint(monkeypatch):
    base = "/private/tmp" if Path("/private/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="ct-", dir=base) as directory:
        root = Path(directory).resolve()
        home = root / "home" / ".agentstack"
        (home / "hooks").mkdir(parents=True)
        copy_client_library(home)
        sockets = root / "s"
        sockets.mkdir(mode=0o700)
        for key in list(os.environ):
            if key.startswith("AGENTSTACK_") or key in ("TMUX", "TMUX_PANE"):
                monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("AGENTSTACK_HOME", str(home))
        monkeypatch.setenv("TMUX_TMPDIR", str(sockets))
        monkeypatch.setattr(server, "HOOKS_DIR", str(home / "hooks"))
        env = {**os.environ}

        def tmux(*args, check=True):
            return subprocess.run([TMUX, "-L", "default", "-f", os.devnull, *args],
                                  env=env, capture_output=True, text=True, check=check)

        tmux("new-session", "-d", "-s", "Alpha", "sleep", "600")
        built, admitted, entries = [], [], []
        real_build = server._build_legacy_tmux_consumer
        real_entry = server._tmux_helper_entry

        def counting_entry():
            entries.append(1)
            return real_entry()

        def counting_build(entry=None):
            consumer = real_build(entry)
            built.append(consumer)
            if consumer is not None:
                real_admission = consumer.admission

                def admission(target, operation):
                    admitted.append((target, operation))
                    return real_admission(target, operation)

                consumer.admission = admission
            return consumer

        monkeypatch.setattr(server, "_build_legacy_tmux_consumer", counting_build)
        monkeypatch.setattr(server, "_tmux_helper_entry", counting_entry)
        server._reset_tmux_consumer_cache()
        try:
            yield {"tmux": tmux, "built": built, "admitted": admitted, "entries": entries,
                   "sockets": sockets, "root": root, "home": home, "env": env}
        finally:
            tmux("kill-server", check=False)
            server._reset_tmux_consumer_cache()


def test_one_consumer_serves_many_commands_and_each_is_admitted(endpoint):
    for _ in range(5):
        assert server._tmux(["display-message", "-p", "-t", "=Alpha", "#{session_name}"]).strip() == "Alpha"
    assert len(endpoint["built"]) == 1
    assert endpoint["admitted"] == [("=Alpha", "capture")] * 5


def test_inventory_still_reads_through_the_kept_consumer(endpoint):
    for _ in range(3):
        assert "Alpha" in server._tmux(["list-sessions", "-F", "#{session_name}"])
    assert len(endpoint["built"]) == 1


def _initial_inventory(endpoint):
    # A detached session can exist before its pane has executed sleep. Only
    # compare complete inventories once the command field has settled.
    deadline = time.monotonic() + 5
    while True:
        cmd = endpoint["tmux"]("display-message", "-p", "-t", "=Alpha:", "#{pane_current_command}").stdout.strip()
        if cmd == "sleep":
            return server.tmux_state()
        if time.monotonic() >= deadline:
            pytest.fail(f"Alpha did not start sleep, last command was {cmd!r}")
        time.sleep(0.02)


@pytest.mark.parametrize("fail_first_probe", [False, True])
def test_only_complete_display_observations_reuse_tmux_inventory(endpoint, monkeypatch, fail_first_probe):
    _initial_inventory(endpoint)
    consumer = endpoint["built"][-1]
    original = consumer.transport.run
    commands = []

    def run(argv, **kwargs):
        command = "inventory" if ";" in argv else argv[3]
        commands.append(command)
        if fail_first_probe and (commands == ["inventory"] or
                                 commands == ["inventory", "list-sessions", "list-panes", "list-clients"]):
            return subprocess.CompletedProcess(argv, 1, "", "fixture failure")
        return original(argv, **kwargs)

    monkeypatch.setattr(consumer.transport, "run", run)
    monkeypatch.setattr(server, "_DISPLAY_SESSION_OBSERVATION", server.SessionObservation(ttl=60))
    with server._display_observation_scope():
        first = server._display_tmux_state()
        second = server._display_tmux_state()
        assert first == second and set(first) == {"Alpha"}
        assert commands == (["inventory", "list-sessions", "list-panes", "list-clients", "inventory"]
                            if fail_first_probe else ["inventory"])
    assert server.tmux_state() == second
    assert commands[-3:] == ["list-sessions", "list-panes", "list-clients"]
    assert len(commands) == (8 if fail_first_probe else 4)


@pytest.mark.parametrize("change", ["session", "active-pane", "respawn-pane", "empty-panes"])
def test_display_retries_inventory_changed_inside_the_same_socket(endpoint, monkeypatch, change):
    tmux = endpoint["tmux"]
    tmux("new-session", "-d", "-s", "Keep", "sleep 600")
    tmux("set-environment", "-t", "=Alpha", "AGENTSTACK_CODEX_LAUNCH_ID", "first")
    before = server.tmux_state()["Alpha"]
    consumer = endpoint["built"][-1]
    monkeypatch.setattr(consumer, "dashboard_inventory", None)
    original = consumer.transport.run
    commands = []

    def run(argv, **kwargs):
        result = original(argv, **kwargs)
        commands.append(argv[3])
        if commands == ["list-sessions"]:
            if change == "session":
                tmux("kill-session", "-t", "=Alpha")
                tmux("new-session", "-d", "-s", "Alpha", "sleep 600")
            elif change == "active-pane":
                tmux("split-window", "-t", "=Alpha:", "sleep 600")
            elif change == "respawn-pane":
                tmux("respawn-pane", "-k", "-t", "=Alpha:", "sleep 600")
            tmux("set-environment", "-t", "=Alpha", "AGENTSTACK_CODEX_LAUNCH_ID", "second")
        if change == "empty-panes" and commands == ["list-sessions", "list-panes"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        return result

    monkeypatch.setattr(consumer.transport, "run", run)
    monkeypatch.setattr(server, "_DISPLAY_SESSION_OBSERVATION", server.SessionObservation(ttl=60))
    with server._display_observation_scope():
        after = server._display_tmux_state()["Alpha"]
        assert after == server._display_tmux_state()["Alpha"]
    assert commands == ["list-sessions", "list-panes", "list-clients"] * 2
    assert after["codex_launch_id"] == "second"
    assert (after["pane_pid"] != before["pane_pid"]) == (change != "empty-panes")
    assert (after["session_id"] != before["session_id"]) == (change == "session")


def test_provider_monitor_reads_one_fresh_inventory_per_sample(endpoint, monkeypatch):
    tmux = endpoint["tmux"]
    consumer = server._legacy_tmux_consumer()
    run = consumer.transport.run
    commands = []
    observed = {}

    def count_command(argv, **kwargs):
        commands.append("inventory" if ";" in argv else argv[3])
        return run(argv, **kwargs)

    def record_session(name, session, agent, tree):
        observed[name] = session
        return "codex", "agent", False, None

    agents = {name: {"program": "codex"} for name in ("Alpha", "Beta")}
    monkeypatch.setattr(consumer.transport, "run", count_command)
    monkeypatch.setattr(server, "agentmail_state", lambda **kwargs: (agents, {}))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: {})
    monkeypatch.setattr(server, "_tmux_row_state", record_session)

    def sample():
        observed.clear()
        commands.clear()
        server._provider_stall_samples()
        assert commands == ["inventory"]
        return dict(observed)

    assert set(sample()) == {"Alpha"}
    tmux("new-session", "-d", "-s", "Beta", "sleep 600")
    added = sample()
    assert set(added) == {"Alpha", "Beta"}
    tmux("set-environment", "-t", "=Beta", "PARENT_AGENT", "NewParent")
    assert sample()["Beta"]["parent_agent"] == "NewParent"
    tmux("kill-session", "-t", "=Beta")
    tmux("new-session", "-d", "-s", "Beta", "sleep 600")
    assert sample()["Beta"]["session_id"] != added["Beta"]["session_id"]
    tmux("kill-session", "-t", "=Beta")
    assert set(sample()) == {"Alpha"}


def test_provider_checks_session_parents_with_pane_captures(endpoint, monkeypatch):
    tmux = endpoint["tmux"]
    tmux("new-session", "-d", "-s", "Beta", "sleep 600")
    tmux("set-environment", "-g", "PARENT_AGENT", "GlobalFixture")
    tmux("set-environment", "-t", "=Beta", "PARENT_AGENT", "CopperFixture")
    agents = {name: {"program": "codex"} for name in ("Alpha", "Beta")}
    monkeypatch.setattr(server, "agentmail_state", lambda **kwargs: (agents, {}))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: None)
    monkeypatch.setattr(server, "_tmux_row_state", lambda *_: ("codex", "agent", True, None))
    monkeypatch.setattr(server, "_codex_registration", lambda name: dict(agent_id=1, project_key="/fixture"))
    for key in ("_rt_cache", "_provider_captures", "_human_wait_captures", "_parent_env_memo"):
        monkeypatch.setattr(server, key, {})
    consumer = server._legacy_tmux_consumer()
    original = consumer.transport.run
    commands = []

    def run(argv, **kwargs):
        commands.append(argv[3])
        return original(argv, **kwargs)

    def parents():
        commands.clear()
        return {row["name"]: row["parent"] for row in server._provider_stall_samples()}

    monkeypatch.setattr(consumer.transport, "run", run)
    assert parents() == {"Alpha": "", "Beta": "CopperFixture"}
    assert commands.count("list-panes") == 2
    assert commands.count("if-shell") == commands.count("capture-pane") == 1
    assert not endpoint["admitted"]

    # A missing local parent is sampled again even with a cached screen.
    tmux("set-environment", "-t", "=Alpha", "PARENT_AGENT", "LateFixture")
    assert parents() == {"Alpha": "LateFixture", "Beta": "CopperFixture"}
    assert commands.count("show-environment") == 1
    assert "capture-pane" not in commands
    assert not endpoint["admitted"]


@pytest.mark.parametrize("failure", ["unknown", "changed"])
def test_provider_does_not_treat_a_failed_parent_read_as_absence(endpoint, monkeypatch, failure):
    consumer = server._legacy_tmux_consumer()
    original = consumer.transport.run

    def run(argv, **kwargs):
        result = original(argv, **kwargs)
        if argv[3] == "show-environment":
            if failure == "unknown":
                return subprocess.CompletedProcess(argv, 1, "", "no such session")
            endpoint["tmux"]("split-window", "-t", "=Alpha:", "sleep 600")
        return result

    monkeypatch.setattr(consumer.transport, "run", run)
    monkeypatch.setattr(server, "agentmail_state", lambda **kwargs: ({"Alpha": {"program": "codex"}}, {}))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: None)
    monkeypatch.setattr(server, "_tmux_row_state", lambda *_: ("codex", "agent", True, None))
    monkeypatch.setattr(server, "_codex_registration", lambda name: dict(agent_id=1, project_key="/fixture"))
    monkeypatch.setattr(server, "_parent_env_memo", {})
    assert server._provider_stall_samples() == []


def test_turn_monitor_uses_two_fresh_inventories(isolated_provider_stall_runtime, endpoint, monkeypatch):
    tmux = endpoint["tmux"]
    consumer = server._legacy_tmux_consumer()
    run = consumer.transport.run
    commands, rosters = [], []

    def count_command(argv, **kwargs):
        if ";" in argv:
            commands.append("inventory")
        elif argv[3].startswith("list-"):
            commands.append(argv[3])
        return run(argv, **kwargs)

    def record_roster(sessions, _classifications):
        assert not server._fresh_roster_observation()
        rosters.append(sessions)
        return {}, {}

    monkeypatch.setattr(consumer.transport, "run", count_command)
    monkeypatch.setattr(server, "_roster_tmux_observations", record_roster)
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: {})
    monkeypatch.setattr(server, "_resume_registration", lambda *_: {"agent_id": 2, "project_key": "/fixture"})
    monkeypatch.setattr(server, "_stalled_turn_fields", lambda *_: {"act_state": "stalled", "stall_at": 1})

    def sample(expected):
        commands.clear()
        samples = {row["name"]: row["generation"] for row in server._stalled_turn_samples()}
        assert commands == expected
        assert samples == {name: server._provider_generation(session) for name, session in rosters[-1].items()}
        return samples

    ordinary = ["list-sessions", "list-panes", "list-clients"]
    batched = ["inventory", "inventory"]
    with monkeypatch.context() as old_helper:
        old_helper.setattr(server, "_display_tmux_identity", lambda: None)
        before = sample(ordinary * 2)
    assert sample(batched) == before
    assert set(before) == {"Alpha"}

    tmux("split-window", "-d", "-t", "=Alpha:", "sleep 600")
    tmux("select-pane", "-t", "=Alpha:.1")
    after_pane_switch = sample(batched)
    assert after_pane_switch["Alpha"] != before["Alpha"]
    tmux("new-session", "-d", "-s", "Beta", "sleep 600")
    added = sample(batched)
    assert set(added) == {"Alpha", "Beta"}
    tmux("kill-session", "-t", "=Beta")
    tmux("new-session", "-d", "-s", "Beta", "sleep 600")
    assert sample(batched)["Beta"] != added["Beta"]
    tmux("kill-session", "-t", "=Beta")
    assert sample(batched) == after_pane_switch

    inventory = consumer.dashboard_inventory

    def missing_panes(*formats):
        rows = inventory(*formats)
        rows["list-panes"] = None
        return rows

    monkeypatch.setattr(consumer, "dashboard_inventory", missing_panes)
    assert server._stalled_turn_samples() == []


def test_display_retries_a_mismatched_batched_inventory(endpoint, monkeypatch):
    expected = _initial_inventory(endpoint)
    consumer = endpoint["built"][-1]
    original = consumer.dashboard_inventory
    calls = []

    def mixed(*formats):
        rows = original(*formats)
        calls.append(1)
        if len(calls) == 1:
            rows["list-panes"] = ""
        return rows

    monkeypatch.setattr(consumer, "dashboard_inventory", mixed)
    assert server._observe_display_tmux() == (expected, True)
    assert len(calls) == 1


def test_display_falls_back_when_batched_panes_are_missing(endpoint, monkeypatch):
    expected = _initial_inventory(endpoint)
    consumer = endpoint["built"][-1]
    original = consumer.transport.run
    commands = []

    def run(argv, **kwargs):
        result = original(argv, **kwargs)
        if ";" not in argv:
            commands.append(argv[3])
            return result
        commands.append("inventory")
        delimiter = argv[-1] + "\n"
        sessions, panes, clients, tail = result.stdout.split(delimiter)
        assert result.returncode == 0 and panes and not tail
        return subprocess.CompletedProcess(
            argv, result.returncode, delimiter.join((sessions, "", clients, tail)), result.stderr,
        )

    monkeypatch.setattr(consumer.transport, "run", run)
    monkeypatch.setattr(server, "_DISPLAY_SESSION_OBSERVATION", server.SessionObservation(ttl=60))
    with server._display_observation_scope():
        assert server._display_tmux_state() == expected
        assert server._display_tmux_state() == expected
    assert commands == ["inventory", "list-sessions", "list-panes", "list-clients"]


@pytest.mark.parametrize("failure", [None, "command-list", "missing-delimiter", "environment-error"])
def test_roster_reuses_target_checks_for_screens_and_local_parents(endpoint, monkeypatch, failure):
    tmux = endpoint["tmux"]
    tmux("new-session", "-d", "-s", "Beta", "sleep 600")
    tmux("new-session", "-d", "-s", "Gamma", "sleep 600")
    tmux("set-environment", "-g", "PARENT_AGENT", "FixtureGlobal")
    tmux("set-environment", "-t", "=Beta", "PARENT_AGENT", "FixtureParent")
    server.tmux_state()
    consumer = endpoint["built"][-1]
    original = consumer.transport.run
    calls, capture_batches = [], []

    def run(argv, **kwargs):
        calls.append(argv[3])
        if argv[3] == "capture-pane":
            def commands():
                start = 3
                for end in [i for i, arg in enumerate(argv) if arg == ";"] + [len(argv)]:
                    yield argv[start:end]
                    start = end + 1
            batch = [cmd for cmd in commands() if cmd[0] == "capture-pane"]
            capture_batches.append(batch)
            if len(batch) > 1 and failure == "command-list":
                return subprocess.CompletedProcess(argv, 1, "", "fixture failure")
            if len(batch) > 1 and failure == "missing-delimiter":
                return subprocess.CompletedProcess(argv, 0, "incomplete\n", "")
        result = original(argv, **kwargs)
        if argv[3] == "if-shell" and failure == "environment-error":
            return subprocess.CompletedProcess(argv, 1, result.stdout, "no such session")
        return result

    monkeypatch.setattr(consumer.transport, "run", run)
    monkeypatch.setattr(server, "_rt_cache", {})
    monkeypatch.setattr(server, "_NATIVE_CONTEXT_CACHE", {})
    programs = {"Alpha": "claude-code", "Beta": "dsh", "Gamma": "hermes"}
    for name, program in {"Delta": "codex-cli", "Epsilon": "gemini",
                          "Zeta": "antigravity"}.items():
        tmux("new-session", "-d", "-s", name, "sleep 600")
        programs[name] = program
    tmux("send-keys", "-t", "=Beta:", "-l", "fixture 日本語")
    sessions = server.tmux_state()
    classifications = {name: (program, "agent", True, None) for name, program in programs.items()}
    expected = {name: tmux("capture-pane", "-p", "-t", f"={name}:",
                           "-J", *server._runtime_capture_suffix(program)).stdout
                for name, program in programs.items()}
    calls.clear()
    screens, variables = server._roster_tmux_observations(sessions, classifications)
    assert screens == expected
    assert variables == {name: {"PARENT_AGENT": "PARENT_AGENT=FixtureParent" if name == "Beta" else ""}
                         for name, program in programs.items() if server.agent_card.HARNESS_KIND.get(program)}
    assert calls.count("list-panes") == 2
    expected_captures = 1 + len(programs) if failure in {"command-list", "missing-delimiter"} else 1
    assert calls.count("capture-pane") == expected_captures
    assert calls.count("if-shell") == 1
    assert calls.count("show-environment") == (len(variables) if failure == "environment-error" else 0)
    assert {tuple(cmd[4:]) for cmd in capture_batches[0]} == {("-J", "-S", "-45"), ("-J", "-e"), ("-J",)}
    assert not endpoint["admitted"]


def test_roster_discards_observations_when_target_changes(endpoint, monkeypatch):
    sessions = server.tmux_state()
    consumer = endpoint["built"][-1]
    original = consumer.transport.run

    def run(argv, **kwargs):
        result = original(argv, **kwargs)
        if argv[3] == "capture-pane":
            endpoint["tmux"]("split-window", "-t", "=Alpha:", "sleep 600")
        return result

    monkeypatch.setattr(consumer.transport, "run", run)
    captures = {"Alpha": ("-J", "-S", "-45")}
    assert consumer.dashboard_observations(sessions, captures, {}) == ({"Alpha": None}, {})
    # An existing multi-pane session uses normal admission.
    assert consumer.dashboard_observations(sessions, captures, {}) == ({}, {})


def test_a_restarted_server_is_a_new_socket_and_a_new_consumer(endpoint):
    tmux = endpoint["tmux"]
    assert server._tmux(["display-message", "-p", "-t", "=Alpha", "#{session_name}"]).strip() == "Alpha"
    first = endpoint["built"][-1]
    identity = first.transport.identity
    tmux("kill-server")
    time.sleep(0.2)
    tmux("new-session", "-d", "-s", "Beta", "sleep 600")
    assert not server._consumer_still_current(first)          # the identity check fails
    assert server._tmux(["display-message", "-p", "-t", "=Beta", "#{session_name}"]).strip() == "Beta"
    assert len(endpoint["built"]) == 2
    assert endpoint["built"][-1].transport.identity != identity
    # admission continues on the new consumer, for every command
    before = len(endpoint["admitted"])
    for _ in range(3):
        server._tmux(["display-message", "-p", "-t", "=Beta", "#{session_name}"])
    assert len(endpoint["admitted"]) == before + 3
    assert len(endpoint["built"]) == 2


def test_a_session_gone_on_a_kept_consumer_is_refused_as_before(endpoint):
    tmux = endpoint["tmux"]
    server._tmux(["display-message", "-p", "-t", "=Alpha", "#{session_name}"])
    tmux("new-session", "-d", "-s", "Keep", "sleep 600")   # the server stays up
    tmux("kill-session", "-t", "=Alpha")
    assert server._tmux(["display-message", "-p", "-t", "=Alpha", "#{session_name}"]) == ""
    assert endpoint["admitted"][-1] == ("=Alpha", "capture")
    assert len(endpoint["built"]) == 1


def test_another_endpoint_in_the_environment_builds_another_consumer(endpoint, monkeypatch, tmp_path):
    server._tmux(["display-message", "-p", "-t", "=Alpha", "#{session_name}"])
    other = Path(tempfile.mkdtemp(prefix="ct-", dir=str(endpoint["sockets"].parent))).resolve()
    other.chmod(0o700)
    monkeypatch.setenv("TMUX_TMPDIR", str(other))
    server._tmux(["list-sessions", "-F", "#{session_name}"])
    assert len(endpoint["built"]) == 2


def test_a_stopped_server_with_its_socket_left_reads_as_empty(endpoint):
    """tmux 3.6 leaves the socket file after kill-server. A consumer built now
    would pin the same file, so keeping one changes nothing: the inventory is
    empty either way."""
    tmux = endpoint["tmux"]
    server._tmux(["list-sessions", "-F", "#{session_name}"])
    tmux("kill-server")
    time.sleep(0.2)
    for _ in range(2):
        assert server._tmux(["list-sessions", "-F", "#{session_name}"]) == ""
    assert len(endpoint["built"]) == 1


def test_no_socket_at_build_time_is_not_kept(endpoint):
    tmux = endpoint["tmux"]
    tmux("kill-server")
    time.sleep(0.2)
    socket = endpoint["sockets"] / f"tmux-{os.getuid()}" / "default"
    if socket.exists():
        socket.unlink()                                       # no server and no socket file
    for _ in range(2):
        assert server._tmux(["list-sessions", "-F", "#{session_name}"]) == ""
    assert len(endpoint["built"]) == 2                        # no identity: built each time, as before
    assert server._TMUX_CONSUMER_CACHE["consumer"] is None


def test_the_entry_check_runs_on_every_use_kept_or_built(endpoint):
    for _ in range(4):
        server._tmux(["display-message", "-p", "-t", "=Alpha", "#{session_name}"])
    assert len(endpoint["built"]) == 1
    assert len(endpoint["entries"]) == 4          # the build's check, also on the 3 kept uses


def test_a_missing_helper_in_a_pure_legacy_placement_drops_the_kept_consumer(endpoint):
    server._tmux(["list-sessions", "-F", "#{session_name}"])
    helper = endpoint["home"] / "bin/lib/runtime_tmux.py"
    aside = helper.with_suffix(".aside")
    helper.rename(aside)
    try:
        assert server._legacy_tmux_consumer() is None   # as the build answers: bare tmux
        assert server._TMUX_CONSUMER_CACHE["consumer"] is None
    finally:
        aside.rename(helper)


def test_an_alias_retargeted_to_another_server_is_another_endpoint(endpoint, monkeypatch):
    """TMUX_TMPDIR is a symlink to A (server with Alpha). It is pointed at B
    (server with Beta) while A keeps running. The resolver now finds B; a kept
    consumer must not keep reading A."""
    root = endpoint["root"]
    a, b = endpoint["sockets"], root / "b"
    b.mkdir(mode=0o700)
    alias = root / "current"
    alias.symlink_to(a)
    monkeypatch.setenv("TMUX_TMPDIR", str(alias))
    env_b = {**endpoint["env"], "TMUX_TMPDIR": str(b)}
    subprocess.run([TMUX, "new-session", "-d", "-s", "Beta", "sleep 600"], env=env_b, check=True)
    try:
        server._reset_tmux_consumer_cache()
        assert "Alpha" in server._tmux(["list-sessions", "-F", "#{session_name}"])
        assert "Alpha" in server._tmux(["list-sessions", "-F", "#{session_name}"])   # same alias: kept
        built = len(endpoint["built"])
        alias.unlink()
        alias.symlink_to(b)                       # A's server still runs
        names = server._tmux(["list-sessions", "-F", "#{session_name}"])
        assert "Beta" in names and "Alpha" not in names
        assert len(endpoint["built"]) == built + 1
    finally:
        subprocess.run([TMUX, "kill-server"], env=env_b, check=False, capture_output=True)


def test_an_alias_moved_between_the_key_and_the_build_is_not_kept(endpoint, monkeypatch):
    """The key resolves TMUX_TMPDIR, then the build resolves it again. The alias
    is moved from A to B exactly between the two: the consumer built for B must
    not be kept under A's key, and once the alias points at A again, A is read."""
    root = endpoint["root"]
    a, b = endpoint["sockets"], root / "b"
    b.mkdir(mode=0o700)
    alias = root / "current"
    alias.symlink_to(a)
    monkeypatch.setenv("TMUX_TMPDIR", str(alias))
    env_b = {**endpoint["env"], "TMUX_TMPDIR": str(b)}
    subprocess.run([TMUX, "new-session", "-d", "-s", "Beta", "sleep 600"], env=env_b, check=True)
    real_key = server._tmux_consumer_key
    moves = []

    def key_then_move():
        key = real_key()
        if not moves:
            moves.append(key)
            alias.unlink()
            alias.symlink_to(b)                   # between the key and the build
        return key

    monkeypatch.setattr(server, "_tmux_consumer_key", key_then_move)
    try:
        server._reset_tmux_consumer_cache()
        server._tmux(["list-sessions", "-F", "#{session_name}"])
        assert server._TMUX_CONSUMER_CACHE["consumer"] is None   # B's consumer was not kept under A's key
        alias.unlink()
        alias.symlink_to(a)                       # back to A
        names = server._tmux(["list-sessions", "-F", "#{session_name}"])
        assert "Alpha" in names and "Beta" not in names
        kept = server._TMUX_CONSUMER_CACHE["consumer"]
        assert kept is not None and Path(a).resolve() in Path(kept.transport.path).parents
    finally:
        subprocess.run([TMUX, "kill-server"], env=env_b, check=False, capture_output=True)


def test_the_key_names_the_exact_socket_the_resolver_picks(endpoint):
    """Not an ancestor: the one socket path. A key whose path differs anywhere
    -- another root, a root nested inside, another socket name in the same
    directory -- does not match the kept consumer."""
    server._tmux(["list-sessions", "-F", "#{session_name}"])
    consumer = server._TMUX_CONSUMER_CACHE["consumer"]
    key = server._TMUX_CONSUMER_CACHE["key"]
    socket = Path(consumer.transport.path)
    assert key[2] == str(socket) == str(endpoint["sockets"].resolve() / f"tmux-{os.getuid()}" / "default")
    assert server._consumer_matches_key(consumer, key)
    for other in (endpoint["root"] / "elsewhere" / socket.parent.name / "default",
                  socket.parent.parent / "nested" / socket.parent.name / "default",
                  socket.parent / "other"):
        assert not server._consumer_matches_key(consumer, key[:2] + (str(other),) + key[3:])


class _Kept:
    def __init__(self, path):
        self.transport = type("T", (), {"path": Path(path)})()


def test_a_socket_inside_the_key_endpoint_directory_is_not_the_key_endpoint(endpoint):
    """The ancestor test of r2 matched a consumer under a root nested inside the
    key's TMUX_TMPDIR, or another socket name there. The exact test does not."""
    server._tmux(["list-sessions", "-F", "#{session_name}"])
    key = server._TMUX_CONSUMER_CACHE["key"]
    base = endpoint["sockets"].resolve()
    nested = base / "b" / f"tmux-{os.getuid()}" / "default"
    sibling_name = base / f"tmux-{os.getuid()}" / "other"
    assert not server._consumer_matches_key(_Kept(nested), key)
    assert not server._consumer_matches_key(_Kept(sibling_name), key)


def test_an_alias_moved_to_a_root_nested_inside_the_old_one_is_another_endpoint(endpoint, monkeypatch):
    """A = <root>/a with Alpha; B = A/b, nested inside A, with Beta. The alias
    moves from A to B while A keeps running: B is read, A's consumer not kept."""
    a = endpoint["sockets"]
    b = a / "b"
    b.mkdir(mode=0o700)
    alias = endpoint["root"] / "current"
    alias.symlink_to(a)
    monkeypatch.setenv("TMUX_TMPDIR", str(alias))
    env_b = {**endpoint["env"], "TMUX_TMPDIR": str(b)}
    subprocess.run([TMUX, "new-session", "-d", "-s", "Beta", "sleep 600"], env=env_b, check=True)
    try:
        server._reset_tmux_consumer_cache()
        assert "Alpha" in server._tmux(["list-sessions", "-F", "#{session_name}"])
        alias.unlink()
        alias.symlink_to(b)
        names = server._tmux(["list-sessions", "-F", "#{session_name}"])
        assert "Beta" in names and "Alpha" not in names
        kept = server._TMUX_CONSUMER_CACHE["consumer"]
        assert str(kept.transport.path) == str(b.resolve() / f"tmux-{os.getuid()}" / "default")
    finally:
        subprocess.run([TMUX, "kill-server"], env=env_b, check=False, capture_output=True)


def test_an_inherited_tmux_names_its_own_socket(endpoint, monkeypatch):
    sock = endpoint["sockets"].resolve() / f"tmux-{os.getuid()}" / "default"
    pid = endpoint["tmux"]("display-message", "-p", "#{pid}").stdout.strip()
    monkeypatch.setenv("TMUX", f"{sock},{pid},0")
    server._reset_tmux_consumer_cache()
    assert "Alpha" in server._tmux(["list-sessions", "-F", "#{session_name}"])
    key = server._TMUX_CONSUMER_CACHE["key"]
    assert key[2] == str(sock) and key[3] == pid


@pytest.mark.parametrize("empty", [1, 2])
def test_empty_process_snapshot_retries_single_capture(endpoint, monkeypatch, empty):
    sessions = server.tmux_state()
    consumer = endpoint["built"][-1]
    observe = consumer._pane_births
    calls = []

    def snapshot(pids, **kwargs):
        calls.append(1)
        return None if len(calls) == empty else observe(pids, **kwargs)

    monkeypatch.setattr(consumer, "_pane_births", snapshot)
    assert consumer.dashboard_observations(sessions, {"Alpha": ("-J",)}, {}) == ({}, {})
    assert len(calls) == empty


def test_launch_check_extends_only_verified_unchanged_panes(monkeypatch):
    key = "AGENTSTACK_CODEX_LAUNCH_ID"
    session = dict(server_pid="10", session_id="$2", pane_pid=11, created=100)
    calls = []
    now = 120
    value = ""
    monkeypatch.setattr(server.time, "monotonic", lambda: now)
    monkeypatch.setattr(server, "_tmux", lambda args: calls.append(args) or value)
    server.invalidate_display_reuse()

    def check(marker="first"):
        return server._card_session_env("Alpha", session, key, marker)

    assert not check()
    value = key + "=first"
    now += 10
    assert check() == "first"
    now += 40
    assert check() == "first" and len(calls) == 2
    now += 10
    assert check() == "first" and len(calls) == 3
    value = key + "=next"
    assert check("next") == "next"
    for field, replacement in (("pane_pid", 12), ("session_id", "$3"), ("server_pid", "20")):
        value = ""
        session[field] = replacement
        assert not check("next")
        now += 10
        value = key + "=next"
        assert check("next") == "next"
    server.invalidate_display_reuse()
