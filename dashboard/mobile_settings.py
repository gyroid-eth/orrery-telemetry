#!/usr/bin/env python3
"""Phone access settings and the service that runs the mobile reader.

The cockpit's Settings panel calls this through ``agentstack-mobile``; a
person can call it the same way. It owns three things and nothing else:

* ``~/.agentstack/mobile.json`` (mode 0600): the two switches, the owner
  login and public origin the reader admits, and when the person said they
  reviewed who can reach the phone port;
* the launchd job or WSL systemd user service that runs
  ``mobile_relay.py --config`` with that file;
* a read-only look at Tailscale (signed-in name, Serve, Funnel).

Phone access changes never alter Serve or the access policy. WSL Serve
changes are a separate explicit action in the Telemetry dashboard.
"""
from __future__ import annotations

import argparse
from contextlib import suppress
import datetime as dt
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time

try:
    from dashboard import mobile_push_install, mobile_relay, mobile_systemd, wsl_anchor
except ModuleNotFoundError:
    import mobile_push_install
    import mobile_relay
    import mobile_systemd
    import wsl_anchor

LABEL = 'org.agentstack.mobile-relay'
MAX_SETTINGS_BYTES = 4096
DEFAULTS = {
    'access': False,
    'send': True,
    'owner_login': '',
    'public_origin': '',
    'policy_reviewed_at': None,
    'listen_port': 8781,
    'upstream_port': 8770,
    'cockpit_port': 8791,
}
REVIEWED_AT = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z')
SERVE_PORT = 9443
TAILSCALE_APP = '/Applications/Tailscale.app/Contents/MacOS/Tailscale'
WINDOWS_TAILSCALE = '/mnt/c/Program Files/Tailscale/tailscale.exe'
COMMAND_TIMEOUT = 5
START_WAIT = 5.0
BUSY_WAIT = 12.0
MIN_PYTHON = (3, 11)


class SettingsError(ValueError):
    """A fixed code the cockpit can show; never carries a path or a value."""


def home() -> Path:
    return Path(os.environ.get('AGENTSTACK_HOME') or Path.home() / '.agentstack')


def settings_path() -> Path:
    return home() / 'mobile.json'


def plist_path() -> Path:
    return Path.home() / 'Library' / 'LaunchAgents' / (LABEL + '.plist')


def relay_script() -> Path:
    return Path(mobile_relay.__file__).resolve()


def _check(settings: dict) -> dict:
    if not isinstance(settings, dict) or set(settings) - set(DEFAULTS):
        raise SettingsError('settings_invalid')
    merged = {**DEFAULTS, **settings}
    for key in ('access', 'send'):
        if type(merged[key]) is not bool:
            raise SettingsError('settings_invalid')
    for key in ('owner_login', 'public_origin'):
        if type(merged[key]) is not str or len(merged[key]) > 254:
            raise SettingsError('settings_invalid')
    for key in ('listen_port', 'upstream_port', 'cockpit_port'):
        if type(merged[key]) is not int:
            raise SettingsError('settings_invalid')
    at = merged['policy_reviewed_at']
    if at is not None and (type(at) is not str or not REVIEWED_AT.fullmatch(at)):
        raise SettingsError('settings_invalid')
    return merged


def load(path: Path | None = None) -> dict:
    """Read the settings file strictly; a missing file means everything off."""
    path = path or settings_path()
    try:
        info = path.lstat()
    except FileNotFoundError:
        return dict(DEFAULTS)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_size > MAX_SETTINGS_BYTES):
        raise SettingsError('settings_unsafe')
    try:
        raw = json.loads(path.read_bytes())
    except (OSError, ValueError):
        raise SettingsError('settings_invalid') from None
    return _check(raw)


