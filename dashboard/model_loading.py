"""Which Local model a server is loading, from llama-swap's `/running`.

Only names and states leave this module; `/running` also carries launch commands.
Connections that need a key are not read: a five-second poll would have to keep it.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

READ_SECONDS = 4.5       # one read per server, however many screens ask
OBSERVED_SECONDS = 15    # a start or an end is known only this close to a read
UNSUPPORTED_SECONDS = 60
PROBE_TIMEOUT = 1.5
LOAD_TIMEOUT = 300
UNLOAD_TIMEOUT = 60
LOAD_POLL_SECONDS = 1.0
MAX_BODY = 1024 * 1024
ROUTER_STATES = frozenset({'unloaded', 'loading', 'loaded', 'sleeping', 'downloading', 'incomplete'})

_state_lock = threading.Lock()
_unsupported = {}
_known = set()
_kinds = {}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('model_control_failed')


def _get_json(endpoint, native):
    try:
        return native.model_payload(endpoint, timeout=PROBE_TIMEOUT)
    except ValueError:
        return None


def _post(endpoint, payload=None, timeout=UNLOAD_TIMEOUT):
    data = json.dumps(payload).encode('utf-8') if payload is not None else None
    headers = {'Accept': 'application/json', **({'Content-Type': 'application/json'} if data is not None else {})}
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(
                Request(endpoint, data=data, headers=headers, method='POST'), timeout=timeout) as resp:
            body = resp.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise ValueError('model_control_failed')
            return resp.status, body
    except URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise error.reason from None
        raise


def _revision(models):
    return hashlib.sha256(json.dumps(sorted((m['id'], m['phase']) for m in models)).encode()).hexdigest()[:16]


def _parse_swap(rbody, lbody, native):
    rows = rbody.get('running') if isinstance(rbody, dict) else None
    data = lbody.get('data') if isinstance(lbody, dict) else None
    if (not isinstance(rows, list) or not isinstance(data, list)
            or not all(isinstance(r, dict) and isinstance(r.get('model'), str) and isinstance(r.get('state'), str) for r in rows)
            or not any(isinstance(r, dict) and r.get('owned_by') == 'llama-swap' for r in data)):
        return None
    states = {native.model_id(r['model']):
              'ready' if r['state'] == 'ready' else 'loading' if r['state'] == 'starting' else 'unknown'
              for r in rows}
    ids = list(dict.fromkeys([*(native.model_id(r['id']) for r in data if isinstance(r, dict) and isinstance(r.get('id'), str)), *states]))
    return 'llama-swap', [dict(id=mid, phase=states.get(mid, 'idle'),
        **({'unload': dict(drops=[mid], inflight_unknown=True, restore=False)} if states.get(mid) == 'ready' else {})) for mid in ids]


def _parse_router(payload, native):
    data = payload.get('data') if isinstance(payload, dict) else None
    if (not isinstance(data, list) or not data
            or any(isinstance(r, dict) and r.get('owned_by') == 'llama-swap' for r in data)
            or not any(isinstance(r, dict) and isinstance(r.get('id'), str)
                       and isinstance(r.get('status'), dict) and r['status'].get('value') in ROUTER_STATES for r in data)):
        return None
    phase_map = {'loaded': 'ready', 'loading': 'loading', 'unloaded': 'idle'}
    models = []
    for row in data:
        if not isinstance(row, dict) or not isinstance(row.get('id'), str):
            continue
        try:
            mid = native.model_id(row['id'])
        except ValueError:
            continue
        phase = phase_map.get(row.get('status', {}).get('value') if isinstance(row.get('status'), dict) else None, 'unknown')
        spec = ({'unload': dict(drops=[mid], inflight_unknown=True, restore=True)} if phase == 'ready'
                else {'load': dict(drops_unknown=True, inflight_unknown=True, restore=True)} if phase == 'idle' else {})
        models.append(dict(id=mid, phase=phase, **spec))
    return ('llama-cpp-router', models) if models else None


def _ollama_names(payload, native):
    rows = payload.get('models') if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get('name'), str) for r in rows):
        return None
    names = []
    for row in rows:
        try:
            names.append(native.model_id(row['name']))
        except ValueError:
            continue
    return sorted(set(names))


def _parse_ollama(tags, ps, native):
    installed = _ollama_names(tags, native)
    loaded = _ollama_names(ps, native)
    if installed is None or loaded is None:
        return None
    loaded_set = set(loaded)
    models = []
    for mid in installed:
        if mid in loaded_set:
            models.append(dict(id=mid, phase='ready', unload=dict(drops=[mid], inflight_unknown=True)))
        else:
            impact = dict(drops_unknown=True) if loaded_set else dict(drops=[])
            models.append(dict(id=mid, phase='idle', load=dict(inflight_unknown=True, **impact)))
    return 'ollama', models, hashlib.sha256(json.dumps([installed, loaded]).encode()).hexdigest()[:16]


def _probe_one(provider, index, url, label, native, *, honor_unsupported=True):
    key = native.url_key(url)
    with _state_lock:
        if honor_unsupported and time.monotonic() < _unsupported.get(key, 0.0):
            return None, None
        seen_known = key in _known
        hint = _kinds.get(key)
    base = native.api_base(url).removesuffix('/v1')
    revision = None
    try:
        with ThreadPoolExecutor(max_workers=5) as pool:
            if hint == 'llama-swap':
                f_run, f_v1 = pool.submit(_get_json, base + '/running', native), pool.submit(_get_json, base + '/v1/models', native)
                parsed = _parse_swap(f_run.result(), f_v1.result(), native)
            elif hint == 'llama-cpp-router':
                parsed = _parse_router(pool.submit(_get_json, base + '/models', native).result(), native)
            elif hint == 'ollama':
                f_tags, f_ps = pool.submit(_get_json, base + '/api/tags', native), pool.submit(_get_json, base + '/api/ps', native)
                parsed = _parse_ollama(f_tags.result(), f_ps.result(), native)
            else:
                parsed = None
            if parsed is None:
                f_run = pool.submit(_get_json, base + '/running', native)
                f_v1 = pool.submit(_get_json, base + '/v1/models', native)
                f_mod = pool.submit(_get_json, base + '/models', native)
                f_tags = pool.submit(_get_json, base + '/api/tags', native)
                f_ps = pool.submit(_get_json, base + '/api/ps', native)
                rbody, lbody, mbody, tbody, pbody = f_run.result(), f_v1.result(), f_mod.result(), f_tags.result(), f_ps.result()
                parsed = _parse_swap(rbody, lbody, native) or _parse_router(mbody, native) or _parse_ollama(tbody, pbody, native)
    except (ValueError, KeyError, TypeError, AttributeError):
        parsed = None
    if parsed is None:
        if seen_known:
            return None, dict(provider=provider, url_index=index, label=label, unavailable=True, models=[])
        with _state_lock:
            _unsupported[key] = time.monotonic() + UNSUPPORTED_SECONDS
        return None, None
    if len(parsed) == 3:
        kind, models, revision = parsed
    else:
        kind, models = parsed
    with _state_lock:
        _known.add(key)
        _kinds[key] = kind
        _unsupported.pop(key, None)
    return kind, dict(provider=provider, url_index=index, label=label, kind=kind,
                      revision=revision or _revision(models),
                      busy=any(m['phase'] == 'loading' for m in models),
                      models=models, gpus=[])


def _wait_router_load(base, model, native, timeout=LOAD_TIMEOUT):
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('model_load_timeout')
        time.sleep(min(LOAD_POLL_SECONDS, remaining))
        payload = _get_json(base + '/models', native)
        if payload is None:
            continue
        data = payload.get('data') if isinstance(payload, dict) else None
        row = next((r for r in (data or ()) if isinstance(r, dict) and r.get('id') == model), None)
        if row is None:
            return {'ok': False, 'reason': 'changed'}
        val = row.get('status', {}).get('value') if isinstance(row.get('status'), dict) else None
        if val == 'loaded':
            return {'ok': True}
        if val != 'loading':
            return {'ok': False, 'reason': 'load_failed'}


def builtin_controller(servers, native, labels=None):
    """In-process backend speaking the same JSON protocol as ORRERY_MODEL_COMMAND."""
    labels = labels or {}

    def invoke(request):
        op = request.get('operation')
        if op == 'status':
            items = list(servers.items())
            if not items:
                return []
            with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
                entries = [pool.submit(_probe_one, p, i, u, labels.get(p) or p, native)
                           for (p, i), u in items]
                return [entry for _, entry in (f.result() for f in entries) if entry is not None]
        target = (request.get('provider'), request.get('url_index'))
        url, model = servers.get(target), request.get('model')
        if url is None or not isinstance(model, str):
            return {'ok': False, 'reason': 'changed'}
        kind, entry = _probe_one(target[0], target[1], url, labels.get(target[0]) or target[0],
                                 native, honor_unsupported=False)
        if entry is None or entry.get('unavailable') or entry.get('revision') != request.get('revision'):
            return {'ok': False, 'reason': 'changed'}
        if entry.get('busy'):
            return {'ok': False, 'reason': 'busy'}
        base = native.api_base(url).removesuffix('/v1')
        if kind == 'llama-swap' and op == 'unload':
            safe = native.model_id(model)
            if any(ch in safe for ch in ('%', '?', '#', '\\')) or '..' in safe.split('/'):
                return {'ok': False}
            status, _ = _post(f"{base}/api/models/unload/{quote(safe, safe='/')}", timeout=UNLOAD_TIMEOUT)
            return {'ok': status == 200}
        if kind == 'llama-cpp-router' and op in ('load', 'unload'):
            native.model_id(model)
            path = '/models/load' if op == 'load' else '/models/unload?wait=1'
            status, body = _post(base + path, {'model': model},
                                 timeout=LOAD_TIMEOUT if op == 'load' else UNLOAD_TIMEOUT)
            parsed = json.loads(body) if status == 200 else None
            if not (isinstance(parsed, dict) and parsed.get('success') is True):
                return {'ok': False}
            return _wait_router_load(base, model, native) if op == 'load' else {'ok': True}
        if kind == 'ollama' and op in ('load', 'unload'):
            row = next((m for m in entry['models'] if m['id'] == model), None)
            if row is None:
                return {'ok': False, 'reason': 'model_not_found'}
            if op not in row or request.get('drops') != row[op].get('drops'):
                return {'ok': False, 'reason': 'changed'}
            try:
                body = {'model': model} if op == 'load' else {'model': model, 'keep_alive': 0}
                status, _ = _post(base + '/api/generate', body,
                                  timeout=LOAD_TIMEOUT if op == 'load' else UNLOAD_TIMEOUT)
            except HTTPError as error:
                if error.code == 404:
                    return {'ok': False, 'reason': 'model_not_found'}
                return {'ok': False, 'reason': 'load_failed' if op == 'load' else 'server_unavailable'}
            except (URLError, OSError, ValueError):
                return {'ok': False, 'reason': 'server_unavailable'}
            if status != 200:
                return {'ok': False, 'reason': 'load_failed' if op == 'load' else 'server_unavailable'}
            if op == 'load':
                loaded = _ollama_names(_get_json(base + '/api/ps', native), native)
                if loaded is None:
                    return {'ok': False, 'reason': 'server_unavailable'}
                return {'ok': True} if model in loaded else {'ok': False, 'reason': 'load_failed'}
            deadline = time.monotonic() + min(UNLOAD_TIMEOUT, 50)
            while True:
                loaded = _ollama_names(_get_json(base + '/api/ps', native), native)
                if loaded is not None and model not in loaded:
                    return {'ok': True}
                if time.monotonic() >= deadline:
                    return {'ok': False, 'reason': 'busy'}
                time.sleep(0.3)
        return {'ok': False}

    return invoke


def keyless_servers(document, native):
    """{(backend, url_index): url} of the keyless dynamic connections in a manifest."""
    backends = document.get('backends')
    result = {}
    for backend, spec in backends.items() if isinstance(backends, dict) else ():
        if native.dynamic(spec) and spec.get('credential_ref') == {'store': 'none'}:
            try:
                result.update({(backend, index): url for index, url in enumerate(native.urls(spec))})
            except ValueError:
                continue
    return result


def shown_name(row, url):
    """The server's name for a model; its id, already on screen, when that looks like an address."""
    name = row.get('name')
    plain = (isinstance(name, str) and 0 < len(name) <= 256 and name.isprintable()
             and not re.search(r'[/@\\]|:\d|\d+\.\d+\.\d+\.\d+', name) and urlsplit(url).hostname not in name.lower())
    return name if plain else row['model']


