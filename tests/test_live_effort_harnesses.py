"""Live effort on the native slash command, after the launch the user saw."""
import json
import os
import runpy
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from dashboard import managed_catalog, server
from hooks import native_server_models, opencode_go_models
from test_dashboard_help_map import demo_page  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def _runtime():
    return runpy.run_path(str(ROOT / "bin/lib/runtime_tmux.py"))


def _pane(monkeypatch, *, editor="claude", screen=None):
    from _exit_terminal import ExitPane
    runtime = _runtime()
    submission = runtime["module_api"]("pane_submission")
    pane = ExitPane(submission, editor=editor, screen=screen)
    monkeypatch.setitem(submission["submit"].__globals__, "try_lock",
                        lambda _: os.open(os.devnull, os.O_RDONLY))
    return runtime, pane


def _command(pane):
    return lambda *args, **kwargs: pane.command(list(args), **kwargs)


@pytest.mark.parametrize("legacy", [False, True])
def test_submit_terminal_text_pastes_and_confirms(monkeypatch, legacy):
    runtime, pane = _pane(monkeypatch)
    pane.legacy_metadata = legacy

    error = runtime["submit_terminal_text"](_command(pane), lambda: True, "%41", "/effort high")

    assert error is None
    assert pane.mutations == [("paste", "/effort high"), ("send-keys", "-t", "%41", "C-m")]


def test_submit_terminal_text_refuses_a_working_agent(monkeypatch):
    screen = "─" * 44 + "\n❯ \n" + "─" * 44 + "\n✻ Working… (0s · esc to interrupt)\n"
    runtime, pane = _pane(monkeypatch, screen=(screen, 1, 2))

    error = runtime["submit_terminal_text"](_command(pane), lambda: True, "%41", "/effort high")

    assert error == "The agent is busy. Wait for its input prompt and try again."
    assert pane.mutations == []


@pytest.mark.parametrize("editor,text", [("claude", "/effort high"), ("codex", "/model --reasoning=persistent")])
@pytest.mark.parametrize("when", ["before_paste", "before_key"])
def test_effort_stops_if_work_begins_after_the_initial_check(monkeypatch, editor, text, when):
    runtime, pane = _pane(monkeypatch, editor=editor)

    def admit():
        # Same target, but a new turn starts just before the last capture.
        if pane.loaded and (when == "before_paste" or pane.input):
            screen, row, col = pane.render()
            if editor == "claude":
                screen += "✻ Working… (1s · esc to interrupt)\n"
            else:
                screen = screen.replace("? for shortcuts", "tab to queue message")
            pane.screen = screen, row, col
            pane.generation += 1
        return True

    error = runtime["submit_terminal_text"](_command(pane), admit, "%41", text)
    if when == "before_paste":
        assert pane.mutations == []
        assert "busy" in error
    else:
        assert pane.mutations == [("paste", text)]
        assert pane.input == text and "unsent draft" in error


def test_effort_does_not_submit_a_persons_edit_after_the_last_capture(monkeypatch):
    runtime, pane = _pane(monkeypatch)

    def command(*args, **kwargs):
        if args[0] in ("send-keys", "if-shell"):
            pane.input += "my note"
            pane.generation += 1
        return pane.command(list(args), **kwargs)

    error = runtime["submit_terminal_text"](command, lambda: True, "%41", "/effort high")
    assert pane.mutations == [("paste", "/effort high")]
    assert pane.input == "/effort highmy note" and "unsent draft" in error


def test_submit_terminal_text_refuses_a_draft(monkeypatch):
    runtime, pane = _pane(monkeypatch)
    pane.input = "unfinished"

    error = runtime["submit_terminal_text"](_command(pane), lambda: True, "%41", "/effort high")

    assert error == "The agent has an unsent draft. Clear it and try again."
    assert pane.mutations == []