def save(settings: dict, path: Path | None = None) -> None:
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(_check(settings), indent=2, sort_keys=True) + '\n').encode()
    fd, temporary = tempfile.mkstemp(prefix='.mobile.', dir=path.parent)
    try:
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, data)
        except BaseException:
            with suppress(OSError):
                os.close(fd)
            raise
        os.close(fd)
        os.replace(temporary, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(temporary)
        raise


def relay_config(settings: dict) -> mobile_relay.Config:
    """Phone access reads everything (history and previews included) once the
    person has reviewed the policy; sending also needs that review."""
    reviewed = settings['policy_reviewed_at'] is not None
    return mobile_relay.Config(
        settings['owner_login'], settings['public_origin'],
        settings['listen_port'], settings['upstream_port'],
        input_enabled=settings['send'] and reviewed,
        phone_policy_reviewed=reviewed,
        cockpit_port=settings['cockpit_port'],
        history_enabled=reviewed,
        push_enabled=reviewed and push_python() is not None)


def push_python():
    try:return mobile_relay.mobile_push.runtime_python(home())
    except ValueError:raise SettingsError('mobile_push_runtime_invalid') from None


# --- outside world ------------------------------------------------------------

def _run(argv, *, timeout=COMMAND_TIMEOUT, env=None):
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout, check=False, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    return done


def launchctl() -> str:
    return os.environ.get('AGENTSTACK_LAUNCHCTL') or '/bin/launchctl'


def domain() -> str:
    return f'gui/{os.getuid()}'


def job_loaded() -> bool | None:
    if mobile_systemd.uses_systemd():
        try:
            return relay_unit().active()
        except (OSError, mobile_systemd.UnitError):
            return None
    done = _run([launchctl(), 'print', f'{domain()}/{LABEL}'])
    if done is None:
        return None
    return done.returncode == 0


def listening(port: int) -> bool:
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=0.5):
            return True
    except OSError:
        return False


def tailscale_bin() -> str | None:
    override = os.environ.get('AGENTSTACK_TAILSCALE')
    if override is not None:
        return override if override and os.access(override, os.X_OK) else None
    found = shutil.which('tailscale')
    if found:
        return found
    if mobile_systemd.is_wsl():
        return (shutil.which('tailscale.exe')
                or shutil.which(WINDOWS_TAILSCALE))
    return TAILSCALE_APP if os.access(TAILSCALE_APP, os.X_OK) else None


def tailscale_run(argv, *, timeout=COMMAND_TIMEOUT):
    if not mobile_systemd.is_wsl() or not argv[0].lower().endswith('.exe'):
        env = {**os.environ, 'TAILSCALE_BE_CLI': '1'} if sys.platform == 'darwin' else None
        return _run(argv, timeout=timeout, env=env)
    try:
        env = wsl_anchor.interop_env()
    except OSError:
        return None
    result = _run(argv, timeout=timeout, env=env)
    if result is None or result.returncode != 0:
        wsl_anchor.invalidate_interop((env or {}).get("WSL_INTEROP", ""))
    return result


def _json(argv, *, empty_null=False):
    done = tailscale_run(argv)
    if done is None or done.returncode != 0:
        return None
    try:
        value = json.loads(done.stdout)
    except ValueError:
        return None
    if value is None and empty_null:
        return {}
    return value if isinstance(value, dict) else None


def tailscale_state(listen_port: int) -> dict:
    """Read-only: who is signed in, and whether Serve points 9443 at the reader."""
    state = {'found': False, 'signed_in': False, 'dns_name': '', 'login': '',
             'serve': 'unknown', 'funnel': None}
    binary = tailscale_bin()
    if not binary:
        return state
    state['found'] = True
    status = _json([binary, 'status', '--json'])
    if status:
        me = status.get('Self') if isinstance(status.get('Self'), dict) else {}
        users = status.get('User') if isinstance(status.get('User'), dict) else {}
        user = users.get(str(me.get('UserID'))) if me else None
        dns = me.get('DNSName') if isinstance(me.get('DNSName'), str) else ''
        login = user.get('LoginName') if isinstance(user, dict) and isinstance(user.get('LoginName'), str) else ''
        state.update(signed_in=status.get('BackendState') == 'Running',
                     dns_name=dns.rstrip('.'), login=login)
    serve = _json([binary, 'serve', 'status', '--json'], empty_null=mobile_systemd.is_wsl())
    if serve is not None:
        state['serve'], state['funnel'] = serve_state(serve, state['dns_name'], listen_port)
    return state


