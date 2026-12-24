"""The cockpit's graph poll must not cost a per-row recomputation (AUDIT 2026-10-01).

The ORRERY cockpit polls `/api/graph?all=1&spawn_only=1` every 6 s. The
dashboard computed resume capability for every one of ~2,000 rows, opening
SQLite once or twice per row, and then discarded all of it for `spawn_only`.
Overlapping polls contended on the GIL and SQLite's mutex until one request
took over 10 s and the cockpit's 6 s timeout re-fired it.
"""
from __future__ import annotations

from http.server import ThreadingHTTPServer
import json
import pathlib
import sqlite3
import threading
import time
import urllib.error
import urllib.request

import pytest

import dashboard.server as server
from dashboard import display_cache

ROWS = 2000


@pytest.fixture
def roster(monkeypatch, tmp_path):
    """A production-shaped roster: 2,000 retired Claude and Codex rows."""
    db = tmp_path / "mail.sqlite3"
    names = [f"Agent{index:04d}" for index in range(ROWS)]
    programs = ["claude-code" if index % 2 else "codex-cli" for index in range(ROWS)]
    with sqlite3.connect(db) as con:
        con.executescript(
            """
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, model TEXT,
                program TEXT, task_description TEXT, inception_ts TEXT,
                last_active_ts TEXT, retired_at TEXT
            );
            INSERT INTO projects VALUES (1, 'fixture-project'), (2, 'other-project');
            """
        )
        con.executemany(
            "INSERT INTO agents VALUES (?, 1, ?, 'fixture-model', ?, 'task', "
            "'2026-09-01 00:00:00', '2026-09-22 00:00:00', '2026-09-22 00:01:00')",
            [(index + 1, name, program) for index, (name, program) in enumerate(zip(names, programs))],
        )
        # The same name in another project, more recently active: an
        # unscoped id lookup takes it, a project-scoped one must not.
        con.execute(
            "INSERT INTO agents VALUES (?, 2, 'Agent0001', 'other', 'claude-code', '', "
            "'2026-09-01 00:00:00', '2026-09-30 00:00:00', NULL)",
            (ROWS + 1,),
        )
    spawn = [{"source": names[index], "target": names[index + 1]} for index in range(0, 40, 2)]
    graph = {
        "nodes": [{"name": name, "program": program, "model": "fixture-model",
                   "last_active": 1_790_000_000 + index, "retired": True}
                  for index, (name, program) in enumerate(zip(names, programs))],
        "edges": [], "spawn": spawn,
    }
    (tmp_path / "claude-projects").mkdir()
    claude = tmp_path / "claude"
    claude.write_text("", encoding="utf-8")
    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "CLAUDE_PROJECTS", str(tmp_path / "claude-projects"))
    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(tmp_path / "session-index"))
    monkeypatch.setattr(server, "ABS_CLAUDE", str(claude))
    monkeypatch.setattr(server, "_raw_graph", lambda **kwargs: graph)
    for name, value in (("tmux_state", {}), ("_display_tmux_state", {}), ("_codex_app_runtimes", {}), ("_deliverables_index", {}),
                        ("_name_substitutions", {}), ("_persistent_profiles", {}), ("_annotations", {})):
        monkeypatch.setattr(server, name, lambda value=value: value)
    monkeypatch.setattr(server, "_project_key", lambda: "fixture-project")
    monkeypatch.setattr(server, "_terminal_adapter", lambda: "fixture")
    server._RETIRED_AT_CACHE.clear()
    server._RESUME_CAPABILITY_CACHE.clear()
    monkeypatch.setattr(server, "_AGENTS_REUSE", server._DisplayReuse(4.0))
    monkeypatch.setattr(server, "_GRAPH_REUSE", server._DisplayReuse(4.0))
    opened = []
    original = server._db

    def counting_db():
        opened.append(1)
        return original()

    monkeypatch.setattr(server, "_db", counting_db)
    return {"names": names, "spawn": spawn, "opened": opened, "db": db}


