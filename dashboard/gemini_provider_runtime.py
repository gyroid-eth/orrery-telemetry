"""Add Antigravity / Gemini to the Dashboard NEW AGENT control plane.

The core dashboard stays provider-agnostic.  This optional extension is loaded
only by ``provider_server.py`` when the Gemini provider payload is installed.
It is the single owner of the Gemini Dashboard policy: the catalog entry, the
server-side validation, and the capability-driven modal controls all read the
same declaration below.  Registration, contact policy, token handoff, and
readiness stay in the core; this module only resolves a trusted
``SpawnLaunchSpec`` for ``spawn_gemini_preregistered.sh``.
"""
from __future__ import annotations

import fnmatch
import logging
import os
import re
import selectors
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from typing import Any


PROVIDER_ID = "gemini"
_DEFAULT_MODELS = (
    "gemini-4-neon-high",
    "gemini-4-neon-medium",
    "gemini-4-neon-low",
)
_UNSUFFIXED_EFFORTS = ("low", "medium", "high")
_EFFORTS = (*_UNSUFFIXED_EFFORTS, "xhigh")
_EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
_EFFORT_TOKEN_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
# Adjustable Dashboard models require an explicit effort.
CAPABILITIES = {
    "effort": True,
    "effort_required": True,
    "mcp": True,
    "resume": True,
    "runtime": True,
    "transcript": True,
    "resources_required": True,
}
_ADAPTER_NAME = "spawn_gemini_preregistered.sh"
_HELPER_NAMES = (
    "agentstack-gemini-child-mail",
    "agentstack-gemini-stream",
    "agentstack-gemini-mcp",
)
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_GLOB_CHARS = frozenset("*?[")
_MAX_RESOURCES = 64
_RESOURCE_HINT = (
    f'. Supply up to {_MAX_RESOURCES} repository-relative paths that exclude .git, '
    'for example "resources": "docs/notes.md,src".'
)
_MAX_RESOURCE_LENGTH = 1024
# Directory entries the symlink boundary walk may read for one launch.
_MAX_BOUNDARY_ENTRIES = 200_000
# Symlink expansions traced hop by hop for one path before deferring to realpath.
_MAX_SYMLINK_HOPS = 40

_log = logging.getLogger("agentstack.dashboard.gemini")

_CLI_CATALOG_TIMEOUT = 5
_CLI_CATALOG_TTL = 300
_CLI_CATALOG_RETRY = 5
_CLI_CATALOG_STALE = 24 * 60 * 60  # Never show a list that was last confirmed longer ago.
_CLI_CATALOG_MAX_BYTES = 64 * 1024
_CLI_CATALOG_MAX_MODELS = 128
_CLI_CATALOG_LOCK = threading.Lock()  # Never held while the CLI runs: every roster row reads the catalog.
_CLI_CATALOG_FIRST_READ = threading.Lock()  # One process for all callers that need the first list.
# Binary identity, next read, models, and when the CLI last confirmed them.
_CLI_CATALOG_CACHE: tuple[tuple[str, int, int], float, tuple[str, ...], float] | None = None


def _cli_models(binary: str) -> tuple[str, ...]:
    """Read a bounded, non-secret Gemini model list from the installed CLI."""
    process = None
    reaped = False
    output = bytearray()
    deadline = time.monotonic() + _CLI_CATALOG_TIMEOUT
    try:
        process = subprocess.Popen(
            [binary, "models"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, start_new_session=os.name == "posix",
        )
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    return ()
                chunk = os.read(process.stdout.fileno(),
                                min(8192, _CLI_CATALOG_MAX_BYTES + 1 - len(output)))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > _CLI_CATALOG_MAX_BYTES:
                    return ()
        code = process.wait(timeout=max(0.01, deadline - time.monotonic()))
        reaped = True
        if code != 0:
            return ()
        decoded = output.decode("utf-8")
    except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired):
        return ()
    finally:
        if process is not None:
            if os.name == "posix" and not reaped:
                # The wrapper may have exited while a child still holds stdout.
                # Signal our isolated group before wait/poll can reap its leader.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    _log.warning("Permission denied stopping the Antigravity model catalog process group")
            elif os.name != "posix" and process.poll() is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                _log.warning("Antigravity model catalog CLI did not exit after cleanup")
            if process.stdout:
                process.stdout.close()

    models: list[str] = []
    for line in decoded.splitlines():
        model, separator, _label = line.partition("\t")
        if not separator or not model.startswith("gemini-") or not _MODEL_RE.fullmatch(model):
            continue
        if model not in models:
            models.append(model)
        if len(models) > _CLI_CATALOG_MAX_MODELS:
            return ()
    return tuple(models)


