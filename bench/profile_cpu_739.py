#!/usr/bin/env python3
"""Profile Telemetry display and transcript paths using only generated inputs."""
from argparse import ArgumentParser
from contextlib import contextmanager
import cProfile
import json
import os
from pathlib import Path
import pstats
import resource
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

from compare_jsonl_739 import write_rollout


def fixture_db(path):
    with sqlite3.connect(path) as con:
        con.executescript("""
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            INSERT INTO projects VALUES (1, 'synthetic');
            CREATE TABLE agents (id INTEGER PRIMARY KEY, project_id INTEGER,
                name TEXT, model TEXT, program TEXT, task_description TEXT,
                inception_ts, last_active_ts, retired_at);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, project_id INTEGER,
                sender_id INTEGER, created_ts, importance TEXT, subject TEXT);
            CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER, kind TEXT);
            CREATE INDEX on_project ON messages(project_id);
            CREATE INDEX on_message ON message_recipients(message_id);
            CREATE INDEX on_recipient ON message_recipients(agent_id);
        """)
        con.executemany("INSERT INTO agents VALUES (?, 1, ?, 'fixture', 'codex-cli', '', ?, ?, ?)",
                        [(i, f"Fixture{i:04}", (1_790_000_000 + i) * 10**6, 1_790_010_000 * 10**6,
                          None if i <= 2 else 1_790_010_001 * 10**6) for i in range(1, 1001)])
        con.executemany("INSERT INTO messages VALUES (?, 1, ?, ?, ?, 'fixture')",
                        [(i, 1 + i % 500, (1_790_010_000 + i) * 10**6, "high" if i <= 500 else "normal")
                         for i in range(1, 25001)])
        con.executemany("INSERT INTO message_recipients VALUES (?, ?, 'to')",
                        [(i, 501 + i % 500) for i in range(1, 25001)])
        con.commit()


@contextmanager
def tmux_case(scratch):
    binary = shutil.which("tmux")
    if not binary:
        raise SystemExit("the tmux case requires tmux")
    command = [binary, "-f", os.devnull, "-S", str(scratch / "bench.sock")]
    subprocess.run([*command, "new-session", "-d", "-s", "FixtureRoot", "sleep 120"], check=True)
    try:
        for i in range(1, 12):
            subprocess.run([*command, "new-session", "-d", "-s", f"Fixture{i:02}", "sleep 120"], check=True)

        def observe():
            return [subprocess.run([*command, *args], check=True, capture_output=True)
                    for args in (["list-sessions"], ["list-panes", "-a"], ["list-clients"])]

        yield observe
    finally:
        subprocess.run([*command, "kill-server"], capture_output=True)


@contextmanager
def instrument():
    counts = dict(sqlite_connections=0, sqlite_statements=0, sqlite_vm_steps_approx=0,
                  stat=0, lstat=0, scandir=0, file_open=0, pread_bytes=0, subprocess=0)
    connect, pread = sqlite3.connect, os.pread

    def counted(name, function):
        def call(*args, **kwargs):
            counts[name] += 1
            return function(*args, **kwargs)
        return call

    def tracked_connect(*args, **kwargs):
        counts["sqlite_connections"] += 1
        con = connect(*args, **kwargs)

        def trace(_):
            counts["sqlite_statements"] += 1

        def progress():
            counts["sqlite_vm_steps_approx"] += 1000
            return 0

        con.set_trace_callback(trace)
        con.set_progress_handler(progress, 1000)
        return con

    def tracked_pread(*args, **kwargs):
        data = pread(*args, **kwargs)
        counts["pread_bytes"] += len(data)
        return data

    with (patch("sqlite3.connect", tracked_connect), patch("os.stat", counted("stat", os.stat)),
          patch("os.lstat", counted("lstat", os.lstat)), patch("os.open", counted("file_open", os.open)),
          patch("os.scandir", counted("scandir", os.scandir)),
          patch("builtins.open", counted("file_open", open)), patch("os.pread", tracked_pread),
          patch("subprocess.run", counted("subprocess", subprocess.run))):
        yield counts


