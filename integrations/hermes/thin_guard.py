"""Native Hermes pre-tool adapter; decisions stay in the common product hooks.

This is the same mistake guard as the other clients, not a shell sandbox.
Loading this plugin is Hermes's responsibility; no separate launch preflight.
"""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
from threading import Lock
from typing import NamedTuple


class HookResult(NamedTuple):
    allowed: bool
    reason: str = ''

    def __bool__(self):
        return self.allowed


_decode_lock = Lock()
_decode_scope = None
_decode_requests = {}
_decode_expired_start = 0
_decode_limit = 256
_decode_finishes = frozenset({"stop", "tool_calls", "function_call", "end_turn", "tool_use", "stop_sequence"})


@lru_cache(maxsize=1)
def _decode_api():
    return runpy.run_path(str(Path(__file__).resolve().parents[2] / 'dashboard/decode_sidecar.py'))


def _decode_launch():
    value = os.environ.get('AGENTSTACK_DECODE_LAUNCH_ID', '')
    return value if re.fullmatch(r'[a-f0-9]{32}', value) else None


def _bind_decode(path, session_id, launch_id):
    global _decode_scope, _decode_expired_start
    with _decode_lock:
        scope = (path, session_id, launch_id)
        if scope != _decode_scope:
            _decode_requests.clear()
            _decode_expired_start = 0
            _decode_scope = scope


def _decode_key(session_id, api_request_id):
    if (_decode_scope is None or _decode_scope[1] != session_id
            or not isinstance(api_request_id, str)
            or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}', api_request_id) is None):
        return False
    try:
        from agent.delegation_context import is_delegated_child_context
        return not is_delegated_child_context()
    except Exception:
        return False


def _request_time(value):
    return type(value) in (int, float) and 0 < value <= 253402300799


def _remember_request(request, started_at, eligible):
    global _decode_expired_start
    _decode_requests[request] = (started_at, eligible)
    if len(_decode_requests) > _decode_limit:
        stamp, _ = _decode_requests.pop(next(iter(_decode_requests)))
        _decode_expired_start = max(_decode_expired_start, stamp)


def decode_before(*, session_id=None, api_request_id=None, started_at=None, retry_count=0, **_):
    with _decode_lock:
        if not _decode_key(session_id, api_request_id) or not _request_time(started_at):
            return
        previous = _decode_requests.get(api_request_id)
        if previous is not None:
            _remember_request(api_request_id, previous[0], False)
        else:
            eligible = type(retry_count) is int and retry_count == 0 and started_at > _decode_expired_start
            _remember_request(api_request_id, started_at, eligible)


def decode_error(*, session_id=None, api_request_id=None, started_at=None, **_):
    with _decode_lock:
        if _decode_key(session_id, api_request_id):
            previous = _decode_requests.get(api_request_id)
            stamp = previous[0] if previous is not None else started_at
            if _request_time(stamp):
                _remember_request(api_request_id, stamp, False)


def decode_after(*, session_id=None, api_request_id=None, started_at=None, ended_at=None,
                 api_duration=None, usage=None, finish_reason=None, partial=False, **_):
    with _decode_lock:
        if not _decode_key(session_id, api_request_id):
            return
        path, _, launch_id = _decode_scope
        previous = _decode_requests.get(api_request_id)
        if previous is None or not previous[1]:
            return
        _remember_request(api_request_id, previous[0], False)
        if (not _request_time(started_at) or started_at != previous[0]
                or not _request_time(ended_at) or not _request_time(api_duration)
                or not math.isclose(ended_at - started_at, api_duration, abs_tol=0.000001)
                or partial or not isinstance(finish_reason, str) or finish_reason not in _decode_finishes
                or not isinstance(usage, dict)):
            return
    try:
        api = _decode_api()

        def current(directory):
            receipt = api['read_private_json'](directory, path.name)
            return (receipt.get('harness') == 'hermes' and receipt.get('native_session_id') == session_id
                    and receipt.get('decode_launch_id') == launch_id)

        api['publish_request'](path.parent, session_id=session_id, launch_id=launch_id,
                               request_id=api_request_id, tokens=usage.get('output_tokens'),
                               seconds=api_duration, at=ended_at, estimated=False, fence=current)
    except Exception:
        # Telemetry must not change a Hermes response or expose observer input.
        pass


