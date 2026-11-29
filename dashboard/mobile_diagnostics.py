"""Local diagnostics for the Phone access relay's cockpit reads."""
from datetime import datetime, timezone
import sys
import time


def log_cockpit_read(path, started, reason=None):
    elapsed = time.monotonic() - started
    if reason is None:
        if elapsed <= 2:
            return
        reason = 'slow'
    # Callers supply fixed loopback routes and local reason codes. Queries can
    # contain agent names, cursors and references.
    path = path.partition('?')[0]
    stamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
    try:
        sys.stderr.write(
            f'{stamp} cockpit_read path={path} elapsed_ms={elapsed * 1000:.0f} reason={reason}\n')
        sys.stderr.flush()
    except OSError:
        pass
