import hashlib
import importlib.util
import json
import time
from pathlib import Path

import pytest

from dashboard import mobile_spawn, model_loading, server

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('native_server_models', ROOT / 'hooks/native_server_models.py')
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)
URL = 'http://127.0.0.1:9/v1'
KEY = native.url_key(URL)


class Bench:
    def __init__(self, monkeypatch, saved=None):
        self.now, self.reads, self.rows, self.saved = 1000.0, [], [], dict(saved or {})
        monkeypatch.setattr(native, 'model_payload', self.payload)
        self.loads = model_loading.Loads(native, lambda: dict(self.saved), self.write, lambda: self.now)

    def payload(self, endpoint, key=None):
        self.reads.append(endpoint)
        if isinstance(self.rows, Exception):
            raise self.rows
        return {'running': [{'model': m, 'state': s, 'name': m.title(), 'cmd': 'secret --flag', 'proxy': 'http://x'}
                            for m, s in self.rows]}

    def write(self, saved):
        self.saved = saved

    def ask(self, turn=None, model='harbor'):
        return self.loads.agent(URL, model, turn)

    def load(self, seconds):
        """One watched load: absent, starting, ready."""
        self.rows = []
        self.ask(self.now)
        self.now += 5
        for _ in range(int(seconds // 5)):
            self.rows = [('harbor', 'starting')]
            self.ask()
            self.now += 5
        self.rows = [('harbor', 'ready')]
        self.ask()
        self.now += 5


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


def test_one_read_serves_every_viewer_and_the_command_stays_inside(bench):
    bench.rows = [('harbor', 'starting')]
    answers = [bench.ask(999) for _ in range(20)]
    assert bench.reads == ['http://127.0.0.1:9/running']
    assert 'secret' not in json.dumps(answers) and 'proxy' not in json.dumps(answers)
    bench.now += 5
    bench.ask()
    assert len(bench.reads) == 2


def test_an_amount_needs_two_watched_loads_then_uses_the_middle_of_three(bench):
    def estimate():
        bench.rows = []
        bench.ask()
        bench.now += 5
        bench.rows = [('harbor', 'starting')]
        value = bench.ask()['load']['estimate']
        bench.now += 60          # nobody watched the end, so nothing is learned
        bench.rows = [('harbor', 'ready')]
        bench.ask()
        bench.now += 5
        return value
    assert estimate() is None
    bench.load(230)
    assert estimate() is None
    bench.load(50)
    assert estimate() == 50
    bench.load(60)
    assert estimate() == 60
    assert list(bench.saved.values()) == [[60, 50, 230]]


def test_a_load_whose_start_was_not_seen_gets_no_amount_and_is_not_saved(monkeypatch):
    bench = Bench(monkeypatch, {KEY + ' harbor': [50, 50, 50]})
    bench.rows = [('harbor', 'starting')]
    assert bench.ask()['load'] == {'phase': 'loading', 'model': 'Harbor', 'elapsed': None, 'estimate': None}
    bench.now += 5
    assert bench.ask(bench.now - 90)['load']['estimate'] is None      # a turn far older than the first sight
    bench.now += 5
    bench.rows = [('harbor', 'ready')]
    bench.ask()
    assert bench.saved == {KEY + ' harbor': [50, 50, 50]}


def test_a_turn_that_just_began_dates_the_load(monkeypatch):
    bench = Bench(monkeypatch, {KEY + ' harbor': [50, 40]})
    bench.rows = [('harbor', 'starting')]
    assert bench.ask(bench.now - 3)['load'] == {
        'phase': 'loading', 'model': 'Harbor', 'elapsed': 3, 'estimate': 50}


def test_a_later_turn_does_not_date_a_load_already_running(monkeypatch):
    bench = Bench(monkeypatch, {KEY + ' harbor': [50, 40]})
    bench.rows = [('harbor', 'starting')]
    bench.ask()
    bench.now += 5
    load = bench.ask(bench.now - 2)['load']
    assert (load['elapsed'], load['estimate']) == (None, None)


def test_another_model_on_the_server_is_no_reason_to_say_waiting(bench):
    bench.rows = [('harbor', 'ready')]
    assert bench.ask(990)['load'] == {'phase': 'ready', 'elapsed': 10}
    bench.now += 5
    for state in ('starting', 'ready', 'stopping'):
        bench.rows = [('juniper', state)]
        assert bench.ask(990)['load'] is None
        bench.now += 5


@pytest.mark.parametrize('name', [
    'http://10.0.0.5:8080/v1', '10.0.0.5', 'gpu-box.example:8080', 'GPU-Box.example', 'me@gpu', '/srv/models/x.gguf',
    '[fd00::1]', '', None, 7, 'x' * 300])
def test_an_address_is_never_shown_as_a_name(name):
    url = 'http://gpu-box.example:8080/v1'
    assert model_loading.shown_name({'name': name, 'model': 'org/harbor:27b'}, url) == 'org/harbor:27b'
    assert model_loading.shown_name({'name': 'Harbor 27B', 'model': 'x'}, url) == 'Harbor 27B'


def test_a_server_without_running_is_left_alone(bench):
    bench.rows = ValueError('model_discovery_failed')
    for _ in range(10):
        assert bench.ask() == {'supported': False, 'load': None}
        bench.now += 5
    assert len(bench.reads) == 1


def test_a_failed_read_after_a_good_one_shows_plain_working(bench):
    bench.rows = [('harbor', 'starting')]
    bench.ask(999)
    bench.now += 5
    bench.rows = ValueError('model_discovery_failed')
    assert bench.ask() == {'supported': True, 'load': None}


def test_only_keyless_dynamic_connections_are_read():
    document = {'backends': {
        'open': {'model_source': 'server', 'urls': [URL], 'credential_ref': {'store': 'none'}},
        'keyed': {'model_source': 'server', 'urls': ['http://127.0.0.1:8'], 'credential_ref': {'store': 'keychain'}},
        'fixed': {'urls': ['http://127.0.0.1:7'], 'credential_ref': {'store': 'none'}}}}
    assert model_loading.keyless_servers(document, native) == {('open', 0): URL}
    assert model_loading.keyless_servers({}, native) == {}


def test_the_turn_start_is_known_only_when_the_change_was_watched():
    generation, now = ('dsh', 1), 500.0
    since = lambda cached, state: server._work_since(cached, generation, now, state)
    assert since(None, 'work') == (0, now)
    assert since((now - 60, generation, {}), 'work') == (0, now)
    assert since((now - 3, ('dsh', 2), {}), 'work') == (0, now)
    assert abs(since((now - 3, generation, {}), 'work')[0] - time.time()) < 5
    turn = {'work_since': (7, now - 5)}
    assert since((now - 5, generation, turn), 'work') == (7, now)
    assert since((now - 5, generation, turn), 'wait') is None
    # One unreadable screen keeps the turn; a pane too narrow to read when idle does not.
    assert since((now - 5, generation, turn), None) == (7, now - 5)
    assert since((now - 5, generation, {'work_since': (7, now - 10)}), None) is None


def test_the_payload_follows_the_agents_saved_launch(monkeypatch, tmp_path):
    manifest = tmp_path / 'backends.json'
    manifest.write_text(json.dumps({'backends': {'shop': {
        'model_source': 'server', 'urls': [URL], 'credential_ref': {'store': 'none'}}}}))
    (tmp_path / 'child-agents').mkdir()
    (tmp_path / 'run').mkdir()
    for path, value in ((tmp_path / 'child-agents/Cedar.json', {'harness_state_dir': str(tmp_path / 'run')}),
                        (tmp_path / 'run/input.json', {'url_key': KEY, 'model': 'harbor'})):
        path.write_text(json.dumps(value))
        path.chmod(0o600)
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(manifest))
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    monkeypatch.setattr(server, '_model_loads', None)
    launcher = server._standard_catalog_module().thin_launcher().native_server_models
    monkeypatch.setattr(launcher, 'model_payload', lambda url: {'running': [
        {'model': 'harbor', 'state': 'starting', 'name': 'Harbor 27B', 'cmd': 'x'}]})
    monkeypatch.setattr(server.model_controller, '_cache', None)
    monkeypatch.setattr(server.model_controller, '_next', 0.0)
    monkeypatch.setattr(server.model_controller, '_fallback', lambda req: [
        {'provider': 'shop', 'url_index': 0, 'models': [{'id': 'harbor', 'phase': 'loading'}]}])
    assert server.model_load_payload('Cedar')['load']['model'] == 'Harbor 27B'
    assert server.model_load_payload('Nobody') == {'supported': False, 'load': None}
    assert server.model_load_payload('../Cedar') == {'supported': False, 'load': None}
    assert server.model_load_payload()['loads'] == [
        {'provider': 'shop', 'url_index': 0, 'id': 'harbor', 'phase': 'loading', 'elapsed': None, 'estimate': None}]
    monkeypatch.delenv('AGENTSTACK_MANAGED_SPAWN_CONFIG')
    assert server.model_load_payload('Cedar') == {'supported': False, 'load': None}


def test_the_phone_list_says_which_models_are_not_loaded():
    harness = [{'id': 'dsh', 'label': 'dsh', 'available': True, 'default': True}]
    rows = [{'id': name, 'url_index': 0, 'url_key': KEY, 'model_state': state, 'harnesses': harness}
            for name, state in (('harbor', 'loaded'), ('juniper', 'unloaded'), ('sable', 'loaded'))]
    models, _ = mobile_spawn._catalog_choices({
        'providers': [{'id': 'shop', 'label': 'Workshop', 'locality': 'local', 'models': rows}],
        'dirs': [{'path': '/workspace', 'label': 'Workspace'}]})
    assert [m.get('unloaded') for m in models] == [None, True, None]


def test_the_cockpit_and_the_phone_draw_with_the_same_file():
    """bridge/tests/test_model_load.py in the cockpit pins the same digest: change both together."""
    source = (ROOT / 'dashboard/mobile/model_load.js').read_bytes()
    assert hashlib.sha256(source).hexdigest() == '17e3935f413c00ec391074189477da31140a7b385c4e3a4dd2dbe817c1148220'
