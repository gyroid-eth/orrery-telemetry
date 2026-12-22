"""Read-only Claude Code candidate discovery; never an account authorization API."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import threading
import time

MODEL_RE = re.compile(r"claude-[a-z0-9]+(?:[._-][a-z0-9]+)*(?:\[1m\])?")
MAX_BYTES = 1024 * 1024
MAX_FILES = 64
MAX_MODELS = 128


@dataclass(frozen=True)
class ModelCatalog:
    models: tuple[str, ...]
    source: str
    error: str = ""
    # Models shown under "more models": the CLI picker's "overflow" section or
    # the bundled table. Display-only: they stay launchable like any other.
    overflow: tuple[str, ...] = ()


def is_model_id(value: object) -> bool:
    """Validate a formal Claude ID independently of discovery results."""
    return (isinstance(value, str) and len(value) <= 128
            and MODEL_RE.fullmatch(value) is not None)


def _model_ids(values: list) -> tuple[str, ...]:
    if len(values) > MAX_MODELS:
        return ()
    models: list[str] = []
    for value in values:
        if not is_model_id(value):
            return ()
        if value not in models:
            models.append(value)
    return tuple(models)


def _timestamp(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value) and value > 0
    except OverflowError:
        return False


# Bundled models that belong under "more models" when no fresh catalog says
# otherwise. Display-only: review this table in the same PR that changes the
# bundled candidates or the fixed default.
BUNDLED_OVERFLOW = ("claude-opus-5", "claude-sonnet-5")

# Where the unversioned family aliases point when no fresh local catalog names
# the current model of that family. This is the only fixed copy: the launcher,
# its warm-pool match and the dashboard default all resolve through
# resolve_alias(). Versioned aliases (sonnet-5, opus-5, [1m]) pin a generation
# on purpose and stay in spawn_child.sh.
BUNDLED_ALIASES = {
    "opus": "claude-opus-5-5",
    "sonnet": "claude-sonnet-5-5",
    "haiku": "claude-haiku-4-5-20251001",
    "fable": "claude-fable-5-1",
}
DEFAULT_ALIAS = "opus"
_VERSION_RE = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,6}){0,3}")


# Effort levels per model, from the Claude Code docs ("Adjust effort level",
# https://code.claude.com/docs/en/model-config). Models not listed there do not
# support effort, so they get no levels: nothing is guessed for them.
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
_EFFORT_ID_RE = re.compile(r"claude-(fable|opus|sonnet|haiku)-(\d{1,2})(?:-(\d{1,2}))?(?:-\d{8})?")
_EFFORT_TOKEN_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")


def _valid_effort_token(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    token = value.strip().lower()
    return token if _EFFORT_TOKEN_RE.fullmatch(token) else None


def _row_effort_policy(row: dict) -> tuple[tuple[str, ...], str] | None:
    """Extract (levels, default) from a catalog row, or None when absent/malformed."""
    runtime = row.get("runtime")
    thinking = row.get("thinking")
    levels: tuple[str, ...] | None = None
    explicit_none = False
    if isinstance(runtime, dict) and "effort_levels" in runtime:
        raw_levels = runtime["effort_levels"]
        if isinstance(raw_levels, list):
            if not raw_levels:
                return (), ""
            valid: list[str] = []
            for item in raw_levels:
                token = _valid_effort_token(item)
                if token is not None and token not in valid:
                    valid.append(token)
                    if len(valid) == 32:
                        break
            if valid:
                levels = tuple(valid)
        elif raw_levels is None:
            explicit_none = True
    if levels is None and isinstance(thinking, dict) and isinstance(thinking.get("effort_options"), list):
        options = thinking["effort_options"]
        if not options:
            return (), ""
        valid = []
        for opt in options:
            if not isinstance(opt, dict):
                continue
            token = _valid_effort_token(opt.get("id"))
            if token is not None and token not in valid:
                valid.append(token)
                if len(valid) == 32:
                    break
        if valid:
            levels = tuple(valid)
    if levels is None:
        return ((), "") if explicit_none else None
    default = ""
    if isinstance(runtime, dict):
        candidate = _valid_effort_token(runtime.get("default_effort"))
        if candidate in levels:
            default = candidate
    if not default and isinstance(thinking, dict) and isinstance(thinking.get("effort_options"), list):
        for opt in thinking["effort_options"]:
            if not isinstance(opt, dict):
                continue
            token = _valid_effort_token(opt.get("id"))
            if token not in levels:
                continue
            badge = opt.get("badge")
            badge_recommended = (
                isinstance(badge, dict)
                and str(badge.get("message") or "").strip().lower() == "recommended"
            )
            if opt.get("recommended") is True or badge_recommended:
                default = token
                break
    return levels, default


def _bundled_effort_policy(model: str) -> tuple[tuple[str, ...], str]:
    """Static fallback (levels, model default) from the Claude Code docs table."""
    match = _EFFORT_ID_RE.fullmatch(str(model).removesuffix("[1m]"))
    if match is None:
        return (), ""
    family, major, minor = match.group(1), int(match.group(2)), match.group(3)
    minor = int(minor) if minor is not None else None
    if family == "fable" and major >= 5 or major >= 5 and family != "fable":
        levels = EFFORT_LEVELS
    elif family == "opus" and major == 4 and minor in (7, 8):
        levels = EFFORT_LEVELS
    elif family in ("opus", "sonnet") and major == 4 and minor == 6:
        levels = tuple(l for l in EFFORT_LEVELS if l != "xhigh")
    else:
        return (), ""
    if family != "fable" and major == 5 and minor == 5:
        default = "medium"
    elif family == "opus" and major == 4 and minor == 7:
        default = "xhigh"
    else:
        default = "high"
    return levels, default


def _effort_policy_from_map(
    model: str,
    snapshot_efforts: dict[str, tuple[tuple[str, ...], str]],
) -> tuple[tuple[str, ...], str]:
    raw = str(model)
    for key in (raw, raw.removesuffix("[1m]")):
        if key in snapshot_efforts:
            return snapshot_efforts[key]
    return _bundled_effort_policy(model)


def effort_policy(model: str) -> tuple[tuple[str, ...], str]:
    """(levels, model default) for a Claude model ID; ((), "") when unsupported."""
    fresh, newest = _newest_snapshots()
    snapshot = fresh or newest
    return _effort_policy_from_map(model, dict(snapshot.efforts) if snapshot else {})


def catalog_efforts(models) -> tuple[tuple[str, ...], dict[str, tuple[str, ...]], dict[str, str]]:
    """(provider union, model->levels, model->default) from one catalog scan."""
    fresh, newest = _newest_snapshots()
    snapshot = fresh or newest
    effort_map = dict(snapshot.efforts) if snapshot else {}
    model_efforts: dict[str, tuple[str, ...]] = {}
    model_defaults: dict[str, str] = {}
    for model in models:
        levels, default = _effort_policy_from_map(model, effort_map)
        model_efforts[model] = levels
        model_defaults[model] = default
    discovered = {level for levels in model_efforts.values() for level in levels}
    if not discovered:
        return EFFORT_LEVELS, model_efforts, model_defaults
    ordered_known = [level for level in EFFORT_LEVELS if level in discovered]
    extras = [
        level
        for levels in model_efforts.values()
        for level in levels
        if level not in EFFORT_LEVELS
    ]
    return tuple(dict.fromkeys((*ordered_known, *extras))), model_efforts, model_defaults


def known_effort_levels() -> tuple[str, ...]:
    """Known bundled plus catalog-discovered effort tokens for receipt checks."""
    fresh, newest = _newest_snapshots()
    snapshot = fresh or newest
    return tuple(dict.fromkeys((
        *EFFORT_LEVELS,
        *(lvl for _, (lvls, _) in (snapshot.efforts if snapshot else ()) for lvl in lvls),
    )))


def resolve_effort(model: str, raw: object = "") -> str:
    """Validate an explicit effort for the model; "" leaves it to Claude Code."""
    if not isinstance(raw, str):
        raise ValueError("invalid Claude effort")
    effort = raw.strip().lower()
    if not effort:
        return ""
    levels, _ = effort_policy(model)
    if not levels:
        raise ValueError(f"effort not supported for model: {model}")
    if effort not in levels:
        raise ValueError(f"effort {effort} not supported for {model} (supported: {', '.join(levels)})")
    return effort


@dataclass(frozen=True)
class _Snapshot:
    fetched: float
    fresh: bool
    models: tuple[str, ...]
    main: tuple[str, ...]
    overflow: tuple[str, ...]
    # family -> (model, min_claude_code_version or ""), from
    # provider_alias_targets.<family>.default first, else a single "main" row.
    current: tuple[tuple[str, tuple[str, str]], ...] = ()
    # model -> (levels, default), from runtime/thinking catalog metadata.
    efforts: tuple[tuple[str, tuple[tuple[str, ...], str]], ...] = ()


def _read_catalog(path: Path, now_ms: float) -> _Snapshot | None:
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
                return None
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return None
        data = json.loads(raw)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 2:
        return None
    fetched, stale = data.get("fetchedAt"), data.get("staleAt")
    # A future or inverted window is malformed, not merely stale.
    if not (_timestamp(fetched) and _timestamp(stale) and fetched <= now_ms and fetched < stale):
        return None
    catalog = data.get("catalog")
    if not isinstance(catalog, dict) or catalog.get("surface") != "cc":
        return None
    config = catalog.get("config")
    rows = config.get("models") if isinstance(config, dict) else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return None
    if not _model_ids([row.get("id") for row in rows]):
        return None
    deprecated_ids = {
        row["id"] for row in rows
        if row.get("section") == "deprecated" or row.get("disabled") is True
    }
    rows_by_id: dict[str, dict] = {}
    for row in rows:
        rows_by_id.setdefault(row["id"], row)
    main = tuple(dict.fromkeys(
        row["id"] for row in rows
        if row.get("section") == "main" and row["id"] not in deprecated_ids
    ))
    other = tuple(dict.fromkeys(
        row["id"] for row in rows
        if row.get("section") not in ("main", "overflow", "deprecated") and row["id"] not in deprecated_ids
    ))
    overflow_active = tuple(dict.fromkeys(
        row["id"] for row in rows
        if row.get("section") == "overflow" and row["id"] not in deprecated_ids
    ))
    deprecated = tuple(dict.fromkeys(
        row["id"] for row in rows if row["id"] in deprecated_ids
    ))
    models = tuple(dict.fromkeys((*main, *other, *overflow_active)))
    # Include deprecated/disabled IDs in the folding tuple so any bundled
    # fallback model marked deprecated/disabled is folded into overflow.
    overflow = tuple(dict.fromkeys((*overflow_active, *deprecated)))
    alias_targets = config.get("provider_alias_targets")
    if not isinstance(alias_targets, dict):
        alias_targets = {}
    current: dict[str, tuple[str, str] | None] = {}
    for family in BUNDLED_ALIASES:
        if family not in alias_targets:
            continue
        entry = alias_targets[family]
        if not isinstance(entry, dict):
            current[family] = None
            continue
        # Ignore per_provider overrides (bedrock/vertex/foundry/gateway/etc.):
        # ORRERY does not inspect Claude Code's provider/account routing
        # settings, so reading only `default` avoids guessing a mismatched
        # third-party provider override.
        target_id = entry.get("default")
        if (not is_model_id(target_id)
                or not target_id.startswith(f"claude-{family}-")
                or target_id in deprecated_ids):
            current[family] = None
            continue
        row = rows_by_id.get(target_id)
        if row is None:
            current[family] = None
            continue
        minimum = row.get("min_claude_code_version")
        if minimum is not None and not (isinstance(minimum, str) and _VERSION_RE.fullmatch(minimum)):
            current[family] = None
            continue
        current[family] = (target_id, minimum or "")
    for row in rows:
        if row.get("section") != "main" or row["id"] in deprecated_ids:
            continue
        family = row.get("short_name")
        if family is None:
            # Some CLI catalog variants omit display names for the same models.
            family = row["id"].removeprefix("claude-").partition("-")[0]
        elif isinstance(family, str):
            family = family.strip().lower()
        else:
            continue
        if family not in BUNDLED_ALIASES or family in alias_targets:
            continue
        if family in current:
            current[family] = None  # Two current models: ambiguous, so not used.
            continue
        minimum = row.get("min_claude_code_version")
        if (not row["id"].startswith(f"claude-{family}-")
                or minimum is not None and not (isinstance(minimum, str) and _VERSION_RE.fullmatch(minimum))):
            current[family] = None  # Inconsistent or unreadable metadata is not evidence.
            continue
        current[family] = (row["id"], minimum or "")
    usable = tuple((family, value) for family, value in current.items() if value is not None)
    efforts = tuple(
        (model_id, policy)
        for model_id, row in rows_by_id.items()
        if (policy := _row_effort_policy(row)) is not None
    )
    return _Snapshot(fetched, now_ms < stale, models, main, overflow, usable, efforts)


def _newest_snapshots(
    now_ms: float | None = None,
) -> tuple[_Snapshot | None, _Snapshot | None]:
    """(newest fresh, newest valid) v2 CLI caches from one scan; never merged."""
    try:
        root = Path(os.environ.get("CLAUDE_CONFIG_DIR", "").strip() or "~/.claude").expanduser()
    except (OSError, RuntimeError):
        return None, None
    if not root.is_absolute():
        return None, None
    directory = root / "cache" / "model-catalog"
    paths: list[Path] = []
    try:
        with os.scandir(directory) as entries:
            for count, entry in enumerate(entries):
                if count >= MAX_FILES:
                    return None, None  # Never guess the newest from an incomplete scan.
                if entry.name.endswith(".json") and entry.is_file(follow_symlinks=False):
                    paths.append(Path(entry.path))
    except OSError:
        return None, None
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    fresh: _Snapshot | None = None
    any_valid: _Snapshot | None = None
    for path in sorted(paths):
        snap = _read_catalog(path, now_ms)
        if snap is None:
            continue
        if any_valid is None or snap.fetched > any_valid.fetched:
            any_valid = snap
        if snap.fresh and (fresh is None or snap.fetched > fresh.fetched):
            fresh = snap
    return fresh, any_valid


def discover_catalog(
    now_ms: float | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """(fresh models, fresh main, fresh overflow, stale overflow) from one scan.

    Only a fresh cache may add candidates. A stale one is used for nothing but
    folding candidates that already exist, and only when no fresh cache exists.
    """
    fresh, newest = _newest_snapshots(now_ms)
    if fresh is not None:
        return fresh.models, fresh.main, fresh.overflow, ()
    return (), (), (), (newest.overflow if newest is not None else ())


def discover_models(now_ms: float | None = None) -> tuple[str, ...]:
    return discover_catalog(now_ms)[0]


def _display_overflow(candidates, fresh_main, fresh_overflow, stale_overflow, bundled):
    """Fold order: fresh section > bundled table > stale overflow > main."""
    folded = []
    for model in candidates:
        if model in fresh_overflow:
            folded.append(model)
        elif model in fresh_main:
            continue
        elif model in bundled or model in stale_overflow:
            folded.append(model)
    return tuple(folded)


def resolve_catalog(
    fallback: tuple[str, ...], bundled_overflow: tuple[str, ...] = BUNDLED_OVERFLOW,
) -> ModelCatalog:
    """An explicit allow-list, otherwise bundled candidates plus fresh discovery."""
    override = os.environ.get("AGENTSTACK_CLAUDE_MODELS", "")
    if override.strip():
        values = [value.strip() for value in override.split(",") if value.strip()]
        models = _model_ids(values) if len(override) <= MAX_MODELS * 129 else ()
        if not models:
            return ModelCatalog((), "override", "AGENTSTACK_CLAUDE_MODELS contains invalid model IDs")
        return ModelCatalog(models, "override")
    models, main, overflow, stale_overflow = discover_catalog()
    candidates = tuple(dict.fromkeys((*models, *fallback))) if models else fallback
    folded = _display_overflow(candidates, main, overflow, stale_overflow, bundled_overflow)
    return ModelCatalog(candidates, "local_cache" if models else "bundled", overflow=folded)


def _parse_cli_version(text: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+){1,3})", text.strip())
    return tuple(int(part) for part in match.group(1).split(".")) if match else None


# The child's `claude` as hooks/claude-child-bin.sh last found it (the same
# script the launcher uses), so requests that must not start a process -- the
# picker, dry runs -- still check the binary a child will run.
_BOUND_LOCK = threading.Lock()
_bound_child_path: str | None = None


def bind_child_cli_path(hooks_dir: str, timeout: float = 10.0) -> str | None:
    """Run hooks/claude-child-bin.sh and remember its answer ("" = none found).

    Starts a login shell, so callers use it only where a process may start:
    at dashboard start and before a real launch. Without the script (an older
    hooks dir) the launcher cannot find the binary either, so the answer is
    "" (version unknown) on both sides. When the script fails or times out,
    nothing is remembered and None is returned: the caller must not decide a
    model on an old answer.
    """
    global _bound_child_path
    script = os.path.join(hooks_dir, "claude-child-bin.sh")
    if not os.path.isfile(script):
        with _BOUND_LOCK:
            _bound_child_path = ""
        return ""
    try:
        out = subprocess.run(["/bin/bash", script], stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=timeout).stdout.strip().splitlines()
    except (OSError, ValueError, subprocess.SubprocessError):
        with _BOUND_LOCK:
            _bound_child_path = None
        return None
    path = out[-1] if out and out[-1].startswith("/") else ""
    with _BOUND_LOCK:
        _bound_child_path = path
    return path


def child_cli_path() -> str:
    """The `claude` a child runs.

    The answer of hooks/claude-child-bin.sh when the dashboard has one;
    otherwise the same rule without a login shell: ~/.local/bin, then PATH.
    """
    with _BOUND_LOCK:
        bound = _bound_child_path
    if bound is not None:
        return bound
    try:
        local = Path("~/.local/bin/claude").expanduser()
        if local.is_file() and os.access(local, os.X_OK):
            return str(local)
    except (OSError, RuntimeError):
        pass
    return shutil.which("claude") or ""


def _probe_cli_version(path: str | None = None) -> tuple[int, ...] | None:
    """Version of the Claude Code a child would run, from its files, or None.

    Never runs the CLI. The native installer links `claude` to
    `.../claude/versions/<version>`; an npm install keeps the version in the
    package's package.json. An empty path means "unknown".
    """
    path = child_cli_path() if path is None else path
    if not path:
        return None
    try:
        real = Path(path).resolve()
    except (OSError, RuntimeError):
        return None
    if real.parent.name == "versions":
        return _parse_cli_version(real.name)
    for directory in list(real.parents)[:4]:
        manifest = directory / "package.json"
        try:
            if manifest.is_file() and manifest.stat().st_size <= MAX_BYTES:
                data = json.loads(manifest.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("name") == "@anthropic-ai/claude-code":
                    version = data.get("version")
                    return _parse_cli_version(version) if isinstance(version, str) else None
        except (OSError, ValueError, UnicodeError, RecursionError):
            return None
    return None


@dataclass(frozen=True)
class AliasTarget:
    model: str
    # "local_catalog" or "bundled"; `note` says why the bundled table was used
    # or that the catalog was stale.
    source: str
    note: str = ""


def resolve_alias(family: str, now_ms: float | None = None, cli_version=None) -> AliasTarget:
    """Formal ID for an unversioned family alias (opus / sonnet / haiku / fable).

    The newest local catalog's `provider_alias_targets.<family>.default` wins
    when present (ignoring `per_provider` overrides); otherwise a single
    non-disabled "main" row for the family is used (on the machine where this
    was written, Claude Code 2.1.287 resolved `--model sonnet` to the same
    model; provider settings and model overrides can make the CLI differ).
    Unlike candidate discovery, a stale catalog still counts: Claude Code
    marks it stale an hour after fetching, which would otherwise send most
    launches to the bundled table. A stale catalog that names an older
    generation than the bundled table loses. The bundled table is also used
    when no catalog names a valid current model of the family, or when the
    Claude Code a child runs is older than the row requires. The catalog is
    the newest in the profile directory; it is not checked against the account
    currently signed in.
    """
    family = family.strip().lower()
    if family not in BUNDLED_ALIASES:
        raise ValueError(f"unknown Claude model alias: {family}")
    bundled = BUNDLED_ALIASES[family]
    fresh, newest = _newest_snapshots(now_ms)
    snapshot = fresh or newest
    if snapshot is None:
        return AliasTarget(bundled, "bundled", "no readable local Claude Code model catalog")
    current = dict(snapshot.current).get(family)
    if current is None:
        return AliasTarget(bundled, "bundled", f"local catalog names no current {family} model")
    model, minimum = current
    if fresh is None:
        older = _generation(model, family), _generation(bundled, family)
        if None not in older and older[0] < older[1]:
            # A stale catalog is not always newer than this release.
            return AliasTarget(bundled, "bundled", f"stale catalog names an older {family} ({model})")
    if minimum:
        version = (cli_version or _probe_cli_version)()
        required = tuple(int(part) for part in minimum.split("."))
        if version is not None and version < required:
            installed = ".".join(map(str, version))
            return AliasTarget(bundled, "bundled",
                               f"{model} needs Claude Code {minimum}; installed {installed}")
    if fresh is None:
        return AliasTarget(model, "local_catalog", "catalog is stale")
    return AliasTarget(model, "local_catalog")


def _generation(model: str, family: str) -> tuple[int, ...] | None:
    """claude-opus-5-5 -> (5, 5); None when the ID has no plain version."""
    parts = []
    for part in model[len(f"claude-{family}-"):].split("-"):
        if not part.isdigit() or len(part) > 8:
            break
        parts.append(int(part))
    return tuple(parts) or None


def alias_models() -> tuple[str, ...]:
    """What the unversioned aliases launch now; the dashboard lists them."""
    return tuple(dict.fromkeys(resolve_alias(family).model for family in BUNDLED_ALIASES))


def default_model() -> str:
    return resolve_alias(DEFAULT_ALIAS).model


def alias_note() -> str:
    """One doctor line: where opus / sonnet / haiku / fable point, and why."""
    targets = {family: resolve_alias(family) for family in BUNDLED_ALIASES}
    mapping = ", ".join(f"{family}={target.model}" for family, target in targets.items())
    reasons = sorted({target.note for target in targets.values() if target.source == "bundled"})
    if not reasons:
        stale = any(target.note for target in targets.values())
        return ("ok: Claude model aliases follow the local Claude Code catalog"
                f"{' (stale; Claude Code refreshes it when it starts)' if stale else ''}: {mapping}")
    return (f"note: Claude model aliases use the bundled table for some models ({'; '.join(reasons)}): {mapping}. "
            "Starting Claude Code refreshes its catalog; a versioned alias such as sonnet-5-5 pins a model.")


def main(argv: list[str]) -> int:
    """`aliases [--claude-bin PATH]`: one `family<TAB>model<TAB>source<TAB>note`
    line per alias, checking versions against PATH (empty: unknown).
    `note`: the doctor line."""
    if argv[:1] == ["aliases"] and (len(argv) == 1 or len(argv) == 3 and argv[1] == "--claude-bin"):
        path = argv[2] if len(argv) == 3 else None
        for family in BUNDLED_ALIASES:
            target = resolve_alias(family, cli_version=lambda: _probe_cli_version(path))
            print("\t".join((family, target.model, target.source, target.note)))
    elif argv == ["note"]:
        print(alias_note())
    elif len(argv) == 3 and argv[0] == "effort":
        try:
            print(resolve_effort(argv[1], argv[2]))
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
    else:
        print("usage: claude_models.py aliases [--claude-bin PATH] | note | effort MODEL EFFORT", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
