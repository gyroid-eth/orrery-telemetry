"""Check registered launches against a private Dashboard. Only an approved launch may start; no reply may name the folder."""
from contextlib import closing
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import product
import json
import threading
from types import SimpleNamespace

import pytest

from orrery_chatgpt_mcp import message_requests, server
from orrery_chatgpt_mcp.bundled_server import BundledGateway, enabled_config, main
from orrery_chatgpt_mcp.message_requests import digest, message_tools
from orrery_chatgpt_mcp.model import LEGACY_MAIL_INSTANCE, ToolError
from orrery_chatgpt_mcp.server import Config, ConfigurationError, pair
from orrery_chatgpt_mcp.spawn_requests import NOTE
from test_bundled_messages import mail, private_json  # noqa: F401
from test_readonly import AGENTS_INSTANCE, LEGACY_INSTANCE

FOLDER = 'registered-folder'
TASK = '差分を確認する 👩\u200d💻 ❤️\n\t2行目'
PREVIEW = {'idempotency_key': 'one', 'launch': 'review', 'task': TASK}
SHOWN = [{'launch': 'docs', 'provider': 'codex', 'model': 'gpt-5.6-sol'},
         {'launch': 'review', 'provider': 'claude', 'model': 'claude-sonnet-5-5'}]


@pytest.fixture
def dashboard(tmp_path):
    """Answer like the real routes, including the folder in every spawn answer, and keep what was posted."""
    folder = f'{tmp_path.resolve()}/{FOLDER}'
    state = SimpleNamespace(posts=[], launched=[], approved=[], launch=(200, {'ok': True, 'pending': True, 'child_name': 'SunnyCurie', 'dir': folder}),
                            before_answer=lambda: None, version=dict(LEGACY_INSTANCE), folder=folder, status=200, answer={
        'ok': True, 'dry_run': True, 'dir': folder, 'argv': ['/spawn_child.sh', folder], 'launcher_env': {'HOME': folder}})

    class Api(BaseHTTPRequestHandler):
        def reply(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.reply(200, state.version if self.path == '/api/version' else AGENTS_INSTANCE)

        def do_POST(self):
            assert (self.path, self.headers['Content-Type']) == ('/api/spawn', 'application/json')
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            checked = body['dry_run'] is True
            (state.posts if checked else state.launched).append(body)
            status, answer = (state.status, state.answer) if checked else state.launch
            state.before_answer()
            if status:
                self.reply(status, answer)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Api) as service:
        threading.Thread(target=service.serve_forever, args=(.01,), daemon=True).start()
        state.url = f'http://127.0.0.1:{service.server_address[1]}'
        yield state
        service.shutdown()
    assert state.launched == state.approved


def register(path, folder, **review):
    return private_json(path, {'kind': 'orrery-mcp-spawn-v1', 'launches': {
        'review': {'dir': folder, 'provider': 'claude', 'model': 'claude-sonnet-5-5', **review},
        'docs': {'dir': folder, 'provider': 'codex', 'model': 'gpt-5.6-sol', 'effort': 'high'}}})


@pytest.fixture
def adapter(tmp_path, dashboard):
    """Launch checks on, sends off."""
    root = tmp_path.resolve()
    root.chmod(0o700)
    adapter = SimpleNamespace(profile=register(root / 'launches.json', dashboard.folder), replies=[],
                              config=Config('legacy', dashboard.url, 8792, root / 'state'))
    adapter.start = lambda: BundledGateway(adapter.config, None, launches_path=adapter.profile)

    def rpc(method, **params):
        _, reply = adapter.gateway.rpc({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})
        adapter.replies.append(json.dumps(reply, ensure_ascii=False))
        return reply['result']

    adapter.rpc = rpc
    adapter.call = lambda name, args: rpc('tools/call', name=name, arguments=args)['structuredContent']
    adapter.gateway = adapter.start()
    yield adapter
    assert adapter.replies and not [reply for reply in adapter.replies if FOLDER in reply or str(root) in reply]


