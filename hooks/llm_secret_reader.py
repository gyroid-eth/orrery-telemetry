"""非秘密参照から選択した資格だけを読む内部入口。設定や鍵を書き込まない。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys

SECRET_TOOL = '/usr/bin/secret-tool'
SECURITY_TOOL = '/usr/bin/security'
BUSCTL = '/usr/bin/busctl'
CONTEXT_KEYS = ('DBUS_SESSION_BUS_ADDRESS', 'XDG_RUNTIME_DIR')
CONNECTIONS = runpy.run_path(str(Path(__file__).with_name('native_connections.py')))
REASONS = {'invalid_credential_ref', 'credential_reference_conflict',
           'unsupported_credential_store', 'credential_reader_unavailable',
           'credential_unavailable', 'credential_item_missing',
           'credential_timeout'}
LOCKED_MESSAGE = (
    'The ORRERY keyring is locked. In Ubuntu, open Passwords and Keys, '
    'right-click the ORRERY keyring and choose Unlock, then try again.'
)
DEFAULT_COLLECTION_WARNING = (
    'Warning: the Secret Service has no default collection (ReadAlias is "/"). '
    'Existing keyring items can still be read. When saving a new item, pass the '
    "collection's object path with --collection; otherwise it has no persistent "
    'destination.'
)
_SEARCH_REPLY = re.compile(
    r'aoao\s+(\d+)((?:\s+"?/[^"\s]+"?)*)\s+(\d+)((?:\s+"?/[^"\s]+"?)*)\s*'
)


def validate_ref(ref):
    if isinstance(ref, dict) and ref.get('store') == 'keychain':
        if (set(ref) != {'store', 'service', 'account'} or not all(
                isinstance(ref[k], str) and 0 < len(ref[k]) <= 256 and not ref[k].startswith('-')
                and not any(ord(c) < 32 or ord(c) == 127 for c in ref[k]) for k in ('service', 'account'))):
            raise ValueError('invalid_credential_ref')
        return ref
    if (not isinstance(ref, dict) or set(ref) != {'store', 'attributes'}
            or ref.get('store') != 'secret-service'):
        raise ValueError('invalid_credential_ref')
    attributes = ref['attributes']
    if (not isinstance(attributes, dict) or not 1 <= len(attributes) <= 16
            or not all(isinstance(v, str) and 0 < len(v) <= 256
                       and not any(ord(c) < 32 or ord(c) == 127 for c in v)
                       for pair in attributes.items() for v in pair)):
        raise ValueError('invalid_credential_ref')
    if not all(re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]*', key) and not value.startswith('-')
               for key, value in attributes.items()):
        raise ValueError('invalid_credential_ref')
    return ref


def validate_environment(ref=None):
    # Admission checks only executable references, never D-Bus or stored keys.
    keychain = ref is not None and ref['store'] == 'keychain'
    platform, executable = ('darwin', SECURITY_TOOL) if keychain else ('linux', SECRET_TOOL)
    if sys.platform != platform:
        raise ValueError('unsupported_credential_store')
    if not Path(executable).is_file() or not os.access(executable, os.X_OK):
        raise ValueError('credential_reader_unavailable')


def command(product_root, manifest_file, backend, python):
    reader = Path(product_root) / 'hooks/llm_secret_reader.py'
    if not reader.is_file() or not Path(python).is_absolute():
        raise ValueError('credential_reader_unavailable')
    return [str(python), '-I', '-B', str(reader), '--manifest',
            str(Path(manifest_file).resolve()), '--backend', backend]


def context(environ=None):
    environ = os.environ if environ is None else environ
    return {key: environ[key] for key in CONTEXT_KEYS if environ.get(key)}


def ref_state(ref, *, runner=None):
    """Classify matching Secret Service items without reading their values.

    Returns 'missing', 'locked', 'unlocked' or 'unknown'. A failed or
    unparseable probe is 'unknown', never a guess about the item.
    """
    if sys.platform != 'linux' or validate_ref(ref)['store'] != 'secret-service':
        return 'unknown'
    attributes = validate_ref(ref)['attributes']
    env = {'PATH': '/usr/bin:/bin', 'HOME': os.path.expanduser('~'),
           'LANG': 'C.UTF-8', **context()}
    bus = (['--address=' + env['DBUS_SESSION_BUS_ADDRESS']]
           if 'DBUS_SESSION_BUS_ADDRESS' in env else ['--user'])
    argv = [BUSCTL, *bus, '--timeout=2s', 'call', 'org.freedesktop.secrets',
            '/org/freedesktop/secrets', 'org.freedesktop.Secret.Service',
            'SearchItems', 'a{ss}', str(len(attributes))]
    for key, value in sorted(attributes.items()):
        argv.extend([key, value])
    try:
        result = (runner or subprocess.run)(argv, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return 'unknown'
    if result.returncode != 0 or not isinstance(result.stdout, str):
        return 'unknown'
    match = _SEARCH_REPLY.fullmatch(result.stdout)
    if match is None:
        return 'unknown'
    unlocked, locked = int(match.group(1)), int(match.group(3))
    if unlocked == 0 and locked == 0:
        return 'missing'
    if unlocked > 0:
        return 'unlocked'
    if locked > 0:
        return 'locked'
    return 'unknown'


def ref_is_locked(ref, *, runner=None):
    """Search configured item attributes without reading or unlocking a key."""
    return ref_state(ref, runner=runner) == 'locked'


def default_collection_missing(*, runner=None):
    """True only when the Secret Service confirms that ReadAlias is '/'.

    ReadAlias is a method, not a property. A failed query is False: a warning
    is emitted only on a confirmed fact.
    """
    if sys.platform != 'linux':
        return False
    env = {'PATH': '/usr/bin:/bin', 'HOME': os.path.expanduser('~'),
           'LANG': 'C.UTF-8', **context()}
    bus = (['--address=' + env['DBUS_SESSION_BUS_ADDRESS']]
           if 'DBUS_SESSION_BUS_ADDRESS' in env else ['--user'])
    argv = [BUSCTL, *bus, '--timeout=2s', 'call', 'org.freedesktop.secrets',
            '/org/freedesktop/secrets', 'org.freedesktop.Secret.Service',
            'ReadAlias', 's', 'default']
    try:
        result = (runner or subprocess.run)(argv, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return (result.returncode == 0 and isinstance(result.stdout, str)
            and re.fullmatch(r'o\s+"/"\s*', result.stdout) is not None)


def warn_default_collection(ref, *, item_state, runner=None, stream=None):
    """Warn only when a missing item is saved without a default collection.

    An existing item is still readable when ReadAlias is '/', so a healthy
    configuration must not print this warning on every launch.
    """
    if item_state != 'missing' or validate_ref(ref)['store'] != 'secret-service':
        return False
    if not default_collection_missing(runner=runner):
        return False
    print(DEFAULT_COLLECTION_WARNING, file=stream or sys.stderr)
    return True


def read_ref(ref, *, runner=None, probe_runner=None):
    validate_ref(ref)
    if ref['store'] == 'keychain':
        validate_environment(ref)
        argv = [SECURITY_TOOL, 'find-generic-password', '-s', ref['service'], '-a', ref['account'], '-w']
    else:
        validate_environment()
        argv = [SECRET_TOOL, 'lookup']
        for key, value in sorted(ref['attributes'].items()):
            argv.extend([key, value])
    env = {'PATH': '/usr/bin:/bin', 'HOME': os.path.expanduser('~'),
           'LANG': 'C.UTF-8', **context()}
    try:
        result = (runner or subprocess.run)(argv, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=5)
    except subprocess.TimeoutExpired:
        raise ValueError('credential_timeout') from None
    except OSError:
        raise ValueError('credential_unavailable') from None
    # Only a no-match probe turns a failed lookup into a named missing item.
    # A locked item, an unreadable value and an unparseable probe keep the
    # existing credential_unavailable result instead of asserting a cause.
    if (ref['store'] == 'secret-service' and result.returncode
            and ref_state(ref, runner=probe_runner) == 'missing'):
        raise ValueError('credential_item_missing')
    try:
        if result.returncode or not 0 < len(result.stdout) <= 65536:
            raise ValueError('credential_unavailable')
        key = result.stdout.decode('utf-8').removesuffix('\n')
        if not key.strip() or any(ord(c) < 32 or ord(c) == 127 for c in key):
            raise ValueError('credential_unavailable')
    except (UnicodeError, AttributeError, TypeError):
        raise ValueError('credential_unavailable') from None
    return key


def manifest_ref(manifest_file, backend):
    try:
        data = CONNECTIONS['read_manifest'](manifest_file)
        _, spec = CONNECTIONS['resolve_connection'](data, backend)
        return validate_ref(spec['credential_ref'])
    except (OSError, UnicodeError, KeyError, TypeError, ValueError):
        raise ValueError('invalid_credential_ref') from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--backend', required=True)
    args = parser.parse_args()
    try:
        key = read_ref(manifest_ref(args.manifest, args.backend))
    except ValueError as error:
        reason = str(error)
        print(reason if reason in REASONS else 'credential_unavailable', file=sys.stderr)
        return 1
    print(key)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
