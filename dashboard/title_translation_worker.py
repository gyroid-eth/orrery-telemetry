"""Short-lived chat request. Only the worker has access to the credential."""
import json
from pathlib import Path
import sys
import uuid
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dashboard.model_loading import _NoRedirect
from dashboard.worktree_translation import _json_reply
from hooks import llm_secret_reader, native_connections as connections, native_server_models, opencode_go_models


def _deepseek(doc, spec):
    config = spec
    if 'base_url' not in config:
        harnesses = doc.get('harnesses', {})
        if 'dsh' in harnesses:
            launcher = connections.read_manifest(harnesses['dsh']['config_file'])
            config = connections.read_manifest(launcher['backend_file'])['backends']['deepseek']
        else:
            config = connections.read_manifest(harnesses['hermes']['config_file'])['profiles']['deepseek']
    base = config['base_url'].rstrip('/')
    if base not in ('https://api.deepseek.com', 'https://api.deepseek.com/v1',
                    'https://api.deepseek.com/anthropic'):
        raise ValueError('invalid_endpoint')
    ref = spec.get('credential_ref', config.get('credential_ref'))
    if ref is None:
        ref = dict(config['keychain'], store='keychain')
    models = spec.get('models') or [spec['model']]
    if not isinstance(models, list):
        raise ValueError('invalid_models')
    return base.removesuffix('/anthropic').removesuffix('/v1')+'/v1', ref, [
        native_server_models.model_id(mid) for mid in models]


def _post(url, key, body, *, go=False):
    req = Request(url, data=json.dumps(body).encode(), headers={
        'Authorization': 'Bearer '+key, 'Content-Type': 'application/json',
        'User-Agent': connections.GO_HTTP_USER_AGENT})
    if go:
        req.add_header('x-opencode-session', str(uuid.uuid4()))
    with build_opener(ProxyHandler({}), _NoRedirect()).open(req, timeout=35) as response:
        raw = response.read(262145)
    if len(raw) > 262144:
        raise ValueError('response_too_large')
    return response.status, raw


def _chat(base, key, model, prompt, *, go=False):
    body = dict(model=model, stream=False, messages=[dict(role='user', content=prompt)])
    _, raw = _post(base+'/chat/completions', key, body, go=go)
    return _json_reply(json.loads(raw)['choices'][0]['message']['content'])


def _local(doc, job, stage):
    from dashboard import worktree_translation as wt
    name = job['connection']
    _, spec = connections.resolve_connection(doc, name)
    for connection, base in wt.keyed_servers(doc, native_server_models):
        if name != connection:
            continue
        if 'titles' in job:
            if wt.Route('local', job['model'], base, connection=name).key != job['selected']:
                continue
        elif native_server_models.url_key(base) != job['server']:
            continue
        key = llm_secret_reader.read_ref(spec['credential_ref'])
        stage(21)
        active = wt.active_models(native_server_models, base, key=key)
        if 'titles' not in job:
            return _checked(key, [r.model for r in active])
        route = next((r for r in active if r.model == job['model']), None)
        if not route:
            raise ValueError('model_not_running')
        stage(22)
        def post(url, body, timeout):
            response = _post(url, key, body)
            stage(23)
            return response
        return _checked(key, wt._request(route, job['lang'], job['titles'], post=post))
    raise ValueError('unavailable_connection')


def run(job, stage=lambda code: None):
    doc = connections.read_manifest(job['manifest'])
    if not doc.get('enabled'):
        raise ValueError('disabled')
    provider = job['provider']
    if provider == 'local':
        return _local(doc, job, stage)
    kind, spec = connections.resolve_connection(doc, provider)
    if kind != 'deepseek':
        raise ValueError('invalid_provider')
    if 'allowed_workspaces' in spec and 'prompt' in job:
        if not job.get('folders'):
            raise ValueError('missing_workspace')
        for folder in job['folders']:
            connections.require_workspace(doc, provider, folder)
    if provider == 'deepseek':
        base, ref, models = _deepseek(doc, spec)
        key = llm_secret_reader.read_ref(ref)
    elif provider == connections.GO_MODEL_SOURCE == spec.get('model_source'):
        base = connections.GO_INFERENCE['hermes']
        key = llm_secret_reader.read_ref(spec['credential_ref'])
        stage(21)
        catalog = opencode_go_models.parse_models(native_server_models.model_payload(
            opencode_go_models.ENDPOINT, key, user_agent=connections.GO_HTTP_USER_AGENT, timeout=4))
        models = [mid for mid, row in catalog.items() if not opencode_go_models.harness_reason(row, 'hermes')]
    else:
        raise ValueError('invalid_provider')
    if 'prompt' in job:
        stage(21)
        if job['model'] not in models:
            raise ValueError('invalid_model')
        stage(22)
        try:
            models = _chat(base, key, job['model'], job['prompt'], go=provider == connections.GO_MODEL_SOURCE)
        except (ValueError, TypeError, LookupError):
            stage(23)
            raise
    stage(23)
    return _checked(key, models)


def _checked(key, models):
    if not isinstance(models, list) or any(not isinstance(s, str) or key in s for s in models):
        raise ValueError('invalid_result')
    return models


if __name__ == '__main__':
    status = 20
    def set_stage(code):
        global status
        status = code

    try:
        print(json.dumps(run(json.load(sys.stdin), set_stage)))
    except HTTPError as error:
        sys.exit(20 if error.code in (401,403) else status)
    except Exception:
        # Suppress bodies, credential store details and tracebacks.
        sys.exit(status)
