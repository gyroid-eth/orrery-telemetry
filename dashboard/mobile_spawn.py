"""Mobile launch choices and receipts for the existing dashboard launcher."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import re
import secrets
import threading
import time

try:
    from dashboard.mobile_input import NAME
    from dashboard import spawn_failure
except ModuleNotFoundError:
    from mobile_input import NAME
    import spawn_failure


RECEIPT = re.compile(r'[a-f0-9]{32}\Z')
MAX_TASK_CHARS = 4000
CATALOG_TTL = 300
RECEIPT_TTL = 1800
CATALOG_LIMIT = 24
RECEIPT_LIMIT = 128


class SpawnError(ValueError):
    def __init__(self, code, status):
        super().__init__(code)
        self.status = status


def _text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit
            and all(ord(char) >= 32 and ord(char) != 127 for char in value))


def _matches_name(value):
    return isinstance(value, str) and NAME.fullmatch(value) is not None


def _harness_key(value):
    key = value.strip().lower().rsplit('/', 1)[-1]
    return {'claude':'claude-code', 'claudecode':'claude-code',
            'codex-cli':'codex', 'dsh-tui':'dsh'}.get(key, key)


_NATIVE_HARNESSES = {'dsh', 'hermes'}
_TOOLS_HARNESSES = {'claude-code', 'codex'} | _NATIVE_HARNESSES
_BROWSER_MODES = ('off', 'temporary', 'personal', 'ego')
_BROWSER_AUTHS = ('public', 'login')
_COMPUTER_MODES = ('off', 'view', 'control')


def _effort_policy(provider, model, harness):
    fallback = model.get('effort_default', provider.get('effort_default'))
    # A key that is present but null is "unreported", not "no levels": fall
    # through to the model, then to the connection's declared list.
    levels = harness.get('efforts') if 'efforts' in harness else None
    if levels is not None:
        fallback = harness.get('default_effort')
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


def _catalog_choices(value):
    if not isinstance(value.get('providers'), list) or not isinstance(value.get('dirs'), list):
        raise SpawnError('catalog_unavailable', 503)
    models = []
    browser_modes = value.get('browser_modes')
    personal_browser_status = value.get('personal_browser_status')
    computer_modes = value.get('computer_modes')
    managed_screen = value.get('computer_use_transport') == 'orrery-screen'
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
        for model in options:
            if not isinstance(model, dict) or not _text(model.get('id'), 256):
                continue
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
                    routes[-1]['browser_modes'] = [mode for mode in _BROWSER_MODES
                                                    if isinstance(modes, list) and mode in modes]
                if isinstance(personal_browser_status, dict):
                    status = personal_browser_status.get(key)
                    if isinstance(status, dict) and _text(status.get('reason'), 240):
                        routes[-1]['personal_browser_status'] = {
                            'reason': status['reason'], 'unavailable': status.get('unavailable') is True,
                        }
                if isinstance(computer_modes, list):
                    routes[-1]['computer_modes'] = [mode for mode in _COMPUTER_MODES if mode in computer_modes]
                if managed_screen:
                    routes[-1]['computer_use_transport'] = 'orrery-screen'
                    reason = value.get('computer_use_reason')
                    if value.get('computer_use') is not True:
                        routes[-1]['computer_use_reason'] = reason if _text(reason, 160) else 'Computer use is unavailable.'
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
            models.append({'provider': provider_id, 'provider_label': label,
                           **({'locality': 'local'} if locality == 'local' else {}),
                           **({'workspace_restricted': True} if provider.get('workspace_restricted') is True else {}),
                           **({'relayed': True} if provider.get('relayed') is True else {}),
                           'model': model['id'], 'default': model.get('default') is True,
                           'harnesses': routes, 'url_index': index, 'url_key': url_key})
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


def _options(model, route, directory, task, role, effort, computer, browser, configurable, *, browser_mode=None, browser_auth=None):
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
    elif model.get('relayed') and not computer:
        tools['screen_off'] = True
    if browser_mode is not None:
        tools['browser_mode'] = browser_mode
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

    Only the record's code, integers and fixed names are used; an older
    Telemetry without the record is mapped from its error by fixed patterns.
    Launcher text never reaches the phone.
    """
    result = response.get('result')
    if isinstance(result, dict):
        response = {**response, **result}
    record = spawn_failure.public(response.get('failure'), legacy_result=response)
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
    error = response.get('error')
    error = error if isinstance(error, str) else ''
    detail = response.get('detail')
    lines = detail.splitlines() if isinstance(detail, str) else []
    if error == 'unsupported_mcp_selection' or 'Harness prepare failed: unsupported_mcp_selection' in lines:
        return 'unsupported_tools'
    if error.startswith(('My Chrome requires ', 'Install Node.js to use Chrome DevTools')):
        return 'browser_setup'
    if any(line.startswith('child_resume: tools.browser for a Codex child needs ') for line in [error, *lines]):
        return 'browser_setup'
    if error.startswith(('configured URL/model selection is unavailable', 'model not allowed', 'unsupported model')):
        return 'model_unavailable'
    if error.startswith(('dir must ', 'dir does not exist:', 'working directory ', 'work_dir ')):
        return 'launch_directory'
    if error.startswith('spawn launcher did not finish readiness checks'):
        return 'check_graph'
    return 'check_settings'


@dataclass
class Receipt:
    epoch: str
    expiry: float
    state: str = 'submitting'
    name: str | None = None
    status_until: float | None = None
    failure_reason: str | None = None
    failure_stage: str | None = None
    failure_text: str = ''

    def public(self):
        return {'state':self.state, **({'name':self.name} if self.name else {}),
                **({'failure_reason':self.failure_reason} if self.failure_reason else {}),
                **({'failure_stage':self.failure_stage} if self.failure_stage else {}),
                **({'failure_text':self.failure_text} if self.failure_text else {})}

    def failed(self, response):
        self.failure_reason = _failure_reason(response)
        self.failure_stage, self.failure_text = _failure_detail(response)