def _discover_models() -> tuple[str, ...]:
    # Use the same path as launch preflight. Services may exclude the CLI
    # installer's standard ~/.local/bin from their own PATH.
    binary = _gemini_cli()
    if not binary:
        return ()
    try:
        info = os.stat(binary)
    except OSError:
        return ()
    key = (binary, info.st_mtime_ns, info.st_size)
    global _CLI_CATALOG_CACHE
    with _CLI_CATALOG_FIRST_READ:
        with _CLI_CATALOG_LOCK:
            now = time.monotonic()
            cached = _CLI_CATALOG_CACHE
            if cached is not None and cached[0] == key and now < cached[1]:
                return cached[2]
            if cached is not None and cached[0] == key and cached[2] and now - cached[3] < _CLI_CATALOG_STALE:
                # The CLI takes seconds: answer with the last list and read the next one
                # behind it. The moved time keeps later callers from starting another.
                _CLI_CATALOG_CACHE = (key, now + _CLI_CATALOG_TIMEOUT + _CLI_CATALOG_RETRY, *cached[2:])
                threading.Thread(target=_refresh_models, args=(binary, key), name="agy-models", daemon=True).start()
                return cached[2]
        entry = _catalog_entry(key, _cli_models(binary), None)
        with _CLI_CATALOG_LOCK:
            _CLI_CATALOG_CACHE = entry
        return entry[2]


def _catalog_entry(key, discovered, last):
    """A failed read keeps the last list and is retried shortly, not after five minutes."""
    now = time.monotonic()
    if discovered:
        return key, now + _CLI_CATALOG_TTL, discovered, now
    return key, now + _CLI_CATALOG_RETRY, last[2] if last else (), last[3] if last else 0.0


def _refresh_models(binary, key) -> None:
    global _CLI_CATALOG_CACHE
    discovered = _cli_models(binary)
    with _CLI_CATALOG_LOCK:
        if _CLI_CATALOG_CACHE is not None and _CLI_CATALOG_CACHE[0] == key:
            _CLI_CATALOG_CACHE = _catalog_entry(key, discovered, _CLI_CATALOG_CACHE)


# --------------------------------------------------------------------------- #
# Catalog / model policy
# --------------------------------------------------------------------------- #
def _override_models() -> list[str]:
    values: list[str] = []
    for raw in os.environ.get("AGENTSTACK_GEMINI_MODELS", "").split(","):
        value = raw.strip()
        if value and value not in values:
            values.append(value)
    return values


def _ordered_efforts(values: list[str] | tuple[str, ...]) -> list[str]:
    known = [effort for effort in _EFFORT_ORDER if effort in values]
    extra: list[str] = []
    for effort in values:
        if effort not in _EFFORT_ORDER and effort not in extra:
            extra.append(effort)
    return known + extra