def test_persistent_effort_leaves_working_codex_alone(monkeypatch):
    rule = "─" * 80
    screen = (f"• Working (2s • esc to interrupt)\n{rule}\n› \n{rule}\n"
              "  GPT-6.3-Astra max · ~/workspace\n  ← for agents · ? for shortcuts\n")
    runtime, pane = _pane(monkeypatch, editor="codex", screen=(screen, 2, 2))
    error = runtime["submit_terminal_text"](
        _command(pane), lambda: True, "%41", "/model --reasoning=persistent",
        activity=lambda text: server.harness_activity.parse_activity(text, "codex"))
    assert error == "The agent is busy. Wait for its input prompt and try again."
    assert pane.mutations == []


def _live_server(monkeypatch, *, program, model, expected="a" * 64):
    sent = []

    def submit(command, admit, pane, text, **kwargs):
        assert admit()
        sent.append((command, admit, pane, text))
        return None

    # A live terminal lookup has no model. Only the roster reads the card.
    row = {"name": "Worker", "running": True, "program": program}

    def roster(*, only):
        assert only == "Worker"
        runtime = {"codex_card_model": model, "codex_card_effort": "max"}
        card = server._agent_card_fields(dict(row, model=model), {}, runtime, None, (model,))
        return [{**row, **card}]

    monkeypatch.setattr(server, "_has_session", lambda _: True)
    monkeypatch.setattr(server, "lookup_agent", lambda _: row)
    monkeypatch.setattr(server, "build_agents", roster)
    monkeypatch.setattr(server, "_expected_action_launch",
                        lambda session, value, program: value == expected)
    monkeypatch.setattr(server, "tmux_state", lambda: {
        "Worker": {"session_id": "$4", "created": 17, "server_pid": 19}})
    monkeypatch.setattr(server, "_tmux", lambda args: "Worker|17|19|%41")
    monkeypatch.setattr(server, "_runtime_tmux_api",
                        lambda: {"submit_terminal_text": submit})
    return sent


@pytest.mark.parametrize(("program", "model", "value", "command"), [
    ("claude", "claude-sonnet-5-5", "high", "/effort high"),
    ("codex", "gpt-5.6-sol", "high", "/model --reasoning=high"),
    ("antigravity", "gemini-3.8-flash-high", "high", "/effort high"),
])
def test_apply_live_effort_change_types_the_harness_command(monkeypatch, program, model, value, command):
    expected = "a" * 64
    sent = _live_server(monkeypatch, program=program, model=model, expected=expected)

    result = server.apply_effort_change("Worker", value, expected)

    assert result["ok"] is True and result["pending"] is True
    assert len(sent) == 1
    assert sent[0][2:] == ("%41", command)


def test_live_effort_follows_the_codex_card_catalog(monkeypatch):
    model = "gpt-6.3-astra"
    policy = server.codex_models.EffortPolicy(("max", "persistent"), "max")
    monkeypatch.setattr(server.codex_models, "resolve_catalog",
                        lambda **_: SimpleNamespace(efforts={model: policy}))
    sent = _live_server(monkeypatch, program="codex", model=model)

    assert server.build_agents(only="Worker")[0]["efforts"] == ["max", "persistent"]
    result = server.apply_effort_change("Worker", "persistent", "a" * 64)
    assert result["ok"] and result["pending"]
    assert sent[0][2:] == ("%41", "/model --reasoning=persistent")
    assert server.apply_effort_change("Worker", "ultra", "a" * 64)["error_code"] == "effort_not_declared"
    assert not server.apply_effort_change("Worker", "persistent", "b" * 64)["ok"]
    assert len(sent) == 1