@pytest.mark.parametrize('check', ['count', 'closed'])
def test_dsh_roster_uses_bounded_closed_database_connections(roster, monkeypatch, check):
    con=sqlite3.connect(roster['db'])
    try:
        con.execute("UPDATE agents SET program='dsh' WHERE project_id=1")
        con.commit()
    finally:
        con.close()
    connections=[]
    original=sqlite3.connect
    def tracked(*args, **kwargs):
        connection=original(*args, **kwargs)
        connections.append(connection)  # Retain references so GC cannot hide an unclosed connection.
        return connection
    monkeypatch.setattr(sqlite3, 'connect', tracked)
    try:
        assert len(server.build_agents(None)) == ROWS
        if check == 'count':
            assert len(connections) <= 10, len(connections)
        else:
            for connection in connections:
                with pytest.raises(sqlite3.ProgrammingError, match='closed'):
                    connection.execute('SELECT 1')
    finally:
        for connection in connections:
            connection.close()


@pytest.fixture
def http():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield lambda path: json.loads(urllib.request.urlopen(
            f"http://127.0.0.1:{httpd.server_port}{path}", timeout=30).read())
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_spawn_only_poll_does_no_per_row_work(roster, http, monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_resume_capability_for_row", lambda *a, **k: calls.append(a) or "ready")
    started = time.perf_counter()
    payload = http("/api/graph?all=1&spawn_only=1")
    elapsed = time.perf_counter() - started
    assert payload["spawn"] == roster["spawn"] and payload["spawn_only"] is True
    assert payload["nodes"] == [] and payload["edges"] == []
    assert calls == [] and roster["opened"] == []
    assert elapsed < 1.0


def test_spawn_only_keeps_the_recency_window(roster, http):
    """Without all=1 only edges between recently active (or running) rows remain."""
    payload = http("/api/graph?days=0.00001&spawn_only=1")
    full = server.graph_payload(0.00001, False)
    assert payload["spawn"] == full["spawn"]


@pytest.mark.parametrize("surface", ["graph", "agents"])
def test_one_poll_reads_the_registrations_once(roster, surface):
    if surface == "graph":
        rows = server.graph_payload(4, True)["nodes"]
    else:
        rows = server.build_agents(None)
    assert len(rows) == ROWS
    # Before: about one or two connections per row (3,000+ for 2,000 rows).
    assert len(roster["opened"]) <= 10, len(roster["opened"])


def test_batched_lookups_answer_like_the_per_row_ones(roster):
    rows = {row["name"]: row for row in server.graph_payload(4, True)["nodes"]}
    server._RESUME_CAPABILITY_CACHE.clear()
    sample = roster["names"][:50]
    for name in sample:
        program = rows[name]["program"]
        assert rows[name]["resume_capability"] == server._resume_capability(
            name, program, category="retired", verify_transcript=False)
    with server._registration_batch():
        for name in sample + ["Missing"]:
            batched = (server._agent_id_for_name(name), server._claude_registration(name),
                       server._codex_registration(name))
            with server._registration_batch(enabled=False):
                direct = (server._agent_id_for_name(name), server._claude_registration(name),
                          server._codex_registration(name))
            assert batched == direct, name


def test_graph_cold_followers_share_the_running_computation(roster, http, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    joined = threading.Semaphore(0)
    calls = []
    real_graph, wait = server.graph_payload, display_cache.wait

    def slow(*args, **kwargs):
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return real_graph(*args, **kwargs)

    def observe_wait(*args, **kwargs):
        joined.release()
        return wait(*args, **kwargs)

    monkeypatch.setattr(server, "graph_payload", slow)
    monkeypatch.setattr(display_cache, "wait", observe_wait)
    results = []
    threads = [threading.Thread(target=lambda: results.append(http("/api/graph?all=1")))
               for _ in range(3)]
    threads[0].start()
    try:
        assert entered.wait(5)
        for thread in threads[1:]:
            thread.start()
        for _ in threads[1:]:
            assert joined.acquire(timeout=5)
    finally:
        release.set()
        for thread in threads:
            if thread.ident is not None:
                thread.join(timeout=10)
    assert calls == [1]
    assert len(results) == 3 and results[0] == results[1] == results[2]


def without_batching(monkeypatch):
    monkeypatch.setattr(server, "_batched_registrations", lambda: None)


@pytest.mark.parametrize("days,show_all", [(4, True), (0.00001, False)])
def test_graph_payload_is_unchanged_by_the_batched_read(roster, monkeypatch, days, show_all):
    """What NETWORK and the cockpit show stays the same, row for row."""
    batched = server.graph_payload(days, show_all)
    server._RESUME_CAPABILITY_CACHE.clear()
    without_batching(monkeypatch)
    direct = server.graph_payload(days, show_all)
    assert batched == direct


def test_agents_payload_is_unchanged_by_the_batched_read(roster, monkeypatch):
    batched = server.build_agents(None)
    server._RESUME_CAPABILITY_CACHE.clear()
    without_batching(monkeypatch)
    assert server.build_agents(None) == batched


def test_slow_agents_refresh_logs_the_main_phases_once(roster, monkeypatch, caplog):
    clock = [100.0]
    mail = server.agentmail_state

    def time_mail():
        clock[0] += 2.5
        return mail()

    monkeypatch.setattr(server.time, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(server, "agentmail_state", time_mail)
    server.build_agents(None)
    lines = [row.message for row in caplog.records if "Slow /api/agents refresh" in row.message]
    assert len(lines) == 1 and "total_ms=2500 mail_ms=2500" in lines[0]


@pytest.mark.parametrize("query", ["all=1", "days=4", "days=0.00001"])
def test_spawn_only_body_is_the_full_payloads_lineage(roster, http, query):
    """spawn_only returns exactly what it returned when cut from the full payload."""
    lineage = http(f"/api/graph?{query}&spawn_only=1")
    full = http(f"/api/graph?{query}")
    for body in (lineage, full):
        body.pop("ts")
    assert lineage == {"nodes": [], "edges": [], "spawn": full["spawn"], "spawn_only": True,
                       "timestamp_diagnostics": full["timestamp_diagnostics"],
                       "degraded": full["degraded"]}


def test_a_cold_follower_waits_at_most_the_limit(monkeypatch):
    reuse = server._DisplayReuse(4.0)
    monkeypatch.setattr(reuse, "WAIT_LIMIT", 0.1)
    entered, release = threading.Event(), threading.Event()

    def compute():
        entered.set()
        assert release.wait(5)
        return b"late"

    results = []
    leader = threading.Thread(target=lambda: results.append(reuse.get(("k",), compute)))
    leader.start()
    try:
        assert entered.wait(5)
        with pytest.raises(server._DisplayBusy):
            reuse.get(("k",), pytest.fail)
    finally:
        release.set()
        leader.join(timeout=10)
    assert results == [b"late"]


def test_busy_poll_gets_503_with_retry_after(roster, http, monkeypatch):
    def busy(_key, _compute, *, deadline=None):
        raise server._DisplayBusy()

    for reuse, path in ((server._AGENTS_REUSE, "/api/agents"),
                        (server._GRAPH_REUSE, "/api/graph?all=1&spawn_only=1")):
        monkeypatch.setattr(reuse, "get", busy)
        with pytest.raises(urllib.error.HTTPError) as caught:
            http(path)
        assert caught.value.code == 503
        assert caught.value.headers["Retry-After"] == "1"
        assert json.loads(caught.value.read()) == {"error": "busy", "retry": True}


@pytest.mark.parametrize("function,endpoint", [("async function netTick(){", "'/api/graph?'")])
def test_network_keeps_its_view_when_busy(function, endpoint):
    """A 503 busy must not drop NETWORK into its error path."""
    html = (pathlib.Path(server.__file__).with_name("index.html")).read_text(encoding="utf-8")
    body = html[html.index(function):]
    body = body[:body.index("\n}\n")]
    # Both polls fetch in a Promise.all (the graph also asks for the peer
    # snapshot) and the busy branch sets a retry stage before returning. The
    # contract is the guard running before the body is parsed, not the exact
    # one-line spelling.
    fetch = body.index(endpoint)
    json_at = body.index("await r.json()", fetch)
    guard = body.index("if(r.status===503)", fetch)
    assert guard < json_at
    assert "return" in body[guard:json_at]


def test_network_shows_graph_error_instead_of_a_successful_empty_count():
    """NETWORKはHTTP成功の空graphでも解決エラーを正常な0件に見せない。"""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    html = pathlib.Path(server.__file__).with_name("index.html").read_text()
    body = html[html.index("async function netTick(){"):]
    body = body[:body.index("\n}\n") + 2]
    harness = r"""
const info={innerHTML:'',textContent:'',style:{},hidden:false};
const document={getElementById:()=>info};
const window={};
const gmap=new Map(),gEls={node:new Map()};
let gWin='all',gWinLabel='',graphStateAt,gedges=[],gspawn=[],netSignalLost=false;
let netTicker={settled:false,running:false,start(){},settle(){},stop(){},setStage(){}};
let netRenderKey=JSON.stringify([[],[],[]]);
let netSuspended=false,fitPending=false,viewUserAdjusted=false;
const LWMUL=1,NSIZE=13,SIM=0,drag=null;
const netDims=()=>({w:800,h:600}),refreshPanelButtons=()=>{};
const renderCrew=()=>{},syncPeerLegend=()=>{},syncMultiMachineControls=()=>{};
const esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
// The incremental NETWORK path (2026-12-08) uses these helpers. The harness
// only exercises the error/degraded branch, so the DOM patching is inert.
const netComputeRoles=()=>{},netRebuildNode=()=>{},netPatchNode=()=>{};
const netPairSet=()=>new Set(),netSamePairSet=()=>true,netEdgeOrderStable=()=>true;
const netNodeShapeKey=()=>'',netNodePaintKey=()=>'',fitAnnotPills=()=>{};
const buildEls=()=>{},runSim=()=>{},fitView=()=>{},scheduleFit=()=>{};
window.OrreryNetworkCore={collectMachines:()=>[],paintMailCounts:()=>{}};
let payload={nodes:[],edges:[],spawn:[],degraded:true,error:'Project <missing> not found'};
const fetch=async()=>({status:200,ok:true,json:async()=>payload});
"""
    script = harness + body + r"""
(async()=>{
 await netTick();
 const failed=info.innerHTML;
 payload={nodes:[],edges:[],spawn:[],degraded:false,total:0};
 await netTick();
 console.log(JSON.stringify({failed,recovered:info.innerHTML,caught:info.textContent}));
})().catch(e=>{console.error(e);process.exit(1)});
"""
    result = subprocess.run([node, "-e", script], capture_output=True, text=True,
                            check=True, timeout=10)
    displayed = json.loads(result.stdout)
    assert "DEGRADED" in displayed["failed"]
    assert "Project &lt;missing&gt; not found" in displayed["failed"]
    assert "nodes" not in displayed["failed"]
    assert "<missing>" not in displayed["failed"]
    assert "DEGRADED" not in displayed["recovered"]
    assert "<b>0</b> nodes" in displayed["recovered"]
    assert displayed["caught"] == ""


def test_live_first_defers_historical_card_details_until_full_request(roster, http, monkeypatch):
    calls = []
    original = server._agent_card_fields

    def card(row, *args, **kwargs):
        calls.append(row["name"])
        return original(row, *args, **kwargs)

    monkeypatch.setattr(server, "_agent_card_fields", card)
    live = http("/api/agents?days=all&scope=live")
    assert live["agents"] == []
    assert set(live["retired"]) == set(roster["names"])
    assert calls == []
    full = http("/api/agents?days=all")
    assert len(full["agents"]) == ROWS
    assert all("resume_capability" in row and "history_binding" in row for row in full["agents"])
    assert len(calls) == ROWS
    assert full["ts"] == live["ts"]
    assert http("/api/agents?days=all&scope=live") == live
    assert len(calls) == ROWS


def test_similarity_is_opt_in_and_shares_graph_cache(http, monkeypatch):
    from dashboard.network_similarity import Similarity

    calls = []
    nodes = [dict(name=name, task="図の作成", running=True) for name in ("One", "Two")]
    nodes.append(dict(name="Internal", task="図の作成", running=True, program="agentstack-selftest"))

    def graph(days, show_all, spawn_only, reader):
        calls.append(spawn_only)
        return {"nodes": [] if spawn_only else nodes, "edges": [], "spawn": []}

    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "_graph_response", graph)
    monkeypatch.setattr(server, "similarity", Similarity())
    monkeypatch.setattr(server, "_GRAPH_REUSE", server._DisplayReuse(30.))
    assert "similarity" not in http("/api/graph")
    assert not server.similarity.result
    short = http("/api/graph?similarity=only")
    full = http("/api/graph?similarity=1")
    assert short == {"similarity": full["similarity"]}
    assert short["similarity"]["eligible"] == ["One", "Two"]
    assert short["similarity"]["pairs"] == [["One", "Two", 1.]]
    assert "similarity" not in http("/api/graph?spawn_only=1&similarity=only")
    assert http("/api/graph?similar_to=One")["matches"] == [["Two", 1.]]
    assert "similarity" not in http("/api/graph?spawn_only=1&similarity=1")
    assert calls == [False, True]
