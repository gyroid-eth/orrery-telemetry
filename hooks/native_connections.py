"""Canonical native connection IDs and kinds; stdlib, no runtime or key access.

IDs identify configured connections. Kinds select the transport family and must
never replace the ID when looking up routes, credentials, helpers or sessions.
"""
import json
import os
from pathlib import Path
import re
import subprocess


LEGACY_KINDS = {'deepseek': 'deepseek', 'strata': 'strata'}
KINDS = frozenset(LEGACY_KINDS.values())
GO_MODEL_SOURCE = 'opencode-go'
GO_DEFAULT_MODEL = 'deepseek-v4.1-flash'
GO_API_ROOT = 'https://opencode.ai/inference/go'
GO_HTTP_USER_AGENT = 'orrery-telemetry/1.0'
GO_INFERENCE = {'dsh': GO_API_ROOT + '/anthropic/v1', 'hermes': GO_API_ROOT + '/openai/v1'}
RESERVED_IDS = frozenset({'claude', 'claude-code', 'claudecode', 'codex', 'codex-cli',
                          'gemini', 'dsh', 'hermes', 'auto', 'main', 'same', 'custom'})
_ID = re.compile(r'[a-z][a-z0-9_-]{0,63}\Z', re.ASCII)
_EFFORT_LEVEL = re.compile(r'[a-z][a-z0-9_-]{0,31}\Z')
_MISSING = object()
# Auto review and legacy resume must always start restricted.
DSH_DEFAULT_APPROVAL_MODE = 'workspace-write'
DSH_NEW_APPROVAL_MODE = 'danger-full-access'
DSH_APPROVAL_MODES = (DSH_DEFAULT_APPROVAL_MODE, 'auto-review', 'danger-full-access')
DSH_AUTO_REVIEW_PACKAGE = '@deepseek-ai/dsh-experimental-auto-review'


def dsh_auto_review_files(runtime):
    package = Path(runtime) / 'node_modules' / DSH_AUTO_REVIEW_PACKAGE
    return package / 'package.json', package / 'lib/index.js'


def validate_dsh_approval_mode(value):
    if not isinstance(value, str) or value not in DSH_APPROVAL_MODES:
        raise ValueError('invalid_dsh_approval_mode')
    return value


def resolve_dsh_approval_mode(value=None, *, configured=None):
    """Choose an explicit launch mode, else this machine's default.

    ``configured`` is the AGENTSTACK_DSH_APPROVAL_MODE value the caller read
    from the environment or env.sh, the same way AGENTSTACK_CHILD_SANDBOX is
    read for children. An explicit per-spawn choice wins; an unset value uses the new launch default.
    An invalid configured value stays restricted.
    """
    if value is not None:
        return validate_dsh_approval_mode(value)
    if configured is None:
        configured = os.environ.get('AGENTSTACK_DSH_APPROVAL_MODE', '')
    configured = configured.strip() if isinstance(configured, str) else ''
    if not configured:
        return DSH_NEW_APPROVAL_MODE
    return configured if configured in DSH_APPROVAL_MODES else DSH_DEFAULT_APPROVAL_MODE


def validate_id(value):
    if (not isinstance(value, str) or not _ID.fullmatch(value)
            or value in RESERVED_IDS):
        raise ValueError('invalid_connection_id')
    return value


def connection_kind(connection_id, kind=_MISSING):
    validate_id(connection_id)
    legacy = LEGACY_KINDS.get(connection_id)
    if kind is _MISSING:
        kind = legacy
    if not isinstance(kind, str) or kind not in KINDS or legacy is not None and kind != legacy:
        raise ValueError('invalid_connection_kind')
    return kind


def keyless(spec):
    return spec.get('credential_ref') == {'store': 'none'}