@pytest.mark.parametrize(("program", "model"), [
    ("claude-code", "claude-sonnet-4-6"), ("antigravity", "gemini-3.8-flash"),
])
def test_live_effort_excludes_levels_absent_from_the_model_card(monkeypatch, program, model):
    if program == "antigravity":
        monkeypatch.setattr(server, "_gemini_catalog_module", lambda: SimpleNamespace(
            model_efforts_for=lambda name: ("low", "high") if name == model else ("low", "high", "xhigh")))
    sent = _live_server(monkeypatch, program=program, model=model)
    result = server.apply_effort_change("Worker", "xhigh", "a" * 64)
    assert result["error_code"] == "effort_not_declared"
    assert not sent


def test_apply_live_effort_change_only_uses_declared_levels(monkeypatch):
    expected = "a" * 64
    sent = _live_server(monkeypatch, program="claude", model="claude-sonnet-5-5", expected=expected)

    result = server.apply_effort_change("Worker", "ultra", expected)

    assert result["ok"] is False and result["error_code"] == "effort_not_declared"
    assert sent == []


def test_apply_effort_change_leaves_launch_only_harnesses_alone(monkeypatch):
    sent = _live_server(monkeypatch, program="hermes", model="m1")

    result = server.apply_effort_change("Worker", "high", "a" * 64)

    assert result["ok"] is False and result["error_code"] == "effort_not_live"
    assert sent == []


def test_live_effort_levels_follow_the_existing_catalog():
    assert "high" in server._live_effort_levels("claude", "claude-sonnet-5-5")
    assert "high" in server._live_effort_levels("codex", "gpt-5.6-sol")
    assert server._live_effort_levels("antigravity") == ("low", "medium", "high", "xhigh")
    assert server._live_effort_levels("dsh") == ()


def test_mobile_projection_carries_the_live_flag():
    from dashboard.mobile_projection import project_agent
    row = {"name": "Worker", "running": True, "state": "run", "act_state": "wait",
           "effort": "high", "efforts": ["low", "high"], "effort_live": True}
    assert project_agent(row)["effort_live"] is True
    assert "effort_live" not in project_agent(dict(row, running=False))
    neutral = project_agent(dict(row, effort=None))
    assert neutral['effort_count'] == 2 and 'effort_index' not in neutral


@pytest.mark.parametrize(('harness', 'expected'), [
    ('dsh', ['off', 'low', 'high', 'max']), ('hermes', ['none', 'low', 'high', 'max']),
])
def test_deepseek_effort_without_manual_declarations(harness, expected):
    for model in ('deepseek-flash', 'deepseek-v4-pro'):
        launch = {'program': harness, 'backend_id': 'deepseek', 'model': model}
        assert managed_catalog.native_live_efforts(None, launch)[0] == expected


def test_discovered_effort_is_intersected_with_the_native_wire():
    discovered = {'data': [{'id': 'm1', 'type': 'chat', 'capabilities': {'reasoning': {
        'supported': True, 'toggle': True, 'effort': ['low', 'medium', 'xhigh']}}},
        {'id': 'm2', 'type': 'chat', 'capabilities': {'reasoning': {'supported': False}}}]}
    go = opencode_go_models.parse_models(discovered)
    local = native_server_models.parse_models(discovered)
    assert local[0]['efforts'] == go['m1']['efforts'] == ['none', 'low', 'medium', 'xhigh']
    assert local[1]['efforts'] == go['m2']['efforts'] == []
    launch = {'backend_id': 'opencode-go', 'model': 'm1', 'server_efforts': go['m1']['efforts']}
    assert managed_catalog.native_live_efforts(None, dict(launch, program='dsh'))[0] == ['off', 'low']
    assert managed_catalog.native_live_efforts(None, dict(launch, program='hermes'))[0] == go['m1']['efforts']
    launch = dict(launch, program='dsh', backend_id='local', server_efforts=None)
    manifest = {'backends': {'local': {'kind': 'strata', 'model_source': 'server',
                                     'model_efforts': {'m1': ['off', 'low', 'high']}}}}
    assert managed_catalog.native_live_efforts(manifest, launch)[0] == ['off', 'low', 'high']
    assert managed_catalog.native_live_efforts(manifest, dict(launch, server_efforts=[]))[0] == []
    assert managed_catalog.native_live_efforts(None, launch) == (None, None)