def test_preview_checks_the_registered_launch_and_records_it(adapter, dashboard):
    assert adapter.call('orrery_status', {})['spawn_authority'] == {'launches': SHOWN, 'approval_mode': 'terminal_on_this_computer'}
    preview = adapter.call('orrery_spawn_preview', PREVIEW)
    assert preview == {'status': 'previewed', **SHOWN[1], 'expires_at': preview['expires_at'], 'task': TASK, 'note': NOTE}
    assert dashboard.posts == [{'dir': dashboard.folder, 'provider': 'claude', 'model': 'claude-sonnet-5-5',
                                'task': TASK, 'standalone': True, 'require_spawn_root': True, 'dry_run': True}]
    # The same request is read back, also after a restart; another task needs another key.
    adapter.gateway = adapter.start()
    assert adapter.call('orrery_spawn_preview', PREVIEW) == preview
    assert adapter.call('orrery_spawn_status', {'idempotency_key': 'one'}) == {k: v for k, v in preview.items() if k != 'task'}
    assert adapter.call('orrery_spawn_preview', {**PREVIEW, 'task': 'other'})['error']['code'] == 'idempotency_conflict'
    assert len(dashboard.posts) == 1


def test_registration_cannot_turn_a_check_into_a_launch(adapter, dashboard):
    register(adapter.profile, dashboard.folder, worktree=True, standalone=False, require_spawn_root=False,
             dry_run=False, task='registered text')
    adapter.gateway = adapter.start()
    assert adapter.call('orrery_spawn_preview', PREVIEW)['status'] == 'previewed'
    assert dashboard.posts == [{'dir': dashboard.folder, 'provider': 'claude', 'model': 'claude-sonnet-5-5', 'worktree': True,
                                'task': TASK, 'standalone': True, 'require_spawn_root': True, 'dry_run': True}]


def test_no_tool_name_starts_a_recorded_request(adapter, dashboard):
    adapter.call('orrery_spawn_preview', PREVIEW)
    record = adapter.gateway.spawn._record(digest('one'))
    proof = {'idempotency_key': 'one', **{key: record[key] for key in ('preview_id', 'content_digest')}}
    for name, args in product(('orrery_spawn_commit', 'orrery_spawn', 'orrery_spawn_start', 'orrery_message_commit',
                               'orrery_message_preview', 'orrery_message_status', '_preview', '_status'),
                              ({}, PREVIEW, proof, {'idempotency_key': 'one'})):
        assert adapter.call(name, args)['error']['code'] == 'unknown_tool'
        with pytest.raises(ToolError) as refused:
            adapter.gateway.spawn.invoke(name, args)
        assert refused.value.code == 'unknown_tool'
    assert [tool['name'] for tool in adapter.rpc('tools/list')['tools']][3:] == ['orrery_spawn_preview', 'orrery_spawn_status']
    assert adapter.gateway.spawn._record(digest('one')) == record and not hasattr(adapter.gateway.spawn, 'send')


@pytest.mark.parametrize('change,code', [
    *(({key: value}, 'invalid_arguments') for key, value in {
        'dir': '/', 'provider': 'codex', 'model': 'claude-opus-5-5', 'tools': {}, 'dsh_approval_mode': 'danger-full-access',
        'parent': 'BlueLake', 'dry_run': False, 'approved': True, 'sender_token': 'x', 'idempotency_key': 'a b',
        'task': 'x' * 4001}.items()),
    ({'task': ' \n'}, 'invalid_arguments'), ({'task': 'a\x1b[2Jb'}, 'invalid_arguments'), ({'task': 'a\rb'}, 'invalid_arguments'),
    *(({'task': f'a{unseen}b'}, 'invalid_arguments') for unseen in '\x80\x9f\u2028\u202e\u2066\u2069\U000e0000\U000e007f'),
    ({'task': None}, 'invalid_arguments'), ({'launch': 'other'}, 'launch_not_registered'), ({'launch': ['review']}, 'launch_not_registered'),
])
def test_the_app_chooses_only_a_registered_name_and_a_task(adapter, dashboard, change, code):
    assert adapter.call('orrery_spawn_preview', {**PREVIEW, **change})['error']['code'] == code
    assert dashboard.posts == []
    assert adapter.call('orrery_spawn_preview', {**PREVIEW, 'task': '字' * 4000})['status'] == 'previewed'


