"""Pure namespace planning helpers used by Mail and read-only preflight."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from .utils import sanitize_agent_name

SINGLE_SCOPE_KEY = "/__orrery_global__"


class PlanningError(ValueError):
    """Fixed diagnostics, without snapshot values or credentials."""


def instance_scope_aliases(metadata: Mapping[str, str], project_count: int) -> dict[str, dict[str, int]] | None:
    """Validate and decode the scope marker used by Mail and read-only preflight."""
    mode = metadata.get("scope_mode", "project")
    if mode == "project":
        return None
    if mode != "instance" or project_count != 1:
        raise PlanningError("SCOPE_STATE_INVALID")
    try:
        keys = json.loads(metadata.get("legacy_project_keys_json", "[]"))
        agents = json.loads(metadata.get("legacy_agent_ids_json", "{}"))
    except (TypeError, ValueError) as exc:
        raise PlanningError("SCOPE_STATE_INVALID") from exc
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
        raise PlanningError("SCOPE_STATE_INVALID")
    return {
        key: {name.lower(): agent_id for name, agent_id in names.items()}
        for key, names in agents.items()
    }


def _json(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def fingerprint(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class AgentRecord:
    agent_id: int
    source: str
    name: str
    retired: bool = False


@dataclass(frozen=True, slots=True)
class AgentNamePlan:
    names: Mapping[int, str]
    conflicts: tuple[tuple[int, ...], ...]


def plan_agent_names(
    records: Sequence[AgentRecord], rename_map: Mapping[int, str] | None = None
) -> AgentNamePlan:
    """Use exact and sanitized lowercase lookup keys, including retired rows."""
    rename_map = rename_map or {}
    ids = {record.agent_id for record in records}
    if (
        len(ids) != len(records)
        or any(type(key) is not int or key <= 0 for key in ids)
        or set(rename_map) - ids
    ):
        raise PlanningError("INVALID_AGENT_IDS")
    names: dict[int, str] = {}
    keys: dict[int, set[str]] = {}
    for record in records:
        name = rename_map.get(record.agent_id, record.name)
        if (
            not isinstance(name, str)
            or len(name) > 128
            or not sanitize_agent_name(name)
        ):
            raise PlanningError("INVALID_AGENT_NAME")
        names[record.agent_id] = name
        keys[record.agent_id] = {name.lower(), sanitize_agent_name(name).lower()}
    # Union lookup aliases without a quadratic scan of unrelated agents.
    parents = {key: key for key in ids}

    def root(key: int) -> int:
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    owners: dict[str, int] = {}
    for key in sorted(ids):
        for lookup in keys[key]:
            if lookup in owners:
                parents[root(key)] = root(owners[lookup])
            else:
                owners[lookup] = key
    groups: dict[int, list[int]] = {}
    for key in sorted(ids):
        groups.setdefault(root(key), []).append(key)
    conflicts = tuple(
        sorted(tuple(group) for group in groups.values() if len(group) > 1)
    )
    return AgentNamePlan(names, conflicts)


@dataclass(frozen=True, slots=True)
class WindowRecord:
    row_id: int
    source: str
    window_uuid: str
    display_name: str
    bindings: tuple[str, ...] = ()
    expired: bool = False


@dataclass(frozen=True, slots=True)
class WindowPlan:
    targets: Mapping[int, str]
    unresolved: tuple[int, ...]


def plan_windows(
    records: Sequence[WindowRecord],
    choices: Mapping[int, str] | None = None,
    *,
    prior_targets: Mapping[int, str] | None = None,
    uuid_factory: Callable[[], str] | None = None,
) -> WindowPlan:
    """No automatic collision winner; generated choices replay from receipt."""
    choices = choices or {}
    prior_targets = prior_targets or {}
    factory = uuid_factory or (lambda: uuid4().hex)
    ids = {record.row_id for record in records}
    if (
        len(ids) != len(records)
        or any(type(key) is not int or key <= 0 for key in ids)
        or (set(choices) | set(prior_targets)) - ids
    ):
        raise PlanningError("INVALID_WINDOW_IDS")
    counts: dict[str, int] = {}
    for record in records:
        if (
            not isinstance(record.window_uuid, str)
            or not record.window_uuid
            or len(record.window_uuid) > 64
        ):
            raise PlanningError("INVALID_WINDOW_UUID")
        counts[record.window_uuid] = counts.get(record.window_uuid, 0) + 1
    targets: dict[int, str] = {}
    unresolved: set[int] = set()
    for record in sorted(records, key=lambda row: row.row_id):
        choice = choices.get(record.row_id)
        if choice is None and counts[record.window_uuid] > 1:
            unresolved.add(record.row_id)
            continue
        if choice is None or choice == "keep":
            value = record.window_uuid
        elif choice == "generate":
            if record.row_id in prior_targets:
                value = prior_targets[record.row_id]
            else:
                for _attempt in range(64):
                    value = factory()
                    if value not in counts and value not in targets.values():
                        break
                else:
                    raise PlanningError("WINDOW_UUID_COLLISION")
        elif isinstance(choice, str):
            value = choice
        else:
            raise PlanningError("INVALID_WINDOW_CHOICE")
        if not isinstance(value, str) or not value or len(value) > 64:
            raise PlanningError("INVALID_WINDOW_UUID")
        if record.row_id in prior_targets and value != prior_targets[record.row_id]:
            raise PlanningError("WINDOW_PLAN_CHANGED")
        targets[record.row_id] = value
    for value in set(targets.values()):
        duplicates = {key for key, target in targets.items() if target == value}
        if len(duplicates) > 1:
            unresolved.update(duplicates)
    return WindowPlan(
        {key: value for key, value in targets.items() if key not in unresolved},
        tuple(sorted(unresolved)),
    )


def validate_roster(values: Any) -> tuple[str, ...]:
    if (
        not isinstance(values, (tuple, list))
        or not values
        or any(not isinstance(value, str) or not value.strip() for value in values)
        or len(set(values)) != len(values)
    ):
        raise PlanningError("INVALID_WRITER_ROSTER")
    return tuple(sorted(values))
