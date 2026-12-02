"""Mobile browsing against the Dashboard's directory rules and ephemeral relay."""
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode

import pytest

from dashboard import mobile_relay as relay, mobile_spawn, server as dashboard
from _dashboard_http_fixture import dashboard_http_fixture
from test_mobile_relay import Store, serving
from test_mobile_spawn import CATALOG, HEADERS, OWNER, ORIGIN, Input, fixture, local_catalog, payload, request


@pytest.fixture
def picker(tmp_path, monkeypatch):
    root = tmp_path / 'projects'
    child = root / 'telemetry'
    match = child / 'Build café'
    other_root = tmp_path / 'archive'
    outside = tmp_path / 'projects-private'
    for path in [match, other_root, outside]:
        path.mkdir(parents=True)
    (root / 'Escape').symlink_to(outside, target_is_directory=True)
    (other_root / 'Build other').mkdir()
    monkeypatch.setenv('AGENTSTACK_SPAWN_ROOTS', f'{root}:{other_root}')
    monkeypatch.setenv('AGENTSTACK_SPAWN_DIRS', str(outside))
    monkeypatch.setattr(dashboard, '_spawn_search_cache', None)
    root, child, match, other_root, outside = map(lambda path: path.resolve(), [root, child, match, other_root, outside])

    paths = dict(root=root, child=child, match=match, other=other_root, outside=outside)
    source = {**CATALOG, 'dirs': [{'path': str(root), 'label': 'Projects'}, {'path': str(other_root), 'label': 'Archive'}],
              'native_browser_dirs': [str(root)]}
    calls, demo = [], {'supported': True, 'on': False}

    class Demo:
        def status(self):
            return demo

    def folders(parts):
        try:
            if parts.path == '/api/fs/dirs':
                return dashboard._spawn_directory_suggestions_query(parts.query), 200
            if 'q=upstream-error&' in parts.query:
                raise ValueError('upstream_error')
            return dashboard._spawn_directory_search_query(parts.query), 200
        except ValueError:
            return {'error': 'upstream detail mentioning a private path'}, 400

    entitlement = Input(31)
    entitlement.send_from_phone = True
    with serving(fixture(calls, catalog=source, folders=folders)) as upstream:
        config = relay.Config(OWNER, ORIGIN, upstream_port=upstream, input_enabled=True, phone_policy_reviewed=True)
        app = relay.make_server(config, store=Store(), input_client=entitlement, demo_client=Demo(),
                                test_port=0, can_send=lambda: entitlement.send_from_phone)
        app.mobile_spawn._fetch_catalog = lambda: source
        with serving(app) as port:
            yield port, paths, calls, entitlement, demo


def browse(port, catalog, directory=None):
    params = {'catalog': catalog['catalog']}
    if directory is not None:
        params['directory'] = directory
    return request(port, 'GET', '/view/spawn/dirs?' + urlencode(params))


