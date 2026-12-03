#!/usr/bin/env python3
"""Safely merge ORRERY Telemetry hooks and permissions into Claude settings."""

from __future__ import annotations

import argparse
import copy
import difflib
import hashlib
import json
import os
import pathlib
import shlex
import shutil
import stat
import sys
import tempfile
from datetime import datetime, timezone
from typing import Any, Optional, Tuple


HOOKS_TOKEN = "__AGENTSTACK_HOOKS_DIR__"
BIN_TOKEN = "__AGENTSTACK_BIN_DIR__"
SKILLS_TOKEN = "__AGENTSTACK_SKILLS_DIR__"
IRREVERSIBLE_SESSION_END_WORDS = ("retire", "kill", "hard_delete")
PERMISSION_KINDS = ("allow", "deny", "additionalDirectories")
PRODUCT_MCP_PREFIX = "mcp__orrery-mail__"
LEGACY_PRODUCT_MCP_PREFIXES = ("mcp__mcp-agent-mail__", "mcp__agent_mail__")
HookKey = Tuple[str, Optional[str], str]
SettingsTarget = Tuple[pathlib.Path, pathlib.Path]


class MergeError(RuntimeError):
    """Expected merge failure that must not rewrite settings."""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Safely merge or remove ORRERY Telemetry settings entries.",
    )
    parser.add_argument("--settings", required=True, help="Claude settings.json path")
    parser.add_argument("--template", help="settings.template.json path")
    parser.add_argument("--hooks-dir", required=True, help="Installed hooks directory")
    parser.add_argument("--bin-dir", help="Installed bin directory (for permission rules)")
    parser.add_argument(
        "--skills-dir",
        help="Installed skills directory (made readable to agents; also used to "
        "remove the legacy unsupported setting)",
    )
    parser.add_argument(
        "--claude-skills-dir",
        help="Claude Code skills directory whose links into --skills-dir are "
        "made readable too",
    )
    parser.add_argument("--backup-dir", required=True, help="Backup root directory")
    parser.add_argument("--manifest", help="Install manifest containing prior settings ownership")
    parser.add_argument(
        "--existing-result",
        help="Prior merge result, which can contain changes made since the manifest was written",
    )
    parser.add_argument("--result-json", help="Write machine-readable operation result")
    parser.add_argument("--dry-run", action="store_true", help="Print diff without writing")
    parser.add_argument("--remove", action="store_true", help="Remove recorded agentstack entries")
    parser.add_argument(
        "--pinned-settings", action="store_true",
        help="Require --settings to still identify the recorded physical path",
    )
    parser.add_argument(
        "--installed-entries",
        help="Per-settings-file hook history used to respect deliberate removals",
    )
    parser.add_argument(
        "--restore-removed",
        action="store_true",
        help="Re-add template entries even if they were removed on purpose",
    )
    return parser.parse_args()


def sha256_bytes(raw: bytes | None) -> str | None:
    if raw is None:
        return None
    return hashlib.sha256(raw).hexdigest()


