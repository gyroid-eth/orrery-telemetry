"""Read non-secret, provider-issued legacy dsh history receipts only.

The provider supplies its own location and descriptor identity after flushing.
This module never scans sessions, reads credentials or decompresses messages.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import runpy
import stat
from datetime import datetime
from functools import lru_cache, partial


@lru_cache(maxsize=1)
def _scope_matcher():
    library = Path(__file__).resolve().parents[1] / 'bin/lib/instance_scope.py'
    return runpy.run_path(str(library))['project_matches']


def same_registered_project(saved, expected, install=None):
    install = Path(install or os.environ.get('AGENTSTACK_HOME') or Path.home() / '.agentstack')
    if not os.path.lexists(install / 'connections/local.json'):
        return saved == expected
    try:
        return _scope_matcher()(saved, expected, install)
    except (OSError, ValueError):
        return False


def unbound(reason):
    return {'history_binding': 'unbound', 'history_binding_reason': reason.replace('_', ' '),
            'history_binding_reason_code': reason, 'transcript_path': None,
            'history_session_id': None, 'history_receipt_ts': None}


def _path(value):
    if not isinstance(value, str) or not value.startswith('/') or '\0' in value:
        raise ValueError('invalid_path')
    path = Path(value)
    if '..' in path.parts or str(path) != value:
        raise ValueError('invalid_path')
    return path


@contextmanager
def _directory(path, *, root_fd=None):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open("/", flags) if root_fd is None else root_fd
    try:
        parts = path.parts[1:] if root_fd is None else path.parts
        for part in parts:
            child = os.open(part, flags, dir_fd=directory)
            if directory != root_fd:
                os.close(directory)
            directory = child
        yield directory
    finally:
        if directory != root_fd:
            os.close(directory)


def _read_file(directory, name, metadata):
    descriptor = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("invalid_file")
        if not metadata:
            return info
        if info.st_size > 65536 or info.st_mode & 0o022:
            raise ValueError("invalid_receipt")
        content = os.read(descriptor, 65537)
        if len(content) > 65536:
            raise ValueError("invalid_receipt")
        value = json.loads(content)
        if not isinstance(value, dict):
            raise ValueError("invalid_receipt")
        return value
    finally:
        os.close(descriptor)


def _read(path, *, metadata=True):
    """No-follow walk and owned-file validation for a standalone read."""
    path = _path(str(path))
    with _directory(path.parent) as directory:
        return _read_file(directory, path.name, metadata)


def _read_at(runtime, root_fd, path, *, metadata=True):
    """Read a regular owned artifact under the verified runtime directory."""
    relative = path.relative_to(runtime)
    with _directory(relative.parent, root_fd=root_fd) as directory:
        return _read_file(directory, relative.name, metadata)


def binding(runtime_dir, name, registration, *, session_created=None):
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', name):
        return unbound('identity_mismatch')
    if not registration or registration.get('program') != 'dsh':
        return unbound('registration_missing')
    try:
        runtime = _path(str(runtime_dir))
        with _directory(runtime) as root_fd:
            return _binding(runtime, root_fd, name, registration, session_created)
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return unbound("receipt_unavailable")


def _binding(runtime, root_fd, name, registration, session_created):
    read = partial(_read_at, runtime, root_fd)
    index = runtime / 'dsh-history' / (name + '.json')
    launch = read(index)
    identity = dict(schema_version=1, provider='dsh', program='dsh', agent_name=name,
                    agent_id=registration['agent_id'])
    if (any(launch.get(k) != v for k, v in identity.items())
            or not same_registered_project(launch.get('project_key'), registration['project_key'])):
        return unbound('identity_mismatch')
    if type(launch.get('agent_id')) is not int or type(launch.get('schema_version')) is not int:
        return unbound('identity_mismatch')
    if not re.fullmatch(r'[a-f0-9]{32}', launch.get('launch_id', '')):
        return unbound('launch_mismatch')
    state = _path(launch['state_dir'])
    owned = runtime / 'child-agents' / (name + '.harness')
    if state.parent != owned or not re.fullmatch(r'[a-f0-9]{32}', state.name):
        return unbound('identity_mismatch')
    home = runtime / 'native/dsh' / name
    if launch.get('native_home') != str(home):
        return unbound('identity_mismatch')
    receipt = state / 'dsh-history.json'
    for suffix in ('lock', 'conflict'):
        try:
            (state / ('dsh-history-' + launch['launch_id'] + '.' + suffix)).lstat()
        except FileNotFoundError:
            continue
        return unbound('session_conflict')
    claim = read(receipt)
    if any(claim.get(k) != v for k, v in launch.items()):
        return unbound('launch_mismatch')
    if claim.get('conflicted') is not False:
        return unbound('session_conflict')
    timestamp = claim.get('created_at')
    receipt_time = datetime.fromisoformat(timestamp.replace('Z', '+00:00')) if isinstance(timestamp, str) else None
    if receipt_time is None or receipt_time.tzinfo is None:
        return unbound('invalid_receipt')
    session_id = claim.get('session_id')
    if not isinstance(session_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,255}', session_id):
        return unbound('session_mismatch')
    path = _path(claim['transcript_path'])
    # The location comes from the provider, never our workspace-key guess.
    # Constrain it to this child's home and exactly this native ID.
    if (path.parents[2] != home / 'sessions' or path.parent.name != session_id
            or not re.fullmatch(r'session(?:\.v[1-9][0-9]*)?\.jsonl(?:\.zstd)?', path.name)):
        return unbound('session_mismatch')
    info = read(path, metadata=False)
    if (type(claim.get('device')) is not int or type(claim.get('inode')) is not int
            or (info.st_dev, info.st_ino) != (claim['device'], claim['inode']) or not info.st_size):
        return unbound('artifact_changed')
    # Reopen the runtime path before publishing. The first descriptor may
    # still refer to an old directory after a concurrent rename or replacement.
    with _directory(runtime) as current_fd:
        if not os.path.samestat(os.fstat(root_fd), os.fstat(current_fd)):
            return unbound("launch_mismatch")
        if (_read_at(runtime, current_fd, index) != launch
                or _read_at(runtime, current_fd, receipt) != claim):
            return unbound("launch_mismatch")
    evidence = dict(history_session_id=session_id, history_receipt_ts=timestamp)
    if session_created and receipt_time.timestamp() < float(session_created):
        return dict(unbound('receipt_predates_session'), history_binding='stale', **evidence)
    return {'history_binding': 'bound', 'history_binding_reason': '',
            'history_binding_reason_code': 'bound', 'transcript_path': str(path),
            **evidence}
