"""One resume capability gates every dashboard resume entry point.

Issue #59 was user-visible because DECK and NETWORK offered resume before the
server had established that the historical row could actually be restored.
These tests keep the decision in the backend and require the UI to consume the
same fixed reason code instead of re-deriving readiness from category alone.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

from dashboard import server


ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "dashboard" / "index.html"
AGENT = "RetiredCodex"
AGENT_ID = 59
SESSION_ID = "01a0c437-8d07-7680-a9fb-c7dfe71a4759"


def _codex_prerequisites(monkeypatch, tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(
        json.dumps(
            {
                "type": "session_meta",
                "payload": {"id": SESSION_ID, "cwd": str(project)},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    install_home = tmp_path / "install"
    bootstrap = install_home / "bin" / "agentstack-codex-bootstrap"
    bootstrap.parent.mkdir(parents=True)
    bootstrap.write_text("#!/bin/bash\n", encoding="utf-8")
    monkeypatch.setenv("AGENTSTACK_HOME", str(install_home))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(
        server, "SESSION_INDEX_DIR", str(tmp_path / "runtime" / "session_index")
    )
    monkeypatch.setattr(server, "_codex_transcript_path", lambda _name: str(rollout))
    monkeypatch.setattr(server, "_terminal_adapter", lambda: "fixture")
    monkeypatch.setattr(
        server,
        "_codex_registration",
        lambda _name: {
            "agent_id": AGENT_ID,
            "agent_name": AGENT,
            "project_key": str(project),
            "program": "codex-cli",
        },
    )
    monkeypatch.setattr(server.shutil, "which", lambda name: f"/fixture/{name}")
    return project


def _write_private(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    path.chmod(0o600)


def test_old_codex_row_without_provenance_is_not_guessed_ready(
    monkeypatch, tmp_path
):
    project = _codex_prerequisites(monkeypatch, tmp_path)
    _write_private(
        tmp_path / "runtime" / "child-agents" / f"{AGENT}.json",
        {
            "agent_id": AGENT_ID,
            "agent_name": AGENT,
            "project_key": str(project),
            "program": "codex-cli",
            "registration_token": "owner-token",
        },
    )

    assert (
        server._resume_capability(AGENT, "codex-cli", category="retired")
        == "provenance_missing"
    )


def test_codex_row_with_verified_child_provenance_can_be_ready(
    monkeypatch, tmp_path
):
    project = _codex_prerequisites(monkeypatch, tmp_path)
    _write_private(
        tmp_path / "runtime" / "child-agents" / f"{AGENT}.json",
        {
            "agent_id": AGENT_ID,
            "agent_name": AGENT,
            "project_key": str(project),
            "program": "codex-cli",
            "registration_token": "owner-token",
            "launch_origin": "child",
            "codex_mcp_profile": "orrery-only",
        },
    )
    child_home = tmp_path / "runtime" / "child-agents" / f"{AGENT}.codex-home"
    child_home.mkdir()
    monkeypatch.setattr(
        server,
        "_codex_resume_child_home",
        lambda _session, _registration: (str(child_home), "orrery-only", False),
    )

    assert server._resume_capability(AGENT, "codex-cli", category="retired") == "ready"


def test_product_standalone_codex_row_remains_resume_ready(monkeypatch, tmp_path):
    project = _codex_prerequisites(monkeypatch, tmp_path)
    rollout = tmp_path / "rollout.jsonl"
    _write_private(
        tmp_path / "runtime" / "session_index" / f"{AGENT_ID}.json",
        {
            "schema_version": 2,
            "binding_kind": "self",
            "provider": "codex",
            "program": "codex-cli",
            "agent_id": AGENT_ID,
            "agent_name": AGENT,
            "project_key": str(project),
            "registered_by": AGENT,
            "transcript_path": str(rollout),
            "launch_origin": "standalone",
        },
    )
    token = tmp_path / "runtime" / f"agent_token_{AGENT}"
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text("owner-token", encoding="utf-8")
    token.chmod(0o600)

    assert server._resume_capability(AGENT, "codex-cli", category="finished") == "ready"


def test_product_standalone_codex_requires_private_owner_credential(
    monkeypatch, tmp_path
):
    project = _codex_prerequisites(monkeypatch, tmp_path)
    rollout = tmp_path / "rollout.jsonl"
    _write_private(
        tmp_path / "runtime" / "session_index" / f"{AGENT_ID}.json",
        {
            "schema_version": 2,
            "binding_kind": "self",
            "provider": "codex",
            "program": "codex-cli",
            "agent_id": AGENT_ID,
            "agent_name": AGENT,
            "project_key": str(project),
            "registered_by": AGENT,
            "transcript_path": str(rollout),
            "launch_origin": "standalone",
        },
    )

    assert (
        server._resume_capability(AGENT, "codex-cli", category="finished")
        == "credential_missing"
    )
    token = tmp_path / "runtime" / f"agent_token_{AGENT}"
    token.write_text("owner-token", encoding="utf-8")
    token.chmod(0o644)
    assert (
        server._resume_capability(AGENT, "codex-cli", category="finished")
        == "credential_permission"
    )


def test_cleaned_child_and_unmanaged_codex_have_distinct_capabilities(
    monkeypatch, tmp_path
):
    _codex_prerequisites(monkeypatch, tmp_path)
    monkeypatch.setattr(
        server,
        "_codex_resume_provenance",
        lambda *_args, **_kwargs: (
            {
                "launch_origin": "child",
                "codex_mcp_profile": "inherit",
            },
            None,
        ),
    )
    def missing_credential(*_args, **_kwargs):
        raise server._ResumeCapabilityError(
            "credential_missing", "retained credential is unavailable"
        )

    monkeypatch.setattr(server, "_codex_resume_child_home", missing_credential)

    assert (
        server._resume_capability(AGENT, "codex-cli", category="retired")
        == "credential_missing"
    )


def test_jump_rechecks_capability_before_it_calls_resume(monkeypatch):
    monkeypatch.setattr(server, "_agent_program", lambda _name: "codex-cli")
    monkeypatch.setattr(server, "_has_session", lambda _name: False)
    monkeypatch.setattr(
        server,
        "_resume_capability",
        lambda *_args, **_kwargs: "provenance_missing",
    )

    def forbidden(_name):
        raise AssertionError("resume must not run after a failed capability check")

    monkeypatch.setattr(server, "do_resume", forbidden)
    result = server.do_jump(AGENT)

    assert result == {
        "ok": False,
        "error": server.RESUME_CAPABILITY_MESSAGES["provenance_missing"],
        "resume_capability": "provenance_missing",
    }


def test_legacy_child_records_appear_without_claiming_an_identity(monkeypatch, tmp_path):
    runtime = tmp_path / "runtime"
    project = "fixture-project"
    records = {
        "UnregisteredChild": project,
        "RegisteredChild": project,
        "OldChild": project,
        "OtherProjectChild": "other-project",
        "MismatchedChild": project,
    }
    for name, entry_project in records.items():
        path = runtime / "child-agents" / f"{name}.json"
        _write_private(path, dict(agent_name=name if name != "MismatchedChild" else "DifferentName",
                                  project_key=entry_project))
    (runtime / "child-agents").chmod(0o700)
    expired = time.time() - 90 * 86400
    os.utime(runtime / "child-agents/OldChild.json", (expired, expired))
    (runtime / "child-agents/LinkedChild.json").symlink_to(runtime / "child-agents/UnregisteredChild.json")

    db = tmp_path / "mail.sqlite3"
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT,
                model TEXT, program TEXT, task_description TEXT, last_active_ts TEXT, retired_at TEXT);
            INSERT INTO projects VALUES (1, 'fixture-project');
            INSERT INTO agents VALUES (1, 1, 'RegisteredChild', '', 'codex-cli', '',
                datetime('now', '-1 day'), NULL);
        """)
    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "CODEX_LAUNCH_DIR", str(runtime / "codex_launches"))
    monkeypatch.setattr(server, "_project_key", lambda: project)
    monkeypatch.setattr(server, "_display_tmux_state", lambda: {})
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {})
    monkeypatch.setattr(server, "agentmail_state", lambda **_kwargs: ({}, {}))
    monkeypatch.setattr(server, "_deliverables_index", lambda: {})
    monkeypatch.setattr(server, "_name_substitutions", lambda: {})
    monkeypatch.setattr(server, "_persistent_profiles", lambda: {})
    monkeypatch.setattr(server, "_annotations", lambda: {})
    monkeypatch.setattr(server, "_terminal_adapter", lambda: "fixture")
    monkeypatch.setattr(server, "_has_session", lambda _name: False)
    monkeypatch.setattr(server, "_raw_graph", lambda: {
        "nodes": [dict(id="RegisteredChild", name="RegisteredChild", program="codex-cli",
                       model="", last_active=int(time.time()))], "edges": [], "spawn": [],
    })
    server._RESUME_CAPABILITY_CACHE.clear()

    roster = {row["name"]: row for row in server.build_agents(30)}
    assert set(roster) == {"UnregisteredChild", "RegisteredChild"}
    assert len(server.build_agents(None)) == 3
    assert roster["UnregisteredChild"]["category"] == "gone"
    assert roster["UnregisteredChild"]["program"] == ""
    assert roster["UnregisteredChild"]["mail_linked"] is False
    assert roster["UnregisteredChild"]["display_only"] is True
    assert roster["RegisteredChild"]["program"] == "codex-cli"
    assert "display_only" not in roster["RegisteredChild"]
    network = {row["name"]: row for row in server.graph_payload(30, False)["nodes"]}
    assert set(network) == set(roster)
    assert network["UnregisteredChild"]["display_only"] is True
    assert "display_only" not in network["RegisteredChild"]
    assert len(server.graph_payload(30, True)["nodes"]) == 3
    for name in roster:
        assert roster[name]["resume_capability"] == network[name]["resume_capability"] == "legacy_state_incomplete"
        assert server.do_jump(name, open_terminal=False) == server._resume_unavailable("legacy_state_incomplete")
    assert "legacy_state_incomplete:{label:" in INDEX.read_text(encoding="utf-8")


