"""Non-secret Codex CLI catalog discovery and the shared child model contract.

Discovery is not account authorization. Local metadata supplies choices.
Listed IDs resolve aliases. Only fresh rows supply effort policy. Bounded,
cached probes use the spawner's CLI resolver and child environment
to select the default; no network, credentials or model instruction text is read.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import stat
import sys
import threading
import time

DEFAULT_MODEL = "gpt-6.1-sol"  # Preferred default, independent of catalog ordering.
FALLBACK_MODEL = "gpt-6-sol"
# Keep the preferred Sol generation first, then the observed working free-plan
# Luna, then older Terra/Luna coding models. This is product preference, not
# cache order or a claim that a plan always authorizes these IDs.
DEFAULT_CANDIDATES = (DEFAULT_MODEL, FALLBACK_MODEL, "gpt-6-luna",
                      "gpt-5.6-terra", "gpt-5.6-luna")
DEFAULT_MODEL_NOTE = (
    "GPT-6.1 Sol is unavailable in the selected CLI or fresh local catalog; the omitted model "
    "starts from gpt-6-sol. Update Codex CLI to 0.159.0 or later "
    "(npm install -g @openai/codex@latest), then refresh its model catalog."
)
DEFAULT_MODELS = (
    DEFAULT_MODEL, FALLBACK_MODEL, "gpt-6-astra", "gpt-5.6-sol", "gpt-5.6-terra",
    "gpt-5.6-luna", "gpt-6-luna",
)
# Listed models shown under NEW AGENT's "more models" fold. A fixed table (a product
# call), not a version comparison; the default is never folded, and models the
# catalog hides (`visibility` other than "list") never reach this list at all.
BUNDLED_OVERFLOW = ("gpt-5.6-sol", "gpt-5.6-luna", "gpt-5.5")
ALIASES = {"sol": DEFAULT_MODEL, "luna": "gpt-6-luna",
           "astra": "gpt-6-astra", "terra": "gpt-5.6-terra"}
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
_EFFORT_TOKEN_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
DEFAULT_EFFORT = "xhigh"
MODEL_RE = re.compile(r"gpt-[a-z0-9]+(?:[._-][a-z0-9]+)*")
MAX_BYTES = 2 * 1024 * 1024
MAX_MODELS = 256
CACHE_TTL_SECONDS = 300  # Codex CLI rust-v0.154.0 models-manager default.
MAX_CACHE_LINK_HOPS = 8  # Nesting depth of Codex children whose catalog is still read.

CLI_MIN_VERSION = (0, 159, 0)
CLI_VERSION_TIMEOUT_SECONDS = 2
CLI_POLICY_TIMEOUT_SECONDS = 18  # Same 15s selection budget as spawn, plus cleanup.
CLI_VERSION_CACHE_SECONDS = 60


@dataclass(frozen=True)
class LauncherPolicy:
    binary: str = ""
    version: tuple[int, int, int] | None = None
    shell: str = ""


_VERSION_CACHE: dict[tuple, tuple[float, LauncherPolicy, tuple]] = {}
_VERSION_LOCK = threading.Lock()


def _file_identity(path: str | Path) -> tuple:
    try:
        info = os.stat(path)
        return (os.path.realpath(path), info.st_dev, info.st_ino, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns)
    except OSError:
        return ()


def _capture(command: list[str], timeout: float) -> bytes | None:
    process = None
    try:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   start_new_session=os.name == "posix")
        output, _ = process.communicate(timeout=timeout)
        return output if process.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        if process is not None:
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                pass
            process.communicate()
        return None


def _parse_version(output: bytes | None) -> tuple[int, int, int] | None:
    if output is None:
        return None
    match = re.search(rb"^codex-cli ([0-9]+)\.([0-9]+)\.([0-9]+)(?:[-+][^\s]+)?\s*$", output, re.MULTILINE)
    try:
        return tuple(int(part) for part in match.groups()) if match else None
    except ValueError:
        return None


def _native_cli_version(binary: str) -> tuple[int, int, int] | None:
    return _parse_version(_capture([binary, "--version"], CLI_VERSION_TIMEOUT_SECONDS))


def _probe_launcher() -> LauncherPolicy:
    if os.name != "posix":
        # Native Windows is the experimental lane; its launcher supplies a path.
        binary = os.environ.get("AGENTSTACK_CODEX_BIN", "").strip()
        return LauncherPolicy(binary, _native_cli_version(binary)) if os.path.isabs(binary) else LauncherPolicy()
    hooks = Path(os.environ.get("AGENTSTACK_HOOKS_DIR", "") or str(Path(__file__).resolve().parents[1] / "hooks"))
    helper = hooks / "codex-bin.sh"
    output = _capture(["/bin/bash", str(helper), "policy"], CLI_POLICY_TIMEOUT_SECONDS)
    if output is None:
        return LauncherPolicy()
    if output.startswith(b"policy-v2\0"):
        # The helper streams candidate outputs over a pipe to avoid even
        # transient filesystem writes. Only the selected (last) probe counts.
        fields = output.rsplit(b"\0", 2)
        if len(fields) == 3:
            fields = [fields[1], fields[0].rsplit(b"\0", 1)[-1], fields[2]]
    else:
        fields = output.split(b"\0", 2)  # Compatibility with installed older helpers.
    if len(fields) != 3:
        return LauncherPolicy()
    try:
        binary, shell = os.fsdecode(fields[0]), os.fsdecode(fields[2])
        return LauncherPolicy(binary, _parse_version(fields[1]) if binary else None, shell)
    except ValueError:
        return LauncherPolicy()


def resolve_launcher() -> LauncherPolicy:
    """Use the spawner's environment -> saved env.sh -> usable PATH resolver.

    All probes run under the same child login shell, PATH setup and guards.
    Memoize successes/failures for 60s; context or executable changes invalidate.
    """
    names = ("HOME", "PATH", "NVM_DIR", "AGENTSTACK_HOME", "AGENTSTACK_HOOKS_DIR",
             "AGENTSTACK_CODEX_BIN", "AGENTSTACK_CHILD_SHELL")
    context = tuple(os.environ.get(name, "") for name in names)
    env_file = Path(os.environ.get("AGENTSTACK_HOME", "") or "~/.agentstack").expanduser() / "env.sh"
    key = (context, _file_identity(env_file), _file_identity(context[5]))
    with _VERSION_LOCK:
        now = time.monotonic()
        cached = _VERSION_CACHE.get(key)
        if (cached is not None and now - cached[0] < CLI_VERSION_CACHE_SECONDS
                and cached[2] == _file_identity(cached[1].binary)):
            return cached[1]
        policy = _probe_launcher()
        _VERSION_CACHE.clear()
        _VERSION_CACHE[key] = (time.monotonic(), policy, _file_identity(policy.binary))
        return policy


def cli_version() -> tuple[int, int, int] | None:
    return resolve_launcher().version


@dataclass(frozen=True)
class EffortPolicy:
    supported: tuple[str, ...]
    default: str


_STANDARD = ("low", "medium", "high", "xhigh", "max", "ultra")
BUNDLED_EFFORTS = {
    model: EffortPolicy(_STANDARD, DEFAULT_EFFORT)
    for model in ("gpt-5.6-sol", "gpt-5.6-terra", "gpt-6-astra", "gpt-6-sol", DEFAULT_MODEL)
}
BUNDLED_EFFORTS.update({
    model: EffortPolicy(_STANDARD[:-1], DEFAULT_EFFORT)
    for model in ("gpt-5.6-luna", "gpt-6-luna")
})
BUNDLED_EFFORTS["gpt-5.5"] = EffortPolicy(_STANDARD[:4], DEFAULT_EFFORT)


@dataclass(frozen=True)
class ModelCatalog:
    models: tuple[str, ...]
    source: str
    efforts: dict[str, EffortPolicy]
    error: str = ""
    overflow: tuple[str, ...] = ()
    default_model: str = FALLBACK_MODEL
    note: str = ""
    aliases: dict[str, str] | None = None
    snapshot: CacheSnapshot | None = None


@dataclass(frozen=True)
class CacheSnapshot:
    models: frozenset[str]
    fetched_at: str
    fresh: bool
    timestamp: float
    client_version: tuple[int, int, int] | None
    scope: tuple
    stale_choices: tuple[str, ...]
    # None means the cache lacks tier metadata. An empty map rules out Fast.
    speed_defaults: dict[str, str] | None


_CATALOG_LOCK = threading.Lock()
_LAUNCHER_CHOICES: tuple[CacheSnapshot, dict[str, EffortPolicy], set[str]] | None = None


def _retain_launcher_choices(snapshot: CacheSnapshot | None, discovered: dict[str, EffortPolicy],
                             hidden: set[str], version: tuple[int, int, int] | None, now: float) -> frozenset[str]:
    """Keep the launcher's menu and return presence evidence for default selection."""
    global _LAUNCHER_CHOICES
    if not (snapshot and snapshot.fresh and snapshot.client_version and version):
        _LAUNCHER_CHOICES = None
    elif snapshot.client_version == version:
        extras = {m: p for m, p in discovered.items() if m not in DEFAULT_MODELS}
        _LAUNCHER_CHOICES = (snapshot, extras, hidden.copy())
    elif _LAUNCHER_CHOICES is not None:
        previous, extras, withheld = _LAUNCHER_CHOICES
        if (snapshot.client_version < version == previous.client_version
                and snapshot.scope == previous.scope
                and 0 <= now - previous.timestamp <= CACHE_TTL_SECONDS):
            # Older writers can withdraw choices, never restore removed ones.
            # Remember bundled hides too, since those IDs can bypass discovery.
            withheld.update(hidden.intersection(DEFAULT_MODELS))
            hidden.update(withheld)
            for model in snapshot.models - discovered.keys():
                extras.pop(model, None)
            # Bundled aliases still follow the current CLI fallback.
            for model in tuple(discovered):
                if model not in DEFAULT_MODELS or model in hidden:
                    del discovered[model]
            discovered.update(extras)
            # The older cache may still lower the default, but cannot use that
            # fallback to put a hidden bundled model back on the menu.
            return snapshot.models - (hidden - {DEFAULT_MODEL})
        _LAUNCHER_CHOICES = None
    return snapshot.models if snapshot is not None else frozenset()


