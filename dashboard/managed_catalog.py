"""Public picker metadata from already checked, private native configuration.

Ordinary missing runtimes or a wrong connection mode must not advertise a
working launch. standard_catalog is static. discover_catalog explicitly reads
configured model endpoints for the picker; it never controls a server.
"""
from concurrent.futures import ThreadPoolExecutor
import functools
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
import threading
import types

CONNECTIONS = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'hooks/native_connections.py'))
GO_MODEL_SOURCE = CONNECTIONS['GO_MODEL_SOURCE']
DISCOVERED_MODEL_SOURCES = ('server', GO_MODEL_SOURCE)
declared_efforts = CONNECTIONS['declared_efforts']
SPAWN_EFFORTS = frozenset({'none', 'off', 'minimal', 'low', 'medium', 'high',
                           'xhigh', 'max', 'ultra'})

# Existing launches predate discovery snapshots. These exact API model IDs
# have documented effort controls on their respective connections.
_DEEPSEEK_EFFORTS = ('none', 'low', 'high', 'max')
_GO_EFFORTS = {'deepseek-v4.1-flash': ('low', 'high', 'max'),
               'deepseek-v4-pro': ('high', 'max')}
_STRATA_QWEN_EFFORTS = ('none', 'low', 'medium', 'high')
# YASAKANI v0.7.1 Qwen4. The native alias table folds medium/max into these
# four wire levels; `off` disables thinking, and omitted effort means high.
# dsh's Anthropic Messages route carries output_config.effort including xhigh;
# Hermes' native vocabulary spells the disabled level `none`.
# Abyss 1.3.261 lists the same model as qwen4-35b-a3b and still accepts the
# earlier name.
_QWEN4_MODELS = CONNECTIONS['QWEN4_MODELS']
known_model_efforts = CONNECTIONS['known_model_efforts']
local_spawn_efforts = CONNECTIONS['local_spawn_efforts']
_QWEN4_DSH_WIRE = ('off', 'low', 'high', 'xhigh')
_NATIVE_WIRE_EFFORTS = {'dsh': ('off', 'low', 'high', 'max'),
                        'hermes': ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')}


def native_live_efforts(manifest, launch):
    """Efforts supported by both the saved route and its native adapter.

    None means unreported. An empty list means the route offers no compatible
    levels. Discovery is performed at launch, never while building the roster.
    """
    harness, backend, model = (launch.get(key) for key in ('program', 'backend_id', 'model'))
    wire = _QWEN4_DSH_WIRE if harness == 'dsh' and model in _QWEN4_MODELS else _NATIVE_WIRE_EFFORTS[harness]
    try:
        kind, spec = CONNECTIONS['resolve_connection'](manifest, backend)
    except (ValueError, TypeError, KeyError):
        kind, spec = None, {}
    declared, default = declared_efforts(spec, model)
    reported = launch.get('server_efforts')
    if spec.get('model_source') == 'server':
        reported, default, _ = local_spawn_efforts(spec, model, reported)
        declared = None
    elif reported is None:
        known_levels, known_default = known_model_efforts(model)
        if known_levels:
            reported = known_levels
            if declared is None and default is None:
                default = known_default
        elif spec.get('model_source') == GO_MODEL_SOURCE:
            reported = _GO_EFFORTS.get(model)
        elif backend == 'deepseek' and model in ('deepseek-flash', 'deepseek-v4-pro'):
            reported = _DEEPSEEK_EFFORTS
            if harness == 'dsh' and not declared:
                default = 'high'
        elif backend == 'strata' and kind == 'strata' and model == 'qwen3.8-flash-next-iq3_xxs':
            reported = _STRATA_QWEN_EFFORTS
    if declared is None and reported is None:
        return None, None
    if harness == 'hermes' and kind and spec.get('model_source') not in DISCOVERED_MODEL_SOURCES:
        try:
            template = _read(manifest['harnesses']['hermes']['config_file'])
            checked = load_effort_capability(template, harness=harness, backend_id=backend,
                                            model=model, backend_kind=kind)['efforts']
            if checked is not None:
                wire = checked
        except (OSError, ValueError, TypeError, KeyError):
            pass

    def canonical(level):
        return wire[0] if level in ('off', 'none') and wire and wire[0] in ('off', 'none') else level

    supported = {canonical(level) for level in reported} if isinstance(reported, (list, tuple)) else set(wire)
    allowed = supported if declared is None else supported.intersection(map(canonical, declared))
    levels = [level for level in wire if level in allowed]
    default = canonical(default)
    return levels, default if default in levels else None


def ego_native_sandboxes(*, standalone, child_sandbox, dsh_approval_mode=None):
    """Effective terminal policies for the two managed native harnesses."""
    return {
        "dsh": CONNECTIONS['resolve_dsh_approval_mode'](dsh_approval_mode),
        "hermes": "local" if not standalone and child_sandbox == "off" else "inherit",
    }


if __package__:
    from . import harness_helpers
    from .managed_capabilities import load_effort_capability, UNKNOWN
else:
    import harness_helpers
    from managed_capabilities import load_effort_capability, UNKNOWN


def _read(file):
    return json.loads(Path(file).read_text())


# POST is offline. Keep only server declarations from the latest successful
# inventory per endpoint. The child checks the current response before launch.
_server_efforts = {}


def declared_efforts_for(config_file, backend, model, url_key=None):
    """Read the launch levels without contacting a server."""
    if not config_file:
        return None, None
    try:
        manifest = CONNECTIONS['read_manifest'](config_file)
        _, spec = CONNECTIONS['resolve_connection'](manifest, backend)
    except (OSError, ValueError, KeyError, TypeError):
        return None, None
    if spec.get('model_source') == 'server':
        reports = _server_efforts.get((str(config_file), backend, url_key), {})
        return local_spawn_efforts(spec, model, reports.get(model))[:2]
    return declared_efforts(spec, model)


def catalog_providers(backends, availability, *, mode, enabled):
    """Project checked backend and harness metadata for the standard picker."""
    if enabled is not True:
        return []
    providers = []
    for backend_id, kind, spec in CONNECTIONS['declared_connections']({'backends': backends}):
        if spec.get('model_source') in DISCOVERED_MODEL_SOURCES:
            continue
        label = {'deepseek': 'DeepSeek', 'strata': 'Strata'}.get(backend_id, backend_id)
        locality = 'local' if kind == 'strata' else 'cloud'
        if not isinstance(spec, dict) or not isinstance(spec.get('model'), str) or not spec['model'].strip():
            continue
        readiness = availability.get(backend_id, {})
        harnesses = []
        for harness in ('dsh', 'hermes'):
            status = readiness.get(harness, {})
            ready = mode in {'legacy','fresh'} and status.get('available') is True
            reason = None if ready else 'unsupported_mode' if mode not in {'legacy','fresh'} else status.get('reason') or 'runtime_not_prepared'
            harnesses.append({'id': harness, 'available': ready, 'default': False, 'reason': reason,
                              **{key: status.get(key, value) for key, value in UNKNOWN.items()}})
        first = next((h for h in harnesses if h['available']), None)
        if first:
            first['default'] = True
        provider = {
            'id': backend_id, 'kind': kind, 'label': spec.get('label') or label,
            'locality': spec.get('locality') or locality, 'server': spec.get('server') or label,
            'context': None, 'context_source': 'unreported', 'context_note': 'Server-reported context not available yet',
            'efforts': list((first or {}).get('efforts') or []),
            'default_model': spec['model'],
            'models': [{'id': spec['model'], 'label': spec['model'], 'harnesses': harnesses}],
        }
        if (first or {}).get('default_effort') in provider['efforts']:
            provider['effort_default'] = first['default_effort']
        if 'allowed_workspaces' in spec:
            provider['workspace_restricted'] = True
        if spec.get('relayed') is True:
            provider['relayed'] = True
        providers.append(provider)
    return providers


def thin_launcher():
    # Import the product helper, never a provider runtime or its plugins.
    # An executable dashboard has only dashboard/ on sys.path. Give the
    # helpers their own package so relative imports also work in that mode.
    directory = Path(__file__).resolve().parents[1] / 'hooks'
    package = '_orrery_thin_hooks_' + hashlib.sha256(str(directory).encode()).hexdigest()[:12]
    name = package + '.harness_child'
    if name not in sys.modules:
        namespace = types.ModuleType(package)
        namespace.__path__ = [str(directory)]
        sys.modules.setdefault(package, namespace)
        spec = importlib.util.spec_from_file_location(name, directory / 'harness_child.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[name] = module
    return sys.modules[name]


def _thin_selection(manifest, harness, backend, model):
    launcher = thin_launcher()
    # A dashboard-only update may still have the previous launcher.
    return getattr(launcher, 'catalog_selection', launcher.selection)(manifest, harness, backend, model)


def load_standard_inputs(config_file, *, mode):
    """Admit plain native generations using the launcher's static check."""
    if not config_file:
        return {}, {}, False
    try:
        manifest = CONNECTIONS['read_manifest'](config_file)
        backends = manifest['backends']
        if manifest.get('enabled') is not True or not isinstance(backends, dict):
            return {}, {}, False
    except (OSError, ValueError, KeyError, TypeError):
        return {}, {}, False
    availability = {}
    for backend, kind, spec in CONNECTIONS['declared_connections'](manifest):
        if spec.get('model_source') in DISCOVERED_MODEL_SOURCES:
            continue
        availability[backend] = {}
        for model in harness_helpers.configured_models(manifest, backend):
            for harness in ('dsh', 'hermes'):
                reason, capability, runner = None, dict(UNKNOWN), None
                try:
                    if mode not in {'legacy','fresh'}:
                        raise ValueError('unsupported_mode')
                    if sys.platform not in ('darwin', 'linux'):
                        raise ValueError('unsupported_platform')
                    if sys.platform == 'linux' and 'credential_ref' not in spec:
                        raise ValueError('credential_reader_unavailable')
                    opt_in = Path(__file__).with_name(harness + '-provider.json')
                    if opt_in.exists() and _read(opt_in).get('enabled') is not True:
                        raise ValueError('disabled_by_opt_in')
                    runner = _thin_selection(config_file, harness, backend, model)
                    template = _read(runner['config_file'])
                    capability = load_effort_capability(template, harness=harness,
                                                        backend_id=backend, model=model, backend_kind=kind)
                except ValueError as error:
                    # Only fixed product codes reach the public catalog.
                    code = str(error)
                    reason = code if re.fullmatch(r'[a-z][a-z0-9_]{0,63}', code) else 'runtime_not_prepared'
                except (OSError, ImportError, SyntaxError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
                    reason = 'runtime_not_prepared'
                availability[backend][(model, harness)] = {'available': reason is None,
                                                   'reason': reason, '_selection': runner if reason is None else None, **capability}
    return backends, availability, True


def standard_catalog(config_file, *, mode):
    """Standard spawn choices from the shared launcher admission checks."""
    backends, availability, enabled = load_standard_inputs(config_file, mode=mode)
    primary = {}
    for backend, statuses in availability.items():
        model = backends[backend].get('model')
        primary[backend] = {h: statuses.get((model, h), {}) if isinstance(model, str) else {}
                            for h in ('dsh', 'hermes')}
    providers = catalog_providers(backends, primary, mode=mode, enabled=enabled)
    manifest = {'backends': backends}
    for provider in providers:
        backend = provider['id']
        statuses = availability.get(backend, {})
        provider['models'] = harness_helpers.model_rows(manifest, backend,
            selections={pair: status.get('_selection') for pair, status in statuses.items()},
            statuses=statuses, product_root=Path(__file__).resolve().parents[1])
        ids = [row['id'] for row in provider['models']]
        if provider['default_model'] not in ids:
            provider['default_model'] = ids[0] if ids else None
        # A declared list fills only what the harness did not report.
        for row in provider['models']:
            levels, default_effort = declared_efforts(backends[backend], row['id'])
            source = 'config'
            if not levels:
                levels, default_effort = known_model_efforts(row['id'])
                source = 'harness'
            if not levels:
                continue
            for harness in row['harnesses']:
                if harness.get('efforts') is None:
                    harness.update({'efforts': levels, 'default_effort': default_effort,
                                    'effort_source': source})
    result = [provider for provider in providers if provider['models']]
    for backend, kind, spec in CONNECTIONS['declared_connections'](manifest):
        source = spec.get('model_source')
        if source in DISCOVERED_MODEL_SOURCES:
            label = spec.get('label') or backend
            result.append({'id': backend, 'kind': kind, 'label': label, 'server': label,
                'locality': 'cloud' if source == GO_MODEL_SOURCE else 'local',
                'dynamic_models': True, 'model_source': source,
                'models': [], 'default_model': CONNECTIONS['GO_DEFAULT_MODEL'] if source == GO_MODEL_SOURCE else None,
                'model_error': 'discovery_required',
                'efforts': [], 'context': None, 'context_source': 'unreported',
                **({'relayed': True} if source == GO_MODEL_SOURCE or spec.get('relayed') is True else {}),
                **({'workspace_restricted': True} if 'allowed_workspaces' in spec else {})})
    return result


def dynamic_selection(config_file, *, mode, backend, harness, model, url_index=None, url_key=None,
                      effort=None, dsh_approval_mode=None):
    """Static POST admission; the actual command checks the selected server."""
    manifest = CONNECTIONS['read_manifest'](config_file)
    _, spec = CONNECTIONS['resolve_connection'](manifest, backend)
    if manifest.get('enabled') is not True or spec.get('model_source') not in DISCOVERED_MODEL_SOURCES:
        raise ValueError('harness_not_enabled')
    if mode not in {'legacy','fresh'}:
        raise ValueError('unsupported_mode')
    if sys.platform not in ('darwin', 'linux'):
        raise ValueError('unsupported_platform')
    if sys.platform == 'linux' and 'credential_ref' not in spec:
        raise ValueError('credential_reader_unavailable')
    opt_in = Path(__file__).with_name(harness + '-provider.json')
    if opt_in.exists() and _read(opt_in).get('enabled') is not True:
        raise ValueError('disabled_by_opt_in')
    return thin_launcher().selection(config_file, harness, backend, model,
                                     effort=effort, url_index=url_index, url_key=url_key,
                                     dsh_approval_mode=dsh_approval_mode)


def _go_catalog(provider, config, config_file, *, mode, **limit):
    models_api = thin_launcher().opencode_go_models
    statuses = {}
    for harness in ('dsh', 'hermes'):
        try:
            dynamic_selection(config_file, mode=mode, backend=provider['id'], harness=harness,
                              model=provider['default_model'])
            statuses[harness] = None
        except (ValueError, OSError, ImportError, KeyError, TypeError, subprocess.SubprocessError) as error:
            statuses[harness] = str(error) if re.fullmatch(r'[a-z_]+', str(error)) else 'runtime_not_prepared'
    models = []
    for model in models_api.read_models(config, public_if_key_missing=True, **limit).values():
        harnesses = []
        for harness, status in statuses.items():
            reason = models_api.harness_reason(model, harness) or status
            harnesses.append({'id': harness, 'available': reason is None, 'reason': reason,
                              'default': reason is None and not any(h['available'] for h in harnesses),
                              **UNKNOWN, 'helper_models': [dict(harness_helpers.SAME)]})
        row = {'id': model['id'], 'label': model['name'], 'display_name': model['name'],
               'default': model['id'] == provider['default_model'], 'context': model['context'],
               'context_source': 'server' if model['context'] else 'unreported',
               'vision': model['vision'], 'harnesses': harnesses}
        levels, default_effort = declared_efforts(config, model['id'])
        if not levels:
            levels, default_effort = known_model_efforts(model['id'])
            source = 'harness'
        else:
            source = 'config'
        if levels:
            row.update({'efforts': levels, 'default_effort': default_effort,
                        'effort_source': source})
        models.append(row)
    return {**provider, 'models': models, 'model_error': None}


def discover_catalog(providers, config_file, *, mode, chosen=False):
    """Explicit picker acquisition, separate from static admission and POST.

    Public rows retain connection, URL index and raw model ID. Configured URLs
    and credential selectors stay private. A failed refresh has no stale rows.
    chosen=True waits longer: a switch needs these servers, a picker does not.
    """
    if not any(provider.get('dynamic_models') for provider in providers):
        return providers
    # Connections share one check of each runtime file, inside this request only.
    checking = threading.Lock()

    @functools.cache
    def validator(harness):
        launcher = thin_launcher()
        generator = runpy.run_path(str(launcher.config_generator(launcher.ROOT, harness)))
        shared = generator.get('catalog_validator')
        return shared() if shared else generator['validate_input']

    limit = {'timeout': thin_launcher().native_server_models.CHOSEN_HTTP_TIMEOUT} if chosen else {}

    def discover(provider):
        if not provider.get('dynamic_models'):
            return provider
        public = {**provider, 'models': []}
        try:
            manifest = CONNECTIONS['read_manifest'](config_file)
            _, config = CONNECTIONS['resolve_connection'](manifest, provider['id'])
            if config.get('model_source') == GO_MODEL_SOURCE:
                return _go_catalog(provider, config, config_file, mode=mode, **limit)
            public['endpoints'] = []
            launcher = thin_launcher()
            server_models = launcher.native_server_models
            values = server_models.urls(config)
            statuses, facts = {}, None
            for index in range(len(values)):
                statuses[index] = []
                for harness in ('dsh', 'hermes'):
                    reason = None
                    try:
                        dynamic_selection(config_file, mode=mode, backend=provider['id'],
                            harness=harness, model='server-model', url_index=index)
                        if facts is None:
                            with checking:
                                facts = (validator(harness)(dict(manifest_file=str(config_file),
                                    product_root=str(launcher.ROOT), backend_id=provider['id'],
                                    model='server-model', url_index=index)), harness)
                    except (ValueError, OSError, ImportError, KeyError, TypeError, subprocess.SubprocessError) as error:
                        reason = str(error) if re.fullmatch(r'[a-z_]+', str(error)) else 'runtime_not_prepared'
                    statuses[index].append({'id': harness, 'available': reason is None,
                        'reason': reason, 'default': False, **UNKNOWN, 'helper_models': [dict(harness_helpers.SAME)]})
            if facts is None:
                raise ValueError(next((h['reason'] for hs in statuses.values() for h in hs if h['reason']), 'runtime_not_prepared'))
            key = server_models.read_key(*facts)
            inventories = server_models.inventories(config, key, **limit)
            for inventory in inventories:
                index = inventory['url_index']
                url_key = server_models.url_key(values[index])
                if not inventory['reason']:
                    _server_efforts[str(config_file), provider['id'], url_key] = {
                        m['id']: m['efforts'] for m in inventory['models'] if 'efforts' in m}
                public['endpoints'].append({'url_index': index, 'reason': inventory['reason']})
                for model in inventory['models']:
                    context, source = server_models.context(config, model)
                    harnesses = [{**h, 'available': h['available'] and model['available'],
                        'reason': h['reason'] if h['reason'] else None if model['available'] else 'model_not_loaded'}
                        for h in statuses[index]]
                    first = next((h for h in harnesses if h['available']), None)
                    if first:
                        first['default'] = True
                    row = {'id': model['id'], 'label': model['id'],
                        'display_name': model['display_name'], 'url_index': index,
                        'url_key': url_key,
                        'model_state': model['model_state'], 'context': context,
                        'context_source': source, 'harnesses': harnesses}
                    levels, default_effort, source = local_spawn_efforts(config, model['id'], model.get('efforts'))
                    if levels:
                        # Both thin generators validate the same launch vocabulary.
                        levels = [level for level in levels if level in SPAWN_EFFORTS]
                        row.update(efforts=levels, effort_source=source,
                                   default_effort=default_effort if default_effort in levels else None)
                        for harness in harnesses:
                            harness.update({key: row[key] for key in UNKNOWN})
                    public['models'].append(row)
            public['model_error'] = None if public['models'] else 'model_discovery_failed'
        except (ValueError, OSError, ImportError, KeyError, TypeError, subprocess.SubprocessError) as error:
            public['model_error'] = str(error) if re.fullmatch(r'[a-z_]+', str(error)) else 'runtime_not_prepared'
        return public

    # Ask every server at once: the slowest one sets the wait, not their sum.
    with ThreadPoolExecutor(max_workers=len(providers)) as pool:
        return list(pool.map(discover, providers))