def test_finished_husk_is_preserved_when_resume_is_not_ready(monkeypatch):
    monkeypatch.setattr(server, "_agent_program", lambda _name: "codex-cli")
    monkeypatch.setattr(server, "_has_session", lambda _name: True)
    monkeypatch.setattr(server, "_terminal_adapter", lambda: "fixture")
    monkeypatch.setattr(
        server,
        "lookup_agent",
        lambda name, _rows=[{"name": AGENT, "category": "finished"}]: next((r for r in _rows if r['name'] == name), None),
    )
    monkeypatch.setattr(
        server,
        "_resume_capability",
        lambda *_args, **_kwargs: "provenance_missing",
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("an unavailable resume must not kill or attach to the husk")

    monkeypatch.setattr(server.subprocess, "run", forbidden)
    monkeypatch.setattr(server, "_focus_existing_terminal", forbidden)
    monkeypatch.setattr(server, "_open_terminal_tmux", forbidden)
    result = server.do_jump(AGENT)

    assert result["ok"] is False
    assert result["resume_capability"] == "provenance_missing"


def test_typed_capability_error_does_not_depend_on_message_text(
    monkeypatch, tmp_path
):
    _codex_prerequisites(monkeypatch, tmp_path)
    monkeypatch.setattr(
        server,
        "_codex_resume_provenance",
        lambda _name, **_kwargs: ({"launch_origin": "child"}, None),
    )

    def fail_with_stable_code(_session, _registration):
        raise server._ResumeCapabilityError(
            "identity_mismatch", "wording may change without changing the code"
        )

    monkeypatch.setattr(server, "_codex_resume_child_home", fail_with_stable_code)

    assert (
        server._resume_capability(AGENT, "codex-cli", category="retired")
        == "identity_mismatch"
    )


def test_row_capability_cache_deduplicates_independent_view_polls(monkeypatch):
    calls = []
    server._RESUME_CAPABILITY_CACHE.clear()
    now = [100.0]
    monkeypatch.setattr(server.time, "monotonic", lambda: now[0])

    def capability(name, program, *, category, verify_transcript=True):
        calls.append((name, program, category, verify_transcript))
        return "ready"

    monkeypatch.setattr(server, "_resume_capability", capability)
    first = server._resume_capability_for_row(
        AGENT, "codex-cli", category="retired"
    )
    second = server._resume_capability_for_row(
        AGENT, "codex-cli", category="retired"
    )
    now[0] += server._RESUME_CAPABILITY_CACHE_TTL + 0.1
    third = server._resume_capability_for_row(
        AGENT, "codex-cli", category="retired"
    )

    assert first == second == third == "ready"
    assert calls == [
        (AGENT, "codex-cli", "retired", False),
        (AGENT, "codex-cli", "retired", False),
    ]


def _patch_roster(monkeypatch):
    monkeypatch.setattr(
        server,
        "tmux_state",
        lambda: {
            AGENT: {
                "name": AGENT,
                "created": 100,
                "session_id": "$59",
                "activity": 200,
                "attached": False,
                "client_tty": None,
                "cmd": "zsh",
                "pane_pid": 5900,
                "title": "",
            }
        },
    )
    monkeypatch.setattr(
        server,
        "agentmail_state",
        lambda: (
            {
                AGENT: {
                    "model": "GPT 5.6",
                    "model_raw": "gpt-5.6-sol",
                    "program": "codex-cli",
                    "task": "test",
                    "last_active": 150,
                }
            },
            {},
        ),
    )
    monkeypatch.setattr(
        server,
        "_process_tree_snapshot",
        lambda: ({5900: "zsh"}, {5900: []}),
    )
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {})
    monkeypatch.setattr(server, "_deliverables_index", lambda: {})
    monkeypatch.setattr(server, "_retired_names", lambda _project: set())
    monkeypatch.setattr(server, "_name_substitutions", lambda: {})
    monkeypatch.setattr(server, "_agent_runtime", lambda *_args: {})
    monkeypatch.setattr(server, "_project_key", lambda: "")
    monkeypatch.setattr(server, "_codex_history_binding", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(server, "_persistent_profiles", lambda: {})


def test_deck_and_network_rows_use_the_backend_capability(monkeypatch):
    _patch_roster(monkeypatch)
    server._RESUME_CAPABILITY_CACHE.clear()
    calls = []

    def capability(name, program, *, category, verify_transcript=True):
        calls.append((name, program, category, verify_transcript))
        return "provenance_missing"

    monkeypatch.setattr(server, "_resume_capability", capability)
    deck = server.build_agents()[0]
    assert deck["resume_capability"] == "provenance_missing"

    monkeypatch.setattr(
        server,
        "_raw_graph",
        lambda: {
            "nodes": [
                {
                    "name": AGENT,
                    "program": "codex-cli",
                    "model": "gpt-5.6-sol",
                    "last_active": 200,
                    "retired": False,
                }
            ],
            "edges": [],
            "spawn": [],
        },
    )
    monkeypatch.setattr(server, "_annotations", lambda: {})
    network = server.graph_payload(4, True)["nodes"][0]
    assert network["resume_capability"] == "provenance_missing"
    assert calls == [(AGENT, "codex-cli", "finished", False)]


def test_network_bulk_resume_selects_only_backend_ready_rows():
    html = INDEX.read_text(encoding="utf-8")
    match = re.search(r"function selCategorize\(\)\{.*?\n\}", html, re.DOTALL)
    assert match
    harness = r"""
const selectedSet=new Set(['Ready','Old']);
const gmap=new Map([
  ['Ready',{retired:true,resumeCapability:'ready'}],
  ['Old',{retired:true,resumeCapability:'provenance_missing'}],
]);
process.stdout.write(JSON.stringify(selCategorize()));
"""
    result = subprocess.run(
        ["node", "-e", match.group(0) + "\n" + harness],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert json.loads(result.stdout) == {"exitable": [], "resumable": ["Ready"]}


def test_local_record_label_survives_network_projection_and_detail_source_selection():
    html = INDEX.read_text(encoding="utf-8")
    projection = re.search(r"Object\.assign\(g,\{model:n\.model,.*?\}\);", html, re.DOTALL)
    assert projection
    functions = []
    for name in ("bay", "tipShow", "panelAgentState", "openPanelInner"):
        match = re.search(rf"^function {name}\([^\n]*\)\{{\n.*?^\}}", html, re.MULTILINE | re.DOTALL)
        assert match, name
        functions.append(match.group(0))
    functions.append("function projectNode(n){const g={};" + projection.group(0) + "return g;}")
    harness = r"""
const assert=require('node:assert/strict');
const noop=()=>{};
const esc=value=>String(value);
const element=()=>({style:{},dataset:{},classList:{add:noop,toggle:noop},
  removeAttribute:noop,setAttribute:noop});
const elements=new Map(),gtip=element();
const TM=id=>{
  if(!elements.has(id))elements.set(id,element());
  return elements.get(id);
};
const avatarKeyOf=noop,scientistOf=noop,deckProviderLogo=noop,tipMove=noop;
const renderPanelButtons=noop,renderPanelGone=noop,renderPanelSummary=noop;
const renderAnnotEditor=noop,renderHistory24h=noop,setTab=noop;
const canKill=()=>false,isResumeCategory=category=>category==='gone';
const resumeCapabilityInfo=()=>({label:'sample',detail:'sample'});
const local={name:'LocalChildRecord',category:'gone',display_only:true};
const registered={name:'RegisteredChild',category:'gone',resume_capability:'legacy_state_incomplete'};
const gmap=new Map([local,registered].map(row=>[row.name,projectNode({...row,present:false})]));
let panelName,view='net',graphStateAt=1,deckStateAt=1,lastData=[];
const detail=name=>{openPanelInner(name);return TM('tm-meta').textContent;};

tipShow(local.name,{});
assert.match(gtip.innerHTML,/LOCAL RECORD/);
tipShow(registered.name,{});
assert.match(gtip.innerHTML,/○ REGISTERED/);
assert.equal(detail(registered.name),'○ REGISTERED · last event —');

// NETWORK is current even if DECK still has a row for the same name.
lastData=[{name:local.name,category:'gone'},registered];
assert.equal(detail(local.name),'LOCAL RECORD');
view='deck';
lastData=[local,registered];
gmap.set(local.name,projectNode({name:local.name,present:false}));
assert.equal(detail(local.name),'LOCAL RECORD');
assert.equal(detail(registered.name),'○ SHELL');
assert.match(bay(local,0),/<s>LOCAL RECORD<\/s>/);
assert.match(bay(registered,0),/<s>○ SHELL<\/s>/);
assert.match(bay({...registered,running:true,effort_unavailable:'unsupported'},0),/This model has no selectable effort\./);
assert.match(bay({...registered,running:true,effort_unavailable:'unreported'},0),/Effort choices are unavailable for this model\./);
"""
    result = subprocess.run(["node", "-e", "\n".join(functions) + "\n" + harness],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_deck_and_detail_render_fixed_capability_reason():
    html = INDEX.read_text(encoding="utf-8")
    assert "RESUME_CAPABILITY_INFO" in html
    assert "a.resume_capability" in html
    assert "g.resumeCapability" in html
    assert "verification_required" in html
    assert "VERIFY & RESUME" in html
    assert "RESUME UNAVAILABLE" in html


def test_claude_display_defers_scan_then_reuses_mtime_keyed_result(
    monkeypatch, tmp_path
):
    name = "RetiredClaude"
    project = tmp_path / "project"
    project.mkdir()
    transcript_dir = tmp_path / "claude-projects" / "fixture"
    transcript_dir.mkdir(parents=True)
    transcript = transcript_dir / "01a0c437-8d07-7680-a9fb-c7dfe71a4759.jsonl"
    transcript.write_text(
        json.dumps({"cwd": str(project), "agent_name": name}) + "\n",
        encoding="utf-8",
    )
    claude = tmp_path / "claude"
    claude.write_text("", encoding="utf-8")

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    token = runtime / f"agent_token_{name}"
    token.write_text("fixture-owner-token", encoding="utf-8")
    token.chmod(0o600)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "_claude_registration", lambda _n: {
        "agent_id": 73, "agent_name": name, "project_key": str(project), "program": "claude-code",
    })
    monkeypatch.setattr(server, "CLAUDE_PROJECTS", str(transcript_dir.parent))
    monkeypatch.setattr(server, "ABS_CLAUDE", str(claude))
    monkeypatch.setattr(server, "_terminal_adapter", lambda: "fixture")
    monkeypatch.setattr(server, "_indexed_transcript", lambda _name: None)
    monkeypatch.setattr(server, "_agent_window", lambda _name: (0, 0))
    monkeypatch.setattr(
        server.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1, stdout=""),
    )
    from _legacy_dashboard_transport import install_legacy_transport
    install_legacy_transport(monkeypatch, tmp_path, server, lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr=""))
    server._TPATH_CACHE.clear()
    server._TPATH_OWNER.clear()
    server._RESUME_CAPABILITY_CACHE.clear()
    server._CLAUDE_TRANSCRIPT_CATALOG_CACHE.update(
        checked_at=0.0, root="", key=None
    )

    assert (
        server._resume_capability_for_row(
            name, "claude-code", category="retired"
        )
        == "verification_required"
    )
    assert (
        server._resume_capability(name, "claude-code", category="retired")
        == "ready"
    )

    def forbidden_scan(*_args, **_kwargs):
        raise AssertionError("a confirmed display result rescanned transcript content")

    monkeypatch.setattr(server, "_scan_selfref", forbidden_scan)
    assert (
        server._resume_capability_for_row(
            name, "claude-code", category="retired"
        )
        == "ready"
    )

    # A new transcript invalidates the project-directory mtime key. Display
    # goes back to the honest deferred state without performing the scan.
    (transcript_dir / "new-session.jsonl").write_text("{}\n", encoding="utf-8")
    server._CLAUDE_TRANSCRIPT_CATALOG_CACHE["checked_at"] = 0.0
    assert (
        server._resume_capability_for_row(
            name, "claude-code", category="retired"
        )
        == "verification_required"
    )