def serve_state(serve: dict, dns_name: str, listen_port: int):
    """('ok'|'missing'|'other', funnel) for HTTPS 9443 -> 127.0.0.1:<listen_port>."""
    tcp = serve.get('TCP') if isinstance(serve.get('TCP'), dict) else {}
    entry = tcp.get(str(SERVE_PORT))
    funnel_map = serve.get('AllowFunnel') if isinstance(serve.get('AllowFunnel'), dict) else {}
    host = f'{dns_name}:{SERVE_PORT}'
    funnel = bool(funnel_map.get(host)) if dns_name else any(bool(v) for v in funnel_map.values())
    if not isinstance(entry, dict):
        return 'missing', funnel
    web = serve.get('Web') if isinstance(serve.get('Web'), dict) else {}
    site = web.get(host) if dns_name else None
    handlers = site.get('Handlers') if isinstance(site, dict) and isinstance(site.get('Handlers'), dict) else {}
    root = handlers.get('/') if isinstance(handlers.get('/'), dict) else {}
    proxy = root.get('Proxy') if isinstance(root.get('Proxy'), str) else ''
    wanted = {f'http://127.0.0.1:{listen_port}', f'http://localhost:{listen_port}', f'127.0.0.1:{listen_port}'}
    return ('ok' if entry.get('HTTPS') and proxy.rstrip('/') in wanted else 'other'), funnel


# --- commands -----------------------------------------------------------------

def job_python():
    """The installed job's interpreter as written there; None without a readable job."""
    if mobile_systemd.uses_systemd():
        try:
            return relay_unit().interpreter()
        except (OSError, mobile_systemd.UnitError):
            return None
    try:
        return plistlib.loads(plist_path().read_bytes())['ProgramArguments'][0]
    except (OSError, ValueError, KeyError, IndexError, TypeError, plistlib.InvalidFileException):
        return None


def job_python_missing() -> bool:
    """True when the installed job's interpreter has been removed."""
    python = job_python()
    return python is not None and not (isinstance(python, str) and os.access(python, os.X_OK))


def status() -> dict:
    try:
        settings = load()
        problem = None
    except SettingsError as exc:
        settings, problem = dict(DEFAULTS), str(exc)
    reviewed = settings['policy_reviewed_at'] is not None
    tailscale = tailscale_state(settings['listen_port'])
    suggest = {'owner_login': tailscale['login'],
               'public_origin': f'https://{tailscale["dns_name"]}:{SERVE_PORT}' if tailscale['dns_name'] else ''}
    loaded = job_loaded()
    heard = listening(settings['listen_port'])
    return {
        'ok': problem is None, 'error': problem,
        # saved: Settings (or this command) has written the file at least once
        'saved': settings_path().is_file(),
        'settings': {k: settings[k] for k in ('access', 'send', 'owner_login', 'public_origin', 'policy_reviewed_at')},
        'effective': {'read': settings['access'], 'history': settings['access'] and reviewed,
                      'send': settings['access'] and settings['send'] and reviewed},
        # manual: something answers on the reader's port but this job is not
        # loaded, i.e. a reader started by hand. Settings neither sees nor
        # controls what it serves.
        'relay': {'job': {True: 'loaded', False: 'absent', None: 'unknown'}[loaded],
                  'listening': heard, 'manual': loaded is False and heard,
                  'python_missing': job_python_missing(), 'port': settings['listen_port']},
        'tailscale': tailscale, 'suggest': suggest,
    }


def _plist(python: str) -> bytes:
    python=push_python() or python
    logs = home() / 'logs'
    logs.mkdir(parents=True, exist_ok=True)
    return plistlib.dumps({
        'Label': LABEL,
        'ProgramArguments': [python, str(relay_script()), '--config', str(settings_path())],
        'RunAtLoad': True,
        'KeepAlive': {'SuccessfulExit': False},
        'ThrottleInterval': 10,
        'StandardOutPath': str(logs / 'mobile-relay.log'),
        'StandardErrorPath': str(logs / 'mobile-relay.log'),
    })