@pytest.mark.parametrize('status,answer,code,reason', [
    (400, {'dry_run': True, 'failure': {'code': 'launch_folder', 'stage': 'settings'}}, 'spawn_refused', 'launch_folder'),
    (400, {}, 'spawn_refused', 'no reason given'),
    (400, {'failure': {'code': f'/{FOLDER}'}}, 'spawn_refused', 'no reason given'),
    (200, {'ok': True, 'child_name': 'Started'}, 'spawn_refused', 'no reason given'),
    (500, {'ok': True, 'dry_run': True}, 'spawn_check_failed', ''),
    (None, {}, 'spawn_check_failed', ''),
])
def test_an_unconfirmed_check_records_nothing(adapter, dashboard, status, answer, code, reason):
    good = dashboard.status, dashboard.answer
    dashboard.status, dashboard.answer = status, {'ok': False, 'error': f'cannot use {dashboard.folder}', **answer}
    error = adapter.call('orrery_spawn_preview', PREVIEW)['error']
    assert error['code'] == code and reason in error['message']
    assert adapter.call('orrery_spawn_status', {'idempotency_key': 'one'})['error']['code'] == 'not_found'
    dashboard.status, dashboard.answer = good
    assert adapter.call('orrery_spawn_preview', PREVIEW)['status'] == 'previewed'


def test_an_unsupported_dashboard_is_not_asked(adapter, dashboard):
    dashboard.version['api'] = 1  # Old enough to ignore dry_run and start the agent.
    assert adapter.call('orrery_spawn_preview', PREVIEW)['error']['code'] == 'spawn_dashboard_mismatch'
    assert dashboard.posts == []


def test_a_request_expires_after_ten_minutes(adapter, dashboard, monkeypatch):
    clock = SimpleNamespace(time=lambda: clock.now, now=1000)
    monkeypatch.setattr(message_requests, 'time', clock)
    assert adapter.call('orrery_spawn_preview', PREVIEW)['expires_at'] == 1600
    for now, status in ((1599, 'previewed'), (1600, 'expired')):
        clock.now = now
        assert adapter.call('orrery_spawn_status', {'idempotency_key': 'one'})['status'] == status
        assert adapter.call('orrery_spawn_preview', PREVIEW)['status'] == status
    assert len(dashboard.posts) == 1


def test_only_a_request_that_expired_unapproved_is_removed(adapter, monkeypatch):
    clock = SimpleNamespace(time=lambda: clock.now, now=1000)
    monkeypatch.setattr(message_requests, 'time', clock)

    def status(key):
        return adapter.call('orrery_spawn_status', {'idempotency_key': key})

    approved = {'starting': ('sending', None), 'unsure': ('unknown', None),
                'started': ('accepted', {'agent': 'SunnyCurie'}), 'refused': ('accepted', {'reason': 'agent_name'})}
    for key in ('ignored', *approved):
        adapter.call('orrery_spawn_preview', {**PREVIEW, 'idempotency_key': key, 'task': f'task of {key}'})
    state = adapter.gateway.spawn.state
    with state.transaction() as db:
        for key, (value, receipt) in approved.items():
            state.put(db, digest(key), {**state.get(db, digest(key)), 'state': value, 'receipt': receipt})
    kept = {key: status(key) for key in approved}
    assert [row['status'] for row in kept.values()] == ['unknown', 'unknown', 'accepted', 'refused']
    for clock.now, key, seen in ((1599, 'valid', 'previewed'), (1600, 'new', 'expired')):
        assert status('ignored')['status'] == seen
        adapter.call('orrery_spawn_preview', {**PREVIEW, 'idempotency_key': key})
    assert status('ignored')['error']['code'] == 'not_found' and status('valid')['status'] == 'previewed'
    assert {key: status(key) for key in approved} == kept
    saved = state.path.read_bytes()
    assert b'task of ignored' not in saved and b'task of starting' in saved


