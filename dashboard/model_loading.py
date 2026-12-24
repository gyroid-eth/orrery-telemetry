"""Which Local model a server is loading, from llama-swap's `/running`.

Only names and states leave this module; `/running` also carries launch commands.
Connections that need a key are not read: a five-second poll would have to keep it.
"""
import re
import threading
import time
from urllib.parse import urlsplit

READ_SECONDS = 4.5       # one read per server, however many screens ask
OBSERVED_SECONDS = 15    # a start or an end is known only this close to a read
UNSUPPORTED_SECONDS = 60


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