def is_model_id(value: object) -> bool:
    return (isinstance(value, str) and len(value) <= 128
            and MODEL_RE.fullmatch(value) is not None)


def _allow_list() -> tuple[str, ...] | None:
    raw = os.environ.get("AGENTSTACK_CODEX_MODELS", "")
    if not raw.strip():
        return None
    values = [value.strip() for value in raw.split(",") if value.strip()]
    if (len(raw) > MAX_MODELS * 129 or not values or len(values) > MAX_MODELS
            or any(not is_model_id(value) for value in values)):
        raise ValueError("AGENTSTACK_CODEX_MODELS contains invalid model IDs")
    return tuple(dict.fromkeys(values))


def read_launcher_setting(name: str, *, install_home: str = "~/.agentstack") -> str:
    """Read the installer's literal assignment when the environment is empty.

    Direct delegate/launcher calls do not necessarily source env.sh. Match the
    project-context reader: never evaluate shell syntax or unrelated settings.
    """
    value = os.environ.get(name, "")
    if value:
        return value
    path = Path(os.environ.get("AGENTSTACK_HOME", "") or install_home).expanduser() / "env.sh"
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(r"^\s*export\s+" + re.escape(name) + r"=(.*)$", line)
            if match:
                values = shlex.split(match[1], comments=True, posix=True)
                return values[0] if len(values) == 1 else ""
    except (OSError, UnicodeError, ValueError):
        pass
    return ""