def test_only_twenty_requests_wait_for_the_person(adapter, dashboard, monkeypatch):
    def ask(key):
        return adapter.call('orrery_spawn_preview', {**PREVIEW, 'idempotency_key': key})

    assert [ask(f'key-{number}')['status'] for number in range(20)] == ['previewed'] * 20
    assert ask('more')['error']['code'] == 'spawn_queue_full' and ask('key-0')['status'] == 'previewed'
    assert adapter.call('orrery_spawn_status', {'idempotency_key': 'more'})['error']['code'] == 'not_found'
    # One that was approved no longer waits, and neither do the ones made for an earlier registration.
    state = adapter.gateway.spawn.state
    with state.transaction() as db:
        state.put(db, digest('key-0'), {**state.get(db, digest('key-0')), 'state': 'sending'})
    assert ask('more')['status'] == 'previewed' and ask('again')['error']['code'] == 'spawn_queue_full'
    register(adapter.profile, dashboard.folder, model='claude-opus-5-5')
    adapter.gateway = adapter.start()
    assert ask('again')['status'] == 'previewed'
    monkeypatch.setattr(message_requests, 'MAX_INTENTS', 22)
    assert ask('last')['error']['code'] == 'spawn_ledger_full'


def test_a_clock_that_moved_back_removes_nothing_and_does_not_raise_the_limit(adapter, monkeypatch):
    clock = SimpleNamespace(time=lambda: clock.now, now=1000)
    monkeypatch.setattr(message_requests, 'time', clock)

    def ask(key):
        return adapter.call('orrery_spawn_preview', {**PREVIEW, 'idempotency_key': key})

    assert [ask(f'key-{number}')['status'] for number in range(19)] == ['previewed'] * 19
    clock.now = 999
    assert ask('back')['status'] == 'previewed' and ask('more')['error']['code'] == 'spawn_queue_full'
    clock.now = 1000
    assert adapter.call('orrery_spawn_status', {'idempotency_key': 'key-0'})['status'] == 'previewed'


def test_a_changed_registration_needs_a_restart_and_a_new_request(adapter, dashboard):
    adapter.call('orrery_spawn_preview', PREVIEW)
    register(adapter.profile, dashboard.folder, model='claude-opus-5-5')
    assert adapter.call('orrery_spawn_preview', {**PREVIEW, 'idempotency_key': 'two'})['error']['code'] == 'spawn_configuration_changed'
    adapter.gateway = adapter.start()
    assert adapter.call('orrery_spawn_status', {'idempotency_key': 'one'})['error']['code'] == 'spawn_binding_changed'
    assert adapter.call('orrery_spawn_preview', {**PREVIEW, 'idempotency_key': 'two'})['model'] == 'claude-opus-5-5'


@pytest.mark.parametrize('content', [
    {'kind': 'orrery-mcp-spawn-v2'}, {'launches': {}}, {'launches': []}, {'more': 1}, {'launches': {'review': 'claude'}},
    {'launches': {'Bad name': {'dir': '/', 'provider': 'claude', 'model': 'm'}}}, {'launches': {'review': {'dir': '/', 'provider': 'claude', 'model': ''}}},
    *({'launches': {'review': {key: '/' for key in ('dir', 'provider', 'model') if key != missing}}} for missing in ('dir', 'provider', 'model')),
])
def test_an_incomplete_registration_refuses_to_start(adapter, content):
    private_json(adapter.profile, {**json.loads(adapter.profile.read_text()), **content})
    with pytest.raises(ConfigurationError):
        adapter.start()
    adapter.rpc('ping')


def test_a_registration_others_can_read_refuses_to_start(adapter):
    adapter.profile.chmod(0o644)
    with pytest.raises(ConfigurationError):
        adapter.start()
    adapter.rpc('ping')


