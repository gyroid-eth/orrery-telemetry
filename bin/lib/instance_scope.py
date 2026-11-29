"""Read the local cutover descriptor shared by legacy runtime adapters."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat


PUBLIC_INSTANCE_KEY = "/__orrery_global__"


@dataclass(frozen=True)
class InstanceScope:
    canonical_project_key: str
    legacy_project_keys: frozenset[str]
    mail_instance_id: str
    legacy_deliverable_roots: tuple[str, ...] = ()

    @property
    def internal_keys(self) -> frozenset[str]:
        return self.legacy_project_keys | {self.canonical_project_key}

    def project_matches(self, saved: str, expected: str) -> bool:
        return (isinstance(saved, str) and saved in self.internal_keys
                and isinstance(expected, str) and expected in self.internal_keys)


def _identifier(value: object) -> bool:
    return (isinstance(value, str) and bool(value) and value == value.strip()
            and not any(char in value for char in "\x00\r\n\t"))


def read_scope(install: Path | str | None = None) -> InstanceScope | None:
    home = Path(install or os.environ.get("AGENTSTACK_HOME") or Path.home() / ".agentstack")
    path = home / "connections/local.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError("SCOPE_STATE_INVALID: cannot verify the local connection descriptor") from exc
    try:
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError("unsafe connection descriptor")
            raw = stream.read(262145)
        if len(raw) > 262144:
            raise ValueError("oversized connection descriptor")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("invalid connection descriptor")
        mode = data.get("scope_mode", "project")
        if mode == "project":
            return None
        canonical = data.get("canonical_project_key")
        legacy = data.get("legacy_project_keys", [])
        instance = data.get("expected_server_instance_id")
        roots = data.get("legacy_deliverable_roots", [])
        if (mode != "instance" or not _identifier(canonical) or not Path(canonical).is_absolute()
                or not isinstance(legacy, list) or not all(_identifier(key) for key in legacy)
                or not isinstance(roots, list)
                or not all(_identifier(root) and Path(root).is_absolute() for root in roots)
                or not _identifier(instance)):
            raise ValueError("invalid instance descriptor")
        return InstanceScope(canonical, frozenset(legacy), instance, tuple(roots))
    except (OSError, ValueError) as exc:
        raise ValueError("SCOPE_STATE_INVALID: cannot verify the local connection descriptor") from exc


def project_matches(saved: str, expected: str, install: Path | str | None = None) -> bool:
    scope = read_scope(install)
    return saved == expected if scope is None else scope.project_matches(saved, expected)
