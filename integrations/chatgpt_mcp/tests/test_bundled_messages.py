"""Use the existing bundled Mail and its management socket in two private scopes."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

import pytest
from PIL import Image

from orrery_chatgpt_mcp.bundled_server import BundledGateway, enabled_config, main
from orrery_chatgpt_mcp.server import Config, ConfigurationError, pair
from test_readonly import FakeDashboard, LEGACY, fake_http_server

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'integrations/codex_app/src'))
from agentstack_codex_app.agent_mail_client import AgentMailClient, AgentMailError, HttpJsonRpcTransport
from agentstack_codex_app.daemon_runtime import KIND, create_identity


def private_json(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return path


@pytest.fixture
def mail(tmp_path, request, monkeypatch):
    scope = request.param
    root = tmp_path.resolve()
    root.chmod(0o700)
    # Unix socket paths on macOS have a short maximum length.
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='mcp395-') as private_tmp:
        control = Path(private_tmp).resolve() / 'm.sock'
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        assert port not in {8765, 8770, 8781, 8791, 9250, 18765}
        url = f'http://127.0.0.1:{port}/api/'
        db = root / 'mail.sqlite'
        project = str(root / 'project')
        Path(project).mkdir()
        monkeypatch.setenv('HOME', str(root))
        monkeypatch.setenv('TMPDIR', private_tmp)
        env = {
            'HOME': str(root), 'TMPDIR': private_tmp, 'PATH': os.defpath,
            'PYTHONPATH': str(ROOT / 'packages/agentstack_mail/src'),
            'AGENTSTACK_MAIL_ENV_FILE': str(root / 'no.env'),
            'AGENTSTACK_MAIL_DATABASE_URL': f'sqlite+aiosqlite:///{db}',
            'AGENTSTACK_MAIL_STORAGE_ROOT': str(root / 'archive'),
            'AGENTSTACK_MAIL_MANAGEMENT_SOCKET': str(control),
            'AGENTSTACK_MAIL_HTTP_HOST': '127.0.0.1', 'AGENTSTACK_MAIL_HTTP_PORT': str(port),
            'AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE': 'passthrough',
            'AGENTSTACK_MAIL_HTTP_PATH': '/api/', 'AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED': 'false',
            'AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR': str(root / 'signals'),
            'AGENTSTACK_MAIL_HTTP_REQUEST_LOG_ENABLED': 'false',
            'AGENTSTACK_MAIL_COMPACT_SEND_RESULT': 'true' if scope == 'project' else 'false',
        }
        if scope == 'instance':
            # Run the same empty-schema initialization as the installer before Mail starts.
            subprocess.run([sys.executable, '-c',
                'import asyncio; from agentstack_mail.db import ensure_schema; '
                'from agentstack_mail.enrollment import ensure_mail_instance; '
                'loop = asyncio.new_event_loop(); loop.run_until_complete(ensure_schema()); '
                'loop.run_until_complete(ensure_mail_instance()); loop.close()'],
                cwd=root, env=env, check=True)
            subprocess.run([sys.executable, str(ROOT / 'scripts/lib/fresh_instance_scope.py'),
                '--home', str(root / 'install'), '--mail-db', str(db), '--project-key', project,
                '--management-socket', str(control), '--runtime-dir', str(root), '--mcp-url', url],
                cwd=root, env=env, check=True)

        client = AgentMailClient(HttpJsonRpcTransport(url, timeout=3, allow_redirects=False))
        process = subprocess.Popen([sys.executable, '-m', 'agentstack_mail.cli'], cwd=root,
                                   env=env, stdout=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                assert process.poll() is None
                if control.is_socket():
                    try:
                        health = client._call_tool_object('health_check', {})
                        break
                    except AgentMailError:
                        pass
                time.sleep(.1)
            else:
                pytest.fail('private Mail did not start')
            assert health.get('scope_mode', 'project') == scope
            instance = health['server_instance_id']
            if scope == 'instance':
                conn = root / 'install/connections/local.json'
            else:
                conn = private_json(root / 'connection.json', {
                    'kind': 'orrery-mail-connection-v1', 'mcp_url': url,
                    'runtime_dir': str(root), 'management_socket': str(control),
                    'expected_server_instance_id': instance, 'http_bearer_mode': 'disabled',
                })
            connection = json.loads(conn.read_text())
            assert (connection['mcp_url'], connection['management_socket']) == (url, str(control))
            assert connection['expected_server_instance_id'] == instance
            client._call_tool_object('ensure_project', {'human_key': project})
            token = uuid4().hex
            peer = client._call_tool_object('register_agent', {
                'project_key': project, 'name': 'AmberLake', 'program': 'fixture', 'model': 'fixture',
                'registration_token': token,
            })
            sender = create_identity(conn, project_key=project, name='BlueLake', journal_path=root / 'creation.json')
            path = private_json(root / 'daemon.json', {
                'kind': KIND, 'name': 'BlueLake', 'agent_id': sender['agent_id'], 'project_key': project,
                'connection': str(conn), 'peers': [{'name': peer['name'], 'id': peer['id']}],
                'lock_path': str(root / 'daemon.lock'), 'pause_path': str(root / 'paused'),
            })
            fields = {'scope_mode': scope}
            if scope == 'instance':
                fields['mail_instance_id'] = instance
            dashboard = FakeDashboard({**LEGACY, **fields}, {**fields, 'project_key': project,
                                                             'history_days': 30, 'agents': []})
            config = Config('legacy', url, port, root / 'state', project if scope == 'project' else None)
            args = {'idempotency_key': 'one', 'target_agent_id': peer['id'], 'expected_target_name': peer['name'],
                    'mail_instance_id': instance, 'subject': 'fixture instruction', 'body_md': '隔離本文\n2行目'}
            yield config, path, dashboard, args, client, project, token
        finally:
            process.terminate()
            process.wait(timeout=15)


def rpc(gateway, name, args):
    _, reply = gateway.rpc({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                            'params': {'name': 'orrery_message_' + name, 'arguments': args}})
    return reply['result']['structuredContent']


@pytest.mark.parametrize('mail', ['project', 'instance'], indirect=True)
def test_bundled_mail_receives_once(mail, tmp_path, monkeypatch):
    config, path, dashboard, args, client, project, token = mail
    sender = client.whois(project_key=project, agent_name='BlueLake')
    assert sender['attachments_policy'] == 'auto'
    slug = client._call_tool_object('ensure_project', {'human_key': project})['slug']
    Image.new('RGB', (1, 1)).save(tmp_path / 'archive' / 'projects' / slug / 'diagram.png')
    args = {**args, 'body_md': '隔離本文\n![図](diagram.png)'}
    sends = []
    post = HttpJsonRpcTransport.__call__

    def counted(transport, request):
        assert transport.endpoint == client.transport.endpoint
        params = request.get('params', {})
        if params.get('name') == 'send_message':
            assert params['arguments'].get('convert_images') is False
            sends.append(bool(params['arguments'].get('sender_token')))
        return post(transport, request)

    monkeypatch.setattr(HttpJsonRpcTransport, '__call__', counted)
    if config.project_key is None:
        mismatch = FakeDashboard({**dashboard.version, 'mail_instance_id': str(uuid4())}, dashboard.agents)
        with pytest.raises(ConfigurationError):
            BundledGateway(config, path, mismatch)
    with closing(BundledGateway(config, path, dashboard)) as gateway:
        for bad in ({'target_agent_id': args['target_agent_id'] + 1}, {'mail_instance_id': str(uuid4())},
                    {'sender_token': 'external'}):
            assert 'error' in rpc(gateway, 'preview', {**args, **bad})
        preview = rpc(gateway, 'preview', args)
        assert preview['message']['body_md'] == args['body_md']
        proof = {k: preview[k] for k in ('preview_id', 'content_digest')}
        proof['idempotency_key'] = args['idempotency_key']
        assert 'error' in rpc(gateway, 'commit', {**proof, 'content_digest': '0'*64})
        assert sends == []
        with ThreadPoolExecutor(2) as workers:
            outcomes = list(workers.map(lambda _: rpc(gateway, 'commit', proof)['status'], range(2)))
        assert 'accepted' in outcomes
    with closing(BundledGateway(config, path, dashboard)) as restarted:
        status = rpc(restarted, 'status', {'idempotency_key': 'one'})
        assert rpc(restarted, 'commit', proof) == status
        inbox = client.fetch_inbox(project_key=project, agent_name='AmberLake', registration_token=token, include_bodies=True)
        assert [row['id'] for row in inbox] == [status['receipt']['message_id']]
        assert inbox[0]['body_md'] == preview['message']['body_md']
        assert status['execution_status'] == 'unobserved' and sends == [True]

        # A lookup that now resolves the same name to a different ID must withhold the write.
        pending = rpc(restarted, 'preview', {**args, 'idempotency_key': 'replacement'})
        original_whois = restarted.messages.runtime.proxy.whois

        def replaced_peer(*positional, **keywords):
            row = original_whois(*positional, **keywords)
            return {**row, 'id': row['id'] + 1} if row.get('name') == 'AmberLake' else row

        with monkeypatch.context() as patch:
            patch.setattr(restarted.messages.runtime.proxy, 'whois', replaced_peer)
            blocked = rpc(restarted, 'commit', {'idempotency_key': 'replacement', 'preview_id': pending['preview_id'],
                                                'content_digest': pending['content_digest']})
        assert blocked['status'] == 'unknown' and sends == [True]

        # The recipient was active during preview. Retiring it must stop the actual send.
        pending = rpc(restarted, 'preview', {**args, 'idempotency_key': 'retiring'})
        client._call_tool_object('retire_agent', {'project_key': project, 'agent_name': 'AmberLake',
                                                  'registration_token': token})
        blocked = rpc(restarted, 'commit', {'idempotency_key': 'retiring', 'preview_id': pending['preview_id'],
                                            'content_digest': pending['content_digest']})
        assert blocked['status'] == 'unknown' and sends == [True]


def test_bundled_entrypoint_defaults_to_read_only():
    assert enabled_config({}) is None
    with pytest.raises(ConfigurationError):
        enabled_config({'ORRERY_MCP_ENABLE_MESSAGE': '1', 'ORRERY_MCP_MODE': 'legacy'})


@pytest.mark.parametrize('mail', ['project'], indirect=True)
@pytest.mark.parametrize('failure', ['claim_interrupted', 'reply_lost'])
def test_unresolved_claim_survives_restart(mail, monkeypatch, failure):
    config, path, dashboard, args, client, project, token = mail
    with closing(BundledGateway(config, path, dashboard)) as gateway:
        preview = rpc(gateway, 'preview', args)
        proof = {'preview_id': preview['preview_id'], 'content_digest': preview['content_digest'],
                 'idempotency_key': args['idempotency_key']}
        send = gateway.messages.send

        class Interrupted(BaseException):
            pass

        def interrupt(record):
            if failure == 'claim_interrupted':
                raise Interrupted
            assert send(record)['message_id'] > 0
            raise TimeoutError('response lost')

        monkeypatch.setattr(gateway.messages, 'send', interrupt)
        if failure == 'claim_interrupted':
            with pytest.raises(Interrupted):
                rpc(gateway, 'commit', proof)
        else:
            assert rpc(gateway, 'commit', proof)['status'] == 'unknown'

    with closing(BundledGateway(config, path, dashboard)) as restarted:
        reads = len(dashboard.calls)
        monkeypatch.setattr(restarted.messages.runtime, 'call', lambda *_: pytest.fail('unexpected Mail call'))
        status = rpc(restarted, 'status', {'idempotency_key': args['idempotency_key']})
        assert len(dashboard.calls) == reads
        assert status['status'] == 'unknown' and status['automatic_resend'] is False
        assert rpc(restarted, 'commit', proof) == status
        inbox = client.fetch_inbox(project_key=project, agent_name='AmberLake',
                                   registration_token=token, include_bodies=True)
        assert [row['body_md'] for row in inbox] == ([args['body_md']] if failure == 'reply_lost' else [])


@pytest.mark.parametrize('mail', ['instance'], indirect=True)
def test_bundled_check_uses_operator_config(mail, monkeypatch, capsys):
    config, path, dashboard, args, _, _, _ = mail
    # Exercise pairing and the normal CLI entry point against a private Dashboard.
    with fake_http_server({'/api/version': dashboard.version, '/api/agents?days=30': dashboard.agents}) as port:
        url = f'http://127.0.0.1:{port}'
        pair(replace(config, dashboard_url=url))
        for key, value in {
            'ORRERY_MCP_ENABLE_MESSAGE': '1', 'ORRERY_MCP_MODE': 'legacy',
            'ORRERY_MCP_STATE_DIR': str(config.state_dir), 'ORRERY_MCP_DAEMON_PROFILE': str(path),
            'ORRERY_MCP_DASHBOARD_URL': url,
        }.items():
            monkeypatch.setenv(key, value)
        monkeypatch.delenv('ORRERY_MCP_PROJECT_KEY', raising=False)
        assert main(['check']) == 0
        status = json.loads(capsys.readouterr().out)
        assert status['adapter']['message_enabled_on_server'] is True
        assert status['message_authority']['mail_instance_id'] == args['mail_instance_id']
