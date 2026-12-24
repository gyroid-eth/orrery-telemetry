"""Resume a stopped agent's conversation, under the same name, on another model."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import dashboard.provider_server as provided
from dashboard import server
from hooks import child_resume
import test_claude_resume_mail as claude_mail
from test_claude_resume_mail import resume  # noqa: F401 - fixture
import test_codex_resume_flags as codex_flags
from test_codex_resume_flags import policy_env  # noqa: F401 - fixture
from test_native_child_resume import child as native_child

SID = "11111111-2222-4333-8444-555555555555"
FLAGGED = ("claude-code", "codex-cli")


@pytest.fixture(autouse=True)
def private_folders():
    """A resume refuses folders that others can write to, which a umask of 0002 would make."""
    before = os.umask(0o022)
    yield
    os.umask(before)


@pytest.fixture(params=["claude-code", "codex-cli", "antigravity", "dsh", "hermes"])
def stopped(request, monkeypatch, tmp_path):
    program, name = request.param, "FirstAgent"
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "no-install"))  # Else it reads the ORRERY installed on this PC.
    if program in ("dsh", "hermes"):
        runtime, state, document, _event = native_child(tmp_path, name, program, SID)
        document.update(manifest_file="/fixture/manifest.json", effort="low", url_index=0, url_key="old-server")
        child_resume._atomic_json(Path(state["harness_state_dir"]) / "input.json", document)
    else:
        runtime = tmp_path / "runtime"
        state = {"schema_version": 1, "launch_origin": "child", "program": program, "agent_name": name, "agent_id": 73,
                 "provider": {"claude-code": "claude", "codex-cli": "codex"}.get(program, program),
                 "project_key": "/fixture/project", "registration_token": "fixture-token",
                 **({"gemini_launch": {"model": "fixture-model", "effort": "low"}} if program == "antigravity" else {})}
    path = runtime / "child-agents" / f"{name}.json"
    child_resume._atomic_json(path, state)

    class World:
        live, category, mail, spawned, resumed = False, "gone", [], [], []
        resume = {"ok": True, "action": "resumed"}

        def saved(self):
            state = json.loads(path.read_text())
            return json.loads((Path(state["harness_state_dir"]) / "input.json").read_text()) if program in (
                "dsh", "hermes") else state.get("gemini_launch", {})

    world = World()
    world.name, world.program, world.mail, world.spawned, world.resumed = name, program, [], [], []
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "_child_resume_module", lambda: child_resume)
    monkeypatch.setattr(server, "_child_session_live", lambda *_a: world.live)
    monkeypatch.setattr(server, "lookup_agent", lambda _name: {"category": world.category})
    monkeypatch.setattr(server, "_resume_capability", lambda *_a, **_k: "ready")
    monkeypatch.setattr(server, "_resume_registration", lambda *_a: {"agent_id": 73, "model": "fixture-model"})
    monkeypatch.setattr(server, "_register_claude_resume", lambda _name, row, _token: world.mail.append(row["model"]))
    monkeypatch.setattr(server, "_claude_asks_first", lambda _name: False)
    monkeypatch.setattr(server, "_do_jump", lambda _name, **options: world.resumed.append(
        (" ".join(options.get("launch_model", ())) or None, world.saved().get("model"))) or dict(world.resume))
    monkeypatch.setattr(server, "do_spawn", lambda payload, *, model_only: world.spawned.append(payload) or {
        "ok": True, "model": payload["model"], "effort": payload.get("effort", "")})
    catalog = server._standard_catalog_module()
    monkeypatch.setattr(catalog, "discover_catalog", lambda *_a, **_k: [
        {"id": world.saved().get("backend_id"), "models": [
            {"id": "next-model", "url_index": index, "url_key": key} for index, key in enumerate(["old-server", "other"])]}])
    monkeypatch.setattr(catalog.thin_launcher(), "selection", lambda *a: {"url_index": a[5], "url_key": a[7], "server_url": "https://fixture"})
    return world


def test_each_harness_resumes_on_the_chosen_model(stopped):
    result = server.do_jump(stopped.name, model="next-model", open_terminal=False)
    assert result["ok"] and result["model"] == "next-model" and "warning" not in result
    assert result["effort"] == "default"
    flagged = stopped.program in FLAGGED  # The others read their saved launch.
    flag = "--model" if stopped.program == "claude-code" else "-m"
    assert stopped.resumed == [(f"{flag} next-model", None) if flagged else (None, "next-model")]
    assert stopped.spawned[0]["dry_run"] is True and stopped.spawned[0]["standalone"] is True

    assert stopped.mail == (["next-model"] if stopped.program == "antigravity" else [])
    if stopped.program in ("dsh", "hermes"):
        saved = stopped.saved()
        assert saved["url_key"] == "old-server" and "effort" not in saved
        assert ("model_switch" in saved) is (stopped.program == "dsh")


def test_a_cli_that_closes_before_the_message_leaves_the_launch_as_it_was(stopped, monkeypatch):
    before = {key: stopped.saved().get(key) for key in ("model", "effort", "url_key")}

    def closed(*_a):
        raise RuntimeError("closed again")
    monkeypatch.setattr(server, "_say", closed)
    with pytest.raises(RuntimeError):
        server._jump_with_model(stopped.name, child_resume, "next-model", open_terminal=False, say="go on")
    assert {key: stopped.saved().get(key) for key in before} == before


def test_each_harness_takes_the_chosen_effort_and_server(stopped):
    result = server._jump_with_model(stopped.name, child_resume, "next-model", open_terminal=False, effort="high", url_key="other")
    assert result["ok"] and result["effort"] == "high"
    if stopped.program in FLAGGED:
        assert stopped.resumed[0][0] == {"claude-code": "--model next-model --effort high",
                                         "codex-cli": "-m next-model -c model_reasoning_effort=high"}[stopped.program]
    else:
        assert stopped.saved()["effort"] == "high"
    if stopped.program in ("dsh", "hermes"):
        assert stopped.saved()["url_key"] == "other"


def test_the_answer_names_an_effort_only_when_the_start_gets_it(stopped, monkeypatch):
    monkeypatch.setattr(server, "do_spawn", lambda payload, **_k: {"ok": True, "model": payload["model"], "effort": "high"})
    result = server.do_jump(stopped.name, model="next-model", open_terminal=False)
    assert result["effort"] == ("default" if stopped.program in FLAGGED else "high")
    assert stopped.program in FLAGGED or stopped.saved()["effort"] == "high"


def test_an_open_agent_is_refused_and_nothing_changes(stopped):
    stopped.live, stopped.category = True, "agent"
    result = server.do_jump(stopped.name, model="next-model")
    assert not result["ok"] and "Exit it first" in result["error"]
    assert stopped.resumed == [] and stopped.saved().get("model") != "next-model"


def test_a_model_that_is_not_offered_is_refused_before_any_change(stopped, monkeypatch):
    monkeypatch.setattr(server, "do_spawn", lambda _payload, **_k: {"ok": False, "error": "configured URL/model selection is unavailable"})
    result = server.do_jump(stopped.name, model="next-model")
    assert not result["ok"] and "next-model is not available for FirstAgent" in result["error"]
    assert stopped.resumed == [] and stopped.mail == [] and stopped.saved().get("model") != "next-model"


@pytest.mark.parametrize("failure", ["answer", "exception"])
def test_a_failed_start_puts_the_saved_model_and_effort_back(stopped, monkeypatch, failure):
    before = stopped.saved()
    stopped.resume = {"ok": False, "error": "fixture failure"}
    if failure == "exception":
        monkeypatch.setattr(server, "_do_jump", lambda *_a, **_k: (_ for _ in ()).throw(ValueError("fixture failure")))
    assert not server.do_jump(stopped.name, model="next-model")["ok"]
    after = stopped.saved()
    switch = after.pop("model_switch", None)  # dsh's log may already name the model that failed.
    assert after == before and (switch or {}).get("model") == (before["model"] if stopped.program == "dsh" else None)


def test_a_start_that_may_be_open_keeps_the_new_model(stopped):
    stopped.resume = {"ok": False, "error": "check its terminal", "resume_confirmation_pending": True}
    server.do_jump(stopped.name, model="next-model")
    assert stopped.program in FLAGGED or stopped.saved()["model"] == "next-model"


@pytest.mark.parametrize("mail", [True, False])
def test_claude_starts_with_the_model(resume, monkeypatch, mail):  # noqa: F811
    runtime, registration, launches, calls = resume
    claude_mail.child(runtime, registration)
    if not mail:
        (runtime / f"agent_token_{claude_mail.NAME}").unlink()
    monkeypatch.setattr(server, "lookup_agent", lambda _name: {"category": "gone", "program": "claude-code"})
    monkeypatch.setattr(server, "_has_session", lambda _name: False)
    monkeypatch.setattr(server, "_child_session_live", lambda *_a: False)
    monkeypatch.setattr(server, "_claude_asks_first", lambda _name: False)
    monkeypatch.setattr(server, "_launch_model_choice", lambda *_a: {"model": "next-model", "effort": None})
    result = server.do_jump(claude_mail.NAME, model="next-model", open_terminal=False)
    assert result["ok"] and result["model"] == "next-model", result
    assert (result.get("resume_mode") == "conversation_only") is not mail
    assert "--model next-model" in launches[0][-1]
    # Claude may otherwise ask whether to continue from a summary, and wait for an answer.
    assert "export CLAUDE_CODE_RESUME_TOKEN_THRESHOLD=999999999; " in launches[0][-1]
    assert [args["model"] for method, args in calls if method == "register_agent"] == (["next-model"] if mail else [])


@pytest.mark.parametrize("shell_left", [False, True])
def test_codex_starts_with_the_model(policy_env, monkeypatch, shell_left):  # noqa: F811
    tmp_path, project = policy_env
    runtime = tmp_path / "runtime"
    codex_flags._seed_child_identity(runtime, project)
    monkeypatch.setattr(server, "lookup_agent", lambda _name: {
        "category": "finished" if shell_left else "gone", "program": "codex-cli"})
    monkeypatch.setattr(server, "_agent_program", lambda _name: "codex-cli")
    monkeypatch.setattr(server, "_has_session", lambda _name: shell_left)
    monkeypatch.setattr(server, "_child_session_live", lambda *_a: shell_left)
    monkeypatch.setattr(server, "_tmux_run", lambda *_a, **_k: subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(server, "_resume_capability", lambda *_a, **_k: "ready")
    monkeypatch.setattr(server, "_launch_model_choice", lambda *_a: {"model": "next-model", "effort": None})
    result, launches = codex_flags._invoke_resume_entry(
        monkeypatch, tmp_path, project, runtime,
        start=lambda name: server.do_jump(name, model="next-model", open_terminal=False))
    assert result["ok"] and result["model"] == "next-model", result
    command = " ".join(launches[0])
    assert " -m next-model" in command and "AGENTSTACK_CODEX_MODEL=next-model" in command


@pytest.mark.parametrize("model,effort", [
    ("gemini-next-minimal", "minimal"), ("gemini-next-ultra", "ultra"), ("gemini-next-high", "high"),
    ("gemini-plain", "high"), ("gemini-pro-orchestrator", None), ("gemini-pro-orchestrator-high", None)])
def test_antigravity_takes_every_model_new_agent_lists(monkeypatch, tmp_path, model, effort):
    agy = tmp_path / "agy"
    agy.write_text("#!/bin/sh\n")
    agy.chmod(0o755)
    monkeypatch.setenv("AGENTSTACK_GEMINI_BIN", str(agy))
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", "gemini-next-minimal,gemini-next-ultra,gemini-next-high,"
                       "gemini-plain,gemini-pro-orchestrator,gemini-pro-orchestrator-high")
    monkeypatch.setattr(provided, "_INSTANCE_SCOPE", object())
    monkeypatch.setattr(provided, "_is_wsl", lambda: True)
    assert provided._launch_model_choice("FirstAgent", {"program": "antigravity"}, {}, model) == {
        "model": model, "effort": effort}


@pytest.mark.parametrize("program,model", [
    ("claude-code", "claude-opus-5-6"), ("codex-cli", "gpt-next"), ("antigravity", "gemini-next-low"),
    ("dsh", "next-model"), ("hermes", "next-model")])
def test_an_agent_outside_the_folders_for_new_agents_can_change_its_model(monkeypatch, tmp_path, program, model):
    """Its folder is settled: a worktree is usually outside AGENTSTACK_SPAWN_ROOTS."""
    folders = [tmp_path / name for name in ("allowed", "worktree")]
    for folder in folders:
        folder.mkdir()
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(folders[0]))
    monkeypatch.setenv("AGENTSTACK_CODEX_MODELS", "gpt-next")
    monkeypatch.setenv("AGENTSTACK_GEMINI_MODELS", "gemini-next-low")
    agy = tmp_path / "agy"
    agy.write_text("#!/bin/sh\n")
    agy.chmod(0o755)
    monkeypatch.setenv("AGENTSTACK_GEMINI_BIN", str(agy))
    monkeypatch.setattr(provided, "_INSTANCE_SCOPE", object())
    monkeypatch.setattr(provided, "_is_wsl", lambda: True)
    monkeypatch.setattr(provided, "SOURCE_REPO", str(folders[1]))
    monkeypatch.setattr(provided, "_spawn_catalog_providers", lambda: [{"id": "deepseek", "models": [
        {"id": "next-model", "harnesses": [{"id": name, "available": True, "efforts": []} for name in ("dsh", "hermes")]}]}])
    catalog = provided._standard_catalog_module()
    monkeypatch.setattr(catalog, "discover_catalog", lambda *_a, **_k: [])
    monkeypatch.setattr(catalog.thin_launcher(), "selection", lambda *_a: {})
    document = {"backend_id": "deepseek", "cwd": str(folders[1]), "manifest_file": "/fixture/manifest.json"}
    assert provided._launch_model_choice("FirstAgent", {"program": program}, document, model)["model"] == model
    new_agent = provided.do_spawn({"provider": "claude", "model": "claude-opus-5-6", "standalone": True,
                                   "task": "fixture", "dir": str(folders[1]), "dry_run": True})
    assert "AGENTSTACK_SPAWN_ROOTS" in new_agent["error"]


@pytest.mark.parametrize("options", [{"model": ""}, {"model": None}, {"model": "next-model", "base": "default"}])
def test_an_unclear_request_is_refused(stopped, options):
    assert not server.do_jump(stopped.name, **options)["ok"]
    assert stopped.resumed == []


@pytest.mark.parametrize("footer,asks", [
    ("  ⏵⏵ auto mode on (shift+tab to cycle)", False), ("  ⏸ manual mode on · ? for shortcuts · ← for agents", True)])
def test_claude_reports_that_it_asks_first(monkeypatch, footer, asks):
    monkeypatch.setattr(server, "_runtime_screen", lambda _target: f"❯ \n{'─' * 20}\n  [Haiku 4.5] | ctx: 1%\n{footer}\n\n")
    assert server._claude_asks_first("FirstAgent") is asks


def test_the_command_sends_the_model():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as http:
        threading.Thread(target=http.handle_request, daemon=True).start()
        command = Path(__file__).resolve().parents[1] / "bin/agentstack-resume"
        done = subprocess.run([sys.executable, str(command), "FirstAgent", "--model", "next-model", "--detached"],
                              env={"AGENTSTACK_PORT": str(http.server_port)}, capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    assert seen == [("/api/jump", {"session": "FirstAgent", "model": "next-model", "open": False})]
