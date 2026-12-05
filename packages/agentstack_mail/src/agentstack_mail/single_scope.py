"""Read the scope cutover record without activating or migrating a database."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePosixPath

from sqlalchemy import bindparam, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Project
from .namespace_plan import SINGLE_SCOPE_KEY, PlanningError, instance_scope_aliases
from .reservation_paths import matches_stored_directory
from .utils import sanitize_agent_name


class ScopeError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _invalid_state() -> ScopeError:
    return ScopeError(
        "SCOPE_STATE_INVALID", "Mail instance scope metadata or project layout is invalid.",
    )


def legacy_attachment_archive_path(legacy_path: str, mapped_path: str) -> str:
    """Return the storage-root-relative path used by current Mail attachments."""
    path = PurePosixPath(mapped_path)
    if (
        len(path.parts) < 5 or path.parts[:2] != ("archive", "projects")
        or path.parts[3] != "attachments" or ".." in path.parts
        or "\\" in mapped_path or "\x00" in mapped_path or path.as_posix() != mapped_path
    ):
        raise ScopeError("ATTACHMENT_MAP_INVALID", "The migrated attachment path is invalid.")
    relative = PurePosixPath(*path.parts[1:]).as_posix()
    if legacy_path not in {relative, PurePosixPath(*path.parts[3:]).as_posix()}:
        raise ScopeError("ATTACHMENT_MAP_INVALID", "The migrated attachment does not match the stored path.")
    return relative


async def read_legacy_attachment_paths(
    session: AsyncSession, message_ids: list[int],
) -> dict[int, dict[str, str]]:
    if not message_ids or not await session.scalar(text(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='namespace_attachment_map'"
    )):
        return {}
    statement = text(
        "SELECT message_id, legacy_path, path FROM namespace_attachment_map WHERE message_id IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    paths: dict[int, dict[str, str]] = {}
    for offset in range(0, len(message_ids), 500):
        entries = await session.execute(statement, {"ids": message_ids[offset:offset + 500]})
        for message_id, legacy_path, mapped_path in entries:
            paths.setdefault(message_id, {})[legacy_path] = legacy_attachment_archive_path(legacy_path, mapped_path)
    return paths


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
                aliases = [candidate for candidate in sorted(allowed)
                           if Path(candidate).is_absolute() and candidate != SINGLE_SCOPE_KEY
                           and matches_stored_directory(resolved, Path(candidate))]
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

    @cached_property
    def cutover_agent_ids(self) -> frozenset[int]:
        """Every agent that one of the retained projects had at the cutover."""
        return frozenset(agent_id for names in self.legacy_agents.values() for agent_id in names.values())

    @cached_property
    def cutover_agent_names(self) -> frozenset[str]:
        """Every name spelling a retained project had at the cutover.

        The cutover planner treats a name and its sanitized form as the same
        lookup key, so a new registration must not take either spelling.
        """
        names: set[str] = set()
        for rosters in self.legacy_agents.values():
            for name in rosters:
                names.add(name.lower())
                normalized = sanitize_agent_name(name)
                if normalized:
                    names.add(normalized.lower())
        return frozenset(names)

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
    projects = (await session.scalars(select(Project).limit(2))).all()
    try:
        aliases = instance_scope_aliases(metadata, len(projects))
    except PlanningError as exc:
        raise _invalid_state() from exc
    return InstanceScope(projects[0], aliases)