def test_bundled_strata_model_uses_the_documented_server_levels():
    model = 'qwen3.8-flash-next-iq3_xxs'
    manifest = {'backends': {'strata': {'model': model}}}
    launch = {'backend_id': 'strata', 'model': model}
    assert managed_catalog.native_live_efforts(manifest, dict(launch, program='dsh'))[0] == ['off', 'low', 'high']
    assert managed_catalog.native_live_efforts(manifest, dict(launch, program='hermes'))[0] == ['none', 'low', 'medium', 'high']


@pytest.mark.parametrize(('levels', 'status'), [([], 'unsupported'), (None, 'unreported')])
def test_no_selectable_effort_is_projected(monkeypatch, levels, status):
    from dashboard.mobile_projection import project_agent

    monkeypatch.setattr(managed_catalog, 'native_live_efforts', lambda *_: (levels, None))
    effort, fields = server._native_effort_card({'program': 'hermes'}, {}, None, True)
    row = {'name': 'Worker', 'program': 'hermes', 'running': True, 'effort': effort, **fields}
    assert row['effort_unavailable'] == project_agent(row)['effort_unavailable'] == status
    assert 'effort_live' not in row


def test_desktop_panel_explains_unselectable_effort(demo_page):
    _, evaluate, _, open_page = demo_page
    open_page()
    assert evaluate('''(() => {
      const row = {name: 'SampleAgent', running: true, effort_unavailable: 'unsupported'};
      renderPanelSummary(row.name, row, {});
      return document.querySelector('#tm-summary').textContent.includes('This model has no selectable effort.');
    })()''')


def _private_json(path, payload):
    path.write_text(json.dumps(payload), encoding='utf-8')
    os.chmod(path, 0o600)


# Abyss 1.3.261 lists Qwen4 under the shorter name and still accepts the old one.
QWEN4_MODELS = ['yasakani-qwen4-35b-a3b', 'qwen4-35b-a3b']


@pytest.mark.parametrize('model', QWEN4_MODELS)
def test_qwen4_declares_four_levels_and_high_default(model):
    launch = {'backend_id': 'strata', 'model': model}
    assert managed_catalog.known_model_efforts(model) == (
        ['off', 'low', 'high', 'xhigh'], 'high')
    assert managed_catalog.native_live_efforts(None, dict(launch, program='dsh')) == (
        ['off', 'low', 'high', 'xhigh'], 'high')
    # Hermes' native vocabulary spells the disabled level `none`; xhigh is
    # supported, medium/max are aliases and are not separate slider steps.
    assert managed_catalog.native_live_efforts(None, dict(launch, program='hermes')) == (
        ['none', 'low', 'high', 'xhigh'], 'high')


@pytest.mark.parametrize('model', ['qwen4-35b', 'qwen4-35b-a3b-instruct', 'Qwen4-35B-A3B'])
def test_names_near_qwen4_stay_unreported(model):
    assert managed_catalog.known_model_efforts(model) == (None, None)
    assert managed_catalog.native_live_efforts(
        None, {'program': 'dsh', 'backend_id': 'strata', 'model': model}) == (None, None)


@pytest.mark.parametrize('model', QWEN4_MODELS)
def test_qwen4_manifest_declaration_is_still_intersected_with_the_wire(model):
    manifest = {'backends': {'strata': {
        'kind': 'strata', 'efforts': ['off', 'low', 'high', 'xhigh'],
        'default_effort': 'low'}}}
    launch = {'backend_id': 'strata', 'model': model}
    assert managed_catalog.native_live_efforts(
        manifest, dict(launch, program='dsh')) == (['off', 'low', 'high', 'xhigh'], 'low')
    # A declared level outside the native wire is not offered.
    manifest['backends']['strata']['efforts'] = ['off', 'low', 'medium', 'max']
    assert managed_catalog.native_live_efforts(
        manifest, dict(launch, program='dsh')) == (['off', 'low'], 'low')