def test_each_switch_is_off_by_default_and_works_alone(tmp_path):
    files = {'ORRERY_MCP_DAEMON_PROFILE': tmp_path.resolve() / 'daemon.json', 'ORRERY_MCP_SPAWN_PROFILE': tmp_path.resolve() / 'launches.json'}
    env = {'ORRERY_MCP_MODE': 'legacy', 'ORRERY_MCP_STATE_DIR': str(tmp_path / 'state'), **{key: str(path) for key, path in files.items()}}
    assert enabled_config(env) is None
    for flags in product('01', repeat=2):
        chosen = enabled_config({**env, 'ORRERY_MCP_ENABLE_MESSAGE': flags[0], 'ORRERY_MCP_ENABLE_SPAWN': flags[1]})
        assert flags == ('0', '0') and chosen is None or chosen[1:] == tuple(
            path if flag == '1' else None for flag, path in zip(flags, files.values()))
    env['ORRERY_MCP_ENABLE_SPAWN'] = '1'
    for bad in ({'ORRERY_MCP_ENABLE_SPAWN': 'yes'}, {'ORRERY_MCP_MODE': 'fresh'}, {'ORRERY_MCP_SPAWN_PROFILE': 'launches.json'}):
        with pytest.raises(ConfigurationError):
            enabled_config({**env, **bad})
    for missing in ('MODE', 'STATE_DIR', 'SPAWN_PROFILE'):
        with pytest.raises(ConfigurationError):
            enabled_config({key: value for key, value in env.items() if key != 'ORRERY_MCP_' + missing})


def test_check_command_shows_the_launches_without_the_folder(adapter, dashboard, monkeypatch, capsys):
    pair(adapter.config)
    for key, value in {'MODE': 'legacy', 'ENABLE_SPAWN': '1', 'SPAWN_PROFILE': adapter.profile,
                       'STATE_DIR': adapter.config.state_dir, 'DASHBOARD_URL': dashboard.url}.items():
        monkeypatch.setenv('ORRERY_MCP_' + key, str(value))
    assert main(['check']) == 0
    output = capsys.readouterr()
    adapter.replies.extend(output)
    status = json.loads(output.out)
    assert status['adapter']['message_enabled_on_server'] is status['adapter']['spawn_enabled_on_server'] is False
    assert status['spawn_authority']['launches'] == SHOWN and 'message_authority' not in status
    adapter.profile.write_text('{')
    assert main(['check']) == 2
    adapter.replies.extend(capsys.readouterr())


@pytest.mark.parametrize('mail', ['instance'], indirect=True)
def test_launch_checks_leave_the_send_tools_as_they_were(mail, dashboard, tmp_path):  # noqa: F811
    config, sender, reads = mail[:3]
    config = replace(config, dashboard_url=dashboard.url)
    launches = register(tmp_path.resolve() / 'launches.json', dashboard.folder)

    def ask(gateway, method, **params):
        return gateway.rpc({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})[1]['result']

    reading = ask(server.Gateway(config, reads), 'tools/list')['tools']
    sending = message_tools('bundled', LEGACY_MAIL_INSTANCE.pattern)
    announced = 'Bundled sends are explicitly enabled. ' + message_requests.NOTE
    with closing(BundledGateway(config, sender, reads)) as gateway:
        assert ask(gateway, 'tools/list')['tools'] == [*reading, *sending]
        assert ask(gateway, 'initialize')['instructions'] == announced
        alone = ask(gateway, 'tools/call', name='orrery_status', arguments={})['structuredContent']
        assert alone['adapter']['message_enabled_on_server'] is True and 'spawn_authority' not in alone
        assert ask(gateway, 'tools/call', name='orrery_spawn_preview', arguments=PREVIEW)['structuredContent']['error']['code'] == 'unknown_tool'
        assert not (config.state_dir / 'fresh-spawn').exists()
    with closing(BundledGateway(config, sender, reads, launches)) as gateway:
        tools = ask(gateway, 'tools/list')['tools']
        assert tools[:-2] == [*reading, *sending] and [tool['name'] for tool in tools[-2:]] == ['orrery_spawn_preview', 'orrery_spawn_status']
        assert ask(gateway, 'initialize')['instructions'] == f'{announced} Bundled launch requests are explicitly enabled. {NOTE}'
        both = ask(gateway, 'tools/call', name='orrery_status', arguments={})['structuredContent']
        assert both.pop('spawn_authority')['launches'] == SHOWN and both == alone
        assert ask(gateway, 'tools/call', name='orrery_spawn_preview', arguments=PREVIEW)['structuredContent']['status'] == 'previewed'
        assert ask(gateway, 'tools/call', name='orrery_message_status', arguments={'idempotency_key': 'one'})['structuredContent']['error']['code'] == 'not_found'