def _bootout():
    _run([launchctl(), 'bootout', f'{domain()}/{LABEL}'])
    for _ in range(50):
        if not job_loaded():
            return
        time.sleep(0.1)
    raise SettingsError('job_stuck')


def _updated_settings(change: dict, now) -> dict:
    if not isinstance(change, dict) or set(change) - {'access', 'send', 'owner_login', 'public_origin', 'policy_reviewed'}:
        raise SettingsError('change_invalid')
    settings = load()
    identity = (settings['owner_login'], settings['public_origin'])
    for key in ('access', 'send', 'owner_login', 'public_origin'):
        if key in change:
            settings[key] = change[key]
    if 'policy_reviewed' in change:
        if type(change['policy_reviewed']) is not bool:
            raise SettingsError('change_invalid')
        stamp = (now or dt.datetime.now(dt.timezone.utc)).strftime('%Y-%m-%dT%H:%M:%SZ')
        settings['policy_reviewed_at'] = stamp if change['policy_reviewed'] else None
    elif (settings['owner_login'], settings['public_origin']) != identity:
        # The review was about who can reach this owner's address; a new
        # owner or address needs it again.
        settings['policy_reviewed_at'] = None
    settings = _check(settings)
    if settings['access']:
        try:
            relay_config(settings)
        except ValueError:
            raise SettingsError('identity_invalid') from None
        if sys.version_info < MIN_PYTHON:
            # The job runs the reader with this interpreter.
            raise SettingsError('python_too_old')
    return settings


def relay_unit() -> mobile_systemd.RelayUnit:
    return mobile_systemd.RelayUnit(settings_path(), relay_script())


def _apply_wsl(change: dict, now):
    with mobile_systemd.locked(home()):
        settings = _updated_settings(change, now)
        unit = relay_unit()
        active = unit.active()
        port = settings['listen_port']
        if not active and (settings['access'] or 'access' in change) and listening(port):
            raise SettingsError('port_in_use')
        if not settings['access']:
            unit.remove()
            save(settings)
            return status()
        if active and change == {'send': False}:
            save(settings)
            return status()
        if active:
            unit.stop()
        save(settings)
        try:
            unit.start(push_python() or sys.executable)
            deadline = time.monotonic() + START_WAIT
            while time.monotonic() < deadline:
                if unit.active() and listening(port):
                    return status()
                time.sleep(0.1)
            raise SettingsError('systemd_failed')
        except (OSError, ValueError):
            save({**settings, 'access': False})
            unit.remove()
            raise SettingsError('systemd_failed') from None


def apply(change: dict, *, now=None) -> dict:
    """Apply the existing cockpit settings contract to the platform's service."""
    if mobile_systemd.uses_systemd():
        try:
            return _apply_wsl(change, now)
        except OSError:
            raise SettingsError('systemd_failed') from None
    with mobile_systemd.locked(home()):
        return _apply_launchd(change, now)


def _apply_launchd(change: dict, now):
    settings = _updated_settings(change, now)
    loaded = job_loaded()
    if 'access' in change and loaded is False and listening(settings['listen_port']):
        raise SettingsError('port_in_use')
    if settings['access']:
        if loaded is None:
            raise SettingsError('launchd_unavailable')
        if not loaded and listening(settings['listen_port']):
            raise SettingsError('port_in_use')
        if loaded and change == {'send': False}:
            # The relay stops admitting new writes from this file. Preserve
            # connections carrying results of already dispatched requests.
            save(settings)
            return status()
        if loaded:
            _bootout()  # job_stuck here leaves the file as it was
        save(settings)
        target = plist_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_plist(sys.executable))
        _run([launchctl(), 'enable', f'{domain()}/{LABEL}'])
        done = _run([launchctl(), 'bootstrap', domain(), str(target)])
        if done is None or done.returncode != 0:
            # Leave nothing that launchd would start at the next login, even
            # when the half-started job does not stop.
            save({**settings, 'access': False})
            try:
                _remove_job()
            except SettingsError:
                plist_path().unlink(missing_ok=True)
            raise SettingsError('launchd_failed')
        deadline = time.monotonic() + START_WAIT
        while not listening(settings['listen_port']) and time.monotonic() < deadline:
            time.sleep(0.1)
    else:
        if loaded:
            _bootout()
        save(settings)
        _remove_job()
    return status()