def resolve_connection(manifest, connection_id):
    try:
        validate_id(connection_id)
    except ValueError:
        # Preserve the legacy generator's fixed, non-secret selector error.
        raise ValueError('unknown_backend') from None
    entries = manifest.get('backends') if isinstance(manifest, dict) else None
    spec = entries.get(connection_id) if isinstance(entries, dict) else None
    if not isinstance(spec, dict):
        raise ValueError('unknown_backend')
    kind = connection_kind(connection_id, spec.get('kind', _MISSING))
    ref = spec.get('credential_ref')
    if isinstance(ref, dict) and ref.get('store') == 'none':
        if kind != 'strata' or not keyless(spec):
            raise ValueError('invalid_credential_ref')
        if {'keychain', 'key_cmd', 'api_key', 'key_env', 'api_key_env'} & spec.keys():
            raise ValueError('credential_reference_conflict')
    if spec.get('model_source') == 'server' and kind != 'strata':
        raise ValueError('invalid_connection_kind')
    if spec.get('model_source') == GO_MODEL_SOURCE and (connection_id != GO_MODEL_SOURCE
            or kind != 'deepseek' or 'allowed_workspaces' not in spec or 'credential_ref' not in spec):
        raise ValueError('invalid_connection_kind')
    if 'allowed_workspaces' in spec:
        roots = spec['allowed_workspaces']
        if (not isinstance(roots, list) or not all(isinstance(root, str) and '\0' not in root
                and Path(root).is_absolute() for root in roots)):
            raise ValueError('invalid_connection_workspaces')
    pins = spec.get('workspace_git_pins')
    if pins is not None or spec.get('model_source') == GO_MODEL_SOURCE:
        roots = spec.get('allowed_workspaces', [])
        if not isinstance(pins, dict) or set(pins) != set(roots) or not all(
                _valid_workspace_pin(pin) for pin in pins.values()):
            raise ValueError('invalid_connection_workspaces')
    return kind, spec


def _git_output(path, *args):
    # The process may have been launched from a different repository. Inspect
    # the requested path using Git's own worktree registry.
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    try:
        result = subprocess.run(['git', '-C', str(path), *args],
                                capture_output=True, text=True, env=env, timeout=3)
        return result.stdout if result.returncode == 0 else ''
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ''


def _git_workspace(path):
    lines = _git_output(path, 'rev-parse', '--path-format=absolute', '--show-toplevel', '--git-common-dir').splitlines()
    if len(lines) != 2 or not all(Path(line).is_absolute() for line in lines):
        return None
    return tuple(Path(line).resolve(strict=True) for line in lines)


def _valid_workspace_pin(pin):
    if not isinstance(pin, dict):
        return False
    if set(pin) == {'root_inode', 'common_inode', 'common_path'}:
        return (isinstance(pin['common_path'], str) and Path(pin['common_path']).is_absolute()
                and all(type(n) is int and n >= 0 for n in (pin['root_inode'], pin['common_inode'])))
    return (set(pin) == {'root', 'git_common_dir'}
            and all(isinstance(pair, list) and len(pair) == 2
                    and all(type(n) is int and n >= 0 for n in pair) for pair in pin.values()))


def _workspace_pin(root, common):
    return {'root_inode': root.stat().st_ino, 'common_inode': common.stat().st_ino,
            'common_path': str(common)}


def _matches_workspace_pin(root, common, pin):
    if 'common_path' in pin:
        return pin == _workspace_pin(root, common)
    # Legacy primary checkouts used .git directories. Device numbers may
    # change together at reboot. Keep exact matching for unusual layouts.
    checkout, git_dir = root.stat(), common.stat()
    root_dev, root_ino = pin['root']
    git_dev, git_ino = pin['git_common_dir']
    return (checkout.st_ino == root_ino and git_dir.st_ino == git_ino
            and ((checkout.st_dev, git_dir.st_dev) == (root_dev, git_dev)
                 or (root_dev == git_dev and checkout.st_dev == git_dir.st_dev
                     and common == root / '.git')))


def git_workspace_pin(path):
    """Make a manifest pin for a trusted primary Git checkout."""
    root = Path(path).resolve(strict=True)
    repository = _git_workspace(root)
    if not repository or repository[0] != root:
        raise ValueError('invalid_connection_workspaces')
    common = repository[1]
    if not (root / '.git').is_dir():
        # A separate primary Git directory is its own common directory.
        git_dir = _git_output(root, 'rev-parse', '--absolute-git-dir').rstrip('\n')
        if not Path(git_dir).is_absolute() or Path(git_dir).resolve(strict=True) != common:
            raise ValueError('invalid_connection_workspaces')
    return _workspace_pin(root, common)