def test_jump_ignores_deferred_display_cache_and_resumes_in_one_call(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_agent_program", lambda _name: "claude-code")
    monkeypatch.setattr(server, "_has_session", lambda _name: False)
    server._RESUME_CAPABILITY_CACHE.clear()
    server._RESUME_CAPABILITY_CACHE[
        ("RetiredClaude", "claude-code", "gone", ("catalog",))
    ] = (time.monotonic(), "verification_required")

    def capability(name, program, *, category, verify_transcript=True):
        calls.append((name, program, category, verify_transcript))
        return "ready"

    monkeypatch.setattr(server, "_resume_capability", capability)
    monkeypatch.setattr(
        server,
        "do_resume",
        lambda name: {"ok": True, "resumed": name},
    )

    assert server.do_jump("RetiredClaude") == {
        "ok": True,
        "resumed": "RetiredClaude",
    }
    assert calls == [("RetiredClaude", "claude-code", "gone", True)]


def test_claude_failed_full_verification_is_cached_as_no_history(
    monkeypatch, tmp_path
):
    name = "RetiredClaude"
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    token = runtime / f"agent_token_{name}"
    token.write_text("fixture-owner-token", encoding="utf-8")
    token.chmod(0o600)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "_claude_registration", lambda _n: {
        "agent_id": 73, "agent_name": name, "project_key": str(tmp_path), "program": "claude-code",
    })

    transcript_dir = tmp_path / "claude-projects" / "fixture"
    transcript_dir.mkdir(parents=True)
    (transcript_dir / "00000000-0000-0000-0000-000000000001.jsonl").write_text(
        "{}\n", encoding="utf-8"
    )
    claude = tmp_path / "claude"
    claude.write_text("", encoding="utf-8")
    monkeypatch.setattr(server, "CLAUDE_PROJECTS", str(transcript_dir.parent))
    monkeypatch.setattr(server, "ABS_CLAUDE", str(claude))
    monkeypatch.setattr(server, "_terminal_adapter", lambda: "fixture")
    monkeypatch.setattr(server, "_indexed_transcript", lambda _name: None)
    monkeypatch.setattr(server, "_agent_window", lambda _name: (0, 0))
    monkeypatch.setattr(
        server.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1, stdout=""),
    )
    from _legacy_dashboard_transport import install_legacy_transport
    install_legacy_transport(monkeypatch, tmp_path, server, lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr=""))
    server._TPATH_CACHE.clear()
    server._TPATH_OWNER.clear()
    server._RESUME_CAPABILITY_CACHE.clear()
    server._CLAUDE_TRANSCRIPT_CATALOG_CACHE.update(
        checked_at=0.0, root="", key=None
    )

    assert (
        server._resume_capability(name, "claude-code", category="retired")
        == "no_history"
    )

    def forbidden_scan(*_args, **_kwargs):
        raise AssertionError("a confirmed no-history result rescanned transcripts")

    monkeypatch.setattr(server, "_scan_selfref", forbidden_scan)
    assert (
        server._resume_capability_for_row(
            name, "claude-code", category="retired"
        )
        == "no_history"
    )


