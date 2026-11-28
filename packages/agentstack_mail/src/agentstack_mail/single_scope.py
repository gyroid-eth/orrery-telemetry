"""Read the scope cutover record without activating or migrating a database."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Project
from .reservation_paths import same_filesystem_path


SINGLE_SCOPE_KEY = "/__orrery_global__"


class ScopeError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _invalid_state() -> ScopeError:
    return ScopeError(
        "SCOPE_STATE_INVALID", "Mail instance scope metadata or project layout is invalid.",
    )


@dataclass(frozen=True)
class InstanceScope:
    project: Project
    legacy_agents: dict[str, dict[str, int]]

    def resolve_identifier(self, identifier: str | None) -> str | None:
        if identifier is None:
            return None
        key = identifier.strip()
        canonical = {self.project.human_key, self.project.slug, SINGLE_SCOPE_KEY}
        allowed = self.legacy_agents.keys() | canonical
        if key in allowed:
            return key
        path = Path(key)
        if path.is_absolute():
            try:
                resolved = path.resolve()
                if str(resolved) in allowed:
                    return str(resolved)
                aliases = [candidate for candidate in sorted(allowed)
                           if Path(candidate).is_absolute() and candidate != SINGLE_SCOPE_KEY
                           and same_filesystem_path(resolved, Path(candidate))]
            except (OSError, RuntimeError, ValueError):
                aliases = []
            if aliases:
                legacy = [alias for alias in aliases if alias in self.legacy_agents]
                candidates = legacy or aliases
                if all(self.legacy_agents.get(alias) == self.legacy_agents.get(candidates[0]) for alias in candidates):
                    return candidates[0]
        raise ScopeError(
            "PROJECT_NOT_FOUND", "The explicit Mail project identifier is not recognized.",
        )

    def agent_ids_for(self, identifier: str | None) -> dict[str, int] | None:
        key = self.resolve_identifier(identifier)
        return self.legacy_agents.get(key) if key is not None else None

    def contact_key(self, explicit: str | None, qualifier: str | None) -> str | None:
        explicit = self.resolve_identifier(explicit)
        qualifier = self.resolve_identifier(qualifier)
        if explicit is None or qualifier is None or explicit == qualifier:
            return explicit if explicit is not None else qualifier
        left, right = self.legacy_agents.get(explicit), self.legacy_agents.get(qualifier)
        # A nonempty set of stable IDs proves that two aliases came from the
        # same project. Unrestricted identifiers both select the instance.
        if (left is None and right is None) or (left and left == right):
            return explicit
        raise ScopeError("INVALID_ARGUMENT", "The contact request specifies two different project identifiers.")


async def read_instance_scope(session: AsyncSession) -> InstanceScope | None:
    # The offline namespace candidate also has namespace_metadata. Only the
    # in-place cutover marker opts into this contract.
    if session.get_bind().dialect.name != "sqlite" or not await session.scalar(text(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='namespace_metadata'"
    )):
        return None
    metadata = dict((await session.execute(text(
        "SELECT key, value FROM namespace_metadata WHERE key IN "
        "('scope_mode', 'legacy_project_keys_json', 'legacy_agent_ids_json')"
    ))).tuples().all())
    mode = metadata.get("scope_mode", "project")
    if mode == "project":
        return None
    if mode != "instance":
        raise _invalid_state()

    projects = (await session.scalars(select(Project).limit(2))).all()
    if len(projects) != 1:
        raise _invalid_state()
    try:
        keys = json.loads(metadata.get("legacy_project_keys_json", "[]"))
        agents = json.loads(metadata.get("legacy_agent_ids_json", "{}"))
    except (TypeError, ValueError) as exc:
        raise _invalid_state() from exc
    if (
        not isinstance(keys, list)
        or any(not isinstance(key, str) or not key or key != key.strip() or key == SINGLE_SCOPE_KEY for key in keys)
        or not isinstance(agents, dict)
        or set(keys) != set(agents)
        or any(
            not isinstance(names, dict)
            or any(not name or type(agent_id) is not int or agent_id < 1 for name, agent_id in names.items())
            or len({name.lower() for name in names}) != len(names)
            for names in agents.values()
        )
    ):
        raise _invalid_state()
    return InstanceScope(projects[0], {
        key: {name.lower(): agent_id for name, agent_id in names.items()}
        for key, names in agents.items()
    })
