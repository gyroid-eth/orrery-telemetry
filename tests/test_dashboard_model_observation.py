"""Roster and graph model identity from synthetic current pane captures."""
import json

import pytest

from dashboard import server


RULE = '─' * 40
BOX_TOP, BOX_BOTTOM = '╭' + RULE + '╮', '╰' + RULE + '╯'
BODY = (
    'Compared GPT-6.2-Sol, Claude Opus 4.6, Gemini 4 Neon and DeepSeek.\n'
    '  [Opus 4.6] | ctx: 47% used\n'
    'Model: Default (Claude Opus 4.6)\n'
    '  GPT-6.2-Sol high · Context 70% left\n'
    'accept-edits · Gemini 4 Neon (XHigh)\n'
    '  deepseek-v4.1-flash · high · cache 0.0% · ctx 7% (9k/128k)\n'
    ' ☤ gpt-6.2-sol │ 24k/128K │ 19%\n'
    '  GPT-6.2-Sol xhigh · Context 72% left\n'
)
CASES = [
    pytest.param('claude-code', 'claude-sonnet-4-6', 'anthropic', 'Fable 5.1',
                 f'{RULE}\n❯\n{RULE}\n  Fixture | Fable 5.1 | ctx: 13% used\n',
                 f'{RULE}\n❯\n{RULE}\n  ⏵⏵ auto mode on\n', id='claude'),
    pytest.param('codex-cli', 'gpt-6.2-luna', 'openai', 'gpt-6.2-terra',
                 '›\n\n  gpt-6.2-terra high · Context 23% left\n  ? for shortcuts\n',
                 '›\n  ? for shortcuts\n', id='codex'),
    pytest.param('codex-cli', 'gpt-6.2-luna', 'openai', 'GPT-6.2-Sol',
                 '› Ask Codex to do anything\n\n'
                 '  GPT-6.2-Sol high · Context 74% left · ~/workspace ·\n'
                 '  weekly 50% left\n  ← for agents · ? for shortcuts\n',
                 '›\n  ? for shortcuts\n', id='codex-wrapped'),
    pytest.param('codex-cli', 'gpt-6.2-luna', 'openai', 'GPT-6.2-Sol',
                 '› [Pasted Content 2217 chars]\n\n'
                 '  GPT-6.2-Sol xhigh · ~/workspace · Read task\n'
                 '  Waiting for startup  · esc cancel\n',
                 '›\n  ? for shortcuts\n', id='codex-startup'),
    pytest.param('antigravity', 'gemini-4-argon-low', 'google', 'gemini-4-neon-xhigh',
                 f'{RULE}\n>\n{RULE}\naccept-edits · Gemini 4 Neon (XHigh)\n',
                 f'{RULE}\n>\n{RULE}\naccept-edits\n', id='antigravity'),
    pytest.param('hermes', 'deepseek-flash', 'strata', 'Qwen 3.8 Flash',
                 '─ ready │ Qwen 3.8 Flash │ 12s │ voice off │ 1 session ─ fixture-workspace\n ❯\n',
                 f'{RULE}\n❯\n{RULE}\n', id='hermes'),
    pytest.param('dsh', 'deepseek-v4.1-pro', 'deepseek', 'deepseek-v4.1-flash',
                 f'{BOX_TOP}\n⌸ ❯    ⛶\n{BOX_BOTTOM}\n24/131k 0.0%\n'
                 'deepseek-v4.1-flash · high · cache 0.0% · work · ctx 0.0% (24/131k)\n',
                 f'{BOX_TOP}\n⌸ ❯    ⛶\n{BOX_BOTTOM}\n', id='dsh'),
]