def _large_retired_claude_roster(
    monkeypatch, tmp_path: Path, target=server
) -> None:
    """Install a production-shaped cold roster without touching real state."""

    db = tmp_path / "mail.sqlite3"
    with sqlite3.connect(db) as con:
        con.executescript(
            """
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY,
                project_id INTEGER,
                name TEXT,
                model TEXT,
                program TEXT,
                task_description TEXT,
                inception_ts TEXT,
                last_active_ts TEXT,
                retired_at TEXT
            );
            INSERT INTO projects VALUES (1, 'fixture-project');
            """
        )
        # Keep the roster inside the server's SQLite-clock history window.
        con.executemany(
            """
            INSERT INTO agents VALUES (?, 1, ?, 'claude-sonnet-5',
                'claude-code', '', datetime('now', '-22 days'),
                datetime('now', '-1 day'), datetime('now', '-1 day', '+1 minute'))
            """,
            [(index + 1, f"RetiredClaude{index:02d}") for index in range(60)],
        )

    transcripts = tmp_path / "claude-projects" / "fixture"
    transcripts.mkdir(parents=True)
    for index in range(3000):
        (transcripts / f"00000000-0000-0000-0000-{index:012d}.jsonl").write_text(
            "{}\n", encoding="utf-8"
        )

    claude = tmp_path / "claude"
    claude.write_text("", encoding="utf-8")
    monkeypatch.setattr(target, "DB_PATH", str(db))
    monkeypatch.setattr(target, "CLAUDE_PROJECTS", str(tmp_path / "claude-projects"))
    monkeypatch.setattr(target, "SESSION_INDEX_DIR", str(tmp_path / "session-index"))
    monkeypatch.setattr(target, "ABS_CLAUDE", str(claude))
    monkeypatch.setattr(target, "tmux_state", lambda: {})
    monkeypatch.setattr(target, "_codex_app_runtimes", lambda: {})
    monkeypatch.setattr(target, "_deliverables_index", lambda: {})
    monkeypatch.setattr(target, "_name_substitutions", lambda: {})
    monkeypatch.setattr(target, "_persistent_profiles", lambda: {})
    monkeypatch.setattr(target, "_project_key", lambda: "fixture-project")
    monkeypatch.setattr(target, "_terminal_adapter", lambda: "fixture")
    target._RETIRED_AT_CACHE.clear()
    for name in (
        "_RESUME_CAPABILITY_CACHE",
        "_TPATH_CACHE",
        "_TPATH_OWNER",
    ):
        cache = getattr(target, name, None)
        if cache is not None:
            cache.clear()
    catalog_cache = getattr(target, "_CLAUDE_TRANSCRIPT_CATALOG_CACHE", None)
    if catalog_cache is not None:
        catalog_cache.update(checked_at=0.0, root="", key=None)