def require_workspace(manifest, connection_id, cwd):
    _, spec = resolve_connection(manifest, connection_id)
    if 'allowed_workspaces' not in spec:
        return
    try:
        target = Path(cwd).resolve(strict=True)
        if not target.is_dir():
            raise ValueError('connection_workspace_not_allowed')
        workspace = None
        for entry in spec['allowed_workspaces']:
            configured = Path(entry)
            try:
                root = configured.resolve(strict=True)
            except OSError:
                continue
            if root != configured or not root.is_dir():
                continue
            pin = spec.get('workspace_git_pins', {}).get(entry)
            if not os.path.lexists(root / '.git'):
                if pin is None and target.is_relative_to(root):
                    return
                continue
            repository = _git_workspace(root)
            if repository is None:
                continue
            if pin is not None and (repository[0] != root or not _matches_workspace_pin(root, repository[1], pin)):
                continue
            workspace = workspace or _git_workspace(target)
            if target.is_relative_to(root) and workspace == repository:
                return
            if repository[0] == root and workspace and workspace[1] == repository[1]:
                worktrees = _git_output(root, 'worktree', 'list', '--porcelain', '-z').split('\0')
                if target.is_relative_to(workspace[0]) and 'worktree ' + str(workspace[0]) in worktrees:
                    return
    except (OSError, RuntimeError, TypeError):
        pass
    raise ValueError('connection_workspace_not_allowed')


def declared_connections(manifest):
    entries = manifest.get('backends') if isinstance(manifest, dict) else None
    if not isinstance(entries, dict):
        return []
    valid = []
    for connection_id in entries:
        try:
            kind, spec = resolve_connection(manifest, connection_id)
        except ValueError:
            continue
        valid.append((connection_id, kind, spec))
    # Keep the old two providers in their established order.
    return sorted(valid, key=lambda row: (0 if row[0] == 'deepseek' else
                                         1 if row[0] == 'strata' else 2, row[0]))


def _effort_levels(value):
    if not isinstance(value, list) or len(value) > 32:
        return None
    if not all(isinstance(level, str) and _EFFORT_LEVEL.fullmatch(level) for level in value):
        return None
    if len(set(value)) != len(value):
        return None
    return list(value)


QWEN4_MODELS = frozenset({'qwen4-35b-a3b', 'yasakani-qwen4-35b-a3b'})


def known_model_efforts(model):
    if model in QWEN4_MODELS:
        return ['off', 'low', 'high', 'xhigh'], 'high'
    return None, None


def local_spawn_efforts(spec, model, reported=None):
    """Intersect explicit limits. Only an unconfigured, silent route gets a fallback."""
    overrides = spec.get('model_efforts', {})
    if not isinstance(overrides, dict):
        return None, None, 'unknown'
    levels, default = declared_efforts(spec, model)
    # The settings editor writes [] for an unset connection-wide list.
    if not levels and (model in overrides or spec.get('efforts', []) != []):
        return None, None, 'unknown'
    if reported is not None:
        levels = reported if levels is None else [level for level in levels if level in reported]
        return levels, default if default in levels else None, 'server'
    if levels:
        return levels, default, 'config'
    levels, default = known_model_efforts(model)
    return levels, default, 'harness' if levels else 'unknown'


def declared_efforts(spec, model):
    """Return the levels and default declared for a model in the manifest."""
    if not isinstance(spec, dict) or not isinstance(model, str) or not model:
        return None, None
    overrides = spec.get('model_efforts')
    # An invalid model override leaves the effort choices unknown.
    if isinstance(overrides, dict) and model in overrides:
        levels = _effort_levels(overrides[model])
    else:
        levels = _effort_levels(spec.get('efforts'))
    if not levels:
        return None, None
    defaults = spec.get('model_effort_defaults')
    # A model override can explicitly clear the connection default with null.
    if isinstance(defaults, dict) and model in defaults:
        default = defaults[model]
    else:
        default = spec.get('default_effort')
    if default not in levels:
        default = None
    return levels, default


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('ambiguous_connection_configuration')
        result[key] = value
    return result


def read_manifest(path):
    # Do not silently select the last of two identically named connections.
    return json.loads(Path(path).read_text(), object_pairs_hook=_unique_pairs)
