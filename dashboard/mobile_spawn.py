"""Mobile launch choices and receipts for the existing dashboard launcher."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import posixpath
import re
import secrets
import threading
import time

try:
    from dashboard.mobile_input import NAME
    from dashboard.agent_card import BROWSER_MODES, SPAWN_NAME
    from dashboard import spawn_failure
except ModuleNotFoundError:
    from mobile_input import NAME
    from agent_card import BROWSER_MODES, SPAWN_NAME
    import spawn_failure


RECEIPT = re.compile(r'[a-f0-9]{32}\Z')
MAX_TASK_CHARS = 4000
PEER_CHILD_FIELDS = {'worktree', 'worktree_base', 'dsh_approval_mode'}
CATALOG_TTL = 300
RECEIPT_TTL = 1800
CATALOG_LIMIT = 24
RECEIPT_LIMIT = 128
DISCOVERED_DIRECTORY_LIMIT = 2048
ROOT_LIMIT = 32
BROWSE_LIMIT = 500
SEARCH_LIMIT = 30
BREADCRUMB_LIMIT = 64
# A catalog with this marker takes a chosen agent name and answers a choice
# this machine cannot offer with a sentence in ``reason`` before any launch.
LAUNCH_CHOICES = 1
NAMING_LIMIT = 512
SCIENTIST = re.compile(r'[A-Za-z][A-Za-z0-9]{0,63}\Z')
ADJECTIVE = re.compile(r'[A-Za-z]{1,32}\Z')
NAME_REASON = 'Use letters only, starting with a capital, like BoldCurie or Bold-Curie.'
_BROWSER_LABELS = {'off': 'Off', 'temporary': 'Temporary Chrome', 'personal': 'My Browser', 'ego': 'ego lite'}
_COMPUTER_LABELS = {'off': 'Off', 'view': 'View', 'control': 'Control'}


class SpawnError(ValueError):
    def __init__(self, code, status, reason=''):
        super().__init__(code)
        self.status = status
        self.reason = reason


def _text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit
            and all(ord(char) >= 32 and ord(char) != 127 for char in value))


def _directory_path(value):
    return (_text(value, 4096) and value.startswith('/') and not value.startswith('//')
            and posixpath.normpath(value) == value and all(not 0xd800 <= ord(char) <= 0xdfff for char in value))


def _within(path, root):
    return path == root or path.startswith(root.rstrip('/') + '/')


def _directory_scope(result):
    roots = result.get('roots')
    if not isinstance(roots, list) or not all(_directory_path(root) for root in roots):
        raise SpawnError('folders_unavailable', 503)
    path = result.get('path')
    if path is not None and (not _directory_path(path) or not any(_within(path, root) for root in roots)):
        raise SpawnError('folders_unavailable', 503)
    home = result.get('home')
    if not _directory_path(home) or not any(_within(home, root) for root in roots):
        home = None
    return path, list(dict.fromkeys(roots)), home


@dataclass
class Catalog:
    expiry: float
    epoch: str
    configurable: bool
    models: list
    presets: list
    preset_paths: list
    home: str | None
    discovered: list = field(default_factory=list)
    ego_profiles: dict | None = None
    indices: dict = field(init=False)
    checkouts: dict = field(default_factory=dict)
    worktree_picker: bool = False

    def __post_init__(self):
        self.indices = {}
        for index, path in enumerate(self.preset_paths):
            if path is None:
                continue
            previous = self.indices.get(path)
            if previous is None or (self.presets[index].get('native_browser')
                                    and not self.presets[previous].get('native_browser')):
                self.indices[path] = index

    def directory(self, index):
        if 0 <= index < len(self.presets):
            return self.presets[index]
        if len(self.presets) <= index < len(self.presets) + len(self.discovered):
            return self.discovered[index - len(self.presets)]
        raise SpawnError('invalid_directory', 400)

    def register(self, path, label=None):
        index = self.indices.get(path)
        if index is None:
            if len(self.discovered) >= DISCOVERED_DIRECTORY_LIMIT:
                return None
            index = self.indices[path] = len(self.presets) + len(self.discovered)
            self.discovered.append({'path': path, 'label': posixpath.basename(path) or path})
        item = self.directory(index)
        if path == self.home:
            return {**item, 'path': path, 'index': index, 'label': '~', 'home': True}
        return {**item, 'path': path, 'index': index, **({'label': label} if label else {})}

    def canonical_path(self, index):
        return self.preset_paths[index] if index < len(self.presets) else self.directory(index)['path']


def _matches_name(value):
    return isinstance(value, str) and NAME.fullmatch(value) is not None


def _harness_key(value):
    key = value.strip().lower().rsplit('/', 1)[-1]
    return {'claude':'claude-code', 'claudecode':'claude-code',
            'codex-cli':'codex', 'dsh-tui':'dsh'}.get(key, key)


_NATIVE_HARNESSES = {'dsh', 'hermes'}
_TOOLS_HARNESSES = {'claude-code', 'codex'} | _NATIVE_HARNESSES
_BROWSER_AUTHS = ('public', 'login')
_COMPUTER_MODES = ('off', 'view', 'control')


def _effort_policy(provider, model, harness):
    fallback = model.get('effort_default', provider.get('effort_default'))
    # A key that is present but null is "unreported", not "no levels": fall
    # through to the model, then to the connection's declared list.
    levels = harness.get('efforts') if 'efforts' in harness else None
    if levels is not None:
        # Local routes keep the runtime default when no effort was chosen.
        fallback = None if model.get('url_index') is not None else harness.get('default_effort')
    elif 'efforts' in model and model['efforts'] is not None:
        levels = model['efforts']
        fallback = model.get('effort_default', fallback)
    elif isinstance(provider.get('model_efforts'), dict) and model['id'] in provider['model_efforts']:
        levels = provider['model_efforts'][model['id']]
        defaults = provider.get('model_effort_defaults')
        if 'effort_default' not in model and isinstance(defaults, dict):
            fallback = defaults.get(model['id'], fallback)
    else:
        levels = provider.get('efforts')
    model_efforts = provider.get('model_efforts')
    fixed = isinstance(model_efforts, dict) and model_efforts.get(model['id']) == []
    levels = [entry for entry in levels if _text(entry, 32)] if isinstance(levels, list) else []
    capabilities = provider.get('capabilities')
    required = not fixed and isinstance(capabilities, dict) and capabilities.get('effort_required') is True
    return {'efforts':levels, 'default_effort':fallback if fallback in levels else None,
            'effort_required':required}


def _personal_browser_choice(catalog, harness):
    browser = catalog.get('id')
    statuses = catalog.get('status_by_harness')
    status = statuses.get(harness) if isinstance(statuses, dict) else None
    if browser not in ('chrome', 'brave', 'edge') or not isinstance(status, dict):
        return None
    state, reason, unavailable = (status.get(key) for key in ('state', 'reason', 'unavailable'))
    if (state not in ('absent', 'stopped', 'debugging', 'approval', 'ready',
                      'permission', 'interop', 'timeout', 'unknown')
            or not (reason == '' or _text(reason, 240)) or type(unavailable) is not bool):
        return None
    return {'id': browser, 'state': state, 'reason': reason, 'unavailable': unavailable}


def _catalog_choices(value):
    if not isinstance(value.get('providers'), list) or not isinstance(value.get('dirs'), list):
        raise SpawnError('catalog_unavailable', 503)
    models = []
    browser_modes = value.get('browser_modes')
    ego = ((value.get('browser') or {}).get('ego') or {})
    ego_reasons = ego.get('harness_reasons') or {}
    personal_catalog = (value.get('browser') or {}).get('personal')
    if not isinstance(personal_catalog, dict):
        personal_catalog = None
    personal_browser_status = value.get('personal_browser_status')
    browser_catalog = value.get('browser')
    temporary_name = browser_catalog.get('temporary_browser_name') if isinstance(browser_catalog, dict) else None
    computer_modes = value.get('computer_modes')
    managed_screen = value.get('computer_use_transport') == 'orrery-screen'
    computer_reason = value.get('computer_use_reason')
    temporary = (browser_catalog or {}).get('temporary') or {}
    temporary_reason = temporary.get('reason')
    temporary_override_reason = temporary.get('override_reason')
    for provider in value['providers']:
        if not isinstance(provider, dict) or not _text(provider.get('id'), 96):
            continue
        provider_id = provider['id']
        capabilities = provider.get('capabilities')
        label = provider.get('label')
        label = label if _text(label, 96) else provider_id
        options = provider.get('models')
        if not isinstance(options, list):
            continue
        effort_required = isinstance(capabilities, dict) and capabilities.get('effort_required') is True
        model_efforts = provider.get('model_efforts')
        efforts = provider.get('efforts')
        overflow = provider.get('overflow_models')
        overflow = {item for item in overflow if isinstance(item, str)} if isinstance(overflow, list) else set()
        families = {}
        ungrouped_ids = set()
        for model in options:
            if not isinstance(model, dict) or not _text(model.get('id'), 256):
                continue
            model_id = model['id']
            harnesses = model.get('harnesses', provider.get('harnesses'))
            if not isinstance(harnesses, list):
                continue
            routes = []
            for harness in harnesses:
                if (not isinstance(harness, dict) or harness.get('available') is not True
                        or not _text(harness.get('id'), 96)):
                    continue
                harness_id = harness['id']
                key = _harness_key(harness_id)
                antigravity = provider_id == 'gemini' and key == 'antigravity'
                if key not in _TOOLS_HARNESSES and not antigravity:
                    continue
                effort = _effort_policy(provider, model, harness)
                if effort['effort_required'] and not effort['efforts']:
                    continue
                route_label = label if antigravity else harness.get('label')
                routes.append({'id': harness_id, 'key': key,
                               'label': route_label if _text(route_label, 96) else harness_id,
                               'default': harness.get('default') is True, **effort})
                if isinstance(browser_modes, dict):
                    modes = browser_modes.get(key)
                    modes = list(modes) if isinstance(modes, list) else []
                    if personal_catalog is not None:
                        modes = [mode for mode in modes if mode != 'personal']
                        if personal := _personal_browser_choice(personal_catalog, key):
                            routes[-1]['personal_browser'] = personal
                            modes.append('personal')
                    routes[-1]['browser_modes'] = [mode for mode in BROWSER_MODES if mode in modes]
                    if 'temporary' in modes:
                        if _text(temporary_name, 256) and temporary_name.strip():
                            routes[-1]['temporary_browser_name'] = temporary_name
                        if _text(temporary_override_reason, 240):
                            routes[-1]['browser_temporary_override_reason'] = temporary_override_reason
                    if 'temporary' not in modes and key != 'antigravity' and _text(temporary_reason, 240):
                        routes[-1]['browser_temporary_reason'] = temporary_reason
                    reason = ego_reasons.get(key)
                    if reason and key == 'dsh' and ego.get('dsh_full_access_reason') == '':
                        reason = 'ego lite for dsh requires Full access in Desktop New agent.'
                    elif reason and key == 'hermes' and 'hermes' not in (ego.get('parented_harness_reasons') or {}):
                        reason = 'ego lite for Hermes requires a parent agent in Desktop New agent.'
                    if _text(reason, 240):
                        routes[-1]['browser_ego_reason'] = reason
                if personal_catalog is None and isinstance(personal_browser_status, dict):
                    status = personal_browser_status.get(key)
                    if isinstance(status, dict) and _text(status.get('reason'), 240):
                        routes[-1]['personal_browser_status'] = {
                            'reason': status['reason'], 'unavailable': status.get('unavailable') is True,
                        }
                if isinstance(computer_modes, list):
                    routes[-1]['computer_modes'] = [mode for mode in _COMPUTER_MODES if mode in computer_modes]
                if managed_screen:
                    routes[-1]['computer_use_transport'] = 'orrery-screen'
                    if value.get('computer_use') is not True:
                        routes[-1]['computer_use_reason'] = (computer_reason if _text(computer_reason, 160)
                                                             else 'Computer use is unavailable.')
                elif value.get('computer_use') is False and _text(computer_reason, 160):
                    routes[-1]['computer_use_reason'] = computer_reason
                if antigravity:
                    if not isinstance(capabilities, dict) or capabilities.get('standalone') is not True:
                        routes[-1]['launch_blocked'] = True
            if not routes:
                continue
            index, url_key = model.get('url_index'), model.get('url_key')
            if index is not None and (type(index) is not int or index < 0):
                continue
            if url_key is not None and not _text(url_key, 256):
                continue
            locality = model.get('locality') or provider.get('locality')
            choice = {'provider': provider_id, 'provider_label': label,
                      **({'locality': 'local'} if locality == 'local' else {}),
                      **({'workspace_restricted': True} if provider.get('workspace_restricted') is True else {}),
                      **({'relayed': True} if provider.get('relayed') is True else {}),
                      'model': model_id, 'default': model.get('default') is True,
                      'harnesses': routes, 'url_index': index, 'url_key': url_key}
            speeds = provider.get('model_speeds')
            defaults = provider.get('model_speed_defaults')
            if (provider_id == 'codex' and isinstance(speeds, dict) and isinstance(defaults, dict)
                    and isinstance(speeds.get(model_id), list) and 'fast' in speeds[model_id]
                    and 'standard' in speeds[model_id]
                    and defaults.get(model_id) in ('', 'standard', 'fast')):
                choice['fast_default'] = defaults[model_id]
            if model.get('model_state') == 'unloaded':
                choice['unloaded'] = True
            if model_id in overflow or model.get('overflow') is True:
                choice['overflow'] = True
            fixed = isinstance(model_efforts, dict) and model_efforts.get(model_id) == []
            family, _, suffix = model_id.rpartition('-')
            if effort_required and not fixed and family and isinstance(efforts, list) and suffix in efforts:
                choice['label'] = family
                key = (family, index, url_key)
                if key in families:
                    if choice['default']:
                        families[key]['default'] = True
                    continue
                families[key] = choice
            else:
                ungrouped_ids.add(model_id)
            models.append(choice)
        for (family, _, _), choice in families.items():
            if family in ungrouped_ids:
                choice['label'] = f'{family} (per-effort)'
    native_browser = value.get('native_browser_dirs')
    native_browser = {path for path in native_browser if isinstance(path, str)} if isinstance(native_browser, list) else set()
    dirs = []
    for directory in value['dirs']:
        if not isinstance(directory, dict) or directory.get('exists') is False:
            continue
        path, label = directory.get('path'), directory.get('label')
        if _text(path, 512) and (path.startswith('/') or path == '~' or path.startswith('~/')):
            dirs.append({'path': path, 'label': label if _text(label, 96) else path,
                         **({'native_browser': True} if path in native_browser else {})})
    return models, dirs


def _naming(value):
    """The names a remote form can offer; the launch still settles collisions."""
    naming = value.get('naming')
    if isinstance(naming, dict):
        scientists, adjectives = naming.get('scientists'), naming.get('adjectives')
    else:
        names = value.get('names')
        scientists = [entry.get('name') for entry in names if isinstance(entry, dict)
                      and entry.get('status') != 'occupied'] if isinstance(names, list) else []
        adjectives = value.get('adjectives')
    scientists = list(dict.fromkeys(item for item in scientists if isinstance(item, str)
                                    and SCIENTIST.fullmatch(item)))[:NAMING_LIMIT] if isinstance(scientists, list) else []
    adjectives = list(dict.fromkeys(item for item in adjectives if isinstance(item, str)
                                    and ADJECTIVE.fullmatch(item)))[:NAMING_LIMIT] if isinstance(adjectives, list) else []
    return {'scientists': scientists, 'adjectives': adjectives} if scientists and adjectives else None


def _refusal(model, route, computer, browser, mode, auth, profiles):
    """Why this machine cannot start the chosen tools, or '' when it can."""
    harness = route['label']
    if route.get('launch_blocked'):
        return 'Antigravity needs a parent agent and declared resources on this machine.'
    if route['key'] == 'antigravity' and (computer is True or browser):
        return 'Antigravity takes Computer use and Browser only as modes on this machine.'
    # The older browser=true starts a real Chrome; take it only where this harness offers one.
    if browser is True and isinstance(modes := route.get('browser_modes'), list) and not {'temporary', 'personal'} & set(modes):
        return f'Browser is not offered for {harness} on this machine.'
    if computer is True or computer in ('view', 'control'):
        if reason := route.get('computer_use_reason'):
            return 'Computer use: ' + reason
    if type(computer) is not bool and computer not in route.get('computer_modes', ()):
        return f'Computer use {_COMPUTER_LABELS[computer]} is not offered for {harness} on this machine.'
    if mode is not None and mode not in route.get('browser_modes', ()):
        reason = {'temporary': route.get('browser_temporary_reason'), 'ego': route.get('browser_ego_reason'),
                  'personal': (route.get('personal_browser') or route.get('personal_browser_status') or {}).get('reason')
                  }.get(mode)
        return (f'{_BROWSER_LABELS[mode]}: {reason}' if reason else
                f'Browser {_BROWSER_LABELS[mode]} is not offered for {harness} on this machine.')
    if mode == 'personal' and (personal := route.get('personal_browser') or {}).get('unavailable'):
        return 'My Browser: ' + (personal.get('reason') or 'unavailable on this machine.')
    if mode == 'ego':
        if auth is None:
            return 'Choose No sign-in or Sign in for ego lite.'
        if profiles is not None and profiles.get(auth) is not True:
            return ('Set the ego lite public profile in Settings on this machine.' if auth == 'public' else
                    'Sign in for ego lite needs exactly one login profile in Settings on this machine.')
    return ''


def _options(model, route, directory, task, role, effort, computer, browser, configurable, *, browser_mode=None, browser_auth=None,
             name=None):
    payload = {'task':task, 'model':model['model'], 'provider':model['provider'],
               'dir':directory['path'], 'standalone':True, 'headless':True, 'async':True}
    legacy = {'claude':'claude-code', 'codex':'codex', 'gemini':'antigravity'}
    if route['key'] != legacy.get(model['provider']):
        payload['harness'] = route['id']
    if model['url_index'] is not None:
        payload['url_index'] = model['url_index']
    if model['url_key'] is not None:
        payload['url_key'] = model['url_key']
    if effort:
        payload['effort'] = effort
    if not configurable:
        return payload
    if role:
        payload['role'] = role
    if name:
        payload['name'] = name
    antigravity = route['key'] == 'antigravity'
    native = route['key'] in _NATIVE_HARNESSES
    browser = browser and (not native or directory.get('native_browser') is True)
    managed_screen = route.get('computer_use_transport') == 'orrery-screen'
    mcp = ['cua-driver'] if computer is True and not managed_screen else []
    tools = {}
    if computer in ('view', 'control') or computer is True and managed_screen:
        tools['screen'] = {'access': 'read' if computer == 'view' else 'operate'}
        if managed_screen:
            tools['screen']['server'] = 'orrery-screen'
    elif model.get('relayed') and computer in (False, 'off'):
        tools['screen_off'] = True
    if browser_mode is not None:
        tools['browser_mode'] = browser_mode
        if browser_mode == 'personal' and (personal := route.get('personal_browser')):
            tools['personal_browser'] = personal['id']
        if browser_mode == 'ego' and browser_auth in _BROWSER_AUTHS:
            tools['browser_auth'] = browser_auth
    elif browser:
        if native:
            mcp.append('chrome-devtools')
        else:
            tools['browser'] = {}
    elif not antigravity:
        tools['browser_off'] = True
    if mcp:
        tools['mcp'] = mcp
    if tools:
        payload['tools'] = tools
    return payload


def _failure_detail(response):
    """The stage and fixed sentence of a failed launch, rebuilt here.

    Only the record's code, integers and fixed names are used. An older
    Telemetry's generic failure can be refined by fixed error patterns.
    Launcher text never reaches the phone.
    """
    result = response.get('result')
    if isinstance(result, dict):
        response = {**response, **result}
    failure = response.get('failure')
    if isinstance(failure, dict) and failure.get('code') == 'launcher_exit':
        inferred = spawn_failure.describe(response)
        if inferred['code'] != 'launcher_exit':
            return inferred['stage'], inferred['text']
    record = spawn_failure.public(failure, legacy_result=response)
    return record['stage'], record['text']


def _failure_reason(response):
    """Publish only fixed codes. Launcher diagnostics may contain local data."""
    result = response.get('result')
    if isinstance(result, dict):
        response = {**response, **result}
    failure = response.get('failure')
    retention_flags = ('cleanup_incomplete', 'registration_retained')
    if any(response.get(flag) is True or isinstance(failure, dict) and failure.get(flag) is True
           for flag in retention_flags):
        return 'check_graph'
    code = response.get('error_code')
    if code == 'connection_workspace_not_allowed':
        return 'workspace_not_allowed'
    if code in ('spawn_pair_unavailable', 'url_selection_required'):
        return 'model_unavailable'
    if code == 'launch_directory':
        return 'launch_directory'
    for code in (failure.get('code') if isinstance(failure, dict) else None,
                 spawn_failure.describe(response)['code']):
        if code in ('browser_setup', 'ego_profile_setup', 'codex_browser_config'):
            return 'browser_setup'
        if code == 'launch_folder':
            return 'launch_directory'
    error = response.get('error')
    error = error if isinstance(error, str) else ''
    detail = response.get('detail')
    lines = detail.splitlines() if isinstance(detail, str) else []
    if error == 'unsupported_mcp_selection' or 'Harness prepare failed: unsupported_mcp_selection' in lines:
        return 'unsupported_tools'
    if error.startswith(('configured URL/model selection is unavailable', 'model not allowed', 'unsupported model')):
        return 'model_unavailable'
    if error.startswith('spawn launcher did not finish readiness checks'):
        return 'check_graph'
    return 'check_settings'


@dataclass
class Receipt:
    epoch: str | None
    expiry: float
    parent: tuple[str, int] | None = None
    state: str = 'submitting'
    name: str | None = None
    status_until: float | None = None
    failure_reason: str | None = None
    failure_stage: str | None = None
    failure_text: str = ''
    full_access: bool = False

    def public(self):
        return {'state':self.state, **({'name':self.name} if self.name else {}),
                **({'consent_hint': 'Review startup questions in the conversation or Terminal.'} if self.full_access else {}),
                **({'failure_reason':self.failure_reason} if self.failure_reason else {}),
                **({'failure_stage':self.failure_stage} if self.failure_stage else {}),
                **({'failure_text':self.failure_text} if self.failure_text else {})}

    def failed(self, response):
        self.failure_reason = _failure_reason(response)
        self.failure_stage, self.failure_text = _failure_detail(response)
        if response.get('error_code') in ('checkout_changed', 'checkout_busy'):
            names = [s for s in response.get('owners', []) if _matches_name(s)]
            self.failure_stage = 'workspace'
            self.failure_text = ('New agents: ' + ', '.join(names) + '. Reopen Folder and choose Join.'
                                 if names else 'Worktree unavailable. Choose a folder again.')


class MobileSpawn:
    def __init__(self, catalog, launch, status, *, directories=None, search=None, capability=None,
                 clock=time.monotonic):
        self._fetch_catalog = catalog
        self._launch = launch
        self._status = status
        self._directories = directories
        self._search = search
        self._capability = capability
        self._epoch = None
        self._last_directory = None
        self._last_launch = 0
        self._clock = clock
        self._catalogs = OrderedDict()
        self._receipts = {}
        self._lock = threading.Lock()
        self._capability_lock = threading.Lock()

    def _set_epoch(self, epoch):
        with self._lock:
            if epoch != self._epoch:
                self._epoch = epoch
                self._catalogs.clear()
                self._last_directory = None
                self._last_launch = 0
                for receipt in self._receipts.values():
                    receipt.epoch = None

    def capability(self):
        # Serialize capability reads so an older response cannot restore a stale epoch.
        with self._capability_lock:
            try:
                result = self._capability()
            except SpawnError:
                self._set_epoch(None)
                raise
            self._set_epoch(result['epoch'])
            return result

    def revoke(self):
        with self._capability_lock:
            self._set_epoch(None)

    def _revalidate(self, epoch):
        if self._capability is not None and self.capability()['epoch'] != epoch:
            raise SpawnError('catalog_expired', 409)

    def _check_generation(self, epoch):
        if self._capability is not None and self._epoch != epoch:
            raise SpawnError('catalog_expired', 409)

    def _prune(self):
        now = self._clock()
        for token, catalog in list(self._catalogs.items()):
            if catalog.expiry <= now:
                del self._catalogs[token]
        for token, receipt in list(self._receipts.items()):
            if receipt.expiry <= now and receipt.state != 'submitting':
                del self._receipts[token]

    def _active_catalog(self, epoch, token):
        self._check_generation(epoch)
        catalog = self._catalogs.get(token)
        if catalog is None or catalog.epoch != epoch:
            raise SpawnError('catalog_expired', 409)
        return catalog

    def _scope(self, path):
        return _directory_scope(self._directories(path, 'scope'))[0]

    def _launch_scope(self, path):
        try:
            return self._scope(path) if self._directories is not None else path
        except (OSError, ValueError, TypeError):
            return None

    def catalog(self, epoch, *, configurable):
        source = self._fetch_catalog()
        models, directories = _catalog_choices(source)
        # Keep the original preset for launch-time revalidation and publish its canonical path.
        presets, preset_paths = [], []
        roots, home = [], None
        for item in directories:
            path = item['path']
            if self._directories is not None:
                path, roots, home = _directory_scope(self._directories(path, 'scope'))
            if path is not None:
                presets.append(item)
                preset_paths.append(path)
        if self._directories is not None and not presets:
            if not directories:
                _, roots, home = _directory_scope(self._directories(None, 'scope'))
            presets = [{'path': root, 'label': posixpath.basename(root) or root} for root in roots]
            preset_paths = roots
        browser = source.get('browser') or {}
        reason = (browser.get('ego') or {}).get('reason') or ''
        ego_profiles = None
        if any(key in browser for key in ('public_profile', 'login_profile_count', 'login_profiles')):
            login_count = browser.get('login_profile_count')
            if type(login_count) is not int or login_count < 0:
                logins = browser.get('login_profiles')
                login_count = len(logins) if isinstance(logins, list) else 0
            ego_profiles = {'public': bool(browser.get('public_profile')), 'login': login_count == 1,
                            'login_count': login_count}
        token = secrets.token_hex(16)
        with self._lock:
            last_path = self._last_directory
        try:
            if last_path is not None and self._scope(last_path) != last_path:
                last_path = None
        except (OSError, ValueError):
            last_path = None
        self._revalidate(epoch)
        with self._lock:
            self._check_generation(epoch)
            self._prune()
            if len(self._catalogs) >= CATALOG_LIMIT:
                self._catalogs.popitem(last=False)
            catalog = Catalog(self._clock() + CATALOG_TTL, epoch, configurable, models, presets, preset_paths, home,
                              ego_profiles=ego_profiles, worktree_picker=(
                                  configurable and source.get('worktree_picker') is True
                                  and source.get('runtime_mode') != 'fresh'))
            self._catalogs[token] = catalog
            last = None
            if last_path is not None and last_path == self._last_directory:
                last = catalog.register(last_path)
        return {
            'catalog':token,
            'configurable':configurable,
            'full_access': configurable,
            **({'worktree_picker': True} if catalog.worktree_picker else {}),
            **({'model_inventory': True} if source.get('model_inventory') is True else {}),
            'models':[{key:value for key, value in model.items()
                       if key in {'model','provider','provider_label','locality','default','harnesses',
                                  'fast_default','url_index','workspace_restricted','relayed','label','overflow','unloaded'}} for model in models],
            'directories':[
                {**item, 'path': path, **({'label': '~', 'home': True} if path == home else
                 {'label': path if item['label'] == item['path'] else item['label']})}
                for item, path in zip(presets, preset_paths)
            ],
            **({'folder_picker': True} if self._directories is not None and self._search is not None else {}),
            **({'last_directory': last} if last is not None else {}),
            'browser_ego_reason':reason if isinstance(reason, str) else '',
            **({'browser_ego_profiles': ego_profiles} if ego_profiles is not None else {}),
            **({'launch_choices': LAUNCH_CHOICES} if configurable else {}),
            **({'naming': naming} if configurable and (naming := _naming(source)) else {}),
        }

    def _worktrees(self, epoch, token, catalog, path, expected):
        if not expected or not catalog.worktree_picker:
            return {}
        data = self._directories(path, 'worktrees')
        if not data.get('choices'):
            return {}
        current, roots, _ = _directory_scope(data)
        if current != expected:
            raise SpawnError('folder_unavailable', 404)
        self._revalidate(epoch)
        with self._lock:
            self._active_catalog(epoch, token)
            rows = []
            for row in data['choices'][:DISCOVERED_DIRECTORY_LIMIT]:
                target = row['path']
                if not _directory_path(target) or not any(_within(target, root) for root in roots):
                    continue
                item = catalog.register(target)
                if item is None:
                    continue
                index = item['index']
                owners = [a['name'] + ':' + a['revision'] for a in row['people']]
                use = dict(repo=data['repo'], branch=row['branch'], sha=row['sha'], owners=owners, mode='use')
                offered = [use]
                if data.get('create') is True:
                    offered.append(dict(use, mode='create', owners=[]))
                    if target == data['source'] and data.get('tip'):
                        offered.append(dict(use, mode='create', owners=[], sha=data['tip'], branch=data['base']))
                catalog.checkouts[index] = offered
                rows.append(dict(row, index=index))
            return {k:data[k] for k in ('repo','source','base','tip','create','now','create_reason') if k in data} | {'choices':rows}

    def folders(self, epoch, token, index=None, *, query=None, validate_only=False, trees=False):
        with self._lock:
            self._prune()
            catalog = self._active_catalog(epoch, token)
            path = catalog.directory(index)['path'] if index is not None else None
        if validate_only:
            return {}
        if self._directories is None or query is not None and self._search is None:
            raise SpawnError('folders_unavailable', 503)

        expected = catalog.canonical_path(index) if index is not None else None

        if trees:
            return self._worktrees(epoch, token, catalog, path, expected)
        if query is not None:
            scope = self._scope(path)
            if scope is None or scope != expected:
                raise SpawnError('folder_unavailable', 404)
            result = self._search(query, scope)
            root, limit = scope, SEARCH_LIMIT
        else:
            result = self._directories(path, 'browse')
            current, roots, _ = _directory_scope(result)
            if index is not None and (current is None or current != expected):
                raise SpawnError('folder_unavailable', 404)
            root = max((root for root in roots if current is not None and _within(current, root)),
                       key=len, default=None)
            limit = BROWSE_LIMIT

        rows = result.get('dirs')
        if not isinstance(rows, list):
            raise SpawnError('folders_unavailable', 503)
        truncated = result.get('truncated') is True or len(rows) > limit
        self._revalidate(epoch)
        with self._lock:
            self._prune()
            self._active_catalog(epoch, token)
            entries = []
            response = {'directories': entries}
            if query is None:
                root_paths = roots[:ROOT_LIMIT]
                if root is not None and root not in root_paths:
                    root_paths[-1] = root
                root_entries = [catalog.register(item) for item in root_paths]
                folder = catalog.register(current) if current is not None else None
                crumbs = [folder] if folder is not None else []
                while crumbs and current != root and len(crumbs) < BREADCRUMB_LIMIT:
                    current = posixpath.dirname(current)
                    crumb = catalog.register(current)
                    if crumb is None:
                        break
                    crumbs.append(crumb)
                response.update(roots=[item for item in root_entries if item],
                                breadcrumbs=list(reversed(crumbs)))
                truncated |= len(roots) > ROOT_LIMIT or None in root_entries or root is not None and current != root
                truncated |= root is not None and folder is None
            for row in rows[:limit]:
                if not isinstance(row, dict):
                    continue
                target, label = row.get('path'), row.get('name')
                if root is None or not _directory_path(target) or not _within(target, root) or not _text(label, 255):
                    continue
                entry = catalog.register(target, label)
                if entry is None:
                    truncated = True
                else:
                    entries.append(entry)
            return {**response, 'truncated': truncated}

    def _remember(self, epoch, catalog_id, directory, accepted_at):
        try:
            if self._scope(directory['path']) != directory['path']:
                return
            self._revalidate(epoch)
            with self._lock:
                self._prune()
                self._active_catalog(epoch, catalog_id)
                if accepted_at >= self._last_launch:
                    self._last_directory = directory['path']
                    self._last_launch = accepted_at
        except (OSError, ValueError):
            pass

    def launch(self, epoch, value, *, parent=None, parent_id=None):
        identity = None
        if parent is not None:
            if type(parent_id) is not int or parent_id <= 0:
                raise SpawnError('invalid_launch', 400)
            identity = (parent, parent_id)
        full_access = 'access_mode' in value
        if full_access and (identity or value['access_mode'] != 'full'):
            raise SpawnError('invalid_launch', 400)
        child_fields = PEER_CHILD_FIELDS.intersection(value) if identity else set()
        if ('worktree' in child_fields and type(value['worktree']) is not bool
                or 'worktree_base' in child_fields and not isinstance(value['worktree_base'], str)
                or 'dsh_approval_mode' in child_fields and (
                    value.get('harness') != 'dsh' or not isinstance(value['dsh_approval_mode'], str))):
            raise SpawnError('invalid_launch', 400)
        if (set(value) - child_fields - {'checkout', 'speed', 'access_mode', 'browser', 'browser_mode', 'browser_auth', 'remember_directory', 'name'} != {'catalog','receipt','model','harness','directory','task','computer','effort','role'}
                or 'browser' in value and 'browser_mode' in value):
            raise SpawnError('invalid_launch', 400)
        browser = value.get('browser', False)
        mode = value.get('browser_mode')
        auth = value.get('browser_auth')
        name = value.get('name')
        # The same pattern as this machine's launch, so a name it would refuse never gets a receipt.
        if name is not None and (not isinstance(name, str) or not SPAWN_NAME.fullmatch(name)):
            raise SpawnError('invalid_launch', 400, NAME_REASON)
        if 'browser_mode' in value and mode not in BROWSER_MODES:
            raise SpawnError('invalid_launch', 400)
        if auth is not None and (mode != 'ego' or auth not in _BROWSER_AUTHS):
            raise SpawnError('invalid_launch', 400)
        receipt_id, catalog_id = value['receipt'], value['catalog']
        if (not isinstance(receipt_id, str) or not RECEIPT.fullmatch(receipt_id)
                or not isinstance(catalog_id, str) or not RECEIPT.fullmatch(catalog_id)):
            raise SpawnError('invalid_launch', 400)
        task = value['task']
        if (not isinstance(task, str) or not task.strip() or (identity is None and len(task) > MAX_TASK_CHARS)
                or any(ord(char) < 32 and char not in '\n\t\r' or ord(char) == 127 for char in task)):
            raise SpawnError('invalid_task', 400)
        model_index, dir_index = value['model'], value['directory']
        role, effort, computer = value['role'], value['effort'], value['computer']
        remember = value.get('remember_directory', False)
        if (not _text(value['harness'],96) or type(model_index) is not int or type(dir_index) is not int or type(remember) is not bool
                or (type(computer) is not bool and computer not in _COMPUTER_MODES) or type(browser) is not bool
                or (role != '' and not _text(role, 40)) or (effort is not None and not _text(effort, 32))):
            raise SpawnError('invalid_launch', 400)

        with self._lock:
            self._check_generation(epoch)
            self._prune()
            if previous := self._receipts.get(receipt_id):
                if previous.epoch != epoch or previous.parent != identity or previous.full_access != full_access:
                    raise SpawnError('launch_unavailable', 409)
                return previous.public()
            catalog = self._active_catalog(epoch, catalog_id)
            configurable = catalog.configurable
            if not 0 <= model_index < len(catalog.models):
                raise SpawnError('invalid_launch', 400)
            try:
                directory = catalog.directory(dir_index)
            except SpawnError:
                raise SpawnError('invalid_launch', 400) from None
            if 'checkout' in value and (identity or value['checkout'] not in catalog.checkouts.get(dir_index, ())):
                raise SpawnError('invalid_launch', 400, 'Choose a worktree again on the destination.')
            model = catalog.models[model_index]
            route = next((item for item in model['harnesses'] if item['id'] == value['harness']), None)
            if route is None:
                raise SpawnError('invalid_launch', 400, 'That harness is not offered for this model on this machine.')
            if (effort is None and route['effort_required']) or (effort is not None and effort not in route['efforts']):
                raise SpawnError('invalid_launch', 400, 'That effort is not offered for this model on this machine.')
            if 'speed' in value and (identity or not configurable or route['key'] != 'codex'
                                     or 'fast_default' not in model or value['speed'] not in ('standard', 'fast')):
                raise SpawnError('invalid_launch', 400)
            if full_access and not configurable:
                raise SpawnError('invalid_launch', 400, 'This machine does not support Full access.')
            if not configurable and (role or name or computer or browser or mode is not None):
                raise SpawnError('invalid_launch', 400,
                                 'This machine does not take a name, role or tools for a remote launch.')
            # The answer goes back to the form, before a receipt or a launch exists.
            if refusal := _refusal(model, route, computer, browser, mode, auth, catalog.ego_profiles):
                raise SpawnError('invalid_launch', 400, refusal)
            if len(self._receipts) >= RECEIPT_LIMIT:
                raise SpawnError('launch_unavailable', 503)
            receipt = Receipt(epoch, self._clock() + RECEIPT_TTL, parent=identity, full_access=full_access)
            self._receipts[receipt_id] = receipt

        remember = remember and self._directories is not None
        canonical = self._launch_scope(directory['path'])
        try:
            self._revalidate(epoch)
            # Capability verification can wait for I/O. Recheck the exact
            # path we will forward before admitting the launch.
            if (self._directories is not None and canonical is not None
                    and canonical == catalog.canonical_path(dir_index)):
                if self._launch_scope(canonical) != canonical:
                    canonical = None
                self._revalidate(epoch)
            with self._lock:
                self._prune()
                self._active_catalog(epoch, catalog_id)
        except SpawnError:
            with self._lock:
                del self._receipts[receipt_id]
            raise

        status_until = None
        failure = None
        try:
            if canonical is None or canonical != catalog.canonical_path(dir_index):
                raise SpawnError('folder_unavailable', 404)
            directory = {**directory, 'path': canonical}
            options = _options(model, route, directory, task.strip(), role.strip(),
                               effort or route['default_effort'], computer, browser, configurable,
                               browser_mode=mode, browser_auth=auth, name=name)
            if 'speed' in value:
                options['speed'] = value['speed']
            if 'checkout' in value:
                options['checkout'] = value['checkout']
            if full_access:
                options['access_mode'] = 'full'
            if parent is not None:
                # The dashboard validates the selected revision and native approval mode.
                options.update({key: value[key] for key in child_fields})
                options.pop('standalone')
                options['parent'] = parent
                options['parent_registration_id'] = parent_id
            result = self._launch(options)
            if result.get('ok') is False:
                state, name = 'failed', None
                failure = result
            elif result.get('ok') is True and _matches_name(result.get('child_name')):
                state, name = ('launching' if result.get('pending') is True else 'ready'), result['child_name']
                seconds = result.get('verdict_deadline_seconds')
                if type(seconds) is not int or not 0 < seconds <= 600:
                    seconds = 140
                status_until = self._clock() + seconds
            else:
                state, name = 'unknown', None
        except SpawnError as error:
            state, name, failure = 'failed', None, {'error_code': 'launch_directory', 'error': str(error)}
        except (ValueError, OSError, TypeError):
            state, name = 'unknown', None
        if remember and state in {'ready', 'launching'}:
            self._remember(epoch, catalog_id, directory, self._clock())
        with self._lock:
            receipt.state, receipt.name, receipt.status_until = state, name, status_until
            if failure is not None:
                receipt.failed(failure)
            return receipt.public()

    def status(self, epoch, receipt_id):
        if not RECEIPT.fullmatch(receipt_id):
            raise SpawnError('invalid_launch', 400)
        with self._lock:
            self._prune()
            receipt = self._receipts.get(receipt_id)
            if receipt is None or receipt.epoch != epoch:
                raise SpawnError('launch_unavailable', 404)
            name = receipt.name
            if receipt.state not in {'launching','unknown'} or name is None:
                return receipt.public()
        try:
            result = self._status(name)
        except (ValueError, OSError, TypeError):
            result = {}
        with self._lock:
            if receipt.epoch != epoch:
                raise SpawnError('launch_unavailable', 404)
            if receipt.state in {'launching','unknown'}:
                state = result.get('state')
                if result.get('ok') is True and result.get('name') == name and state in {'ready','failed'}:
                    receipt.state = state
                    if state == 'failed':
                        receipt.failed(result)
                elif receipt.status_until is not None and self._clock() >= receipt.status_until:
                    receipt.state = 'unknown'
            return receipt.public()
