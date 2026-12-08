"""Opt-in wire tests with pinned native CLIs, a private tmux and loopback APIs."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from dashboard import server


ROOT = Path(__file__).resolve().parents[1]
MODEL = 'deepseek-flash'
NAME = 'EffortFixture'


def save(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return str(path)


@contextmanager
def http(handler):
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as listener:
        worker = threading.Thread(target=listener.serve_forever, kwargs={'poll_interval': 0.02})
        worker.start()
        try:
            yield f'http://127.0.0.1:{listener.server_port}'
        finally:
            listener.shutdown()
            worker.join()


def api_handler(requests):
    class API(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != '/v1/models':
                self.send_error(404)
                return
            data = json.dumps({'object': 'list', 'data': [{'id': MODEL, 'object': 'model',
                'context_length': 65536}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.path, body))
            if self.path == '/anthropic/v1/messages':
                rows = [
                    ('message_start', {'message': {'id': 'fixture', 'type': 'message', 'role': 'assistant',
                        'content': [], 'model': MODEL, 'usage': {'input_tokens': 1, 'output_tokens': 0}}}),
                    ('content_block_start', {'index': 0, 'content_block': {'type': 'text', 'text': ''}}),
                    ('content_block_delta', {'index': 0, 'delta': {'type': 'text_delta', 'text': 'fixture-ok'}}),
                    ('content_block_stop', {'index': 0}),
                    ('message_delta', {'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 1}}),
                    ('message_stop', {}),
                ]
                payload = ''.join(f'event: {kind}\ndata: {json.dumps(dict(data, type=kind))}\n\n'
                                  for kind, data in rows)
            elif self.path == '/v1/chat/completions' and body.get('stream'):
                base = {'id': 'fixture', 'object': 'chat.completion.chunk', 'model': MODEL, 'created': 1}
                rows = [dict(base, choices=[{'index': 0, 'delta': {'role': 'assistant', 'content': 'fixture-ok'},
                                            'finish_reason': 'stop'}])]
                payload = ''.join(f'data: {json.dumps(data)}\n\n' for data in rows) + 'data: [DONE]\n\n'
            elif self.path == '/v1/chat/completions':
                payload = json.dumps({'id': 'fixture-title', 'object': 'chat.completion', 'model': MODEL,
                    'created': 1, 'choices': [{'index': 0, 'message': {'role': 'assistant',
                        'content': 'Fixture conversation'}, 'finish_reason': 'stop'}]})
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(payload.encode())
                return
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(payload.encode())

    return API


def dsh_plan(base, state, document, origin):
    runtime, node = (os.environ.get(f'ORRERY_DSH_TEST_{key}') for key in ('RUNTIME', 'NODE'))
    if not runtime or not node:
        pytest.skip('Explicit pinned dsh runtime and Node required')
    receipt = save(base / 'owner.json', {'harness': 'dsh', 'complete': True, 'variant': 'plain-datadir',
        'thin_config_contract': 1, 'details': {'runtime': runtime, 'node': node,
            'runtime_receipt': str(Path(runtime).parent / 'evidence/upstream-runtime.json')}})
    backends = save(base / 'backends.json', {'backends': {'deepseek': {'model': MODEL,
        'base_url': origin + '/anthropic', 'keychain': {'service': 'fixture', 'account': 'fixture'}}}})
    template = save(base / 'template.json', {'runtime': runtime, 'node': node,
        'generation_receipt': receipt, 'backend_file': backends})
    save(Path(document['manifest_file']), {'enabled': True, 'backends': {'deepseek': {'model': MODEL}},
        'harnesses': {'dsh': {'config_file': template}}})
    document['mcp_config'] = save(base / 'mcp.json', {'mcpServers': {}})
    document['mcp_selection'] = {'servers': {}, 'inherit': False, 'approved': {}, 'enabled_tools': {}}
    for key in ('prompt_file', 'instructions_file'):
        file = base / key
        file.touch()
        document[key] = str(file)
    source = save(state / 'input.json', document)
    output = base / 'plan.json'
    result = subprocess.run([sys.executable, str(ROOT / 'integrations/dsh/thin_config.py'),
        '--input', source, '--out', str(output)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    plan = json.loads(output.read_text())
    wrapper = base / 'credential-fixture.mjs'
    plugin = ROOT / 'integrations/dsh/keychain_credentials.mjs'
    wrapper.write_text(f'import {{install}} from {json.dumps(plugin.as_uri())};\n'
                       'export const apply = (ctx, config) => install(ctx, config, async () => "fixture-key");\n')
    overlay = Path(plan['config_dir']) / 'native.patch.json'
    rows = json.loads(overlay.read_text())
    next(entry for row in rows for entry in row.get('insert', [])
         if entry['id'] == 'orrery-keychain-credentials')['name'] = str(wrapper)
    save(overlay, rows)
    network = base / 'local-only.mjs'
    network.write_text(f'const allowed = {json.dumps(origin)}; const fetch0 = globalThis.fetch;\n'
                       'globalThis.fetch = (url, ...args) => {\n'
                       '  if (new URL(url).origin !== allowed) throw Error("external network disabled");\n'
                       '  return fetch0(url, ...args);\n};\n')
    return plan['argv'], {**plan['env'], 'DSH_TELEMETRY_DISABLED': '1',
                          'NODE_OPTIONS': '--import=' + network.as_uri()}


def hermes_plan(base, state, document, origin):
    source, python = (os.environ.get(f'ORRERY_HERMES_TEST_{key}') for key in ('SOURCE', 'PYTHON'))
    if not source or not python:
        pytest.skip('Explicit pinned Hermes source and Python required')
    save(state / 'input.json', document)
    profile = base / 'hermes'
    profile.mkdir()
    save(profile / 'config.yaml', {'model': {'provider': 'fixture-api', 'default': MODEL,
        'base_url': origin + '/v1', 'api_mode': 'chat_completions', 'context_length': 65536},
        'providers': {'fixture-api': {'base_url': origin + '/v1', 'api_mode': 'chat_completions',
                                      'key_cmd': '/usr/bin/printf fixture-key'}},
        'auth': {'adopt_external_logins': False},
        'agent': {'reasoning_effort': 'high'}, 'display': {'busy_input_mode': 'queue'},
        'telemetry': {'shared_metrics': {'enabled': False, 'send': False, 'offer_version': 2}}})
    (base / 'sitecustomize.py').write_text(f'''import sys
def audit(event, args):
    if event == 'socket.connect' and args[1] != ('127.0.0.1', {int(origin.rsplit(':', 1)[1])}):
        raise OSError('external network disabled')
    if event == 'socket.getaddrinfo' and args[0] != '127.0.0.1':
        raise OSError('external DNS disabled')
sys.addaudithook(audit)
''')
    prompt = base / 'first-prompt.txt'
    prompt.write_text('fixture first turn')
    return [python, str(Path(python).parent / 'hermes'), 'chat', '--query-file', str(prompt)], {
        'HERMES_HOME': str(profile), 'HERMES_BUNDLED_LOCALES': str(Path(source) / 'locales'),
        'PYTHONPATH': os.pathsep.join((str(base), source)), 'PYTHONDONTWRITEBYTECODE': '1',
        'OPENAI_API_KEY': 'fixture-key', 'HERMES_DISABLE_LAZY_INSTALLS': '1', 'UV_OFFLINE': '1',
    }


@pytest.mark.parametrize('program,make_plan,route', [
    ('dsh', dsh_plan, '/anthropic/v1/messages'), ('hermes', hermes_plan, '/v1/chat/completions'),
])
def test_next_native_request_uses_the_dashboard_effort(tmp_path, monkeypatch, program, make_plan, route):
    tmux_bin = shutil.which('tmux')
    if not tmux_bin or sys.platform not in ('linux', 'darwin'):
        pytest.skip('Native tmux required')
    home = tmp_path / 'home'
    home.mkdir()
    runtime = tmp_path / 'runtime'
    state = runtime / 'child-agents' / (NAME + '.harness')
    state.parent.mkdir(parents=True, mode=0o700)
    state.mkdir(mode=0o700)
    save(state.with_suffix('.json'), {'agent_name': NAME, 'program': program, 'launch_origin': 'child',
                                    'harness_state_dir': str(state)})
    manifest = str(tmp_path / 'manifest.json')
    document = {'backend_id': 'deepseek', 'program': program, 'agent_name': NAME, 'model': MODEL,
                'cwd': str(tmp_path), 'state_dir': str(state), 'runtime_dir': str(runtime),
                'manifest_file': manifest, 'product_root': str(ROOT), 'effort': 'high'}
    env = {'HOME': str(home), 'PATH': os.defpath, 'TERM': 'xterm-256color', 'LANG': 'C.UTF-8'}

    def tmux(args, **kwargs):
        return subprocess.run([tmux_bin, '-S', str(tmp_path / 'tmux.sock'), '-f', '/dev/null', *args],
                              env=env, **kwargs)

    def screen():
        result = tmux(['capture-pane', '-pt', NAME, '-S', '-80'], capture_output=True, text=True)
        return result.stdout

    def wait_for(check):
        until = time.monotonic() + 20
        while time.monotonic() < until:
            if check():
                return
            time.sleep(0.05)
        pytest.fail(screen())

    def send(line):
        if program == 'hermes':
            pane = tmux(['display-message', '-pt', NAME, '#{pane_id}'], check=True,
                        capture_output=True, text=True).stdout.strip()
            error = server._MODE_API['runtime_tmux_api']()['submit_terminal_text'](
                lambda *args, **kwargs: tmux(args, capture_output=True, text=True, timeout=3, **kwargs),
                lambda: True, pane, line, activity=lambda text: server.harness_activity.parse_activity(text, program))
            assert error is None, (error, screen())
            return
        tmux(['send-keys', '-lt', NAME, line], check=True)
        wait_for(lambda: line in screen())
        tmux(['send-keys', '-t', NAME, 'C-m'], check=True)

    def request_for(line):
        return next((body for path, body in requests
                     if path == route and body.get('stream') and line in json.dumps(body.get('messages', []))), None)

    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', manifest)
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(server, 'DB_PATH', str(tmp_path / 'fixture.sqlite3'))
    monkeypatch.setattr(server, 'FRESH_MODE', False)
    monkeypatch.setattr(server, 'GLOBAL_MODE', False)
    monkeypatch.setattr(server, '_tmux_run', tmux)
    monkeypatch.setattr(server, '_mail_agent_for', lambda _: {'program': program, 'model': MODEL})
    requests = []
    with http(api_handler(requests)) as origin, http(server.Handler) as dashboard:
        argv, overrides = make_plan(tmp_path, state, document, origin)
        launch = ['env', '-i', *(f'{key}={value}' for key, value in (env | overrides).items()), *argv]
        tmux(['new-session', '-d', '-x', '120', '-y', '35', '-s', NAME, '-c', str(tmp_path),
              'exec ' + shlex.join(launch)], check=True)
        try:
            if program == 'dsh':
                wait_for(lambda: 'Say something' in screen())
                send('fixture first turn')
            wait_for(lambda: request_for('fixture first turn') and 'fixture-ok' in screen())
            first = request_for('fixture first turn')
            session = server.tmux_state()[NAME]
            fields = server._action_launch_fields(session, program, server._process_tree_snapshot(fresh=True))
            assert fields is not None
            proof = server._action_launch_revision(fields, server._action_process_births(set(fields[3:5])))
            request = Request(dashboard + '/api/jump', data=json.dumps(
                {'session': NAME, 'expected_start': proof, 'effort': 'max'}).encode(),
                headers={'Content-Type': 'application/json'})
            try:
                response = urlopen(request, timeout=10)
            except HTTPError as error:
                response = error
            with response:
                result = json.load(response)
            assert result['ok'], (result, screen())
            if program == 'hermes':
                wait_for(lambda: "Reasoning effort set to 'max'" in screen())
            send('fixture second turn')
            wait_for(lambda: request_for('fixture second turn'))
            second = request_for('fixture second turn')
            assert 'fixture first turn' in json.dumps(second['messages'])
            if program == 'dsh':
                assert [body['output_config']['effort'] for body in (first, second)] == ['high', 'max']
                assert server._effort_evidence({'harness_state_dir': str(state)})['kind'] == 'applied'
            else:
                assert [body['reasoning_effort'] for body in (first, second)] == ['high', 'max']
        finally:
            tmux(['kill-server'], capture_output=True)
