"""Mobile browsing against the Dashboard's directory rules and ephemeral relay."""
import http.client
import json
from urllib.parse import parse_qs, urlencode

import pytest

from dashboard import mobile_relay as relay, mobile_spawn, server as dashboard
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
    _, private = request(port, 'GET', '/view/spawn')
    assert 'last_directory' not in private
    assert private['directories'] == [
        {'label': 'Folder 1', 'native_browser': True}, {'label': 'Folder 2'},
    ]
    for body in [private, browse(port, catalog, 0)[1], browse(port, private, 0)[1],
                 request(port, 'GET', '/view/spawn/dir-search?' + params)[1]]:
        serialized = json.dumps(body)
        assert not any(str(path) in serialized for path in paths.values())
        assert 'path' not in serialized
        assert 'Build café' not in serialized
    demo_browse = browse(port, private, 0)[1]
    assert demo_browse['roots'][0] == {'label': 'Folder 1', 'index': 0, 'native_browser': True}
    assert demo_browse['directories'][0]['label'] == 'Folder 3'
    assert request(port, 'POST', '/view/spawn', dict(payload(refreshed), receipt='3'*32, remember_directory=True))[0] == 200
    demo['on'] = False
    assert request(port, 'GET', '/view/spawn')[1]['last_directory']['path'] == str(paths['match'])
    paths['match'].rmdir()
    paths['match'].symlink_to(paths['outside'], target_is_directory=True)
    assert 'last_directory' not in request(port, 'GET', '/view/spawn')[1]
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


@pytest.mark.parametrize('operation', ['browse', 'search', 'launch', 'remember'])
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

    def change_epoch_after_scope(query, **options):
        result = original_dirs(query, **options)
        mode = parse_qs(query)['mode'][0]
        count = len([call for call in calls if isinstance(call, tuple)])
        if ((operation == 'browse' and mode == 'browse')
                or (operation == 'launch' and mode == 'scope')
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


@pytest.mark.parametrize('operation', ['catalog', 'browse', 'search', 'remember'])
@pytest.mark.parametrize('next_demo', ['on', 'unavailable', 'invalid'])
def test_demo_state_rechecked_after_epoch_validation(operation, next_demo):
    epoch = 'a'*32
    demo = 'off'
    change_during_validation = False
    workspace = '/workspace'
    child = {'path': workspace + '/reports', 'name': 'reports'}

    def capability():
        nonlocal demo
        if change_during_validation:
            demo = next_demo
        return {'epoch': epoch}

    def demo_status():
        if demo == 'unavailable':
            raise OSError('Demo state unavailable')
        return {'supported': True, 'on': None if demo == 'invalid' else demo == 'on'}

    def directories(path, mode):
        return {'path': path or workspace, 'roots': [workspace],
                'dirs': [child] if mode == 'browse' else []}

    app = mobile_spawn.MobileSpawn(
        lambda: CATALOG, lambda _: {'ok': True, 'child_name': 'FixtureAgent'}, None,
        directories=directories, search=lambda *_: {'dirs': [child]}, capability=capability, demo_status=demo_status)
    catalog = app.catalog(epoch, configurable=True)
    assert app.launch(epoch, dict(payload(catalog), remember_directory=True))['state'] == 'ready'
    assert app.catalog(epoch, configurable=True)['last_directory']['path'] == workspace

    change_during_validation = True
    if operation == 'remember':
        app._remember(epoch, catalog['catalog'], child, app._clock())
        change_during_validation = False
        demo = 'off'
        assert app.catalog(epoch, configurable=True)['last_directory']['path'] == workspace
        return

    if operation == 'catalog':
        body = app.catalog(epoch, configurable=True)
        assert 'last_directory' not in body
        assert body['directories'] == [{'label': 'Folder 1'}]
    else:
        body = app.folders(epoch, catalog['catalog'], 0, query='reports' if operation == 'search' else None)
        assert body['directories'] == [{'index': 1, 'label': 'Folder 2'}]
        if operation == 'browse':
            assert body['breadcrumbs'] == body['roots'] == [{'index': 0, 'label': 'Folder 1'}]
    assert workspace not in json.dumps(body)


@pytest.mark.parametrize('scope_change', ['removed', 'replaced'])
def test_preset_launch_revalidates_canonical_roots(picker, monkeypatch, scope_change):
    port, paths, calls, _, _ = picker
    _, catalog = request(port, 'GET', '/view/spawn')
    if scope_change == 'removed':
        monkeypatch.setenv('AGENTSTACK_SPAWN_ROOTS', str(paths['other']))
    else:
        paths['root'].rename(paths['root'].with_name('renamed-projects'))
        paths['root'].symlink_to(paths['outside'], target_is_directory=True)
    _, result = request(port, 'POST', '/view/spawn', payload(catalog))
    assert result['state'] == 'failed' and result['failure_reason'] == 'launch_directory'
    assert not any(isinstance(call, tuple) for call in calls)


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
