"""Public picker metadata from already checked, private native configuration.

Ordinary missing runtimes or a wrong connection mode must not advertise a
working launch. standard_catalog is static. discover_catalog explicitly reads
configured model endpoints for the picker; it never controls a server.
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
import types

CONNECTIONS = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'hooks/native_connections.py'))
GO_MODEL_SOURCE = CONNECTIONS['GO_MODEL_SOURCE']
DISCOVERED_MODEL_SOURCES = ('server', GO_MODEL_SOURCE)


if __package__:
    from . import harness_helpers
    from .managed_capabilities import load_effort_capability, UNKNOWN
else:
    import harness_helpers
    from managed_capabilities import load_effort_capability, UNKNOWN


def _read(file):
    return json.loads(Path(file).read_text())


EFFORT_LEVEL = re.compile(r'[a-z][a-z0-9_-]{0,31}\Z')


def _effort_levels(value):
    """A declared level list, or None when it is not one. Never guesses."""
    if not isinstance(value, list) or len(value) > 32:
        return None
    if not all(isinstance(level, str) and EFFORT_LEVEL.fullmatch(level) for level in value):
        return None
    if len(set(value)) != len(value):
        return None
    return list(value)


def declared_efforts(spec, model):
    """(levels, default) a connection declares for one model, or (None, None).

    ``model_efforts`` is the per-model override; ``efforts`` is the connection
    default. ``[]`` means "declared, none" and behaves like an absent list: the
    launch sends no effort and the picker offers no slider.
    """
    if not isinstance(spec, dict) or not isinstance(model, str) or not model:
        return None, None
    overrides = spec.get('model_efforts')
    levels = None
    if isinstance(overrides, dict) and model in overrides:
        # A malformed override is not a reason to fall back to a broader list.
        levels = _effort_levels(overrides[model])
    elif 'efforts' in spec:
        levels = _effort_levels(spec['efforts'])
    if not levels:
        return None, None
    defaults = spec.get('model_effort_defaults')
    # An explicit model-level null means "this model has no default"; it must
    # not fall through to the connection-wide value.
    if isinstance(defaults, dict) and model in defaults:
        default = defaults[model]
    else:
        default = spec.get('default_effort')
    if default not in levels:
        default = None
    return levels, default


def declared_efforts_for(config_file, backend, model):
    """Read a manifest and return one connection's declared levels for a model."""
    if not config_file:
        return None, None
    try:
        manifest = CONNECTIONS['read_manifest'](config_file)
        _, spec = CONNECTIONS['resolve_connection'](manifest, backend)
    except (OSError, ValueError, KeyError, TypeError):
        return None, None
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
    return thin_launcher().selection(manifest, harness, backend, model)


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
            if not levels:
                continue
            for harness in row['harnesses']:
                if harness.get('efforts') is None:
                    harness.update({'efforts': levels, 'default_effort': default_effort,
                                    'effort_source': 'config'})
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


def dynamic_selection(config_file, *, mode, backend, harness, model, url_index=None, url_key=None):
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
    return thin_launcher().selection(config_file, harness, backend, model, None, url_index, None, url_key)


def _go_catalog(provider, config, config_file, *, mode):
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
    for model in models_api.read_models(config, public_if_key_missing=True).values():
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
        if levels:
            row.update({'efforts': levels, 'default_effort': default_effort,
                        'effort_source': 'config'})
        models.append(row)
    return {**provider, 'models': models, 'model_error': None}


def discover_catalog(providers, config_file, *, mode):
    """Explicit picker acquisition, separate from static admission and POST.

    Public rows retain connection, URL index and raw model ID. Configured URLs
    and credential selectors stay private. A failed refresh has no stale rows.
    """
    if not any(provider.get('dynamic_models') for provider in providers):
        return providers
    result = []
    for provider in providers:
        if not provider.get('dynamic_models'):
            result.append(provider)
            continue
        public = {**provider, 'models': []}
        try:
            manifest = CONNECTIONS['read_manifest'](config_file)
            _, config = CONNECTIONS['resolve_connection'](manifest, provider['id'])
            if config.get('model_source') == GO_MODEL_SOURCE:
                result.append(_go_catalog(provider, config, config_file, mode=mode))
                continue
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
                            generator = runpy.run_path(str(launcher.config_generator(launcher.ROOT, harness)))
                            facts = (generator['validate_input'](dict(manifest_file=str(config_file),
                                product_root=str(launcher.ROOT), backend_id=provider['id'],
                                model='server-model', url_index=index)), harness)
                    except (ValueError, OSError, ImportError, KeyError, TypeError, subprocess.SubprocessError) as error:
                        reason = str(error) if re.fullmatch(r'[a-z_]+', str(error)) else 'runtime_not_prepared'
                    statuses[index].append({'id': harness, 'available': reason is None,
                        'reason': reason, 'default': False, **UNKNOWN, 'helper_models': [dict(harness_helpers.SAME)]})
            if facts is None:
                raise ValueError(next((h['reason'] for hs in statuses.values() for h in hs if h['reason']), 'runtime_not_prepared'))
            key = server_models.read_key(*facts)
            inventories = server_models.inventories(config, key)
            for inventory in inventories:
                index = inventory['url_index']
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
                        'url_key': server_models.url_key(values[index]),
                        'model_state': model['model_state'], 'context': context,
                        'context_source': source, 'harnesses': harnesses}
                    levels, default_effort = declared_efforts(config, model['id'])
                    if levels:
                        row.update({'efforts': levels, 'default_effort': default_effort,
                                    'effort_source': 'config'})
                    public['models'].append(row)
            public['model_error'] = None if public['models'] else 'model_discovery_failed'
        except (ValueError, OSError, ImportError, KeyError, TypeError, subprocess.SubprocessError) as error:
            public['model_error'] = str(error) if re.fullmatch(r'[a-z_]+', str(error)) else 'runtime_not_prepared'
        result.append(public)
    return result
