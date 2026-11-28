"""Read the scope cutover record without activating or migrating a database."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Project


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

    def agent_ids_for(self, identifier: str | None) -> dict[str, int] | None:
        if identifier is None or identifier == SINGLE_SCOPE_KEY:
            return None
        key = identifier.strip()
        canonical = {self.project.human_key, self.project.slug}
        allowed = self.legacy_agents.keys() | canonical
        if key not in allowed:
            path = Path(key)
            if path.is_absolute():
                try:
                    key = str(path.resolve())
                except (OSError, RuntimeError, ValueError):
                    pass
            if key not in allowed:
                raise ScopeError(
                    "PROJECT_NOT_FOUND", "The explicit Mail project identifier is not recognized.",
                )
        return None if key in canonical else self.legacy_agents[key]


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
