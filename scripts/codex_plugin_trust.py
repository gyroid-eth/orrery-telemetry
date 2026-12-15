#!/usr/bin/env python3
"""Review plans and scoped hook trust through Codex's public app-server API.

No model/thread/login requests are made. The caller marks a reviewed plan
approved only after its existing human approval; plugin enablement is not consent.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import selectors
import re
import signal
import subprocess
import time


class TrustUnavailable(RuntimeError):
    pass


def payload_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob('*')):
        if any(part in {'__pycache__', '.pytest_cache', '.DS_Store'} for part in path.parts):
            continue
        if path.is_symlink():
            raise TrustUnavailable('plugin payload contains a symlink')
        if path.is_file():
            digest.update(str(path.relative_to(root)).encode() + b'\0')
            digest.update(str(path.stat().st_mode & 0o111).encode() + b'\0')
            digest.update(path.read_bytes())
    return digest.hexdigest()


def atomic_json(path: Path, value: dict) -> None:
    import tempfile
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class AppServer:
    def __init__(self, binary: str, home: Path, cwd: Path, timeout: float = 30,
                 *, argv=None, environment=None):
        self.deadline = time.monotonic() + timeout
        environment = dict(os.environ if environment is None else environment)
        environment['CODEX_HOME'] = str(home)
        self.selector = selectors.DefaultSelector()
        self.process = None
        try:
            self.process = subprocess.Popen(
                [binary, 'app-server'] if argv is None else argv, cwd=cwd, env=environment,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.selector.register(self.process.stdout, selectors.EVENT_READ)
        except BaseException:
            try:
                self.close()
            except BaseException:
                pass  # Preserve the constructor failure after attempting cleanup.
            raise
        self.buffer = b''
        self.request_id = 0

    def __enter__(self):
        try:
            self.request('initialize', {'clientInfo': {'name': 'orrery_installer', 'version': '1'},
                                        'capabilities': {'experimentalApi': True}})
            self.send({'method': 'initialized'})
            return self
        except BaseException:
            self.close()
            raise

    def send(self, value):
        try:
            self.process.stdin.write((json.dumps(value) + '\n').encode())
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise TrustUnavailable('app-server transport closed') from exc

    def request(self, method, params):
        self.request_id += 1
        expected = self.request_id
        self.send({'id': expected, 'method': method, 'params': params})
        while time.monotonic() < self.deadline:
            while b'\n' in self.buffer:
                line, self.buffer = self.buffer.split(b'\n', 1)
                try:
                    response = json.loads(line)
                except ValueError as exc:
                    raise TrustUnavailable('invalid app-server JSON') from exc
                if response.get('id') != expected:
                    continue
                if 'error' in response:
                    raise TrustUnavailable(f'{method} rejected')
                if not isinstance(response.get('result'), dict):
                    raise TrustUnavailable(f'{method} returned invalid result')
                return response['result']
            if self.selector.select(min(.2, max(0, self.deadline-time.monotonic()))):
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk:
                    raise TrustUnavailable('app-server exited before response')
                self.buffer += chunk
                if len(self.buffer) > 4 * 1024 * 1024:
                    raise TrustUnavailable('app-server response too large')
            elif self.process.poll() is not None:
                raise TrustUnavailable('app-server exited before response')
        raise TrustUnavailable('app-server timeout')

    def close(self):
        try:
            self.selector.close()
        finally:
            # Selector failure must not skip child/pipe cleanup.
            if self.process is not None:
                try:
                    if self.process.poll() is None:
                        os.killpg(self.process.pid, signal.SIGTERM)
                        try:
                            self.process.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            os.killpg(self.process.pid, signal.SIGKILL)
                            self.process.wait(timeout=2)
                finally:
                    try:
                        self.process.stdin.close()
                    finally:
                        self.process.stdout.close()

    def __exit__(self, *args):
        self.close()


def plugin_hooks(server, cwd: Path, plugin_id: str | None) -> list[dict]:
    result = server.request('hooks/list', {'cwds': [str(cwd)]})
    entries = [item for item in result.get('data', []) if item.get('cwd') == str(cwd)]
    if len(entries) != 1 or entries[0].get('errors'):
        raise TrustUnavailable('hook discovery is incomplete')
    hooks = entries[0].get('hooks')
    if not isinstance(hooks, list) or any(not isinstance(h, dict) for h in hooks):
        raise TrustUnavailable('invalid hook discovery result')
    if plugin_id is None:
        return [h for h in hooks if isinstance(h.get('pluginId'), str)
                and h['pluginId'].startswith('agentstack-codex-app@')]
    return [h for h in hooks if h.get('pluginId') == plugin_id]


def cached_hook_root(home: Path, plugin_id: str, hooks: list[dict]) -> Path:
    """Find the selected cache version from this home and this RPC response."""
    plugin, _, marketplace = plugin_id.partition('@')
    if not re.fullmatch(r'agentstack-codex-app@[a-z0-9-]+', plugin_id) or not hooks:
        raise TrustUnavailable('installed plugin hooks are unavailable')
    value = hooks[0].get('sourcePath')
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise TrustUnavailable('plugin hook source is unavailable')
    source = Path(value).resolve(strict=True)
    root = source.parent.parent
    # The generated child HOME inherits plugins through a symlink. Resolve
    # that cache once, but keep the marketplace and plugin boundaries exact.
    cache = (home / 'plugins/cache').resolve(strict=True)
    if source != root / 'hooks/hooks.json' or root.parent != cache / marketplace / plugin:
        raise TrustUnavailable('plugin hooks are outside the selected home cache')
    return root


def check_hook_approval(binary: str, home: Path, cwd: Path, plugin_id: str | None,
                        plugin_root: Path | None = None) -> int:
    """Return 20 review required, 21 unverifiable, 22 absent, 23 disabled."""
    import tomllib
    try:
        if plugin_id is None:
            try:
                config = tomllib.loads((home / 'config.toml').read_text(encoding='utf-8'))
            except FileNotFoundError:
                print('ORRERY Codex plugin is not installed in this Codex home.')
                return 22
            found = {key: plugin for key, plugin in config.get('plugins', {}).items()
                     if key.startswith('agentstack-codex-app@') and isinstance(plugin, dict)}
            if not found:
                print('ORRERY Codex plugin is not installed in this Codex home.')
                return 22
            required = {key for key, plugin in found.items()
                        if plugin.get('enabled', True) is not False}
            if not required:
                print('ORRERY Codex plugin is disabled in this Codex home.')
                return 23
        else:
            required = {plugin_id}
        home, cwd = home.resolve(), cwd.resolve()
        with AppServer(binary, home, cwd, timeout=5) as server:
            reported = plugin_hooks(server, cwd, plugin_id)
        verify_payload = plugin_root is not None or plugin_id is None
        if not verify_payload:
            hooks = [hook for hook in reported if hook.get('source') == 'plugin']
        else:
            hooks = []
            for selected in sorted(required):
                rows = [hook for hook in reported if hook.get('pluginId') == selected]
                root = plugin_root.resolve() if plugin_root is not None else cached_hook_root(home, selected, rows)
                hooks.extend(scoped_hook_rows(rows, selected, root))
        states = [hook.get('trustStatus') for hook in hooks]
        if any(state in ('untrusted', 'modified') for state in states):
            print('ORRERY Codex hooks need review. Open Codex /hooks and review and approve the current hooks.')
            return 20
        enabled = not verify_payload or all(hook.get('enabled') is True for hook in hooks)
        if enabled and {hook['pluginId'] for hook in hooks} == required and all(state == 'trusted' for state in states):
            print('Current ORRERY Codex hook approval verified.')
            return 0
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        pass
    print('Current ORRERY Codex hook approval could not be verified. Check Codex /hooks.')
    return 21


def scoped_hooks(server, cwd: Path, plugin_id: str, root: Path):
    return scoped_hook_rows(plugin_hooks(server, cwd, plugin_id), plugin_id, root)


def scoped_hook_rows(hooks: list[dict], plugin_id: str, root: Path):
    """Validate every installed hook in a single hooks/list snapshot."""
    if not re.fullmatch(r'agentstack-codex-app@[a-z0-9-]+', plugin_id):
        raise TrustUnavailable('plugin is not owned by ORRERY')
    manifest = json.loads((root/'.codex-plugin/plugin.json').read_text())
    if manifest.get('name') != 'agentstack-codex-app':
        raise TrustUnavailable('plugin manifest ownership mismatch')
    definition = json.loads((root/'hooks/hooks.json').read_text())['hooks']
    expected = {''.join(c for c in event.lower() if c.isalnum()):
                    [(group.get('matcher'), handler) for group in groups for handler in group['hooks']]
                for event, groups in definition.items()}
    if len(hooks) != sum(len(handlers) for handlers in expected.values()):
        raise TrustUnavailable('expected plugin hooks are missing or duplicated')
    seen = set()
    keys = set()
    for hook in hooks:
        event = ''.join(c for c in hook.get('eventName', '').lower() if c.isalnum())
        if event not in expected:
            raise TrustUnavailable('unexpected plugin hook event')
        key = hook.get('key')
        if key in keys or not isinstance(key, str):
            raise TrustUnavailable('hook key is duplicated or unavailable')
        keys.add(key)
        source = Path(hook.get('sourcePath', '')).resolve()
        if source != (root/'hooks/hooks.json').resolve() or hook.get('isManaged'):
            raise TrustUnavailable('hook ownership mismatch')
        if hook.get('source') != 'plugin' or not hook.get('key') or not hook.get('currentHash'):
            raise TrustUnavailable('hook identity unavailable')
        handler = hook.get('handler') or {'type': hook.get('handlerType'),
                                          'command': hook.get('command'),
                                          'async': hook.get('async', False)}
        candidates = []
        for index, (matcher, configured) in enumerate(expected[event]):
            allowed_commands = {configured['command'], configured['command'].replace('$PLUGIN_ROOT', str(root))}
            if (hook.get('matcher') == matcher and handler.get('command') in allowed_commands
                    and handler.get('type') == 'command'
                    and handler.get('async', False) == configured.get('async', False)):
                candidates.append(index)
        if (len(candidates) != 1 or not isinstance(hook.get('timeoutSec'), int)
                or hook['timeoutSec'] <= 0):
            raise TrustUnavailable('hook definition mismatch')
        declared_hook = (event, candidates[0])
        if declared_hook in seen:
            raise TrustUnavailable('expected plugin hooks are missing or duplicated')
        seen.add(declared_hook)
    return sorted(hooks, key=lambda h: h['key'])


def identity(hook):
    return {k: v for k, v in hook.items() if k not in {'enabled', 'trustStatus', 'displayOrder'}}


def capture_plan(binary: str, home: Path, cwd: Path, root: Path, plugin_id: str):
    with AppServer(binary, home, cwd) as server:
        hooks = scoped_hooks(server, cwd, plugin_id, root)
    return {'schema_version': 1, 'approved': False, 'enable_hooks': True,
            'codex_binary': binary, 'shared_codex_home': str(home), 'cwd': str(cwd),
            'plugin_id': plugin_id, 'plugin_root': str(root),
            'payload_digest': payload_digest(root),
            'declared_hooks': json.loads((root/'hooks/hooks.json').read_text()),
            'hooks': [identity(h) for h in hooks]}


def apply_trust(plan: dict):
    if plan.get('schema_version') != 1 or plan.get('approved') is not True or plan.get('enable_hooks') is not True:
        raise TrustUnavailable('reviewed hook approval is required')
    home, cwd, root = (Path(plan[k]).resolve() for k in ('shared_codex_home', 'cwd', 'plugin_root'))
    if (not home.is_absolute() or payload_digest(root) != plan['payload_digest']
            or json.loads((root/'hooks/hooks.json').read_text()) != plan.get('declared_hooks')):
        raise TrustUnavailable('approved plugin payload changed')
    with AppServer(plan['codex_binary'], home, cwd) as server:
        hooks = scoped_hooks(server, cwd, plan['plugin_id'], root)
        if [identity(h) for h in hooks] != plan.get('hooks'):
            raise TrustUnavailable('reviewed hook definitions changed')
        config = server.request('config/read', {'includeLayers': True, 'cwd': str(cwd)})
        users = [layer for layer in config.get('layers', []) if layer.get('name', {}).get('type') == 'user']
        if len(users) != 1 or not users[0].get('version'):
            raise TrustUnavailable('user config version unavailable')
        edits = {h['key']: {'trusted_hash': h['currentHash'], 'enabled': True} for h in hooks}
        if payload_digest(root) != plan['payload_digest']:
            raise TrustUnavailable('approved plugin payload changed')
        server.request('config/batchWrite', {'edits': [{'keyPath': 'hooks.state', 'value': edits, 'mergeStrategy': 'upsert'}],
                       'expectedVersion': users[0]['version'], 'reloadUserConfig': True})
        if payload_digest(root) != plan['payload_digest']:
            raise TrustUnavailable('approved plugin payload changed during trust write')
        verified = scoped_hooks(server, cwd, plan['plugin_id'], root)
        if [identity(h) for h in verified] != plan['hooks'] or any(
                h.get('trustStatus') != 'trusted' or h.get('enabled') is not True for h in verified):
            raise TrustUnavailable('hook trust was not observed after write')
    return {'schema_version': 1, 'hook_trust': 'observed_current', 'history': 'unobserved',
            'plugin_id': plan['plugin_id'], 'shared_codex_home': str(home), 'hook_count': len(hooks)}


def _persisted_trust_state(current_hash: str) -> dict:
    """Codex persists a composite hook/content hash as two separate fields."""
    if not isinstance(current_hash, str):
        raise TrustUnavailable('invalid reviewed hook hash')
    parts = current_hash.split('/')
    if len(parts) not in (1, 2) or any(
        re.fullmatch(r'sha256:[0-9a-f]{64}', part) is None for part in parts
    ):
        raise TrustUnavailable('invalid reviewed hook hash')
    state = {'trusted_hash': parts[0], 'enabled': True}
    if len(parts) == 2:
        state['trusted_content_hash'] = parts[1]
    return state


def verify_approved_plan(plan: dict) -> None:
    """Read-only verification of the approved placement and persisted trust.

    apply_trust performs native discovery. Launch checks its immutable inputs
    and native config; it neither installs nor approves a hook.
    """
    import stat
    import tomllib
    if plan.get('schema_version') != 1 or plan.get('approved') is not True or plan.get('enable_hooks') is not True:
        raise TrustUnavailable('reviewed hook approval is required')
    home, root = Path(plan['shared_codex_home']), Path(plan['plugin_root'])
    if not root.is_absolute() or not root.is_relative_to(home) or home.is_symlink():
        raise TrustUnavailable('plugin placement escaped provider home')
    current=root
    while current!=home:
        if current.is_symlink():raise TrustUnavailable('plugin placement contains a symlink')
        current=current.parent
    config_path=home/'config.toml'
    info=config_path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_nlink!=1 or info.st_mode&0o077:
        raise TrustUnavailable('native trust config is not private')
    if payload_digest(root) != plan['payload_digest'] or json.loads((root/'hooks/hooks.json').read_text()) != plan['declared_hooks']:
        raise TrustUnavailable('approved plugin payload changed')
    config = tomllib.loads(config_path.read_text())
    plugin_id=plan.get('plugin_id')
    if not isinstance(plugin_id,str) or not re.fullmatch(r'agentstack-codex-app@[a-z0-9-]+',plugin_id) or config.get('plugins',{}).get(plugin_id,{}).get('enabled') is not True:
        raise TrustUnavailable('approved plugin is not enabled')
    state = config.get('hooks', {}).get('state', {})
    if not plan.get('hooks') or any(
        state.get(h['key']) != _persisted_trust_state(h['currentHash'])
        or state[h['key']].get('enabled') is not True for h in plan['hooks']
    ):
        raise TrustUnavailable('approved hook trust is not present')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='operation', required=True)
    plan = sub.add_parser('plan')
    for name in ('codex-binary', 'shared-codex-home', 'cwd', 'plugin-root', 'plugin-id', 'output'):
        plan.add_argument('--'+name, required=True)
    apply = sub.add_parser('apply')
    apply.add_argument('--approved-plan', required=True)
    apply.add_argument('--receipt', required=True)
    for name in ('shared-codex-home', 'codex-binary', 'plugin-id'):
        apply.add_argument('--'+name, required=True)
    check = sub.add_parser('check', help='observe current approval without writing trust')
    check.add_argument('--codex-binary', required=True)
    check.add_argument('--shared-codex-home', required=True, type=Path)
    check.add_argument('--cwd', required=True, type=Path)
    check.add_argument('--plugin-id')
    check.add_argument('--plugin-root', type=Path, help='verify all hooks in the selected plugin payload')
    args = parser.parse_args()
    if args.operation == 'check':
        if args.plugin_root is not None and args.plugin_id is None:
            parser.error('--plugin-root requires --plugin-id')
        return check_hook_approval(args.codex_binary, args.shared_codex_home, args.cwd, args.plugin_id, args.plugin_root)
    try:
        if args.operation == 'plan':
            atomic_json(Path(args.output), capture_plan(args.codex_binary, Path(args.shared_codex_home).resolve(),
                        Path(args.cwd).resolve(), Path(args.plugin_root).resolve(), args.plugin_id))
            return 0
        reviewed = json.loads(Path(args.approved_plan).read_text())
        if (reviewed.get('shared_codex_home') != str(Path(args.shared_codex_home).resolve())
                or reviewed.get('codex_binary') != args.codex_binary
                or reviewed.get('plugin_id') != args.plugin_id):
            raise TrustUnavailable('approved plan target differs from the installer')
        receipt = apply_trust(reviewed)
    except (TrustUnavailable, OSError, ValueError, KeyError, TypeError) as exc:
        if args.operation == 'plan':
            print('Hook discovery unavailable; use /hooks to review ORRERY hooks.')
            return 1
        receipt = {'schema_version': 1, 'hook_trust': 'needs_review', 'history': 'unobserved',
                   'reason': str(exc) if isinstance(exc, TrustUnavailable) else 'invalid plan or unavailable payload'}
    atomic_json(Path(args.receipt), receipt)
    print(json.dumps(receipt, sort_keys=True))
    if receipt['hook_trust'] != 'observed_current':
        print('Open /hooks and review ORRERY hooks, then start a new Codex process.')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
