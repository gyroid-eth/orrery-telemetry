#!/usr/bin/env python3
"""ORRERY_MODEL_COMMAND for one Ollama server. See docs/configuration.en.md."""
import hashlib
import json
import os
import sys
import time
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

URL = os.environ.get('OLLAMA_CONTROL_URL', 'http://127.0.0.1:11434').rstrip('/')
PROVIDER = os.environ.get('OLLAMA_CONTROL_PROVIDER', 'ollama')
LABEL = os.environ.get('OLLAMA_CONTROL_LABEL', 'Ollama')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('redirected')


# Commands go to the configured server itself, never through a proxy or a redirect.
direct = build_opener(ProxyHandler({}), NoRedirect())


def call(path, body=None, timeout=1.5):
    data = None if body is None else json.dumps(body).encode()
    request = Request(URL + path, data, {'Content-Type': 'application/json'})
    with direct.open(request, timeout=timeout) as response:
        return json.load(response)


def names(path):
    return sorted(model['name'] for model in call(path)['models'])


def status():
    installed = names('/api/tags')
    loaded = names('/api/ps')
    revision = hashlib.sha256(json.dumps([installed, loaded]).encode()).hexdigest()[:16]
    rows = []
    for name in installed:
        row = dict(id=name, base_url=URL)
        if name in loaded:
            row.update(phase='ready', unload=dict(drops=[name], inflight_unknown=True))
        else:
            # Ollama may keep other models resident. It cannot predict evictions.
            impact = dict(drops_unknown=True) if loaded else dict(drops=[])
            row.update(phase='idle', load=dict(inflight_unknown=True, **impact))
        rows.append(row)
    return dict(provider=PROVIDER, url_index=0, label=LABEL, models=rows, busy=False, revision=revision)


def act(request, current):
    model = request.get('model')
    row = next((m for m in current['models'] if m['id'] == model), None)
    if row is None:
        return dict(ok=False, reason='model_not_found')
    op = request.get('operation')
    if (op not in ('load', 'unload') or op not in row
            or request.get('provider') != PROVIDER or request.get('url_index') != 0
            or request.get('revision') != current['revision'] or request.get('drops') != row[op].get('drops')):
        return dict(ok=False, reason='changed')

    try:
        if op == 'load':
            call('/api/generate', dict(model=model), timeout=300)
        else:
            call('/api/generate', dict(model=model, keep_alive=0), timeout=60)
    except HTTPError as error:
        if error.code == 404:
            return dict(ok=False, reason='model_not_found')
        if op == 'load':
            # Ollama answers with an error, for example when the model does not fit in memory.
            return dict(ok=False, reason='load_failed')
        raise

    if op == 'load':
        if model not in names('/api/ps'):
            return dict(ok=False, reason='load_failed')
    else:
        # Unloading can finish after /api/generate returns.
        deadline = time.monotonic() + 50
        while model in names('/api/ps'):
            if time.monotonic() >= deadline:
                return dict(ok=False, reason='busy')
            time.sleep(0.3)
    return dict(ok=True)


def main(request):
    reading = request.get('operation') == 'status'
    try:
        current = status()
        return [current] if reading else act(request, current)
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        if reading:
            return [dict(provider=PROVIDER, url_index=0, label=LABEL, unavailable=True)]
        return dict(ok=False, reason='server_unavailable')


if __name__ == '__main__':
    print(json.dumps(main(json.load(sys.stdin))))
