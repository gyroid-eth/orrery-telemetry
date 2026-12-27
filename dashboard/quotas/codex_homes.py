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
        # Resolve only for duplicate detection. A link can change between reads.
        current = default_home()
        current_key = current.resolve()
        homes: dict[Path, tuple[str, Path]] = {}
        for name, value in entries.items():
            if (not name or name != name.strip() or not name.isprintable()
                    or any(c in name for c in "/\\:") or not isinstance(value, str)):
                raise ValueError
            path = Path(value).expanduser()
            if not path.is_absolute() or not path.is_dir():
                raise ValueError
            key = path.resolve(strict=True)
            if key in homes or (name == "default" and key != current_key):
                raise ValueError
            homes[key] = name, path
    except (OSError, RuntimeError, ValueError):
        return [CodexQuotaProvider()], "invalid_config"

    current_name, _ = homes.pop(current_key, ("default", current))
    providers = [CodexQuotaProvider(home=current, account_name=current_name)]
    for name, home in homes.values():
        providers.append(CodexQuotaProvider(home=home, account_name=name, primary=False))
    return providers, None
