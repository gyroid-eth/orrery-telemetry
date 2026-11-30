"""OpenCode Go usage windows projected through the dashboard quota contract."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time

from .base import QuotaBucket, QuotaSnapshot
from .opencode_go_worker import BACKEND


WINDOWS = (('rolling', '5h', 5 * 3600), ('weekly', 'Weekly', 7 * 86400), ('monthly', 'Monthly', None))


class OpenCodeGoUsageProvider:
    provider_name = BACKEND
    source_name = 'opencode-go-usage'
    ttl_seconds = 120
    max_age_seconds = 300
    manages_fallback = True

    def __init__(self, *, runner=subprocess.run):
        self.runner = runner

    def is_enabled(self):
        path = os.environ.get('AGENTSTACK_MANAGED_SPAWN_CONFIG')
        if not path:
            return False
        try:
            connections = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'hooks/native_connections.py'))
            manifest = connections['read_manifest'](path)
            _, backend = connections['resolve_connection'](manifest, BACKEND)
            return manifest.get('enabled') is True and 'credential_ref' in backend
        except (OSError, TypeError, ValueError):
            return False

    def read(self):
        def unknown(reason):
            return QuotaSnapshot(self.provider_name, self.source_name, int(time.time()), 'unavailable', reason=reason)

        manifest = os.environ.get('AGENTSTACK_MANAGED_SPAWN_CONFIG')
        if not manifest:
            return unknown('usage_not_configured')
        try:
            argv = [sys.executable, str(Path(__file__).with_name('opencode_go_worker.py')), manifest]
            context = {key: os.environ[key] for key in ('DBUS_SESSION_BUS_ADDRESS', 'XDG_RUNTIME_DIR') if os.environ.get(key)}
            result = self.runner(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
                                 env={'PATH': '/usr/bin:/bin', 'HOME': str(Path.home()), **context})
            payload = json.loads(result.stdout)
            if result.returncode != 0 or payload.get('ok') is not True:
                reason = payload.get('reason')
                allowed = {'usage_key_unavailable', 'usage_key_missing',
                           'usage_unauthorized', 'usage_http_error',
                           'usage_unreachable', 'usage_invalid_response'}
                return unknown(reason if reason in allowed else 'usage_read_failed')
            meters = payload['windows']
            buckets = tuple(QuotaBucket.from_used(id=name, label=label, scope='account',
                used_percent=meters[name]['percent'], window_seconds=seconds, resets_at=meters[name]['resets_at'])
                for name, label, seconds in WINDOWS if name in meters)
            if not buckets:
                return unknown('usage_invalid_response')
            partial = len(buckets) != len(WINDOWS)
            return QuotaSnapshot(self.provider_name, self.source_name, payload['observed_at'],
                                 'degraded' if partial else 'ok', buckets, degraded=partial, partial=partial)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
            return unknown('usage_read_failed')