@contextmanager
def operation(scratch, case):
    if case == "tmux":
        with tmux_case(scratch) as call:
            yield call
        return

    if case in ("transcript", "transcript-hit"):
        from dashboard import turn_outcome

        rollout = scratch / "rollout.jsonl"
        write_rollout(rollout, 30_000)

        def observe():
            if case == "transcript":
                turn_outcome._cached.cache_clear()
            outcome = turn_outcome.observe("codex-cli", str(rollout))
            if not outcome or outcome["state"] != "ok":
                raise RuntimeError("the transcript fixture failed to produce a completed turn")
            return outcome

        yield observe
        return

    if case.startswith("graph") or case == "roster":
        fixture_db(scratch / "mail.sqlite3")

    from dashboard import graph_data, server

    if case.startswith("graph"):
        with patch.object(graph_data, "_live_parents", return_value={}):
            def graph():
                result = graph_data.build_graph(lineage_only=case == "graph-lineage")
                if len(result["nodes"]) != 1000 or len(result["spawn"]) != 500:
                    raise RuntimeError("unexpected graph fixture output")
                return result

            yield graph
    elif case == "roster":
        sessions = {name: {"cmd": "node", "title": "", "panes": 1, "attached": False,
                           "created": 1_790_000_000, "activity": 1_790_010_000}
                    for name in ("Fixture0001", "Fixture0002")}
        with (patch.object(server, "_display_tmux_state", return_value=sessions),
              patch.object(server, "_process_tree_snapshot", return_value={}),
              patch.object(server, "_roster_runtime", return_value={})):
            answer = server._AgentsAnswer(None, live_first=True)
            fixture = json.loads(answer.body("live"))
            if len(fixture["agents"]) != 2 or len(fixture["retired"]) != 998:
                raise RuntimeError("unexpected roster fixture output")
            yield lambda: server._AgentsAnswer(None, live_first=True).body("live")
    else:
        logs = scratch / "logs"
        for i in range(25):
            folder = logs / str(i)
            folder.mkdir(parents=True)
            for j in range(20):
                (folder / f"LOG_{j}.md").write_text(f"---\nagent: Fixture{i:04}\n---\nSynthetic\n")
        server._deliverables_index()

        def refresh():
            server._DELIV_CACHE["ts"] = 0
            return server._deliverables_index()

        yield refresh


def profile(case, source, repetitions):
    with tempfile.TemporaryDirectory(prefix="cpu739-") as root:
        scratch = Path(root).resolve()
        for key in list(os.environ):
            if key.startswith(("AGENTSTACK_", "ORRERY_")) or key in {"TMUX", "VAULT_DIR", "PROJECT_KEY"}:
                os.environ.pop(key)
        os.environ.update(HOME=root, CODEX_HOME=root, XDG_CONFIG_HOME=root, XDG_STATE_HOME=root,
                          TMUX_TMPDIR=root, AGENTSTACK_HOME=root, AGENTSTACK_PROJECT_KEY="synthetic",
                          AGENTSTACK_RUNTIME_DIR=str(scratch / "runtime"),
                          AGENTSTACK_MAIL_DB=str(scratch / "mail.sqlite3"),
                          AGENTSTACK_DELIVERABLE_ROOTS=str(scratch / "logs"),
                          AGENTSTACK_HOOKS_DIR=str(source / "hooks"))
        sys.path.insert(0, str(source))
        with operation(scratch, case) as run:
            run()
            wall_samples, cpu_samples = [], []
            for _ in range(repetitions):
                wall, cpu = time.perf_counter(), time.process_time()
                run()
                wall_samples.append(time.perf_counter() - wall)
                cpu_samples.append(time.process_time() - cpu)
            usage = resource.getrusage(resource.RUSAGE_SELF)
            profiler = cProfile.Profile()
            profiler.runcall(run)
            print(json.dumps({
                "case": case, "median_wall_ms": 1000 * statistics.median(wall_samples),
                "median_cpu_ms": 1000 * statistics.median(cpu_samples),
                "peak_rss_mib": usage.ru_maxrss / (2**20 if sys.platform == "darwin" else 1024),
            }))
            pstats.Stats(profiler).strip_dirs().sort_stats("tottime").print_stats(12)
            with instrument() as io:
                run()
            print(json.dumps(io, sort_keys=True))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--case", required=True,
                        choices=("roster", "graph-lineage", "graph-full", "deliverables",
                                 "transcript", "transcript-hit", "tmux"))
    parser.add_argument("--repetitions", type=int, default=9)
    options = parser.parse_args()
    if options.repetitions < 1:
        parser.error("--repetitions must be positive")
    profile(options.case, options.source.resolve(), options.repetitions)