def _denial_reason(result):
    if result.returncode != 2:
        return ''
    # Accept the public hook reason schema; arbitrary stdout is not a reason.
    try:
        public = json.loads(result.stdout or '{}')
    except json.JSONDecodeError:
        public = None
    reason = public.get('reason') if isinstance(public, dict) else None
    if not isinstance(reason, str) or not reason.strip():
        specific = public.get('hookSpecificOutput') if isinstance(public, dict) else None
        reason = specific.get('permissionDecisionReason') if isinstance(specific, dict) else None
    if not isinstance(reason, str) or not reason.strip():
        reason = getattr(result, 'stderr', '') or ''
    # Diagnose the visible text, including errors decorated by a terminal.
    reason = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', reason)
    if re.search(r'(?m)^\s*(?:Traceback \(|File ".*", line \d+|\w*(?:Error|Exception):)|: line \d+:', reason):
        return ''
    # Like Claude's blocking hook stderr, this is intended for the caller.
    # Bound the message and remove terminal control sequences from tool output.
    return ''.join(char for char in reason.strip() if char.isprintable() or char in '\n\t')[:2000]


def payloads(tool_name, args, *, cwd, session_id=''):
    """Map native file edits, including both endpoints of a V4A move."""
    base = {'cwd': cwd, 'session_id': session_id}
    name = {'terminal': 'Bash', 'write_file': 'Write', 'patch': 'Edit',
            'read_file': 'Read'}.get(tool_name, tool_name)
    inputs = [dict(args)]
    if tool_name == 'patch' and args.get('mode') == 'patch':
        text = args.get('patch') or ''
        paths = re.findall(r'^\*\*\*\s*(?:Update|Add|Delete)\s+File:\s*(.+)$', text, re.M)
        for source, target in re.findall(r'^\*\*\*\s*Move\s+File:\s*(.+?)\s*->\s*(.+)$', text, re.M):
            paths.extend((source, target))
        if args.get('path'):
            paths.append(args['path'])
        inputs = [{'path': path.strip()} for path in dict.fromkeys(paths)]
    for item in inputs:
        # Resolve like Hermes's host file tools, without changing their arguments.
        if isinstance(item.get('path'), str):
            target = Path(item['path']).expanduser()
            item['file_path'] = str((Path(cwd) / target).resolve())
        yield {**base, 'tool_name': name, 'tool_input': item}


def _cwd(tool_name, args, task_id):
    # File tools follow Hermes's per-task terminal cwd, not necessarily os.getcwd.
    from tools.file_tools_paths import _resolve_base_dir
    cwd = str(_resolve_base_dir(task_id or 'default'))
    if tool_name == 'terminal' and args.get('workdir'):
        cwd = str((Path(cwd) / Path(args['workdir']).expanduser()).resolve())
    return cwd


def call_hook(name, payload):
    root = Path(os.environ['AGENTSTACK_HOME'])
    interpreter = sys.executable if name.endswith('.py') else '/bin/bash'
    result = subprocess.run([interpreter, str(root / 'hooks' / name)],
                            input=json.dumps(payload), text=True, capture_output=True,
                            cwd=payload['cwd'], timeout=60, errors='replace')
    if result.returncode == 0:
        # Only the common hook's public warning schema is visible. Raw stdout
        # and stderr are not forwarded for successful hooks.
        try:
            public = json.loads(getattr(result, 'stdout', '') or '{}')
        except json.JSONDecodeError:
            public = None
        if isinstance(public, dict) and isinstance(public.get('systemMessage'), str) and public['systemMessage']:
            print(public['systemMessage'], file=sys.stderr)
    return HookResult(result.returncode == 0, _denial_reason(result) if result.returncode else '')