def folder_smoke(catalog, browse_result, *, account=None, demo_mask='', literal_tilde=None):
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js is unavailable')
    root = Path(__file__).resolve().parents[1]
    fixture = root / 'tests/fixtures/mobile_spawn_smoke.cjs'
    result = subprocess.run(
        [node, str(fixture), str(root / 'dashboard/mobile/spawn.js'), str(demo_mask)],
        input=json.dumps(dict(catalog=catalog, browse=browse_result, account=account, literalTilde=literal_tilde)),
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_folder_editor_opens_when_all_presets_are_outside_allowed_roots(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    project, home, allowed, second = [root / name for name in ('project', 'home', 'allowed', 'second')]
    for directory in (project, home, allowed, second):
        directory.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('AGENTSTACK_SPAWN_ROOTS', f'{allowed}:{second}')
    source = {**CATALOG, 'dirs': [{'path': str(project)}, {'path': '~'}]}
    app = mobile_spawn.MobileSpawn(lambda: source, None, None,
                                   directories=lambda path, mode: dashboard.spawn_directory_suggestions(path, mode=mode),
                                   search=dashboard.spawn_directory_search)
    catalog = app.catalog('epoch', configurable=True)
    assert [item['path'] for item in catalog['directories']] == [str(allowed), str(second)]
    folder_smoke(catalog, app.folders('epoch', catalog['catalog'], 0))


def test_demo_mode_masks_home_without_hiding_subfolder_names():
    bridge = os.environ.get('ORRERY_DEMO_BRIDGE_ROOT')
    if not bridge or not (demo_mask := Path(bridge).resolve() / 'demo_mask.js').is_file():
        pytest.skip('paired Demo mask script required')
    account = 'fixture-account'
    home_path = '/' + '/'.join(('Users', account))
    home = {'index': 0, 'path': home_path, 'label': '~', 'home': True}
    child = {'index': 1, 'path': home_path + '/Field notes', 'label': 'Field notes'}
    models, _ = mobile_spawn._catalog_choices(CATALOG)
    catalog = dict(catalog='fixture', configurable=True, folder_picker=True, models=models, directories=[home])
    folder_smoke(catalog, dict(roots=[home], breadcrumbs=[home], directories=[child]),
                 account=account, demo_mask=demo_mask)


def test_browse_marks_home_even_when_it_is_not_a_preset(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    home = root / 'user-home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('AGENTSTACK_SPAWN_ROOTS', str(root))
    source = {**CATALOG, 'dirs': [{'path': str(root), 'label': 'Root'}]}
    app = mobile_spawn.MobileSpawn(lambda: source, None, None,
                                   directories=lambda path, mode: dashboard.spawn_directory_suggestions(path, mode=mode),
                                   search=dashboard.spawn_directory_search)
    catalog = app.catalog('epoch', configurable=True)
    [entry] = app.folders('epoch', catalog['catalog'], 0)['directories']
    assert entry['label'] == '~' and entry['path'] == str(home) and entry['home'] is True
    crumbs = app.folders('epoch', catalog['catalog'], entry['index'])['breadcrumbs']
    assert crumbs[-1] == entry
    source['dirs'].append({'path': '~'})
    assert app.catalog('epoch', configurable=True)['directories'][1] == {
        'path': str(home), 'label': '~', 'home': True,
    }


def test_literal_tilde_folder_keeps_its_path_and_parent(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    target = root / '~'
    target.mkdir()
    monkeypatch.setenv('AGENTSTACK_SPAWN_ROOTS', str(root))
    source = {**CATALOG, 'dirs': [{'path': str(root), 'label': 'Workspace'}]}
    app = mobile_spawn.MobileSpawn(lambda: source, None, None,
                                   directories=lambda path, mode: dashboard.spawn_directory_suggestions(path, mode=mode),
                                   search=dashboard.spawn_directory_search)
    catalog = app.catalog('epoch', configurable=True)
    listing = app.folders('epoch', catalog['catalog'], 0)
    [entry] = listing['directories']
    assert entry['label'] == '~' and entry.get('home') is not True
    folder_smoke(catalog, listing, literal_tilde={'path': str(target), 'parent': str(root)})


def test_launch_rechecks_directory_after_capability_read(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    allowed, outside = root / 'allowed', root / 'outside'
    target = allowed / 'selected'
    target.mkdir(parents=True)
    outside.mkdir()
    monkeypatch.setenv('AGENTSTACK_SPAWN_ROOTS', str(allowed))
    source = {**CATALOG, 'dirs': [{'path': str(target)}]}
    replace = False
    launched = []

    def capability():
        if replace and not target.is_symlink():
            target.rmdir()
            target.symlink_to(outside, target_is_directory=True)
        return {'epoch': 'epoch'}

    app = mobile_spawn.MobileSpawn(lambda: source, lambda body: launched.append(body) or {'ok': False},
                                   None, directories=lambda path, mode: dashboard.spawn_directory_suggestions(path, mode=mode),
                                   capability=capability)
    app.capability()
    catalog = app.catalog('epoch', configurable=True)
    replace = True
    result = app.launch('epoch', payload(catalog))
    assert launched == []
    assert result['state'] == 'failed' and result['failure_reason'] == 'launch_directory'


def test_dashboard_spawn_rejects_directory_replaced_after_relay_scope(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    allowed, outside = root / 'allowed', root / 'outside'
    target = allowed / 'selected'
    target.mkdir(parents=True)
    outside.mkdir()
    monkeypatch.setenv('AGENTSTACK_SPAWN_ROOTS', str(allowed))
    monkeypatch.setattr(dashboard, '_project_key', lambda: '/fixture/project')
    monkeypatch.setattr(dashboard, 'SPAWN_SCRIPT', str(Path(__file__).resolve().parents[1] / 'hooks/spawn_child.sh'))
    monkeypatch.setattr(dashboard, '_claude_catalog', lambda: SimpleNamespace(error=None, source='fixture'))
    monkeypatch.setattr(dashboard, '_claude_spawn_default_model', lambda: 'claude-sonnet-5')
    model = {'id': 'claude-sonnet-5', 'default': True}
    provider = {'id': 'claude', 'models': [model], 'harnesses': [{'id': 'claude-code', 'available': True}]}
    source = {'providers': [provider], 'dirs': [{'path': str(target)}]}
    responses = []

    with serving(dashboard_http_fixture(dashboard)) as port:
        upstream = relay.Upstream(port)
        desktop = {'standalone': True, 'provider': 'claude', 'model': model['id'],
                   'task': 'Fixture', 'dir': str(outside), 'dry_run': True}
        scoped_preview = upstream.spawn_agent({**desktop, 'dir': str(target)})
        assert scoped_preview['ok'] is True and scoped_preview['argv'][-1] == str(target)

        def preview_after_replacement(body):
            target.rmdir()
            target.symlink_to(outside, target_is_directory=True)
            result = upstream.spawn_agent({**body, 'dry_run': True})
            responses.append(result)
            return result

        app = mobile_spawn.MobileSpawn(lambda: source, preview_after_replacement, None,
                                       directories=upstream.spawn_directories)
        catalog = app.catalog('epoch', configurable=False)
        value = dict(payload(catalog, configurable=False), harness='claude-code', effort=None)
        result = app.launch('epoch', value)
        assert result['state'] == 'failed' and result['failure_reason'] == 'launch_directory', responses
        assert responses[0]['ok'] is False and 'argv' not in responses[0]

        # The regular Dashboard endpoint keeps its existing outside-root behavior.
        status, preview = request(port, 'POST', '/api/spawn', desktop,
                                  headers={'Content-Type': 'application/json'})
        assert status == 200 and preview['argv'][-1] == str(outside)


def test_scoped_dashboard_launch_rechecks_directory_after_registration(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    allowed, outside = root / 'allowed', root / 'outside'
    target = allowed / 'selected'
    target.mkdir(parents=True)
    outside.mkdir()
    monkeypatch.setenv('AGENTSTACK_SPAWN_ROOTS', str(allowed))
    monkeypatch.setattr(dashboard, '_project_key', lambda: '/fixture/project')
    monkeypatch.setattr(dashboard, '_suggest_any_spawn_name', lambda: 'Fixture-Curie')
    monkeypatch.setattr(dashboard, 'HERE', str(root))
    runtime = root / 'runtime'
    monkeypatch.setattr(dashboard, 'RUNTIME_DIR', str(runtime))

    def mail(tool, _payload):
        if tool == 'register_agent':
            return {'ok': True, 'data': {'name': 'Fixture-Curie', 'id': 1}}
        assert tool == 'set_contact_policy'
        target.rmdir()
        target.symlink_to(outside, target_is_directory=True)
        return {'ok': True}

    def unexpected(*_args, **_kwargs):
        pytest.fail('Dashboard prepared a launcher for a folder outside its roots')

    monkeypatch.setattr(dashboard, '_mcp_call', mail)
    monkeypatch.setattr(dashboard, '_spawn_argv', unexpected)
    monkeypatch.setattr(dashboard.subprocess, 'Popen', unexpected)
    spec = dashboard.SpawnLaunchSpec('claude', 'claude-code', 'claude-sonnet-5',
                                     str(Path(__file__).resolve().parents[1] / 'hooks/spawn_child.sh'))
    result = dashboard.spawn_with_launch_spec(
        {'standalone': True, 'task': 'Fixture', 'dir': str(target), 'require_spawn_root': True}, spec)
    assert result['ok'] is False and result['error_code'] == 'launch_directory'
    assert result['registration_retained'] is True
    assert not list((runtime / 'spawn-tokens').iterdir())


@pytest.mark.parametrize('name', ['Release ', ' Leading'])
def test_browse_and_launch_preserve_spaces_in_authorized_directory_names(picker, name):
    port, paths, calls, _, _ = picker
    target = paths['root'] / name
    target.mkdir()
    _, catalog = request(port, 'GET', '/view/spawn')
    status, listing = browse(port, catalog, 0)
    assert status == 200
    item = next(item for item in listing['directories'] if item['label'] == name)
    assert item['path'] == str(target)
    status, opened = browse(port, catalog, item['index'])
    assert status == 200 and opened['breadcrumbs'][-1] == item
    assert request(port, 'POST', '/view/spawn', dict(payload(catalog), directory=item['index']))[1]['state'] == 'launching'
    assert next(call[1]['dir'] for call in calls if isinstance(call, tuple)) == str(target)
    parsed, error = dashboard._spawn_request({'standalone': True, 'dir': str(target), 'task': 'fixture'})
    assert error is None and parsed['work_dir'] == str(target)


def test_browse_search_launch_and_restore_recent_folder(picker):
    port, paths, calls, _, demo = picker
    status, catalog = request(port, 'GET', '/view/spawn')
    assert status == 200 and catalog['folder_picker'] is True and 'last_directory' not in catalog
    status, root = browse(port, catalog, 0)
    assert status == 200
    assert [item['index'] for item in root['roots']] == [0, 1]
    assert root['breadcrumbs'] == [dict(catalog['directories'][0], index=0)]
    [child] = root['directories']
    assert child['path'] == str(paths['child']) and 'native_browser' not in child
    assert browse(port, catalog, 1)[1]['breadcrumbs'][0]['path'] == str(paths['other'])

    status, children = browse(port, catalog, child['index'])
    assert status == 200
    assert [crumb['index'] for crumb in children['breadcrumbs']] == [0, child['index']]
    [build] = children['directories']
    params = urlencode({'catalog': catalog['catalog'], 'directory': 0, 'q': 'build café'})
    assert request(port, 'GET', '/view/spawn/dir-search?' + params) == (200, {
        'directories': [build], 'truncated': False,
    })
    assert build['path'] == str(paths['match']) and 'native_browser' not in build
    assert any(call.startswith('/api/fs/dir-search?q=build+caf%C3%A9&under=') for call in calls)

    value = dict(payload(catalog), directory=build['index'], remember_directory=True)
    assert request(port, 'POST', '/view/spawn', value)[1]['state'] == 'launching'
    assert next(call[1]['dir'] for call in calls if isinstance(call, tuple)) == str(paths['match'])
    _, refreshed = request(port, 'GET', '/view/spawn')
    assert refreshed['directories'] == catalog['directories']
    assert refreshed['last_directory']['path'] == str(paths['match'])
    assert refreshed['last_directory']['index'] == len(refreshed['directories'])
    assert request(port, 'POST', '/view/spawn', dict(payload(refreshed), directory=build['index'], receipt='2'*32))[0] == 400

    demo['on'] = True
    assert request(port, 'GET', '/view/demo')[1]['on'] is True
    _, demo_catalog = request(port, 'GET', '/view/spawn')
    assert demo_catalog['directories'] == refreshed['directories']
    assert demo_catalog['last_directory'] == refreshed['last_directory']
    status, demo_root = browse(port, demo_catalog, 0)
    assert status == 200
    assert demo_root['roots'] == root['roots'] and demo_root['breadcrumbs'] == root['breadcrumbs']
    [demo_child] = demo_root['directories']
    assert demo_child == dict(child, index=demo_child['index'])
    status, demo_children = browse(port, demo_catalog, demo_child['index'])
    assert status == 200
    assert demo_children['breadcrumbs'] == [root['breadcrumbs'][0], demo_child]
    demo_build = dict(build, index=demo_catalog['last_directory']['index'])
    assert demo_children['directories'] == [demo_build]
    params = urlencode({'catalog': demo_catalog['catalog'], 'directory': 0, 'q': 'build café'})
    assert request(port, 'GET', '/view/spawn/dir-search?' + params) == (200, {
        'directories': [demo_build], 'truncated': False,
    })
    demo_launch = dict(payload(demo_catalog), receipt='3'*32, remember_directory=True)
    assert request(port, 'POST', '/view/spawn', demo_launch)[1]['state'] == 'launching'
    assert request(port, 'GET', '/view/spawn')[1]['last_directory']['path'] == str(paths['root'])
    demo['on'] = False
    assert request(port, 'GET', '/view/spawn')[1]['last_directory']['path'] == str(paths['root'])
    paths['match'].rmdir()
    paths['match'].symlink_to(paths['outside'], target_is_directory=True)
    assert browse(port, catalog, build['index']) == (404, {'error': 'folder_unavailable'})
    blocked = request(port, 'POST', '/view/spawn', dict(value, receipt='4'*32))
    assert blocked[1]['state'] == 'failed' and blocked[1]['failure_reason'] == 'launch_directory'
    assert [call[1]['dir'] for call in calls if isinstance(call, tuple)] == [str(paths['match']), str(paths['root'])]


def test_folder_reads_require_owner_active_catalog_and_strict_queries(picker):
    port, paths, calls, entitlement, _ = picker
    _, catalog = request(port, 'GET', '/view/spawn')
    token = catalog['catalog']
    base = '/view/spawn/dirs?catalog=' + token
    search = '/view/spawn/dir-search?catalog=' + token + '&directory=0&q='
    for route in [base + '&path=..', base + '&directory=../root', base + '&directory=0&directory=1',
                  base + '&directory=00', base + '&directory=1000000000', base + '&directory=',
                  base + '&' + urlencode({'path': str(paths['outside'])}), search + '%2e%2e%2f', search + '%00',
                  search + '%', search + '%FF', search + 'a&q=b', search + 'q'*256, search + '+',
                  '/view/spawn/dir-search?catalog=' + token + '&q=build', base + '&stray']:
        assert request(port, 'GET', route) == (400, {'error': 'invalid_folder_query'}), route
    assert request(port, 'GET', base + '&directory=42') == (400, {'error': 'invalid_directory'})
    assert request(port, 'GET', '/view/spawn/dirs?catalog=invalid') == (400, {'error': 'invalid_folder_query'})
    assert request(port, 'GET', '/view/spawn/dirs?catalog=' + '0'*32) == (409, {'error': 'catalog_expired'})
    assert request(port, 'GET', base, headers=dict(HEADERS, **{'Tailscale-User-Login': 'other@example.test'}))[0] == 403
    assert request(port, 'GET', base, headers=dict(HEADERS, **{'Sec-Fetch-Site': 'cross-site'}))[0] == 403
    assert request(port, 'GET', '/view/%73pawn/dirs?catalog=' + token)[0] == 403
    value = payload(catalog)
    for unverified in [True, -1, 2, str(paths['outside']), str(paths['child'])]:
        assert request(port, 'POST', '/view/spawn', dict(value, directory=unverified))[0] == 400
    with_head = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
    try:
        with_head.request('HEAD', base, headers=HEADERS)
        response = with_head.getresponse()
        assert response.status == 200 and response.read() == b''
    finally:
        with_head.close()
    entitlement.epoch = 'c'*32
    assert request(port, 'GET', base) == (409, {'error': 'catalog_expired'})
    entitlement.enabled = False
    assert request(port, 'GET', base) == (404, {'error': 'launch_disabled'})
    assert not any(isinstance(call, tuple) for call in calls)
    entitlement.enabled = True
    _, available = request(port, 'GET', '/view/spawn')
    assert 'last_directory' not in available
    assert browse(port, catalog, 0) == (409, {'error': 'catalog_expired'})
    search = '/view/spawn/dir-search?catalog=' + available['catalog'] + '&directory=0&q='
    assert request(port, 'GET', search + 'upstream-error') == (503, {'error': 'folders_unavailable'})


def test_registry_caps_and_rejects_invalid_upstream_rows_and_expired_requests(monkeypatch):
    monkeypatch.setattr(mobile_spawn, 'DISCOVERED_DIRECTORY_LIMIT', 2)
    now = 0

    def folders(path, mode):
        if mode == 'scope':
            return {'path': path, 'roots': ['/workspace']}
        return {'path': '/workspace', 'roots': ['/workspace'], 'dirs': [
            {'name': 'escape', 'path': '/workspace-other'}, {'name': 'traversal', 'path': '/workspace/../unsafe'},
            *({'name': str(index), 'path': f'/workspace/{index}'} for index in range(3)),
        ]}

    app = mobile_spawn.MobileSpawn(lambda: CATALOG, None, None, directories=folders, clock=lambda: now)
    token = app.catalog('epoch', configurable=True)['catalog']
    first = app.folders('epoch', token, 0)
    assert first['truncated']
    assert [item['path'] for item in first['directories']] == ['/workspace/0', '/workspace/1']
    assert app.folders('epoch', token, 0) == first
    now = mobile_spawn.CATALOG_TTL
    with pytest.raises(mobile_spawn.SpawnError, match='catalog_expired'):
        app.folders('epoch', token, 0)


@pytest.mark.parametrize('operation', ['browse', 'search', 'launch', 'launch_final_scope', 'remember'])
def test_epoch_rechecked_after_directory_validation(picker, monkeypatch, operation):
    port, _, calls, entitlement, _ = picker
    _, catalog = request(port, 'GET', '/view/spawn')
    value = dict(payload(catalog), remember_directory=True)
    assert request(port, 'POST', '/view/spawn', value)[1]['state'] == 'launching'
    _, catalog = request(port, 'GET', '/view/spawn')
    assert 'last_directory' in catalog
    start = len([call for call in calls if isinstance(call, tuple)])
    original_dirs = dashboard._spawn_directory_suggestions_query
    original_search = dashboard._spawn_directory_search_query
    scopes = 0

    def change_epoch_after_scope(query, **options):
        nonlocal scopes
        result = original_dirs(query, **options)
        mode = parse_qs(query)['mode'][0]
        scopes += mode == 'scope'
        count = len([call for call in calls if isinstance(call, tuple)])
        if ((operation == 'browse' and mode == 'browse')
                or (operation == 'launch' and mode == 'scope')
                or (operation == 'launch_final_scope' and scopes == 2)
                or (operation == 'remember' and mode == 'scope' and count > start)):
            entitlement.epoch = 'd'*32
        return result

    def change_epoch_after_search(query):
        result = original_search(query)
        entitlement.epoch = 'd'*32
        return result

    monkeypatch.setattr(dashboard, '_spawn_directory_suggestions_query', change_epoch_after_scope)
    if operation == 'browse':
        result = browse(port, catalog, 0)
    elif operation == 'search':
        monkeypatch.setattr(dashboard, '_spawn_directory_search_query', change_epoch_after_search)
        query = urlencode(dict(catalog=catalog['catalog'], directory=0, q='build'))
        result = request(port, 'GET', '/view/spawn/dir-search?' + query)
    else:
        result = request(port, 'POST', '/view/spawn', dict(payload(catalog), receipt='e'*32, remember_directory=True))
    if operation == 'remember':
        assert result[1]['state'] == 'launching'
    else:
        assert result == (409, {'error': 'catalog_expired'})
    assert len([call for call in calls if isinstance(call, tuple)]) == start + (operation == 'remember')
    assert 'last_directory' not in request(port, 'GET', '/view/spawn')[1]
    assert browse(port, catalog, 0) == (409, {'error': 'catalog_expired'})


@pytest.mark.parametrize('disabled_request', ['browse', 'launch'])
def test_observed_revocation_does_not_restore_earlier_catalog_or_receipt(picker, disabled_request):
    port, _, calls, entitlement, _ = picker
    _, old = request(port, 'GET', '/view/spawn')
    value = dict(payload(old), remember_directory=True)
    assert request(port, 'POST', '/view/spawn', value)[1]['state'] == 'launching'
    assert 'last_directory' in request(port, 'GET', '/view/spawn')[1]

    if disabled_request == 'browse':
        entitlement.enabled = False
        assert browse(port, old, 0) == (404, {'error': 'launch_disabled'})
        entitlement.enabled = True
    else:
        entitlement.send_from_phone = False
        assert request(port, 'POST', '/view/spawn', value) == (405, {'ok': False, 'error': 'method_not_allowed'})
        entitlement.send_from_phone = True
    _, active = request(port, 'GET', '/view/spawn')
    assert 'last_directory' not in active
    assert browse(port, old, 0) == (409, {'error': 'catalog_expired'})
    assert request(port, 'POST', '/view/spawn', value) == (409, {'error': 'launch_unavailable'})
    assert request(port, 'GET', '/view/spawn/status?receipt=' + value['receipt']) == (404, {'error': 'launch_unavailable'})
    assert len([call for call in calls if isinstance(call, tuple)]) == 1


@pytest.mark.parametrize('scope_change', ['removed', 'replaced'])
def test_preset_launch_revalidates_canonical_roots(picker, monkeypatch, scope_change):
    port, paths, calls, _, demo = picker
    _, catalog = request(port, 'GET', '/view/spawn')
    assert request(port, 'POST', '/view/spawn', dict(payload(catalog), remember_directory=True))[1]['state'] == 'launching'
    if scope_change == 'removed':
        monkeypatch.setenv('AGENTSTACK_SPAWN_ROOTS', str(paths['other']))
    else:
        paths['root'].rename(paths['root'].with_name('renamed-projects'))
        paths['root'].symlink_to(paths['outside'], target_is_directory=True)
    demo['on'] = True
    _, refreshed = request(port, 'GET', '/view/spawn')
    if scope_change == 'removed':
        assert refreshed['directories'] == [catalog['directories'][1]]
    assert 'last_directory' not in refreshed
    _, result = request(port, 'POST', '/view/spawn', dict(payload(catalog), receipt='3'*32))
    assert result['state'] == 'failed' and result['failure_reason'] == 'launch_directory'
    assert [call[1]['dir'] for call in calls if isinstance(call, tuple)] == [str(paths['root'])]


def test_browse_search_and_last_used_keep_preset_index_and_permission(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    target = root / 'browser-workspace'
    alias = root / 'browser-alias'
    target.mkdir()
    alias.symlink_to(target, target_is_directory=True)
    monkeypatch.setenv('AGENTSTACK_SPAWN_ROOTS', str(root))
    monkeypatch.setattr(dashboard, '_spawn_search_cache', None)
    source = {**local_catalog(), 'dirs': [{'path': str(root)}, {'path': str(alias)}],
              'native_browser_dirs': [str(alias)]}
    launched = []

    def launch(body):
        launched.append(body)
        return {'ok': True, 'child_name': 'FixtureAgent'}

    app = mobile_spawn.MobileSpawn(
        lambda: source, launch, None,
        directories=lambda path, mode: dashboard.spawn_directory_suggestions(path, mode=mode),
        search=lambda query, under: dashboard.spawn_directory_search(query, under=under))
    epoch = 'a'*32
    catalog = app.catalog(epoch, configurable=True)
    assert catalog['directories'][1] == {'path': str(target), 'label': str(target), 'native_browser': True}
    browse_result = app.folders(epoch, catalog['catalog'], 0)['directories']
    search_result = app.folders(epoch, catalog['catalog'], 0, query='browser-workspace')['directories']
    for results in [browse_result, search_result]:
        matching = [item for item in results if item['path'] == str(target)]
        assert matching and all(item['index'] == 1 and item['native_browser'] for item in matching)
    value = dict(payload(catalog), directory=1, harness='hermes', effort=None, remember_directory=True)
    assert app.launch(epoch, value)['state'] == 'ready'
    assert launched[0]['dir'] == str(target)
    assert 'chrome-devtools' in launched[0]['tools']['mcp']
    last = app.catalog(epoch, configurable=True)['last_directory']
    assert last['path'] == str(target) and last['index'] == 1 and last['native_browser'] is True
