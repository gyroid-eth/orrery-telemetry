"""Read and edit only the declared effort keys of the managed spawn manifest.

The manifest also carries credential references and workspace pins. This
module never returns or rewrites those values; it loads the document, changes
the four effort keys of one connection, and writes it back atomically.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
from datetime import datetime, timezone

try:
    from .managed_catalog import CONNECTIONS, DISCOVERED_MODEL_SOURCES, declared_efforts
except ImportError:  # pragma: no cover - executable dashboard path
    from managed_catalog import CONNECTIONS, DISCOVERED_MODEL_SOURCES, declared_efforts

LEVEL = re.compile(r'[a-z][a-z0-9_-]{0,31}\Z')
MODEL = re.compile(r'[^\0-\x20\x7f]{1,256}\Z')
EFFORT_KEYS = ('efforts', 'default_effort', 'model_efforts', 'model_effort_defaults')


def _levels(value):
    if not isinstance(value, list) or len(value) > 32:
        raise ValueError('invalid_effort_levels')
    if not all(isinstance(level, str) and LEVEL.fullmatch(level) for level in value):
        raise ValueError('invalid_effort_levels')
    if len(set(value)) != len(value):
        raise ValueError('invalid_effort_levels')
    return list(value)


def _models(value):
    if not isinstance(value, dict) or len(value) > 64:
        raise ValueError('invalid_model_efforts')
    result = {}
    for model, levels in value.items():
        if not isinstance(model, str) or not MODEL.fullmatch(model):
            raise ValueError('invalid_model_efforts')
        result[model] = _levels(levels)
    return result


def _defaults(value):
    if not isinstance(value, dict) or len(value) > 64:
        raise ValueError('invalid_model_effort_defaults')
    result = {}
    for model, level in value.items():
        if not isinstance(model, str) or not MODEL.fullmatch(model):
            raise ValueError('invalid_model_effort_defaults')
        if level is not None and (not isinstance(level, str) or not LEVEL.fullmatch(level)):
            raise ValueError('invalid_model_effort_defaults')
        result[model] = level
    return result


def _path(config_file):
    if not config_file:
        raise ValueError('manifest_unavailable')
    try:
        path = Path(config_file)
        info = path.lstat()
    except OSError:
        raise ValueError('manifest_unavailable') from None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or path.is_symlink()):
        raise ValueError('manifest_unavailable')
    return path


def _read(path):
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        raise ValueError('manifest_unavailable') from None
    if not isinstance(value, dict) or not isinstance(value.get('backends'), dict):
        raise ValueError('manifest_unavailable')
    return value


def _connection(manifest, connection):
    CONNECTIONS['validate_id'](connection)
    kind, spec = CONNECTIONS['resolve_connection'](manifest, connection)
    if spec.get('model_source') not in DISCOVERED_MODEL_SOURCES:
        raise ValueError('connection_not_editable')
    models = spec.get('models')
    if not isinstance(models, list) or not models:
        models = [spec['model']] if isinstance(spec.get('model'), str) else []
    return kind, spec, [model for model in models if isinstance(model, str) and model]


def view(config_file):
    """Public effort view; no URLs, credential selectors or workspace pins."""
    manifest = _read(_path(config_file))
    rows = []
    for connection, kind, spec in CONNECTIONS['declared_connections'](manifest):
        if spec.get('model_source') not in DISCOVERED_MODEL_SOURCES:
            continue
        try:
            levels = _levels(spec.get('efforts', []))
        except ValueError:
            levels = []
        default = spec.get('default_effort') if spec.get('default_effort') in levels else None
        overrides = spec.get('model_efforts')
        defaults = spec.get('model_effort_defaults')
        rows.append({
            'id': connection, 'label': spec.get('label') or connection,
            'models': [model for model in (spec.get('models') or [spec.get('model')])
                       if isinstance(model, str) and model],
            'efforts': levels or [],
            'default_effort': default,
            'model_efforts': overrides if isinstance(overrides, dict) else {},
            'model_effort_defaults': defaults if isinstance(defaults, dict) else {},
        })
    return rows


def save(config_file, connection, payload):
    """Patch exactly the four effort keys of one connection.

    Every other key, and the order of the document, is preserved.
    """
    if not isinstance(payload, dict) or set(payload) != set(EFFORT_KEYS):
        raise ValueError('invalid_effort_request')
    path = _path(config_file)
    manifest = _read(path)
    _, spec, _ = _connection(manifest, connection)
    levels = _levels(payload['efforts'])
    default = payload['default_effort']
    if default is not None and (not isinstance(default, str) or default not in levels):
        raise ValueError('invalid_default_effort')
    model_efforts = _models(payload['model_efforts'])
    model_defaults = _defaults(payload['model_effort_defaults'])
    for model, value in model_defaults.items():
        if value is not None and value not in model_efforts.get(model, levels):
            raise ValueError('invalid_default_effort')
    spec['efforts'] = levels
    spec['default_effort'] = default
    spec['model_efforts'] = model_efforts
    spec['model_effort_defaults'] = model_defaults
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup = path.with_name(path.name + '.bak-effort-' + stamp)
    try:
        descriptor = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(path.read_bytes())
        temporary = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            handle.write(json.dumps(manifest, indent=2) + '\n')
        os.replace(temporary, path)
    except OSError:
        raise ValueError('manifest_write_failed') from None
    return {'id': connection, 'efforts': levels, 'default_effort': default,
            'model_efforts': model_efforts, 'model_effort_defaults': model_defaults}