def _dsh_card(monkeypatch, tmp_path, *, launch=None, levels=('low', 'high', 'max'), default=None):
    monkeypatch.setattr(server, '_native_effort_levels',
                        lambda _launch, live=True: (tuple(levels), default))
    state = {'harness_state_dir': str(tmp_path)}
    return server._native_effort_card(
        {'program': 'dsh', 'model': 'deepseek-v4.1-flash', **(launch or {})},
        state, None, True)


def test_dsh_card_uses_launch_effort_when_footer_is_missing(monkeypatch, tmp_path):
    effort, fields = _dsh_card(monkeypatch, tmp_path, launch={'effort': 'low'})
    assert effort == 'low'
    assert fields['effort_source'] == 'config'


def test_dsh_card_uses_the_adapter_default_when_launch_omits_effort(monkeypatch, tmp_path):
    # dsh-llm-deepseek defaults to high unless the connection overrides it.
    effort, fields = _dsh_card(monkeypatch, tmp_path)
    assert effort == 'high'
    assert fields['effort_source'] == 'default'


def test_dsh_card_prefers_slider_evidence_and_tracks_pending_then_applied(monkeypatch, tmp_path):
    _private_json(tmp_path / 'effort-capability.json', {'version': 1})
    # The slider's real write: pending first, then the override the plugin reads.
    server._write_effort_state(str(tmp_path), 'max', 2)
    effort, fields = _dsh_card(monkeypatch, tmp_path)
    assert (effort, fields['effort_source']) == ('max', 'pending')
    assert fields['effort_live'] is True
    _private_json(tmp_path / 'effort-applied.json',
                  {'value': 'max', 'at': time.time(), 'revision': 2})
    effort, fields = _dsh_card(monkeypatch, tmp_path)
    assert (effort, fields['effort_source']) == ('max', 'applied')


def test_dsh_card_reads_the_tui_effort_file_when_the_footer_is_blank(monkeypatch, tmp_path):
    (tmp_path / 'tui').mkdir()
    # dsh-tui writes this file itself with ordinary permissions, not 0600.
    (tmp_path / 'tui' / 'effort.json').write_text(json.dumps({'effort': 'low'}))
    os.chmod(tmp_path / 'tui' / 'effort.json', 0o644)
    effort, fields = _dsh_card(monkeypatch, tmp_path)
    assert (effort, fields['effort_source']) == ('low', 'observed')


def test_dsh_card_dashboard_override_beats_the_tui_effort_file(monkeypatch, tmp_path):
    (tmp_path / 'tui').mkdir()
    _private_json(tmp_path / 'tui' / 'effort.json', {'effort': 'low'})
    _private_json(tmp_path / 'effort-capability.json', {'version': 1})
    server._write_effort_state(str(tmp_path), 'max', 2)
    effort, fields = _dsh_card(monkeypatch, tmp_path)
    assert (effort, fields['effort_source']) == ('max', 'pending')
    # Reset removes the dashboard override; the TUI /effort value is current.
    server._write_effort_state(str(tmp_path), None, 3)
    effort, fields = _dsh_card(monkeypatch, tmp_path)
    assert effort == 'low' and fields['effort_source'] == 'observed'


def test_dsh_card_does_not_show_a_level_outside_the_slider(monkeypatch, tmp_path):
    effort, fields = _dsh_card(monkeypatch, tmp_path, launch={'effort': 'ultra'},
                               levels=('low', 'high'), default=None)
    assert effort == 'high'
    assert fields['effort_source'] == 'default'
    effort, fields = _dsh_card(monkeypatch, tmp_path, launch={'effort': 'ultra'},
                               levels=('low', 'max'), default=None)
    assert effort is None and 'effort_source' not in fields