def before(tool_name, args, session_id='', task_id='', **_):
    cwd = _cwd(tool_name, args, task_id)
    for payload in payloads(tool_name, args, cwd=cwd, session_id=session_id):
        checks = ['deny-llm-key-read.py']
        if payload['tool_name'] in ('Bash', 'Write', 'Edit'):
            checks.append('check-agent-registered.sh')
        if payload['tool_name'] in ('Write', 'Edit'):
            checks.append('check-file-reservation.sh')
        for name in checks:
            decision = call_hook(name, payload)
            if not decision:
                reason = getattr(decision, 'reason', '')
                return {'action': 'block', 'message': 'ORRERY hook denied: ' + name +
                        ('\n' + reason if reason else '')}
    return None


def after(tool_name, result, args=None, status=None, session_id='', task_id='', **_):
    # Hermes derives ok/error from the native result before emitting this hook.
    # Never pass tool output (which can contain credentials) to release hooks.
    if status != 'ok' or tool_name not in ('write_file', 'patch'):
        return
    args = args or {}
    cwd = _cwd(tool_name, args, task_id)
    for payload in payloads(tool_name, args, cwd=cwd, session_id=session_id):
        call_hook('release-file-reservation.sh', {**payload, 'tool_result': {'success': True}})


def _write_session_receipt(path, value):
    try:
        api = _decode_api()
    except FileNotFoundError:
        # An older core has no sidecar publisher to synchronize with.
        temporary = path.with_name(path.name + '.' + str(os.getpid()) + '.tmp')
        try:
            with temporary.open('w', encoding='utf-8') as handle:
                os.chmod(temporary, 0o600)
                json.dump(value, handle)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    else:
        api['write_launch_receipt'](path, value)


def session_started(session_id, **_):
    """Save only this CLI's event, never a delegated child or a shared MRU."""
    try:
        from agent.delegation_context import is_delegated_child_context
        if is_delegated_child_context() or not session_id:
            return
        path = Path(os.environ['AGENTSTACK_NATIVE_SESSION_FILE'])
        if os.environ.get('AGENTSTACK_RUNTIME_MODE') == 'fresh' and path.exists():
            saved = json.loads(path.read_text())
            intent = json.loads((path.parent.parent / 'intent.json').read_text())
            if intent.get('persistent') and saved.get('native_session_id') != session_id:
                # Let the shared hook request a restart before changing the old proof.
                call_hook('check-agent-registered.sh', dict(hook_event_name='SessionStart',
                    session_id=session_id, cwd=os.getcwd()))
                raise RuntimeError('FRESH_BOT_RESTART_REQUIRED')
        value = {'harness': 'hermes', 'native_session_id': session_id,
                 'created_at': datetime.now(timezone.utc).isoformat()}
        launch_id = _decode_launch()
        if launch_id:
            value['decode_launch_id'] = launch_id
        _write_session_receipt(path, value)
        if os.environ.get('AGENTSTACK_RUNTIME_MODE') == 'fresh' or 'AGENTSTACK_FRESH_CLIENT_CONTEXT' in os.environ:
            decision = call_hook('check-agent-registered.sh', dict(hook_event_name='SessionStart',
                session_id=session_id, cwd=os.getcwd()))
            if not decision:raise RuntimeError('FRESH_NATIVE_SESSION_UNAVAILABLE')
        if launch_id:
            _bind_decode(path, session_id, launch_id)
    except Exception:
        if os.environ.get('AGENTSTACK_RUNTIME_MODE') == 'fresh' or 'AGENTSTACK_FRESH_CLIENT_CONTEXT' in os.environ:
            raise RuntimeError('FRESH_NATIVE_SESSION_UNAVAILABLE') from None
        # Resume metadata is optional; failure must not prevent native startup.
        print('ORRERY could not save the native session reference', file=sys.stderr)


def register(ctx):
    ctx.register_hook('pre_tool_call', before)
    ctx.register_hook('post_tool_call', after)
    ctx.register_hook('on_session_start', session_started)
    if _decode_launch():
        ctx.register_hook('pre_api_request', decode_before)
        ctx.register_hook('api_request_error', decode_error)
        ctx.register_hook('post_api_request', decode_after)
