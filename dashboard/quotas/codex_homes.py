"""Name existing Codex homes for quota reads only."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .codex import CodexQuotaProvider, default_home


def _unique_names(pairs):
    names = dict(pairs)
    if len(names) != len(pairs):
        raise ValueError
    return names


def codex_providers() -> tuple[list[CodexQuotaProvider], str | None]:
    """Keep the launch home first, even if the optional setting is invalid."""
    raw = os.environ.get("AGENTSTACK_CODEX_HOMES", "")
    if not raw.strip():
        return [CodexQuotaProvider()], None
    try:
        entries = json.loads(raw, object_pairs_hook=_unique_names)
        if not isinstance(entries, dict):
            raise ValueError
        current = default_home().resolve()
        homes: dict[Path, str] = {}
        for name, value in entries.items():
            if (not name or name != name.strip() or not name.isprintable()
                    or any(c in name for c in "/\\:") or not isinstance(value, str)):
                raise ValueError
            path = Path(value).expanduser()
            if not path.is_absolute() or not path.is_dir():
                raise ValueError
            home = path.resolve(strict=True)
            if home in homes or (name == "default" and home != current):
                raise ValueError
            homes[home] = name
    except (OSError, RuntimeError, ValueError):
        return [CodexQuotaProvider()], "invalid_config"

    providers = [CodexQuotaProvider(home=current, account_name=homes.pop(current, "default"))]
    for home, name in homes.items():
        providers.append(CodexQuotaProvider(home=home, account_name=name, primary=False))
    return providers, None