def dump_settings(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def read_settings(path: pathlib.Path) -> tuple[dict[str, Any], bytes | None]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}, None

    if raw.strip() == b"":
        return {}, raw

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MergeError(f"settings is not valid UTF-8: {path}") from exc

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MergeError(f"settings is not valid JSON: {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise MergeError(f"settings top-level value must be an object: {path}")

    return data, raw


def render_template(path: pathlib.Path, hooks_dir: pathlib.Path,
                    bin_dir: pathlib.Path | None,
                    skills_dir: pathlib.Path | None = None) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise MergeError(f"template not found: {path}") from exc

    rendered = text.replace(HOOKS_TOKEN, str(hooks_dir))
    if BIN_TOKEN in rendered:
        if bin_dir is None:
            raise MergeError(f"template uses {BIN_TOKEN} but --bin-dir was not given")
        rendered = rendered.replace(BIN_TOKEN, str(bin_dir))
    if SKILLS_TOKEN in rendered:
        if skills_dir is None:
            raise MergeError(f"template uses {SKILLS_TOKEN} but --skills-dir was not given")
        rendered = rendered.replace(SKILLS_TOKEN, str(skills_dir))
    try:
        data = json.loads(rendered)
    except json.JSONDecodeError as exc:
        raise MergeError(f"template is not valid JSON after token replacement: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise MergeError(f"template top-level value must be an object: {path}")
    return data


def load_template_permissions(template: dict[str, Any], path: pathlib.Path) -> dict[str, list[str]]:
    permissions = template.get("permissions", {})
    if not isinstance(permissions, dict):
        raise MergeError(f"template permissions must be an object: {path}")
    checked: dict[str, list[str]] = {}
    for kind in PERMISSION_KINDS:
        rules = permissions.get(kind, [])
        if not isinstance(rules, list):
            raise MergeError(f"template permissions.{kind} must be an array: {path}")
        for rule in rules:
            if not isinstance(rule, str) or not rule:
                raise MergeError(f"template permissions.{kind} entries must be non-empty strings: {path}")
        checked[kind] = rules
    return checked


def load_template_hooks(data: dict[str, Any], path: pathlib.Path) -> dict[str, list[dict[str, Any]]]:
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        raise MergeError(f"template hooks must be an object: {path}")

    checked: dict[str, list[dict[str, Any]]] = {}
    for event, entries in hooks.items():
        if not isinstance(event, str):
            raise MergeError(f"template hook event must be a string: {path}")
        if not isinstance(entries, list):
            raise MergeError(f"template hooks.{event} must be an array: {path}")
        checked_entries: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise MergeError(f"template hooks.{event} entries must be objects: {path}")
            validate_hook_entry(entry, f"template hooks.{event}")
            checked_entries.append(entry)
        checked[event] = checked_entries

    validate_session_end_safety(checked)
    return checked


def validate_hook_entry(entry: dict[str, Any], where: str) -> None:
    hooks = entry.get("hooks")
    if not isinstance(hooks, list) or not hooks:
        raise MergeError(f"{where} entry must contain a non-empty hooks array")
    for hook in hooks:
        if not isinstance(hook, dict):
            raise MergeError(f"{where} hooks must be objects")
        if hook.get("type") == "command" and not isinstance(hook.get("command"), str):
            raise MergeError(f"{where} command hook must have a string command")


def validate_session_end_safety(template_hooks: dict[str, list[dict[str, Any]]]) -> None:
    for entry in template_hooks.get("SessionEnd", []):
        for command in command_values(entry):
            lowered = command.lower()
            for word in IRREVERSIBLE_SESSION_END_WORDS:
                if word in lowered:
                    raise MergeError(f"refusing irreversible SessionEnd command: {command}")


def command_values(entry: dict[str, Any]) -> list[str]:
    commands: list[str] = []
    hooks = entry.get("hooks", [])
    if not isinstance(hooks, list):
        return commands
    for hook in hooks:
        if isinstance(hook, dict) and hook.get("type") == "command":
            command = hook.get("command")
            if isinstance(command, str):
                commands.append(command)
    return commands


def matcher_value(entry: dict[str, Any]) -> str | None:
    matcher = entry.get("matcher")
    return matcher if isinstance(matcher, str) else None


def current_product_rule(rule: str) -> str:
    for prefix in LEGACY_PRODUCT_MCP_PREFIXES:
        if rule.startswith(prefix):
            return PRODUCT_MCP_PREFIX + rule[len(prefix):]
    return rule


def canonical_matcher(matcher: str | None) -> frozenset[str] | None:
    if matcher is None:
        return None
    return frozenset(current_product_rule(part) for part in matcher.split("|"))


def migrate_legacy_hook_matchers(
    settings: dict[str, Any],
    template_hooks: dict[str, list[dict[str, Any]]],
    owned_entries: set[tuple[str, str | None, str]],
) -> list[dict[str, str | None]]:
    """Replace installer-owned legacy matchers with the current matcher.

    The new matcher intentionally retains old tool prefixes as runtime
    compatibility aliases. Canonical comparison collapses those aliases, so
    an entry installed by an older release is updated in place rather than
    duplicated beside the new one.
    """
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return []
    migrated: list[dict[str, str | None]] = []
    for event, template_entries in template_hooks.items():
        entries = hooks.get(event)
        if not isinstance(entries, list):
            continue
        for template_entry in template_entries:
            desired = matcher_value(template_entry)
            desired_commands = set(command_values(template_entry))
            if desired is None or not desired_commands:
                continue
            desired_canonical = canonical_matcher(desired)
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                existing = matcher_value(entry)
                if existing == desired:
                    continue
                if canonical_matcher(existing) != desired_canonical:
                    continue
                commands = command_values(entry)
                if not desired_commands.intersection(commands):
                    continue
                # Keep the old spelling if migration would make distinct
                # commands share the same ownership key.
                if any(command_exists(entries, desired, command) for command in commands):
                    continue
                entry["matcher"] = desired
                migrated.append(entry_key(event, existing, sorted(desired_commands)[0]))
                for command in commands:
                    previous = (event, existing, command)
                    if previous in owned_entries:
                        owned_entries.remove(previous)
                        owned_entries.add((event, desired, command))
    return migrated


def entry_key(event: str, matcher: str | None, command: str) -> dict[str, str | None]:
    return {"event": event, "matcher": matcher, "command": command}


def key_tuple(key: dict[str, Any]) -> tuple[str, str | None, str]:
    event = key.get("event")
    command = key.get("command")
    matcher = key.get("matcher")
    if not isinstance(event, str) or not isinstance(command, str):
        raise MergeError("manifest entry keys must include string event and command")
    if matcher is not None and not isinstance(matcher, str):
        raise MergeError("manifest entry matcher must be a string or null")
    return event, matcher, command


def ensure_target_hooks(settings: dict[str, Any]) -> dict[str, Any]:
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise MergeError("settings hooks must be an object; refusing to repair it")
    return hooks


def event_entries(hooks: dict[str, Any], event: str) -> list[dict[str, Any]]:
    entries = hooks.setdefault(event, [])
    if not isinstance(entries, list):
        raise MergeError(f"settings hooks.{event} must be an array; refusing to repair it")
    for entry in entries:
        if not isinstance(entry, dict):
            raise MergeError(f"settings hooks.{event} entries must be objects")
        validate_hook_entry(entry, f"settings hooks.{event}")
    return entries


def command_exists(entries: list[dict[str, Any]], matcher: str | None, command: str) -> bool:
    for entry in entries:
        if matcher_value(entry) != matcher:
            continue
        if command in command_values(entry):
            return True
    return False


def absolute_path(raw: str) -> pathlib.Path:
    return pathlib.Path(os.path.abspath(os.path.expanduser(raw)))


def require_physical_settings_path(path: pathlib.Path) -> None:
    if path.resolve() != path:
        raise MergeError(f"recorded settings path now resolves to a different location: {path}")


def history_keys(raw: Any) -> set[HookKey]:
    keys = set()
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, str) and entry.count("\t") >= 2:
                event, matcher, command = entry.split("\t", 2)
                keys.add((event, matcher or None, command))
    return keys


def load_hook_history(
    path: pathlib.Path | None, legacy_target: pathlib.Path | None,
) -> tuple[dict[pathlib.Path, set[HookKey]], dict[str, Any]]:
    """Read the hooks previously seen in each settings file."""
    if path is None or not path.is_file():
        return {}, {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, {}
    if not isinstance(data, dict):
        return {}, {}
    recovered = data.get("uninstall_recoveries", {})
    if not isinstance(recovered, dict):
        recovered = {}
    by_path = data.get("installed_entry_keys_by_settings")
    if isinstance(by_path, dict):
        seen = {pathlib.Path(raw): history_keys(keys) for raw, keys in by_path.items() if raw}
        return seen, recovered
    # The old file had no target. Only a single recorded settings path can
    # establish where its history belongs.
    if legacy_target is not None:
        return {legacy_target: history_keys(data.get("installed_entry_keys"))}, recovered
    return {}, recovered


def serialize_history_keys(keys: set[HookKey]) -> list[str]:
    return sorted("\t".join((event, matcher or "", command)) for event, matcher, command in keys)


def confirmed_hook_recoveries(raw: Any, settings_raw: bytes | None) -> set[HookKey]:
    if not isinstance(raw, dict):
        return set()
    confirmed = history_keys(raw.get("confirmed_entry_keys"))
    # Older recoveries stored the pending receipt directly. Its hash can
    # establish that a settings write succeeded before history was published.
    pending = raw.get("pending", raw)
    if (
        settings_raw is not None and isinstance(pending, dict)
        and pending.get("settings_sha256") == sha256_bytes(settings_raw)
    ):
        confirmed.update(history_keys(pending.get("removed_entry_keys")))
    return confirmed


def canonical_hook_key(key: HookKey) -> tuple[str, frozenset[str] | None, str]:
    event, matcher, command = key
    return event, canonical_matcher(matcher), command


def merge_template_entries(
    original: dict[str, Any],
    template_hooks: dict[str, list[dict[str, Any]]],
    previously_installed: set[HookKey] | None = None,
    restore_removed: bool = False,
) -> tuple[dict[str, Any], dict[str, list[dict[str, str | None]]]]:
    settings = copy.deepcopy(original)
    hooks = ensure_target_hooks(settings)
    added: list[dict[str, str | None]] = []
    skipped_existing: list[dict[str, str | None]] = []
    respected_removals: list[dict[str, str | None]] = []
    seen = {canonical_hook_key(key) for key in previously_installed or ()}

    for event, template_entries in template_hooks.items():
        if not template_entries:
            continue
        entries = event_entries(hooks, event)
        for template_entry in template_entries:
            matcher = matcher_value(template_entry)
            commands = command_values(template_entry)
            if not commands:
                raise MergeError(f"template hooks.{event} entry has no command hooks")

            missing_commands = [
                command for command in commands if not command_exists(entries, matcher, command)
            ]
            deliberate = set()
            if not restore_removed:
                deliberate = {
                    command for command in missing_commands
                    if canonical_hook_key((event, matcher, command)) in seen
                }
                missing_commands = [command for command in missing_commands if command not in deliberate]
            for command in commands:
                key = entry_key(event, matcher, command)
                if command in missing_commands:
                    added.append(key)
                elif command in deliberate:
                    respected_removals.append(key)
                else:
                    skipped_existing.append(key)

            if not missing_commands:
                continue

            new_entry = copy.deepcopy(template_entry)
            if len(missing_commands) != len(commands):
                new_hooks = []
                for hook in new_entry.get("hooks", []):
                    if (
                        isinstance(hook, dict)
                        and hook.get("type") == "command"
                        and hook.get("command") not in missing_commands
                    ):
                        continue
                    new_hooks.append(hook)
                new_entry["hooks"] = new_hooks
            entries.append(new_entry)

    return settings, {
        "added_entries": added,
        "skipped_existing": skipped_existing,
        "respected_removals": respected_removals,
    }


def ensure_target_permissions(settings: dict[str, Any], kind: str) -> list[str]:
    permissions = settings.setdefault("permissions", {})
    if not isinstance(permissions, dict):
        raise MergeError("settings permissions must be an object; refusing to repair it")
    rules = permissions.setdefault(kind, [])
    if not isinstance(rules, list):
        raise MergeError(f"settings permissions.{kind} must be an array; refusing to repair it")
    for rule in rules:
        if not isinstance(rule, str):
            raise MergeError(f"settings permissions.{kind} entries must be strings")
    return rules


def merge_permissions(
    settings: dict[str, Any],
    template_permissions: dict[str, list[str]],
) -> dict[str, dict[str, list[str]]]:
    """Append missing rules; never reorder, rewrite or drop the user's own."""
    added: dict[str, list[str]] = {kind: [] for kind in PERMISSION_KINDS}
    skipped: dict[str, list[str]] = {kind: [] for kind in PERMISSION_KINDS}
    for kind in PERMISSION_KINDS:
        template_rules = template_permissions.get(kind, [])
        if not template_rules:
            continue
        rules = ensure_target_permissions(settings, kind)
        for rule in template_rules:
            if rule in rules:
                skipped[kind].append(rule)
                continue
            rules.append(rule)
            added[kind].append(rule)
    # Do not leave an empty permissions object behind if nothing was added.
    permissions = settings.get("permissions")
    if isinstance(permissions, dict):
        for kind in list(permissions.keys()):
            if permissions[kind] == [] and kind in PERMISSION_KINDS:
                del permissions[kind]
        if not permissions:
            del settings["permissions"]
    return {"added": added, "skipped_existing": skipped}


def migrate_legacy_permissions(
    settings: dict[str, Any],
    owned_permissions: dict[str, set[str]],
) -> dict[str, list[str]]:
    """Rename exact permission rules shipped under the former MCP key."""
    migrated: dict[str, list[str]] = {kind: [] for kind in PERMISSION_KINDS}
    permissions = settings.get("permissions")
    if not isinstance(permissions, dict):
        return migrated
    for kind in PERMISSION_KINDS:
        rules = permissions.get(kind)
        if not isinstance(rules, list):
            continue
        owned = owned_permissions[kind]
        user_rules = {
            current_product_rule(rule)
            for rule in rules
            if isinstance(rule, str) and rule not in owned
        }
        # A user-supplied spelling takes precedence when aliases collapse
        # into one rule.
        owned.difference_update({
            rule for rule in owned if current_product_rule(rule) in user_rules
        })
        rewritten: list[Any] = []
        for rule in rules:
            replacement = current_product_rule(rule) if isinstance(rule, str) else rule
            if replacement != rule:
                migrated[kind].append(rule)
                if rule in owned:
                    owned.remove(rule)
                    if replacement not in user_rules:
                        owned.add(replacement)
            if (
                isinstance(replacement, str)
                and replacement.startswith(PRODUCT_MCP_PREFIX)
                and replacement in rewritten
            ):
                continue
            rewritten.append(replacement)
        permissions[kind] = rewritten
    return migrated


def remove_permissions(
    settings: dict[str, Any],
    allowed: dict[str, set[str]],
) -> dict[str, list[str]]:
    """Remove only the rules this installer recorded as its own."""
    removed: dict[str, list[str]] = {kind: [] for kind in PERMISSION_KINDS}
    permissions = settings.get("permissions")
    if not isinstance(permissions, dict):
        return removed
    for kind in PERMISSION_KINDS:
        targets = allowed[kind]
        if not targets:
            continue
        rules = permissions.get(kind)
        if not isinstance(rules, list):
            continue
        kept = []
        for rule in rules:
            if isinstance(rule, str) and rule in targets:
                removed[kind].append(rule)
            else:
                kept.append(rule)
        if not removed[kind]:
            continue
        if kept:
            permissions[kind] = kept
        else:
            del permissions[kind]
    if not permissions and any(removed.values()):
        del settings["permissions"]
    return removed


def recorded_permissions(merge: dict[str, Any]) -> dict[str, list[str]]:
    raw = merge.get("permissions", {})
    if not isinstance(raw, dict):
        raise MergeError("manifest settings_merge.permissions must be an object")
    owned = raw.get("owned", raw.get("added", {}))
    if not isinstance(owned, dict):
        raise MergeError("recorded settings permission ownership must be an object")
    result: dict[str, list[str]] = {}
    for kind in PERMISSION_KINDS:
        rules = owned.get(kind, [])
        if not isinstance(rules, list):
            raise MergeError(f"recorded settings permission ownership for {kind} must be an array")
        result[kind] = [rule for rule in rules if isinstance(rule, str)]
    return result


def linked_skill_directories(
    skills_dir: pathlib.Path,
    claude_skills_dir: pathlib.Path,
) -> list[str]:
    """Claude skill links the installer made into the installed skills.

    Claude Code checks both the path it was given and the symlink's target, so
    a read through ~/.claude/skills/<name> needs that link listed as well as
    the installed directory.  A user's own skill of the same name is not a
    link into the install, and is never listed.
    """
    linked: list[str] = []
    for skill_file in sorted(skills_dir.glob("*/SKILL.md")):
        source = skill_file.parent
        link = claude_skills_dir / source.name
        if link.is_symlink() and os.path.realpath(link) == os.path.realpath(source):
            linked.append(str(link))
    return linked


def skills_dir_key(skills_dir: pathlib.Path) -> str:
    return str(skills_dir)


def migrate_legacy_skills_directory(
    settings: dict[str, Any],
    skills_dir: pathlib.Path,
) -> dict[str, list[str]]:
    value = skills_dir_key(skills_dir)
    removed = remove_skills_directories(settings, {value})["removed"]
    return {"added": [], "skipped_existing": [], "removed_legacy": removed}


def path_under(path: str, root: pathlib.Path) -> bool:
    if not path.startswith(("/", "~")):
        return False
    candidate = os.path.abspath(os.path.expanduser(path))
    root_abs = os.path.abspath(os.path.expanduser(str(root)))
    try:
        return os.path.commonpath([candidate, root_abs]) == root_abs
    except ValueError:
        return False


def command_owned_by_hooks_dir(command: str, hooks_dir: pathlib.Path) -> bool:
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    return any(path_under(token, hooks_dir) for token in tokens)


def read_merge_records(
    path: str | None, *, manifest: bool = False, missing_ok: bool = False
) -> list[dict[str, Any]]:
    if path is None:
        return []
    try:
        data = json.loads(pathlib.Path(path).expanduser().read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if missing_ok:
            return []
        raise MergeError(f"settings ownership record not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise MergeError(f"settings ownership record is not valid JSON: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise MergeError(f"settings ownership record must be an object: {path}")

    record = data.get("settings_merge") if manifest else data
    if not isinstance(record, dict) or record.get("operation", "merge") != "merge":
        return []
    others = record.get("other_settings", [])
    if not isinstance(others, list) or any(
        not isinstance(item, dict) or settings_target(item) is None for item in others
    ):
        raise MergeError(f"invalid settings ownership targets: {path}")
    return [record, *others]


def settings_target(record: dict[str, Any]) -> SettingsTarget | None:
    settings = record.get("settings_path")
    hooks = record.get("hooks_dir")
    if isinstance(settings, str) and settings and isinstance(hooks, str) and hooks:
        return pathlib.Path(settings), absolute_path(hooks)
    return None


def legacy_settings_target(path: pathlib.Path, record: dict[str, Any]) -> pathlib.Path:
    """Pin a legacy alias if its links predate the installer backup."""
    if not path.is_absolute():
        return path
    physical = path.resolve()
    if physical == path:
        return path
    backup = record.get("backup")
    backup_dir = backup.get("backup_dir") if isinstance(backup, dict) else None
    if not isinstance(backup_dir, str):
        return path
    try:
        stamp = pathlib.Path(backup_dir).name.partition("Z")[0]
        timestamp = datetime.strptime(stamp, "%Y%m%dT%H%M%S.%f").replace(tzinfo=timezone.utc)
    except ValueError:
        return path
    backup_ns = int(timestamp.timestamp()) * 10**9 + timestamp.microsecond * 1000
    pending = [path, *path.parents]
    checked = set()
    while pending:
        component = pending.pop()
        if component in checked:
            continue
        checked.add(component)
        try:
            info = component.lstat()
            if stat.S_ISLNK(info.st_mode):
                if info.st_ctime_ns >= backup_ns:
                    return path
                destination = component.parent.resolve() / component.readlink()
                pending.extend((destination, *destination.parents))
        except FileNotFoundError:
            continue
        except OSError:
            return path
    return physical if path.resolve() == physical else path


def records_by_target(records: list[dict[str, Any]]) -> dict[SettingsTarget, list[dict[str, Any]]]:
    targets: dict[SettingsTarget, list[dict[str, Any]]] = {}
    for record in records:
        target = settings_target(record)
        if target is None:
            continue
        if record.get("ownership_version") == 1:
            # A full snapshot can revoke claims that an older manifest still
            # lists. Its physical path stays pinned, even if it now resolves
            # to another location.
            targets[target] = [record]
        else:
            path, hooks = target
            target = legacy_settings_target(path, record), hooks
            targets.setdefault(target, []).append(record)
    return targets


def recorded_entry_keys(merge: dict[str, Any]) -> set[tuple[str, str | None, str]]:
    raw_entries = merge.get("owned_entries", merge.get("added_entries", merge.get("entries", [])))
    if not isinstance(raw_entries, list):
        raise MergeError("recorded settings hook ownership must be an array")
    return {key_tuple(entry) for entry in raw_entries if isinstance(entry, dict)}


def recorded_skills_dirs(merge: dict[str, Any]) -> set[str]:
    raw_skills_dirs = merge.get("skills_dirs", {})
    if raw_skills_dirs in ({}, None):
        return set()
    if not isinstance(raw_skills_dirs, dict):
        raise MergeError("manifest settings_merge.skills_dirs must be an object")
    owned = raw_skills_dirs.get("owned", raw_skills_dirs.get("added", []))
    if not isinstance(owned, list):
        raise MergeError("recorded settings skills directory ownership must be an array")
    return {item for item in owned if isinstance(item, str)}


def read_ownership(
    records: list[dict[str, Any]],
) -> tuple[set[HookKey], dict[str, set[str]], set[str]]:
    entries: set[HookKey] = set()
    permissions: dict[str, set[str]] = {kind: set() for kind in PERMISSION_KINDS}
    skills_dirs: set[str] = set()
    for record in records:
        entries.update(recorded_entry_keys(record))
        for kind, rules in recorded_permissions(record).items():
            permissions[kind].update(rules)
        skills_dirs.update(recorded_skills_dirs(record))
    return entries, permissions, skills_dirs


def serialize_hook_keys(keys: set[HookKey]) -> list[dict[str, str | None]]:
    ordered = sorted(keys, key=lambda key: (key[0], key[1] is not None, key[1] or "", key[2]))
    return [entry_key(*key) for key in ordered]


def archived_record(target: SettingsTarget, records: list[dict[str, Any]]) -> dict[str, Any]:
    entries, permissions, skills_dirs = read_ownership(records)
    return {
        "ownership_version": 1,
        "settings_path": str(target[0]),
        "hooks_dir": str(target[1]),
        "owned_entries": serialize_hook_keys(entries),
        "permissions": {"owned": {kind: sorted(rules) for kind, rules in permissions.items()}},
        "skills_dirs": {"owned": sorted(skills_dirs)},
    }


def should_remove_command(
    event: str,
    matcher: str | None,
    command: str,
    hooks_dir: pathlib.Path,
    allowed_keys: set[tuple[str, str | None, str]] | None,
) -> bool:
    if not command_owned_by_hooks_dir(command, hooks_dir):
        return False
    if allowed_keys is None:
        return True
    return (event, matcher, command) in allowed_keys


def remove_agentstack_entries(
    original: dict[str, Any],
    hooks_dir: pathlib.Path,
    allowed_keys: set[tuple[str, str | None, str]] | None,
) -> tuple[dict[str, Any], dict[str, list[dict[str, str | None]]]]:
    settings = copy.deepcopy(original)
    hooks = settings.get("hooks")
    if hooks is None:
        return settings, {"removed_entries": []}
    if not isinstance(hooks, dict):
        raise MergeError("settings hooks must be an object; refusing to repair it")

    removed: list[dict[str, str | None]] = []
    for event in list(hooks.keys()):
        entries = hooks[event]
        if not isinstance(event, str):
            raise MergeError("settings hook events must be strings")
        if not isinstance(entries, list):
            raise MergeError(f"settings hooks.{event} must be an array; refusing to repair it")

        new_entries: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise MergeError(f"settings hooks.{event} entries must be objects")
            validate_hook_entry(entry, f"settings hooks.{event}")
            matcher = matcher_value(entry)
            kept_hooks: list[Any] = []
            removed_from_entry = False
            for hook in entry.get("hooks", []):
                if (
                    isinstance(hook, dict)
                    and hook.get("type") == "command"
                    and isinstance(hook.get("command"), str)
                    and should_remove_command(
                        event,
                        matcher,
                        hook["command"],
                        hooks_dir,
                        allowed_keys,
                    )
                ):
                    removed.append(entry_key(event, matcher, hook["command"]))
                    removed_from_entry = True
                    continue
                kept_hooks.append(hook)

            if kept_hooks:
                if removed_from_entry:
                    new_entry = copy.deepcopy(entry)
                    new_entry["hooks"] = kept_hooks
                    new_entries.append(new_entry)
                else:
                    new_entries.append(entry)
            elif not removed_from_entry:
                new_entries.append(entry)

        if new_entries:
            hooks[event] = new_entries
        elif entries:
            del hooks[event]

    if not hooks and removed:
        del settings["hooks"]

    return settings, {"removed_entries": removed}


def remove_skills_directories(
    settings: dict[str, Any],
    allowed_dirs: set[str],
) -> dict[str, list[str]]:
    if not allowed_dirs:
        return {"removed": []}

    raw_skills_dirs = settings.get("skillsDirectories")
    if raw_skills_dirs is None:
        return {"removed": []}
    if not isinstance(raw_skills_dirs, list):
        raise MergeError("settings skillsDirectories must be an array; refusing to repair it")
    for item in raw_skills_dirs:
        if not isinstance(item, str):
            raise MergeError("settings skillsDirectories entries must be strings")

    removed: list[str] = []
    kept: list[str] = []
    for item in raw_skills_dirs:
        if item in allowed_dirs:
            removed.append(item)
        else:
            kept.append(item)

    if kept:
        settings["skillsDirectories"] = kept
    elif removed:
        del settings["skillsDirectories"]

    return {"removed": removed}


def make_backup(
    settings_path: pathlib.Path,
    backup_root: pathlib.Path,
) -> dict[str, Any]:
    backup_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup_dir = backup_root / stamp
    counter = 0
    while backup_dir.exists():
        counter += 1
        backup_dir = backup_root / f"{stamp}.{counter}"
    backup_dir.mkdir(parents=True)

    backup_file = backup_dir / "settings.json"
    info: dict[str, Any] = {
        "backup_dir": str(backup_dir),
        "backup_path": None,
        "target_was_missing": not settings_path.exists(),
    }
    if settings_path.exists():
        shutil.copy2(settings_path, backup_file)
        info["backup_path"] = str(backup_file)
    else:
        marker = backup_dir / "settings.json.absent"
        marker.write_text(f"missing: {settings_path}\n", encoding="utf-8")
        info["absence_marker"] = str(marker)
    return info


def validate_temp_json(path: pathlib.Path) -> None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise MergeError(f"temporary settings JSON validation failed: {exc}") from exc
    if not isinstance(data, dict):
        raise MergeError("temporary settings JSON top-level value is not an object")


def atomic_write_settings(
    settings_path: pathlib.Path,
    text: str,
    expected_raw: bytes | None,
) -> None:
    require_physical_settings_path(settings_path)
    try:
        current_raw = settings_path.read_bytes()
    except FileNotFoundError:
        current_raw = None
    if current_raw != expected_raw:
        raise MergeError("settings changed during merge; aborting without rewrite")

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{settings_path.name}.",
        suffix=".tmp",
        dir=str(settings_path.parent),
        text=True,
    )
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        validate_temp_json(tmp_path)
        require_physical_settings_path(settings_path)
        os.replace(tmp_path, settings_path)
    except Exception:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise


def atomic_write_json(path: pathlib.Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    json.loads(tmp.read_text(encoding="utf-8"))
    os.replace(tmp, path)


def print_diff(settings_path: pathlib.Path, before: str, after: str) -> None:
    if before == after:
        print("No settings changes needed.")
        return
    diff = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=str(settings_path),
        tofile=f"{settings_path} (proposed)",
    )
    sys.stdout.writelines(diff)


def build_result(
    operation: str,
    settings_path: pathlib.Path,
    hooks_dir: pathlib.Path,
    skills_dir: pathlib.Path | None,
    changed: bool,
    backup: dict[str, Any] | None,
    before_raw: bytes | None,
    after_text: str,
    details: dict[str, Any],
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "operation": operation,
        "settings_path": str(settings_path),
        "hooks_dir": str(hooks_dir),
        "skills_dir": str(skills_dir) if skills_dir else None,
        "changed": changed,
        "backup": backup,
        "before_sha256": sha256_bytes(before_raw),
        "after_sha256": hashlib.sha256(after_text.encode("utf-8")).hexdigest(),
    }
    result.update(details)
    if operation == "merge":
        result["entries"] = details.get("added_entries", [])
    return result


def run() -> int:
    args = parse_args()
    requested_settings = pathlib.Path(args.settings).expanduser()
    if args.pinned_settings:
        require_physical_settings_path(requested_settings)
    settings_path = requested_settings if args.pinned_settings else requested_settings.resolve()
    hooks_dir = absolute_path(args.hooks_dir)
    bin_dir = pathlib.Path(args.bin_dir).expanduser() if args.bin_dir else None
    skills_dir = pathlib.Path(args.skills_dir).expanduser() if args.skills_dir else None
    claude_skills_dir = (
        pathlib.Path(args.claude_skills_dir).expanduser() if args.claude_skills_dir else None
    )
    backup_dir = pathlib.Path(args.backup_dir).expanduser()
    if not args.remove and not args.template:
        raise MergeError("--template is required unless --remove is used")

    original, before_raw = read_settings(settings_path)
    before_text = dump_settings(original)
    manifest_records = read_merge_records(
        args.manifest, manifest=True, missing_ok=not args.remove
    )
    previous_result = args.existing_result or (args.result_json if not args.remove else None)
    result_records = read_merge_records(previous_result, missing_ok=True)
    targets = records_by_target(manifest_records + result_records)
    target = settings_path, hooks_dir
    records = targets.pop(target, [])
    if args.remove and not records and len(manifest_records) == 1:
        legacy = manifest_records[0]
        if "settings_path" not in legacy and "hooks_dir" not in legacy:
            records = [legacy]
    owned_entries, owned_permissions, owned_skills_dirs = read_ownership(records)
    history_path = absolute_path(args.installed_entries) if args.installed_entries else None
    recorded_paths = {scope[0] for scope in targets}
    if records:
        recorded_paths.add(settings_path)
    legacy_target = next(iter(recorded_paths)) if len(recorded_paths) == 1 else None
    history, recoveries = load_hook_history(history_path, legacy_target)
    recovered = confirmed_hook_recoveries(recoveries.get(str(settings_path)), before_raw)
    recovered_keys = {canonical_hook_key(key) for key in recovered}
    seen_hooks = {
        key for key in history.get(settings_path, set()) | owned_entries
        if canonical_hook_key(key) not in recovered_keys
    }

    if args.remove:
        constrained = args.manifest is not None or args.existing_result is not None
        allowed_keys = owned_entries if constrained else None
        if not constrained and skills_dir:
            owned_skills_dirs.add(skills_dir_key(skills_dir))
        if constrained and not owned_entries:
            merged, details = copy.deepcopy(original), {"removed_entries": []}
        else:
            merged, details = remove_agentstack_entries(original, hooks_dir, allowed_keys)
        details["skills_dirs"] = remove_skills_directories(merged, owned_skills_dirs)
        details["permissions"] = {
            "removed": remove_permissions(merged, owned_permissions)
        }
        operation = "remove"
    else:
        template_path = pathlib.Path(args.template).expanduser()
        template = render_template(template_path, hooks_dir, bin_dir, skills_dir)
        template_hooks = load_template_hooks(template, template_path)
        template_permissions = load_template_permissions(template, template_path)
        if skills_dir and claude_skills_dir:
            template_permissions["additionalDirectories"] = [
                *template_permissions["additionalDirectories"],
                *linked_skill_directories(skills_dir, claude_skills_dir),
            ]
        migrated_original = copy.deepcopy(original)
        migrated_matchers = migrate_legacy_hook_matchers(
            migrated_original, template_hooks, owned_entries
        )
        migrated_permissions = migrate_legacy_permissions(
            migrated_original, owned_permissions
        )
        merged, details = merge_template_entries(
            migrated_original,
            template_hooks,
            previously_installed=seen_hooks,
            restore_removed=args.restore_removed,
        )
        details["skills_dirs"] = (
            migrate_legacy_skills_directory(merged, skills_dir)
            if skills_dir
            else {"added": [], "skipped_existing": [], "removed_legacy": []}
        )
        details["migrated_legacy_matchers"] = migrated_matchers
        details["permissions"] = merge_permissions(
            merged, template_permissions
        )
        details["permissions"]["migrated_legacy"] = migrated_permissions
        # A complete snapshot supersedes legacy additions and revoked claims.
        details["ownership_version"] = 1
        if targets:
            details["other_settings"] = [
                archived_record(scope, previous) for scope, previous in sorted(targets.items())
            ]
        added_keys = {key_tuple(entry) for entry in details["added_entries"]}
        if owned_entries - added_keys:
            details["owned_entries"] = serialize_hook_keys(owned_entries | added_keys)
        added_permissions = details["permissions"]["added"]
        if any(owned_permissions[kind] - set(added_permissions[kind]) for kind in PERMISSION_KINDS):
            details["permissions"]["owned"] = {
                kind: sorted(owned_permissions[kind].union(added_permissions[kind]))
                for kind in PERMISSION_KINDS
            }
        if owned_skills_dirs:
            details["skills_dirs"]["owned"] = sorted(owned_skills_dirs)
        operation = "merge"

    after_text = dump_settings(merged)
    changed = before_text != after_text

    if args.dry_run:
        print_diff(settings_path, before_text, after_text)
        return 0

    history_data = None
    pending_keys = set()
    if history_path is not None:
        if operation == "merge":
            seen_hooks |= {
                key_tuple(key) for key in details["added_entries"] + details["skipped_existing"]
            }
            recoveries.pop(str(settings_path), None)
        else:
            pending_keys = {key_tuple(key) for key in details["removed_entries"]}
            removed = {canonical_hook_key(key) for key in recovered | pending_keys}
            seen_hooks = {key for key in seen_hooks if canonical_hook_key(key) not in removed}
            if recovered or pending_keys:
                receipt: dict[str, Any] = {"confirmed_entry_keys": serialize_history_keys(recovered)}
                if pending_keys:
                    receipt["pending"] = {
                        "settings_sha256": sha256_bytes(after_text.encode("utf-8")),
                        "removed_entry_keys": serialize_history_keys(pending_keys),
                    }
                recoveries[str(settings_path)] = receipt
            else:
                recoveries.pop(str(settings_path), None)
        history[settings_path] = seen_hooks
        history_data = {
            "installed_entry_keys_by_settings": {
                str(path): serialize_history_keys(keys)
                for path, keys in history.items() if keys
            },
        }
        if recoveries:
            history_data["uninstall_recoveries"] = recoveries

    backup = None
    if changed:
        require_physical_settings_path(settings_path)
        backup = make_backup(settings_path, backup_dir)
    if history_path is not None and history_data is not None and pending_keys:
        # A pending receipt precedes the settings write so an interrupted
        # write can be retried safely.
        atomic_write_json(history_path, history_data)
    if changed:
        atomic_write_settings(settings_path, after_text, before_raw)
    if history_path is not None and history_data is not None:
        if pending_keys:
            recoveries[str(settings_path)] = {
                "confirmed_entry_keys": serialize_history_keys(recovered | pending_keys),
            }
        atomic_write_json(history_path, history_data)

    result = build_result(
        operation,
        settings_path,
        hooks_dir,
        skills_dir,
        changed,
        backup,
        before_raw,
        after_text,
        details,
    )
    if args.result_json:
        atomic_write_json(pathlib.Path(args.result_json).expanduser(), result)
    print(json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True))
    return 0


def main() -> int:
    try:
        return run()
    except MergeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