class Loads:
    """Shared reads, and the last three load times of each server and model."""

    def __init__(self, native, read_seconds, write_seconds, clock=time.time):
        self.native, self.clock = native, clock
        self.read_seconds, self.write_seconds = read_seconds, write_seconds
        self.lock, self.servers = threading.Lock(), {}

    def _running(self, url):
        base = self.native.api_base(url).removesuffix('/v1')
        rows = self.native.model_payload(base + '/running')['running']
        return {self.native.model_id(row['model']): {
            'state': row['state'], 'name': shown_name(row, url)} for row in rows}

    def _server(self, key):
        with self.lock:
            return self.servers.setdefault(key, {
                'lock': threading.Lock(), 'at': 0, 'rows': None, 'heard': False, 'starts': {}})

    def _read(self, url, turn=None):
        """Refresh one server; `turn` is (model, observed turn start or None)."""
        key = self.native.url_key(url)
        server = self._server(key)
        with server['lock']:
            now, before = self.clock(), server['rows']
            fresh = READ_SECONDS if server['heard'] else UNSUPPORTED_SECONDS
            if not server['at'] or now - server['at'] >= fresh:
                gap, server['at'] = now - server['at'], now
                try:
                    server['rows'] = self._running(url)
                    server['heard'] = True
                except (ValueError, KeyError, TypeError, AttributeError):
                    server['rows'] = None
                self._advance(key, server, before if gap <= OBSERVED_SECONDS else None, now)
            start = turn and server['starts'].get(turn[0])
            if start and start['at'] is None and turn[1] and 0 <= start['first'] - turn[1] <= OBSERVED_SECONDS:
                start['at'] = turn[1]
            return server['rows'], server

    def _advance(self, key, server, before, now):
        rows, starts = server['rows'], server['starts']
        if rows is None:
            starts.clear()
            return
        for model, row in rows.items():
            if row['state'] == 'starting' and model not in starts:
                starts[model] = {'first': now, 'at': now if before is not None and model not in before else None}
        for model in list(starts):
            if model in rows and rows[model]['state'] == 'starting':
                continue
            start = starts.pop(model)
            if start['at'] and before is not None and rows.get(model, {}).get('state') == 'ready':
                saved = self.read_seconds()
                name = key + ' ' + model
                saved[name] = [round(now - start['at'], 1), *saved.pop(name, [])][:3]
                self.write_seconds(dict(list(saved.items())[-200:]))

    def _estimate(self, key, model):
        """The newest of two, the middle of three. One load alone says too little."""
        last = self.read_seconds().get(key + ' ' + model, [])
        return None if len(last) < 2 else last[0] if len(last) == 2 else sorted(last)[1]

    def _loading(self, url, server, model):
        start = server['starts'].get(model) or {'at': None}
        at = start['at']
        return {'phase': 'loading',
                'elapsed': round(self.clock() - at, 1) if at else None,
                'estimate': self._estimate(self.native.url_key(url), model) if at else None}

    def agent(self, url, model, turn_start):
        """What one working agent is waiting for, or None for plain Working."""
        rows, server = self._read(url, (model, turn_start))
        if rows is None:
            return {'supported': server['heard'], 'load': None}
        elapsed = round(self.clock() - turn_start, 1) if turn_start else None
        own, load = rows.get(model), None
        if own and own['state'] == 'starting':
            load = {'model': own['name'], **self._loading(url, server, model)}
        elif own and own['state'] == 'ready':
            load = {'phase': 'ready', 'elapsed': elapsed}
        return {'supported': True, 'load': load}

    def listing(self, servers):
        """Every model being loaded now, for the New agent list."""
        found = []
        for (backend, index), url in servers.items():
            rows, server = self._read(url)
            found += [{'provider': backend, 'url_index': index, 'id': model, **self._loading(url, server, model)}
                      for model, row in (rows or {}).items() if row['state'] == 'starting']
        return found
