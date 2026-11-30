"""Read only the OpenCode Go allowance, with the same credential as launches."""
from datetime import datetime
import json
import math
from pathlib import Path
import runpy
import sys
import time
import urllib.error
import urllib.request

if __package__:
    from .deepseek_worker import NoRedirect
else:
    from deepseek_worker import NoRedirect


CONNECTIONS = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'hooks/native_connections.py'))
ENDPOINT = CONNECTIONS['GO_API_ROOT'] + '/v1/usage'
BACKEND = CONNECTIONS['GO_MODEL_SOURCE']


def fetch_usage(key, *, opener=None):
    request = urllib.request.Request(ENDPOINT, headers={
        'Authorization': 'Bearer ' + key, 'Accept': 'application/json',
        'User-Agent': CONNECTIONS['GO_HTTP_USER_AGENT']})
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=8) as response:
            meters = json.loads(response.read(65536))['usage']
        windows = {}
        for name in ('rolling', 'weekly', 'monthly'):
            meter = meters.get(name)
            if not isinstance(meter, dict):
                continue
            percent = meter.get('percent')
            if type(percent) not in (int, float) or not math.isfinite(percent) or not 0 <= percent <= 100:
                continue
            reset = meter.get('resetsAt')
            try:
                instant = datetime.fromisoformat(reset) if isinstance(reset, str) else None
                reset_epoch = int(instant.timestamp()) if instant and instant.tzinfo else None
            except (ValueError, OverflowError, OSError):
                reset_epoch = None
            windows[name] = {'percent': percent, 'resets_at': reset_epoch}
        if windows:
            return {'ok': True, 'observed_at': int(time.time()), 'windows': windows}
    except urllib.error.HTTPError as error:
        return {'ok': False, 'reason': 'usage_unauthorized' if error.code in (401, 403) else 'usage_http_error'}
    except OSError:
        return {'ok': False, 'reason': 'usage_unreachable'}
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        pass
    return {'ok': False, 'reason': 'usage_invalid_response'}


def main():
    result = {'ok': False, 'reason': 'usage_key_unavailable'}
    if len(sys.argv) == 2:
        hooks = Path(__file__).resolve().parents[2] / 'hooks'
        try:
            reader = runpy.run_path(str(hooks / 'llm_secret_reader.py'))
            ref = reader['manifest_ref'](sys.argv[1], BACKEND)
            key = reader['read_ref'](ref)
            if key:
                result = fetch_usage(key)
        except (ValueError, OSError, KeyError, TypeError) as error:
            if isinstance(error, ValueError) and str(error) == 'credential_item_missing':
                result = {'ok': False, 'reason': 'usage_key_missing'}
    print(json.dumps(result))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