def _derive_efforts(models: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    family_suffixes: dict[str, list[str]] = {}
    family_has_known: set[str] = set()
    for model in models:
        if _fixed_effort(model):
            continue
        family, separator, suffix = model.rpartition("-")
        if not separator or not family or _EFFORT_TOKEN_RE.fullmatch(suffix) is None:
            continue
        suffixes = family_suffixes.setdefault(family, [])
        if suffix not in suffixes:
            suffixes.append(suffix)
        if suffix in _EFFORT_ORDER:
            family_has_known.add(family)
    model_efforts: dict[str, list[str]] = {}
    discovered_all: list[str] = []
    for model in models:
        if _fixed_effort(model):
            model_efforts[model] = []
            continue
        family, separator, suffix = model.rpartition("-")
        if (separator and family in family_has_known
                and _EFFORT_TOKEN_RE.fullmatch(suffix) is not None):
            levels = _ordered_efforts(family_suffixes[family])
        else:
            levels = list(_UNSUFFIXED_EFFORTS)
        model_efforts[model] = levels
        for level in levels:
            if level not in discovered_all:
                discovered_all.append(level)
    efforts = _ordered_efforts(discovered_all) if discovered_all else list(_EFFORTS)
    return model_efforts, efforts


def _cached_models() -> tuple[str, ...]:
    with _CLI_CATALOG_LOCK:
        cached = _CLI_CATALOG_CACHE
        return cached[2] if cached is not None else ()


def known_models() -> tuple[str, ...]:
    """The models that model_efforts_for answers from now. Empty until the CLI has answered once."""
    return tuple(_override_models()) or _cached_models()


def model_efforts_for(model: str | None = None, *, discover: bool = False) -> tuple[str, ...]:
    """Return catalog-derived efforts for model without spawning a CLI probe by default."""
    override = _override_models()
    if override:
        catalog_models = override
        has_catalog = True
    else:
        discovered = _discover_models() if discover else _cached_models()
        catalog_models = list(discovered or _DEFAULT_MODELS)
        has_catalog = bool(discovered)
    model_efforts, efforts = _derive_efforts(catalog_models)
    if model and model in model_efforts:
        return tuple(model_efforts[model]) if _fixed_effort(model) else tuple(model_efforts[model] or _EFFORTS)
    return tuple(efforts) if has_catalog else tuple(_EFFORTS)


def _gemini_models_with_source(base: Any, *, discover: bool = True) -> tuple[list[str], str, str]:
    """Return suggested models, error, and model source."""
    values = _override_models()
    discovered = _discover_models() if discover and not values else ()
    if values:
        models, source = values, "override"
    elif discovered:
        models, source = list(discovered), "cli"
    else:
        models, source = list(_DEFAULT_MODELS), "bundled"
    native = (
        ("claude", set(base._SPAWN_MODELS)),
        ("codex", set(base._codex_models())),
    )
    for model in models:
        if _MODEL_RE.fullmatch(model) is None:
            return [], f"invalid model id for provider gemini: {model!r}", source
        if model.startswith("gpt-"):
            return [], (
                "model allow-list for provider gemini collides with "
                f"provider codex: {model}"
            ), source
        for provider, ids in native:
            if model in ids or (provider == "claude" and model.startswith("claude-")):
                # A shared id would make the model string ambiguous for every
                # consumer that infers a provider from it.
                return [], (
                    "model allow-list for provider gemini collides with "
                    f"provider {provider}: {model}"
                ), source
    return models, "", source


def _gemini_models(base: Any, *, discover: bool = True) -> tuple[list[str], str]:
    """Return suggested models, or the explicit operator allow-list."""
    models, error, _source = _gemini_models_with_source(base, discover=discover)
    return models, error


def _fixed_effort(model: str) -> bool:
    return model == "gemini-pro-orchestrator" or model.startswith("gemini-pro-orchestrator-")


def _default_effort(levels: list[str]) -> str:
    return "high" if "high" in levels else (levels[0] if levels else "")


def _model_effort(model: str, models: list[str]) -> str:
    """The effort that goes with a model when nobody chose one: its own suffix, or New Agent's default."""
    levels = _derive_efforts([*models, model])[0][model]
    suffix = model.rpartition("-")[2]
    return suffix if suffix in levels else _default_effort(levels)


def _catalog_item(models: list[str], *, model_source: str = "bundled") -> dict:
    cli_available = bool(_gemini_cli())
    model_efforts, efforts = _derive_efforts(models)
    first_efforts = model_efforts.get(models[0], ()) if models else ()
    effort_default = _default_effort(first_efforts)
    return {
        "id": PROVIDER_ID,
        "label": "Antigravity",
        "program": "antigravity",
        "harnesses": [{"id": "antigravity", "label": "Antigravity", "available": cli_available,
                       "default": cli_available, "reason": None if cli_available else "runtime_not_prepared"}],
        "models": list(models),
        "default_model": models[0],
        "model_source": model_source,
        "efforts": efforts,
        "model_efforts": model_efforts,
        # A required effort can still have a catalog default: the New agent
        # controls preselect it, while validation keeps refusing an omitted one.
        "effort_default": effort_default,
        "provider_key": "google",
        "capabilities": {**CAPABILITIES, "standalone": sys.platform in {"darwin", "linux"},
                         "worktree_required": sys.platform not in {"darwin", "linux"}},
    }


# --------------------------------------------------------------------------- #
# Resource declarations
# --------------------------------------------------------------------------- #
def normalize_resources(raw: Any) -> str:
    """Return the canonical comma-separated resource form or raise ValueError.

    Resources are reservation patterns relative to the repository root that
    the child's isolated worktree mirrors.  Anything that could name a path
    outside that root is rejected rather than rewritten.
    """
    if raw is None:
        raw = ""
    if isinstance(raw, list):
        if not all(isinstance(item, str) for item in raw):
            raise ValueError("resources array elements must be strings")
        raw = ",".join(raw)
    if not isinstance(raw, str):
        raise ValueError("resources must be a comma-separated string or an array of strings")
    if _CONTROL_RE.search(raw):
        raise ValueError("resource contains a control character")
    canonical: list[str] = []
    for item in (value.strip() for value in raw.split(",")):
        if not item:
            continue
        if len(item) > _MAX_RESOURCE_LENGTH:
            raise ValueError("resource is too long")
        if item.startswith("~"):
            raise ValueError(f"resource must not use home expansion: {item}")
        if item.startswith("/"):
            raise ValueError(f"resource must be relative to the repository: {item}")
        if "\\" in item:
            raise ValueError(f"resource must use '/' separators: {item}")
        if item.startswith("-"):
            raise ValueError(f"resource must not start with '-': {item}")
        parts = [part for part in item.split("/") if part not in ("", ".")]
        # ``./-rf`` normalizes to ``-rf``; check the form that is handed on.
        if parts and parts[0].startswith("-"):
            raise ValueError(f"resource must not start with '-': {item}")
        if ".." in parts:
            raise ValueError(f"resource must not contain parent traversal: {item}")
        if any(part.casefold() == ".git" for part in parts):
            raise ValueError(f"resource must not name git metadata: {item}")
        if not parts:
            raise ValueError(f"resource must name a path inside the repository: {item}")
        value = "/".join(parts)
        if value not in canonical:
            canonical.append(value)
    if not canonical:
        raise ValueError("resources required for provider gemini")
    if len(canonical) > _MAX_RESOURCES:
        raise ValueError(f"at most {_MAX_RESOURCES} resources may be declared")
    return ",".join(canonical)


def _is_within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _names_git(path: str, root: str) -> bool:
    """Return whether ``path`` inside ``root`` has a ``.git`` component."""
    return _is_within(path, root) and any(
        part.casefold() == ".git" for part in os.path.relpath(path, root).split(os.sep)
    )


def _reaches_git(root_real: str, base: str, names: list[str]) -> bool:
    """Return whether resolving ``names`` below real directory ``base`` reaches Git metadata.

    Symlinks are expanded one hop at a time and every location visited inside
    ``root_real`` is classified by its root-relative components, so an alias
    such as ``src/meta -> ../.git`` is caught whether ``.git`` is a directory,
    a linked worktree's gitdir file, or a symlink to a differently named store.
    The fully resolved path is classified the same way.
    """
    current = base
    pending = list(reversed(names))
    hops = 0
    while pending and hops <= _MAX_SYMLINK_HOPS:
        name = pending.pop()
        if name in ("", "."):
            continue
        if name == "..":
            current = os.path.dirname(current)
            continue
        candidate = os.path.join(current, name)
        if _names_git(candidate, root_real):
            return True
        try:
            target = os.readlink(candidate)
        except OSError:
            current = candidate
            continue
        hops += 1
        if target.startswith("/"):
            current = "/"
        pending.extend(reversed(target.split("/")))
    return _names_git(os.path.realpath(os.path.join(base, *names)), root_real)


def _glob_states(parts: list[str], positions: set[int]) -> frozenset[int]:
    """Close pattern positions over ``**``, which also matches zero components."""
    closed: set[int] = set()
    pending = list(positions)
    while pending:
        index = pending.pop()
        if index in closed:
            continue
        closed.add(index)
        if index < len(parts) and parts[index] == "**":
            pending.append(index + 1)
    if len(parts) in closed:
        return frozenset((len(parts),))
    return frozenset(closed)


def _glob_step(parts: list[str], states: frozenset[int], name: str) -> frozenset[int]:
    """Advance pattern positions past one path component.

    A position equal to ``len(parts)`` means the path already matched; a
    matched directory covers everything beneath it, as a reservation does.
    """
    done = len(parts)
    if done in states:
        return frozenset((done,))
    following: set[int] = set()
    for index in states:
        if parts[index] == "**":
            following.add(index)
        elif _component_matches(name, parts[index]):
            following.add(index + 1)
    return _glob_states(parts, following)


def _fold(text: str) -> str:
    """Canonical caseless form: what default APFS compares, full folding included."""
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", text).casefold())


def _trim_marks(text: str, start: bool, end: bool) -> str:
    while start and text and unicodedata.combining(text[0]):
        text = text[1:]
    while end and text and unicodedata.combining(text[-1]):
        text = text[:-1]
    return text


_FOLDED_PATTERNS: dict[str, re.Pattern[str]] = {}


def _folded_pattern(part: str) -> re.Pattern[str]:
    """Compile ``part`` to match ``_fold`` of any name a folding filesystem equates.

    A literal folds to the text it names.  A positive class of ASCII members
    folds to their lowercase forms.  ``?`` and any other class can name a
    character that folds to several (``ß`` to ``ss``) or that ``[!s]`` excludes
    only in one case, so they widen to one or more characters.  Combining marks
    at a literal's edge next to such a wildcard can be reordered across it by
    normalization, so the wildcard absorbs them.
    """
    compiled = _FOLDED_PATTERNS.get(part)
    if compiled is not None:
        return compiled
    tokens: list[tuple[str, str]] = []
    index = 0
    while index < len(part):
        char = part[index]
        index += 1
        if char == "[":
            end = index + (part[index:index + 1] == "!")
            end = part.find("]", end + (part[end:end + 1] == "]"))
            if end >= 0:
                token, index = part[index - 1:end + 1], end + 1
                # Ask fnmatch whether an ASCII class is negated: dropping an
                # empty range turns ``[a-[!.]`` into ``[!.]``.
                if token.isascii() and not fnmatch.fnmatchcase("\u0100", token):
                    members = sorted({
                        chr(code).lower() for code in range(128)
                        if fnmatch.fnmatchcase(chr(code), token)
                    })
                    tokens.append(("class", f"[{''.join(map(re.escape, members))}]"
                                   if members else "(?!)"))
                else:
                    tokens.append(("wild", ".+"))
                continue
        if char in "*?":
            tokens.append(("wild", ".*" if char == "*" else ".+"))
        elif tokens and tokens[-1][0] == "literal":
            tokens[-1] = ("literal", tokens[-1][1] + char)
        else:
            tokens.append(("literal", char))
    regex = []
    for position, (kind, value) in enumerate(tokens):
        if kind == "literal":
            start = position > 0 and tokens[position - 1][0] == "wild"
            end = position + 1 < len(tokens) and tokens[position + 1][0] == "wild"
            value = _trim_marks(unicodedata.normalize("NFD", value), start, end)
            value = re.escape(_trim_marks(_fold(value), start, end))
        regex.append(value)
    compiled = _FOLDED_PATTERNS[part] = re.compile("".join(regex), re.S)
    return compiled


def _component_matches(name: str, part: str) -> bool:
    """Return whether pattern component ``part`` may open the entry ``name``.

    Literal checks casefold, and on a case-insensitive filesystem such as
    default APFS ``SR?`` opens ``src`` and ``.GI?`` opens ``.git``.  A component
    matches exactly, after casefolding both sides, or through
    ``_folded_pattern``.  Folding only ever adds matches, and depends on names
    alone, so a case-sensitive filesystem gets the same, stricter, answer.
    """
    try:
        return (
            fnmatch.fnmatchcase(name, part)
            or fnmatch.fnmatchcase(name.casefold(), part.casefold())
            or _folded_pattern(part).fullmatch(_fold(name)) is not None
        )
    except re.error:
        # Some interpreters reject a reversed range such as casefolded ``[Z-a]``.
        return True


class _BoundaryUnverifiable(Exception):
    """The walk could not finish, so the resource cannot be accepted."""


class _GitMetadataCovered(Exception):
    """A resource pattern covered an existing Git metadata entry."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


def _glob_escape(root_real: str, literal: list[str], parts: list[str], budget: list[int]) -> str:
    """Return the first covered repo-relative path whose symlink leaves ``root_real``.

    Walks from the literal prefix without following symlinks implicitly.  Every
    symlink on a path the remaining ``parts`` can match, or could still match
    below, is resolved; one that stays inside the root is descended into as
    the directory it names.  Each (real directory, pattern state) pair is
    scanned once, so symlink cycles terminate, and ``budget`` caps the total
    number of entries read across all resources.  Existing ``.git`` entries
    are reported before they can be reserved, whether directories, files, or
    symlinks, and so is any inside symlink on a covered path that resolves
    into Git metadata, since everything beneath such an alias is metadata.
    """
    start_real = os.path.realpath(os.path.join(root_real, *literal))
    start_git = _reaches_git(root_real, root_real, literal)
    pending = [(start_real, "/".join(literal), _glob_states(parts, {0}), start_git)]
    seen: set[tuple[str, frozenset[int], bool]] = set()
    first_escape = ""
    while pending:
        directory, relative, states, in_git = pending.pop()
        if (directory, states, in_git) in seen:
            continue
        seen.add((directory, states, in_git))
        try:
            entries = os.scandir(directory)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            raise _BoundaryUnverifiable(relative or ".") from exc
        try:
            with entries:
                for entry in entries:
                    budget[0] -= 1
                    if budget[0] < 0:
                        raise _BoundaryUnverifiable("too many entries")
                    following = _glob_step(parts, states, entry.name)
                    if not following:
                        continue
                    path = f"{relative}/{entry.name}" if relative else entry.name
                    covered_git = in_git or entry.name.casefold() == ".git"
                    if covered_git and len(parts) in following:
                        raise _GitMetadataCovered(path)
                    if entry.is_symlink():
                        target = os.path.realpath(entry.path)
                        if not _is_within(target, root_real):
                            if not first_escape:
                                first_escape = path
                            continue
                        if _reaches_git(root_real, directory, [entry.name]):
                            raise _GitMetadataCovered(path)
                        if os.path.isdir(target):
                            pending.append((target, path, following, covered_git))
                    elif entry.is_dir(follow_symlinks=False):
                        pending.append((entry.path, path, following, covered_git))
        except OSError as exc:
            raise _BoundaryUnverifiable(relative or ".") from exc
    return first_escape


def resource_boundary_error(root: str, resources: str) -> str:
    """Return an error when a canonical resource escapes ``root`` via symlinks.

    Every existing literal component is resolved, then every existing path the
    resource covers is walked: wildcard and ``**`` components at any depth, and
    everything beneath a matched or literal directory.  A literal prefix or
    covered symlink that resolves into Git metadata is rejected after any
    literal-prefix escape.  Missing paths are accepted; a walk that cannot finish (permission error, or more than
    ``_MAX_BOUNDARY_ENTRIES`` entries) fails closed.
    """
    root_real = os.path.realpath(root)
    budget = [_MAX_BOUNDARY_ENTRIES]
    for resource in resources.split(","):
        parts = resource.split("/")
        literal: list[str] = []
        for part in parts:
            if _GLOB_CHARS.intersection(part):
                break
            literal.append(part)
        for index in range(1, len(literal) + 1):
            resolved = os.path.realpath(os.path.join(root_real, *literal[:index]))
            if not _is_within(resolved, root_real):
                return f"resource escapes the repository root through a symlink: {resource}"
        for index in range(1, len(literal) + 1):
            if _reaches_git(root_real, root_real, literal[:index]):
                return (
                    "resource must not cover git metadata: "
                    f"{resource} ({'/'.join(literal[:index])})"
                )
        try:
            escape = _glob_escape(root_real, literal, parts[len(literal):], budget)
        except _GitMetadataCovered as exc:
            return f"resource must not cover git metadata: {resource} ({exc.path})"
        except _BoundaryUnverifiable as exc:
            if budget[0] < 0:
                return (
                    "resource covers too many paths to verify the repository "
                    f"boundary; declare narrower resources: {resource}"
                )
            return f"could not verify the repository boundary for resource: {resource} ({exc})"
        if escape:
            return (
                "resource escapes the repository root through a symlink: "
                f"{resource} ({escape})"
            )
    return ""


# --------------------------------------------------------------------------- #
# Pre-registration preflight
# --------------------------------------------------------------------------- #
def _launch_path() -> str:
    """PATH the core hands to the launcher (see do_spawn's ~/.local/bin rule)."""
    home_local = os.path.expanduser("~/.local/bin")
    current = os.environ.get("PATH", "")
    if home_local in current.split(":"):
        return current
    return f"{home_local}:{current}" if current else home_local


def _executable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _which(command: str, path: str) -> str:
    if "/" in command:
        return command if _executable(command) else ""
    return shutil.which(command, path=path) or ""


def _gemini_cli() -> str:
    return _which(os.environ.get("AGENTSTACK_GEMINI_BIN") or "agy", _launch_path())


def _git(git: str, *args: str) -> str:
    try:
        result = subprocess.run(
            [git, *args], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _install_home(hooks_dir):
    return os.path.abspath(os.path.expanduser(
        os.environ.get("AGENTSTACK_HOME") or os.path.dirname(hooks_dir)
    ))


def _runtime_requirements(base: Any) -> tuple[dict, str]:
    hooks_dir = os.path.abspath(os.path.expanduser(base.HOOKS_DIR))
    adapter = os.path.join(hooks_dir, _ADAPTER_NAME)
    if not _executable(adapter):
        return {}, f"spawn adapter missing for provider gemini: {adapter}"
    home = _install_home(hooks_dir)
    for name in _HELPER_NAMES:
        helper = os.path.join(home, "bin", name)
        if not _executable(helper):
            return {}, f"Gemini provider helper is not installed: {helper}"
    path = _launch_path()
    if not _gemini_cli():
        return {}, ("Antigravity CLI not found for provider gemini (expected agy). "
                    "See https://github.com/gyroid-eth/orrery/blob/master/docs/antigravity.md")
    for command, label in (
        (os.environ.get("AGENTSTACK_PYTHON") or "python3", "selected Python"),
        ("tmux", "tmux"),
    ):
        if not _which(command, path):
            return {}, f"{label} not found for provider gemini"
    return {"adapter": adapter, "hooks_dir": hooks_dir, "home": home}, ""


def _preflight(base: Any, request: dict, resources: str) -> tuple[dict, str]:
    """Check what the adapter needs before an identity is registered."""
    context, error = _runtime_requirements(base)
    if error:
        return {}, error
    work_dir = request["work_dir"]
    if not os.path.isdir(work_dir):
        return {}, f"dir does not exist: {work_dir}"
    resource_root = os.path.realpath(work_dir)
    if request["worktree"]:
        git = _which("git", _launch_path())
        if not git:
            return {}, "git not found for provider gemini"
        base_rev = request["worktree_base"] or "HEAD"
        if base_rev.startswith("-"):
            return {}, f"worktree base must not start with '-': {base_rev}"
        source_repo = _git(git, "-C", work_dir, "rev-parse", "--show-toplevel")
        if not source_repo:
            return {}, (
                "provider gemini requires a git repository when worktree is enabled "
                "(set worktree=false to use a plain directory)"
            )
        if not _git(git, "-C", source_repo, "rev-parse", "--verify", "--quiet",
                    f"{base_rev}^{{commit}}"):
            return {}, f"could not resolve worktree base for provider gemini: {base_rev}"
        resource_root = source_repo
    if resources:
        boundary = resource_boundary_error(resource_root, resources)
        if boundary:
            return {}, boundary + _RESOURCE_HINT
    if not base._project_key():
        return {}, "AGENTSTACK_PROJECT_KEY or AGENTSTACK_VAULT is not configured"
    return context, ""


def _write_task_file(base: Any, task: str) -> str:
    os.makedirs(base.RUNTIME_DIR, mode=0o700, exist_ok=True)
    fd, path = tempfile.mkstemp(
        prefix="provider-gemini-task-",
        suffix=".txt",
        dir=base.RUNTIME_DIR,
        text=True,
    )
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(task)
    except BaseException:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        raise
    return path


# --------------------------------------------------------------------------- #
# Installation into the provider-aware dashboard
# --------------------------------------------------------------------------- #
class _Integration:
    def __init__(self, base: Any) -> None:
        self.base = base
        self._lock = threading.Lock()
        self._reported: set[str] = set()

    def report(self, error: str) -> None:
        with self._lock:
            if error in self._reported:
                return
            self._reported.add(error)
        _log.error("provider gemini disabled: %s", error)

    def availability_with_source(self, *, discover: bool = True) -> tuple[list[str], str, str]:
        """Return the models, error, and model source."""
        models, error, source = _gemini_models_with_source(self.base, discover=discover)
        if error:
            self.report(error)
            return [], error, source
        return models, "", source

    def availability(self, *, discover: bool = True) -> tuple[list[str], str]:
        """Return the models, or why Gemini fails closed."""
        models, error, _source = self.availability_with_source(discover=discover)
        return models, error


def _install_catalog(base: Any, integration: _Integration) -> None:
    original = base.spawn_names_payload

    def spawn_names_payload(*, models_only=False) -> dict:
        payload = original(models_only=True) if models_only else original()
        providers = payload.get("providers")
        # The core's unavailable payload (win32) carries no provider list.
        if not isinstance(providers, list):
            return payload
        if any(isinstance(item, dict) and item.get("id") == PROVIDER_ID
               for item in providers):
            return payload
        models, error, source = integration.availability_with_source()
        if error:
            return payload
        provider = _catalog_item(models, model_source=source)
        if provider["harnesses"][0]["available"]:
            _, reason = _runtime_requirements(base)
            if reason:
                provider["harnesses"] = [{"id": "antigravity", "available": False, "reason": "runtime_not_prepared"}]
        payload["providers"] = [*providers, provider]
        return payload

    base.spawn_names_payload = spawn_names_payload


def _install_spawn(base: Any, integration: _Integration) -> None:
    original = base.do_spawn

    def do_spawn(payload: dict, *, model_only: bool = False) -> dict:
        raw_provider = payload.get("provider") if isinstance(payload, dict) else None
        if not isinstance(raw_provider, str) or raw_provider.strip().lower() != PROVIDER_ID:
            # Claude, Codex, and malformed payloads keep the canonical path.
            return original(payload, **({"model_only": True} if model_only else {}))

        unavailable = base._spawn_unavailable_error()
        if unavailable:
            return unavailable
        if "worktree" in payload and not isinstance(payload["worktree"], bool):
            return {"ok": False, "error": "worktree must be boolean"}
        if "worktree" not in payload and not payload.get("standalone"):
            payload = {**payload, "worktree": True}
        request, error = base._spawn_request(payload)
        if error:
            return error
        standalone_supported = sys.platform in {"darwin", "linux"}
        if request["standalone"] and not standalone_supported:
            return {"ok": False, "error": "standalone not supported for provider gemini"}
        if not request["worktree"] and request["worktree_base"]:
            return {"ok": False, "error": "worktree_base requires worktree for provider gemini"}
        shared_workspace = not request["standalone"] and not request["worktree"]
        if shared_workspace and not standalone_supported:
            return {"ok": False, "error": "Antigravity without a worktree requires macOS or Linux"}
        install_home = _install_home(os.path.abspath(os.path.expanduser(base.HOOKS_DIR)))
        tools_args, tools_error = base._spawn_tools_args(payload, PROVIDER_ID, False, "", install_home=install_home)
        if tools_error:
            return {"ok": False, "error": tools_error}
        # The catalog is the authority, as it is for Claude and Codex, whenever
        # it can be read: a model the installed CLI does not list is refused
        # here instead of being handed to Antigravity, which would silently run
        # its own default. With no readable catalog, a formal ID keeps the
        # same pass-through Claude and Codex allow.
        models, error = integration.availability(discover=True)
        if error:
            return {"ok": False, "error": f"provider gemini unavailable: {error}"}
        verified = bool(os.environ.get("AGENTSTACK_GEMINI_MODELS", "").strip()) or bool(_discover_models())
        model = str(payload.get("model") or models[0]).strip()

        def permitted(candidate: str) -> bool:
            if verified:
                return candidate in models
            return candidate.startswith("gemini-") and _MODEL_RE.fullmatch(candidate) is not None

        if not permitted(model):
            return {"ok": False, "error": f"model not allowed for provider gemini: {model}"}
        effort = _model_effort(model, models) if model_only else str(payload.get("effort") or "").strip().lower()
        if _fixed_effort(model):
            if effort:
                return {"ok": False, "error": f"effort is fixed for Gemini model: {model}"}
        else:
            if not effort:
                if CAPABILITIES["effort_required"]:
                    resources = payload.get("resources")
                    if not request["standalone"] and (resources is None or
                            isinstance(resources, str) and not resources.replace(",", "").strip()):
                        return {"ok": False, "error": "effort and resources required for provider gemini" + _RESOURCE_HINT,
                                "missing": ["effort", "resources"]}
                    return {"ok": False, "error": "effort required for provider gemini"}
                effort = "high"
            if _EFFORT_TOKEN_RE.fullmatch(effort) is None:
                return {"ok": False, "error": f"effort not allowed for provider gemini: {effort}"}
            model_efforts, catalog_efforts = _derive_efforts(models)
            family, separator, model_effort = model.rpartition("-")
            suffixed = bool(separator) and (
                model_effort in _EFFORT_ORDER
                or (model in model_efforts and model_effort in model_efforts[model])
            )
            if suffixed:
                if verified:
                    allowed_efforts = set(model_efforts.get(model, ())) | set(catalog_efforts) | set(_EFFORT_ORDER)
                elif model in model_efforts:
                    allowed_efforts = set(model_efforts[model])
                else:
                    allowed_efforts = set(catalog_efforts) | set(_EFFORT_ORDER)
            elif model in model_efforts:
                allowed_efforts = set(model_efforts[model])
            else:
                allowed_efforts = set(catalog_efforts) | set(_EFFORT_ORDER)
            if effort not in allowed_efforts:
                return {"ok": False, "error": f"effort not allowed for provider gemini: {effort}"}
            # The UI keeps a native catalog ID for each model family.
            if suffixed:
                resolved_model = f"{family}-{effort}"
                if not permitted(resolved_model):
                    return {"ok": False, "error": (
                        f"model not allowed for provider gemini at effort {effort}: {resolved_model}"
                    )}
                model = resolved_model
        if model_only:
            return {"ok": True, "model": model, "effort": effort}
        if payload.get("switch"):
            resources = ""  # The agent reserves what it edits, as it did before.
        elif request["standalone"]:
            if payload.get("resources") not in (None, ""):
                return {"ok": False, "error": "resources require a parent for provider gemini"}
            resources = ""
        else:
            try:
                resources = normalize_resources(payload.get("resources"))
            except ValueError as exc:
                return {"ok": False, "error": str(exc) + _RESOURCE_HINT}
        context, error = _preflight(base, request, resources)
        if error:
            return {"ok": False, "error": error}
        if tools_args or shared_workspace:
            tools = base._child_tools_module()
            try:
                selection = tools.normalize(tools=payload.get("tools"))
                cwd = request["work_dir"] if not request["worktree"] else None
                tools.agy_validate_selection(selection, cwd=cwd)
                mode = selection["tools"].get("browser_mode")
                if mode in ("temporary", "personal"):
                    tools.browser_mcp_for_tools(selection["tools"])
            except (OSError, tools.ToolsError) as exc:
                return {"ok": False, "error": str(exc)}

        task_file = ("<gemini-task-file>" if request["dry_run"]
                     else _write_task_file(base, request["task"]))
        try:
            spec = base.SpawnLaunchSpec(
                provider=PROVIDER_ID,
                program="antigravity",
                model=model,
                script=context["adapter"],
                provider_args=(*tools_args, "--no-worktree") if shared_workspace else tools_args,
                effort=effort,
                standalone_supported=standalone_supported,
                # The adapter hands the full task to Antigravity and reports the
                # result itself; a task mail would be a second, conflicting copy.
                task_mail=False,
                launcher_env=(
                    ("AGENTSTACK_HOOKS_DIR", context["hooks_dir"]),
                    ("AGENTSTACK_HOME", context["home"]),
                    ("AGENTSTACK_GEMINI_MODEL", model),
                    ("AGENTSTACK_GEMINI_EFFORT", effort),
                    ("AGENTSTACK_GEMINI_RESOURCES", resources),
                    ("AGENTSTACK_GEMINI_TASK_FILE", task_file),
                    ("AGENTSTACK_GEMINI_SWITCH", "1" if payload.get("switch") else ""),
                ),
                handoff_paths=() if request["dry_run"] else (task_file,),
                signal_process_group=True,
            )
        except BaseException:
            if not request["dry_run"]:
                os.unlink(task_file)
            raise
        # The core owns task_file from here and removes it after the adapter.
        return base.spawn_with_launch_spec(payload, spec)

    base.do_spawn = do_spawn


def install(base: Any) -> Any:
    if getattr(base, "_GEMINI_PROVIDER_RUNTIME_INSTALLED", False):
        return base
    for name in ("SpawnLaunchSpec", "spawn_with_launch_spec",
                 "_spawn_request", "_spawn_unavailable_error"):
        if not hasattr(base, name):
            raise RuntimeError(
                f"dashboard core lacks the provider launch contract: {name}"
            )
    integration = _Integration(base)
    _install_catalog(base, integration)
    _install_spawn(base, integration)
    base._GEMINI_PROVIDER_RUNTIME_INSTALLED = True
    return base