class MobileSpawn:
    def __init__(self, catalog, launch, status, *, clock=time.monotonic):
        self._fetch_catalog = catalog
        self._launch = launch
        self._status = status
        self._clock = clock
        self._catalogs = OrderedDict()
        self._receipts = {}
        self._lock = threading.Lock()

    def _prune(self):
        now = self._clock()
        for token, (expiry, *_) in list(self._catalogs.items()):
            if expiry <= now:
                del self._catalogs[token]
        for token, receipt in list(self._receipts.items()):
            if receipt.expiry <= now and receipt.state != 'submitting':
                del self._receipts[token]

    def catalog(self, epoch, *, configurable):
        source = self._fetch_catalog()
        models, directories = _catalog_choices(source)
        reason = ((source.get('browser') or {}).get('ego') or {}).get('reason') or ''
        token = secrets.token_hex(16)
        with self._lock:
            self._prune()
            if len(self._catalogs) >= CATALOG_LIMIT:
                self._catalogs.popitem(last=False)
            self._catalogs[token] = (self._clock() + CATALOG_TTL, epoch, configurable, models, directories)
        return {
            'catalog':token,
            'configurable':configurable,
            'models':[{key:value for key, value in model.items()
                       if key in {'model','provider','provider_label','locality','default','harnesses',
                                  'url_index','workspace_restricted','relayed'}} for model in models],
            'directories':directories,
            'browser_ego_reason':reason if isinstance(reason, str) else '',
        }

    def launch(self, epoch, value):
        if (set(value) - {'browser', 'browser_mode', 'browser_auth'} != {'catalog','receipt','model','harness','directory','task','computer','effort','role'}
                or 'browser' in value and 'browser_mode' in value):
            raise SpawnError('invalid_launch', 400)
        browser = value.get('browser', False)
        mode = value.get('browser_mode')
        auth = value.get('browser_auth')
        if 'browser_mode' in value and mode not in _BROWSER_MODES:
            raise SpawnError('invalid_launch', 400)
        if auth is not None and (mode != 'ego' or auth not in _BROWSER_AUTHS):
            raise SpawnError('invalid_launch', 400)
        receipt_id, catalog_id = value['receipt'], value['catalog']
        if (not isinstance(receipt_id, str) or not RECEIPT.fullmatch(receipt_id)
                or not isinstance(catalog_id, str) or not RECEIPT.fullmatch(catalog_id)):
            raise SpawnError('invalid_launch', 400)
        task = value['task']
        if (not isinstance(task, str) or not task.strip() or len(task) > MAX_TASK_CHARS
                or any(ord(char) < 32 and char not in '\n\t\r' or ord(char) == 127 for char in task)):
            raise SpawnError('invalid_task', 400)
        model_index, dir_index = value['model'], value['directory']
        role, effort, computer = value['role'], value['effort'], value['computer']
        if (not _text(value['harness'],96) or type(model_index) is not int or type(dir_index) is not int
                or (type(computer) is not bool and computer not in _COMPUTER_MODES) or type(browser) is not bool
                or (role != '' and not _text(role, 40)) or (effort is not None and not _text(effort, 32))):
            raise SpawnError('invalid_launch', 400)

        with self._lock:
            self._prune()
            if previous := self._receipts.get(receipt_id):
                if previous.epoch != epoch:
                    raise SpawnError('launch_unavailable', 409)
                return previous.public()
            catalog = self._catalogs.get(catalog_id)
            if catalog is None or catalog[1] != epoch:
                raise SpawnError('catalog_expired', 409)
            _, _, configurable, models, directories = catalog
            if not 0 <= model_index < len(models) or not 0 <= dir_index < len(directories):
                raise SpawnError('invalid_launch', 400)
            model, directory = models[model_index], directories[dir_index]
            route = next((item for item in model['harnesses'] if item['id'] == value['harness']), None)
            if (route is None or route.get('launch_blocked') or (effort is None and route['effort_required'])
                    or (effort is not None and effort not in route['efforts'])
                    or (route['key'] == 'antigravity' and (computer is True or browser))
                    or (route.get('computer_use_reason') and (computer is True or computer in ('view', 'control')))
                    or (type(computer) is not bool and computer not in route.get('computer_modes', ()))
                    or (mode is not None and mode not in route.get('browser_modes', ()))
                    or (not configurable and (role or computer or browser or mode is not None))):
                raise SpawnError('invalid_launch', 400)
            if len(self._receipts) >= RECEIPT_LIMIT:
                raise SpawnError('launch_unavailable', 503)
            receipt = Receipt(epoch, self._clock() + RECEIPT_TTL)
            self._receipts[receipt_id] = receipt

        status_until = None
        failure = None
        try:
            result = self._launch(_options(model, route, directory, task.strip(), role.strip(),
                                           effort or route['default_effort'],
                                           computer, browser, configurable, browser_mode=mode,
                                           browser_auth=auth))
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
        except (ValueError, OSError, TypeError):
            state, name = 'unknown', None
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
            if receipt.state in {'launching','unknown'}:
                state = result.get('state')
                if result.get('ok') is True and result.get('name') == name and state in {'ready','failed'}:
                    receipt.state = state
                    if state == 'failed':
                        receipt.failed(result)
                elif receipt.status_until is not None and self._clock() >= receipt.status_until:
                    receipt.state = 'unknown'
            return receipt.public()