def test_large_retired_claude_roster_never_scans_transcripts(monkeypatch, tmp_path):
    """DECK/NETWORK polling must not read every transcript for every row."""

    _large_retired_claude_roster(monkeypatch, tmp_path)

    def forbidden_scan(*_args, **_kwargs):
        raise AssertionError("display polling entered the transcript content scanner")

    transcript_root = Path(server.CLAUDE_PROJECTS)
    scandir = server.os.scandir
    listdir = server.os.listdir
    catalog_scans = []

    def check_directory(path):
        if isinstance(path, int):
            return
        directory = Path(path)
        if directory == transcript_root:
            catalog_scans.append(directory)
        elif directory.is_relative_to(transcript_root):
            forbidden_scan()

    def guarded_scandir(path="."):
        check_directory(path)
        return scandir(path)

    def guarded_listdir(path="."):
        check_directory(path)
        return listdir(path)

    monkeypatch.setattr(server, "_scan_selfref", forbidden_scan)
    monkeypatch.setattr(server, "_all_transcripts", forbidden_scan)
    monkeypatch.setattr(server.os, "scandir", guarded_scandir)
    monkeypatch.setattr(server.os, "listdir", guarded_listdir)
    # Cache expiry is unrelated to the amount of filesystem work a cold
    # poll does. Hold the dashboard's clock still while counting that work.
    monkeypatch.setattr(server, "time", SimpleNamespace(
        **{**vars(time), "monotonic": lambda: 1.0}
    ))
    deck = server.build_agents(30)
    assert len(deck) == 60
    assert len(catalog_scans) == 1

    server._RESUME_CAPABILITY_CACHE.clear()
    server._CLAUDE_TRANSCRIPT_CATALOG_CACHE.update(checked_at=0.0, root="", key=None)
    catalog_scans.clear()
    monkeypatch.setattr(
        server,
        "_raw_graph",
        lambda: {
            "nodes": [
                {
                    "name": f"RetiredClaude{index:02d}",
                    "program": "claude-code",
                    "model": "claude-sonnet-5",
                    "last_active": 1,
                    "retired": True,
                }
                for index in range(60)
            ],
            "edges": [],
            "spawn": [],
        },
    )
    monkeypatch.setattr(server, "_annotations", lambda: {})
    network = server.graph_payload(30, True)
    assert len(network["nodes"]) == 60
    assert len(catalog_scans) == 1
