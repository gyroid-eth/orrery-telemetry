"""The commits this machine is running, so that connected machines can be compared."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re


def _commit(value):
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) else None


def installed(root):
    """The commit install.sh recorded after copying every file, or None."""
    try:
        return _commit((Path(root) / "REVISION").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def cockpit(runtime):
    """The commit the cockpit recorded when it started, or None when that pid is gone."""
    try:
        record = json.loads((Path(runtime) / "cockpit-service.json").read_text(encoding="utf-8"))
        os.kill(record["pid"], 0)
        return _commit(record.get("commit"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None