@pytest.mark.parametrize('program,registered,provider,observed,current,no_status', CASES)
@pytest.mark.parametrize('has_status', [True, False], ids=['native-status', 'registration-fallback'])
def test_model_identity_does_not_read_conversation(
        monkeypatch, tmp_path, program, registered, provider, observed, current, no_status, has_status):
    name = 'FixtureAgent'
    screen = BODY + (current if has_status else no_status)
    now = [100.0]
    monkeypatch.setattr(server.time, 'monotonic', lambda: now[0])
    session = dict(name=name, created=100, session_id='$1', activity=200, pane_pid=10,
                   attached=False, cmd='node', title='')
    sessions = {name: session}
    registration = dict(model_raw=registered, model=server._display_model(registered),
                        program=program, task='', last_active=200)
    node = dict(name=name, program=program, model=registered, last_active=200, retired=False)
    if program in {'dsh', 'hermes'}:
        children = tmp_path / 'child-agents'
        children.mkdir()
        (children / f'{name}.json').write_text(json.dumps(dict(
            agent_name=name, program=program, harness=program, harness_backend=provider)))

    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    monkeypatch.setattr(server, '_rt_cache', {})
    monkeypatch.setattr(server, '_NATIVE_CONTEXT_CACHE', {})
    monkeypatch.setattr(server, '_provider_captures', {})
    monkeypatch.setattr(server, '_human_wait_captures', {})
    monkeypatch.setattr(server, '_display_tmux_state', lambda: sessions)
    monkeypatch.setattr(server, '_process_tree_snapshot', lambda: None)
    monkeypatch.setattr(server, '_agent_process_alive', lambda *args: True)
    monkeypatch.setattr(server, '_roster_tmux_observations', lambda *args: ({name: screen}, {}))
    monkeypatch.setattr(server, '_runtime_screen', lambda *args: screen)
    monkeypatch.setattr(server, 'agentmail_state', lambda **kwargs: ({name: registration}, {}))
    monkeypatch.setattr(server, '_project_key', lambda: '')
    monkeypatch.setattr(server, '_retired_names', lambda *_: set())
    monkeypatch.setattr(server, '_action_launch_fields', lambda *_: None)
    monkeypatch.setattr(server, '_provider_stall_view', lambda *_: None)
    monkeypatch.setattr(server, '_raw_graph', lambda: dict(nodes=[node], edges=[], spawn=[]))
    monkeypatch.setattr(server, '_graph_keep', lambda *_: ({name}, 200, sessions, {}, None))
    monkeypatch.setattr(server, '_resume_registration', lambda *_: None)
    monkeypatch.setattr(server, '_resume_capability_for_row', lambda *a, **k: 'not_required')
    for method in ('_codex_app_runtimes', '_deliverables_index', '_name_substitutions',
                   '_annotations', '_persistent_profiles', '_card_screen_launches',
                   '_history_binding_fields', '_agent_card_fields', '_claude_row_mail_fields'):
        monkeypatch.setattr(server, method, lambda *a, **k: {})

    def assert_model(expected):
        row = server.build_agents()[0]
        graph = server.graph_payload(4, True)['nodes'][0]
        for entry in (row, graph):
            assert (entry['program'], entry['model_raw'], entry['provider']) == (program, expected, provider)
            if program == 'antigravity':
                assert entry['model'] == ('Gemini 4 Neon' if has_status else 'Gemini 4 Argon')

    if has_status and program in {'dsh', 'hermes'}:
        screen = BODY + current.replace(observed, registered)
        assert_model(registered)
        screen = BODY + current
        now[0] += server._RT_TTL + 1
        assert_model(observed)
        screen = BODY + no_status
        now[0] += server._RT_TTL + 1
        assert_model(observed)
        session.update(created=101, session_id='$2')
        assert_model(registered)
    else:
        assert_model(observed if has_status else registered)


@pytest.mark.parametrize('program,foreign,expected', [
    ('claude-code', 'Gemini 4 Neon', 'anthropic'),
    ('codex-cli', 'Claude Opus 4.6', 'openai'),
    ('antigravity', 'GPT-6.2-Sol', 'google'),
])
def test_fixed_provider_survives_incompatible_model_candidates(program, foreign, expected):
    assert server._agent_model_fields(foreign, foreign, program) == {
        'model_raw': '', 'model': '', 'provider': expected,
    }


@pytest.mark.parametrize('screen', [
    '› Repro\n  gpt-6.2-sol high · Context 23% left\n',
    f'```text\n{RULE}\n>\n{RULE}\naccept-edits · Gemini 4 Neon (XHigh)\n```\n',
    f'```text\n{RULE}\n❯\n{RULE}\n  Fixture | Fable 5.1 | ctx: 13% used\n',
    'Only Model: Default (Claude Opus 4.6) or GPT-6.2-Sol appear in this reply.',
])
def test_unverified_status_text_is_not_a_model(screen):
    assert server._parse_runtime(screen)['pane_model'] is None