def normalize_model(raw: str = "", *, launcher: LauncherPolicy | None = None,
                    catalog: ModelCatalog | None = None) -> str:
    """Only unprefixed friendly names are aliases; formal IDs remain exact."""
    if not isinstance(raw, str):
        raise ValueError("invalid Codex model ID")
    value = raw.strip()
    if not value:
        catalog = resolve_catalog(launcher=launcher) if catalog is None else catalog
        if catalog.error:
            raise ValueError(catalog.error)
        model = catalog.default_model
    elif value.lower() in ALIASES:
        catalog = resolve_catalog(launcher=launcher) if catalog is None else catalog
        if catalog.error and "AGENTSTACK_CODEX_DEFAULT_MODEL" not in catalog.error:
            raise ValueError(catalog.error)
        model = (catalog.aliases or ALIASES)[value.lower()]
        if not model:
            raise ValueError(f"Codex catalog has no eligible {value.lower()} model")
    else:
        model = ALIASES.get(value.lower(), value)
    if not is_model_id(model):
        raise ValueError("invalid Codex model ID; use sol / luna / astra / terra / gpt-<id>")
    allowed = _allow_list()
    if allowed is not None and model not in allowed:
        raise ValueError(f"model not allowed for provider codex: {model}")
    return model


def _cache_open_path(path: Path) -> Path | None:
    """Return a cache path safe to open without arbitrary symlink following.

    The launcher links each child home's entries to its parent's home, so a
    Codex grandchild sees a chain (grandchild -> child -> original). Every hop
    but the last must be a launcher-owned child home entry; the chain is
    bounded and a revisited link is rejected.
    """
    if not path.is_symlink():
        return path
    runtime_raw = os.environ.get("AGENTSTACK_RUNTIME_DIR", "").strip()
    if not runtime_raw:
        return None
    runtime = Path(runtime_raw).expanduser()
    if not runtime.is_absolute():
        return None
    child_root = runtime / "child-agents"
    real_child_root = Path(os.path.realpath(child_root))
    current, seen = path, set()
    for _ in range(MAX_CACHE_LINK_HOPS):
        home = current.parent
        if (current.name != "models_cache.json" or home.parent != child_root
                or re.fullmatch(r"[A-Za-z0-9_.-]+\.codex-home", home.name) is None
                or current in seen):
            return None
        # The name check is textual; a home that is itself a symlink (or whose
        # real location is elsewhere) would lead the chain outside child-agents.
        if home.is_symlink() or Path(os.path.realpath(home)) != real_child_root / home.name:
            return None
        seen.add(current)
        try:
            target = Path(os.readlink(current))
        except OSError:
            return None
        if not target.is_absolute() or target.name != "models_cache.json":
            return None
        if not target.is_symlink():
            return target
        current = target
    return None