def _remove_job():
    if job_loaded():
        _bootout()
    try:
        plist_path().unlink()
    except FileNotFoundError:
        pass


# --- phone notifications --------------------------------------------------------

def _patiently(change: dict) -> dict:
    """The person and the notification step may both restart the reader. Take turns."""
    deadline = time.monotonic() + BUSY_WAIT
    while True:
        try:
            return apply(change)
        except mobile_systemd.UnitError as exc:
            if str(exc) != 'mobile_settings_busy' or time.monotonic() >= deadline:
                raise
        time.sleep(0.2)


def push_pointer() -> Path:
    return home() / 'mobile-push-runtime.json'


def select_push(before: bytes | None = None) -> None:
    """Let the running reader use the notification parts: one restart, or none if it does already."""
    python = push_python()
    if python is None or not load()['access'] or job_loaded() is not True or job_python() == python:
        return
    try:
        now = _patiently({})
        if not now['settings']['access']:
            return  # The person turned it off meanwhile. Leave it off.
        if now['relay']['listening']:
            print('Restarted the mobile relay with phone notifications')
            return
    except (SettingsError, mobile_systemd.UnitError):
        pass
    # Phone access matters more than notifications: go back to what worked.
    if before is None:
        push_pointer().unlink(missing_ok=True)
    else:
        push_pointer().write_bytes(before)
    _patiently({'access': True})


def notifications() -> None:
    with mobile_push_install.preparing(home()):
        before = push_pointer().read_bytes() if push_pointer().is_file() else None
        mobile_push_install.build(home(), sys.executable)
        select_push(before)


def prepare_push() -> None:
    """Phone access is on: get the notification parts (about 11 MB) without keeping the person waiting."""
    try:
        python = push_python()
        if python and Path(python).parts[-3] == mobile_push_install.current():
            return
        logs = home() / 'logs'
        logs.mkdir(parents=True, exist_ok=True)
        with open(logs / 'mobile-push.log', 'wb') as log:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'notifications'],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                             env={**os.environ, 'AGENTSTACK_HOME': str(home())}, start_new_session=True)
    except (OSError, SettingsError):
        pass  # Phone access itself is on. The phone says that notifications are not ready.


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='agentstack-mobile', description=__doc__.split('\n\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('status', help='print the settings, the job and the read-only Tailscale state as JSON')
    sub.add_parser('apply', help='read a JSON change on stdin, save it and (re)start or stop the reader')
    sub.add_parser('off', help='stop the reader and turn phone access off')
    sub.add_parser('notifications', help='get the phone notification parts and let the running reader use them')
    sub.add_parser('select-notifications', help='let the running reader use parts that are already here')
    args = parser.parse_args(argv)
    if args.command in {'notifications', 'select-notifications'}:
        try:
            notifications() if args.command == 'notifications' else select_push()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f'phone notifications are not ready: {exc if isinstance(exc, ValueError) else type(exc).__name__}')
            return 2
        return 0
    try:
        if args.command == 'status':
            result = status()
        elif args.command == 'off':
            result = _patiently({'access': False})
        else:
            raw = sys.stdin.buffer.read(MAX_SETTINGS_BYTES + 1)
            if len(raw) > MAX_SETTINGS_BYTES:
                raise SettingsError('change_invalid')
            try:
                change = json.loads(raw)
            except ValueError:
                raise SettingsError('change_invalid') from None
            result = _patiently(change)
            if result['settings']['access']:
                prepare_push()
    except (SettingsError, mobile_systemd.UnitError) as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}))
        return 2
    print(json.dumps(result))
    return 0 if result.get('ok') else 2


if __name__ == '__main__':
    raise SystemExit(main())
