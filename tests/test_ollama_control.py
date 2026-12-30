"""Run the Ollama example through the dashboard's JSON command interface."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from dashboard import server

COMMAND = Path(__file__).resolve().parents[1] / 'examples/ollama_control.py'
controller = server.model_controller


@pytest.fixture
def ollama(monkeypatch, tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, data, code=200):
            self.send_response(code)
            if code == 302:
                self.send_header('Location', '/api/ps')
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_GET(self):
            names = {'/api/tags': httpd.names, '/api/ps': httpd.loaded}[self.path]
            self.reply({'models': [{'name': name} for name in names]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            httpd.posts.append((self.path, body))
            if httpd.refusal:
                return self.reply({'error': 'refused'}, httpd.refusal)
            httpd.loaded = [] if body.get('keep_alive') == 0 else [body['model']]
            self.reply({'done': True})

    with HTTPServer(('127.0.0.1', 0), Handler) as httpd:
        httpd.names, httpd.loaded = ['iris:latest'], []
        httpd.posts, httpd.refusal = [], None
        url = f'http://127.0.0.1:{httpd.server_port}'
        manifest = tmp_path / 'catalog.json'
        manifest.write_text(json.dumps({'backends': {'ollama': {'model_source': 'server', 'urls': [url + '/v1']}}}))
        monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(manifest))
        monkeypatch.setenv('ORRERY_MODEL_COMMAND', json.dumps([sys.executable, str(COMMAND)]))
        monkeypatch.setenv('OLLAMA_CONTROL_URL', url)
        monkeypatch.setenv('OLLAMA_CONTROL_PROVIDER', 'ollama')
        # A proxy that never answers: the command must not use it.
        monkeypatch.setenv('http_proxy', 'http://127.0.0.1:9')
        monkeypatch.delenv('no_proxy', raising=False)
        monkeypatch.delenv('NO_PROXY', raising=False)
        monkeypatch.setattr(server, '_model_users', dict)
        for key, value in [('_cache', None), ('_next', 0), ('READ_INTERVAL', 0), ('_job', {}), ('_recent', [])]:
            monkeypatch.setattr(controller, key, value)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield httpd
        finally:
            httpd.shutdown()
            thread.join()


def apply(change=None):
    """Change Ollama between the dashboard's admission read and the command's own check."""
    def snapshot(check):
        data = server.model_load_payload(check=check)
        if change and controller._job['phase'] == 'checking':
            change()
        return data

    review = server.model_load_payload()['inventory'][0]['models'][0]['review']
    controller._job.clear()
    controller._job.update(ticket='a' * 32, phase='checking', message='Checking activity',
                           start=controller.time.monotonic())
    controller._apply(review['token'], snapshot)
    return controller.receipts()[-1]


def test_inventory(ollama):
    ollama.names.append('oak')
    ollama.loaded = ['oak']
    host, = server.model_load_payload()['inventory']
    idle, ready = host['models']
    assert (idle['id'], idle['phase'], ready['id'], ready['phase']) == ('iris:latest', 'idle', 'oak', 'ready')
    assert host['inflight'] is None
    assert idle['review']['inflight_unknown'] and ready['review']['inflight_unknown']
    assert ready['review']['drops'] == ['oak']


def test_load_and_unload(ollama):
    assert apply()['message'] == 'Loaded · verified'
    assert apply()['message'] == 'Unloaded · verified'
    assert ollama.posts == [('/api/generate', {'model': 'iris:latest'}),
                            ('/api/generate', {'model': 'iris:latest', 'keep_alive': 0})]


def test_unreachable(ollama):
    def disconnect():
        ollama.shutdown()
        ollama.server_close()

    result = apply(disconnect)
    assert result['phase'] == 'error'
    assert result['message'] == 'Cannot reach the model server. Result unknown.'
    assert server.model_load_payload()['inventory'][0]['unavailable']


def test_missing_model(ollama):
    result = apply(ollama.names.clear)
    assert result['phase'] == 'error'
    assert result['message'] == 'Model not found on the server.'
    assert not ollama.posts


@pytest.mark.parametrize('status, message', [(302, 'Cannot reach the model server. Result unknown.'),
                                             (404, 'Model not found on the server.'),
                                             (500, 'Model failed to load. Check server logs.')])
def test_refused_load(ollama, status, message):
    ollama.refusal = status
    assert apply()['message'] == message
    assert len(ollama.posts) == 1


def test_changed_inventory(ollama):
    assert apply(lambda: ollama.names.append('oak'))['message'] == 'Server configuration changed. Review again.'
    assert not ollama.posts
