"""Configured Local URLs and OpenAI model inventories.

Static functions never acquire credentials or communicate. Only fetch_models
and require_model perform HTTP; read_key uses existing protected selectors.
No provider imports, discovery metadata, or server control operations.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import runpy
import shlex
import subprocess
import time
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

DEFAULT_CONTEXT = 64000
UNLOADED_CONTEXT = 32768
DEFAULT_OUTPUT = 65536
MAX_RESPONSE_BYTES = 1024 * 1024
HTTP_TIMEOUT = 3  # The picker asks every server and shows the rest without a slow one.
CHOSEN_HTTP_TIMEOUT = 8  # A launch or switch needs this server, so outlast a short stall.
MAX_PARALLEL = 2
MAX_INPUT_MODALITIES = 32
_declared_efforts = runpy.run_path(str(Path(__file__).with_name('native_connections.py')))['declared_efforts']


def dynamic(spec):
    return isinstance(spec, dict) and spec.get('model_source') == 'server'


def model_id(value):
    if (not isinstance(value, str) or not 0 < len(value) <= 256
            or value != value.strip() or value.startswith('-')
            or any(ord(c) <= 32 or ord(c) == 127 for c in value)):
        raise ValueError('invalid_model_catalog')
    return value


def configured_url(value):
    try:
        if not isinstance(value, str) or any(ord(c) <= 32 or ord(c) == 127 for c in value):
            raise ValueError()
        parts = urlsplit(value)
        if (parts.scheme not in ('http', 'https') or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or parts.port == 0):
            raise ValueError()
        return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip('/'), '', ''))
    except (ValueError, TypeError):
        raise ValueError('invalid_server_url') from None


def api_base(value):
    value = configured_url(value)
    return value if urlsplit(value).path.endswith('/v1') else value + '/v1'


def url_key(value):
    return hashlib.sha256(configured_url(value).encode('utf-8')).hexdigest()


def urls(spec):
    values = spec.get('urls')
    if not isinstance(values, list) or not values:
        raise ValueError('invalid_server_urls')
    result = [configured_url(value) for value in values]
    if len(set(result)) != len(result):
        raise ValueError('invalid_server_urls')
    if 'context_override' in spec and (type(spec['context_override']) is not int
            or not 1 <= spec['context_override'] <= 10000000):
        raise ValueError('invalid_context_override')
    return result


def selection(spec, document):
    values = urls(spec)
    index = document.get('url_index')
    if type(index) is not int or not 0 <= index < len(values):
        raise ValueError('url_selection_required')
    model_id(document.get('model'))
    selected = values[index]
    if 'server_url' in document and document['server_url'] != selected:
        raise ValueError('server_url_changed')
    if 'url_key' in document and document['url_key'] != url_key(selected):
        raise ValueError('server_url_changed')
    if document.get('resume_session_id') is not None and 'server_url' not in document:
        raise ValueError('server_url_required_for_resume')
    return {'url_index': index, 'server_url': selected, 'url_key': url_key(selected)}


def context(spec, row=None):
    value = row.get('meta', {}).get('n_ctx') if isinstance(row, dict) and isinstance(row.get('meta'), dict) else None
    if type(value) is int and 1 <= value <= 10000000:
        return value, 'server'
    if 'context_override' in spec:
        if type(spec['context_override']) is not int or not 1 <= spec['context_override'] <= 10000000:
            raise ValueError('invalid_context_override')
        return spec['context_override'], 'override'
    return DEFAULT_CONTEXT, 'default'


def launch_context(spec, row, program):
    """Row metadata to launch with. llama-swap learns a window only by loading the
    model once, and dsh cannot shrink a wrong one later. Hermes refuses under 64K."""
    if program == 'dsh' and row.get('model_state') == 'unloaded' and context(spec, row)[1] == 'default':
        return {'n_ctx': UNLOADED_CONTEXT}
    return row.get('meta', {})


def input_modalities(value):
    """Validate a bounded text-capable catalog, then select native modalities."""
    if (not isinstance(value, list) or not 1 <= len(value) <= MAX_INPUT_MODALITIES
            or any(not isinstance(item, str) for item in value) or 'text' not in value):
        return None
    return [item for item in ('text', 'image') if item in value]


def model_efforts(row):
    """Read the optional Models.dev reasoning declaration used by Go."""
    capabilities = row.get('capabilities')
    reasoning = capabilities.get('reasoning') if isinstance(capabilities, dict) else None
    if not isinstance(reasoning, dict):
        return None
    if reasoning.get('supported') is False:
        return []
    if reasoning.get('supported') is not True or 'effort' not in reasoning:
        return None
    levels, _ = _declared_efforts({'efforts': reasoning['effort']}, row['id'])
    if levels and reasoning.get('toggle') is True and 'none' not in levels and 'off' not in levels:
        return ['none', *levels]
    return levels or []


def parse_models(payload):
    values = payload.get('data') if isinstance(payload, dict) else None
    if not isinstance(values, list) or not values:
        raise ValueError('invalid_model_catalog')
    result, seen = [], set()
    for value in values:
        if not isinstance(value, dict):
            raise ValueError('invalid_model_catalog')
        identity = model_id(value.get('id'))
        if identity in seen:
            raise ValueError('invalid_model_catalog')
        seen.add(identity)
        status = value.get('status')
        state = status.get('value') if isinstance(status, dict) else None
        display = value.get('display_name')
        if not isinstance(display, str) or not 0 < len(display) <= 256 or any(ord(c) < 32 or ord(c) == 127 for c in display):
            display = identity
        architecture = value.get('architecture')
        inputs = input_modalities(architecture.get('input_modalities')) if isinstance(architecture, dict) else None
        result.append({'id': identity, 'display_name': display,
            'available': True,
            'model_state': 'unloaded' if state == 'unloaded' else 'loaded' if state == 'loaded' else 'available',
            **({'meta': {'n_ctx': value['meta']['n_ctx']}} if isinstance(value.get('meta'), dict)
                and type(value['meta'].get('n_ctx')) is int else {}),
            **({'architecture': {'input_modalities': inputs}} if inputs is not None else {}),
            **({'efforts': levels} if (levels := model_efforts(value)) is not None else {})})
    return result


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('model_discovery_failed')


def model_payload(endpoint, key=None, *, user_agent=None, timeout=HTTP_TIMEOUT):
    """Read a bounded model inventory without redirects or environment proxies."""
    if key is not None and (not isinstance(key, str) or not key or any(ord(c) < 32 or ord(c) == 127 for c in key)):
        raise ValueError('credential_unavailable')
    headers = {'Accept': 'application/json'}
    if user_agent:
        headers['User-Agent'] = user_agent
    if key is not None:
        headers['Authorization'] = 'Bearer ' + key
    request = Request(endpoint, headers=headers)
    started = time.monotonic()
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=timeout) as response:
            chunks, size = [], 0
            while True:
                chunk = response.read1(min(65536, MAX_RESPONSE_BYTES + 1 - size))
                size += len(chunk)
                if size > MAX_RESPONSE_BYTES or time.monotonic() - started > timeout:
                    raise ValueError('model_discovery_failed')
                if not chunk:
                    break
                chunks.append(chunk)
            raw = b''.join(chunks)
            return json.loads(raw)
    except Exception:
        # Never publish response bodies, URL errors, auth output or a key.
        raise ValueError('model_discovery_failed') from None


# A failed lookup (None or empty string) must never authorize anonymous I/O.
_KEYLESS = object()


def fetch_models(base, key, timeout=HTTP_TIMEOUT):
    if key is None:
        raise ValueError('credential_unavailable')
    return parse_models(model_payload(api_base(base) + '/models', None if key is _KEYLESS else key, timeout=timeout))


def require_model(base, identity, key):
    identity = model_id(identity)
    rows = fetch_models(base, key, CHOSEN_HTTP_TIMEOUT)
    selected = next((row for row in rows if row['id'] == identity), None)
    if selected is None:
        raise ValueError('model_not_served')
    return selected


def read_key(facts, harness):
    """Acquire through existing Secret Service or macOS Keychain selectors.

    The picker never runs an arbitrary profile key_cmd. The CLI keeps its
    existing native credential adapter, independently of this HTTP lookup.
    """
    if facts.get('keyless') is True:
        return _KEYLESS
    if facts.get('credential_ref') is not None:
        reader = runpy.run_path(str(Path(__file__).with_name('llm_secret_reader.py')))
        return reader['read_ref'](facts['credential_ref'])
    if harness == 'dsh':
        selector = facts['backend']['keychain']
        service, account = selector['service'], selector['account']
    else:
        argv = shlex.split(facts['route']['key_cmd'])
        if (len(argv) != 7 or argv[0] not in ('security', '/usr/bin/security')
                or argv[1] != 'find-generic-password' or argv[-1] != '-w'
                or set(argv[2:6:2]) != {'-s', '-a'}):
            raise ValueError('unsupported_credential_selector')
        selector = dict(zip(argv[2:6:2], argv[3:6:2]))
        service, account = selector['-s'], selector['-a']
    if not all(isinstance(v, str) and v and not any(ord(c) < 32 or ord(c) == 127 for c in v)
               for v in (service, account)):
        raise ValueError('invalid_credential_selector')
    try:
        result = subprocess.run(['/usr/bin/security', 'find-generic-password', '-s', service,
            '-a', account, '-w'], stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
        key = result.stdout.decode('utf-8').removesuffix('\n')
        if result.returncode or not key.strip() or not 0 < len(key) <= 65536 or any(ord(c) < 32 or ord(c) == 127 for c in key):
            raise ValueError()
        return key
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
        raise ValueError('credential_unavailable') from None


def inventories(spec, key, timeout=HTTP_TIMEOUT):
    """URL count is configurable; only concurrent requests are bounded."""
    values = urls(spec)
    def one(pair):
        index, base = pair
        try:
            return {'url_index': index, 'models': fetch_models(base, key, timeout), 'reason': None}
        except ValueError as error:
            return {'url_index': index, 'models': [], 'reason': str(error)}
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
        return list(pool.map(one, enumerate(values)))