def read_metadata(path: Path) -> bytes:
    """Bound local metadata reads without blocking on FIFOs or following the final link."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError("invalid metadata file")
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("oversized metadata")
    return raw


def speed_default(tiers: object, default: object) -> str | None:
    """None means no advertised Fast choice. An empty string is an unknown default."""
    if not isinstance(tiers, list) or not any(
            isinstance(tier, dict) and tier.get("id") == "priority" for tier in tiers):
        return None
    if default == "priority":
        return "fast"
    return "standard" if default in (None, "default") else ""


def _read_cache(path: Path, now: float,
                hidden_out: set[str] | None = None,
                snapshot_out: list[CacheSnapshot] | None = None) -> dict[str, EffortPolicy]:
    """Listed models' effort policies; `hidden_out` receives the models a valid
    snapshot explicitly hides (a row with a visibility other than "list").
    `snapshot_out` also receives valid older snapshots for default selection.
    """
    try:
        open_path = _cache_open_path(path)
        if open_path is None:
            return {}
        data = json.loads(read_metadata(open_path))
        if not isinstance(data, dict) or not isinstance(data.get("fetched_at"), str):
            return {}
        # Chrono emits up to nanoseconds; Python 3.9 accepts only 3/6 digits.
        match = re.fullmatch(
            r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})",
            data["fetched_at"],
        )
        if match is None:
            return {}
        fraction = ((match[2] or "") + "000000")[:6]
        offset = "+00:00" if match[3] == "Z" else match[3]
        fetched = datetime.fromisoformat(f"{match[1]}.{fraction}{offset}")
        if fetched.tzinfo is None:
            return {}
        timestamp = fetched.timestamp()
        age = now - timestamp
        if age < 0:
            return {}
        fresh = age <= CACHE_TTL_SECONDS
        if not fresh and snapshot_out is None:
            return {}
        rows = data.get("models")
        if not isinstance(rows, list) or not rows or len(rows) > MAX_MODELS:
            return {}
        policies: dict[str, EffortPolicy] = {}
        speeds: dict[str, str] = {}
        has_tiers = False
        order: list[tuple[bool, int, int, str]] = []
        hidden: set[str] = set()
        available: set[str] = set()
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                return {}
            if is_model_id(row.get("slug")):
                available.add(row["slug"])
            if row.get("visibility") != "list":
                if "visibility" in row and is_model_id(row.get("slug")):
                    hidden.add(row["slug"])
                continue
            model = row.get("slug")
            levels = row.get("supported_reasoning_levels")
            if not is_model_id(model) or not isinstance(levels, list):
                continue
            # Malformed rows stay out; invalid effort tokens are dropped
            # individually without dropping the model the CLI can still launch.
            if any(not isinstance(level, dict) or not isinstance(level.get("effort"), str)
                   for level in levels):
                continue
            raw_efforts = tuple(dict.fromkeys(
                level["effort"] for level in levels
                if _EFFORT_TOKEN_RE.fullmatch(level["effort"]) is not None))
            known = tuple(effort for effort in EFFORTS if effort in raw_efforts)
            extra = tuple(effort for effort in raw_efforts if effort not in EFFORTS)
            supported = (*known, *extra)
            default = row.get("default_reasoning_level")
            policy = EffortPolicy(
                supported,
                DEFAULT_EFFORT if DEFAULT_EFFORT in supported
                else (default if default in supported else ""))
            if model in policies and policies[model] != policy:
                return {}  # Conflicting duplicate metadata is not a trustworthy snapshot.
            if fresh and snapshot_out is not None:
                tiers = row.get("service_tiers")
                has_tiers |= isinstance(tiers, list)
                speed = speed_default(tiers, row.get("default_service_tier"))
                if model in policies:
                    speeds.pop(model, None)
                elif speed is not None:
                    speeds[model] = speed
            policies[model] = policy
            priority = row.get("priority")
            ranked = type(priority) is int
            order.append((not ranked, priority if ranked else 0, index, model))
        if snapshot_out is not None:
            # Presence is independent of picker visibility and effort schema.
            # Keep listed IDs for the picker and aliases without stale effort policy.
            stale_choices = () if fresh else tuple(dict.fromkeys(
                model for _, _, _, model in sorted(order)
                if model not in hidden))
            raw_version = data.get("client_version")
            version = (tuple(map(int, raw_version.split("."))) if isinstance(raw_version, str)
                       and re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9}){2}", raw_version) else None)
            # Compare opaque cache identities without retaining their contents.
            identity = hashlib.sha256(json.dumps(data.get("identity"), sort_keys=True).encode()).digest()
            for model in hidden:
                speeds.pop(model, None)
            snapshot_out.append(CacheSnapshot(frozenset(available), data["fetched_at"], fresh,
                                              timestamp, version, (path, open_path, identity), stale_choices,
                                              speeds if has_tiers else None))
        if not fresh:
            return {}
        if hidden_out is not None:
            hidden_out.update(hidden - set(policies))
        # Cache entries without an integer priority keep their relative order.
        return {model: policies[model] for _, _, _, model in sorted(order)}
    except (OSError, ValueError, UnicodeError, RecursionError, OverflowError):
        return {}


def discover_models(now: float | None = None,
                    hidden_out: set[str] | None = None,
                    snapshot_out: list[CacheSnapshot] | None = None) -> dict[str, EffortPolicy]:
    """Read one observed-schema cache; do not identify the current account."""
    try:
        root = Path(os.environ.get("CODEX_HOME", "").strip() or "~/.codex").expanduser()
        if not root.is_absolute():
            return {}
        return _read_cache(root / "models_cache.json", time.time() if now is None else now,
                           hidden_out, snapshot_out)
    except (OSError, RuntimeError, ValueError):
        return {}


def resolve_catalog(now: float | None = None, *, launcher: LauncherPolicy | None = None) -> ModelCatalog:
    try:
        allowed = _allow_list()
    except ValueError as exc:
        return ModelCatalog((), "override", {}, str(exc))
    hidden: set[str] = set()
    snapshots: list[CacheSnapshot] = []
    version = launcher.version if launcher is not None else cli_version()
    with _CATALOG_LOCK:
        now = time.time() if now is None else now
        discovered = discover_models(now, hidden, snapshots)
        snapshot = snapshots[0] if snapshots else None
        available = _retain_launcher_choices(snapshot, discovered, hidden, version, now)
    policies = {**BUNDLED_EFFORTS, **discovered}
    # Old, still-running CLI sessions overwrite the shared catalog periodically.
    # Trust the binary selected for NEW AGENT over that snapshot's client_version.
    # If its version cannot be read, use positive fresh catalog evidence instead.
    supported = version >= CLI_MIN_VERSION if version is not None else DEFAULT_MODEL in discovered
    default = DEFAULT_MODEL if supported else FALLBACK_MODEL
    note = "" if supported else DEFAULT_MODEL_NOTE
    if available and default not in available:
        # The CLI version remains the compatibility ceiling: an old CLI must
        # never be upgraded to GPT-6.1 just because another CLI wrote the cache.
        replacement = next((model for model in DEFAULT_CANDIDATES[
            DEFAULT_CANDIDATES.index(default) + 1:] if model in available), default)
        if replacement != default:
            freshness = "fresh" if snapshot.fresh else "stale"
            cache_note = (f"Codex default model changed from {default} to {replacement}: "
                          f"the {freshness} local models_cache.json does not contain the preferred model.")
            if not snapshot.fresh:
                cache_note += (f" Cache fetched_at: {snapshot.fetched_at}. "
                               "Start codex once to refresh the model list.")
            note = " ".join(part for part in (note, cache_note) if part)
            default = replacement
    choices = snapshot.stale_choices if snapshot and not snapshot.fresh else discovered
    listed = tuple(model for model in choices if model != DEFAULT_MODEL or supported)
    if listed and allowed is None and (version is None or version >= CLI_MIN_VERSION):
        default = listed[0]
        if default != FALLBACK_MODEL:
            note = ""
    bundled = tuple(model for model in DEFAULT_MODELS
                    if (model != DEFAULT_MODEL or supported)
                    and (model == default or model not in hidden))
    aliases = dict(ALIASES)
    aliases["sol"] = DEFAULT_MODEL if supported else FALLBACK_MODEL
    for family in aliases:
        matches = []
        for model in listed:
            match = re.fullmatch(r"gpt-([0-9]+(?:\.[0-9]+)*)-" + family, model)
            if match and (allowed is None or model in allowed):
                matches.append((tuple(map(int, match[1].split('.'))), model))
        if matches:
            aliases[family] = max(matches)[1]
        elif snapshot is not None and snapshot.fresh:
            aliases[family] = ""
    configured = read_launcher_setting("AGENTSTACK_CODEX_DEFAULT_MODEL").strip()
    config_error = ""
    if configured:
        configured_model = aliases.get(configured.lower(), configured)
        if not is_model_id(configured_model):
            config_error = (f"AGENTSTACK_CODEX_DEFAULT_MODEL: catalog has no eligible {configured.lower()} model"
                            if configured.lower() in aliases else "invalid AGENTSTACK_CODEX_DEFAULT_MODEL")
        else:
            default = configured_model
            note = ""
    models = allowed if allowed is not None else tuple(
        dict.fromkeys((*listed, *bundled, *((default,) if configured else ()))))
    source = "override" if allowed is not None else ("local_cache" if discovered or listed else "bundled")
    # An explicit allow-list is the operator's own menu and is not folded,
    # matching the Claude provider.
    overflow = () if allowed is not None else tuple(
        model for model in BUNDLED_OVERFLOW if model in models and model != default)
    return ModelCatalog(models, source, policies, error=config_error, overflow=overflow, default_model=default,
                        note=note, aliases=aliases, snapshot=snapshot)


def candidate_models() -> tuple[str, ...]:
    """Known IDs for collision checks, independently of the current default.

    A bundled ID belongs to Codex even when a CLI/catalog hides its UI choice.
    Read only non-secret local metadata; do not probe a launch target.
    """
    try:
        allowed = _allow_list()
    except ValueError:
        return ()
    if allowed is not None:
        return allowed
    return tuple(dict.fromkeys((*DEFAULT_MODELS, *sorted(discover_models()))))


def _catalog_efforts(catalog: ModelCatalog) -> tuple[str, ...]:
    seen = list(_STANDARD)
    for model in catalog.models:
        policy = catalog.efforts.get(model)
        if policy is None:
            continue
        for level in policy.supported:
            if level not in seen:
                seen.append(level)
    return tuple(seen)


def _effort_allowed(effort: str, policy: EffortPolicy | None, catalog: ModelCatalog) -> bool:
    if _EFFORT_TOKEN_RE.fullmatch(effort) is None:
        return False
    if policy is not None and effort in policy.supported:
        return True
    if effort in EFFORTS:
        return True
    return any(effort in item.supported for item in catalog.efforts.values())


def resolve_effort(model: str, raw: str = "", catalog: ModelCatalog | None = None) -> str:
    """Unknown metadata leaves an omitted effort to Codex; never guesses a tier."""
    model = normalize_model(model, catalog=catalog)
    if not isinstance(raw, str):
        raise ValueError("invalid Codex reasoning effort")
    effort = raw.strip().lower()
    # Effort metadata does not need a launch-target/version probe.
    catalog = resolve_catalog(launcher=LauncherPolicy()) if catalog is None else catalog
    if catalog.error and not catalog.error.startswith(("invalid AGENTSTACK_CODEX_DEFAULT_MODEL", "AGENTSTACK_CODEX_DEFAULT_MODEL:")):
        raise ValueError(catalog.error)
    policy = catalog.efforts.get(model)
    if not effort:
        effort = read_launcher_setting("AGENTSTACK_CODEX_DEFAULT_EFFORT").strip().lower()
        if not effort:
            return policy.default if policy else ""
    if not _effort_allowed(effort, policy, catalog):
        raise ValueError("unknown Codex reasoning effort")
    # Explicit effort remains the operator choice; Codex validates it at launch.
    return effort


def provider_catalog() -> dict:
    if __package__:
        from . import codex_speeds
    else:
        import codex_speeds
    launcher = resolve_launcher()
    catalog = resolve_catalog(launcher=launcher)
    cli_available = bool(catalog.models and launcher.binary)
    efforts = list(_catalog_efforts(catalog))
    configured_effort = read_launcher_setting("AGENTSTACK_CODEX_DEFAULT_EFFORT").strip().lower()
    effort_error = (
        "invalid AGENTSTACK_CODEX_DEFAULT_EFFORT"
        if configured_effort and not _effort_allowed(configured_effort, None, catalog)
        else ""
    )
    return {
        "id": "codex", "label": "Codex", "program": "codex-cli",
        "harnesses": [{"id": "codex-cli", "label": "Codex", "available": cli_available,
                       "default": cli_available, "reason": None if cli_available else "runtime_not_prepared"}],
        "models": list(catalog.models), "default_model": "" if catalog.error and "AGENTSTACK_CODEX_DEFAULT_MODEL" in catalog.error else catalog.default_model,
        "model_source": catalog.source, "model_error": catalog.error if "AGENTSTACK_CODEX_DEFAULT_MODEL" not in catalog.error else "",
        "default_error": catalog.error if "AGENTSTACK_CODEX_DEFAULT_MODEL" in catalog.error else "",
        "default_effort_error": effort_error,
        "model_note": catalog.note,
        "overflow_models": list(catalog.overflow),
        "efforts": efforts, "effort_default": configured_effort or DEFAULT_EFFORT,
        "model_efforts": {model: list(catalog.efforts[model].supported) if model in catalog.efforts else [] for model in catalog.models},
        "model_effort_defaults": {model: configured_effort or (catalog.efforts[model].default if model in catalog.efforts else "") for model in catalog.models},
        **codex_speeds.picker_fields(launcher, catalog),
    }


def main() -> int:
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "normalize":
            raw = sys.argv[2]
            catalog = resolve_catalog() if not raw.strip() or raw.strip().lower() in ALIASES else None
            print(normalize_model(raw, catalog=catalog))
            if catalog is not None and catalog.note and not raw.strip():
                print(f"note: {catalog.note}", file=sys.stderr)
        elif len(sys.argv) == 3 and sys.argv[1] == "resolve":
            policy = resolve_launcher()
            raw = sys.argv[2]
            catalog = resolve_catalog(launcher=policy)
            model = normalize_model(raw, catalog=catalog)
            result = {"model": model, "codex_bin": policy.binary,
                      "cli_version": ".".join(map(str, policy.version)) if policy.version else "",
                      "default_source": "cli_version" if policy.version else "local_catalog"}
            if not raw.strip() and catalog.note:
                result["model_note"] = catalog.note
                # /delegate captures the JSON before registration, then passes
                # the formal ID to spawn. Stderr keeps the change visible even
                # though that later formal-ID launch must not be rewritten.
                print(f"note: {catalog.note}", file=sys.stderr)
            print(json.dumps(result))
        elif len(sys.argv) == 2 and sys.argv[1] == "note":
            note = resolve_catalog().note
            if note:
                print(f"note: {note}")
        elif len(sys.argv) == 4 and sys.argv[1] == "effort":
            print(resolve_effort(sys.argv[2], sys.argv[3]))
        else:
            raise ValueError("usage: codex_models.py normalize MODEL | resolve MODEL | effort MODEL EFFORT | note")
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
